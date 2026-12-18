"""Machine-local model storage shared by the two production engines."""

from pathlib import Path

from mcg_core.infra.files import write_text

PREFERENCE = Path(".mcg/model-root.txt")


def saved_root(cwd: Path | None = None) -> Path | None:
    try:
        value = ((cwd or Path.cwd()) / PREFERENCE).read_text(encoding="utf8").strip()
    except FileNotFoundError:
        return None
    return Path(value) if value else None


def save_root(cwd: Path, value: str) -> Path:
    value = value.strip()
    root = Path(value)
    if (
        not root.is_absolute()
        or root.drive.startswith("\\\\")
        or any(ord(char) < 32 for char in value)
    ):
        raise ValueError("Enter an absolute local folder path.")
    if root.drive and any(
        part.endswith((" ", ".")) or any(c in part for c in '<>:"|?*')
        for part in root.parts[1:]
    ):
        raise ValueError("Enter a valid Windows folder path.")
    root = root.resolve()
    if root.exists() and not root.is_dir():
        raise ValueError("Choose a folder, not a file.")
    root.mkdir(parents=True, exist_ok=True)
    write_text(cwd / PREFERENCE, str(root))
    return root
