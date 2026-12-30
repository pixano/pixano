# Repository Guidelines

## Project Overview

Pixano is an open-source data engine for multi-modal AI development. It provides tools for dataset annotation, exploration, and curation, with workflows assisted by AI agents.

## Specifications

The specifications in [`specs/`](./specs/README.md) are the only source of truth on what Pixano is and how it is built. They bind every developer and every AI agent. [`specs/README.md`](./specs/README.md) holds the rules about specs, and the index that says which spec covers which code path.

- **Order of precedence:** the specs come first, then the user stories, then this file and the `.agents/` files it sends you to, then the existing code. Existing code that contradicts a spec is a bug. It is not an example to follow.
- **Before planning:** find in the index the specs that cover the code paths the task touches, and read them.
- **In plans and PR descriptions:** cite the rules that apply, by ID (for example `JOB-12`).
- **Never edit a spec in a code PR.** A spec changes in its own PR, which changes only `specs/`. If the task cannot be done without breaking a rule, stop and report the conflict to the person who asked. Do not work around the rule, and do not edit the spec to fit the code.
- **Unclear or missing spec:** when a change needs a design decision that no spec states, ask. Never invent the rule.
- **User stories:** the stories in [`specs/stories/`](./specs/stories/README.md) say what Pixano must do for the people who use it. The product owner writes them. A story file, `specs/stories/US-<n>-<slug>.feature`, is written in Gherkin, and its scenarios run as its acceptance tests. It is the one file of `specs/` that a code PR may change, and only as the story rules allow. Before you write a story, its acceptance tests or its code, read [`specs/stories/README.md`](./specs/stories/README.md): it says which pull request may change what.

Three specs were written before `specs/` existed and are still in `docs/specs/`: the index names them. Until each one moves, it keeps the weight it has today and is still edited in code PRs. Do not add a new spec under `docs/`.

## Project Structure & Module Organization

Pixano is a web application organized as a monorepo with a backend server and a UI frontend. The backend is a Python application following standard `uv` package conventions under `src/pixano/`. The `ui/` directory is a pnpm + Turbo workspace holding two frontend applications, both bundled into the wheel by `hatch_build.py`:

- `ui/apps/web` (package `@pixano/web`) — the **new workspace UI**, built on a plugin annotation architecture. It is being split into its own codebase (decided 2026-10-16), so it no longer drives frontend work in this repository; its docs live with it, in `ui/apps/web/docs/` (`FRONTEND_ARCHITECTURE.md`, `ARCHITECTURE_TOOLING.md`, `CODING_STANDARDS.md`, `ADDING_AN_ANNOTATION_KIND.md`, `OPEN_QUESTIONS.md`), and describe this app only.
- `ui/apps/pixano` — the **legacy app** (`hatch_build.py` calls it the "legacy frontend") and the UI the server serves. Bug fixes **and new features** land here, for every workspace; nothing is held back waiting for the new UI.

There is no `ui/packages/` directory; the two apps share no code (`restTypes.ts` / `apiClient.ts` are hand-copied between them). The legacy jobs panel is a hand copy too, of the new UI's `lib/components/jobs/`, `lib/api/jobs.ts` and `lib/stores/jobs.svelte.ts`: a change to one copy is made to the other, where it applies. Only the legacy copy asks, outside the panel, which kinds the jobs can run (`probeJobKinds`, the store's `probe()` and `offersEmbeddingsJob`), for its explorer: the new UI computes no embeddings itself. The documentation website is built with Astro and lives in `docs-astro/`.

Backend modules are organized as follows:

- `src/pixano/api`: REST API module with FastAPI routers.
- `src/pixano/cli`: Pixano CLI module.
- `src/pixano/db`: the SQL layer of the production database, on SQLite or PostgreSQL (SQLAlchemy), and its Alembic migrations, which only `pixano init` applies.
- `src/pixano/datasets`: LanceDB dataset engine and Python API. `datasets/io/` holds the 0.8.0 import/export engine (`formats/{pixano_jsonl,coco,lerobot}`); the v1 folder builders were removed in that redesign.
- `src/pixano/inference`: adapters for AI model inference services.
- `src/pixano/features`: annotation feature definitions.
- `src/pixano/schemas`: Pixano database schemas.
- `src/pixano/utils`: shared utilities.
- `tests`: unit and e2e test modules.

Two other components live under `packages/`, each with its own `pyproject.toml`, lockfile and tests:

- `packages/pixano-worker`: the job runner, built on `pixano`.
- `packages/pixano-inference`: the model server, its client and wire schemas, and its model plug-ins (`packages/pixano-inference/packages/`). It never imports `pixano`. `pixano` and `pixano-worker` import only its client and its schemas. Read its [`AGENTS.md`](./packages/pixano-inference/AGENTS.md) before you change it.

## Tech Stack

