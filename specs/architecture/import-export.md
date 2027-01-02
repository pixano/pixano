# Import and export

**Status:** Draft
**Owner:** @vmulet-benzo
**Last agreed change:** 2027-01-02
**Covers:** `src/pixano/datasets/io/`, `src/pixano/cli/data.py`, `src/pixano/api/routers/data_io.py`

## Purpose and concepts

Import brings data that lives outside Pixano into a dataset of its library: a folder of images, videos or texts, a Pixano JSONL folder, a COCO folder, a LeRobot dataset on disk or on the Hugging Face Hub. Export writes a dataset back to files, in Pixano JSONL or in COCO.

Both go through one core, the package `pixano.datasets.io`. The command line (`pixano data`), the REST routes under `/io` and the Python API (`analyze`, `import_dataset`, `export_dataset`) are thin shells over it.

An import runs in three steps. **Analyze** reads the source, writes to no dataset, and returns a plan. A person or a script **confirms** the plan. **Ingest** then streams the source into the dataset, one flush at a time, and records a checkpoint after each flush, so that a stopped import can resume.

What this spec does not cover:

- What the rows of a dataset hold: the views, the entities, the annotations, their Lance tables, `spec_version`, the time window of a video, `storage_mode`, the scalar indexes, the previews. That is [`data-model.md`](./data-model.md) (`DATA`).
- The import wizard and the import tray of the legacy app. That is the spec of the legacy app, `legacy-app.md` (`UI`), not written yet.
- The job queue of `pixano-worker`, where an import queues its follow-up jobs, and how those jobs run. That is [`jobs.md`](./jobs.md) (`JOB`).

