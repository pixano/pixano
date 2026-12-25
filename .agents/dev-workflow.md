# Running Pixano while developing

For the Pixano team and its agents. [`AGENTS.md`](../AGENTS.md) sends you here before you run, test or reload a component while developing. It gives the install and the full compose stack; this file says how to change code without rebuilding an image for every edit.

## Why not the compose stack

`docker-compose.yml` builds the app from `dockerfiles/Dockerfile.source`, which copies `src/` and `ui/` into the image and builds both frontends there. It takes `pixano-inference` from PyPI, as an installed `pixano` does. It builds the worker from `packages/pixano-worker/Dockerfile`, which copies `src/`, the source of `packages/pixano-inference` and the worker's. Only the data and the media are mounted. So under compose, a code change needs a rebuild, and a rebuild takes minutes:

```sh
docker compose up -d --build pixano          # or pixano-worker
```

While developing, keep PostgreSQL and the inference in containers. Run the API, the UI and the worker from the checkout, where a change takes seconds.

## What stays in containers

```sh
cp .env.example .env      # once: the compose refuses to start without it
mkdir -p data/media

# PostgreSQL alone, on 127.0.0.1 at the POSTGRES_PORT of .env (5432 by default).
docker compose up -d postgres

# With an inference built on this machine, on 127.0.0.1 at the PIXANO_INFERENCE_PORT of .env (7463 by default).
docker compose -f docker-compose.yml -f docker-compose.inference.yml up -d postgres pixano-inference
```

- **The overlay's build:** it builds the inference from `packages/pixano-inference` of your worktree. After a change there, rebuild it: add `--build` to the command above.
- **A shared inference server**, started by someone else or by another agent: use its address. Restart it or change its models only with the user's agreement. A restart re-reads the model list mounted from the checkout that started it (`docker/inference/models.cpu.py` under the overlay), and everyone who uses it loses it in the meantime.
- **Media:** the overlay's inference reads media only under `PIXANO_MEDIA_DIR` of `.env` (`./data/media`), mounted at `/medias`. Keep your data directory's `media/` there.
- **The full stack already up:** stop its app and worker before you run them by hand, since they hold port 7492 and write to the same library: `docker compose stop pixano pixano-worker`.

## The API

