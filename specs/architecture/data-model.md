# Data model and database

**Status:** Draft
**Owner:** @jrabary
**Last agreed change:** 2026-12-30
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

- A **Lance table** is one LanceDB table, stored as a `<name>.lance` directory. A dataset's Lance tables live in its `db/`: its canonical tables and the table of each embedding space. Until [JOB-131](./jobs.md#the-statistics-kind) (target) is reached, the library holds one Lance table of its own, `statistic_definitions`, in its `.pixano/` folder. A **PostgreSQL table** (today the job queue's, in the PostgreSQL schema `pixano_jobs`, and, once [JOB-163](./jobs.md#the-history-of-the-runs) (target) is reached, the history of the worker's runs, in `pixano_history`), a **SQLite table** (the import and export job store's, `<data_dir>/.pixano/jobs.sqlite`) and the **production database** (the one SQL database of the control plane, on PostgreSQL or SQLite) are as [`overview.md`](./overview.md#purpose-and-concepts) defines them, and no dataset keeps its rows in any of them. In this spec, "table" alone means a Lance table.
- A **canonical table** is the Lance table of one schema family, under the physical name `src/pixano/schemas/table_names.py` gives it (`DATA-2`): `records`, a view table such as `images`, `timeseries`, `entities`, `entity_dynamic_states`, an annotation table such as `bboxes`, or a statistics table. Every table of a dataset is canonical but the per-model embedding tables (`embeddings_<space_id>`).
- A **record** is the logical unit of a dataset (`Record`, table `records`): one image (COCO), one robot episode (LeRobot v3), one driving log or scene (123D), or one multimodal item (Pixano JSONL).
- A **record component** is a row attached to a record by `record_id` (`RecordComponent`): a view, entity, dynamic state, annotation, time-series chunk, embedding, or statistic.
- A **view** is a visual, textual, document, or 3D sensor observation belonging to a record (`View`): `Image`, `CalibratedImage`, `SequenceFrame`, `Video`, `PointCloud`, `CalibratedPointCloud`, `PointCloudFrame`, `Text`, or `PDF`. Multiple logical views of the same family (such as six cameras) share one physical table and are separated by `logical_name`.
- A **value image** is an `Image`, a `CalibratedImage` or a `SequenceFrame` whose pixels are numbers to read, not colors to show, one number per pixel: a `.npy` array, or a PNG or a TIFF of one channel whose numbers are whole numbers of more than 8 bits or floating-point numbers. A gray PNG or TIFF of 8 bits is one too in a view that declares that type (`DATA-62`). A depth, a temperature or a scanner's intensity makes one. Any other image is an **ordinary image**, and one logical view can hold both.
- The **pixel values** of a logical view (`pixel_values`, `PixelValueSpec`) are what the view declares of the numbers of its value images, so that they are known before any of these images is opened (`DATA-62`): their type, what they measure, their conversion into a unit, which of them are valid, and the range to show them on.
- A pixel of a value image **holds no value** when it is NaN, when its number is one of the invalid values that its view declares, or when its number is outside the valid range that its view declares. The number of any other pixel is a **valid value**.
- The **range** of a value image is a minimum and a maximum, two finite numbers, the minimum below the maximum: the values between the two are told apart, and a value outside them reads as the nearer one. Its **effective range** is the one on which a person or a model reads it (`DATA-63`).
- A **video** is a view made of images in time: the `SequenceFrame` rows of one logical view of a record, or one `Video` row, whose images are in an MP4. What the rules say of the images of a video, here and in the other specs, holds for the `PointCloudFrame` rows of a view too.
- An **entity** is a real-world object or agent tracked across views and frames of a record (`Entity`, table `entities`), optionally with time-varying attributes in `EntityDynamicState` (`entity_dynamic_states`).
- An **attribute** is a field that one dataset adds to a schema of Pixano, such as the category of its entities (`DATA-7`, `DATA-80`).
- An **entity annotation** is a label or geometry attached to an entity (`EntityAnnotation`: `BBox`, `BBox3D`, `CompressedRLE`, `KeyPoints`, `KeyPoints3D`, `MultiPath`, `Classification`, `Relation`, `TextSpan`, `Tracklet`, and in target `Event`). An **entity group annotation** attaches to zero or more entities (`EntityGroupAnnotation`: `Message`).
- A **sensor calibration** is the static intrinsic projection model and `float64` SE(3) mounting transform of a sensor in a record (`sensor_calibrations`, target).
- A **map element** is a vector HD map primitive (lane, crosswalk, intersection, road edge, etc.) stored once per map in Well-Known Binary (`map_elements`, target) and referenced by records via `map_id`.
- A **provenance run** is one automated execution (job, model, checkpoint, parameters, actor) recorded once (`provenance_runs`, target) and referenced by `run_id` from the rows it wrote.
- An **embedding space** is one model and checkpoint's vector table (`embeddings_<space_id>`) with its dimension, distance metric, and vector index.
- A **computed statistic** is a derived numeric column per record (`record_statistics`) or per entity (`entity_statistics`), recomputable from the dataset and excluded from exports.
- **Normalization stats** are dataset-wide per-channel summary tensors (`mean`, `std`, `min`, `max`, quantiles, counts — such as LeRobot v3 `meta/stats.json`) kept in the description of the dataset, for training loaders (`DATA-29`).
- A **storage root** is a named, explicitly configured POSIX or S3-compatible root (`StorageRoot`) with its URI, credentials reference, and read-only flag.
- The **catalogue** is the part of the production database that says which datasets exist, what each one is and which of its snapshots is current (`DATA-32`).
- The **description** of a dataset is what the catalogue holds of it beside its name: its views, the schemas of its tables, its embedding spaces, its computed statistics and the like (`DATA-33`).
- The **trash** is the deleted datasets whose files Pixano still keeps (`DATA-77`). It is a state of their rows in the catalogue, not a folder.
- A **snapshot** is one committed state of a dataset, which never changes: a row of the catalogue that names the version of every table, and the description that the dataset had (`DATA-34`).
- A **published release** is a snapshot that a person froze under a name, to train on it or to share it (`DATA-37`).
- A **manifest** is the JSON file that describes a published release, beside its tables, for a program that cannot reach the production database (`DATA-36`). A live dataset has none.
- A **write lease** is a time-bounded exclusive right to commit mutations to one dataset, issued by the control plane, in the production database, with a strictly monotonic **fencing token**.
- The **layout version** of a dataset (`spec_version`) is one whole number that says how the dataset is stored (`DATA-51`). It is `6` today.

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

**DATA-54 (target).** Every dataset MUST hold, from its creation, and empty when nothing fills it, the canonical Lance table of every annotation family — today `bboxes`, `bbox3ds`, `masks`, `keypoints`, `classifications`, `relations`, `tracklets`, `messages`, `multi_paths` and `text_spans` — and `entities`, `entity_dynamic_states`, `record_statistics` and `entity_statistics` (`DATA-2`). `Dataset.create` MUST create them all, each declared in its slot of the description, whatever the schema of an import declares ([IO-106](./import-export.md#the-import-spec), target). A slot that the dataset gives no schema of its own MUST take its family's base schema. The startup of `pixano-api` MUST NOT add one of these tables to a dataset that exists. Once `DATA-65` (target) refuses the datasets at version `4`, some of which were made without these tables, a job ([JOB-162](./jobs.md#writing-into-a-dataset), target) and a request ([API-21](./rest-api.md#resources)) MUST NOT either. A family added later (`keypoints3d` with `DATA-4`, `events` with `DATA-20`) joins the list with a new layout version (`DATA-51`). The view tables and `timeseries`, whose schema comes from the source, the tables of the embedding spaces, whose width comes from the model (`DATA-43`), and `pdfs` are not in the list. A dataset of images that a person makes empty ([API-96](./rest-api.md#the-datasets), target) MUST hold its `images` table from its creation too, since its view is known then.

_Why:_ Pixano knows every table that it can hold. Created once, empty, they make every dataset ready for a person's annotation and for every job, and no code has to ask whether a table is there. An empty Lance table costs about 1.1 ms to create and 8 KiB on a local SSD.

_Today:_ `Dataset.create` creates them all (`src/pixano/datasets/dataset.py`). A request on an annotation or an entity (`BaseService.resolve_table`, `src/pixano/api/service.py`) and the segmentation, tracking and statistics jobs (`JobWriter`, `packages/pixano-worker/src/pixano_worker/writer.py`) still create one that an older dataset lacks.

**DATA-80 (target).** A person MAY give the entities of a dataset an attribute when they make the dataset ([API-96](./rest-api.md#the-datasets), target), or at any time after ([API-103](./rest-api.md#the-datasets), target). None is required. Such an attribute MUST be a column of the `entities` table that may be null, declared in the entity schema of the description (`DATA-7`). It holds a text, a whole number, a decimal number or a yes-or-no, or a list of one of them. An entity that nobody gave a value MUST hold `null`, the entities that were there before the attribute included, and never an empty text, 0 or `false` (`DATA-13`, target).

The name of an attribute MUST be 1 to 63 lower-case ASCII letters, digits and underscores, a letter first, as the column of a statistic is (`DATA-45`). It MUST NOT be the name of a field that the entities of the dataset already have, nor one that Pixano keeps for itself: any name that the class `Entity` already has, whether a field, a method or a setting, such as `record_id`, `copy` or `model_config`; and any column that a rule of this spec gives the entities, a target one included: `run_id` (`DATA-16`, target), `created_at`, `updated_at` and `created_by` (`DATA-17`, target).

Adding an attribute to a dataset that exists MUST be one commit of `DATA-35`: the column and its declaration appear together, and nothing else of the dataset changes. Until `DATA-35` (target) is reached, the column MUST be written before its declaration. A column that a crash left without a declaration MUST NOT be read, and its name is not in use: adding the attribute again MUST finish the work, even with another type.

_Why:_ nobody knows on the first day all that a dataset has to say of its objects. A person adds what is missing, and loses nothing. A 0 or a `false` that nobody entered reads as an answer, where `null` says that the question is still open. Names of one plain form need no quotes in a filter, and no two of them differ by their case alone.

_Today:_ only the import that makes a dataset declares attributes, and one with no value takes `""`, 0, 0.0, `false` or `[]` (`_attr_field`, `src/pixano/datasets/io/spec.py`). The detection job alone adds one to a dataset that exists: a text field, written before its declaration, that holds `""` for the entities already there (`Dataset.ensure_entity_text_field`, `src/pixano/datasets/dataset.py`). What looks for the text field that names an entity does not see one that may be null (`label_field_of`, `src/pixano/schemas/entities/entity.py`).

### Schemas, types, timestamps and serialization

**DATA-7.** Custom dataset schemas MUST subclass a canonical Pixano base class in `CANONICAL_SCHEMA_MAP`. A serialized schema diff MUST name its canonical `base` and declare a subclass `name` whenever custom `fields` are present; nameless payloads with custom fields MUST be rejected rather than silently dropped.

_Why:_ datasets extend records, entities, and annotations with domain attributes; failing loud on malformed schema manifests prevents silent data loss when opening a dataset.

**DATA-8 (target).** Every schema validator MUST reject structurally invalid geometries cleanly — including invalid `CompressedRLE.size` or non-empty `counts` on zero-sized masks — while permitting signed metric 3D coordinates (negative `x`, `y`, `z`) on 3D schemas (`KeyPoints3D`, `BBox3D`).

_Why:_ metric LiDAR and robot coordinate frames are centered at the ego or base frame, so half of valid 3D points have negative coordinates; silent validator bugs corrupt datasets at ingest.

_Today:_ `CompressedRLE._validate_fields` chains its invalid-size checks with `and` instead of `or`, letting invalid sizes pass (`src/pixano/schemas/annotations/compressed_rle.py`); `KeyPoints3D._validate_fields` forbids negative coordinates (`src/pixano/schemas/annotations/keypoints.py`); and `BBox3D.get_3dbbox_corners` ignores `format="xyzxyz"` (`src/pixano/schemas/annotations/bbox.py`).

**DATA-9 (target).** The schema of each Lance table, in the catalogue (`DATA-33`) and in the manifest of a published release (`DATA-36`), MUST hold the canonical Arrow schema beside Pixano's own metadata, so that exact numeric bit widths (`int32`, `int64`, `float32`, `float64`), nullability (`Optional`), `Literal` constraints, `tuple`/`struct` types, `default_factory` defaults, and Arrow extension types (`lance.blob.v2`) round-trip without loss.

_Why:_ long-lived physical AI datasets depend on exact precision and Arrow extension metadata; losing types on reload breaks schema evolution and direct Arrow/Lance readers.

_Today:_ `src/pixano/datasets/dataset_schema.py` writes a Python-type diff dict into `info.json` (`_MANIFEST_TYPES`) that rejects `Optional`/`Union`/`dict`/`Enum`, fails to round-trip `default_factory` or static `datetime` defaults, erases `Literal` to `str` and `tuple` to `list`, and collapses scalar bit widths.

**DATA-10 (target).** Every audit and lifecycle timestamp (`created_at`, `updated_at`, `reviewed_at`, manifest timestamps) MUST be stored in UTC (`timestamp[us, tz=UTC]` in Arrow, RFC 3339 `Z` in JSON). Naive local timestamps MUST NOT be written.

_Why:_ multi-region clusters, distributed workers, and laptop-to-cloud workflows produce out-of-order and ambiguous timelines when processes stamp naive local wall-clock times.

_Today:_ `Record.created_at` and `Record.updated_at` default to naive local `datetime.now`, and `Dataset` write helpers stamp naive `datetime.now()`, while `DatasetInfo.creation_date` writes UTC ISO-8601 (`src/pixano/schemas/records.py`, `src/pixano/datasets/dataset.py`, `src/pixano/datasets/dataset_info.py`).

**DATA-11 (target).** Every sensor, frame, video window, sweep, trajectory, and event timestamp MUST be stored as signed 64-bit integer nanoseconds (`int64`, named `timestamp_ns`, with optional `end_timestamp_ns` for LiDAR sweeps; `start_timestamp_ns` and `end_timestamp_ns` for an interval; `timestamps_ns` for the samples of a chunk, `DATA-26`, and for the images of a `Video`, `DATA-76`; `from_timestamp_ns` and `to_timestamp_ns` for a video window, `DATA-76`). It MUST keep its exact value wherever it goes, as the numbers of `DATA-66` do: in JSON, beyond 2⁵³ − 1, it is a string of its digits. The rows of the views and of the time series that hold one MUST name its `clock_domain` (`utc_epoch`, `monotonic`, or `episode_relative`), and all those of one record MUST name the same: `episode_relative` when the record holds a `Video`. That of a `Video` row is the clock of the times of its images, not of the bounds of its window. An annotation, a dynamic state and an embedding have no such column: their times are in the clock domain of their record's views.

_Why:_ `int64` nanoseconds are an exact, lossless superset of 123D's `timestamp_us` (microseconds) and LeRobot v3's episode timestamps, avoiding float64 sub-microsecond rounding errors on Unix epoch timestamps and enabling hardware-accurate cross-sensor alignment. With one clock in a record, a time means the same moment for each of its cameras and signals, and an annotation that spans several views needs no clock of its own. A browser reads a number of JSON as a 64-bit floating-point one, which moves a time of 2026 in `utc_epoch` by up to 128 ns.

_Today:_ `SequenceFrame`, `PointCloudFrame`, `Video`, `Tracklet`, and `TimeSeries` store timestamps as `float` seconds without a clock domain (`src/pixano/schemas/views/`, `src/pixano/schemas/annotations/tracklet.py`, `src/pixano/schemas/timeseries.py`).

**DATA-12 (target).** Variable-length binary and text columns that can exceed 2 GiB across a table or Arrow batch (`View.preview`, `CompressedRLE.counts`, `Text.content`, `Message.content`, `map_elements.geometry_wkb`) MUST use 64-bit Arrow types (`large_binary`, `large_utf8`).

_Why:_ 32-bit Arrow `binary` and `string` arrays overflow at 2 GiB per array chunk, crashing reads and compactions at million-row scale.

_Today:_ `Dataset._override_blob_columns_schema` upgrades only `raw_bytes` and `blob` to `pa.large_binary()`; `View.preview`, `CompressedRLE.counts`, `Text.content`, and `Message.content` remain 32-bit `pa.binary()` or `pa.string()` (`src/pixano/datasets/dataset.py`).

**DATA-13 (target).** Optional scalar fields, absent foreign keys, unset model scores, and unknown bounds MUST be represented as native Arrow `null` values rather than magic sentinels (`""`, `-1`, `-1.0`, or `.none()` placeholder rows). In particular, a `Video` window's end (`to_timestamp_ns`) MUST store the real end timestamp, for an MP4 at a URI too (`DATA-23`), never `null` or `-1`.

_Why:_ sentinel values distort numeric aggregations and histograms (such as `confidence = -1.0`), break window arithmetic (`to_timestamp - from_timestamp`), bloat SQL filters, and force every reader, importer, and training loader to remember custom sentinel conventions.

_Today:_ schemas encode absent or open-ended values as `""`, `-1`, and `-1.0` (`src/pixano/schemas/annotations/bbox.py`, `src/pixano/schemas/annotations/per_frame_annotation.py`, `src/pixano/schemas/annotations/tracklet.py`, `src/pixano/schemas/timeseries.py`), and several annotation classes expose `.none()` placeholder factories. A `Video` window's end is never `-1`, but it is in float seconds (`to_timestamp`, `DATA-11`), and `null` for an MP4 at a URI whose source gives no end (`src/pixano/schemas/views/video.py`).

**DATA-73 (target).** Every image of a video MUST have a time and a number. Its time MUST be the one that its source gives, else its number ÷ the fps, to the nearest nanosecond. A source that gives neither MUST be refused ([IO-148](./import-export.md#pixano-jsonl-v2), target). For a `Video`, the source is its file, and `DATA-76` says what stands in for the times that it lacks. The number of a `SequenceFrame` is its `frame_index`. The times of the images of a video MUST strictly increase with their numbers.

_Why:_ a time means the same moment for every camera and every signal, and a number means something inside one video only. Two images at one time could not be told apart by it.

_Today:_ the time of a `SequenceFrame` is in float seconds, and 0 for every image of a source that gives neither times nor fps (IO-148).

**DATA-76 (target).** The time of an image in the file of a `Video` MUST be the one at which the file shows it (its presentation time, the edit list applied). In a file that gives no such times, as an AVI, and stores its images in the order in which it shows them, it MUST be the place of the image in the whole file, counted from 0, ÷ the frame rate that the file declares, to the nearest nanosecond. A file whose times, or whose order of images, cannot be known without decoding it, such as an AVI with B-frames, MUST be refused ([IO-149](./import-export.md#pixano-jsonl-v2), target). The time of an image of the `Video` MUST be its time in the file, less the start of the window, `from_timestamp_ns`. The images MUST be numbered from 0 at the first one of the window, in the order of their times, never from the start of the file. The bounds of the window are times of the file. An image less than 1 ms before a bound MUST count as on it: at the start it is in the window, at the time 0, and at the end it is out. A window that holds no image MUST be refused. Whoever writes the `Video` row MUST read these times in the file, embedded or at its URI. When number ÷ `fps` gives each of them to 1 µs, it is the time, and the column `timestamps_ns` MUST be `null`. Else `timestamps_ns` MUST hold the time of each image, in order. Everything else MUST take the times from the row, and MUST NOT open the file for them.

_Why:_ the times of the file stay right when a camera skipped images, where number ÷ fps does not. The index of an MP4 gives them without its images, and a file at a URI never changes (`DATA-22`), so one reading is enough: an annotation on a remote MP4 is then as simple to save as on an embedded one. In a regular file, `fps` says it all. Several episodes can share one file, each with its window. A bound that was rounded on its way, to the microsecond or to 32 bits, would otherwise lose the first image of an episode, or take in the first one of the next. 1 ms is more than such a rounding, and less than the gap between two images of a camera below 1000 images per second. The place that stands in for a time is the one in the file, not in the window: at 25 images per second, a window that starts at 500 ms opens on the image at 520 ms, whose time is 20 ms and whose number is 0. With B-frames, a file stores an image before others that it shows first: the packet 25 can be the image 27, and a time or a keyframe taken from the order of the packets would be on the wrong image.

_Today:_ the time of an image is said to be the start of the window + number ÷ fps (`src/pixano/schemas/views/video.py`), and nothing reads the times of the file.

**DATA-74 (target).** The image of a time MUST be the one whose time is the nearest, never the last one before it. Of two images at the same distance, it MUST be the earlier one. A time before the first image, or after the last one, MUST take that image when it is at most the mean gap between two images away, (last time − first time) ÷ (number of images − 1), and none beyond. The only image of a video MUST be taken by its own time alone. This MUST hold wherever a time finds an image, in Python as in the app.

_Why:_ times are whole nanoseconds, so a time can fall just before the image that it names. Over one hour at 30 images per second, "the last one before" gives the wrong image for 33 % of the times when they are rounded, and for 67 % when they are cut. "The nearest" gives none. At equal distance either would do, and everybody must take the same. Once a camera stopped, its last image does not show what happens afterwards. The mean gap changes little when the camera stalled beside its first or its last image, where the gap next to that image could be seconds long.

_Today:_ rows are matched by image number. Only the frame extraction of the LeRobot importer finds an image by its time, by rounding time × fps ([IO-46](./import-export.md#lerobot)).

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

**DATA-17 (target).** Entities and annotations MUST carry UTC audit attribution (`created_at`, `updated_at`, `created_by`, and for reviewable annotations `reviewed_by` and `reviewed_at`), and `EntityAnnotation` MUST enforce consistency between `source_type` and `review_status` inside the schema validator ([ARCH-18](./overview.md#data-plane)). The REST API and the Python API MUST set the `created_at` of each entity, annotation and record that they create, whatever the caller sends, and every update MUST keep it: a row created again under the id of a deleted one has a `created_at` of its own.

_Why:_ safety-critical robotics and autonomous driving audits require tracing every accepted label back to who produced or approved it and when, regardless of whether the write came from the API, a worker, or the SDK. `created_at` also tells an entity that was edited from another one that took its id, which a job must not take for the first ([JOB-85](./jobs.md#writing-into-a-dataset), target).

_Today:_ only `Record` has `created_at` and `updated_at`; entities, views, and annotations have no timestamps or actor/reviewer fields, and `source_type` vs `review_status` validation lives only in `src/pixano/api/review.py`.

**DATA-75 (target).** Every annotation of a video MUST store the time of its image (`DATA-73`), in the columns below, beside its number. Pixano MUST fill it in, whoever writes the annotation: a person, an import, a job or a client of the API. Only the span of a relation or of an event comes from its writer.

| Rows | On a video |
| --- | --- |
| `BBox`, `BBox3D`, `CompressedRLE`, `KeyPoints`, `KeyPoints3D`, `MultiPath` | `timestamp_ns`, beside `frame_index` |
| `EntityDynamicState`, and the `Embedding` of an image of a video | `timestamp_ns`, beside `frame_index` |
| `Tracklet` | `start_timestamp_ns` and `end_timestamp_ns`, the times of its first and of its last image, beside `start_timestep` and `end_timestep` |
| `Relation`, `Event` | `start_timestamp_ns` and `end_timestamp_ns` (`DATA-20`), and no number |
| `Classification`, `TextSpan`, `Message` | no time |

On a still image, a still point cloud, a text or a PDF, these columns MUST be `null` (`DATA-13`). An image in an MP4 has no row: `view_id` names the `Video` row, and `frame_id` is `null`.

_Why:_ no row stands for one image of an MP4, so an annotation has only the time to say which moment it is about, to the other cameras and to the robot's signals. Filled in by Pixano, it is the time of the image, never the guess of a client. A dynamic state describes an entity on one image, as a box does, and a search that finds an image must say which.

_Today:_ the per-image kinds and `EntityDynamicState` store `frame_id` and `frame_index`, and no time (`src/pixano/schemas/annotations/per_frame_annotation.py`). An `Embedding` has neither a time nor a number. A `Tracklet` stores the float seconds that its writer gives, and the legacy app writes image numbers there (`ui/apps/pixano/src/components/workspace/SaveShape/SaveShapeForm.svelte`).

**DATA-18 (target).** `BBox3D` MUST store 3D geometry in `float64` SE(3) (center `(x, y, z)`, extents `(length, width, height)`, orientation), optional 3D linear velocity `(vx, vy, vz)`, `timestamp_ns` (`DATA-75`), and explicit `frame_id` (`ego`, `world`, or sensor frame), a coordinate frame and not an image ([open question](#open-questions)).

_Why:_ `float32` loses ~0.5 m of precision at UTM/global map coordinates and degrades rotation orthogonality, and 123D (`BoxDetectionsSE3`) requires 3D velocities and timestamps for tracking and motion forecasting.

_Today:_ `BBox3D` stores `coords: Vector(6)` and `rotation: Vector(9)` in `float32`, carries no velocity and no `timestamp_ns`, has as `frame_id` the row of its image (`PerFrameAnnotation`) and no coordinate frame, and `get_3dbbox_corners()` ignores `format="xyzxyz"` (`src/pixano/schemas/annotations/bbox.py`).

**DATA-19.** Binary relations between annotations MUST be stored in the canonical `relations` table using `Relation` (`predicate`, `subject_id`, `object_id`) (`src/pixano/schemas/annotations/relation.py`, `src/pixano/schemas/table_names.py`).

_Why:_ relations are an existing canonical annotation family with a dedicated table and REST resource.

**DATA-20 (target).** `Relation` MUST carry explicit endpoint kinds (`subject_kind`, `object_kind`), on a video a temporal span (`start_timestamp_ns`, `end_timestamp_ns`, `DATA-75`), the whole video for a relation that always holds, and optional `confidence`. Pixano MUST provide a first-class `Event` annotation schema (`events` table) representing multi-participant temporal intervals `[start_timestamp_ns, end_timestamp_ns]` and hierarchical sub-events (`parent_event_id`) across robotics episodes and driving logs.

_Why:_ endpoint kinds remove ambiguity between annotation, entity, and tracklet IDs; temporal spans and multi-participant events are essential for segmenting robot skills, contact phases, failures, and driving interventions (`PIX-66`).

_Today:_ `Relation` has no endpoint-kind fields, temporal span, or confidence (`src/pixano/schemas/annotations/relation.py`), and no `Event` schema or `events` table exists.

### Physical AI multimodal data, calibration, maps and media

**DATA-21.** Every `View` row MUST hold either an external reference (`uri`) or embedded bytes (`raw_bytes`), never both non-empty at once (`View._check_uri_or_raw_bytes`, `src/pixano/schemas/views/view.py`). Media payloads MUST live directly on the view tables — Pixano MUST NOT introduce a separate media-blob indirection table.

_Why:_ mutually exclusive `uri` and `raw_bytes` prevent split sources of truth on one view, and storing blobs directly on `videos`, `images`, and `point_clouds` avoids an extra join on every media read.

**DATA-22 (target).** Media stored inside a dataset in `View.raw_bytes` MUST use Lance Format v2.2 Blob v2 encoding (`lance.blob.v2`) — whose internal inline, packed, and dedicated `.blob` files are managed inside the Lance table itself — with lazy byte-range reads (`take_blobs` / `fetch_blob_ranges`), so metadata scans and table compactions never rewrite media payloads ([ARCH-12](./overview.md#data-plane)). A dataset MAY refer to external media via `View.uri`, which MUST be an immutable `https://` or `s3://` URI — never a local or POSIX filesystem path, never a `StorageRoot`-relative path, and never a path translated through `PIXANO_MEDIA_ROOT` or `PIXANO_INFERENCE_MEDIA_ROOT`.

_Why:_ inline `large_binary` forces compaction to copy gigabytes of untouched media, and path translation breaks whenever API, worker, and inference run on different hosts.

_Today:_ `raw_bytes` is stored as plain inline `pa.large_binary()` (`src/pixano/datasets/dataset.py`); compaction rewrites embedded media; and the worker translates local media paths between `PIXANO_MEDIA_ROOT` and `PIXANO_INFERENCE_MEDIA_ROOT` (`packages/pixano-worker/src/pixano_worker/config.py`, `docs/specs/backend-processing.md` §13).

**DATA-23 (target).** The source MUST decide how its images in time are kept. A video file MUST be kept as a video, in the `videos` table. Images that follow each other, each in its own file, MUST be kept in `sequence_frames`, which MUST hold nothing else. A video MUST NOT be cut into images. The row of a video MUST hold either its bytes, in `Video.raw_bytes` (Lance Blob v2), as its source gave them or cut out of a file of several episodes without re-encoding ([IO-49](./import-export.md#lerobot), target), or the immutable URI of its file, in `Video.uri`. In both cases it MUST carry its window `[from_timestamp_ns, to_timestamp_ns)` (times of the file, `DATA-76`, with the real end timestamp, never `null` or `-1`, per `DATA-13`), `codec`, `width`, `height`, `fps`, and the `duration` and `num_frames` of the window ([ARCH-12](./overview.md#data-plane), [ARCH-16](./overview.md#data-plane)). Random frame access and HTTP `206 Partial Content` playback MUST read byte ranges directly from `videos` ([API-104](./rest-api.md#views-and-media), target). Nothing encodes a stored video again, except to make a playback copy beside it (`DATA-82`).

_Why:_ exploding 10,000 30-second 30 fps videos into `SequenceFrame` JPEGs inflates storage by ~20–100x and creates 9 million rows; storing the videos directly in `videos` with Lance Blob v2 preserves compact storage and frame seeking for both browsing and training. Nobody has to know how Pixano stores a video to import one.

_Today:_ media-only folders, GUI `unlabeled_videos`, and `LeRobotImporter` default to `frames="extract"`, decoding every frame into JPEG rows in `sequence_frames` (`src/pixano/datasets/io/formats/lerobot/importer.py`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`, `src/pixano/api/routers/data_io.py`); in opt-in `frames="reference"` + `embed` mode, `LeRobotImporter` duplicates the entire multi-episode MP4 shard into every episode row; no `/videos` HTTP Range route exists (`src/pixano/api/routers/views.py`); the row of an MP4 at a URI holds 0 as its size, and as its `fps`, its `duration` and its `num_frames` when the source does not give them (`_video_row`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`); and tracking jobs hard-require `sequence_frames` (`packages/pixano-worker/src/pixano_worker/kinds/tracking.py`). The import stops cutting videos into images once the app and the tracking job work on videos (PM-251), and a LeRobot import not before it keeps the time series of its episodes with them ([IO-155](./import-export.md#lerobot), target).

**DATA-81 (target).** Whoever writes a `Video` row MUST store in its column `keyframe_distance` (`int32`) the largest number of images from one keyframe to the next, or to the last image of the window, in the order in which they are shown, in the part of the file that shows the window. It MUST be read with the times of the images (`DATA-76`), in the index of the file or, when the index does not say it, in the packets of a local file ([IO-149](./import-export.md#pixano-jsonl-v2), target), and never by decoding. A video is **slow to seek** when this number is above the distance between the keyframes of a playback copy (`DATA-82`), and for no other reason. That distance is an [open question](#open-questions).

_Why:_ to show an image, a player decodes every image from the keyframe before it. This number is the most that it decodes for one image, on any machine. Kept in the row, it finds the slow videos of a dataset with one query, without opening a file. With one distance for both, a copy is never slow itself, and a video that seeks as well as a copy is left alone. A `moov` at the end of a file costs one more read when the video opens, not one at each jump.

_Today:_ nothing looks at the keyframes of a video.

**DATA-82 (target).** An embedded video that is slow to seek MAY have a **playback copy**: the same video, encoded again as an MP4 with close keyframes and its `moov` at the front, in the column `playback_bytes` of its row (Lance Blob v2, `null` without a copy). `raw_bytes` MUST keep the original. The copy MUST show the same images as the original, in the same number, each at the same time of the file to 1 µs: the window, the numbers and the times of the row hold for both, and the two are one medium ([JOB-85](./jobs.md#writing-into-a-dataset), target). The other columns describe the original, and an export MUST give the original. The commit that adds a copy MUST NOT write `raw_bytes` again. A write that changes `raw_bytes` MUST remove the copy. A video at a URI, or that a recorder delivered ([ING-11](./episode-ingest.md#what-an-episode-holds), target), MUST NOT have one.

_Why:_ an encoding loses quality that nothing gives back, so the original stays, where the import put it. With the same times, an annotation stays on its image. One row still says all of a video (`DATA-21`): deleting a record deletes both files, and what looks for a changed medium sees none. A person who keeps their videos at a URI asked Pixano not to hold them.

_Today:_ there is no such column, and nothing encodes a stored video again.

**DATA-84 (target).** An attribute that a dataset adds to its videos MUST NOT take a name that Pixano keeps for itself: any name that the class `Video` already has, whether a field, a method or a setting; any column that a rule of this spec gives a video, a target one included, such as `codec`, `timestamps_ns` (`DATA-76`), `keyframe_distance` (`DATA-81`) and `playback_bytes` (`DATA-82`); and `src`, which the API computes ([API-106](./rest-api.md#views-and-media), target). An import that declares one is refused ([IO-156](./import-export.md#the-import-spec), target).

_Why:_ one column, and one key of an answer, hold one value. A `src` of the person's would hide the address of the video, or be lost behind it.

_Today:_ a LeRobot import refuses only the names that the class `Video` has today, and takes `src`, `codec`, `timestamps_ns` and `playback_bytes` (`_validate_custom_attrs`, `src/pixano/datasets/io/formats/lerobot/importer.py`). A Pixano JSONL import checks no name: it takes `record_id` too, and a text attribute named `fps` replaces the frame rate of Pixano, on which the import then fails (`SchemaSpec.compile`, `src/pixano/datasets/io/spec.py`).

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

**DATA-62 (target).** A logical view of images or frames MAY declare its pixel values, once for the whole view, with the fields below and no other. They MUST be kept with the view in the dataset's description, in the row of the view in the catalogue (`DATA-33`), and not on a class, on a Lance table or on a row of one. They say what the numbers of the files are, and MUST NOT change these numbers. The import that makes the dataset gives them ([IO-144](./import-export.md#the-import-spec), target). Afterwards, a route, a command, a job or an import that adds to the dataset ([IO-126](./import-export.md#add-and-replace), target) MUST NOT give pixel values to a view that declares none, nor change those that a view declares. They come with layout version 7 (`DATA-51`): every dataset that a release of that version makes MUST be at version 7, whether its views declare pixel values or not, and one whose views declare none MUST work on automatic ranges (`DATA-63`). A dataset of an older version is imported again (`DATA-65`).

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

_Today:_ a view is a name, its place among the views and the table that holds it (`ViewRow`, `src/pixano/db/tables.py`). No column holds pixel values, and the layout version is `6`.

**DATA-63 (target).** The **effective range** of a value image MUST be the first of these three that exists: the range chosen for its view, by a person or for a job; the `default_display_range` that its view declares; an automatic range (`DATA-60`). A file of another type than the declared one (`DATA-64`) MUST take only the last. This order MUST hold wherever a value image is read: in the interface ([UI-97](./legacy-app.md#workspace-value-images), target), for a small picture (`DATA-61`), where nobody chooses, and by a model ([INF-37](./inference.md#value-images), [JOB-190](./jobs.md#the-job-kind-contract), targets).

_Why:_ a range chosen on purpose knows more than a default, and a default that comes from the sensor knows more than a guess from the pixels of one image.

_Today:_ a view has no range of its own. The interface starts a 16-bit image on 0 to 65535, and a model is given none.

**DATA-64 (target).** Whoever opens a value image MUST decode it by the type and the size that its file gives, whatever the dataset says of them, and MUST NOT apply the pixel values of its view to a file of another type than the declared one. When the type is not the declared one, or the size not the one that the dataset records, if it records one (0 × 0 is none), an import that reads the file MUST refuse it ([IO-145](./import-export.md#media-embed-or-uri), target), and the interface MUST show it and say so ([UI-108](./legacy-app.md#workspace-value-images), target). [INF-41](./inference.md#value-images) and [JOB-191](./jobs.md#media) (targets) say what a model server and a job do of it.

_Why:_ the ranges, the invalid values and the conversion are written for one type. A depth in meters, read as one in millimeters, would be wrong by a thousand and look right. A box is placed by the size of its image. An image left at a remote URI is not read at import ([IO-146](./import-export.md#media-embed-or-uri), target), so the difference may show only when somebody opens it.

_Today:_ a view declares no type (`DATA-62`), and neither an import nor the interface compares the size of a file with the one that the dataset records.

**DATA-66 (target).** The numbers of the pixel values of a view (`DATA-62`) and of a range (`DATA-63`) MUST keep their exact value wherever Pixano stores, sends or computes them: in the description of the dataset, in the manifest of a published release, in the routes, in the calls to a model server and in its answers, in the parameters and in the provenance of a job, and in the browser. A whole number MUST stay a whole number. In JSON, a whole number above 9007199254740991 (2⁵³ − 1), or below −9007199254740991, MUST be written as a string of its decimal digits, and every other number as a JSON number. A reader MUST read such a string as the whole number that it writes, never as a 64-bit floating-point number.

_Why:_ a view can hold whole numbers of 64 bits (`DATA-62`), and a 64-bit floating-point number, which a browser makes of every number of JSON, holds a whole number exactly only up to 2⁵³. Beyond it, two numbers can become one: in a `uint64` view, the invalid value 18446744073709551615 and the valid value 18446744073709551614 both read as 18446744073709551616, and so can the two ends of a range. The numbers of most views stay far below 2⁵³, and stay plain numbers.

_Today:_ no view declares pixel values, and no range is stored or sent (`DATA-62`, `DATA-63`). The legacy app reads every answer of the routes with `response.json()`, which keeps no whole number above 2⁵³ exact (`ui/apps/pixano/src/lib/api/apiClient.ts`).

**DATA-25 (target).** Sensor calibration MUST be stored once per `(record_id, sensor_id)` in `sensor_calibrations` (referenced by views via nullable `sensor_id`) using canonical **ISO 8855 FLU** body coordinates (`+x` forward, `+y` left, `+z` up), **RDF** camera optical coordinates (`+x` right, `+y` down, `+z` forward), **`float64` SE(3)** rigid transforms (`translation: float64[3]`, quaternion `[qw, qx, qy, qz]: float64[4]`) strictly directed **`child_to_parent`** (such as `sensor_to_ego`), and a discriminated `projection_model` (`pinhole`, `fisheye_mei`, `ftheta`, `kannala_brandt`, `equirectangular`, `depth`, `lidar`, `radar`) with typed distortion parameters ([ARCH-16](./overview.md#data-plane)).

_Why:_ autonomous driving datasets unified by 123D use multiple lens models (Pinhole, Fisheye MEI, F-Theta) in ISO 8855 FLU; normalizing calibration once per sensor eliminates per-frame duplication, fixes `float32` world-frame quantization errors, and removes the current inversion bug between docstrings and projection code.

_Today:_ `CalibratedImage` and `CalibratedPointCloud` duplicate calibration on every frame in `float32` `Vector(16)`, support only untyped pinhole distortion, and contradict their own docstrings — documenting `extrinsic_matrix` as `sensor -> world` while storing and projecting `world -> sensor` (`src/pixano/schemas/views/calibrated_image.py`, `calibrated_point_cloud.py`, `src/pixano/schemas/annotations/bbox.py`, `src/pixano/datasets/builders/folders/builder_3d.py`).

**DATA-26 (target).** Multi-rate robotics and vehicle time series (`timeseries` table) MUST be stored as time-chunked columnar segments keyed by `(id, record_id, stream_name, chunk_index, start_timestamp_ns, end_timestamp_ns, num_samples)` with `int64` `timestamps_ns`, arbitrary typed Arrow channel columns (`float64`, `float32`, `int64`, `bool`, fixed-size vectors, structs — including scalar `shape=[1]` channels), and per-channel metadata (`names`, `units`, `nominal_hz`, `frame_id`) in the description of the dataset (`DATA-33`) ([ARCH-16](./overview.md#data-plane)). This primitive MUST store LeRobot v3 telemetry (`observation.state`, `action`, `reward`, `done`, `success`, IMU/force) as well as 123D asynchronous streams (`ego_state_se3`, `traffic_light_states`, `route`, and 123D's optional `sync` keyframe tables) at their native rates without downsampling.

_Why:_ 10,000 60-second episodes at 1 kHz produce 600 million rows if stored one row per timestep, versus ~60k–600k chunk rows when time-chunked, while supporting asynchronous multi-rate sensors (100 Hz ego state, 20 Hz cameras, 10 Hz LiDAR) and scalar channels cleanly.

_Today:_ `timeseries` stores one row per `(record_id, frame_index)` with `float32`-only `Vector(dim)` columns (`src/pixano/schemas/timeseries.py`), silently drops scalar `shape=[1]` and 2D+ channels (`src/pixano/datasets/io/formats/lerobot/layout.py`), and is omitted altogether when LeRobot imports use `frames="reference"` (`src/pixano/datasets/io/formats/lerobot/importer.py`).

**DATA-27 (target).** `PointCloud` views MUST be self-describing, storing `format` (`pcd`, `ply`, `las`, `laz`, `draco`, `arrow_ipc`, `raw`), per-point channel layout metadata (`x`, `y`, `z`, `intensity`, `ring`, `elongation`, `timestamp_ns`, ...), `num_points`, sweep interval `[timestamp_ns, end_timestamp_ns]` for motion compensation, 3D axis-aligned bounding box (`aabb_min`, `aabb_max`), and optional `sensor_id` ([ARCH-16](./overview.md#data-plane)).

_Why:_ 123D LiDAR and Radar sweeps carry distinct compression codecs (LAZ, Draco, Arrow IPC), per-point attributes, and sweep durations that headerless binary blobs lose.

_Today:_ `PointCloud` adds no fields beyond `View` (`src/pixano/schemas/views/point_cloud.py`), and `Dataset3DBuilder` writes headerless pre-transformed raw `float32` bytes into `raw_bytes` (`src/pixano/datasets/builders/folders/builder_3d.py`).

**DATA-28 (target).** Shared HD vector maps and workspace floorplans MUST be stored once per map in the dataset-level `map_elements` table keyed by `(map_id, element_id)` — never duplicated per record — carrying `layer` (`LANE`, `LANE_GROUP`, `INTERSECTION`, `CROSSWALK`, `CARPARK`, `WALKWAY`, `GENERIC_DRIVABLE`, `STOP_ZONE`, `SPEED_BUMP`, `ROAD_EDGE`, `ROAD_LINE`, etc.), `geometry_wkb` (`large_binary`), 2D spatial bounds (`min_x`, `min_y`, `max_x`, `max_y`), and lane-graph adjacency (`predecessor_ids`, `successor_ids`, `left_neighbor_id`, `right_neighbor_id`, `parent_element_id`), linked from `Record.map_id` ([ARCH-16](./overview.md#data-plane)).

_Why:_ in 123D (nuPlan, Argoverse 2, nuScenes, Waymo, CARLA), hundreds of logs share one city map; storing WKB vector layers once with bounding-box pushdown gives millisecond spatial slicing with zero map duplication.

_Today:_ Pixano has no map schema or `map_elements` table, and `Record` has no `map_id`.

**DATA-29 (target).** Dataset-level training normalization statistics (such as LeRobot v3 `meta/stats.json`: per-feature `mean`, `std`, `min`, `max`, quantiles, and sample counts) MUST be part of the description of the dataset (`DATA-33`), and so of the manifest of a published release (`DATA-36`), where training loaders read them without rescanning raw telemetry or pixels ([ARCH-13](./overview.md#data-plane), [ARCH-16](./overview.md#data-plane)).

_Why:_ policy training pipelines normalize states, actions, and images from dataset-wide statistics; kept with a release that does not change, they make a training reproducible.

_Today:_ `LeRobotImporter` discards dataset-level normalization statistics (`src/pixano/datasets/io/formats/lerobot/importer.py`), and `stats.json` holds only legacy UI histograms (`src/pixano/datasets/dataset_stat.py`).

### Storage roots, platform and catalogue

**DATA-30 (target).** Every dataset storage location MUST belong to an explicitly configured named `StorageRoot` (`name`, `uri`, `kind` in `{"posix", "s3"}`, `storage_options` / credential references, `read_only`). Starting `pixano-api` with no storage root, or opening/submitting work against a misconfigured or unreachable root, MUST fail fast with a typed error and MUST NOT silently fall back to local disk ([ARCH-3](./overview.md#topology-and-deployment), [ARCH-11](./overview.md#data-plane)). Storage code MUST NOT branch on `isinstance(path, S3Path)`.

_Why:_ implicit path coercion and `S3Path` special cases silently lose locks, break atomic writes, and risk writing production data onto an ephemeral container filesystem.

_Today:_ datasets are opened from bare `Path` or `S3Path` with `isinstance(path, S3Path)` branches throughout `src/pixano/datasets/dataset.py`, `dataset_info.py`, and `locking.py`; `Dataset._connect()` passes no `storage_options`; `Dataset._create_locked` coerces `Path(path)`; and `DatasetInfo.to_json` (`tempfile.mkstemp`) and `load_directory` (`.resolve()`) fail on `S3Path`.

**DATA-31 (target).** Every Lance table MUST use Lance Format v2.2 (`data_storage_version="2.2"`) and Lance v2 manifest paths (`enable_v2_manifest_paths=True`) ([ARCH-11](./overview.md#data-plane)).

_Why:_ Format v2.2 unlocks Blob v2 byte-range media storage, and v2 manifest paths provide O(1) latest-manifest lookup on S3 instead of linear directory listing.

_Today:_ `pyproject.toml` pins `lancedb >= 0.29.0, < 0.30.0` without `pylance`, and tables are created with default LanceDB format and manifest settings (`src/pixano/datasets/dataset.py`).

**DATA-32 (target).** The catalogue, in the production database ([ARCH-5](./overview.md#control-plane)), MUST be the only place that says which datasets exist and what each one is: its ID and its name (`DATA-67`), its creation date, its storage root, its path there and its layout version (`DATA-67`, `DATA-51`), its description (`DATA-33`), its current snapshot (`DATA-34`) and whether it is in the trash (`DATA-77`). It MUST be reached through the SQL layer only ([ARCH-6](./overview.md#control-plane)). A dataset MUST be in the library from the transaction that creates it (`DATA-69`), even when it holds no record, to the one that deletes it (`DATA-77`). In between, a list MUST show it, and a person MUST be able to open it, to browse it and to work on every record that it holds, whether or not an import still adds others. The catalogue MUST NOT hold any other status that hides a dataset, or that keeps a person from working in it. Pixano MUST NOT look for datasets in the storage: a route, a command or a job MUST NOT list, open or write into a folder that the catalogue does not name.

_Why:_ one query lists a library of any size, on any storage, and one row says that a dataset exists. A folder that a crash left is then never taken for a dataset. A dataset that is empty, or that an import still fills, is an ordinary dataset with fewer records: nothing has a special case for it, and a person starts on the first record while the last one is still copied.

_Today:_ the catalogue names the datasets, each with its folder, its layout version and its description (`src/pixano/db/catalogue.py`). It holds no storage root, no snapshot and no trash, and a dataset enters the library only once its import is whole (`DATA-69`).

**DATA-33 (target).** The description of a dataset MUST be rows of the catalogue: its free text and its workspace, its logical views with their pixel values (`DATA-62`), the schema of each Lance table (`DATA-9`), its embedding spaces (`DATA-43`), its computed statistics (`DATA-45`), its normalization stats (`DATA-29`) and its constraints. Its bookmarks, the preview that the library shows and, for a dataset that collects episodes, its structure and whether it takes episodes ([ING-29](./episode-ingest.md#datasets-that-collect-episodes), target) MUST be rows too, outside the description. A change of these rows alone, or of the name of the dataset, MUST be one transaction of the production database, with no snapshot and no write lease. A file beside the Lance tables MUST NOT describe a live dataset, nor the imports that filled it ([IO-54](./import-export.md#add-and-replace), [IO-60](./import-export.md#atomicity-rollback-and-resume)). A dataset described this way is at layout version `6`. Until the worker gets its work from `pixano-api` ([ARCH-24](./overview.md#execution-plane), target), it MUST read and change the description, take its leases (`DATA-39`) and commit (`DATA-35`) in the production database that holds its queue, through the SQL layer ([ARCH-6](./overview.md#control-plane)).

_Why:_ a description is changed whole by one transaction and read whole by everyone, on every storage. Files beside the tables are written one after the other, each by whoever holds the dataset: a crash between two of them, or two writers at once, leaves a description that contradicts itself. A person marks, renames or closes a dataset while an import or a job holds its lease: that writes to no Lance table, so nothing has to wait.

_Today:_ seven files beside the tables hold it: `info.json`, `embeddings.json`, `features_values.json`, `stats.json`, `preview.png`, `previews/dataset_preview.jpg` and `.pixano-mutation` (`src/pixano/datasets/`).

**DATA-72 (target).** The preview of a dataset (`DATA-33`) MUST be a mosaic of up to four of its visual views, made by the commits that write them (`DATA-35`), and never by a read (`DATA-42`). An image and a frame of a sequence count from today, a video and a point cloud once they carry a preview of their own (`DATA-24`, target). A commit that adds such views while the mosaic shows fewer than four MUST make it again, and so MUST a commit that changes or deletes a view that it shows, or the record of that view. The catalogue MUST keep, with the preview, which views it shows, and MUST write both in the transaction of that commit. A preview that cannot be made MUST NOT refuse the commit: the dataset then has none.

_Why:_ the library shows pictures from the first records of an import, and its list stays one query. A dataset of robot demonstrations can hold videos alone, and needs a preview as much as one of images. Once the mosaic shows four views, the commits that follow cost nothing more. A view that a person deleted, or that shows what it should not, does not stay in sight in the library.

_Today:_ the list of the library makes the preview that is missing, from the first four images or frames, and nothing makes it again when they change (`DatasetInfo.load_directory`, `src/pixano/datasets/dataset_info.py`; `Dataset.generate_preview`, `src/pixano/datasets/dataset.py`).

**DATA-67 (target).** Pixano MUST choose the ID of a dataset when it creates it, whatever `id` a caller gives. The ID MUST NOT change afterwards, and MUST NOT name another dataset, even once its own is deleted (`DATA-77`). Whatever has to know whether a dataset was deleted, such as a write, a resume or a cache, MUST ask the catalogue for this ID, and MUST NOT look at the folder: not at its path, its device, its inode, its dates or a file in it. Pixano MUST NOT look for a change that something else makes in the folders of the library while it runs: a backup is put back with Pixano stopped. The name of a dataset is a label: it MUST be unique among the datasets of the library, compared as exact text. A dataset holds its name from its creation (`DATA-69`) to its deletion: when two are created under one name, the second MUST be refused, before an import copies anything. Each dataset MUST be stored in a folder of its own, whose path is made from the ID, never from the name, and MUST NOT change. The catalogue MUST record that path before the first write into it.

_Why:_ a route, a job, a write lease and a recorder name a dataset by its ID. An ID that names one dataset for ever needs nothing beside it: what was meant for a deleted dataset never reaches the one that a person makes next under its name. A folder made from the name would move at each rename, and two names can make one folder. The catalogue says the same on every storage: S3 has no inode, and a filesystem can give the one of a deleted folder to the next. A name that is taken is refused at once, not at the end of a long import. An import that failed keeps its name, with the records that it brought: a person resumes it, adds to the dataset or deletes it.

_Today:_ Pixano chooses the ID and names the folder after it, but records the path only with the commit, and an `overwrite` import puts a dataset with an ID of its own in the place of another ([IO-53](./import-export.md#add-and-replace), target). To see that its dataset was replaced, a write compares the ID and the creation date (`src/pixano/db/catalogue.py`).

### Snapshots, manifests and lineage

**DATA-34 (target).** Every committed state of a dataset MUST be a **snapshot**: a row of the catalogue that names the version of every Lance table of the dataset, embeddings and statistics included, each with the tag that pins it, and the description that the dataset had (`DATA-33`). What it names MUST NOT change afterwards: only its publication (`DATA-37`) and what becomes of its manifest (`DATA-36`) are recorded later. Each version that a snapshot names MUST be pinned with a Lance tag, `snap-<snapshot_id>`, named after the snapshot that wrote it. The tag, and the Lance table with it, MUST stay as long as one retained snapshot names that version, whichever wrote it, so that no compaction, no cleanup and no deletion removes its fragments ([ARCH-13](./overview.md#data-plane), [ARCH-18](./overview.md#data-plane)).

_Why:_ Lance versions one table at a time. A snapshot ties the versions of all the tables together, so that a read across them is consistent, and can be done again later on the same rows. Most snapshots change one or two tables, and name again the versions of the others: a tag removed with the snapshot that wrote it would take a table from a later release. A Lance table that is deleted takes all its versions and its tags with it.

_Today:_ there are no snapshots and no Lance tags: each table's version advances on its own (`src/pixano/datasets/dataset.py`).

**DATA-35 (target).** Every multi-table mutation MUST be committed in two steps ([the diagram](#how-a-write-is-committed)). First, under a write lease (`DATA-39`), the writer writes the Lance tables and tags their new versions. Then one transaction of the production database adds the snapshot and makes it the current one. The transaction MUST check that the writer's `fencing_token` is still active, and that the dataset is not deleted (`DATA-77`). A worker commits through `pixano-api` once it gets its work from it (`DATA-33`), any other writer through the SQL layer ([ARCH-6](./overview.md#control-plane), [ARCH-14](./overview.md#data-plane)).

A reader of a snapshot MUST NOT see a state that is half written. What a crash left uncommitted MUST stay invisible until garbage collection sweeps it, and MUST NOT enter a later snapshot: a writer MUST undo it, or leave it out. Work that spans several commits, or that can stop and resume, such as an import in any mode or a job of the queue, MUST name its dataset by its ID at each commit and at each resume, never by its name.

_Why:_ LanceDB has no transaction across tables. The one transaction of the database makes the change visible at once and whole: a crash before it leaves orphaned entities and broken references where nobody reads them. The name of a deleted dataset can be given to another at once (`DATA-67`): work that went on by the name would mix two sources.

_Today:_ `Dataset.add_records`, `merge_records` and `delete_records` change the tables one after the other, with nothing that ties them (`src/pixano/datasets/dataset.py`).

**DATA-36 (target).** A published release (`DATA-37`) MUST have a **manifest**: one JSON file beside its Lance tables, `releases/<snapshot_id>.json`, that describes it whole ([its format](#the-manifest-of-a-published-release)). Any other snapshot MUST NOT have one. A training loader (PyTorch, JAX, LeRobot, 123D, Ray, DuckDB) MUST be able to open and stream a published release from the storage alone, without the production database ([ARCH-13](./overview.md#data-plane)). Without the catalogue, a dataset MUST be opened from its folder only as a published release, by its manifest, and read-only, from Python as from anywhere else.

The manifest MUST be made from the row of the snapshot and from the versions of the tables that it names, after the transaction that publishes the release and never before. That transaction already makes the snapshot `published`: a clean-up MUST NOT take it while its manifest is still to be written (`DATA-37`). The manifest MUST appear whole or not at all, and made again it MUST be the same file: the transaction records what could change later, such as the name of the dataset. The catalogue MUST record that the manifest is written, and Pixano MUST NOT say that the release is ready before that. When a person deletes or archives a release, the catalogue MUST record it first, then the manifest MUST be deleted, then the catalogue MUST record that it is gone, and only then MAY the versions that it names lose their tags. Writing and deleting a manifest are explicit writes, under the write lease of the dataset (`DATA-39`), held for that one file.

`pixano-api` MUST finish what a crash cut off, when it starts and at regular intervals afterwards. It MUST write the manifest of a published release that has none. It MUST delete the manifest of a release that the catalogue records as deleted or archived, even one that it recorded as gone: a writer whose lease expired can put the file back. It MUST go on doing so once the dataset itself is deleted (`DATA-77`), and MUST NOT write or delete anything else in the folder of a deleted dataset. It MUST NOT delete the manifest of a release that the catalogue does not know. The catalogue MUST NOT be rebuilt from the storage: a deployment recovers it from a backup of the production database.

_Why:_ a training cluster reads the storage directly, at full speed, and often cannot reach the control plane, so a release carries its own description. A live dataset changes at each save. A second description of it, in a file, would have to follow the first at each commit, and a program that reads the storage alone could not tell a committed state from one that a crash left. Written after its transaction, a manifest proves by its presence that the release was published, and deleted before the tables lose a version, it does not name one that is gone. The storage knows no fencing token, so the lease keeps two writers of one manifest apart but does not stop a late one: the regular check does. It goes on in the trash, because a training that reads the storage alone sees no deletion, and would find the release for as long as nobody runs the clean-up (`DATA-79`). A release that the catalogue does not know can come from a time after the backup that was put back, and people still train on it.

_Today:_ there is no published release and no manifest, and `Dataset(path)` opens any dataset from its folder (`src/pixano/datasets/dataset.py`). `src/pixano/datasets/io/manifest.py` is the journal of an `add` import.

**DATA-68.** Removed on 2026-12-23 ([#931](https://github.com/pixano/pixano/pull/931)): a manifest is written after the transaction that publishes its release (`DATA-36`), so its presence is the proof, and no marker is needed.

**DATA-69 (target).** A dataset is created, filled or deleted (`DATA-77`), and MUST NOT be replaced in place. Creating a dataset MUST be one commit of `DATA-35`, the same for a person who makes an empty one ([API-96](./rest-api.md#the-datasets)) and for a `create` import: the transaction that commits its first snapshot, which holds no record, puts it in the library (`DATA-32`), in the folder where it was written, with no rename. A `create` import MUST do so once its analysis is over, which writes to no dataset, and before it copies any record. An import, in either mode, MUST then add its records by further commits, one at each flush ([IO-59](./import-export.md#atomicity-rollback-and-resume)). A flush MUST also come after a bounded time, of a few seconds, so that a record that is whole does not wait for the others. A commit MUST hold whole records only, each with all the rows that the import writes for it ([IO-4](./import-export.md#formats-and-their-plug-ins)). The import MUST hold the write lease of the dataset (`DATA-39`) or, until there is one, its write lock ([IO-55](./import-export.md#add-and-replace)), only during each commit, so that people work on the records already there while it goes on, those that were there before it included. Under the lease of each commit, it MUST check its rows against the dataset as it then is, since others write into it between two commits ([IO-59](./import-export.md#atomicity-rollback-and-resume)), and it MUST NOT change or delete a row that is there ([IO-54](./import-export.md#add-and-replace), target). An import that fails, crashes or is cancelled MUST leave the dataset, and every record that it has committed.

_Why:_ a person must not wait for the last file to work on the first one. A dataset that a person makes, one that recorders fill and one that an import fills are the same thing, made the same way. A crash leaves whole records and nothing to repair. What is committed may already carry a person's work, so nothing of the import takes it back. What has to be complete before it is used, such as the data of a training, is a published release (`DATA-37`). An import that replaced a dataset destroyed all its annotations, from one option: a person who wants to start again deletes the dataset first, which is protected and can be undone. Nothing is renamed, since S3 has no rename.

_Today:_ a `create` import builds the dataset apart and moves it into the library when it ends: the library shows nothing before, nor what a failed import left ([IO-56](./import-export.md#atomicity-rollback-and-resume)). An `add` import holds the write lock from its first write to its last ([IO-55](./import-export.md#add-and-replace), target). An `overwrite` import replaces a dataset ([IO-53](./import-export.md#add-and-replace), target).

**DATA-71 (target).** The transaction of each commit of an import MUST also write the import's commit record in the production database: the dataset that the import fills, the cursor that it has reached, how many records it has left out so far because the dataset holds them, and how many because they were deleted from it ([IO-54](./import-export.md#add-and-replace), target), whether the source is at its end, and the snapshot that holds it. The first one marks the start of the import, at the start of its source: the commit that creates the dataset (`DATA-69`) writes it, or an `add` import on its own. The last commit MUST record the end of the source: from then on the import has nothing more to write, and can only be finished ([IO-62](./import-export.md#atomicity-rollback-and-resume)). Before it, once a person deleted the dataset (`DATA-77`), each further commit and each resume MUST be refused, and the import MUST end in `error`, say so, and never resume, even when the dataset is restored.

A resume MUST start from the cursor of the commit record, whatever the job says and whatever the dataset holds now. An import MUST NOT write again what it has committed: neither a row that a person changed since, nor one that a person deleted. It MUST NOT look in the dataset for what is missing. The import MUST keep the ids that each commit writes, from before the transaction of that commit and for as long as it can resume. A resume MUST count the ids of the committed flushes, and of no other. An id that the import has committed once is a duplicate when the source gives it again, even when a person deleted its row since ([IO-59](./import-export.md#atomicity-rollback-and-resume)).

_Why:_ an import can stop after a commit and before its job learns of it. A resume that compared its rows with the dataset would take a row that a person deleted for a missing one, and bring it back. The ingest of an episode has the same record, for the same reason ([ING-21](./episode-ingest.md#ingest-and-proof)). The record is in the production database even while the jobs of the imports are not ([ARCH-5](./overview.md#control-plane), target), because two databases do not commit together.

_Today:_ the cursor goes into the job store after the flush, a resume writes the rows of the last flush again, and the ids that an import wrote are lost when it stops ([IO-61](./import-export.md#atomicity-rollback-and-resume); `src/pixano/datasets/io/jobs.py`; `IdLedger`, `src/pixano/datasets/io/ids.py`).

**DATA-70.** Removed on 2026-12-27 ([#941](https://github.com/pixano/pixano/pull/941)): no import replaces a dataset (`DATA-69`), so nothing is built beside one, and a dataset has no incarnations (`DATA-67`).

**DATA-37 (target).** Snapshots MUST belong to one of two tiers — `draft` (routine edits and job commits, eligible for retention GC) or `published` (a release: frozen, named, and retained until a person archives or deletes it, with its manifest, `DATA-36`) — and every snapshot MUST record its lineage (`parent_snapshot_id`, `operation`, `job_id`, `actor`, `created_at`) ([ARCH-18](./overview.md#data-plane)). Publishing MUST make no new snapshot: it MUST record on the row of the snapshot the name of the release, the name that the dataset had, who published it, when, and their message, and MUST NOT change its lineage.

_Why:_ separating working edits from published releases keeps storage costs bounded while guaranteeing long-term reproducibility of every model trained or evaluated on a published release. Who made the data and who released it are two questions, and a release answers both.

_Today:_ datasets have no snapshot tiers, named releases, or snapshot lineage.

**DATA-38 (target).** Every export and training view MUST record the immutable source `snapshot_id` and the effective selection. If the user supplies a published ref, resolve it once and record the resulting ID. The optional `split` filter selects records. The optional `review_status` filter selects annotations within those records. Omitting either filter leaves its dimension unrestricted. Omitting both selects the whole snapshot. Replay MUST use the recorded ID and selection to return the same rows after subsequent edits ([ARCH-18](./overview.md#data-plane)).

_Why:_ a later edit can move a record to another split or change an annotation's review status. Evaluating both against the original snapshot reproduces the data used to train or evaluate the policy.

_Today:_ exports stream whatever latest table versions happen to exist when the export runs (`src/pixano/datasets/io/reader.py`, `src/pixano/datasets/exporters/dataset_exporter.py`).

### Concurrency, write leases and read-only open

**DATA-39 (target).** Every write to a dataset — from `pixano-api`, `pixano-worker`, or the CLI — MUST hold a per-dataset **write lease** issued by the control plane, in the production database, with a strictly monotonic 64-bit integer `fencing_token`, bounded TTL, and heartbeat renewal, and MUST commit against that token ([ARCH-14](./overview.md#data-plane)). Once a worker gets its work from `pixano-api` (`DATA-33`), it MUST get its lease from it, and commit through it. `pixano-api` and the `pixano data` commands MUST do both through the SQL layer ([ARCH-6](./overview.md#control-plane)). A change of the catalogue that writes to no Lance table and makes no snapshot needs no lease (`DATA-33`). `filelock` and process-local thread locks MUST NOT protect datasets.

_Why:_ POSIX file locks fail on NFS and do not exist on S3, and process-local locks do not coordinate across API replicas or multiple workers; a database lease expires cleanly when its holder crashes.

_Today:_ local writes take a `FileLock` beside the dataset (`src/pixano/datasets/locking.py`), which is a silent no-op on `S3Path`; workers add an in-process `threading.Lock` per dataset (`packages/pixano-worker/src/pixano_worker/runner.py`).

**DATA-40.** Removed on 2026-12-23 ([#931](https://github.com/pixano/pixano/pull/931)): a commit writes no manifest, and the fencing token that its transaction checks (`DATA-35`) stops a writer whose lease expired.

**DATA-41 (target).** Workers MUST NOT hold a write lease during inference, video decoding, or feature extraction — only during the short commit phase. An interactive save that meets an active write lease, or the write lock until there is one (`DATA-39`), MUST perform a short bounded wait (default 3 seconds) before answering `409 Conflict` with `Retry-After` and holder metadata, and interactive updates MUST verify optimistic row/snapshot revisions so concurrent annotators cannot silently overwrite each other ([ARCH-14](./overview.md#data-plane)).

_Why:_ holding a dataset lease across long GPU batches freezes human annotators; short-commit discipline with bounded wait and optimistic revision checks keeps interactive annotation responsive and safe.

_Today:_ `dataset_mutation_lock` fails immediately (`timeout=0`) (`src/pixano/datasets/locking.py`), workers hold their dataset lock across `prepare`, per-item write loops, and in-lock compactions (`packages/pixano-worker/src/pixano_worker/runner.py`), and interactive saves carry no optimistic concurrency check.

**DATA-42 (target).** Opening, listing, inspecting, or reading a dataset MUST NOT write to storage: no Lance table, no preview, no lock file, and no write to a SQLite table ([ARCH-15](./overview.md#data-plane)).

_Why:_ reads that write fail on read-only mounts and object storage, and create destructive races when the API, a command and a worker read the same library.

_Today:_ opening a dataset of an older layout migrates it (`Dataset.__init__`, `src/pixano/datasets/dataset.py`); listing the library writes the previews that are missing (`src/pixano/datasets/dataset_info.py`); a `GET` on an annotation or an entity creates its missing table and rewrites `info.json` (`BaseService.resolve_table`, `src/pixano/api/service.py`); and reading the import jobs creates or alters `jobs.sqlite` (`JobStore`, `src/pixano/datasets/io/jobs.py`).

### Deleting a dataset

**DATA-77 (target).** Deleting a dataset MUST be one transaction of the production database, which puts the dataset in the trash and touches no file. The dataset MUST leave the library at once: from then on, it MUST NOT be listed, opened or written into, as if it did not exist. The one exception is the manifest of a release that was deleted or archived, which `pixano-api` still deletes (`DATA-36`). Its name MUST be free at once (`DATA-67`). A person MUST be able to restore it with all that it held, for 30 days at least, unless someone has its files removed earlier (`DATA-79`). A restore MUST name the dataset by its ID, since several deleted datasets can have had one name. It MUST be one transaction, which puts the dataset back under its ID and its name, or under another name when a dataset of the library took its own since. The catalogue MUST record when the dataset was deleted or restored, and by whom when Pixano knows it. A deletion MUST end for good the keys of the collection links of the dataset ([ING-3](./episode-ingest.md#versions-and-access), target) and the imports into it that could resume ([IO-62](./import-export.md#atomicity-rollback-and-resume)): a restore MUST NOT bring them back.

_Why:_ a dataset can hold months of annotations that exist nowhere else, so one wrong click, or one wrong command in a script, must be undone as easily as it was made. A state in the catalogue works on every storage, where a move of the folder does not: S3 has no rename. With one transaction, a crash leaves the dataset whole, in the library or in the trash. A person who deletes a dataset to start it again needs its name now, not in 30 days. A recorder or an import that was told that its dataset is gone has given up: it must not write again, weeks later, because someone restored the data.

_Today:_ no route, no command and no screen deletes a dataset (`src/pixano/api/routers/datasets.py`, `src/pixano/cli/data.py`). A person who removes its folder by hand leaves its row in the catalogue.

**DATA-78 (target).** The Library and the command line MUST each let a person delete a dataset, see the deleted ones and restore one. Before a person deletes a dataset, they MUST be shown its number of records, its number of annotations without those of a model that nobody reviewed, and the day until which it can be restored. They MUST then type its exact name. The request that deletes MUST carry its ID and that name, from the Library, a command or a script alike: Pixano MUST refuse another name, and MUST NOT have an option that skips it. For a dataset of another layout version, which Pixano does not open (`DATA-65`), they MUST be told that its annotations cannot be counted. The deletion MUST also be refused, with a message that says what to stop or to delete first, while:

- an import into the dataset is `pending` or `running`, or a job of the queue on it has not ended;
- the dataset is open for collection ([ING-33](./episode-ingest.md#datasets-that-collect-episodes), target);
- the dataset holds a published release (`DATA-37`).

Until callers are authenticated ([ARCH-35](./overview.md#security), target), whoever reaches Pixano MAY delete a dataset and restore it.

_Why:_ a person who types the name knows which dataset they delete, and a script that holds the wrong ID deletes nothing. What is refused would cut work halfway, or take away what a model was trained on. An `interrupted` import runs nothing, so it holds nothing back, and an export only reads files that stay as long as it runs (`DATA-79`). A job that starts at the same moment writes nothing either: each commit checks the dataset (`DATA-35`). Whoever reaches Pixano can already delete every record of a dataset ([API-18](./rest-api.md#resources)), for good. A deletion that can be undone, and that no request can make final (`DATA-79`), is less dangerous than that.

_Today:_ nothing deletes a dataset.

**DATA-79 (target).** The files of a deleted dataset MUST be removed by the clean-up of the trash, and by nothing else but the check of `DATA-36`, which deletes the manifest of a release that was deleted or archived. A deletion, a read and the start of a server MUST NOT start it. Until callers are authenticated ([ARCH-35](./overview.md#security), target), the clean-up MUST be a `pixano data` command that a person, or a scheduler of the deployment, runs on the machine of `pixano-api`, and that does the work itself: a route or a job of the queue MUST NOT start it or do it. This is the one exception to [ARCH-23](./overview.md#execution-plane) and [ARCH-54](./overview.md#repository-packages-and-frontend) (targets). From then on both hold for it too, and every request that starts it, the submission and the retry of its job included, MUST need the right to remove a dataset for good.

The clean-up MUST take the datasets deleted more than 30 days ago. It MUST take one earlier only when a person names it by its ID, then types its exact name (`DATA-78`). That confirmation MUST hold for one deletion only, the one that the person was shown, named by the time that the catalogue recorded for it: once the dataset was restored, it MUST NOT count for a later deletion, whatever runs the clean-up again. The clean-up MUST NOT take a dataset, even then, while an export of it runs, or before the active-reader grace window of `DATA-49` has passed since the deletion. Until it takes a dataset, the dataset can still be restored. One transaction MUST take it: it checks again all that this rule asks for, the deletion that was confirmed included, and records that the dataset cannot be restored any more and that none of its snapshots is retained (`DATA-34`). The clean-up MUST then delete its folder, with the files that the deliveries into it still keep ([ING-27](./episode-ingest.md#answers-failures-and-limits), target), and then record that they are gone: run again, it MUST finish what a crash cut off. It MUST delete nothing else outside the folder that the catalogue names (`DATA-67`): a file or an object elsewhere that a row points to MUST stay. The catalogue MUST keep the ID and the name of the dataset, with who deleted it and when.

The clean-up MUST also delete the folder of a creation that a crash cut off before its commit (`DATA-69`), one day after the catalogue recorded its path, and that creation MUST NOT commit afterwards.

_Why:_ what cannot be undone is one explicit act, by someone who has access to the machine, as long as no route knows who calls it. A job would open it to anyone: whoever reaches Pixano can submit one and run it again ([JOB-51](./jobs.md#chunks-and-their-failures)). A clean-up that started by itself could remove the last copy of a dataset before anyone saw that it had left. The name confirms the choice, and cannot make it: a dataset deleted twice under one name leaves two in the trash. Between a confirmation and the removal, a person can restore the dataset, work in it for a week, and delete it again: the ID and the name are the same, and the work is not what was confirmed. A reader or an export that began before the deletion can still be in the folder. The media that a dataset only points to belong to someone else. The row that stays tells what became of the dataset, and answers the recorder that still holds a key to it ([ING-4](./episode-ingest.md#datasets-and-identity), target). A creation takes seconds, and nothing resumes into one that did not commit: after a day, it is dead.

_Today:_ nothing cleans what a person deleted, since nothing deletes a dataset.

### Embeddings, statistics, queries and lifecycle hygiene

**DATA-43 (target).** Each embedding model, at one checkpoint, MUST store its vectors in a Lance table of its own, `embeddings_<space_id>`, that the description of the dataset declares, with its model, its checkpoint, its dimension, its metric and its index (`DATA-33`). A dataset MUST NOT hold embeddings in any other table. Deleting a space MUST take it out of the description by a commit (`DATA-35`), and garbage collection alone MUST delete its Lance table, once no retained snapshot names it (`DATA-34`, `DATA-49`). A space made again under the same ID before that MUST hold none of the old vectors, and MUST leave the versions that a retained snapshot names as they are. Until `DATA-33` (target) puts the description in the catalogue, `embeddings.json` declares the spaces. When it could not be read completely (`fully_read = False`), it MUST NOT be rewritten, except by deleting every model's embeddings.

_Why:_ separate tables isolate dimensions, metrics, and vector indexes across models. Declared in rows, one space is added or deleted without rewriting the others. A file that is rewritten after a partial read loses the spaces that were not read. A published release names the tables of its embeddings, and a training may still read them once the dataset dropped the model. The ID of a space comes from its model and its checkpoint, so a space made again takes the same table.

_Today:_ the spaces are declared in `embeddings.json` (`src/pixano/datasets/embedding_spaces.py`). A dataset made before there was a table per model keeps a single one, `embeddings`. Deleting a space drops its table at once (`Dataset.drop_record_embeddings`, `src/pixano/datasets/dataset.py`).

**DATA-44.** Semantic search through a vector index MUST re-rank candidates against full vectors (`refine_factor = 10`) and rank records by the minimum distance across each record's media, widening until `k` distinct records are found or the table is exhausted (`Dataset.search_records`, `src/pixano/datasets/dataset.py`). New vector spaces built by jobs MUST index with `IVF_SQ` once populated past the index threshold (`50,000` vectors; `docs/specs/backend-processing.md` §12).

_Why:_ measured benchmarks show re-ranked `IVF_SQ` recovers 99.9–100% of exact nearest records in ~10 ms at 300k vectors while training 10x faster than `IVF_PQ`, and widening per medium handles multi-camera records accurately.

**DATA-45.** Computed per-record and per-entity statistics MUST be stored in `record_statistics` and `entity_statistics` as dynamic nullable `int64` / `float64` columns whose names match `COLUMN_NAME_PATTERN` and are catalogued in `DatasetInfo.statistics` (`src/pixano/datasets/dataset.py`, `src/pixano/schemas/statistics.py`). Computed statistics MUST NOT be included in dataset exports.

_Why:_ dynamic columns let users compose statistics without breaking static schema classes, strict name validation prevents Lance/SQL injection, and statistics are derived artifacts recomputed on target datasets.

**DATA-46 (target).** Every canonical Lance table MUST maintain scalar indexes on its join and filter keys: `BTREE` on `id`, `record_id`, `entity_id`, `view_id`, `frame_id`, `tracklet_id`, `frame_index`, `timestamp_ns`, `start_timestamp_ns`, `end_timestamp_ns`, `map_id`, `sensor_id`, `run_id`; and `BITMAP` on `logical_name`, `split`, `status`, `source_type`, `review_status`, `layer`.

_Why:_ unindexed foreign-key and filter columns force full-table scans on pagination, review queues, exports, and `merge_insert`, degrading linearly with dataset size.

_Today:_ `Dataset.FILTER_INDEX_COLUMNS` omits `review_status` (`src/pixano/datasets/dataset.py`), and `Dataset.create`, `ensure_annotation_table`, `ensure_statistic_columns`, and `BaseService.resolve_table` create tables with zero scalar indexes until import finalize or manual `pixano data optimize`.

**DATA-47 (target).** Every filter, sort, and lookup predicate in `pixano.datasets` MUST be built from validated column identifiers and parameterized or AST-compiled predicates — never by pasting raw caller strings into SQL `WHERE` or `ORDER BY` clauses ([ARCH-40](./overview.md#security)).

_Why:_ raw SQL string interpolation opens injection bugs and breaks on special characters in IDs or labels.

_Today:_ `Dataset.get_conversations`, `TableQueryBuilder`, `DatasetExporter`, and `api/routers/views.py` interpolate caller values and column names directly into LanceDB and DuckDB SQL strings (`src/pixano/datasets/dataset.py`, `src/pixano/datasets/queries/table.py`, `src/pixano/datasets/exporters/dataset_exporter.py`).

**DATA-48 (target).** Hot-path read operations (paginated record listing, neighbor navigation, split counts, embedding health, dataset overview, and semantic search) MUST NOT materialize whole tables into memory (`to_arrow()`, `.limit(count_rows())`, or O(N*M) Python membership checks); they MUST use indexed/keyset queries and immutable `snapshot_id`-keyed cached summaries ([ARCH-19](./overview.md#media-cache-and-the-way-to-the-inference), [ARCH-20](./overview.md#media-cache-and-the-way-to-the-inference)), and DuckDB queries MUST use per-request connections rather than the module-global connection.

_Why:_ scanning full tables on every page load, neighbor click, or filter-schema call collapses memory and latency past ~100k records, and sharing DuckDB's global connection across threads creates contention hazards.

_Today:_ default `GET /records` (`sort=id`) scans and sorts the entire `records` table via global `duckdb.query` (`src/pixano/datasets/queries/table.py`); `get_neighbors`, `get_splits_count`, `record_embedding_health`, `semantic_search`, and `overview.py` scan whole tables per request (`src/pixano/datasets/dataset.py`, `src/pixano/datasets/queries/overview.py`); and `find_ids_in_table` checks membership in a Python `list` (`src/pixano/datasets/dataset.py`).

**DATA-49 (target).** Table compaction (but of `videos`, `DATA-83`), scalar/vector index refresh, and old-version garbage collection (`cleanup_old_versions`) MUST run asynchronously as `pixano-worker` maintenance jobs — never inside API handlers and never blocking chunk write locks ([ARCH-23](./overview.md#execution-plane)). Garbage collection MUST preserve every Lance version pinned by a retained snapshot tag and every version younger than the active-reader grace window. It MUST remove every tag that no retained snapshot names, one that a crash left between the two steps of `DATA-35` included, and the tags of a deleted release only once its manifest is gone (`DATA-36`). It MUST delete the Lance table of an embedding space (`DATA-43`) that no retained snapshot has named for the length of that window. It MUST hold the write lease of the dataset for these removals alone, and MUST check again under it that no retained snapshot names what it removes. Readers MUST open tables at a pinned snapshot version so compaction never removes fragments beneath an active query.

_Why:_ uncompacted API writes cause severe read latency regressions (4.5x at 1,072 versions), in-lock compaction blocks concurrent workers as tables grow, and unguarded cleanup breaks cached table handles. A version that has a tag is never cleaned, so a tag that nothing names would keep its files for good. Under the lease, no writer that can still commit is between its tags and its transaction, which refuses an older fencing token: no delay has to be guessed. A space made again takes the same Lance table: without the lease, garbage collection could delete the one that a job is filling, and without the window, one that a reader still has open.

_Today:_ API writes never compact; worker chunks compact every 64 writes inside the worker's dataset write lock (`packages/pixano-worker/src/pixano_worker/writer.py`); `ImportEngine._finalize` calls `table.optimize()` with no `cleanup_older_than` (`src/pixano/datasets/io/engine.py`); and `Dataset._table_handles` keeps unversioned handles without a read-consistency interval (`src/pixano/datasets/dataset.py`).

**DATA-83 (target).** The `videos` table MUST NOT be compacted as long as Lance writes the blobs of a table again when it compacts it. This holds for whatever compacts a dataset: a maintenance job (`DATA-49`), the end of an import, the writer of the worker ([JOB-92](./jobs.md#writing-into-a-dataset)) and `pixano data optimize`. The indexes of the table MUST be refreshed, and its old versions cleaned, all the same.

_Why:_ to compact 100 GB of video is to write 100 GB, at the end of each import and after every few playback copies. The table has few rows, one for each camera of an episode, and is read through the index of a record or of a video: with 2,000 fragments, the videos of a record are found in about 1 ms.

_Today:_ the end of an import and `pixano data optimize` compact every table (`ImportEngine._finalize`, `src/pixano/datasets/io/engine.py`; `optimize_dataset`, `src/pixano/cli/data.py`). No job writes into `videos` yet.

**DATA-50 (target).** Multi-table integrity validation MUST be vectorized and batch-scoped (Arrow compute checks plus chunked `IN` lookups or an `IdLedger`), issuing O(1) queries per table per batch rather than per-row queries.

_Why:_ issuing one lookup per row per foreign key causes N*K queries (300,000 queries for 100,000 rows with 3 foreign keys) and makes bulk writes unusable at scale.

_Today:_ `check_table_integrity` materializes the full table into Pydantic models when `schemas is None` and calls `dataset.find_ids_in_table` once per row per foreign-key column (`src/pixano/datasets/utils/integrity.py`).

### Layout version

**DATA-51.** Every dataset MUST carry the version of its layout as one whole number, `spec_version`. A change to the canonical tables, to their base columns, to the way a value is written or to the way a dataset is described MUST take a new version. The version is `6` today, which the description in the catalogue took (`DATA-33`). Pixel values take `7` (`DATA-62`), and the videos `8`: `raw_bytes` of the `videos` table in Blob v2, with the columns `codec`, `keyframe_distance` and `playback_bytes` (`DATA-22`, `DATA-23`, `DATA-81`, `DATA-82`). A change whose code merges after that of a higher version MUST take the next free number instead.

_Why:_ one number tells a release of Pixano whether it can read a dataset (`DATA-65`).

**DATA-52.** Removed on 2026-12-23 ([#931](https://github.com/pixano/pixano/pull/931)): a dataset of an older layout is not opened, not even read-only (`DATA-65`).

**DATA-53.** Removed on 2026-12-23 ([#931](https://github.com/pixano/pixano/pull/931)): a dataset is never migrated from one layout to another (`DATA-65`).

**DATA-65 (target).** A release of Pixano MUST open and write only the datasets of its own layout version. It MUST refuse any other, older or newer, with an error that names both versions and says to delete the dataset and import it again: from its source, or from a JSONL export that a release of its version makes first. A person MUST be able to delete a dataset that is refused, and to restore it: neither opens anything of it (`DATA-77`). Pixano MUST NOT hold code that reads, completes or migrates a dataset of another layout.

_Why:_ code for older layouts is paid for in every feature and every test, for datasets that an import makes again. Refused, a dataset stays as its release made it. Opened by a release that does not know its layout, it is read wrong, or broken without a word.

_Today:_ a dataset of another version is refused (`DatasetSpecVersionError`, `src/pixano/datasets/utils/errors.py`), but nothing deletes it: only an `overwrite` import takes its place.

## The data layer today

This section records the code as it stands today, where the `_Today:_` line of a rule is too short to. It changes as target rules lose their `(target)` mark.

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
| `embedding` | `embeddings` / `embeddings_<id>` | `embeddings` | `Embedding` | Yes | One table per model; the single `embeddings` goes with `DATA-43` |

### Measurement: what is flattened today (`ARCH-16`)

Audited against `origin/main` on 2026-11-24 (answering the open question in [`specs/architecture/overview.md`](./overview.md#open-questions)):

- **Videos (`media_only`, GUI `unlabeled_videos`, `LeRobotImporter`):** default to `frames="extract"`, decoding every frame to JPEG rows in `sequence_frames` (`src/pixano/datasets/io/formats/lerobot/importer.py`, `pixano_jsonl/importer.py`, `api/routers/data_io.py`). No `/videos` HTTP Range route or video poster extraction exists (`api/routers/views.py`, `io/engine.py`), and tracking hard-requires `sequence_frames` (`pixano_worker/kinds/tracking.py`).
- **LeRobot v3 opt-in `frames="reference"`:** in `embed` mode, copies the entire multi-episode MP4 shard into `Video.raw_bytes` for every episode (`lerobot/importer.py`, `io/media.py`), omits `timeseries` completely, and stores no parquet references on `Record`.
- **Robot time series (`timeseries`):** stores one row per `(record, video_frame)` with `float32`-only `Vector(dim)` columns, silently dropping scalar `shape=[1]` features (reward/done/success) and 2D+ tensors (`lerobot/layout.py`).
- **3D calibrated data (`Dataset3DBuilder`):** flattens each `(sequence, frame)` into a separate `Record`, duplicates static intrinsics and `float32` extrinsics on every frame row, stores headerless raw `float32` point clouds, and stores world-to-sensor transforms despite documenting sensor-to-world (`builders/folders/builder_3d.py`, `schemas/views/calibrated_image.py`, `schemas/annotations/bbox.py`).
- **Embedded blobs and previews:** `raw_bytes` is inline `pa.large_binary()` (not Blob v2); explorer `?size=256` thumbnail requests bypass the 64×64 `preview` column and decode full `raw_bytes` (`api/routers/views.py`, `api/routers/records.py`).

## The target data architecture

### How a write is committed

```mermaid
sequenceDiagram
    participant W as Writer (a worker)
    participant API as pixano-api
    participant DB as Production database
    participant ST as Storage (S3 / POSIX)

    W->>API: Take the write lease of the dataset
    API->>DB: Record the lease, with the next fencing token T
    API-->>W: Lease (T, expiry), current snapshot S_n

    Note over W,ST: 1. Write the Lance tables. Readers of S_n see nothing yet.
    W->>ST: Append or merge rows (each table: v -> v')
    W->>ST: Tag these new versions (snap-S_{n+1})

    Note over W,DB: 2. One transaction makes the change visible, whole.
    W->>API: Commit S_{n+1} (T, the version of each table, the description)
    API->>DB: Check that T is active and that the dataset is not deleted, add S_{n+1}, make it the current snapshot
    API-->>W: Committed
    W->>API: Release the lease
```

The diagram shows a worker. `pixano-api` and a `pixano data` command take the lease and commit through the SQL layer themselves (`DATA-39`). Nothing is written to the storage after the transaction, except the manifest of a published release (`DATA-36`).

### Target control and data plane layout

```mermaid
flowchart TB
    subgraph Control["Control Plane (the production database, reached through the SQL layer)"]
        SR["storage_roots (name, uri, kind, options_ref, read_only)"]
        DS["datasets (id, name, created_at, root_id, rel_path, spec_version, bookmarks, preview, structure, accepting, deleted_at, deleted_by, restored_at, restored_by, files_removed_at)"]
        SN["dataset_snapshots (snapshot_id, dataset_id, seq, table_versions with their tags, description, fencing_token, lineage (parent_id, operation, actor, job_id, created_at), publication (tier, release_name, dataset_name, published_by, published_at, message, manifest_written_at, removed_at, manifest_deleted_at))"]
        RF["dataset_refs (dataset_id, ref_name, snapshot_id)"]
        WL["dataset_write_leases (dataset_id PK, holder_id, fencing_token, expires_at)"]
        SR --> DS
        DS --> SN
        DS --> RF
        RF --> SN
        DS --> WL
    end

    subgraph Data["Data Plane (Storage Root: S3 / MinIO / POSIX)"]
        subgraph DatasetDir["{root}/{dataset_rel_path}/"]
            MF["releases/{snapshot_id}.json (the manifest of a published release, and of no other snapshot)"]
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

    SN -.->|"names the version of each table"| LanceDB
    SN -.->|"published: described by"| MF
    VIEWS -.->|"sensor_id (nullable)"| CAL
    REC -.->|"map_id (nullable)"| MAP
    ANN -.->|"run_id"| PROV
    TRAIN -->|"opens a published release"| MF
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
| Dataset stats | Categories | `DatasetInfo` + constraints | `meta/stats.json` normalization stats + `tasks` | Unified taxonomy + splits | `normalization_stats` + `constraints` in the description (`DATA-33`) |

### The manifest of a published release

The file `releases/<snapshot_id>.json` (`DATA-36`). It holds what the snapshot names: its lineage (`provenance`), its description, and each of its tables at its version, with the tag that pins it, which can be the one of an earlier snapshot. It also holds its publication (`release`), with the name that the dataset had then (`DATA-37`).

```json
{
  "manifest_version": 1,
  "dataset_id": "ds_01J...",
  "snapshot_id": "snap_01J...",
  "parent_snapshot_id": "snap_01J...",
  "created_at": "2026-11-24T18:30:00.000000Z",
  "spec_version": 7,
  "release": {
    "name": "policy-training-v3",
    "published_at": "2026-11-25T09:00:00.000000Z",
    "published_by": "user:alice",
    "message": "QA-approved release for policy training v3"
  },
  "metadata": {
    "name": "pickplace_fleet_v3",
    "description": "Multi-camera manipulation episodes",
    "workspace": "video"
  },
  "provenance": {
    "operation": "edit",
    "actor": "user:bob",
    "job_id": null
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

The `arrow_schema` of each table is left empty in this example.

## Open questions

- **How far apart the keyframes of a playback copy are.** The distance also says which videos are slow to seek (`DATA-81`, `DATA-82`, targets). PM-252 measures it on a real recording, the speed of a jump against the size of the file, and chooses the codec and the quality of the copy with it. Until then, no code fixes a number.
- **Compaction copies the media.** `DATA-22` (target) and [ARCH-12](./overview.md#data-plane) (target) expect a compaction to leave the media where they are, and Lance, up to 15.0.0, writes every blob again, of any size. `DATA-83` (target) leaves `videos` out. Undecided for the images, the frames and the point clouds, whose many small rows need a compaction to stay fast to scan.
- **Draft-branch staging for multi-hour bulk jobs.** Should the other long-running batch jobs (pre-annotation, tracking) continue committing directly to `main` via short per-chunk leases (`DATA-41`), as an import does (`DATA-69`), or stage on an isolated dataset branch and merge into `main` on completion — and if merged, what resolves conflicts when a person edited the same record meanwhile?
- **Snapshot retention, garbage collection and backups.** What are the default TTL and count limits for retaining `draft` snapshots (for example, 7 days or the last 20 snapshots, with a minimum 1-hour active-reader grace period), and does `cleanup_old_versions` run on a schedule or at the end of compaction jobs? A backup of the production database (`DATA-36`) names versions of the Lance tables that garbage collection may have removed since: how old a backup can a deployment restore, and does the retention follow it? A backup is behind the storage in three other ways. A dataset whose files the clean-up of the trash removed since is back, with no folder (`DATA-79`). The fencing tokens issued since would be issued twice (`DATA-39`). And the storage holds the manifests of releases that the backup does not know: a release exists for its readers, and not for Pixano, and garbage collection would take the tags of its tables for what a crash left (`DATA-49`).
- **A commit that lasts longer than a save waits.** A commit writes its Lance tables under the lease (`DATA-35`), and an interactive save waits 3 seconds for it (`DATA-41`). On a local disk that is enough: measured on 2026-12-28, 256 MiB, the bound of an import's flush, are written in 0.2 s, and 2 GiB of video are written and read back in 2.3 s. On S3, or for one record of several GB, a commit can last longer, and the save is answered 409. Does the app send the save again by itself until it passes? Or does a writer first write its files without the lease, and take it only to make them part of the tables, which amends `DATA-35`?
- **Compaction and index-refresh triggers.** Which exact thresholds enqueue a background `compact` worker job (fragment count, deleted-row ratio, unindexed-row delta, or post-job finalization)?
- **Relations and events full contract (`PIX-66`).** Once the French `PIX-66` document is translated and reviewed: directed versus symmetric relations, N-ary/role-attributed participants, event taxonomies, and whether relations and events enter the review queue.
- **Two meanings of `frame_id`.** A `BBox3D` names its coordinate frame `frame_id` (`DATA-18`, target), and every per-image annotation, `BBox3D` included, names the row of its image so (`PerFrameAnnotation`). One column cannot hold both: which of the two takes another name?
- **The origin of an episode's clock.** A driving log of 123D gives its times in `utc_epoch`. With MP4 cameras, its record is `episode_relative` (`DATA-11`, target), and the instant that its times count from has to be kept, to the nanosecond, for the import to lose nothing. Where: in a column of the record? Nothing imports 123D yet.
- **Moving sensors and cross-dataset HD maps (123D and robotics).** Should moving sensors (robot wrist cameras, gimbals) store time-varying extrinsics as a `timeseries` pose stream linked from `sensor_calibrations`? And should HD maps always live inside each dataset's `map_elements` table, or also be shareable across multiple datasets in the catalogue?
- **LeRobot v3 `image`-dtype parquet columns and browser video codecs.** How should LeRobot datasets that embed raw PNG/JPEG frames inside Parquet columns (instead of MP4 shards) be ingested into `videos` vs `sequence_frames`, and how does AV1 playback for the legacy app align with the video-codec open question in [`specs/architecture/overview.md`](./overview.md#open-questions)?
- **Lance Namespace REST.** Mirroring [`specs/architecture/overview.md`](./overview.md#open-questions): should the catalogue also expose `lance-namespace` REST endpoints so Spark, Ray, and DuckDB open Pixano datasets by URI?
- **Incremental follow-up deltas (embeddings and statistics).** How should `add`-mode imports diff against `parent_snapshot_id` so follow-up embeddings and statistics jobs compute only newly added media and records instead of recomputing the entire dataset?
- **Partitioning at extreme scale (>100M rows).** Do very large tables (`bboxes`, `masks`, `timeseries`, `embeddings`) stay single Lance tables relying on fragment layout and scalar/vector indexes, or require logical partitioning (by `split` or ingestion epoch) for localized compaction?
- **Where the runs of the jobs are named.** Do the rows that a job writes name their run in `provenance_runs` (`DATA-5`, `DATA-16`, targets)? The list of `DATA-54` leaves that Lance table out, so an import does not create it (IO-106, target), and [JOB-162](./jobs.md#writing-into-a-dataset) (target) forbids a job to. Does it join the list? And does it copy what the worker's history of the runs keeps in PostgreSQL ([JOB-163](./jobs.md#the-history-of-the-runs), target), so that a published release says how its rows were made without the database?
- **A dataset of another layout version in the library.** After an upgrade, the catalogue can hold datasets that the new release refuses (`DATA-65`, target). Does the library show such a dataset, with its version and a word to delete it and import it again, or leave it out, as today, so that a person deletes it from the command line? A dataset made before the catalogue is not named in it, so nothing refuses it either (`DATA-32`, target): how does a person learn that its folder is there? A dataset whose source is lost can only come back from an export that its own release makes. Once the catalogue describes the datasets (`DATA-33`, target), that export has to be made before `pixano init` migrates the database: does `pixano init` say so first? A published release is refused too, although it is kept for years so that a training can be done again (`DATA-37`): is it read with the release of Pixano that made it, or does its manifest let a later one read it? `DATA-65` would then bind the datasets of the catalogue alone, and a loader would go by the `manifest_version` and the Arrow schemas of the manifest (`DATA-9`), so that an upgrade of Pixano stops no training.
- **The snapshots of a dataset that people edit.** The catalogue is reached in steps, and an import commits a snapshot (`DATA-69`) before every write does (`DATA-35`). Between the two, what does the current snapshot of a dataset say of the rows that a person or a job wrote since: does it pin the versions it was committed with, or does it follow the latest version of each table until the next commit? It happens during an import too, since people work while it adds its records (`DATA-69`). And how does the next writer tell those rows, which it must keep, from what an uncommitted write left, which it must not (`DATA-35`)?
- **The other changes of an attribute.** `DATA-80` (target) adds an attribute to the entities of a dataset. Undecided: how a person renames one, removes it or changes its type, and whether they can add one to the records, where only the import that makes a dataset declares them today ([IO-8](./import-export.md#the-import-spec)) and no screen fills them.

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
- 2026-12-23: decided by @jrabary: the debt of the storage in files goes, with no backward compatibility. A release of Pixano opens only the datasets of its own layout version, for good, where that held until the layout was stable (DATA-65 amended): DATA-52 and DATA-53, which kept older datasets readable and migrated them, are removed, and DATA-51 no longer tells the history of the versions. Every table of a dataset is created with it, and nothing completes a dataset that exists (DATA-54, DATA-42 and DATA-46 amended). The description of a dataset is rows of the catalogue, its embedding spaces included, where a manifest written at each commit was to replace the seven files (DATA-33, DATA-34, DATA-35 and DATA-43 amended; DATA-9, DATA-26, DATA-29, DATA-62 and DATA-66 follow). Only a published release has a manifest, written after its transaction, so the commit marker and the conditional write of a manifest are removed (DATA-36 and DATA-37 amended, DATA-40 and DATA-68 removed), and the catalogue is recovered from a backup, no longer rebuilt from the storage. DATA-32, DATA-67, DATA-69, DATA-70 and DATA-71 are shorter and keep their decisions. The on-disk layout, the history of the versions and the inventory of the reads that write leave the spec. Three open questions are closed: what the storage alone tells, a manifest that a crash left, and a new table family in the datasets that exist, whose part on `provenance_runs` stays. Proposed here, for @jrabary to approve: until it gets its work over HTTP, the worker reads and changes the description in the production database (DATA-33); from Python, a folder opens only as a published release (DATA-36); the bookmarks and the preview are rows of the catalogue (DATA-33); a tag stays as long as a retained snapshot names its version (DATA-34); a manifest is deleted before the versions that it names lose their tags (DATA-36); an `overwrite` may replace a dataset that is refused (DATA-65) ([#931](https://github.com/pixano/pixano/pull/931)).
- 2026-12-25: decided by @jrabary: a dataset that was replaced is recognised by its incarnation in the catalogue, never by its folder (DATA-67 amended), where a write came to compare the device, the inode and the creation time of folders. Proposed here, for @jrabary to approve: Pixano does not look for a folder that something else changes while it runs, so a backup is put back with Pixano stopped. Decided by @jrabary too: the statistics that people compose are rows of the production database ([JOB-131](./jobs.md#the-statistics-kind), target), so the startup of `pixano-api` creates no Lance table for them (DATA-54 amended). Asked by the review, for @jrabary to approve: the check that writes a missing manifest also deletes the one of a deleted release, and a release is kept from the transaction that publishes it (DATA-36 amended); publishing records who and when on the snapshot, and makes no other one (DATA-37 amended); a snapshot names the tag of each version, and a Lance table stays while a retained snapshot names it, the one of a deleted embedding space too (DATA-34 and DATA-43 amended); garbage collection removes the tags that a crash left, and the Lance table of a deleted embedding space, under the write lease (DATA-49 amended); the layout version is kept for each incarnation (DATA-32 and DATA-51 amended); the bookmarks, the name and the state of a collection change without a lease (DATA-33 and DATA-39 amended). The commits that write images, frames, videos or point clouds make the preview of the dataset, since a read may not (new DATA-72) ([#931](https://github.com/pixano/pixano/pull/931)).
- 2026-12-27: decided by @jrabary: every image of a video has a time, from its source or from its number ÷ the fps, and for an MP4 the one written in the file, counted from the start of its window (DATA-73 and DATA-76, new). Every annotation of a video stores the time of its image, which Pixano fills in, beside the number (DATA-75, new; DATA-18 and DATA-20 amended). A time finds the nearest image, never the last one before (DATA-74, new). Proposed here, for @jrabary to approve: an annotation has no clock domain of its own, and the views and time series of a record share one (DATA-11 amended); the images of an MP4 are numbered from the start of their window, whose bounds hold to 1 ms, and the times are read in the file once, then kept in the row (DATA-76); dynamic states and the embeddings of a video's images carry the time too (DATA-75); a relation that always holds spans the whole video (DATA-20); the earlier image wins at equal distance, and a time further from the video than the mean gap between its images finds none (DATA-74). Asked by @jrabary in the review: the row of an MP4 at a URI holds its duration and its fps, as that of an embedded one does (DATA-13 and DATA-23 amended). Also from the review: a time beyond 2⁵³ − 1 is a string in JSON (DATA-11). The starts and ends of intervals are indexed (DATA-46 amended). Two open questions follow: which of its two meanings `frame_id` keeps, and where the origin of an episode's clock is kept ([#939](https://github.com/pixano/pixano/pull/939)).
- 2026-12-27: decided by @jrabary: a dataset is created, filled or deleted, and nothing replaces one in place (DATA-69 amended, DATA-70 removed). A person deletes a dataset after a message that protects it, it leaves the library at once, and it can be restored for 30 days (DATA-77 and DATA-78, new; DATA-32 amended). Proposed here, for @jrabary to approve: the exact name is typed, after the number of records and of annotations; a deletion is refused while an import or a job writes, while the dataset is open for collection, or while it holds a published release; whoever reaches Pixano may delete and restore until callers are authenticated (DATA-78); the name is free at once, and a restore takes another name when it has to (DATA-77); a command alone removes files, neither a route nor a job, until callers are authenticated, and it takes a dataset before 30 days only by its ID and its name, for the one deletion that was confirmed (DATA-79, new); the manifest of a release that was deleted or archived is still deleted once its dataset is in the trash (DATA-36 amended). A dataset no longer has incarnations: they were made for `overwrite`, and an ID that is never given twice says as much (DATA-33, DATA-35, DATA-49, DATA-51, DATA-67 and DATA-71 amended). A dataset of another layout version can be deleted, where an `overwrite` import could replace it (DATA-65 amended). Two open questions are closed: a dataset that is deleted, and when a build is dead ([#941](https://github.com/pixano/pixano/pull/941)).
- 2026-12-28: decided by @jrabary: a person declares the attributes of an object when they make a dataset, or at any time after, and none is required (DATA-80, new). Proposed here, for @jrabary to approve: an attribute holds a text, a whole number, a decimal number, a yes-or-no or a list of them; an object without a value holds `null`; a name has the form of a statistic's column, and is refused when the entities or Pixano use it; a crash leaves nothing that is read, and adding the attribute again finishes the work (DATA-80). An empty dataset of images holds its `images` table from its creation (DATA-54 amended). Decided by @jrabary the same day: an `add` import into an empty dataset commits its records as a `create` import does (DATA-69 and DATA-71 amended). A new open question keeps what is left: renaming, removing or retyping an attribute, and those of a record ([#943](https://github.com/pixano/pixano/pull/943)).
- 2026-12-28: decided by @jrabary: no import stops people from working in a dataset. Every import adds its records by commits, holds the dataset for each one only, and keeps a commit record, where only a `create` import and the first fill of an empty dataset did (DATA-69 and DATA-71 amended; [IO-54](./import-export.md#add-and-replace) and [IO-55](./import-export.md#add-and-replace), targets). Proposed here, for @jrabary to approve: a person's save waits for the write lock as it is to wait for the lease that replaces it (DATA-41 amended); a row created again under the id of a deleted one has a `created_at` of its own (DATA-17 amended). A new open question asks what a save does when a commit lasts longer than it waits ([#944](https://github.com/pixano/pixano/pull/944)).
- 2026-12-29: decided by @jrabary: the source decides how its images in time are kept, a video file as a video and a folder of images as images, and nothing cuts a video into images (DATA-23 amended). A video is stored as it is, and one that is slow to seek gets a copy that a job encodes again, with the same images at the same times, beside the original, which is kept (DATA-82, new). This closes the open question on the videos that are not made for random access. Proposed here, for @jrabary to approve: the copy is a second blob column of the row, and a video at a URI has none (DATA-82); a video is judged by its longest distance between keyframes, read in its file without decoding and kept in its row (DATA-81, new); the times come from the file of the video, whatever its container; in one that gives none, from the place of each image in the whole file, and one whose times or order cannot be known without decoding is refused (DATA-73 and DATA-76 amended); nothing compacts `videos` while Lance writes the blobs again (DATA-83, new; DATA-49 amended); an attribute that a dataset adds to its videos takes no name of Pixano's, `src` included (DATA-84, new); the videos take layout version `7`, and a change that merges after a higher version takes the next free number (DATA-51 amended). Two open questions follow: the distance itself, which PM-252 measures, and the compaction of the other media ([#951](https://github.com/pixano/pixano/pull/951)).
- 2026-12-30: proposed here, for @jrabary to approve: pixel values take layout version `7`, since the description in the catalogue took `6` before them and their code merges before that of the videos, which take `8` (DATA-51 amended); they are kept in the row of their view in the catalogue, where they were to be in `info.json` (DATA-62 amended) ([#954](https://github.com/pixano/pixano/pull/954)).
