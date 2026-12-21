#!/usr/bin/env python3
"""Tally manual-audit results against the automated quality filter.

Joins data/dataset_factory/audit-results/{excerpt,fullread}/*.jsonl with the
quality verdicts and reports agreement: false-drop rate (human says on-topic,
filter said drop), false-keep rate (human says off-topic, filter said keep),
and quality distribution. Usage:
    python scripts/audit_tally.py --quality ... --results data/dataset_factory/audit-results
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quality", required=True)
    ap.add_argument("--results", required=True)
    args = ap.parse_args()

    verdicts = {json.loads(l)["id"]: json.loads(l) for l in Path(args.quality).read_text().splitlines() if l.strip()}

    rows: list[dict] = []
    for kind in ("excerpt", "fullread"):
        for f in sorted(Path(args.results, kind).glob("*.jsonl")):
            for line in f.read_text().splitlines():
                if line.strip():
                    rows.append({**json.loads(line), "_kind": kind, "_file": f.name})

    print(f"audit rows: {len(rows)} ({len(set(r['id'] for r in rows))} unique papers)")
    print("by kind:", Counter(r["_kind"] for r in rows))
    print("topic_fit:", Counter(r.get("topic_fit") for r in rows))
    print("quality:", Counter(r.get("quality") for r in rows))

    def cross(filter_verdict: str, human_topic: str) -> int:
        return sum(
            1 for r in rows
            if verdicts.get(r["id"], {}).get("verdict") == filter_verdict
            and r.get("topic_fit") == human_topic
        )

    print()
    print("filter=drop  & human topic_fit=yes (false drops):", cross("drop", "yes"))
    print("filter=drop  & human topic_fit=no  (correct drops):", cross("drop", "no"))
    print("filter=keep  & human topic_fit=no  (false keeps):", cross("keep", "no"))
    print("filter=keep  & human topic_fit=yes (correct keeps):", cross("keep", "yes"))
    print("filter=borderline audited:", sum(1 for r in rows if verdicts.get(r["id"], {}).get("verdict") == "borderline"))

    junky = [r for r in rows if r.get("quality") in ("junk", "suspicious", "unreadable")]
    print(f"\nquality-flagged papers: {len(junky)}")
    for r in junky[:20]:
        print(f"  {r['id']} [{r['_kind']}/{r['_file']}] filter={verdicts.get(r['id'], {}).get('verdict')} "
              f"topic={r.get('topic_fit')} quality={r.get('quality')} — {r.get('note', '')[:120]}")


if __name__ == "__main__":
    main()
