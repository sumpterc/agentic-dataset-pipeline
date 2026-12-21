from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, cast

from .hashing import object_sha256


RIGHTS_STATES = {"verified", "unknown", "restricted"}
SOURCE_KINDS = {"auto", "file", "directory", "http", "crawl", "git", "api"}
PAYLOAD_TYPES = {"auto", "document", "code", "table"}
SPLIT_STRATEGIES = {"group_hash", "temporal"}
SFT_RECIPES = {
    "existing_labels",
    "deterministic_pair",
    "grounded_synthesis",
    "deterministic_transform",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:60] or "dataset"


def require_string(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{path} must be a non-empty string")
    return value.strip()


@dataclass(frozen=True)
class Rights:
    status: Literal["verified", "unknown", "restricted"] = "unknown"
    license: str | None = None
    evidence_uri: str | None = None
    notes: str | None = None

    @classmethod
    def from_dict(cls, value: dict[str, Any] | None) -> "Rights":
        value = value or {}
        status = str(value.get("status") or "unknown")
        if status not in RIGHTS_STATES:
            raise ValueError(f"rights.status must be one of {sorted(RIGHTS_STATES)}")
        if status == "verified" and not value.get("license"):
            raise ValueError("verified rights require a license identifier")
        return cls(
            status=cast(Literal["verified", "unknown", "restricted"], status),
            license=str(value["license"]).strip() if value.get("license") else None,
            evidence_uri=(
                str(value["evidence_uri"]).strip()
                if value.get("evidence_uri")
                else None
            ),
            notes=str(value["notes"]).strip() if value.get("notes") else None,
        )


@dataclass(frozen=True)
class SourceCandidate:
    uri: str
    source_kind: str = "auto"
    payload_type: str = "auto"
    group_key: str | None = None
    rights: Rights = field(default_factory=Rights)
    selection_reason: str = ""
    options: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "SourceCandidate":
        uri = require_string(value.get("uri"), "sources[].uri")
        source_kind = str(value.get("source_kind") or "auto")
        payload_type = str(value.get("payload_type") or "auto")
        if not re.fullmatch(r"[a-z][a-z0-9_-]*", source_kind):
            raise ValueError(f"invalid source_kind: {source_kind}")
        if payload_type not in PAYLOAD_TYPES:
            raise ValueError(f"unsupported payload_type: {payload_type}")
        return cls(
            uri=uri,
            source_kind=source_kind,
            payload_type=payload_type,
            group_key=str(value["group_key"]) if value.get("group_key") else None,
            rights=Rights.from_dict(value.get("rights")),
            selection_reason=str(value.get("selection_reason") or "").strip(),
            options=dict(value.get("options") or {}),
        )


@dataclass(frozen=True)
class ResearchEvidence:
    query: str
    source_uri: str
    claims: tuple[str, ...]
    selection_reason: str
    discovered_at: str = field(default_factory=utc_now)
    rights_evidence_uri: str | None = None
    risk_flags: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ResearchEvidence":
        claims = value.get("claims") or []
        if not isinstance(claims, list) or not all(isinstance(x, str) for x in claims):
            raise ValueError("claims must be a list of strings")
        return cls(
            query=require_string(value.get("query"), "evidence.query"),
            source_uri=require_string(value.get("source_uri"), "evidence.source_uri"),
            claims=tuple(item.strip() for item in claims if item.strip()),
            selection_reason=require_string(
                value.get("selection_reason"), "evidence.selection_reason"
            ),
            discovered_at=str(value.get("discovered_at") or utc_now()),
            rights_evidence_uri=(
                str(value["rights_evidence_uri"])
                if value.get("rights_evidence_uri")
                else None
            ),
            risk_flags=tuple(str(item) for item in value.get("risk_flags") or []),
            metadata=dict(value.get("metadata") or {}),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SplitPolicy:
    strategy: str = "group_hash"
    seed: str = "dataset-factory-v1"
    train_bps: int = 9_800
    validation_bps: int = 100
    test_bps: int = 100
    time_field: str = "available_at"
    validation_after: str | None = None
    test_after: str | None = None

    @classmethod
    def from_dict(cls, value: dict[str, Any] | None) -> "SplitPolicy":
        value = value or {}
        policy = cls(
            strategy=str(value.get("strategy") or "group_hash"),
            seed=str(value.get("seed") or "dataset-factory-v1"),
            train_bps=int(value.get("train_bps", 9_800)),
            validation_bps=int(value.get("validation_bps", 100)),
            test_bps=int(value.get("test_bps", 100)),
            time_field=str(value.get("time_field") or "available_at"),
            validation_after=value.get("validation_after"),
            test_after=value.get("test_after"),
        )
        if policy.strategy not in SPLIT_STRATEGIES:
            raise ValueError(f"unsupported split strategy: {policy.strategy}")
        if policy.train_bps + policy.validation_bps + policy.test_bps != 10_000:
            raise ValueError("split basis points must total 10000")
        if policy.strategy == "temporal" and not (
            policy.validation_after and policy.test_after
        ):
            raise ValueError("temporal splits require validation_after and test_after")
        return policy


@dataclass(frozen=True)
class SFTPolicy:
    recipes: tuple[str, ...] = ("existing_labels", "deterministic_pair")
    allow_synthetic: bool = True
    max_combined_bytes: int = 65_536
    derivative_views: tuple[str, ...] = ("full", "focused")
    focused_context_lines: int = 8
    max_capability_examples_per_group: int = 16
    write_chatml: bool = True
    copy_heavy_threshold: float = 0.25

    @classmethod
    def from_dict(cls, value: dict[str, Any] | None) -> "SFTPolicy":
        value = value or {}
        recipes = tuple(
            str(item)
            for item in value.get(
                "recipes", ["existing_labels", "deterministic_pair"]
            )
        )
        unknown = set(recipes) - SFT_RECIPES
        if unknown:
            raise ValueError(f"unsupported SFT recipes: {sorted(unknown)}")
        maximum = int(value.get("max_combined_bytes", 65_536))
        if maximum <= 0:
            raise ValueError("SFT max_combined_bytes must be positive")
        derivative_views = tuple(
            str(item)
            for item in value.get(
                "derivative_views", ["full", "focused"]
            )
        )
        unknown_views = set(derivative_views) - {"full", "focused", "capability"}
        if unknown_views:
            raise ValueError(f"unsupported derivative views: {sorted(unknown_views)}")
        focused_context_lines = int(value.get("focused_context_lines", 8))
        if focused_context_lines < 0:
            raise ValueError("SFT focused_context_lines cannot be negative")
        capability_limit = int(
            value.get("max_capability_examples_per_group", 16)
        )
        if capability_limit < 0:
            raise ValueError("SFT max_capability_examples_per_group cannot be negative")
        copy_heavy_threshold = float(value.get("copy_heavy_threshold", 0.25))
        if not 0 <= copy_heavy_threshold <= 1:
            raise ValueError("SFT copy_heavy_threshold must be between 0 and 1")
        return cls(
            recipes=recipes,
            allow_synthetic=bool(value.get("allow_synthetic", True)),
            max_combined_bytes=maximum,
            derivative_views=derivative_views,
            focused_context_lines=focused_context_lines,
            max_capability_examples_per_group=capability_limit,
            write_chatml=bool(value.get("write_chatml", True)),
            copy_heavy_threshold=copy_heavy_threshold,
        )

@dataclass(frozen=True)
class ResourceBudget:
    minimum_free_gib: float | None = None
    maximum_scratch_gib: float | None = None
    network_workers: int = 8
    cpu_workers: int = 4
    acquire_workers: int = 1
    normalize_workers: int = 1

    @classmethod
    def from_dict(cls, value: dict[str, Any] | None) -> "ResourceBudget":
        value = value or {}
        budget = cls(
            minimum_free_gib=(
                float(value["minimum_free_gib"])
                if value.get("minimum_free_gib") is not None
                else None
            ),
            maximum_scratch_gib=(
                float(value["maximum_scratch_gib"])
                if value.get("maximum_scratch_gib") is not None
                else None
            ),
            network_workers=max(1, int(value.get("network_workers", 8))),
            cpu_workers=max(1, int(value.get("cpu_workers", 4))),
            acquire_workers=min(8, max(1, int(value.get("acquire_workers", 1)))),
            normalize_workers=min(16, max(1, int(value.get("normalize_workers", 1)))),
        )
        if budget.minimum_free_gib is not None and budget.minimum_free_gib < 0:
            raise ValueError("minimum_free_gib cannot be negative")
        if budget.maximum_scratch_gib is not None and budget.maximum_scratch_gib <= 0:
            raise ValueError("maximum_scratch_gib must be positive")
        return budget


@dataclass(frozen=True)
class DatasetSpec:
    name: str
    question: str
    intended_uses: tuple[str, ...]
    sources: tuple[SourceCandidate, ...]
    as_of: str
    split: SplitPolicy = field(default_factory=SplitPolicy)
    sft: SFTPolicy = field(default_factory=SFTPolicy)
    budget: ResourceBudget = field(default_factory=ResourceBudget)
    publication_target: str = "private"
    metadata: dict[str, Any] = field(default_factory=dict)
    spec_version: int = 1

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "DatasetSpec":
        uses = value.get("intended_uses") or []
        if not isinstance(uses, list) or not uses:
            raise ValueError("intended_uses must be a non-empty list")
        sources = value.get("sources") or []
        if not isinstance(sources, list) or not sources:
            raise ValueError("sources must be a non-empty list")
        target = str(value.get("publication_target") or "private")
        if target not in {"private", "public"}:
            raise ValueError("publication_target must be private or public")
        spec_version = int(value.get("spec_version", 1))
        metadata = dict(value.get("metadata") or {})
        if spec_version >= 2:
            design = metadata.get("dataset_design")
            if not isinstance(design, dict):
                raise ValueError("spec_version 2 requires metadata.dataset_design")
            require_string(design.get("unit_of_observation"), "metadata.dataset_design.unit_of_observation")
            for field_name in (
                "intended_model_behaviors",
                "target_record_types",
                "coverage_dimensions",
                "quality_targets",
                "held_out_evaluations",
                "known_gaps",
            ):
                items = design.get(field_name)
                if not isinstance(items, list) or not items or not all(
                    isinstance(item, str) and item.strip() for item in items
                ):
                    raise ValueError(
                        f"metadata.dataset_design.{field_name} must be a non-empty list of strings"
                    )
        return cls(
            name=slugify(require_string(value.get("name"), "name")),
            question=require_string(value.get("question"), "question"),
            intended_uses=tuple(require_string(item, "intended_uses[]") for item in uses),
            sources=tuple(SourceCandidate.from_dict(item) for item in sources),
            as_of=require_string(value.get("as_of"), "as_of"),
            split=SplitPolicy.from_dict(value.get("split")),
            sft=SFTPolicy.from_dict(value.get("sft")),
            budget=ResourceBudget.from_dict(value.get("budget")),
            publication_target=target,
            metadata=metadata,
            spec_version=spec_version,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def sha256(self) -> str:
        return object_sha256(self.to_dict())
