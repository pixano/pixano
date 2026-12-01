# LeRobot import and video benchmark

This harness measures how Pixano imports a local LeRobot v3 recording, and how the result can be
annotated, for each way of storing video:

| Mode | What the import stores | Status |
|---|---|---|
| `extract` | every frame decoded, one JPEG row per frame in `sequence_frames` | the default today |
| `ref-embed` | one `videos` row per episode and camera, holding the whole shard | `frames: reference` today |
| `ref-uri` | one `videos` row per episode and camera, pointing into the shard by URI | `frames: reference`, `media: uri` today |
| `clip-blob-local`, `clip-blob-s3` | one MP4 clip per episode and camera, stream-copied, in a Lance Blob v2 column, on disk or on S3 | candidate, prototyped here |

The product's code is not changed: the importer that ships runs in the harness's process, and its
functions are timed from the outside (`baseline/instrument.py`). The candidate is a prototype that
lives here only.

Rules this measures against: `ARCH-12`, `ARCH-16`, `DATA-22`, `DATA-23`, `DATA-24` (`specs/`).

## Setup

The harness is its own uv project, so its tools stay out of the application's dependencies. It
needs `ffmpeg` and `ffprobe` (with `libx264` for the probe corpus).

```sh
cd benchmarks/lerobot_video
uv sync
```

Everything large goes to `~/pixano-bench.noindex` (or `PIXANO_BENCH_HOME`): corpora, datasets,
caches, runs. On macOS the `.noindex` suffix keeps Spotlight from indexing every file an import
writes. Exclude it from Time Machine too: `tmutil addexclusion ~/pixano-bench.noindex`.

## Corpora

A **derived corpus** cuts a one-episode recording into episodes that share their video shards, as
LeRobot v3 writes them. Only the Parquet metadata is rewritten; the shards are copied byte for
byte. The default cut of the 1879-frame bimanual sample gives six episodes, two of which start on
a frame that is not a keyframe.

```sh
uv run python -m lerobot_video_bench corpus derive \
  --source /path/to/bimanual --out ~/pixano-bench.noindex/corpora/bimanual-x1
uv run python -m lerobot_video_bench corpus derive --replicas 4 \
  --source /path/to/bimanual --out ~/pixano-bench.noindex/corpora/bimanual-x4
```

The source is checked against the recorder's manifests (`dorsal/manifests`) when present. The
corpus's `bench_corpus.json` lists every file with its sha256; its revision is a hash of that list
and names the corpus in every measurement. `corpus verify <path>` checks a corpus is intact.

The **probe corpus** has the same layout and encoding (H.264 baseline, GOP=2, faststart), but
every frame shows a barcode of its index and camera, so frame accuracy is checked exactly:

```sh
uv run python -m lerobot_video_bench corpus probe
uv run python -m lerobot_video_bench corpus probe --codec av1   # corpora/probe-av1
```

Two more corpora answer whether the scrubbing results hold beyond the sample as it is:

- **one long episode**: the whole 63 s recording, cut nowhere (`--boundaries 0,1879`);
- **AV1**, the codec LeRobot v3 writes by default: `corpus transcode` re-encodes every shard of the
  recording (`libsvtav1`, a keyframe every 2 frames, CRF 30, `yuv420p`, same frames and time
  base), and the copy is derived like the original. The recorder's manifests are left out, since
  they describe the original bytes.

```sh
uv run python -m lerobot_video_bench corpus derive --boundaries 0,1879 --name bimanual-long \
  --source /path/to/bimanual --out ~/pixano-bench.noindex/corpora/bimanual-long
uv run python -m lerobot_video_bench corpus transcode --codec av1 \
  --source /path/to/bimanual --out ~/pixano-bench.noindex/sources/bimanual-av1
uv run python -m lerobot_video_bench corpus derive --no-verify-source --name bimanual-av1 \
  --source ~/pixano-bench.noindex/sources/bimanual-av1 --out ~/pixano-bench.noindex/corpora/bimanual-av1-x1
```

## Import measurements

```sh
uv run python -m lerobot_video_bench import matrix \
  --corpus ~/pixano-bench.noindex/corpora/bimanual-x1 --repeats 5 --concurrency 1,2,4
```

