#!/usr/bin/env python3
"""Quality filter for RAG reference material (paper-level verdicts).

Inputs (all read-only):
  --audit      audit-stage records.parquet for a batch
  --r12-run    round-12 run dir (metadata feeds for abstracts/venue signals)
  --openalex   optional enrichment JSONL (harvest_openalex.py output)
  --licenses   optional enrichment JSONL (harvest_licenses.py output)
  --out        output JSONL, one row per paper

Verdict logic (evidence-based, from batch-0 reading audits):
  - Venue acceptance and citations are boosts, never gates: most good
    papers have neither (recency + unreviewed preprints).
  - Topic fit (abstract/title keyword score) is the main separator:
    keyword-feed drift pulls in good-but-off-topic papers.
  - Truncation (extracted pages < payload page_count) and total loss
    (no paginated records) are extraction defects, not paper quality.
  - Page-level junk is flagged per page, not per paper.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

import pyarrow.parquet as pq

NS = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}

POSITIVE_TERMS = [
    "kernel", "cuda", "inference", "serving", "quantization", "quantized",
    "lora", "fine-tun", "fine tun", "transformer", "gpu", "attention",
    "kv cache", "decoding", "batching", "triton", "flash", "mixture of experts",
    "moe", "speculative", "pretrain", "pre-trained", "post-train", "posttrain",
    "alignment", "rlhf", "distillation", "pruning", "compression", "embedding",
    "vector", "accelerat", "throughput", "latency", "memory", "tensor", "neural",
    "language model", "llm", "rag", "retrieval", "multimodal", "instruction tuning",
    "vision-language", "vlm", "lmm",
]

# LLM-specific terms: at least one must appear for a paper to count as on-topic.
# Generic terms (neural, tensor, kernel, attention, ...) only support a hit.
STRONG_TERMS = [
    "llm", "language model", "large language", "gpt", "llama", "qwen", "mistral",
    "gemma", "bert", "roberta", "t5", "transformer", "kv cache", "speculative",
    "dpo", "grpo", "rlhf", "quantization", "quantized", "fine-tun", "pretrain",
    "pre-trained", "post-train", "posttrain", "rag", "retrieval", "multimodal",
    "vision-language", "vlm", "lmm", "triton", "cuda", "inference",
    "mixture of experts", "moe", "unlearning", "model merging", "model editing",
    "interpretability", "probing", "vllm", "sglang", "tensorrt",
    "flash-attention", "flashattention", "causal language", "instruction tuning",
]
# Terms that only count as positive when an LLM-backbone term is also present
# (LoRA/LoRa homonym: radio papers and non-LLM PEFT dominate otherwise).
BACKBONE_TERMS = [
    "llm", "language model", "gpt", "llama", "qwen", "mistral", "gemma", "bert",
    "roberta", "t5", "transformer", "decoder", "multimodal", "vlm", "lmm",
    "vision-language", "causal language",
]
# Terms that only ever support a strong hit.
WEAK_TERMS = [
    "kernel", "serving", "gpu", "attention", "decoding", "batching", "flash",
    "alignment", "distillation", "pruning", "compression", "embedding", "vector",
    "accelerat", "throughput", "latency", "memory", "tensor", "neural", "lora",
]
NEGATIVE_TERMS = [
    "mesh", "glyph", "ancient greek", "philolog", "medical imaging",
    "histology", "papyri", "handwriting", "cartoon", "3d rendering",
    "texture synthesis", "protein folding", "crystallography",
    "long range", "lorawan", "spreading factor", "radio", "wireless",
    "sensor network", "gateway",
]

VENUE_PATTERNS = [
    "NeurIPS", "ICML", "ICLR", "ACL", "EMNLP", "NAACL", "CVPR", "ICCV",
    "ECCV", "AAAI", "COLM", "TMLR", "MLSys", "OSDI", "ASPLOS", "MICRO",
    "HPCA", "ISCA", "AISTATS", "KDD", "WWW", "VLDB", "USENIX", "SOSP",
    "EuroSys", "NSDI", "SIGCOMM", "IJCAI", "WACV",
]
STRICT_MARKERS = ["accepted", "to appear", "camera-ready", "camera ready"]


def load_metadata(r12_run: Path) -> dict[str, dict]:
    acquire = r12_run / "artifacts" / "acquire"
    meta: dict[str, dict] = {}
    for line in (acquire / "objects.jsonl").read_text().splitlines():
        row = json.loads(line)
        blob = acquire / row["blob"]
        if not blob.is_file():
            continue
        try:
            root = ET.fromstring(blob.read_text(encoding="utf-8", errors="replace"))
        except ET.ParseError:
            continue
        for entry in root.findall("a:entry", NS):
            match = re.search(r"arxiv\.org/abs/(.+)$", (entry.findtext("a:id", "", NS) or "").strip())
            if not match:
                continue
            base_id = re.sub(r"v\d+$", "", match.group(1))
            if base_id in meta:
                continue
            meta[base_id] = {
                "title": re.sub(r"\s+", " ", entry.findtext("a:title", "", NS)).strip(),
                "abstract": re.sub(r"\s+", " ", entry.findtext("a:summary", "", NS)).strip(),
                "comment": entry.findtext("x:comment", "", NS) or "",
                "journal_ref": entry.findtext("x:journal_ref", "", NS) or "",
                "published": (entry.findtext("a:published", "", NS) or "").strip(),
            }
    return meta


def load_sidecar(path: str | None, key: str = "id") -> dict[str, dict]:
    if not path or not Path(path).is_file():
        return {}
    return {json.loads(line)[key]: json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()}


def venue_signal(meta: dict) -> tuple[bool, bool, str | None]:
    text = f"{meta.get('comment', '')} {meta.get('journal_ref', '')}"
    has_venue = any(
        re.search(rf"(?<!\w){re.escape(v)}(?!\w)", text, re.IGNORECASE) for v in VENUE_PATTERNS
    )
    strict = any(marker in text.lower() for marker in STRICT_MARKERS)
    found = next((v for v in VENUE_PATTERNS if re.search(rf"(?<!\w){re.escape(v)}(?!\w)", text, re.IGNORECASE)), None)
    return has_venue, strict, found


def topic_score(title: str, abstract: str) -> tuple[int, int, int]:
    """Return (strong_hits, weak_hits, negative_hits) for title+abstract.

    'lora' counts as strong only when an LLM-backbone term is also present;
    otherwise it is a weak hit (LoRa radio / non-LLM PEFT homonyms).
    """
    text = f"{title} {abstract}".lower()
    strong = sum(1 for term in STRONG_TERMS if term in text)
    weak = sum(1 for term in WEAK_TERMS if term in text)
    if "lora" in text and any(term in text for term in BACKBONE_TERMS):
        strong += 1
        weak -= 1  # counted above in WEAK_TERMS; promote it
    neg = sum(1 for term in NEGATIVE_TERMS if term in text)
    return strong, weak, neg


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--audit", required=True)
    parser.add_argument("--r12-run", required=True)
    parser.add_argument("--openalex", default=None)
    parser.add_argument("--licenses", default=None)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    meta = load_metadata(Path(args.r12_run))
    openalex = load_sidecar(args.openalex)
    licenses = load_sidecar(args.licenses)

    by_paper: dict[str, list[dict]] = defaultdict(list)
    for row in pq.read_table(args.audit).to_pylist():
        by_paper[row["source_uri"].rsplit("/", 1)[-1]].append(row)

    verdicts = Counter()
    with Path(args.out).open("w", encoding="utf-8") as out:
        for paper_id in sorted(by_paper):
            rows = by_paper[paper_id]
            paged = [r for r in rows if "#page=" in r["path"]]
            page_counts = [json.loads(r["payload_json"]).get("page_count") for r in paged]
            true_pages = max((c for c in page_counts if c), default=None)
            total_chars = sum(len(r.get("content") or "") for r in rows)
            junk_pages = sum(1 for r in rows if 0 < len(r.get("content") or "") < 100)
            outlier_pages = sum(1 for r in rows if len(r.get("content") or "") > 10000)
            latexit_pages = sum(1 for r in rows if "<latexit" in (r.get("content") or ""))
            error_rows = sum(1 for r in rows if r.get("extraction_errors"))
            truncated = bool(true_pages) and len(paged) < true_pages
            total_loss = not paged

            m = meta.get(paper_id, {})
            has_venue, strict, venue = venue_signal(m)
            strong, weak, neg = topic_score(m.get("title", ""), m.get("abstract", ""))
            total_hits = strong + weak
            topic_fit = strong >= 1 and total_hits >= 2 and total_hits > neg

            oa = openalex.get(paper_id, {})
            citations = oa.get("cited_by_count")
            lic = (licenses.get(paper_id, {}) or {}).get("license_code") or oa.get("license")

            reasons: list[str] = []
            if total_loss:
                verdict = "drop"
                reasons.append("total-loss: no paginated records")
            elif truncated:
                verdict = "borderline"
                reasons.append(f"truncated: {len(paged)} of {true_pages} pages extracted")
            elif not topic_fit:
                verdict = "drop"
                reasons.append(f"topic-fit: {strong} strong / {weak} weak / {neg} negative abstract hits")
            elif total_chars < 5000 and len(rows) <= 4 and not (has_venue and strict):
                verdict = "borderline"
                reasons.append("thin: few pages and low total text")
            else:
                verdict = "keep"
                if has_venue and strict:
                    reasons.append(f"venue-accepted: {venue}")
                if citations is not None and citations >= 10:
                    reasons.append(f"cited: {citations}")
                if not reasons:
                    reasons.append("topic fit + extraction health")

            verdicts[verdict] += 1
            out.write(
                json.dumps(
                    {
                        "id": paper_id,
                        "verdict": verdict,
                        "reasons": reasons,
                        "pages_extracted": len(paged),
                        "pages_true": true_pages,
                        "total_chars": total_chars,
                        "junk_pages": junk_pages,
                        "outlier_pages": outlier_pages,
                        "latexit_pages": latexit_pages,
                        "error_rows": error_rows,
                        "venue": venue,
                        "venue_strict": strict,
                        "topic_positive_hits": total_hits,
                        "topic_strong_hits": strong,
                        "topic_negative_hits": neg,
                        "citations": citations,
                        "license": lic,
                        "group_key": rows[0].get("group_key"),
                    }
                )
                + "\n"
            )
    print(f"verdicts: {dict(verdicts)} -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
