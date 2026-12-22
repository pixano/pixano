# Data model and database

**Status:** Draft
**Owner:** @jrabary
**Last agreed change:** 2026-12-22
**Covers:** `src/pixano/schemas/`, `src/pixano/features/`, `src/pixano/datasets/` except `io/`, and the tables of the catalogue, the snapshots and the write leases in `src/pixano/db/`

## Purpose and concepts

This spec defines Pixano's data model, its LanceDB tables, its on-disk and object-storage layout, its versioning and concurrency rules, and the boundaries of its schema package, `pixano.schemas`.

Pixano stores datasets for physical AI alongside standard computer vision and multimodal workloads. The **number-one design priority** of this data model is lossless, large-scale support — load, annotate, query, export, and train without flattening data or duplicating media — for four canonical formats:

1. **LeRobot v3.0** — embodied robotics and Vision-Language-Action (VLA) episodes with multi-camera random-access MP4 streams, multi-channel state/action/scalar telemetry, language tasks, and dataset-level normalization statistics.
2. **123D (`py123d`)** — multi-modal autonomous driving logs with asynchronous native-rate cameras (Pinhole, Fisheye MEI, F-Theta, Depth), multi-LiDAR/Radar sweeps, `float64` SE(3) ego dynamics, 3D oriented boxes with velocity, traffic light states, routes, and shared city-wide HD vector maps.
3. **COCO** — standard 2D computer vision images, categories, bounding boxes, RLE/polygon masks, and keypoints.
4. **Pixano JSONL v2** — Pixano's normative multimodal interchange format across images, multi-view records, videos, sequence frames, text, VQA conversations, and 3D scenes.

