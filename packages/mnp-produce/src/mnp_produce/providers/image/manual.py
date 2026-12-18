"""Images made by the operator, in any tool: Google Flow, a web app, a hand.

No program draws here. Each image production needs is a *request* — the file
name to save it under, the prompt, the aspect ratio, and the reference
portraits to attach — and each image the operator puts in the project's
inbox (`03_images/inbox/`) under that name is imported. A run collects every
request it cannot fill, writes them all (`REQUESTS.md` for a person,
`requests.json` for a program) and stops before assembly, spending nothing;
the next run imports what has arrived and asks again for what has not.

Requests are named by what they are, so a file is found by its name alone:

    sheet__<character_id>__<variant>_<view>     a character portrait
    <chapter_id>__scene_<scene_id>               a scene image

with any of `.png`, `.jpg`, `.jpeg`, `.webp`. A scene's request lists the
portraits to attach — the files already imported, or the requests for
portraits still to be made — so one pass through a tool can make the
portraits first and then every scene with them. An imported image is checked
like any drawn one (`images.check_image`: it decodes, its short edge is at
least 512 px, a scene off 16:9 is centre-cropped) and re-encoded as JPEG.

Google Flow has no API a subscription reaches, and driving its web page from
a program would be fragile and against its terms: this is the way it joins
the pipeline.
"""

from __future__ import annotations

import io
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from math import gcd
from pathlib import Path

from mnp_core.infra.errors import AssetValidationError, MnpError
from mnp_core.infra.files import write_bytes, write_text
from mnp_core.models.results import ImageResult, ImageSpec, ReferenceImage
from PIL import Image

from mnp_produce.providers.image.base import check_references, register
from mnp_produce.providers.readiness import MAX_REFERENCES

INBOX = "inbox"
EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
REQUESTS_MD = "REQUESTS.md"
REQUESTS_JSON = "requests.json"


class ImagePending(MnpError):
    """An image the operator has not supplied yet: a request, not a failure.
    Never retried, never booked."""

    exit_code = 0

    def __init__(self, request: dict) -> None:
        super().__init__(f"waiting for {request['file']} in the inbox")
        self.request = request


def images_root(path: Path) -> Path:
    """The project's `03_images/` above `path`."""
    for parent in path.parents:
        if parent.name == "03_images":
            return parent
    raise MnpError(f"{path} is not inside a project's 03_images folder")


def inbox_of(path: Path) -> Path:
    return images_root(path) / INBOX


def request_name(path: Path) -> str:
    """What an image at `path` is asked for as (the file stem the operator
    saves it under)."""
    parts = path.relative_to(images_root(path)).parts
    if parts[0] == "_characters":
        return f"sheet__{parts[1]}__{Path(parts[-1]).stem}"
    if parts[0] == INBOX:
        return Path(parts[-1]).stem
    return f"{parts[0]}__{Path(parts[-1]).stem}"


def found(inbox: Path, name: str) -> Path | None:
    for extension in EXTENSIONS:
        for candidate in (inbox / f"{name}{extension}", inbox / f"{name}{extension.upper()}"):
            if candidate.is_file():
                return candidate
    return None


def aspect_ratio(width: int, height: int) -> str:
    """The ratio to ask an image tool for."""
    if abs(width / height - 16 / 9) < 0.05:  # 1344x768, SDXL's own, is 1.75
        return "16:9"
    if width == height:
        return "1:1"
    d = gcd(width, height)
    return f"{width // d}:{height // d}"


