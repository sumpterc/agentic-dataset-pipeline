#!/usr/bin/env python3
"""Generate the manual-audit work queue for batch 0.

Excerpt runs (abstract + first 2 pages): every keep and drop paper, weakest
first (drops, then keeps by ascending topic_positive_hits, then total_chars).
Full-read runs: all borderline papers + a stratified keep sample (thin,
no-signal, venue-strict, high-citation).

Usage:
    python scripts/make_audit_queue.py \
        --quality data/dataset_factory/quality/batch0-quality.jsonl \
        --out data/dataset_factory/audit-queue
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path


def chunked(items: list[str], n: int):
    for i in range(0, len(items), n):
        yield items[i : i + n]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quality", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--excerpt-size", type=int, default=20)
    ap.add_argument("--fullread-size", type=int, default=4)
    ap.add_argument("--sample-seed", type=int, default=42)
    args = ap.parse_args()

    rows = [json.loads(l) for l in Path(args.quality).read_text().splitlines() if l.strip()]
    by_verdict = {"keep": [], "drop": [], "borderline": []}
    for r in rows:
        by_verdict[r["verdict"]].append(r)

    # Excerpt queue: drops first, then keeps weakest-first.
    excerpt_ids = [r["id"] for r in by_verdict["drop"]]
    excerpt_ids += [
        r["id"]
        for r in sorted(
            by_verdict["keep"],
            key=lambda r: (r["topic_positive_hits"], r["total_chars"]),
        )
    ]

    # Full-read queue: all borderline + stratified keep sample.
    rng = random.Random(args.sample_seed)
    keeps = by_verdict["keep"]
    strata = {
        "thin": [r for r in keeps if (r["pages_true"] or 99) <= 6 or r["total_chars"] < 15000],
        "no-signal": [r for r in keeps if r["venue"] is None and r["citations"] is None],
        "venue-strict": [r for r in keeps if r["venue_strict"]],
        "high-citation": [r for r in keeps if (r["citations"] or 0) >= 50],
    }
    sample: list[str] = []
    for name, pool in strata.items():
        rng.shuffle(pool)
        take = pool[:40]
        sample += [r["id"] for r in take]
        print(f"sample stratum {name}: {len(take)} of {len(pool)}")
    fullread_ids = [r["id"] for r in by_verdict["borderline"]] + sample

    out = Path(args.out)
    for kind, ids, size in (
        ("excerpt", excerpt_ids, args.excerpt_size),
        ("fullread", fullread_ids, args.fullread_size),
    ):
        d = out / kind
        d.mkdir(parents=True, exist_ok=True)
        for i, chunk in enumerate(chunked(ids, size)):
            (d / f"run-{i:04d}.txt").write_text("\n".join(chunk) + "\n", encoding="utf-8")
        print(f"{kind}: {len(ids)} papers -> {len(list(chunked(ids, size)))} runs of <= {size}")


if __name__ == "__main__":
    main()
