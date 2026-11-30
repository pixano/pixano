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

## A run folder

```
runs/<run-id>/
  env.json            machine, disks, code and locks, tool versions, codecs, recorder
  corpus.json         the corpus manifest (without its file list)
  measurements.jsonl  one number per line: run, scenario, mode, corpus, repeat, concurrency,
                      metric, phase, value, unit, labels
  logs/               each import's output, /usr/bin/time, accuracy results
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
