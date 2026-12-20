# Episode ingest

**Status:** Draft
**Owner:** @jrabary
**Last agreed change:** 2026-12-20
**Covers:** `src/pixano/api/routers/ingest.py`, `src/pixano/datasets/ingest/`

## Purpose and concepts

A recorder is a program beside a robot, a vehicle or a simulator. It records episodes. Episode ingest is how it pushes each finished episode into a dataset of Pixano, over HTTP, and learns for certain that Pixano stored it. Only then may it delete its own copy. The recorder connects out: Pixano never calls a recorder, and nothing that Pixano answers starts or stops a recording.

This spec is the contract between Pixano and every recorder: the routes, the format of an episode, the states of a delivery and the answers. The contract has a version. This spec describes version 1, `ingest/1`. A recorder implements it with an ordinary HTTP client and a Parquet writer. It needs no library of Pixano.

Ingest is not an import. An import pulls a source that the server reads, analyzes it, and writes what the plan says ([`import-export.md`](./import-export.md), `IO`). Ingest takes an episode that a recorder pushes, under an ID that the recorder chose, already shaped as Pixano stores it. Pixano checks it and appends it. It converts nothing.

The contract's most important promise is the proof. A recorder deletes its only copy of an episode on it. So `stored` is answered only once the episode is committed, read back and found equal to what the recorder sent, and the proof says so in a form that the recorder can check.

The words this spec uses:

