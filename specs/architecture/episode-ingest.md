# Episode ingest

**Status:** Draft
**Owner:** @jrabary
**Last agreed change:** 2026-12-27
**Covers:** `src/pixano/api/routers/ingest.py`, `src/pixano/datasets/ingest/`

## Purpose and concepts

A recorder is a program beside a robot, a vehicle or a simulator. It records episodes. Episode ingest is how it pushes each finished episode into a dataset of Pixano, over HTTP, and learns for certain that Pixano stored it. Only then may it delete its own copy. The recorder connects out: Pixano never calls a recorder, and nothing that Pixano answers starts or stops a recording.

This spec is the contract between Pixano and every recorder: the routes, the format of an episode, the states of a delivery and the answers. The contract has a version. This spec describes version 1, `ingest/1`. A recorder implements it with an ordinary HTTP client and a Parquet writer. It needs no library of Pixano.

Ingest is not an import. An import pulls a source that the server reads, analyzes it, and writes what the plan says ([`import-export.md`](./import-export.md), `IO`). Ingest takes an episode that a recorder pushes, under an ID that the recorder chose, already shaped as Pixano stores it. Pixano checks it and appends it. It converts nothing.

A dataset collects episodes once a person opens it for collection: a new one, made empty ([API-96](./rest-api.md#the-datasets)), or one that already holds episodes of the same kind ([API-97](./rest-api.md#the-datasets)). The person then gives a recorder a collection link, which holds all that the recorder needs: where Pixano is, which dataset to fill, and a key that reaches that dataset alone, in its present incarnation. The recorder declares once the structure of the episodes the dataset holds, and delivers into it until a person closes it.

The contract's most important promise is the proof. A recorder deletes its only copy of an episode on it. So `stored` is answered only once the episode is committed, read back and found equal to what the recorder sent, and the proof says so in a form that the recorder can check.

The words this spec uses:

- A **recorder** is a client that delivers episodes. One robot, one vehicle or one simulator is usually one recorder.
- An **episode** is one recording of a recorder, from its start to its end. It holds the video of each camera, the time series of its signals and its context. In a dataset, one episode is one record.
- The **episode ID** is the UUID that the recorder gives an episode when its recording starts. It never changes.
- An **incarnation** of a dataset is the dataset between its creation and its replacement or deletion. A dataset that is replaced, or deleted and made again under the same ID, is a new incarnation. Pixano names each incarnation with a token, `dataset_incarnation`, of 1 to 64 letters, digits, `.`, `_` or `-`, made from the dataset's creation date ([JOB-163](./jobs.md#the-history-of-the-runs) names a dataset by its ID and its creation date for the same reason). A recorder treats the token as opaque.
- The **structure** of an incarnation is what each of its episodes holds: the kind of robot, the cameras and the streams, without what differs from one episode to the next (ING-29).
- A **collection link** connects a recorder to one dataset: it holds the address of Pixano, the dataset's ID and a key that reaches that dataset alone, in the incarnation it had when the link was made (ING-3, ING-31).
- A **delivery** is the transfer of one episode into one incarnation of one dataset. Its **path** is `/ingest/v1/datasets/{dataset_id}/incarnations/{dataset_incarnation}/episodes/{episode_id}`: every request on a delivery names all three.
- The **manifest** is the JSON document that opens a delivery. It lists the files of the episode with their sizes and checksums, and declares the cameras and streams that they hold.
- The **episode files** are the files a delivery sends: one Parquet file per table, and one MP4 file per camera.
- A **stream** is one source of time series in an episode, whose samples share their timestamps. A **channel** is one column of a stream, such as the joint positions of an arm.
- The **commit** is the request that ends the upload of a delivery and starts its ingest.
- The **ingest** is the job that follows the commit. It checks the delivery, writes it into the dataset and reads it back.
- The **commit record** of a delivery says that its episode was made visible, and in which snapshot. It is written in the same atomic step that makes the episode visible.
- The **value digest** of a table is a SHA-256 of the values of its rows, computed as [the value digest](#the-value-digest) says. The recorder and Pixano compute it the same way, whatever wrote the bytes.
- The **proof** is what Pixano answers once an episode is stored: what it holds of the episode, for the recorder to compare with its own copy.
- A **final refusal** says that the episode will never be stored in that incarnation as it was sent. A recorder never sends it there again. At the reading of a dataset, where there is no episode yet, it says that the collection link will never reach a dataset again (ING-26).
- A **temporary failure** is any other failure. The recorder sends the same request again later.

## Rules

### Versions and access

**ING-1 (target).** Every route of ingest MUST live under `/ingest/v<N>/`, where `<N>` is the version of the contract that it follows. `GET /ingest` MUST answer the versions that the server serves, each with its limits (ING-25). A request on a version that the server does not serve MUST be answered 404, with the code `unsupported_version` and the versions it serves.

_Why:_ a recorder in a lab is updated months after its server, or before it. It must learn which contract the server speaks before it sends an episode. The server must keep serving the recorders it does not control ([ARCH-54](./overview.md#repository-packages-and-frontend)).

_Today:_ no route takes an episode. The nearest are the routes of `/io`, which pull a source that the server reads, and carry no version (`src/pixano/api/routers/data_io.py`).

**ING-2 (target).** What a version means MUST NOT change once a server serves it. A change that a recorder could notice MUST make a new version: a route, a field, a code, a state, a limit's meaning, a rule of the episode format, or how a digest is computed.

_Why:_ a recorder written against `ingest/1` must keep working against every server that serves `ingest/1`.

_Today:_ no version exists.

**ING-3 (target).** Every route of ingest MUST authenticate its caller with a recorder's key, sent as `Authorization: Bearer <key>` ([ARCH-35](./overview.md#security)). A key MUST reach only what it was given: the key of a collection link, only the dataset of its link (ING-31), and only in the incarnation that the dataset had when the link was made. It MUST NOT reach a later incarnation of that dataset, whether the dataset was replaced, or deleted and made again under its ID: a recorder needs a new link for it. Each collection link MUST carry a key of its own, which holds for that incarnation until it is revoked: another link to the same dataset revokes none, and neither does closing the dataset or opening it again (ING-33). A person MUST be able to revoke the key of a link at any time, and a server MUST NOT make a link before it offers that. A key MUST travel only over HTTPS, or inside one machine, to a loopback address (ING-31): a deployment that recorders reach from another machine MUST serve the routes of ingest over HTTPS, itself or behind a proxy that ends TLS. A key MUST be made only of the characters that a URL carries unencoded: `A` to `Z`, `a` to `z`, `0` to `9`, `-`, `.`, `_` and `~`. A request without a valid key MUST be answered 401 with the code `key_rejected`. A request on a dataset that its key may not reach MUST be answered 403 with the code `forbidden`, whether that dataset exists or not, and so MUST a request whose path names the dataset's current incarnation when its key was made for an earlier one. A key MUST NOT be written to a log ([ARCH-42](./overview.md#security)).

_Why:_ a recorder delivers over a lab network, often unattended. Only a recorder that Pixano knows may write into a dataset, and only into the datasets it was given: a link pasted at the wrong bench, or read by someone else, fills one dataset at most, and says nothing of the others. A dataset that takes the place of another under its ID may hold something else, for other people: a person who gave a bench the first did not give it the second, so an old link must not open it. The key is a bearer secret, sent with every request for as long as the link lives: whoever reads one request in clear holds it. A key of its own for each link lets a person revoke one bench without stopping the others. A key that a URL carries as it is reads the same in a link and in a header. How a key is stored, checked, revoked and audited is an [open question](#open-questions).

_Today:_ no route authenticates its caller ([ARCH-35](./overview.md#security), target).

### Datasets, incarnations and identity

**ING-4 (target).** Every request on a delivery MUST name its incarnation, in the delivery's path. `GET /ingest/v1/datasets/{dataset_id}` MUST answer the dataset's current incarnation, whether it takes episodes (ING-33), its name, its page (ING-32) and its structure (ING-29), `null` while none is declared. A request whose path names an incarnation that the dataset no longer has MUST be answered 409 with the code `incarnation_gone`, and nothing of that delivery may then land in the dataset. `GET /ingest/v1/datasets/{dataset_id}`, whose path names no incarnation, MUST be answered the same when its key was made for an incarnation that the dataset no longer has (ING-3), and MUST tell nothing of the new one. A request on one incarnation MUST NOT reach the delivery of the same episode in another.

_Why:_ a dataset can be replaced whole ([IO-53](./import-export.md#add-and-replace)), or deleted and made again under its ID. An episode recorded for one dataset must not land unseen in its replacement, nor may a repeat be confirmed by the proof of a dataset that no longer holds the episode. And a request delayed on the network, from a delivery into the old incarnation, must never be taken for a request on a delivery of the same episode into the new one: the incarnation in its path tells them apart.

_Today:_ an `overwrite` import replaces a dataset whole ([IO-53](./import-export.md#add-and-replace)), and gives it a new ID, which [DATA-67](./data-model.md#storage-roots-platform-and-catalogue) (target) ends. A route names a dataset by its ID alone. API-34's `dataset_replaced` tells a client to retry against the dataset as it now is, which is not what a delivery may do.

**ING-5 (target).** A delivery MUST be named by its dataset's ID, its incarnation and the episode ID, a UUID that the recorder chose. The record of the episode MUST take the episode ID as its `id`. Every other row of the episode MUST take the ID that [the episode format](#the-episode-format-ingest1) gives it, made from the episode ID.

_Why:_ an ID chosen by the recorder makes a delivery sent twice one delivery. A person and a recorder find an episode again by that ID. IDs that the format fixes make a repeat converge, with no namespace to choose.

_Today:_ an import derives every ID from a namespace ([IO-35](./import-export.md#pixano-jsonl-v2)). Through an upload session, the namespace is the session's random ID, so the same episode sent twice makes two records. One namespace given to two episodes mixes them under one record: the record holds the second episode, and the rows that the first had beyond the second's length stay under it ([IO-54](./import-export.md#add-and-replace)).

**ING-6 (target).** Opening a delivery with a manifest that the server already holds for it MUST answer the delivery's state, and store nothing new. Opening it with another manifest MUST be answered 409 with the code `id_conflict`, and change nothing. Two manifests are the same when they are equal as JSON values, whatever the order of their keys and the order of the entries of `files`.

_Why:_ a recorder that lost an answer sends the same request again. It must get the answer it lost, never a second delivery ([API-24](./rest-api.md#resources)). Two serializers write the same manifest in different orders: that is no conflict.

_Today:_ no route takes an episode.

**ING-7 (target).** A delivery MUST NOT write again an episode that is stored. A repeat of its delivery MUST answer its state and its proof, as they were when the episode was stored, and write nothing.

_Why:_ a person may have reviewed the episode, corrected its task, or deleted it, since it was stored. A recorder that repeats a delivery, after a lost answer or a restart, must not undo that work, and must get the receipt it lost.

_Today:_ an `add` import upserts its rows on their IDs, and writes over a row that a person edited since ([IO-54](./import-export.md#add-and-replace)).

### Datasets that collect episodes

**ING-29 (target).** Each incarnation of a dataset that collects episodes MUST have at most one structure, kept in the catalogue with whether the dataset takes episodes ([DATA-33](./data-model.md#storage-roots-platform-and-catalogue), target). A new incarnation MUST start with none. A structure once declared MUST be kept for the life of the incarnation, whether or not a record was stored since, and whether the dataset is closed or opened again (ING-30, ING-33): a dataset that a person opens for collection ([API-97](./rest-api.md#the-datasets)) starts with none only when it holds no record, none was ever declared for its incarnation, and no import made that incarnation. A dataset that has no structure, and that holds records or that an import made, even while it holds no record yet ([DATA-69](./data-model.md#snapshots-manifests-and-lineage), target), MUST NOT be opened for collection, since its structure cannot be read from its records ([open question](#open-questions)). How an `overwrite` or `add` import on a dataset that collects episodes interacts with [IO-17](./import-export.md#analysis-and-the-plan), [IO-53](./import-export.md#add-and-replace) and [IO-126](./import-export.md#add-and-replace) is an [open question](#open-questions). A structure is a JSON object of three keys:

- `robot_type`: the name of the recorder's kind of robot, 1 to 64 characters with no control character, such as `viperx`;
- `cameras`: one camera at least, each with its `width` and `height`, positive integers that fit in `int32` (`1` to `2³¹ − 1`), its `fps`, a finite positive number that fits in `float64`, and its `codec`, one that [the manifest](#the-manifest) allows;
- `streams`: each with its `nominal_hz`, a finite positive number that fits in `float64`, and its `channels`, one at least. Each channel has its `type`, one that the manifest allows, its `names` and `units`, one string per value of its type (one for a scalar, `n` for a `fixed_size_list` of size `n`), and its `frame_id`, a string or `null`. A channel MUST NOT take the name of a column that [a stream's table](#timeseriesstreamparquet-the-chunk-rows-of-one-stream) always has.

It is what a manifest declares (ING-9), without what belongs to one episode: `frames`, `first_timestamp_ns` and `samples`. Two structures are the same when they are equal as JSON values, whatever the order of their keys.

_Why:_ an episode is reviewed, compared and trained on with the others of its dataset only if they all share one shape: one kind of robot, the same cameras at the same size and rate, the same signals under the same names and units. What differs from one episode to the next, its frames and its samples, is no part of it. A replaced dataset may hold something else, so its structure does not carry over. Records that an import wrote hold neither the kind of robot nor the units of their signals: a structure fixed by the first episode could differ from them, and one dataset would hold two shapes.

_Today:_ a dataset declares no structure of its episodes. The LeRobot importer reads `robot_type` from a dataset's `meta/info.json` and stores it nowhere (`src/pixano/datasets/io/formats/lerobot/layout.py`).

**ING-30 (target).** A recorder MUST declare the structure of an incarnation with `PUT` on `/ingest/v1/datasets/{dataset_id}/incarnations/{dataset_incarnation}/structure`, the structure as its body. The first declaration MUST fix the structure for the life of the incarnation, and be answered 201 with it. A declaration of the same structure MUST be answered 200, and change nothing. A declaration of another one MUST be answered 409 with the code `structure_fixed`, saying what differs, and change nothing. A body that is not a structure (ING-29) MUST be answered 422 with the code `structure_invalid`, and MUST fix nothing. A body larger than `max_manifest_bytes`, a structure whose episodes require more than `max_files` files (`2` plus its cameras and its streams), or a structure whose `ingest/1` manifest syntactic lower bound exceeds `max_manifest_bytes`, MUST be answered 413 with the code `too_large` (ING-25), and MUST fix nothing. That syntactic lower bound is the UTF-8 byte length of compact JSON (no whitespace, unescaped UTF-8, shortest JSON form for numbers, e.g. `30` rather than `30.0`) containing `"contract":"ingest/1"`, a 36-character UUID `episode_id`, the declared structure with `"frames":1,"first_timestamp_ns":0` per camera and `"samples":1` per stream, and `files` entries carrying the shortest distinct valid relative `path`, `"bytes":1`, a 64-character lowercase hex `sha256`, and each file's identifiers (`"kind":"table","table":"records"`; `"kind":"table","table":"videos"`; `"kind":"video","camera":"<name>"` per camera; `"kind":"table","table":"timeseries","stream":"<name>"` per stream). For the worked example's structure below, this syntactic lower bound is `1460` bytes. It is a lower bound, not a guarantee that a real episode fits: real file sizes (more digits in `bytes`, starting at Parquet and MP4 container overhead) and real paths make actual manifests larger, so a deployment sets `max_manifest_bytes` with headroom. The open of a delivery into an incarnation that has no structure yet MUST declare its manifest's, in the same step that stores the delivery. Of two declarations that cross, only one may fix the structure: the other is compared with it. [DATA-54](./data-model.md#core-data-model-canonical-tables-and-pure-schemas) (target) excludes view and time-series tables from automatic creation, and [JOB-162](./jobs.md#writing-into-a-dataset) (target) forbids an ingest job from creating missing canonical tables: who creates those tables when the structure becomes fixed, through this route or through the first delivery's open, is an [open question](#open-questions).

_Why:_ only the recorder knows the shape of its episodes before the first one exists. It declares it when a session starts, so that it learns whether its robot fits the dataset before it records; a recorder that does not is still held to it by its first episode. Fixed once, the structure keeps the episodes of an incarnation alike, whichever bench delivers next. A person who wants another shape makes another dataset, which costs nothing while it is empty.

_Today:_ no route takes an episode.

**ING-31 (target).** A person MUST connect a recorder to a dataset with a collection link that Pixano makes ([API-99](./rest-api.md#the-datasets)), `<address>/collect/<dataset_id>#key=<key>`:

- `<address>` is the address at which the recorder reaches the routes of ingest, `<address>/ingest`: an `https` URL with no user name, no password, no query, no fragment and no trailing `/`. It MAY be an `http` URL only when its host is `localhost`, an address of `127.0.0.0/8` or `[::1]`: a Pixano on the recorder's own machine, as in local development, or the near end of an encrypted tunnel;
- `<dataset_id>` is the dataset's ID, percent-encoded as one segment of a path (RFC 3986);
- `<key>` is a key that reaches that dataset alone, in its present incarnation (ING-3). It sits in the fragment, which no request carries.

A recorder MUST read the address as all that comes before the link's last `/collect/`, the dataset's ID as the segment that follows, decoded, and the key as what follows `#key=`, and MUST refuse a link of any other form, an `http` address of another host included, before it sends a request. It MUST check the server's certificate, and MUST NOT send the key to another scheme, host or port than the address's, even when an answer redirects it there. It MUST need nothing else: `GET /ingest` (ING-1) and `GET /ingest/v1/datasets/{dataset_id}` (ING-4), with the key, tell it whether Pixano answers, whether the key holds, and the dataset's incarnation, whether it takes episodes, its name, its page and its structure. No route lists the datasets that a key reaches. Pixano MUST answer `<address>/collect/<dataset_id>`, opened in a browser, with a page that says that the link is meant for a recorder. That page MUST NOT show the key, MUST leave it neither in the address bar nor in the history of its tab, and MUST say that the browser may have kept the link in its own history, so that the link is to be revoked and replaced ([UI-110](./legacy-app.md#library)).

_Why:_ a person prepares a dataset in Pixano, then goes to the bench. One link to paste, with nothing to install and nothing to choose, connects the bench to the right dataset, one dataset at a time. A fragment travels in no request: no server, no proxy and no `Referer` header sees the key as part of a URL ([ARCH-42](./overview.md#security)). Two exposures remain. The recorder sends the key in a header of every request, which plain HTTP shows to the whole network (RFC 6750, section 5.3): hence HTTPS, except where no network is crossed. And a browser that opens the link may keep it, fragment included, in its history (RFC 9700, section 4.3.2), which no page can surely erase: hence a link that is pasted and never followed, a page that says what to do when it was, and a key that a person can revoke. A key that reaches one dataset need not learn which others exist.

_Today:_ nothing connects a recorder to a dataset: no route takes an episode, and none makes a key.

**ING-32 (target).** A dataset's `page` MUST be a path that opens the dataset in Pixano's interface, relative to the address at which the recorder reaches the routes of ingest: a recorder that reaches `<address>/ingest` opens the page at `<address><page>`. It MUST begin with `/`, and MUST NOT be an absolute URL.

_Why:_ a person at the bench opens the dataset from the recorder, to watch its episodes arrive. The server does not know the address at which a lab reaches it, behind a proxy or a tunnel; the recorder does ([ARCH-54](./overview.md#repository-packages-and-frontend)).

_Today:_ the legacy app shows a dataset at `/#/explorer/{id}`, and redirects `/explorer/{id}` there ([API-9](./rest-api.md#every-route)).

**ING-33 (target).** A dataset MUST take episodes, in its incarnation, from the moment a person opens it for collection, when they make it ([API-96](./rest-api.md#the-datasets)) or later ([API-97](./rest-api.md#the-datasets)), until a person closes it ([API-97](./rest-api.md#the-datasets)). A dataset that no person opened MUST NOT take them. On a dataset that takes no episodes, `GET /ingest/v1/datasets/{dataset_id}` MUST answer `accepting` false, and the open of a new delivery and a declaration (ING-30) MUST be answered 409 with the code `dataset_closed`. A delivery opened before the dataset was closed MUST go on as if it were open: repeating its open (ING-6, ING-7), its files, its commit, its ingest and its proof. Closing a dataset MUST revoke no key (ING-3). Opening it again MUST keep its incarnation, its keys and its structure, if one was declared, even when it holds no record yet (ING-29). A new incarnation takes no episode through the links of the one before (ING-3).

_Why:_ a person decides which datasets the benches fill: a new one, or one that already holds episodes of the same kind. A lab closes a dataset once its collection is done, so that no bench adds to it by mistake, and opens it again to collect more of the same. An episode whose delivery had begun was recorded while the dataset was open: refusing it halfway, refusing a retry that recovers its state or its stored proof, or revoking the key that its retries carry, would leave a recorder without confirmation of a good episode. When a dataset that an import filled can take episodes, and what an `overwrite` or `add` import does to a collecting dataset, are [open questions](#open-questions).

_Today:_ no dataset takes episodes.

### What an episode holds

**ING-8 (target).** An episode MUST travel as a manifest and its episode files: one Parquet file per table that it writes, with the columns of [the episode format](#the-episode-format-ingest1), and one MP4 file per camera. Binary data MUST NOT travel inside JSON. Pixano MUST store the rows of the tables as they were sent, once checked, and add only the columns that the format leaves to it.

_Why:_ the recorder knows its episode best. Rows that already have the shape of Pixano's tables leave the server nothing to convert, nothing to guess and nothing to get wrong. Its work stays checks and an append.

_Today:_ the LeRobot importer converts a dataset's layout into rows. It drops what has no place in them ([IO-45](./import-export.md#lerobot)).

**ING-9 (target).** The manifest MUST declare the episode's structure (ING-29), its kind of robot, its cameras and its streams, with the counts of this episode, the frames of each camera and the samples of each stream, and with the time of the first frame of each camera (ING-13). The tables and the MP4s MUST then agree with that declaration.

_Why:_ the fit of an episode to its dataset is checked at the open (ING-19), before any file arrives, so it can rest only on what the manifest declares. What the files hold is checked against the declaration at the ingest.

_Today:_ no route takes an episode.

**ING-10 (target).** The record MUST carry the episode's context in the fields that the format names: the session, the recorder, the operator when one was given, the take number, the task and where it came from, the start and the end, and whether the take was restored or cut short. What else a recorder knows MUST go in `extra`, a JSON object of at most `max_extra_bytes` that Pixano keeps as it is.

_Why:_ a reviewer must see who recorded an episode, on which robot, in which session and for which task. Fixed names let every recorder fill them, and let a person filter on them. `extra` keeps the rest without a change of the format.

_Today:_ a LeRobot record holds `episode_index`, `tasks` and `length`. An import spec can add attributes only with one default for every record ([IO-47](./import-export.md#lerobot)).

**ING-11 (target).** Each camera MUST be one MP4 file that holds one video stream of the episode, from its first frame to its last, with its `moov` at the front and a short GOP. Pixano MUST store its bytes as they are, in the `videos` row of the camera ([DATA-22](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), [DATA-23](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media)). It MUST NOT re-encode it, and MUST NOT store its frames as rows or images. It MAY decode it only to check it, and to make the poster frame of its row ([DATA-24](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media)).

_Why:_ a video encoded again loses quality, and its frames may no longer match the time series. Frames stored as images multiply the storage ([DATA-23](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media)). A short GOP with the `moov` at the front lets a reader seek any frame by byte range.

_Today:_ the LeRobot importer decodes each frame into a JPEG row by default. In its `reference` mode it embeds the whole MP4 shard in each episode's row ([DATA-23](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), its `_Today:_` line).

**ING-12 (target).** The time series of an episode MUST travel as chunk rows ([DATA-26](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media)), one Parquet file per stream, every sample at its own rate. The manifest MUST give, for each channel, its type, the names of its values, their units and the frame they are expressed in. Wherever channels take an order, it MUST be the order of their names' UTF-8 bytes, never the order in which a manifest lists them.

_Why:_ a policy is trained on the signals at their own rate. A row per sample is too many rows, and a downsampled signal cannot be restored. A JSON serializer may write the keys of an object in any order: an order that matters, such as the columns of a value digest, cannot be taken from it.

_Today:_ the table `timeseries` holds one row per video frame, with `float32` vectors only, and the LeRobot importer drops the channels of one value or of more than one dimension ([DATA-26](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), its `_Today:_` line).

**ING-13 (target).** Every timestamp of an episode's video windows and time series MUST be an `int64` in nanoseconds, in the clock domain `episode_relative`: 0 is the start of the episode. Every row that holds such a timestamp MUST name that clock domain in its column `clock_domain` ([DATA-11](./data-model.md#schemas-types-timestamps-and-serialization)). The time of an image of a camera MUST be the one that its MP4 gives it ([DATA-76](./data-model.md#schemas-types-timestamps-and-serialization), target), and the time 0 of the MP4 MUST be the start of the episode: a camera whose first image comes 20 ms after that start has it at 20 ms in its MP4. The recorder MUST also give that first time by its own clock, never read back from the MP4, in the manifest: the `first_timestamp_ns` of the camera. The start and the end of the episode MUST be given in UTC ([DATA-10](./data-model.md#schemas-types-timestamps-and-serialization)).

_Why:_ the cameras and the signals of one episode share one clock, so a frame and a sample line up exactly. The MP4 already holds the time of each of its images, and says where the camera skipped some, so the recorder's tables do not repeat them. Only the first one is given twice: a delay at the start lives in the edit list of the MP4, which an encoder can drop without a word, and the images would then be early against the signals. The clocks of a recorder's host are not Pixano's, and only UTC places an episode in time.

_Today:_ views and time series store seconds as `float`, with no clock domain ([DATA-11](./data-model.md#schemas-types-timestamps-and-serialization), its `_Today:_` line).

### Delivery

**ING-14 (target).** A recorder MUST open a delivery with `PUT` on the delivery's path, its manifest as the body. A new delivery MUST be answered 201, in the state `receiving`, with the paths of the files still missing. Every check that can refuse the episode from its manifest alone MUST run there:

- the version and the incarnation;
- the manifest itself;
- the limits on what the manifest declares (ING-25);
- the fit of the episode to its dataset (ING-19).

A refused open MUST store nothing.

_Why:_ a recorder learns whether its episode can be stored before it uploads a byte of video.

_Today:_ no route takes an episode.

**ING-15 (target).** Each file MUST be sent whole, with `PUT` on `{the delivery's path}/files/{path}`, its bytes as the body and a `Content-Length` equal to its size in the manifest. The server MUST refuse a `Content-Length` that differs from that size before it stores anything, and MUST check the SHA-256 of a body that it received whole. It MUST keep the file only when everything matches, and MUST then answer 201 with the paths still missing. A file that does not match MUST be answered 422 with the code `file_mismatch`, and dropped. Each such answer counts as one mismatch of the file: a `Content-Length` that differs from the declared size, or a whole body whose SHA-256 differs. An upload that the link interrupts before its body is whole MUST leave nothing, and MUST NOT count as a mismatch. After `max_file_attempts` mismatches of one file in a row, the delivery MUST end in the state `refused`, with the code `file_mismatch`. A file that the server already holds MUST be answered 200, and not written again. A path that the manifest does not list MUST be answered 404 with the code `unknown_file`. A file sent to a delivery that is no longer `receiving` MUST be answered 409 with the code `not_receiving`.

_Why:_ an upload cut halfway leaves nothing behind. The recorder opens the delivery again, reads the files still missing, and sends again only the file that was cut, from its start. An interruption says nothing of the file: a recorder on a poor link may be cut many times, and must not lose a good episode for it. A file that keeps failing its check means that the recorder's copy no longer matches its manifest, or that the link corrupts what it carries: sending it again forever would hide that from a person.

_Today:_ an upload session writes what it receives, and checks no size and no checksum ([IO-103](./import-export.md#the-rest-routes)).

**ING-16 (target).** `POST` on `{the delivery's path}/commit` MUST answer by the delivery's state:

- `receiving`, every file of the manifest held: end the upload, start the delivery's ingest job (ING-28), and answer 202 in the state `ingesting`;
- `receiving`, files still missing: answer 409 with the code `files_missing` and their paths;
- `failed` (ING-22): run that same job again, and answer 202 in the state `ingesting`;
- `ingesting`, `stored` or `refused`: start nothing, and answer the state, 202 while `ingesting`, 200 once `stored` or `refused`, whatever files it misses.

_Why:_ a recorder that lost the answer to its commit sends it again, and must not start a second ingest. A recorder whose ingest failed for a reason that is not its episode's must be able to start it again by itself. A delivery refused while it missed a file has one answer, its final state: `files_missing` would ask the recorder to send a file that no longer matters.

_Today:_ an import starts in a thread of the app, from a source and an import spec, and answers 202 with a job ([IO-101](./import-export.md#the-rest-routes)).

**ING-17 (target).** `GET` on the delivery's path MUST answer the state of the delivery:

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

**ING-19 (target).** An episode MUST fit the structure of its incarnation (ING-29): the structure that its manifest declares (ING-9), without the counts, MUST be the same. The open MUST check it, and refuse an episode that does not fit with 400 and the code `episode_does_not_fit`, saying what differs ([API-5](./rest-api.md#every-route)). An incarnation that has no structure yet takes the manifest's (ING-30). The ingest MUST check that the files hold what the manifest declared, and refuse them otherwise as `episode_invalid` (ING-20).

_Why:_ an episode that does not fit cannot be reviewed or trained on with the others. A recorder must learn it before it uploads, and a person must learn what to change. A manifest that declares one thing and files that hold another are caught at the ingest.

_Today:_ a dataset declares no structure of its episodes.

**ING-20 (target).** The ingest MUST check the episode against its manifest and its format: the columns and types of each table, the IDs, the counts, the limits on what the tables hold (ING-25), and each MP4, which must be readable and hold what its row and the manifest declare: a window that starts at 0, no frame 1 ms or more before it, its first frame within 2 ms of the camera's `first_timestamp_ns` (ING-13), and the end of its last one within 2 ms of `to_timestamp_ns`. An episode that fails a check MUST end in the state `refused`, with the code `episode_invalid` and the reason. The ingest MUST then write the episode, parents first ([DATA-3](./data-model.md#core-data-model-canonical-tables-and-pure-schemas)), with the metadata of its streams. Before the episode becomes visible, it MUST read back what it wrote and compare it with what was sent:

- the bytes of each MP4;
- the value digest of each table, computed again from the stored rows;
- each stream's rate, and each channel's type, value names, units and frame.

Only when they agree may it make the whole episode visible, in one commit ([DATA-35](./data-model.md#snapshots-manifests-and-lineage)). A read back that differs MUST NOT make the episode visible. It is a failure of the storage, not of the episode (ING-22).

_Why:_ a reader must never see half an episode. The 2 ms leave room for the clock of an MP4, which often holds a delay, and so every time after it, to 1 ms only. The recorder deletes its only copy on `stored`, so a write that loses or changes a value, or a unit, even with the right number of samples, must never end in `stored`.

_Today:_ an `add` import writes its rows in several flushes, each visible as soon as it is written, and reads nothing back (`ImportEngine._stream`, `src/pixano/datasets/io/engine.py`).

**ING-21 (target).** The atomic step that makes an episode visible MUST also write the delivery's commit record: that this delivery committed the episode, and in which snapshot ([DATA-35](./data-model.md#snapshots-manifests-and-lineage)). That snapshot MUST be kept until the delivery's proof is recorded, whatever its tier ([DATA-34](./data-model.md#snapshots-manifests-and-lineage), [DATA-37](./data-model.md#snapshots-manifests-and-lineage)). Every run of the ingest MUST read the commit record first. When it exists, the run MUST NOT write the episode again, whatever the dataset holds now, a record that a person edited or deleted since included. It MUST then check the episode and make the proof from that snapshot. Only a delivery without a commit record may write its episode. One that finds a record of its episode ID that it did not commit MUST end in `refused`, with the code `id_conflict`.

_Why:_ a worker can stop after the episode became visible and before the delivery reads `stored`, and a person can edit or delete the episode in between. The next run must finish that delivery from what was committed, not from what the dataset holds now. It must never write a second episode, nor bring back one that a person deleted. And the snapshot it needs must still exist.

_Today:_ there are no snapshots, and nothing records which write made a record ([DATA-34](./data-model.md#snapshots-manifests-and-lineage), [DATA-35](./data-model.md#snapshots-manifests-and-lineage), targets). An import that runs again upserts its rows ([IO-54](./import-export.md#add-and-replace)).

**ING-22 (target).** An ingest that fails for a reason that is not its episode's MUST leave the delivery in the state `failed`, with a code and a reason, and the delivery MUST keep its files. Such a reason is a job that used up its attempts, failed or was cancelled ([JOB-39](./jobs.md#chunks-and-their-failures), [JOB-56](./jobs.md#the-final-chunk), [JOB-59](./jobs.md#cancellation)), or a read back that differs (ING-20). The code is `ingest_failed`, or `ingest_cancelled` for a cancellation ([JOB-63](./jobs.md#cancellation)). `failed` is never final: the recorder starts the ingest again by sending the commit again (ING-16).

_Why:_ a job of the queue can end in `error` or `cancelled` without anything being wrong with the episode. Left `ingesting`, the delivery would wait forever. Made `refused`, a good episode would be set aside. The state must say what happened, and the recorder must be able to recover without a person.

_Today:_ a job that fails reads `error`, and only a person runs it again ([JOB-51](./jobs.md#chunks-and-their-failures)).

**ING-28 (target).** A delivery MUST have one ingest job, and at most one of its attempts MUST run at a time. The recorder's commit on a `failed` delivery and a person's retry of the job ([JOB-51](./jobs.md#chunks-and-their-failures)) MUST both run that same job again. The delivery reads `ingesting` while its job is pending or running. A run of the job whose delivery is not `ingesting`, because it was dropped, refused or stored, or because its incarnation is gone, MUST end at once and write nothing.

_Why:_ two paths start an ingest again, the recorder's and a person's. They must not run two writers of one episode at once, and a retry must not bring back a delivery that was dropped or that ended.

_Today:_ a job of the queue runs again through `POST /jobs/{id}/retry` only ([JOB-51](./jobs.md#chunks-and-their-failures)).

**ING-23 (target).** The ingest of an episode MUST write only that episode. It MUST NOT rewrite a row of another episode, nor queue a job of statistics or of embeddings. It MUST NOT compact a table for each episode: compaction belongs to the maintenance jobs of [DATA-49](./data-model.md#embeddings-statistics-queries-and-lifecycle-hygiene) (target), and until then to the writer's compaction after a number of writes ([JOB-92](./jobs.md#writing-into-a-dataset)).

_Why:_ the cost of storing an episode must be the cost of that episode. A dataset grows by thousands of episodes, and a cost that grows with the dataset stops the collection. Statistics and embeddings are work that a person asks for, not part of storing an episode.

_Today:_ an `add` import compacts every table of the dataset when it finishes (`ImportEngine._finalize`, `src/pixano/datasets/io/engine.py`). That rewrites every row already there, and the old files stay on disk until Lance cleans them up. An import may then queue the jobs of embeddings and statistics ([`jobs.md`](./jobs.md#follow-ups-after-an-import)).

**ING-24 (target).** A delivery MUST be answered `stored` only once its episode is committed, durable and read back as ING-20 says. The answer MUST carry the proof:

- the incarnation, and the snapshot that committed the episode (ING-21);
- for each MP4, its size and its SHA-256 as read back from its stored row, and its frames;
- for each table file, the rows and the value digest as read back from the stored rows, and for a time series its samples;
- for each stream, its rate and its channels as read back.

The proof MUST be made once, from the snapshot that committed the episode, and recorded with the delivery. Every later answer MUST give that same proof, whatever happens to the dataset afterwards.

_Why:_ a recorder deletes its copy on nothing less. It compares each digest with the one it computes from its own copy, and each stream with its manifest, and keeps the copy when one differs. A proof made again later would describe a dataset that people have since edited, not what was delivered.

_Today:_ an import's job reports the number of rows it wrote per table, and nothing that a client could check its data against (`JobRunner._run_import`, `src/pixano/datasets/io/jobs.py`). There are no snapshots ([DATA-34](./data-model.md#snapshots-manifests-and-lineage), target).

### Answers, failures and limits

**ING-25 (target).** Every limit that a recorder can meet MUST be set by the deployment and announced by `GET /ingest`: `max_manifest_bytes`, `max_file_bytes`, `max_files`, `max_episode_bytes`, `max_extra_bytes`, `max_chunk_samples`, `max_file_attempts` and `abandon_after_s`. Each limit MUST be checked as soon as what it bounds is known ([ARCH-39](./overview.md#security)):

- at the open, for what the manifest declares: its own size, its files, their sizes and their total, answered 413 with the code `too_large`;
- at the declaration of a structure, for its size and the syntactic lower bound of its `ingest/1` manifest, which `max_manifest_bytes` bounds, and for the minimum number of files an episode of it requires (`2` plus its cameras and its streams), which `max_files` bounds, answered 413 with the code `too_large` (ING-30);
- at the upload, for a body whose length is not its file's declared size, answered 422 `file_mismatch` before the body is stored (ING-15);
- at the ingest, for what only the tables hold, such as the size of `extra` or the samples of a chunk, refused as `episode_invalid`.

_Why:_ one request must not fill a disk or a memory. A recorder must know the limits before it records, and must learn of a breach as early as the server can tell.

_Today:_ no upload and no request body of the app is bounded ([ARCH-39](./overview.md#security), target).

**ING-26 (target).** Every error MUST be answered as a coded error, `{"detail": {"code", "message"}}` ([API-4](./rest-api.md#every-route)), with the codes that [the routes](#the-routes-ingest1) list. The final refusals MUST be exactly these:

- at the reading of a dataset, `GET /ingest/v1/datasets/{dataset_id}`: `unknown_dataset` and `incarnation_gone`;
- at the open: `unsupported_version`, `unknown_dataset`, `dataset_closed` (for a new delivery only), `incarnation_gone`, `manifest_invalid`, `episode_does_not_fit`, `too_large` and `id_conflict`;
- at the declaration of a structure: `unsupported_version`, `unknown_dataset`, `dataset_closed`, `incarnation_gone`, `structure_invalid`, `structure_fixed` and `too_large`;
- on a delivery: `incarnation_gone`;
- in the state `refused`: `episode_invalid`, `id_conflict` and `file_mismatch`.

A final refusal at the reading of a dataset refuses the collection link for good: its dataset was deleted or replaced, and its key reaches no later incarnation (ING-3, ING-4). The recorder MUST NOT retry it. It MUST tell a person that the dataset needs a new link ([API-99](./rest-api.md#the-datasets)). The deliveries it still holds for the old incarnation are refused by their own requests.

Five codes say what the recorder does next:

- `file_mismatch`, answered 422 to an upload: send the file again, whole;
- `files_missing`: send the files listed;
- `not_receiving`: read the state;
- `unknown_file` and `unknown_delivery`: open the delivery again.

`key_rejected` and `forbidden` refuse the recorder, not its episode. Every other failure is temporary:

- the state `failed`;
- 503 with the code `busy`, and 507 with the code `storage_full`, both with `Retry-After`;
- 409 with the code `dataset_busy` ([API-34](./rest-api.md#resources));
- any other 5xx, and a lost connection.

_Why:_ a recorder must tell a refusal it can never cure from a failure that passes. It sets the episode aside for a person on the first, and tries again on the second, for as long as it takes. A recorder that connects again with a link to a dataset since replaced holds no episode to set aside: without a final refusal there, it would ask forever, and nobody would learn that it needs a new link.

_Today:_ the coded errors of the app are `dataset_busy`, `dataset_replaced` and `id_conflict` ([API-4](./rest-api.md#every-route)).

**ING-27 (target).** A delivery that stays `receiving` or `failed` longer than `abandon_after_s` after its last request MUST be dropped with its files. It is then answered 404 with the code `unknown_delivery`, and the recorder opens it again. A delivery with a commit record (ING-21) MUST NOT be dropped.

_Why:_ an upload that its recorder abandoned must not stay on the server's disk forever. A delivery whose episode is visible is no abandoned upload: dropping it would lose the record of who committed the episode, and the proof the recorder waits for.

_Today:_ an upload session that no import uses is removed only when the server starts ([IO-104](./import-export.md#the-rest-routes), target).

## The episode format (`ingest/1`)

An episode is a manifest and the files it lists. A path is relative, made of `/`-separated parts. No part is empty, `.` or `..`, and no path holds a backslash. The Parquet files may be compressed with any codec that Arrow reads.

### The manifest

```json
{
  "contract": "ingest/1",
  "episode_id": "0193f6a2-7c1e-7d3a-9b2e-5f4c8a1d2e30",
  "robot_type": "viperx",
  "files": [
    {"path": "records.parquet", "kind": "table", "table": "records", "bytes": 5321, "sha256": "…"},
    {"path": "videos.parquet", "kind": "table", "table": "videos", "bytes": 4410, "sha256": "…"},
    {"path": "videos/front.mp4", "kind": "video", "camera": "front", "bytes": 3981244, "sha256": "…"},
    {"path": "videos/wrist.mp4", "kind": "video", "camera": "wrist", "bytes": 4120007, "sha256": "…"},
    {"path": "timeseries/joints.parquet", "kind": "table", "table": "timeseries", "stream": "joints", "bytes": 61523, "sha256": "…"}
  ],
  "cameras": {
    "front": {"width": 640, "height": 480, "fps": 30.0, "codec": "h264", "frames": 900, "first_timestamp_ns": 0},
    "wrist": {"width": 640, "height": 480, "fps": 30.0, "codec": "h264", "frames": 900, "first_timestamp_ns": 20000000}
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

- The manifest does not name the incarnation: the delivery's path does (ING-4).
- `robot_type` names the recorder's kind of robot (ING-29).
- `files` lists every file of the episode once: one `records` table, one `videos` table, one MP4 per camera, and one `timeseries` table per stream. Its order does not matter (ING-6). `sha256` is in lowercase hexadecimal.
- `cameras` declares each camera: its size, its nominal frame rate, its codec as ffprobe names it (`h264`, `hevc` or `av1`), its frames, and `first_timestamp_ns`, the time of its first frame by the clock of the recorder, a whole number of nanoseconds, 0 or more (ING-13). The `videos` table and the MP4s must agree with it.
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

Pixano adds the record's `split` (`default`), `created_at` and `updated_at` in UTC, `status` and `comment`.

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
| `from_timestamp_ns` | `int64` | `0`: the window starts with the episode, at the time 0 of the MP4 (ING-13) |
| `to_timestamp_ns` | `int64` | when its last frame ends in the MP4: the window is `[from, to)` |
| `clock_domain` | `utf8` | `episode_relative` |

Pixano adds `raw_bytes`, the MP4 as it was sent, `duration`, `timestamps_ns`, which is `null` when number ÷ `fps` gives the times ([DATA-76](./data-model.md#schemas-types-timestamps-and-serialization), target), and `preview`, a poster frame ([DATA-24](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media)).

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
| `<channel>` | `list<T>` | one value per sample, `T` being the channel's type in the manifest; one column per channel, in the order of their names' UTF-8 bytes (ING-12) |

The chunks of a stream hold its samples in order, with no gap and no overlap. Their `num_samples` add up to the stream's `samples` in the manifest.

## The value digest

The value digest of a table is a SHA-256 of its values. It does not depend on how a file encoded them, on what wrote it, on the order of its rows, or on the order in which a manifest lists channels. Each side computes it over the columns of the format, in the order that [the episode format](#the-episode-format-ingest1) lists them, the channels of a stream in the order of their names' UTF-8 bytes: the recorder over the table it sends, and Pixano over the rows it stored. The columns that Pixano adds are left out.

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

### Reference values

An implementation is right when it gives these digests. `E` stands for the episode ID `0193f6a2-7c1e-7d3a-9b2e-5f4c8a1d2e30`.

A `records` table of one row:

```text
id E, session_id null, recorder_id "bench-01", operator null, take 3,
task_text "pick up the red cube", task_id null, task_source "operator", task_provider null,
started_at 2026-12-20T10:00:00Z, ended_at 2026-12-20T10:00:30Z, restored false,
interrupted null, extra "{}"
value digest: 03fb9ecc37d9c7fd6ed16011be3df8d204da0d411708f89829eabd3959c1b800
```

The `timeseries` table of a stream `joints` with two channels, `state` and `action`, each a `fixed_size_list<float32>[2]`. The columns are digested in the order `id`, `record_id`, `stream_name`, `chunk_index`, `start_timestamp_ns`, `end_timestamp_ns`, `num_samples`, `clock_domain`, `timestamps_ns`, `action`, `state`, whatever the order of the manifest's channels:

```text
id "E:ts:joints:0", record_id E, stream_name "joints", chunk_index 0,
start 0, end 33333333, num_samples 2, clock_domain "episode_relative",
timestamps_ns [0, 33333333], action [[0.5, -1.25], [0.5, -1.0]], state [[0.0, 1.5], [0.25, 1.5]]
id "E:ts:joints:1", record_id E, stream_name "joints", chunk_index 1,
start 66666667, end 100000000, num_samples 2, clock_domain "episode_relative",
timestamps_ns [66666667, 100000000], action [[0.5, -0.75], [0.5, -0.5]], state [[0.5, 1.5], [0.75, 1.5]]
value digest: aa982522621e834affa8939fa2af6774e55fa412dbc51d10308370bf0e70e67a
```

## The routes (`ingest/1`)

`{path}` below is the delivery's path, `/ingest/v1/datasets/{dataset_id}/incarnations/{dataset_incarnation}/episodes/{episode_id}`.

| Route | Answers |
|---|---|
| `GET /ingest` | 200 `{"versions": {"1": {"contract": "ingest/1", "limits": {…}}}}` |
| `GET /ingest/v1/datasets/{dataset_id}` | 200 `{"dataset_id", "dataset_incarnation", "accepting", "name", "page", "structure"}`. 409 `incarnation_gone`, when the key was made for an earlier incarnation. 404 `unknown_dataset` |
| `PUT /ingest/v1/datasets/{dataset_id}/incarnations/{dataset_incarnation}/structure`, the structure as body | 201 `{"dataset_id", "dataset_incarnation", "structure"}` once it is fixed. 200 the same when this structure is already fixed. 409 `structure_fixed`, `dataset_closed`, `incarnation_gone`. 404 `unknown_dataset`. 422 `structure_invalid`. 413 `too_large` |
| `PUT {path}`, the manifest as body | 201 `receiving` with `missing`. 200 with the current state when this manifest is already held. 409 `id_conflict`, `incarnation_gone`, `dataset_closed` (for a new delivery only). 404 `unknown_dataset`. 400 `episode_does_not_fit`. 422 `manifest_invalid`. 413 `too_large` |
| `PUT {path}/files/{file}`, the file's bytes as body | 201 `receiving` with `missing`. 200 when the file is already held. 422 `file_mismatch`. 404 `unknown_file`, `unknown_delivery`. 409 `not_receiving`, `incarnation_gone` |
| `POST {path}/commit` | 202 `ingesting`. 200 `stored` or `refused`. 409 `files_missing`, `incarnation_gone`. 404 `unknown_delivery` |
| `GET {path}` | 200 with the state. 409 `incarnation_gone`. 404 `unknown_delivery` |

Every route also answers 401 `key_rejected`, 403 `forbidden`, 404 `unsupported_version` under another version, 503 `busy` and 507 `storage_full`.

A structure, as a declaration sends it and the routes of a dataset answer it. It is the manifest's declaration without `frames`, `first_timestamp_ns` and `samples`:

```json
{
  "robot_type": "viperx",
  "cameras": {
    "front": {"width": 640, "height": 480, "fps": 30.0, "codec": "h264"},
    "wrist": {"width": 640, "height": 480, "fps": 30.0, "codec": "h264"}
  },
  "streams": {
    "joints": {
      "nominal_hz": 30.0,
      "channels": {
        "state": {"type": "fixed_size_list<float32>[7]", "names": ["waist", "shoulder", "elbow", "forearm_roll", "wrist_angle", "wrist_rotate", "gripper"], "units": ["rad", "rad", "rad", "rad", "rad", "rad", "rad"], "frame_id": null},
        "action": {"type": "fixed_size_list<float32>[7]", "names": ["waist", "shoulder", "elbow", "forearm_roll", "wrist_angle", "wrist_rotate", "gripper"], "units": ["rad", "rad", "rad", "rad", "rad", "rad", "rad"], "frame_id": null}
      }
    }
  }
}
```

A delivery's states:

```text
open ──► receiving ──commit──► ingesting ──► stored
             │                   │   │
             │                   │   └──► refused (episode_invalid, id_conflict)
             │                   └──► failed ──commit, or a person's retry──► ingesting
             ├── file_mismatch, max_file_attempts times in a row (no interruption counts) ──► refused (file_mismatch)
             └── abandon_after_s, from receiving or failed, without a commit record ──► dropped: unknown_delivery
any state, once its incarnation is gone ──► incarnation_gone
```

The body of a state, as `GET` and every route of a delivery answer it. `missing` lists paths in sorted order:

```json
{"episode_id": "0193f6a2-…", "dataset_incarnation": "c20261220T091244102345Z", "state": "receiving", "missing": ["timeseries/joints.parquet", "videos/wrist.mp4"]}
{"episode_id": "0193f6a2-…", "dataset_incarnation": "…", "state": "ingesting"}
{"episode_id": "0193f6a2-…", "dataset_incarnation": "…", "state": "failed", "failure": {"code": "ingest_failed", "message": "the job used up its attempts: storage unreachable"}}
{"episode_id": "0193f6a2-…", "dataset_incarnation": "…", "state": "stored", "proof": {…}}
{"episode_id": "0193f6a2-…", "dataset_incarnation": "…", "state": "refused", "refusal": {"code": "episode_invalid", "message": "videos/front.mp4 holds 899 frames, the manifest declares 900"}}
```

The proof:

```json
{
  "record_id": "0193f6a2-7c1e-7d3a-9b2e-5f4c8a1d2e30",
  "dataset_incarnation": "c20261220T091244102345Z",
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
  ],
  "streams": {
    "joints": {"nominal_hz": 30.0, "channels": {"action": {…}, "state": {…}}}
  }
}
```

`snapshot` names the committed state of the dataset that holds the episode. It is opaque to a recorder. `streams` holds each stream's rate and channels as read back, each channel as its manifest declares it: the recorder compares them with its manifest.

## The worked request sequence

One recorder, dataset `D` in its incarnation `I1`, and episodes `E1` to `E9`, each like the manifest above: two cameras and one stream, five files. A person made `D` empty, under the name `pick-cube`, to collect episodes ([API-96](./rest-api.md#the-datasets)), and pasted into the recorder the collection link that Pixano made for it, `<address>/collect/D#key=K` ([API-99](./rest-api.md#the-datasets)). Hashes are shortened, and every request goes to `<address>`, an `https` URL, with `Authorization: Bearer K`, until step 12 gives the recorder another link.

**1. Connecting with a collection link, and the structure.** The recorder reads `<address>`, `D` and `K` from the link (ING-31), and needs nothing else.

```text
GET /ingest
→ 200 {"versions": {"1": {"contract": "ingest/1", "limits": {"max_manifest_bytes": 1048576, "max_file_bytes": 4294967296, "max_files": 64, "max_episode_bytes": 17179869184, "max_extra_bytes": 16384, "max_chunk_samples": 10000, "max_file_attempts": 3, "abandon_after_s": 86400}}}}
GET /ingest/v1/datasets/D
→ 200 {"dataset_id": "D", "dataset_incarnation": "I1", "accepting": true, "name": "pick-cube", "page": "/explorer/D", "structure": null}
GET /ingest/v1/datasets/D2                                       (a dataset that K does not reach, whether it exists or not)
→ 403 {"detail": {"code": "forbidden", "message": "this key does not reach dataset D2"}}
PUT /ingest/v1/datasets/D/incarnations/I1/structure              (the structure above)
→ 201 {"dataset_id": "D", "dataset_incarnation": "I1", "structure": {…}}
PUT /ingest/v1/datasets/D/incarnations/I1/structure              (the same structure, after a restart of the recorder)
→ 200 {"dataset_id": "D", "dataset_incarnation": "I1", "structure": {…}}
PUT /ingest/v1/datasets/D/incarnations/I1/structure              (the structure with a third camera, top)
→ 409 {"detail": {"code": "structure_fixed", "message": "camera 'top' is not a camera of the dataset; it has 'front' and 'wrist'"}}
GET /ingest/v1/datasets/D
→ 200 {"dataset_id": "D", "dataset_incarnation": "I1", "accepting": true, "name": "pick-cube", "page": "/explorer/D", "structure": {…}}
```

The recorder shows a person the page of `D` at `<address>/explorer/D` (ING-32).

**2. A first delivery.**

```text
PUT /ingest/v1/datasets/D/incarnations/I1/episodes/E1            (the manifest of E1)
→ 201 {"episode_id": "E1", "dataset_incarnation": "I1", "state": "receiving", "missing": ["records.parquet", "timeseries/joints.parquet", "videos.parquet", "videos/front.mp4", "videos/wrist.mp4"]}
PUT /ingest/v1/datasets/D/incarnations/I1/episodes/E1/files/records.parquet
→ 201 {"episode_id": "E1", "dataset_incarnation": "I1", "state": "receiving", "missing": ["timeseries/joints.parquet", "videos.parquet", "videos/front.mp4", "videos/wrist.mp4"]}
… the four other files, each answered 201, the last with "missing": []
POST /ingest/v1/datasets/D/incarnations/I1/episodes/E1/commit
→ 202 {"episode_id": "E1", "dataset_incarnation": "I1", "state": "ingesting"}
GET /ingest/v1/datasets/D/incarnations/I1/episodes/E1
→ 200 {… "state": "ingesting"}
GET /ingest/v1/datasets/D/incarnations/I1/episodes/E1
→ 200 {… "state": "stored", "proof": {…}}
```

The recorder compares the proof with its copy of `E1`. Each MP4's size and SHA-256, each table's value digest computed from its own files, the frames, the samples and each stream's declaration must agree. They do, so it may delete its copy.

**3. A repeat.** The recorder restarted, and sends `E1` again.

```text
PUT /ingest/v1/datasets/D/incarnations/I1/episodes/E1            (the same manifest)
→ 200 {… "state": "stored", "proof": {…}}    the proof of step 2, as it was; nothing is written
```

**4. The same manifest, written otherwise.** Another serializer writes the manifest of `E1` with its keys and its `files` in another order, `action` before `state` among them.

```text
PUT /ingest/v1/datasets/D/incarnations/I1/episodes/E1            (the same manifest, in another order)
→ 200 {… "state": "stored", "proof": {…}}    the same delivery, the same proof
```

The value digests of its tables do not change either: the channels of a stream are digested in the order of their names, whatever the order of the manifest.

**5. An interrupted upload.**

```text
PUT /ingest/v1/datasets/D/incarnations/I1/episodes/E2            (the manifest of E2)
→ 201 {… "state": "receiving", "missing": [the five files]}
PUT /ingest/v1/datasets/D/incarnations/I1/episodes/E2/files/records.parquet
→ 201 {… "missing": ["timeseries/joints.parquet", "videos.parquet", "videos/front.mp4", "videos/wrist.mp4"]}
PUT /ingest/v1/datasets/D/incarnations/I1/episodes/E2/files/videos/front.mp4
✕ the link drops halfway: no answer; the server keeps nothing of the file, and counts no mismatch (ING-15)
PUT /ingest/v1/datasets/D/incarnations/I1/episodes/E2            (the same manifest, once the link is back)
→ 200 {… "state": "receiving", "missing": ["timeseries/joints.parquet", "videos.parquet", "videos/front.mp4", "videos/wrist.mp4"]}
… the four missing files, each answered 201
```

**6. A commit whose answer is lost.**

```text
POST /ingest/v1/datasets/D/incarnations/I1/episodes/E2/commit
✕ the server started the ingest, but its answer is lost
POST /ingest/v1/datasets/D/incarnations/I1/episodes/E2/commit
→ 202 {… "state": "ingesting"}      or 200 "stored" with its proof, if the ingest has finished
```

**7. An ingest that fails, then succeeds.** `E3` is uploaded whole.

```text
POST /ingest/v1/datasets/D/incarnations/I1/episodes/E3/commit
→ 202 {… "state": "ingesting"}
   the job cannot reach the storage, and uses up its attempts
GET /ingest/v1/datasets/D/incarnations/I1/episodes/E3
→ 200 {… "state": "failed", "failure": {"code": "ingest_failed", "message": "the job used up its attempts: storage unreachable"}}
   the recorder keeps its copy, and waits as it does for any temporary failure
POST /ingest/v1/datasets/D/incarnations/I1/episodes/E3/commit
→ 202 {… "state": "ingesting"}
GET /ingest/v1/datasets/D/incarnations/I1/episodes/E3
→ 200 {… "state": "stored", "proof": {…}}
```

**8. A worker that stops after the dataset commit.** `E4` is uploaded whole.

```text
POST /ingest/v1/datasets/D/incarnations/I1/episodes/E4/commit
→ 202 {… "state": "ingesting"}
   the ingest makes E4 visible in a snapshot S4, with its commit record, and its worker stops before the delivery reads stored
GET /ingest/v1/datasets/D/incarnations/I1/episodes/E4
→ 200 {… "state": "ingesting"}
   the job runs again; it reads the commit record, writes nothing, checks E4 in S4, and makes the proof from S4
GET /ingest/v1/datasets/D/incarnations/I1/episodes/E4
→ 200 {… "state": "stored", "proof": {…}}
```

**9. A reviewer who deletes an episode between its commit and the recovery.** `E5` is uploaded whole.

```text
POST /ingest/v1/datasets/D/incarnations/I1/episodes/E5/commit
→ 202 {… "state": "ingesting"}
   the ingest makes E5 visible in a snapshot S5, with its commit record, and its worker stops
   a reviewer deletes E5 from D
   the job runs again; it reads the commit record, and neither writes E5 again nor looks at what D holds now
GET /ingest/v1/datasets/D/incarnations/I1/episodes/E5
→ 200 {… "state": "stored", "proof": {…}}    the proof made from S5, which was kept for it
```

`D` no longer holds `E5`: that is the reviewer's decision, and the recovery does not undo it. An edit instead of a deletion ends the same way: the proof describes what was committed, not the edit.

**10. Stored values that differ from what was sent.** `E6` is uploaded whole.

```text
POST /ingest/v1/datasets/D/incarnations/I1/episodes/E6/commit
→ 202 {… "state": "ingesting"}
   the ingest writes E6, reads it back, and finds that the value digest of timeseries/joints.parquet differs
   E6 is not made visible, and the job tries again; every attempt reads back the same difference
GET /ingest/v1/datasets/D/incarnations/I1/episodes/E6
→ 200 {… "state": "failed", "failure": {"code": "ingest_failed", "message": "the job used up its attempts: timeseries/joints.parquet does not read back as it was sent"}}
```

The recorder never gets `stored` for `E6`, and keeps its copy. It sends the commit again later, and a person can look at the storage meanwhile.

**11. Refusals at the open.**

```text
PUT /ingest/v1/datasets/D/incarnations/I1/episodes/E7            (a manifest with a camera "top" that D does not have)
→ 400 {"detail": {"code": "episode_does_not_fit", "message": "camera 'top' is not a camera of the dataset; it has 'front' and 'wrist'"}}
PUT /ingest/v1/datasets/D/incarnations/I1/episodes/E2            (another manifest under the ID of E2)
→ 409 {"detail": {"code": "id_conflict", "message": "episode E2 is already held with another manifest"}}
```

Both are final. The recorder keeps `E7` for a person, and the delivery of `E2` is left as it is.

**12. A dataset replaced during a delivery, and a request that arrives late.** It comes last: after it, `D` is in its incarnation `I2`. This step assumes the [open question](#open-questions) on replacing a dataset that collects episodes is resolved so that `I2` still takes episodes and starts with no structure that conflicts with the replacement's records ([IO-17](./import-export.md#analysis-and-the-plan), [IO-53](./import-export.md#add-and-replace), [IO-126](./import-export.md#add-and-replace)); whatever that decision, `incarnation_gone` still ends every request naming `I1`.

```text
PUT /ingest/v1/datasets/D/incarnations/I1/episodes/E8            (the manifest of E8)
→ 201 {… "state": "receiving", "missing": [the five files]}
   a person replaces D with an `overwrite` import: D is now in its incarnation I2
PUT /ingest/v1/datasets/D/incarnations/I1/episodes/E8/files/records.parquet
→ 409 {"detail": {"code": "incarnation_gone", "message": "dataset D was replaced: incarnation I1 is gone"}}
PUT /ingest/v1/datasets/D/incarnations/I1/episodes/E1            (a repeat of E1, stored in I1)
→ 409 {"detail": {"code": "incarnation_gone", "message": "dataset D was replaced: incarnation I1 is gone"}}
GET /ingest/v1/datasets/D                                        (K was made for I1)
→ 409 {"detail": {"code": "incarnation_gone", "message": "dataset D was replaced: incarnation I1 is gone"}}
PUT /ingest/v1/datasets/D/incarnations/I2/episodes/E8            (the manifest of E8, still with K)
→ 403 {"detail": {"code": "forbidden", "message": "this key does not reach this incarnation of dataset D"}}
   a person decides that E8 belongs in I2, makes a new link to D, <address>/collect/D#key=K2, and pastes it into the recorder
PUT /ingest/v1/datasets/D/incarnations/I2/episodes/E8            (the manifest of E8, with K2)
→ 201 {… "dataset_incarnation": "I2", "state": "receiving", "missing": [the five files]}
   I2 had no structure (under the assumption above): this open declared the structure of E8's manifest (ING-30)
POST /ingest/v1/datasets/D/incarnations/I1/episodes/E8/commit     (a commit of the first delivery, sent with K and delayed on the network)
→ 409 {"detail": {"code": "incarnation_gone", "message": "dataset D was replaced: incarnation I1 is gone"}}
GET /ingest/v1/datasets/D/incarnations/I2/episodes/E8            (with K2)
→ 200 {… "dataset_incarnation": "I2", "state": "receiving", "missing": [the five files]}    the delivery into I2 is untouched
```

`incarnation_gone` is final for the deliveries into `I1`, and, at the reading of `D`, for the link that carries `K`: the recorder does not ask again with it, and tells a person that `D` needs a new link (ING-26). The recorder sets `E8` aside for a person, and never gets the proof of `I1` for an episode that `I2` does not hold. The late commit names `I1` in its path, so it cannot reach the delivery of `E8` into `I2`. Nor can the old link: `K` reaches `I1` alone, and only a person's new link lets the recorder deliver into `I2` (ING-3).

**13. A dataset closed, then opened again.** The delivery of `E8` into `I2` is still `receiving` when a person closes `D` ([API-97](./rest-api.md#the-datasets)). Every request carries `K2`.

```text
   a person closes D
GET /ingest/v1/datasets/D
→ 200 {"dataset_id": "D", "dataset_incarnation": "I2", "accepting": false, "name": "pick-cube", "page": "/explorer/D", "structure": {…}}
PUT /ingest/v1/datasets/D/incarnations/I2/episodes/E9            (the manifest of E9)
→ 409 {"detail": {"code": "dataset_closed", "message": "dataset D takes no episodes"}}
PUT /ingest/v1/datasets/D/incarnations/I2/structure              (the structure of E8)
→ 409 {"detail": {"code": "dataset_closed", "message": "dataset D takes no episodes"}}
PUT /ingest/v1/datasets/D/incarnations/I2/episodes/E8            (a retry of E8's open, lost before the close)
→ 200 {… "dataset_incarnation": "I2", "state": "receiving", "missing": [the five files]}    opened before the close, E8 keeps its idempotent retry, and K2 still holds (ING-3, ING-6, ING-33)
PUT /ingest/v1/datasets/D/incarnations/I2/episodes/E8/files/records.parquet
→ 201 {… "dataset_incarnation": "I2", "state": "receiving", "missing": ["timeseries/joints.parquet", "videos.parquet", "videos/front.mp4", "videos/wrist.mp4"]}    opened before the close, E8 goes on
… the four other files, commit, and the ingest finishes while D is still closed
PUT /ingest/v1/datasets/D/incarnations/I2/episodes/E8            (a repeat of E8, now stored)
→ 200 {… "dataset_incarnation": "I2", "state": "stored", "proof": {…}}    retrieves the stored proof (ING-7, ING-33)
   a person opens D again
GET /ingest/v1/datasets/D
→ 200 {"dataset_id": "D", "dataset_incarnation": "I2", "accepting": true, "name": "pick-cube", "page": "/explorer/D", "structure": {…}}    the same incarnation, the same structure, and K2 still holds
```

`dataset_closed` is final for `E9`: the recorder sets it aside for a person, who may deliver it once `D` is open again.

## Open questions

- **Recorder keys.** How a key is stored, checked and audited, whether it also expires, who may make a collection link, and by which route and screen a person sees and revokes the links of a dataset (ING-3, [API-99](./rest-api.md#the-datasets)). The revocation is to be settled before the first link is made: ING-3 allows no link without it. Whether a key reaches routes besides those of ingest. What a deployment without PostgreSQL does.
- **Datasets that an import filled.** Such a dataset cannot be opened for collection, since its records hold no structure (ING-29, [API-97](./rest-api.md#the-datasets)). Proposal: once [DATA-23](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media) and [DATA-26](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media) (targets) store its videos and its streams as `ingest/1` delivers them, an import of a source of episodes records the dataset's structure, which opening the dataset then keeps. From a LeRobot v3 source, it would take `robot_type` from `meta/info.json`, each camera's `width`, `height`, `fps` and `codec` from its video feature, each stream's `nominal_hz` from the source's `fps` and its `names` from its feature, and from the import spec the `units` and `frame_id` that the source does not give, as it takes pixel values there ([IO-144](./import-export.md#the-import-spec), target). Whether an `overwrite` or `add` import may run on a dataset that collects episodes (including while it is closed, ING-33), and if so: for `overwrite`, what its new incarnation may hold and whether it still takes episodes, since [IO-17](./import-export.md#analysis-and-the-plan) requires records in the replacement, [IO-53](./import-export.md#add-and-replace) replaces a dataset whole, and a new incarnation starts with no structure (ING-29); for `add`, how it enforces `robot_type`, camera sizes/rates/codecs, and stream metadata, since [IO-126](./import-export.md#add-and-replace) compares only views, attributes, and pixel values.
- **Who creates the `videos` and `timeseries` tables of a collecting dataset.** [DATA-54](./data-model.md#core-data-model-canonical-tables-and-pure-schemas) (target) excludes view and time-series tables from automatic creation, and [JOB-162](./jobs.md#writing-into-a-dataset) (target) forbids an ingest job from creating missing canonical tables. A collecting dataset starts with no structure ([API-96](./rest-api.md#the-datasets)), so its stream schemas are unknown until the first declaration. Who creates those tables and declares them when the structure becomes fixed — through `PUT .../structure` or through the open of the first delivery (ING-30) — is undecided, and interacts with the Lance layout of chunked time series below.
- **The Lance layout of chunked time series.** Whether the streams of a dataset share one `timeseries` table with nullable channel columns, or are laid out otherwise (ING-12, [DATA-26](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media)).
- **Where an open delivery waits.** Where its files are kept until the ingest, and where the state, the commit records and the proofs of the deliveries live, until [ARCH-5](./overview.md#control-plane) (target) puts them in PostgreSQL.
- **A committed delivery that never reaches `stored`.** A delivery with a commit record is never dropped (ING-27), and its snapshot is kept (ING-21). What a person does with one whose read back keeps failing, and when its snapshot may be released.
- **How long a proof is kept.** A repeat is answered with the proof of its delivery (ING-7), so the proof outlives the delivery's files. How long it is kept, and what a repeat is answered once it is gone.
- **How long a version is served.** When a server may stop serving a version it announced, and how its recorders learn it in time (ING-2).

## Decision log

- 2026-12-20: first version, `ingest/1`: binary HTTP through the API, file by file. An episode is shaped as Pixano stores it, one Parquet per table and one MP4 per camera, and its ID is chosen by the recorder. Every request on a delivery names its dataset's incarnation. Uploads resume by whole files. A failed ingest can be started again, and a committed one finishes from its commit record. `stored` is answered only once the episode reads back as it was sent, with a proof made of digests that the recorder checks ([#923](https://github.com/pixano/pixano/pull/923)).
- 2026-12-22: datasets that collect episodes. A person makes one empty ([API-96](./rest-api.md#the-datasets)), or opens one that exists for collection: a structure once declared is kept, even before the first record, one that holds no record and had none declared starts with none, and one that an import filled is refused until its structure can be read ([API-97](./rest-api.md#the-datasets), ING-29). The person connects a recorder to it with a collection link that Pixano makes and shows once, `<address>/collect/<dataset_id>#key=<key>`, whose key reaches that dataset alone, in the incarnation it had when the link was made, travels in the link's fragment, goes over HTTPS except to a loopback address, and can be revoked ([API-99](./rest-api.md#the-datasets), ING-3, ING-31; [ARCH-42](./overview.md#security) amended). The recorder reads the dataset's incarnation, name, page and structure from its route (ING-4, ING-32), and no route lists datasets. The first declaration of an incarnation's structure fixes it, checking `max_files`, that the syntactic lower bound of its manifest fits in `max_manifest_bytes` (`1414` bytes for the worked example), and representable `int32` camera dimensions and finite positive rates up front, and an open declares it when no recorder did (ING-25, ING-29, ING-30). The manifest names the kind of robot, and an episode fits when its structure is its incarnation's (ING-9, ING-19). A closed dataset refuses declarations and new deliveries, revokes no key, and lets deliveries opened before the close retry, finish and retrieve stored proofs (ING-26, ING-33). A link whose dataset was deleted or replaced is refused for good at the reading of the dataset (ING-26). Who creates `videos` and `timeseries` when a structure is fixed, how the structure of a dataset that an import filled is read, and how `overwrite` and `add` imports interact with a collecting dataset (`IO-17`, `IO-53`, `IO-126`), stay open questions. `ingest/1` changes in place, since no server serves it yet (ING-2) ([#924](https://github.com/pixano/pixano/pull/924)).
- 2026-12-22: a dataset that an import made cannot be opened for collection, even while it holds no record yet, since such a dataset is now in the library before its records are ([DATA-69](./data-model.md#snapshots-manifests-and-lineage), target; ING-29 amended, with [API-97](./rest-api.md#the-datasets)) ([#926](https://github.com/pixano/pixano/pull/926)).
- 2026-12-23: the structure of a dataset, and whether it takes episodes, are kept in the catalogue, which alone describes a live dataset ([DATA-33](./data-model.md#storage-roots-platform-and-catalogue), target; ING-29 amended). The open question on it is closed ([#931](https://github.com/pixano/pixano/pull/931)).
- 2026-12-27: decided by @jrabary: the times of a camera's images are those of its MP4 (ING-13 amended). The open question on frame identity is closed: an image of a stored video is named by its view and its time ([DATA-73](./data-model.md#schemas-types-timestamps-and-serialization), [DATA-74](./data-model.md#schemas-types-timestamps-and-serialization), [DATA-75](./data-model.md#annotations-provenance-and-review) and [DATA-76](./data-model.md#schemas-types-timestamps-and-serialization), targets). Proposed here, for @jrabary to approve: the time 0 of each MP4 is the start of the episode, so `from_timestamp_ns` is 0, where it said when the first frame starts, and a camera that starts late keeps its delay; the recorder gives the time of the first frame by its own clock too, in the manifest, `first_timestamp_ns`, and an MP4 that lost the delay is refused (ING-9, ING-13, ING-20, ING-29 and ING-30 amended). `ingest/1` changes in place, since no server serves it yet (ING-2) ([#939](https://github.com/pixano/pixano/pull/939)).
