"""Generic, deterministic dataset creation engine."""

from .models import DatasetSpec, ResearchEvidence, SourceCandidate
from .store import RunStore

__all__ = ["DatasetSpec", "ResearchEvidence", "RunStore", "SourceCandidate"]
__version__ = "0.2.0"
