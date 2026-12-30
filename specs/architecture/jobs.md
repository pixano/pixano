# Worker and jobs

**Status:** Draft
**Owner:** @vmulet-benzo
**Last agreed change:** 2026-12-29
**Covers:** `packages/pixano-worker/`, `src/pixano/api/jobs/`, `src/pixano/api/routers/jobs.py`, `src/pixano/statistics/`, and the table of the composed statistics in `src/pixano/db/`

## Purpose and concepts

Pixano runs long work over a whole dataset as jobs: embeddings, detection, segmentation, video tracking, statistics. A job runs in `pixano-worker`, in the background, while people keep annotating in the interface. The app records the request, the worker splits it and runs it, and the interface follows its progress.

This spec covers the queue of jobs and the history of the runs in PostgreSQL, the worker process, the routes of the app that submit and follow jobs, what the follow-ups of an import become on the queue (`src/pixano/api/jobs/follow_ups.py`), each job kind, and the contract every kind follows. It also covers how a statistic is composed (`src/pixano/statistics/`), since the statistics job computes it.

Other specs cover the rest. What the rows of a dataset hold, and the values `review_status` takes, belong to [`data-model.md`](./data-model.md) (`DATA`). What a person's edit or review does to a model's row, the explorer, the overview and the statistics routes belong to the REST API spec, [`rest-api.md`](./rest-api.md) (`API`). Choosing among the proposals of several models, merging them, and deleting an annotation or an entity belong to a person's review and to other processes, never to a job (JOB-84, target). The Jobs panel and the other screens belong to the legacy app spec (`UI`). How a model server serves a model belongs to the inference spec (`INF`). The import engine belongs to the import and export spec (`IO`), and so do when and how an import asks for its follow-ups, from the command line or the API, with the settings that decide it; this spec takes them from the moment they are fitted to the dataset the import wrote.

