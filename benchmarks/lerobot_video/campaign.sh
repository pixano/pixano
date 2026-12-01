#!/usr/bin/env bash
# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================
#
# The whole campaign the PM-101 report reads, in one unattended run (about five hours).
#
# Run it plugged in, with the other applications closed, and do not touch the mouse or the keyboard
# until it ends: the browser sessions drive a visible Chrome window, and a real pointer event over it
# spoils a scrub (such a scrub is detected and left out, but it is lost).
#
# The corpora must exist first (see the README): bimanual-x1, bimanual-x4, bimanual-long,
# bimanual-av1-x1, probe and probe-av1 under $PIXANO_BENCH_HOME/corpora.
#
# Usage: ./campaign.sh [campaign-id] [part ...]
#   parts: browser (the scrubbing question, first), accuracy, imports; default: all three.

set -euo pipefail
cd "$(dirname "$0")"

HOME_DIR="${PIXANO_BENCH_HOME:-$HOME/pixano-bench.noindex}"
CORPORA="$HOME_DIR/corpora"
ID="${1:-pm101-$(date -u +%Y%m%dT%H%MZ)}"
shift || true
PARTS=("${@:-browser accuracy imports}")
PARTS=(${PARTS[*]})
LOG="$HOME_DIR/runs/$ID.log"
mkdir -p "$HOME_DIR/runs"

if ! pmset -g batt | grep -q "AC Power"; then
  echo "The machine runs on battery: plug it in first." >&2
  exit 1
fi

# Keep the machine and its display awake, and the screen saver away, while the campaign runs.
caffeinate -dims -w $$ &
(while kill -0 $$ 2>/dev/null; do caffeinate -u -t 60; done) &

bench() {
  echo "=== $(date -u +%H:%M:%SZ) $*" | tee -a "$LOG"
  uv run python -m lerobot_video_bench "$@" >>"$LOG" 2>&1 || echo "!!! failed: $*" | tee -a "$LOG"
}

for part in "${PARTS[@]}"; do
  case "$part" in
    browser)
      # Every mode on the six-episode corpus: scrubs, seeks, playback, saves, and under ingest.
      bench browser matrix --corpus "$CORPORA/bimanual-x1" --rounds 3 --run-id "$ID-browser-x1"
      # One 63 s episode: what a long episode does to the JPEG prefetch and to video seeks.
      bench browser matrix --corpus "$CORPORA/bimanual-long" --rounds 3 --seeks 100 --plays 1 \
        --play-episodes 1 --saves 5 --under-ingest 0 --scrub-episodes 1 \
        --modes legacy,player:jpeg,player:clip-local,player:clip-s3 --run-id "$ID-browser-long"
      # AV1, LeRobot's default codec: the same scrubs on the same frames, re-encoded.
      bench browser matrix --corpus "$CORPORA/bimanual-av1-x1" --rounds 3 --saves 5 --under-ingest 0 \
        --modes player:jpeg,player:clip-local,player:clip-s3,player:shard-local --run-id "$ID-browser-av1"
      ;;
    accuracy)
      # Frame identity in the browser, read from the barcode of every frame checked.
      bench browser matrix --corpus "$CORPORA/probe" --rounds 1 --seeks 200 --saves 2 --under-ingest 0 \
        --run-id "$ID-accuracy-h264"
      bench browser matrix --corpus "$CORPORA/probe-av1" --rounds 1 --seeks 200 --saves 0 --under-ingest 0 \
        --modes player:jpeg,player:clip-local,player:shard-local --run-id "$ID-accuracy-av1"
      ;;
    imports)
      bench import matrix --corpus "$CORPORA/bimanual-x1" --repeats 5 --concurrency 1,2,4 --run-id "$ID-import-x1"
      bench import matrix --corpus "$CORPORA/bimanual-x4" --repeats 3 --concurrency 1,2 --run-id "$ID-import-x4"
      bench import matrix --corpus "$CORPORA/bimanual-av1-x1" --repeats 3 --concurrency 1 \
        --run-id "$ID-import-av1"
      bench candidate matrix --corpus "$CORPORA/bimanual-x1" --targets local,s3 --parallel 1,4 \
        --concurrency 1,2 --run-id "$ID-candidate-x1"
      ;;
    *)
      echo "unknown part: $part" >&2
      exit 2
      ;;
  esac
done

echo "=== $(date -u +%H:%M:%SZ) done: $ID" | tee -a "$LOG"
