#!/usr/bin/env python3
"""Suspicion-flag pass over a pruned RAG corpus (paper-level, flags only).

Designed from manual reading hunts: bogus papers are rare, but
"misleading-but-real" papers (corner cherry-picking, baseline drift,
flat timing artifacts, template leftovers) are common and invisible to
keyword filtering. This pass flags candidates for LLM/human review; it
never drops anything.

Checks:
  - abstract_number_unverified: a headline speedup/%/number in the
    abstract never reappears in the body beyond page 2.
  - thin_protocol: <2 protocol tokens (dataset N, split, rank/lr/epochs,
    seeds, #runs, hardware) AND <=4 references.
  - claim_without_table: abstract superlative ("best across all",
    "outperforms all") with no table-like content in the body.
  - template_placeholder: unfilled template debris (XXXX, VOL. XX,
    "Do, Not, Us, This", "Make sure to enter...").

Known gap: flat-scaling timing artifacts (e.g. a baseline whose runtime
does not grow with problem size) need table-aware parsing and are not
detected from raw extracted text.

Usage:
    python scripts/suspicion_flags.py \
        --rag data/dataset_factory/rag/batch0/batch0-rag.parquet \
        --metadata data/dataset_factory/audit-queue/batch0-metadata.json \
        --out data/dataset_factory/quality/batch0-suspicion.jsonl
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

import pyarrow.parquet as pq

NUMBER_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:×|x|%|times|speedup)", re.I)
BARE_NUMBER_RE = re.compile(r"\b(\d{2,4}(?:\.\d+)?)\b")
PROTOCOL_PATTERNS = [
    r"\b\d+\s*(?:train|training|val|valid|test)\b",
    r"\b\d+\s*(?:epochs?|iterations?|seeds?|runs?)\b",
    r"\b(?:rank|r)\s*[:=]?\s*\d+",
    r"\bl(?:r|earning rate)\s*[:=]?\s*[0-9.eE+-]+",
    r"\b(?:batch size|batch_size)\s*[:=]?\s*\d+",
    r"\b(?:RTX|A100|H100|V100|T4|Titan|Apple M\d|CPU|GPU)\b",
    r"\b\d+\s*(?:million|billion|M|B)\s*(?:parameters|params|samples|examples|tokens)\b",
    r"\b\d+/\d+\s*(?:train|test|split)\b",
    r"\b(?:train|test)\s*(?:set|split)\b",
]
SUPERLATIVES = [
    "best across all", "outperforms all", "state-of-the-art", "highest",
    "lowest", "superior to all", "best performance across",
]
TEMPLATE_MARKERS = [
    "xxxx", "vol. xx", "do, not, us, this", "make sure to enter",
    "conference'xx", "journal of latex class files", "vol. 14, no. 8",
    "conference 'xx'", "isbn 978-x", "doi 10.1145/nnn",
]
TABLE_LINE_RE = re.compile(r"\d+\s*\|\s*\d+|\d+\.\d+\s+\d+\.\d+\s+\d+\.\d+")


def abstract_claims(abstract: str) -> list[str]:
    return NUMBER_RE.findall(abstract)


def number_in_body(value: str, body: str) -> bool:
    # Accept the number or a close rounding (e.g. 150 vs 150.2).
    try:
        target = float(value)
    except ValueError:
        return value in body
    for found in re.findall(r"\d+(?:\.\d+)?", body):
        try:
            if abs(float(found) - target) <= max(0.05 * target, 0.5):
                return True
        except ValueError:
            continue
    return False


def protocol_token_count(body: str) -> int:
    return sum(1 for pat in PROTOCOL_PATTERNS if re.search(pat, body, re.I))


def count_references(body: str) -> int:
    # Heuristic: numbered reference list entries near the end.
    matches = re.findall(r"\n\s*\[(\d{1,3})\]\s+[A-Z]", body)
    return max((int(m) for m in matches), default=0)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rag", required=True)
    ap.add_argument("--metadata", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    meta = json.loads(Path(args.metadata).read_text())
    by_paper: dict[str, list[dict]] = {}
    for row in pq.read_table(args.rag).to_pylist():
        by_paper.setdefault(row["source_uri"].rsplit("/", 1)[-1], []).append(row)

    flag_counts: Counter = Counter()
    with Path(args.out).open("w", encoding="utf-8") as out:
        for pid, rows in sorted(by_paper.items()):
            pages = sorted(
                (r for r in rows if "#page=" in r["path"]),
                key=lambda r: int(r["path"].rsplit("=", 1)[-1]),
            )
            body = "\n".join(r.get("content") or "" for r in pages)
            intro = "\n".join(r.get("content") or "" for r in pages[:2])
            rest = "\n".join(r.get("content") or "" for r in pages[2:])
            abstract = meta.get(pid, {}).get("abstract", "")
            flags: list[dict] = []

            # 1. Abstract-number trace: headline numbers must reappear past page 2.
            for claim in abstract_claims(abstract):
                if not number_in_body(claim, rest):
                    flags.append({"flag": "abstract_number_unverified", "value": claim})
                    break

            # 2. Thin protocol: <2 protocol tokens and <=4 references.
            tokens = protocol_token_count(body)
            refs = count_references(body)
            if tokens < 2 and refs <= 4:
                flags.append(
                    {"flag": "thin_protocol", "protocol_tokens": tokens, "references": refs}
                )

            # 3. Superlative claim with no table-like content in the body.
            if any(s in abstract.lower() for s in SUPERLATIVES) and not any(
                TABLE_LINE_RE.search(line) for line in body.splitlines()
            ):
                flags.append({"flag": "claim_without_table"})

            # 4. Template placeholder debris.
            low = body.lower()
            for marker in TEMPLATE_MARKERS:
                if marker in low:
                    flags.append({"flag": "template_placeholder", "marker": marker})
                    break

            for f in flags:
                flag_counts[f["flag"]] += 1
            out.write(
                json.dumps(
                    {
                        "id": pid,
                        "pages": len(pages),
                        "flags": flags,
                    }
                )
                + "\n"
            )
    print(f"flagged papers: {sum(1 for _ in open(args.out))} -> {args.out}")
    print("flag counts:", dict(flag_counts.most_common()))


if __name__ == "__main__":
    main()
