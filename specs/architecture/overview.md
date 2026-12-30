# Overall architecture

**Status:** Draft
**Owner:** @jrabary
**Last agreed change:** 2026-12-30
**Covers:** `docker-compose*.yml`, `.env.example`, `dockerfiles/`, `hatch_build.py`, `src/pixano/cli/`, `src/pixano/db/`, `src/pixano/utils/`, and the list of packages under `packages/`

## Purpose and concepts

Pixano is an open-source data engine for physical AI: robots, vehicles and other machines that learn from what their sensors record. It takes in recordings from fleets, labs and simulators: video from several cameras at once, 3D point clouds, robot telemetry, images and text. It sorts, indexes and pre-annotates them with jobs and AI agents. People review the result. Pixano then publishes versions of a dataset that never change, so that a training or an evaluation can be run again on the same data.

This spec says what Pixano is made of, and how its parts reach each other.

**Most of this spec is a target.** A rule marked `(target)` says where the code goes, and the line `_Today:_` under it says where the code is ([SPEC-14](../README.md#rules)). A rule without the mark is true in the code today. The section [The repository today](#the-repository-today) describes the code as it is.

The words this spec uses:

- A **component** is a program that runs on its own. The target has five: `pixano-api`, `pixano-worker`, `pixano-mcp`, `pixano-inference` and PostgreSQL, which a deployment on SQLite does not run (ARCH-5). Today there are four: `pixano-mcp` does not exist, and `pixano-api` is the app that `pixano server run` starts.
- A **plane** is a group of components with one role. Pixano has six, listed below.
- The **product** is the data that Pixano delivers: the Lance tables of a dataset, with the manifest that describes them once they are published.
- The **production database** is the one SQL database that holds what produces the product: the state of the control plane (ARCH-5). Its engine is PostgreSQL or SQLite. In a spec, the word "production" never tells the size or the stage of a deployment.
- A **provider** is a server of models that Pixano calls: a `pixano-inference` server, or an external one (vLLM, OpenAI, Gemini, Ollama, any HTTP endpoint).
- A **snapshot** is one version of a dataset. It never changes once it is published.
- A **manifest** is a file written beside the Lance tables of a published snapshot. It describes the snapshot, so that a program can read it without the production database.
- A **write lease** is the right to write to one dataset. One writer holds it at a time, for a limited time.
- A **fencing token** is a number that only grows. Each lease gets a higher one, and a write that carries an old one is refused. A writer that lost its lease can then no longer write.
- A **read-through cache** keeps a copy of what was read, to answer faster the next time. It can be lost at any moment.
- A **Lance table** is a table stored in Lance (ARCH-11). A dataset is a set of Lance tables: its records, its views, its entities, its annotations, its time series, its embeddings and its statistics. Until [JOB-131](./jobs.md#the-statistics-kind) (target) is reached, the library keeps one Lance table of its own, `statistic_definitions`, with the statistics that people compose.
- A **PostgreSQL table** is a table of the control plane that only PostgreSQL holds. Today these are the tables of the queue of jobs, in the schema `pixano_jobs`, and, once [JOB-163](./jobs.md#the-history-of-the-runs) (target) is reached, those of the history of the runs, in the schema `pixano_history`. The worker owns both schemas until ARCH-7 (target) is reached. A deployment on SQLite has none of them until the queue runs on SQLite (ARCH-2). A PostgreSQL table never holds the rows of a dataset.
- A **SQLite table** is a table of the store of import and export jobs, `<data_dir>/.pixano/jobs.sqlite`, or of a temporary file that a large import spills to. ARCH-5 (target) moves the import and export jobs into the production database. A table of the production database is never called a SQLite table, whichever engine holds it.

Every spec uses the three kinds of table, and the production database, in the sense given here.

The six planes:

1. **Presentation and SDK.** The user interface, the `pixano` command line, and the Python SDK that data pipelines and training loaders use. The interface is the legacy app (`ui/apps/pixano`), served by `pixano-api`, until a desktop application, built in its own repository, can replace it.
2. **Agents.** `pixano-mcp`, a Model Context Protocol server. An AI agent uses it to search, sort and inspect datasets and to run jobs, with the same rights as a person.
3. **Control and queries.** `pixano-api` and the production database. They hold everything that is not the data itself: the catalogue of datasets, the pointer to each one's current snapshot, lineage, the queue of jobs, the registry of workers, the write leases, the statistics that people compose, the providers, the accounts and their rights, the audit log.
4. **Execution.** `pixano-worker`. It runs every long job: import, export, compaction, embeddings, detection, segmentation, video tracking, statistics, chains of jobs.
5. **Data.** Lance (LanceDB), on S3-compatible or POSIX storage. It holds the tables, the annotations, the vector indexes, the time series, the media and the manifests of the published snapshots.
6. **Inference.** One or several providers. They serve the interactive tools and the jobs.

The same six planes run everywhere. Three kinds of deployment differ only by their configuration and their size:

- **A workstation:** one machine, with Docker Compose or plain processes. Its production database can be a SQLite file.
- **A lab, possibly cut off from the internet:** a private network, a shared PostgreSQL, a NAS or MinIO, GPUs on site, a local single sign-on.
- **A cloud cluster:** several replicas of `pixano-api`, `pixano-worker` and `pixano-mcp` on Kubernetes, a managed PostgreSQL, S3 or GCS, GPU pools that grow and shrink.

## Rules

### Between the specs

**ARCH-1.** The spec of one part of Pixano (`DATA`, `API`, `JOB`, `IO`, `UI`, `INF`) MUST NOT contradict a rule of this spec. Where this spec has a target rule, the spec of the part describes what the code does today, and MUST NOT decide against the target.

_Why:_ the parts are designed one at a time, by different people and agents. One spec has to hold what they share.

### Topology and deployment

**ARCH-2 (target).** Every deployment MUST run all the planes: `pixano-api` with the production database (ARCH-5), at least one `pixano-worker`, the Lance storage, and the providers it is configured with. Pixano MUST NOT offer a mode without the production database and a worker, and MUST run the same code whichever engine holds the database. One exception holds until the queue of jobs runs on SQLite, which waits for the worker to get its work from `pixano-api` (ARCH-24): a deployment on SQLite runs no worker, MUST run no job of the queue, and MUST say so wherever one is asked for ([JOB-74](./jobs.md#the-jobs-routes)). Until then, import and export MUST NOT become jobs of the queue (ARCH-23): both engines run them the same way.

_Why:_ a second, smaller mode needs its own code for jobs, locks and metadata. The two modes drift apart, and what works on a laptop stops telling what works on a cluster. With SQLite behind the same SQL layer (ARCH-5), a person alone installs Pixano and nothing else, and still runs that one code. The queue comes last: the worker sends its SQL itself, written for PostgreSQL, and a second queue written for SQLite would be the smaller mode that this rule forbids. For the same reason, import and export, which a person alone needs, become jobs of the queue only once both engines have one.

_Today:_ the app runs alone: `pixano init`, then `pixano server run`. Without `PIXANO_DATABASE_URL`, the jobs routes answer 503, and an import that asks for its follow-up jobs reports that no queue is configured; by default it asks for none (`src/pixano/api/routers/jobs.py`, `src/pixano/api/jobs/follow_ups.py`). Import and export need no PostgreSQL. The app has no production database on SQLite: without that variable, the only SQL it holds is the SQLite store of its import and export jobs (ARCH-5).

**ARCH-3.** Every link between two components MUST be configured from outside the code: an address, and credentials when the link needs them. A component MUST NOT assume that another one runs on the same host, in the same process or in a container.

_Why:_ the same code and the same images must run on a laptop, in a lab and on Kubernetes, started by Compose, by Kubernetes or by hand.

**ARCH-4 (target).** Every component MUST start, authenticate its users, serve datasets, run jobs and call a local provider without any access to the public internet.

_Why:_ robotics labs and industrial sites often run on closed networks, and must keep their data on site.

_Today:_ nothing checks it. The code reaches the internet at least on request: for a Hugging Face import (`src/pixano/datasets/io/formats/lerobot/hub.py`) and for the external providers (`src/pixano/inference/providers/`). The legacy app loads its fonts from Google Fonts, in the browser (`ui/apps/pixano/src/routes/styles.css`). The inference of the Compose stack needs the network once: its build fetches code and packages from the internet (GitHub, the Python package indexes), and its first start fetches its weights (SAM 2.1 and CLIP from huggingface.co, the YOLO file through Ultralytics) (`docker-compose.inference.yml`, `docker/inference/models.cpu.py`).

### Control plane

**ARCH-5 (target).** One SQL database, the production database, MUST be the only store of the state of the control plane: the catalogue of datasets, the pointer to each current snapshot, lineage, the jobs and their events, the registry of workers, the write leases, the statistics that people compose ([JOB-131](./jobs.md#the-statistics-kind), target), the providers, the accounts, their rights and the audit log. Its engine MUST be PostgreSQL or SQLite, as the deployment configures it (ARCH-60), and Pixano MUST reach either through one SQL layer, built on SQLAlchemy, with the same migrations (ARCH-7) and the same tables, but for the PostgreSQL tables of the queue of jobs and of the history of its runs, which a database on SQLite does not hold until the queue runs on SQLite (ARCH-2). The engine MUST be SQLite only where one process of `pixano-api` serves the deployment, with the file on a local disk of its machine. Outside the production database, SQLite MUST NOT hold jobs or metadata at run time.

_Why:_ with one transactional store, the replicas of the API, the command line and the workers cannot disagree on the state. One layer gives a person alone a database that is a file, and a team a server, without a second code for either. A SQLite file takes one writer at a time, its locks do not hold on a network disk, and it cannot tell another process that something changed (ARCH-9): several replicas need PostgreSQL.

_Today:_ there is no SQL layer: the app and the worker each send their own SQL to PostgreSQL with psycopg (`src/pixano/api/jobs/`, `packages/pixano-worker/src/pixano_worker/queue.py`), and nothing depends on SQLAlchemy. PostgreSQL holds the queue of the worker's jobs, the six tables of the schema `pixano_jobs` (`packages/pixano-worker/src/pixano_worker/sql/schema.sql`), and, once [JOB-163](./jobs.md#the-history-of-the-runs) (target) is reached, the history of the worker's runs, in the schema `pixano_history`, and nothing else. Import and export jobs, and the embeddings jobs that the app runs, are in a SQLite file, `<data_dir>/.pixano/jobs.sqlite` (`src/pixano/datasets/io/jobs.py`, `src/pixano/api/embeddings.py`, `docs/specs/data-import-export.md`). The statistics that people compose are in a Lance table of the library ([JOB-131](./jobs.md#the-statistics-kind), target). The providers and the interactive tracking jobs are in the memory of the app. There is no catalogue, no account, no right and no audit log: the app finds a dataset by listing the folders of the library ([DATA-32](./data-model.md#storage-roots-platform-and-catalogue), target).

**ARCH-6 (target).** The SQL layer of the package `pixano` (ARCH-5) MUST be the only code that connects to the production database. It MUST run in two places only: in `pixano-api`, and in the `pixano` commands that set up and manage a deployment, `pixano init` and `pixano data`, run on the machine of `pixano-api` with its settings. `pixano-worker`, `pixano-mcp`, the interface, the SDK and a command run from any other machine MUST NOT hold the credentials of the database or send SQL to it: they reach the control plane through `pixano-api` (ARCH-24, ARCH-33, ARCH-35). The one exception, until ARCH-24 (target) is reached, is `pixano-worker`: it MUST reach the database that holds its queue through the same layer. Who owns the schema is another matter, which ARCH-7 settles without waiting for this rule.

_Why:_ one layer means one place for the SQL, on both engines. The credentials of the database stay off remote GPU machines, and the control plane can be migrated without breaking the workers. `pixano init` runs before any API can answer, since it creates the database (ARCH-60). The `pixano data` commands run beside the API, by the person who already holds its settings: sending them through the API would add a step, and no protection.

_Today:_ the worker connects to PostgreSQL and claims its work with SQL (`docs/specs/backend-processing.md` §2 to §4: "The worker shares nothing with the API but PostgreSQL and the storage"). That stays the rule for the worker until this mark is removed. The worker also owns the schemas it uses, but only until ARCH-7 loses its own mark, which may come first. The app connects too, to submit jobs, to read them, their events and the kinds that the workers declared, and to cancel or retry them (`src/pixano/api/jobs/`, `src/pixano/api/routers/jobs.py`). Its readiness probe connects as well (`src/pixano/api/routers/health.py`). The command line connects only around an import. Before `pixano data import` starts, it reads the job kinds that the workers declared, when a follow-up follows the deployment's default. When the import ends, and when an import resumed by `pixano data jobs <data_dir> resume` ends, it submits the jobs that follow an import: embeddings and statistics (`src/pixano/cli/data.py`, `src/pixano/api/jobs/follow_ups.py`). It reads no job of the queue: `pixano data jobs` lists the jobs of the SQLite store. The app and the worker each send SQL of their own, since there is no common layer (ARCH-5), and `pixano init` connects to nothing (ARCH-60).

**ARCH-7 (target).** The SQL layer of the package `pixano` MUST own the schema of the production database, whoever still connects to it (ARCH-6). Every change to that schema MUST go through a migration that is versioned and only goes forward, run by Alembic. One sequence of migrations MUST serve both engines. The schema MUST NOT be dropped and recreated to change it. `pixano init` MUST be the only thing that applies a migration (ARCH-60). `pixano-api` MUST NOT create or change a table of that database, when it starts or while it runs, and MUST refuse to start on a database that is not set up or is behind its code, with a message that names the command to run. `pixano-worker` MUST do the same for as long as it connects to the database itself (ARCH-6). Both MUST work with a PostgreSQL role that has no right to create or change a schema or a table. A database that does not answer is neither: `pixano-api` waits for it, not ready ([API-90](./rest-api.md#health)), makes this check when the database answers, and stops with the same message if the check fails.

_Why:_ the production database holds what cannot be rebuilt: the catalogue, lineage, the rights, the audit log and the history of the jobs. One command that migrates makes an upgrade a step of its own, the same on both engines (ARCH-62). The schema changes hands here and not with ARCH-6, because the catalogue and the keys of the recorders need migrations long before the worker stops sending SQL (ARCH-24). A component that only runs needs no right to change the schema. A server that exits because its database is down for a moment would restart in a loop, so it waits instead. A server that refuses says what to run. One that migrated on its own would hide a change that cannot be undone.

_Today:_ the queue's schema has no migration engine, on purpose. A changed schema is wiped and recreated, and `SCHEMA_VERSION` makes a worker refuse a stale one (`docs/specs/backend-processing.md` §5, which plans the runner for the day the database holds something that cannot be rebuilt). Once [JOB-164](./jobs.md#the-history-of-the-runs) (target) is reached, the history of the worker's runs, the first thing PostgreSQL holds that cannot be rebuilt, changes only through numbered migrations that go forward, which the worker applies at startup. Nothing depends on Alembic. The worker installs the queue's schema when it starts ([JOB-4](./jobs.md#the-queue-and-its-schema)), which takes a role that can create one ([JOB-8](./jobs.md#the-queue-and-its-schema)), and `pixano init` reaches no database (ARCH-60).

**ARCH-60 (target).** `pixano init <data_dir>` MUST set up the production database of a deployment. With no `PIXANO_DATABASE_URL`, the database MUST be a SQLite file inside `<data_dir>`, which MUST then be a local directory: the command creates the directory and the file when they are missing. On either engine, the command MUST then apply every migration that the database has not recorded (ARCH-7). Run again on a database that is up to date, it MUST change nothing, and two runs at the same moment MUST apply each migration once. When the database does not answer before the first migration begins, the command MUST try again for a bounded time, then fail with a message that says so, having changed nothing. Each migration MUST be committed together with the record that it was applied, or not at all. A run that is cut off once the migrations have begun, a connection lost during a commit included, MUST fail with a message that says that the migrations may not be finished, and to run the command again. Every run MUST start from the versions that the database has recorded, never from what an earlier run reported, so that running the command again is always safe. It MUST NOT lay out the storage: no folder for the library, the media or the models (ARCH-63).

_Why:_ what a deployment is lives in its production database, not in a tree of folders, and a library on S3 has no folder to make. One command that creates and migrates makes the first install and every upgrade the same step. Two operators, or two tasks of a cluster, may run it at the same moment, so each migration is applied once. A database that has just started may not answer yet: a short wait spares a failure, and its end tells the operator that something is wrong. A command that loses its connection during a commit cannot know whether the commit took place. Only the database knows, so the next run reads it there.

_Today:_ `pixano init <data_dir>` creates four folders, `library`, `media`, `models` and `.pixano`, and reaches no database (`src/pixano/cli/init.py`).

**ARCH-61 (target).** On PostgreSQL, `pixano init` MUST take over in place the tables that the worker installed before ARCH-7 ([JOB-4](./jobs.md#the-queue-and-its-schema), [JOB-164](./jobs.md#the-history-of-the-runs)), whether the database holds the queue, the history of the runs, or both. It MUST keep every job in the state it is in, with its chunks, its quarantine and its events, the declared kinds, and every row of the history. It MUST leave the same schema as on a new database. A history that lacks some of the worker's migrations MUST be brought to the last of them. Before it applies any migration, those of the history included, the command MUST check the versions that the database has recorded. It MUST fail, having changed nothing, when the queue is not at the last version that the worker installed, or when the history has recorded a migration that the command does not know. Its message MUST name what it found and what it expected. Only when the queue is at an older version, one that an earlier worker is known to have installed, MUST the message give the command of [JOB-6](./jobs.md#the-queue-and-its-schema), which drops the queue's schema and leaves the history as it is. In every other case, a newer version or one that the command does not recognize, the message MUST NOT propose to drop anything, and MUST say that a newer release of Pixano may have made this database.

_Why:_ the first upgrade to migrations must cost nobody their work: a pending job is one that a person asked for, a running one goes on with the next worker once its lease expires, and the history cannot be rebuilt. With one schema for an old database and a new one, every later migration starts from the same place. An older queue has no migration to start from: it was always dropped and recreated, since it holds nothing that cannot be rebuilt (JOB-6). A newer one may be in use, and the only fault may be an old command: to advise its deletion would destroy the work of a deployment that is sound. Checked first, a refusal never leaves a database half upgraded.

_Today:_ nothing takes a database over. The worker records the version of the queue's schema in `pixano_jobs.schema_version`, and refuses any other, older or newer, with the command that drops the queue (JOB-6, `packages/pixano-worker/src/pixano_worker/schema.py`). Once JOB-164 (target) is reached, it records the migrations of the history too, in that history's schema.

**ARCH-62 (target).** The command that starts a component, in an image, in the Compose file or in a cluster, MUST start that component and nothing else. `pixano init` MUST be a step of its own: a deployment runs it once when it is installed and once for each upgrade, before the new version of `pixano-api` and of `pixano-worker` starts. The Compose file MUST run it as a service that ends, and MUST start the app and the worker only once it has succeeded, so that `docker compose up` stays the only command to type.

_Why:_ a start command that also sets up makes the two fail together. When the database is down for a moment, `pixano-api` would never start, where ARCH-7 has it alive and waiting. It also hides a loss: a container that sets up each time it starts, when the mount of its data directory is missing, makes a new and empty deployment without a word. One that only starts says that its database is not set up, or that its library is missing (ARCH-63). As a step of its own, a migration runs once whatever the number of replicas, with rights that the server does not have, and one that fails stops the upgrade before the new version serves. The price is one more command, at the install and at each upgrade, for a person who runs the image with neither Compose nor a cluster.

_Today:_ the two images of the app and the Compose file start with `pixano init`, then `pixano server run` if it succeeded, in one command (`dockerfiles/Dockerfile`, `dockerfiles/Dockerfile.source`, `docker-compose.yml`). An outage of the database does not stop them, since `pixano init` reaches none (ARCH-60). The worker's image starts the worker alone (`packages/pixano-worker/Dockerfile`).

**ARCH-63 (target).** Until a deployment registers its storage ([DATA-30](./data-model.md#storage-roots-platform-and-catalogue), target), the production database MUST record that the default library, `<data_dir>/library`, was set up. While there is no such record, a `pixano-api` that serves this library MUST create its folder if it is missing, when it starts and has checked the database (ARCH-7), and MUST then write the record, so that a new deployment is ready before its first import ([API-90](./rest-api.md#health)). An import that comes before the first start MUST do the same. A database that `pixano init` takes over (ARCH-61) MUST get the record then. Once the record is there, Pixano MUST NOT create the folder again, whatever the number of datasets: not when it starts, not for an import, and not by writing anything else into it, such as a statistic until [JOB-131](./jobs.md#the-statistics-kind) (target) is reached. A library that the configuration names (`LIBRARY_DIR`) MUST NOT be created either. A local library that is then missing is storage that is lost or not mounted: `pixano-api` MUST stay alive and not ready, and every write into the library MUST be refused with a message that says so. On local storage, Pixano MUST check that the folder of the library is there before it writes into the library, and that the folder of a dataset and the folder of its LanceDB database are there before it opens this dataset or writes into it, even when it holds the dataset open already. When a folder is not there, it MUST stop and say so. When an operation fails, it MAY make the same check again, only to say that the storage was lost. It MUST do no more: it MUST NOT keep a folder open, follow it by its device or its inode, or guard against one that goes between the check and the write. The code that first writes into any other folder of the data directory creates it.

_Why:_ a person who starts Pixano for the first time must have nothing to make by hand. But a folder made in the place of a lost mount is worse than an error: people see an empty library, and the next import writes on the disk under the mount. The datasets do not tell the two apart: a library that holds none yet can be on a lost mount too. So the database remembers that the library was there. The folder comes before the record: a crash between the two leaves a folder that the next start records. A database that is taken over was in use, and so was its library. A folder that a person names is theirs to make, so that a typing mistake shows instead of becoming a library. Whoever wants to start again with an empty library makes the folder. The check goes down to the database of the dataset, because LanceDB creates the folder that it connects to, and those above it: a dataset whose files are lost would get an empty database in their place. On S3 there is no folder to check. The check is simple on purpose. LanceDB also creates the folders that a write lacks, so a storage that is lost in the very middle of a write can leave a few files under its mount. That is rare, and the production database still lists the datasets, so nobody takes the library for an empty one. Closing that last instant took code that rests on the internals of LanceDB, which a new version of it breaks.

_Today:_ the production database records that the default library was set up (`src/pixano/db/library.py`), and a PostgreSQL database that a worker used before gets the record from the first migration (`src/pixano/db/migrations/versions/0001_default_library.py`). While there is no record, the app creates the folder when it starts, and so does an import that comes first (`src/pixano/api/startup.py`, `src/pixano/cli/data.py`, `src/pixano/datasets/io/engine.py`). After that, nothing creates it again, and a write into a library that is missing is refused, that of a statistic included (`src/pixano/statistics/registry.py`). The store of the import and export jobs creates the `.pixano` folder of the data directory, and the app creates `models` when it starts (`src/pixano/datasets/io/jobs.py`, `src/pixano/api/main.py`). But the code does more than the check. To write, it reaches a folder by its device and its inode on macOS, and keeps it open on Linux (`src/pixano/datasets/utils/lance.py`). When an operation fails, it compares the device and the inode of the library with those from before (`unless_library_lost`, `src/pixano/datasets/utils/errors.py`). Once a statistic is added, it checks that the folder is still the same one (`src/pixano/statistics/registry.py`).

**ARCH-8 (target).** `pixano-api` MUST NOT keep shared state in the memory of one process: no map of providers, no registry of jobs, no thread that runs a job. Any replica MUST be able to answer any request.

_Why:_ state in one process is lost at a restart, and the other replicas do not know it.

_Today:_ the providers are in the settings of the process (`Settings.inference_providers`, `src/pixano/api/settings.py`), and tracking jobs in a map in memory (`TRACKING_JOB_REGISTRY`, `src/pixano/api/routers/inference.py`). Import and export run in threads of the app (`src/pixano/datasets/io/jobs.py`), and so does one embeddings path (`src/pixano/api/embeddings.py`). Each process keeps one registry of statistics per library, whose lock serialises additions in that process only (`src/pixano/api/routers/statistics.py`).

**ARCH-9.** The events of the jobs MUST reach every replica of `pixano-api` through PostgreSQL `LISTEN/NOTIFY`, or through a shared bus that does the same.

_Why:_ the replica that holds a browser's connection is rarely the one where the event happened. A deployment on SQLite has one process of `pixano-api` (ARCH-5, target), and no other replica to reach. What a command changes beside it is the matter of ARCH-20.

**ARCH-10 (target).** `pixano-api` MUST reach the production database through a pool of connections with a fixed maximum. It MUST NOT open a connection for each request.

_Why:_ a team at work sends many requests at once, and one connection for each exhausts PostgreSQL.

_Today:_ each request that needs the queue opens its own connection (`connect`, `src/pixano/api/jobs/enqueue.py`), and so does each readiness probe (`src/pixano/api/routers/health.py`) and each event stream that resumes (`read_since`, `src/pixano/api/jobs/events.py`). The event listener holds two connections of its own. The worker has a pool.

### Data plane

**ARCH-11.** The tables of a dataset (records, views, entities, annotations, embeddings) MUST be stored in Lance (LanceDB), on POSIX or S3-compatible storage.

_Why:_ one versioned format holds the structured data and the vectors, and a training cluster reads it straight from the storage.

**ARCH-12 (target).** The media of a dataset MUST be stored in Lance too, in blob columns that are read by byte range, so that a scan of the metadata or a compaction does not rewrite the media. Pixano MUST NOT need a separate store of media files, or a translation of media paths between components. A dataset MAY refer to media that stay outside it, by an immutable `https://` or `s3://` URI.

_Why:_ media kept beside a dataset get out of step with it: files are orphaned, mounts break. Inside Lance, a snapshot is whole, and a video can still be read from any point.

_Today:_ a view holds its bytes in the dataset (`embed`, the default import mode), as an inline `large_binary` column that a compaction rewrites, not a blob column read by byte range (`src/pixano/datasets/dataset.py`). Or it holds a `uri`: an `http(s)://` or `s3://` URI, or a path that the import rewrote under its `uri_prefix` (`src/pixano/datasets/io/media.py`, `docs/specs/backend-processing.md` §13). In the Compose stack these files are one directory, `PIXANO_MEDIA_DIR`. The worker declares the root under which it sees them and the one under which the inference does (`PIXANO_MEDIA_ROOT`, `PIXANO_INFERENCE_MEDIA_ROOT`; §2: "the worker translates between them"), and the inference declares the roots it accepts (`PIXANO_INFERENCE_MEDIA_ROOTS`, `docker-compose.inference.yml`).

**ARCH-13 (target).** Every published snapshot MUST have a manifest, written beside its Lance tables, that describes it whole. A training loader (PyTorch, JAX, Lance) MUST be able to read a published snapshot from the storage without the production database. Any other snapshot MUST NOT have a manifest: the production database alone describes a dataset that people still change ([DATA-33](./data-model.md#storage-roots-platform-and-catalogue), target), and a deployment recovers that description from a backup of the database.

_Why:_ training clusters read the storage directly, at full speed, and often cannot reach the control plane. For a dataset that changes at each save, a second description in the storage would have to follow the first at each commit.

_Today:_ there is no snapshot and no such manifest. A dataset is one set of Lance tables that changes in place. (`src/pixano/datasets/io/manifest.py` is the journal of an import, not the description of a dataset.)

**ARCH-14 (target).** Every write to a dataset, from any process, MUST hold a write lease on that dataset, given by the control plane with a fencing token, and MUST be committed against that token. A file lock, or a lock that does nothing on S3, MUST NOT be what protects a dataset.

_Why:_ a file lock fails on NFS and does not exist on S3, so two writers corrupt a dataset without a word. A lease in the production database works the same on a disk, on NFS and on S3, and frees itself when its holder dies.

_Today:_ a file lock beside the dataset, skipped for an S3 path (`dataset_mutation_lock`, `src/pixano/datasets/locking.py`). In a worker, one thread lock per dataset (`docs/specs/backend-processing.md` §12). The worker compacts tables and builds their indexes under its thread lock only, outside the file lock (`packages/pixano-worker/src/pixano_worker/writer.py`).

**ARCH-15 (target).** Opening, listing or reading a dataset MUST NOT write to it: no change of the dataset's schema, no Lance table created. A change of its schema is an explicit write, under a write lease, and its storage layout never changes ([DATA-65](./data-model.md#layout-version), target).

_Why:_ a read that writes creates races when an API, a command line and a worker of different versions open the same storage, and it fails on read-only storage.

_Today:_ opening a dataset of an older layout migrates it in place (`_migrate_storage`, `src/pixano/datasets/dataset.py`), and resolving an annotation or entity resource creates its missing table and rewrites `info.json` on the fly (`BaseService.resolve_table`, `src/pixano/api/service.py`). Listing the library, or reading a dataset's info, writes the dataset's mosaic, `previews/dataset_preview.jpg`, when it is missing (`DatasetInfo.load_directory`, `DatasetInfo.load_id`, `src/pixano/datasets/dataset_info.py`).

**ARCH-16 (target).** The data plane MUST hold the data of physical AI without flattening it: video from several cameras, kept as video and read by time window; 3D point clouds with the calibration of their sensors; robot states and actions as time series at their own rate.

_Why:_ a robot episode is several sensors in step. Video cut into one row per frame does not scale, and a dataset without its time series cannot train a policy.

_Today:_ view types exist for a video, the frames of a sequence, a calibrated image and a calibrated point cloud (`src/pixano/schemas/views/`), and time series have their routes (`src/pixano/api/routers/timeseries.py`). The open question "What is flattened today" below is answered by a measurement, in the section "Measurement: what is flattened today" of [`data-model.md`](./data-model.md): an import extracts a video into frame images by default, the time series of a robot are stored one row per video frame and lose their features of one value or of more than one dimension, and the 3D builder makes one record per frame.

**ARCH-17 (target).** Pixano MUST accept an import or export format as a plug-in, found through the Python entry points of the group `pixano.formats`.

_Why:_ a lab adds the format of its robots without changing the core.

_Today:_ import finds its formats in the registry: the built-in ones, and those of the entry points of `pixano.formats` (`src/pixano/datasets/io/registry.py`). Export knows `pixano_jsonl` and `coco` by name and refuses any other format (`export_dataset`, `src/pixano/datasets/io/api.py`); `GET /io/formats` offers export for these two names only (`src/pixano/api/routers/data_io.py`), and no built-in format records an exporter in the registry.

**ARCH-18 (target).** Every automated write, import and export MUST keep where the data comes from. Every export and training view MUST record the immutable source `snapshot_id` and the user's effective selection. A user may select records by split, annotations by review status, or both. Each omitted filter leaves that part of the selection unrestricted. Replay MUST apply the recorded selection to the recorded snapshot.

_Why:_ evaluating a robot and auditing its safety requires knowing which data trained the policy and who or what produced each annotation. The same snapshot can supply several different training sets.

_Today:_ an annotation carries its source and its review status, and an export can filter on that status (`src/pixano/schemas/annotations/`, `docs/specs/writing-a-job-kind.md`). The filter applies to the annotations that a model produced, and no export selects records by split. An export job records its selection in its spec, and the `pixano_jsonl` export also in the `dataset.yaml` it writes (`src/pixano/datasets/io/spec.py`, `src/pixano/datasets/io/formats/pixano_jsonl/exporter.py`). There is no snapshot: an export reads the dataset as it is at that moment.

### Media, cache and the way to the inference

**ARCH-19 (target).** `pixano-api` MUST serve media (images, thumbnails, video by HTTP Range, point clouds) and costly summaries through a read-through cache with a fixed maximum size, whose keys include the version of the data. The cache MUST NOT be the only place where anything is kept: when a replica or the cache is lost, everything is read again from Lance.

_Why:_ the same thumbnails, video positions and overviews are asked again and again. A cache absorbs them without giving the API a state of its own, and lets a desktop client cache too.

_Today:_ there is no cache with a fixed size and keys by version. Only the preview routes send `Cache-Control: public, max-age=3600` and an `ETag`; the blob routes and the frame batch send neither, and no route that serves a view answers `304` or a `Range` request (`src/pixano/api/routers/views.py`). The app's caches each live in one process, with no bound (`_dataset_cache`, `src/pixano/api/routers/_deps.py`; `_enum_cache`, `src/pixano/api/query.py`; `_values_cache`, `src/pixano/datasets/statistic_choices.py`).

**ARCH-20 (target).** A change that makes cached data stale MUST reach every replica of `pixano-api`, the same way as the events of the jobs (ARCH-9). On SQLite, which notifies no one (ARCH-5), `pixano-api` MUST instead check in the production database, before it serves a dataset from a cache, that no command changed that dataset beside it (ARCH-6).

_Why:_ a replica that was not told keeps answering with the old data. On SQLite the server is the only replica, but a `pixano data` command writes the same database from its own process, and nothing can tell the server.

_Today:_ the end of a job of the queue reaches every replica: the event listener of each one drops what it holds of that dataset (`EventBroker`, `src/pixano/api/jobs/events.py`). An end that arrives while a listener reconnects drops nothing there. A local dataset whose `info.json` or `embeddings.json` another process rewrote is opened again at the next request, a dataset on S3 never (`Dataset.is_stale`, `src/pixano/datasets/dataset.py`). Any other change, such as a row that a person saves, is seen by another process that holds the dataset only once it opens the dataset again or writes to it: `Dataset.invalidate_caches` reaches its own process only (`src/pixano/datasets/dataset.py`).

**ARCH-21 (target).** Media MUST reach a provider as raw bytes or as a reference: a signed URL that expires soon, for an interactive call; a stream from `pixano-worker` straight to `pixano-inference`, for a job; or a reference to a Lance blob or to an external URI. An image or a video MUST NOT be sent as base64 text inside a JSON body. The adapter of an external provider that cannot reach a private URL MAY encode a bounded input itself.

_Why:_ base64 in JSON multiplies the memory a call needs, and the heavy traffic of the jobs must not pass through `pixano-api`.

_Today:_ the worker prefers paths and falls back on bytes. It sends an `http(s)://` or `s3://` URI as it is, a path under its media root as the same path under the inference's, and otherwise the view's embedded bytes as a data URI, that is base64 (`packages/pixano-worker/src/pixano_worker/media.py`, `docs/specs/backend-processing.md` §2 and §13). The routes of the app that take a dataset view (`image_mask_generation`, `vlm`, video tracking) send its embedded bytes as a base64 data URI, and answer 404 for a view that holds a `uri` (`src/pixano/api/routers/inference.py`, `src/pixano/inference/media.py`). The embeddings that the app computes send a view's `uri` as it is, else its bytes as a data URI (`src/pixano/api/embeddings.py`). The adapters of external providers encode an image as base64 in their JSON bodies (`src/pixano/inference/providers/`).

### Execution plane

**ARCH-22.** A job of the queue MUST run in `pixano-worker`, never in the process of `pixano-api`.

_Why:_ a job over tens of thousands of images must not slow down the annotation interface.

**ARCH-23 (target).** Every long or heavy operation on a dataset MUST be a job of the queue: import, export, compaction, embeddings, detection, segmentation, video tracking, statistics, and chains of jobs. None MUST run in a request handler or in a thread of `pixano-api`. The clean-up of the trash is the one exception, until ARCH-35 is reached: a command does it ([DATA-79](./data-model.md#deleting-a-dataset), target).

_Why:_ heavy work in the API slows the interface down, cannot be spread over several machines, and is lost at a restart.

_Today:_ import and export run in threads of the app, with their own SQLite store (`src/pixano/datasets/io/jobs.py`). So does one embeddings path (`src/pixano/api/embeddings.py`). The command line runs import, export and `pixano data optimize` in its own process: `pixano data import` and `pixano data jobs <data_dir> resume` record their job in the same store, while `pixano data export` and `pixano data optimize` record none (`src/pixano/cli/data.py`). Interactive video tracking is computed by the inference while the app waits for it: one route holds the request until the whole result comes back, the other keeps the inference's job in the memory of the app (`TRACKING_JOB_REGISTRY`, `src/pixano/api/routers/inference.py`).

**ARCH-24 (target).** `pixano-worker` MUST get its work from `pixano-api`, over an HTTP API that is authenticated and versioned, with a service token. It MUST NOT listen on any port.

_Why:_ a worker that only calls out runs behind a firewall or a NAT, on a GPU machine or on a lab bench, and takes work only when it is ready for it.

_Today:_ the worker gets its work from PostgreSQL, with SQL (`docs/specs/backend-processing.md` §3). It listens on no port already (`packages/pixano-worker/src/pixano_worker/healthcheck.py`).

**ARCH-25 (target).** `pixano-worker` MUST find its job kinds through the Python entry points of the group `pixano.job_kinds`, with a typed contract, as `pixano-inference` finds its model plug-ins.

_Why:_ a team adds the job its robots need without changing the worker.

_Today:_ the kinds are registered in code (`default_registry`, `packages/pixano-worker/src/pixano_worker/kinds/__init__.py`; `docs/specs/writing-a-job-kind.md`).

**ARCH-26 (target).** Every worker MUST send a heartbeat and declare what it can do: its job kinds, its hardware, the storage and the providers it reaches. The control plane MUST give a piece of work only to a live worker that can do it.

_Why:_ in a pool of different machines, a worker that claims a job it cannot run blocks that job.

_Today:_ a worker declares its kinds at startup, in the PostgreSQL table `job_kinds`, and claims the pending chunks in the order of their ids, whatever their kind (`packages/pixano-worker/src/pixano_worker/sql/schema.sql`, `packages/pixano-worker/src/pixano_worker/queue.py`). There is no registry of workers.

**ARCH-27 (target).** The planning of a job and the execution of each of its chunks MUST be fenced by tokens that only grow.

_Why:_ a planner whose lease expired must not run a destructive preparation again, against the planner that took over.

_Today:_ the write of a chunk is fenced by its `attempts` counter (`packages/pixano-worker/src/pixano_worker/sql/schema.sql`). Planning runs under a lease and a time limit (`docs/specs/backend-processing.md` §10 and §12), with no fencing token: a planner whose lease lapsed can still interfere with the planner that took over, or run `prepare` late (`docs/specs/backend-processing.md` §20.2).

**ARCH-28 (target).** The control plane MUST share the workers fairly between the jobs, and MUST cap the calls in flight for each model.

_Why:_ one large job must not starve the small ones or the interactive tools, and a model server has a limit of its own.

_Today:_ the chunks are claimed in the order of their ids (`packages/pixano-worker/src/pixano_worker/queue.py`). There is no cap per model: `docs/specs/backend-processing.md` §6 names it as the subject of step 4.

### Inference plane

**ARCH-29 (target).** A deployment MUST be able to configure several providers: one or more pools of `pixano-inference`, and external providers. They MUST be stored in the control plane, and be the same for `pixano-api` and for `pixano-worker`.

_Why:_ a team mixes its own GPUs with external models. With one registry, the interactive tools and the jobs use the same models, and the configuration survives a restart.

_Today:_ the app keeps its providers in memory, and holds one `pixano-inference` provider at most: connecting another replaces it, and each connection becomes the default (`src/pixano/api/routers/inference.py`). The provider given at startup with `--pixano-inference-url` is registered without a check (`src/pixano/api/serve.py`). The worker reads one address, `PIXANO_INFERENCE_URL`. The external providers (OpenAI, vLLM, LM Studio, LiteLLM, Ollama, Gemini) exist in the app only (`src/pixano/inference/providers/`).

**ARCH-30 (target).** Every call from `pixano-api` or `pixano-worker` to a provider MUST carry the credentials configured for it, in a header (`X-API-Key` or `Authorization`).

_Why:_ a shared inference server asks for a key, and a call without it fails.

_Today:_ the worker is given a key (`PIXANO_INFERENCE_API_KEY`, `docker-compose.yml`). The app started with `--pixano-inference-url` has none: it builds that provider without a key (`src/pixano/api/serve.py`), and a key reaches the app only through `POST /inference/connect`. Not every adapter of an external provider sends its key in a header (`src/pixano/inference/providers/`).

**ARCH-31 (target).** Registering a provider, or changing its endpoint, MUST need the rights of an administrator, or be done by the configuration of the deployment. It MUST NOT be an open route, and a secret MUST NOT travel in the query string of a URL.

_Why:_ an open route that makes the server call any address is a way into the private network, and a key in a URL ends up in logs and in histories.

_Today:_ `POST /inference/connect` is open to whoever reaches the app. It takes the address and the key in its JSON body. A request that puts `api_key` in the query string is refused with a 422 (`src/pixano/api/routers/inference.py`).

**ARCH-59.** `pixano-api` MUST start, be ready and serve everything that needs no model when the inference cannot be reached.

_Why:_ browsing, annotating by hand, importing and exporting need no model. An outage of the inference must not take the rest of Pixano out of service.

### Agents

**ARCH-32 (target).** Pixano MUST provide a Model Context Protocol server, `pixano-mcp`. It speaks Streamable HTTP for remote agents, and MAY speak stdio for local ones. Its tools and resources cover: finding datasets, filtering and semantic search, inspecting overviews and quarantined items, managing snapshots, running jobs.

_Why:_ sorting data, mining failure cases and running labelling campaigns with agents is core work for a data engine of physical AI.

_Today:_ `pixano-mcp` does not exist.

**ARCH-33 (target).** `pixano-mcp` MUST be a client of `pixano-api`, with a token scoped to a user or to a service. It gets the same rights, the same isolation of storage and the same audit log as a person. It MUST NOT reach the production database or Lance directly.

_Why:_ an agent that goes around the control plane goes around the rights, the leases and lineage.

_Today:_ `pixano-mcp` does not exist.

**ARCH-34 (target).** An MCP tool that writes, or that starts a computation, MUST require an explicit permission scope, and MUST support an approval, by a policy or by a person, before it acts.

_Why:_ an agent left alone can delete data or burn GPU hours.

_Today:_ `pixano-mcp` does not exist.

### Security

**ARCH-35 (target).** Every route of `pixano-api` and of `pixano-mcp`, except the liveness probes, MUST authenticate its caller with a token in a header, check its rights by role, and write to the audit log. A person signs in through OIDC, from a browser or from a desktop application (PKCE), and gets a bearer token. A worker, the command line, the SDK and an agent use a scoped API key.

_Why:_ a shared lab, a cloud deployment, agents and a desktop application all need an identity that can be checked, the least rights that do the job, and a trace of who did what.

_Today:_ there is no authentication. Every route answers whoever reaches the server.

**ARCH-36 (target).** A media route used by a `<video>` or an `<img>` element MUST also accept a signed token that expires soon, so that no client depends on a browser cookie.

_Why:_ these elements cannot send a header, and a desktop application has no cookie of the same origin.

_Today:_ there is no authentication, so no token of any kind.

**ARCH-37 (target).** Turning authentication off MUST need an explicit flag, meant for local development and off by default, and MUST print a visible warning at startup.

_Why:_ a server that is open by default ends up open in production.

_Today:_ there is no authentication to turn off.

**ARCH-38 (target).** A route, of the API or for the workers, that takes a path or a URI for an import or an export MUST keep it inside the roots or the buckets configured for that, after `..` and symbolic links are resolved.

_Why:_ without it, a caller reads or writes any file the server can reach.

_Today:_ an upload is kept under the uploads root. But every route that starts an import takes as its source any path that the server can read, and the export route any destination that it can write (`src/pixano/api/routers/data_io.py`).

**ARCH-39 (target).** Every upload and every request body MUST have a size limit that the deployment can set.

_Why:_ without a limit, one request fills the disk or the memory.

_Today:_ no limit is set (`src/pixano/api/routers/data_io.py`).

**ARCH-40 (target).** A filter that comes from a caller MUST be validated or passed as a parameter. It MUST NOT be pasted into a SQL string.

_Why:_ a pasted filter is an injection.

_Today:_ filters are built as SQL strings. Values that a caller sends are pasted into them, some between quotes without escaping, and a raw `where` clause as it is (`BaseService.list`, `src/pixano/api/service.py`; `src/pixano/api/routers/views.py`); others are escaped by `to_sql_list` (`src/pixano/utils/python.py`), which still pastes them into the string.

**ARCH-41 (target).** Every image (`pixano-api`, `pixano-worker`, `pixano-inference`, `pixano-mcp`) MUST run as a dedicated user that is not root.

_Why:_ a container that runs as root breaks the rules of most clusters, and leaves files owned by root on shared storage.

_Today:_ the three Dockerfiles of this repository run as a dedicated user, `pixano`. Its uid and gid are build arguments, 1000 by default (`dockerfiles/Dockerfile`, `dockerfiles/Dockerfile.source`, `packages/pixano-worker/Dockerfile`). The Compose file runs the app and the worker as `PIXANO_UID:PIXANO_GID`, 1000:1000 by default (`docker-compose.yml`). The image of the inference is built from a checkout of `pixano-inference` (`docker-compose.inference.yml`). Its Dockerfile, at the tag `v0.7.1` that `docker-compose.inference.yml` names but does not pin, runs as a user `pixano` too, with uid 1000. `pixano-mcp` does not exist, so it has no image.

**ARCH-42 (target).** A secret MUST NOT be written in an image, in the arguments of a process, in a URL or in a log line. The key of a collection link is the one exception: it MUST travel in the link's fragment, and nowhere else in a URL, and the link MUST be one that a person copies and pastes, never one that the interface follows or offers to follow ([ING-31](./episode-ingest.md#datasets-that-collect-episodes)).

_Why:_ each of these is read by more people than the secret is meant for. A fragment is read by fewer: no request carries it, so no server, no proxy and no `Referer` header sees it. A browser that opens the link may still keep it in its history. The exception is accepted because what such a leak gives is bounded: the key reaches one dataset, a person can revoke it ([ING-3](./episode-ingest.md#versions-and-access)), and the page that the link opens tells them to ([UI-110](./legacy-app.md#library)).

_Today:_ `pixano server run` takes the S3 secret key as an option, which puts it in the arguments of the process when it is given that way (`--aws-secret-key`, `src/pixano/cli/server.py`). The app and the worker write the errors of their PostgreSQL client to the log as they are (`src/pixano/api/routers/health.py`, `src/pixano/api/jobs/`, `packages/pixano-worker/src/pixano_worker/__main__.py`); [API-92](./rest-api.md#health) says what such an error can name. `POST /inference/connect` no longer takes a key in its URL (ARCH-31), but not every adapter of an external provider keeps its key out of the URLs it calls (`src/pixano/inference/providers/`).

### Repository, packages and frontend

**ARCH-43 (target).** This repository MUST hold every Python component: `pixano` (the SDK and the command line), `pixano-api`, `pixano-worker`, `pixano-inference` with its model plug-ins, and `pixano-mcp`. It also holds `specs/` and the docs for users (`docs-astro/`).

_Why:_ a contract between two components then changes in one pull request, with its spec and its docs. No Compose file has to build from a checkout beside this one.

_Today:_ `pixano`, with the API inside it, `pixano-worker`, `specs/` and `docs-astro/` are here. `pixano-inference` is a repository of its own: Pixano depends on its published package (`pyproject.toml`), and the Compose file builds its image, unmodified, from a checkout beside this one (`docker-compose.inference.yml`). `pixano-mcp` does not exist.

**ARCH-44 (target).** Each component MUST be delivered as its own OCI image, and each Python package MUST have its own `pyproject.toml` and its own distribution on PyPI.

_Why:_ a deployment then takes only the parts it runs, and each one builds fast.

_Today:_ two packages, `pixano` (with the API) and `pixano-worker`, and two images, the app's and the worker's (`dockerfiles/`, `packages/pixano-worker/Dockerfile`). Neither the worker's package nor its image is published yet. The `Publish` workflow publishes the wheel of `pixano`, the image of `dockerfiles/Dockerfile` and the docs site, and nothing of the worker (`.github/workflows/publish.yml`). `RELEASING.md` lists the worker's package under "Transition".

**ARCH-45 (target).** The build of the `pixano` package MUST NOT call Node or pnpm, and its wheel MUST NOT contain frontend files.

_Why:_ a frontend build of several gigabytes must not be what breaks the wheel of the Python SDK.

_Today:_ the build hook of the wheel runs pnpm and builds both frontends into it (`hatch_build.py`). `pip install pixano` then gives a server with its interface.

**ARCH-46 (target).** In CI, a heavy job (the tests of the model plug-ins, the legacy app, the Docker images) MUST run only when the paths it covers change, and the checks that a pull request requires MUST keep the same names whatever runs.

_Why:_ in a repository of several components, a contributor must not wait for the tests of what they did not touch. And a required check that does not report blocks the pull request.

_Today:_ `backend.yml`, `frontend.yml` and `docker.yml` each end in one job that gathers the others: `Backend`, `Frontend` and `Docker`. Their path filters, and those of `docs.yml`, apply to a push only: a pull request runs every job of these four workflows. `version.yml` is the only workflow with a path filter on its pull requests: it runs only when `VERSION` changes, and writes the new version into the branch (`.github/workflows/`).

**ARCH-47.** `pixano` and `pixano-worker` MUST import nothing from `pixano-inference` but `pixano_inference.schemas` and `pixano_inference.client`.

_Why:_ the app, and a worker without a GPU, must not pull Ray Serve or a model framework.

**ARCH-48 (target).** `pixano.schemas` MUST hold the schemas and nothing else: Pydantic models and Lance models, with the types and the names they need. It MUST NOT import a library that no model is made of: OpenCV, pycocotools, FastAPI, anything of the interface.

_Why:_ the schemas are what every component and every pipeline imports, also on a machine with no display.

_Today:_ importing `pixano.schemas` no longer imports OpenCV or pycocotools. `src/pixano/features/utils/image.py` imports them inside the functions that call them, and `tests/test_import_boundaries.py` checks it. Beside Pydantic, LanceDB and PyArrow, importing `pixano.schemas` still imports NumPy, Pillow and shortuuid. It also imports modules of `pixano` that are not schemas: `pixano.features.utils` (boxes, images, creators), `pixano.features.pyarrow_utils` and `pixano.utils`. The models carry code that is not a schema, and that needs these libraries: opening an image, converting a mask, projecting a box, making an identifier. Making a video without its sizes also probes the file with `ffprobe`, through `pixano.datasets` (`src/pixano/schemas/views/video.py`).

**ARCH-49 (target).** `pixano-inference` MUST NOT import `pixano`.

_Why:_ the model server must install and run on its own.

_Today:_ `pixano-inference` is not in this repository (ARCH-43).

**ARCH-50 (target).** `pixano-mcp` MUST import from `pixano` only its HTTP client and its wire schemas.

_Why:_ it is a client of the API (ARCH-33), and must not carry the API's internals, the SQL layer or Lance.

_Today:_ `pixano-mcp` does not exist.

**ARCH-51 (target).** CI MUST check the import rules ARCH-47 to ARCH-50.

_Why:_ an import boundary that nothing checks is crossed within weeks. A repository of several packages must not become one program.

_Today:_ `tests/test_import_boundaries.py` checks ARCH-47 and ARCH-48. For ARCH-47, it reads every Python file of `src/pixano/` and `packages/pixano-worker/src/`, and refuses an import of `pixano_inference` other than its client and its schemas. For ARCH-48, it imports `pixano.schemas` in a new interpreter. OpenCV, pycocotools, FastAPI, Starlette and Uvicorn must not be imported, whoever imports them. A module of `pixano` that it imports must import no other library but Pydantic, LanceDB, PyArrow and `typing_extensions`, and NumPy, Pillow and shortuuid, which the test lists until they are gone; what these libraries import in turn is not checked. CI runs it with the other tests of `tests/`, in the `Test` job of `.github/workflows/backend.yml`, on every pull request to `main` and `release/**`. ARCH-49 and ARCH-50 are not checked: `pixano-inference` is not in this repository, and `pixano-mcp` does not exist. The check of ARCH-48 sees only what is imported with `pixano.schemas`, not an import inside a function. The check of ARCH-47 does not see an import by a name that is not written in the code.

**ARCH-52.** `pixano-api` MUST serve the legacy app (`ui/apps/pixano`), until the desktop application can replace it.

_Why:_ annotation work must not stop while the new interface is built.

**ARCH-53 (target).** This repository MUST hold one frontend only, the legacy app. The new UI (`ui/apps/web`) and the switch between two interfaces (`ACTIVATE_UI_V1_0` and its cookie) MUST NOT be in it.

_Why:_ the new interface is rebuilt as a desktop application, in a repository of its own. Two interfaces in one wheel double the build, and the switch ties the API to a cookie.

_Today:_ `ui/apps/web` is here, and it is built into the wheel. The server shows it when `ACTIVATE_UI_V1_0` is true and the browser asked for it with the cookie `pixano_ui_version` (`src/pixano/api/serve.py`). The legacy app asks `GET /app/ui` whether to show its button that switches to the new UI (`src/pixano/api/routers/ui.py`).

**ARCH-54 (target).** `pixano-api` MUST NOT depend on the interface that calls it. Every feature MUST be reachable through an HTTP or SSE endpoint that is documented and versioned. The clean-up of the trash is the one exception, until ARCH-35 is reached: no endpoint may remove a dataset for good while Pixano does not know who calls it ([DATA-79](./data-model.md#deleting-a-dataset), target). The allowed origins MUST be set by configuration. No feature MUST depend on a cookie of the same origin, or on a path of the machine where the server runs.

_Why:_ a desktop application on an engineer's machine must work against a Pixano on that machine, in the lab or in the cloud.

_Today:_ the allowed origins are set by configuration already (`cors_origins`, `src/pixano/api/main.py`). The switch between interfaces uses a cookie, an import takes a path of the server as its source and an export as its destination, and the paths of the routes carry no version. Indexing and compacting an existing dataset on demand (`pixano data optimize`) and `pixano data fix-creation-dates` exist in the command line only (`src/pixano/cli/data.py`).

### Observability

**ARCH-55 (target).** Every long-running component MUST answer two questions apart: "is the process alive" (`/health/live`, or a heartbeat), and "can it serve", which tests what it depends on (`/health/ready`).

_Why:_ a route that always answers `ok` hides a broken dependency, and defeats the readiness probes of Kubernetes.

_Today:_ the app answers both. `GET /health/live` tests nothing but that the process answers. `GET /health/ready` tests the storage of the library, and PostgreSQL when it is configured. It answers 503, and names what is missing, while one of them does not answer (`src/pixano/api/routers/health.py`). It reports the inference too, under `degraded`, and never fails because of it (ARCH-59). The app keeps `GET /health`, which tests nothing, and the Compose file still probes it (`src/pixano/api/main.py`, `docker-compose.yml`). The worker has its heartbeat file only, read by `pixano_worker.healthcheck`. The heartbeat says that its event loop turns, and nothing tests whether it can serve.

**ARCH-56 (target).** Every component MUST write its logs as JSON, with the identifiers that tie the lines together: the request, the job, the worker, the dataset.

_Why:_ plain text logs from several replicas cannot be searched or joined.

_Today:_ the logs are plain text, and a request has no identifier.

**ARCH-57 (target).** Every component MUST export OpenTelemetry traces and Prometheus metrics.

_Why:_ a slow request crosses the API, a worker and a provider. Without traces, nobody can say where the time went.

_Today:_ none does.

**ARCH-58 (target).** On `SIGTERM`, every component MUST stop within a bounded time, finish or hand back its work, and release its leases.

_Why:_ a cluster stops containers all day. A component that dies with a lease in hand blocks the work until the lease expires.

_Today:_ on `SIGTERM` or `SIGINT`, the worker stops claiming, gives the chunks in flight 30 s to finish, then hands the rest back to the queue (`packages/pixano-worker/src/pixano_worker/__main__.py`, `packages/pixano-worker/src/pixano_worker/runner.py`). The app sets no handler of its own: its import, export and embeddings jobs run in daemon threads of its process, which stop with it. A job whose recorded process is no longer alive is marked interrupted, or cancelled when its cancel was requested, at the app's next start when its library is the local `library` directory of its data directory, and by any run of `pixano data jobs` (`src/pixano/datasets/io/jobs.py`, `src/pixano/api/main.py`, `src/pixano/cli/data.py`).

## The repository today

This section describes the code as it is. It changes each time a target rule loses its mark.

| Component                   | Where it lives                                                                | Started by                     | What it reaches, and how it is told                                                                                                                                                                                                                     |
| --------------------------- | ----------------------------------------------------------------------------- | ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| The app (API and interface) | `src/pixano/`, the package `pixano`                                           | `pixano server run <data_dir>` | PostgreSQL (`PIXANO_DATABASE_URL`, optional), the inference (`--pixano-inference-url`, and the providers that `POST /inference/connect` registers, external ones included), the Hugging Face Hub for an import, the storage (the data directory, or S3) |
| `pixano-worker`             | `packages/pixano-worker/`, a package with its own lockfile, built on `pixano` | `pixano-worker`                | PostgreSQL (`PIXANO_DATABASE_URL`), the inference (`PIXANO_INFERENCE_URL`, `PIXANO_INFERENCE_API_KEY`), the storage (`PIXANO_LIBRARY_DIR`, `PIXANO_MEDIA_ROOT`, `PIXANO_INFERENCE_MEDIA_ROOT`)                                                          |
| PostgreSQL                  | The image `postgres:16`, in `docker-compose.yml`                              | Compose, or by hand            | Nothing                                                                                                                                                                                                                                                 |
| The inference               | The repository `pixano-inference`; `docker-compose.inference.yml` builds it   | Compose, or by hand            | The media, under the roots it declares (`PIXANO_INFERENCE_MEDIA_ROOTS`), and the `http(s)://` URLs it is sent (a 0.7.1 server refuses `s3://`); the internet, for its weights at its first start                                                        |

- **The stack.** `docker-compose.yml` starts PostgreSQL, the app and the worker. `docker-compose.inference.yml` adds an inference built on the machine. Each service runs a program that can also be started by hand, with the same variables and options: a PostgreSQL server, `pixano server run` on a directory made by `pixano init`, `pixano-worker` and `pixano-inference`. `.env.example` lists the addresses the stack uses.
- **The repository.** `src/pixano/` holds the backend: `api`, `cli`, `datasets`, `inference`, `features`, `schemas`, `statistics`, `utils`. `packages/pixano-worker/` holds the worker. `ui/` is a pnpm and Turbo workspace with two apps. `docs-astro/` holds the docs for users, and `specs/` the specs, but for those of the jobs and of import and export, still in `docs/specs/` until they move (`specs/README.md`). `docker/inference/` holds the model list that the inference overlay mounts.
- **The two frontends.** `ui/apps/pixano` is the legacy app, and the one the server serves. `ui/apps/web` is the new UI: the server shows it only when `ACTIVATE_UI_V1_0` is true and the browser asked for it. The two apps share no code.
- **The wheel.** `uv build` runs `hatch_build.py`. It runs `pnpm install --frozen-lockfile`, then builds the legacy app, then the new UI. Both builds go into the wheel, under `pixano/api/legacy_dist` and `pixano/api/dist`. An editable install skips the hook.
- **The command line.** The package `pixano` has one console script, `pixano` (`pixano.cli:main`): `pixano init`, `pixano server run`, and `pixano data` with `import`, `export`, `formats`, `optimize`, `jobs` and `fix-creation-dates`. `pixano dataset` is another name for `pixano data`. The package `pixano-worker` has one too, `pixano-worker` (`pixano_worker.__main__:main`).

```mermaid
flowchart LR
    UI["Legacy app (ui/apps/pixano), in the browser"]
    APP["The app: pixano server run (src/pixano)"]
    W["pixano-worker (packages/pixano-worker)"]
    PG[("PostgreSQL: the queue of jobs, and the history of the runs once JOB-163 is reached")]
    L[("Storage: Lance tables and media files")]
    INF["pixano-inference (its own repository)"]
    CLI["pixano command line (src/pixano/cli)"]

    UI -->|"HTTP and SSE"| APP
    APP -->|"SQL: submit, read, cancel and retry jobs"| PG
    CLI -->|"SQL: read the declared kinds, submit follow-ups"| PG
    W -->|"SQL: claim work, write events, and read and record the history once JOB-165 is reached"| PG
    PG -.->|"LISTEN/NOTIFY"| APP
    APP <-->|"read and write"| L
    W <-->|"read and write"| L
    CLI <-->|"read and write"| L
    APP -->|"HTTP"| INF
    W -->|"HTTP: paths, URLs or bytes"| INF
    INF -.->|"reads media by path"| L
```

## The target

```mermaid
flowchart TB
    subgraph Presentation["1. Presentation and SDK"]
        DESKTOP["Desktop application (target, its own repository)"]
        LEGACY["Legacy app (ui/apps/pixano), served by pixano-api until the desktop application replaces it"]
        CLI["pixano command line and Python SDK"]
        PY["Training loaders (PyTorch, JAX)"]
    end

    subgraph Repo["The pixano repository"]
        subgraph Agentic["2. Agents"]
            MCP["pixano-mcp (packages/pixano-mcp): Streamable HTTP, stdio"]
        end

        subgraph Control["3. Control and queries"]
            API["pixano-api (src/pixano/api): several replicas, no state"]
            CACHE[("Read-through cache: can be lost")]
            PG[("Production database, PostgreSQL or SQLite: catalogue, snapshots, jobs, leases, workers, composed statistics, providers, rights, audit")]
            API <-->|"hit or miss"| CACHE
            API <-->|"SQL through one layer, LISTEN/NOTIFY on PostgreSQL"| PG
        end

        subgraph Execution["4. Execution"]
            W_IO["pixano-worker: import, export, formats"]
            W_GPU["pixano-worker: embeddings, detection, segmentation, tracking"]
            W_EDGE["pixano-worker on a lab machine: calls out only"]
        end

        subgraph Inference["6. Inference"]
            PINF["pixano-inference (packages/pixano-inference): GPU pools, model plug-ins"]
        end
    end

    subgraph External["Outside"]
        AGENTS["AI agents"]
        EXT["External providers (vLLM, OpenAI, Gemini, Ollama)"]
    end

    subgraph Data["5. Data"]
        LANCE[("Lance on S3, MinIO or POSIX: tables, vectors, time series, media, manifests")]
    end

    DESKTOP -->|"HTTPS, SSE, media by Range (bearer token, signed URL)"| API
    LEGACY -->|"HTTPS, SSE, media by Range"| API
    CLI -->|"HTTPS (bearer token or API key)"| API
    CLI -.->|"SQL through the same layer: pixano init and pixano data, on the machine of pixano-api"| PG
    AGENTS --> MCP
    MCP -->|"HTTPS (scoped token)"| API

    PY -.->|"reads published snapshots straight from the storage"| LANCE

    API <-->|"reads on a cache miss, writes under a lease"| LANCE
    API -->|"interactive calls (key, signed media URL)"| PINF
    API -->|"interactive calls (key)"| EXT

    W_IO -->|"HTTPS: claim, heartbeat, lease"| API
    W_GPU -->|"HTTPS: claim, heartbeat, lease"| API
    W_EDGE -->|"HTTPS: claim, heartbeat, lease"| API

    W_IO <-->|"reads, writes under a lease"| LANCE
    W_GPU <-->|"reads, writes under a lease"| LANCE
    W_GPU -->|"batch calls (key, bytes or blob reference)"| PINF
    W_GPU -->|"batch calls (key)"| EXT
```

| Plane                     | What is delivered                                | Where it lives                                                            | Talks to                                                                                                      |
| ------------------------- | ------------------------------------------------ | ------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------- |
| Presentation (target)     | The desktop application                          | Its own repository, rebuilt from `ui/apps/web`                            | `pixano-api`                                                                                                  |
| Presentation (until then) | The legacy app, inside the image of `pixano-api` | `ui/apps/pixano/`                                                         | `pixano-api`                                                                                                  |
| SDK and command line      | The package `pixano`, with no interface in it    | `src/pixano/{schemas,datasets,inference,cli,db,utils}/`                   | `pixano-api`; Lance, to read published snapshots; the production database, for `pixano init` and `pixano data` (ARCH-6) |
| Agents                    | `pixano-mcp`: an image and a package             | `packages/pixano-mcp/` (does not exist yet)                               | `pixano-api`                                                                                                  |
| Control and queries       | `pixano-api`: an image, with its cache           | `src/pixano/api/`                                                         | The production database, through the SQL layer; the cache, Lance, the providers                               |
| Execution                 | `pixano-worker`: an image and a package          | `packages/pixano-worker/`                                                 | `pixano-api`, Lance, the providers                                                                            |
| Inference                 | `pixano-inference`: an image and packages        | `packages/pixano-inference/` (today in the repository `pixano-inference`) | Nothing: it receives bytes, signed URLs or references to blobs                                                |

## Open questions

About the target:

- **Lance blobs read by `pixano-inference`.** For batch jobs over terabytes, should `pixano-inference` read a blob of Lance by its address (dataset, table, row, version) straight from the storage? Or is a stream from `pixano-worker`, with references to external URIs, enough?
- **Where the cache of the API lives.** Does it start in the process, or on a local disk, with the standard HTTP headers for a proxy and for the desktop client? Or does it also need a shared store (Redis, Valkey) for the summaries, when there are several replicas?
- **Release tags.** Once `pixano-inference`, `pixano-worker` and `pixano-mcp` are published from this repository, does each package get its own tag (`pixano-vX.Y.Z`, `pixano-worker-vX.Y.Z`), or do all share one version?
- **Several tenants.** Do the first rights apply to projects and datasets inside one organization, or does Pixano isolate tenants from the start (PostgreSQL schemas or rows, S3 prefixes, queues of workers)?
- **Lance Namespace.** Should the control plane also expose a `lance-namespace` REST catalogue, so that Spark, Ray and DuckDB open a Pixano dataset by its URI?
- **Video codecs a browser cannot play.** The desktop application decodes more codecs. For the legacy app, are AV1, HEVC and the raw images of sensor bags transcoded by a job, which stores an H.264 copy beside the raw media in Lance? Or are they left to the desktop application?
- **Starting everything on one machine.** On SQLite, `pixano init` then `pixano server run` start the control plane with nothing else to install (ARCH-5, ARCH-60). Once the queue runs on SQLite (ARCH-2), what starts the worker and the inference beside them: `docker compose up`, a `pixano stack up`, or the server itself?
- **A database ahead of its code.** ARCH-7 refuses a database that is not set up or is behind. What does a release do on a database that a later release migrated: refuse it too, or run when the later migrations keep it working, as [JOB-164](./jobs.md#the-history-of-the-runs) (target) lets a worker that was rolled back? And what stops a worker from before ARCH-7, which knows only its own mark of the version ([JOB-6](./jobs.md#the-queue-and-its-schema)), on a database that `pixano init` took over (ARCH-61)?
- **The commands that connect themselves, and the audit log.** `pixano init` and `pixano data` call no route (ARCH-6), so nothing authenticates the person who runs them (ARCH-35). What does the audit log record of what they change?
- **The SQL layer and the SDK.** The layer is part of the package `pixano` (ARCH-6). Does everyone who installs it for a training loader also install SQLAlchemy, Alembic and a PostgreSQL driver, or are they an extra that the API and the command line ask for?
- **An import called from Python.** `pixano data import` and `import_dataset` are one path ([IO-1](./import-export.md#formats-and-their-plug-ins)), and ARCH-6 gives the SQL layer to the commands, not to the SDK. Called from a script on the machine of `pixano-api`, with its settings, does `import_dataset` use the SQL layer as the command does, or go through `pixano-api` as the rest of the SDK does?
- **The air gap.** How is ARCH-4 checked: by a CI job that runs the stack with no way out to the internet?
- **Parity.** What must the desktop application do before it replaces the legacy app (ARCH-52), and who says that it does?
- **What is flattened today.** Which data does the code still flatten, at import or in storage (ARCH-16)? The answer is a measurement, to be made with the `DATA` spec.
- **The code that the models carry.** Where do the methods that are not a schema go, once `pixano.schemas` holds schemas only (ARCH-48): opening an image, converting a mask, projecting a box? They are part of the Python API today. The answer comes with the `DATA` spec.
- **The worker without the inference.** Does ARCH-59 hold for `pixano-worker` too? Today it refuses to start when `PIXANO_INFERENCE_URL` is not set (`packages/pixano-worker/src/pixano_worker/config.py`), also to run the kinds that call no model.

Details that this spec leaves to the spec of a part:

- `DATA` and `API`: what a person's save does when it meets a write lease (ARCH-14). The proposal is a short, bounded wait, then a 409.
- `API`: the cache headers of the media (`ETag`, `Cache-Control`), and how the version of the API appears in the routes (ARCH-19, ARCH-54).
- `JOB`: the routes of the worker API, and the shape of a claim, a heartbeat and a lease (ARCH-24 to ARCH-28). The proposal is a group of routes under `/internal/v1/worker/`.
- `INF`: how bytes reach `pixano-inference` (ARCH-21). The proposal is a multipart route, `/binary`.
- `IO`: which formats Pixano ships, and in which order: LeRobot v2 and v3, MCAP and ROS 2 bags, RLDS and HDF5, simulator rollouts, beside COCO and Pixano JSONL (ARCH-16, ARCH-17).

## Decision log

- 2026-11-22: first version. The target architecture in six planes, with the rules that the code already follows, and the target rules marked (`ARCH-1` to `ARCH-58`) ([#866](https://github.com/pixano/pixano/pull/866)).
- 2026-11-22: `pixano.schemas` holds schemas only, Pydantic and Lance models (ARCH-48). `pixano-api` starts, is ready and serves what needs no model when the inference cannot be reached (ARCH-59) ([#867](https://github.com/pixano/pixano/pull/867)).
- 2026-11-26: every export and training view records the source snapshot and the user's selection for replay (ARCH-18) ([#876](https://github.com/pixano/pixano/pull/876)).
- 2026-12-02: moved from `specs/architecture.md` to `specs/architecture/overview.md`, next to the other specs of the parts. No rule changes ([#884](https://github.com/pixano/pixano/pull/884)).
- 2026-12-02: the words of this spec define a Lance table, a PostgreSQL table and a SQLite table, for every spec, and the manifest, ARCH-15 and the `_Today:_` line of ARCH-26 say which kind of table they mean. No rule changes its meaning ([#878](https://github.com/pixano/pixano/pull/878)).
- 2026-12-07: the `_Today:_` lines of ARCH-2, ARCH-4 to ARCH-6, ARCH-8, ARCH-10, ARCH-12, ARCH-14 to ARCH-16, ARCH-18 to ARCH-21, ARCH-23, ARCH-29 to ARCH-31, ARCH-38, ARCH-40 to ARCH-42, ARCH-44, ARCH-46, ARCH-48, ARCH-51, ARCH-53 to ARCH-55 and ARCH-58, and the section "The repository today", describe the code as it is now. ARCH-17 carries the mark `(target)`: export does not find its formats through the registry yet. No rule changes what it requires ([#896](https://github.com/pixano/pixano/pull/896)).
- 2026-12-07: once [JOB-163](./jobs.md#the-history-of-the-runs) to JOB-165 (targets) are reached, PostgreSQL also holds the history of the worker's runs, in a schema of its own, `pixano_history`, which changes only through migrations that are numbered and only go forward (ARCH-7). Until ARCH-6 is reached, the worker owns that schema and migrates it, as it owns the queue's: an interim that gives the worker more SQL to send before ARCH-6 takes it away. Then both schemas move to `pixano-api`, with their migrations. The definition of a PostgreSQL table, the `_Today:_` lines of ARCH-5, ARCH-6 and ARCH-7 and the diagram of [The repository today](#the-repository-today) say so; no rule changes its meaning. Decided by @vmulet-benzo, for @jrabary to approve ([#878](https://github.com/pixano/pixano/pull/878)).
- 2026-12-22: the key of a collection link travels in the link's fragment, which no request carries, in a link that is pasted and never followed: the one secret that a URL may hold (ARCH-42 amended; [ING-31](./episode-ingest.md#datasets-that-collect-episodes), target) ([#924](https://github.com/pixano/pixano/pull/924)).
- 2026-12-22: the state of the control plane lives in one SQL database, the production database, whose engine is PostgreSQL or SQLite, reached through one SQL layer built on SQLAlchemy (ARCH-5 amended). This replaces "PostgreSQL only", of 2026-11-22: every deployment still runs every plane, and a deployment on SQLite runs no job of the queue until the queue runs on SQLite, after the worker gets its work from `pixano-api`, and import and export stay out of the queue until then, so that both engines run them the same way (ARCH-2 amended). That layer, in the package `pixano`, is the only code that connects: in `pixano-api`, and in `pixano init` and `pixano data` on its machine (ARCH-6 amended). That layer owns the schema, which changes through Alembic migrations that only `pixano init` applies, before the worker stops sending SQL and without waiting for it; a server refuses a database that is not set up or is behind, and waits for one that does not answer (ARCH-7 amended). `pixano init` sets up the database, a SQLite file in the data directory by default, and lays out no folder (ARCH-60, new). A run that is cut off is run again, from the versions that the database recorded. It takes over in place what the worker installed, with its jobs and its history, and refuses a version that it does not know without advising to drop it (ARCH-61, new). It is a step of its own, that no start command runs (ARCH-62, new). Pixano creates the folder of the default library once, and the database remembers it, so that lost storage shows (ARCH-63, new). On SQLite, where nothing notifies the server of what a command changed, it checks the database before it serves a dataset from a cache (ARCH-20 amended). ARCH-10, ARCH-13 and ARCH-33, the `_Why:_` lines of ARCH-9, ARCH-14 and ARCH-50, the words of this spec, and the diagram and the table of [The target](#the-target), name the production database where they named PostgreSQL. The words now define the product and the production database. Decided by @jrabary ([#925](https://github.com/pixano/pixano/pull/925)).
- 2026-12-23: decided by @jrabary: only a published snapshot has a manifest, and the production database alone describes a live dataset, which is recovered from a backup of it (ARCH-13 amended). A dataset is never migrated from one layout to another (ARCH-15 amended; [DATA-65](./data-model.md#layout-version), target). Proposed here, for @jrabary to approve: until the worker gets its work from `pixano-api`, the SQL layer runs in it too, since it reads and changes the description of the datasets (ARCH-6 amended) ([#931](https://github.com/pixano/pixano/pull/931)).
- 2026-12-25: decided by @jrabary: the statistics that people compose are state of the control plane, in the production database (ARCH-5 amended; [JOB-131](./jobs.md#the-statistics-kind), target). The library then holds datasets only, and ARCH-63 no longer rests on a statistic written in it. The diagram of [The target](#the-target) follows ([#931](https://github.com/pixano/pixano/pull/931)).
- 2026-12-27: the `_Why:_` line of ARCH-42 says that the key of a collection link reaches one dataset, which has no incarnations any more ([DATA-67](./data-model.md#storage-roots-platform-and-catalogue), target). Proposed here, for @jrabary to approve: until callers are authenticated, the clean-up of the trash is a command, neither a job nor a route (ARCH-23 and ARCH-54 amended; [DATA-79](./data-model.md#deleting-a-dataset), target) ([#941](https://github.com/pixano/pixano/pull/941)).
- 2026-12-30: decided by @jrabary: when a library or a dataset is not there, Pixano stops and says so, and does no more. It does not guard against a folder that goes between the check and the write (ARCH-63 amended, and its `_Today:_` line brought up to date). Proposed here, for @jrabary to approve: the check covers the folder of the dataset and that of its database, before a write too, and may be made again after a failure, to say that the storage was lost ([#952](https://github.com/pixano/pixano/pull/952)).