This spec obeys every rule of [`overview.md`](./overview.md) ([ARCH-1](./overview.md#between-the-specs)). Several of them are targets that import and export do not meet yet. Import and export are to be jobs of the queue, with their state in the production database and no thread in the app ([ARCH-5](./overview.md#control-plane), [ARCH-8](./overview.md#control-plane), [ARCH-23](./overview.md#execution-plane)). Every deployment is to run a production database and a worker, with no mode without them ([ARCH-2](./overview.md#topology-and-deployment)), and only the SQL layer of `pixano` is to connect to that database, in `pixano-api` and in the `pixano data` commands ([ARCH-6](./overview.md#control-plane)). Their writes are to hold a write lease ([ARCH-14](./overview.md#data-plane)). An export is to be addressed by a snapshot ([ARCH-18](./overview.md#data-plane)). The paths and the uploads they take are to be bounded ([ARCH-38](./overview.md#security), [ARCH-39](./overview.md#security)). Opening or listing is to write nothing ([ARCH-15](./overview.md#data-plane)). No feature is to depend on a path of the server's machine ([ARCH-54](./overview.md#repository-packages-and-frontend)), while the routes take a source as such a path and an upload session answers one. The same holds of the targets of [`data-model.md`](./data-model.md) that import and export do not meet yet: a URI a dataset holds is to be `https://` or `s3://` ([DATA-22](./data-model.md)); a video is never to be exploded into frames ([DATA-23](./data-model.md)); a write is to commit through a snapshot, under a lease held only during its commit, never under a file lock ([DATA-35](./data-model.md), [DATA-39](./data-model.md), [DATA-41](./data-model.md)); a dataset is to be a row of the catalogue, named by an ID that Pixano chooses, in a folder made from that ID, an import is to add its records as they come, a `create` one to a dataset that it shows at once, with no rename, and no import is to replace a dataset ([DATA-32](./data-model.md#storage-roots-platform-and-catalogue), [DATA-67](./data-model.md#storage-roots-platform-and-catalogue), [DATA-69](./data-model.md#snapshots-manifests-and-lineage)); reading or listing is to write nothing ([DATA-42](./data-model.md)); compaction and the cleanup of old versions are to be maintenance jobs ([DATA-49](./data-model.md)). This spec describes the code as it is, and decides nothing against them ([SPEC-14](../README.md#rules)). Where one of its rules rests on a mechanism that one of these targets replaces, the rule says until when it holds, or the mechanism is written in its Why or in a section that describes today's code, never as a rule of its own.

The words this spec uses:

- A **source** is what an import reads: a local directory, or a dataset id on the Hugging Face Hub.
- A **format** is a way to lay data out in files. Each one is a `DataFormat` record in the format registry: `pixano_jsonl`, `coco`, `lerobot`, or a plug-in.
- An **importer** is the class of a format that reads a source (`DatasetImporter`). An **exporter** writes a dataset in a format.
- An **import spec** is the declarative description of one import (`ImportSpec`), often read from a `dataset.yaml` file. An **export spec** (`ExportSpec`) describes one export.
- A **plan** (`ImportPlan`) is what analyze returns: the counts, the schema the import will create, the findings, a few previews and the fingerprints of the source and of the import spec.
- A **finding** is one problem that analyze found, an error or a warning, with where it found it.
- The **mode** of an import is `create` or `add` (IO-53).
- The **media mode** is `embed` (the bytes of a medium go into the dataset) or `uri` (the row keeps a URI that a browser fetches).
- A **Lance table** is a table that Lance (LanceDB) stores. Each table of a dataset is one, in the dataset's folder: `records`, the views, `entities`, the annotations, the statistics. A table this spec does not qualify is a Lance table of a dataset. Today the job store keeps its jobs and plans in **SQLite tables**, and this spec names them so.
- A **flush** is one write of buffered rows to the dataset. A **cursor** is the position of the importer after a committed flush.
- **Staging** is the folder where an import builds a new dataset, outside the library (IO-56).
- The **job store** is where the import and export jobs of a data directory are recorded, with the embeddings jobs that the app runs in its own threads.
- A **follow-up** is a job of the worker's queue that an import asks for, to run once its data is in: the embeddings job, the default statistics job, the job that makes the playback copies (IO-154, target).
- An **upload session** is a folder of the data directory that receives a source a browser sends file by file.
- The **review selection** of an export is the list of review statuses whose model annotations it keeps.

## Rules

### Formats and their plug-ins

**IO-1.** Every import and every export MUST go through `pixano.datasets.io`. The command line, the REST routes and the Python API MUST build the same `ImportSpec` or `ExportSpec`, and MUST NOT have an import or export path of their own.

_Why:_ one core means one behaviour. An interface that imports its own way drifts from the others, as the import of 0.7 did.

**IO-2.** A format MUST be one `DataFormat` record: its name, its title, its importer, its exporter, its options model, its capabilities and its detection. The registry MUST hold the built-in formats and the records found through the entry points of the group `pixano.formats` ([ARCH-17](./overview.md#data-plane)). A plug-in that fails to load MUST be skipped with a warning. A second format of the same name MUST be refused.

_Why:_ a lab adds the format of its robots by installing a package. One broken plug-in must not take the other formats down.

**IO-3 (target).** An export MUST find its exporter through the registry, so that a plug-in can add an export format as it adds an import format ([ARCH-17](./overview.md#data-plane)).

_Why:_ ARCH-17 makes a format a plug-in in both directions. ARCH-17 carries no mark `(target)`, though the code does not meet its export half: a spec PR of `overview.md` is to mark it.

_Today:_ `export_dataset` knows `pixano_jsonl` and `coco` by name and refuses any other. No built-in record sets `exporter_cls`, and `GET /io/formats` answers `can_export` for those two names only (`src/pixano/datasets/io/api.py`, `src/pixano/api/routers/data_io.py`).

**IO-4.** An importer MUST implement `probe`, `analyze` and `iter_batches`, and MUST NOT write to a dataset. The import engine (`ImportEngine`) MUST be the only writer. `iter_batches` MUST yield bundles of rows per table (`BatchBundle`), as Pydantic rows or Arrow batches, each with the cursor after it: there is no per-sample intermediate form. An importer MUST yield its rows in an order that does not change from one run to the next: sorted files, sorted lines. Once [DATA-69](./data-model.md#snapshots-manifests-and-lineage) (target) is reached, a bundle MUST hold whole records, one at least: each record with every row that names it, in every table. The engine MUST end the import in `error` when a row names a record that is not in its bundle, and the test case that Pixano ships for importers MUST check the same.

_Why:_ with one writer, atomicity, resume and integrity checks are written once. A stable order is what lets a resume start again at a cursor. Rows per table are what the engine writes, and Arrow batches let a large format skip building one Pydantic row each. A record that comes in one piece needs no sign that it is complete: the engine can commit after any bundle, and nobody opens half a record. The importers of Pixano all do so already: one bundle per JSONL line, per COCO image, per LeRobot episode. A test does not, and gives a record, its image and its entity in three bundles (`test_resumed_arrow_children_resolve_previously_committed_parents`, `tests/datasets/io/test_checkpoints.py`): it changes with the code of DATA-69.

**IO-5.** When the import spec says `format: auto`, the registry MUST ask every format to detect the source and take the one most confident match. No match, or two matches equally confident, MUST raise `FormatDetectionError` with the candidates. Detection MUST NOT guess. The built-in formats MUST detect on what follows. `lerobot`: a `meta/info.json` that names `codebase_version` and `fps`, or a Hub dataset id (which Hub ids a REST route takes is an [open question](#open-questions)). `pixano_jsonl`: a `dataset.yaml` at the root, a `$pixano` header, a `<split>/metadata.jsonl`, or, least confident, media files with no metadata. `coco`: an `instances_<split>.json` file.

_Why:_ a guessed format imports the wrong thing without a word. An explicit error asks the person to say which.

**IO-6.** The REST routes MUST NOT run user Python. A custom importer (`--importer file.py:Class`) and a `DatasetInfo` read from a Python file (`--info-py file.py:attr`) MUST be reachable from the command line and the Python API only. A format reaches the interface by being installed as a plug-in.

_Why:_ a server that runs code a client names runs anyone's code. An installed plug-in is code the deployment chose.

### The import spec

**IO-7.** One import MUST be described by one `ImportSpec`, whatever builds it: a `dataset.yaml` file, the flags of the command line, the body of a REST request or the arguments of a Python call. A key outside [the keys of the import spec](#the-keys-of-the-import-spec) MUST be refused (inside `schema`, IO-133). The keys of `options` belong to the format (IO-13). The command line MUST read `--spec`, else the `dataset.yaml` at the root of the source, then apply its flags over it (IO-100). The REST routes MUST merge the request's spec over the source's `dataset.yaml`; whether they take its `mode` is an [open question](#open-questions).

_Why:_ the same file then imports the same way from the interface, the command line and a script. Today the routes take every key of the `dataset.yaml` that the request does not give, `mode` included (`_spec_payload_for_source`, `src/pixano/api/routers/data_io.py`).

**IO-133 (target).** Inside `schema`, a key of a view, of a slot, or of `record`, `entity` and `entity_dynamic_state`, other than `kind`, `attrs` and the `pixel_values` of a view (IO-144, target), MUST be refused.

_Why:_ the import spec is strict (IO-7): a misspelled `atrs` would otherwise import a view without its attributes, and no word.

_Today:_ `SchemaSpec` refuses a key at its own level only. Inside each mapping it reads `kind` and `attrs`, and ignores any other key (`SchemaSpec.compile`, `src/pixano/datasets/io/spec.py`).

**IO-156 (target).** Analyze MUST make an error finding of an attribute of a video whose name Pixano keeps for itself ([DATA-84](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target), whatever the format, and whether `schema` or `schema_manifest` declares it. The finding MUST name the view and the attribute, and say to give it another name. The columns that a `schema_manifest` holds because Pixano gives them to every video are not such attributes.

_Why:_ found at analyze, the name costs a line to change. Found later, it is in every row.

_Today:_ see DATA-84.

**IO-144 (target).** An import MUST take the pixel values of a view ([DATA-62](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target) from its import spec, as the key `pixel_values` of that view in `schema` or in `schema_manifest`, or from the schema that its format supplies (IO-8). It MUST read there a string of decimal digits as the whole number that it writes ([DATA-66](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target). Analyze MUST make an error finding of pixel values that DATA-62 does not allow, and of pixel values on a view that holds neither images nor frames. The plan MUST show them with the schema (IO-15), and the `pixano_jsonl` exporter MUST write them in its `dataset.yaml` (IO-40).

_Why:_ the person who imports knows the sensor, and most files do not say it. Declared in the import spec, the type and the range of a view are known before its first image is opened, by the import and by all that follows. COCO has no place for them: the import of a COCO export takes them from its own import spec.

_Today:_ an import reads the class and the fields of a view and drops any other key without a word, in `schema` (IO-133) as in `schema_manifest` (`_deserialize_table_schema`, `src/pixano/datasets/dataset_schema.py`): pixel values declared in either never reach the dataset.

**IO-8.** The schema an import declares MUST come from one of three places, in this order: `schema_manifest`, copied as it is; the `schema` shorthand, compiled over the preset of the workspace; the preset of the workspace alone. A format with a schema of its own (COCO, LeRobot) MUST supply it when the import spec declares none. For any other format, an `add` import that declares none takes the schema of its dataset (IO-151, target). The types a shorthand can declare MUST be the field types that the description of a dataset holds, other than a fixed-size vector, each alone or as a list; a fixed-size vector needs `schema_manifest`. A field of type `dict` MUST need a custom importer. That schema MUST give the dataset its views and the classes of the slots it declares. IO-106 (target) adds the Lance tables of [DATA-54](./data-model.md) whose slots it does not declare.

_Why:_ the common cases need no Python. `schema_manifest` is the way to carry back, exactly, a schema the shorthand cannot write. The architecture of 0.8.0 bounds the shorthand by the types of `_MANIFEST_TYPES` (`src/pixano/datasets/dataset_schema.py`), `NDArrayFloat` included; `info.json` also stores a fixed-size vector, outside them. Since 2026-11-30, `info.json` also records whether a field may be null, which the shorthand has no key for (IO-138).

**IO-106 (target).** A `create` import MUST create with its dataset, through `Dataset.create`, every Lance table of [DATA-54](./data-model.md), each declared in the description of the dataset, whatever its schema declares. Each one is empty when the import writes none of its rows, and takes its family's base schema when the schema does not declare its slot. The slots the schema declares (IO-8) MUST still decide their classes, and which kinds of annotation the import reads from its source and checks. COCO imports, of the boxes, masks and keypoints of IO-42, only the kinds declared. JSONL refuses a kind its schema does not declare, and derives tracklets only when its schema declares `tracklet` ([the grammar](#pixano-jsonl-v2-grammar)). An `add` import creates none of these Lance tables: the dataset it writes into holds them already.

_Why:_ a dataset an import made is then ready for every annotation and every job, and no job or request has to create a Lance table in it ([DATA-54](./data-model.md)). Even when it runs as a job of the queue ([ARCH-23](./overview.md#execution-plane), target), an import creates them in a dataset that does not exist yet, which [JOB-162](./jobs.md#writing-into-a-dataset) (target) does not forbid. The schema stays the person's choice of what to import.

_Today:_ `create` and `overwrite` create them all (`Dataset.create`, `src/pixano/datasets/dataset.py`). An `add` import into a dataset made before that creates none: a row whose Lance table the dataset lacks fails the import partway through a flush, after the rows of the flush's other Lance tables are written (`ImportEngine`, `src/pixano/datasets/io/engine.py`; `Dataset.merge_records`, `src/pixano/datasets/dataset.py`).

**IO-9.** When the import spec declares no schema, analyze MUST infer it, or take it from the dataset that an `add` import fills (IO-151, target), and show it in the plan. Ingest MUST NOT infer anything that the plan did not show.

_Why:_ an inference shown before the import can be corrected. One made silently during the import cannot.

**IO-151 (target).** When the import spec of an `add` import declares no schema, the import MUST take the one of its dataset, as the description holds it: its views, its attributes and every kind of annotation, since every dataset holds them all ([DATA-54](./data-model.md#core-data-model-canonical-tables-and-pure-schemas), target). It MUST do so for a dataset that holds no record too, and for one that never held any. When no dataset has the name, IO-150 (target) says what the plan holds. Analyze MUST read the source as if the import spec declared that schema (IO-37, IO-38, IO-152), and MUST NOT require a kind of annotation or a tool from the person. A format with a schema of its own still supplies it (IO-8), and IO-126 (target) compares it with that of the dataset.

_Why:_ the person said what the dataset holds when they made it ([API-96](./rest-api.md#the-datasets), target): asked again, they could only give the same answer or a wrong one. A schema inferred from the folder can name views that the dataset does not have, such as `cats` and `dogs` for a folder that holds these two, and IO-126 would refuse images that the dataset can take.

_Today:_ an `add` import makes its schema as a `create` import does, from its import spec, from its folder or from the preset of its workspace (`PixanoJsonlImporter.resolve_info`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`), and nothing compares it with that of the dataset. For raw media, the import wizard refuses to go on without an annotation tool (`validateRawSchemaFields`, `ui/apps/pixano/src/components/library/import-wizard/rawSchema.ts`).

**IO-10.** An import spec MUST NOT declare the statistics Lance tables, `record_statistics` and `entity_statistics`, and an import MUST NOT write a row into them, nor add a column to them. IO-106 (target) has an import create both empty, with the dataset. Until then, an import creates neither.

_Why:_ statistics are computed from a dataset, and computed again on another ([DATA-45](./data-model.md)).

**IO-11 (target).** The `defaults` of an import spec (the source of the annotations it creates) MUST apply to every line that does not set them, as the header of a JSONL file does.

_Why:_ a `dataset.yaml` that names the source once keeps every line short.

_Today:_ `ImportSpec.defaults` is accepted and never read. Only the header of a JSONL file sets defaults (`src/pixano/datasets/io/spec.py`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`).

**IO-12 (target).** With `ids.policy: explicit`, an import MUST refuse a line, an entity or an annotation that carries no `id`.

_Why:_ a person who wants identities that survive an edit of the file must be told where one is missing, not get a derived one.

_Today:_ `IdPolicy.policy` is accepted and never read: ids are derived whatever it says (`src/pixano/datasets/io/spec.py`).

**IO-13 (target).** An import MUST validate `options` against the options model of its format (`params_model`), and MUST refuse a key that model does not know. The options model of `pixano_jsonl` MUST declare `include_record_fields` and `review_statuses`, which an export records in its `dataset.yaml` (IO-88, IO-90), as keys an import accepts and ignores.

_Why:_ a misspelled option, such as `max_frame_per_video`, would otherwise import with its default and no word, against the strictness of the rest of the import spec (IO-7, IO-30). The options model is also what draws the options of a form and the flags of the command line. Declaring the two keys of an export keeps an exported `dataset.yaml` a valid import spec, as IO-40 and IO-96 need.

_Today:_ every built-in format keeps `EmptyParams`. The importers read `options` with `.get()`, and a key they do not know is ignored (`src/pixano/datasets/io/registry.py`, `src/pixano/datasets/io/formats/*/importer.py`, `src/pixano/datasets/io/formats/pixano_jsonl/media_only.py`).

### Analysis and the plan

**IO-14.** Analyze MUST NOT write to any dataset, and MUST read the source with the same parser as ingest.

_Why:_ what was checked is then what gets imported. The import of 0.7 checked with one parser and built with another.

**IO-15.** The plan MUST be one JSON document: the format and the version of its importer, the records per split, the schema the import will create (once IO-106, target, is reached, whether that is every slot or the slots the import declared is an [open question](#open-questions)), the findings, a few previews, the estimated media size where it applies, and the fingerprints. The command line MUST print it, and the REST routes MUST give it to a client as it is.

_Why:_ the command line and the wizard then show the same plan, and a script can read it. Today `POST /io/analyze` analyzes the source within its request and answers the plan (`src/pixano/api/routers/data_io.py`). Under [ARCH-23](./overview.md#execution-plane) (target), a long analysis is work of the job queue, not of a request.

**IO-136.** Removed on 2026-12-05 ([#886](https://github.com/pixano/pixano/pull/886)): whether the plan shows the mode and the dataset of an import, the wizard always sends its mode, or the routes stop taking `mode` from a source's `dataset.yaml`, is undecided, and is an [open question](#open-questions).

**IO-16.** A finding MUST carry a code, a severity, a count, a few samples with where each was found (file, line, JSON pointer, record key) and a suggestion. A plan with an error finding MUST NOT be imported. What an error that ends an import must be is IO-116 (target), and how it reaches its job and its client is an [open question](#open-questions).

_Why:_ a person fixes a source from a precise location, not from a stack trace in the middle of an import.

**IO-116 (target).** An error that ends an import MUST be a `PixanoDataError`, with its location (`Provenance`) when it has one: the engine MUST wrap as one the errors of integrity and of the write lock that it meets.

_Why:_ a person fixes a source from a precise location. The architecture of 0.8.0 made every error of the engine typed, carrying its `Provenance`. How an error that is none reaches the job and its clients is an [open question](#open-questions).

_Today:_ the errors and importers of `pixano.datasets.io` raise `PixanoDataError` (`src/pixano/datasets/io/errors.py`), but the engine lets through `DatasetIntegrityError` and `DatasetBusyError`, which are not one (`src/pixano/datasets/utils/errors.py`), and errors of parsing such as a `ValueError`.

**IO-17.** A source that holds no record to import MUST be an error finding (`empty_source`), not an empty dataset.

_Why:_ an empty dataset reads as a success. A wrong layout or a stray `metadata.jsonl` must say so. A person who wants an empty dataset makes one on purpose ([API-96](./rest-api.md#the-datasets), target).

**IO-18.** Analyze MUST check every line of the metadata it reads (IO-14), and MUST say in its plan whether it read them all. It MUST probe a bounded number of media files, and keep a bounded number of previews ([the constants](#the-constants-today)).

_Why:_ what analyze read is checked before the import starts, while probing media, the slow part, stays bounded. How much of the metadata analyze reads is IO-124 (target), and which media it probes first, IO-145 (target).

**IO-124 (target).** Analyze started by a REST route MUST read a bounded part of the metadata by default, and mark the totals of its plan as estimates. Analyze from the command line MAY read every line.

_Why:_ the architecture of 0.8.0, accepted on 2026-07-05, made analyze bounded: no unbounded counting of lines in a request, with the full scan left to the command line's `--dry-run`. A source of millions of lines must not hold a request. An error in a line past the bound then escapes the guard of IO-16 and ends the import at ingest (IO-116).

_Today:_ analyze reads every line wherever it runs: `AnalyzeLimits.max_lines` and `max_bytes` exist, and are unset by default (`src/pixano/datasets/io/plan.py`). Its totals are exact.

**IO-19.** An import MUST run the plan it was analyzed with. The plan MUST carry the fingerprint of the import spec and, when its importer gives one, of the source. When either changed since the analysis, the import MUST fail with `PlanMismatchError`, and the person analyzes again. The fingerprint of a local source MUST cover the paths, sizes, modification times and file identities of the source and of the local media it names, without reading the bytes. The fingerprint of a Hub source MUST be the commit it was read at. What an import does when its importer cannot compute the fingerprint of its source is an [open question](#open-questions).

_Why:_ a plan describes one source in one state. A source changed after its review would import what nobody reviewed. An importer that gives no fingerprint of its source, as a plug-in that keeps the default `source_fingerprint` does, has no such guard, and cannot resume (IO-61).

**IO-150 (target).** The plan of an `add` import MUST carry the ID of the dataset that it was analyzed against. When no dataset has the name that the import was given, analyze MUST still answer a plan, which a client can save: it carries no ID, its schema is the one that the source gives (IO-9), and an error finding, `dataset_not_found`, names the dataset. While no dataset has the name, a REST request to import that plan MUST be answered 404 with a message that names the dataset, whatever the plan finds, and MUST start no job. Once a dataset has taken the name, the plan MUST still be refused, for its error finding (IO-16), and the person analyzes again. When the import starts, the name that it was given MUST still name that dataset (IO-147, target). Otherwise the import MUST fail with `PlanMismatchError` before it writes anything, and the person analyzes again. The import MUST check it under the write lock of the dataset, or its write lease (IO-55).

_Why:_ between the analysis and the import, a person can delete the dataset and give its name to another one ([DATA-77](./data-model.md#deleting-a-dataset), target). The source and the import spec are the same, so IO-19 sees nothing, and the import would write into a dataset that nobody chose, with a schema that nobody compared (IO-126). IO-54 protects the dataset from the start of the import only. What the dataset holds can change in between, and that asks for no new analysis: an import writes over nothing (IO-54, target). A person who typed a wrong name reads it in the plan, beside what else is wrong with their source, and a client that confirms without reading the plan gets the 404 that says the same.

_Today:_ the plan carries the fingerprints of the import spec and of the source, and not the dataset (`ImportPlan`, `src/pixano/datasets/io/plan.py`). Analyze looks for no dataset, and gives no finding when there is none; the request to import answers the 404 (`_checked_import`, `src/pixano/api/routers/data_io.py`). An `add` import looks its dataset up by its name when it starts (`ImportEngine._run_add`, `src/pixano/datasets/io/engine.py`).

**IO-128 (target).** The fingerprint of the source that a plan carries MUST be taken before its analysis reads the source.

_Why:_ a source changed while it was analyzed would otherwise match its fingerprint, and import what the analysis did not read.

_Today:_ `analyze` computes the fingerprint once the importer has analyzed the source (`src/pixano/datasets/io/api.py`).

**IO-118.** Removed on 2026-12-05 ([#886](https://github.com/pixano/pixano/pull/886)): whether an import whose source fingerprint cannot be computed fails before its first write, or runs restart-only with a warning finding at analyze, is undecided, and is an [open question](#open-questions).

**IO-20.** The command line MUST print the plan and ask before it imports. `--yes` MUST skip the question, and `--dry-run` MUST stop after the plan.

_Why:_ a person reads the plan, its findings and its estimated size before a long import starts.

**IO-21 (target).** Analyze MUST report the derived ids that collide with each other. Analyze of an `add` import MUST also look in the dataset for the ids of what it read:

- It MUST count, in a warning finding, the records that the dataset holds, and apart those that were deleted from it. The import will leave out both (IO-54, target). The finding MUST say how many records analyze read, and whether that is the whole source (IO-124, target). The exact numbers are known at the end of the import only (IO-60).
- It MUST make an error finding of the ids that the source gives to rows below its other records, such as entities, and that the dataset already holds: the import would end at them (IO-59).

Both findings MUST say how to import these records as new ones, for a person whose records are others under the same ids, or who wants the deleted ones again. An id namespace of its own (IO-35) changes the ids that Pixano derives, and no other. Each id that the source gives, of a record or of a row below it, has to be changed in the source, with all that names it there. The warning MUST name the tables whose ids the source gives, in what analyze read, and MUST propose a namespace alone only when there is none.

_Why:_ two different sources given the same id namespace, such as two folders of one name, derive the same ids. The records of the second would then be missing from the dataset, and nobody would know. When the source is the same, the finding tells the person that all or part of it is there already, or was deleted. A REST route reads a part of a large source, and people go on working in the dataset after the analysis, so the plan cannot promise the number that the import will leave out. A new namespace is not enough for a record whose entities have ids of their own: today, deleting a record through the API leaves its entities in the dataset ([open question](./rest-api.md#open-questions)), and the import would fail on them halfway. An export of Pixano gives every id (IO-40).

_Today:_ nothing checks it at analyze. A `create` or `overwrite` import fails at the flush that meets a duplicate id. An `add` import upserts over the rows that share an id (`src/pixano/datasets/io/engine.py`).

### Media: embed or uri

**IO-22.** The formats `pixano_jsonl` and `coco` MUST import in the media mode `embed` by default; LeRobot takes its own (IO-123). In `embed`, an import MUST read each local media file at ingest, into the bytes of the rows that hold it (IO-49 for a LeRobot file of many episodes). A relative path in a JSONL line MUST be resolved against the folder of the metadata file that names it, never against a second folder. COCO finds its images as IO-41 says. Where the paths a source names may lead is an [open question](#open-questions).

_Why:_ embedded media need no file kept or served beside the dataset ([ARCH-12](./overview.md#data-plane)). One base folder leaves no doubt about which file a path names.

**IO-23.** In the media mode `uri`, an import MUST keep an `https://` or `s3://` URI as it is. It MUST refuse a local path that a source names for a view, with a message that points to `embed`, unless `media.uri_prefix` is set or the path names the file of a text view, which is read into `content` in either media mode (IO-28). The refusal and `media.uri_prefix` bind neither the `file_name` nor the `coco_url` of a COCO image in `uri` (IO-42): what a row may hold of them is [DATA-22](./data-model.md) (target). Nor does the refusal bind a local video file whose frames an import extracts: what an import does with it is an [open question](#open-questions).

_Why:_ a browser cannot fetch a path of the server. A row holding one would ask for a route that serves any file the server can read. Today an `http://` URI is kept as it is too (`_REMOTE_SCHEMES`, `src/pixano/datasets/io/media.py`), which [DATA-22](./data-model.md) (target) excludes: a URI a dataset holds is `https://` or `s3://`. When `media.uri_prefix` is set, the path is prefixed with it, unchecked against DATA-22: `uri_prefix: "file:///"` or `"/srv/data"` puts a path of the server in a row (`MediaResolver.resolve`), which `Image.open` opens (`src/pixano/schemas/views/image.py`) for the segmentation (`src/pixano/inference/segmentation.py`). In `uri`, the COCO importer keeps `coco_url` as it is, whatever it holds (IO-42; `src/pixano/datasets/io/formats/coco/importer.py`).

**IO-24.** In the media mode `embed`, an import MUST keep a remote URI (IO-23) as a URI. A dataset that holds both embedded media and URIs is legal.

_Why:_ a source can mix local files with media already in a data lake.

**IO-25.** An import MUST NOT leave media in a folder of the server for a dataset to rely on, and MUST NOT change its source. Its data directory MUST be outside the source. Two folders do not break this rule: an upload session (IO-103) holds the source itself, and the temporary folders that frame extraction decodes into are deleted once their frames are read. That no row keeps a path of the server is [DATA-22](./data-model.md) (target).

_Why:_ Pixano does not serve local files. A source changed by its import cannot be read again to resume or to check. The deprecated route still leaves a temporary folder behind (IO-105).

**IO-109.** Removed on 2026-12-05 ([#886](https://github.com/pixano/pixano/pull/886)): which boundary keeps inside it the local paths a source names when a REST route starts its import, the source itself or the roots of [ARCH-38](./overview.md#security), is undecided, and is an [open question](#open-questions).

**IO-110.** Removed on 2026-12-03 ([#886](https://github.com/pixano/pixano/pull/886)): [DATA-22](./data-model.md) (target) already keeps every path of the server out of a row, and IO-23 says where import breaks it today.

**IO-26 (target).** An import that keeps an `s3://` URI MUST add a warning finding to the plan, saying that a browser shows that medium only through a presigned URL or a gateway the deployment serves.

_Why:_ an `s3://` URI is not fetchable by a browser as it is. The person must know before the import, not when the viewer stays blank.

_Today:_ an `s3://` URI is accepted with no finding (`src/pixano/datasets/io/media.py`).

**IO-27 (target).** The source MUST decide how its images in time are kept ([DATA-23](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target), and an import MUST NOT ask the person to choose. A video file MUST give one `Video` row for each of its time windows: a video of a media-only source, a camera of a LeRobot dataset, or a JSONL line whose view is a `video`. Images that follow each other, each in its own file, MUST give `SequenceFrame` rows: a list of `frames`, a `frame_pattern` or folders of frames (IO-37). An import MUST NOT cut a video into images, from the app, the command line, the REST API or Python. A video file for a view that is declared `sequence_frames`, by the import spec or by the dataset, MUST be an error finding, which says to declare a `video` view.

_Why:_ cut into images, a video takes many times its space. A person who imports videos should not have to know how Pixano stores them. Folders of frames are still asked for with `frames: folders` (IO-37): it says what the source is, not how to keep it.

_Today:_ a video gives a `Video` row with `frames: reference`, for a media-only view that the import spec declares `video` (IO-37), and for a JSONL line whose view is a `video`. The option `frames` also takes `extract`, its default, which decodes a video with ffmpeg into `SequenceFrame` rows, the rows that the annotation tools and the tracking jobs read (`frames_mode`, `src/pixano/datasets/io/formats/pixano_jsonl/media_only.py`; `LeRobotImporter._frames_mode`, `src/pixano/datasets/io/formats/lerobot/importer.py`). A media-only view that the import spec declares `sequence_frames` extracts the frames of its video files too (`_analyze_media_only`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`). The import stops extracting once the app and the tracking job work on videos (PM-251), and a LeRobot import not before IO-155 (target) allows it.

**IO-28.** A text view MUST hold its text in `content`: the inline `content` of a line, or a local file read as UTF-8, its line ends made line feeds; where the path of that file may lead is an [open question](#open-questions). A text named by a remote URI MUST be kept as that URI. A local file that is not UTF-8 MUST be refused.

_Why:_ the worker and the interface read a text without reaching a file of the server, and the offsets of its spans count the same characters as the content. A text view so holds neither `uri` nor `raw_bytes`, an exception that [DATA-21](./data-model.md) does not write, while [DATA-12](./data-model.md) and the families of `data-model.md` name `Text.content`: a spec PR of `data-model.md` is to write it.

**IO-29.** ffmpeg and ffprobe are binaries found on the `PATH`, not Python dependencies. An import that needs them to extract frames, and does not find them, MUST fail at analyze with the finding `ffmpeg_required`.

_Why:_ the missing tool shows in the plan, not halfway through an import.

**IO-130 (target).** An import that will read a video with ffprobe, embedded or at a URI (IO-149, target), or that will cut one (IO-49, target) or make its poster ([DATA-24](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target) with ffmpeg, MUST report `ffmpeg_required` at analyze when the tool is missing.

_Why:_ the same reason as IO-29: such a video is read at ingest to fill in its row, and the missing tool shows in the plan, not halfway through the import.

_Today:_ only an import that extracts frames checks the tools at analyze. A video embedded without ffprobe fails at ingest, when its `Video` row probes it (`PixanoJsonlImporter._video_row`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`; `probe_video`, `src/pixano/datasets/io/media.py`). A LeRobot import in `reference` writes instead a row whose size, and whose end for v2.1, are unknown, with no finding (`LeRobotImporter._video_row`, `src/pixano/datasets/io/formats/lerobot/importer.py`).

**IO-141 (target).** An import, the app's import wizard included, MUST take a `.npy`, a `.tif` or a `.tiff` file as an image wherever its source holds or names one: in a folder of images, in a folder of frames, in a view or a frame of a JSONL line, as the image of a COCO file. IO-143 says which ones a folder leaves out.

_Why:_ `.npy` is how programs save an array of measured values, the [value images](./data-model.md#purpose-and-concepts) of `data-model.md`, and a TIFF file carries either extension. A file left out without a word looks imported.

_Today:_ a media-only import knows neither `.npy` nor `.tif` (`_IMAGE_SUFFIXES`, `src/pixano/datasets/io/formats/pixano_jsonl/media_only.py`, which the import wizard copies in `ui/apps/pixano/src/components/library/import-wizard/layoutPreflight.ts`): it refuses a source that holds nothing else, and leaves these files out with no finding when other images sit beside them. JSONL and COCO take a `.npy` only when they need not read its size: an image whose width and height the source gives, or one at a remote URI, unless a COCO source also holds its file. Any other one passes analyze, then fails the import (`probe_image`, `src/pixano/datasets/io/media.py`).

**IO-142 (target).** A `.npy` that an import takes MUST hold one real number per pixel, in an array of rows and columns, where an axis of length 1 beside them does not count. An import MUST refuse any other array that it reads and that IO-143 does not leave out, with a message that names the file, at analyze when it probes that file (IO-18), else at ingest. It MUST NOT load an array of Python objects.

_Why:_ nothing in the file says what several numbers per pixel stand for (see [Open questions](#open-questions)), and a guess would show a wrong image. Loading Python objects runs what the file holds. IO-146 says what an import knows of a `.npy` that it does not read.

_Today:_ no import reads what a `.npy` holds.

**IO-145 (target).** An import MUST read from the file itself the type and the size of every `.npy` that it embeds, and of every image that it embeds in a view that declares its pixel values (IO-144). Of the value images that it reads so, it MUST refuse one whose type is not the declared one, or whose size is not the one that its source gives, with a message that names the file and what differs, at analyze when it probes that file (IO-18), else at ingest. Within the bound of IO-18, which comes first, analyze MUST spend its first probes on one embedded image of each view that the metadata it reads names (IO-124), the views that declare pixel values before the others. It MUST name in a warning finding each view that it left unprobed for want of probes, whose files are then checked at ingest. A view whose images that analyze reads all stay at a remote URI (IO-146) has nothing to probe, and is not named. Analyze MUST add a warning finding for an ordinary image that it probes in a view that declares its pixel values and, in a view that declares none, for a value image that it probes and for a `.npy` that stays at a remote URI.

_Why:_ the ranges, the invalid values and the conversion of a view are written for one type, and are wrong on another. A view may hold ordinary images beside its value images, but the person who declared it may have mixed up two folders. The second warning comes while the person can still declare the view: without it, its range is guessed from one image. Probing stays bounded (IO-18): a valid source of 33 cameras needs one probe more than the 32 of today ([the constants](#the-constants-today)), and the plan says which view waits for the ingest. The views that declare pixel values come first, since what differs there is an error.

_Today:_ when the source gives both the width and the height of an image, an import takes them without reading the file, even one that it embeds: a `.npy` of 30 rows and 40 columns, given as 7 wide and 9 high by its JSONL line, is stored as 7 × 9 (`PixanoJsonlImporter._image_row`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`). Nothing checks a type. Analyze probes media in the order in which it reads them, the views of a record by their names, until it has made 32 probes, whatever their view, and its plan does not name the views that it did not probe (`PixanoJsonlImporter.analyze`, `_check_media` and `_probe_media_only_files`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`; `CocoImporter.analyze`, `src/pixano/datasets/io/formats/coco/importer.py`).

**IO-146 (target).** For an image that stays at a remote URI (IO-23, IO-24) and that it does not read, an import MUST store the size that its source gives, and an unknown size ([DATA-13](./data-model.md#schemas-types-timestamps-and-serialization), target) when it gives none. It MUST NOT guess the type of its numbers: the dataset knows the one that the view declares (IO-144), and no other. The file decides once somebody opens it ([DATA-64](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target).

_Why:_ reading every remote file to know it would download the whole source. The declaration tells the type and the range of the view without that, and the header of a file gives its own type and size to whoever opens it, such as the app or a model server. A source that knows the sizes should give them: a detection or a segmentation job puts an image of unknown size, which it cannot open either, in quarantine ([JOB-110](./jobs.md#the-detection-kind)).

_Today:_ the size that a JSONL line or a COCO file gives is stored, else 0 × 0, unless the COCO source also holds the file, which the import then reads (`CocoImporter`, `src/pixano/datasets/io/formats/coco/importer.py`). A frame of a JSONL line has no key for a size, and is stored as 0 × 0 when it is remote (`PixanoJsonlImporter._sequence_rows`). Nothing says the type.

### Pixano JSONL v2

**IO-30.** Pixano JSONL v2 MUST be strict. A key outside the grammar, an annotation kind outside it, and a view the schema does not declare MUST be error findings, with their location and the closest valid name. A payload MUST be read by the kind of the view the schema declares, never guessed from its shape. The grammar MUST NOT accept aliases.

_Why:_ one way to write each thing gives one parser and errors a person can act on. The 0.7 dialect accepted four ways to write the same dataset and guessed between them.

**IO-129 (target).** An annotation kind that the schema does not declare, and a local path that the media mode `uri` refuses (IO-23), MUST be error findings of analyze.

_Why:_ found at analyze, they cost nothing. Found at ingest, they end the import halfway, and the flushes of an `add` import before them stay written.

_Today:_ both are refused at ingest only: a kind whose slot the schema lacks when its row is built, and a local path when the medium is resolved (`src/pixano/datasets/io/formats/pixano_jsonl/importer.py`, `MediaResolver.resolve` in `src/pixano/datasets/io/media.py`).

**IO-31.** The keys of an annotation payload MUST be the field names of its schema (`coords`, `format`, `is_normalized`, `confidence`, `rle.size`, `rle.counts`, `is_closed`, `mention`, `spans_start`, `spans_end`, and so on).

_Why:_ the format then documents itself against the schemas, and needs no list of renamings.

**IO-32.** A JSONL source MUST be laid out as `<source>/<split>/metadata.jsonl`. Every folder of the source whose name does not start with a dot MUST be read as a split. A record's split MUST be the `split` of its line, else the name of its folder. An optional header MUST be the first line of a file, and an optional `dataset.yaml` at the root MUST be the import spec. A split folder with no `metadata.jsonl`, inside a source whose other splits have one, MUST import its media files only when the schema declares exactly one image view, and MUST be an error finding otherwise. The grammar is in [the reference below](#pixano-jsonl-v2-grammar).

_Why:_ one layout to look for, and one place for the file's defaults.

**IO-33.** A file in the metadata dialect of 0.7 MUST be refused with the finding `v1_format`, which says to write JSONL v2.

_Why:_ the dialect was removed in 0.8.0, and guessing what its lines meant is what v2 ended.

**IO-34 (target).** Pixano MUST NOT ship a converter from the 0.7 dialect to JSONL v2.

_Why:_ it was decided on 2026-09-21 that sources are written in JSONL v2, with no conversion and no migration guide.

_Today:_ `src/pixano/datasets/io/formats/pixano_jsonl/migrate.py` is still in the package, with its tests. No command or route reaches it.

**IO-35.** An id that its source does not give MUST be derived from the source by `stable_id`, the same way at each run. In a JSONL line: a record from the namespace, its split, the stem of its file and its line number; a view from its record, `view`, its name and its frame index; an entity from its record, `ent` and its position; an annotation from its entity, its kind and its position; a tracklet from its entity, `tracklet` and its position; a conversation from its record, `conv` and its position. An entity that a sidecar creates takes its record, `ent` and its key, until IO-125 (target). A COCO record takes the namespace, its split and the id of its image, and a LeRobot record the namespace, `train` and the index of its episode; the other rows of those two formats take the ids their importer derives through `stable_id`. A derived id MUST be an 8-character code derived from its namespace (a BLAKE2b digest in base 62), a dash, and the BLAKE2b-128 digest of its parts in base 62 (`stable_id`). A record's namespace MUST be the namespace of the source. Each id below a record MUST take its parent's id as its namespace. The namespace of the source MUST be `ids.namespace` when the import spec gives one. Without it, the namespace of a local source other than an upload session (IO-103) MUST be the name of its folder, and that of a Hub source its repository id with its slash made an underscore; what an upload session takes is an [open question](#open-questions). A namespace MUST NOT be a digest of the import options.

_Why:_ deterministic ids make an `add` import that runs twice converge, and make a resume exact. Options that change must not change the identity of the data. Editing a file shifts the derived ids of the lines after the edit, by design: a source that needs identities that survive an edit gives its ids. Two JSONL files whose lines give the same split derive the same record ids where their stems and line numbers meet, as a `val/metadata.jsonl` whose lines say `"split": "train"` beside a `train/metadata.jsonl` does: IO-21 (target) reports such collisions, and how ids avoid them is an [open question](#open-questions). Today a media-only record takes the namespace, its split, the stem of its file and the rank of that file among the media of its folder, in sorted order, as a record of a split folder without `metadata.jsonl` (IO-32) does (`_iter_media_only` and `_iter_media_only_source`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`): whether it keeps the rank is the same open question. Today an upload session takes the name of its folder, its random identifier, as its namespace (`DatasetImporter.effective_namespace`, `src/pixano/datasets/io/importer.py`; `create_upload_session`, `src/pixano/api/routers/data_io.py`), so the same folder sent twice derives other ids (IO-54).

**IO-125 (target).** An entity that a sidecar creates MUST NOT take the id of an entity that a line derives from its position.

_Why:_ two entities of one record would then share one id, and the second would write over the first. Reaching this rule changes the ids of the entities on one side, those a sidecar creates or those a line derives, with those of its annotations, which derive from its id (IO-35). Until IO-54 (target) is reached, an `add` import of a source imported before so adds these rows again beside the old ones. From then on, it leaves out whole the records that are there.

_Today:_ both derive `stable_id(record, "ent", …)`, a line's entity from its position and a sidecar's from its key: an `entity_map` that maps a pixel value to the key `1` gives the id of the line's second entity, since positions count from 0 (`_build_mask_sidecar`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`).

**IO-36.** The kinds `bbox3d`, `keypoints3d` and `relation` MUST be reserved: the grammar names them, and an import MUST refuse them with a finding saying they come in a later release.

_Why:_ the 3D data model was deferred on 2026-07-05, and relations have no import path yet. Reserving the names lets them arrive without breaking the format.

**IO-37.** A source with no `metadata.jsonl` anywhere MUST be imported in media-only mode: one record per image, video or text file, or one record per file stem when each view is a subfolder. A stem missing from one view folder MUST be a warning finding, and its record MUST be imported without that view. Split folders (`train`, `training`, `val`, `valid`, `validation`, `test`, `testing`) MAY wrap either layout. A layout that mixes media kinds in one folder, or split names with view folders, MUST be an error finding, never a guess. While extraction exists (IO-27, target), when the views are inferred, the option `frames` MUST say how video files are imported. When the import spec declares the views, a `video` view MUST keep `Video` rows (IO-27), and `folders` still applies. `folders` reads folders of frame images and MUST be asked for, never inferred, since such a layout looks like a multi-view image source. Frames MUST be read in the lexicographic order of their names. `options.fps` MUST be the rate that stamps the timestamps of frame folders, and, while extraction exists (IO-27, target), the sampling rate for video files. `options.max_frames_per_video` MUST keep evenly spaced frames of a frame folder, and, while extraction exists (IO-27, target), of a video file, with their original indices. A source of texts alone, with no annotation declared, MUST get the slots `classification` and `text_span` in its schema. Until IO-106 (target), they are the only annotation Lance tables its import creates. A record attribute that is required MUST be an error finding, since media-only records carry no attribute value.

_Why:_ a folder of media is the most common source, and must import without writing metadata. Where the folder does not say what it is, the import asks instead of guessing. Today a `sequence_frames` view that the import spec declares extracts the frames of its video files, which [DATA-23](./data-model.md) (target) excludes (IO-27).

**IO-152 (target).** A media-only import (IO-37) MUST NOT leave out a media file of its source in silence: each one MUST give a record or a part of one, or be counted by a finding that says why it does not, a file of a kind that no view takes included. This holds for every layout and every value of the option `frames`.

When the schema holds exactly one view, declared by the import spec or taken from the dataset (IO-151), and each file is a record, a folder named as that view, such as `image/`, at the root of the source, MUST be read as the view, in the split `default`. Below the root, as in `train/image/` or `dogs/image/`, a folder of that name MUST be read in the split of the root folder that holds it, which keeps its name. What lies beside the folder of the view MUST NOT change how it is read, nor the ids of its records (IO-35). The files that IO-143 (target) leaves out MUST be set aside first. Then each other folder of the root that holds files that the view takes MUST be read as a split of its name, with a warning finding that says so. Beside the folder of the view, one named `default` MUST be an error finding, which says to rename it. Split names beside the folder of the view stay an error finding (IO-37). With `frames: folders`, this paragraph does not apply: each folder of frames is one video, as IO-37 says, even one named as the view or `default`.

_Why:_ a person who fills a dataset of images takes the count of the plan for the count of their folder. An image that the plan does not mention is one that nobody misses until the dataset is used. The name of the one view is `image`, which is also a common name for a folder: it must not decide that the folders beside it do not count. Nor may a folder of features, a video or a `README.md` put beside it give its images another split, and so other ids: an `add` import of the same folder would then add each image a second time (IO-54). A folder `default/` beside `image/` would share its split: `default/cat.png` and `image/cat.jpg` would have one id, and a resume could take the records of one for those of the other (IO-35, IO-61).

_Today:_ with the one view `image` declared, `image/cat.jpg` and `dogs/dog.jpg` give one record and no finding, and so does `image/cat.jpg` beside an image at the root, or beside `train/`. A video beside images is left out in silence too (`_declared_layout` and `_scan_files`, `src/pixano/datasets/io/formats/pixano_jsonl/media_only.py`). With `frames: folders` and the one view `video`, `video/clip1/` beside `dogs/clip2/` gives one record and no finding (`_frames_split_views`, same file). The finding `files_outside_splits` already names the images at the root of a source whose folders are read as splits.

**IO-148 (target).** An import of separate images as a video, from a list of `frames`, a `frame_pattern` or folders of frames (IO-37), MUST give each image its time ([DATA-73](./data-model.md#schemas-types-timestamps-and-serialization), target): the one that the source gives, else its number ÷ the fps, a finite number above 0. When the source gives both, the times win. Analyze MUST make an error finding of a source that gives neither, and name the option to set; of one that gives a time to some images only, and name the first image without; and of times that do not strictly increase. An import MUST NOT make a time up, neither for an image nor for a row of a time series: a LeRobot data file with no `timestamp` takes its number ÷ the `fps` of `meta/info.json`. The import MUST refuse an annotation, a state or a tracklet whose number names no image of its video, and a tracklet whose times and numbers name different images, at analyze when the metadata tells, else at ingest.

_Why:_ every annotation carries the time of its image ([DATA-75](./data-model.md#annotations-provenance-and-review), target). When all the images of a video are at 0, so are all its annotations, and nothing tells them apart by time.

_Today:_ only a `frame_pattern` without `fps` is refused (`fps_required_for_pattern`). Every image of a list, or of a folder of frames, that has neither is stored at 0, and an `fps` of 0 or below passes in a JSONL line (`_sequence_rows` and `_media_only_folder_frames`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`), and a LeRobot data file with no `timestamp` gives its rows their position as seconds (`src/pixano/datasets/io/formats/lerobot/importer.py`).

**IO-149 (target).** An import MUST fill in the row of a video from its file, embedded or at a remote URI (IO-23) alike: its codec, its size, its fps, its duration, its number of images, the end of its window, the times of its images and the distance between its keyframes ([DATA-23](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), [DATA-76](./data-model.md#schemas-types-timestamps-and-serialization), [DATA-81](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), targets). It MUST read each file once, whatever the number of its windows, without decoding it, and by its index alone when the index lists every image, with its time and whether it is a keyframe, as that of an ordinary MP4 or MOV does. A local file whose index does not, such as a fragmented MP4, an MKV, a WebM, an AVI, an FLV or a VOB, MUST be read through, packet by packet. A file that gives no times takes those of [DATA-76](./data-model.md#schemas-types-timestamps-and-serialization) (target). A file whose times, or whose order of images, cannot be known without decoding it, such as an AVI with B-frames, and, at a remote URI, a file without such an index, MUST fail the import, with a message that names it and says to make an MP4 of it or, for the second, to embed it. For the poster of a window ([DATA-24](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target), it MUST read beside it only the images that show the first one. A file that cannot be read MUST fail the import, with a message that names it. Which hosts it may read from is an [open question](#open-questions). An `fps` that the source gives MUST be a finite number above 0. It is kept, and the times of the file win over it.

_Why:_ the player, the timeline and the annotations need them for a remote MP4 as for an embedded one, and a value left at 0 looks like a real one. A file that is embedded is read whole anyway, so reading its packets costs little. At a URI, it would download the whole video, which the person asked to leave there. An image given a guessed time would carry its annotations to another one, without a word.

_Today:_ an MP4 at a URI is not read. Its size is stored as 0, and so are its fps, its duration and its number of images when the source does not give them (`_video_row`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`). An `fps` of 0 or below passes in a JSONL line.

**IO-38.** When the import spec names neither a workspace nor views, a media-only import MUST take the workspace `video` if its source holds videos or frame folders, else `image` if it holds images. A workspace the import spec names MUST win.

_Why:_ a folder of media then opens in the workspace that shows it, with no setting to give.

**IO-143 (target).** In media-only mode (IO-37), the `.npy` and `.tif` files of a source that also holds other media MUST NOT change how an import reads those. The import MUST leave out, with a warning finding that names them, the ones whose folder also holds images of another format, and a whole folder of them when its arrays are not images (IO-142) or when it would make ambiguous a layout that is not without it. A `.npy` and a `.tif` of one name MUST be an error finding in a folder of frames too (`duplicate_view_stem`).

_Why:_ a folder of photos often holds arrays that are not images, such as the features of each photo, and a source often keeps each frame twice, its values in a `.npy` and a picture of them in a `.png`. Such a source imports today, its pictures alone, and must not stop. Taken as images, `a.npy` and `a.jpg` in one folder would be a duplicate that refuses the import or, in a folder of frames, a video where every frame comes twice. A person who wants the arrays gives them a folder beside the one of the pictures, which makes them a view.

_Today:_ these files are left out without a word, since no folder takes them (IO-141).

**IO-39.** Removed on 2026-12-03 ([#886](https://github.com/pixano/pixano/pull/886)): the workspace of a source of texts alone came from the open PR #856, and may return with that PR, under a new number (SPEC-5), in its own spec PR.

**IO-40.** The `pixano_jsonl` exporter MUST write exactly the import grammar, with every id written out, and a `dataset.yaml` that is a valid import spec: the shorthand schema, else `schema_manifest`. An import, then an export of a dataset nobody writes meanwhile (IO-84), then an import again of the export MUST give the same ids, and a test in CI MUST check it on the committed fixtures. Until IO-138 (target), this holds for a dataset each of whose fields the shorthand writes as `info.json` stores it, and until IO-52 (target), not for one that holds time series.

_Why:_ an export is then a backup and a way to move a dataset, and what Pixano writes is what it reads. Once every dataset holds every Lance table ([DATA-54](./data-model.md), target), the schema of an export declares the kinds whose tables hold rows, or whose class has fields of its own ([API-94](./rest-api.md#the-datasets), target), so that its import derives nothing the dataset did not hold.

**IO-138 (target).** When the shorthand cannot write every field of the schema of a dataset as its description holds it (its type, whether it is a list, whether it may be null, whether it is required, its default), the `pixano_jsonl` exporter MUST write instead a `schema_manifest` that holds every slot the shorthand would declare (`entity`, `entity_dynamic_state` when the dataset has it, and the annotation slots), not only the record and the views.

_Why:_ the import of the export then reads its entities, its annotations and their null values again (IO-40). A class name that differs, the shorthand naming a class `Custom<Base>`, changes no field and needs no fallback.

_Today:_ the shorthand cannot write a schema with a field of a type it does not know, such as a `FixedSizeList` (`SchemaSpec.from_dataset_info`, `src/pixano/datasets/io/spec.py`). The exporter then writes a `schema_manifest` of `record` and `views` only (`PixanoJsonlExporter`, `src/pixano/datasets/io/formats/pixano_jsonl/exporter.py`), and the import of the export refuses it: its analysis reports each entity attribute as not declared, and when the entities carry none, its first line that holds an entity fails with "The schema declares no entity slot" (`src/pixano/datasets/io/formats/pixano_jsonl/importer.py`). The shorthand also writes a field that may be null as one that may not, instead of falling back (`_attrs_from_schema`, `src/pixano/datasets/io/spec.py`), so the import of the export refuses a row whose attribute is null. The test of IO-40 sees neither: every committed fixture declares its schema with the shorthand, so no export writes a `schema_manifest`, and it imports each export again with the spec of its fixture, not with the `dataset.yaml` the export wrote (`tests/datasets/io/formats/test_jsonl_roundtrip.py`).

### COCO

**IO-41.** The COCO importer MUST read the files `instances_<split>.json` at the root of the source or under `annotations/`, and find each image under `<split>/`, `image/<split>/`, `images/<split>/` or the root. It MUST read in two passes: the annotations, indexed by image, then the images, joined to that index. The index MUST spill to a SQLite file past a bound of annotations held in memory ([the constants](#the-constants-today)). Without the `coco` extra (`ijson`), the plan MUST say in a warning that the files are not streamed. Today, with it, the importer streams every file, and without it, it loads each file whole. The cursor MUST be the position of the image.

_Why:_ COCO does not group annotations by image, so one pass would hold them all in memory. Two passes bound the memory and give exact totals.

**IO-42.** The COCO importer MUST import boxes, masks (polygons and RLE, both stored as RLE) and keypoints, with the template `coco-17`. A category MUST become the string `category` of the entity, with `supercategory` and `iscrowd`. The integer id of a category MUST NOT be kept. In the media mode `uri`, each image MUST have a `coco_url`, or the plan holds an error.

_Why:_ a taxonomy must stay editable in an annotation tool. A frozen integer id would tie every entity to the numbering of one file.

**IO-43.** The COCO exporter MUST write one `instances_<split>.json` per split, and the embedded images under `image/<split>/`; how a split that is not one plain segment of a path appears in these names is the open question of IO-83. It MUST number the categories from 1, in the alphabetical order of the entities' `category`. It MUST write boxes in pixels. It MUST give each image entry the id of its record, and each annotation entry the id of its entity, as `pixano_id`. It MUST export the first image view of each record.

_Why:_ the output is valid COCO for any tool, and each entry can be traced back to its rows.

**IO-44 (target).** A COCO export, then an import of it, MUST give back every box, mask and keypoints of each entity, its category, and the Pixano ids it carries.

_Why:_ the design promised a round trip of COCO with its Pixano extensions. An export that loses annotations without a word cannot be used to move a dataset.

_Today:_ the exporter writes one COCO annotation per entity. A second box, mask or keypoints of the same entity overwrites the first, silently: two segmentation models on one entity keep one mask. The importer does not read `pixano_id` back. No test checks a COCO round trip (`src/pixano/datasets/io/formats/coco/exporter.py`, `src/pixano/datasets/io/formats/coco/importer.py`).

### LeRobot

**IO-45.** The LeRobot importer MUST read the layouts v2.x and v3.x with pyarrow, without the `lerobot` package. The importer MUST take a local folder or a Hub dataset id; which Hub source a REST route takes is an [open question](#open-questions). The Hub client MUST be a standard dependency of Pixano. From the Hub, analyze MUST download `meta/` only. Ingest MUST download, of the episodes selected, the data files, in `extract` only until IO-155 (target), and the video files in the media mode `embed`. In `uri` with `frames: reference`, what it downloads is IO-51 (target); the video files it downloads in `uri` with `extract` are an [open question](#open-questions). A Hub import MUST import only the commit its analysis read.

_Why:_ LeRobot changes its layout between versions, and a dependency on its package would follow each change. Analyzing a Hub dataset must stay fast, and a resume must read the same commit. Today ingest downloads them, the video files in `uri` too (IO-51), into the cache of the Hugging Face client, the files of every selected episode before it writes its first flush (`LeRobotImporter.iter_batches`, `src/pixano/datasets/io/formats/lerobot/importer.py`).

**IO-132 (target).** The ingest of a Hub source MUST download the commit its analysis read.

_Why:_ a push to the repository after the analysis must not stop the import, nor its resume.

_Today:_ an import whose importer did not run its analysis reads the metadata of the latest commit again (`materialize_meta`, called with no revision, `src/pixano/datasets/io/formats/lerobot/hub.py`). That is every import of a built-in format, in the app's process or in the command line's, since both build a new importer to import (`_resolve_importer`, `src/pixano/datasets/io/api.py`): a push while the command line asks for confirmation is enough. After a push, its fingerprint differs from the plan's: the import fails with `PlanMismatchError`, and its resume is refused for ever. No other commit is ever imported.

**IO-113.** Removed on 2026-12-05 ([#886](https://github.com/pixano/pixano/pull/886)): which Hub repositories a REST route takes, and with which credentials, is undecided, and is an [open question](#open-questions).

**IO-46.** One episode MUST become one record of the split `train`, with the attributes `episode_index`, `tasks` and `length`. Each camera of type `video` MUST become one view, named after the last segment of its key. The import MUST take its options from `options`: `episodes` (a list, or an inclusive range `start:end`) and `frames` (`reference`), and, while extraction exists (IO-27, target), the value `extract` of `frames`, `max_frames_per_episode` and `tolerance_s`. While extraction exists (IO-27, target), in `extract`, the frames of each episode MUST be decoded without resampling, and each row of the data file MUST be matched to its frame by its timestamp, within `tolerance_s` (0.0001 s by default), or the import fails. The float vectors of the data file go to the time series Lance table, `timeseries` ([DATA-26](./data-model.md)), in `extract` only until IO-155 (target). In `reference`, each camera MUST give one `Video` row with the time window of the episode. By default, the workspace MUST be `video`, and the schema MUST declare the slots `bbox`, `mask` and `tracklet`. A workspace, or a list of annotations, in the import spec MUST replace them. Until IO-106 (target), the slots declared are the only annotation Lance tables the import creates.

_Why:_ an episode is the unit a robot learns from. The timestamps of the data file are what LeRobot itself indexes against, so frames and vectors must align on them. DATA-26 and [ARCH-16](./overview.md#data-plane) are targets: today the import writes the float vectors of more than one value, in `extract` only; it drops a scalar quantity, of one value, with no finding, and writes no time series in `reference` (`float_feature_dims`, `src/pixano/datasets/io/formats/lerobot/layout.py`; `LeRobotImporter`, `src/pixano/datasets/io/formats/lerobot/importer.py`). IO-155 (target) ends both.

**IO-155 (target).** A LeRobot import MUST write the time series of each episode, whatever becomes of its cameras: images, embedded videos or videos at a URI. It MUST write every feature of the data files that [DATA-26](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media) (target) stores, one of a single value included, at the rate and with the type of the source, and MUST make a warning finding of each one that it leaves out. Until it writes with a video at least the time series that it writes with extracted images, it MUST NOT take `reference` by default, nor lose the value `extract` (IO-27).

_Why:_ the states and the actions of the robot are half of an episode, and a policy cannot be trained without them. How the cameras are kept must not decide whether they are there.

_Today:_ `extract` writes the float vectors, and `reference` writes no time series, with no finding: two episodes of 85 and 100 rows give 185 rows in one and none in the other (`LeRobotImporter.iter_batches` and `resolve_info`, `src/pixano/datasets/io/formats/lerobot/importer.py`). Both drop the features of one value (`float_feature_dims`, `src/pixano/datasets/io/formats/lerobot/layout.py`).

**IO-131 (target).** Two cameras whose keys end with the same segment MUST be an error finding of LeRobot analyze.

_Why:_ each camera becomes the view named after the last segment of its key (IO-46). Two cameras of one name would write one view.

_Today:_ nothing checks it: `observation.images.top` and `observation.depth.top` both become the view `top` (`camera_view_name`, `src/pixano/datasets/io/formats/lerobot/layout.py`).

**IO-47.** A LeRobot import spec MAY declare a partial `schema`, which extends the schema of the source: the cameras, the episode attributes and the time series stay. A record attribute or a view attribute it adds MUST have a default. It MUST NOT be named like a field of the source or of Pixano (`episode_index`, `tasks`, `length`, the base fields). A view it declares MUST match a camera and its kind. An entity attribute MAY be required. A `schema_manifest` MUST replace the schema exactly.

_Why:_ the source gives no value for an attribute the person adds, so every record takes the default. Entities are created during annotation, when a person can fill a required attribute.

**IO-48.** LeRobot analyze of a local source MUST probe one video file per camera when ffprobe is there (without it, IO-29 in `extract`, and IO-130, target, in `reference`), add the warning `av1_codec` when it is AV1, and, while extraction exists (IO-27, target), estimate the size of the frames `extract` writes. Analyze of a Hub source MUST NOT download a video file to probe it, since its video files download at ingest. It probes those already in the cache of the Hugging Face client; without them, its plan carries no codec warning and no size estimate.

_Why:_ LeRobot v3 encodes in AV1 by default, which Safari and older browsers do not play. The person learns it, and the size, before the import.

**IO-49 (target).** An import of any format MUST store a video file that it embeds as it is, and MUST NOT encode it again. A video at a remote URI stays there, in `embed` too (IO-24): its row holds the URI and the window, and no bytes. For a file that is embedded, when the window of a row takes in every image of the file, `raw_bytes` MUST be the file, byte for byte. When the file holds more, as a LeRobot file of several episodes does, the row MUST hold a clip of its own window, cut from the file by stream copy. The clip MUST start on the last keyframe at or before the first image of the window, MUST hold every image of the window with the same times between them, and MUST NOT hold more images after the window than the cut needs. The window of the row MUST say where the episode starts and ends in the clip ([DATA-76](./data-model.md#schemas-types-timestamps-and-serialization), target).

_Why:_ a LeRobot v3 video file holds many episodes. Embedding it whole in each episode multiplies the storage by the number of episodes it holds. A stream copy loses nothing, and can only start on a keyframe. A video that is slow to seek is usable at once, and gets its copy afterwards (IO-154, target).

_Today:_ the whole video file is embedded in every episode's row, with the episode's window (`src/pixano/datasets/io/formats/lerobot/importer.py`), and in the row of every JSONL line that names a window of it (`_video_row`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`).

**IO-50 (target).** LeRobot analyze MUST add a warning finding for each camera it does not import, such as a camera of dtype `image`, and for a private or gated Hub repository, saying what the person can do: embed it, or give a prefix of a gateway that serves it.

_Why:_ analyze tells what an import leaves out, and never drops data without a word (IO-16). How a dataset stores `image`-dtype frames is an open question of [`data-model.md`](./data-model.md).

_Today:_ the cameras of dtype `image` are skipped without a word, since only the dtype `video` is read (`src/pixano/datasets/io/formats/lerobot/layout.py`). Nothing checks the access to a Hub repository before its download.

**IO-123 (target).** A LeRobot import MUST take its default media mode from its source: `embed` from a local folder, `uri` from a public Hub repository (IO-51), and, from a private or gated one, the choice that its plan asks the person to make (IO-50).

_Why:_ the architecture of 0.8.0, accepted on 2026-07-05, decided that local sources embed and that data already served elsewhere keeps fetchable URIs, and gave LeRobot a media policy per source. A public Hub dataset is served by the Hub: importing its metadata only keeps a large dataset small.

_Today:_ every format, LeRobot included, imports in `embed` by default (`MediaPolicy`, `src/pixano/datasets/io/spec.py`).

**IO-51 (target).** A Hub dataset imported in the media mode `uri` with `frames: reference` MUST keep, for each camera, a URI a browser fetches (`https://huggingface.co/datasets/<repo>/resolve/<commit>/<path>`) with the time window of the episode, and MUST NOT download the video files: it reads of them what IO-149 (target) says, and no more.

_Why:_ the Hub then serves the video, and a large dataset imports its metadata only.

_Today:_ ingest downloads the video files whatever the media mode. In `uri`, the relative path of a video file is refused unless `media.uri_prefix` is set (`src/pixano/datasets/io/formats/lerobot/importer.py`, `src/pixano/datasets/io/media.py`).

**IO-52 (target).** A dataset imported from LeRobot, exported to Pixano JSONL and imported again, MUST keep its schema, its time series and its annotations.

_Why:_ an export is only a backup when it brings back what it took.

_Today:_ the JSONL export writes no time series, and can write an incomplete annotation schema (IO-138). It is not a backup of a LeRobot import (`src/pixano/datasets/io/formats/pixano_jsonl/exporter.py`).

### Add and replace

**IO-53 (target).** An import MUST have one of two modes. `create` makes a dataset, and MUST refuse a name that a dataset of the library holds (IO-147, target). `add` MUST write into a dataset that exists, even one that holds no record yet, and MUST refuse one that does not. An import MUST NOT replace a dataset ([DATA-69](./data-model.md#snapshots-manifests-and-lineage), target): a request, a command, a `dataset.yaml` or a Python call that asks for `overwrite` MUST be refused before anything is copied, with a sentence that says to delete the dataset first ([DATA-77](./data-model.md#deleting-a-dataset), target).

_Why:_ a person says once what may happen to a dataset already there, and no option of an import destroys the work that it holds. An `add` import builds its rows with the classes of its own schema (IO-8), and writes them into the Lance tables of the dataset, whose schema it does not compare with its own (IO-126).

_Today:_ `create` and `add` do so. A third mode, `overwrite`, replaces a dataset whole: it builds the new one in staging (IO-56), writes a journal, renames the old folder into `<data_dir>/.pixano/trash/` and staging into the library, then deletes the trash and the journal. The next import, or the start of the app, replays a journal that a crash left (IO-57, `_Publication` and `replay_journals`, `src/pixano/datasets/io/engine.py`).

**IO-147 (target).** Imports and the creation of an empty dataset ([API-96](./rest-api.md#the-datasets), target) MUST resolve dataset names by exact UTF-8 equality across every dataset in the library, whatever its folder name, never solely through `to_snake_case(name)`. `create` MUST refuse a name already held by any dataset in the library. `add` MUST resolve its target by that exact name — refusing ambiguity if existing datasets already share it — and write into that dataset's folder rather than `library_dir / to_snake_case(name)`. Name resolution does not authorize an import to bypass a collecting dataset's fixed structure ([ING-29](./episode-ingest.md#datasets-that-collect-episodes)) or closed state ([ING-33](./episode-ingest.md#datasets-that-collect-episodes)): whether an `add` import may run on a collecting dataset at all, and what it must check beyond IO-126, is an [open question](./episode-ingest.md#open-questions). Concurrent creations with the same name (two `create` imports, or a `create` import racing with `POST /datasets`) MUST NOT both succeed: in target, the catalogue enforces it in one transaction, on PostgreSQL as on SQLite, by a unique constraint on the names of the datasets ([DATA-32](./data-model.md#storage-roots-platform-and-catalogue), [DATA-67](./data-model.md#storage-roots-platform-and-catalogue)); until then, local creations serialize the name check and directory creation under one library-level lock.

_Why:_ a dataset that a person makes empty is stored in a folder named after its ID (API-96). If an import checked only `library_dir / to_snake_case(name)`, a collection in folder `D123` named `pick-cube` and an import in folder `pick_cube` named `pick-cube` would coexist, and a later `add` to `pick-cube` would write into the second one.

_Today:_ imports do so: the catalogue finds the dataset by its exact name, and holds each name once (`find_target`, `src/pixano/datasets/io/engine.py`; `src/pixano/db/catalogue.py`). No route creates an empty dataset.

**IO-126 (target).** Analyze of an `add` import MUST compare the schema the import would write with the dataset's, and MUST make an error finding of each view, and each attribute, that the import writes and the dataset does not hold, and of each view whose pixel values the import declares otherwise than the dataset (IO-144), a field left out counting as its default. An import that declares none for a view MUST take those of the dataset, and check against them the images that it adds (IO-145).

_Why:_ such a row cannot be written. Found at analyze, the difference costs nothing; found at a flush, it ends the import halfway. Pixel values hold for a whole view, the images already there included, which an import that adds must not change.

_Today:_ nothing compares them (`ImportEngine._run_add`, `src/pixano/datasets/io/engine.py`): the import fails at the first flush whose rows the dataset's Lance tables refuse, after the flushes before it are written.

**IO-54 (target).** An import MUST only add records. It MUST NOT change or delete a row that its dataset holds, whoever made it. It MUST leave out, whole, each record of its source whose id the dataset holds or ever held: an import never brings back a record that was deleted, whenever that was. Pixano MUST keep the ids of the records deleted from a dataset for as long as it keeps the dataset. The records that the import committed itself are not among them: it never writes these again ([DATA-71](./data-model.md#snapshots-manifests-and-lineage), target), and one that its source gives twice is an error (IO-59). The import MUST count the records that it leaves out, those that the dataset holds apart from those that were deleted, and its job MUST say both numbers. An import that runs again, on the same source with the same id namespace, so adds only the records that the dataset never held.

An import MUST write only into the dataset that it started in, never into another that took its name since ([DATA-35](./data-model.md#snapshots-manifests-and-lineage), target). It MUST check it at each commit, under the write lock or the write lease (IO-55). When that dataset left the library, the import MUST write nothing more, end in `error`, say so, and never resume (IO-62).

_Why:_ what a dataset holds may carry a person's work: a box, a corrected class, a deletion. An import cannot tell which rows were touched, and need not: a record that is there stays as it is, with all that it holds. [JOB-84](./jobs.md#writing-into-a-dataset) (target) asks the same of the jobs. A deletion is a person's work too, and leaves nothing in the dataset to see it by, so Pixano keeps the ids. A recorder that sends again an episode deleted since gets the same treatment ([ING-7](./episode-ingest.md#datasets-and-identity), target). An import so never gives the id of a deleted record to another one, as the ID of a dataset never names another ([DATA-67](./data-model.md#storage-roots-platform-and-catalogue), target). Another image under the id of a deleted one would receive what was meant for the first, such as the save of a person whose page is still open. What was corrected in the source does not reach the records that are there, or that were deleted. To import them again, a person gives them other ids, by another id namespace for those that Pixano derives and in the source for those that it gives (IO-21), or makes another dataset.

_Today:_ each flush of an `add` import upserts its rows on their ids (`Dataset.merge_records`, `src/pixano/datasets/dataset.py`). An import that runs again writes over the rows that a person edited since, and brings back those that a person deleted. Nothing keeps the ids of the records deleted. Before its first write, an `add` import records the version of each Lance table, for its rollback (IO-64; `ImportRecord`, `src/pixano/datasets/import_record.py`).

**IO-119.** Removed on 2026-12-05 ([#886](https://github.com/pixano/pixano/pull/886)): what an upload session takes as its id namespace in place of its identifier is undecided, and is an [open question](#open-questions).

**IO-55 (target).** An import MUST hold the write lock of its dataset, or the write lease that replaces it ([ARCH-14](./overview.md#data-plane), [DATA-39](./data-model.md#concurrency-write-leases-and-read-only-open), targets), for each of its commits only, and MUST leave it free between two of them, long enough for a writer that waits to take it ([DATA-41](./data-model.md#concurrency-write-leases-and-read-only-open), [DATA-69](./data-model.md#snapshots-manifests-and-lineage), targets). It MUST NOT hold it while it reads its source, extracts frames, builds an index or compacts a Lance table ([DATA-49](./data-model.md#embeddings-statistics-queries-and-lifecycle-hygiene), target). An import whose commit meets another writer, such as a person's save, a job or another import, MUST wait for its turn, and MUST NOT end in `error` for it: only a cancel stops the wait. Two imports into one dataset MUST NOT wait for each other's end: their commits take turns. A person's save that meets a commit waits as DATA-41 says, and any other writer that meets one MUST get a conflict it can retry (`DatasetBusyError`, 409 from the REST routes).

_Why:_ people work in the dataset for as long as the import runs, on the images that were there before it as on those that it brings. Two imports need no order, since neither writes over what the other brought (IO-54). The lock is a file lock (`dataset_mutation_lock`, `src/pixano/datasets/locking.py`), which holds on one local disk only and does nothing on S3.

_Today:_ an `add` import holds the lock from its first write to its last, through the frame extraction and the compaction of every Lance table at its end, and any other write is refused meanwhile (`ImportEngine._run_add` and `_finalize`, `src/pixano/datasets/io/engine.py`). When another writer holds the lock as the import starts, the import fails. The app runs one import at a time, whatever the dataset (`JobRunner`, `src/pixano/datasets/io/jobs.py`).

**IO-153.** Removed on 2026-12-28 ([#944](https://github.com/pixano/pixano/pull/944)): every import adds its records as this rule said of one that fills an empty dataset (IO-54, IO-55, [DATA-69](./data-model.md#snapshots-manifests-and-lineage), targets).

### Atomicity, rollback and resume

**IO-56.** Until [DATA-69](./data-model.md#snapshots-manifests-and-lineage) (target) is reached, the library MUST NOT show a dataset that an import has half built. The import MUST build it in `<data_dir>/.pixano/staging/<name>-<job_id>/`, then move it into the library by a rename, and staging and the library MUST be on the same filesystem, or the import is refused. Once DATA-69 is reached, a `create` import has no staging: the library shows its dataset from the start, and each record as soon as it is committed.

_Why:_ a rename is atomic on one filesystem, so a crash leaves a whole dataset or none. It also makes a person wait for the last file, and it does not exist on S3: DATA-69 ends it.

**IO-57.** Until [DATA-69](./data-model.md#snapshots-manifests-and-lineage) (target) is reached, an import that moves a dataset into the library (IO-56) MUST write a journal in `<data_dir>/.pixano/journal/` before its first rename, and MUST delete it once the folders are those that the catalogue names. A journal that a crash left, that of an `overwrite` made by an earlier release included, MUST be replayed before the next import of its data directory starts, and when the app starts. A rename refused for a file lock MUST be tried again, with a growing delay.

A release that no longer replays journals MUST refuse a data directory that holds one: `pixano init` before it applies any migration ([ARCH-60](./overview.md#control-plane), target), and `pixano-api` when it starts. The message MUST name the journal, and MUST say to start the release that ran before once, which replays it, then to upgrade again.

_Why:_ a crash between the renames and the commit leaves a catalogue that names a folder that is not there. After an `overwrite`, the dataset and all its annotations are then in `<data_dir>/.pixano/trash/` alone, and only the journal says how to put them back. A release without the replay would show a dataset that it cannot open. The refusal costs less than a replay kept for ever: such a crash is rare, and the release before still runs, since no migration was applied. Windows refuses a rename while a file is open. Today the app replays the journals when it starts (`boot_recover`, `src/pixano/datasets/io/jobs.py`): work that [ARCH-23](./overview.md#execution-plane) (target) gives to the job queue.

**IO-58.** Until [DATA-69](./data-model.md#snapshots-manifests-and-lineage) (target) is reached, a build that fails or crashes MUST keep its staging while its job is `pending`, `running` or `interrupted`, or in `error` with a committed cursor. A build that is cancelled while it runs MUST delete its staging. A staging that no such job and no journal needs (IO-57), and a trash that no journal needs, MUST be deleted, each while no import writes its dataset (IO-55). Once DATA-69 is reached, an import has no staging, and this rule deletes nothing of what it committed.

_Why:_ a crash must not cost the work done, and what nothing can resume must not pile up. Today the app deletes them when it starts, under the write lock of each dataset (`boot_recover`, `src/pixano/datasets/io/jobs.py`), which [ARCH-23](./overview.md#execution-plane) (target) makes work of the job queue. The jobs it keeps them for include one in `error` whose resume IO-62 refuses, its source record being unverifiable: that job's staging stays on the disk until DATA-69 ends the stagings.

**IO-59.** The engine MUST buffer rows per table, and flush them once the buffer passes a bound of rows or a bound of bytes ([the constants](#the-constants-today)), whichever comes first, checked after each bundle. Once [DATA-69](./data-model.md#snapshots-manifests-and-lineage) (target) is reached, a bound of time comes beside them, and a flush is one commit, of whole bundles (IO-4), a batch in Arrow included. A batch an importer gives in Arrow MUST be written as it is, its first batch per table checked against the schema. The one exception is the records that IO-54 (target) leaves out: the engine MUST take their rows out of the batch of every table, by the record that each row names, and change no other row. Until [DATA-69](./data-model.md#snapshots-manifests-and-lineage) (target) is reached, in a build in staging (IO-56), the ids and the references of each flush MUST be checked, unless the build is a resume, against the ids of the flushes before it, without reading the dataset. An `add` import and a resumed build upsert instead (IO-54, IO-61): a duplicate id across two of their flushes merges into one row. Once DATA-69 is reached, no import upserts, resumed or not. Under the write lock or the write lease of each commit, an import MUST check the flush against the dataset as it then is, and against every id that the import has committed, before a resume as after it ([DATA-71](./data-model.md#snapshots-manifests-and-lineage), target). An id that the import has already committed MUST end it in `error`. It then leaves out the records that IO-54 (target) says. Of the others, a row of any table whose id the dataset already holds, or a reference to a row that neither the dataset nor the flush holds, MUST end the import in `error` too. The error MUST name the rows, and nothing of that flush may be committed. A cursor MUST be recorded only after the whole bundle it covers is written, but for the records left out, which count as done. When a flush leaves out all its records, its commit MUST write no Lance table, and MUST still move the cursor past them ([DATA-71](./data-model.md#snapshots-manifests-and-lineage), target).

_Why:_ the byte bound keeps the rows held between two bundles from filling the memory. A bundle itself is held whole until it is written: what one bundle holds is up to its importer, and how it bounds a large record is an [open question](#open-questions). A duplicate id across two flushes would otherwise be written without a word. The ids of the flushes before are enough while nobody else writes into the build. Once people work in the dataset during the import ([DATA-69](./data-model.md#snapshots-manifests-and-lineage), target), one of them can make a row under an id that a later flush brings, or delete a row that it names. The check then looks up only the ids that the flush names, never a whole table. An import of a source that is mostly there commits many flushes with nothing to write: a cursor that stood still would have a resume read all of them again.

**IO-121.** Removed on 2026-12-03 ([#886](https://github.com/pixano/pixano/pull/886)): how an importer bounds a large record is an [open question](#open-questions).

**IO-60.** A finished import MUST leave a record, the file `<dataset>/imports/<job_id>.json` until [DATA-33](./data-model.md#storage-roots-platform-and-catalogue) (target) makes it rows of the production database, with its job id, its format, the version of its importer, the fingerprints of its import spec and of its plan, the id namespace its import spec named, until IO-127 (target), the rows it wrote per table and, once IO-54 (target) is reached, how many records it left out because the dataset holds them, and how many because they were deleted. A resumed import counts the rows of its last attempt. Both numbers of records left out are counted since its start: they MUST be those of its last commit record ([DATA-71](./data-model.md#snapshots-manifests-and-lineage), target), in this file as in its job, also when a resume only finishes the import (IO-62).

_Why:_ it is what an import keeps of where the rows of a dataset came from ([ARCH-18](./overview.md#data-plane)), and it says how to run the import again the same way. At the same end, the engine builds the scalar indexes ([DATA-46](./data-model.md)) and optimizes each table, which [DATA-49](./data-model.md) (target) moves into a maintenance job of the worker, and stamps `storage_mode` from the media it wrote ([`data-model.md`](./data-model.md)).

**IO-127 (target).** The record of a finished import (IO-60) MUST hold the id namespace the import used, the one derived from its source included.

_Why:_ the record says how to run the import again the same way, which needs the namespace of its ids.

_Today:_ it records the namespace of the import spec, or an empty string when the namespace was derived (`ImportEngine`, `src/pixano/datasets/io/engine.py`), while the record that an `add` import writes before its first row holds the derived one.

**IO-120.** Removed on 2026-12-28 ([#944](https://github.com/pixano/pixano/pull/944)): it kept the versions that a rollback restores, and no import is rolled back (IO-64, target).

**IO-61.** After each committed flush, the cursor MUST be recorded with the job. A resume MUST start the importer again at that cursor, and MUST upsert the first flush it writes, which may repeat the last one. Once [DATA-71](./data-model.md#snapshots-manifests-and-lineage) (target) is reached, the cursor of an import is the one that its last commit wrote with its rows. A resumed import MUST start from it, repeat nothing, and upsert no flush, the first one included (IO-59). An importer MUST declare `supports_resume` and `deterministic_ids`, and give a source fingerprint, to be resumed. Any other import, and any import run with `--importer` or `--info-py`, MUST start again from nothing, unless its last commit is made (IO-62): once [DATA-69](./data-model.md#snapshots-manifests-and-lineage) (target) is reached, a `create` import does so under another name, or once a person deleted the dataset that it left ([DATA-77](./data-model.md#deleting-a-dataset), target).

_Why:_ a flush delivered twice, upserted on the same ids, has the effect of one, as long as nobody changed or deleted its rows in between. Without deterministic ids, a replay would duplicate rows.

**IO-62.** An import MAY resume only when it is `interrupted` or in `error`, or `cancelled` once [DATA-71](./data-model.md#snapshots-manifests-and-lineage) (target) is reached, with a committed cursor; any other MUST NOT. A job that recorded no source, and a build whose staging is gone (IO-56), MUST NOT resume: the import starts again. A resume MUST be refused when the source, the import spec, or the importer and its version changed since the job started. The import MUST record them once, when it starts, and never overwrite that record. A job whose record is missing or cannot be verified MUST NOT resume.

Once the catalogue records what an import has committed ([DATA-35](./data-model.md#snapshots-manifests-and-lineage) and [DATA-71](./data-model.md#snapshots-manifests-and-lineage), targets), an import that stopped before its end MUST read it there first, before any condition above and before those of IO-61, in this order:

1. **Its last commit is made:** the one by which it recorded the end of its source. The import MUST NOT write a row again, and a resume only finishes it. That reads nothing of the source and runs no importer, so a job MAY be finished with no cursor, no source and no record of them, such as one run with `--importer` or `--info-py`. When its dataset was deleted since, nothing is left to finish, and the import reads `done`.
2. **Its dataset was deleted** ([DATA-77](./data-model.md#deleting-a-dataset), target). The import MUST NOT resume, in any mode, even when the dataset was restored since, and ends in `error`.
3. **Neither:** the conditions above and those of IO-61 decide. An import has no staging then, and its cursor is the one of its commit record: one that stopped before its first record resumes from the start of its source.

_Why:_ a cursor is a position in one source read by one importer. Applied to another, it skips or repeats data. A person who cancelled an import can change their mind, as with a job of the queue ([JOB-51](./jobs.md#chunks-and-their-failures)). An import whose rows are all committed needs no cursor: refused for the lack of one, it would read as failed for ever while its dataset is complete, and its follow-ups would never be queued. Today the record is a file, `<data_dir>/.pixano/sources/<job_id>.json` (`verify_import_source`, `src/pixano/datasets/io/source_fingerprint.py`), state of a job kept outside the production database, where [ARCH-5](./overview.md#control-plane) (target) puts it.

**IO-63 (target).** An import MUST keep the plan it runs for as long as it can resume (IO-62), whatever the expiry of a plan saved for review.

_Why:_ the expiry is for a plan a person reviewed and never started. An import that started must be able to resume from the plan it ran. That state belongs with the job, in the job queue ([ARCH-5](./overview.md#control-plane), [ARCH-23](./overview.md#execution-plane)).

_Today:_ a saved plan expires after 24 hours, and an interrupted import whose plan expired cannot resume (`src/pixano/datasets/io/jobs.py`).

**IO-64 (target).** An import MUST NOT be rolled back: no route, no command and no Python call undoes one as a whole.

_Why:_ people work in the dataset while an import adds to it (IO-55). To restore the versions from before the import would undo what everyone did since, and to delete the records that it brought would take away what was drawn on them. The guards that make a rollback safe refuse it nearly always: one save is enough, and so is a follow-up job, which an import asks for by default. A person who added the wrong folder deletes its records ([API-18](./rest-api.md#resources)), or the dataset when it holds nothing else ([DATA-77](./data-model.md#deleting-a-dataset), target).

_Today:_ `DELETE /io/jobs/{job_id}` and `pixano data jobs rollback` undo a completed `add` import that was never resumed, and no screen offers it. Under the write lock, they give each Lance table back its version from before the import, once they have checked that all these versions are still there. They refuse, and change nothing, when the dataset, its Lance tables, a version or the description changed since the end of the import (`ImportEngine.rollback`, `src/pixano/datasets/io/engine.py`).

**IO-65.** Removed on 2026-12-28 ([#944](https://github.com/pixano/pixano/pull/944)): no import is rolled back (IO-64, target), so a follow-up job has no rollback to refuse.

**IO-66.** A cancel MUST be cooperative. A pending or interrupted job MUST be cancelled at once. A running import MUST stop at its next flush. A job already ended MUST refuse the cancel (409 from the REST routes).

_Why:_ an import stopped between two flushes leaves the dataset in a state its cursor describes.

**IO-134.** Removed on 2026-12-28 ([#944](https://github.com/pixano/pixano/pull/944)): a cancelled import can resume (IO-62), so it keeps its upload session, for as long as IO-104 (target) says, and no import has a staging any more ([DATA-69](./data-model.md#snapshots-manifests-and-lineage), target).

**IO-67 (target).** A running export MUST stop at its next page of record bundles, and read `cancelled`.

_Why:_ every job of import and export is cancelled the same cooperative way, and an export can take minutes.

_Today:_ an export is cancelled only while it waits to start. Once running, it ignores the cancel, runs to its end and reads `done`, the cancel left in its error field (`src/pixano/datasets/io/jobs.py`).

### The job store

How the store works today is described in [the job store today](#the-job-store-today). [SPEC-14](../README.md#rules) applies with [ARCH-5](./overview.md#control-plane), [ARCH-8](./overview.md#control-plane) and [ARCH-23](./overview.md#execution-plane): a change must not take this store further from them.

**IO-68.** The import and export jobs that the app runs, and the imports of the command line, MUST be recorded in one store per data directory, so that the app and the command line each see the jobs of the other. A command-line import MUST record its job there, with its progress and its cursor.

_Why:_ an import started from the command line must be visible, resumable and cancellable from the interface, and the other way round.

**IO-69.** A job whose process died MUST read `interrupted`, not `running`, and a job asked to cancel whose process died MUST read `cancelled`. Until the jobs of import and export are jobs of the queue, alive while their worker sends its heartbeat ([ARCH-5](./overview.md#control-plane), [ARCH-26](./overview.md#execution-plane), targets), the app when it starts, and `pixano data jobs` when it runs, MUST find a dead process by the process id its job recorded. That check holds only for processes of one host, in one PID namespace, run by one user, while no process id is reused.

_Why:_ a job that reads running forever cannot be resumed, and says what is false. Outside that scope the check fails both ways (`_pid_alive` and `mark_interrupted_on_boot`, `src/pixano/datasets/io/jobs.py`). A container that restarts during an import gives its server the same small process id: the job reads `running` forever, neither resumable nor cleaned. `pixano data jobs` run by another user, or in another PID namespace, gets a refusal to signal the process, counts it as dead, and turns a live import `interrupted`, which can then be resumed a second time. The job store records a heartbeat, but reads it for nothing.

**IO-108 (target).** Until imports are jobs of the queue ([ARCH-5](./overview.md#control-plane), [ARCH-23](./overview.md#execution-plane), targets), a resume, once accepted, MUST record the process that holds it, so that a resume waiting for another import to end never reads dead.

_Why:_ a resume waiting its turn is alive. Read dead, it can be accepted a second time, and two threads run the same import.

_Today:_ `submit_resume` sets the job `pending` and keeps the process id of the run that died, until the runner takes its lock and writes its own (`JobRunner.submit_resume` and `_run_import`, `src/pixano/datasets/io/jobs.py`). Meanwhile, `pixano data jobs` turns the job `interrupted`, a second resume is accepted, and two threads run the same job.

**IO-70.** Until imports write under a lease ([ARCH-14](./overview.md#data-plane)) and commit through a snapshot ([DATA-35](./data-model.md#snapshots-manifests-and-lineage), [DATA-69](./data-model.md#snapshots-manifests-and-lineage)) (targets), the REST routes MUST refuse an import or an export when the library is on S3, or is not `<data_dir>/library`, before anything is written (400). Until imports are jobs of the queue ([ARCH-23](./overview.md#execution-plane), target), `ImportEngine` MUST refuse a data directory it is built with as an S3 path (`UnsupportedStorageError`). The command line always uses the local `<data_dir>/library`. From Python, what `import_dataset` refuses is IO-107 (target), and `export_dataset` checks no storage.

_Why:_ staging and its rename, and the file lock, are made for a local disk. On S3 an import would leave a dataset half written and unprotected. The lease and the commit through a snapshot replace them on every storage, whether or not the import is a job of the queue. The job store is made for a local disk too, and it is in the data directory: a data directory on S3 waits for the jobs to leave it ([ARCH-5](./overview.md#control-plane), [ARCH-23](./overview.md#execution-plane), targets). The engine checks the type of the path only (`ImportEngine`, `src/pixano/datasets/io/engine.py`): on a network filesystem, such as NFS, an import runs, without the guarantee of the file lock or of the rename.

**IO-107 (target).** `import_dataset`, called from Python, MUST NOT take a data directory on S3, given as an `s3://` string or as an S3 path, for a local folder. While IO-70 holds, it refuses it, as `ImportEngine` refuses an S3 path.

_Why:_ a string `s3://…` names a bucket, never a local folder. Imported into a local folder of that name, the data lands where nobody looks, and the person reads a success.

_Today:_ `import_dataset` turns the data directory it is given into a local path (`ImportEngine(Path(data_dir))`, `src/pixano/datasets/io/api.py`), which `ImportEngine` then accepts: `s3://bucket/pixano` becomes a relative folder `s3:/bucket/pixano`, and `S3Path('/bucket/pixano')` the local folder `/bucket/pixano`. The import writes there without `UnsupportedStorageError`.

### Follow-ups after an import

**IO-71.** An import MAY ask for two follow-ups: the embeddings job of the dataset it imported into, and the job of the dataset's default statistics. IO-154 (target) adds a third, that nobody asks for. An import MUST queue them on the job queue of `pixano-worker`, and MUST NOT run them itself.

_Why:_ heavy work on a dataset runs in the worker ([ARCH-22](./overview.md#execution-plane)). The import itself is not a job of that queue yet ([ARCH-23](./overview.md#execution-plane), target).

**IO-72.** An import request MUST ask for the embeddings with `compute_embeddings` and `embeddings_model` (REST), or `--embeddings`, `--no-embeddings` and `--embeddings-model` (command line). Naming a model MUST count as asking. Unset, the deployment's default MUST apply (`PIXANO_EMBEDDINGS_AFTER_IMPORT`, true), but only where the job can run: a queue that answers, a worker that declared the job, and a model to name. The default MUST NOT apply to an import whose saved plan holds no still image. Asked for, the job MUST be kept whatever the queue says, and the import MUST say why it was not queued.

_Why:_ an installation without jobs, or an import of texts or videos, never reads a refusal it did not ask for. A person who asked is told what became of it. How the command line asks the queue today is IO-82.

**IO-73.** The model of the embeddings MUST be the request's, else `PIXANO_EMBEDDINGS_MODEL`, else the first embeddings model that the inferences serve, each inference given a bounded time to answer, one after the other ([the constants](#the-constants-today)). The command line MUST NOT ask the inference: its model is the one given, else `PIXANO_EMBEDDINGS_MODEL`. Without either, the default queues no embeddings, and an import that asked for them says that no model was named. With no model to name, nothing MUST be queued, not even the models the dataset already holds.

_Why:_ an inference that hangs must not hold an import. The command line may run where no inference is reachable.

**IO-74.** An import request MUST ask for the default statistics with `compute_statistics` (REST), or `--statistics` and `--no-statistics` (command line). Unset, the deployment's default MUST apply (`PIXANO_STATISTICS_AFTER_IMPORT`, true), but only where a worker declared the statistics job. Asked for, the job MUST be kept whatever the queue says. An import MUST ask the queue at most once for both follow-ups.

_Why:_ the same reasons as for the embeddings. A queue that does not answer must not be waited for twice.

**IO-75.** An import MUST keep its follow-ups with its job from the start, so that a resumed import still queues them.

_Why:_ the request is gone when an import resumes after its process died.

**IO-76.** An import MUST queue its follow-ups at most once. Once its data is in, and before the job reads `done`, it MUST record them as being queued, queue them, and record the outcome of each with `done`: each queued job's id, why it was not queued, or why it was not needed. A process that stops in between MUST leave the follow-up saying so, and a resume MUST NOT queue it again. A cancel that came too late to stop the import MUST queue nothing. The import MUST stay `done` whatever its follow-ups became.

_Why:_ a job queued twice computes twice. A job missing can still be started by hand, and the data that is in must not read as failed. A limit stays: an import whose process dies after its dataset moved from staging into the library, before the job reads `done`, stays `interrupted` for ever, since its resume is refused once its staging is gone (IO-62), and its follow-ups are never queued (`JobRunner._run_import`, `src/pixano/datasets/io/jobs.py`; `ImportEngine.run`, `src/pixano/datasets/io/engine.py`).

**IO-77.** On the dataset written, the embeddings follow-up MUST become one job per model name: the model the request named, first, then every model the dataset already holds, since the media the import added are in none of their embeddings. A model the deployment chose, the request naming none, MUST stand in only for a dataset without embeddings. A dataset without a still image MUST queue nothing, nor, until [DATA-43](./data-model.md#embeddings-statistics-queries-and-lifecycle-hygiene) (target) is reached, one whose `embeddings.json` cannot be read entirely. A held model that the inference no longer serves MUST be queued, and is refused at its job's planning.

_Why:_ one job per name, since a job computes the checkpoint the inference serves under that name. Today the follow-up records a model the deployment chose as `FollowUp.defaulted` (`src/pixano/api/jobs/follow_ups.py`). Each job computes the whole dataset again, since the embeddings job cannot compute only what is missing. The app cannot know what the worker's inference serves.

**IO-78.** On the dataset written, the statistics follow-up MUST become the job of every default statistic whose measured Lance table, `entities` or an annotation table such as `bboxes`, holds rows, each with the label the dataset or the library gave it. A dataset with nothing to count MUST queue nothing, and the follow-up MUST say it was not needed (`FollowUp.skipped`), which is not a refusal. A follow-up whose fitting fails MUST say so alone, and the others are queued.

_Why:_ a request cannot tell whether the dataset written holds anything to count, since an `add` import adds to a dataset that may hold entities already.

**IO-79.** After an `add` import, the statistics follow-up MUST give the records the import added their default statistics.

_Why:_ the records it added have no value yet. Today the follow-up computes every default statistic again, over the whole dataset, since the statistics job cannot compute only them (`src/pixano/api/jobs/follow_ups.py`, `src/pixano/datasets/statistic_choices.py`). The jobs spec writes the same fact as one to revisit. Whether jobs learn to compute only what an import added is an [open question](#open-questions).

**IO-154 (target).** An import that embedded videos that are slow to seek ([DATA-81](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target) MUST say how many, and MUST queue the job that makes their playback copies ([JOB-193](./jobs.md#the-playback-kind), target) as a follow-up, without being asked, where a worker declared that job. Elsewhere it MUST say that these videos stay slower to move in until the job runs. It MUST NOT make a copy itself, nor wait for one.

_Why:_ a person cannot tell how a video is encoded, and should not have to. The videos are open to everyone from the commit that brings them, and get faster on their own.

_Today:_ nothing looks at the keyframes of a video, and no job makes a copy.

**IO-80.** The follow-ups of one import MUST be queued in one transaction. The statements on the queue, and the locks they wait for, MUST be bounded in time ([the constants](#the-constants-today)). A database error MUST reach clients and the job as a generic reason, and its details MUST go to the log of the process that asked.

_Why:_ a stuck queue must not hold the import runner. A database error can name a host, a user or a password. Today the process that runs the import opens the transaction itself, the app or the command line (IO-82).

**IO-81.** `GET /io/imports/embeddings` MUST say whether a queue is configured, whether the job can run and why not, the deployment's default, the models to choose from, and the model proposed. `GET /io/imports/statistics` MUST say whether a queue is configured, whether the job can run and why not, and the default.

_Why:_ an interface offers a follow-up only where it can run, checked as the deployment says.

**IO-82.** While the command line imports in its own process and no catalogue holds its dataset, until the first of [ARCH-23](./overview.md#execution-plane) and [DATA-32](./data-model.md#storage-roots-platform-and-catalogue) (targets) is reached, it MUST read the deployment's settings, and ask the queue, only when a follow-up may follow. One other read comes once [ARCH-63](./overview.md#control-plane) (target) is reached: whatever follow-ups are asked, an import, a resumed one included, MUST then read the settings that name the production database, and read and write there the record of the default library. It MUST NOT ask the queue for that. The follow-ups of a command-line import MUST name the dataset in `<data_dir>/library`, the library it wrote into, whatever library the environment names. The command line MUST print what became of each after `pixano data import` and `pixano data jobs resume`.

_Why:_ an import with `--no-embeddings --no-statistics` must not need a queue, and today it needs neither the deployment's settings nor its database. ARCH-63 has it tell a new library from a lost one, which only the production database knows: with the default SQLite file, that asks for no server. Today the command line asks the queue whether a follow-up can run, and queues it, itself, on the deployment's `PIXANO_DATABASE_URL` (`_import_follow_ups` and `_follow_up_starter`, `src/pixano/cli/data.py`). ARCH-6 keeps that access, through the SQL layer. DATA-32 makes every import need the database, for the row of its dataset, and ARCH-23 makes the import a job of the queue. The worker must serve that library: a command-line import into another data directory queues a job the worker cannot find, and that job fails.

### Export

**IO-83.** An export MUST write to a destination folder. With `media: files`, the default, it MUST write the embedded bytes beside its output: `<split>/media/<view>/<id>.<ext>` for Pixano JSONL, `image/<split>/` for COCO. How a split or a view name that is not one plain segment of a path (empty, `.`, `..`, or holding `/` or `\`) appears in these paths is an [open question](#open-questions). With `media: uris`, it MUST write the stored URIs, and MUST refuse a dataset with embedded media, saying to use `files`.

_Why:_ an embedded dataset round trips only with its bytes written out. A URI export of embedded media would point to nothing.

**IO-135 (target).** An export with `media: uris` MUST refuse a dataset with embedded media before it writes anything.

_Why:_ a refusal that comes halfway leaves a partial export that reads as one.

_Today:_ the JSONL exporter refuses at the first embedded medium it meets, after it wrote `dataset.yaml` and the lines before it (`PixanoJsonlExporter._media_ref`, `src/pixano/datasets/io/formats/pixano_jsonl/exporter.py`). The COCO exporter leaves an empty destination folder.

**IO-111 (target).** Every file an export writes MUST stay inside its destination.

_Why:_ an export builds its paths from the split of each record and the logical name of each view, which an import took from its source. A split such as `/etc/cron.d`, or a view named `..`, would have the next export write files that its source chose, anywhere the server may write, as root in today's images ([ARCH-41](./overview.md#security), target).

_Today:_ the exporters join the split and the view's name to the destination without a check (`PixanoJsonlExporter.export` and `_media_ref`, `src/pixano/datasets/io/formats/pixano_jsonl/exporter.py`; `CocoExporter.export` and `_media_ref`, `src/pixano/datasets/io/formats/coco/exporter.py`), and a record's `split` is any string (`src/pixano/schemas/records.py`).

**IO-112.** Removed on 2026-12-05 ([#886](https://github.com/pixano/pixano/pull/886)): whether an import refuses a split or a logical view name that is not one safe segment of a path, or an export encodes or refuses it, is undecided, and is an [open question](#open-questions).

**IO-84.** An export MUST read the dataset by pages of records: per Lance table, the rows of a page of records at once, and a table with media in batches of the page's records. How it reads the record ids, in one scan or by pages, and how it sizes the batches of media, is the [open question](#open-questions) on the memory an export holds.

_Why:_ the exporter of 0.7 queried each table for each record, which grows as records times tables. Today the reader is `RecordBundleReader` (`src/pixano/datasets/io/reader.py`). It reads every record id in one scan and holds them all, and a whole page of records with all their rows before it gives the first. On each page, the first batch of a table with media takes 64 records, or the whole page when it holds fewer, whatever their size, and each later one keeps the size of the batch before it until a batch holds media bytes, and is then sized against a byte budget ([the constants](#the-constants-today)) from the bytes per record of the last batch that held some, up to a page and down to one record at a time, even when a record holds more than the whole budget: they bound neither what one query reads nor what the export holds: whether that is to be bounded, and how, is an [open question](#open-questions). Nothing fixes the version an export reads: the reader opens each Lance table on its own, at its latest version then, so an edit made during the export can leave its Lance tables inconsistent with each other, and the worker's compaction, which deletes the versions older than an hour, can delete the fragments of a version an export of hours still reads, which then fails halfway. [ARCH-18](./overview.md#data-plane), [DATA-34](./data-model.md), [DATA-38](./data-model.md) and [DATA-49](./data-model.md) (targets) have an export read one snapshot, which compaction keeps.

**IO-122.** Removed on 2026-12-05 ([#886](https://github.com/pixano/pixano/pull/886)): whether the memory of an export is strictly bounded, or may hold the ids of every record, one per record, is undecided, and is an [open question](#open-questions).

**IO-85.** An export leaves the statistics out ([DATA-45](./data-model.md)): its reader MUST skip the statistics Lance tables.

_Why:_ statistics are computed from a dataset, and computed again on another ([DATA-45](./data-model.md)).

**IO-86.** Removed on 2026-12-03 ([#886](https://github.com/pixano/pixano/pull/886)): clusters came from the open PR #858, and may return with that PR, under a new number (SPEC-5), in its own spec PR with the rule of `data-model.md` for their Lance table.

**IO-87.** The `pixano_jsonl` exporter MUST write boxes, masks, keypoints, multi-paths, text spans, classifications, tracklets, entity dynamic states and conversations. The `coco` exporter MUST write boxes, masks and keypoints. No exporter writes a relation, a time series or an embedding.

_Why:_ this is what each format can say today. The grammar of JSONL reserves `relation` (IO-36).

**IO-88.** The `pixano_jsonl` option `include_record_fields` MUST add the chosen base fields of a record (`status`, `created_at`, `updated_at`, `comment`) to the exported `attrs`. The exported `dataset.yaml` MUST record it under `options`, where an import ignores it.

_Why:_ by default the base fields stay out, so that a re-import starts them fresh. The record in `dataset.yaml` says how the export was made, and keeps the file a valid import spec.

**IO-89.** An export MUST NOT hold the request that starts it: `POST /io/exports` answers 202 with its job.

_Why:_ an export can take minutes, which a request must not wait for.

### Export by review status

**IO-90.** An export MAY keep only the model annotations of chosen review statuses. The review selection MUST be `ExportSpec.review_statuses`, a list of `pending` and `accepted`, empty by default, beside `format` and `media`. The REST routes MUST take it as `review_statuses`, the command line as the repeatable `--review-status`, the Python API as `export_dataset(review_statuses=...)`, and all three MUST validate it through `ExportSpec`. It MUST be kept in one order without repeats. It MUST be refused inside `options`. The job MUST record it, and the exported `dataset.yaml` MUST record it under `options.review_statuses`, where an import ignores it.

_Why:_ a training set takes what people accepted. Two equal selections must read the same. A selection copied back into `options` would select nothing while reading as if it did.

**IO-91.** The selection MUST filter only the annotations that a model produced and that a person can review. An annotation that no model produced MUST always be exported. A model's relations and text spans MUST be kept whatever their status.

_Why:_ a person's work is never filtered by a review status. No interface can review a relation or a text span yet, so nobody could have accepted one. Today `pixano.schemas.is_reviewable_annotation` tells which annotations a person can review.

**IO-92.** The selection MUST count a model annotation without a status as `pending`, as [DATA-14](./data-model.md) says: it was written before review statuses existed, or it was imported again from JSONL, whose grammar carries no status.

_Why:_ an annotation nobody reviewed must not pass as accepted.

**IO-93.** Tracklets MUST NOT be filtered by their status. A tracklet that no model produced MUST keep its entity. A model's tracklet MUST go with its entity, and MUST NOT keep it.

_Why:_ a model's tracklet is the span of an entity across frames, which the kept annotations of each frame still name. A tracklet a person drew is a person's work.

**IO-94.** In an export of a dataset nobody writes meanwhile (IO-84), an entity MUST be dropped only when it had annotations, the selection removed all of them, and nothing kept points at it: neither the `parent_id` of a kept entity, nor the `subject_id` or `object_id` of a kept relation, whether they name the entity or one of its annotations, a tracklet included. A kept entity MUST keep its parent, and so on up. A dropped entity MUST take its dynamic states and its tracklets with it. An entity that never had an annotation MUST stay.

_Why:_ an export must not leave a reference to a row it left out. Since no exporter writes a relation (IO-87), an entity that only a relation keeps is exported with no annotation: in JSONL with its attributes, tracklets and states, in COCO not at all.

**IO-95.** The selection MUST be applied once, in the reader that every exporter shares (IO-84), in memory on each bundle, with no extra query, so that every format exports the same rows.

_Why:_ two exporters that each filtered their own way would disagree. Today that reader is `RecordBundleReader` (`src/pixano/datasets/io/reader.py`).

**IO-96.** With no selection, the shared reader (IO-95) MUST filter nothing, so that an export of a dataset nobody writes meanwhile (IO-84) holds what its format writes of every record, and the id-equal round trip of IO-40 MUST hold. A filtered export MUST be a subset that imports again, id-equal on the rows it keeps.

_Why:_ the feature must cost nothing to those who do not use it. It does not freeze the bytes of an export: IO-44, IO-52, IO-106 and IO-138 (targets), and [API-94](./rest-api.md#the-datasets) (target), change what an export writes.

### The command line

The commands as they are today are listed in [the command line today](#the-command-line-today). Today, `pixano data import` and `pixano data jobs resume` run the import in the process of the command, and `pixano data export` runs the export in its own process and records no job.

**IO-97.** `pixano data import` MUST record its import in the job store (IO-68). `pixano data import` and `pixano data jobs resume` MUST wait for the import to end, and print how it ended.

_Why:_ a person at a terminal sees the import end where they started it, and the interface sees it too.

**IO-98.** The source of `pixano data import` MUST be an existing local path, else a Hub dataset id, written `hub://org/name` or `org/name`. A Hub source with `--format auto` MUST be read as `lerobot`.

_Why:_ LeRobot is the only format that reads the Hub today. A local path `org/name` that does not exist, such as a folder misspelled, is read as a Hub id and downloaded (`SourceRef.from_string`, `src/pixano/datasets/io/importer.py`); the REST routes do the same, and which Hub sources they take is an [open question](#open-questions).

**IO-99.** Until the folder of a dataset is made from its ID ([DATA-67](./data-model.md#storage-roots-platform-and-catalogue), target), `pixano data export` MUST find the dataset by its folder name in `<data_dir>/library`, else by its id.

_Why:_ a person knows a dataset by its name.

**IO-100 (target).** A command-line flag that is not given MUST NOT override the import spec.

_Why:_ a `dataset.yaml` must import the same way from the command line as from the interface (IO-7).

_Today:_ `--mode` defaults to `create`, and replaces the mode of the import spec whenever the two differ. A `dataset.yaml` that says `mode: add` imports as `create` unless `--mode add` is given again (`src/pixano/cli/data.py`, `_build_spec`). The other flags apply only when given.

### The REST routes

The routes as they are today are listed in [the routes today](#the-routes-today).

**IO-101.** Under `/io`, starting an import, an export or a resume MUST answer 202 with the job, and MUST NOT wait for it. A client MUST follow it with `GET /io/jobs/{job_id}`.

_Why:_ a request must not wait for an import.

**IO-102.** An import MUST start from a saved plan (`plan_id`), with the import spec of its analysis (IO-117), or from a source and an import spec. A `plan_id` unknown or expired MUST be answered 409, and the person analyzes again. `POST /io/analyze` MUST refuse a source that cannot be analyzed: with an error, or with a plan whose error finding says why (IO-16).

_Why:_ the import a person reviewed is the one that runs (IO-19).

**IO-117 (target).** A saved plan MUST keep the import spec it was analyzed with, so that an import started from its `plan_id` alone runs that spec.

_Why:_ the routes table offers `{plan_id}` as a body of its own. A client that sends it alone must get the import it reviewed, not a failure.

_Today:_ the SQLite table `plans` keeps the plan and its source, not its spec (`src/pixano/datasets/io/jobs.py`). An import started from `{plan_id}` alone merges the source's `dataset.yaml` with an empty spec: when the analysis had a spec, the import answers 202 and then fails with "The import settings changed after analysis", or, from an upload session, is answered 422 for its missing `dataset.name` (`_checked_import`, `src/pixano/api/routers/data_io.py`; `ImportEngine.run`, `src/pixano/datasets/io/engine.py`). The import wizard sends the spec again with the `plan_id`.

**IO-114.** Removed on 2026-12-03 ([#886](https://github.com/pixano/pixano/pull/886)): [API-4](./rest-api.md#every-route) and [API-5](./rest-api.md#every-route) already say how every route answers its errors, `/io` included. Refusing an invalid import spec before any job is IO-115, and how a source or an import spec that refuses a request is answered is an [open question](#open-questions).

**IO-115 (target).** An import spec, or a `dataset.yaml`, that is not valid MUST be refused before any job starts, with the keys at fault.

_Why:_ a person corrects a key, not a job that failed after it was accepted.

_Today:_ `POST /io/imports` validates no import spec before it answers 202: the job then reads `error`, with a Python trace (`start_import` and `_checked_import`, `src/pixano/api/routers/data_io.py`; `JobRunner._run_import`, `src/pixano/datasets/io/jobs.py`).

**IO-103.** A browser MUST be able to send a source file by file: `POST /io/uploads` opens an upload session, `PUT /io/uploads/{upload_id}/files/{path}` writes one file at its relative path, `DELETE /io/uploads/{upload_id}` drops the session. A relative path that is absolute, holds `..` or `.` or a backslash MUST be refused. The import then reads the session's folder, and MUST be given `dataset.name`, since the folder's name means nothing. A session MUST be deleted once its import is done, and kept while its import is `pending` or `running`, and while it can resume (IO-62), for as long as IO-104 (target) says. When several imports read one session, each deletion that this rule asks for waits for the last of them (IO-104, target). Until a cancelled import can resume, the session of one cancelled while it runs or waits to start MUST be deleted at once. Once the catalogue records what an import has committed (IO-62), a session MUST NOT be kept for an import that will not read it again: one that was cancelled before its first commit, one whose last commit is made, or one whose dataset was deleted, whatever its mode and its state. Until IO-104 (target) removes them while the server runs, the app MUST delete, when it starts, the sessions that no such job reads and that are older than the grace delay of uploads ([the constants](#the-constants-today)).

_Why:_ a person imports from their own machine, not only from a path the server sees. The session answers its folder as a path of the server, which the import then takes as its `source`, a dependence on the server's machine that [ARCH-54](./overview.md#repository-packages-and-frontend) (target) removes. The checks on the path keep the file an upload writes inside its session. They do not keep inside it the paths that the uploaded source names: where those may lead is an [open question](#open-questions).

**IO-137 (target).** An upload session MUST be one that the server opened, a direct child of the folder of uploads, and every file that an upload writes MUST stay inside its session once its path is resolved, on every platform.

_Why:_ the checks of IO-103 look at the relative path as a string of `/`-separated parts. On Windows, a drive letter or a backslash leads out of it.

_Today:_ any folder under the folder of uploads whose name holds no `/` and does not start with a dot is taken as a session, and a relative path such as `C:x` is not refused (`_upload_dir` and `_staged_path`, `src/pixano/api/routers/data_io.py`).

**IO-104 (target).** Several imports MAY read one upload session, and it MUST be kept until the last of them needs it no more. An import needs it from the answer 202 to its request until it ends or stops. One that stopped needs it for 30 days more, only when a resume would read its source again (IO-62): after these 30 days, it can no longer resume. The others release it at once, among them those that IO-103 names: an import cancelled before its first commit, one whose last commit is made, and one whose dataset was deleted, even during these 30 days. While an import needs a session, its files MUST NOT change: `DELETE /io/uploads/{upload_id}` and `PUT /io/uploads/{upload_id}/files/{path}` MUST be answered 409, and delete, add or replace nothing. So MUST a `PUT` whose file was still arriving when the import was accepted. A session that no import needs MUST be removed while the server runs, not only when it starts, and one that no import ever read, after the grace delay of IO-103.

_Why:_ a server that runs for weeks would otherwise keep every abandoned upload on its disk. A folder sent once can fill two datasets, or one under two id namespaces, and two imports run at once (IO-55): the first to end must not take the source from the other. To keep the folder a little longer costs less than to refuse the second import, and have a person send it again. An import checks the fingerprint of its source once, when it starts or resumes: a file replaced after that would bring in an image that nobody reviewed (IO-19). A person who has other files to send opens another session. An import that failed or was cancelled can resume, and a person who does not want it to has nothing to say or do: its copy of the folder goes after the delay of the trash ([DATA-77](./data-model.md#deleting-a-dataset), target), and the records that it brought stay. That cleanup is work of the job queue ([ARCH-23](./overview.md#execution-plane)), with its state in the production database ([ARCH-5](./overview.md#control-plane)), not a thread of the app ([ARCH-8](./overview.md#control-plane)).

_Today:_ a session is removed only when the app starts, once older than 24 hours, and that of an import in `error` that has a cursor never is (`boot_recover`, `src/pixano/datasets/io/jobs.py`). An import that is done or cancelled deletes its session even when another one waits to read it, which then fails with `invalid_source` (`_discard_upload_source`), and `DELETE` looks for no import. Neither does `PUT`, which writes each file in its place as it arrives (`upload_session_file`, `src/pixano/api/routers/data_io.py`): a file replaced after the import checked its source is imported.

**IO-105 (target).** The deprecated routes `POST /datasets/import` and `GET /datasets/import/{job_id}` MUST be removed.

_Why:_ they were kept one release, for the import modal of 0.7, which no app uses any more.

_Today:_ both routes are still served (`src/pixano/api/routers/data_io.py`). Neither app calls them. The import of `unlabeled_videos` decodes every frame with OpenCV into a temporary folder (`tempfile.mkdtemp`) that nothing deletes.

## The keys of the import spec

An `ImportSpec`, as a `dataset.yaml` file writes it. Every level refuses a key it does not know, except `options`, and, until IO-133 (target), the mappings inside `schema`.

| Key                              | Default                                                                                        | Meaning                                                                                                                                                                                             |
| -------------------------------- | ---------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `pixano`                         | `2`                                                                                            | The version of the import spec. Only `2`.                                                                                                                                                           |
| `dataset.name`                   | the name of the schema, else the name of the source folder or Hub repo                         | The name of the dataset in the library, kept verbatim for exact-name matching (IO-147, target), so `pick-cube` and `pick_cube` stay distinct; today the folder name is folded to snake case (`src/pixano/datasets/io/engine.py`). |
| `dataset.description`            | `""`                                                                                           | Its description.                                                                                                                                                                                    |
| `dataset.workspace`              | `undefined`                                                                                    | The workspace, whose preset gives the schema when nothing else does (IO-8). Some formats pick one when it is `undefined` (IO-46, IO-38).                                                            |
| `format`                         | `auto`                                                                                         | A format name, or `auto` (IO-5).                                                                                                                                                                    |
| `media.mode`                     | `embed` (for LeRobot, IO-123, target)                                                          | `embed` or `uri` (IO-22, IO-23).                                                                                                                                                                    |
| `media.uri_prefix`               | none                                                                                           | In `uri`, the prefix put before a local path that IO-23 would otherwise refuse; a text view (IO-28) and a COCO image (IO-42) do not take it. [DATA-22](./data-model.md) (target) bounds the result. |
| `schema.views`                   | none                                                                                           | Each logical view name, with its kind (`image`, `video`, `sequence_frames`, `text`, `point_cloud`), or `{kind, attrs, pixel_values}` (IO-144, target). Views of one kind share their attrs.         |
| `schema.record`, `schema.entity` | none                                                                                           | `{attrs}`: the fields added to the record or to the entity.                                                                                                                                         |
| `schema.entity_dynamic_state`    | none                                                                                           | `{attrs}`: the fields of the per-frame states of an entity.                                                                                                                                         |
| `schema.annotations`             | the preset's                                                                                   | A list of slots, or a mapping of each slot to `{attrs}`. It replaces the slots of the preset: the kinds read, their classes, and until IO-106 (target) the annotation Lance tables.                 |
| `schema_manifest`                | none                                                                                           | A full schema, copied as it is (IO-8).                                                                                                                                                              |
| `defaults`                       | `{}`                                                                                           | The source of the annotations (IO-11).                                                                                                                                                              |
| `ids.policy`                     | `derive`                                                                                       | `derive` or `explicit` (IO-12).                                                                                                                                                                     |
| `ids.namespace`                  | the name of the source folder (an upload session: an open question, IO-35), or the Hub repo id | The namespace of the derived ids (IO-35).                                                                                                                                                           |
| `mode`                           | `create`                                                                                       | `create` or `add`. Today, `overwrite` too (IO-53).                                                                                                                                                      |
| `options`                        | `{}`                                                                                           | The options of the format (IO-13). `pixano_jsonl`: `frames`, `fps`, `max_frames_per_video` (IO-37). `lerobot`: `episodes`, `frames`, `max_frames_per_episode`, `tolerance_s` (IO-46).               |

A field the shorthand declares takes one of the types IO-8 names: a field type that the description of a dataset holds, other than a fixed-size vector, alone or as a list. It has no key for a field that may be null (IO-138).

A color camera, and a depth camera that declares its pixel values:

```yaml
schema:
  views:
    rgb:
      kind: image
    depth:
      kind: image
      pixel_values:
        modality: depth
        dtype: uint16
        unit: m
        scale: 0.001
        valid_range: [200, 10000]
        invalid_values: [0, 65535]
        default_display_range: [500, 5000]
```

## Pixano JSONL v2 grammar

Each line of a `metadata.jsonl` file is one record, written as a JSON dictionary on one physical line.

**The header**, line 1, optional, sets defaults for the file:

```json
{
  "$pixano": "jsonl/2",
  "defaults": {
    "bbox": { "format": "xywh", "is_normalized": true },
    "source": { "type": "ground_truth", "name": "import" }
  }
}
```

`source.type` is one of `model`, `human`, `ground_truth`, `other`.

**A record line** takes these keys, and no other:

| Key                | Type                  | Meaning                                                                |
| ------------------ | --------------------- | ---------------------------------------------------------------------- |
| `id`               | string, optional      | The record id. Derived when absent (IO-35).                            |
| `split`            | string, optional      | The split. The folder name when absent.                                |
| `attrs`            | dictionary, optional  | The record's own fields, declared in the schema.                       |
| `views`            | dictionary            | One value per logical view name, read by the kind the schema declares. |
| `entities`         | list of entities      | The entities of the record, with their annotations.                    |
| `conversations`    | list of conversations | Visual Q&A turns.                                                      |
| `annotation_files` | list of sidecars      | Annotations kept in files beside the metadata, for long videos.        |

**A view value**, by the kind the schema declares:

| Kind              | Value                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| ----------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `image`           | `"path.jpg"`, or `{"uri", "width"?, "height"?}`                                                                                                                                                                                                                                                                                                                                                                                           |
| `video`           | `{"uri", "fps"?, "from_timestamp"?: 0.0, "to_timestamp"?}`: a time window in the file. `to_timestamp` absent or null runs the window to the end of the medium, stored as its probed end, or null for one given by URI, until IO-149 (target) ([DATA-13](./data-model.md), [DATA-51](./data-model.md)). A negative value, the end marker of older files, reads the same. The missing technical fields of an embedded medium are probed.    |
| `sequence_frames` | `{"frames": [{"uri", "frame_index"?, "timestamp"?}], "fps"?}`, or `{"frame_pattern": "frames/*.jpg", "fps"}`. Exactly one of the two. IO-148 (target) says when a list needs its `fps`.                                                                                                                                                                                                                                                   |
| `text`            | `{"uri"}` or `{"content"}`. Exactly one of the two (IO-28).                                                                                                                                                                                                                                                                                                                                                                               |
| `point_cloud`     | `{"uri"}`                                                                                                                                                                                                                                                                                                                                                                                                                                 |

**An entity** is `{"id"?, "parent_id"?, "attrs"?, "annotations"?, "tracklets"?, "states"?}`. A tracklet is `{"id"?, "view", "start_timestep", "end_timestep", "start_timestamp"?, "end_timestamp"?}`. A state is `{"frame_index", "attrs"}`. When an entity gives no tracklet and the import's schema declares the slot `tracklet` (IO-106), one tracklet is derived per view, from the first to the last frame its annotations name.

**An annotation** is discriminated by `kind`. Every kind takes `view` (needed when the schema declares more than one view), `id`, `frame_index`, `source` and `attrs`, plus:

| Kind                                | Payload                                                                                                                                                                                                             |
| ----------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `bbox`                              | `coords` (4), `format` (`xywh` or `xyxy`), `is_normalized`, `confidence`. `format` and `is_normalized` from the header when absent, else the error finding `bbox_defaults_required`: never guessed from the values. |
| `mask`                              | `rle: {size: [h, w], counts}`, or `polygons: [[x, y, ...]]`, stored as RLE. Exactly one of the two.                                                                                                                 |
| `keypoints`                         | `template_id`, `coords` (two per state), `states` (`visible`, `invisible`, `hidden`)                                                                                                                                |
| `multi_path`                        | `coords`, `num_points`, `is_closed`                                                                                                                                                                                 |
| `text_span`                         | `mention`, `spans_start`, `spans_end` (same length)                                                                                                                                                                 |
| `classification`                    | `labels`, `confidences`?                                                                                                                                                                                            |
| `bbox3d`, `keypoints3d`, `relation` | Reserved (IO-36).                                                                                                                                                                                                   |

**A conversation** is `{"id"?, "messages": [...]}`. A message is `{"type": "SYSTEM" | "QUESTION" | "ANSWER", "content", "question_type"?, "choices"?, "user"?, "views"?}`. A `QUESTION` needs `question_type`. A question's `number` is its position among the questions, from 0. An answer takes the number of its question, a `SYSTEM` message 0. `user` defaults to the header's source name, else `import`.

**A sidecar** needs a `sequence_frames` view, and matches its files to frames by file stem:

- `{"kind": "mask", "view", "pattern": "masks/*.png", "encoding": "index_png", "entity_map": {"1": "bear_1"} | "auto"}`: indexed PNG files, each pixel value one entity. The entities an `entity_map` names are entities of the sidecar's own, never the line's entity of that id (IO-35).
- `{"kind": "bbox", "view", "pattern": "boxes/*.json", "encoding": "track_json"}`: one JSON file per frame, of the shape `{"view_name"?, "objects": [{"track_id", "bbox", "category", ...}]}`, where `track_id` joins the boxes of one entity into a tracklet.

## The job store today

This section describes the code as it is. A change must not take it further from [ARCH-5](./overview.md#control-plane), [ARCH-8](./overview.md#control-plane) and [ARCH-23](./overview.md#execution-plane) ([SPEC-14](../README.md#rules)).

- **Where.** A SQLite file in WAL mode, `<data_dir>/.pixano/jobs.sqlite` (`src/pixano/datasets/io/jobs.py`). Its SQLite table `jobs` holds each job's kind, dataset, status, spec, plan id, progress, cursor, import manifest path, error, process id, heartbeat, times and follow-ups. Its SQLite table `plans` holds each saved plan, its source, its source fingerprint and its expiry. Opening the store creates the file and its two SQLite tables when they are missing, and adds to `jobs` a column a newer version needs.
- **Who runs the jobs.** In the app, one `JobRunner` per data directory runs one import or export at a time, each in a thread of the app. The command line runs its own import in its own process. The store also holds the `embed` jobs of `POST /datasets/{id}/embeddings/compute`, which run in a thread of the app of their own (`src/pixano/api/embeddings.py`, [`rest-api.md`](./rest-api.md)): `GET /io/jobs` lists them, and IO-69 turns them `interrupted`. The other rules of this spec do not apply to them.
- **States.** `pending`, `running`, `interrupted`, `done`, `error`, `cancelled`, `rolled_back`. A cancel asked of a running job is written into its error field, until the job stops.
- **Liveness.** A job is alive while its process id answers a signal 0. A process the caller may not signal counts as dead. A job records neither its host nor its PID namespace, and its heartbeat is written but not read (IO-69).
- **Progress.** The engine sends progress events to the job, at most every 0.5 s. Clients poll it: no push.
- **Plans.** A saved plan expires after 24 hours. An import whose plan expired must be analyzed again, and an interrupted import that used it cannot resume.
- **Other state under `<data_dir>/.pixano/`.** `staging/` (IO-56, IO-58), `trash/` and `journal/` (IO-57), `sources/` (IO-62), `uploads/` (IO-103).

## The routes today

All under `/io`, except the deprecated pair.

| Route                                        | Body                                                                                                                | Answer                                                                                                                                                                                    |
| -------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GET /io/formats`                            |                                                                                                                     | Each format: `name`, `title`, `can_import`, `can_export`, `capabilities`                                                                                                                  |
| `POST /io/uploads`                           |                                                                                                                     | 201, `{upload_id, source}`                                                                                                                                                                |
| `PUT /io/uploads/{upload_id}/files/{path}`   | The file's bytes                                                                                                    | `{path, bytes}`. 400 for a path IO-103 refuses, 404 for an unknown session. 409 while an import needs the session, once IO-104 (target) is reached.                                       |
| `DELETE /io/uploads/{upload_id}`             |                                                                                                                     | 204. 404 for an unknown session. 409 while an import needs it, once IO-104 (target) is reached.                                                                                           |
| `POST /io/analyze`                           | `{source, spec, save_plan: true}`                                                                                   | The plan, with `plan_id` when saved. 422 when the source cannot be analyzed, or 500 in plain text when the error is not a `PixanoDataError` ([open question](#open-questions)).           |
| `GET /io/imports/embeddings`                 |                                                                                                                     | `{queue_configured, available, reason, enabled_by_default, models, default_model}`                                                                                                        |
| `GET /io/imports/statistics`                 |                                                                                                                     | `{queue_configured, available, reason, enabled_by_default}`                                                                                                                               |
| `POST /io/imports`                           | `{plan_id, spec}` (IO-102) or `{source, spec}`, with `compute_embeddings`, `embeddings_model`, `compute_statistics` | 202, the job. 422 without `plan_id` nor `source`, or from an upload session without `dataset.name`. 409 for a `plan_id` unknown or expired.                                               |
| `POST /io/exports`                           | `{dataset, destination, format: "pixano_jsonl", media: "files", options, review_statuses}`                          | 202, the job. 422 when `ExportSpec` refuses the body. 404 when the dataset is not in the library. `dataset` is the folder's name in the library, made snake case: an id is not looked up. |
| `GET /io/jobs?limit=50`                      |                                                                                                                     | The jobs, newest first. `limit` has no bound.                                                                                                                                             |
| `GET /io/jobs/{job_id}`                      |                                                                                                                     | The job. 404 when it is unknown.                                                                                                                                                          |
| `POST /io/jobs/{job_id}/cancel`              |                                                                                                                     | The job. 409 when it ended. 409 for an unknown job too.                                                                                                                                   |
| `POST /io/jobs/{job_id}/resume`              |                                                                                                                     | 202, the job. 409 when it is unknown, or its state, its cursor or its source keep it from resuming. The other refusals of IO-62 come after the 202: the job reads `error`.                |
| `DELETE /io/jobs/{job_id}`                   |                                                                                                                     | The job, rolled back. 409 when the rollback is refused. 409 for an unknown job too.                                                                                                       |
| `POST /datasets/import` (deprecated)         | `{source_dir, import_type: "unlabeled_images" \| "unlabeled_videos", dataset_name}`                                 | 200, the legacy job shape                                                                                                                                                                 |
| `GET /datasets/import/{job_id}` (deprecated) |                                                                                                                     | The legacy job shape                                                                                                                                                                      |

The `mode` and the `format` of an import are fields of its `spec`. A job is `{job_id, kind, dataset, status, progress, error, created_at, updated_at, follow_ups}`, and each follow-up is `{kind, params, job_id, error, skipped}`.

## The command line today

`pixano dataset` is another name for `pixano data`.

| Command                                                                                                                                                                                                                                                                                                                                                               | What it does                                                                                   |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| `pixano data import DATA_DIR SOURCE [--format auto] [--spec FILE] [--name NAME] [--workspace W] [--mode create\|overwrite\|add] [--media embed\|uri] [--namespace NS] [--episodes SEL] [--max-frames N] [--dry-run] [--yes] [--importer FILE.py:Class] [--info-py FILE.py:attr] [--embeddings/--no-embeddings] [--embeddings-model M] [--statistics/--no-statistics]` | Analyzes, prints the plan, asks, imports. `--episodes` and `--max-frames` are LeRobot options. |
| `pixano data export DATA_DIR DATASET DESTINATION [--format pixano_jsonl\|coco] [--media files\|uris] [--include-record-field F]... [--review-status S]...`                                                                                                                                                                                                            | Exports, in its own process.                                                                   |
| `pixano data jobs DATA_DIR [list\|show\|cancel\|resume\|rollback] [JOB_ID]`                                                                                                                                                                                                                                                                                           | Reads and acts on the job store. Marks the jobs whose process died `interrupted` first.        |
| `pixano data formats`                                                                                                                                                                                                                                                                                                                                                 | Lists the registered formats.                                                                  |
| `pixano data optimize DATA_DIR DATASET`                                                                                                                                                                                                                                                                                                                               | Indexes and compacts a dataset ([DATA-46](./data-model.md), [DATA-49](./data-model.md)).       |
| `pixano data fix-creation-dates DATA_DIR`                                                                                                                                                                                                                                                                                                                             | Fills an empty `creation_date` of each dataset from its oldest record.                         |

A third-party format author tests an importer with `DatasetImporterTestCase` (`pixano.datasets.io.testing`): it runs the importer end to end into a temporary data directory and checks the rows of each table.

## The constants today

The constants that the rules name, with their values today. A rule binds the mechanism, not the value: these are tuning. A default that a rule states, such as `tolerance_s` (IO-46), is a decision, not one of these.

| Constant                                                                         | Value                              | Where                                                    | Rules                        |
| -------------------------------------------------------------------------------- | ---------------------------------- | -------------------------------------------------------- | ---------------------------- |
| Media files probed at analyze (`AnalyzeLimits.max_media_probes`)                 | 32                                 | `src/pixano/datasets/io/plan.py`                         | IO-18                        |
| Previews kept at analyze (`AnalyzeLimits.max_previews`)                          | 5                                  | `src/pixano/datasets/io/plan.py`                         | IO-18                        |
| Flush bounds (`DEFAULT_FLUSH_ROWS`, `DEFAULT_FLUSH_BYTES`)                       | 4,096 rows, 256 MiB                | `src/pixano/datasets/io/engine.py`                       | IO-59                        |
| COCO index held in memory (`_SPILL_THRESHOLD`)                                   | 500,000 annotations                | `src/pixano/datasets/io/formats/coco/importer.py`        | IO-41                        |
| Wait for an inference's embeddings models (`EMBEDDINGS_MODELS_LOOKUP_TIMEOUT_S`) | 5 s per inference                  | `src/pixano/api/routers/data_io.py`                      | IO-73                        |
| Statements and lock waits on the queue (`QUEUE_STATEMENT_TIMEOUT_MS`)            | 5 s                                | `src/pixano/api/jobs/follow_ups.py`                      | IO-80                        |
| Grace delay of an upload session                                                 | 24 hours                           | `boot_recover`, `src/pixano/datasets/io/jobs.py`         | IO-103, IO-104               |
| Expiry of a saved plan                                                           | 24 hours                           | `JobStore.save_plan`, `src/pixano/datasets/io/jobs.py`   | IO-63                        |
| Progress written to a job, at most every                                         | 0.5 s                              | `JobSink`, `src/pixano/datasets/io/jobs.py`              |                              |
| Export pages (`page_size`, `max_bytes_in_flight`, `initial_blob_batch`)          | 1,024 records, 256 MiB, 64 records | `RecordBundleReader`, `src/pixano/datasets/io/reader.py` | IO-84, and its open question |

## Open questions

- **An import in `uri` that extracts frames.** While extraction exists, an import in `uri` that extracts frames, with `frames: extract` or for a media-only view the import spec declares `sequence_frames`, decodes a local video file and embeds its frames, as in `embed` (IO-27), instead of refusing its path, as IO-23 does for other local paths (`LeRobotImporter._extract_frames`, `src/pixano/datasets/io/formats/lerobot/importer.py`; `_media_only_frames`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`). From the Hub, it downloads the video files, as a Hub import in `uri` with `frames: reference` does today too, which IO-51 (target) stops. Is such an import refused at analyze, or does it decode and embed the frames? It is the default import of a public Hub repository once IO-123 (target) makes `uri` its default, since `frames` defaults to `extract`. The import of metadata only that IO-123's Why promises then holds with `frames: reference` only.
- **Which formats come next, and in which order.** LeRobot v2 and v3, COCO and Pixano JSONL ship. MCAP and ROS 2 bags, RLDS and HDF5, and simulator rollouts do not ([ARCH-16](./overview.md#data-plane), [ARCH-17](./overview.md#data-plane)).
- **The paths a source names, from the REST routes, the command line and Python.** A source names local paths: a medium, the file of a text, a `frame_pattern`, a sidecar, the `file_name` of a COCO image, a path of a LeRobot layout. Today a path that a source names is taken as it is when absolute, and joined to its base folder without a check when it holds `..` (`MediaResolver._local_path`, `src/pixano/datasets/io/media.py`). A local text file is read in both media modes (`src/pixano/datasets/io/formats/pixano_jsonl/importer.py`), and a COCO image is looked for by its `file_name` under four folders (`src/pixano/datasets/io/formats/coco/importer.py`). The routes check only the path of the file an upload writes (`src/pixano/api/routers/data_io.py`). [ARCH-38](./overview.md#security) (target) keeps the path that a route takes inside the roots the deployment configures, and a source that names any file of the server goes around it: with no authentication yet ([ARCH-35](./overview.md#security), target), a client uploads a `metadata.jsonl` whose text view names `/proc/self/environ` or `../../root/.aws/credentials`, imports it, and reads the file back from the dataset, and the finding `Media file not found: <path>` tells a client which files exist. When a REST route starts the import, where must a path the source names lead once `..` and symbolic links are resolved: inside the source itself, the cache of the Hugging Face client counting as inside a Hub source since each file of a snapshot is a symbolic link to a blob of that cache, or inside the roots of ARCH-38? Is a path that leads elsewhere an error finding of analyze, or refused another way? A source given on the command line or to the Python API names absolute paths of the person's own machine today, which embed works with: do they keep that freedom, or does every import keep its paths inside the same boundary?
- **Split and view names that are not one plain segment of a path (empty, `.`, `..`, or holding `/` or `\`).** An export writes the split of each record and the logical name of each view as folders (IO-83), and IO-111 (target) keeps every file it writes inside its destination. Today an import takes the `split` of a line, and a view's name, as they are (`src/pixano/datasets/io/formats/pixano_jsonl/importer.py`), and a record's `split` is any string (`src/pixano/schemas/records.py`): a split such as `/etc/cron.d`, or a view named `..`, reaches the dataset. Does an import refuse such a name with an error finding, or does an export encode it, which IO-83 leaves to this question, or refuse it when it meets it, which amends IO-40 and IO-96 for a name its import took? And does [`data-model.md`](./data-model.md) own a constraint on the names of splits and the logical names of views, which an import would then check?
- **How an importer bounds a large record.** The engine bounds only what it holds between two bundles (IO-59), and a bundle is held whole until it is written. The LeRobot importer yields one bundle per episode, with the frames of every camera: an episode of 15 minutes at 30 fps from three cameras is one bundle of several GB (`LeRobotImporter.iter_batches`, `src/pixano/datasets/io/formats/lerobot/importer.py`). The JSONL importer yields one bundle per line, a `sequence_frames` view in `embed` with the bytes of all its frames, and a media-only import one bundle per record, with every frame it decodes from its videos (`PixanoJsonlImporter.iter_batches`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`). An import runs in a thread of the app today, where running out of memory stops the server of every user. Does an importer split a large record, cap a record's size with an analyze finding, or does the question go with extraction under [DATA-23](./data-model.md) (target)? Once [DATA-69](./data-model.md#snapshots-manifests-and-lineage) (target) is reached, a bundle holds whole records (IO-4): splitting one would need parts that the engine writes one by one and commits together, the last one marked. A bundle holds at least one row, so no bound goes below one embedded medium, which is read whole into memory (`MediaResolver.resolve`, `src/pixano/datasets/io/media.py`).
- **Which Hub repositories a REST route takes.** Today a route takes any Hub id, and a bare `org/name` that is no local path is read as one, a local folder misspelled included (`SourceRef.from_string`, `src/pixano/datasets/io/importer.py`). The download uses the credentials of the server's environment, such as `HF_TOKEN` (`snapshot_download`, `src/pixano/datasets/io/formats/lerobot/hub.py`): a caller has the server download any repository it names into a library everyone reads, private and gated ones too when those credentials open them. [ARCH-38](./overview.md#security) (target) keeps what a route takes inside the roots the deployment configures, and [ARCH-4](./overview.md#topology-and-deployment) (target) has a deployment run without the public internet. Does a route take only the repositories that an allow-list of the deployment names, only public repositories, downloaded with no credentials of the server, which amends for the routes IO-50 and IO-123 (targets), since they plan the import of a private or gated repository, or another rule? How large a download may be is its own open question.
- **How much memory an export holds.** An export runs in a thread of the app today, where running out of memory stops the server of every user. Today the reader holds every record id of the dataset, and a page of 1,024 records with all their rows, the frames of extracted videos included, before it gives the first record (`RecordBundleReader.iter_bundles`, `src/pixano/datasets/io/reader.py`). The COCO exporter holds every image and annotation entry of every split until it writes its files at the end (`CocoExporter.export`, `src/pixano/datasets/io/formats/coco/exporter.py`). Does the memory of an export stay bounded whatever the size of the dataset, which needs the reader to stream its scan of the record ids in batches, or to page them by key, and to size each batch of a table with media from its own rows, not from the batch before (IO-84), and the COCO exporter to write in two passes, since it numbers the categories over the whole dataset (IO-43)? Or may an export keep the id of every record, one id per record, which grows with the number of records while their rows stay bounded by a page?
- **Which hosts may an import read an MP4 from?** To fill in the row of an MP4 at a URI, an import reads its index there (IO-149, target), where today it only stores the URI. A URI can point to an internal address. An allowlist set by the deployment, as the inference has, or the buckets of [ARCH-38](./overview.md#security)?
- **How large a Hub download may be.** A Hub import downloads every video file of the episodes it selects, all of them before its first flush, with no bound ([ARCH-39](./overview.md#security) bounds uploads and request bodies only). Is there a bound a deployment sets, and what does an import that would pass it do?
- **A `dataset.yaml` as evidence of a format.** A `dataset.yaml` at the root makes a source `pixano_jsonl` with more confidence than COCO's files (IO-5). A COCO folder with a `dataset.yaml` that names no `format` is imported in media-only mode, its annotations left out with no finding; the plan shows the format, and the person confirms (IO-20). The architecture of 0.8.0 made an ambiguous source an error. Should IO-5 be amended so that a `dataset.yaml` that names no format does not count as evidence of `pixano_jsonl` when another format's files are there, or so that such a source is ambiguous?
- **The mode and the dataset a source's `dataset.yaml` gives.** The routes merge the request's spec over the source's `dataset.yaml` (IO-7), so a `dataset.yaml` that came with an uploaded source and says `mode: add` wins over a request that gives no `mode`, and the import writes into a dataset that the client did not choose (`_spec_payload_for_source`, `src/pixano/api/routers/data_io.py`). The import wizard always sends its mode ([UI-112](./legacy-app.md#import), target). Another client may not. The plan carries neither the mode nor the dataset the import will write (`ImportPlan`, `src/pixano/datasets/io/plan.py`), so the person does not see them before they confirm what happens to a dataset already there (IO-53). Does the plan show the mode and the dataset, as the import spec merged with the `dataset.yaml` gives them? Or do the routes stop taking `mode` from a source's `dataset.yaml`, which IO-7 leaves to this question?
- **Derived ids that collide or shift.** A record of a JSONL line takes its split, not its folder, so two files whose lines give the same split can derive the same ids (IO-35). Should IO-35 be amended so that it takes the folder of its file? The architecture of 0.8.0 decided the split, and changing it changes the ids of every source already imported, whose `add` imports then add every record again (IO-54). Today a media-only record takes the rank of its file (IO-35): a file added to a folder shifts the rank of every file after it, and an `add` import of the folder again derives new ids for them. Should its id leave out the rank, which amends IO-35?
- **The id namespace of an upload session.** Today, without `ids.namespace`, an import takes the name of its source folder as its namespace, as IO-35 has a local source do, and the folder of an upload session is named after its random identifier (`DatasetImporter.effective_namespace`, `src/pixano/datasets/io/importer.py`; `create_upload_session`, `src/pixano/api/routers/data_io.py`): the same folder, sent twice by the wizard and imported in `add`, derives other ids, and every row is doubled (IO-54). What does an import from an upload session take as its namespace: the name of the folder the person picked, which the wizard would send; an `ids.namespace` that such an import must be given; or `dataset.name`, which two sources added into one dataset share, so that their derived ids collide where their splits, stems and line numbers meet, and the import leaves out these records of the second (IO-21, IO-54)?
- **How `/io` answers a source or an import spec that refuses a request.** [API-5](./rest-api.md#every-route) answers 422 a request that does not match the types its route declares, and 400 one that the dataset's schema, its references or the review rules refuse. A source that cannot be analyzed, a misspelled key of an import spec, an `episodes` value such as `1,3`, or an export spec that `ExportSpec` refuses, such as `review_statuses` given inside `options` (IO-90), fit neither case: the request bodies declare `spec` and `options` as any mapping. Today `POST /io/analyze` answers them 422 with a sentence, or 500 in plain text when the error is not a `PixanoDataError`: a misspelled key, a `dataset.yaml` that is not valid YAML, or `1,3` (`_spec_payload_for_source` and `analyze_source`, `src/pixano/api/routers/data_io.py`; `parse_episode_selection`, `src/pixano/datasets/io/formats/lerobot/layout.py`). `POST /io/imports` answers 202 and the job fails (IO-115), except a `dataset.yaml` that cannot be read as YAML, or a `dataset` that is not a mapping, which it answers 500 (`_checked_import`; `JobRunner.submit_import`, `src/pixano/datasets/io/jobs.py`), and an import from an upload session whose spec has no `dataset.name`, which it answers 422 (`_checked_import`). `POST /io/exports` answers 422 (`start_export`). Are they 400, as data that refuses the request, or 422? A spec PR of `rest-api.md` would then write it.
- **How an error that ends an import reaches its job and its clients.** An error that ends an import is a `PixanoDataError` with its location (IO-116, target). One that is none, a bug or an error the engine does not wrap, can name paths of the server in its message. Today the runner records such an error in the job as `{type, message, trace}` (a `PixanoDataError` as `{type, message}` only), the trace cut to its last 2,000 characters, and `GET /io/jobs/{job_id}` answers it, trace included (`JobRunner._run_import`, `src/pixano/datasets/io/jobs.py`; `src/pixano/api/routers/data_io.py`). [JOB-52](./jobs.md#chunks-and-their-failures) has a failed job say its own error, without the stack trace, and an import is to become a job of the queue ([ARCH-23](./overview.md#execution-plane), target), while IO-80 answers a database error of the queue to clients and the job as a generic reason. Does an error that is no `PixanoDataError` reach the job and its clients as its own message without the trace, as JOB-52 says, or as a generic reason, its message and its trace going to the log of the process only?
- **Importing labels onto records already there.** Merging annotations by a key, onto existing records, needs a stable key of each medium that also works for embedded media. It is not designed, and would amend IO-4, by which a bundle is to hold whole records, and IO-54 (target), by which an import leaves out a record that is there. An import that matches its lines to records already there by such a key, instead of deriving their ids from its source, amends IO-35.
- **A source fingerprint that cannot be computed.** Today any error of the filesystem while the fingerprint of a local source is computed, such as a local medium missing at a line that analyze did not probe, gives an empty fingerprint (`local_source_fingerprint`, `src/pixano/datasets/io/source_fingerprint.py`), and an empty fingerprint means, by design, an import that can only start again (`DatasetImporter.source_fingerprint`, `src/pixano/datasets/io/importer.py`). The engine skips the check of IO-19 when the plan's fingerprint is empty, and the import runs (`ImportEngine.run`, `src/pixano/datasets/io/engine.py`), without the guard of IO-19 and with no finding that says so; its resume is then refused for ever (IO-62). Does such an import fail before its first write, or run restart-only, as it does today, with a warning finding at analyze that says it has neither the guard nor a resume?
- **What the follow-ups of an `add` import cost.** Each follow-up job computes the whole dataset again, and two `add` imports in a row queue the same jobs twice. Whether jobs learn to compute only what an import added is the open question of [`data-model.md`](./data-model.md) on incremental follow-ups.
- **What the plan shows once every dataset holds every Lance table.** Under [DATA-54](./data-model.md) (target), every dataset declares the Lance table of every annotation family, whatever its import's schema declared (IO-106, target). The plan holds the schema the import will create (IO-15). Does it show every slot, or the slots the import declared (IO-8)? An export no longer raises the question: it declares the kinds whose Lance tables hold rows, or whose class has fields of its own, and leaves out a kind whose table holds no row and whose class has no field of its own ([API-94](./rest-api.md#the-datasets), target). Imported again, such a kind takes its base schema again (IO-106), and no tracklet is derived where no entity had one, so the round trip of IO-40 holds. Today the `pixano_jsonl` exporter does so when the shorthand can write the schema (`_declared`, `src/pixano/datasets/io/formats/pixano_jsonl/exporter.py`).
- **A `.npy` of several numbers per pixel, and a TIFF of several images.** IO-142 refuses the first. Undecided: does an import take an array of three channels as a color image, and one of more channels, such as a multispectral image, as one view or as one view per channel? And how does a source say which axis of the array holds the channels? An import takes the second whole, such as the stack of a microscope, and the app does not open it (`loadImagesFromViews`, `ui/apps/pixano/src/lib/utils/imageLoadUtils.ts`). Undecided: is it one view, one view per image, or a video?

## Decision log

- 2026-07-05: the architecture of import and export for 0.8.0 is accepted: one core for the command line, the REST routes and Python, a declarative import spec, Pixano JSONL v2, the formats `pixano_jsonl`, `coco` and `lerobot`, media embedded by default, atomic builds in staging, resumable jobs, export symmetric with import ([#664](https://github.com/pixano/pixano/pull/664)).
- 2026-07-05: the 3D data model is deferred. The JSONL kinds `bbox3d` and `keypoints3d` are reserved (IO-36) ([#664](https://github.com/pixano/pixano/pull/664)).
- 2026-09-21: release hardening. The conversion from the JSONL dialect of 0.7 is removed, and imports require JSONL v2 (IO-33, IO-34). The rollback of an `add` import relies on the write lock of the dataset and guarded version restoration only. Later edits, older manifests and resumed imports make it ineligible, and deleting by id namespace is no rollback (IO-55, IO-64) ([#739](https://github.com/pixano/pixano/pull/739)).
- 2026-09-21: release scope. Exporting a LeRobot import to Pixano JSONL and importing it back is deferred. That export is not a backup (IO-52) ([#739](https://github.com/pixano/pixano/pull/739)).
- 2026-10-05: an export can keep only the model annotations of chosen review statuses (IO-90 to IO-96) ([#806](https://github.com/pixano/pixano/pull/806)).
- 2026-11-02: an import can queue the embeddings job of the dataset it imported into, at most once, kept with its job so that a resume still queues it (IO-71 to IO-77, IO-80 to IO-82). On 2026-11-10: one job per model name, every model the dataset holds computed again ([#820](https://github.com/pixano/pixano/pull/820)).
- 2026-11-10: an import can queue the job of the dataset's default statistics (IO-74, IO-78, IO-79). On 2026-11-13: a dataset with nothing to count needs no job, which is no refusal, and the rollback of an `add` import is refused once a follow-up job wrote (IO-65) ([#850](https://github.com/pixano/pixano/pull/850)).
- 2026-11-25: moved from `docs/specs/data-import-export.md` ([#886](https://github.com/pixano/pixano/pull/886)).
- 2026-12-02: an import is to create with its dataset every Lance table of [DATA-54](./data-model.md), whatever its schema declares, and its schema still decides the classes of the slots it declares and which kinds it reads (IO-106, target; IO-8, IO-37, IO-46, the JSONL grammar). It writes no row into the statistics Lance tables, which it is to create empty (IO-10). A Lance table added since an `add` import, by the startup of `pixano-api` too, refuses its rollback (IO-64). Two questions are open: whether [JOB-84](./jobs.md#writing-into-a-dataset) binds an import that runs as a job of the queue, and what the plan and a JSONL export declare once every dataset holds every Lance table (IO-15, IO-40). A table is a Lance table, unless the spec names it a SQLite table ([#886](https://github.com/pixano/pixano/pull/886)).
- 2026-12-05: the review of the move. Rules that restate the code say until when they hold where an ARCH or DATA target replaces their mechanism, and every rule an open question would change defers to it or is named by it. The targets IO-107, IO-108, IO-111, IO-115 to IO-117, IO-120, IO-123 to IO-135 (IO-130 for `pixano_jsonl` only), IO-137 and IO-138 are added, where the code leaves an obvious behaviour or the architecture of 0.8.0. IO-39 and IO-86, which came from the open PRs #856 and #858, are removed; so are IO-110, IO-114 and IO-121, which restated another spec or were undecided, and IO-109, IO-112, IO-113, IO-118, IO-119, IO-122 and IO-136, whose choices are open questions. The default of `frames: extract`, the statistics of an `add` import, how `/io` answers a refused request and what the plan shows under IO-106 are open questions; an export declares the kinds that hold rows (API-94) ([#886](https://github.com/pixano/pixano/pull/886)).
- 2026-12-16: an import takes `.npy` and `.tif` files as images (IO-141, target), a `.npy` of one number per pixel only (IO-142, target), so that people can look at the value images ([DATA-59](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target) and models can read them. Decided by @vmulet-benzo: the files taken are `.npy`, 16-bit PNG and TIFF. Proposed here, for the tech lead to approve: a folder of frames that holds one name twice is refused (IO-143, target) ([#919](https://github.com/pixano/pixano/pull/919)).
- 2026-12-17: an import spec declares the pixel values of a view ([DATA-62](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target), which the plan shows and a JSONL export writes back (IO-144, target; IO-133 amended). Asked by the review of [#919](https://github.com/pixano/pixano/pull/919), with what an import knows of an array that it leaves at a remote URI (IO-146, target). Proposed here, for the tech lead to approve: an import refuses a value image that is not of the declared type, or not of the size that its source gives, and warns of an ordinary image in a view that declares its pixel values and of value images in a view that declares none (IO-145, target); an `add` import cannot change what a view declares (IO-126 amended); a `.npy` or a `.tif` in a folder of other images is left out with a warning, where the first draft refused some of these folders (IO-143 amended).
- 2026-12-19: decided by @jrabary in the second review of [#919](https://github.com/pixano/pixano/pull/919), which found that one probe for each view does not fit the bound of IO-18 for a source of 33 cameras: the bound comes first, analyze spends its first probes on one image of each view, those that declare pixel values first, names in a warning the views that it left unprobed, and probes no view whose images all stay at a remote URI (IO-145 amended; the Why of IO-18). An import reads a whole number of the pixel values that is written as a string exactly (IO-144 amended, [DATA-66](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target).
- 2026-12-20: imports and collection creation share one exact UTF-8 dataset-name resolution rule, independent of folder name, serialized under a unique constraint in the PostgreSQL catalogue (and a local library-level lock until then) (IO-147, target; IO-53 cross-reference; [API-96](./rest-api.md#the-datasets), target); exact-name matching does not authorize `overwrite` or `add` imports to bypass a collecting dataset's structure or closed state, left as an open question in [`episode-ingest.md`](./episode-ingest.md#open-questions); `dataset.name` in the import-spec table keeps names verbatim under IO-147 ([#924](https://github.com/pixano/pixano/pull/924)).
- 2026-12-22: decided by @jrabary: a `create` import shows its dataset at once, and each record as soon as it is committed, so that people work while it goes on. It takes the write lock for each commit only, checks each flush against the dataset as it then is, and resumes from the cursor of its last commit, repeating nothing ([DATA-71](./data-model.md#snapshots-manifests-and-lineage), target). An importer hands over whole records, and a `create` or `overwrite` import whose rows are all committed can always be finished. An import in any mode, `add` included, stays bound to one incarnation, and one that can never resume keeps neither its folder nor its upload session (IO-4, IO-54 to IO-56, IO-58, IO-59, IO-61, IO-62, IO-64 and IO-103 amended; [DATA-69](./data-model.md#snapshots-manifests-and-lineage), target). The staging and its rename, the journal and the trash of an `overwrite` hold until it publishes by a transaction ([DATA-70](./data-model.md#snapshots-manifests-and-lineage), target), where they held until DATA-35 (IO-56 and IO-57 amended); IO-58 and IO-62 say what a staging is then, until the commit that makes its folder the dataset, and IO-99 finds a dataset by the name of its folder only until [DATA-67](./data-model.md#storage-roots-platform-and-catalogue) (target). The refusal of a library on S3 holds until imports write under a lease and commit through a snapshot, and no longer waits for them to be jobs of the queue; the refusal of a data directory on S3 still does (IO-70 amended). The command line keeps its own access to the database, through the SQL layer ([ARCH-6](./overview.md#control-plane) as amended the same day), so IO-82 holds until the import is a job of the queue or the catalogue holds its dataset, whichever comes first; until then, an import reads the database for the record of the default library ([ARCH-63](./overview.md#control-plane), target), whatever follow-ups are asked, and still asks the queue only for a follow-up (IO-82 amended). The introduction and two `_Why:_` lines name the production database where they named PostgreSQL. No rule changes what the code does today. Decided by @jrabary: the refusal of S3 ends with the staging and its rename. The unique name of IO-147 (amended) is held by the catalogue on either engine, where the rule named PostgreSQL ([#926](https://github.com/pixano/pixano/pull/926)).
- 2026-12-23: decided by @jrabary: the catalogue alone describes a live dataset, and no dataset of another layout is opened ([DATA-33](./data-model.md#storage-roots-platform-and-catalogue), [DATA-65](./data-model.md#layout-version), targets). The import manifest of an `add` import and the record of a finished import are files only until then (IO-54, IO-60, IO-64, IO-65 and IO-127), and IO-8, IO-77, IO-106 and IO-138 no longer rest on `info.json` or `embeddings.json`. The `_Today:_` line of IO-106 follows the code: an import creates every Lance table of its dataset. An open question is closed, on the statistics after an `add` import into a dataset of an older Pixano: such a dataset is refused. The staging, the journal and the trash (IO-56 to IO-58) hold until DATA-69 and DATA-70, as before ([#931](https://github.com/pixano/pixano/pull/931)).
- 2026-12-27: decided by @jrabary: an import of images as a video that gives neither their times nor an fps is refused, whatever its layout, as a `frame_pattern` is today (IO-148, target), since every annotation carries the time of its image ([DATA-73](./data-model.md#schemas-types-timestamps-and-serialization) and [DATA-75](./data-model.md#annotations-provenance-and-review), targets). The grammar shows the `fps` that a list of frames already takes. Proposed here, for @jrabary to approve: an annotation whose number names no image, and a tracklet whose times and numbers disagree, are refused (IO-148). Asked by @jrabary in the review: the row of an MP4 at a remote URI is filled in as that of an embedded one, by reading the index of the file (IO-149, target; IO-51 and IO-130 amended). This closes the open question on a LeRobot camera without ffprobe, since no row may leave its end or its size unknown: a missing ffprobe is an error finding (IO-48 amended). A new open question asks which hosts an import may read an MP4 from ([#939](https://github.com/pixano/pixano/pull/939)).
- 2026-12-27: decided by @jrabary: an import has two modes, `create` and `add`. The `overwrite` import goes, from the REST routes, the command line, Python and `dataset.yaml`: to start a dataset again, a person deletes it, then creates it ([DATA-77](./data-model.md#deleting-a-dataset), target; IO-53 amended, now a target; IO-56, IO-57, IO-58, IO-59, IO-61, IO-62, IO-70, IO-76, IO-106 and IO-147 amended). An import stays bound to its dataset by the ID, since a dataset has no incarnations any more (IO-54, IO-62, IO-64 and IO-103 amended). Proposed here, for @jrabary to approve: the plan of an `add` import names its dataset by the ID, so that it never writes into another one that took the name (IO-150, target); a release that no longer replays the journals refuses a data directory that holds one (IO-57). ([#941](https://github.com/pixano/pixano/pull/941)).
- 2026-12-28: decided by @jrabary: a person makes an empty dataset on purpose, then fills it with existing images, and is never asked for a kind of annotation. An import that finds nothing is still an error (IO-17 unchanged, its Why amended). Proposed here, for @jrabary to approve: an `add` import that declares no schema takes the one of its dataset, even one that never held a record (IO-151, new; IO-8, IO-9 and IO-53 amended); an import of a folder names each media file that it leaves out, and a folder that has the name of the one view hides no other, and is read the same whatever lies beside it, where a folder `default` is refused (IO-152, new); the analysis of an `add` import whose dataset does not exist still gives a plan, which says so, and the request to import it is still answered 404 (IO-150 amended); a plan made for an empty dataset is refused once the dataset holds a record, and the reverse (IO-150). Decided by @jrabary the same day: an `add` import into an empty dataset lets people work on each record as soon as it is committed, as a `create` import does, and cannot be rolled back (IO-153, new; IO-54, IO-55, IO-62 and IO-64 amended). IO-147 names the creation of an empty dataset, where it named that of a collection. A new open question asks the same of an `add` import into a dataset that already holds records ([#943](https://github.com/pixano/pixano/pull/943)).
- 2026-12-28: decided by @jrabary: no import stops people from working in a dataset. Every import, one that adds to a dataset that already holds records included, commits as it goes and holds the dataset for each commit only. One that fails or is cancelled leaves the records that arrived and can resume. No import undoes, nor writes over, what a person did since it started (IO-54, IO-55, IO-59, IO-61, IO-62 and IO-63 amended, the first two now targets). IO-153, which said it of an empty dataset only, is removed, and the plan no longer says whether the dataset was empty (IO-150 amended). Proposed here, for @jrabary to approve: no import is rolled back (IO-64 amended, now a target; IO-65 and IO-120 removed; the import manifest goes); an import leaves out, whole, each record that the dataset holds or ever held, so that it never brings back one that was deleted, says how many, and names in the plan the ids that the source has to change (IO-21, IO-54, IO-59 and IO-60 amended); two imports into one dataset both run, and their commits take turns (IO-55); an import that stopped can resume for 30 days when its source was uploaded, then its copy of the folder goes, once no other import needs it (IO-58, IO-103 and IO-104 amended, IO-134 removed). Three open questions are closed: working in a dataset that holds records, an import again over rows that a person edited, and what a cancelled import leaves ([#944](https://github.com/pixano/pixano/pull/944)).
- 2026-12-29: decided by @jrabary: a video file is kept as a video and a folder of images as images, nobody chooses, and no import cuts a video into images (IO-27 amended, now a target; the code switches in PM-251). This closes the open question on frame extraction. An import stores a video as it is, or cuts it without re-encoding, and a job of the worker makes afterwards the copy of those that are slow to seek (IO-49 amended; IO-154, new). Proposed here, for @jrabary to approve: a file of several windows is cut whatever the format, where IO-49 spoke of LeRobot alone; a video file for a view declared `sequence_frames` is refused (IO-27); the import queues the job by itself (IO-154; IO-71 amended); it reads the first image of a video at a URI, for its poster (IO-149 and IO-51 amended). Asked by the review: a LeRobot import keeps its time series with a video as with images, and extracts until it does (IO-155, new; IO-45 and IO-46 amended), which closes the open question on what LeRobot leaves out; a local file whose index does not list its images is read through, and refused at a remote URI, and one whose times or order of images cannot be known without decoding is refused everywhere (IO-149 and IO-130 amended); an attribute of a video that takes a name of Pixano's, such as `src`, is refused at analyze (IO-156, new) ([#951](https://github.com/pixano/pixano/pull/951)).
- 2027-01-02: the open question on the mode of a source's `dataset.yaml` no longer asks whether the import wizard sends its mode: it always does ([UI-112](./legacy-app.md#import), target). No rule changes ([#NNN](https://github.com/pixano/pixano/pull/NNN)).
