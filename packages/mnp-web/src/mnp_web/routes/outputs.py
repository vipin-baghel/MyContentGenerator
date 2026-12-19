"""Read-only access to published Manhua files."""

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

router = APIRouter()
DOCUMENTS = {
    "thumbnail.jpg",
    "characters.md",
    "metadata.json",
    "chapters.txt",
    "transcript.txt",
}


def _children(folder: Path):
    if folder.is_dir() and not folder.is_symlink() and not folder.is_junction():
        for path in folder.iterdir():
            if (
                not path.name.startswith(".")
                and not path.is_symlink()
                and not path.is_junction()
            ):
                yield path


def _files(project: Path):
    output = project / "04_output"
    for folder in _children(output):
        if folder.is_file() and (
            folder.name in DOCUMENTS or folder.suffix.lower() in {".mp4", ".srt"}
        ):
            yield folder
        elif folder.name in {"chapters", "captions"}:
            suffix = ".mp4" if folder.name == "chapters" else ".srt"
            for path in _children(folder):
                if path.is_file() and path.suffix.lower() == suffix:
                    yield path


def _projects(request: Request):
    root = request.app.state.settings.stories_root.parent / "projects"
    return {p.name: p for p in _children(root) if p.is_dir()}


def _published(project: Path):
    return {p.relative_to(project / "04_output").as_posix(): p for p in _files(project)}


@router.get("/outputs")
def outputs(request: Request, project: str = "", video: str = ""):
    projects = {
        name: files for name, path in _projects(request).items() if (files := _published(path))
    }
    names = sorted(
        projects,
        key=lambda n: max(p.stat().st_mtime for p in projects[n].values()),
        reverse=True,
    )
    if not project and names:
        project = names[0]
    files = projects.get(project, {})
    videos = sorted(
        (key for key, p in files.items() if p.suffix.lower() == ".mp4"),
        key=lambda key: ("/" in key, key if "/" in key else -files[key].stat().st_mtime),
    )
    if (project and not files) or (video and video not in videos):
        raise HTTPException(404)
    return request.app.state.templates.TemplateResponse(
        request,
        "outputs.html",
        {
            "nav_here": "outputs",
            "projects": names,
            "project": project,
            "videos": videos,
            "selected": video or (videos[0] if videos else ""),
            "documents": sorted(files.keys() - set(videos)),
            "sizes": {key: p.stat().st_size for key, p in files.items()},
        },
    )


@router.get("/outputs/file")
def output_file(request: Request, project: str, name: str, download: bool = False):
    # Match enumerated names only. Query values never become filesystem paths.
    path = _projects(request).get(project)
    file = _published(path).get(name) if path else None
    if not file:
        raise HTTPException(404)
    inline = not download and file.suffix.lower() in {".mp4", ".jpg"}
    return FileResponse(
        file, filename=file.name, content_disposition_type="inline" if inline else "attachment"
    )
