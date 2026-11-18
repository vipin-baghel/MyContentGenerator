"""Running one graph on ComfyUI and receiving its image over the websocket.

The output node is a `SaveImageWebsocket` (`workflows.Workflow.build`), which
sends the decoded image as a binary websocket frame instead of writing a
file into ComfyUI's output folder (PRD 2.3). A binary frame is an 8-byte
header (event type, image format; both big-endian uint32) and the image.
Frames arriving while another node is executing (sampler previews) are
ignored: only the output node's frames are the result.
"""

from __future__ import annotations

import contextlib
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx
import websocket

from mcg_core.infra.errors import (
    ConfigError,
    DependencyError,
    ProviderBadResponse,
    ProviderError,
    ProviderTimeout,
)

log = logging.getLogger(__name__)

HEADER_BYTES = 8


class OutOfMemory(ProviderError):
    """ComfyUI ran out of GPU memory on a graph (PRD 7.2: step the size down)."""


@dataclass
class RunResult:
    image: bytes
    seconds: float


@dataclass
class ComfyUIClient:
    base_url: str
    timeout_s: float = 600.0
    client_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    http: httpx.Client = field(default_factory=lambda: httpx.Client(timeout=30.0))

    def __post_init__(self) -> None:
        self.base_url = self.base_url.rstrip("/")

    @property
    def ws_url(self) -> str:
        url = urlparse(self.base_url)
        scheme = "wss" if url.scheme == "https" else "ws"
        return f"{scheme}://{url.netloc}/ws?clientId={self.client_id}"

    def node_types(self) -> set[str]:
        response = self._get("/object_info")
        try:
            return set(response.json())
        except ValueError as exc:
            raise ProviderBadResponse("ComfyUI's /object_info was not JSON") from exc

    def system_stats(self) -> dict:
        return self._get("/system_stats").json()

    def run(self, graph: dict, output_node: str) -> RunResult:
        """Queue `graph`, wait for it, and return the output node's image."""
        started = time.monotonic()
        try:
            ws = websocket.create_connection(self.ws_url, timeout=self.timeout_s)
        except (OSError, websocket.WebSocketException) as exc:
            raise DependencyError(
                f"cannot open ComfyUI's websocket at {self.ws_url}: {exc}"
            ) from exc
        try:
            prompt_id = self._queue(graph)
            image = self._receive(ws, prompt_id, output_node)
        except websocket.WebSocketTimeoutException as exc:
            with contextlib.suppress(httpx.HTTPError):
                self.http.post(self.base_url + "/interrupt")
            raise ProviderTimeout(
                f"ComfyUI did not finish within {self.timeout_s:.0f} s; interrupted"
            ) from exc
        finally:
            with contextlib.suppress(Exception):
                ws.close()
        return RunResult(image=image, seconds=time.monotonic() - started)

    def _receive(self, ws: websocket.WebSocket, prompt_id: str, output_node: str) -> bytes:
        current: str | None = None
        images: list[bytes] = []
        while True:
            frame = ws.recv()
            if isinstance(frame, bytes):
                if current == output_node and len(frame) > HEADER_BYTES:
                    images.append(frame[HEADER_BYTES:])
                continue
            try:
                message = json.loads(frame)
            except ValueError:
                continue
            kind = message.get("type")
            data = message.get("data") or {}
            if data.get("prompt_id") not in (None, prompt_id):
                continue
            if kind == "executing":
                current = data.get("node")
                if current is None and data.get("prompt_id") == prompt_id:
                    break
            elif kind == "execution_success" and data.get("prompt_id") == prompt_id:
                break
            elif kind == "execution_error":
                raise _execution_error(data)
            elif kind == "execution_interrupted":
                raise ProviderError("ComfyUI interrupted the run")
        if not images:
            raise ProviderBadResponse(
                f"ComfyUI finished prompt {prompt_id} but sent no image from node {output_node}"
            )
        return images[-1]

    def _queue(self, graph: dict) -> str:
        try:
            response = self.http.post(
                self.base_url + "/prompt", json={"prompt": graph, "client_id": self.client_id}
            )
        except httpx.ConnectError as exc:
            raise DependencyError(f"ComfyUI is not answering at {self.base_url}") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"ComfyUI could not be given the graph: {exc}") from exc
        if response.status_code == 400:
            raise ConfigError(f"ComfyUI refused the graph: {_refusal(response)}")
        if response.status_code != 200:
            raise ProviderError(f"ComfyUI answered {response.status_code} to /prompt")
        try:
            prompt_id = response.json().get("prompt_id")
        except ValueError as exc:
            raise ProviderBadResponse("ComfyUI's /prompt answer was not JSON") from exc
        if not isinstance(prompt_id, str) or not prompt_id:
            raise ProviderBadResponse("ComfyUI queued the graph under no prompt_id")
        return prompt_id

    def _get(self, path: str) -> httpx.Response:
        try:
            response = self.http.get(self.base_url + path)
        except httpx.ConnectError as exc:
            raise DependencyError(f"ComfyUI is not answering at {self.base_url}") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"ComfyUI could not be asked {path}: {exc}") from exc
        if response.status_code != 200:
            raise ProviderError(f"ComfyUI answered {response.status_code} to {path}")
        return response

    def close(self) -> None:
        self.http.close()


def _execution_error(data: dict) -> ProviderError:
    node = data.get("node_type") or "a node"
    message = str(data.get("exception_message") or "").strip()
    kind = str(data.get("exception_type") or "")
    text = f"ComfyUI failed in {node}: {message[:400]}"
    lowered = (message + kind).lower()
    if "out of memory" in lowered or "outofmemory" in lowered or "allocation" in lowered:
        return OutOfMemory(text)
    return ProviderError(text)


def _refusal(response: httpx.Response) -> str:
    """ComfyUI's reasons for refusing a graph: its error and each node's."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:300]
    reasons = []
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        reasons.append(str(error.get("message") or error.get("type") or error))
    elif error:
        reasons.append(str(error))
    node_errors = body.get("node_errors") if isinstance(body, dict) else None
    for node, found in (node_errors or {}).items():
        for item in (found or {}).get("errors", []):
            detail = item.get("details") or item.get("message") or ""
            reasons.append(f"node {node} ({found.get('class_type', '?')}): {detail}")
    return "; ".join(reasons)[:600] or "no reason given"
