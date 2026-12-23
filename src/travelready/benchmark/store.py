"""store.py — Stage G5.1 atomic JSON storage for benchmark runs, aggregations, and candidates.

Uses ``apppaths.data_subdir()`` and ``textnorm.atomic_write()`` so storage works
identically in source checkouts and frozen PyInstaller EXE builds.

Invariants:
  - Never overwrites an existing ``BenchmarkRun`` (raises ``DuplicateRunError``).
  - Never silently discards corrupted or schema-incompatible files.
  - Defines ``local_verified_kb_path()`` separate from ``bundled_kb_path()``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import List, Optional

from ..apppaths import data_subdir
from ..textnorm import atomic_write
from .models import (
    BenchmarkAggregation,
    BenchmarkEvidenceCandidate,
    BenchmarkRun,
    BenchmarkValidationError,
)

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class BenchmarkStoreError(Exception):
    """Raised when benchmark storage fails validation, parsing, or safety checks."""


class DuplicateRunError(BenchmarkStoreError):
    """Raised when attempting to overwrite an existing BenchmarkRun record."""


def local_verified_kb_path() -> Path:
    """Return the user-local verified KB path, separate from bundled KB."""
    return data_subdir("kb") / "local_verified.json"


def _validate_id(record_id: str, label: str) -> str:
    if not record_id or not _SAFE_ID_RE.match(record_id) or ".." in record_id:
        raise BenchmarkStoreError(f"Invalid {label} identifier '{record_id}'.")
    return record_id


class BenchmarkStore:
    """Schema-validated, atomic JSON persistence for G5 benchmark records."""

    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root is not None else data_subdir("benchmarks")
        self.runs_dir = self.root / "runs"
        self.aggregations_dir = self.root / "aggregations"
        self.candidates_dir = self.root / "candidates"

    def _run_path(self, run_id: str) -> Path:
        return self.runs_dir / f"{_validate_id(run_id, 'run_id')}.json"

    def _agg_path(self, aggregation_id: str) -> Path:
        return self.aggregations_dir / f"{_validate_id(aggregation_id, 'aggregation_id')}.json"

    def _cand_path(self, candidate_id: str) -> Path:
        return self.candidates_dir / f"{_validate_id(candidate_id, 'candidate_id')}.json"

    def save_run(self, run: BenchmarkRun) -> Path:
        target = self._run_path(run.run_id)
        if target.exists():
            raise DuplicateRunError(
                f"BenchmarkRun '{run.run_id}' already exists at {target}; overwriting is forbidden."
            )
        payload = json.dumps(run.to_dict(), indent=2, ensure_ascii=False) + "\n"
        atomic_write(target, payload)
        return target

    def load_run(self, run_id: str) -> BenchmarkRun:
        target = self._run_path(run_id)
        return self._load_run_file(target)

    def _load_run_file(self, path: Path) -> BenchmarkRun:
        if not path.is_file():
            raise BenchmarkStoreError(f"BenchmarkRun file not found: {path}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return BenchmarkRun.from_dict(data)
        except (OSError, ValueError, KeyError, TypeError, BenchmarkValidationError) as exc:
            raise BenchmarkStoreError(f"Invalid BenchmarkRun at {path}: {exc}") from exc

    def list_runs(self, *, session_id: Optional[str] = None) -> List[BenchmarkRun]:
        if not self.runs_dir.is_dir():
            return []
        out: List[BenchmarkRun] = []
        for path in sorted(self.runs_dir.glob("*.json")):
            run = self._load_run_file(path)
            if session_id is None or run.session_id == session_id:
                out.append(run)
        return out

    def save_aggregation(self, aggregation: BenchmarkAggregation) -> Path:
        target = self._agg_path(aggregation.aggregation_id)
        if target.exists():
            raise DuplicateRunError(
                f"BenchmarkAggregation '{aggregation.aggregation_id}' already exists; overwriting is forbidden."
            )
        payload = json.dumps(aggregation.to_dict(), indent=2, ensure_ascii=False) + "\n"
        atomic_write(target, payload)
        return target

    def load_aggregation(self, aggregation_id: str) -> BenchmarkAggregation:
        target = self._agg_path(aggregation_id)
        if not target.is_file():
            raise BenchmarkStoreError(f"BenchmarkAggregation file not found: {target}")
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            return BenchmarkAggregation.from_dict(data)
        except (OSError, ValueError, KeyError, TypeError, BenchmarkValidationError) as exc:
            raise BenchmarkStoreError(f"Invalid BenchmarkAggregation at {target}: {exc}") from exc

    def save_candidate(self, candidate: BenchmarkEvidenceCandidate) -> Path:
        target = self._cand_path(candidate.candidate_id)
        payload = json.dumps(candidate.to_dict(), indent=2, ensure_ascii=False) + "\n"
        atomic_write(target, payload)
        return target

    def load_candidate(self, candidate_id: str) -> BenchmarkEvidenceCandidate:
        target = self._cand_path(candidate_id)
        if not target.is_file():
            raise BenchmarkStoreError(f"BenchmarkEvidenceCandidate file not found: {target}")
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            return BenchmarkEvidenceCandidate.from_dict(data)
        except (OSError, ValueError, KeyError, TypeError, BenchmarkValidationError) as exc:
            raise BenchmarkStoreError(f"Invalid BenchmarkEvidenceCandidate at {target}: {exc}") from exc
