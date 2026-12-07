# Running the stack by hand

The compose files are the convenient way to run the local stack; they are not the only one.
Every component is a plain process that reads its configuration from the environment, and
this page runs the four of them by hand — PostgreSQL, the inference server, `pixano-worker`
and the application — the way a deployment without Docker would. Nothing in the code assumes
a container: the same variables, the same behaviour.

The one idea to keep in mind is the **media root**. The worker hands the inference server
_paths_ to images, never bytes, so both must see the same storage, each under the root it
declares: `PIXANO_MEDIA_ROOT` for the worker, `PIXANO_INFERENCE_MEDIA_ROOTS` for the
inference. On one machine the two are simply the same directory.

All paths below are absolute; replace `/srv/pixano` with yours.

## 1. PostgreSQL

Any PostgreSQL 14 or later, with a database and a role that may create a schema and tables in it.

```sh
createdb pixano
export PIXANO_DATABASE_URL=postgresql://pixano:changeme@127.0.0.1:5432/pixano
uv run pixano init /srv/pixano/data
```

`pixano init` creates the tables of the application, or brings them to the version of this release.
Run it once at the install, and once at each upgrade, before the new application and the new worker
start. Run again, it changes nothing. It comes before the worker's first start: a database where a
worker already installed its queue is one that was in use, so its library is expected to be there
and is not created.

The worker installs the schema of the queue itself, on its first start. The application creates no
table: it can run with a role that only reads and writes rows.

Make the database in `UTF8`, the usual default. One in `SQL_ASCII` is refused, and one in another
encoding cannot hold every text.

A URL may name several hosts, tried in its order: the next one is tried too as soon as one fails or is
slow to answer. When some of them are standbys, add `target_session_attrs=read-write` to the URL, or
the application may be connected to one that it cannot write to.

Without `PIXANO_DATABASE_URL`, the application keeps its database in a SQLite file,
`<data_dir>/pixano.sqlite`, which `pixano init` creates. That is enough for everything but
the background jobs. The file must be on a local disk, and serves one application at a time. The user
who runs the application must have the right to write the file and the data directory, where SQLite
puts its journal: run `pixano init` as that user. Without that right, the application does not start.

## 2. The inference server

The server in `packages/pixano-inference`, its CLIP embedding, YOLO detection and SAM 2.1
segmentation plugins, and a model list, the one the demo uses on CPU. From the root of this
repository:

```sh
cd packages/pixano-inference
uv sync
# The SAM 2.1 and CLIP plugins and the YOLO example, from this folder; the sam-2 library, from
# GitHub at the commit their Dockerfile pins; Ultralytics at the version the compose pins; torch
# below 2.16, which removed the `torch.jit.script` that sam-2 calls. Into this folder's
# environment, named, since `uv pip` would otherwise take an activated one.
uv pip install --python .venv/bin/python \
  ./packages/pixano-inference-sam ./packages/pixano-inference-clip ./examples/yolo \
  "sam-2 @ git+https://github.com/facebookresearch/sam2.git@2b90b9f5ceec907a1c18123530e92e794ad901a4" \
  "ultralytics==8.4.160" "torch<2.16"
cd -

PIXANO_INFERENCE_MEDIA_ROOTS=/srv/pixano/data/media \
PIXANO_INFERENCE_WEIGHTS_DIR=/srv/pixano/inference-weights \
  uv run --directory packages/pixano-inference pixano-inference \
  --host 127.0.0.1 --port 7463 --config "$PWD/docker/inference/models.cpu.py"
```

`PIXANO_INFERENCE_MEDIA_ROOTS` is the directory under which the server accepts image paths;
`PIXANO_INFERENCE_WEIGHTS_DIR` a writable directory where YOLO keeps its weights. Wait for
`http://127.0.0.1:7463/health` to answer; the first start downloads the models. CLIP and the
SAM 2.1 tiny checkpoint, served for images and for videos, come from huggingface.co and are cached under
`HF_HOME`, `~/.cache/huggingface` unless set, not in `PIXANO_INFERENCE_WEIGHTS_DIR`. Set
`HF_HOME` to keep them next to YOLO's, as the container does.

The YOLO plugin runs Ultralytics, which is AGPL-3.0: a demonstration choice. Serve any other
detection model instead — nothing in Pixano names this one.