The backend uses FastAPI for the server, LanceDB as the dataset engine, Python for implementation, and `uv` for dependency management and builds. The frontend uses SvelteKit, Svelte 5, TypeScript, and `pnpm`. UI libraries differ per app: `ui/apps/web` uses Tailwind CSS, bits-ui, Konva, Three.js with Threlte, Tiptap and lucide-svelte; the legacy `ui/apps/pixano` uses Tailwind CSS, bits-ui, Konva with svelte-konva, D3/Chart.js, ONNX Runtime Web, Tiptap and phosphor-svelte.

## Build, Test, and Development Commands

Before you run, test or reload a component while developing, read [`.agents/dev-workflow.md`](./.agents/dev-workflow.md): what to keep in containers, and how to reload each component without rebuilding an image.

Pixano is shipped as a pip-installable package that bundles the frontend build artifacts. Installed users can initialize a fresh data directory and run the app through the Pixano CLI:

```sh
pixano init /path/to/data
pixano server run /path/to/data
```

`pixano init` creates the production database, or applies the migrations it lacks: a SQLite file in the data directory, or the PostgreSQL database that `PIXANO_DATABASE_URL` names. Run it once at the install and once at each upgrade. Otherwise run only:

```sh
pixano server run /path/to/data
```

For backend development, install dependencies and initialize a fresh data directory from the repository root:

```sh
uv sync
uv run pixano init /path/to/data
uv run pixano server run /path/to/data
```