- A **recorder** is a client that delivers episodes. One robot, one vehicle or one simulator is usually one recorder.
- An **episode** is one recording of a recorder, from its start to its end. It holds the video of each camera, the time series of its signals and its context. In a dataset, one episode is one record.
- The **episode ID** is the UUID that the recorder gives an episode when its recording starts. It never changes.
- An **incarnation** of a dataset is the dataset between its creation and its replacement or deletion. Its ID and its `creation_date`, as its `info.json` gives them, name it. A dataset that is replaced, or deleted and made again under the same ID, is a new incarnation.
- A **delivery** is the transfer of one episode into one incarnation of one dataset.
- The **manifest** is the JSON document that opens a delivery. It names the incarnation, lists the files of the episode with their sizes and checksums, and declares the cameras and streams that they hold.
- The **episode files** are the files a delivery sends: one Parquet file per table, and one MP4 file per camera.
- A **stream** is one source of time series in an episode, whose samples share their timestamps. A **channel** is one column of a stream, such as the joint positions of an arm.
- The **commit** is the request that ends the upload of a delivery and starts its ingest.
- The **ingest** is the work that follows the commit. It checks the delivery, writes it into the dataset and reads it back.
- The **value digest** of a table is a SHA-256 of the values of its rows, computed as [the value digest](#the-value-digest) says. The recorder and Pixano compute it the same way, whatever wrote the bytes.
- The **proof** is what Pixano answers once an episode is stored: what it holds of the episode, for the recorder to compare with its own copy.
- A **final refusal** says that the episode will never be stored in that incarnation as it was sent. A recorder never sends it there again.
- A **temporary failure** is any other failure. The recorder sends the same request again later.

## Rules

### Versions and access

**ING-1 (target).** Every route of ingest MUST live under `/ingest/v<N>/`, where `<N>` is the version of the contract that it follows. `GET /ingest` MUST answer the versions that the server serves, each with its limits (ING-25). A request on a version that the server does not serve MUST be answered 404, with the code `unsupported_version` and the versions it serves.

_Why:_ a recorder in a lab is updated months after its server, or before it. It must learn which contract the server speaks before it sends an episode. The server must keep serving the recorders it does not control ([ARCH-54](./overview.md#repository-packages-and-frontend)).

_Today:_ no route takes an episode. The nearest are the routes of `/io`, which pull a source that the server reads, and carry no version (`src/pixano/api/routers/data_io.py`).

**ING-2 (target).** What a version means MUST NOT change once a server serves it. A change that a recorder could notice MUST make a new version: a route, a field, a code, a state, a limit's meaning, a rule of the episode format, or how a digest is computed.

_Why:_ a recorder written against `ingest/1` must keep working against every server that serves `ingest/1`.

_Today:_ no version exists.

**ING-3 (target).** Every route of ingest MUST authenticate its caller with a recorder's key, sent as `Authorization: Bearer <key>` ([ARCH-35](./overview.md#security)). A key MUST reach only the datasets that it was given. A request without a valid key MUST be answered 401 with the code `key_rejected`. A request on a dataset that its key may not reach MUST be answered 403 with the code `forbidden`. A key MUST NOT be written to a log ([ARCH-42](./overview.md#security)).

_Why:_ a recorder delivers over a lab network, often unattended. Only a recorder that Pixano knows may write into a dataset, and only into the datasets it was given. What a key is, how it is issued and revoked, is an [open question](#open-questions).

_Today:_ no route authenticates its caller ([ARCH-35](./overview.md#security), target).

### Datasets, incarnations and identity

**ING-4 (target).** A delivery MUST be bound to one incarnation of its dataset. `GET /ingest/v1/datasets/{dataset_id}` MUST answer the dataset's current incarnation and whether it takes episodes. The manifest MUST name the incarnation that it delivers into. An open into an incarnation that the dataset no longer has MUST be answered 409 with the code `incarnation_gone`. Every later request on a delivery whose incarnation is gone MUST be answered the same, and nothing of that delivery may then land in the dataset.

_Why:_ a dataset can be replaced whole ([IO-53](./import-export.md#add-and-replace)), or deleted and made again under its ID. An episode recorded for one dataset must not land unseen in its replacement. Nor may a repeat be confirmed by the proof of a dataset that no longer holds the episode. The worker's history already names a dataset by its ID and its creation date for the same reason ([JOB-163](./jobs.md#the-history-of-the-runs)).

_Today:_ an `overwrite` import replaces a dataset whole under its ID ([IO-53](./import-export.md#add-and-replace)). A route names a dataset by its ID alone. API-34's `dataset_replaced` tells a client to retry against the dataset as it now is, which is not what a delivery may do.

**ING-5 (target).** A delivery MUST be named by its dataset's ID, its incarnation and the episode ID, a UUID that the recorder chose. The record of the episode MUST take the episode ID as its `id`. Every other row of the episode MUST take the ID that [the episode format](#the-episode-format-ingest1) gives it, made from the episode ID.

_Why:_ an ID chosen by the recorder makes a delivery sent twice one delivery. A person and a recorder find an episode again by that ID. IDs that the format fixes make a repeat converge, with no namespace to choose.

_Today:_ an import derives every ID from a namespace ([IO-35](./import-export.md#pixano-jsonl-v2)). Through an upload session, the namespace is the session's random ID, so the same episode sent twice makes two records. One namespace given to two episodes mixes them under one record: the record holds the second episode, and the rows that the first had beyond the second's length stay under it ([IO-54](./import-export.md#add-and-replace)).

**ING-6 (target).** Opening a delivery with a manifest that the server already holds for its episode ID and incarnation MUST answer the delivery's state, and store nothing new. Opening it with another manifest MUST be answered 409 with the code `id_conflict`, and change nothing. Two manifests are the same when they are equal as JSON values, whatever the order of their keys.

_Why:_ a recorder that lost an answer sends the same request again. It must get the answer it lost, never a second delivery ([API-24](./rest-api.md#resources)).

_Today:_ no route takes an episode.

**ING-7 (target).** A delivery MUST NOT write again an episode that is stored. A repeat of its delivery MUST answer its state and its proof, as they were when the episode was stored, and write nothing.

_Why:_ a person may have reviewed the episode, or corrected its task, since it was stored. A recorder that repeats a delivery, after a lost answer or a restart, must not undo that work, and must get the receipt it lost.

_Today:_ an `add` import upserts its rows on their IDs, and writes over a row that a person edited since ([IO-54](./import-export.md#add-and-replace)).

### What an episode holds

**ING-8 (target).** An episode MUST travel as a manifest and its episode files: one Parquet file per table that it writes, with the columns of [the episode format](#the-episode-format-ingest1), and one MP4 file per camera. Binary data MUST NOT travel inside JSON. Pixano MUST store the rows of the tables as they were sent, once checked, and add only the columns that the format leaves to it.

_Why:_ the recorder knows its episode best. Rows that already have the shape of Pixano's tables leave the server nothing to convert, nothing to guess and nothing to get wrong. Its work stays checks and an append.

_Today:_ the LeRobot importer converts a dataset's layout into rows. It drops what has no place in them ([IO-45](./import-export.md#lerobot)).

**ING-9 (target).** The manifest MUST declare the structure of the episode: for each camera its width, its height, its frame rate, its codec and its frames, and for each stream its rate, its samples and its channels with their types. The tables and the MP4s MUST then agree with that declaration.

_Why:_ the fit of an episode to its dataset is checked at the open (ING-19), before any file arrives, so it can rest only on what the manifest declares. What the files hold is checked against the declaration at the ingest.

_Today:_ no route takes an episode.

**ING-10 (target).** The record MUST carry the episode's context in the fields that the format names: the session, the recorder, the operator when one was given, the take number, the task and where it came from, the start and the end, and whether the take was restored or cut short. What else a recorder knows MUST go in `extra`, a JSON object of at most `max_extra_bytes` that Pixano keeps as it is.

_Why:_ a reviewer must see who recorded an episode, on which robot, in which session and for which task. Fixed names let every recorder fill them, and let a person filter on them. `extra` keeps the rest without a change of the format.

_Today:_ a LeRobot record holds `episode_index`, `tasks` and `length`. An import spec can add attributes only with one default for every record ([IO-47](./import-export.md#lerobot)).

**ING-11 (target).** Each camera MUST be one MP4 file that holds one video stream of the episode, from its first frame to its last, with its `moov` at the front and a short GOP. Pixano MUST store its bytes as they are, in the `videos` row of the camera ([DATA-22](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), [DATA-23](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media)). It MUST NOT re-encode it, and MUST NOT store its frames as rows or images. It MAY decode it only to check it, and to make the poster frame of its row ([DATA-24](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media)).

_Why:_ a video encoded again loses quality, and its frames may no longer match the time series. Frames stored as images multiply the storage ([DATA-23](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media)). A short GOP with the `moov` at the front lets a reader seek any frame by byte range.

_Today:_ the LeRobot importer decodes each frame into a JPEG row by default. In its `reference` mode it embeds the whole MP4 shard in each episode's row ([DATA-23](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), its `_Today:_` line).

**ING-12 (target).** The time series of an episode MUST travel as chunk rows ([DATA-26](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media)), one Parquet file per stream, every sample at its own rate. The manifest MUST give, for each channel, its type, the names of its values, their units and the frame they are expressed in.

_Why:_ a policy is trained on the signals at their own rate. A row per sample is too many rows, and a downsampled signal cannot be restored.

_Today:_ the table `timeseries` holds one row per video frame, with `float32` vectors only, and the LeRobot importer drops the channels of one value or of more than one dimension ([DATA-26](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), its `_Today:_` line).

**ING-13 (target).** Every timestamp of an episode's video windows and time series MUST be an `int64` in nanoseconds, in the clock domain `episode_relative`: 0 is the start of the episode. Every row that holds such a timestamp MUST name that clock domain in its column `clock_domain` ([DATA-11](./data-model.md#schemas-types-timestamps-and-serialization)). The start and the end of the episode MUST be given in UTC ([DATA-10](./data-model.md#schemas-types-timestamps-and-serialization)).

_Why:_ the cameras and the signals of one episode share one clock, so a frame and a sample line up exactly. The clocks of a recorder's host are not Pixano's, and only UTC places an episode in time.

_Today:_ views and time series store seconds as `float`, with no clock domain ([DATA-11](./data-model.md#schemas-types-timestamps-and-serialization), its `_Today:_` line).

### Delivery

**ING-14 (target).** A recorder MUST open a delivery with `PUT /ingest/v1/datasets/{dataset_id}/episodes/{episode_id}`, its manifest as the body. A new delivery MUST be answered 201, in the state `receiving`, with the paths of the files still missing. Every check that can refuse the episode from its manifest alone MUST run there:

- the version and the incarnation;
- the manifest itself;
- the limits on what the manifest declares (ING-25);
- the fit of the episode to its dataset (ING-19).

A refused open MUST store nothing.

_Why:_ a recorder learns whether its episode can be stored before it uploads a byte of video.

_Today:_ no route takes an episode.

**ING-15 (target).** Each file MUST be sent whole, with `PUT /ingest/v1/datasets/{dataset_id}/episodes/{episode_id}/files/{path}`, its bytes as the body and a `Content-Length` equal to its size in the manifest. The server MUST check the size and the SHA-256 of the bytes it received against the manifest. It MUST keep the file only when both match, and MUST then answer 201 with the paths still missing. A file that does not match MUST be answered 422 with the code `file_mismatch`, and dropped. A file that the server already holds MUST be answered 200, and not written again. A path that the manifest does not list MUST be answered 404 with the code `unknown_file`. A file sent to a delivery that is no longer `receiving` MUST be answered 409 with the code `not_receiving`.

_Why:_ an upload cut halfway leaves nothing behind. The recorder opens the delivery again, reads the files still missing, and sends again only the file that was cut, from its start.

_Today:_ an upload session writes what it receives, and checks no size and no checksum ([IO-103](./import-export.md#the-rest-routes)).

**ING-16 (target).** `POST /ingest/v1/datasets/{dataset_id}/episodes/{episode_id}/commit` MUST, once every file of the manifest is held, end the upload and start the ingest as a job of the queue ([ARCH-23](./overview.md#execution-plane)). It MUST answer 202, in the state `ingesting`. On a delivery that is `failed` (ING-22), it MUST start the ingest again, and answer the same. A commit on any other state MUST start nothing, and answer the state: 202 while `ingesting`, 200 once `stored` or `refused`. A commit while files are missing MUST be answered 409 with the code `files_missing` and their paths.

_Why:_ a recorder that lost the answer to its commit sends it again, and must not start a second ingest. A recorder whose ingest failed for a reason that is not its episode's must be able to start it again by itself.

_Today:_ an import starts in a thread of the app, from a source and an import spec, and answers 202 with a job ([IO-101](./import-export.md#the-rest-routes)).

**ING-17 (target).** `GET /ingest/v1/datasets/{dataset_id}/episodes/{episode_id}` MUST answer the state of the delivery:

- `receiving`, with the files still missing;
- `ingesting`;
- `failed`, with its code and its reason (ING-22);
- `stored`, with its proof (ING-24);
- `refused`, with its code and its reason.

An unknown delivery MUST be answered 404 with the code `unknown_delivery`.

_Why:_ a recorder follows its delivery by asking, since Pixano never calls it.

_Today:_ no route takes an episode.

**ING-18 (target).** Deliveries MUST NOT wait for one another before their commit. Two recorders MUST be able to upload at the same time, to one dataset or to two. Only the ingests into one dataset take turns.

_Why:_ several benches record at once. An upload is the slow part, and it writes nothing into the dataset.

_Today:_ imports run one at a time, in one process (`JobRunner`, `src/pixano/datasets/io/jobs.py`).

### Ingest and proof

**ING-19 (target).** An episode MUST fit the structure of its dataset: its cameras with their sizes and frame rate, and its streams with their rates and channels. The open MUST check the structure that the manifest declares (ING-9), and refuse an episode that does not fit with 400 and the code `episode_does_not_fit`, saying what differs ([API-5](./rest-api.md#every-route)). The ingest MUST check that the files hold what the manifest declared, and refuse them otherwise as `episode_invalid` (ING-20).

_Why:_ an episode that does not fit cannot be reviewed or trained on with the others. A recorder must learn it before it uploads, and a person must learn what to change. A manifest that declares one thing and files that hold another are caught at the ingest.

_Today:_ a dataset declares no structure of its episodes. Where it would, and when the structure is fixed, is an [open question](#open-questions).

**ING-20 (target).** The ingest MUST check the episode against its manifest and its format: the columns and types of each table, the IDs, the counts, the limits on what the tables hold (ING-25), and each MP4, which must be readable and hold what its row and the manifest declare. An episode that fails a check MUST end in the state `refused`, with the code `episode_invalid` and the reason. The ingest MUST then write the rows, parents first ([DATA-3](./data-model.md#core-data-model-canonical-tables-and-pure-schemas)). It MUST read back what it wrote, before the episode becomes visible, and compare it with what was sent: the bytes of each MP4, and the value digest of each table, computed again from the stored rows. Only when they agree may it make the whole episode visible, in one commit ([DATA-35](./data-model.md#snapshots-manifests-and-lineage)). A read back that differs MUST NOT make the episode visible. It is a failure of the storage, not of the episode (ING-22).

_Why:_ a reader must never see half an episode. The recorder deletes its only copy on `stored`, so a write that loses or changes a value, even with the right number of samples, must never end in `stored`.

_Today:_ an `add` import writes its rows in several flushes, each visible as soon as it is written, and reads nothing back (`ImportEngine._stream`, `src/pixano/datasets/io/engine.py`).

**ING-21 (target).** The ingest MUST be safe to run again at any point. A run that finds the episode's record already in the incarnation, written by this delivery, MUST NOT write it again. It recognizes that record by the `manifest_sha256` that the record holds. It MUST check what is stored as ING-20 says, and then answer `stored`. A run that finds a record of that ID written by anything else MUST end in `refused`, with the code `id_conflict`.

_Why:_ a worker can stop after the dataset holds the episode, and before the delivery reads `stored`. The next run must finish that delivery, not write a second episode, nor refuse the one it wrote.

_Today:_ an import that runs again upserts its rows ([IO-54](./import-export.md#add-and-replace)). No record says which delivery wrote it.

**ING-22 (target).** An ingest that fails for a reason that is not its episode's MUST leave the delivery in the state `failed`, with a code and a reason, and the delivery MUST keep its files. Such a reason is a job that used up its attempts, failed or was cancelled ([JOB-39](./jobs.md#chunks-and-their-failures), [JOB-56](./jobs.md#the-final-chunk), [JOB-59](./jobs.md#cancellation)), or a read back that differs (ING-20). The code is `ingest_failed`, or `ingest_cancelled` for a cancellation ([JOB-63](./jobs.md#cancellation)). `failed` is never final. The recorder starts the ingest again by sending the commit again (ING-16).

_Why:_ a job of the queue can end in `error` or `cancelled` without anything being wrong with the episode. Left `ingesting`, the delivery would wait forever. Made `refused`, a good episode would be set aside. The state must say what happened, and the recorder must be able to recover without a person.

_Today:_ a job that fails reads `error`, and only a person runs it again ([JOB-51](./jobs.md#chunks-and-their-failures)).

**ING-23 (target).** The ingest of an episode MUST write only that episode. It MUST NOT rewrite a row of another episode, nor queue a job of statistics or of embeddings. It MUST NOT compact a table for each episode: compaction belongs to the maintenance jobs of [DATA-49](./data-model.md#embeddings-statistics-queries-and-lifecycle-hygiene) (target), and until then to the writer's compaction after a number of writes ([JOB-92](./jobs.md#writing-into-a-dataset)).

_Why:_ the cost of storing an episode must be the cost of that episode. A dataset grows by thousands of episodes, and a cost that grows with the dataset stops the collection. Statistics and embeddings are work that a person asks for, not part of storing an episode.

_Today:_ an `add` import compacts every table of the dataset when it finishes (`ImportEngine._finalize`, `src/pixano/datasets/io/engine.py`). That rewrites every row already there, and the old files stay on disk until Lance cleans them up. An import may then queue the jobs of embeddings and statistics ([`jobs.md`](./jobs.md#follow-ups-after-an-import)).

**ING-24 (target).** A delivery MUST be answered `stored` only once its episode is committed, durable and read back as ING-20 says. The answer MUST carry the proof:

- the incarnation, and the snapshot that committed the episode ([DATA-34](./data-model.md#snapshots-manifests-and-lineage));
- for each MP4, its size and its SHA-256 as read back from its stored row, and its frames;
- for each table file, the rows and the value digest as read back from the stored rows, and for a time series its samples.

The proof MUST be made once, from the snapshot that committed the episode, and kept with the delivery. Every later answer MUST give that same proof, whatever happens to the dataset afterwards.

_Why:_ a recorder deletes its copy on nothing less. It compares each digest with the one it computes from its own copy, and keeps the copy when one differs. A proof made again later would describe a dataset that people have since edited, not what was delivered.

_Today:_ an import's job reports the number of rows it wrote per table, and nothing that a client could check its data against (`JobRunner._run_import`, `src/pixano/datasets/io/jobs.py`). There are no snapshots ([DATA-34](./data-model.md#snapshots-manifests-and-lineage), target).

### Answers, failures and limits

**ING-25 (target).** Every limit that a recorder can meet MUST be set by the deployment and announced by `GET /ingest`: `max_manifest_bytes`, `max_file_bytes`, `max_files`, `max_episode_bytes`, `max_extra_bytes`, `max_chunk_samples` and `abandon_after_s`. Each limit MUST be checked as soon as what it bounds is known ([ARCH-39](./overview.md#security)):

- at the open, for what the manifest declares: its own size, its files, their sizes and their total, answered 413 with the code `too_large`;
- at the upload, for a body longer than its file's declared size, answered 413 `too_large` before the body is stored;
- at the ingest, for what only the tables hold, such as the size of `extra` or the samples of a chunk, refused as `episode_invalid`.

_Why:_ one request must not fill a disk or a memory. A recorder must know the limits before it records, and must learn of a breach as early as the server can tell.

_Today:_ no upload and no request body of the app is bounded ([ARCH-39](./overview.md#security), target).

**ING-26 (target).** Every error MUST be answered as a coded error, `{"detail": {"code", "message"}}` ([API-4](./rest-api.md#every-route)), with the codes that [the routes](#the-routes-ingest1) list. The final refusals MUST be exactly these:

- at the open: `unsupported_version`, `unknown_dataset`, `dataset_closed`, `incarnation_gone`, `manifest_invalid`, `episode_does_not_fit`, `too_large` and `id_conflict`;
- on a delivery: `incarnation_gone`;
- after the commit: `episode_invalid` and `id_conflict`.

Five codes say what the recorder does next:

- `file_mismatch` and `files_missing`: send the file again;
- `not_receiving`: read the state;
- `unknown_file` and `unknown_delivery`: open the delivery again.

`key_rejected` and `forbidden` refuse the recorder, not its episode. Every other failure is temporary:

- the state `failed`;
- 503 with the code `busy`, and 507 with the code `storage_full`, both with `Retry-After`;
- 409 with the code `dataset_busy` ([API-34](./rest-api.md#resources));
- any other 5xx, and a lost connection.

_Why:_ a recorder must tell a refusal it can never cure from a failure that passes. It sets the episode aside for a person on the first, and tries again on the second, for as long as it takes.

_Today:_ the coded errors of the app are `dataset_busy`, `dataset_replaced` and `id_conflict` ([API-4](./rest-api.md#every-route)).

**ING-27 (target).** A delivery that stays `receiving` or `failed` longer than `abandon_after_s` after its last request MUST be dropped with its files. It is then answered 404 with the code `unknown_delivery`, and the recorder opens it again.

_Why:_ an upload that its recorder abandoned must not stay on the server's disk forever.

_Today:_ an upload session that no import uses is removed only when the server starts ([IO-104](./import-export.md#the-rest-routes), target).

## The episode format (`ingest/1`)

An episode is a manifest and the files it lists. A path is relative, made of `/`-separated parts. No part is empty, `.` or `..`, and no path holds a backslash. The Parquet files may be compressed with any codec that Arrow reads.

### The manifest

```json
{
  "contract": "ingest/1",
  "dataset_incarnation": "2026-12-20T09:12:44.102345+00:00",
  "episode_id": "0193f6a2-7c1e-7d3a-9b2e-5f4c8a1d2e30",
  "files": [
    {"path": "records.parquet", "kind": "table", "table": "records", "bytes": 5321, "sha256": "…"},
    {"path": "videos.parquet", "kind": "table", "table": "videos", "bytes": 4410, "sha256": "…"},
    {"path": "videos/front.mp4", "kind": "video", "camera": "front", "bytes": 3981244, "sha256": "…"},
    {"path": "videos/wrist.mp4", "kind": "video", "camera": "wrist", "bytes": 4120007, "sha256": "…"},
    {"path": "timeseries/joints.parquet", "kind": "table", "table": "timeseries", "stream": "joints", "bytes": 61523, "sha256": "…"}
  ],
  "cameras": {
    "front": {"width": 640, "height": 480, "fps": 30.0, "codec": "h264", "frames": 900},
    "wrist": {"width": 640, "height": 480, "fps": 30.0, "codec": "h264", "frames": 900}
  },
  "streams": {
    "joints": {
      "nominal_hz": 30.0,
      "samples": 900,
      "channels": {
        "state": {"type": "fixed_size_list<float32>[7]", "names": ["waist", "shoulder", "elbow", "forearm_roll", "wrist_angle", "wrist_rotate", "gripper"], "units": ["rad", "rad", "rad", "rad", "rad", "rad", "rad"], "frame_id": null},
        "action": {"type": "fixed_size_list<float32>[7]", "names": ["waist", "shoulder", "elbow", "forearm_roll", "wrist_angle", "wrist_rotate", "gripper"], "units": ["rad", "rad", "rad", "rad", "rad", "rad", "rad"], "frame_id": null}
      }
    }
  }
}
```

- `dataset_incarnation` is the incarnation, as `GET /ingest/v1/datasets/{dataset_id}` answers it.
- `files` lists every file of the episode once: one `records` table, one `videos` table, one MP4 per camera, and one `timeseries` table per stream. `sha256` is in lowercase hexadecimal.
- `cameras` declares each camera: its size, its nominal frame rate, its codec as ffprobe names it (`h264`, `hevc` or `av1`), and its frames. The `videos` table and the MP4s must agree with it.
- `streams` declares each stream: its nominal rate, its samples, and its channels. For each channel it gives its type, the names of its values, their units and its frame (`null` when none applies). A channel's type is `bool`, `int64`, `float32` or `float64`, or a `fixed_size_list` of `float32` or `float64` of a given size.

### `records.parquet`: one row

| Column | Arrow type | Content |
|---|---|---|
| `id` | `utf8` | the episode ID |
| `session_id` | `utf8`, nullable | the recorder's session, `null` when it has none |
| `recorder_id` | `utf8` | the recorder that recorded the episode |
| `operator` | `utf8`, nullable | the person at the controls, `null` when none was given |
| `take` | `int32`, nullable | the take number in its session, from 1 |
| `task_text` | `utf8` | the task, as recorded |
| `task_id` | `utf8`, nullable | the task's ID at its source |
| `task_source` | `utf8` | `provider` (a program gave it), `operator` (a person typed it) or `none` |
| `task_provider` | `utf8`, nullable | the program that gave it, when `task_source` is `provider` |
| `started_at` | `timestamp[us, tz=UTC]` | when the episode started |
| `ended_at` | `timestamp[us, tz=UTC]` | when it ended |
| `restored` | `bool` | the take was set aside, then restored by a person |
| `interrupted` | `utf8`, nullable | why the take was cut short, `null` when it was not |
| `extra` | `large_utf8` | a JSON object, at most `max_extra_bytes`; `{}` when empty |

Pixano adds the record's `split` (`default`), `created_at` and `updated_at` in UTC, `status`, `comment`, and `manifest_sha256`: the SHA-256 of the manifest that delivered it, in its canonical form (RFC 8785).

### `videos.parquet`: one row per camera

| Column | Arrow type | Content |
|---|---|---|
| `id` | `utf8` | `{episode_id}:video:{camera}` |
| `record_id` | `utf8` | the episode ID |
| `logical_name` | `utf8` | the camera's name |
| `file` | `utf8` | the path of its MP4 in the manifest |
| `codec` | `utf8` | as the manifest declares it |
| `width`, `height` | `int32` | in pixels |
| `fps` | `float64` | the nominal frame rate |
| `num_frames` | `int64` | the frames of the file |
| `from_timestamp_ns` | `int64` | when its first frame starts |
| `to_timestamp_ns` | `int64` | when its last frame ends: the window is `[from, to)` |
| `clock_domain` | `utf8` | `episode_relative` |

Pixano adds `raw_bytes`, the MP4 as it was sent, and `preview`, a poster frame ([DATA-24](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media)).

### `timeseries/<stream>.parquet`: the chunk rows of one stream

| Column | Arrow type | Content |
|---|---|---|
| `id` | `utf8` | `{episode_id}:ts:{stream}:{chunk_index}` |
| `record_id` | `utf8` | the episode ID |
| `stream_name` | `utf8` | the stream |
| `chunk_index` | `int32` | from 0, in the order of time |
| `start_timestamp_ns` | `int64` | the time of the chunk's first sample |
| `end_timestamp_ns` | `int64` | the time of its last sample |
| `num_samples` | `int32` | at most `max_chunk_samples` |
| `clock_domain` | `utf8` | `episode_relative` |
| `timestamps_ns` | `list<int64>` | one per sample, increasing |
| `<channel>` | `list<T>` | one value per sample, `T` being the channel's type in the manifest, in the order of the manifest's channels |

The chunks of a stream hold its samples in order, with no gap and no overlap. Their `num_samples` add up to the stream's `samples` in the manifest.

## The value digest

The value digest of a table is a SHA-256 of its values. It does not depend on how a file encoded them, or on what wrote it. Each side computes it over the columns of the format, in the order that [the episode format](#the-episode-format-ingest1) lists them: the recorder over the table it sends, and Pixano over the rows it stored. The columns that Pixano adds are left out.

The bytes digested are these, in order:

1. Each column name: its length in bytes as a `uint64`, then its UTF-8 bytes.
2. Each row, in the order of its `id`, compared as UTF-8 bytes. For each column of the row:
   - a null is the byte `0x00`;
   - any other value is the byte `0x01`, then the value.

Values are encoded so:

| Type | Encoding |
|---|---|
| `bool` | one byte, `0x00` or `0x01` |
| `int32`, `int64` | 4 or 8 bytes, two's complement |
| `float32`, `float64` | 4 or 8 bytes, the IEEE 754 bits as they are |
| `timestamp[us, tz=UTC]` | the microseconds since the epoch, as an `int64` |
| `utf8`, `large_utf8` | the length in bytes as a `uint64`, then the bytes |
| `list<T>`, `fixed_size_list<T>[n]` | the number of items as a `uint64`, then each item as a value of `T`, with its own null byte |

Every integer and float is little-endian.

## The routes (`ingest/1`)

| Route | Answers |
|---|---|
| `GET /ingest` | 200 `{"versions": {"1": {"contract": "ingest/1", "limits": {…}}}}` |
| `GET /ingest/v1/datasets/{dataset_id}` | 200 `{"dataset_id", "dataset_incarnation", "accepting"}`. 404 `unknown_dataset` |
| `PUT /ingest/v1/datasets/{dataset_id}/episodes/{episode_id}`, the manifest as body | 201 `receiving` with `missing`. 200 with the current state when this manifest is already held. 409 `id_conflict`, `incarnation_gone`, `dataset_closed`. 404 `unknown_dataset`. 400 `episode_does_not_fit`. 422 `manifest_invalid`. 413 `too_large` |
| `PUT /ingest/v1/datasets/{dataset_id}/episodes/{episode_id}/files/{path}`, the file's bytes as body | 201 `receiving` with `missing`. 200 when the file is already held. 422 `file_mismatch`. 413 `too_large`. 404 `unknown_file`, `unknown_delivery`. 409 `not_receiving`, `incarnation_gone` |
| `POST /ingest/v1/datasets/{dataset_id}/episodes/{episode_id}/commit` | 202 `ingesting`. 200 `stored` or `refused`. 409 `files_missing`, `incarnation_gone`. 404 `unknown_delivery` |
| `GET /ingest/v1/datasets/{dataset_id}/episodes/{episode_id}` | 200 with the state. 409 `incarnation_gone`. 404 `unknown_delivery` |

Every route also answers 401 `key_rejected`, 403 `forbidden`, 404 `unsupported_version` under another version, 503 `busy` and 507 `storage_full`.

A delivery's states:

```text
open ──► receiving ──commit──► ingesting ──► stored
             │                   │   │
             │                   │   └──► refused (episode_invalid, id_conflict)
             │                   └──► failed ──commit──► ingesting
             └── abandon_after_s, from receiving or failed ──► dropped: unknown_delivery
any state, once its incarnation is gone ──► incarnation_gone
```

The body of a state, as `GET` and every route of a delivery answer it. `missing` lists paths in sorted order:

```json
{"episode_id": "0193f6a2-…", "dataset_incarnation": "2026-12-20T09:12:44.102345+00:00", "state": "receiving", "missing": ["timeseries/joints.parquet", "videos/wrist.mp4"]}
{"episode_id": "0193f6a2-…", "dataset_incarnation": "…", "state": "ingesting"}
{"episode_id": "0193f6a2-…", "dataset_incarnation": "…", "state": "failed", "failure": {"code": "ingest_failed", "message": "the job used up its attempts: storage unreachable"}}
{"episode_id": "0193f6a2-…", "dataset_incarnation": "…", "state": "stored", "proof": {…}}
{"episode_id": "0193f6a2-…", "dataset_incarnation": "…", "state": "refused", "refusal": {"code": "episode_invalid", "message": "videos/front.mp4 holds 899 frames, the manifest declares 900"}}
```

The proof:

```json
{
  "record_id": "0193f6a2-7c1e-7d3a-9b2e-5f4c8a1d2e30",
  "dataset_incarnation": "2026-12-20T09:12:44.102345+00:00",
  "snapshot": "…",
  "stored_at": "2026-12-20T10:00:04.512Z",
  "videos": [
    {"path": "videos/front.mp4", "camera": "front", "bytes": 3981244, "sha256": "…", "frames": 900},
    {"path": "videos/wrist.mp4", "camera": "wrist", "bytes": 4120007, "sha256": "…", "frames": 900}
  ],
  "tables": [
    {"path": "records.parquet", "table": "records", "rows": 1, "value_digest": "…"},
    {"path": "videos.parquet", "table": "videos", "rows": 2, "value_digest": "…"},
    {"path": "timeseries/joints.parquet", "table": "timeseries", "stream": "joints", "rows": 1, "samples": 900, "value_digest": "…"}
  ]
}
```

`snapshot` names the committed state of the dataset that holds the episode. It is opaque to a recorder.

## The worked request sequence

One recorder, its key `K`, dataset `D` in its incarnation `I1`, and episodes `E1` to `E7`, each like the manifest above: two cameras and one stream, five files. Hashes are shortened, and every request carries `Authorization: Bearer K`.

**1. Discovery.**

```text
GET /ingest
→ 200 {"versions": {"1": {"contract": "ingest/1", "limits": {"max_manifest_bytes": 1048576, "max_file_bytes": 4294967296, "max_files": 64, "max_episode_bytes": 17179869184, "max_extra_bytes": 16384, "max_chunk_samples": 10000, "abandon_after_s": 86400}}}}
GET /ingest/v1/datasets/D
→ 200 {"dataset_id": "D", "dataset_incarnation": "I1", "accepting": true}
```

**2. A first delivery.**

```text
PUT /ingest/v1/datasets/D/episodes/E1            (the manifest of E1, naming I1)
→ 201 {"episode_id": "E1", "dataset_incarnation": "I1", "state": "receiving", "missing": ["records.parquet", "timeseries/joints.parquet", "videos.parquet", "videos/front.mp4", "videos/wrist.mp4"]}
PUT /ingest/v1/datasets/D/episodes/E1/files/records.parquet
→ 201 {"episode_id": "E1", "dataset_incarnation": "I1", "state": "receiving", "missing": ["timeseries/joints.parquet", "videos.parquet", "videos/front.mp4", "videos/wrist.mp4"]}
… the four other files, each answered 201, the last with "missing": []
POST /ingest/v1/datasets/D/episodes/E1/commit
→ 202 {"episode_id": "E1", "dataset_incarnation": "I1", "state": "ingesting"}
GET /ingest/v1/datasets/D/episodes/E1
→ 200 {… "state": "ingesting"}
GET /ingest/v1/datasets/D/episodes/E1
→ 200 {… "state": "stored", "proof": {…}}
```

The recorder compares the proof with its copy of `E1`. Each MP4's size and SHA-256 and each table's value digest, computed from its own files, must agree, and so must the frames and the samples. They do, so it may delete its copy.

**3. A repeat.** The recorder restarted, and sends `E1` again.

```text
PUT /ingest/v1/datasets/D/episodes/E1            (the same manifest)
→ 200 {… "state": "stored", "proof": {…}}    the proof of step 2, as it was; nothing is written
```

**4. An interrupted upload.**

```text
PUT /ingest/v1/datasets/D/episodes/E2            (the manifest of E2)
→ 201 {… "state": "receiving", "missing": [the five files]}
PUT /ingest/v1/datasets/D/episodes/E2/files/records.parquet
→ 201 {… "missing": ["timeseries/joints.parquet", "videos.parquet", "videos/front.mp4", "videos/wrist.mp4"]}
PUT /ingest/v1/datasets/D/episodes/E2/files/videos/front.mp4
✕ the link drops halfway: no answer, and the server keeps nothing of the file
PUT /ingest/v1/datasets/D/episodes/E2            (the same manifest, once the link is back)
→ 200 {… "state": "receiving", "missing": ["timeseries/joints.parquet", "videos.parquet", "videos/front.mp4", "videos/wrist.mp4"]}
… the four missing files, each answered 201
```

**5. A commit whose answer is lost.**

```text
POST /ingest/v1/datasets/D/episodes/E2/commit
✕ the server started the ingest, but its answer is lost
POST /ingest/v1/datasets/D/episodes/E2/commit
→ 202 {… "state": "ingesting"}      or 200 "stored" with its proof, if the ingest has finished
```

**6. An ingest that fails, then succeeds.** `E3` is uploaded whole.

```text
POST /ingest/v1/datasets/D/episodes/E3/commit
→ 202 {… "state": "ingesting"}
   the job cannot reach the storage, and uses up its attempts
GET /ingest/v1/datasets/D/episodes/E3
→ 200 {… "state": "failed", "failure": {"code": "ingest_failed", "message": "the job used up its attempts: storage unreachable"}}
   the recorder keeps its copy, and waits as it does for any temporary failure
POST /ingest/v1/datasets/D/episodes/E3/commit
→ 202 {… "state": "ingesting"}
GET /ingest/v1/datasets/D/episodes/E3
→ 200 {… "state": "stored", "proof": {…}}
```

**7. A worker that stops after the dataset commit.** `E4` is uploaded whole.

```text
POST /ingest/v1/datasets/D/episodes/E4/commit
→ 202 {… "state": "ingesting"}
   the ingest makes E4 visible in I1, and its worker stops before the delivery reads stored
GET /ingest/v1/datasets/D/episodes/E4
→ 200 {… "state": "ingesting"}
   the job runs again; it finds E4's record, written by this delivery (its manifest_sha256), and writes nothing
   it reads E4 back, checks it, and makes the proof from the snapshot that committed E4
GET /ingest/v1/datasets/D/episodes/E4
→ 200 {… "state": "stored", "proof": {…}}
```

**8. Stored values that differ from what was sent.** `E5` is uploaded whole.

```text
POST /ingest/v1/datasets/D/episodes/E5/commit
→ 202 {… "state": "ingesting"}
   the ingest writes E5, reads it back, and finds that the value digest of timeseries/joints.parquet differs
   E5 is not made visible, and the job tries again; every attempt reads back the same difference
GET /ingest/v1/datasets/D/episodes/E5
→ 200 {… "state": "failed", "failure": {"code": "ingest_failed", "message": "the job used up its attempts: timeseries/joints.parquet does not read back as it was sent"}}
```

The recorder never gets `stored` for `E5`, and keeps its copy. It sends the commit again later, and a person can look at the storage meanwhile.

**9. Refusals at the open.**

```text
PUT /ingest/v1/datasets/D/episodes/E6            (a manifest with a camera "top" that D does not have)
→ 400 {"detail": {"code": "episode_does_not_fit", "message": "camera 'top' is not a camera of the dataset; it has 'front' and 'wrist'"}}
PUT /ingest/v1/datasets/D/episodes/E2            (another manifest under the ID of E2)
→ 409 {"detail": {"code": "id_conflict", "message": "episode E2 is already held with another manifest"}}
```

Both are final. The recorder keeps `E6` for a person, and the delivery of `E2` is left as it is.

**10. A dataset replaced during a delivery.** It comes last: after it, `D` is in its incarnation `I2`.

```text
PUT /ingest/v1/datasets/D/episodes/E7            (the manifest of E7, naming I1)
→ 201 {… "state": "receiving", "missing": [the five files]}
   a person replaces D with an `overwrite` import: D is now in its incarnation I2
PUT /ingest/v1/datasets/D/episodes/E7/files/records.parquet
→ 409 {"detail": {"code": "incarnation_gone", "message": "dataset D was replaced: its incarnation is now I2"}}
PUT /ingest/v1/datasets/D/episodes/E1            (a repeat of E1, stored in I1)
→ 409 {"detail": {"code": "incarnation_gone", "message": "dataset D was replaced: its incarnation is now I2"}}
```

Both are final. The recorder sets `E7` aside for a person, who decides whether it belongs in `I2`. It never gets the proof of `I1` for an episode that `I2` does not hold.

## Open questions

- **Recorder keys.** What a key is, how it is issued, shown once, stored, checked, revoked and audited. Which routes a key reaches besides these. What a deployment without PostgreSQL does (ING-3).
- **The structure of a dataset that collects episodes.** How a dataset is made before any episode exists, where it declares its cameras, frame rate and streams, and when that structure becomes fixed (ING-19). How a dataset is closed for collection and opened again (`dataset_closed`, `accepting`). How a recorder lists the datasets it may deliver to, with their structure.
- **Frame identity.** How one frame of a stored video is named across the storage, the jobs and the annotations, since no frame is stored as a row (ING-11).
- **The Lance layout of chunked time series.** Whether the streams of a dataset share one `timeseries` table with nullable channel columns, or are laid out otherwise (ING-12, [DATA-26](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media)).
- **Where an open delivery waits.** Where its files are kept until the ingest, and where the state and the proof of the deliveries live, until [ARCH-5](./overview.md#control-plane) (target) puts them in PostgreSQL.
- **How long a proof is kept.** A repeat is answered with the proof of its delivery (ING-7), so the proof outlives the delivery's files. How long it is kept, and what a repeat is answered once it is gone.
- **How long a version is served.** When a server may stop serving a version it announced, and how its recorders learn it in time (ING-2).

## Decision log

- 2026-12-20: first version, `ingest/1`: binary HTTP through the API, file by file. An episode is shaped as Pixano stores it, one Parquet per table and one MP4 per camera. Its ID is chosen by the recorder, and it is delivered into one incarnation of its dataset. Uploads resume by whole files. A failed ingest can be started again. `stored` is answered only once the episode reads back as it was sent, with a proof made of digests that the recorder checks ([#923](https://github.com/pixano/pixano/pull/923)).