The list serves one tracking model, `sam2.1-tiny-video`, SAM 2.1 tiny's video predictor, which
the tracking job runs: it follows an object a person annotated on a frame to the video's end.
Tracking by detection, in the legacy video workspace, needs a detector that tracks, which the
list does not serve. The YOLO plugin brings one, `YOLOByteTrackModel` (pixano-inference's
`examples/yolo/config_tracking.py` shows its entry): add it to a copy of the list, with two more
CPUs than the eight below, or run the application against another inference server that serves
one. The application talks to one pixano-inference server at a time.

**The machine.** Each model runs one replica, for which Ray reserves CPUs out of those it
finds on the machine: two for CLIP, two for YOLO, two for each SAM 2.1 model — eight in all.
With fewer, the server refuses to start, every model included; `--no-strict-startup` starts it
anyway, with the models that fit: they are placed in list order, the SAM models last, so on six
or seven CPUs `sam2.1-tiny-video` is the one left out. The reservation is a count, not a pinning:
the worker, the application and PostgreSQL still run beside it on the same CPUs. Each SAM
replica holds about 1.5 GiB of memory, 2 GiB at peak, and takes 1.0 to 1.2 s per image on its
two CPUs, measured by hand on an 8-core M1 Pro; the same call takes about 6 s inside the
compose's Linux container on that machine, and 7 to 8 s there through the server (measured on
2026-10-09: 7 s for tiny, 7.8 s for SAM 2.1 small, which the list served then). Segmentation
jobs and the interactive smart-segment tool share the image replica, answering one call at a
time. The video replica takes 15 to 29 s a frame in the container, as the machine is loaded
(measured on 2026-11-05 and 06), so a tracking job sends a video sixteen frames at a time, four
to eight minutes a call. The list gives a tracking call half an hour, its wait behind the calls
queued before it on the replica included, where the server's default is ten minutes.

## 3. The worker

```sh
export PIXANO_DATABASE_URL=postgresql://pixano:changeme@127.0.0.1:5432/pixano
export PIXANO_INFERENCE_URL=http://127.0.0.1:7463
export PIXANO_LIBRARY_DIR=/srv/pixano/data/library
export PIXANO_MEDIA_ROOT=/srv/pixano/data/media
export PIXANO_INFERENCE_MEDIA_ROOT=/srv/pixano/data/media
# Stable across restarts, unique among live workers: it is how a restarted worker takes its
# own chunks back at once instead of waiting for their lease to expire.
export PIXANO_WORKER_ID=worker-1

uv run --directory packages/pixano-worker pixano-worker
```

Optional: `PIXANO_WORKER_CONCURRENCY` (chunks in flight, default 4),
`PIXANO_WORKER_CHUNK_TIMEOUT_S` (default 1800, for a chunk of one inference call; a chunk its
kind weighs as several calls gets that many times it), `PIXANO_WORKER_DEMO_KINDS=true` for the
`fake` and `label` kinds, `PIXANO_WORKER_HEARTBEAT` (the file the worker touches to say it is
alive, `/tmp/pixano-worker.heartbeat` by default).

The worker refuses to start against a queue schema of another version and says what to do;
there is no migration on purpose (see `docs/specs/backend-processing.md`, §5).

## 4. The application