This spec obeys every rule of [`overview.md`](./overview.md) ([ARCH-1](./overview.md#between-the-specs)). Several of its target rules are about this part of Pixano: one production database, on PostgreSQL or SQLite, that one SQL layer reaches (ARCH-5, ARCH-6), versioned migrations that only `pixano init` applies, and that take over what the worker installed (ARCH-7, ARCH-60, ARCH-61), a pool of connections (ARCH-10), write leases with fencing tokens (ARCH-14, ARCH-27), every long operation as a job (ARCH-23), a worker that gets its work from the API (ARCH-24), kinds found as plug-ins (ARCH-25), a registry of live workers (ARCH-26), fair sharing and a cap per model (ARCH-28), media in Lance and never as base64 in JSON (ARCH-12, ARCH-21), health routes and graceful stops (ARCH-55, ARCH-58), providers stored in the control plane (ARCH-29). Targets of [`data-model.md`](./data-model.md) are about it too: row identifiers derived from the job (DATA-15), run-level provenance (DATA-16), videos stored as video (DATA-23), compaction and indexes as maintenance jobs (DATA-49), the canonical Lance tables a person or a job writes into, created with the dataset (DATA-54). This spec decides nothing against them. Where a rule describes today's code in a way one of these targets will change, it says so with "until" and the target, and binds only until that target is reached; it also has its own target rules, each with its `_Today:_` line. The queue and the history stay on PostgreSQL until the queue runs on SQLite (ARCH-2): a rule that names PostgreSQL, or that rests on something that only PostgreSQL does, such as an identifier of type `uuid` that the database generates, binds until then, and the spec PR that puts the queue on SQLite amends it.

The words this spec uses:

- A **task** is the processing of one unit: a medium for embeddings, detection and segmentation, a frame of a video for tracking, a record for statistics. Each kind says what its task is.
- A **job** is one kind of processing run over one dataset. It is made of N tasks.
- A **chunk** is a batch of tasks: the unit a worker claims, runs and completes. Its **payload** says what it holds, in a form only its kind reads.
- The **final chunk** is the chunk that runs a kind's closing step, `finalize`, once every other chunk of its job is done. It holds no task.
- A **job kind**, or **kind**, is a plug-in of the worker: it brings its parameters, splits a job into chunks, processes a chunk and writes its result.
- The **engine** is what the worker does whatever the kind: claiming, leases, retries, recovery, progress, cancellation, and the history of the runs.
- A **Lance table** is a table of a dataset in LanceDB: its records, its views, its time series, its entities, its annotations, its embeddings or its statistics. Every Lance table of a dataset but the per-model embeddings tables (`embeddings_<space_id>`) is **canonical**, named after its family of rows ([DATA-2](./data-model.md)). The library's `statistic_definitions` is a Lance table too, until JOB-131 (target) is reached. A kind reaches a Lance table only through the reader and the writer (JOB-81).
- A **queue table** is a table of the queue, a PostgreSQL table until the queue runs on SQLite ([ARCH-2](./overview.md#topology-and-deployment), target). The queue tables live in the **queue's schema**, the PostgreSQL schema `pixano_jobs` (JOB-3). The engine and the app read and write them; a kind never does. Pixano's schemas (`pixano.schemas`) are another thing: they say what the rows of a Lance table hold. So is a kind's parameter schema, the JSON schema of its parameters (JOB-143).
- The **history of the runs**, or **history**, is what the worker keeps of its jobs once the queue forgets them: a **run** for each job it planned or refused at planning, and the requests each run processed (JOB-163). Its tables live in the **history's schema**, the PostgreSQL schema `pixano_history`, until the queue runs on SQLite too (JOB-164). The engine alone reads and writes them; the app and a kind never do (JOB-164, JOB-165). A run is not the provenance run a dataset is to keep ([DATA-16](./data-model.md), target).
- **Planning** is the split of a job into chunks, by its kind, in the worker. **Preparing** is the kind's `prepare` step, run once per job after planning.
- A **lease** is the time during which one worker holds a chunk, or a job it plans. A lease that is not refreshed expires, and another worker can take the work.
- An **attempt** is one claim of a chunk. The count of attempts, `attempts`, is also the chunk's **fencing token**: a write about a chunk carries the attempt it was claimed at, and is refused once the chunk was claimed again.
- A failure is **transient** when the same chunk may pass later, **of an item** when one item of the chunk is at fault, and **fatal** otherwise.
- The **quarantine** is the list of the items a job could not process, each with its reason.
- A chunk's **outcome** says what each of its tasks became: **produced**, **skipped** (the computation does not apply to it, which is not a failure) or **quarantined**.
- A chunk's **weight** says how many times the worker's time limit it may run.
- A **follow-up** is a job an import queues once its data is in: the embeddings job, the statistics job, the playback job ([IO-154](./import-export.md#follow-ups-after-an-import), target).
- A **medium** is one view of a record: an image, a video, a point cloud, a text. Its **designation** is how a medium is named to the inference: a path, a URL, or its bytes.
- A kind's **key** is the item its output is about: an image for detection and segmentation, a video and an entity for tracking. The identifiers of its rows derive from it (JOB-83), and a rerun is decided key by key, box by box for segmentation (JOB-161).
- A kind's **prompt** is what it sends the inference about a key, beside the medium and the parameters: nothing for detection, the boxes of the image for segmentation, the entity's annotation on its keyframe for tracking.
- A kind's **request** is what it asks its model about a key: the kind, the parameters its provenance records (JOB-152), the model's name among them, the key and the prompt, and for tracking the first frame of the video's chunk where JOB-190 (target) says. Two jobs that ask the same about the same key make the same request, which a digest of all of them identifies.
- A **model's row** is a row whose `source_type` is `model`. A row is **reviewed** when a person accepted it ([DATA-14](./data-model.md)).
- **A person's work** is a row no model produced, or a model's row a person accepted. A tracking job that names no entity starts from it (JOB-115, JOB-117).
- A **workflow** is a chain of jobs. Pixano has none yet: two jobs that depend on each other are run one after the other, by hand.

## Rules

### Between the worker and the app

**JOB-1.** `pixano-worker` MUST NOT import `pixano.api`, and `pixano` MUST NOT import `pixano_worker`. The worker MAY import the rest of the `pixano` package (its schemas in `pixano.schemas`, its dataset layer, its statistics). Until a registry of live workers exists ([ARCH-26](./overview.md#execution-plane), target), the queue table `job_kinds` MUST be the only way the app learns what a worker runs.

_Why:_ the worker runs on a machine of its own, and needs Pixano's schemas and the dataset layer to write rows, not the web app. The weight of `pixano` is in the dependencies of LanceDB, which the worker needs anyway: a package shared apart would save 7 % of it.

**JOB-2.** The queue MUST be Pixano's own. Until the queue of jobs runs on SQLite ([ARCH-2](./overview.md#topology-and-deployment), target), it MUST have a PostgreSQL schema of its own. A queue library that owns the worker's loop MUST NOT replace it.

_Why:_ a cap on the calls in flight per model, which [ARCH-28](./overview.md#execution-plane) (target) gives the control plane, needs a claim that hands out a chunk only when a slot of its model is free. Procrastinate, evaluated, owns that loop, adds four PostgreSQL tables to the queue tables, and has no notion of a job made of N chunks.

### The queue and its schema

**JOB-3.** Until the queue of jobs runs on SQLite ([ARCH-2](./overview.md#topology-and-deployment), target), the queue, the state of each job and its events MUST live in PostgreSQL, in the schema `pixano_jobs` (`packages/pixano-worker/src/pixano_worker/sql/schema.sql`).

_Why:_ a worker that restarts needs no replay: the pending work is in the database. A schema of its own keeps the queue apart from what the control plane adds later ([ARCH-5](./overview.md#control-plane), target). Today it holds six queue tables: `schema_version`, `job_kinds`, `jobs`, `job_chunks`, `job_items` and `job_events`.

**JOB-4.** While the worker owns the queue's schema, until [ARCH-7](./overview.md#control-plane) (target) gives it to the SQL layer of `pixano` and to the migrations that `pixano init` applies, the worker MUST install it at startup, from `schema.sql`, a file that takes no parameter and can be applied again, and the app MUST NOT create or alter anything in it. Where the queue's schema does not exist, the app MUST answer that the queue does not exist yet.

_Why:_ one owner of the schema at a time. The worker gives the schema up before it stops sending SQL, which is the matter of [ARCH-6](./overview.md#control-plane) (target).

**JOB-5.** While the worker installs the schema (JOB-4), a change to the DDL of `schema.sql` MUST bump `SCHEMA_VERSION` (`packages/pixano-worker/src/pixano_worker/schema.py`) in the same commit. A change to its comments alone MUST NOT.

_Why:_ `CREATE TABLE IF NOT EXISTS` creates a missing queue table and never alters an existing one. Without the version, a worker would run on queue tables that are no longer its own, and fail far from the cause.

**JOB-6.** Until the queue's schema changes through versioned migrations ([ARCH-7](./overview.md#control-plane), target), a worker MUST refuse to start when the database holds another version of the queue's schema, and its message MUST give the `psql` command that drops the queue's schema and nothing else, then its Compose form.

_Why:_ the failure is loud and at startup. Today there is no migration engine for the queue: it holds nothing that cannot be rebuilt, so its schema, once changed, is dropped and recreated empty. Once JOB-164 (target) is reached, the history, which cannot be rebuilt, lives in a schema of its own, which this command leaves as it is.

**JOB-7.** While the worker installs the schema (JOB-4), two workers that install it at the same moment MUST both start: the one that meets a duplicate schema, queue table or index MUST try again, and find the schema installed.

_Why:_ `IF NOT EXISTS` is not atomic against a concurrent creator. PostgreSQL rolls the failed transaction back, so trying again is safe.

**JOB-8.** While the worker installs the schema (JOB-4), its PostgreSQL role MUST be allowed to create a schema in its database, at every start.

_Why:_ the worker applies `schema.sql` again at every start, and PostgreSQL checks the right to create before it tests `IF NOT EXISTS`: a role that loses the right after the installation makes the worker fail at its next start. It needs nothing else. From [ARCH-7](./overview.md#control-plane) (target) on, `pixano init` alone needs that right, and the worker runs with a role that does not have it. [ARCH-6](./overview.md#control-plane) (target) then takes the worker's PostgreSQL credentials away.

**JOB-9.** The invariants of the queue MUST be constraints of the schema: a job carries an error only in state `error`, and a planning lease only in state `planning`; a cancellation has its own column, `cancel_requested_at`; a chunk is `running` exactly when it holds a lease, and carries an outcome exactly when it is `done`; only the final chunk is `waiting`, a job has at most one final chunk (a partial unique index on `job_id` where `final`), and a chunk has tasks exactly when it is not final; every payload, parameter set and error is a JSON object.

_Why:_ the two flaws of the SQLite store of imports, a cancellation written into the error and the liveness of a job told by a PID, become impossible by construction rather than avoided by convention. The index of the final chunk also lets its release, and the check that a job is finalizing, find it without a scan of the job's chunks.

**JOB-10.** Every timestamp of the queue MUST come from the clock of the database (`now()`), never from a worker.

_Why:_ a worker with a skewed clock must not be able to hold a lease too long, or take one too early.

**JOB-11.** A job's identifier MUST be a `uuid` that the database generates. The identifiers of chunks and events MUST be `bigint` identities.

_Why:_ neither the app nor the worker needs a library to make an identifier, and the database guarantees uniqueness. Increasing identifiers give the claim index locality and a first-in first-out order.

**JOB-12.** A chunk's payload MUST be opaque to the engine: a JSON object that only its kind reads. Its number of tasks MUST be a column, `task_count`, which the engine reads instead.

_Why:_ Pixano's tasks are not integers, and the most useful job is a selection, which has no range. An opaque payload is what lets every kind share one queue; progress is the engine's, which must never look inside a payload.

**JOB-13.** Until the queue of jobs runs on SQLite ([ARCH-2](./overview.md#topology-and-deployment), target), claiming MUST be one statement over a partial index that holds only the pending chunks, with `FOR UPDATE SKIP LOCKED`, and MUST NOT join `jobs`. The recovery of expired leases MUST be a statement of its own.

_Why:_ the index holds only the chunks still to claim, so it shrinks as the work advances, and `SKIP LOCKED` walks it forward. Folded into the claim, the recovery would make the partial index unusable. Today the index is `job_chunks_pending_idx`, keyed by `id`, and chunks are claimed in the order of their identifiers; a cap per model may need the model on the chunk and another key; [ARCH-28](./overview.md#execution-plane) (target) shares the workers fairly.

### The history of the runs

**JOB-163 (target).** The worker MUST keep a history of its jobs that outlives the queue, in PostgreSQL until the queue of jobs runs on SQLite ([ARCH-2](./overview.md#topology-and-deployment), target). A table `runs` MUST hold one row for each job the worker planned or refused at planning: its dataset, its kind, the model its `model` parameter names and the checkpoint the inference named at planning (JOB-151), its parameters as validated, with their defaults, the engine's and any selection of items included, who submitted it when Pixano knows, and when it was submitted. The run of a job refused at planning holds its parameters as submitted, and its model and its checkpoint only as far as its planning got: the model once the planning named it. The run of a job planned before the history existed, recorded with its first chunk that records what it processed (JOB-165), holds its parameters as submitted, and the model and the checkpoint that chunk named. When a job refused at planning is retried (JOB-51) and then planned, the run of that planning MUST replace the run its refusal recorded. A run recorded at a planning, or with the first chunk of a job planned before the history existed, MUST NOT be replaced, and a job refused again MUST keep the run of its first refusal. A job cancelled before its planning ends, which the app settles (JOB-59), has none. A table `processed` MUST hold one row for each request a run processed (JOB-161): the request's digest, the key and the record it is about, and the run. Every row MUST name its dataset by its identifier, which never names another one ([DATA-67](./data-model.md#storage-roots-platform-and-catalogue), target), and a request MUST be recorded under the dataset whose rows answer it. A table of the history MUST NOT depend on a queue table.

_Why:_ what a job processed must outlive the job: the queue's schema is dropped when it changes (JOB-6), and how long the queue keeps a job is open. Kept in PostgreSQL, the history adds no Lance table to every dataset ([DATA-54](./data-model.md), target) and is nothing an import, an export or the API must leave out; a listing reads under the dataset's lock only whether the records, their images, and the entities that a segmentation's masks name, are still there (JOB-85), and the rows go to PostgreSQL outside it. A dataset made again under the same name, or from an export, has an identifier of its own, and starts with nothing processed. The key is kept beside the digest, which cannot give it back, so that the history tells what each run processed: added later, it would be missing from every row already there. The checkpoint is kept though no job compares it (JOB-161), so that the runs can answer the open question on it. A run holds what was known of its job when it was recorded: a job refused at planning may have no valid parameters, and the chunk that records the run of a job planned before the history existed knows them from the queue's row. A refused job that a retry gets through its planning runs under the parameters that planning validated and the model it named, so its run becomes that planning's and says what the job ran. Any other run stays as it was recorded: a planned job's chunks record what they processed under its run, and a refusal runs nothing, so a second refusal keeps the run of the first. A queue table is dropped or emptied with the queue, and a constraint on it would go with it, or empty the history.

_Today:_ nothing records what a job processed, and nothing of a job is kept once the queue is dropped: PostgreSQL holds the schema `pixano_jobs` alone (`packages/pixano-worker/src/pixano_worker/sql/schema.sql`), and no job knows who submitted it ([Known limits](#known-limits)).

**JOB-164 (target).** Until the queue of jobs runs on SQLite ([ARCH-2](./overview.md#topology-and-deployment), target), the history MUST live in a PostgreSQL schema of its own, `pixano_history`. It MUST change only through migrations that are numbered and only go forward ([ARCH-7](./overview.md#control-plane), target), and a migration MUST NOT change once released. The worker and the app MUST NOT drop that schema, nor propose in a message to drop it. Until [ARCH-7](./overview.md#control-plane) (target) gives it, with the queue's, to the SQL layer of `pixano` and to the migrations that `pixano init` applies, the worker MUST own it as it owns the queue's schema (JOB-4): at startup, once the queue's schema is installed and before it waits for the inference (JOB-28), it MUST apply, in order, in one transaction and under a lock, each migration the database has not recorded, so that two workers that start together apply each once, and it MUST refuse to start when the database recorded a migration it cannot run with. The app MUST NOT create or alter anything in it. While the worker reaches PostgreSQL itself, until [ARCH-6](./overview.md#control-plane) and [ARCH-24](./overview.md#execution-plane) (targets), the app MUST NOT read or write anything in it either.

_Why:_ the history cannot be rebuilt: dropped as the queue is (JOB-6), it would make every dataset forget what its jobs processed, and the next job would ask its model everything again. Databases that applied a migration before it changed would no longer match the others. Unlike `schema.sql` (JOB-7), a migration is not written to be applied twice: the lock makes the second worker wait, then find it applied. A worker refuses only a migration it cannot run with, so that a release whose migrations keep the previous one working can still be rolled back; one that refuses restarts in a loop until it is upgraded (JOB-27). The worker owns the schema of the history until ARCH-7, as it owns the queue's. The SQL layer of `pixano` then takes both over with what they hold ([ARCH-61](./overview.md#control-plane), target), and `pixano init` alone migrates them. The worker still writes the rows of the history after that, and is alone to do so until ARCH-6: who changes a table and who fills it are two questions. [`overview.md`](./overview.md#decision-log) records this interim.

_Today:_ there is no migration engine: the worker installs one schema, the queue's, from `schema.sql`, and refuses another version of it (`packages/pixano-worker/src/pixano_worker/schema.py`; JOB-5, JOB-6).

**JOB-165 (target).** The engine MUST be the only part of the worker that reads and writes the history's rows, and MUST only add rows to it, but for the run a refusal recorded, which the planning of the retried job replaces (JOB-163); a kind MUST NOT reach it. The engine MUST record a job's run in the transaction that records its plan (JOB-31) or fails it at planning, and the run of a job planned before the history existed, with its parameters as submitted, in the transaction of its first chunk that records what it processed. It MUST record what a chunk processed, as its kind listed it to the writer, in the transaction that finishes the chunk, fails it or hands it back as transient, fenced by its attempt (JOB-40), once the chunk's rows are written. A chunk that stops at a cancellation (JOB-61), or that the engine stopped waiting for (JOB-62, JOB-66), MUST record nothing. When a kind asks its reader which of its requests an earlier job processed, the engine MUST answer from what other jobs recorded for the same dataset, by its identifier. An error of the history other than a lost connection MUST be logged, naming the history and the job, and MUST leave the queue's statements to commit without the history's row; in a lookup, it MUST fail the chunk instead. A lost connection MUST be handled as any other database error (JOB-24), until JOB-20 (target) is reached. While the worker reaches PostgreSQL itself, until [ARCH-6](./overview.md#control-plane) and [ARCH-24](./overview.md#execution-plane) (targets), the engine MUST reach the history over its own connections, as it does the queue.

_Why:_ one door into the history, as the reader and the writer are into a dataset (JOB-81), and a kind's thread holds no connection (JOB-17). Recorded with the plan or the refusal, a run is recorded by a single planner, since a second finds the job no longer in planning (JOB-32); the planning of a refused job that a retry put back to planning (JOB-51) replaces the run of its refusal, the one row the engine changes. A job planned before the history existed gets its run with its first chunk that records something, since each row of `processed` names its run. Recorded when the chunk's attempt ends, under its fencing token, a request counts as processed once its rows are written, and only for the attempt that still holds the chunk: a result the token refuses records nothing, and a chunk claimed again does its work again (JOB-82), but for a request an identical job recorded meanwhile: the chunk skips it, and what its first attempt half wrote of it stays as it is. What a detection or segmentation chunk wrote before it failed, or before it was handed back, is recorded too, so that a job submitted again proposes none of it a second time; a tracking chunk lists what it processed once every object of its video is written, and one whose write fails records nothing. A thread the engine stopped waiting for may still write: what it listed is not known to be written, and the next attempt records it; what it writes after its chunk's last attempt is not recorded. A row the history refuses costs only that a later job asks again and proposes beside, whereas the queue's statement failing with it would compute the chunk again until its attempts run out, and its job would fail without naming the cause (JOB-52). A lookup that cannot answer fails loudly instead: answered with nothing, every chunk would ask everything again without a word. A lost connection is an outage, which JOB-24 leaves to the lease.

_Today:_ a kind reaches nothing but its dataset (JOB-81), and nothing records what it processed (JOB-161).

### The worker process

**JOB-14.** Until the providers are stored in the control plane ([ARCH-29](./overview.md#inference-plane), target) and the worker gets its work from `pixano-api` ([ARCH-6](./overview.md#control-plane), [ARCH-24](./overview.md#execution-plane), targets), the worker MUST read its whole configuration from the environment. A setting without a default MUST stop the worker at startup when it is empty, and no default MUST stand for the address of another component or for a shared data location: the database, the inference, the library, the media roots. The heartbeat file, local to the worker and its probe, has a default. The settings are listed in [The settings](#the-settings).

_Why:_ a default that is only right on one machine connects the worker to the wrong place without a word, and it fails three layers further ([ARCH-3](./overview.md#topology-and-deployment)).

**JOB-15.** `PIXANO_WORKER_ID` MUST be unique among the live workers and stable across the restarts of one worker. Without it, a worker MUST name itself `host:pid`.

_Why:_ the identity is what lets a restarted worker take its own chunks back at once. Two live workers with one name would take each other's chunks for orphans.

**JOB-16.** At startup and when it stops, a worker MUST hand back the chunks still running under its identity, and set aside those that used up their attempts, as JOB-42 says.

_Why:_ their lease would free them after two minutes. The same cap keeps a chunk that kills its worker on every attempt from looping for ever.

**JOB-17.** The worker MUST run its loop on asyncio, and the code of the kinds in a pool of threads of its own. The contract of a kind MUST stay synchronous.

_Why:_ LanceDB blocks whatever we do. The loop keeps for itself what gains from being asynchronous: the database, the delays and the leases.

**JOB-18.** A worker MUST NOT claim more chunks than it has free slots (`PIXANO_WORKER_CONCURRENCY`).

_Why:_ a claimed chunk's lease is already running. Claimed to wait for a slot, it could expire before it starts.

**JOB-19.** A running chunk's lease (`LEASE_TTL`) MUST be refreshed several times before it expires (`LEASE_REFRESH_INTERVAL`). A refresh that meets a database outage MUST be logged and tried again at the next interval, and MUST NOT count as the chunk's failure.

_Why:_ one slow query must not lose a lease, and a computation that succeeded must not be filed as fatal. If the database stays down past the lease, the lease expires and the fencing token refuses the result. A restart of PostgreSQL loses the lease today even when the database comes back within it (JOB-20, target). The lease is derived from the window of the Docker probe (four times 30 s); [ARCH-26](./overview.md#execution-plane) and [ARCH-27](./overview.md#execution-plane) (targets) bring heartbeats and fencing from the control plane.

**JOB-20 (target).** After a database outage, a running chunk MUST refresh its lease, record its progress and finish on a working connection, not on the one the outage broke.

_Why:_ a restart of PostgreSQL that lasts seconds must not cost every running chunk its work: a tracking chunk is a whole video.

_Today:_ a chunk holds one connection of the pool for its whole run, and refreshes its lease on it (`_run_pooled` and `_chunk_kept_alive`, `packages/pixano-worker/src/pixano_worker/runner.py`). A connection the outage broke is never replaced: the lease expires even when the database comes back, finishing the chunk fails, and the chunk is computed again.

**JOB-21.** A worker MUST recover the expired leases at most `RECLAIM_INTERVAL_S` after its previous pass, once its turn's planning is over, even when all its slots are full.

_Why:_ a full worker that waited for one of its chunks to end left a dead worker's chunks waiting with it.

**JOB-22.** The heartbeat MUST be a task of its own that touches a file (`PIXANO_WORKER_HEARTBEAT`) several times within the age past which the probe declares the worker dead (`MAX_HEARTBEAT_AGE_S`), and the probe (`python -m pixano_worker.healthcheck`) MUST fail when that file is older than that age.

_Why:_ a heartbeat once per loop turn made Docker declare a working worker dead during any long chunk. The heartbeat proves that the loop is not blocked; a chunk that hangs is the time limit's (JOB-66). [ARCH-55](./overview.md#observability) (target) asks for liveness and readiness apart.

**JOB-23.** The pool of threads MUST count the threads still busy after the worker stopped waiting for them. When as many are stuck as chunks can be in flight, the pool MUST be renewed in place, its stuck threads abandoned, and the worker MUST go on.

_Why:_ a thread cannot be interrupted. Exiting the process relied on a restart policy whose count Docker never resets, so a worker stayed down for good at its third incident. The pool holds twice the concurrency plus one threads, so it still serves every slot when it reports itself saturated.

**JOB-24.** While the worker reaches PostgreSQL itself, until [ARCH-6](./overview.md#control-plane) and [ARCH-24](./overview.md#execution-plane) (targets), the worker MUST survive an outage of PostgreSQL: its loop waits with a capped backoff (`OUTAGE_BACKOFF_S`), its pool checks a connection before lending it and gives up a borrow after a bounded wait (`CONNECT_TIMEOUT_S`, in `__main__.py`), and a database error around a chunk leaves the chunk to its lease.

_Why:_ a restart of PostgreSQL killed the worker for good. A bounded borrow keeps a stop asked during an outage within the supervisor's grace.

**JOB-25.** An unexpected exception in a turn of the loop MUST be logged and survived, after a short pause (`UNEXPECTED_ERROR_PAUSE_S`), its trace logged once per series of repeats (`UNEXPECTED_ERROR_LOG_EVERY`). After a bounded number of failed turns in a row (`UNEXPECTED_ERROR_LIMIT`), the worker MUST stop as on a `SIGTERM`, and exit with code 1.

_Why:_ killing the worker made nothing more visible than its trace. A defect that does not pass in a minute, today's bound, will not pass in an hour, and a fresh process stands a better chance.

**JOB-26.** On `SIGTERM` or `SIGINT` received while its loop runs, between two plannings, the worker MUST stop claiming, give its chunks in flight `SHUTDOWN_GRACE_S`, hand back what still runs, and exit with code 0. A supervisor MUST give it more than that before it kills it; today the Compose file gives it `stop_grace_period`.

_Why:_ as the process 1 of its container without a handler, the worker ignored `SIGTERM` until Docker killed it, its chunks with it. [ARCH-58](./overview.md#observability) (target) asks the same of every component.

**JOB-27.** A supervisor that runs the worker MUST restart it whenever it exits on its own, whatever its exit code; today the Compose file does (`restart: unless-stopped`). A worker that refuses a stale queue schema (JOB-6), a migration of the history that it cannot run with (JOB-164, target), or a database that `pixano init` has not brought up to date ([ARCH-7](./overview.md#control-plane), target), then restarts in a loop, with its message in every turn of the log, and that is accepted.

_Why:_ the decision was to refuse to start with a clear message, not to stay down for good. `on-failure:N` never resets its count, so the third incident of a long life left the worker down.

**JOB-28.** While the worker reaches PostgreSQL itself, until [ARCH-6](./overview.md#control-plane) and [ARCH-24](./overview.md#execution-plane) (targets), it MUST check the schema of the queue before it waits for the inference, whether it installs that schema (JOB-4) or only checks it ([ARCH-7](./overview.md#control-plane), target).

_Why:_ an incompatible schema is fatal, and the operator must learn it in two seconds, not after minutes of waiting for a server.

**JOB-29.** Every reason the worker writes, for a failed job, a failed chunk or a quarantined item, MUST be in English.

_Why:_ the interface shows these reasons as they are.

**JOB-30 (target).** `default_registry` MUST NOT register `fake`, `label`, nor any kind behind a demonstration switch.

_Why:_ a kind in the registry is offered in every Jobs form. A kind made for a demonstration computes nothing and misleads the person who runs it: Pixano must work with a user's own model and data, not with a stand-in (decided by the team on 2026-11-25).

_Today:_ `fake` and `label` are registered when `PIXANO_WORKER_DEMO_KINDS` is true, which is false by default (`packages/pixano-worker/src/pixano_worker/kinds/__init__.py`). No pull request removes them yet. Once they are removed, their rows stay in `job_kinds` wherever a worker declared them (JOB-143, [Known limits](#known-limits)).

**JOB-31.** The app MUST record a job request with no chunk, in state `planning`, and the worker MUST split it. The chunks, the job's total of tasks and its move to `pending` MUST be written in one transaction, with the state event.

_Why:_ splitting by video, by image or by selection is the kind's logic, and a kind's code runs in the worker only. One transaction means a job is never seen with half its work.

**JOB-32.** A job MUST be planned under a lease on the job (`planning_until`, `LEASE_TTL`), in the order the jobs were submitted, and until a registry of live workers exists ([ARCH-26](./overview.md#execution-plane), target), by any worker. Recording or failing a plan MUST apply only to a job still in `planning`, and a cancellation MUST clear the planning lease.

_Why:_ a planner that dies lets its lease expire. Two planners that overlap cannot double the chunks, and a job cancelled during its split stays cancelled. The app stamps a job with the clock (`clock_timestamp()`), so the jobs queued in one transaction are planned in the order they were queued. Today a planning carries no fencing token: [ARCH-27](./overview.md#execution-plane) (target) adds one.

**JOB-33.** Until a registry of live workers exists ([ARCH-26](./overview.md#execution-plane), target), a worker that claims the planning of a job whose kind it does not run MUST fail the job, with the reason `unknown job kind`, and a worker that claims a chunk of such a job MUST fail the chunk, with the same reason.

_Why:_ saying it at once is better than leaving the job waiting with no explanation. Today a worker claims any job in `planning` and any pending chunk, whatever its kind, so in a fleet whose workers run different kinds this fails a job another live worker could run ([Known limits](#known-limits)). Restricting the claim to the kinds a worker runs would leave waiting, without a word, a job no live worker runs: ARCH-26 gives a piece of work only to a live worker that can do it, and settles both.

**JOB-34.** Planning MUST run the kind's `plan` first, then its `prepare`, and only when `plan` produced work. For a job over an existing dataset, planning MUST read the dataset opened again outside the worker's cache. A plan that raises, a plan with no chunk and chunks the constraints of the queue tables refuse (JOB-9) MUST fail the job with their reason, and the worker MUST go on. A kind MAY declare that to find nothing to do is a success, as `playback` does (JOB-193, target): a plan with no chunk then MUST settle its job in `done`, with a total of 0 tasks, no error and its state event, and neither `prepare` nor `finalize` runs.

_Why:_ everything that can refuse a job refuses it before `prepare` changes the dataset. A dataset recreated under the worker is seen as it is now. A refused plan used to kill the worker and leave the job in planning.

**JOB-35.** A planning that meets a busy dataset (`DatasetBusyError`, or its subclass `DatasetReplacedError`) MUST leave the job in `planning`, with no error and no event, and cut its lease to a short delay (`PLANNING_RETRY_DELAY`), so that any worker plans it again. Nothing MUST bound these postponements. Once [IO-55](./import-export.md#add-and-replace) (target) is reached, a running import MUST NOT by itself keep a job from being planned: the dataset is free between two of its commits, and a planning that meets a commit is postponed as above, like one that meets any other write. The job covers what the dataset holds when the planning that gives it its chunks reads it (JOB-145).

_Why:_ someone else writing the dataset, a person's save, an import, another worker, says nothing about the job. Failed instead, the job made the person submit it again. `prepare` is idempotent, so planning again is safe. Until IO-55 is reached, an `add` import holds its dataset to its end, and a job submitted meanwhile waits in `planning`. From then on, a person runs a model on the first images of a long import while the others arrive. A job submitted near the end of the import may be planned after it, and then covers all of it. They run it again for the rest, and it skips what it already processed (JOB-161, target).

**JOB-36.** A planning MUST wait for this worker's write lock of its dataset at most `PLANNING_WRITE_LOCK_WAIT_S`, then be postponed as JOB-35 says.

_Why:_ the loop waits for a planning within its turn, with no claim meanwhile, so the wait is short. Without a bound, a write that hung would stop every later planning of that dataset for good, with nothing to report it.

**JOB-37.** A planning, `plan` and `prepare` together, MUST be given at most `PLANNING_TIMEOUT_S`. Past it, the job MUST fail with `planning exceeded its time limit`, and a `prepare` that had not started MUST never start. A timeout the planning meets inside itself, a socket's, MUST be its own failure, not this limit.

_Why:_ a ceiling far above the work, so that only a planning stuck in its reads or in `prepare` reaches it and gives the loop's turn back. Planned again, it would hold the turn for the whole limit each time. `prepare` is checked against the limit under the write lock.

**JOB-38.** A kind that runs a model MUST ask the inference, in `plan`, whether it serves the model for the kind's capability (`InferenceServer.require_served`, `GET /v1/models`). A model it does not list MUST fail the job, the models it serves named. So MUST an answer of 401, 403, 404 or 405, and an answer the worker cannot read. A server that cannot be reached, or that answers anything else, MUST NOT fail the job.

_Why:_ without the check, such a job passed planning, `prepare` changed the dataset for nothing, and every chunk failed on the same answer. A server that restarts is not a refusal: the chunks wait for it. Today the embeddings, detection, segmentation and tracking kinds all ask.

### Chunks and their failures

**JOB-39.** A chunk's failure MUST fall in one of three families. Transient (`TransientError`): the chunk goes back to the queue after a delay that doubles at each attempt up to a ceiling (`RETRY_BASE_DELAY`, `RETRY_MAX_DELAY`), and is set aside in `error` once it used up its attempts (`MAX_ATTEMPTS`). Of an item: the chunk finishes, and the item goes to the quarantine with its reason. Fatal, any other exception: the chunk fails. Its job's other chunks still run, and the job settles in `error` once none is pending or running (JOB-56, JOB-63).

_Why:_ handed straight back, a chunk would burn its attempts against an inference that is still restarting. With today's values, five attempts from 15 s leave about four minutes for it to come back, a restart with a model reload. A failed job is not a dead end: it can be run again (JOB-51).

**JOB-40.** Every statement by which the worker that claimed a chunk changes it (finishing it, failing it, cancelling it, handing it back, refreshing its lease, recording its progress) MUST carry the attempt the chunk was claimed at, and apply only while the chunk still holds it. A result whose attempt no longer matches MUST be dropped.

_Why:_ `attempts` is the fencing token: a worker whose lease expired must not overwrite, in the queue, the result of the worker that took the chunk over. It does not fence the chunk's write into the dataset, which comes before the chunk is finished: two attempts may both write, which JOB-82 makes harmless. [ARCH-14](./overview.md#data-plane) and [ARCH-27](./overview.md#execution-plane) (targets) fence that write. The recovery statements (JOB-16, JOB-21, JOB-42) carry no attempt: they act on chunks whose lease expired or whose worker restarted.

**JOB-41.** A chunk MUST also be handed back as transient when it outlasts its time limit (JOB-66), and when its write cannot take its dataset's lock in time (JOB-90, JOB-91).

_Why:_ none of these says anything about the chunk's work, which passes once the circumstance is over.

**JOB-42.** Both ways of recovering a chunk, from an expired lease and by a worker that takes its own chunks back, MUST count against the same attempts. A chunk that used them up MUST be set aside with the reason `abandoned after its attempts`, and its job settled.

_Why:_ a job whose last chunk was abandoned stayed `running` for ever, and a chunk that crashed its worker looped for good once restarts were automatic.

**JOB-43.** The recovery pass MUST also settle every job in flight none of whose chunks is pending or running (`settle_stranded`), releasing its final chunk when its work is done.

_Why:_ a worker that died between a chunk's result and the settlement that follows leaves such a job, and so does a retry with nothing to reopen. Nothing else would settle it.

**JOB-44.** A kind MUST blame an item only on an answer of the inference, never on its silence (`classify`, `packages/pixano-worker/src/pixano_worker/kinds/inference.py`). A transport error, the client's status 0, and an answer of 408, 429, 502, 503 or 504 MUST make the chunk transient. An answer of 401, 403, 404 or 405, or one the worker cannot read (`invalid_response`), MUST fail the chunk. Any other refusal MUST be the item's.

_Why:_ a server that refused a request said something about its content; one that did not answer said nothing. During a restart of the inference, a version that did not know status 0 sent seven healthy images to the quarantine.

**JOB-45.** When the inference refuses every medium of a chunk of still media, the kind MUST ask the server whether it is at fault, through `blame_the_server_or_the_media`. A 16 × 16 image the worker makes is sent as bytes: refused, the chunk is transient. Accepted, the first refused medium designated by path whose file this worker can read MUST be resent as the bytes of that file. Accepted then, the chunk is transient, and its reason names `PIXANO_INFERENCE_MEDIA_ROOT` on the worker and `PIXANO_INFERENCE_MEDIA_ROOTS` on the inference. Refused, the media go to the quarantine. A silence is transient, and an error no medium causes fails the chunk. When this worker can read none of the files, the media go to the quarantine.

_Why:_ a threshold on the number of refused media made the decision depend on the size of the batch, and the last chunk of a dataset often holds one image. A server that cannot read the storage it was told to mount refuses every path through no fault of the media; without the second call, hundreds of sound images would go to the quarantine.

**JOB-46 (target).** Before it sends a video to the quarantine because the inference refused it, the tracking kind MUST ask the server whether it is at fault, as JOB-45 does for still media, with a witness of its own.

_Why:_ an inference that cannot read the storage it was told to mount refuses every frame designated by path through no fault of the video: every video of the dataset would go to the quarantine, without the diagnostic of the mount the other kinds give.

_Today:_ a refused window raises `_VideoRefused` (`_call`, `packages/pixano-worker/src/pixano_worker/kinds/tracking.py`), and `process` quarantines the video as refused by the inference server, without asking the server.

**JOB-47 (target).** Each kind of media designation MUST bring its own refusal diagnostic, beside its designation: what to check when the inference refuses it, and whether the chunk is worth retrying. A new source of media then MUST add its case without changing `blame_the_server_or_the_media`.

_Why:_ the inference may only fail to reach a URL's source, a host missing from its allowlist or a presigned URL expired, and the media are not at fault.

_Today:_ only a path has one (`MediaResolver.path_refusal_diagnostic`). A medium designated by URL that the inference refuses with the rest of its chunk goes to the quarantine, and is not resent as bytes: the bytes this worker could send say nothing of whether the inference reaches the URL's source. Whether such a medium goes to the quarantine or its chunk is retried is open ([Open questions](#open-questions)).

**JOB-48.** A task the computation does not apply to MUST be counted as skipped, not quarantined. A chunk's outcome, produced plus skipped plus quarantined, MUST equal its `task_count`, and a chunk whose outcome does not MUST fail.

_Why:_ otherwise a lidar dataset fills the quarantine with tens of thousands of rows that are not errors. An outcome that is quietly wrong falsifies everything shown about the job.

**JOB-49.** The quarantine MUST hold one row per job and item (`job_items`), replaced when its chunk is replayed. A medium MUST be quarantined under its own identifier, its record in the detail.

_Why:_ the quarantine says what the last attempt found, not the history of every attempt. The panel shows the record.

**JOB-50.** A job's outcome MUST be summed when it is read, from its chunks and its quarantine, and MUST NOT be kept as counters on the job. `done_tasks` MUST be the one counter kept on the job, written in the transaction that finishes the chunk it counts.

_Why:_ a counter can drift from what it sums. `done_tasks` spares a sum over the chunks at every progress event, and a test compares it with that sum under concurrency.

**JOB-51.** `POST /jobs/{id}/retry` MUST run again a job in `error` or `cancelled`. Its chunks in error or cancelled go back to `pending`, with no delay, their attempts counted again from `attempts_floor` while `attempts` never goes down. Its error and its cancellation are cleared, and it goes back to `pending`, or to `planning` when it never got a chunk, with its state event in the same transaction. Its completed chunks keep their results. A job in any other state MUST be answered 409.

_Why:_ a failed job is not a dead end. `attempts` is the fencing token, so it must only grow: the floor says where the count starts again.

**JOB-52.** A failed job MUST say why: its own error when its planning failed, else the error of its first failed chunk, without the stack trace.

_Why:_ a job that read `error` and nothing else left the reason in the worker's log only. A stack trace is for that log, not for a browser.

### The final chunk

**JOB-53.** A kind that overrides `finalize` MUST get a final chunk, recorded at planning with the others: last in rank, with no task, in state `waiting`, which no claim reads.

_Why:_ some work makes sense only once every chunk is done, and the last chunk to finish does not know it is the last. As a chunk, the closing step inherits the claim, the lease, the attempts, the time limit, the delay, the cancellation and the retry, rather than a second copy of each.

**JOB-54.** Whoever settles a job MUST first lock the job's row (`FOR NO KEY UPDATE`), then release its final chunk when no other chunk of the job is left undone and the job is neither cancelled nor finished. The final chunk then becomes `pending`, a state event `{"state": …, "finalizing": true}` is written, and the job MUST NOT be settled yet.

_Why:_ without the lock, the last two chunks of a job finishing together could settle it `done` without its closing step, which then waited for good. `NO KEY UPDATE` does not conflict with the key share that recording a quarantined item takes through its foreign key, which deadlocked two chunks of one job.

**JOB-55.** The final chunk MUST run `finalize` in a thread, under this worker's write lock of the dataset, on the dataset opened again outside the cache. A `DatasetBusyError` MUST hand it back as transient.

_Why:_ it must see what every worker wrote. Its job's chunks are all done, and they must not be lost for a person's save.

**JOB-56.** The final chunk MUST NOT run after a failed chunk or a cancellation: such a job settles in `error` or `cancelled`, its final chunk still waiting, and a retry that brings the failed chunks through runs it then. A cancellation after the release MUST take the final chunk out of the queue with the other pending chunks. A cancellation that arrives while it runs lets it finish, and the job reads `cancelled`.

_Why:_ a closing step over half a result would describe the wrong dataset. Nothing is interrupted in the middle of a chunk.

**JOB-57.** The final chunk MUST count no task: the job's total, its progress and its outcome are those of its work. While the final chunk of a job in `pending` or `running` is queued or running, the job's `finalizing` MUST be true. Every state event that announces a job finalizing, the release's, the retry's that reopened the closing step alone, and that job's start, MUST carry `"finalizing": true`; what the cancellation's carries while the final chunk runs is JOB-58's (target). Any other state event of the job carries none, which clears it.

_Why:_ an interface then shows that a full bar is not stuck, from the events alone.

**JOB-58 (target).** The state event of a cancellation that arrives while a job's final chunk runs MUST carry `"finalizing": true`.

_Why:_ the final chunk goes on to its end (JOB-56), and the job is still finalizing until it settles.

_Today:_ the event carries the job's state and `cancel_requested` only (`cancel`, `src/pixano/api/jobs/enqueue.py`), so it clears `finalizing` in every open panel while the final chunk still runs.

### Cancellation

**JOB-59.** `POST /jobs/{id}/cancel` MUST record the request in `cancel_requested_at`, move the job's pending chunks to `cancelled`, and settle the job at once when none of its chunks runs (giving back its planning lease). The call that records the request MUST write a state event in the same transaction, with the job's state after it and `cancel_requested: true`; when a later call settles the job, JOB-60 (target) says what it writes.

_Why:_ it is the one state change the app makes itself. Without the event, every open panel but the one that clicked kept the job running. Moving the pending chunks is what keeps the claim from joining `jobs`.

**JOB-60 (target).** A cancellation that settles a job MUST write the job's state event, also when the request was already recorded.

_Why:_ a settled job without its event stays "cancelling" in every open panel, and no process of the app drops its cached dataset (JOB-73).

_Today:_ `cancel` (`src/pixano/api/jobs/enqueue.py`) writes the event only when it records the request. A second `POST /jobs/{id}/cancel`, after a recovery put a chunk back to `pending`, settles the job `cancelled` without an event.

**JOB-61.** A worker MUST check a job's cancellation before it runs one of its chunks, and every `PROGRESS_INTERVAL_S` while the chunk runs. A chunk that stops at the cancellation (JOB-150) MUST write nothing, and leave the queue as `cancelled`.

_Why:_ a cancellation of a long job is heard within seconds. Nothing a chunk stopped mid-way computed is kept: the chunk stays the atomic unit. Today only the tracking kind, and the demonstration kind `fake`, check while they run: the chunks of the other kinds run to their end, write, and are recorded `done`, since finishing a chunk does not look at the cancellation. Once JOB-161 (target) is reached, detection and segmentation also check once, when they ask their reader which of their requests an earlier job processed, before they call the inference.

**JOB-62.** A chunk the worker stops waiting for, past its time limit, after its lease went to another worker, or because the worker stops, MUST be told to stop the way a cancelled chunk is (`ChunkProgress.cancel`). Only the chunk of a cancelled job MUST be marked `cancelled`; the others belong to whoever takes them back.

_Why:_ a thread cannot be interrupted. Told to stop, it ends at its next step instead of running on beside the attempt that took it over.

**JOB-63.** At settlement, a cancellation MUST win over an error: a job with a cancellation request settles `cancelled`.

_Why:_ a job that was stopped is not a job that failed.

### Progress, weight and time limit

**JOB-64.** A running chunk's progress MUST be recorded in `job_chunks.progress` every `PROGRESS_INTERVAL_S`, fenced as a result is. A job's progress MUST be its `done_tasks` plus the progress of its running chunks, summed under a lock of the job's row, and the app's job listing MUST sum it the same way. A chunk claimed again MUST start again from zero, and its job's progress MUST be announced at once.

_Why:_ a chunk that ran for minutes said nothing until it ended. The lock keeps a chunk that finishes meanwhile from leaving an older sum after a newer one. A panel that reloads its list mid-chunk shows its bar where the events left it.

**JOB-65.** A chunk's time limit MUST follow its work, through a weight its kind declares for the chunk at planning. The weight MUST default to one.

_Why:_ one limit for every chunk would either send back a long chunk the inference would still have answered, or leave a hung short one in its slot. How a weight becomes a limit is open ([Open questions](#open-questions)): today a kind weighs a chunk in the long calls it makes one after the other, the worker gives it its weight times `PIXANO_WORKER_CHUNK_TIMEOUT_S`, and only the tracking kind weighs its chunks.

**JOB-66.** A chunk past its time limit MUST be handed back as transient. Its thread MUST NOT be awaited any more: if it ever completes, the fencing token refuses its result.

_Why:_ a call that never returns must not hold a slot for ever. The write is idempotent, so a late write doubles nothing.

**JOB-67 (target).** Only the worker's own time limit MUST be reported as `time limit exceeded`. A `TimeoutError` the kind's code raises MUST be handled as the failure it is (JOB-39), as in planning (JOB-37).

_Why:_ a socket's timeout inside a kind says nothing about the chunk's time limit, and reported as it, it hides its cause.

_Today:_ `_execute` (`packages/pixano-worker/src/pixano_worker/runner.py`) catches any `TimeoutError`, of which the limit's `TimeLimitExceeded` is a subclass (`threads.py`), and hands the chunk back as transient with `time limit exceeded`.

**JOB-68.** A job MUST read `running` as soon as its first chunk is claimed. A second statement, run once the claimed chunks are started, MUST move their jobs from `pending` to `running` under each row's lock, in the order of their identifiers, with the state event in the same transaction. The first finished chunk MUST make the same move when that statement was missed.

_Why:_ a first chunk of five minutes showed `pending` for five minutes. The claim itself must not join `jobs` (JOB-13).

### Events and the stream

**JOB-69.** A state event MUST be written by the transaction that changes the state: the `running` event by the transaction that moves the job to running (JOB-68), each progress event under a lock of the job's row (JOB-64), the terminal event by the settling transaction. A progress event MUST carry absolute counters, never increments.

_Why:_ identifiers are handed out before commit, so events from two connections can become visible out of order. Absolute counters survive that; a state event has no later event to repair it.

**JOB-70.** Until the queue of jobs runs on SQLite ([ARCH-2](./overview.md#topology-and-deployment), target), inserting an event and ringing its notification MUST be one statement, on the channel `pixano_jobs_events`, and the notification MUST carry identifiers only: `job_id`, `event_id` and `type`.

_Why:_ PostgreSQL delivers a `NOTIFY` at commit, so nothing is announced before it can be read. Its payload is capped at 8 kB, and a reader reads the row anyway ([ARCH-9](./overview.md#control-plane)).

**JOB-71.** Each process of the app MUST listen with one connection, read the announced events with another, and hand them to its open streams. A stream whose bounded queue fills MUST be closed, so that its client reconnects and catches up.

_Why:_ a connection per open tab does not hold. A slow subscriber must not delay the others, and kept open, it would miss events without a word.

**JOB-72.** A stream MUST drop a duplicate by its identifier, never by order, within a window of `CATCH_UP_SLACK` identifiers. The stream of one job MUST resume from `Last-Event-ID`, reading back that many identifiers before it, so a resumed stream may send again events its client already received, which the client MUST drop by identifier. The stream of all jobs MUST have no catch-up.

_Why:_ a filter on "greater than the last" threw away for good an event that committed late. The stream of all jobs serves a list, which reloads itself when its stream reconnects.

**JOB-73.** For every terminal event its listener receives, each process of the app MUST drop its cached copy of the job's dataset, whether or not a stream is open.

_Why:_ a dataset opened before the job never sees what the worker wrote into its Lance tables, nor an embeddings table the worker created (JOB-106): a search reported embeddings absent until a restart. A listener that reconnects does not catch up the events it missed, so that process keeps its copy until another job of the dataset ends or it restarts; [ARCH-20](./overview.md#media-cache-and-the-way-to-the-inference) (target) brings every stale cache to every replica.

### The jobs routes

**JOB-74.** The routes listed in [The routes](#the-routes), other than the two streams, MUST answer 503 when no queue is configured (`PIXANO_DATABASE_URL` unset), when the queue cannot be reached as the route connects, and, while the worker installs the queue (JOB-4), when no worker has installed it yet. The 503 for a queue unset or not installed MUST name what to configure or start; the one for a queue that cannot be reached is JOB-76's (target). A stream route MUST answer 503 when no queue is configured. Once the production database can be SQLite ([ARCH-5](./overview.md#control-plane), target), a deployment on SQLite counts as one where no queue is configured, until the queue runs on SQLite ([ARCH-2](./overview.md#topology-and-deployment), target).

_Why:_ it is a state of the deployment, not a client's error or a bug. A stream checks only its configuration before its headers are sent (JOB-77, target). A database that fails after the route connected is answered 500 ([Known limits](#known-limits)). [ARCH-2](./overview.md#topology-and-deployment) (target) removes the mode without a queue, on PostgreSQL first: a deployment on SQLite keeps this 503 until the queue runs on SQLite.

**JOB-75.** A job identifier that is not a `uuid` MUST be answered 404 on every route, the event stream included, before the stream opens. A route other than the streams MUST answer an unavailable queue (JOB-74) first; a stream route MUST check the identifier first.

_Why:_ the queue table `jobs` types it as `uuid`: any other string made the query fail, a 500, or a stream that broke after its headers. A route other than the streams connects before it reads the job; a stream checks what it can before its headers.

**JOB-76 (target).** A 503 for a queue that cannot be reached MUST name what to configure or start, and MUST NOT carry the database's own message, which goes to the log.

_Why:_ anybody who calls `GET /jobs/kinds` would read the database's host, its user, and with a mistyped URL its password; the message names nothing to configure either. JOB-141 already keeps it from clients.

_Today:_ connecting to the queue puts psycopg's message into the error (`src/pixano/api/jobs/enqueue.py`), and the routes answer it as the 503's detail (`src/pixano/api/routers/jobs.py`).

**JOB-77 (target).** A stream route MUST answer 503 before it sends its headers when the queue cannot be reached or is not installed.

_Why:_ as JOB-74 says for the other routes, it is a state of the deployment, and a 200 that breaks tells the client nothing.

_Today:_ a stream route checks only that a queue is configured. When the queue cannot be reached or is not installed, `GET /jobs/{id}/events` answers 200 and then breaks while it reads the job's past events. `GET /jobs/events` answers 200 and sends only keepalives. When the queue cannot be reached, its listener tries again meanwhile; when it is not installed, the listener connects, since `LISTEN` needs no queue table, and no event comes until a worker installs the queue (`src/pixano/api/jobs/events.py`).

**JOB-78.** A submission of a kind that runs over an existing dataset MUST resolve its dataset first, a 404 when there is none. It MUST answer 422 to a kind no worker declared, and to parameters that do not validate against the JSON schema the kind declared. It MUST answer 202 with the job.

_Why:_ a job queued only to fail spares nobody. A misspelled parameter is refused at submission, not found at planning.

**JOB-79.** The app MUST check a submission against `job_kinds`, record it, list, read, cancel and run again jobs, and read the events and the quarantine. While the worker reaches PostgreSQL itself, until [ARCH-6](./overview.md#control-plane) and [ARCH-24](./overview.md#execution-plane) (targets) have `pixano-api` claim, lease and record progress on the worker's behalf, the app MUST NOT claim a chunk, hold a lease or record progress.

_Why:_ while the worker reaches the database itself, the app is the second client of the queue, and the engine's work is the worker's. ARCH-24 moves that work behind routes of the API, whose shape is still open ([Open questions](#open-questions)). Its statements live in `src/pixano/api/jobs/queries.py`, and those of the event stream in `src/pixano/api/jobs/events.py`.

**JOB-80.** A route other than the two streams, and an import that queues its follow-ups, MUST wait a bounded time for the database of the queue to connect (`CONNECT_TIMEOUT_S`, `src/pixano/api/jobs/enqueue.py`), unless its URL sets its own `connect_timeout`.

_Why:_ psycopg's default, 130 s, held a server thread and the panel's "Checking…" that long when the database host dropped packets. The streams connect otherwise ([Known limits](#known-limits)). Today each request opens its own connection; [ARCH-10](./overview.md#control-plane) (target) brings a pool.

### Writing into a dataset

**JOB-81.** A kind MUST reach a dataset only through the reader and the writer the engine gives it (`JobReader`, `JobWriter`). It MUST NOT open a dataset.

_Why:_ one door into LanceDB is where a cache, or a coordination of writers across workers, can be added without touching a kind.

**JOB-82.** A kind's write MUST be idempotent: a replayed chunk MUST leave the same rows, never duplicates.

_Why:_ results go to LanceDB and progress to PostgreSQL. Two stores share no transaction, so a chunk runs at least once, and may run twice.

**JOB-83 (target).** A row a job writes into an annotation or entity Lance table MUST take an identifier derived from the job and its work, as [DATA-15](./data-model.md) (target) says: a digest of the job and the key, then the row's rank, with the table's slot added to the key for tracking's boxes and tracklets (JOB-122). A track's mask or box MUST take its frame as its rank, and a segmentation's mask the box that prompted it. A detected box, which nothing else identifies, MUST take its place by class, then by position. A write MUST add only the rows whose identifier the Lance table does not hold yet, and MUST NOT update or delete a row. Entities MUST be written before the rows that name them ([DATA-3](./data-model.md)), the same way.

_Why:_ a replayed chunk writes the same identifiers, and so does a job run again through `POST /jobs/{id}/retry` (JOB-51): a replay adds nothing twice, and never writes over a row a person reviewed between two attempts. A later job writes identifiers of its own, so what it finds adds beside what every earlier job wrote, its own model's included; JOB-161 says when it runs at all. A rank that is a place in the answer shifts when a box is added or deleted between two attempts: one entity would get its mask twice, and another none. Embeddings and statistics rows keep their own identifiers (JOB-103, JOB-136).

_Today:_ the identifier is a digest of the kind, the model and the key, then the rank, never the job (`derive_prefix` and `JobWriter.replace`, `packages/pixano-worker/src/pixano_worker/writer.py`). The write upserts by identifier (`Dataset.update_data`, `merge_insert("id").when_matched_update_all().when_not_matched_insert_all()`, `src/pixano/datasets/dataset.py`), so a rerun of the same kind, model and key writes over the earlier run's rows at the ranks it takes again. It then deletes the pending rows the earlier run left beyond what it wrote, found by that prefix, but those whose rank it keeps (JOB-84, JOB-85), and, when the write carries entities, the entities of that prefix the same way.

**JOB-84 (target).** A job MUST NOT delete an annotation or an entity, nor write over one, whoever made it: a person, another model, or an earlier job of the same kind and model. A kind MUST NOT have a parameter that asks it to.

_Why:_ a person runs several models, then chooses which proposals to keep, or merges them. Choosing, merging and deleting belong to a person's review and to other processes, never to a job (decided on 2026-12-02). Derived data is neither an annotation nor an entity, and keeps its own rules: the vectors and tables of the embeddings (JOB-103, JOB-107), the rows and columns of the statistics (JOB-136).

_Today:_ a rerun replaces the rows no person reviewed (`NOT_REVIEWED_STATUSES`, [DATA-14](./data-model.md)) that the same kind, model and key wrote (`JobWriter.replace`, `packages/pixano-worker/src/pixano_worker/writer.py`). A row a person accepted keeps its rank, and so does a row that a write's `covers` leaves out; the new rows take the ranks left free, and the other rows are written over or deleted (JOB-83). Before a write rewrites an entity at its rank, or sweeps it, it deletes every model's row nobody reviewed that names it by `entity_id`, in every Lance table but the statistics ones, whatever its kind or its model (`_attached_work`, `_delete_derived`): a message (`entity_ids`) or a relation (`subject_id`, `object_id`) that names it otherwise stays. `JobWriter.drop_pending` deletes, from a `prepare` asked for it, every model's row the kind wrote that nobody reviewed, whatever its model: detection's and segmentation's `replace_previous` (JOB-111, JOB-146). With entities, it finds what names them the same way (`_attached_work`): it spares a row whose entity a person's work names, or whose entity has a child entity, and deletes first the models' unreviewed rows naming the other entities, then those entities, then the rows. These reads go through the Lance table handles this worker caches, which stay on the version they opened until this worker's next `Dataset.write_lock` (`src/pixano/datasets/dataset.py`): a row a person accepts through the app since the worker's last write can be written over as pending, or deleted as stale, a window of seconds for detection and of a whole video for tracking, which writes at the video's end only (JOB-122). The kinds delete more on their own (JOB-113, JOB-124, JOB-125), and the demonstration kinds `fake` and `label` write over and sweep their rows, which no review keeps (JOB-30, target).

**JOB-85 (target).** A job MUST write every result its inference gave for its request, whatever the dataset holds: it MUST NOT compare a result with the annotations and entities of the dataset, nor leave one out because of them. Only a row whose subject is gone since the job read it MUST NOT be written:

- a row that names a record or an entity deleted since, even when another one has its id now;
- a row found on an image or a video, or computed from it, that was deleted since, or whose medium was replaced, whoever did it.

The job MUST check it under the write lock or the write lease of the commit that writes the row, against the dataset as it then is. It MUST NOT take what it finds for the same thing because the id is still there. A record or an entity is the same when its `created_at` is, which an edit keeps ([DATA-17](./data-model.md#annotations-provenance-and-review), target), and an entity only while it stays in the same record. An image or a video is the same when its row is the one that the job read the medium from, or holds the same medium. This holds for every kind, the embeddings and the statistics included.

_Why:_ a job runs the inference, and everything it finds is kept: a person's review, or another process, chooses among the proposals (decided on 2026-12-02). The request is no such comparison: the classes asked for and the thresholds sent to the model (JOB-111). Nor is setting a malformed result aside (JOB-114, JOB-121, a box the image's edges reduce to nothing), nor the input a kind chooses: the entities a track follows, and the annotation that prompts it (JOB-115, JOB-117, JOB-118). A row naming a deleted record or entity would name nothing. No import gives the id of a deleted record to another one ([IO-54](./import-export.md#add-and-replace), target), but Python can put another image under the ids of one that it deleted, or write over it: the boxes found on the first would show on the second. To check it costs no second read of the medium, most of the time: the address that Lance gives a row changes when Pixano writes the whole row again, and not when others are added. Compacting the table changes it too, and only then are the media compared. The API and Python can also delete a cat and create a dog under its id, on the same image: the mask of the cat would name the dog. The whole row of an entity is not compared, since a person who corrects its class does not make it another one. A deletion undone by creating the row again gets no late result either, and a later job proposes on it (JOB-161).

_Today:_ when a write carries the entities its rows name, an entity that a person's work names by `entity_id` in a Lance table other than the statistics ones, or that has a child entity, keeps its rank, and the new rows take the ranks left free (`is_a_persons_work`, `_attached_work` and `JobWriter.replace`, `packages/pixano-worker/src/pixano_worker/writer.py`). Detection asks the writer which pending boxes' entities carry a person's work or have a child entity, protects those boxes like a person's own (`writer.entities_with_a_persons_work`, `_protected_boxes`, `kinds/detection.py`), and leaves out a detection that overlaps a protected box (JOB-112). Segmentation leaves out masks because of a person's (JOB-113), and tracking leaves out a frame where a person drew (JOB-125). These reads go through the Lance table handles this worker caches (JOB-84). No kind looks at its image again when it writes: a box found on an image is written on another that took its ids since. Nor can one tell an entity from another created under its id, since entities have no `created_at` yet (DATA-17).

**JOB-161 (target).** A kind that writes annotations or entities MUST NOT run its inference again on a key that an earlier job of the same kind already processed with the same model, the same parameters and the same prompt, and MUST count it as skipped (JOB-48). With another model, other parameters or another prompt, it MUST run, and add what it finds beside what the earlier job wrote (JOB-83). Segmentation MUST decide it for each box of an image: it prompts only the boxes that no earlier job prompted at the same place, and skips an image left with none. Processed means produced or skipped, not quarantined. The model is the one its `model` parameter names, by its name. The parameters are those its provenance records (JOB-95, JOB-152): for detection, `classes`, `box_threshold` and `media`, never `chunk_size`, `max_retries`, `request_timeout_s`, nor a selection of items. Of the ranges settled for a job (JOB-190, target), only the one of the view that the key belongs to counts, for every kind, and a view with none counts as it did before kinds took a range, but for the first frame of a tracking chunk that JOB-190 adds to the request.

A kind MUST learn which of its requests an earlier job processed only from its reader (`reader.processed`), before it runs its inference, and MUST list what it processed to its writer (`writer.record_processed`), after the rows it wrote: the engine reads and records them in the history (JOB-163 to JOB-165, targets). What the same job recorded does not count, so that a chunk that runs again does its work again (JOB-82), but for what an identical job recorded meanwhile (JOB-165).

_Why:_ the same model, asked the same thing about the same key, would only propose again what it proposed, beside it. Another model, other parameters or another prompt make another proposal, which a person compares with the first and chooses from (decided on 2026-12-02). A moved box, or a track started again from a corrected keyframe, is another prompt, so the job runs. A quarantined key got no answer, so it runs again. The annotations alone cannot tell what was processed: an image where the model found nothing leaves none, and neither does one whose proposals a person all rejected. A person who adds a box to an image and runs the segmentation again gets a mask for that box, not a second one for each of the others. Embeddings and statistics are derived data, which every job computes again (JOB-103, JOB-136).

_Today:_ a job runs its inference on every key it planned, whatever an earlier job computed there (`media_chunks`, `packages/pixano-worker/src/pixano_worker/kinds/base.py`; `TrackingKind.plan`, `kinds/tracking.py`), and a rerun of the same kind, model and key writes over what the earlier run wrote and nobody reviewed (JOB-83, JOB-84). Nothing records what a job processed.

**JOB-86.** Removed on 2026-12-02 ([#878](https://github.com/pixano/pixano/pull/878)).

**JOB-87.** Removed on 2026-12-02 ([#878](https://github.com/pixano/pixano/pull/878)).

**JOB-88.** Removed on 2026-12-02 ([#878](https://github.com/pixano/pixano/pull/878)).

**JOB-89.** Within a worker, the writes to one dataset MUST be serialised by one lock per dataset, held around a kind's whole `write`, its reads included, and around `prepare` and `finalize`. `process` MUST run outside it.

_Why:_ LanceDB is not made for concurrent writes on a table, and the dataset's own lock never waits: two writes of one worker would fail one of them. What a kind reads inside `write`, such as whether an entity its rows name still exists (JOB-85), belongs to the same serialisation. Across processes nothing serialises writes today; [ARCH-14](./overview.md#data-plane) (target) gives every writer a lease.

**JOB-90.** Every wait for that lock MUST be bounded: a planning waits `PLANNING_WRITE_LOCK_WAIT_S` (JOB-36), and a chunk waits `CHUNK_WRITE_LOCK_WAIT_S`, then is handed back as transient.

_Why:_ the lock lives at module level, so renewing the pool cannot release it, and a write that never returns holds it until the process ends. A chunk's wait outlasts the writes queued ahead and stays far below a chunk's time limit.

**JOB-91.** On a local dataset, a chunk's write that another process's write refuses (`DatasetBusyError`) MUST be tried again at short intervals (`CHUNK_DATASET_BUSY_RETRY_S`) for a bounded time (`CHUNK_DATASET_BUSY_WAIT_S`), then the chunk handed back as transient. A write through a dataset recreated underneath (`DatasetReplacedError`) MUST fail the chunk.

_Why:_ the result is in memory, and its inference is the costly part, while a person's save lasts a fraction of a second. Past that wait, something longer holds the dataset, such as an `add` import until [IO-55](./import-export.md#add-and-replace) (target) is reached, and the chunk waits its turn in the queue rather than in a slot. On S3 nothing refuses a write ([Known limits](#known-limits)); [ARCH-14](./overview.md#data-plane) and [DATA-39](./data-model.md) (targets) give every writer a lease.

**JOB-92.** Until compaction is a maintenance job ([DATA-49](./data-model.md), target), the writer MUST compact a Lance table after every `COMPACT_EVERY_WRITES` writes to it in a dataset, counted within a worker since it started, in the chunk that triggers it and under the write lock, and clean the versions older than `KEEP_OLD_VERSIONS_FOR`. It MUST NOT compact `videos` ([DATA-83](./data-model.md#embeddings-statistics-queries-and-lifecycle-hygiene), target): there, it MUST only clean the old versions. A compaction that fails MUST be logged, and MUST NOT fail the chunk.

_Why:_ each write makes a Lance version, 6 250 of them for a job of 50 000 images, and a fragmented table slows every read. The delay protects a reader that holds an older version. DATA-49 takes the compaction out of the chunks' write lock.

**JOB-93.** A worker MUST keep a bounded number of datasets open, and open again a cached dataset that another process replaced, or whose description it changed (`Dataset.is_stale`). Until [DATA-33](./data-model.md#storage-roots-platform-and-catalogue) (target) puts the description in the catalogue, this holds on a local dataset only, whose description is its `info.json` and its `embeddings.json`, and a dataset whose files cannot be examined MUST be served as it was opened. Planning and the final chunk MUST open the dataset again outside the cache.

_Why:_ a chunk must not read a space another worker created, or write into one it deleted, from what this worker read before. Opening again a dataset that cannot be examined would fail the same way. A change to a Lance table's rows alone does not make a dataset stale, and on S3 nothing does ([Known limits](#known-limits)).

**JOB-94.** The writer MUST answer, without the dataset's lock, statistics columns a dataset already holds from the statistics table's own schema (`JobWriter.ensure_statistics`), and, until JOB-162 (target) is reached, a Lance table the dataset already declares from the dataset's metadata (`JobWriter.ensure_table`). Only adding a column, or a canonical Lance table until then, MUST take the lock.

_Why:_ that lock never waits. Taken by every job for nothing, it refused the job whenever someone else was writing the dataset.

**JOB-162 (target).** A job MUST NOT create a canonical Lance table in a dataset that exists, nor declare one in its description. A kind MUST refuse at planning a dataset that lacks a canonical Lance table it writes into, and name the table, as detection does for `bboxes` and `entities` (JOB-110). The one exception: the embeddings job MAY create its model's Lance table (`embeddings_<space_id>`), which is not canonical ([DATA-43](./data-model.md)), and a job MAY add a column to a Lance table, a statistic's column (JOB-136) or the text field `category` that detection gives entities that have none (JOB-109).

_Why:_ Pixano knows every canonical table a person or a job can write into, and creates them all, empty, with the dataset ([DATA-54](./data-model.md), target): every dataset is ready for every job and for a person's annotation, and no job changes a dataset's tables (decided on 2026-12-02). An embeddings table takes its width from the model alone (JOB-106), a statistic's column takes its name from a statistic composed later (JOB-129), and a detection's class needs a text field the entities may lack (JOB-109): none of them can be made in advance. The layout migration that opening a dataset runs today (`Dataset.__init__`) is the dataset layer's, not a job's own act, and [DATA-65](./data-model.md#layout-version) (target) ends it.

_Today:_ segmentation and tracking create the `masks`, `bboxes` and `tracklets` Lance tables they write into when the dataset lacks them, in `prepare` and again in `write`, and declare them in `info.json` (`JobWriter.ensure_table`, then `Dataset.ensure_annotation_table`, `src/pixano/datasets/dataset.py`). Segmentation's planning accepts a dataset without `masks`, and a tracking job creates `tracklets` and the tables of the output it was asked for only: one asked for boxes alone creates no masks table. The statistics job creates the statistics Lance table of each level it computes, `record_statistics` or `entity_statistics`, when the dataset lacks it (`JobWriter.ensure_statistics`, then `Dataset.ensure_statistic_columns`; JOB-136).

**JOB-95.** Until runs are recorded once in the dataset ([DATA-16](./data-model.md), target), every row written with `writer.provenance()` MUST carry the `source_type` its kind declares, the kind's name as `source_name`, and in `source_metadata` a JSON object: `job_id`, `kind`, `model` and `model_version` when the kind runs a model, and `params`, the job's parameters minus the engine's. A kind whose `source_type` is `model` MUST get `review_status = "pending"` from the writer, and a kind MUST NOT set `review_status` itself.

_Why:_ the jobs are cleaned by truncating the queue tables, so the job identifier is kept as the label of the run, which also names the run in the history once JOB-163 (target) is reached, and the rest says how the row was made without PostgreSQL to look it up in: a dataset is read, exported and moved without it. A model's row arrives to be reviewed ([DATA-14](./data-model.md)). [DATA-16](./data-model.md) (target) records the run once in the dataset and has rows name it.

**JOB-96.** A kind that runs no model MUST NOT declare `source_type = "model"`. `source_type` MUST take the vocabulary of Pixano's schemas (`pixano.schemas`): `model`, `human`, `ground_truth` or `other`.

_Why:_ what matters to a reviewer is whether a model made the row. A count measured by a rule is not a prediction, and `job` is refused at write time.

### Media

**JOB-97.** Until media reach the inference as [ARCH-21](./overview.md#media-cache-and-the-way-to-the-inference) (target) says, and a dataset holds its media as [DATA-22](./data-model.md) (target) says, the worker MUST designate each medium for the inference in this order (`MediaResolver.resolve`): an `http://`, `https://` or `s3://` URI as it is; a path under `PIXANO_MEDIA_ROOT`, as the same path under `PIXANO_INFERENCE_MEDIA_ROOT`; otherwise the view's bytes, read from the dataset and sent as a data URI. It MUST say which it chose (`ResolvedMedia.designation`: `url`, `path` or `bytes`).

_Why:_ a path is preferred, and bytes are the fallback, since a view imported in `embed` mode, the default, has no path. What was chosen decides what can be checked when the inference refuses a medium (JOB-45). The bytes sent as base64 are today's fallback: ARCH-21 forbids base64 in a JSON body, and [ARCH-12](./overview.md#data-plane) and DATA-22 (targets) keep media in Lance, admit only `https://` and `s3://` URIs, and translate no path.

**JOB-98.** A path MUST be normalised before it is compared to the media root, and only an absolute path under the root MUST be translated.

_Why:_ the comparison is lexical: `/medias/../etc/passwd` passed for a path under `/medias`.

**JOB-99.** The worker MUST read a medium's file itself only when its real path, links followed, is under the real path of its media root (`MediaResolver.local_path`).

_Why:_ checked on the text of the path, a link under the root to a file outside it was read, and resent to the inference.

**JOB-100.** A chunk MUST carry what designates its work, identifiers, never the data itself.

_Why:_ encoded images in payloads would swell the queue table `job_chunks` by the weight of the dataset.

**JOB-191 (target).** The detection and segmentation kinds MUST put in quarantine a value image whose size, as the inference read it ([INF-41](./inference.md#value-images), target), is not the one that the dataset records, when it records one ([DATA-64](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target), and name both sizes.

_Why:_ a box is placed by the size of its image. An import checks that size only for an image that it embeds ([IO-145](./import-export.md#media-embed-or-uri), target), not for one that it leaves at a remote URI ([IO-146](./import-export.md#media-embed-or-uri), target): recorded as 1920 × 1080, an image of 1280 × 720 would get in its middle a box found in its lower right corner. Tracking sets aside a mask that is not of its frame's size (JOB-121).

_Today:_ detection places and writes such a box without a word (`placed`, `packages/pixano-worker/src/pixano_worker/kinds/boxes.py`). Segmentation does put in quarantine an image whose mask has another size (`MASK_SIZE_DIFFERS`, `packages/pixano-worker/src/pixano_worker/kinds/segmentation.py`).

### The embeddings kind

**JOB-101.** The embeddings kind MUST write one vector per medium, with its `view_id`, into the embeddings table of its model ([DATA-43](./data-model.md)). Its task MUST be a medium, of the types the job chose; it sends images only. Its chunk MUST name the media table, the media and the checkpoint planning read, and its media MUST be sent to the inference in one call; a batch the inference refuses MUST be split in two until the media refused on their own are isolated.

_Why:_ a nuScenes record holds six camera images and a lidar sweep: by record, a chunk held six images or none. By medium, a chunk's cost is its number of calls.

**JOB-102.** The embeddings kind's `chunk_size` MUST be both the unit of work and the size of the batch sent to the inference; a kind that needs the two apart MUST declare a `batch_size` of its own.

_Why:_ its default, 8 today, was measured on the CPU stack: bigger batches were slower, with the cost inside the inference call, and 8 is also the smallest unit a retry redoes. On a GPU the order will probably reverse, which is what the parameter is for.

**JOB-103.** An embedding's identifier MUST be a digest of the kind and its medium, without the model (`derive_id(kind, view_id)`), and an embedding row MUST carry no provenance. Vectors written one per record, under the identifiers of an earlier version, MUST stay until a job of their model runs with `replace_existing_embeddings`.

_Why:_ an embeddings table holds one model, so a rerun overwrites a medium's vector. The model and its checkpoint name the space a vector goes to.

**JOB-104.** Until [DATA-43](./data-model.md#embeddings-statistics-queries-and-lifecycle-hygiene) (target) declares the embedding spaces in the catalogue, the embeddings kind MUST refuse at planning a dataset whose `embeddings.json` it cannot read entirely. Another model's vectors MUST NOT refuse a job.

_Why:_ rewritten, the description would lose what this build left out, and the vectors it names. Each model has an embeddings table of its own.

**JOB-105.** A chunk MUST write its vectors under the checkpoint the inference serves right after the chunk's call, else under the one planning read, and never under one remembered from another job. Planning MUST read the checkpoint again, and forget it when the server cannot be asked. Planning MUST refuse a job when the server names no checkpoint and the dataset holds several checkpoints of the model. A chunk that cannot tell its checkpoint among several spaces MUST be handed back as transient, and one whose checkpoint matches several spaces recorded without theirs MUST fail. A chunk that cannot tell its checkpoint, on a dataset holding one space of the name, MUST write into that space and say so in the log.

_Why:_ the server does not say which weights answered a call, so the closest is to ask right after it. Weights deployed again during a job go to a space of their own. Nothing is placed by guess.

**JOB-106.** A chunk MUST find or create its model's space, and write its vectors, under one acquisition of the dataset's write lock, which reads the description again (`Dataset.upsert_record_embeddings`).

_Why:_ on a local dataset, a space another worker created meanwhile is found, not created twice; one it deleted is created again, never written into from what this worker read before. On S3 the lock does nothing ([Known limits](#known-limits)); [ARCH-14](./overview.md#data-plane) (target) gives every writer a lease.

**JOB-107.** `replace_existing_embeddings` MUST empty, in `prepare`, the embeddings table of the job's model and checkpoint in place, keeping its space's identifier, its place and the default, the other models' tables kept. A job whose checkpoint is not told MUST empty only a space recorded without one, and MUST be refused rather than empty a space whose checkpoint is told.

_Why:_ accepted under conditions: the vectors are dropped once, under the planning lease, and the form asks for confirmation. A space of a told checkpoint may hold other weights' vectors.

**JOB-108.** Until index refreshes are maintenance jobs ([DATA-49](./data-model.md), target), the embeddings kind's `finalize` MUST index every space of the model's name (`writer.index_embeddings`): compact its table, build its `record_id` index, then the vector index the space declares when the table holds enough vectors ([DATA-44](./data-model.md)), each rebuilt whole. It MUST NOT take the dataset's own lock. A build that fails MUST hand the final chunk back as transient, once every space was tried.

_Why:_ an index is trained on the whole table, which no chunk sees, and would be trained again at every write. Building an index changes no row, so a person's save is never refused for it. A build fails mostly on a commit of another writer of the table, and passes later. The final chunk cannot tell which checkpoint of the name the job wrote. DATA-49 takes the build out of the chunks' write lock.

### The detection kind

**JOB-109.** The detection kind MUST write each box into `bboxes`, pending, in normalised `xywh`, with the model's score as `confidence`, brought within [0, 1], and the entity it names into `entities`, sharing the box's identifier. The class MUST go in the field `label_field_of` chooses, and entities whose schema has no text field MUST gain `category`, a column JOB-162 lets a job add. Its key MUST be the image, with one call per image.

_Why:_ the box and its entity share one identifier, derived as JOB-83 says, so a replay writes the same entity, never a second one. The class goes where the interface reads a class. The inference's detection endpoint takes one image.

**JOB-110.** Planning MUST refuse a dataset without a `bboxes` or an `entities` table, and one whose entities hold no text field and a `category` field of another type. An image whose size the dataset does not record MUST be measured from its header, and quarantined when it cannot be.

_Why:_ every write would fail on such a dataset, chunk after chunk. A dataset imported by URI records no size.

**JOB-111 (target).** A detection job asked for `classes` MUST keep only the boxes of those classes that the model answered, case aside, and a job asked for none every class. It MUST write what it keeps beside the boxes the dataset holds, whatever their class or model.

_Why:_ the classes are the person's request, not a comparison with the dataset (JOB-85). Asked for dogs, then for bicycles, a job keeps the dogs (decided 2026-10-20), and every earlier box with them (decided 2026-12-02). No parameter deletes a box (JOB-84), so `replace_previous` goes.

_Today:_ the job keeps the classes asked for (`placed`, `kinds/boxes.py`), but replaces the pending boxes of those classes the same model wrote on the image, and without classes every pending box the same model wrote there (`_classes_covered`, the `covers` it gives `JobWriter.replace`, `kinds/detection.py`). `replace_previous`, confirmed in the form, deletes at planning the kind's pending boxes, whatever their model, with their entities: only those of the classes asked for when there are some (`JobWriter.drop_pending`, from `DetectionKind.prepare`).

**JOB-112 (target).** A detection MUST be written whatever box it overlaps on the image: a person's, an accepted one, another model's or its own model's.

_Why:_ a person, or another process, chooses between a model's box and the boxes already there, or merges them, never the job (JOB-85). The parameter `overlap_threshold` goes with the filter.

_Today:_ a detection is not written when its intersection over union with a box a person drew or accepted, of the same class, case aside, reaches `overlap_threshold` (0.5 by default). A person's box without a class stands for any class, and a pending box whose entity carries a person's work, or has a child entity, is protected like a person's box (`_protected_boxes`, `kinds/detection.py`; `covered`, `kinds/boxes.py`). The boxes are read through the Lance table handles this worker caches (JOB-84).

### The segmentation kind

**JOB-113 (target).** A segmentation MUST prompt every box of the image whose entity exists, and write every mask the model answers, whatever masks the dataset holds: a person's, an accepted one, another model's.

_Why:_ as JOB-112 says of a box: a person, or another process, chooses among the masks, never the job (JOB-85). The parameter `overlap_threshold` goes with the filter. The rest of how the kind writes its masks is provisional ([Open questions](#open-questions)).

_Today:_ segmentation prompts no box whose entity holds a mask a person drew or accepted on that image, skips an image left with no box to prompt, and then deletes the same model's pending masks on that image (`SegmentationKind.process` and `SegmentationKind.write`, `kinds/segmentation.py`). At write, it reads the boxes and a person's masks again, and leaves out a mask whose box moved, went or names another entity, a mask on an entity that holds a person's mask on that image, and a mask whose intersection over union with such a mask, on an entity of the same class or of none, case aside, reaches `overlap_threshold` (0.5 by default), counted pixel by pixel on one grid and between bounding boxes otherwise (`covered`, `kinds/masks.py`). These reads go through the Lance table handles this worker caches (JOB-84).

**JOB-114.** Every mask MUST be checked (`packages/pixano-worker/src/pixano_worker/kinds/masks.py`) before pycocotools reads it. The kind MUST NOT invent a score for a mask.

_Why:_ pycocotools loops for ever, holding the GIL, on runs that do not fill their grid. A mask has no score column, and a placeholder would read as a score.

### The tracking kind

**JOB-115.** A tracking job MUST follow each entity it names (`objects: [{record_id, entity_id, frame_index}]`) from that frame, prompted by its box or mask there, whoever drew it. A job that names none MUST follow every entity a person annotated on a frame of a video, from the first frame where they did; a model's annotation MUST start no track unless a person accepted it. The model MUST be one the inference serves for `tracking` (the task `video_mask_generation`).

_Why:_ one kind for one entity and for a whole dataset (decided 2026-11-05). The generic form cannot build a list of entities, so a job submitted there names none.

**JOB-116.** A video MUST be one chunk, from the earliest keyframe of its entities to its end, and its tasks MUST be its frames after that keyframe. Until videos are stored as video ([DATA-23](./data-model.md), [ARCH-16](./overview.md#data-plane), targets), the kind MUST read a video stored as frames: a view of a record whose frames are a sequence, told apart by their logical name ([DATA-2](./data-model.md)), an annotation naming its video by `view_id` and its frame by `frame_index`. A video with no frame after the keyframe MUST NOT be planned, and a job with no video left MUST be refused.

_Why:_ an entity's identity runs through the whole video, which chunks cut across would lose. A record filmed by several cameras holds as many videos.

**JOB-117.** A job that names no entity MUST look for its keyframes among a person's work only, filtered in the query, and read in one pass.

_Why:_ what models proposed, the masks of earlier tracks included, is not read at planning. A filter read by pages reads every matching row again for each page.

**JOB-118.** The frames MUST go to the inference by windows of `window` frames for one entity; a call that follows several entities takes as many times fewer frames, two at least. A window MUST start on the previous window's last frame, prompted with the mask the model gave there. An entity MUST be prompted on its keyframe by a person's mask there, else their box, else the model's. Tracking MUST go forward only. An entity with no mask on a window's last frame is lost, and leaves the video.

_Why:_ on the local stack's CPU, sixteen frames, today's default, keep a call between four and eight minutes, and each entity costs about as much as a frame. A box a person draws where the model drifted prompts the track, not the drifted mask. Forward only was decided on 2026-11-05.

**JOB-119.** By default, a failed tracking call MUST NOT be tried again at once (`max_retries` defaults to 0): its chunk goes back to the queue, after its delay. The client's limit on a call (`request_timeout_s`) MUST default to more than the inference's own limit on a tracking call.

_Why:_ a replica answers one call at a time, and goes on computing a call that timed out: a retry would wait behind it, and the window would be computed twice. The server's answer must arrive before the client gives up. Today's default, 1 860 s, is a minute above the local inference's limit; a job may ask for up to ten retries.

**JOB-120.** A video one of whose frames cannot be found, or that the inference refuses (JOB-46, target), MUST go to the quarantine whole, as one item named by its first frame, its record and its camera in the detail, its other frames skipped. A frame on which no entity got a mask MUST be skipped. A silence of the inference MUST be transient.

_Why:_ no entity can be carried across a missing frame.

**JOB-121.** A mask the model answers empty, unreadable, or not of its frame's height and width when the frame records them, MUST be set aside: its entity counts as lost on that frame, and gets no mask and no box there. The write MUST log how many were set aside.

_Why:_ a malformed mask must not be written, and a box drawn around it would be wrong.

**JOB-122 (target).** Nothing MUST be written before a video's end. The rows MUST be keyed by job, video and entity, the boxes and the tracklet with their Lance table's slot added to the key (JOB-83): a replayed video MUST add nothing twice, and a later job MUST add its rows beside those of an earlier one.

_Why:_ an interrupted video is tracked again from its start, and its rows must not double or mix. Each table numbers a key's rows from zero, and the interface finds an annotation by its identifier, whatever its table.

_Today:_ the rows are keyed by kind, model, video and entity, never the job, and replace those of an earlier attempt or run (`_keyed` and `TrackingKind.write`, `kinds/tracking.py`; JOB-83).

**JOB-123.** `output` MUST choose what the job proposes on each frame an entity is followed to: `masks`, the default, `boxes` or `both`, with one tracklet per entity and video spanning them. A box MUST be the bounding box of the model's mask on its frame, in normalised `xywh`, and carry no score: today the mark for none of the `bboxes` schema, `confidence` -1; [DATA-13](./data-model.md) (target) makes it null. The rows MUST carry the video's first frame as `view_id`, the frame's `frame_id` and `frame_index` (on a `Video` row, the columns of [DATA-75](./data-model.md#annotations-provenance-and-review), target), and the tracklet's `tracklet_id`, with every model row's provenance, `output` included and the entities pointed at left out.

_Why:_ boxes were asked for on 2026-11-19, as a choice of the job, masks by default so that nothing changes without it. The choices of this rule were made while implementing, and confirmed on 2026-11-24. SAM 2's video predictor answers masks and no score. The rows sit where the legacy workspace's interactive tracking puts its own.

**JOB-124 (target).** A track from a later frame MUST add its own rows and its own tracklet beside those of the earlier tracks of the entity, and delete nothing (JOB-84). The tracklet MUST span the masks and boxes this job wrote.

_Why:_ a person who draws the box where the model drifted, and tracks again from there, keeps all the first track proposed, and chooses. A tracklet that spans this job's rows alone says what this track proposed.

_Today:_ a track from a later frame replaces the same model's pending rows after its keyframe, and on the keyframe when a person's annotation prompted it, only in the Lance tables of the output it was asked for (`_after`, `_from` and `TrackingKind.write`, `kinds/tracking.py`). The tracklet spans every mask that names it and every box this kind wrote that names it, a person's box not counted: it is written again when that span changes, and deleted when nothing names it any more. A tracklet a person's edit of the entity accepted keeps its span, and the later track gets a tracklet of its own beside it.

**JOB-125 (target).** `write` MUST write what the model answered on every frame the entity was followed to, whatever a person drew there. An entity deleted meanwhile MUST get nothing written, and lose nothing.

_Why:_ a person's mask or box on a frame is no reason to leave out the model's: a person, or another process, chooses (JOB-85). `process` ran outside the write lock, and rows written for an entity deleted meanwhile would name nothing (JOB-85). The keyframe's annotation stays as it is, as every row does (JOB-84).

_Today:_ `write` reads again what a person did, through the Lance table handles this worker caches (JOB-84): a frame on which the entity holds a mask a person drew or accepted gets no model mask, and one on which it holds such a box gets no model box, each table on its own (`_persons_frames` and `TrackingKind.write`, `kinds/tracking.py`). An entity deleted meanwhile gets nothing, and loses the same model's pending masks, boxes and tracklet in that video, whatever the job was asked for.

**JOB-126.** A tracking chunk MUST report its progress after each window, in frames, hear a cancellation between two windows, and declare a weight that grows with its windows.

_Why:_ a video runs for minutes in one chunk, and its time limit must follow its work (JOB-65). Today its weight is its frames divided by the frames each call advances, rounded up, as JOB-65's open question leaves it.

### The statistics kind

**JOB-127.** A statistic MUST be composed from fixed choices only, never a formula or code (`pixano.statistics.definitions`): a level, one value per record or per entity; an element, an annotation kind by its `DatasetInfo` slot or, per record, its entities (`entity`); a measure, a count, or for boxes and masks their area in pixels or the share of their image they cover; an aggregation of several areas, mean, min, max or sum; and optional filters on an entity's attribute, on the annotation's origin, and on a model's review status.

_Why:_ statistics are no fixed list, and a person composes what fits the dataset. Fixed choices can be checked and named.

**JOB-128.** A combination that measures nothing meaningful MUST be refused: entities measured per entity, the area of anything but a box or a mask, an aggregation on a count or none on areas, an origin or a review status on entities, a review status of annotations no model made or of a kind no interface reviews. A review status MUST imply the model's origin.

_Why:_ a statistic that means nothing would fill a column all the same. The same statistic gets the same name whether its origin was given or implied.

**JOB-129.** A statistic's column name, unit and type MUST follow from its choices, within what [DATA-45](./data-model.md) allows a statistics column: lower-case ASCII letters, digits and underscores, a letter first (`COLUMN_NAME_PATTERN`), the unit in the name, each filter adding what it keeps, an attribute's text transliterated to ASCII; a name past 63 characters is cut and ends with a hash of the whole. A count MUST be a whole number with no unit, an area a decimal in px², a share a decimal with none. A label MUST take at most 120 characters, a description 1 000, an attribute value 512.

_Why:_ a dot would read as a nested field, and a leading underscore names the columns Lance adds. 63 characters is PostgreSQL's limit on an identifier, the strictest engine a column may meet.

**JOB-130.** Each measure's computation MUST have a version (`MEASURE_VERSIONS`). A computation that changes MUST take the next version, and its statistic a column of its own; a statistic composed at an older version MUST be neither computed nor offered any more.

_Why:_ new values must not be written over the old ones without a word.

**JOB-131 (target).** The library's statistics, those that people compose, MUST be rows of the production database ([ARCH-5](./overview.md#control-plane)), one row per statistic with its choices as JSON. They are the **registry**. A file or a Lance table MUST NOT hold them. Composing the same choices at the same version MUST answer the statistic stored, its name and label included. A name that another statistic of the same level took MUST end with a hash of its choices, then a number when that is taken too. The database MUST refuse a name twice in one level, by a unique constraint, and two requests at once, on one replica or on two, MUST end as if one had come after the other: a request whose name the database refuses MUST look again for the same choices at the same version before it takes another name. A row that no longer reads as a statistic MUST be left out and logged once, and its name MUST stay taken. Only `pixano-api` MAY write the registry. Only `pixano-api` and the `pixano data` commands, for the follow-ups of an import (JOB-140), MAY read it, through the SQL layer ([ARCH-6](./overview.md#control-plane)). Pixano MUST NOT read the Lance table that held these statistics before.

_Why:_ a name, once stored, is its column for good. A new choice must not change the columns of the registry. A rule added since must not keep the library from opening. A statistic is composed once and offered on every dataset, so it belongs to the deployment, as the catalogue does, and one backup of the database holds both. A constraint of the database holds between two replicas, where a lock in one process does not ([ARCH-8](./overview.md#control-plane), target). The name refused can be the one of the same statistic, which another request has just stored: without a second look, it would be stored twice, under two names. A name is never given back, so that look is enough. A constraint on the choices would compare their JSON, which changes when a choice is added. Nothing is copied from the Lance table: the interface lets nobody compose a statistic yet ([UI-16](./legacy-app.md#explorer-statistics-columns)), and one composed again takes the name that its choices give.

_Today:_ the registry is a LanceDB table, `statistic_definitions`, in the library's `.pixano` folder, which the first statistic composed creates (`StatisticRegistry`, `src/pixano/statistics/registry.py`). The answers and the names are those of this rule within one process of the app: a lock in memory keeps two requests from storing one name, and two replicas can store it twice. The command line reads the table for the follow-ups of an import (`src/pixano/api/jobs/follow_ups.py`).

**JOB-132.** A statistics job MUST receive the definitions it computes in its parameters, a bounded number of them (`MAX_STATISTICS_PER_JOB`), each once, and compute them as they were composed. Each definition MUST agree with its own choices, its level, its type and its unit, or be refused (`StatisticDefinition._agrees_with_its_choices`). The worker MUST NOT open the registry. The kind's parameter schema MUST carry `x-pixano-own-form`.

_Why:_ a job replayed computes what it was submitted with, whatever the registry became. The generic form cannot build definitions: the app sends them itself. Anybody can send a job's parameters: a definition with another level would write into the other level's statistics table, and one with another type would make a column the right values can never go to.

**JOB-133 (target).** A statistics job MUST refuse a definition whose name is neither the one its choices give nor that name suffixed as JOB-131 says.

_Why:_ anybody can send a job's parameters: a definition named as another column of the same type would write over that column's values, and over the definition the dataset records.

_Today:_ `_agrees_with_its_choices` (`src/pixano/statistics/definitions.py`) checks the level, the type and the unit, not the name, and the writer writes into the column the name gives (`write_statistics`, `packages/pixano-worker/src/pixano_worker/writer.py`).

**JOB-134.** The statistics kind MUST call no inference, and declare `source_type = "other"`. Planning MUST refuse, naming them, a statistic whose measure took another version since it was composed, one that measures a mask's area or share, and one that measures what the dataset does not hold or filters on an attribute its entities lack. Planning MUST NOT refuse for this third reason a statistic that the dataset recorded as computed under the same name and choices (`DatasetInfo.statistics`, JOB-136). Every chunk MUST refuse the first two again. A chunk MUST be a batch of at most 1 000 records.

_Why:_ a measure computed otherwise would land in the column of the previous computation. Masks' areas are not measured yet. A worker updated since the plan must refuse as well. A chunk's records are read in one query per Lance table, and 1 000 is the most identifiers one query names. What the dataset holds is what its Lance tables hold a row of ([API-94](./rest-api.md), target). A statistic the dataset computed can be computed again once what it measures is gone: its values then become what JOB-135 gives, 0 for a count, instead of staying those of its last computation (decided on 2026-12-06). The name is the column computed, and the choices what it measured: a statistic of another name, or of other choices, is one the dataset never computed. Today what the dataset holds is what it declares a Lance table for, and an attribute its entities lack is a text or yes-or-no field that the class of `entities` does not declare (`statistic_applies`, `src/pixano/datasets/statistic_choices.py`). Both stay declared, so the third refusal never meets a statistic the dataset computed.

**JOB-135.** The computation (`pixano.statistics.compute`) MUST give: a count as a whole number, 0 when nothing is kept; an aggregation of areas, no value when there is none, a sum of nothing kept 0. Per record, every annotation of the record counts, and the entities counted are those with no `parent_id`; per entity, the annotations that name it. An entity whose attribute does not hold the value a statistic filters on MUST get no value, not 0. A box MUST be measured against the view it is drawn on, its frame when it names one, without being cut at the view's edges; a box whose measure needs its view's size (an area of normalised coordinates, a share of pixel coordinates) and whose view has no known size, or whose area is not a finite number, MUST be left out.

_Why:_ a record without boxes has no mean box area. A statistic that filters on an attribute value does not apply to an entity without it.

**JOB-136.** The statistics job's `prepare` MUST add the statistics columns missing, and, until JOB-162 (target) is reached, the statistics Lance table of each level it computes, `record_statistics` or `entity_statistics`, when the dataset lacks it. Every chunk MUST write only its own columns, on rows whose identifier is the record's or the entity's, and, when the job computes a statistic per entity, delete the rows of the entities its records no longer hold. `finalize` MUST record in the dataset what the job computed (`writer.record_computed_statistics`). Statistics rows MUST carry no provenance.

_Why:_ the other statistics of a row keep their values, and a replay writes the same values over the same rows. The dataset says which job computed each column last. Statistics rows are derived data, which JOB-84 leaves to this rule.

**JOB-137.** The default statistics MUST be the four of `pixano.statistics.defaults`: per record, how many entities, boxes and masks it holds; per entity, the mean share of its image its boxes cover. They MUST be composed as any statistic.

_Why:_ they are what a dataset's overview counts and cannot read from a Lance table as it is. A person composing the same choices gets the same column.

### The playback kind

**JOB-193 (target).** The kind `playback` MUST give a playback copy to each video that is slow to seek, may have one, and has none ([DATA-81](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), [DATA-82](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), targets), and MUST leave every other video alone. A video MUST be one task. A chunk MUST hold the videos to copy of one fragment of the `videos` table, and its weight MUST grow with their images (JOB-65). A job that finds no video to copy MUST end in `done` (JOB-34). The kind runs no model: it encodes with ffmpeg, and planning MUST refuse a job that has videos to copy when the worker has none.

_Why:_ encoding is heavy work, which neither an import nor the server does ([ARCH-23](./overview.md#execution-plane), target). A job that runs again finds only what is left to do, and two imports that end together queue two jobs: the second may find that the first did everything, which is what both were for. Lance writes a column of a fragment whole: added one at a time, each copy would write again those that its fragment already holds.

_Today:_ no kind encodes a video.

**JOB-194 (target).** Before it writes a copy, the kind MUST check that it shows the images of the original, in the same number and at the same times ([DATA-82](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target). A video whose copy does not, or that ffmpeg cannot read, MUST go to the quarantine, with nothing written. The kind MUST write the copies of a chunk in one commit, each one whole, and only for the videos that are still those it read (JOB-85). A video that got its copy since the planning MUST be counted as skipped (JOB-48): the kind MUST look before it encodes, and again in the commit, and MUST leave that copy as it is. A job that stops, fails or is cancelled MUST leave each video as it was, or with its whole copy.

_Why:_ an image lost or moved by the encoding would put every annotation after it on the wrong image. People work in the dataset meanwhile, and wait for no copy.

_Today:_ no kind encodes a video.

### Follow-ups after an import

**JOB-138.** An embeddings follow-up asked for explicitly with no model to name MUST queue nothing, the dataset's own models included, and MUST say so at once.

_Why:_ decided on 2026-11-10: a request with nothing to name is told at once, as before the dataset kept one embeddings table per model, rather than turned into jobs it did not name.

**JOB-139.** Fitted to the dataset the import wrote, the embeddings follow-up MUST become one job per model name: the model the import named, first, then every model the dataset holds. A model the deployment chose MUST stand in only for a dataset without embeddings. A dataset with no still image, or, until [DATA-43](./data-model.md#embeddings-statistics-queries-and-lifecycle-hygiene) (target) is reached, whose `embeddings.json` cannot be read entirely, MUST get no job, with the reason.

_Why:_ the media an import added are in none of the dataset's embeddings (decided 2026-11-06, the details on 2026-11-10). The embeddings job cannot compute only what is missing, so each job computes the whole dataset again, at a cost still open ([Open questions](#open-questions)). A held model the inference no longer serves is refused at its job's planning.

**JOB-140.** Fitted to the dataset the import wrote, the statistics follow-up MUST become the job of every default statistic the dataset holds rows to count for, each with the label the dataset or the library gave it. A dataset with nothing to count MUST get no job, told as not needed (`FollowUp.skipped`), not as a refusal.

_Why:_ nothing in a request tells whether the dataset will hold anything to count, and the records an import adds have no value of the default statistics. Today the job computes the whole dataset again, which stands for now and is to revisit ([Open questions](#open-questions)).

**JOB-141.** An import's follow-ups MUST be queued in one transaction, its statements and lock waits bounded (`QUEUE_STATEMENT_TIMEOUT_MS`). A database error MUST leave every follow-up saying that the queue could not be read, and the database's own message MUST go to the log only. One whose fitting fails MUST say so alone, and the others are queued.

_Why:_ queueing holds the import's runner meanwhile. A database error can name its host, its user, even a password in a mistyped URL.

### The job-kind contract

**JOB-142.** Adding a kind MUST NOT require changing the engine. Until the kinds are found as plug-ins ([ARCH-25](./overview.md#execution-plane), target), a kind MUST be registered in `default_registry` (`packages/pixano-worker/src/pixano_worker/kinds/__init__.py`), and given an example in the contract suite (`packages/pixano-worker/tests/test_kind_contract.py`). The contract suite MUST fail a registered kind without one.

_Why:_ the proof that a kind is a plug-in is mechanical: one suite runs over every kind. A kind nobody knows how to exercise has escaped the contract. [ARCH-25](./overview.md#execution-plane) (target) finds the kinds through entry points.

**JOB-143.** Until a registry of live workers exists ([ARCH-26](./overview.md#execution-plane), target), each worker MUST declare its registry in `job_kinds` at startup, each kind with the JSON schema of its parameters, over the previous declaration of that kind. A declaration MUST NOT be withdrawn when its worker stops.

_Why:_ what the deployed code runs is the only truth the app can check a submission against. Today a job of a declared kind whose workers are all down is accepted and waits; [ARCH-26](./overview.md#execution-plane) (target) brings a registry of live workers.

**JOB-144.** A kind's parameters MUST be a pydantic model that inherits `JobParams`, which forbids unknown fields.

_Why:_ it makes the published schema say `additionalProperties: false`, so a misspelled parameter is refused at submission instead of being ignored.

**JOB-145.** `plan` MUST give every chunk at least one task, and planning a job twice on the same state of the dataset MUST describe the same work. A planning that recorded no chunk, postponed (JOB-35) or cut short, leaves no plan: the next one MUST read the dataset again (JOB-34), and may find more records in it. Once chunks are recorded, the job MUST NOT be planned again (JOB-31, JOB-32). `plan` MUST NOT rely on what `prepare` will do.

_Why:_ a chunk with no task takes a turn and advances nothing. The chunks are recorded in one transaction, so a job that is planned again has no chunk that ran, and no part of an earlier plan to agree with. People and imports write into the dataset between two plannings, so only the one whose chunks are recorded says what the job covers.

**JOB-146.** `prepare` MUST be idempotent, and MUST destroy nothing unless an explicit parameter asks for it, as `replace_existing_embeddings` empties a model's vectors (JOB-107). Once JOB-84 (target) is reached, it deletes no annotation and no entity, whatever its parameters; until then, `replace_previous` does: detection's deletes the kind's pending boxes with their entities, and first every model's row nobody reviewed that names those entities, whatever its kind (JOB-84, JOB-111), and segmentation's the kind's pending masks. `prepare` MUST stay far below the planning's time limit (JOB-37) on the largest dataset it will meet, and MUST let a `DatasetBusyError` through.

_Why:_ a planner that dies after `prepare` lets its lease expire, and the next one does both again. A job with default parameters must never lose what the dataset holds, and annotations and entities are never a job's to delete (JOB-84, target). The runner postpones a busy planning; any other error fails the job.

**JOB-147.** `finalize` MUST be idempotent, MUST delete no row, and MUST read the dataset, never the chunks. It MAY rebuild what derives from the rows, as an index. It MUST raise `TransientError` for a failure of circumstance.

_Why:_ a worker that dies while finalizing lets the final chunk run again, maybe elsewhere. The chunks' payloads and results are gone, and other workers wrote part of them.

**JOB-148.** `process` MUST write nothing. `write` MUST write everything a chunk produces, through the writer, and read through the writer anything it reads. From what it reads, the `write` of a kind that writes annotations or entities MUST decide only which of its rows lost their subject (JOB-85). Until JOB-83, JOB-84 and JOB-85 (targets) are reached, with the kind rules that follow from them (JOB-111 to JOB-113, JOB-124 and JOB-125, targets), it also decides which earlier rows it writes over or deletes, which results it leaves out because of what the dataset holds, and, for tracking, a tracklet's span from the rows that name it. Their `_Today:_` lines say how.

_Why:_ they fail differently: an inference call can be retried, a write must never be half done. The reads inside `write` belong to the serialisation of the write (JOB-89).

**JOB-149.** A kind MUST report a failure by its family: raise `TransientError` for what outlasts the client's own short retries, declare a failed item in its outcome, and raise anything else for a fatal failure.

_Why:_ how a failure is reported decides what the engine does with it (JOB-39). The inference client already retries 502, 503 and 504 in place.

**JOB-150.** A kind whose chunk runs long MUST call `reader.progress.advance_to(done)` as it goes, and `reader.progress.stop_if_cancelled()` between two steps, letting `ChunkCancelled` through.

_Why:_ its job's bar moves, and a cancellation is heard before the chunk ends. A kind that never checks runs its chunk to the end. Progress is no point to resume from: a chunk claimed again starts over.

**JOB-151.** `model_identity` MUST return the model's name and the checkpoint the inference loaded, or nothing for a kind that runs no model. A provenance that cannot be completed MUST NOT fail the chunk.

_Why:_ the checkpoint is what identifies the weights that answered. A server that could not be asked must not cost the chunk its work.

**JOB-152.** The provenance MUST record every parameter but the engine's: `chunk_size`, and what the kind lists in `params_not_in_provenance`, such as a timeout, a count of retries, or a selection of items.

_Why:_ the provenance says what was computed, not how the engine ran it. A selection would copy every identifier into every row.

**JOB-153.** A kind that sends media to the inference MUST declare the types it can send (`supported_media`), take the person's choice as a `media` parameter, and call `refuse_unsupported_media` first in `plan`, so that a job choosing another type is refused whole, the types named. It MUST plan by medium, and a chunk MUST NOT mix media tables. `media_chunks` does this for still media; the tracking kind plans one video per chunk (JOB-116).

_Why:_ a job that ran on the images and skipped the point clouds would look finished while doing less than asked. Two media types never go to the same model.

**JOB-190 (target).** A kind that sends images or frames to the inference MUST settle at planning, once for the whole job, the range on which the model reads the [value images](./data-model.md#purpose-and-concepts) of each view ([DATA-63](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target): the one that the job was given for the view, else the default display range that the view declares. A view with neither has none, and its images are read on their automatic range. Every call MUST carry the range settled for its view, if any, and the pixel values that the view declares ([INF-37](./inference.md#value-images), target). Once an answer on a video has given a range, every later call of the same pass over that video MUST carry it ([INF-39](./inference.md#value-images), target).

A kind that writes annotations or entities MUST take these ranges as an optional parameter, by the view's logical name, their numbers kept exact ([DATA-66](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target). It MUST refuse at planning a range whose minimum is not below its maximum, and a range given to a view that the dataset does not hold, and name the view. The ranges settled, those that the views declare included, MUST be the value of this parameter in the provenance (JOB-152), in the run of the job (JOB-163, target) and when JOB-161 compares two jobs. The provenance of a row MUST also hold the range that the inference answered for its image or its video, when it answered one ([INF-39](./inference.md#value-images), target). JOB-161 does not compare that one, which the job knows only once the inference answered. For tracking, on a view that has no range settled, the request of a key whose keyframe comes after the first frame of its video's chunk (JOB-116) MUST hold that first frame too: the inference finds the range of the video from there ([INF-39](./inference.md#value-images), target). The embeddings kind MUST NOT take a range.

_Why:_ the range that a person chose to look at the images stays in their browser ([UI-98](./legacy-app.md#workspace-value-images), target), where a job cannot read it. One job can work on several views, which can measure different things. A range given to a misspelled view would leave the right one on its default without a word. Settled at planning, the range is the same in every chunk, and a default that the view declares counts as a range that the job was given: a job that is given it by name and a job that is given none ask the same thing, so the second one skips what the first one did (JOB-161). A job on another range asks another thing, and runs again on every image of that view, the ordinary ones included: the worker does not look at what the numbers of an image are, and cannot tell that the range changes nothing for it. The range that the inference answered says on what the model read an image when the job settled none: for a video, it depends on the frame where the job started. On a view with no range, a tracking job reads every entity of a video on the range found from the first frame of its chunk, its earliest keyframe (JOB-116): after a track that starts at frame 0 on values of 1000 to 1200, one that starts at frame 10 on values of 4000 to 5000 comes out all white. Tracked alone, from frame 10, the second entity gets a range of its own, and a request without that first frame: the job runs it. When the first frame of the chunk is the keyframe of a key, the prompt of that key already holds it. Two chunks that start on different frames can still find the same range, which the worker cannot know before the inference answers: both run. The pixel values need no copy: they stay in the dataset, and do not change ([DATA-62](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target). A value image that a job processed before the inference read its numbers ([INF-38](./inference.md#value-images), target) counts as processed all the same: a range given to its view makes a job run on it again. A video goes to the inference in several calls (JOB-118), which must all read it alike. The embeddings kind takes no range: a vector has no provenance (JOB-103) to say on which one it was computed. On the range that its view declares, which does not change, it needs none.

_Today:_ no kind takes a range, and no view declares one. The inference makes an 8-bit image of the values without one, and refuses a `.npy` ([INF-38](./inference.md#value-images), target).

**JOB-192 (target).** A job MUST name an image of a video by its view and its time ([DATA-73](./data-model.md#schemas-types-timestamps-and-serialization), target). A parameter that names one, such as the `objects` of a tracking job (JOB-115), MUST take the view by its logical name, and the time, the number or both. The view MAY be left out: each video of the record where the entity is annotated then finds its own image. It MUST come with a time and a number given together. Planning MUST refuse a time and a number that name two images, and what names no image ([DATA-74](./data-model.md#schemas-types-timestamps-and-serialization), target). An image in an MP4 has no row: where a job needs its identifier, for the key of a task or the identifier of an embedding (JOB-103), it MUST make it from the ID of the `Video` row and the time. The rows that a job writes on an image MUST carry its time ([DATA-75](./data-model.md#annotations-provenance-and-review), target).

_Why:_ a tracking job starts an entity in each video of its record where it is annotated. One time is the same moment in all of them, where one number is not when their rates differ. A time and a number can then agree on one camera and not on another.

_Today:_ a tracking job names an image by its number alone, with no view (`TrackingTarget`, `packages/pixano-worker/src/pixano_worker/kinds/tracking.py`), and reads the videos stored as frames only (JOB-116). The embeddings kind takes still images only (`packages/pixano-worker/src/pixano_worker/kinds/embeddings.py`).

**JOB-154.** A parameter that names a model the inference serves MUST carry `x-pixano-model-task`, with a Pixano task, and no default.

_Why:_ the form offers the models the inference serves for that task. A name written into a kind would be a guess about a deployment.

**JOB-155.** A parameter that destroys something when it is set MUST carry `x-pixano-confirm`, with the text the form shows, and MUST be a boolean with a plain default, not a `default_factory`.

_Why:_ the form turns Run into a confirmation. Pydantic does not publish a factory's value, and the contract suite knows how to set a flag only.

**JOB-156.** A kind whose parameters the generic form cannot build MUST carry `x-pixano-own-form` at the root of its parameter schema, naming the kind's own way in.

_Why:_ the generic form leaves such a kind out.

**JOB-157.** A kind that calls the inference MUST take its address and key from the registry, never from the environment.

_Why:_ a kind must not know about the deployment.

**JOB-158.** What a kind needs from a dataset, and another kind may need too, MUST go in the reader or the writer, or in the modules the kinds share (`kinds/boxes.py`, `kinds/masks.py`, `kinds/inference.py`). A kind MUST NOT import another kind's private helpers.

_Why:_ adding a kind must never mean touching another. A change to the reader or the writer is a change of this contract, made on purpose.

**JOB-159.** Removed on 2026-12-02 ([#878](https://github.com/pixano/pixano/pull/878)).

**JOB-160.** A kind MUST write the model's own score in the score field of the Lance table it writes into ([DATA-14](./data-model.md)), and MUST NOT invent one.

_Why:_ a person's edit keeps the model's score, which must be the model's. The detection kind brings it within [0, 1], the range of `confidence` (JOB-109).

## The settings

The worker reads these variables (`packages/pixano-worker/src/pixano_worker/config.py`, `queue.py`). Any PostgreSQL 14 or later serves, with a role allowed to create a schema while the worker installs its own (JOB-8).

| Variable                        | Default                        | What it is                                                                                                                                                                                                                                                           |
| ------------------------------- | ------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `PIXANO_DATABASE_URL`           | none, required                 | The PostgreSQL of the queue, and of the history of the runs once JOB-163 (target) is reached. Its password is masked in the configuration line logged at startup; other log lines carry the database's message as it is ([ARCH-42](./overview.md#security), target). |
| `PIXANO_INFERENCE_URL`          | none, required                 | The `pixano-inference` server. The worker waits for its `/health` at startup. Required today, also to run the kinds that call no model: see [Open questions](#open-questions).                                                                                       |
| `PIXANO_INFERENCE_API_KEY`      | empty                          | The inference's key, sent as a bearer token.                                                                                                                                                                                                                         |
| `PIXANO_LIBRARY_DIR`            | none, required                 | The library of datasets, as the worker sees it.                                                                                                                                                                                                                      |
| `PIXANO_MEDIA_ROOT`             | none, required                 | The media root, as the worker sees it.                                                                                                                                                                                                                               |
| `PIXANO_INFERENCE_MEDIA_ROOT`   | none, required                 | The same root, as the inference sees it.                                                                                                                                                                                                                             |
| `PIXANO_WORKER_ID`              | `host:pid`                     | The worker's identity (JOB-15).                                                                                                                                                                                                                                      |
| `PIXANO_WORKER_CONCURRENCY`     | 4                              | Chunks in flight. A cautious start, not measured: the inference's own limit on simultaneous calls is shared with every client, and each call has its own timeout.                                                                                                    |
| `PIXANO_WORKER_CHUNK_TIMEOUT_S` | 1800                           | The time limit of a chunk of weight one (JOB-65), above the embeddings kind's worst case, one call and its retries, about twenty minutes.                                                                                                                            |
| `PIXANO_WORKER_HEARTBEAT`       | `/tmp/pixano-worker.heartbeat` | The file the heartbeat touches, and the probe reads.                                                                                                                                                                                                                 |
| `PIXANO_WORKER_DEMO_KINDS`      | false                          | Registers the demonstration kinds `fake` and `label`. JOB-30 (target) stops registering them.                                                                                                                                                                        |

The app reads these for the jobs (`src/pixano/api/settings.py`):

| Variable              | Default | What it is                                                                      |
| --------------------- | ------- | ------------------------------------------------------------------------------- |
| `PIXANO_DATABASE_URL` | none    | The queue. Unset, the jobs routes answer 503 and an import queues no follow-up. |

The settings that decide whether, and with which model, an import asks for its follow-ups (`PIXANO_EMBEDDINGS_AFTER_IMPORT`, `PIXANO_EMBEDDINGS_MODEL`, `PIXANO_STATISTICS_AFTER_IMPORT`) belong to the import and export spec.

The constants that the rules name, with their values today. A rule binds the mechanism, not the value: these are tuning.

| Constant                                                  | Value                                       | Where                               |
| --------------------------------------------------------- | ------------------------------------------- | ----------------------------------- |
| `LEASE_TTL`, `LEASE_REFRESH_INTERVAL`                     | 120 s, refreshed every 40 s                 | `queue.py`                          |
| `MAX_ATTEMPTS`                                            | 5                                           | `queue.py`                          |
| `RETRY_BASE_DELAY`, `RETRY_MAX_DELAY`                     | 15 s, doubled, at most 5 min                | `queue.py`                          |
| `RECLAIM_INTERVAL_S`                                      | 30 s                                        | `runner.py`                         |
| `OUTAGE_BACKOFF_S`                                        | 1, 2, 5, then 10 s                          | `runner.py`                         |
| `CONNECT_TIMEOUT_S` (worker)                              | 5 s, to connect and to borrow from the pool | `__main__.py`                       |
| `UNEXPECTED_ERROR_PAUSE_S`                                | 1 s                                         | `runner.py`                         |
| `UNEXPECTED_ERROR_LOG_EVERY`, `UNEXPECTED_ERROR_LIMIT`    | 60, 60                                      | `runner.py`                         |
| `PLANNING_RETRY_DELAY`                                    | 2 s                                         | `runner.py`                         |
| `PLANNING_WRITE_LOCK_WAIT_S`                              | 10 s                                        | `runner.py`                         |
| `PLANNING_TIMEOUT_S`                                      | 600 s                                       | `runner.py`                         |
| `CHUNK_WRITE_LOCK_WAIT_S`                                 | 300 s                                       | `runner.py`                         |
| `CHUNK_DATASET_BUSY_WAIT_S`, `CHUNK_DATASET_BUSY_RETRY_S` | 30 s, tried every second                    | `runner.py`                         |
| `PROGRESS_INTERVAL_S`                                     | 2 s                                         | `runner.py`                         |
| `SHUTDOWN_GRACE_S`                                        | 30 s                                        | `runner.py`                         |
| `stop_grace_period` of the worker                         | 45 s                                        | `docker-compose.yml`                |
| Open datasets per worker (`_OPEN_DATASETS_MAX`)           | 8                                           | `runner.py`                         |
| `MAX_HEARTBEAT_AGE_S`, `HEARTBEAT_INTERVAL_S`             | dead past 30 s, touched every 10 s          | `config.py`, `__main__.py`          |
| `COMPACT_EVERY_WRITES`                                    | 64                                          | `writer.py`                         |
| `KEEP_OLD_VERSIONS_FOR`                                   | 1 hour                                      | `writer.py`                         |
| A stream's queue (`_SUBSCRIBER_BACKLOG`)                  | 1 000 events                                | `src/pixano/api/jobs/events.py`     |
| `CATCH_UP_SLACK`                                          | 100 identifiers                             | `src/pixano/api/jobs/events.py`     |
| `CONNECT_TIMEOUT_S` (app)                                 | 5 s                                         | `src/pixano/api/jobs/enqueue.py`    |
| `QUEUE_STATEMENT_TIMEOUT_MS`                              | 5 s                                         | `src/pixano/api/jobs/follow_ups.py` |
| Embeddings `chunk_size`                                   | 8 by default                                | `kinds/embeddings.py`               |
| Tracking `window`                                         | 16 frames by default                        | `kinds/tracking.py`                 |
| Tracking `max_retries`                                    | 0 by default, at most 10                    | `kinds/tracking.py`                 |
| Tracking `request_timeout_s`                              | 1 860 s by default                          | `kinds/tracking.py`                 |
| `MAX_STATISTICS_PER_JOB`                                  | 50                                          | `kinds/statistics.py`               |
| Statistics `chunk_size`                                   | 500 by default                              | `kinds/statistics.py`               |

## The routes

All under `/jobs`, in `src/pixano/api/routers/jobs.py`.

| Route                              | What it does                                                                                                                                                                                    |
| ---------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GET /jobs/kinds`                  | The kinds the workers declared, with the JSON schema of their parameters. 503 when no worker ever installed the queue (JOB-74); empty only when the queue exists and no worker declared a kind. |
| `POST /jobs`                       | Submits `{kind, dataset_id, params}` (JOB-78). 202.                                                                                                                                             |
| `GET /jobs?limit=`                 | Every dataset's jobs, most recent first: 50 by default, 200 at most.                                                                                                                            |
| `GET /jobs/{id}`                   | One job: its state, its counters, its outcome, `cancel_requested`, `error`, `finalizing`.                                                                                                       |
| `GET /jobs/{id}/quarantine?limit=` | The items a job set aside, in the order they were: 100 by default, 1 000 at most.                                                                                                               |
| `POST /jobs/{id}/cancel`           | JOB-59.                                                                                                                                                                                         |
| `POST /jobs/{id}/retry`            | JOB-51. 409 for a job neither in error nor cancelled.                                                                                                                                           |
| `GET /jobs/events?types=`          | The stream of every job. `types` keeps `state`, `progress` or both; another name is answered 422. No catch-up.                                                                                  |
| `GET /jobs/{id}/events`            | The stream of one job, progress included, resumed from `Last-Event-ID`.                                                                                                                         |

A stream sends a comment every 15 s while it is silent, so that intermediaries keep it open.

## Known limits

What the code does today that a reader must keep in mind. A bullet may name the rules it relates to; it decides nothing itself.

- **What a worker's write sees of a person's saves.** `write` reads through the worker's cached dataset, which sees this worker's writes and the planning of a job, not a save through the app meanwhile. A segmentation or a track can name an entity deleted then (JOB-85). Until JOB-83 and JOB-84 (targets) are reached, a row a person accepts during the job can also go back to pending, overwritten under its identifier, or be deleted as stale; until JOB-85 (target), what `write` reads to keep a result out misses a mask or a box saved during the job. Review what a job proposed once it is done.
- **A narrow window in segmentation.** The start of `write` does not refresh the Lance table handles: ensuring an existing masks table takes no lock, until JOB-162 (target) removes `JobWriter.ensure_table`, and nothing before the first write does. A planning that opens the dataset again while another job's chunk still writes misses that chunk's last write until its own next write.
- **Each worker holds a PostgreSQL role allowed to create a schema** (JOB-8), and the Compose file gives it the database's own superuser (`docker-compose.yml`). [ARCH-7](./overview.md#control-plane) (target) ends the need for that right, and [ARCH-6](./overview.md#control-plane) (target) takes the worker's credentials away.
- **The app learns of a worker's writes at a job's end** (JOB-73). During a job, what the worker wrote is not visible to a search. A change to `info.json` is the exception on a local dataset (`Dataset.is_stale`).
- **A write that never returns** holds its dataset's write lock in that worker until the worker restarts. That dataset's jobs are postponed at planning, and its chunks, after their inference, wait `CHUNK_WRITE_LOCK_WAIT_S` each in a slot before they are handed back.
- **A URL's host is passed on unchecked.** The worker hands an `http://`, `https://` or `s3://` URI to the inference as it is (JOB-97): only the inference's own allowlist stands between a dataset and an internal address.
- **A medium designated by a path outside the worker's media root** is looked up as bytes in the dataset, which holds none for such a view: it goes to the quarantine as `media not found`.
- **Workers that run different kinds.** A worker that claims the planning or a chunk of a kind it does not run fails it (JOB-33), even when another live worker runs that kind: during a rolling deployment, or with a GPU worker that runs tracking beside a CPU worker that does not, a job can fail with `unknown job kind`.
- **A declaration outlives its kind.** A declaration in `job_kinds` is never withdrawn (JOB-143): a kind no worker registers any more stays offered in the forms and accepted at submission, and every worker fails its jobs, until an operator deletes its row.
- **What holds a detected entity**, until JOB-85 (target) removes the hold, is read in `entity_id` and `parent_id` only: a message (`entity_ids`) or a relation (`subject_id`, `object_id`) a person made about it does not keep its rank. The Lance tables are listed from the worker's cached metadata: a table another process added since is missed by one write.
- **A detection rerun takes the pending masks of the entities it rewrites**, with every other model's row nobody reviewed that names them, even when the same entity comes back at the same rank, so a segmentation runs again after every detection, until JOB-84 (target) is reached.
- **Detection writes each image on its own**: the entities, then the boxes, each a Lance commit, about a tenth of a chunk's time on CPU.
- **Building a vector index** holds the worker's write lock of its dataset for tens of seconds at 50 000 to 100 000 vectors.
- **A statistics chunk holds every annotation of its records in memory**; on a video dataset, a smaller `chunk_size` keeps it bounded.
- **On S3**, `Dataset.write_lock` and `dataset_mutation_lock` do nothing and `Dataset.is_stale` always answers false. No job writes an S3 dataset today, since the worker opens a local library only.
- **Tracking.** The masks and boxes appear at the video's end only, all at once. An interrupted video pays its windows again. A call outlives the worker that asked for it, and the replica answers one call at a time, so the next attempt and the legacy workspace's interactive tracking wait behind it. Dozens of entities in one video may outlast the half hour a call has. A worker whose machine sleeps loses its running chunks, whose leases expire meanwhile. A missing frame is found when its window comes. Until JOB-124 (target) gives every later track a tracklet of its own, a later track of the same model rewrites the earlier tracklet, unless a person's edit of the entity accepted it: that tracklet keeps its span, and the later track gets one of its own beside it.
- **The jobs routes check no caller.** Anybody who reaches the app can submit, cancel or run again any job; `x-pixano-confirm` is a prompt of the form, not an access control. [ARCH-35](./overview.md#security) (target) authenticates every route.
- **The streams connect without a bound.** Neither connection of a stream has the bound of JOB-80: they wait for psycopg's default. A stream reaches the queue after its headers (JOB-77, target).
- **A database that fails after a route connected** is answered 500, not 503 (JOB-74).
- **A stop during a planning or at startup.** The loop waits for a planning within its turn, up to `PLANNING_TIMEOUT_S`, and the signal handlers are set only once the worker waited for the database and the inference: a supervisor that kills the worker meanwhile kills its chunks with it, without handing them back (JOB-26).

## Writing a job kind

How to add a kind, in the order of the work. The rules of [The job-kind contract](#the-job-kind-contract) say what it must do; this section says how.

1. **Write its parameters**: a model that inherits `JobParams`, with `Field` constraints. Give a model parameter `MODEL_TASK_MARKER` and no default, a destructive flag `CONFIRM_MARKER`, a kind the generic form cannot drive `OWN_FORM_MARKER` (all in `kinds/base.py`). Once JOB-84 (target) is reached, no flag deletes an annotation or an entity: `replace_existing_embeddings` empties a model's vectors (JOB-155). Detection's and segmentation's `replace_previous` carry `CONFIRM_MARKER` to delete annotations today, until JOB-84 (target) removes them: a new kind MUST NOT use it so.
2. **Write `plan(reader, params)`**: check everything that can refuse the job (media types, the canonical Lance tables it writes into, whose absence refuses the job (JOB-162, target), `require_served` for its model), then yield `Chunk(payload=…, task_count=…, weight=…)`. For media, `media_chunks(reader, params.media, chunk_size)` does the split.
3. **Write `process(reader, payload, params)`**: read what the payload designates, call the inference, and return a result. Find and designate media with `chunk_media(reader, table, view_ids)`; classify a failed call with `classify`; when every still medium is refused, call `blame_the_server_or_the_media` (JOB-45). Once JOB-161 (target) is reached, a kind that writes annotations or entities names each of its requests with `self.request_id(params, key, prompt)`, and skips, before it reads a medium, those that `reader.processed(request_ids)` returns.
4. **Write `outcome(result, payload, task_count)`** when the kind skips or quarantines items. Build each item with `quarantined_item(item_id, reason, record_id, **detail)`.
5. **Write `write(writer, result, payload, params)`**: build rows with `writer.table_schema(table)`, spread `writer.provenance()` into each, and write with `writer.replace(table, key, rows, entities)`. Until JOB-83 and JOB-84 (targets) are reached, `replace` also writes over and deletes what the same kind, model and key wrote before: a new kind MUST NOT pass `covers`, nor count on a write that deletes. Once JOB-161 (target) is reached, a kind that writes annotations or entities ends `write` by listing what it processed with `writer.record_processed(requests, entities)`, after its rows. Detection and segmentation also list when a later key fails the write, in a `finally`, so that a job submitted again does not ask again what they wrote; tracking lists only once every object of its video is written.
6. **Add `prepare` or `finalize`** only when the kind needs them, and `model_identity` when it runs a model (`InferenceServer.model_identity`).
7. **Register it** in `default_registry`, and add its example to `CONTRACT_EXAMPLES`.

**Choosing the key.** The key of a write is the smallest thing the output is about: an image for detection and segmentation, a video and an entity for tracking. The identifiers of its rows derive from it (JOB-83), and a rerun is decided on it (JOB-161). A key that does not depend on the chunking lets one item be processed again alone.

**What the reader offers** (`packages/pixano-worker/src/pixano_worker/reader.py`), every `table` a Lance table of the dataset:

- `reader.dataset` and `reader.media`: the dataset, opened when first used, and the media resolver.
- `reader.ids(table, where)`: a table's identifiers, by pages of 2 000, for planning. `reader.count(table, where)` counts.
- `reader.media_tables(media_type)`: the tables that hold media of a type.
- `reader.rows(table, ids)`: rows by identifier.
- `reader.read(table, where)`: the rows matching a filter, for `process`, which has no writer. Not paged: the filter must bound what it reads.
- `reader.processed(request_ids)`, once JOB-161 (target) is reached: those of these requests an earlier job processed on the dataset, which the engine answers from the history (JOB-165, target). The readers given to `plan` and to `finalize` have no history, and asking them is an error.
- `reader.image_size(table, view)`: an image's `(width, height)`, as the dataset records it, else from its header; `None` when unreadable. A mask's `size` is `[height, width]`.
- `reader.resolve_media(table, view)` and `reader.open_media(table, view)`: a medium designated for the inference, and the medium itself, its file else its bytes.
- `reader.progress`: where a long chunk reports and hears a cancellation. The reader given to `plan` has no chunk: its progress counts nothing.

**What the writer offers** (`packages/pixano-worker/src/pixano_worker/writer.py`), every `table` a Lance table of the dataset:

- `writer.provenance()`: the provenance fields of a row (JOB-95).
- `writer.replace(table, key, rows, entities, covers)`: rows with, optionally, one entity each, sharing its identifier. Until JOB-83 and JOB-84 (targets) are reached, it also writes over and deletes the earlier rows of the same kind, model and key, which `covers(row, entity)` narrows: a new kind MUST NOT pass `covers`.
- `writer.drop_pending(table, with_entities, covers)`: for a `prepare` asked to replace the previous proposals, until JOB-84 (target) removes it: a new kind MUST NOT call it.
- `writer.ensure_label_field()`: the entity field a class goes into, `category` added when there is no text field (JOB-162).
- `writer.ensure_table(slot)`: the canonical Lance table of an annotation slot, added when missing. Segmentation and tracking call it from `prepare`, and again before writing, until JOB-162 (target) removes it: a new kind MUST NOT call it, and refuses at planning a dataset without its table instead.
- `writer.table_schema(table)` and `writer.read(table, where)`: the table's schema to build rows with, and rows a kind reads, such as whether the entities its rows name still exist (JOB-85).
- `writer.record_processed(requests, entities)`, once JOB-161 (target) is reached: the record and the key of each request the chunk processed, by the request's digest, which the engine records in the history when the chunk's attempt ends (JOB-165, target). It leaves out only a request whose record, or whose image or video, is gone since, or whose rows name an entity that is, given in `entities` (JOB-85): the dataset holds no answer to it.
- `writer.entities_with_a_persons_work(entity_ids, own_table)`: the entities a person's work names, or that have a child entity, for detection's protection, until JOB-85 (target) removes it: a new kind MUST NOT call it. `is_a_persons_work(row)` beside it tells a person's work, which tracking starts from (JOB-117).
- For embeddings: `writer.write_media_embeddings(...)`, which creates the model's embeddings table with its first vectors (JOB-106), `writer.empty_embeddings(model, checkpoint)`, `writer.index_embeddings(model)`.
- For statistics: `writer.ensure_statistics(definitions)`, `writer.write_statistics(level, rows, columns)`, `writer.forget_object_statistics(record_ids, kept)`, `writer.record_computed_statistics(definitions)`.

**Geometry** shared by kinds lives in `kinds/boxes.py` (where a box lands in pixels, and how much two boxes overlap, for the filter JOB-112 (target) removes) and `kinds/masks.py` (how much two masks overlap, for the filter JOB-113 (target) removes, and the checks a mask passes before pycocotools reads it).

**When the reader or the writer lacks something**, add it there, for every kind, and document it here.

## Open questions

- **The routes of the worker** ([ARCH-24](./overview.md#execution-plane) to [ARCH-28](./overview.md#execution-plane), targets). [`overview.md`](./overview.md#open-questions) leaves to this spec the shape of the worker's API: a claim, a heartbeat, a lease. The proposal there is a group of routes under `/internal/v1/worker/`, which would also carry what the engine reads and records of the history (JOB-165, target). The spec PR that answers it amends every rule that holds only until ARCH-6, ARCH-24 or ARCH-26: JOB-1, JOB-14, JOB-24, JOB-28, JOB-32, JOB-33, JOB-79, JOB-143, JOB-164 and JOB-165. The rules on the worker that installs the schema, JOB-4 to JOB-8, end earlier, with [ARCH-7](./overview.md#control-plane) (target).
- **The worker without the inference.** Does [ARCH-59](./overview.md#inference-plane) hold for `pixano-worker` too, as [`overview.md`](./overview.md#open-questions) asks? Today it refuses to start when `PIXANO_INFERENCE_URL` is not set, also to run the kinds that call no model (JOB-14).
- **How long are jobs and their events kept, and the runs and what they processed?** Nothing deletes jobs today, and the job identifier in a row's provenance is an opaque label for that reason; once JOB-163 (target) is reached, it names a run that the history keeps. Nothing in Pixano deletes from the history either: it grows by a row for every request processed, and what was processed on a deleted dataset is read by no job, unless the dataset is restored ([DATA-77](./data-model.md#deleting-a-dataset), target). A person can make the jobs of a dataset forget what they processed by deleting its rows from `processed`, by its identifier, with no job of it in flight; its runs stay. The answer comes with the accounts and their rights.
- **What the history says of rows a dataset no longer holds** (JOB-163, target). The history is not in the dataset, and does not change when the dataset does. A record deleted, then added again under its identifier, through the API or the Python API, keeps what was processed on it, which no import does any more once [IO-54](./import-export.md#add-and-replace) (target) is reached; so does an image that Python replaced under its identifier, and a dataset restored from a copy, or brought back to an earlier version, which keeps its identifier. A later job of the same kind, model, parameters and prompt skips those keys, and nothing proposes on them again. The options: accept it, a person running the job with other parameters, or making the dataset's jobs forget what they processed (above); a parameter of the kinds that runs again whatever the history holds; or the history told of a record's deletion, which only the engine writes (JOB-165).
- **What does a fresh client see of a job's past events?** The stream of one job replays every one of them on its first connection, 6 250 events for a job of 50 000 images. The options: a bound, or a `since` parameter.
- **Should a write's wait for a busy dataset grow with the chunk's weight?** Today it does not: a dataset held past `CHUNK_DATASET_BUSY_WAIT_S` sends a whole video back to the queue (JOB-91), which then pays its windows again. The options: a fixed wait, as today, so that the chunk waits its turn in the queue rather than in a slot; or a wait that grows with the weight.
- **Listing jobs reads five correlated subqueries per row** (the outcome's three, `finalizing`, the progress of running chunks): 168 to 281 ms for 50 jobs at 256 000 chunks with the first three. The options: counters written when a chunk completes, which amends JOB-50, or a covering index on `(job_id, state)`.
- **What an import's follow-ups cost.** Each embeddings job and the statistics job compute the whole dataset again (JOB-139, JOB-140): an add import of a few images into a dataset of 10 000 holding three models runs about two hours of inference on the CPU stack. Two add imports in a row queue the same jobs twice, embeddings and statistics. The options: a mode of each job that computes only what the import added (the media a model's embeddings table lacks, the records with no value), a job that skips what the same model already computed, as JOB-161 (target) does for annotations, and skipping a follow-up whose job is still to run.
- **How a chunk's weight becomes its time limit** (JOB-65, chosen while implementing, not decided). Today a kind weighs a chunk in inference calls, and the worker gives it its weight times `PIXANO_WORKER_CHUNK_TIMEOUT_S`: a deployment that lowers the setting to fit its fast kinds sends back long chunks the inference would still have answered. The options: the weight multiplies the deployment's limit, as today, so that a slower deployment raises one number for every kind; or the kind gives the chunk a duration of its own, computed from its own timeouts, exact for each kind but out of the deployment's hands.
- **A refused medium designated by URL** (JOB-47). Refused with the rest of its chunk, it goes to the quarantine today. The options: the quarantine, or a retry of the chunk with a reason that names what to check, a host missing from the inference's allowlist or a presigned URL expired.
- **How the segmentation kind writes its masks** (provisional, still to be confirmed). One call per image carries every box on it that names an entity that exists, a detection's or a person's, of any model and status, sorted by identifier, in whole pixels, rounded and cut at the image's edges, asking one mask per box (`multimask_output` false). Each mask names its box's entity, pending, with no entity of its own, under the image as its key and the box as its rank (JOB-83). An image with no such box is skipped with no call. An answer that is not exactly one readable mask per box, of the image's height and width, quarantines the image, and an empty mask is not written. Planning refuses a dataset without a Lance table of boxes or of entities, and one with no box to segment, but, until JOB-84 (target) removes `replace_previous`, not when the job sets it: the job then only clears the kind's pending masks (`SegmentationKind.plan`). To confirm or change: a mask carried by its box's entity, or by an entity of its own. Until JOB-84, JOB-113 and JOB-162 (targets) are reached, the kind also creates the masks table, deletes and writes over pending masks, and leaves masks out because of a person's: their `_Today:_` lines say how.
- **Whether a model whose checkpoint changed under the same name is still the same model** (JOB-161, target). Today a job names its model by its name, and the checkpoint is in the provenance (JOB-95, JOB-151) and, once JOB-163 (target) is reached, in each run too, where no later job compares it.
- **A replay whose inference answers otherwise** (JOB-82; JOB-83, target). A write that only adds keeps the rows an earlier attempt wrote at the ranks both attempts share, and adds the later attempt's rows past them: an attempt that finds six boxes where the first found five, after the model was deployed again for instance, leaves six rows, one of which may repeat another, so the replay does not leave the same rows (JOB-82). Today it does, since a replay writes over the earlier attempt's rows and deletes those past its own (JOB-83). Three more cases would need a row to be updated, which JOB-83 forbids. A second attempt that follows an entity further keeps the first attempt's shorter tracklet (JOB-124). After a crash between the entities and their boxes, a second answer that holds other boxes can attach a box to an entity of another class. And a mask keeps the place and the entity its box had at the first attempt, when a person moves that box or gives it to another entity before the second. The options: accept it, a person's review removing the repeat; or ask more of a replay than JOB-83 gives.

## Decision log

- 2026-11-24: the six choices of the tracking job's boxes (JOB-123 to JOB-125), made while implementing on 2026-11-19, confirmed by @vmulet-benzo; the approval of this spec PR confirms them ([#878](https://github.com/pixano/pixano/pull/878)).
- 2026-11-25: the worker registers no demonstration kind (JOB-30, target), decided by the team ([#878](https://github.com/pixano/pixano/pull/878)).
- 2026-11-25: first version, moved from docs/specs/backend-processing.md and docs/specs/writing-a-job-kind.md, where these decisions were written from 2026-09-14 on, with the job entries of docs/OPEN_QUESTIONS.md. The job-kind contract is a section of this spec, not a spec of its own ([#878](https://github.com/pixano/pixano/pull/878)).
- 2026-12-02: a job never deletes or writes over an annotation or an entity, whoever made it, and keeps every result its inference found, comparing none with the dataset: choosing, merging and deleting belong to a person's review and to other processes (JOB-84, JOB-85, JOB-111 to JOB-113, JOB-124 and JOB-125, targets; JOB-86, JOB-87, JOB-88 and JOB-159 removed; JOB-146 and JOB-148 amended). `replace_previous` and `overlap_threshold` go. This reverses the decision of 2026-10-20 that a rerun of the same model replaces its own rows. Decided by @vmulet-benzo ([#878](https://github.com/pixano/pixano/pull/878)).
- 2026-12-02: a kind that writes annotations or entities does not run its inference again on a key an earlier job of the same kind processed with the same model, parameters and prompt, and runs and adds beside otherwise (JOB-161, target). A row's identifier derives from the job and its key, and a write adds only the rows the Lance table lacks, updating and deleting none (JOB-83 and JOB-122, targets). Decided by @vmulet-benzo ([#878](https://github.com/pixano/pixano/pull/878)).
- 2026-12-02: no job creates a canonical Lance table, which the import and the startup of `pixano-api` create ([DATA-54](./data-model.md), target), and a kind refuses at planning a dataset that lacks one. The embeddings job's own table, a statistic's column and detection's `category` are the one exception (JOB-162, target; JOB-94, JOB-109, JOB-123 and JOB-136 amended). Decided by @vmulet-benzo, on a teammate's proposal ([#878](https://github.com/pixano/pixano/pull/878)).
- 2026-12-02: this spec says which table it means, a Lance table or a queue table in PostgreSQL, and which schema ([#878](https://github.com/pixano/pixano/pull/878)).
- 2026-12-04: a job knows what an earlier job processed from a Lance table of the dataset, `processed_keys` (DATA-55, target), which it records and reads (JOB-161, target), and decides a segmentation box by box. What the dataset holds is what its Lance tables hold a row of, for the statistics too (JOB-134; API-94, target). Decided by @vmulet-benzo; `data-model.md` is for @jrabary to approve ([#878](https://github.com/pixano/pixano/pull/878)).
- 2026-12-06: planning no longer refuses a statistic that the dataset recorded as computed, under the same name and choices, because the dataset no longer holds what it measures or filters on, so that its values become what JOB-135 gives, 0 for a count, instead of staying those of its last computation (JOB-134 amended). Decided by @vmulet-benzo ([#878](https://github.com/pixano/pixano/pull/878)).
- 2026-12-07: what a job processed leaves the dataset for PostgreSQL, with a history of the runs: one row per job the worker planned or refused at planning, with its dataset, kind, model, checkpoint and parameters, complete with their defaults once validated, who submitted it when Pixano knows and when, and one row per request each run processed, with its key and its record, pointing to its run. Both live in `pixano_history`, a schema of their own that survives upgrades and changes only through numbered migrations that go forward, which the worker applies until ARCH-6 gives them to `pixano-api`, and name a dataset by its identifier and creation date, so that a dataset made again under the same identifier starts with nothing processed. Only the engine reads and writes them, never a kind, and a row the history refuses never stops the queue (JOB-163 to JOB-165, targets; JOB-4, JOB-6, JOB-27, JOB-95, the second paragraph of JOB-161 and the Why of JOB-61 amended, with the words, the settings, Writing a job kind and the open questions). What a later job compares stays as it was (JOB-161). This reverses the choice of 2026-12-04 of a Lance table of the dataset, `processed_keys` ([DATA-55](./data-model.md) removed). Decided by @vmulet-benzo ([#878](https://github.com/pixano/pixano/pull/878)).
- 2026-12-08: a planning after a retry replaces the run recorded at the job's refusal, so that the run of a job that ran holds its parameters as validated, its model, its checkpoint and its dataset's creation date. A run recorded at a planning, or with the first chunk of a job planned before the history existed, is never replaced, and a job refused again keeps the run of its first refusal. The run of a refusal is the one row of the history the engine changes (JOB-163 and JOB-165 amended). Decided by @vmulet-benzo ([#878](https://github.com/pixano/pixano/pull/878)).
- 2026-12-16: a kind that sends images or frames to the inference and writes annotations takes, for each view, the range on which its model reads value images, and works on their automatic range when it is given none (JOB-190, target); that range is among the parameters that JOB-161 compares (amended). Decided by @vmulet-benzo: models get the raw numbers (INF-36 to INF-39 of `inference.md`), and a job that is given no range works on the automatic one. Proposed here, for the tech lead to approve: one range for each view, as a parameter of the job ([#919](https://github.com/pixano/pixano/pull/919)).
- 2026-12-17: a job settles the range of each view at planning, the one it was given, else the one that the view declares by default, and sends with each call the pixel values that the view declares (JOB-190 amended). Asked by the review of [#919](https://github.com/pixano/pixano/pull/919), which also asked what the range changes to the provenance and to the search for duplicates. Proposed here, for the tech lead to approve: the provenance holds the range settled and the one that the inference answered, and JOB-161 compares the first alone, so that a job given the declared range by name asks the same thing as a job given none (JOB-161 and JOB-190 amended); a job on another range runs again on the ordinary images of the view too; the embeddings kind follows the declared range and takes none; detection and segmentation put in quarantine a value image that is not of the size recorded (JOB-191, target).
- 2026-12-19: asked by the second review of [#919](https://github.com/pixano/pixano/pull/919): two tracks of one video that has no range share the range found from the first frame of its chunk, and a track run again alone, from a later keyframe, must not be skipped. On a view with no range settled, the request of a tracking key whose keyframe comes after the first frame of its video's chunk holds that first frame (JOB-190 and JOB-161 amended, with the request among the words). The numbers of the ranges a job takes stay exact ([DATA-66](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target; JOB-190 amended).
- 2026-12-22: at ARCH-7 (target), the queue's schema and the history's go to the SQL layer of the package `pixano` and to the migrations that only `pixano init` applies, where they went to `pixano-api` at ARCH-6. The worker gives them up before it stops sending SQL: it then checks the schema and installs nothing, and stays alone to write the history until ARCH-6 (JOB-4, JOB-28 and JOB-164 amended, with the introduction). A worker that refuses a database that `pixano init` has not brought up to date restarts in a loop, as for a stale schema (JOB-27 amended). The queue and the history stay on PostgreSQL until the queue runs on SQLite (ARCH-2, target), and the rules that name PostgreSQL say so (JOB-2, JOB-3, JOB-13, JOB-70, JOB-163 and JOB-164 amended, with the words). Until then, a deployment on SQLite has no queue, and its jobs routes answer the 503 of JOB-74 (amended). No rule changes what the code does today. Decided by @jrabary ([#925](https://github.com/pixano/pixano/pull/925)).
- 2026-12-23: decided by @jrabary: the catalogue alone describes a live dataset, every table of a dataset is created with it, and a dataset of another layout is refused ([DATA-33](./data-model.md#storage-roots-platform-and-catalogue), [DATA-54](./data-model.md#core-data-model-canonical-tables-and-pure-schemas), [DATA-65](./data-model.md#layout-version), targets). JOB-93, JOB-104, JOB-139, JOB-162 and JOB-163 follow, and no longer count on the startup of `pixano-api` to complete a dataset, nor on a dataset with no creation date. An open question is closed, on the statistics after an `add` import into a dataset without its tables ([#931](https://github.com/pixano/pixano/pull/931)).
- 2026-12-25: decided by @jrabary: the statistics that people compose are rows of the production database, where a Lance table of the library held them (JOB-131 amended, now a target). Proposed here, for @jrabary to approve: a unique constraint replaces the lock of one process, and nothing reads the statistics of the Lance table, which are composed again. Asked by the review: a request whose name is refused looks again for the same statistic (JOB-131), and a worker examines the files of a dataset only while they describe it (JOB-93 amended) ([#931](https://github.com/pixano/pixano/pull/931)).
- 2026-12-27: a job names an image of a video by its view and its time, and writes that time on its rows (JOB-192, target), as decided by @jrabary for every annotation ([DATA-75](./data-model.md#annotations-provenance-and-review), target). Proposed here, for @jrabary to approve: a parameter takes the time, the number or both, with the view when both are given, and planning refuses two that disagree. What a track writes on a `Video` row follows DATA-75 (JOB-123 amended) ([#939](https://github.com/pixano/pixano/pull/939)).
- 2026-12-27: the history of the runs names a dataset by its identifier alone, where it added the creation date: Pixano never gives an identifier twice, and no import replaces a dataset any more (JOB-163 and JOB-165 amended; [DATA-67](./data-model.md#storage-roots-platform-and-catalogue), target). Proposed here, for @jrabary to approve ([#941](https://github.com/pixano/pixano/pull/941)).
- 2026-12-28: decided by @jrabary: a job that a person submits during an import does not wait for the end of that import, which holds the dataset for each of its commits only (JOB-35 amended; JOB-145 amended to say which planning counts when the dataset changed between two; JOB-85 amended: a job writes nothing for a record, an entity or an image deleted or replaced since it read it, and JOB-148 follows; [IO-55](./import-export.md#add-and-replace), target; the `_Why:_` of JOB-91 follows) ([#944](https://github.com/pixano/pixano/pull/944)).
- 2026-12-29: decided by @jrabary: a job of the worker encodes again the videos that are slow to seek, and only those. Nobody waits for it, and the images keep their number and their times (JOB-193 and JOB-194, new). Proposed here, for @jrabary to approve: a copy is checked against its original before it is written, and a video whose copy differs stays as it was (JOB-194); the copies of one fragment are written together (JOB-193), and the writer never compacts `videos` (JOB-92 amended). Asked by the second review: a playback job that finds nothing left to do ends in `done` (JOB-34 amended, JOB-193), and a video that another job copied meanwhile is skipped (JOB-194) ([#951](https://github.com/pixano/pixano/pull/951)).
