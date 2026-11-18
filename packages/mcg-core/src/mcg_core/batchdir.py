"""Reading and writing a batch folder's records. PRD 5.1."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ValidationError

from mcg_core.infra.errors import BundleError
from mcg_core.infra.files import write_text
from mcg_core.models.batch import Batch, CandidateSet, Request, Selection

BATCH_FILE = "batch.json"
REQUEST_FILE = "request.json"
CANDIDATES_FILE = "candidates.json"
SELECTION_FILE = "selection.json"
SUMMARY_FILE = "run_summary.json"


def read_model[M: BaseModel](path: Path, model: type[M]) -> M:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise BundleError(f"missing {path.name} in {path.parent}") from None
    except json.JSONDecodeError as exc:
        raise BundleError(f"{path} is not valid JSON: {exc}") from None
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise BundleError(f"{path} is malformed:\n{exc}") from None


def write_model(path: Path, record: BaseModel) -> None:
    write_text(path, record.model_dump_json(indent=2) + "\n")


def write_json(path: Path, data: object) -> None:
    write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


class BatchDir:
    """One batch folder and its records."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    @property
    def batch_id(self) -> str:
        return self.path.name

    def exists(self) -> bool:
        return (self.path / BATCH_FILE).is_file()

    def require(self) -> BatchDir:
        if not self.exists():
            raise BundleError(f"{self.path} is not a batch (no {BATCH_FILE})")
        return self

    def batch(self) -> Batch:
        return read_model(self.path / BATCH_FILE, Batch)

    def write_batch(self, batch: Batch) -> None:
        write_model(self.path / BATCH_FILE, batch)

    def request(self) -> Request:
        return read_model(self.path / REQUEST_FILE, Request)

    def write_request(self, request: Request) -> None:
        write_model(self.path / REQUEST_FILE, request)

    def has_candidates(self) -> bool:
        return (self.path / CANDIDATES_FILE).is_file()

    def candidates(self) -> CandidateSet:
        if not self.has_candidates():
            return CandidateSet()
        return read_model(self.path / CANDIDATES_FILE, CandidateSet)

    def write_candidates(self, candidates: CandidateSet) -> None:
        write_model(self.path / CANDIDATES_FILE, candidates)

    def has_selection(self) -> bool:
        return (self.path / SELECTION_FILE).is_file()

    def selection(self) -> Selection:
        return read_model(self.path / SELECTION_FILE, Selection)

    def write_selection(self, selection: Selection) -> None:
        write_model(self.path / SELECTION_FILE, selection)

    def piece_dir(self, piece_id: str) -> Path:
        return self.path / "pieces" / piece_id

    def export_dir(self, piece_id: str | None = None) -> Path:
        root = self.path / "export"
        return root / piece_id if piece_id else root