A fresh clone has no interface until both frontends are built (Node 23 and pnpm 10.4.1; an
editable install skips the wheel's build hook):

```sh
pnpm -C ui install --frozen-lockfile
NODE_OPTIONS=--max-old-space-size=4096 pnpm -C ui/apps/pixano build
pnpm -C ui/apps/web build
```

```sh
export PIXANO_DATABASE_URL=postgresql://pixano:changeme@127.0.0.1:5432/pixano
export PIXANO_MEDIA_ROOT=/srv/pixano/data/media
# The Jobs panel lives in the new UI, which the app serves only when this is true.
export ACTIVATE_UI_V1_0=true

uv run pixano server run /srv/pixano/data --port 7492 --pixano-inference-url http://127.0.0.1:7463
```

The application refuses to start on a database that `pixano init` did not set up, or that is behind
this release, and says so. It gives the database and the storage 5 s to answer when it starts. After
that it is alive and not ready, and goes on once they answer. Until the database does, it touches
nothing in the library: every route of the API answers 503, the ones that read included, since the
application may still have to refuse the database.

A SQLite file that is replaced, or restored in place, while the application starts is checked again.
Do neither while the application runs: stop it first.

The first start creates the library, `/srv/pixano/data/library`, and records it in the database. If
that folder is missing later, it was lost or is not mounted: the application is then not ready, and
refuses to write rather than start an empty library. To start again with an empty one, make the
folder. A library named by `LIBRARY_DIR` is never created. A models folder that `MODELS_DIR` puts
inside the library is made only when the library is there.

On Linux, the application and the worker hold the folder of the library open while they use it. Stop
them before you unmount its storage: it is busy until then. Stop them too before you put back a
backup of a dataset: what they write meanwhile is refused or lost, and files that are replaced one by
one in its `db` folder are not noticed.

Open <http://localhost:7492> and switch to the new UI with the button in the header. Its Jobs
panel shows the worker's kinds; a job submitted there is picked up by the worker started in
step 3.

A probe has two routes to ask. `GET /health/live` answers 200 as long as the process is alive,
and tests nothing else. `GET /health/ready` answers 200 when the app can serve, and 503 with the
name of what is missing otherwise: `storage`, the library directory, or `database`, on PostgreSQL as
on SQLite. Each is given 2 s to answer, so a probe that reads the answer waits a little longer than
that. The inference is asked too, and never makes the app not ready: the app serves everything
that needs no model without it, and the answer names it under `degraded` when it does not answer.
`GET /health` still answers without testing anything.

```sh
curl -s http://127.0.0.1:7492/health/ready
```

An import then queues the embeddings job of the dataset it imported into, unless it says
otherwise; into a dataset that already holds embeddings, it queues one job per model the dataset
holds, beside the model it names, each computing the whole dataset again. Set
`PIXANO_EMBEDDINGS_AFTER_IMPORT=false` to stop that by default, and
`PIXANO_EMBEDDINGS_MODEL` to name the model rather than take the first embeddings model the
inference serves. The command line reads them too, but asks no inference: without
`PIXANO_EMBEDDINGS_MODEL` or `--embeddings-model`, `pixano data import` queues no embeddings. The
worker must serve the library the import wrote into: a command-line import into another data
directory queues a job the worker cannot find, and that job fails.

An import also queues the statistics job of the dataset's default statistics — how many
objects, boxes and masks each record holds, and the share of its image each object's boxes
cover —, where the worker runs that job; a dataset with nothing to count needs none. Set
`PIXANO_STATISTICS_AFTER_IMPORT=false` to stop that by default, or pass `--no-statistics` to
`pixano data import`.

A dataset has every table a job writes into from its creation, and a job creates none but its
model's embeddings: one that finds a table missing is refused, and names it.

A detection, segmentation or tracking job skips what an earlier one processed with the same model and the
same settings: the Jobs panel counts it as skipped, and the worker's log says why. A model is known by its
name. To run new weights on images already processed, serve them under another name.

What jobs processed, and the jobs that ran — their dataset, kind, model, checkpoint and settings —, are kept
in PostgreSQL, in the schema `pixano_history`, which the worker creates and upgrades when it starts and never
drops. Emptying or dropping the queue (`pixano_jobs`) keeps it; `docker compose down -v` deletes it with the
database. A dataset is known there by its identifier and its creation date, as Pixano's database records
them: a dataset imported again starts with nothing processed. To make the jobs forget what they processed on
one dataset, while no job of that dataset is in flight:

```sh
psql "$PIXANO_DATABASE_URL" -c "DELETE FROM pixano_history.processed \
  WHERE dataset_id = '<id>' AND dataset_creation_date = '<creation_date>'"
```

The runs stay: they say which jobs ran, whatever they processed.

## The demo, by hand

`docs/demo-etape1.md` prepares its datasets with a script that references the damaged images
by path. That path must be the worker's media root:

```sh
uv run --directory packages/pixano-worker python scripts/prepare_demo.py \
  --data-dir /srv/pixano/data --media-dir /srv/pixano/data/media --media-root /srv/pixano/data/media
```

Then the demo runs as written, with `kill -9` on the worker's process where it says
`docker compose kill`, and a restart of the worker where it says `docker compose start`.
Empty the queue with `psql "$PIXANO_DATABASE_URL" -c 'TRUNCATE pixano_jobs.jobs CASCADE'` and
restart the worker before each run. That keeps the history of the runs, which the prepared
datasets do not share: the script gives them new identifiers.

## Stopping

`SIGTERM` (or Ctrl-C) stops the worker cleanly: it stops claiming, gives the chunks in flight
30 s to finish, hands back what still runs, and exits. A worker killed outright leaves its
chunks to their lease, two minutes, unless the next worker carries the same
`PIXANO_WORKER_ID`, in which case it takes them back at once.
