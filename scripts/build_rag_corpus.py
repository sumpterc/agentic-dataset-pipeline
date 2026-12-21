#!/usr/bin/env python3
"""Build a pruned, RAG-ready corpus from a batch's audit records + quality verdicts.

Paper-level: only verdict=keep papers enter the main corpus. verdict=borderline
papers go to a separate review set (recoverable, e.g. truncation). verdict=drop
papers (topic-fit failures, total-loss) are pruned entirely.

Page-level (applied to keep papers): drop pages that are near-empty (<100
chars), oversized (>10,000 chars), contain <latexit base64 math blobs, carry
extraction errors, or were excluded by the pipeline.

Usage:
    python scripts/build_rag_corpus.py \
        --records data/dataset_factory/runs/<RUN>/artifacts/audit/records.parquet \
        --quality data/dataset_factory/quality/batch0-quality.jsonl \
        --out data/dataset_factory/rag/batch0 \
        --label batch0
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

MIN_PAGE_CHARS = 100
MAX_PAGE_CHARS = 10_000
ARXIV_ID_RE = re.compile(r"arxiv\.org/pdf/([0-9]{4}\.[0-9]{4,5})(?:v\d+)?")


def arxiv_id(source_uri: str | None) -> str | None:
    if not source_uri:
        return None
    m = ARXIV_ID_RE.search(source_uri)
    return m.group(1) if m else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--records", required=True, help="audit records.parquet")
    ap.add_argument("--quality", required=True, help="quality verdicts jsonl")
    ap.add_argument("--out", required=True, help="output directory")
    ap.add_argument("--label", required=True, help="batch label, e.g. batch0")
    args = ap.parse_args()

    verdicts: dict[str, dict] = {}
    for line in Path(args.quality).read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            verdicts[row["id"]] = row

    table = pq.read_table(args.records)
    rows = table.to_pylist()

    kept: list[dict] = []
    review: list[dict] = []
    pruned_pages: Counter = Counter()
    pruned_papers: Counter = Counter()
    unmatched = 0

    for row in rows:
        pid = arxiv_id(row.get("source_uri"))
        if pid is None:
            pruned_pages["no_arxiv_id"] += 1
            continue
        verdict = verdicts.get(pid)
        if verdict is None:
            unmatched += 1
            pruned_pages["no_verdict"] += 1
            continue
        v = verdict["verdict"]
        if v == "drop":
            pruned_pages["paper_drop"] += 1
            continue
        if v == "borderline":
            row = {**row, "quality_verdict": "borderline"}
            review.append(row)
            continue
        # keep paper: apply page-level junk rules
        content = row.get("content") or ""
        if row.get("status") == "excluded":
            pruned_pages["pipeline_excluded"] += 1
            continue
        if row.get("extraction_errors"):
            pruned_pages["extraction_error"] += 1
            continue
        if "<latexit" in content:
            pruned_pages["latexit_blob"] += 1
            continue
        if len(content) < MIN_PAGE_CHARS:
            pruned_pages["near_empty"] += 1
            continue
        if len(content) > MAX_PAGE_CHARS:
            pruned_pages["oversized"] += 1
            continue
        row = {**row, "quality_verdict": "keep"}
        kept.append(row)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    def write_parquet(records: list[dict], name: str) -> None:
        if not records:
            Path(out / name).write_text("", encoding="utf-8")
            return
        pq.write_table(pa.Table.from_pylist(records), out / name)

    write_parquet(kept, f"{args.label}-rag.parquet")
    write_parquet(review, f"{args.label}-review.parquet")

    manifest = {
        "label": args.label,
        "records_in": len(rows),
        "papers_total": len(verdicts),
        "paper_verdicts": Counter(v["verdict"] for v in verdicts.values()),
        "kept_pages": len(kept),
        "kept_chars": sum(len(r.get("content") or "") for r in kept),
        "review_pages": len(review),
        "pruned_pages": dict(pruned_pages),
        "unmatched_records": unmatched,
        "rules": {
            "min_page_chars": MIN_PAGE_CHARS,
            "max_page_chars": MAX_PAGE_CHARS,
            "latexit": True,
            "extraction_errors": True,
            "pipeline_excluded": True,
        },
    }
    (out / f"{args.label}-manifest.json").write_text(
        json.dumps(manifest, indent=2, default=str) + "\n", encoding="utf-8"
    )
    print(json.dumps(manifest, indent=2, default=str))


if __name__ == "__main__":
    main()