@dataclass
class ManualProvider:
    name: str = "manual"
    supports_reference_images: bool = True
    max_reference_images: int = MAX_REFERENCES["manual"]
    #: The prompt goes to a person and a tool that reads sentences.
    prompt_weights: bool = False
    #: One import at a time is plenty: it is a file copy.
    max_workers: int = 1
    requested: list[dict] = field(default_factory=list)

    def generate(
        self,
        prompt: str,
        negative: str,
        spec: ImageSpec,
        out_path: Path,
        references: Sequence[ReferenceImage] = (),
    ) -> ImageResult:
        check_references(self, references)
        inbox = inbox_of(out_path)
        name = request_name(out_path)
        source = found(inbox, name)
        if source is None:
            kind = "sheet" if name.startswith("sheet__") else "scene"
            raise ImagePending(
                {
                    "file": name,
                    "kind": kind,
                    "prompt": prompt,
                    "avoid": negative,
                    "aspect_ratio": aspect_ratio(spec.width, spec.height),
                    "size": [spec.width, spec.height],
                    "attach": [
                        {
                            "character_id": r.character_id,
                            "variant_id": r.variant_id,
                            # An imported portrait's own file; a portrait still
                            # to be made by its request's name.
                            "file": r.path.as_posix()
                            if r.path.is_file()
                            else request_name(r.path),
                            "ready": r.path.is_file(),
                        }
                        for r in references
                    ],
                }
            )
        try:
            with Image.open(source) as opened:
                image = opened.convert("RGB")
        except OSError as exc:
            raise AssetValidationError(
                f"{source.name} does not decode as an image: {exc}"
            ) from exc
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=92)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        write_bytes(out_path, buffer.getvalue())
        return ImageResult(
            path=out_path,
            width=image.width,
            height=image.height,
            seed=spec.seed,
            model="manual",
            refs_applied=[r.character_id for r in references],
            cost_usd=0.0,
        )


def write_requests(images: Path, requests: list[dict]) -> Path:
    """`REQUESTS.md` and `requests.json` in the inbox; the Markdown file's path.
    Portraits first, then scenes, each numbered."""
    inbox = (images / INBOX).resolve()  # a path to paste, whatever the cwd
    inbox.mkdir(parents=True, exist_ok=True)
    ordered = [r for r in requests if r["kind"] == "sheet"] + [
        r for r in requests if r["kind"] != "sheet"
    ]
    number = {r["file"]: n for n, r in enumerate(ordered, start=1)}
    write_text(
        inbox / REQUESTS_JSON,
        json.dumps({"inbox": str(inbox), "requests": ordered}, indent=2, ensure_ascii=False)
        + "\n",
    )
    sheets = [r for r in ordered if r["kind"] == "sheet"]
    scenes = [r for r in ordered if r["kind"] != "sheet"]
    lines = [
        "# Images to make",
        "",
        f"{len(ordered)} image(s): make each in your image tool (Google Flow…) and save it in",
        f"`{inbox}` under the file name given, as .png, .jpg or .webp. Then run the",
        "production again: it takes what is here and asks again for what is not.",
        "",
    ]

    def entry(r: dict) -> list[str]:
        out = [
            f"### {number[r['file']]}. `{r['file']}`",
            "",
            f"Aspect ratio **{r['aspect_ratio']}** ({r['size'][0]}x{r['size'][1]} or larger).",
            "",
        ]
        if r["attach"]:
            out.append("Attach as reference images:")
            for a in r["attach"]:
                if a["ready"]:
                    out.append(f"- `{a['file']}` ({a['character_id']})")
                else:
                    n = number.get(a["file"])
                    made = f"the image you made for {n}" if n else "its portrait"
                    out.append(f"- `{a['file']}` — {made} ({a['character_id']})")
            out.append("")
        out += ["Prompt:", "", "```text", r["prompt"], "```", ""]
        if r.get("avoid"):
            out += [f"Avoid: {r['avoid']}", ""]
        return out

    if sheets:
        lines += [
            "## 1. Character portraits",
            "",
            "Make these first: the scenes below attach them, which is what keeps each",
            "character's face and clothes the same from scene to scene.",
            "",
        ]
        for r in sheets:
            lines += entry(r)
    if scenes:
        lines += [f"## {2 if sheets else 1}. Scenes", ""]
        for r in scenes:
            lines += entry(r)
    path = inbox / REQUESTS_MD
    write_text(path, "\n".join(lines))
    return path


@register("manual")
def _factory(**_: object) -> ManualProvider:
    return ManualProvider()


__all__ = [
    "INBOX",
    "REQUESTS_JSON",
    "REQUESTS_MD",
    "ImagePending",
    "ManualProvider",
    "found",
    "inbox_of",
    "request_name",
    "write_requests",
]
