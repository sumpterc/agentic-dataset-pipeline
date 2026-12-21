#!/usr/bin/env python3
"""Print full extracted text for audit subagents (all pages, in order).

Usage:
    python scripts/paper_text.py --ids-file queue.txt --metadata batch0-metadata.json \
        --records <batch audit records.parquet> [--max-pages 40]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pyarrow.parquet as pq


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids-file", required=True)
    ap.add_argument("--metadata", required=True)
    ap.add_argument("--records", required=True)
    ap.add_argument("--max-pages", type=int, default=40)
    args = ap.parse_args()

    ids = [l.strip() for l in Path(args.ids_file).read_text().splitlines() if l.strip()]
    meta = json.loads(Path(args.metadata).read_text())
    by_paper: dict[str, list[dict]] = {}
    for row in pq.read_table(args.records).to_pylist():
        pid = row["source_uri"].rsplit("/", 1)[-1]
        by_paper.setdefault(pid, []).append(row)

    for pid in ids:
        m = meta.get(pid, {})
        print(f"\n{'=' * 78}\nPAPER {pid}\nTITLE: {m.get('title', '(no metadata)')}\nABSTRACT: {m.get('abstract', '(no metadata)')}\n")
        rows = sorted(
            (r for r in by_paper.get(pid, []) if "#page=" in r["path"]),
            key=lambda r: int(r["path"].rsplit("=", 1)[-1]),
        )
        for r in rows[: args.max_pages]:
            print(f"--- page {r['path'].rsplit('=', 1)[-1]} ---\n{r.get('content') or ''}\n")
        if len(rows) > args.max_pages:
            print(f"[... truncated at {args.max_pages} of {len(rows)} pages ...]")


if __name__ == "__main__":
    main()
