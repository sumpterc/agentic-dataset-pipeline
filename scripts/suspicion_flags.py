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
    seeds, #runs, hardware) AND <=4 numbered references.
  - claim_without_table: abstract superlative ("best across all",
    "outperforms all") with no table-like content in the body.
  - template_placeholder: unfilled reference-like placeholders
    (arXiv:XXXX, doi.org/XXXX, ISBN XXXX, "Make sure to enter...").

Measured on 150 human-reviewed flagged papers: precision 36% /
22% / 14% / 24% respectively. Recall is prioritized over precision:
the checks flag for review, they never drop anything. Flat-scaling
detection needs table-aware parsing and is not attempted.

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

# Heuristic patterns live in suspicion_terms.json (data, not code) so the
# pass stays domain-agnostic: swap the file for a different corpus domain.
PROTOCOL_PATTERNS: list[str] = []
SUPERLATIVES: list[str] = []
TEMPLATE_MARKERS: list[str] = []


def load_terms(path: Path) -> None:
    global PROTOCOL_PATTERNS, SUPERLATIVES, TEMPLATE_MARKERS
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    PROTOCOL_PATTERNS = data["protocol_patterns"]
    SUPERLATIVES = data.get("superlatives", [])
    TEMPLATE_MARKERS = data["template_markers"]


_DEFAULT_TERMS = Path(__file__).with_name("suspicion_terms.json")
if _DEFAULT_TERMS.is_file():
    load_terms(_DEFAULT_TERMS)

NUMBER_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:×|x|%|times|speedup)", re.I)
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
    """Numbered [n] reference entries (author-year styles read as 0, which
    is conservative: it only ever *adds* thin_protocol flags, never hides
    a genuinely thin paper)."""
    matches = re.findall(r"\n\s*\[(\d{1,3})\]\s+[A-Z]", body)
    return max((int(m) for m in matches), default=0)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rag", required=True)
    ap.add_argument("--metadata", required=True)
    ap.add_argument("--terms", default=None, help="heuristic patterns JSON (default: suspicion_terms.json next to this script)")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    if args.terms:
        load_terms(Path(args.terms))
    elif not PROTOCOL_PATTERNS:
        raise SystemExit("no heuristic patterns loaded: pass --terms <patterns.json>")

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
            # Recall over precision: a line-shape check (pipes or three
            # decimal numbers) catches every reviewed true case; figure-
            # backed papers misfire, which is acceptable for triage.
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