When using an existing initialized Pixano data directory during backend development, run only the server, and `pixano init` again after a new migration (see [`.agents/dev-workflow.md`](./.agents/dev-workflow.md#the-production-database)):

```sh
uv run pixano server run /path/to/data
```

To run the whole local stack — the app, the `pixano-worker` job runner, PostgreSQL and an
inference server — use the compose files at the repository root. Copy `.env.example` to `.env`
first; every address the components use to reach each other lives there, so the same stack
runs against a remote database or a shared inference server without a code change.

```sh
cp .env.example .env

# The containers do not run as root. On Linux they write to this folder as the user of `.env`
# (`PIXANO_UID`, `PIXANO_GID`), and Docker would create a missing folder as root.
mkdir -p data/media

# Against an inference server already running somewhere (set PIXANO_INFERENCE_URL).
docker compose up

# Or with an inference built and run on this machine (CPU variant, no GPU required).
docker compose -f docker-compose.yml -f docker-compose.inference.yml up
```

The compose is a convenience, not a requirement: [docs/running-by-hand.md](./docs/running-by-hand.md)
runs the same four components as plain processes.

A scripted walkthrough of the stack — a job submitted from the interface, cancelled, its worker
killed and resumed, and failures that do not end the job — lives in
[docs/demo-etape1.md](./docs/demo-etape1.md), with a script that prepares its datasets.

The worker package lives in `packages/pixano-worker/` with its own lockfile and test suite:

```sh
uv run --directory packages/pixano-worker pytest
```

So does the model server, in `packages/pixano-inference/`:

```sh
uv run --directory packages/pixano-inference pytest -m "not integration" tests/
```

### Tests that need a live PostgreSQL

Both suites have tests that talk to the job queue. They read `PIXANO_TEST_DATABASE_URL` and
skip when it is unset — never `PIXANO_DATABASE_URL`, so that running the tests cannot wipe
the database of a running stack. The worker suite goes further and refuses outright a database
that already holds jobs, or any row of a history of the runs, whatever the queue holds, since
it drops both of its schemas.

**Point the two suites at two different databases.** The worker suite drops and recreates the
`pixano_jobs` and `pixano_history` schemas around each test, while the application suite needs
the queue's, `pixano_jobs`, to exist — the worker owns both schemas and the application never
creates them. Sharing one database means whichever suite runs second skips everything. CI gives
each job its own database for the same reason.

```sh
# Once, against the compose PostgreSQL.
docker compose exec postgres psql -U pixano -d postgres \
  -c 'CREATE DATABASE pixano_worker_test' -c 'CREATE DATABASE pixano_api_test'

# The worker suite manages its own schemas.
PIXANO_TEST_DATABASE_URL=postgresql://pixano:changeme@127.0.0.1:5432/pixano_worker_test \
  uv run --directory packages/pixano-worker pytest

# The application suite needs the queue's schema installed first, as in production. It never
# reads the history of the runs.
PIXANO_DATABASE_URL=postgresql://pixano:changeme@127.0.0.1:5432/pixano_api_test \
  uv run --directory packages/pixano-worker python -c \
  "import os, psycopg; from pixano_worker.schema import ensure_schema; \
   ensure_schema(psycopg.connect(os.environ['PIXANO_DATABASE_URL']))"
PIXANO_TEST_DATABASE_URL=postgresql://pixano:changeme@127.0.0.1:5432/pixano_api_test \
  uv run pytest tests/
```

Any change to the DDL of `packages/pixano-worker/src/pixano_worker/sql/schema.sql` means
bumping `SCHEMA_VERSION` in the same commit; a change to its comments alone does not. The
queue's schema, `pixano_jobs`, has no migration engine on purpose: it holds nothing that cannot
be rebuilt, so wiping and recreating it is its migration strategy, and the version marker is
what turns a stale schema into a clear refusal at startup instead of a failure far from its
cause. The history of the runs, `pixano_history`, holds what cannot be rebuilt: it changes only
through a new numbered file in `packages/pixano-worker/src/pixano_worker/sql/history/`, which
the worker applies at startup, and whose first line names the oldest workers it lets start
(`-- compatible_down_to: N`). Never edit a migration once released, and never drop that schema.
See [docs/specs/backend-processing.md](./docs/specs/backend-processing.md), §5. The
application's own tables change through migrations of their own.

For frontend development, start the dev server for the app you are working on:

```sh
cd ui
pnpm install
pnpm run dev:pixano   # the legacy app (ui/apps/pixano) — the usual target
pnpm run dev:web      # the new workspace UI (ui/apps/web)
```

The server (`pixano server run`) serves the legacy app. The new workspace UI is reachable through it
only when the `ACTIVATE_UI_V1_0` environment variable is `true` (it defaults to `false`): the legacy
header then shows a button that switches to the new UI. `pnpm run dev:web` does not depend on it.

Run backend tests with `uv run pytest --cov=src/pixano tests/`. Run frontend tests with `pnpm -C ui test` (Turbo, both apps) or `pnpm -C ui/apps/web test` for the new UI alone — note `pnpm -C ui/apps/pixano test` covers only the legacy app. Type-check the new UI with `pnpm -C ui/apps/web run check`. For broader checks, use `uv tool run pre-commit run --all-files`, `pnpm -C ui lint`, and `pnpm -C ui format_check`.

For release builds, just build the Python wheel:

```sh
uv build
```

`hatch_build.py` runs `pnpm install --frozen-lockfile` and then builds **both** frontends (legacy then web) as part of the wheel build, so there is no separate UI step. It is skipped for editable installs — build by hand there the app the server serves (`pnpm -C ui/apps/pixano run build`), and the new UI too (`pnpm -C ui/apps/web run build`) only if you turn on `ACTIVATE_UI_V1_0`.

## Coding Style & Naming Conventions

Python uses Ruff for linting and formatting, with a 119-character line limit, double quotes, and Google-style docstrings. Use `snake_case` for Python modules and functions, and `PascalCase` for classes.

Preserve the repository copyright header in `.py`, `.ts`, and `.svelte` files.

Before you write TypeScript or Svelte code, read [`.agents/typescript.md`](./.agents/typescript.md).

## Testing Guidelines

Add or update tests alongside the code you change. Backend tests should use `test_*.py` names under the matching `tests/` area. Frontend tests should stay colocated in `__tests__` directories. Tests marked `e2e` require a live inference server configured with `PIXANO_INFERENCE_URL`.

## Git Workflow

All pull requests target `main`, which stays releasable at any time. Branching, versioning, and the release procedures are described in [RELEASING.md](./RELEASING.md).

### Starting Work on an Issue

Before you file an issue, start work on one, or open a pull request for one, read [`.agents/issue-tracking.md`](./.agents/issue-tracking.md): where the team's issues live, and how they are named.

Work on each issue in its own git worktree, next to the main checkout. Name the worktree and the branch after the issue ID, with the usual prefix (`feat/`, `fix/`, `docs/`, `refactor/`, `chore/`):

```bash
git worktree add ../PM-<n> -b feat/PM-<n> origin/main
```

### Committing Changes

When committing changes:

- Use short, imperative commit subjects. Recent history commonly uses conventional prefixes such as `fix:`, `feat:`, `docs:`, `refactor:`, `ci:`, and `chore:`. Keep commits focused on one logical change.
- DCO sign-off: All commits MUST use the `-s` flag (otherwise CI will reject them)
- Do NOT add `Co-Authored-By` trailers (or any other co-author lines) to commit messages.
- Pre-commit hooks: Run before committing (see [Pre-commit Hooks](#pre-commit-hooks))
- Changelog: a change users see adds a fragment to `changelog.d/`, named after its issue (see `changelog.d/README.md`). Never edit `CHANGELOG.md` directly: the release builds it.

```bash
# Commit with required DCO sign-off
git commit -s -m "Your commit message

# Push your changes
git push origin <your-branch>
```

### Creating Pull Requests

Before you open a pull request, read [`.agents/pull-requests.md`](./.agents/pull-requests.md): how to fill it, and how to check its CI.

## Pre-commit Hooks

The repository uses pre-commit for code quality. `pre-commit` is not a project dependency, so install and run it locally as a `uv` tool:

```bash
uv tool install pre-commit
uv tool run pre-commit install --install-hooks
```

Run pre-commit manually:

```bash
# Run on all files
uv tool run pre-commit run --all-files

# Run on specific files
uv tool run pre-commit run --files path/to/file.py

# Run a specific hook
uv tool run pre-commit run ruff --all-files
```

This runs Ruff, formatting, license-header, and other configured hooks automatically before commits. Some hooks can rewrite tracked files; inspect `git status --short` after running them.
