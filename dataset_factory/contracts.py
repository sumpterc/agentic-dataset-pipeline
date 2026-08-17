from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Protocol

from .models import DatasetSpec, SourceCandidate


@dataclass(frozen=True)
class AcquiredObject:
    source_id: str
    source_uri: str
    local_path: Path
    raw_sha256: str
    size_bytes: int
    media_type: str
    retrieved_at: str
    group_key: str
    rights_status: str
    license: str | None
    metadata: dict[str, Any] = field(default_factory=dict)


class SourceAdapter(Protocol):
    name: str

    def match(self, source: SourceCandidate) -> float: ...

    def acquire(self, source: SourceCandidate, raw_dir: Path) -> Iterable[AcquiredObject]: ...


@dataclass(frozen=True)
class ValidationFinding:
    code: str
    disposition: str = "excluded"

    def __post_init__(self) -> None:
        if self.disposition not in {"annotation", "excluded", "quarantine"}:
            raise ValueError("validator disposition must be annotation, excluded, or quarantine")


class Validator(Protocol):
    name: str

    def applies_to(self, payload_type: str) -> bool: ...

    def validate(self, record: dict[str, Any]) -> Iterable[ValidationFinding]: ...


@dataclass
class TransformResult:
    records: list[dict[str, Any]]
    sft_candidates: list[dict[str, Any]] = field(default_factory=list)
    report: dict[str, Any] = field(default_factory=dict)


class Transformer(Protocol):
    name: str

    def applies_to(self, records: list[dict[str, Any]], spec: DatasetSpec) -> bool: ...

    def transform(
        self, records: list[dict[str, Any]], spec: DatasetSpec, work_dir: Path
    ) -> TransformResult: ...


@dataclass(frozen=True)
class OracleResult:
    passed: bool
    code: str
    metadata: dict[str, Any] = field(default_factory=dict)


class CandidateOracle(Protocol):
    """Deterministically verify a skill- or transformer-proposed training claim."""

    name: str

    def verify(
        self,
        request: dict[str, Any],
        candidate: dict[str, Any],
        evidence: list[dict[str, Any]],
    ) -> OracleResult: ...


class DuplicateClusterer(Protocol):
    name: str

    def clusters(self, records: list[dict[str, Any]]) -> list[list[str]]: ...
