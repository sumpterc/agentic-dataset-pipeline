from __future__ import annotations

from importlib.metadata import entry_points
from typing import Any

from .contracts import CandidateOracle, DuplicateClusterer, SourceAdapter, Transformer, Validator


def _instances(group: str) -> list[Any]:
    instances = []
    for entry in sorted(entry_points(group=group), key=lambda item: item.name):
        loaded = entry.load()
        instances.append(loaded() if isinstance(loaded, type) else loaded)
    return instances


def source_adapters() -> list[SourceAdapter]:
    """Load trusted installed plugins from the dataset_factory.adapters entry-point group."""
    return _instances("dataset_factory.adapters")


def validators() -> list[Validator]:
    """Load deterministic validators from the dataset_factory.validators entry-point group."""
    return _instances("dataset_factory.validators")


def transformers() -> list[Transformer]:
    """Load deterministic, raw-preserving record transformers."""
    return _instances("dataset_factory.transformers")


def duplicate_clusterers() -> list[DuplicateClusterer]:
    """Load deterministic near-duplicate clusterers."""
    return _instances("dataset_factory.duplicate_clusterers")


def candidate_oracles() -> list[CandidateOracle]:
    """Load deterministic verifiers for skill-proposed training claims."""
    return _instances("dataset_factory.candidate_oracles")
