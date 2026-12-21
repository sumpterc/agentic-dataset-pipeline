#!/usr/bin/env python3
"""Harvest OpenAlex enrichment for arXiv papers (citations + license + venue).

Usage:
  harvest_openalex.py <ids-file> <out-jsonl> [--workers N] [--delay S]

ids-file: one base arXiv id per line. Output is append-only JSONL, one row
per paper, resumable (already-fetched ids are skipped). Polite pool:
identifies with a mailto parameter.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

MAILTO = "cartersumpter@gmail.com"


def fetch_one(paper_id: str, timeout: int = 30) -> dict:
    url = (
        f"https://api.openalex.org/works/https://arxiv.org/abs/{paper_id}"
        f"?mailto={urllib.parse.quote(MAILTO)}"
    )
    req = urllib.request.Request(
        url,
        headers={"User-Agent": f"dataset-factory-enrichment (mailto:{MAILTO})"},
    )
    last_error: Exception | None = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                data = json.loads(response.read().decode("utf-8", "replace"))
            primary = data.get("primary_location") or {}
            best = data.get("best_oa_location") or {}
            return {
                "id": paper_id,
                "openalex_id": data.get("id"),
                "cited_by_count": data.get("cited_by_count"),
                "license": (best.get("license") or primary.get("license")),
                "license_primary": primary.get("license"),
                "venue": (primary.get("source") or {}).get("display_name"),
                "type": data.get("type"),
                "publication_date": data.get("publication_date"),
                "is_oa": (data.get("open_access") or {}).get("is_oa"),
                "http_status": 200,
                "fetched_at": datetime.now(timezone.utc).isoformat(),
            }
        except urllib.error.HTTPError as error:
            if error.code in {404, 410}:
                return {
                    "id": paper_id,
                    "http_status": error.code,
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                }
            if error.code >= 500 or error.code == 429:
                last_error = error
            else:
                raise
        except (urllib.error.URLError, TimeoutError) as error:
            last_error = error
        if attempt < 3:
            time.sleep(10 * (attempt + 1))
    assert last_error is not None
    raise last_error


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("ids_file")
    parser.add_argument("out_jsonl")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--delay", type=float, default=1.0)
    args = parser.parse_args()

    ids = [line.strip() for line in Path(args.ids_file).read_text().splitlines() if line.strip()]
    out_path = Path(args.out_jsonl)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    done: set[str] = set()
    if out_path.is_file():
        for line in out_path.read_text().splitlines():
            if line.strip():
                done.add(json.loads(line)["id"])
    pending = [paper_id for paper_id in ids if paper_id not in done]
    print(f"{len(ids)} ids, {len(done)} already fetched, {len(pending)} pending")

    write_lock = threading.Lock()
    completed = 0
    failed: list[str] = []

    def worker(paper_id: str) -> dict:
        time.sleep(args.delay)
        return fetch_one(paper_id)

    with out_path.open("a", encoding="utf-8") as handle:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(worker, paper_id): paper_id for paper_id in pending}
            for future in as_completed(futures):
                paper_id = futures[future]
                try:
                    row = future.result()
                except Exception as error:  # noqa: BLE001 - record and continue
                    failed.append(paper_id)
                    row = {
                        "id": paper_id,
                        "error": f"{type(error).__name__}: {error}",
                        "fetched_at": datetime.now(timezone.utc).isoformat(),
                    }
                with write_lock:
                    handle.write(json.dumps(row) + "\n")
                    handle.flush()
                    completed += 1
                    if completed % 500 == 0:
                        print(f"  {completed}/{len(pending)} fetched")
    print(f"done: {completed} fetched, {len(failed)} failed -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
