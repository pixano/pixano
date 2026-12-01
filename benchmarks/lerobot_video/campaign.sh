#!/usr/bin/env bash
# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================
#
# The runs the PM-101 report reads, in about 45 minutes. Two questions decide the switch from one
# JPEG per frame to MP4: does scrubbing stay smooth, and can every frame still be annotated? The
# import timings come last.
#
# Run it plugged in, and do not touch the mouse or the keyboard until it ends: the browser runs
# drive a visible Chrome window, and a real pointer event over it spoils a scrub (it is detected
# and left out, but lost).
#
# The corpora must exist first (see the README): bimanual-x1, bimanual-av1-x1, probe and probe-av1
# under $PIXANO_BENCH_HOME/corpora.
#
# Usage: ./campaign.sh [campaign-id] [part ...]
#   parts: annotate, scrub, imports; default: all three.

set -euo pipefail
cd "$(dirname "$0")"

HOME_DIR="${PIXANO_BENCH_HOME:-$HOME/pixano-bench.noindex}"
CORPORA="$HOME_DIR/corpora"
ID="${1:-pm101-$(date -u +%Y%m%dT%H%MZ)}"
shift || true
PARTS=("${@:-annotate scrub imports}")
PARTS=(${PARTS[*]})
LOG="$HOME_DIR/runs/$ID.log"
mkdir -p "$HOME_DIR/runs"

# Keep the machine and its display awake, and the screen saver away, while the campaign runs.
caffeinate -dims -w $$ &
(while kill -0 $$ 2>/dev/null; do caffeinate -u -t 60; done) &
pmset -g batt | head -1 | tee -a "$LOG"

bench() {
  echo "=== $(date -u +%H:%M:%SZ) $*" | tee -a "$LOG"
  uv run python -m lerobot_video_bench "$@" >>"$LOG" 2>&1 || echo "!!! failed: $*" | tee -a "$LOG"
}

for part in "${PARTS[@]}"; do
  case "$part" in
    annotate)
      # A box on every frame of an episode that starts between keyframes, drawn through MP4 and JPEG,
      # then found again on its frame from every source. The probes check the image by its barcode.
      bench browser annotate --corpus "$CORPORA/probe" --episode 2 --run-id "$ID-annotate-probe"
      bench browser annotate --corpus "$CORPORA/probe-av1" --episode 2 --sources clip-local,jpeg,shard-local \
        --run-id "$ID-annotate-probe-av1"
      bench browser annotate --corpus "$CORPORA/bimanual-x1" --episode 2 --run-id "$ID-annotate-x1"
      bench browser annotate --corpus "$CORPORA/bimanual-av1-x1" --episode 2 --sources clip-local,jpeg,shard-local \
        --run-id "$ID-annotate-av1"
      ;;
    scrub)
      # Scrubs, steps, jumps, playback and saves: the legacy app today, and JPEG against MP4 in one page.
      bench browser matrix --corpus "$CORPORA/bimanual-x1" --rounds 2 --seeks 100 --plays 1 --play-episodes 1 \
        --saves 5 --under-ingest 0 --modes legacy,player:jpeg,player:clip-local,player:clip-s3 \
        --run-id "$ID-scrub-x1"
      bench browser matrix --corpus "$CORPORA/bimanual-av1-x1" --rounds 1 --seeks 100 --plays 1 --play-episodes 1 \
        --saves 0 --under-ingest 0 --modes player:jpeg,player:clip-local --run-id "$ID-scrub-av1"
      ;;
    imports)
      bench import matrix --corpus "$CORPORA/bimanual-x1" --repeats 3 --concurrency 1,2 --run-id "$ID-import-x1"
      bench candidate matrix --corpus "$CORPORA/bimanual-x1" --targets local,s3 --parallel 4 --repeats 3 \
        --run-id "$ID-candidate-x1"
      ;;
    *)
      echo "unknown part: $part" >&2
      exit 2
      ;;
  esac
done

echo "=== $(date -u +%H:%M:%SZ) done: $ID" | tee -a "$LOG"