The supported entry point. It also serves the legacy app, from its built copy in `src/pixano/api/legacy_dist`. That folder is git-ignored and the editable install does not build it (the wheel's build hook is skipped), so in a fresh clone or worktree `/` answers 500 until the legacy app has been built (see [The legacy app](#the-legacy-app)). The API routes answer either way.

```sh
uv run pixano init ./data      # once, then after each new migration
uv run pixano server run ./data --host 127.0.0.1 --port 7492 \
  --pixano-inference-url http://127.0.0.1:7463
```

It does not reload: stop it (Ctrl-C) and start it again after a change. To reload on every saved Python file, run the app factory instead:

```sh
DATA_DIR=./data uv run uvicorn pixano.api.main:create_app --factory --reload \
  --reload-dir src/pixano --reload-dir packages/pixano-inference/src --host 127.0.0.1 --port 7492
```

- `DATA_DIR` is the data directory (`data_dir` in `src/pixano/api/settings.py`). Without it, the factory uses the current directory.
- The factory serves the API only, no page: use it with the legacy dev server below. `curl http://127.0.0.1:7492/health` answers once it is up.
- The factory reads no inference address. Connect the inference from the interface's inference server dialog, and again after each reload, because the connection lives in the process. When you need the inference all along, use `pixano server run`.
- Neither entry point takes an inference key, on the command line or from the environment. Connect an inference that needs one from the interface's inference server dialog, which takes the key.

Both entry points read these variables. Set them on the command line, as the worker's command below does, rather than with `export`: compose takes a shell variable before `.env`, so an exported one follows you into the full-stack check.

- `PIXANO_DATABASE_URL`: the production database, with the job queue in it, the same value as the worker's. Give it to `pixano init` too, which must run on that database before the worker's first start. Against the compose PostgreSQL: `postgresql://pixano:changeme@127.0.0.1:5432/pixano` (the `POSTGRES_*` values of `.env`). Unset, the database is the SQLite file `<data_dir>/.pixano/pixano.sqlite`, and the job endpoints answer 503.
- `ACTIVATE_UI_V1_0`: `false` by default. With `true`, the legacy header shows a button that switches to the new UI. Only `pixano server run` serves the new UI, after both apps are built (see [The new UI](#the-new-ui)). Under the factory the button leads back to the legacy dev server.

## The production database

`src/pixano/db/` is the only code of `pixano` that opens it, on SQLite and on PostgreSQL. `pixano init` creates its tables and nothing else does: not the server, not a test. To change them:

1. Change the classes of `src/pixano/db/tables.py`.
2. Add the next migration, `src/pixano/db/migrations/versions/<version>_<slug>.py`. `uv run alembic revision --rev-id 0002 -m "what it adds"` writes an empty one. A test fails while the migrations and the classes differ.
3. Run `uv run pixano init ./data` again: until then the server refuses to start.

- **Forward only:** a migration that was merged never changes, and there is no downgrade.
- **Both engines:** SQLite alters little in place, so change a table inside `with op.batch_alter_table(...)`, which copies it there and alters it on PostgreSQL. Name each constraint.
- **One transaction:** a migration is committed with its record, or not at all. Do not commit in it, and use nothing that PostgreSQL runs only outside a transaction, such as `CREATE INDEX CONCURRENTLY`.
- **The queue's schema** still belongs to the worker (`SCHEMA_VERSION`, see [`AGENTS.md`](../AGENTS.md#tests-that-need-a-live-postgresql)).

## The legacy app

```sh
pnpm -C ui install --frozen-lockfile
pnpm -C ui run dev:pixano
```

- Node 23, as in `dockerfiles/Dockerfile.source`, and the pnpm version pinned by `packageManager` in `ui/package.json`. `--frozen-lockfile` leaves the lockfile as it is.
- Vite's dev server, with hot reload, on `http://localhost:5173`, or the next free port: read the URL it prints.
- It proxies `/datasets`, `/io`, `/inference`, `/app`, `/app_models`, `/media`, `/views` and `/jobs` to `http://127.0.0.1:7492` (`ui/apps/pixano/vite.config.ts`), so the API must listen there.
- `pixano server run` serves a built copy, `src/pixano/api/legacy_dist`, which exists and changes only when you build it. Node's default heap is too small for this build (`dockerfiles/Dockerfile.source`), so raise it:

```sh
NODE_OPTIONS=--max-old-space-size=4096 pnpm -C ui/apps/pixano run build
```

## The new UI

Only when the task is on `ui/apps/web`:

```sh
pnpm -C ui run dev:web
```

- Its Vite config has no proxy (`ui/apps/web/vite.config.ts`): its API calls reach the dev server, not the API.
- To see it against the API, build it into `src/pixano/api/dist` and serve it with `pixano server run` and `ACTIVATE_UI_V1_0=true`. The button that switches to it is in the legacy header, so build the legacy app too:

```sh
NODE_OPTIONS=--max-old-space-size=4096 pnpm -C ui/apps/pixano run build
pnpm -C ui/apps/web run build
ACTIVATE_UI_V1_0=true uv run pixano server run ./data
```

## The worker

```sh
PIXANO_DATABASE_URL=postgresql://pixano:changeme@127.0.0.1:5432/pixano \
PIXANO_INFERENCE_URL=http://127.0.0.1:7463 \
PIXANO_LIBRARY_DIR="$PWD/data/library" \
PIXANO_MEDIA_ROOT="$PWD/data/media" \
PIXANO_INFERENCE_MEDIA_ROOT=/medias \
PIXANO_WORKER_ID="dev-$(basename "$PWD")" \
  uv run --directory packages/pixano-worker pixano-worker
```

- **Mandatory:** the first five variables (`packages/pixano-worker/src/pixano_worker/config.py`). The worker refuses to start without one. Add `PIXANO_INFERENCE_API_KEY` when the inference needs a key. The API gets that key from the interface only (see [The API](#the-api)).
- **Absolute paths:** `--directory` runs it from `packages/pixano-worker`.
- **Media roots:** `PIXANO_MEDIA_ROOT` is where the worker sees the media, and `PIXANO_INFERENCE_MEDIA_ROOT` is where the inference sees the same folder: `/medias` for the overlay's container, the host path only for an inference run by hand. The worker translates one into the other before each call.
- **Media designated by path** (`uri` import mode) are stored under the `uri_prefix` the import gave, so a worker sends them only when that prefix lies under its own `PIXANO_MEDIA_ROOT`. This worker (`$PWD/data/media`) and the compose one (`/medias`) do not read each other's: check such jobs in one setup, or use embedded media.
- **At start:** it installs the job schema in PostgreSQL, which the API's job endpoints need, then waits for the inference.
- **No reload:** it also runs `src/pixano` and the client of `packages/pixano-inference`, installed in editable mode. After a change to one of them, stop it (Ctrl-C) and start it again. On Ctrl-C it lets its chunks in flight finish for up to 30 s, then hands the rest back to the queue.
- **`PIXANO_WORKER_ID`** keeps its identity across restarts. Without it, the identity is `host:pid`, new at each start, and the chunks of a worker killed hard come back only when their lease ends, two minutes later. With it, the next start takes them back at once (`queue.py`). Two live workers must never share an identity, and every agent on the machine has the same `$USER`: hence the worktree's name.

## Several stacks on one machine

Two agents on one machine must not stop each other's stack.

- **Project name:** compose names a stack after the folder of its compose file, so each worktree gets its own containers and volumes. Run `docker compose` only from your own worktree, or name the stack with `-p <name>`. `docker compose ls` lists the running stacks.
- **Ports:** set `POSTGRES_PORT`, `PIXANO_PORT` and `PIXANO_INFERENCE_PORT` in your `.env` to free ports, and use them in the URLs above. `docker ps --format '{{.Names}} {{.Ports}}'` shows the ports taken.
- **One inference:** when one already runs, share it rather than start another, which would fetch its weights again into a volume of its own. The shared-server rule above applies, and so do two limits:
  - **Its address:** your components run by hand reach it at `http://127.0.0.1:<its port>`. The `PIXANO_INFERENCE_URL` of your `.env` is for the containers, where `127.0.0.1` is the container itself and the name `pixano-inference` exists only in the stack that runs the overlay. On Docker Desktop, set it to `http://host.docker.internal:<its port>`. On Linux, the other stack publishes its inference on the host's loopback only, out of your containers' reach: run an overlay of your own on another `PIXANO_INFERENCE_PORT` for the full-stack check.
  - **Its media:** it reads media by path only under the folder its own stack mounted at `/medias`. For a dataset whose media are designated by path (`uri` import mode), put the files in that folder and set your worker's `PIXANO_MEDIA_ROOT` to it, or start an inference of your own. Embedded media (`embed`, the default) go as bytes and do not depend on it.
- **The legacy dev server** always proxies to port 7492. Only the stack whose API holds 7492 can use it as it is. The other changes the target in `ui/apps/pixano/vite.config.ts` in its own worktree and never stages that change: check `git diff ui/apps/pixano/vite.config.ts` before each commit, and do not commit with `-a`. A worktree that forgets the edit talks to the other stack's API and writes into its library. `lsof -nP -iTCP:7492 -sTCP:LISTEN` shows who holds the port.
- **Data directory:** one per stack. Two APIs must not write to one library.

## Tests that need PostgreSQL

Follow [Tests that need a live PostgreSQL](../AGENTS.md#tests-that-need-a-live-postgresql) in `AGENTS.md`, and point `PIXANO_TEST_DATABASE_URL` at a database of its own, never your stack's: the application suite empties the job tables of whatever database it names. Its role must be allowed to create a database: the tests of the production database each make their own beside it, and drop it.

The apps under test run on SQLite. To run them on PostgreSQL, as one leg of CI does: `PIXANO_TEST_ENGINE=postgresql uv run pytest tests/app`, with `PIXANO_TEST_DATABASE_URL` set. A test makes its app with `deploy(settings)` (`tests/fixtures/deployment.py`), which first does what `pixano init` does.

## Before you say it works

The components you ran by hand are not the deployed path. Once the change is done, stop them, and run the full stack once from images built from your checkout:

- **From a clean shell:** none of the variables of the commands above exported (`PIXANO_DATABASE_URL`, `PIXANO_INFERENCE_URL`, `PIXANO_LIBRARY_DIR`, ...). Compose prefers them to `.env`, and their host values do not work inside a container.
- **A change on `ui/apps/web`:** set `ACTIVATE_UI_V1_0=true` in `.env` first. Otherwise the app serves the legacy UI with no button to the new one.

```sh
docker compose -f docker-compose.yml -f docker-compose.inference.yml up --build
```

With the overlay, keep the `.env` default `PIXANO_INFERENCE_URL=http://pixano-inference:7463`. Use `docker compose up --build` instead against an inference already running, with an address your containers can reach (see [Several stacks on one machine](#several-stacks-on-one-machine)). Then check the change in the app at `http://127.0.0.1:7492`, or at the `PIXANO_PORT` of your `.env`.
