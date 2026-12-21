#!/usr/bin/env bash
# Scan Dataset Factory raw blobs for malware with ClamAV.
# Usage: scan_blobs.sh <run-dir>
# Blobs are content-addressed files under artifacts/acquire/blobs/<xx>/<digest>.
# SCAN_WORKERS (default 4): clamscan is single-threaded; shard the <xx>
# subdirectories round-robin across workers for parallel scanning.
set -uo pipefail
RUN_DIR="${1:?usage: scan_blobs.sh <run-dir>}"
WORKERS="${SCAN_WORKERS:-4}"
BLOBS="$RUN_DIR/artifacts/acquire/blobs"
[ -d "$BLOBS" ] || BLOBS="$RUN_DIR/artifacts/.acquire.building/blobs"
REPORT="$RUN_DIR/artifacts/malware-scan-$(date -u +%Y%m%dT%H%M%SZ).txt"

if [ ! -d "$BLOBS" ]; then
  echo "no blobs directory yet: $BLOBS" >&2
  exit 2
fi

COUNT=$(find "$BLOBS" -type f | wc -l | tr -d ' ')
BYTES=$(du -sk "$BLOBS" | cut -f1)
echo "scanning $COUNT blobs (${BYTES} KiB) with $WORKERS workers -> $REPORT"

# Shard <xx> subdirectories round-robin into per-worker lists.
SHARD_DIR=$(mktemp -d)
trap 'rm -rf "$SHARD_DIR"' EXIT
i=0
for sub in "$BLOBS"/*/; do
  [ -d "$sub" ] || continue
  printf '%s\n' "${sub%/}" >> "$SHARD_DIR/worker-$((i % WORKERS)).txt"
  i=$((i + 1))
done

pids=()
for w in $(seq 0 $((WORKERS - 1))); do
  [ -s "$SHARD_DIR/worker-$w.txt" ] || continue
  while IFS= read -r d; do
    clamscan --infected --no-summary --recursive "$d" 2>/dev/null | grep "FOUND" || true
  done < "$SHARD_DIR/worker-$w.txt" > "$SHARD_DIR/detections-$w.txt" &
  pids+=($!)
done
for pid in "${pids[@]}"; do
  wait "$pid"
done

cat "$SHARD_DIR"/detections-*.txt > "$REPORT.detections" 2>/dev/null || true
DETECTIONS=$(grep -c ": " "$REPORT.detections" 2>/dev/null || true)
DETECTIONS=${DETECTIONS:-0}
{
  echo "malware scan $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "run_dir: $RUN_DIR"
  echo "blobs: $COUNT files, ${BYTES} KiB"
  echo "workers: $WORKERS"
  echo "detections: $DETECTIONS"
  cat "$REPORT.detections"
} > "$REPORT"

if [ "$DETECTIONS" -gt 0 ]; then
  echo "DETECTIONS FOUND:" >&2
  cat "$REPORT" >&2
  exit 1
fi
rm -f "$REPORT.detections"
echo "clean: no malware detected in $COUNT blobs"
