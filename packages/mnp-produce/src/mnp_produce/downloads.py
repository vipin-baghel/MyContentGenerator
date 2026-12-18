"""Large downloads: resumable, checked, never half-written. For the one-time
installs (`comfyui-install`), never in the middle of a production.

A file is streamed to `<target>.part`; a second attempt asks for the rest
(`Range`) and appends when the server answers 206, else starts over. When the
whole file is there its size — and its SHA-256, when one is published — is
checked before it is renamed into place, so a truncated or corrupted
multi-gigabyte file is never taken for a finished one. Progress is reported
in whole megabytes, at most every 1% of the file.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx
from mnp_core.infra.errors import ConfigError

MB = 1 << 20
#: Connect and read timeouts for a download: a stalled stream raises.
TIMEOUT = httpx.Timeout(connect=20.0, read=120.0, write=60.0, pool=20.0)
#: How many times a broken stream is picked up again before giving up.
RESUMES = 5

Progress = Callable[[str, int, int], None]


@dataclass(frozen=True)
class Remote:
    """One file to fetch: where from, its size and SHA-256 when known."""

    url: str
    size: int | None = None
    sha256: str | None = None


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(8 * MB), b""):
            digest.update(block)
    return digest.hexdigest()


def is_whole(path: Path, remote: Remote) -> bool:
    """Whether `path` already holds the file: present, and the right size."""
    return path.is_file() and (remote.size is None or path.stat().st_size == remote.size)


def fetch(
    remote: Remote,
    target: Path,
    *,
    label: str,
    progress: Progress | None = None,
    client: httpx.Client | None = None,
) -> Path:
    """Download `remote` to `target` (skipped when it is already whole)."""
    if is_whole(target, remote):
        return target  # checked when it was written; not hashed again
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT, follow_redirects=True)
    try:
        for _ in range(RESUMES + 1):
            try:
                _stream(client, remote, part, label, progress)
                break
            except (httpx.TransportError, httpx.RemoteProtocolError):
                continue  # picked up again from what the part holds
        else:
            raise ConfigError(f"{label}: the download kept breaking off; run it again")
    finally:
        if own:
            client.close()
    size = part.stat().st_size
    if remote.size is not None and size != remote.size:
        part.unlink(missing_ok=True)
        raise ConfigError(f"{label}: downloaded {size} bytes, expected {remote.size}")
    if remote.sha256 is not None and sha256_of(part) != remote.sha256.lower():
        part.unlink(missing_ok=True)
        raise ConfigError(f"{label}: the download does not match its published SHA-256")
    part.replace(target)
    return target


def _stream(
    client: httpx.Client, remote: Remote, part: Path, label: str, progress: Progress | None
) -> None:
    have = part.stat().st_size if part.is_file() else 0
    if remote.size is not None and have >= remote.size:
        return
    headers = {"Range": f"bytes={have}-"} if have else {}
    with client.stream("GET", remote.url, headers=headers) as response:
        if response.status_code == 416 and remote.size is not None:
            return  # the part already holds everything
        if response.status_code not in (200, 206):
            raise ConfigError(f"{label}: {remote.url} answered {response.status_code}")
        if response.status_code == 200:
            have = 0  # the server sends the whole file again
        total = remote.size or (have + int(response.headers.get("content-length") or 0))
        step = max(MB, total // 100)
        shown = have
        with part.open("ab" if have else "wb") as out:
            for chunk in response.iter_bytes(MB):
                out.write(chunk)
                have += len(chunk)
                if progress is not None and (have - shown >= step or have == total):
                    shown = have
                    progress(label, have // MB, max(1, total // MB))


__all__ = ["MB", "Remote", "fetch", "is_whole", "sha256_of"]
