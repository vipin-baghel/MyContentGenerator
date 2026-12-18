"""Read a story bundle, and refuse one production must not render. PRD 4.5, 11.3.

`mnp-produce` reads `script.json` and `bundle.json` and nothing else of the
story side: never the bible, the outline or the ledger (PRD 4.5). A bundle is
refused (`BundleError`, exit 12) when its contract does not validate, its
`bundle_version` is newer than this reader, its content no longer matches its
stamp — an edit that was never re-validated, decided by content with the
clock only a fast path (`mnp_core.models.bundle.validation_problem`) — or its
verdict, `bundle.json.gates.quality`, is `fail`. A `pass_with_warnings` is
taken, and said so.

A story told in parts is produced one part at a time: each `part_NN/` is a
complete bundle, and production never learns that parts exist (PRD 3.4). A
story root holding parts is refused with the parts to name instead.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from mnp_core.infra.errors import BundleError
from mnp_core.models.bundle import STORY_INDEX, BundleManifest, load_bundle
from mnp_core.models.parts import find_parts
from mnp_core.models.script import Script


@dataclass(frozen=True)
class Bundle:
    path: Path
    manifest: BundleManifest
    script: Script

    @property
    def verdict(self) -> str:
        return self.manifest.gates.quality

    @property
    def bundle_id(self) -> str:
        return self.script.bundle_id

    @property
    def duration_tolerance(self) -> float | None:
        """The duration tolerance the story was gated under, or None for a
        bundle stamped before gate settings were recorded."""
        settings = self.manifest.gate_settings
        return settings.duration_tolerance if settings is not None else None


def _parts_hint(path: Path) -> str:
    try:
        found = find_parts(path)
        names = [found.parts[n].name for n in sorted(found.parts)]
    except Exception:
        names = sorted(p.name for p in path.glob("part_*") if p.is_dir())
    shown = ", ".join(f"{path.name}/{n}" for n in names) or f"{path.name}/part_NN"
    return (
        f"{path} is a story told in parts; production renders one part at a time. "
        f"Pass one of them as --story: {shown}"
    )


def read_bundle(path: Path) -> Bundle:
    """The bundle at `path`, vetted for production, or `BundleError`."""
    path = Path(path)
    if not path.is_dir():
        raise BundleError(f"{path}: no such bundle directory")
    if not (path / "bundle.json").is_file() and (
        (path / STORY_INDEX).is_file() or any(path.glob("part_*/bundle.json"))
    ):
        raise BundleError(_parts_hint(path))
    manifest, script = load_bundle(path, require_validated=True)
    if manifest.gates.quality == "fail":
        raise BundleError(
            f"{path}: its verdict is fail (bundle.json gates.quality), so it is not "
            "produced. Fix it and run `mnp-story validate`, or regenerate the story."
        )
    return Bundle(path=path, manifest=manifest, script=script)


__all__ = ["Bundle", "read_bundle"]
