-- compatible_down_to: 1
-- =====================================
-- Copyright: CEA-LIST/DIASI/SIALV/LVA
-- Author : pixano@cea.fr
-- License: CECILL-C
-- =====================================

-- Migration 0001 of the history of the runs: what the worker keeps of its jobs once the queue forgets
-- them (JOB-163 to JOB-165). Unlike `pixano_jobs`, dropped and recreated whenever its DDL changes
-- (JOB-6), this schema holds what cannot be rebuilt: it only goes forward, one numbered file at a time,
-- each applied once, in one transaction with the others missing, by `history.migrate_history`. A file
-- never changes once released: a test pins its digest.
--
-- The first line says which workers may still start once this file is applied: those that know the
-- migrations 1 to N at least. A migration that the statements of the previous release still work with
-- names that release's last migration; one that breaks them names itself.
--
-- No query parameter: several statements go in one execute. And no table here references
-- `pixano_jobs`: `DROP SCHEMA pixano_jobs CASCADE` (JOB-6) would drop such a constraint without a word,
-- and `TRUNCATE pixano_jobs.jobs CASCADE` would empty the history with the queue.

-- IF NOT EXISTS for the schema alone, as for the queue's: one made beforehand, empty, is taken as it
-- is. The role still needs the right to create a schema, which PostgreSQL checks first (JOB-8). Every
-- table is new here: meeting one already there is a fault the error must show.
CREATE SCHEMA IF NOT EXISTS pixano_history;

-- The migrations applied, one row each, recorded in the transaction that applies them, with the oldest
-- workers each lets start: those that know the migrations 1 to `compatible_down_to` at least.
CREATE TABLE pixano_history.migrations (
    version            integer     PRIMARY KEY CHECK (version > 0),
    name               text        NOT NULL CHECK (name <> ''),
    compatible_down_to integer     NOT NULL CHECK (compatible_down_to BETWEEN 1 AND version),
    applied_at         timestamptz NOT NULL DEFAULT now()
);

-- One row for each job the worker planned, recorded with its plan (JOB-31), or refused at planning,
-- recorded with its failure; for a job an older worker planned, recorded by its first chunk that records
-- what it processed. The run of a refusal is the only one ever updated: once a retry put the job back to
-- planning, the planning that records its plan replaces it, whole. Any other run stays as it was
-- recorded, and a job refused again keeps the run of its first refusal.
CREATE TABLE pixano_history.runs (
    -- The job's identifier in the queue, which the history keeps once the queue forgets the job.
    job_id                uuid        PRIMARY KEY,
    -- The dataset, by `id` and `creation_date` of its info.json, verbatim. The date is '' for a dataset
    -- made before Pixano recorded one, and NULL when the worker never opened the dataset: a kind whose
    -- work is in its parameters, or a job refused before.
    dataset_id            text        NOT NULL CHECK (dataset_id <> ''),
    dataset_creation_date text,
    kind                  text        NOT NULL CHECK (kind <> ''),
    -- The model its `model` parameter names, and the checkpoint the inference named for it at planning
    -- (JOB-151), or for its first chunk that recorded what it processed, for a job an older worker
    -- planned. Both NULL for a kind that runs no model, or a job refused before its planning named its
    -- model; the checkpoint alone when the inference named none or could not be asked. A chunk may write
    -- under another checkpoint (JOB-105): the provenance of its rows says which.
    model                 text,
    checkpoint            text,
    -- The parameters as validated, with their defaults, the engine's and a selection of items included;
    -- as submitted for a job refused at planning, or planned by an older worker.
    params                jsonb       NOT NULL CHECK (jsonb_typeof(params) = 'object'),
    -- Who submitted the job, when Pixano knows: nobody yet, no account exists.
    submitted_by          text,
    -- When the job was submitted: the queue's `created_at`, from the database clock.
    submitted_at          timestamptz NOT NULL,
    -- When the run was recorded: by its planning, for a run that replaced its refusal's.
    recorded_at           timestamptz NOT NULL DEFAULT now(),
    -- Whether the run was recorded at the job's refusal at planning: the one run a planning replaces.
    refused               boolean     NOT NULL DEFAULT false,
    CONSTRAINT runs_checkpoint_of_a_model CHECK (checkpoint IS NULL OR model IS NOT NULL)
);

-- What each run processed: one row per request (JOB-161), keyed first as a later job looks it up.
CREATE TABLE pixano_history.processed (
    -- The dataset whose rows answer the request, the one the chunk wrote into: by `id` and
    -- `creation_date` of its info.json, verbatim.
    dataset_id            text NOT NULL CHECK (dataset_id <> ''),
    dataset_creation_date text NOT NULL,
    -- `JobKind.request_id`: a digest of the kind, the parameters its provenance records (the model's
    -- name among them), the key and the prompt.
    request_id            text NOT NULL CHECK (request_id <> ''),
    job_id                uuid NOT NULL REFERENCES pixano_history.runs (job_id) ON DELETE CASCADE,
    -- The record the request is about.
    record_id             text NOT NULL CHECK (record_id <> ''),
    -- The key the kind named the request with, which its digest does not give back: the view for
    -- detection and segmentation, the record, the view and the tracked entity for tracking.
    key                   text NOT NULL CHECK (key <> ''),
    -- One row per run and request: a chunk that records again adds nothing, and two runs that processed
    -- the same request keep one each.
    PRIMARY KEY (dataset_id, dataset_creation_date, request_id, job_id)
);

-- What a run processed, and a run's deletion (ON DELETE CASCADE), without a scan.
CREATE INDEX processed_job_idx ON pixano_history.processed (job_id);

-- A dataset's runs.
CREATE INDEX runs_dataset_idx ON pixano_history.runs (dataset_id, dataset_creation_date);