**Part of this spec describes the code today, and part is a target.** A rule marked `(target)` says where the data layer goes, and the line `_Today:_` under it states what the code does instead ([SPEC-14](../README.md#rules)). A rule without the mark is true in the code today. This spec obeys every rule of [`specs/architecture/overview.md`](./overview.md) ([ARCH-1](./overview.md#between-the-specs)).

The words this spec uses:

- A **Lance table** is one LanceDB table, stored as a `<name>.lance` directory. A dataset's Lance tables live in its `db/`: its canonical tables and the table of each embedding space. The library holds one Lance table of its own, `statistic_definitions`, in the library's `.pixano/` folder ([JOB-131](./jobs.md#the-statistics-kind)). A **PostgreSQL table** (today the job queue's, in the PostgreSQL schema `pixano_jobs`, and, once [JOB-163](./jobs.md#the-history-of-the-runs) (target) is reached, the history of the worker's runs, in `pixano_history`), a **SQLite table** (the import and export job store's, `<data_dir>/.pixano/jobs.sqlite`) and the **production database** (the one SQL database of the control plane, on PostgreSQL or SQLite) are as [`overview.md`](./overview.md#purpose-and-concepts) defines them, and no dataset keeps its rows in any of them. In this spec, "table" alone means a Lance table.
- A **canonical table** is the Lance table of one schema family, under the physical name `src/pixano/schemas/table_names.py` gives it (`DATA-2`): `records`, a view table such as `images`, `timeseries`, `entities`, `entity_dynamic_states`, an annotation table such as `bboxes`, or a statistics table. Every table of a dataset is canonical but the per-model embedding tables (`embeddings_<space_id>`).
- A **record** is the logical unit of a dataset (`Record`, table `records`): one image (COCO), one robot episode (LeRobot v3), one driving log or scene (123D), or one multimodal item (Pixano JSONL).
- A **record component** is a row attached to a record by `record_id` (`RecordComponent`): a view, entity, dynamic state, annotation, time-series chunk, embedding, or statistic.
- A **view** is a visual, textual, document, or 3D sensor observation belonging to a record (`View`): `Image`, `CalibratedImage`, `SequenceFrame`, `Video`, `PointCloud`, `CalibratedPointCloud`, `PointCloudFrame`, `Text`, or `PDF`. Multiple logical views of the same family (such as six cameras) share one physical table and are separated by `logical_name`.
- A **value image** is an `Image`, a `CalibratedImage` or a `SequenceFrame` whose pixels are numbers to read, not colors to show, one number per pixel: a `.npy` array, or a PNG or a TIFF of one channel whose numbers are whole numbers of more than 8 bits or floating-point numbers. A gray PNG or TIFF of 8 bits is one too in a view that declares that type (`DATA-62`). A depth, a temperature or a scanner's intensity makes one. Any other image is an **ordinary image**, and one logical view can hold both.
- The **pixel values** of a logical view (`pixel_values`, `PixelValueSpec`) are what the view declares of the numbers of its value images, so that they are known before any of these images is opened (`DATA-62`): their type, what they measure, their conversion into a unit, which of them are valid, and the range to show them on.
- A pixel of a value image **holds no value** when it is NaN, when its number is one of the invalid values that its view declares, or when its number is outside the valid range that its view declares. The number of any other pixel is a **valid value**.
- The **range** of a value image is a minimum and a maximum, two finite numbers, the minimum below the maximum: the values between the two are told apart, and a value outside them reads as the nearer one. Its **effective range** is the one on which a person or a model reads it (`DATA-63`).
- An **entity** is a real-world object or agent tracked across views and frames of a record (`Entity`, table `entities`), optionally with time-varying attributes in `EntityDynamicState` (`entity_dynamic_states`).
- An **entity annotation** is a label or geometry attached to an entity (`EntityAnnotation`: `BBox`, `BBox3D`, `CompressedRLE`, `KeyPoints`, `KeyPoints3D`, `MultiPath`, `Classification`, `Relation`, `TextSpan`, `Tracklet`, and in target `Event`). An **entity group annotation** attaches to zero or more entities (`EntityGroupAnnotation`: `Message`).
- A **sensor calibration** is the static intrinsic projection model and `float64` SE(3) mounting transform of a sensor in a record (`sensor_calibrations`, target).
- A **map element** is a vector HD map primitive (lane, crosswalk, intersection, road edge, etc.) stored once per map in Well-Known Binary (`map_elements`, target) and referenced by records via `map_id`.
- A **provenance run** is one automated execution (job, model, checkpoint, parameters, actor) recorded once (`provenance_runs`, target) and referenced by `run_id` from the rows it wrote.
- An **embedding space** is one model and checkpoint's vector table (`embeddings_<space_id>`) with its dimension, distance metric, and vector index.
- A **computed statistic** is a derived numeric column per record (`record_statistics`) or per entity (`entity_statistics`), recomputable from the dataset and excluded from exports.
- **Normalization stats** are dataset-wide per-channel summary tensors (`mean`, `std`, `min`, `max`, quantiles, counts — such as LeRobot v3 `meta/stats.json`) carried in the Snapshot Manifest for training loaders.
- A **storage root** is a named, explicitly configured POSIX or S3-compatible root (`StorageRoot`) with its URI, credentials reference, and read-only flag.
- The **catalogue** is the part of the production database that says which datasets exist, what each one is and which of its snapshots is current (`DATA-32`).
- An **incarnation** of a dataset is the dataset between its creation and its replacement or deletion, as [`episode-ingest.md`](./episode-ingest.md#purpose-and-concepts) defines it. A dataset that an `overwrite` import replaces keeps its ID and starts a new incarnation, which its creation date tells apart (`DATA-67`).
- A **snapshot** is an immutable point-in-time coordinate across all tables of a dataset: a map of `table_name -> (lance_version, lance_tag)` plus its complete metadata.
- A **snapshot manifest** is an immutable, self-describing JSON file written beside the Lance tables of a snapshot so training loaders can read it without the production database and the catalogue can be rebuilt from storage.
- A **commit marker** is an empty object written beside a snapshot manifest once its snapshot is committed. It tells a program that reads the storage alone that the manifest is a snapshot (`DATA-68`).
- A **write lease** is a time-bounded exclusive right to commit mutations to one dataset, issued by the control plane, in the production database, with a strictly monotonic **fencing token**.
- A **spec version** (`spec_version`) is the integer version of a dataset's on-disk layout (currently `4`).

## Rules

### Core data model, canonical tables and pure schemas

**DATA-1.** Every persisted dataset table schema MUST inherit from `lancedb.pydantic.LanceModel`. The primary table MUST be named `records` with a `Record` subclass, and every auxiliary table MUST use a `RecordComponent` subclass (`record_id` referencing `records.id`).

_Why:_ one base hierarchy gives every dataset a predictable primary key, foreign-key root, and LanceDB Arrow conversion.

**DATA-2.** Every dataset table — except multi-model record embedding tables — MUST use the canonical physical table name of its schema family (`src/pixano/schemas/table_names.py`). Multiple logical views of the same view family MUST share that single physical table and distinguish their rows by `View.logical_name`.

_Why:_ canonical table names let the API, worker, query engine, and exporters address data without ad-hoc table discovery, and sharing one table across cameras prevents table explosion on multi-sensor robots and vehicles.

**DATA-3.** Multi-table inserts and upserts MUST write parent tables before child tables in foreign-key dependency order: `records` -> `views` -> `timeseries` -> `entities` -> `entity_dynamic_states` -> `annotations` -> `embeddings` (and in target, shared context tables `map_elements`, `sensor_calibrations`, `provenance_runs` before the rows that reference them).

_Why:_ writing parents before children keeps foreign-key checks valid during streaming flushes and prevents dangling child references.

**DATA-4 (target).** Every canonical schema in `CANONICAL_SCHEMA_MAP` MUST map to a distinct, non-colliding canonical table family — including `KeyPoints3D` (`keypoints3d`), `CalibratedPointCloud`, and `PointCloudFrame`.

_Why:_ a schema that cannot resolve a table name cannot be persisted, and collapsing distinct subclasses onto one table forbids mixing them in the same dataset.

_Today:_ `KeyPoints3D` is missing from `_CANONICAL_RESOURCE_FAMILIES`, so `canonical_table_name_for_schema(KeyPoints3D)` raises `ValueError`; `CalibratedPointCloud` and `PointCloudFrame` both resolve to `point_clouds` via MRO lookup, which `DatasetInfo._validate_tables` rejects when mixed (`src/pixano/schemas/table_names.py`, `src/pixano/datasets/dataset_info.py`).

**DATA-5 (target).** Shared dataset-level context that repeats across many frames, logs, or rows MUST live in dedicated canonical tables rather than being duplicated on every row: `sensor_calibrations` (static per-sensor calibration), `map_elements` (shared HD vector maps), and `provenance_runs` (automated run metadata).

_Why:_ repeating static calibration on every camera frame, repeating 500 MB city HD maps across 1,000 driving logs, or repeating 500-byte provenance JSON on 10 million annotations causes gigabytes to terabytes of avoidable storage bloat.

_Today:_ none of these three tables exist. Calibration is repeated per frame row (`src/pixano/datasets/builders/folders/builder_3d.py`), run provenance JSON is duplicated on every annotation row in `source_metadata` (`packages/pixano-worker/src/pixano_worker/writer.py`), and datasets have no HD map table.

**DATA-6 (target).** `pixano.schemas` MUST hold data schemas, canonical table mappings, and pure structural validators only — Pydantic models, Lance models, and PyArrow types — with zero runtime I/O, zero media/mask codecs, and zero imports of `PIL`, `numpy`, `cv2`, `pycocotools`, `shortuuid`, `urllib`, `pixano.features`, or `pixano.datasets` ([ARCH-48](./overview.md#repository-packages-and-frontend)). Media I/O, thumbnailing, mask/RLE codecs, and 2D/3D geometry projections MUST live in one-way packages (`pixano.media`, `pixano.geometry`) that depend on `pixano.schemas`, and `pixano.features` MUST be deprecated and removed.

_Why:_ every component, worker, and training loader imports `pixano.schemas`, including headless environments without imaging libraries; circular imports between `schemas`, `features`, and `datasets` break package boundaries.

_Today:_ importing `pixano.schemas` eagerly imports `numpy`, `PIL`, `shortuuid`, and `pixano.features.utils`; runtime methods import `cv2`, `pycocotools`, `urllib.request.urlopen`, `lancedb.embeddings.registry`, and circularly `pixano.datasets.io.media.probe_video` (`src/pixano/schemas/views/`, `src/pixano/schemas/annotations/`, `src/pixano/schemas/embeddings/embedding.py`, `tests/test_import_boundaries.py`). `src/pixano/features/__init__.py` carries a stale compatibility re-export shim for `pixano.schemas`.

**DATA-54 (target).** Every dataset MUST hold, each declared in its slot of `info.json` (and of the Snapshot Manifest in target) and empty when nothing fills it, the canonical Lance table of every annotation family — today `bboxes`, `bbox3ds`, `masks`, `keypoints`, `classifications`, `relations`, `tracklets`, `messages`, `multi_paths` and `text_spans` — and `entities`, `entity_dynamic_states`, `record_statistics` and `entity_statistics` (`DATA-2`). A slot the dataset gives no schema of its own MUST take its family's base schema. A family added later (`keypoints3d` once `DATA-4` lands, `events` once `DATA-20` lands) joins the list when it lands; the view tables and `timeseries`, whose schema comes from the source, the tables of the embedding spaces, one per model and whose width comes from the model (`DATA-43`), and `pdfs` are not in it. An import MUST create them all with the dataset, through `Dataset.create`, whatever its schema declares (the import and export spec, IO-106, target). At its startup, `pixano-api` MUST create in every dataset of its library the tables of this list that the dataset lacks, as an explicit write under the dataset's write lock, or its write lease once [ARCH-14](./overview.md#data-plane) lands, never as a side effect of opening, listing or reading the dataset ([ARCH-15](./overview.md#data-plane), `DATA-42`), and MUST skip a dataset it may not write: one on a read-only storage root (`DATA-30`), or one behind the current `spec_version` (`DATA-52`). It MUST also create the library's `statistic_definitions` Lance table when it is missing ([JOB-131](./jobs.md#the-statistics-kind)). A job MUST NOT create one of these tables in a dataset that exists ([JOB-162](./jobs.md#writing-into-a-dataset), target), and a request MUST NOT create one ([API-21](./rest-api.md#resources)).

_Why:_ Pixano knows every table it can hold, so creating them once, empty, makes every dataset ready for a person's annotation and for every job, without a job or a request changing a dataset's tables. Measured on a local SSD with a warm cache: an empty Lance table costs about 1.1 ms to create and 8 KiB on disk; the first startup pass about 15 ms per dataset (1.45 s for 100 datasets), or about 130 ms with the scalar indexes of `DATA-46`, and a later pass under 1 ms per dataset; each empty table adds about 15 ms to an import's finalize, and about 0.4 ms to a request that reads every table.

_Today:_ `Dataset.create` creates an empty Lance table for each slot and view its `DatasetInfo` declares (`src/pixano/datasets/dataset.py`), and an import declares only the slots its schema resolves to (IO-8): those of `schema_manifest`, of the `schema` shorthand over the workspace preset, of the preset alone, or of the format's defaults (`resolve_dataset_info`, `src/pixano/datasets/io/spec.py`). No preset or format default declares `bbox3ds`, `relations` or `multi_paths`, an import spec declares no statistics table (IO-10), and an `add` import creates no table. A request on an annotation or entity resource whose Lance table is missing creates it, empty, with its base schema (`BaseService.resolve_table`, `src/pixano/api/service.py`; [API-21](./rest-api.md#resources)). The segmentation and tracking jobs create the `masks`, `bboxes` and `tracklets` tables they write into, when the dataset lacks them (`JobWriter.ensure_table`, then `Dataset.ensure_annotation_table`), and the statistics job creates the statistics table of each level it computes, `record_statistics` or `entity_statistics`, when the dataset lacks it (`JobWriter.ensure_statistics`, then `Dataset.ensure_statistic_columns`). `pixano-api`'s startup (`create_app`, `src/pixano/api/main.py`) creates no Lance table, and the library's `statistic_definitions` is created by the first statistic a person composes (`StatisticRegistry.add`, `src/pixano/statistics/registry.py`; [API-65](./rest-api.md#the-statistics)).

### Schemas, types, timestamps and serialization

**DATA-7.** Custom dataset schemas MUST subclass a canonical Pixano base class in `CANONICAL_SCHEMA_MAP`. A serialized schema diff MUST name its canonical `base` and declare a subclass `name` whenever custom `fields` are present; nameless payloads with custom fields MUST be rejected rather than silently dropped.

_Why:_ datasets extend records, entities, and annotations with domain attributes; failing loud on malformed schema manifests prevents silent data loss when opening a dataset.

**DATA-8 (target).** Every schema validator MUST reject structurally invalid geometries cleanly — including invalid `CompressedRLE.size` or non-empty `counts` on zero-sized masks — while permitting signed metric 3D coordinates (negative `x`, `y`, `z`) on 3D schemas (`KeyPoints3D`, `BBox3D`).

_Why:_ metric LiDAR and robot coordinate frames are centered at the ego or base frame, so half of valid 3D points have negative coordinates; silent validator bugs corrupt datasets at ingest.

_Today:_ `CompressedRLE._validate_fields` chains its invalid-size checks with `and` instead of `or`, letting invalid sizes pass (`src/pixano/schemas/annotations/compressed_rle.py`); `KeyPoints3D._validate_fields` forbids negative coordinates (`src/pixano/schemas/annotations/keypoints.py`); and `BBox3D.get_3dbbox_corners` ignores `format="xyzxyz"` (`src/pixano/schemas/annotations/bbox.py`).

**DATA-9 (target).** Schema serialization in Snapshot Manifests MUST store the canonical Arrow schema alongside Pixano semantic metadata so exact numeric bit widths (`int32`, `int64`, `float32`, `float64`), nullability (`Optional`), `Literal` constraints, `tuple`/`struct` types, `default_factory` defaults, and Arrow extension types (`lance.blob.v2`) round-trip without loss.

_Why:_ long-lived physical AI datasets depend on exact precision and Arrow extension metadata; losing types on reload breaks schema evolution and direct Arrow/Lance readers.

_Today:_ `src/pixano/datasets/dataset_schema.py` writes a Python-type diff dict into `info.json` (`_MANIFEST_TYPES`) that rejects `Optional`/`Union`/`dict`/`Enum`, fails to round-trip `default_factory` or static `datetime` defaults, erases `Literal` to `str` and `tuple` to `list`, and collapses scalar bit widths.

**DATA-10 (target).** Every audit and lifecycle timestamp (`created_at`, `updated_at`, `reviewed_at`, manifest timestamps) MUST be stored in UTC (`timestamp[us, tz=UTC]` in Arrow, RFC 3339 `Z` in JSON). Naive local timestamps MUST NOT be written.

_Why:_ multi-region clusters, distributed workers, and laptop-to-cloud workflows produce out-of-order and ambiguous timelines when processes stamp naive local wall-clock times.

_Today:_ `Record.created_at` and `Record.updated_at` default to naive local `datetime.now`, and `Dataset` write helpers stamp naive `datetime.now()`, while `DatasetInfo.creation_date` writes UTC ISO-8601 (`src/pixano/schemas/records.py`, `src/pixano/datasets/dataset.py`, `src/pixano/datasets/dataset_info.py`).

**DATA-11 (target).** Every sensor, frame, video window, sweep, trajectory, and event timestamp MUST be stored as signed 64-bit integer nanoseconds (`int64`, named `timestamp_ns`, with optional `end_timestamp_ns` for intervals and LiDAR sweeps) accompanied by an explicit `clock_domain` (`utc_epoch`, `monotonic`, or `episode_relative`).

_Why:_ `int64` nanoseconds are an exact, lossless superset of 123D's `timestamp_us` (microseconds) and LeRobot v3's episode timestamps, avoiding float64 sub-microsecond rounding errors on Unix epoch timestamps and enabling hardware-accurate cross-sensor alignment.

_Today:_ `SequenceFrame`, `PointCloudFrame`, `Video`, `Tracklet`, and `TimeSeries` store timestamps as `float` seconds without a clock domain (`src/pixano/schemas/views/`, `src/pixano/schemas/annotations/tracklet.py`, `src/pixano/schemas/timeseries.py`).

**DATA-12 (target).** Variable-length binary and text columns that can exceed 2 GiB across a table or Arrow batch (`View.preview`, `CompressedRLE.counts`, `Text.content`, `Message.content`, `map_elements.geometry_wkb`) MUST use 64-bit Arrow types (`large_binary`, `large_utf8`).

_Why:_ 32-bit Arrow `binary` and `string` arrays overflow at 2 GiB per array chunk, crashing reads and compactions at million-row scale.

_Today:_ `Dataset._override_blob_columns_schema` upgrades only `raw_bytes` and `blob` to `pa.large_binary()`; `View.preview`, `CompressedRLE.counts`, `Text.content`, and `Message.content` remain 32-bit `pa.binary()` or `pa.string()` (`src/pixano/datasets/dataset.py`).

**DATA-13 (target).** Optional scalar fields, absent foreign keys, unset model scores, and unknown bounds MUST be represented as native Arrow `null` values rather than magic sentinels (`""`, `-1`, `-1.0`, or `.none()` placeholder rows). In particular, a `Video` window's end (`to_timestamp_ns`) MUST store the real end timestamp whenever the duration is known — using `null` only when an external URI's duration is unprobed, and never `-1`.

_Why:_ sentinel values distort numeric aggregations and histograms (such as `confidence = -1.0`), break window arithmetic (`to_timestamp - from_timestamp`), bloat SQL filters, and force every reader, importer, and training loader to remember custom sentinel conventions.

_Today:_ schemas encode absent or open-ended values as `""`, `-1`, and `-1.0` (`src/pixano/schemas/annotations/bbox.py`, `src/pixano/schemas/annotations/per_frame_annotation.py`, `src/pixano/schemas/annotations/tracklet.py`, `src/pixano/schemas/timeseries.py`), and several annotation classes expose `.none()` placeholder factories. A `Video` window's end already follows the rule, in float seconds (`to_timestamp`, `DATA-11`) (`src/pixano/schemas/views/video.py`).

### Annotations, provenance and review

**DATA-14.** Model-generated entity annotations MUST set `source_type = "model"` and carry `review_status` in `{"pending", "accepted", ""}` (`ReviewStatus`). Rejecting a pending proposal MUST delete the row. Model rows stored with empty `review_status` MUST be treated as pending (`NOT_REVIEWED_STATUSES = ("pending", "")`), and human edits to a model annotation MUST preserve its `MODEL_SCORE_FIELDS` aligned by `MODEL_SCORE_ALIGNMENT` (`src/pixano/schemas/annotations/entity_annotation.py`, `src/pixano/schemas/annotations/review.py`).

_Why:_ separating unreviewed proposals from accepted labels prevents unverified model outputs from leaking into training exports while preserving model confidence for active learning and error analysis.

**DATA-15 (target).** Every annotation and entity row a `pixano-worker` job writes MUST take a deterministic identifier derived from the job and its work — a digest of the job and the key (for tracking's boxes and tracklets, with the Lance table's slot added to the key), then the row's rank — and the write MUST add only the rows whose identifier their Lance table does not hold yet, never updating or deleting a row ([JOB-83](./jobs.md#writing-into-a-dataset), [JOB-84](./jobs.md#writing-into-a-dataset)). A replayed chunk, or a job run again through `POST /jobs/{id}/retry`, therefore writes the same identifiers and adds nothing twice, and entities are written before the rows that name them (`DATA-3`), under the same rule. A later job adds its rows beside those already there, and a job of the same kind, model, parameters and prompt as an earlier one does not run again on a key that job processed ([JOB-161](./jobs.md#writing-into-a-dataset)). Embedding and statistics rows are derived data, outside this rule: they keep the identifiers of [JOB-103](./jobs.md#the-embeddings-kind) and [JOB-136](./jobs.md#the-statistics-kind).

_Why:_ at-least-once job execution requires idempotent writes so retries and partial failures converge to one clean state; a write that only adds never writes over a row a person reviewed between two attempts, and keeps the outputs of several runs and models side by side, so that choosing, merging and deleting among them stays a person's review or a process other than a job ([JOB-84](./jobs.md#writing-into-a-dataset)).

_Today:_ the worker derives a row's identifier from the kind, the model and the key, then the rank, never from the job (`derive_prefix`, `JobWriter.replace`, `packages/pixano-worker/src/pixano_worker/writer.py`), and upserts by identifier (`merge_insert("id").when_matched_update_all().when_not_matched_insert_all()`, `Dataset.update_data`). A rerun of the same kind and model on a key therefore writes over the earlier run's rows that no person reviewed, skipping the ranks a person accepted or whose entity a person's work names, and deletes the stale rows the earlier run left beyond what it writes; when its rows carry their entities, it first deletes every unreviewed model row, whatever its kind or model, that names an entity it rewrites or sweeps. `JobWriter.drop_pending`, run by detection's and segmentation's `prepare` when `replace_previous` is set, deletes the kind's pending rows whatever their model.

**DATA-16 (target).** Run-level provenance for automated writes (job ID, kind, model, checkpoint, parameters, actor, timestamp) MUST be recorded once per run in `provenance_runs` and referenced by a compact `run_id` foreign key on annotations and entities, rather than duplicating a JSON string on every row ([ARCH-18](./overview.md#data-plane)).

_Why:_ repeating ~500 bytes of JSON per annotation adds ~5 GB per 10 million rows and turns "query or delete everything from run X" into an unindexed JSON scan.

_Today:_ `JobWriter.provenance()` copies the full JSON string into `source_metadata` on every annotation row, and `Entity` carries no provenance fields (`packages/pixano-worker/src/pixano_worker/writer.py`, `src/pixano/schemas/entities/entity.py`).

**DATA-55.** Removed on 2026-12-07 ([#878](https://github.com/pixano/pixano/pull/878)).

**DATA-17 (target).** Entities and annotations MUST carry UTC audit attribution (`created_at`, `updated_at`, `created_by`, and for reviewable annotations `reviewed_by` and `reviewed_at`), and `EntityAnnotation` MUST enforce consistency between `source_type` and `review_status` inside the schema validator ([ARCH-18](./overview.md#data-plane)).

_Why:_ safety-critical robotics and autonomous driving audits require tracing every accepted label back to who produced or approved it and when, regardless of whether the write came from the API, a worker, or the SDK.

_Today:_ only `Record` has `created_at` and `updated_at`; entities, views, and annotations have no timestamps or actor/reviewer fields, and `source_type` vs `review_status` validation lives only in `src/pixano/api/review.py`.

**DATA-18 (target).** `BBox3D` MUST store 3D geometry in `float64` SE(3) (center `(x, y, z)`, extents `(length, width, height)`, orientation), optional 3D linear velocity `(vx, vy, vz)`, `timestamp_ns`, and explicit `frame_id` (`ego`, `world`, or sensor frame).

_Why:_ `float32` loses ~0.5 m of precision at UTM/global map coordinates and degrades rotation orthogonality, and 123D (`BoxDetectionsSE3`) requires 3D velocities and timestamps for tracking and motion forecasting.

_Today:_ `BBox3D` stores `coords: Vector(6)` and `rotation: Vector(9)` in `float32`, carries no velocity, `frame_id`, or `timestamp_ns`, and `get_3dbbox_corners()` ignores `format="xyzxyz"` (`src/pixano/schemas/annotations/bbox.py`).

**DATA-19.** Binary relations between annotations MUST be stored in the canonical `relations` table using `Relation` (`predicate`, `subject_id`, `object_id`) (`src/pixano/schemas/annotations/relation.py`, `src/pixano/schemas/table_names.py`).

_Why:_ relations are an existing canonical annotation family with a dedicated table and REST resource.

**DATA-20 (target).** `Relation` MUST carry explicit endpoint kinds (`subject_kind`, `object_kind`), optional temporal span (`start_timestamp_ns`, `end_timestamp_ns`), and optional `confidence`. Pixano MUST provide a first-class `Event` annotation schema (`events` table) representing multi-participant temporal intervals `[start_timestamp_ns, end_timestamp_ns]` and hierarchical sub-events (`parent_event_id`) across robotics episodes and driving logs.

_Why:_ endpoint kinds remove ambiguity between annotation, entity, and tracklet IDs; temporal spans and multi-participant events are essential for segmenting robot skills, contact phases, failures, and driving interventions (`PIX-66`).

_Today:_ `Relation` has no endpoint-kind fields, temporal span, or confidence (`src/pixano/schemas/annotations/relation.py`), and no `Event` schema or `events` table exists.

### Physical AI multimodal data, calibration, maps and media

**DATA-21.** Every `View` row MUST hold either an external reference (`uri`) or embedded bytes (`raw_bytes`), never both non-empty at once (`View._check_uri_or_raw_bytes`, `src/pixano/schemas/views/view.py`). Media payloads MUST live directly on the view tables — Pixano MUST NOT introduce a separate media-blob indirection table.

_Why:_ mutually exclusive `uri` and `raw_bytes` prevent split sources of truth on one view, and storing blobs directly on `videos`, `images`, and `point_clouds` avoids an extra join on every media read.

**DATA-22 (target).** Media stored inside a dataset in `View.raw_bytes` MUST use Lance Format v2.2 Blob v2 encoding (`lance.blob.v2`) — whose internal inline, packed, and dedicated `.blob` files are managed inside the Lance table itself — with lazy byte-range reads (`take_blobs` / `fetch_blob_ranges`), so metadata scans and table compactions never rewrite media payloads ([ARCH-12](./overview.md#data-plane)). A dataset MAY refer to external media via `View.uri`, which MUST be an immutable `https://` or `s3://` URI — never a local or POSIX filesystem path, never a `StorageRoot`-relative path, and never a path translated through `PIXANO_MEDIA_ROOT` or `PIXANO_INFERENCE_MEDIA_ROOT`.

_Why:_ inline `large_binary` forces compaction to copy gigabytes of untouched media, and path translation breaks whenever API, worker, and inference run on different hosts.

_Today:_ `raw_bytes` is stored as plain inline `pa.large_binary()` (`src/pixano/datasets/dataset.py`); compaction rewrites embedded media; and the worker translates local media paths between `PIXANO_MEDIA_ROOT` and `PIXANO_INFERENCE_MEDIA_ROOT` (`packages/pixano-worker/src/pixano_worker/config.py`, `docs/specs/backend-processing.md` §13).

**DATA-23 (target).** Video streams MUST be stored directly in the `videos` table — either as compressed video bytes in `Video.raw_bytes` (Lance Blob v2, stream-copied per episode clip without re-encoding in `embed` mode) or as immutable shard URIs in `Video.uri` addressed by `[from_timestamp_ns, to_timestamp_ns)` windows (with the real end timestamp when known, or `null` if unknown on an unprobed URI, never `-1`, per `DATA-13`) — carrying `codec` metadata ([ARCH-12](./overview.md#data-plane), [ARCH-16](./overview.md#data-plane)). Random frame access and HTTP `206 Partial Content` playback MUST read byte ranges directly from `videos`, leveraging random-access-optimized MP4 layout (`faststart` `moov` atom at file start + short GOP, as LeRobot v3 produces natively with GOP=2). Videos MUST NOT be exploded into per-frame JPEG rows in `sequence_frames`; `sequence_frames` MUST be reserved for datasets whose source media genuinely consists of discrete per-frame image files.

_Why:_ exploding 10,000 30-second 30 fps videos into `SequenceFrame` JPEGs inflates storage by ~20–100x and creates 9 million rows; storing random-access MP4s directly in `videos` with Lance Blob v2 preserves compact storage and fast frame seeking for both browsing and training.

_Today:_ media-only folders, GUI `unlabeled_videos`, and `LeRobotImporter` default to `frames="extract"`, decoding every frame into JPEG rows in `sequence_frames` (`src/pixano/datasets/io/formats/lerobot/importer.py`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`, `src/pixano/api/routers/data_io.py`); in opt-in `frames="reference"` + `embed` mode, `LeRobotImporter` duplicates the entire multi-episode MP4 shard into every episode row; no `/videos` HTTP Range route exists (`src/pixano/api/routers/views.py`); and tracking jobs hard-require `sequence_frames` (`packages/pixano-worker/src/pixano_worker/kinds/tracking.py`).

**DATA-24 (target).** Every visual view (`Image`, `Video`, `SequenceFrame`, `PointCloud`) MUST carry an explorer-ready preview thumbnail (up to 256 px WebP/JPEG poster frame at `from_timestamp` for videos, BEV image for point clouds) in `View.preview` so that listing records or rendering explorer grids never reads `View.raw_bytes` ([ARCH-12](./overview.md#data-plane), [ARCH-19](./overview.md#media-cache-and-the-way-to-the-inference)).

_Why:_ decoding full high-resolution images or multi-megabyte videos just to paint a 20-card explorer grid saturates storage bandwidth and API CPU.

_Today:_ `Image` and `SequenceFrame` stamp 64×64 PNGs on the row-flush path only (skipped on Arrow flushes), `Video` has no poster extraction (`src/pixano/datasets/io/engine.py`), and explorer thumbnail requests (`?size=256`) bypass `View.preview` and decode full `raw_bytes` on every uncached request (`src/pixano/api/routers/views.py`, `src/pixano/api/routers/records.py`).

**DATA-59 (target).** A value image MUST be stored as the file its source gave, and MUST NOT be converted to 8 bits. The `format` of a `.npy` MUST be `NPY`. When an import reads it, its `height` MUST be the number of rows of its array, and its `width` the number of columns. When the import leaves it unread at a remote URI ([IO-146](./import-export.md#media-embed-or-uri), target), its size MUST be the one that its source gives, else unknown (`DATA-13`).

_Why:_ the values are the data. A conversion keeps 256 levels of them, chosen before anybody looks at the image, and neither a person nor a model can find the rest again.

_Today:_ a PNG or a TIFF is stored as its file, whatever its depth. So is a `.npy`, with the `format` `NPY`, when the import need not read its size ([IO-141](./import-export.md#media-embed-or-uri), target, says when). An unknown size is stored as 0 × 0. `Image.from_uri`, `Image.from_bytes` and `Image.open` read every image with Pillow, which opens no `.npy` (`src/pixano/schemas/views/image.py`).

**DATA-60 (target).** The **automatic range** of a value image MUST go from the 1st to the 99th percentile of its valid, finite values, each taken by the nearest rank, so that it is one of these values. When the two are equal, it MUST go from the smallest of these values to the largest. An image whose valid, finite values all equal `v` MUST have the range `v` to `v + 1`, computed exactly for whole numbers (`DATA-66`), or to the next 64-bit floating-point number above `v` where adding 1 gives `v` again. Where that number is not finite, the range MUST go from the next 64-bit floating-point number below `v` to `v`. An image with none MUST have the range 0 to 1. The automatic range of an image MUST be computed the same way wherever it is used: in the interface, for a preview and for a model.

_Why:_ the interface, a thumbnail and a model then take the same range for the same image. The cut leaves out 1 % of the values at each end, so that a few extreme pixels do not take the colors of all the others: with 0.3 % of the pixels at 900 and the others around 40, with a standard deviation of 10, the middle half of the pixels shares 5 of the 256 grays over the whole extent, and 73 over this range. The cut is no help against the codes that a sensor writes for a bad measure, which can fill far more than 1 % of an image: with 5 % of the pixels at 0 and 5 % at 65535, it would give 0 to 65535. The view declares these codes (`DATA-62`), and they are left out. An empty or a constant image is common, such as a frame taken before the sensor starts, and still needs a range to be shown on. A range is two finite numbers, and the largest finite 64-bit floating-point number has none above it.

_Today:_ nothing computes one.

**DATA-61 (target).** Every small picture that Pixano makes of a value image MUST be painted in gray on the default display range that its view declares, else on its automatic range (`DATA-63`): the minimum and a pixel that holds no value black, the maximum white. That holds for its preview (DATA-24), for a thumbnail made for a request or for the plan of an import, and for its place in the mosaic of its dataset.

_Why:_ the range that a person chose stays in their browser ([UI-98](./legacy-app.md#workspace-value-images), target), and these pictures are the same for everybody. They are there to recognize the image, not to read its values.

_Today:_ they are made with no range. Pillow refuses the stored preview of an unsigned 16-bit image whose longer side reaches 256 pixels, and of every floating-point image, and the import does not say so (`_generate_preview`, `src/pixano/schemas/views/image.py`; `_stamp_image_previews`, `src/pixano/datasets/io/engine.py`). A thumbnail of a given size, where Pillow makes it, is turned into 8 bits (`_resize_from_blob`, `src/pixano/api/routers/views.py`): a 16-bit image comes out almost all white, and values between 0 and 1 all black. A `.npy` gets none.

**DATA-62 (target).** A logical view of images or frames MAY declare its pixel values, once for the whole view, with the fields below and no other. They MUST be kept with the view in the dataset's description, as `views.<name>.pixel_values` in `info.json` and in the Snapshot Manifest (`DATA-36`), and not on a class, on a Lance table or on a row. They say what the numbers of the files are, and MUST NOT change these numbers. The import that makes the dataset gives them ([IO-144](./import-export.md#the-import-spec), target). Afterwards, a route, a command, a job or an import that adds to the dataset ([IO-126](./import-export.md#add-and-replace), target) MUST NOT give pixel values to a view that declares none, nor change those that a view declares. They come with layout version 5 (`DATA-51`): every dataset that a release of that version makes MUST be at version 5, whether its views declare pixel values or not, and one whose views declare none MUST work on automatic ranges (`DATA-63`). A dataset of an older version is imported again (`DATA-65`).

| Field | What it says | What it holds |
| --- | --- | --- |
| `modality` | What the numbers measure, such as `depth`, `thermal` or `intensity`. Pixano shows it and gives it to the models, and decides nothing from it. | A word. Required. |
| `dtype` | The type of the numbers in the files. | numpy's name of an integer or a floating-point type of 8 to 64 bits, such as `uint16` or `float32`, whatever the order of its bytes. Required. |
| `unit` | The unit of the converted values, such as `m` or `°C`. | A text. None by default. |
| `scale`, `offset` | The conversion: the converted value is `number × scale + offset`. | Two finite numbers, `scale` not 0. 1 and 0 by default. |
| `valid_range` | The smallest and the largest valid numbers, both included. | Two finite numbers, the first below the second. None by default. |
| `invalid_values` | The numbers that stand for a missing or a bad measure. | Finite numbers that the type can hold, compared as numbers of that type. Empty by default. |
| `default_display_range` | The range to read the view on when nobody chose one. | A range. None by default. |

`valid_range`, `invalid_values` and `default_display_range` are numbers as the files hold them, before the conversion, and keep their exact value wherever they go (`DATA-66`). In a view with a `scale` of 0.001 and the unit `m`, the number 1500 reads as 1.5 m.

_Why:_ one image does not tell what its view holds. A 16-bit depth camera can store 0 to 65535, measure from 200 to 10000 mm, and see only 1000 to 1200 in its first frame: on that range, a later frame at 4000 to 5000 is all white. The declaration belongs to the view, because the views of one family share one Lance table (`DATA-2`) and must share its class: beside an RGB view of the class `Image`, a dataset refuses a view of a class `ValueImage(Image)` (`DatasetInfo._validate_tables`, `src/pixano/datasets/dataset_info.py`). Whoever imports a dataset knows what its files hold, and declares it then. Changed afterwards, the pixel values would no longer match the small pictures painted with them (`DATA-61`), the embeddings computed with them, nor the annotations of the jobs that read them ([JOB-190](./jobs.md#the-job-kind-contract), target). A dataset whose pixel values are missing or wrong is imported again.

_Today:_ a view is a name and a class (`DatasetInfo.views`). Pixano reads past any other key of a view in `info.json`, and loses it when it writes the whole file again, as it does to keep a bookmark or after an `add` import (`DatasetInfo.from_json`, `DatasetInfo.to_json`). A release older than `DATA-65` will do the same to the pixel values of a dataset that it opens, and keep its version 5.

**DATA-63 (target).** The **effective range** of a value image MUST be the first of these three that exists: the range chosen for its view, by a person or for a job; the `default_display_range` that its view declares; an automatic range (`DATA-60`). A file of another type than the declared one (`DATA-64`) MUST take only the last. This order MUST hold wherever a value image is read: in the interface ([UI-97](./legacy-app.md#workspace-value-images), target), for a small picture (`DATA-61`), where nobody chooses, and by a model ([INF-37](./inference.md#value-images), [JOB-190](./jobs.md#the-job-kind-contract), targets).

_Why:_ a range chosen on purpose knows more than a default, and a default that comes from the sensor knows more than a guess from the pixels of one image.

_Today:_ a view has no range of its own. The interface starts a 16-bit image on 0 to 65535, and a model is given none.

**DATA-64 (target).** Whoever opens a value image MUST decode it by the type and the size that its file gives, whatever the dataset says of them, and MUST NOT apply the pixel values of its view to a file of another type than the declared one. When the type is not the declared one, or the size not the one that the dataset records, if it records one (0 × 0 is none), an import that reads the file MUST refuse it ([IO-145](./import-export.md#media-embed-or-uri), target), and the interface MUST show it and say so ([UI-108](./legacy-app.md#workspace-value-images), target). [INF-41](./inference.md#value-images) and [JOB-191](./jobs.md#media) (targets) say what a model server and a job do of it.

_Why:_ the ranges, the invalid values and the conversion are written for one type. A depth in meters, read as one in millimeters, would be wrong by a thousand and look right. A box is placed by the size of its image. An image left at a remote URI is not read at import ([IO-146](./import-export.md#media-embed-or-uri), target), so the difference may show only when somebody opens it.

_Today:_ a view declares no type (`DATA-62`), and neither an import nor the interface compares the size of a file with the one that the dataset records.

**DATA-66 (target).** The numbers of the pixel values of a view (`DATA-62`) and of a range (`DATA-63`) MUST keep their exact value wherever Pixano stores, sends or computes them: in `info.json` and in the Snapshot Manifest, in the routes, in the calls to a model server and in its answers, in the parameters and in the provenance of a job, and in the browser. A whole number MUST stay a whole number. In JSON, a whole number above 9007199254740991 (2⁵³ − 1), or below −9007199254740991, MUST be written as a string of its decimal digits, and every other number as a JSON number. A reader MUST read such a string as the whole number that it writes, never as a 64-bit floating-point number.

_Why:_ a view can hold whole numbers of 64 bits (`DATA-62`), and a 64-bit floating-point number, which a browser makes of every number of JSON, holds a whole number exactly only up to 2⁵³. Beyond it, two numbers can become one: in a `uint64` view, the invalid value 18446744073709551615 and the valid value 18446744073709551614 both read as 18446744073709551616, and so can the two ends of a range. The numbers of most views stay far below 2⁵³, and stay plain numbers.

_Today:_ no view declares pixel values, and no range is stored or sent (`DATA-62`, `DATA-63`). The legacy app reads every answer of the routes with `response.json()`, which keeps no whole number above 2⁵³ exact (`ui/apps/pixano/src/lib/api/apiClient.ts`).

**DATA-25 (target).** Sensor calibration MUST be stored once per `(record_id, sensor_id)` in `sensor_calibrations` (referenced by views via nullable `sensor_id`) using canonical **ISO 8855 FLU** body coordinates (`+x` forward, `+y` left, `+z` up), **RDF** camera optical coordinates (`+x` right, `+y` down, `+z` forward), **`float64` SE(3)** rigid transforms (`translation: float64[3]`, quaternion `[qw, qx, qy, qz]: float64[4]`) strictly directed **`child_to_parent`** (such as `sensor_to_ego`), and a discriminated `projection_model` (`pinhole`, `fisheye_mei`, `ftheta`, `kannala_brandt`, `equirectangular`, `depth`, `lidar`, `radar`) with typed distortion parameters ([ARCH-16](./overview.md#data-plane)).

_Why:_ autonomous driving datasets unified by 123D use multiple lens models (Pinhole, Fisheye MEI, F-Theta) in ISO 8855 FLU; normalizing calibration once per sensor eliminates per-frame duplication, fixes `float32` world-frame quantization errors, and removes the current inversion bug between docstrings and projection code.

_Today:_ `CalibratedImage` and `CalibratedPointCloud` duplicate calibration on every frame in `float32` `Vector(16)`, support only untyped pinhole distortion, and contradict their own docstrings — documenting `extrinsic_matrix` as `sensor -> world` while storing and projecting `world -> sensor` (`src/pixano/schemas/views/calibrated_image.py`, `calibrated_point_cloud.py`, `src/pixano/schemas/annotations/bbox.py`, `src/pixano/datasets/builders/folders/builder_3d.py`).

**DATA-26 (target).** Multi-rate robotics and vehicle time series (`timeseries` table) MUST be stored as time-chunked columnar segments keyed by `(id, record_id, stream_name, chunk_index, start_timestamp_ns, end_timestamp_ns, num_samples)` with `int64` `timestamps_ns`, arbitrary typed Arrow channel columns (`float64`, `float32`, `int64`, `bool`, fixed-size vectors, structs — including scalar `shape=[1]` channels), and per-channel metadata (`names`, `units`, `nominal_hz`, `frame_id`) in the Snapshot Manifest ([ARCH-16](./overview.md#data-plane)). This primitive MUST store LeRobot v3 telemetry (`observation.state`, `action`, `reward`, `done`, `success`, IMU/force) as well as 123D asynchronous streams (`ego_state_se3`, `traffic_light_states`, `route`, and 123D's optional `sync` keyframe tables) at their native rates without downsampling.

_Why:_ 10,000 60-second episodes at 1 kHz produce 600 million rows if stored one row per timestep, versus ~60k–600k chunk rows when time-chunked, while supporting asynchronous multi-rate sensors (100 Hz ego state, 20 Hz cameras, 10 Hz LiDAR) and scalar channels cleanly.

_Today:_ `timeseries` stores one row per `(record_id, frame_index)` with `float32`-only `Vector(dim)` columns (`src/pixano/schemas/timeseries.py`), silently drops scalar `shape=[1]` and 2D+ channels (`src/pixano/datasets/io/formats/lerobot/layout.py`), and is omitted altogether when LeRobot imports use `frames="reference"` (`src/pixano/datasets/io/formats/lerobot/importer.py`).

**DATA-27 (target).** `PointCloud` views MUST be self-describing, storing `format` (`pcd`, `ply`, `las`, `laz`, `draco`, `arrow_ipc`, `raw`), per-point channel layout metadata (`x`, `y`, `z`, `intensity`, `ring`, `elongation`, `timestamp_ns`, ...), `num_points`, sweep interval `[timestamp_ns, end_timestamp_ns]` for motion compensation, 3D axis-aligned bounding box (`aabb_min`, `aabb_max`), and optional `sensor_id` ([ARCH-16](./overview.md#data-plane)).

_Why:_ 123D LiDAR and Radar sweeps carry distinct compression codecs (LAZ, Draco, Arrow IPC), per-point attributes, and sweep durations that headerless binary blobs lose.

_Today:_ `PointCloud` adds no fields beyond `View` (`src/pixano/schemas/views/point_cloud.py`), and `Dataset3DBuilder` writes headerless pre-transformed raw `float32` bytes into `raw_bytes` (`src/pixano/datasets/builders/folders/builder_3d.py`).

**DATA-28 (target).** Shared HD vector maps and workspace floorplans MUST be stored once per map in the dataset-level `map_elements` table keyed by `(map_id, element_id)` — never duplicated per record — carrying `layer` (`LANE`, `LANE_GROUP`, `INTERSECTION`, `CROSSWALK`, `CARPARK`, `WALKWAY`, `GENERIC_DRIVABLE`, `STOP_ZONE`, `SPEED_BUMP`, `ROAD_EDGE`, `ROAD_LINE`, etc.), `geometry_wkb` (`large_binary`), 2D spatial bounds (`min_x`, `min_y`, `max_x`, `max_y`), and lane-graph adjacency (`predecessor_ids`, `successor_ids`, `left_neighbor_id`, `right_neighbor_id`, `parent_element_id`), linked from `Record.map_id` ([ARCH-16](./overview.md#data-plane)).

_Why:_ in 123D (nuPlan, Argoverse 2, nuScenes, Waymo, CARLA), hundreds of logs share one city map; storing WKB vector layers once with bounding-box pushdown gives millisecond spatial slicing with zero map duplication.

_Today:_ Pixano has no map schema or `map_elements` table, and `Record` has no `map_id`.

**DATA-29 (target).** Dataset-level training normalization statistics (such as LeRobot v3 `meta/stats.json`: per-feature `mean`, `std`, `min`, `max`, quantiles, and sample counts) MUST be stored inside the Snapshot Manifest so training loaders consume them directly from storage without rescanning raw telemetry or pixels ([ARCH-13](./overview.md#data-plane), [ARCH-16](./overview.md#data-plane)).

_Why:_ policy training pipelines normalize states, actions, and images from dataset-wide statistics; preserving them in the immutable manifest keeps training reproducible on a snapshot.

_Today:_ `LeRobotImporter` discards dataset-level normalization statistics (`src/pixano/datasets/io/formats/lerobot/importer.py`), and `stats.json` holds only legacy UI histograms (`src/pixano/datasets/dataset_stat.py`).

### Storage roots, platform and catalogue

**DATA-30 (target).** Every dataset storage location MUST belong to an explicitly configured named `StorageRoot` (`name`, `uri`, `kind` in `{"posix", "s3"}`, `storage_options` / credential references, `read_only`). Starting `pixano-api` with no storage root, or opening/submitting work against a misconfigured or unreachable root, MUST fail fast with a typed error and MUST NOT silently fall back to local disk ([ARCH-3](./overview.md#topology-and-deployment), [ARCH-11](./overview.md#data-plane)). Storage code MUST NOT branch on `isinstance(path, S3Path)`.

_Why:_ implicit path coercion and `S3Path` special cases silently lose locks, break atomic writes, and risk writing production data onto an ephemeral container filesystem.

_Today:_ datasets are opened from bare `Path` or `S3Path` with `isinstance(path, S3Path)` branches throughout `src/pixano/datasets/dataset.py`, `dataset_info.py`, and `locking.py`; `Dataset._connect()` passes no `storage_options`; `Dataset._create_locked` coerces `Path(path)`; and `DatasetInfo.to_json` (`tempfile.mkstemp`) and `load_directory` (`.resolve()`) fail on `S3Path`.

**DATA-31 (target).** Every new or migrated Lance table MUST use Lance Format v2.2 (`data_storage_version="2.2"`) and Lance v2 manifest paths (`enable_v2_manifest_paths=True`) ([ARCH-11](./overview.md#data-plane)).

_Why:_ Format v2.2 unlocks Blob v2 byte-range media storage, and v2 manifest paths provide O(1) latest-manifest lookup on S3 instead of linear directory listing.

_Today:_ `pyproject.toml` pins `lancedb >= 0.29.0, < 0.30.0` without `pylance`, and tables are created with default LanceDB format and manifest settings (`src/pixano/datasets/dataset.py`).

**DATA-32 (target).** The dataset catalogue MUST live in the production database ([ARCH-5](./overview.md#control-plane)), reached through its SQL layer only ([ARCH-6](./overview.md#control-plane)), storing each dataset's ID and name (`DATA-67`), `storage_root`, relative path, `spec_version`, and current snapshot pointer. A dataset MUST be in the library from the transaction that creates it (`DATA-69`), even when it holds no record. From then on a list MUST show it, and a person MUST be able to open it, to browse it and to work on every record that it holds, whether or not an import still adds others. The catalogue MUST NOT hold a status that hides a dataset, or that keeps a person from working in it. Listing and resolving datasets MUST query the catalogue and MUST NOT scan storage with `glob("*/info.json")`. A folder of the storage that the catalogue does not name is not a dataset of the library either: a route, a command or a job MUST NOT list it, open it or write into it, except the rebuild of the catalogue (`DATA-36`).

_Why:_ filesystem globbing does not scale on S3 or large libraries and cannot provide atomic listing, access control, or snapshot pointers (`PIX-95`). A row is also the one place that says that a dataset exists: a folder that a crashed import left, or that an older release made, is never taken for one. A dataset that is empty, or that an import still fills, is an ordinary dataset with fewer records: no route, no screen and no job has a special case for it, and a person starts on the first record while the last one is still copied.

_Today:_ `DatasetInfo.load_directory`, `DatasetInfo.load_id`, `Dataset.list`, and `Dataset.find` scan the library directory with `directory.glob("*/info.json")` (`src/pixano/datasets/dataset_info.py`, `src/pixano/datasets/dataset.py`).

**DATA-33 (target).** For datasets at the snapshot layout version, `6`, the seven per-dataset sidecar files (`info.json`, `embeddings.json`, `features_values.json`, `stats.json`, `preview.png`, `previews/dataset_preview.jpg`, `.pixano-mutation`) MUST be replaced by the single immutable Snapshot Manifest and the catalogue (`DATA-32`). A dataset of an older layout is read as `DATA-52` and `DATA-65` say.

_Why:_ seven independently written files cannot be updated atomically, causing torn state and drift between processes and on object storage.

_Today:_ a dataset directory maintains up to seven separate sidecar files, two of them written non-atomically (`DatasetStatistic.to_json`, `DatasetFeaturesValues.to_json`) without cross-file transactions (`src/pixano/datasets/dataset.py`, `dataset_info.py`, `dataset_stat.py`, `dataset_features_values.py`, `locking.py`).

**DATA-67 (target).** Pixano MUST choose the ID of a dataset when it creates it, whatever `id` the description that a caller gives carries, and the ID MUST NOT change afterwards: not when a person renames the dataset, and not when an `overwrite` import replaces it whole ([IO-53](./import-export.md#add-and-replace)), which starts a new incarnation of the same dataset. Whatever has to know that a dataset was replaced, such as a write, a resume, a rollback or a cache, MUST compare its incarnation, never its ID alone. The name of a dataset is a label: it MUST be unique among the datasets of the library, compared as exact text, and MUST NOT decide where the dataset is stored. A dataset holds its name from its creation (`DATA-69`): when two are created under one name, the second MUST be refused, before an import copies anything. Each incarnation MUST be stored in a folder of its own, whose path the catalogue MUST record, with what creates the incarnation, before the first write into it. That path MUST be made from the ID, never from the name, and MUST NOT change while the incarnation lives.

_Why:_ a route, a job, a write lease and a recorder name a dataset by its ID, so the ID has to last as long as the dataset does, and its creation date tells its incarnations apart ([ING-4](./episode-ingest.md#datasets-incarnations-and-identity), [JOB-163](./jobs.md#the-history-of-the-runs)). An ID taken from a caller could name two datasets. A folder made from the name moves when the dataset is renamed, and two names can make the same folder. A folder for each incarnation lets an `overwrite` build beside the dataset that it replaces, and publish by a transaction, not by a rename (`DATA-70`). A name that is taken is refused at once, not at the end of a long import. An import that failed keeps its name, with the records that it brought: a person resumes it, adds to the dataset or replaces it.

_Today:_ the folder of a dataset is `to_snake_case(name)`. Its ID is a random value that the import writes into `info.json` when it builds the dataset, unless the `DatasetInfo` that a caller gives carries one, which the import keeps, and nothing checks that two datasets do not share an ID (`ImportEngine._run_build`, `src/pixano/datasets/io/engine.py`). An `overwrite` builds a new dataset, under an ID of its own, and renames it into the folder of the one it replaces ([IO-57](./import-export.md#atomicity-rollback-and-resume)). A `create` import refuses a name whose folder exists, when it starts and again when it publishes, and nothing else compares two names. An `overwrite` gives a new ID and keeps the path of the folder, and the code counts on it to tell that a dataset was replaced: once it holds the lock, a write compares the ID, and the folder that it finds at that path (`Dataset.write_lock`, `src/pixano/datasets/dataset.py`), and a cache of the explorer has the ID and the version of a table for key (`src/pixano/api/query.py`). With an ID that is kept and a folder for each incarnation, neither would see the replacement. The routes find a dataset by its ID, and an import or an export by its name.

### Snapshots, manifests and lineage

**DATA-34 (target).** Every consistent state of a dataset MUST be an immutable **Snapshot** naming the exact `(table_name -> lance_version)` map across every table of the dataset (including embedding and statistics tables). Every mutated table version referenced by a retained snapshot MUST be pinned with a Lance table tag (`snap-<snapshot_id>`) so compaction and vacuum cannot reclaim its fragments ([ARCH-13](./overview.md#data-plane), [ARCH-18](./overview.md#data-plane)).

_Why:_ Lance versions individual tables, not whole multi-table datasets; a snapshot coordinates consistent cross-table reads and guarantees time-travel repeatability.

_Today:_ there are no snapshots and no Lance tags; each table's version advances independently in place (`src/pixano/datasets/dataset.py`).

**DATA-35 (target).** Every multi-table mutation MUST commit through a **two-phase fenced protocol**: (1) under a write lease, write Lance table updates, pin Lance tags, and write the immutable Snapshot Manifest to storage; (2) commit through the SQL layer of the control plane, which a worker reaches through `pixano-api`: one transaction of the production database atomically inserts the snapshot and advances the dataset ref, and asserts that the writer's `fencing_token` is still active and that the snapshot belongs to the dataset's current incarnation. A commit that makes an incarnation current MUST assert instead that the dataset has none yet (`DATA-69`), or that its current one is still the one that the writer set out to replace (`DATA-70`) ([ARCH-6](./overview.md#control-plane), [ARCH-13](./overview.md#data-plane), [ARCH-14](./overview.md#data-plane)). Readers pinned to an earlier snapshot MUST NEVER see half-written multi-table state; uncommitted versions or manifests left by a crash MUST remain invisible, to a program that reads the storage alone as well (`DATA-68`), until swept by garbage collection. They MUST NOT enter a later snapshot either: a writer MUST undo, or leave out, what an uncommitted write left. Work that spans several commits, or that can stop and resume, such as an import in any mode or a job of the queue, MUST stay bound to one incarnation: the one that was current when it started, or the one that it created. It MUST name that incarnation at each commit and at each resume, never the one that is current by then. The catalogue MUST record, when an import starts, the incarnation that it writes into or replaces.

_Why:_ without a single atomic visibility flip, a crash mid-insert or mid-delete leaves orphaned entities, broken foreign keys, and inconsistent counts across tables. The ID of a dataset outlives an `overwrite` (`DATA-67`): work that knew the ID alone would go on in the replacement, and mix two sources.

_Today:_ `Dataset.add_records`, `merge_records`, and `delete_records` mutate tables sequentially in a loop with no cross-table atomicity (`src/pixano/datasets/dataset.py`).

**DATA-36 (target).** Every snapshot MUST write a self-describing, immutable **Snapshot Manifest** (`manifests/s-{seq:012d}-{snapshot_id}.json`) beside its Lance tables, recording `manifest_version`, `dataset_id`, `snapshot_id`, `snapshot_seq`, `parent_snapshot_id`, `tier`, `fencing_token`, UTC `created_at`, `spec_version`, dataset metadata, logical `views` with the pixel values that each declares (`DATA-62`), per-table `{slot, group, lance_version, lance_tag, row_count, schema_hash, arrow_schema, indexes, blob_columns}`, `embedding_spaces`, `statistics`, `normalization_stats`, `constraints`, `provenance`, and a SHA-256 `checksum` ([ARCH-13](./overview.md#data-plane)). Training loaders (PyTorch, JAX, LeRobot, 123D, Ray, DuckDB) MUST be able to open and stream any published snapshot from storage alone without the production database (`DATA-68` says which manifests are snapshots), and the catalogue MUST be rebuildable from storage manifests.

_Why:_ training clusters read object storage directly at full throughput without control-plane access, and self-describing manifests make object storage the durable source of truth for disaster recovery.

_Today:_ no snapshot manifest exists (`src/pixano/datasets/io/manifest.py` is only a local add-import rollback journal).

**DATA-68 (target).** A snapshot is committed when the transaction of `DATA-35` commits, and not before. Once it has, the process that ran the transaction MUST write the snapshot's **commit marker** to storage: an empty object beside the manifest, under the manifest's name with `.committed` in place of `.json`. It MUST then record in the catalogue that the marker is written. A marker MUST NOT be written for a snapshot that the catalogue does not hold. A committed snapshot whose marker is not recorded MUST get it before the next commit on its dataset, and within a bounded time when no commit follows: `pixano-api` MUST look for such snapshots when it starts, and at regular intervals afterwards. Each of these is an explicit write under the write lease of the dataset, never a side effect of a read (`DATA-39`, `DATA-42`). A program that reads the storage alone MUST take a manifest for a snapshot only when its marker exists.

_Why:_ a crash can stop a writer between its manifest and its transaction, or just after the transaction. In the first case the manifest names a snapshot that was never committed. Its file name and its sequence number look like any other: without the marker, a program that reads the storage alone would take it for a snapshot, and for the latest one. In the second case the snapshot is committed and lacks only its marker: the catalogue says so, and the marker is written later. The marker comes after the transaction, never before. So its presence proves the commit, and its absence only makes a reader of the storage wait.

_Today:_ there is no snapshot, no manifest and no marker. A program that opens the folder of a dataset reads the latest version of each Lance table, whatever a writer is in the middle of (`src/pixano/datasets/dataset.py`).

**DATA-69 (target).** Creating a dataset MUST be one commit of `DATA-35`, the same for a person who makes an empty one ([API-96](./rest-api.md#the-datasets)) and for a `create` import: the transaction that commits its first snapshot, which holds no record, puts it in the library (`DATA-32`). A `create` import MUST do so once its analysis is over, which writes to no dataset, and before it copies any record. It MUST then add its records by further commits, one at each flush ([IO-59](./import-export.md#atomicity-rollback-and-resume)). A flush MUST also come after a bounded time, of a few seconds, so that a record that is whole does not wait for the others. A commit MUST hold whole records only, each with all the rows that the import writes for it, as the bundles of its importer do ([IO-4](./import-export.md#formats-and-their-plug-ins)). The import MUST hold the write lease of the dataset (`DATA-39`) or, until there is one, its write lock ([IO-55](./import-export.md#add-and-replace)), only during each commit, so that people work on the records already there while it goes on. Others write into the dataset between two commits: under the lease of each one, the import MUST check its rows against the dataset as it then is ([IO-59](./import-export.md#atomicity-rollback-and-resume)). An import that fails, crashes or is cancelled MUST leave the dataset, and every record that it has committed.

_Why:_ a person must not wait for the last file to work on the first one. A dataset that a person makes, one that recorders fill and one that an import fills are then the same thing, made the same way. Each commit is atomic, so nobody opens half a record, and a crash leaves whole records and nothing to repair. What is committed may already carry a person's work, so nothing of the import takes it back. What has to be complete before it is used, such as the data of a training, is a published release (`DATA-37`), which a person makes when the dataset is ready for it.

_Today:_ a `create` import builds in `<data_dir>/.pixano/staging/` and renames its folder into the library when it ends: the library shows nothing before, and nobody sees what a failed import had copied (`ImportEngine`, `src/pixano/datasets/io/engine.py`). A flush comes after a number of rows or of bytes, never after a time.

**DATA-71 (target).** The transaction of each commit of a `create` import MUST also write the import's commit record in the production database: the incarnation that the import created, the cursor that it has reached, whether the source is at its end, and the snapshot that holds it. The commit that creates the dataset (`DATA-69`) writes the first one, at the start of the source. The last commit MUST record the end of the source: from then on the import has nothing more to write, and can only be finished ([IO-62](./import-export.md#atomicity-rollback-and-resume)). Before it, once the incarnation that the import created is no longer the current one, because an `overwrite` replaced it or a person deleted the dataset, each further commit and each resume MUST be refused (`DATA-35`), and the import MUST end in `error`, say so, and never resume. Otherwise a resume MUST read the commit record first, and MUST start from its cursor, whatever the job says and whatever the dataset holds now. An import MUST NOT write again what it has committed: neither a row that a person changed since, nor one that a person deleted. It MUST NOT look in the dataset for what is missing. The import MUST keep the ids that each commit writes, from before the transaction of that commit and for as long as it can resume. A resume MUST count the ids of the committed flushes, and of no other. An id that the import has committed once is a duplicate when the source gives it again, even when a person deleted its row since ([IO-59](./import-export.md#atomicity-rollback-and-resume)).

_Why:_ an import can stop after a commit and before its job learns of it. A resume that then compared its rows with the dataset would take a row that a person deleted for a missing one, and bring it back. The ingest of an episode has the same record, for the same reason ([ING-21](./episode-ingest.md#ingest-and-proof)). The dataset cannot tell which ids the import wrote, since people delete rows: a source that gives one id twice would bring a deleted row back. The record is in the production database even while the jobs of the imports are not ([ARCH-5](./overview.md#control-plane), target), because two databases do not commit together.

_Today:_ the cursor is written into the job store of the data directory, `jobs.sqlite`, after the flush, and a resume writes the rows of the last flush again ([IO-61](./import-export.md#atomicity-rollback-and-resume); `src/pixano/datasets/io/jobs.py`). The ids that an import wrote are held in memory, or in a temporary file, and a resume starts with none (`IdLedger`, `src/pixano/datasets/io/ids.py`).

**DATA-70 (target).** An `overwrite` import MUST build the new incarnation in a folder of its own, beside the one that it replaces, and MUST publish it by one commit of `DATA-35`, once it is whole: the transaction makes the new incarnation the current one. When the one that it set out to replace, which the catalogue recorded when the import started (`DATA-35`), is no longer the current one at the commit, because another import replaced it or a person deleted the dataset, the commit MUST be refused, and the import MUST end in `error`, say so, and never resume. Until the commit, the library MUST show the dataset as it was, a person MUST be able to go on using it, and no route, no command and no other job MUST open the incarnation that is being built. The build holds no write lease before that commit (`DATA-39`, `DATA-41`). From then on the folder is the dataset: the import MUST NOT build into it again, and a cancel, a resume or a clean-up of the import MUST NOT delete it. A snapshot of an incarnation that was replaced MUST NOT be committed. Pixano MUST NOT publish, replace or delete a dataset by renaming a folder. The folder of a build that ended without that commit, and the one of a creation that a crash cut off before its commit (`DATA-69`), MUST be deleted, only once it is certain that nothing builds into the folder or can resume into it ([IO-58](./import-export.md#atomicity-rollback-and-resume)). The folder of an incarnation that was replaced MUST be deleted only once none of its snapshots is retained (`DATA-37`, [ING-21](./episode-ingest.md#ingest-and-proof)) and no reader can still be inside it (`DATA-49`). Both are explicit clean-ups, never the side effect of a read (`DATA-42`).

_Why:_ what is replaced stays whole until its replacement is: shown record by record, an `overwrite` that failed in the middle would cost both. Two `overwrite` imports can start from one incarnation and take the lease in turn, each with a valid token: without the check of what it replaces, the second would replace the first without a word, with the work that people did in it. A rename is atomic on one local filesystem only. It does not exist on S3, it needs a staging folder on the disk of the library, and an `overwrite` needs two, with a journal to finish what a crash left ([IO-56](./import-export.md#atomicity-rollback-and-resume), [IO-57](./import-export.md#atomicity-rollback-and-resume)). One transaction publishes on every storage. A job that began before an `overwrite` fails at its next commit, and writes nothing into the dataset that replaced the one it knew, as [ING-4](./episode-ingest.md#datasets-incarnations-and-identity) says of a delivery. The folder of what an `overwrite` replaced still holds the snapshots that a published release, an export or the proof of a delivery names (`DATA-37`, `DATA-38`, [ING-21](./episode-ingest.md#ingest-and-proof)): it is deleted only after them. A clean-up that guessed that a build is dead would delete an import that still runs elsewhere.

_Today:_ an `overwrite` import builds in `<data_dir>/.pixano/staging/`, then renames its folder into the library, through a journal and a trash folder. The app replays the journals and deletes the stagings that nothing needs when it starts (`ImportEngine`, `src/pixano/datasets/io/engine.py`; `boot_recover`, `src/pixano/datasets/io/jobs.py`). The routes refuse an import when the library is on S3 ([IO-70](./import-export.md#the-job-store)).

**DATA-37 (target).** Snapshots MUST belong to one of two tiers — `draft` (routine edits and job commits, eligible for retention GC) or `published` (frozen, named releases retained until explicitly archived or deleted) — and every snapshot MUST record its lineage (`parent_snapshot_id`, `operation`, `job_id`, `actor`, `created_at`) ([ARCH-18](./overview.md#data-plane)).

_Why:_ separating working edits from published releases keeps storage costs bounded while guaranteeing long-term reproducibility of every model trained or evaluated on a published release.

_Today:_ datasets have no snapshot tiers, named releases, or snapshot lineage.

**DATA-38 (target).** Every export and training view MUST record the immutable source `snapshot_id` and the effective selection. If the user supplies a published ref, resolve it once and record the resulting ID. The optional `split` filter selects records. The optional `review_status` filter selects annotations within those records. Omitting either filter leaves its dimension unrestricted. Omitting both selects the whole snapshot. Replay MUST use the recorded ID and selection to return the same rows after subsequent edits ([ARCH-18](./overview.md#data-plane)).

_Why:_ a later edit can move a record to another split or change an annotation's review status. Evaluating both against the original snapshot reproduces the data used to train or evaluate the policy.

_Today:_ exports stream whatever latest table versions happen to exist when the export runs (`src/pixano/datasets/io/reader.py`, `src/pixano/datasets/exporters/dataset_exporter.py`).

### Concurrency, write leases and read-only open

**DATA-39 (target).** Every write to a dataset — from `pixano-api`, `pixano-worker`, or the CLI — MUST hold a per-dataset **write lease** issued by the control plane, in the production database, with a strictly monotonic 64-bit integer `fencing_token`, bounded TTL, and heartbeat renewal, and MUST commit against that token ([ARCH-14](./overview.md#data-plane)). A worker MUST get its lease from `pixano-api`, and commit through it. `pixano-api` and the `pixano data` commands MUST do both through the SQL layer ([ARCH-6](./overview.md#control-plane)). `filelock` and process-local thread locks MUST NOT protect datasets.

_Why:_ POSIX file locks fail on NFS and do not exist on S3, and process-local locks do not coordinate across API replicas or multiple workers; a database lease expires cleanly when its holder crashes.

_Today:_ local writes take a `FileLock` beside the dataset (`src/pixano/datasets/locking.py`), which is a silent no-op on `S3Path`; workers add an in-process `threading.Lock` per dataset (`packages/pixano-worker/src/pixano_worker/runner.py`).

**DATA-40 (target).** Writing a Snapshot Manifest to storage MUST use conditional creation (`If-None-Match: *` on S3/GCS, `O_CREAT | O_EXCL` on POSIX) keyed by `snapshot_seq`, in addition to the fencing-token check of the production database ([ARCH-14](./overview.md#data-plane)).

_Why:_ storage-level conditional creation prevents a paused zombie writer whose lease expired from overwriting or colliding with the next writer's manifest even during a split-brain window.

_Today:_ neither conditional object puts nor fencing tokens exist.

**DATA-41 (target).** Workers MUST NOT hold a write lease during inference, video decoding, or feature extraction — only during the short commit phase. An interactive save that meets an active write lease MUST perform a short bounded wait (default 3 seconds) before answering `409 Conflict` with `Retry-After` and holder metadata, and interactive updates MUST verify optimistic row/snapshot revisions so concurrent annotators cannot silently overwrite each other ([ARCH-14](./overview.md#data-plane)).

_Why:_ holding a dataset lease across long GPU batches freezes human annotators; short-commit discipline with bounded wait and optimistic revision checks keeps interactive annotation responsive and safe.

_Today:_ `dataset_mutation_lock` fails immediately (`timeout=0`) (`src/pixano/datasets/locking.py`), workers hold their dataset lock across `prepare`, per-item write loops, and in-lock compactions (`packages/pixano-worker/src/pixano_worker/runner.py`), and interactive saves carry no optimistic concurrency check.

**DATA-42 (target).** Opening, listing, inspecting, or reading a dataset MUST NOT write to storage: no migration of its layout, no creation of a missing Lance table, no lazy preview generation, no lock-file creation, and no write to a SQLite table ([ARCH-15](./overview.md#data-plane)). A Lance table of `DATA-54` that a dataset lacks is created by an explicit write, with the dataset or by `pixano-api` at its startup, never by a read.

_Why:_ reads that write fail on read-only mounts and object storage, and create destructive races when mixed versions of the API, CLI, and workers inspect the same library.

_Today:_ `Dataset.__init__` auto-migrates `spec_version < 4` (`src/pixano/datasets/dataset.py`); `DatasetInfo.load_directory` and `load_id` open datasets and write `previews/dataset_preview.jpg` (`src/pixano/datasets/dataset_info.py`); `BaseService.resolve_table` creates missing annotation/entity tables and rewrites `info.json` on `GET` requests (`src/pixano/api/service.py`); and `JobStore.__init__` creates/alters `jobs.sqlite` on read paths (`src/pixano/datasets/io/jobs.py`).

### Embeddings, statistics, queries and lifecycle hygiene

**DATA-43.** Each `(model_id, checkpoint)` embedding model MUST store its vectors in its own LanceDB table (`embeddings_<space_id>`, or legacy `embeddings`), declared in `embeddings.json` (and in the Snapshot Manifest in target) (`src/pixano/datasets/embedding_spaces.py`). An `embeddings.json` that could not be read completely (`fully_read = False`) MUST NOT be rewritten except by deleting every model's embeddings.

_Why:_ separate tables isolate dimensions, metrics, and vector indexes across models, and refusing partial rewrites prevents an older build from silently dropping spaces written by a newer one.

**DATA-44.** Semantic search through a vector index MUST re-rank candidates against full vectors (`refine_factor = 10`) and rank records by the minimum distance across each record's media, widening until `k` distinct records are found or the table is exhausted (`Dataset.search_records`, `src/pixano/datasets/dataset.py`). New vector spaces built by jobs MUST index with `IVF_SQ` once populated past the index threshold (`50,000` vectors; `docs/specs/backend-processing.md` §12).

_Why:_ measured benchmarks show re-ranked `IVF_SQ` recovers 99.9–100% of exact nearest records in ~10 ms at 300k vectors while training 10x faster than `IVF_PQ`, and widening per medium handles multi-camera records accurately.

**DATA-45.** Computed per-record and per-entity statistics MUST be stored in `record_statistics` and `entity_statistics` as dynamic nullable `int64` / `float64` columns whose names match `COLUMN_NAME_PATTERN` and are catalogued in `DatasetInfo.statistics` (`src/pixano/datasets/dataset.py`, `src/pixano/schemas/statistics.py`). Computed statistics MUST NOT be included in dataset exports.

_Why:_ dynamic columns let users compose statistics without breaking static schema classes, strict name validation prevents Lance/SQL injection, and statistics are derived artifacts recomputed on target datasets.

**DATA-46 (target).** Every canonical Lance table — including one that `pixano-api` creates at its startup in a dataset that lacked it (`DATA-54`) — MUST maintain scalar indexes on its join and filter keys: `BTREE` on `id`, `record_id`, `entity_id`, `view_id`, `frame_id`, `tracklet_id`, `frame_index`, `timestamp_ns`, `map_id`, `sensor_id`, `run_id`; and `BITMAP` on `logical_name`, `split`, `status`, `source_type`, `review_status`, `layer`.

_Why:_ unindexed foreign-key and filter columns force full-table scans on pagination, review queues, exports, and `merge_insert`, degrading linearly with dataset size.

_Today:_ `Dataset.FILTER_INDEX_COLUMNS` omits `review_status` (`src/pixano/datasets/dataset.py`), and `Dataset.create`, `ensure_annotation_table`, `ensure_statistic_columns`, and `BaseService.resolve_table` create tables with zero scalar indexes until import finalize or manual `pixano data optimize`.

**DATA-47 (target).** Every filter, sort, and lookup predicate in `pixano.datasets` MUST be built from validated column identifiers and parameterized or AST-compiled predicates — never by pasting raw caller strings into SQL `WHERE` or `ORDER BY` clauses ([ARCH-40](./overview.md#security)).

_Why:_ raw SQL string interpolation opens injection bugs and breaks on special characters in IDs or labels.

_Today:_ `Dataset.get_conversations`, `TableQueryBuilder`, `DatasetExporter`, and `api/routers/views.py` interpolate caller values and column names directly into LanceDB and DuckDB SQL strings (`src/pixano/datasets/dataset.py`, `src/pixano/datasets/queries/table.py`, `src/pixano/datasets/exporters/dataset_exporter.py`).

**DATA-48 (target).** Hot-path read operations (paginated record listing, neighbor navigation, split counts, embedding health, dataset overview, and semantic search) MUST NOT materialize whole tables into memory (`to_arrow()`, `.limit(count_rows())`, or O(N*M) Python membership checks); they MUST use indexed/keyset queries and immutable `snapshot_id`-keyed cached summaries ([ARCH-19](./overview.md#media-cache-and-the-way-to-the-inference), [ARCH-20](./overview.md#media-cache-and-the-way-to-the-inference)), and DuckDB queries MUST use per-request connections rather than the module-global connection.

_Why:_ scanning full tables on every page load, neighbor click, or filter-schema call collapses memory and latency past ~100k records, and sharing DuckDB's global connection across threads creates contention hazards.

_Today:_ default `GET /records` (`sort=id`) scans and sorts the entire `records` table via global `duckdb.query` (`src/pixano/datasets/queries/table.py`); `get_neighbors`, `get_splits_count`, `record_embedding_health`, `semantic_search`, and `overview.py` scan whole tables per request (`src/pixano/datasets/dataset.py`, `src/pixano/datasets/queries/overview.py`); and `find_ids_in_table` checks membership in a Python `list` (`src/pixano/datasets/dataset.py`).

**DATA-49 (target).** Table compaction, scalar/vector index refresh, and old-version garbage collection (`cleanup_old_versions`) MUST run asynchronously as `pixano-worker` maintenance jobs — never inside API handlers and never blocking chunk write locks ([ARCH-23](./overview.md#execution-plane)). Garbage collection MUST preserve every Lance version pinned by a retained snapshot tag and every version younger than the active-reader grace window. Readers MUST open tables at a pinned snapshot version so compaction never removes fragments beneath an active query.

_Why:_ uncompacted API writes cause severe read latency regressions (4.5x at 1,072 versions), in-lock compaction blocks concurrent workers as tables grow, and unguarded cleanup breaks cached table handles.

_Today:_ API writes never compact; worker chunks compact every 64 writes inside the worker's dataset write lock (`packages/pixano-worker/src/pixano_worker/writer.py`); `ImportEngine._finalize` calls `table.optimize()` with no `cleanup_older_than` (`src/pixano/datasets/io/engine.py`); and `Dataset._table_handles` keeps unversioned handles without a read-consistency interval (`src/pixano/datasets/dataset.py`).

**DATA-50 (target).** Multi-table integrity validation MUST be vectorized and batch-scoped (Arrow compute checks plus chunked `IN` lookups or an `IdLedger`), issuing O(1) queries per table per batch rather than per-row queries.

_Why:_ issuing one lookup per row per foreign key causes N*K queries (300,000 queries for 100,000 rows with 3 foreign keys) and makes bulk writes unusable at scale.

_Today:_ `check_table_integrity` materializes the full table into Pydantic models when `schemas is None` and calls `dataset.find_ids_in_table` once per row per foreign-key column (`src/pixano/datasets/utils/integrity.py`).

### Layout versioning and migrations (`spec_version`)

**DATA-51.** Every dataset MUST declare an integer `spec_version` describing its on-disk layout (currently `4`: version `1` baseline for datasets predating the field, version `2` adding `Video.{from_timestamp, to_timestamp}`, version `3` adding `EntityAnnotation.review_status`, version `4` making `Video.to_timestamp` nullable and replacing its `-1.0` end-of-media marker with the real end, `from_timestamp + duration`, or `null` when `duration` is unknown). Additive columns introduced in a new version MUST carry well-defined defaults (`src/pixano/datasets/dataset_info.py`, `src/pixano/datasets/dataset.py`).

_Why:_ an explicit layout version lets Pixano detect older datasets reliably and apply deterministic, idempotent upgrades.

**DATA-52 (target).** Once the layout of a dataset is declared stable (`DATA-65`), opening a dataset whose `spec_version` is behind the current version MUST succeed read-only (projecting virtual defaults for missing additive columns) without modifying storage. Any write against an unmigrated dataset MUST fail immediately with a typed `MigrationRequiredError` reporting the dataset's version, the current version, and how to migrate ([ARCH-15](./overview.md#data-plane)).

_Why:_ read-only inspection stays safe on mounted archives and across rolling upgrades, while writes fail loud instead of silently writing mixed-version rows.

_Today:_ `Dataset.__init__` automatically acquires `dataset_mutation_lock` and runs `_migrate_storage()` in place on open, logging a warning and continuing unmigrated if the write fails (`src/pixano/datasets/dataset.py`).

**DATA-53 (target).** Once the layout of a dataset is declared stable (`DATA-65`), migrating a dataset to a newer `spec_version` MUST be an explicit, idempotent `pixano-worker` job (`migrate`), triggered via `pixano-api` or the CLI (`pixano data migrate <dataset>`, which submits the job and follows it), executing under a write lease and publishing a new snapshot ([ARCH-6](./overview.md#control-plane), [ARCH-15](./overview.md#data-plane), [ARCH-23](./overview.md#execution-plane)).

_Why:_ explicit, leased, resumable migrations prevent accidental background corruption and give operators a predictable rollout workflow for terabyte libraries.

_Today:_ `_migrate_storage()` is private and runs implicitly in `Dataset.__init__`; neither a `migrate` job kind nor a `pixano data migrate` CLI command exists (`src/pixano/datasets/dataset.py`, `src/pixano/cli/data.py`).

**DATA-65 (target).** Until a spec PR declares the layout of a dataset stable, a release MUST NOT open, write or migrate a dataset whose `spec_version` is not its own, older or newer. It MUST refuse it with an error that names both versions and says to import the dataset again with this release: from its source, or from a JSONL export that a release of its version makes.

_Why:_ the layout of a dataset still changes from one release to the next (`DATA-51`, `DATA-62`). While it does, a change does not carry the datasets of the layout before it: they are imported again, and `DATA-52` and `DATA-53`, which keep them readable and migrate them, wait until the layout is stable. A release that opens a dataset of another layout reads it wrong, or breaks it without a word: one that knows no pixel values drops them from `info.json` when it keeps a bookmark, and leaves the version as it was (`DATA-62`). Refused, the dataset stays as its release made it. A release older than this rule checks nothing, and nothing that a dataset holds can stop it: once a release that follows this rule has written a library, an older one must not open it.

_Today:_ a release migrates in place a dataset of an older version when it opens it (`_migrate_storage`), and opens and writes one of a newer version as its own: it compares the two versions only to migrate (`Dataset.__init__`, `src/pixano/datasets/dataset.py`). 0.8.0, which knows version 2, does the same.

## The data layer today

This section records the code as it stands today. It changes as target rules lose their `(target)` mark.

### On-disk layout today

```text
<data_dir>/
├── .pixano/
│   ├── jobs.sqlite                 # Import/export job store (SQLite WAL; target: the production database)
│   ├── staging/  trash/  journal/  locks/  sources/  uploads/
└── library/
    ├── .pixano/
    │   └── statistic_definitions.lance # The library's Lance table of composed statistic definitions
    ├── .<dataset>.pixano-write.lock # POSIX FileLock (skipped on S3Path)
    └── <dataset>/
        ├── info.json               # Metadata, spec_version (4), slots, views, computed statistics
        ├── embeddings.json         # v2 multi-model embedding space registry
        ├── features_values.json    # Field value constraints (legacy 'item' + 'records', ...)
        ├── stats.json              # Legacy chart histograms (optional)
        ├── previews/dataset_preview.jpg # Lazily generated 2x2 mosaic on read
        ├── imports/<job_id>.json   # Import provenance (+ .manifest.json for add-mode rollback)
        ├── .pixano-mutation        # Cooperative rollback-invalidation marker
        └── db/                     # LanceDB directory (Lance tables: *.lance)
```

### Canonical resource families today (`src/pixano/schemas/table_names.py`)

| Slot | Table name | Schema group | Base schema | Public API | Notes |
| --- | --- | --- | --- | --- | --- |
| `record` | `records` | `records` | `Record` | Yes | Primary table; naive local `created_at`/`updated_at` |
| `entity` | `entities` | `entities` | `Entity` | Yes | No timestamps or provenance fields today |
| `entity_dynamic_state` | `entity_dynamic_states` | `entity_dynamic_states` | `EntityDynamicState` | Yes | Has `source_*`, no `review_status` |
| `bbox` | `bboxes` | `annotations` | `BBox` | Yes | `PerFrameAnnotation`; `confidence` score |
| `bbox3d` | `bbox3ds` | `annotations` | `BBox3D` | Yes | `float32` `Vector(6)`/`Vector(9)`; no velocity |
| `mask` | `masks` | `annotations` | `CompressedRLE` | Yes | 32-bit `pa.binary()` `counts`; broken `and`-chain validator |
| `keypoint` | `keypoints` | `annotations` | `KeyPoints` | Yes | `KeyPoints3D` has no canonical entry today |
| `classification` | `classifications` | `annotations` | `Classification` | Yes | `confidences` aligned with `labels` |
| `relation` | `relations` | `annotations` | `Relation` | Yes | Binary triple; unreviewable; not in JSONL v2 |
| `tracklet` | `tracklets` | `annotations` | `Tracklet` | Yes | Single-entity, single-view temporal span |
| `message` | `messages` | `annotations` | `Message` | Yes | `EntityGroupAnnotation`; no `review_status` |
| `multi_path` | `multi_paths` | `annotations` | `MultiPath` | Yes | Normalized `[0, 1]` polyline/polygon paths |
| `text_span` | `text_spans` | `annotations` | `TextSpan` | Yes | Character offsets on `Text` views |
| `timeseries` | `timeseries` | `timeseries` | `TimeSeries` | Yes | 1 row/frame, `float32`-only `Vector(dim)` |
| `record_statistics` | `record_statistics` | `statistics` | `RecordStatistics` | No | Dynamic nullable `int64`/`float64` columns |
| `entity_statistics` | `entity_statistics` | `statistics` | `EntityStatistics` | No | Dynamic nullable `int64`/`float64` columns |
| `image` | `images` | `views` | `Image` | Yes | Declared via `DatasetInfo.views` |
| `calibrated_image` | `calibrated_images` | `views` | `CalibratedImage` | Yes | Pinhole + `float32` extrinsics (inverted vs docstring) |
| `sequence_frame` | `sequence_frames` | `views` | `SequenceFrame` | Yes | 1 JPEG row/frame; used by default video import today |
| `text` | `texts` | `views` | `Text` | Yes | 32-bit `pa.string()` `content` |
| `video` | `videos` | `views` | `Video` | Yes | Has `[from_timestamp, to_timestamp)`; no `/videos` route yet |
| `point_cloud` | `point_clouds` | `views` | `PointCloud` | Yes | `CalibratedPointCloud` and `PointCloudFrame` collapse here |
| `pdf` | `pdfs` | `views` | `PDF` | No | Not wired into `media_type_of`, IO, or views router |
| `embedding` | `embeddings` / `embeddings_<id>` | `embeddings` | `Embedding` | Yes | Multi-space tables registered via `embeddings.json` |

### `spec_version` history

| Version | Added columns / change | Applies to | Migration behavior today |
| --- | --- | --- | --- |
| `1` | Baseline layout (datasets without `spec_version` in `info.json`) | All tables | — |
| `2` | `from_timestamp = 0.0`, `to_timestamp = -1.0` | `is_video` tables | Backfilled automatically in `Dataset.__init__` |
| `3` | `review_status = ''` | `is_entity_annotation` tables | Backfilled automatically in `Dataset.__init__` |
| `4` | `to_timestamp` nullable; `-1.0` becomes `from_timestamp + duration` when `duration > 0`, else `null` | `is_video` tables | Rewritten automatically in `Dataset.__init__` |

### Measurement: what is flattened today (`ARCH-16`)

Audited against `origin/main` on 2026-11-24 (answering the open question in [`specs/architecture/overview.md`](./overview.md#open-questions)):

- **Videos (`media_only`, GUI `unlabeled_videos`, `LeRobotImporter`):** default to `frames="extract"`, decoding every frame to JPEG rows in `sequence_frames` (`src/pixano/datasets/io/formats/lerobot/importer.py`, `pixano_jsonl/importer.py`, `api/routers/data_io.py`). No `/videos` HTTP Range route or video poster extraction exists (`api/routers/views.py`, `io/engine.py`), and tracking hard-requires `sequence_frames` (`pixano_worker/kinds/tracking.py`).
- **LeRobot v3 opt-in `frames="reference"`:** in `embed` mode, copies the entire multi-episode MP4 shard into `Video.raw_bytes` for every episode (`lerobot/importer.py`, `io/media.py`), omits `timeseries` completely, and stores no parquet references on `Record`.
- **Robot time series (`timeseries`):** stores one row per `(record, video_frame)` with `float32`-only `Vector(dim)` columns, silently dropping scalar `shape=[1]` features (reward/done/success) and 2D+ tensors (`lerobot/layout.py`).
- **3D calibrated data (`Dataset3DBuilder`):** flattens each `(sequence, frame)` into a separate `Record`, duplicates static intrinsics and `float32` extrinsics on every frame row, stores headerless raw `float32` point clouds, and stores world-to-sensor transforms despite documenting sensor-to-world (`builders/folders/builder_3d.py`, `schemas/views/calibrated_image.py`, `schemas/annotations/bbox.py`).
- **Embedded blobs and previews:** `raw_bytes` is inline `pa.large_binary()` (not Blob v2); explorer `?size=256` thumbnail requests bypass the 64×64 `preview` column and decode full `raw_bytes` (`api/routers/views.py`, `api/routers/records.py`).

### Inventory: read paths that mutate storage today (`ARCH-15`)

1. `Dataset.__init__` (`src/pixano/datasets/dataset.py`): acquires lock and runs `_migrate_storage()` when `spec_version < 4`.
2. `DatasetInfo.load_directory` and `DatasetInfo.load_id` (`src/pixano/datasets/dataset_info.py`): open datasets missing `previews/dataset_preview.jpg` (triggering #1) and write `previews/dataset_preview.jpg`.
3. `BaseService.resolve_table` (`src/pixano/api/service.py`): creates missing `ANNOTATION`/`ENTITY` tables and rewrites `info.json` on `GET` list/get requests.
4. `JobStore.__init__` (`src/pixano/datasets/io/jobs.py`): creates/alters `jobs.sqlite` on `GET /io/jobs`, `POST /io/analyze`, and `pixano data jobs list` (which also updates interrupted jobs).
5. App startup (`src/pixano/api/main.py`): runs `boot_recover(data_dir)` and creates `models_dir`.

## The target data architecture

### Two-phase fenced snapshot commit

```mermaid
sequenceDiagram
    participant W as Writer (a worker)
    participant API as pixano-api (Control Plane)
    participant PG as Catalogue (production database)
    participant ST as Storage Root (S3 / MinIO / POSIX)

    W->>API: Acquire write lease (dataset_id, holder_id, ttl)
    API->>PG: INSERT/UPDATE dataset_write_leases -> monotonic fencing_token T
    PG-->>API: lease (token = T, expires_at, current_snapshot S_n)
    API-->>W: lease (T, S_n)

    Note over W,ST: Phase 1 - Write to Lance Format v2.2 tables (readers on S_n see nothing yet)
    W->>ST: Append / merge_insert Lance tables (table t: v_t -> v'_t)
    W->>ST: Pin Lance tags (snap-S_{n+1}) on mutated tables
    W->>ST: Conditional PUT manifests/s-{seq:012d}-{id}.json (If-None-Match: * / O_EXCL, carries token T)

    Note over W,PG: Phase 2 - Atomic visibility flip
    W->>API: Commit snapshot (S_{n+1}, parent=S_n, token=T, manifest_path, table_versions)
    API->>PG: TX: Verify lease (token == T AND not expired) + incarnation still current + INSERT dataset_snapshots + UPDATE dataset_refs (main -> S_{n+1})
    PG-->>API: Committed S_{n+1} (on PostgreSQL, + NOTIFY dataset_changed(dataset_id, S_{n+1}))

    Note over API,ST: After the commit - the commit marker, for a reader of the storage alone (DATA-68)
    API->>ST: PUT manifests/s-{seq:012d}-{id}.committed (empty)
    API->>PG: Record that the marker is written
    API-->>W: 200 OK (S_{n+1})
    W->>API: Release lease (token = T)
```

The diagram shows a worker. `pixano-api` and a `pixano data` command take the lease and commit through the SQL layer themselves (`DATA-39`).

### Target control and data plane layout

```mermaid
flowchart TB
    subgraph Control["Control Plane (the production database, reached through the SQL layer)"]
        SR["storage_roots (name, uri, kind, options_ref, read_only)"]
        DS["datasets (id, name, root_id, spec_version)"]
        INC["dataset_incarnations (dataset_id, created_at, rel_path, state, built_by)"]
        SN["dataset_snapshots (snapshot_id, dataset_id, incarnation, seq, parent_id, tier, manifest_path, table_versions_json, fencing_token, job_id, marker_written_at)"]
        RF["dataset_refs (dataset_id, ref_name, snapshot_id)"]
        WL["dataset_write_leases (dataset_id PK, holder_id, fencing_token, expires_at)"]
        SR --> DS
        DS --> INC
        INC --> SN
        DS --> RF
        RF --> SN
        DS --> WL
    end

    subgraph Data["Data Plane (Storage Root: S3 / MinIO / POSIX)"]
        subgraph DatasetDir["{root}/{dataset_rel_path}/"]
            MF["manifests/s-000000000042-{id}.json (immutable, self-describing, Arrow schemas, normalization_stats, SHA-256), and its commit marker s-000000000042-{id}.committed"]
            subgraph LanceDB["db/ (Lance Format v2.2 + v2 Manifest Paths)"]
                REC["records.lance (id, split, status, map_id, UTC timestamps, custom fields)"]
                VIEWS["videos / images / sequence_frames / point_clouds / texts / pdfs (Lance Blob v2 raw_bytes XOR immutable uri + 256px preview + timestamp_ns + sensor_id)"]
                CAL["sensor_calibrations.lance (float64 SE(3) ISO 8855 FLU, Pinhole / FisheyeMEI / FTheta / Depth / LiDAR)"]
                MAP["map_elements.lance (shared city/scene WKB vector layers + AABB + lane topology, joined by map_id)"]
                TS["timeseries.lance (chunked multi-rate streams: LeRobot state/action/reward + 123D ego_state_se3/traffic_lights/route/sync, int64 ns)"]
                ENT["entities / entity_dynamic_states (BTREE: id, record_id)"]
                ANN["bboxes / bbox3ds (float64 SE(3)+vel) / masks / keypoints / keypoints3d / multi_paths / classifications / relations / events / tracklets / messages / text_spans"]
                PROV["provenance_runs.lance (compact run_id -> job_id, model, checkpoint, params, actor)"]
                EMB["embeddings_{space_id}.lance (per model+checkpoint, IVF_SQ, BTREE record_id)"]
                STAT["record_statistics / entity_statistics (dynamic nullable int64/float64 columns)"]
            end
        end
    end

    subgraph Readers["Direct & API Readers"]
        TRAIN["Training Loaders (PyTorch / JAX / LeRobot / 123D / Ray / DuckDB) - no production database"]
        API_R["pixano-api Read-Through Cache (keyed by snapshot_id)"]
    end

    SN -.->|"points to"| MF
    MF -.->|"pins table -> (lance_version, lance_tag)"| LanceDB
    VIEWS -.->|"sensor_id (nullable)"| CAL
    REC -.->|"map_id (nullable)"| MAP
    ANN -.->|"run_id"| PROV
    TRAIN -->|"reads manifest + Lance tables + Blob v2 byte ranges directly"| MF
    TRAIN --> LanceDB
    API_R -->|"resolves ref via the catalogue, reads pinned snapshot"| LanceDB
```

### Priority #1 format mapping

| Capability | COCO | Pixano JSONL v2 | LeRobot v3.0 | 123D (`py123d`) | Pixano target primitive |
| --- | --- | --- | --- | --- | --- |
| Unit (`Record`) | 1 image | Image, multi-view, clip, doc, or scene | 1 episode (`episode_index`, `tasks`, `length`, `robot_type`) | 1 driving log/scene (`log_name`, `location`, `map_id`, `split`) | `records` (+ nullable `map_id`) |
| Visual media | Still images | `Image`, `Video`, `SequenceFrame`, `Text`, `PDF`, `PointCloud` | Multi-camera short-GOP MP4s: stream-copied clip in `Video.raw_bytes` (Blob v2) or shard `Video.uri` + window | Asynchronous multi-camera streams in `videos` or `images`/`sequence_frames` | `videos` / `images` / `sequence_frames` (Blob v2 XOR immutable `uri`, 256 px `preview`) |
| 3D sweeps | — | `PointCloud` | Optional depth / point cloud | Multi-LiDAR & Radar sweeps (LAZ, Draco, Arrow IPC, per-point channels, sweep `[start, end]`) | Self-describing `point_clouds` (Blob v2 XOR `uri`, BEV `preview`) |
| Calibration | — | Optional `CalibratedImage` | Optional robot camera extrinsics | Pinhole, Fisheye MEI, F-Theta, Depth + `float64` SE(3) ISO 8855 FLU | `sensor_calibrations` (1 row per `(record_id, sensor_id)`) |
| Telemetry & ego | — | Optional `TimeSeries` | `observation.state`, `action`, scalar `reward`/`done`/`success`, IMU/force | `ego_state_se3` (50–100 Hz), `traffic_light_states`, `route`, `sync` | Time-chunked `timeseries` (`int64` `timestamps_ns`, arbitrary Arrow dtypes) |
| HD maps | — | — | Optional workspace floorplan | Shared city-wide WKB layers (`LANE`, `CROSSWALK`, `INTERSECTION`, ...) + topology | Dataset-level `map_elements` joined via `Record.map_id` |
| Annotations | `BBox`, `CompressedRLE`, `MultiPath`, `KeyPoints`, `Classification`, `Entity` | Full 2D/3D/text/VQA/video suite | `Tracklet`, `BBox`, `CompressedRLE`, `Event`, `Message` | `BBox3D` (`float64` SE(3) + velocity), `Tracklet`, masks, `Event` | Canonical annotation tables + `provenance_runs` |
| Dataset stats | Categories | `DatasetInfo` + constraints | `meta/stats.json` normalization stats + `tasks` | Unified taxonomy + splits | Snapshot Manifest `normalization_stats` + `constraints` |

### Snapshot Manifest format (`manifests/s-{seq:012d}-{snapshot_id}.json`)

```json
{
  "manifest_version": 1,
  "dataset_id": "ds_01J...",
  "snapshot_id": "snap_01J...",
  "snapshot_seq": 42,
  "parent_snapshot_id": "snap_01J...",
  "tier": "published",
  "fencing_token": 107,
  "created_at": "2026-11-24T18:30:00.000000Z",
  "spec_version": 6,
  "metadata": {
    "name": "pickplace_fleet_v3",
    "description": "Multi-camera manipulation episodes",
    "workspace": "video",
    "bookmarks": ["FAVORITE"]
  },
  "provenance": {
    "operation": "publish",
    "actor": "user:alice",
    "job_id": null,
    "message": "QA-approved release for policy training v3"
  },
  "views": {
    "cam_top": { "table": "videos", "base": "Video" },
    "cam_wrist": { "table": "videos", "base": "Video" }
  },
  "tables": {
    "records": {
      "slot": "record",
      "group": "records",
      "lance_version": 18,
      "lance_tag": "snap-snap_01J...",
      "row_count": 125000,
      "schema_hash": "sha256:...",
      "arrow_schema": {},
      "indexes": [
        { "column": "id", "kind": "BTREE" },
        { "column": "split", "kind": "BITMAP" },
        { "column": "status", "kind": "BITMAP" }
      ]
    },
    "videos": {
      "slot": "video",
      "group": "views",
      "lance_version": 7,
      "lance_tag": "snap-snap_01J...",
      "row_count": 250000,
      "blob_columns": ["raw_bytes"],
      "schema_hash": "sha256:...",
      "arrow_schema": {},
      "indexes": [
        { "column": "id", "kind": "BTREE" },
        { "column": "record_id", "kind": "BTREE" },
        { "column": "logical_name", "kind": "BITMAP" }
      ]
    }
  },
  "embedding_spaces": {
    "default": "siglip-3f2a9c1d",
    "spaces": [
      {
        "id": "siglip-3f2a9c1d",
        "table": "embeddings_siglip-3f2a9c1d",
        "model_id": "siglip",
        "checkpoint": "siglip2-so400m",
        "dim": 1152,
        "metric": "cosine",
        "source_view": "image",
        "index_type": "IVF_SQ",
        "lance_version": 4,
        "lance_tag": "snap-snap_01J..."
      }
    ]
  },
  "statistics": [],
  "normalization_stats": {
    "observation.state": { "mean": [0.0], "std": [1.0], "min": [-3.14], "max": [3.14], "count": 5000000 }
  },
  "constraints": {},
  "checksum": "sha256:..."
}
```

## Open questions

- **Random-access conditioning for non-LeRobot videos.** When importing user MP4s that lack `faststart` (`moov` atom at the end) or use long GOPs (250+ frames), should import automatically remux (`-movflags +faststart`), offer opt-in short-GOP re-encoding, or warn and accept slower frame seeks?
- **Draft-branch staging for multi-hour bulk jobs.** Should the other long-running batch jobs (pre-annotation, tracking) continue committing directly to `main` via short per-chunk leases (`DATA-41`), as a `create` import does (`DATA-69`), or stage on an isolated dataset branch and merge into `main` on completion — and if merged, what resolves conflicts when a person edited the same record meanwhile?
- **Snapshot retention and garbage collection defaults.** What are the default TTL and count limits for retaining `draft` snapshots (for example, 7 days or the last 20 snapshots, with a minimum 1-hour active-reader grace period), and does `cleanup_old_versions` run on a schedule or at the end of compaction jobs?
- **Compaction and index-refresh triggers.** Which exact thresholds enqueue a background `compact` worker job (fragment count, deleted-row ratio, unindexed-row delta, or post-job finalization)?
- **Relations and events full contract (`PIX-66`).** Once the French `PIX-66` document is translated and reviewed: directed versus symmetric relations, N-ary/role-attributed participants, event taxonomies, and whether relations and events enter the review queue.
- **Moving sensors and cross-dataset HD maps (123D and robotics).** Should moving sensors (robot wrist cameras, gimbals) store time-varying extrinsics as a `timeseries` pose stream linked from `sensor_calibrations`? And should HD maps always live inside each dataset's `map_elements` table, or also be shareable across multiple datasets in the catalogue?
- **LeRobot v3 `image`-dtype parquet columns and browser video codecs.** How should LeRobot datasets that embed raw PNG/JPEG frames inside Parquet columns (instead of MP4 shards) be ingested into `videos` vs `sequence_frames`, and how does AV1 playback for the legacy app align with the video-codec open question in [`specs/architecture/overview.md`](./overview.md#open-questions)?
- **Lance Namespace REST.** Mirroring [`specs/architecture/overview.md`](./overview.md#open-questions): should the catalogue also expose `lance-namespace` REST endpoints so Spark, Ray, and DuckDB open Pixano datasets by URI?
- **Incremental follow-up deltas (embeddings and statistics).** How should `add`-mode imports diff against `parent_snapshot_id` so follow-up embeddings and statistics jobs compute only newly added media and records instead of recomputing the entire dataset?
- **Partitioning at extreme scale (>100M rows).** Do very large tables (`bboxes`, `masks`, `timeseries`, `embeddings`) stay single Lance tables relying on fragment layout and scalar/vector indexes, or require logical partitioning (by `split` or ingestion epoch) for localized compaction?
- **A canonical family added by a newer Pixano.** Does a canonical family that a newer Pixano adds (`keypoints3d` with `DATA-4`, `events` with `DATA-20`) count as a layout change (`DATA-51`)? And who creates its empty Lance table in the datasets that exist: the startup pass of `DATA-54`, or the `migrate` job (`DATA-53`, target)? The same questions hold for `provenance_runs` (`DATA-5`, `DATA-16`, targets), the Lance table the rows a job writes are to name their run in, and two more. Does it join the list of `DATA-54`? That list leaves it out, so neither an import (IO-106, target) nor the startup pass creates it, and [JOB-162](./jobs.md#writing-into-a-dataset) (target) forbids a job to create it in a dataset that exists. And does it copy what the worker's history of the runs keeps in PostgreSQL ([JOB-163](./jobs.md#the-history-of-the-runs), target), so that a dataset says how its rows were made without PostgreSQL?
- **A dataset of another layout version in the library.** Until the layout is stable, a release opens no dataset whose `spec_version` is not its own (`DATA-65`, target). Does the library list such a dataset, with its version and a word to import it again, or leave it out? The same is asked of a folder that an older release made and that the catalogue does not name (`DATA-32`, target): it is not a dataset of the library, and nothing says yet how a person learns that it is there.
- **The snapshots of a dataset that people edit.** The catalogue is reached in steps, and an import commits a snapshot (`DATA-69`) before every write does (`DATA-35`). Between the two, what does the current snapshot of a dataset say of the rows that a person or a job wrote since: does it pin the versions it was committed with, so that a reader of the storage alone misses the later edits, or does it follow the latest version of each table until the next commit? It happens during an import too, since people work while it adds its records (`DATA-69`). And how does the next writer tell those rows, which it must keep, from what an uncommitted write left, which it must not (`DATA-35`)?
- **What the storage alone tells.** `DATA-68` tells a program that reads the storage alone which manifests are snapshots. It does not tell which snapshot is the current one, nor, between an `overwrite` and the clean-up of the folder that it replaced, which incarnation is: a manifest does not name its incarnation, and nothing says whether the snapshots of a new incarnation are numbered after those of the one that it replaces. The rebuild of the catalogue from the storage (`DATA-36`) needs both.
- **A manifest that a crash left.** `DATA-40` creates a manifest on a condition keyed by its sequence number, and `DATA-36` names the file after that number and the ID of the snapshot. Does a manifest that was never committed hold its number, so that the next writer takes the one after, or can two manifests carry one number? And which garbage collection sweeps it (`DATA-35`)?
- **When a build is dead.** `DATA-70` deletes the folder of a build only once nothing builds into it or can resume into it. Until the import jobs are in the production database ([ARCH-5](./overview.md#control-plane), target), their state is in the job store of one data directory, and an import called from Python has no job: what tells every process that a build is dead?
- **A dataset that is deleted.** No route and no command deletes a dataset today, while an import that failed or was cancelled leaves one, perhaps empty, that holds its name (`DATA-67`, `DATA-69`). How does a person delete it? What becomes of its row, and can its ID ever name another dataset? [ING-4](./episode-ingest.md#datasets-incarnations-and-identity) allows a dataset to be deleted and made again under its ID, while `DATA-67` has Pixano choose every ID.

## Decision log

- 2026-11-24: first draft of the data model and database spec (`DATA-1` to `DATA-53`), recording current rules verified against the code and target rules for production-grade, large-scale storage prioritizing lossless support for LeRobot v3.0, 123D (`py123d`), COCO, and Pixano JSONL v2 ([#874](https://github.com/pixano/pixano/pull/874)).
- 2026-11-26: split and annotation review status can be selected independently when reading a pinned snapshot (DATA-38) ([#876](https://github.com/pixano/pixano/pull/876)).
- 2026-11-30: layout version `4` stores a `Video` window's real end, or `null`, instead of `-1.0` (DATA-13, DATA-51); the snapshot layout moves to version `5` (DATA-33) ([#879](https://github.com/pixano/pixano/pull/879)).
- 2026-12-02: moved to `specs/architecture/`. Its links to the ARCH spec follow that spec's new name, `overview.md`. No rule changes ([#884](https://github.com/pixano/pixano/pull/884)).
- 2026-12-02: a job writes annotations and entities under identifiers derived from the job and its work, and only adds rows, never updating or deleting one (DATA-15, target, now scoped to annotations and entities); this reverses the decision of 2026-10-20 that a rerun of the same model replaces its own unreviewed rows. Every dataset holds, empty until something fills it, the Lance table of every canonical annotation family, `entities`, `entity_dynamic_states` and the two statistics tables, created by the import and by `pixano-api` at its startup, never by a job or a request (DATA-54, target, a teammate's proposal); DATA-42 and DATA-46 say so. The words say which kind of table is meant, and the on-disk layout puts `statistic_definitions.lance` in the library's `.pixano/` folder ([#878](https://github.com/pixano/pixano/pull/878)).
- 2026-12-04: the Lance table `processed_keys` lists what each job processed (DATA-55, target), and joins the tables every dataset holds (DATA-54, target). Chosen by @vmulet-benzo so that a job does not run the same request twice ([JOB-161](./jobs.md#writing-into-a-dataset)), and for @jrabary to approve ([#878](https://github.com/pixano/pixano/pull/878)).
- 2026-12-07: the Lance table `processed_keys` goes (DATA-55 removed), and with it its place in the list of DATA-54: the worker keeps what a job processed in PostgreSQL, with the history of its runs, under the dataset's identifier and creation date ([JOB-163](./jobs.md#the-history-of-the-runs), target), so that a dataset made from an export, or made again under the same identifier, still starts with nothing processed. The words say that PostgreSQL holds that history once JOB-163 is reached, and the open question on `provenance_runs` asks whether a dataset copies it. Decided by @vmulet-benzo, for @jrabary to approve ([#878](https://github.com/pixano/pixano/pull/878)).
- 2026-12-16: a value image, one number per pixel that a screen cannot show as it is, is stored as its file, `.npy` included (DATA-59, target). Its previews are painted in gray on an automatic range, the same for a person, a thumbnail and a model (DATA-60 and DATA-61, targets). Decided by @vmulet-benzo: Pixano keeps the values, and turns them into colors only to show them. Proposed here, for @jrabary to approve: the automatic range and its cuts at 1 % and 99 %, and the gray of the previews ([#919](https://github.com/pixano/pixano/pull/919)).
- 2026-12-17: the review of [#919](https://github.com/pixano/pixano/pull/919) asked how Pixano knows the range of a view before it opens the first image. A logical view may now declare its pixel values, with the fields that the review gives (DATA-62, target), and the Snapshot Manifest records them (DATA-36 amended). A range chosen by a person or for a job comes first, then the declared one, then the automatic one, which leaves out the pixels that hold no value (DATA-63, target; DATA-60 and DATA-61 amended). Proposed here, for @jrabary to approve: a declaration does not change once its dataset is made, and an open question asks about it; a number outside the valid range holds no value, as an invalid one; a gray image of 8 bits is a value image in a view that declares its type; a file that contradicts the declared type or the recorded size is refused, or shown without the declaration (DATA-64, target); a `.npy` left unread at a remote URI has the size that its source gives, or none (DATA-59 amended).
- 2026-12-18: decided in the review of [#919](https://github.com/pixano/pixano/pull/919): whoever imports a dataset declares the pixel values of its views, and nothing gives a view pixel values or changes them once the dataset exists: a dataset that lacks them, or whose pixel values are wrong, is imported again (DATA-62 amended). The open question on it is closed.
- 2026-12-19: decided by @jrabary in the second review of [#919](https://github.com/pixano/pixano/pull/919): until a spec PR declares the layout of a dataset stable, a release opens, writes and migrates only the datasets of its own `spec_version`, and refuses the others, which are imported again (DATA-65, target), since a release that knows no pixel values drops them from `info.json` when it keeps a bookmark. DATA-52 and DATA-53 wait for that day, and DATA-33 sends to them. Pixel values come with layout version 5, which every dataset of that release takes (DATA-62 amended), and the snapshot layout moves to version 6. The numbers of the pixel values and of the ranges keep their exact value, a whole number beyond 2⁵³ − 1 written in JSON as a string (DATA-66, target), and a constant image at the largest finite 64-bit floating-point number takes a finite range (DATA-60 amended). An open question asks whether the library lists a dataset of another layout version.
- 2026-12-22: decided by @jrabary: the catalogue comes before the rest of the target, in the production database, on PostgreSQL or SQLite, which [`overview.md`](./overview.md#decision-log) defines the same day. DATA-32, DATA-33, DATA-35, DATA-36, DATA-39 and DATA-40 name it where they named PostgreSQL, and a writer that is not a worker takes its lease and commits through the SQL layer, where every writer went through `pixano-api` (DATA-35, DATA-39 and DATA-53 amended). The snapshot layout is version `6`, as the line of 2026-12-19 says (DATA-33 amended). Decided by @jrabary too: a dataset is in the library as soon as it is created, even empty, with no status that makes anyone wait (DATA-32 amended), and an import that creates one adds its records as they come, so that people work on the first while the last is still copied (DATA-69, new). Asked by the review: each commit of such an import records its cursor in the same transaction, so that a resume never brings back what a person deleted, and never writes twice (DATA-71, new), work that spans several commits stays bound to one incarnation, which whatever detects a replacement compares, since the ID is kept (DATA-35 and DATA-67), a commit never takes in what an uncommitted write left, and an `overwrite` is refused when what it set out to replace was replaced meanwhile (DATA-35 amended). Proposed here, for @jrabary to approve: a folder that the catalogue does not name is not a dataset of the library (DATA-32 amended); Pixano chooses the ID of a dataset, which keeps it for life, an `overwrite` starts a new incarnation of it in a folder of its own, and its name is a label, unique in the library and held from its creation (DATA-67, new); a commit marker, written after the transaction, tells a program that reads the storage alone which manifests are snapshots (DATA-68, new; DATA-36 amended); an `overwrite` publishes by that commit once it is whole, never by a rename, the commit checks the incarnation, and the folder that a build or a replacement leaves is deleted only when nothing needs it (DATA-70, new; DATA-35 amended); a read writes to no SQLite table, which leaves a production database on SQLite free to record a read (DATA-42 amended). The spec now covers the tables of the catalogue, the snapshots and the write leases in `src/pixano/db/`. Six open questions follow: what a person learns of a folder that the catalogue does not name, what the current snapshot says of later edits, what the storage alone tells of the current snapshot and of the current incarnation, what becomes of a manifest that a crash left, what tells that a build is dead, and what becomes of a deleted dataset ([#926](https://github.com/pixano/pixano/pull/926)).
