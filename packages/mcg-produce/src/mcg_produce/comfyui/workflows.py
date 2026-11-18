"""ComfyUI workflow templates and their bindings. PRD 7.2.

A workflow is an API-format graph (ComfyUI's "Save (API)") plus a small YAML
file naming which node inputs take the prompt, negative, seed, width and
height, and which node is the output. Packaged workflows live beside this
module; an operator adds one as `config/workflows/<id>.yaml` + its JSON.

The output node is always made a `SaveImageWebsocket` at load time, so the
image comes back over the websocket and nothing is written to ComfyUI's own
output folder under C:\\AI (PRD 2.3).
"""

from __future__ import annotations

import copy
import json
import math
from importlib import resources
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from mcg_core.infra.errors import ConfigError

USER_WORKFLOWS_DIR = Path("config") / "workflows"


class Binding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node: str
    input: str


class Workflow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    template: str
    multiple_of: int = 8
    #: The workflow's own pixel ceiling, under `comfyui.max_pixels`.
    max_pixels: int = 0
    bind: dict[str, Binding]
    output_node: str
    models: list[str] = Field(default_factory=list)
    graph: dict = Field(default_factory=dict, exclude=True)

    def build(self, *, prompt: str, negative: str, seed: int, width: int, height: int) -> dict:
        """The graph with this request's values bound in."""
        nodes = copy.deepcopy(self.graph)
        values = {
            "prompt": prompt,
            "negative": negative,
            "seed": seed,
            "width": width,
            "height": height,
        }
        for name, value in values.items():
            binding = self.bind.get(name)
            if binding is None:
                continue
            nodes[binding.node]["inputs"][binding.input] = value
        output = nodes[self.output_node]
        if output.get("class_type") != "SaveImageWebsocket":
            images = output.get("inputs", {}).get("images")
            nodes[self.output_node] = {
                "class_type": "SaveImageWebsocket",
                "inputs": {"images": images},
            }
        return nodes

    def render_size(self, width: int, height: int, max_pixels: int) -> tuple[int, int]:
        """The size to draw at: the target's aspect, at most `max_pixels`
        (and the workflow's own ceiling), each side a multiple the model
        needs. The result is resized up to the target afterwards."""
        ceiling = (
            min(p for p in (max_pixels, self.max_pixels) if p)
            if self.max_pixels
            else max_pixels
        )
        scale = min(1.0, math.sqrt(ceiling / (width * height)))
        m = self.multiple_of

        def side(value: float) -> int:
            return max(m, int(value * scale) // m * m)

        return side(width), side(height)


def _check(workflow: Workflow, where: str) -> Workflow:
    graph = workflow.graph
    for name, binding in workflow.bind.items():
        node = graph.get(binding.node)
        if node is None:
            raise ConfigError(f"workflow {where}: bind.{name} names no node {binding.node!r}")
        if binding.input not in node.get("inputs", {}):
            raise ConfigError(
                f"workflow {where}: node {binding.node} ({node.get('class_type')}) has no "
                f"input "
                f"{binding.input!r} for bind.{name}"
            )
    for required in ("prompt", "seed", "width", "height"):
        if required not in workflow.bind:
            raise ConfigError(f"workflow {where}: bind.{required} is required")
    output = graph.get(workflow.output_node)
    if output is None or "images" not in output.get("inputs", {}):
        raise ConfigError(f"workflow {where}: output_node must be a node taking `images`")
    return workflow


def _parse(meta_text: str, graph_text: str, where: str) -> Workflow:
    try:
        workflow = Workflow.model_validate(yaml.safe_load(meta_text))
        workflow.graph = json.loads(graph_text)
    except (yaml.YAMLError, ValidationError, json.JSONDecodeError) as exc:
        raise ConfigError(f"workflow {where} is invalid: {exc}") from None
    return _check(workflow, where)


def load_workflows(user_dir: Path | None = None) -> dict[str, Workflow]:
    found: dict[str, Workflow] = {}
    packaged = resources.files("mcg_produce") / "workflows"
    for entry in sorted(packaged.iterdir(), key=lambda e: e.name):
        if entry.name.endswith(".yaml"):
            meta = entry.read_text(encoding="utf-8")
            template = yaml.safe_load(meta)["template"]
            graph = (packaged / template).read_text(encoding="utf-8")
            workflow = _parse(meta, graph, entry.name)
            found[workflow.id] = workflow
    folder = USER_WORKFLOWS_DIR if user_dir is None else user_dir
    if folder.is_dir():
        for path in sorted(folder.glob("*.yaml")):
            meta = path.read_text(encoding="utf-8-sig")
            template = (yaml.safe_load(meta) or {}).get("template", "")
            graph_path = path.parent / template
            if not graph_path.is_file():
                raise ConfigError(f"workflow {path}: template {graph_path} not found")
            workflow = _parse(meta, graph_path.read_text(encoding="utf-8-sig"), str(path))
            found[workflow.id] = workflow
    return found


def missing_models(workflow: Workflow, comfyui_dir: Path) -> list[Path]:
    """The workflow's model files that are not under `<comfyui>/ComfyUI/models`."""
    root = comfyui_dir / "ComfyUI" / "models"
    return [root / m for m in workflow.models if not (root / m).is_file()]
