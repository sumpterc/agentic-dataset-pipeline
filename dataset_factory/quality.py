from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any

from .models import DatasetSpec


SENSITIVE_PATTERNS = {
    "private-key": re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"),
    "github-token": re.compile(r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    "aws-access-key": re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "slack-token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b"),
    "google-api-key": re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),
}
PROMPT_INJECTION_PATTERNS = (
    re.compile(r"(?i)ignore (?:all |any )?(?:previous|prior|above) instructions"),
    re.compile(r"(?i)(?:system|developer) prompt"),
    re.compile(r"(?i)reveal (?:your|the) (?:prompt|instructions|secrets)"),
)
GENERATED_PATTERNS = (
    re.compile(r"(?im)^\s*(?://|#|<!--).*generated.*do not edit"),
    re.compile(r"(?im)^\s*(?://|#).*auto-generated"),
)


def split_for_group(group: str, spec: DatasetSpec, available_at: str | None) -> tuple[str, int]:
    policy = spec.split
    if policy.strategy == "temporal":
        if not available_at:
            return "excluded", -1
        value = datetime.fromisoformat(available_at.replace("Z", "+00:00"))
        validation = datetime.fromisoformat(str(policy.validation_after).replace("Z", "+00:00"))
        test = datetime.fromisoformat(str(policy.test_after).replace("Z", "+00:00"))
        if value >= test:
            return "test", -1
        if value >= validation:
            return "validation", -1
        return "train", -1
    digest = hashlib.sha256(f"{policy.seed}:{group}".encode()).digest()
    bucket = int.from_bytes(digest[:8], "big") % 10_000
    if bucket < policy.validation_bps:
        return "validation", bucket
    if bucket < policy.validation_bps + policy.test_bps:
        return "test", bucket
    return "train", bucket


def classify_record(record: dict[str, Any], spec: DatasetSpec) -> dict[str, Any]:
    content = str(record.get("content") or "")
    payload = json.loads(record.get("payload_json") or "{}")
    searchable = content if content else json.dumps(payload, ensure_ascii=False)
    sensitive = [name for name, pattern in SENSITIVE_PATTERNS.items() if pattern.search(searchable)]
    injection = [f"prompt-injection-{index}" for index, pattern in enumerate(PROMPT_INJECTION_PATTERNS, 1) if pattern.search(searchable)]
    generated = [f"generated-{index}" for index, pattern in enumerate(GENERATED_PATTERNS, 1) if pattern.search(content[:16_384])]
    reasons: list[str] = []
    status = "eligible"
    if record.get("extraction_errors"):
        reasons.append("extraction-error")
        status = "excluded"
    elif sensitive:
        reasons.append("sensitive-pattern")
        status = "quarantine"
    elif generated:
        reasons.append("generated-content")
        status = "excluded"
    elif record.get("size_bytes", 0) == 0 and record.get("payload_type") != "table":
        reasons.append("empty-content")
        status = "excluded"
    if record.get("rights_status") != "verified":
        reasons.append(f"rights-{record.get('rights_status') or 'unknown'}")
        if status == "eligible":
            status = "quarantine"
    split, bucket = split_for_group(
        str(record.get("group_key") or record["record_id"]), spec, record.get("available_at")
    )
    if split == "excluded" and status == "eligible":
        status = "excluded"
        reasons.append("missing-temporal-key")
    return {
        **record,
        "status": status,
        "exclusion_reasons": sorted(set(reasons)),
        "sensitive_flags": sensitive,
        "untrusted_instruction_flags": injection,
        "generated_signals": generated,
        "split": split if status == "eligible" else "excluded",
        "split_bucket": bucket,
    }