The matrix runs one warm-up import per mode, then `repeats` rounds of every `(mode, K)`
configuration in a shuffled order, each import in its own process under `/usr/bin/time`. `K`
imports run side by side into one data directory. Each round also runs the shipped command,
`pixano data import`, uninstrumented, to measure what the instrumentation costs. The first import
of each mode is checked for accuracy; every dataset is deleted once measured (`--keep` keeps them).

What a run records, per import: wall and CPU time (with ffmpeg's as child processes), throughput
(camera frames per second, times real time, source MB/s), peak memory of the process tree (Python
and ffmpeg apart), bytes per table on disk and live, the ratio of stored bytes to the bytes of the
episode windows, and the time of each phase:

| Phase | What it covers |
|---|---|
| `decode.ffmpeg`, `probe.ffprobe` | the media tools, as child processes |
| `importer.extract_frames` | reading the JPEGs back and building the rows |
| `parquet.read_table[<caller>]` | Parquet reads, by the function that made them |
| `layout.parse` | parsing `meta/episodes` (its call count is a finding) |
| `media.resolve` | the bytes embed mode copies into a row |
| `engine.*` | buffering, validation, previews, finalize, promote |
| `lance.add_records`, `lance.scalar_indexes`, `lance.optimize[<table>]` | writes to Lance, and the bytes a compaction writes |

`phase.unexplained_share` is the share of the wall time no fine phase explains.

Before taking numbers to compare: plug the machine in, close what you can, and look at `env.json`
for the power state, the thermal state and the disks.

## The candidate

```sh
uv run python -m lerobot_video_bench s3 serve        # or point PIXANO_BENCH_S3_URL at another server
uv run python -m lerobot_video_bench candidate matrix \
  --corpus ~/pixano-bench.noindex/corpora/bimanual-x1 --targets local,s3 --parallel 1,4
```

`s3 serve` downloads a pinned RustFS release, checks it against the release's `SHA256SUMS`, and
runs it with its data in the working folder. The credentials are local defaults; set
`PIXANO_BENCH_S3_URL`, `_ACCESS_KEY`, `_SECRET_KEY` and `_REGION` to use another server.

The prototype (`candidate/`) reads the metadata and each data shard once, cuts every clip with a
stream copy, makes a 256-pixel poster per clip, and writes the clips to a Lance table whose `clip`
column is `lance.blob.v2` (Lance format 2.2), on disk or on S3. Its time series go to a second
table, one chunk per episode.

A stream copy can only start on a keyframe. By default (`keyframe-window`) a clip starts on the
last keyframe at or before the episode's first frame, and the row keeps the offset
(`offset_frames`, `from_timestamp`); the file has no edit list. `--strategy editlist` cuts on the
exact frame and lets the muxer hide the pre-roll behind an edit list instead. The first import of
each target is checked frame by frame against the source (`framemd5`).

After the rounds, `candidate/checks.py` measures what DATA-22 relies on, through a counting proxy
in front of the S3 server (`s3/traffic.py`): the bytes a metadata scan fetches, the bytes and
requests a random byte range costs, and the bytes a compaction writes, on the Lance that Pixano
bundles and on a recent one (in a separate environment, since a recent pylance cannot be installed
next to Pixano's lancedb).

## In the browser

```sh
uv run python -m lerobot_video_bench browser matrix \
  --corpus ~/pixano-bench.noindex/corpora/bimanual-x1 --rounds 3
```

The browser measurements need the legacy app built in this checkout (`pnpm -C ui install`, then
`pnpm -C ui/apps/pixano build`) and Google Chrome: Playwright drives the installed Chrome
(`channel="chrome"`), because its own Chromium has no H.264 decoder.

The matrix imports the corpus three times with the product (`extract`, `ref-embed`, `ref-uri`)
and twice with the candidate (disk and S3), uploads the shards to S3, and starts one server
(`server/app.py`): the very app `pixano server run` builds, plus a byte-range media route over
each store (`server/media.py`) and a player page (`server/static/player.html`). The product has
no route that serves a `Video` row, and its legacy app cannot play one, so the player stands in
for it: four `<video>` elements, measured with `requestVideoFrameCallback`. The same page also
shows the `extract` dataset's JPEG frames on four canvases, fetched through the product's own
route (`/sframes/batch`, 128 frames per request, as the legacy app reads them), so that JPEG and
MP4 are compared in one page, with one timeline and one rule for drags; the legacy app's numbers
are the experience of today, not the comparison.

Sessions run in a fresh Chrome profile against a freshly started server (cold), then again in the
same profile (warm), in a shuffled order:

| Session | What is measured |
|---|---|
| `legacy` | the served legacy app on the `extract` dataset: first frame, scrubs, steps (arrow keys), jumps (timeline ruler), playback, and a box drawn, saved (`Ctrl`/`Cmd`+`s`) and found again after a reload |
| `player:<source>` | the player on `jpeg` (the `extract` dataset's frames) and on video from `clip-local`, `clip-s3`, `shard-local`, `shard-s3`, `ref-embed`: first frame, scrubs, steps and jumps (the frame each camera presents is checked), playback (video), and a box saved through the product's REST routes onto the `ref-uri` dataset's video rows, then reloaded |

**Scrubs** (`browser/scrub.py`) are real mouse drags on the timeline, the question this benchmark
turns on: one move per 60 Hz tick, slow (one frame per tick) and fast (across the episode in a
second), forward and backward, and back and forth around the middle, right after an episode opens
and again. Both pages map x to a frame as the legacy timeline does, and ask for a frame once per
animation frame with the latest pointer position; a camera has one request in flight, and the
latest position wanted comes next. From the page's trace of pointer events and frames shown:
latency from asking for a frame to showing it, new frames per second, the longest time a camera
stays behind the cursor, how many frames it trails, and the time from the release to the right
frame. Only the harness's own pointer events count: one from the real mouse (a click ends a drag)
marks the scrub disturbed, and the tables leave it out. Do not touch the mouse during a run. Raw
traces are kept under `traces/`.

A stall is a rise of the playback lag (display time spent minus media time played) by more than
one frame. On the probe corpus, the barcode of the frame the browser shows is read back.

**Annotating every frame** (`browser annotate`, `browser/annotate.py`): through each source in
turn (by default the MP4 clips on disk, the JPEG frames and the clips on S3), one camera each, the
mouse draws a box on every frame of an episode, stepping with `ArrowRight`; the page attaches a box
to the frame its camera shows. Each frame's box has its own place in the image. The boxes are saved
as the legacy app saves (one request at a time) on the reference-mode dataset, the page is
reloaded, and every frame of every annotated camera is checked from every source: the camera shows
that frame, with that frame's box and no other. On a probe corpus the barcode of the image is read
too. The default episode starts between two keyframes.

```sh
uv run python -m lerobot_video_bench browser annotate --corpus ~/pixano-bench.noindex/corpora/bimanual-x1
```

**By hand** (`demo`): the corpus is prepared once (kept under `datasets/demo-<corpus>`) and served;
the command prints the pages to open, per episode: the player on every source (the timeline to
scrub, `←`/`→` to step, `Space` to play, the mouse to draw boxes, `s` to save) and the legacy app.

```sh
uv run python -m lerobot_video_bench demo --corpus ~/pixano-bench.noindex/corpora/bimanual-x1
```

`campaign.sh` runs the measurements the report reads, in about 45 minutes.

Under ingest, once per round: the legacy app and the S3 clips while `K` imports keep running into
another data directory, and the legacy app's saves while imports keep adding to the dataset it
annotates. Every request the server answers is logged to `server_requests.jsonl`.

## A run folder

```
runs/<run-id>/
  env.json            machine, disks, code and locks, tool versions, codecs, recorder
  corpus.json         the corpus manifest (without its file list)
  measurements.jsonl  one number per line: run, scenario, mode, corpus, repeat, concurrency,
                      metric, phase, value, unit, labels
  logs/               each import's output, /usr/bin/time, accuracy results
  traces/             the raw pointer and frame traces of every scrub (browser runs)
  summary.json        statistics per series (n, median, IQR, p95 with a bootstrap interval)
  summary.md          the tables
```

`report summarize <run-folder>` rebuilds both summaries from `measurements.jsonl`.

Runs are not committed here: they describe a lab's recordings and machines.

## Tests

```sh
uv run pytest
```

The tests build a small probe corpus at test time; they need ffmpeg with `libx264`.
