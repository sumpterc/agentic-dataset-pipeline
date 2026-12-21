#!/usr/bin/env bash
# Scan Dataset Factory raw blobs for malware with ClamAV.
# Usage: scan_blobs.sh <run-dir>
# Blobs are content-addressed files under artifacts/acquire/blobs/<xx>/<digest>.
set -uo pipefail
RUN_DIR="${1:?usage: scan_blobs.sh <run-dir>}"
BLOBS="$RUN_DIR/artifacts/acquire/blobs"
[ -d "$BLOBS" ] || BLOBS="$RUN_DIR/artifacts/.acquire.building/blobs"
REPORT="$RUN_DIR/artifacts/malware-scan-$(date -u +%Y%m%dT%H%M%SZ).txt"

if [ ! -d "$BLOBS" ]; then
  echo "no blobs directory yet: $BLOBS" >&2
  exit 2
fi

COUNT=$(find "$BLOBS" -type f | wc -l | tr -d ' ')
BYTES=$(du -sk "$BLOBS" | cut -f1)
echo "scanning $COUNT blobs (${BYTES} KiB) -> $REPORT"

clamscan \
  --infected \
  --no-summary \
  --recursive "$BLOBS" 2>/dev/null | grep "FOUND" > "$REPORT.detections" || true

DETECTIONS=$(grep -c ": " "$REPORT.detections" 2>/dev/null || true)
DETECTIONS=${DETECTIONS:-0}
{
  echo "malware scan $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "run_dir: $RUN_DIR"
  echo "blobs: $COUNT files, ${BYTES} KiB"
  echo "detections: $DETECTIONS"
  cat "$REPORT.detections"
} > "$REPORT"
rm -f "$REPORT.detections"

if [ "$DETECTIONS" -gt 0 ]; then
  echo "DETECTIONS FOUND - quarantine affected blobs:" >&2
  cat "$REPORT.detections" >&2
  exit 1
fi
echo "clean: no malware detected in $COUNT blobs"