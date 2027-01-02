# Legacy app

**Status:** Draft
**Owner:** @vmulet-benzo
**Last agreed change:** 2027-01-02
**Covers:** `ui/apps/pixano/`

## Purpose and concepts

The legacy app is the web interface that `pixano-api` serves ([ARCH-52](./overview.md#repository-packages-and-frontend)). It is a SvelteKit app. People use it to import datasets, to explore them, to annotate them, and to review what models proposed. It stays until a desktop application can replace it. It shares no code with the new UI (`ui/apps/web`), which leaves the repository ([ARCH-53](./overview.md#repository-packages-and-frontend)). When the server runs with `ACTIVATE_UI_V1_0=true`, its header holds a button that switches to the new UI (UI-75). ARCH-53 removes both.

The app has three screens:

- The **Library** lists the datasets. It makes an empty dataset, offers how to fill it, and prepares one to receive episodes from recorders (UI-110). It holds the **import wizard**. The **import tray** shows on every screen.
- The **Explorer** lists the records of one dataset, in a table or a gallery. It holds the filters, the statistics columns, the **Overview**, the semantic search, the **Jobs panel**, and the entry to the review.
- The **Workspace** shows one record, in the workspace its dataset names: image, video, visual Q&A or image–text entity linking (UI-74). A dataset whose workspace is `3d` opens a point cloud workspace that shows only a placeholder (see Open questions).

What this spec does not cover:

- The routes the app calls, what they answer, and the review rules the server applies to what the app sends. That is [`rest-api.md`](./rest-api.md) (`API`).
- The import engine, the plan of an import, and when an import queues its follow-ups. That is [`import-export.md`](./import-export.md) (`IO`).
- The job kinds, their parameters and the markers their parameter schemas carry. That is [`jobs.md`](./jobs.md) (`JOB`).
- What the rows of a dataset hold, and the values `review_status` takes. That is [`data-model.md`](./data-model.md) (`DATA`).

What `docs/specs/backend-processing.md` says of the legacy app (the review of the legacy interface, the import form, the overview and the explorer's statistics) was a source of this spec, which replaces it for `ui/apps/pixano/`.

This spec obeys every rule of [`overview.md`](./overview.md) ([ARCH-1](./overview.md#between-the-specs)). Several of them are targets that the app does not meet yet. Every deployment is to run a production database and a worker, with no mode without them ([ARCH-2](./overview.md#topology-and-deployment)), while the app offers what runs without a queue and a worker, such as the semantic search's own computation of embeddings. Every long operation is to be a job of the queue ([ARCH-23](./overview.md#execution-plane)), while that computation runs in a thread of the app (`POST /datasets/{id}/embeddings/compute`), and the SAM 2 video tracking goes through the inference's own registry of jobs (`/inference/video_mask_generation/jobs`, `ui/apps/pixano/src/lib/api/inferenceApi.ts`). Registering a provider is not to be an open route ([ARCH-31](./overview.md#inference-plane)), while the connection dialog calls `POST /inference/connect`. Every route is to authenticate its caller with a token in a header ([ARCH-35](./overview.md#security)), and a media route that an `<img>` or a `<video>` reads is to take a signed token ([ARCH-36](./overview.md#security)), while the app reads media by URLs of the same origin, with no token. A filter that comes from a caller is not to be pasted into SQL ([ARCH-40](./overview.md#security)), while the Explorer passes a raw `where` from its route to the routes (`ui/apps/pixano/src/lib/api/records.ts`, `ui/apps/pixano/src/lib/utils/routes.ts`). The repository is to hold one frontend ([ARCH-53](./overview.md#repository-packages-and-frontend)), while the header switches to the new UI. No feature is to depend on a path of the server's machine or on a cookie of the same origin ([ARCH-54](./overview.md#repository-packages-and-frontend)), while the import wizard takes as its source the server path that an upload session answers (`ui/apps/pixano/src/lib/api/uploadClient.ts`), and the switch to the new UI writes the cookie `pixano_ui_version` (`ui/apps/pixano/src/lib/utils/uiVersion.ts`). This spec describes the code as it is, and decides nothing against them ([SPEC-14](../README.md#rules)). Where one of its rules rests on a mechanism that one of these targets replaces, the rule says until when it holds, or the mechanism is written in its Why.

The words this spec uses:

- A **model row** is an entity annotation that a model produced (`source_type = "model"`). Its **review status** is `pending` or `accepted`. A model row stored with no status reads as `pending`. Rejecting a model row deletes it ([DATA-14](./data-model.md#annotations-provenance-and-review)). An entity carries no source and no review status.
- A **person's row** is any row that no model produced. It has nothing to review.
- **Review mode** is a mode of the Workspace that brings the model rows still to review forward, one at a time, from record to record.
- The **review queue** is the server's answer to "which record holds a model row still to review next" (`GET /datasets/{id}/review/next`).
- A **statistic** is a value computed for each record, or each entity, of a dataset, such as how many boxes a record holds. It lives in a column of the dataset's statistics tables ([DATA-45](./data-model.md#embeddings-statistics-queries-and-lifecycle-hygiene)). The **default statistics** are a few statistics computed for every dataset they apply to, by a job an import queues.
- A **value image** is a still image, or a frame of a video, whose pixels are numbers to read, not colors to show. Any other is an **ordinary image**. [`data-model.md`](./data-model.md#purpose-and-concepts) defines both, with the **pixel values** that a view declares, the pixels that **hold no value** and the **valid values**. The **range** of a value image is the minimum and the maximum between which the app spreads the colors of its **palette**, from the first to the last.
- The **Overview** is a view of the Explorer. It shows a card for each thing measured: a histogram of numbers, or the count of each value.
- A **follow-up** is a job that an import queues once its data is in: the embeddings job, the statistics job.
- The **tracking job** is the worker's job kind `tracking`. It follows an entity from a frame of a video to the video's end, and proposes its mask, its box, or both, on each later frame, pending review.

## Rules

### Library

**UI-79 (target).** Each kind of annotation that the Library's card of a dataset counts MUST be a kind the dataset holds rows of: the card MUST NOT show a kind it holds no row of, as a count of 0 or otherwise.

_Why:_ every dataset is to hold, empty until something fills it, the table of every annotation family, created with the dataset ([DATA-54](./data-model.md#core-data-model-canonical-tables-and-pure-schemas), target). A table's presence then no longer says that the dataset holds such annotations: the card of a dataset of 39 masks is to read "masks 39", not "text_spans 0". The card takes its counts from `GET /datasets/{id}/stats` ([API-13](./rest-api.md#the-datasets)). How many of those kinds the card has room for is its layout, which the rule leaves open: today two.

_Today:_ the card shows the first two annotation tables that `/stats` answers, whatever their count (`DatasetPreviewCard.svelte`, `ui/apps/pixano/src/components/dataset/`), and `/stats` counts every table the dataset declares, 0 for an empty one (`get_dataset_stats`, `src/pixano/api/routers/datasets.py`). A dataset whose import declared slots it wrote no row of shows their tables with 0, so an empty kind can take the place of one it holds.

**UI-110 (target).** The Library MUST offer "New dataset". It MUST ask what the dataset holds, images or episodes, then its name, and MUST require nothing else. The person MAY add a description, and declare attributes of its objects ([DATA-80](./data-model.md#core-data-model-canonical-tables-and-pure-schemas), target). The app MUST then create the dataset ([API-96](./rest-api.md#the-datasets), target) and open it, empty.

A dataset that holds no record, and that no import is filling (UI-111, target), MUST say that it is empty and offer how to fill it. A dataset of images MUST offer existing images, and nothing else: an `add` import ([IO-53](./import-export.md#add-and-replace), target) into that dataset, in the two steps of UI-1. The app MUST keep the ID of the dataset that the person chose, and compare it with the one that the plan carries ([IO-150](./import-export.md#analysis-and-the-plan), target). When they differ, or when the plan carries none, it MUST NOT offer to import, and MUST say that the dataset is no longer in the library, even if another one has its name. It MUST still offer existing images once the dataset holds some. A dataset of episodes MUST offer "Prepare to receive data". Neither making a dataset nor filling it MUST ask for a kind of annotation or for a tool ([IO-151](./import-export.md#the-import-spec), target).

The card of each dataset, but one of images, MUST offer "Prepare to receive data" too. When the app's own address is not one that a collection link may hold, such as an `http` address of another machine ([ING-31](./episode-ingest.md#datasets-that-collect-episodes)), that action MUST change nothing, make no link, and say that Pixano must be reached over HTTPS. Otherwise it MUST open the dataset for collection ([API-97](./rest-api.md#the-datasets)), then make a collection link ([API-99](./rest-api.md#the-datasets)), and show it in a panel, with a button that copies it. The panel MUST show the whole link, the app's address in front of what the route answered ([ING-31](./episode-ingest.md#datasets-that-collect-episodes)), and MUST say that the link holds a key, that it is shown this once, and that preparing the dataset again makes another link. It MUST show the link as text to copy, never as a hyperlink, and the app MUST NOT navigate to it. A refusal, such as `name_taken` or `structure_unknown`, MUST be shown with its message, and no dataset or link made. At `/collect/{id}`, the app MUST show a page that says that a collection link is meant for a recorder, and MUST NOT show the key that the link carries. The key MUST NOT stay in the address bar or in the history of the tab, and the page MUST say that the browser may have kept the link in its own history, and that the link is to be revoked and replaced by another.

_Why:_ a person starts from their project: they name it, say what it holds, and see it at once in the Library. How to fill it is a second choice, that an empty dataset has to show, or it reads as a failure. An import finds its dataset by its name ([IO-147](./import-export.md#add-and-replace), target): if someone deletes the dataset and gives its name to another before the analysis, the plan is right about the wrong dataset, and only the app knows which one the person chose. Which annotations they will draw is no question to ask: every dataset takes them all ([DATA-54](./data-model.md#core-data-model-canonical-tables-and-pure-schemas), target). A person prepares a dataset where they find it, then gives the bench one thing to paste. A key that is shown once, and said to be one, is copied, not left on a screen; a lost link is replaced by another. A link opened in a browser by mistake must land on a page that explains it, without displaying its key. No page can surely erase what the browser wrote in its history, so the person must learn that the key is to be replaced. An app reached in clear over a network would receive the key in clear, before any recorder sends it.

_Today:_ the Library creates a dataset only through an import, and no route makes a link (`ui/apps/pixano/src/components/library/`). `/collect/{id}` is redirected to `/#/collect/{id}`, which the app does not know ([API-9](./rest-api.md#every-route)).

### Import

**UI-1.** The import wizard MUST have two steps, Setup then Review, and MUST hand the import to a job that runs in the background. It MUST NOT have a progress step or a done step of its own.

_Why:_ an import is a job of the server, recorded in the job store that the command line shares. The wizard only describes the import and starts it.

**UI-2.** Each way to Review MUST analyse the source again and show the plan of that analysis. Going back to Setup MUST keep the source, the options and the schema settings, and the task summary's Change link MUST NOT reset the setup.

_Why:_ the plan shown is the analysis of the setup as it is now: a plan made before an edit of the setup describes another import. Today the Change link moves the focus to the task cards.

**UI-3.** Start import MUST hand the job to the import tray and close the wizard. When the start request fails, the wizard MUST keep Review and its plan, show the error, and let the person try again.

_Why:_ once the job is accepted, the tray follows it. A start refused for a passing reason leaves nothing to follow, and the plan it would run is still valid. A plan expires 24 hours after its analysis (`JobStore.save_plan`, `src/pixano/datasets/io/jobs.py`), and the server then refuses the start with a 409 that asks for a new analysis: the wizard shows that error on Review, and going back to Setup, then to Review, analyses again. The follow-up notes of 0.9 list a re-analysis of expired plans.

**UI-4.** The import tray, outside the wizard, MUST show each import's progress, its end and its errors, and MUST offer its cancellation. A completed import MUST refresh the Library.

_Why:_ an import runs for minutes, and the person keeps working while it runs, on any screen. Today the tray counts an interrupted import among the ended ones: it shows it as failed and stops following it, while the server can resume it (`isTerminalJob`, `jobStateLabel`, `ui/apps/pixano/src/components/library/import-wizard/wizardUtils.ts`; see Open questions).

**UI-5 (target).** After a page refresh, the import tray MUST restore the active and recent imports from the server, with their progress, their cancellation and the refresh of the Library at their end.

_Why:_ the imports go on on the server when the page is refreshed. A tray that forgets them leaves the person with no way to follow or cancel them.

_Today:_ the tray keeps its jobs in the memory of the browser, and a refresh empties it (`ui/apps/pixano/src/lib/stores/importJobsStore.svelte.ts`).

**UI-111 (target).** The Library MUST show a dataset as soon as it is created, even with no record, and while an import still adds to it ([DATA-69](./data-model.md#snapshots-manifests-and-lineage), target), with the number of records that it holds at that moment and a sign that an import is running. A dataset that is open MUST show each new record once it is committed, without a reload of the page. A person MUST be able to open and annotate each of these records at once, and those that the dataset held before the import too. What arrives, and the end of the import, MUST NOT interrupt the work of a person or move them away from it. The import tray MUST say how many records an import left out because the dataset already holds them, and how many because they were deleted from it ([IO-54](./import-export.md#add-and-replace), target).

_Why:_ a large import runs for hours, and its first record is ready within seconds. The person who checks that the import is right, or who starts to annotate, must not wait for the last one, and one who adds a second folder goes on with the first. A folder of 100 images that brings 60 of them looks like a failure when nothing says why.

_Today:_ the Library shows the dataset of an import once the import is done, when the import tray refreshes it (UI-4), since the server shows nothing of it before ([IO-56](./import-export.md#atomicity-rollback-and-resume)). While an import adds to a dataset that exists, every save into that dataset is refused ([IO-55](./import-export.md#add-and-replace), target).

**UI-6.** The annotation tools of Setup, which an import that fills a dataset does not ask for (UI-110, target), MUST include the slots a task cannot work without: `tracklet` for video and LeRobot, `message` for visual Q&A, `text_span` for image–text entity linking. These slots MUST show as "Included" labels, not as disabled choices.

_Why:_ a slot that the import's schema declares gives that kind's rows their class and has the import read them from the source: a JSONL import refuses a kind its schema does not declare, and derives a video's tracklets only when it declares `tracklet` (the import and export spec; `PixanoJsonlImporter`, `src/pixano/datasets/io/formats/pixano_jsonl/importer.py`). A disabled choice reads as something the person could turn on. Today the tools offered besides the slots are bounding boxes and masks for every task, and polygons and lines for the image and video tasks only (`ANNOTATION_CHOICES`, `ui/apps/pixano/src/components/library/import-wizard/rawSchema.ts`; see Open questions).

**UI-7.** The annotation tools of Setup MUST NOT filter annotation types out of a schema that the source brings.

_Why:_ these controls set up new annotation work. They do not change what the import supports.

**UI-8.** For a LeRobot import, Setup MUST refuse the record attributes that the import and export spec refuses in a LeRobot schema: one that is required, and one named like a field that the source or Pixano provides (`episode_index`, `tasks`, `length`, and the record's own fields). It MUST let an entity attribute be required.

_Why:_ the person learns it on the form rather than from an analysis that fails. Why the import refuses them is the import and export spec's.

**UI-9.** Review MUST offer the choice of the embeddings follow-up, with the models to choose from, where a job queue is configured and the plan holds still images, and the choice of the statistics follow-up where a job queue is configured, the embeddings offer before the statistics one.

_Why:_ without a queue, or without a still image to embed, there is no job to choose. Today the embeddings offer comes right after the dataset summary, and the statistics one below it.

**UI-60.** Each follow-up offer MUST be read again from the server on each way to Review.

_Why:_ what the server can run may change between two visits.

**UI-61.** Each follow-up offer MUST start checked where its job can run and the deployment's default is on, and MUST be disabled, with the server's reason shown, where its job cannot run.

_Why:_ the deployment, not the app, sets the default. A person who cannot choose a job must learn why.

**UI-10 (target).** Once Review showed a follow-up offer whose job could run, it MUST send that offer's choice as it stands, checked or not, on that visit and on the later ones. While it has shown that offer only disabled, or not at all, it MUST send nothing for it, and the server's default applies, except `compute_embeddings: false` for a plan without still images.

_Why:_ the deployment sets the default. A choice shown to the person, and left as it is, is theirs. The server keeps a follow-up the request asked for whatever the queue says, and reports its refusal, while a follow-up nobody asked for takes the default only where its job can run (`src/pixano/api/routers/data_io.py`). Review never shows the embeddings offer for a plan without still images, and the `false` it sends then changes nothing: the default does not apply to such a plan (`offersEmbeddingsChoice`, `embeddingsRequest`, `ui/apps/pixano/src/components/library/import-wizard/wizardUtils.ts`).

_Today:_ the wizard counts an offer as shown once it has read it available, from the moment it opens and before Review is ever shown, and keeps that choice whatever a later read says (`initialEmbeddingsChoice`, `nextEmbeddingsChoice`, `nextStatisticsChoice`, `wizardUtils.ts`). An offer read available when the wizard opens, and unavailable on the way to Review, shows disabled with the server's reason, and Start import still sends its choice, so the server can report a refusal the person never chose.

**UI-11.** Once an import is done, the import tray MUST say what became of each follow-up. A follow-up that was not needed MUST NOT read as a refusal.

_Why:_ a dataset with nothing to count needs no statistics job. That is not a failure. Today the tray writes it in its plain color.

**UI-109 (target).** Review MUST show, with each view of the plan, the pixel values that the view declares ([IO-144](./import-export.md#the-import-spec), target).

_Why:_ they do not change once the dataset is made ([DATA-62](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target): Review is where the person can still see a wrong unit, or a range given in meters for numbers in millimeters.

_Today:_ Review shows the name and the kind of each view (`ui/apps/pixano/src/components/library/import-wizard/ReviewStep.svelte`).

**UI-112 (target).** What the person clicks decides what an import does: adding images to a dataset MUST add to it, and any other import MUST make a new dataset, unless the person writes `add` in the Advanced JSON. A `dataset.yaml` in the folder MUST NOT change that. The wizard MUST NOT offer to replace a dataset, and MUST refuse an Advanced JSON that asks for `overwrite` ([IO-53](./import-export.md#add-and-replace), target).

_Why:_ a person who makes a new dataset must not find their images in another one because of a file that came with the folder, and no import replaces a dataset (IO-53).

_Today:_ the wizard sends no mode for a new dataset, and the one of the `dataset.yaml` wins (`mergeSpec`, `ui/apps/pixano/src/components/library/import-wizard/wizardUtils.ts`). It offers an "Overwrite existing dataset" box (`SourceStep.svelte`, in the same folder), and sends the `overwrite` of an Advanced JSON as it is (`parseAdvancedSpec`, `wizardUtils.ts`): the server then replaces the dataset of that name.

**UI-76.** The import wizard MUST delete the upload session it opened when the source is replaced, when the format or the task changes, and when the upload fails or is stopped.

_Why:_ a session holds a copy of the folder on the server, and one that no import will read only takes space (`resetSource`, `ui/apps/pixano/src/components/library/import-wizard/SourceStep.svelte`; `uploadFolder`, `ui/apps/pixano/src/lib/api/uploadClient.ts`). Closing the wizard during the upload stops it.

### Explorer: statistics columns

**UI-12.** The Explorer's table MUST show each statistic computed per record as a column, named by its label and its unit. The column MUST sort and filter like any other, and MUST be offered in the Sort menu and in the filter editor.

_Why:_ statistics are computed to sort and filter the records on. The server lists them beside the records' own columns ([API-56](./rest-api.md#the-records-list-and-the-explorer)).

**UI-13.** A statistic's value MUST be shown rounded for reading, and as a dash where a record has no value.

_Why:_ a record can have no value: a record without boxes has no mean box area. Today a value from one up shows at most two decimals, and a value below one three significant digits (`ui/apps/pixano/src/lib/statistics/format.ts`).

**UI-14.** When a page of records carries a statistic that the Explorer's columns do not describe, the Explorer MUST read its columns again.

_Why:_ the statistic was computed after the columns were read.

**UI-15.** A statistic computed per entity MUST NOT be a column of the Explorer. The Overview shows it.

_Why:_ the Explorer lists records, not entities.

**UI-16.** The legacy app MUST NOT let a person compose a statistic.

_Why:_ the statistics a person composes come later, with a dashboard of their own.

**UI-17.** Removed on 2026-12-06 ([#887](https://github.com/pixano/pixano/pull/887)): taken from the open PR #859, built on #858, whose code is not on main; the rule comes with those pull requests' own spec PR.

### Explorer: Overview

**UI-18.** The Overview MUST list the default statistics that are not computed yet. Where their job can run, it MUST offer to read the overview again.

_Why:_ the import queued that job, and its values arrive when it ends. The overview names them ([API-73](./rest-api.md#the-overview)).

**UI-19.** A click on a bar, or a value, of a card that names an Explorer column ([API-71](./rest-api.md#the-overview)) MUST put the filters that keep its records in place of that column's filters, within the limits of an explorer's request ([API-60](./rest-api.md#the-records-list-and-the-explorer)): a click past them MUST be refused, and say why. A second click MUST drop them. A click on the values a card counts together, or on a value longer than a filter takes, MUST filter nothing.

_Why:_ the Overview is a way to filter the Explorer, as in Know Your Data. The values counted together, and a value too long, have no filter that keeps their records (`filtersForValue`, `ui/apps/pixano/src/lib/utils/overview.ts`).

**UI-20.** On a card of a filtered column, the bars that the filters keep MUST stand out, and the other bars MUST stay shown.

_Why:_ the bar clicked stays among the others, not alone. The server counts such a card over what the other filters keep, and says how many records of each bar its own filters keep ([API-68](./rest-api.md#the-overview)).

**UI-21.** When the cards compare the splits, each split MUST be drawn as the share of its own values that each bar holds. A bar MUST be outlined where the shares of two splits differ markedly, or, on a card of values, where one split holds a value and another does not. The card of the splits MUST NOT be compared by split: each split is the whole of its own bar.

_Why:_ splits of any size can then be compared. The server counts each card's values per split, with what each split's share is counted out of ([API-72](./rest-api.md#the-overview)). Today a gap of a tenth or more between two splits' shares is outlined (`NOTABLE_SPLIT_GAP`, `ui/apps/pixano/src/lib/utils/overview.ts`).

**UI-22.** A card of a statistic MUST say when the statistic was computed.

_Why:_ the annotations edited since then are not counted in it.

### Explorer: semantic search

**UI-23.** Where a worker declared the embeddings job, the semantic search MUST NOT offer its own computation of embeddings, except to start again from nothing (UI-25). Each of its other controls MUST point to the Jobs panel instead.

_Why:_ the search's own computation embeds one image per record. On a record of several images, a model's embeddings never become complete. The job embeds every image. That own computation runs in the app, which [ARCH-23](./overview.md#execution-plane) moves to the queue.

**UI-24.** Where it offers its own computation, except to start again from nothing (UI-25), the semantic search MUST compute the model that the Explorer searches, with the weights its embeddings were computed with, and MUST refuse otherwise. It MUST say that a dataset with several images per record needs the embeddings job.

_Why:_ vectors computed by another model, or other weights, would land in the table of the model searched. Today, on a dataset without embeddings, it computes the first model the inference serves.

**UI-25.** Until [ARCH-23](./overview.md#execution-plane) (target) moves the computation of embeddings to the queue, or [DATA-43](./data-model.md#embeddings-statistics-queries-and-lifecycle-hygiene) (target) declares the embedding spaces in the catalogue, whichever comes first, on a dataset whose description of embeddings cannot be read entirely, the semantic search MUST offer to start again from nothing, with or without a worker, after a confirmation that every model's embeddings will be deleted.

_Why:_ the worker refuses every embeddings job on such a dataset, and that description, a file, can only be rewritten by deleting every model's embeddings ([DATA-43](./data-model.md#embeddings-statistics-queries-and-lifecycle-hygiene)). Today the only way out is the app's forced computation ([API-85](./rest-api.md#embeddings-and-semantic-search), [API-87](./rest-api.md#embeddings-and-semantic-search)), which deletes every model's embeddings, then computes one model's again in a thread of the app: the model searched if the inference serves it, else the first it serves, whatever the weights, since no earlier space is left for other vectors to land in (`modelToCompute`, `ui/apps/pixano/src/lib/utils/embeddingSpaces.ts`).

**UI-77.** When a semantic search fails, the Explorer MUST show the records unranked, under the same filters, with the server's reason. A model that the route names and the dataset does not hold MUST give way to the default model, with a notice.

_Why:_ a search fails for reasons the person can act on, such as embeddings to compute or a provider to connect, and the records stay reachable meanwhile. A search naming a model the dataset lacks would only fail (`ui/apps/pixano/src/routes/explorer/[datasetId]/+page.ts`).

**UI-78.** Choosing a model for a search MUST change only the route. Setting the dataset's default model MUST write it on the server, for every viewer, then read the Explorer again.

_Why:_ a model chosen for a search is the viewer's, carried by the link (UI-72). The default is the dataset's ([API-82](./rest-api.md#embeddings-and-semantic-search)), the one a search naming no model reads.

### Jobs panel

**UI-26.** The Jobs panel MUST open where no job can run, and MUST say what is missing instead of offering to run a job.

_Why:_ today `pip install pixano` and the `pixano` image come without a worker ([ARCH-2](./overview.md#topology-and-deployment) is the target), and a worker can be stopped. The person must learn why nothing runs, and what to do about it.

**UI-27.** A job parameter whose schema carries `x-pixano-model-task` MUST offer the models that the inference serves for that task. When the app sees no model, the person MUST be able to type a name.

_Why:_ a kind names no model of its own: the models depend on the inference the deployment reaches (the jobs spec). The marker names the inference task of the parameter (`modelTaskOf`, `ui/apps/pixano/src/components/jobs/schemaForm.ts`).

**UI-28 (target).** The Jobs form MUST leave out a kind whose parameter schema carries `x-pixano-own-form`.

_Why:_ the app builds that kind's parameters itself, as the statistics an import queues. The generic form cannot.

_Today:_ the legacy form lists the statistics kind, and shows its parameter as one it cannot render (`ui/apps/pixano/src/components/jobs/SchemaField.svelte`).

**UI-106 (target).** For a kind that takes the range of each view ([JOB-190](./jobs.md#the-job-kind-contract), target), the Jobs form MUST show a range for each view that declares its pixel values and for each view for which the browser remembers a range (UI-98), and for no other. It MUST NOT open an image to tell which views these are. Each range MUST start on the one that the job takes by itself, the default display range of the view or else the automatic range, and the form MUST offer beside it the one that the browser remembers.

_Why:_ the range that the person set is in their browser, where the job cannot read it. Taken without asking, it would make a job run again on every image after a small move of the slider, and add its annotations beside the earlier ones ([JOB-161](./jobs.md#writing-into-a-dataset), target). One view can hold ordinary images and value images, and its first image can be either: it tells nothing of the others. On the ordinary ones a range changes nothing ([INF-38](./inference.md#value-images), target). To give a range to a view that declares nothing, the person first sets it in the Workspace, on one of its value images, where they see what it does.

_Today:_ the form cannot show a parameter that holds one range per view: it says to leave it to its default (`fieldKind`, `ui/apps/pixano/src/components/jobs/schemaForm.ts`).

**UI-54.** Before it runs a job, the Jobs form MUST show the text of each parameter that is set and whose schema carries `x-pixano-confirm`, and MUST run the job only on a second Run. Any change of the parameters MUST cancel that confirmation.

_Why:_ such a parameter destroys something when set, as "Replace Existing Embeddings" deletes a model's vectors. What is confirmed must be what runs. The jobs spec has a kind declare the marker for this form (`confirmationsFor`, `ui/apps/pixano/src/components/jobs/schemaForm.ts`; `ui/apps/pixano/src/components/jobs/SubmitJobForm.svelte`).

**UI-68.** A Jobs panel opened on a dataset MUST list that dataset's jobs only. It MUST follow them as the server reports them, and MUST read the list again once it may have missed the server's events.

_Why:_ a row names only its job's kind: another dataset's job, read as this one's, would count another dataset's records, and its Cancel would stop another dataset's work. Today one stream of events, for every job, keeps the list current; it does not replay what it missed while it reconnected, so the list is read again on each reconnection (`ui/apps/pixano/src/lib/stores/jobsStore.svelte.ts`).

**UI-69.** The Jobs panel MUST show each job's state, progress and outcome (produced, skipped, quarantined), the reason and the detail of a failure, and the quarantined items with their record. It MUST offer Cancel only on a job that still runs and that nobody asked to stop.

_Why:_ progress says how much was attempted, not what was produced. An item can be a medium, and its id alone does not say which record to open. What each state and count means is the jobs spec's.

### Review of model rows

**UI-29.** The legacy app MUST review the model rows drawn on a still image, in a workspace that draws on an image: a model's boxes, masks, keypoints, and polygons and polylines (`multi_path`).

_Why:_ the legacy app reviews still images (decided 2026-11-03, `docs/specs/backend-processing.md`). Reviewing the model rows of a video's frames or of a point cloud, and the kinds the app does not show, is for later (see Open questions).

**UI-62.** Each model row that the app reviews (UI-29) MUST show its status, its model, and for a box its score, with Accept and Reject. An entity's card MUST show the review of the model annotations it shows, and its Accept and Reject MUST decide on those.

_Why:_ the reviewer decides on what they see. An entity has no review status of its own (`Entity`, `src/pixano/schemas/entities/entity.py`): the decisions are on its annotations, and one hidden stays to review (UI-65).

**UI-63.** The Explorer MUST offer its Review entry only on a dataset whose workspace draws on still images.

_Why:_ elsewhere, the records it opens hold nothing the app reviews (UI-29).

**UI-30.** A review decision MUST be staged like an edit (UI-56): sent by the save, and dropped when the person leaves the record without saving (UI-59).

_Why:_ a person decides on a record as a whole, and can still change their mind before the save.

**UI-31.** An Accept MUST send `review_status: "accepted"`, alone, or with the row's write when the row is edited too. An Accept and an edit of the same row MUST go in one update, whichever came first. The legacy app MUST NOT send back a review status it read.

_Why:_ the server reads a status that a client sends as the person's decision. A status sent back as it was read would be refused once an earlier save accepted the row, and on the clone that a split makes of a model's tracklet, which is a person's row ([API-42](./rest-api.md#review), [API-43](./rest-api.md#review)). That an Accept and an edit of one row go in one update whichever came first is a reading of the decision that an edit stays in review until it is saved or accepted, which the design of the review calls still to confirm (`docs/specs/backend-processing.md`; see Open questions).

**UI-32 (target).** A Reject MUST delete the row, and its entity only when no stored row names it (`only_if_unnamed`, [API-35](./rest-api.md#deleting-entities)).

_Why:_ rejecting a model row is deleting it ([DATA-14](./data-model.md#annotations-provenance-and-review)), with its entity when nothing else names it (decided 2026-10-20, `docs/specs/backend-processing.md`). An entity deleted while a row names it leaves that row naming nothing.

_Today:_ the app deletes the entity, with its sub-entities, once the Workspace shows no other annotation of it, without `only_if_unnamed`, and takes the sub-entities' annotations off the screen without deleting them (`deleteEntity`, `ui/apps/pixano/src/lib/utils/entityDeletion.ts`).

**UI-33.** In a workspace that draws on a still image, an edit of a model row MUST keep its model source.

_Why:_ the row stays in review until it is saved, and the review reads the source of the row the Workspace holds, before the save. The server keeps the model's source whatever a client sends ([API-40](./rest-api.md#review)).

**UI-55 (target).** In the video workspace, an edit of a model row MUST keep its model source.

_Why:_ the server keeps the model's source whatever a client sends ([API-40](./rest-api.md#review)). A source changed on the screen alone shows another provenance than the dataset holds, until the record is read again.

_Today:_ the video tools give the Pixano source to every row they edit, a model's included: a shape's edit (`ui/apps/pixano/src/lib/utils/videoShapeEditing.ts`), the track that survives when two tracks are glued (`glueTracklets`), the annotations a keyframe's move takes along and the tracks whose range it changes (`retimeKeyframe`, both in `ui/apps/pixano/src/lib/utils/trackletOperations.ts`), the half of a track that a split keeps (`splitTrackInTwo`, `ui/apps/pixano/src/lib/utils/videoOperations.ts`), and the track whose range the delete of a frame's item changes (`onDeleteTrackItemClick`, `ui/apps/pixano/src/lib/utils/entityDeletion.ts`). A relink keeps the source of the rows it moves (`ui/apps/pixano/src/lib/utils/entityRelink.ts`). The new half that a split creates is a create, a person's row (UI-31), which this rule does not cover.

**UI-34.** After a save, each row the app reviews (UI-29) MUST show the status that the server stored. After an edit of an entity, the rows it reviews that name the entity and were still pending MUST be read back once the save ends.

_Why:_ a write answers the row as it was stored ([API-26](./rest-api.md#resources)), but the write of an entity answers the entity alone. Today the server accepts with it the pending model rows that name it (see the open question of [`rest-api.md`](./rest-api.md#open-questions) on an entity's edit). Whether it did depends on the entity the server held before, which the app does not keep.

**UI-35.** Gluing two tracks, the Fusion tool and a relink MUST save each row they move, as an edit of that row. An edit of an entity in the inspector MUST save the entity.

_Why:_ the server accepts a model row whose content a person saved ([API-39](./rest-api.md#review)). Left pending, a row the person moved would stay in the review queue as if nobody had looked at it ([API-45](./rest-api.md#the-review-queue)), and out of what an export of the accepted rows keeps ([DATA-14](./data-model.md#annotations-provenance-and-review)). That a move to another track or entity accepts the row, and that an edit of an entity accepts the pending model rows that name it, are readings of that rule that the design of the review calls still to confirm (`docs/specs/backend-processing.md`). Today the server does both, and a change of the entity's links (record, parent) or timestamps alone accepts nothing (see the open question of [`rest-api.md`](./rest-api.md#open-questions) on an entity's edit).

**UI-36.** In review mode, under the Pan tool, one annotation at a time MUST be under review: Enter accepts it, Delete or Backspace rejects it, and the next one then comes under review.

_Why:_ a key decides only on what the reviewer sees under review. Under another tool the keys and clicks belong to that tool: the annotation under review only follows the focused entity, so a decision taken with the mouse brings that entity's next one under review, never another entity's, and none once the entity has nothing left to review (`keepUnderReview`, `followFocus`). A key decides only when it is free: no text field has the focus, no overlay takes it, no shape is being drawn or edited, and for Enter no control has the keyboard focus, which Enter then presses (`reviewKeyIsFree`, `ui/apps/pixano/src/lib/utils/reviewKeyboard.ts`).

**UI-64.** In review mode, a key pressed with no annotation under review MUST bring one under review and decide nothing.

_Why:_ with none under review, the reviewer has seen nothing that the key would decide on.

**UI-65.** Accept all, and the review keys, MUST leave whole an entity one of whose annotations to review is hidden.

_Why:_ a hidden annotation is still to review. Nobody looked at it.

**UI-37.** Review mode MUST keep in plain view what is still to review, fade the rest, and say how much of the record is left to review.

_Why:_ the reviewer looks for what is left to decide among what the record already holds.

**UI-38.** In review mode, the annotation under review MUST be outlined in its entity's card and, under the Pan tool, shown alone on the canvas.

_Why:_ the reviewer must see which annotation the next key decides on.

**UI-39.** Once nothing is left that the keys can decide on (UI-36, UI-65), Enter MUST offer to save and go to the next record, saying how many annotations to review are still hidden, and a second Enter MUST do it.

_Why:_ the review goes from record to record from the keyboard. The Enter that took the last decision must not also leave the record.

**UI-40.** Review mode MUST be turned on by its switch, or by a workspace route that carries `?review=pending`. It MUST last from record to record until the person leaves the Workspace.

_Why:_ the Explorer's Review entry and "Save & next" open each record in review.

**UI-41.** "Save & next" MUST save, then open the next record that the review queue names. The header MUST say how many records are left.

_Why:_ the server finds the next record to review, whatever the kind of its rows. The app does not guess it.

**UI-42.** A review decision MUST NOT be taken between the save of "Save & next" and the opening of the next record.

_Why:_ a decision taken on the record being left would be lost.

**UI-66.** Any other change made between the save of "Save & next" and the opening of the next record MUST be caught by the unsaved-changes guard (UI-59).

_Why:_ a change made on the record being left would be lost.

**UI-67.** A reviewer who opened another record between the save of "Save & next" and the opening of the next record MUST NOT be moved.

_Why:_ the reviewer's own choice of record wins.

**UI-43.** An update whose row is gone MUST be dropped from the save (UI-57), not queued again, and its annotation MUST leave the screen.

_Why:_ the row was deleted since the Workspace read it, as by a Reject in another session. Queued again, the update would hold back the record's other writes. The app knows the row is gone from the 404 of its update ([API-25](./rest-api.md#resources)), which names the row's id ([API-31](./rest-api.md#resources)); a 404 that names none, as for a dataset gone, is not that case (`ui/apps/pixano/src/lib/api/saveOrchestration.ts`).

### Workspace

**UI-44.** Until [ARCH-23](./overview.md#execution-plane) (target) makes video tracking a job of the queue, SAM 2 video tracking and tracking by detection MUST store what they produce as model rows, with the model as their source, and MUST NOT store them `accepted` ([DATA-14](./data-model.md#annotations-provenance-and-review)).

_Why:_ a model's output is accepted by a person who reviews it. A person who kept it did not review it. Today they store them with an empty review status, which reads as pending (`buildModelSourceFields`, `ui/apps/pixano/src/lib/segmentation/maskNormalization.ts`; `ui/apps/pixano/src/lib/tracking/trackingByDetectionRows.ts`).

**UI-45.** The entity linking workspace MUST show a text that the dataset holds (`content`) with its spans marked. It MUST color them by class when the entities are colored by the field that holds the class.

_Why:_ it is the workspace where a person reads and marks the mentions in a text. A text held by its `uri` alone shows empty today (`TiptapAnnotator.svelte`, `ui/apps/pixano/src/components/workspace/textAnnotator/`; see Open questions).

**UI-70.** The Workspace MUST read as empty a list of a record answered 404 because the dataset lacks that table ([API-21](./rest-api.md#resources)).

_Why:_ the Workspace asks for the annotation tables that the dataset's schema names, but for the views that its workspace shows (the images, the texts, the frames of a sequence), whether the dataset holds them or not. API-21 rests on this reading (`listAllPages`, `ui/apps/pixano/src/lib/api/workspace.ts`).

**UI-74.** A dataset that names no workspace, or one the app does not know, MUST open in the image workspace.

_Why:_ a record then opens in a workspace that shows its images, rather than in none (`resolveWorkspaceVariant`, `ui/apps/pixano/src/components/workspace/workspaceRegistry.ts`).

### Workspace: saving

**UI-56.** A record's edits in the Workspace (its annotations, entities, tracklets and messages) MUST be staged, and written only by a save: Save, Ctrl or Cmd+S, or "Save & next".

_Why:_ a person decides on a record as a whole, and can still change their mind before the save. A review decision is staged the same way (UI-30).

**UI-57.** A save MUST send its writes one at a time: the entities first, then the tracklets, then the other rows, and the deletes in the reverse order. It MUST stop at the first write that fails, except an update whose row is gone (UI-43), and keep the rest staged, and MUST send again unchanged a write whose outcome it does not know ([API-24](./rest-api.md#resources), [API-33](./rest-api.md#resources)). A delete answered 404 MUST count as done ([API-32](./rest-api.md#resources)).

_Why:_ a row is written after the rows it names, which the server checks ([API-27](./rest-api.md#resources)), and deleted before them. A create repeated with the same content stores nothing, and a write answered 4xx stored nothing: sent again unchanged, a write cannot store twice. A row already deleted is what the delete asked for. Today the queue merges the writes of one row before it sends them (`ui/apps/pixano/src/lib/stores/saveQueue.ts`, `ui/apps/pixano/src/lib/api/saveOrchestration.ts`).

**UI-58.** The record's status MUST NOT be staged: it MUST be written when the person changes it, and MUST come back, with an error shown, when its write fails.

_Why:_ it marks the record, it does not edit its rows, and the person sees at once whether it held (`ui/apps/pixano/src/components/layout/RecordStatusControl.svelte`). A dataset's bookmark, in the Library, and the dataset's default embeddings model are written at once too.

**UI-59.** While a record of the Workspace holds staged edits or is being saved, leaving it for another record or another screen MUST ask the person to save, discard or cancel, and a save MUST go on to the destination only once nothing is left staged. Closing or reloading the page MUST raise the browser's confirmation. A move inside the same record MUST NOT ask.

_Why:_ staged edits live in the page alone, and leaving the record drops them. A move inside the record keeps them (`ui/apps/pixano/src/lib/stores/navigationGuard.ts`, `ui/apps/pixano/src/components/layout/UnsavedChangesGuard.svelte`).

### Workspace: track to the end

**UI-46.** Removed on 2026-12-06 ([#887](https://github.com/pixano/pixano/pull/887)): taken from the open PR #875, whose code is not on main; the rule comes with that pull request's own spec PR.

**UI-47.** Removed on 2026-12-06 ([#887](https://github.com/pixano/pixano/pull/887)): taken from the open PR #875, whose code is not on main; the rule comes with that pull request's own spec PR.

**UI-48.** Removed on 2026-12-06 ([#887](https://github.com/pixano/pixano/pull/887)): taken from the open PR #875, whose code is not on main; the rule comes with that pull request's own spec PR.

**UI-49.** Removed on 2026-12-06 ([#887](https://github.com/pixano/pixano/pull/887)): taken from the open PR #875, whose code is not on main; the rule comes with that pull request's own spec PR.

**UI-50.** Removed on 2026-12-06 ([#887](https://github.com/pixano/pixano/pull/887)): taken from the open PR #875, whose code is not on main; the rule comes with that pull request's own spec PR.

**UI-51.** Removed on 2026-12-06 ([#887](https://github.com/pixano/pixano/pull/887)): taken from the open PR #875, whose code is not on main; the rule comes with that pull request's own spec PR.

**UI-52.** Removed on 2026-12-06 ([#887](https://github.com/pixano/pixano/pull/887)): taken from the open PR #875, whose code is not on main; the rule comes with that pull request's own spec PR.

### Workspace: a box's score

**UI-53 (target).** A box with no score MUST show no score, on its label or in its entity's card.

_Why:_ a box stored without a score (the tracking job's, a box imported without one) holds the mark -1 today ([DATA-13](./data-model.md#schemas-types-timestamps-and-serialization), target; `BBox.confidence`, `src/pixano/schemas/annotations/bbox.py`), and a mark read as a score misleads the reviewer. How the data model stores that absence is DATA-13's.

_Today:_ the label and the entity's card read that mark as a score, and show -1.00 and -100.0 % (`ui/apps/pixano/src/lib/utils/annotationMapping.ts`, `ui/apps/pixano/src/components/workspace/Inspector/ChildCard.svelte`).

### Workspace: value images

**UI-93 (target).** Every workspace that shows a value image MUST place each of its values between the minimum and the maximum of its range, and give the pixel the color of the palette at that place. A value below the minimum MUST take the color of the minimum, and a value above the maximum the color of the maximum. The crops of the image that the inspector and the relink menu show MUST be painted the same way.

_Why:_ a screen shows 256 levels of a color, while the values can be thousands, decimal or negative. Spent on the part of the values that the person looks at, all the colors tell small differences apart, and the rest still reads as low or high.

_Today:_ a still value image is read as a 16-bit one and painted in gray, on a range that starts at 0 to 65535 (`loadImagesFromViews`, `normalize16BitImage`, `ui/apps/pixano/src/lib/utils/imageLoadUtils.ts`): values between 0 and 1 all show black until the person types another range. The negative values of a 16-bit TIFF show white, as the highest do. A `.npy` does not open, nor does a TIFF of 32-bit whole numbers or of 64-bit floating-point ones. The browser itself decodes the frames of a video (`createImageBitmap`, `ui/apps/pixano/src/lib/workers/videoFrameWorker.ts`) and the crops (`Thumbnail.svelte`, `EntityCard.svelte` and `RelinkAnnotation.svelte`, under `ui/apps/pixano/src/components/workspace/`), with no range.

**UI-94 (target).** Each view of a record that shows a value image MUST have its own range and its own palette, set in the Display settings, for still images and for videos. The Display settings MUST show neither for any other view.

_Why:_ the views of a record can measure different things, such as a depth and a temperature, which no single range shows.

_Today:_ all the views share one range, and there is no palette (`filters`, `ui/apps/pixano/src/lib/stores/workspaceStores.svelte.ts`). The Display settings show that range only when the last view to load is not an 8-bit one, so a depth beside a photo may have none (`loadImagesFromViews`). For a video, the Display settings hold the image smoothing alone (`ui/apps/pixano/src/components/workspace/Toolbar/DisplaySettings.svelte`).

**UI-95 (target).** The person MUST be able to set the two ends of a range with a slider and by typing them, decimal and negative numbers included. The slider MUST run over the valid range that the view declares ([DATA-62](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target), else over the valid, finite values of the image shown, never over what their type can hold. A typed number MAY lie outside them, and MUST stay as it was typed. A range whose minimum is not below its maximum MUST NOT be taken.

_Why:_ the values can fill a tiny part of what their type holds: temperatures from 20 to 40 take no visible part of a slider from 0 to 65535. A typed number can be one that this image does not reach and the next one does.

_Today:_ the slider runs from 0 to 65535 by steps of 1, whatever the image holds. The two ends can be typed, decimal and negative numbers included, but the slider brings them back to its own steps when it moves, or when the Display settings open again: 0.25 to 0.75 becomes 0 to 1 (`DisplaySettings.svelte`).

**UI-96 (target).** The Display settings MUST offer to set the range to the default display range that the view declares, when it declares one, to the automatic range of the image shown ([DATA-60](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target), and to the whole extent of its valid, finite values. When the image does not hold two different ones, its automatic range MUST stand for that extent, on the slider too (UI-95).

_Why:_ a few extreme pixels, such as one hot spot, stretch the whole extent until most of the image shares a few colors. The whole extent is where the person finds these pixels.

_Today:_ the Display settings offer neither.

**UI-97 (target).** The range and the palette of a view MUST stay the same from one image to the next, and from one record of the dataset to the next, until the person changes them. The value images of a view for which the browser remembers no palette (UI-98) MUST open in gray. When it remembers no range for the view, they MUST open on the default display range that the view declares ([DATA-63](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target). When the view declares none, they MUST open on the automatic range of the first of them shown that holds two different valid, finite values, one of another type than the declared one not counting (UI-108), and one shown before it MUST show on its own automatic range.

_Why:_ a color then stands for the same value in every image, and the images can be compared. A range set again for each image would show each one better, and compare none. The range that the view declares is right for all of its images, the one of the first image shown for that image alone: a depth of 1000 to 1200 would leave a later one, at 4000 to 5000, all white until the person moves the range. An empty image says nothing of the range of the others.

_Today:_ the range of the still images stays from one record to the next, and starts at 0 to 65535, whatever the images hold.

**UI-98 (target).** The app MUST remember in the browser, by dataset and by the view's logical name, the range and the palette that the person set, each apart: a palette set alone sets no range. A range on which a view opened by itself (UI-97) MUST last until the Workspace closes, and no longer. The app MUST NOT store any of them in the dataset.

_Why:_ they are how one person looks at the data, not a part of it. Two people can look at the same images on two ranges. Remembered, the range of the first image that a person happened to open would pass for their choice, in the Workspace and in a job (UI-106).

_Today:_ the range is forgotten each time the Workspace closes (`resetWorkspaceStores`, `ui/apps/pixano/src/lib/stores/workspaceStores.svelte.ts`).

**UI-99 (target).** A change of the range or of the palette MUST repaint the images shown from the values that the browser already holds, without a request.

_Why:_ the person moves the slider and watches the image. A request at each move would answer once the hand has moved on.

_Today:_ each change of the range loads the images of the record again (`updateImages`, `ui/apps/pixano/src/components/workspace/variants/WorkspaceImage.svelte`).

**UI-100 (target).** The app MUST offer a gray palette and palettes of several hues, one of which at least MUST hold more colors than the 256 grays. It MUST show the scale of the palette in use with the values at its two ends.

_Why:_ a screen shows 256 grays, and more than a thousand colors along a palette such as Turbo, which tells smaller differences apart. A palette read from a table of 256 colors tells no more of them apart than the grays. Without the scale, a color does not say which value it stands for.

_Today:_ a value image shows in gray, with no scale.

**UI-101 (target).** When the pointer is on a value image, the app MUST show the number of the pixel under it, as the file holds it, whatever the range and the palette, and MUST say when that pixel holds no value.

_Why:_ a color gives a value only roughly, and beyond the range it gives none.

_Today:_ the Workspace shows no value.

**UI-102 (target).** A pixel that holds no value, be it NaN or a number that the view declares invalid or outside its valid range ([DATA-62](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target), MUST show a pattern that no palette gives, such as a checkerboard. It MUST NOT show a color of the palette, nor what lies behind the image: the page, or the frame shown before.

_Why:_ painted, it would read as a measured value. Left transparent, it would too: the page is almost black in the dark theme and almost white in the light one, the two ends of the gray palette.

_Today:_ a NaN shows black, as the minimum does (`normalize16BitImage`), and a number that stands for a bad measure, such as 65535, shows as a measured one. The video workspace draws each frame over the one shown before (`pushImageToCanvasView`, `ui/apps/pixano/src/lib/utils/videoOperations.ts`).

**UI-103 (target).** An ordinary image MUST show its own colors, with no range and no palette, in a view that declares its pixel values too. A JPEG is one, and so is an 8-bit PNG or TIFF, unless it is gray and its view declares that type ([DATA-62](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target). So is a color image of 16-bit whole numbers, each channel from 0, black, to 65535, full. Where an open question leaves its colors undecided, as for a color image of floating-point numbers or a `.npy` of several numbers per pixel, the app MUST say that it cannot show it.

_Why:_ its channels already make a color, and a model gets the same one. An import takes a TIFF wherever it takes an image ([IO-141](./import-export.md#media-embed-or-uri), target), and a browser need not decode one.

_Today:_ Chrome decodes no TIFF as a frame of a video, nor in the crops. The 16-bit range applies to a 16-bit color image, but reaches the top third alone of one of three channels, and the top quarter of one of four: `normalize16BitImage` counts the pixels of the image, not its numbers. The rest shows wrong colors.

**UI-104 (target).** The video workspace MUST bound by their weight, not by their number alone, the value images that it asks for in one request and those that it keeps decoded.

_Why:_ 128 frames of 1920 × 1080 numbers of 4 bytes weigh 1 GB in the memory of the server, which builds its whole answer before it sends it. The 96 frames that the browser keeps decoded weigh 0.8 GB in its own, for each view.

_Today:_ a request asks for up to 128 frames, and 96 decoded frames are kept for each view, whatever they weigh (`NETWORK_BATCH_SIZE`, `BASE_MEMORY_CACHE_SIZE`, `ui/apps/pixano/src/lib/utils/videoOperations.ts`).

**UI-105 (target).** When a person runs a model on a value image from the Workspace, the app MUST send with the call the range on which the image is shown, whether or not the person set it ([INF-37](./inference.md#value-images), target). For a video whose view has no range yet, its frames shown so far being constant (UI-97), it MUST send none, and the inference finds one ([INF-39](./inference.md#value-images), target). It MUST NOT reuse the embedding of the image, nor the mask logits, that the model computed on another range.

_Why:_ the person points at what they see, so the model must read the image on the same range.

_Today:_ the calls carry no range (`ui/apps/pixano/src/lib/api/inferenceApi.ts`).

**UI-107 (target).** When a view declares a unit or a conversion ([DATA-62](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target), each number of its value images that the app shows, under the pointer (UI-101), at the ends of the range (UI-95) and at those of the scale (UI-100), MUST come with its converted value and its unit, as in `1500 (1.5 m)`. A number that the conversion leaves as it is MUST show once, with its unit. The range itself MUST stay in the numbers of the file.

_Why:_ a person thinks in meters or in degrees, not in what the sensor writes: 1500 says less than 1.5 m. The models, the jobs and the declaration give their ranges in the numbers of the file, and one range written in two ways would be confused sooner or later.

_Today:_ no view declares a unit.

**UI-108 (target).** A value image whose file holds another type than the one that its view declares, or another size than the one that the dataset records, if it records one ([DATA-64](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target), MUST show as the file holds it, and the app MUST say so, naming both. One of another type MUST show on its own automatic range, all its numbers but NaN taken as valid and none converted, and MUST NOT change the range of the view.

_Why:_ the person must still see the file, to find what is wrong with it. Read without a word with what its view declares, a depth in meters in a view in millimeters would hold no valid value, and pass for an empty one.

_Today:_ no view declares a type, and the app does not compare the size of an image with the one that the dataset records.

### Routes and the state of the Explorer

**UI-71.** The legacy app MUST route by hash: `#/explorer/{id}` opens the Explorer of a dataset, and `#/explorer/{id}/workspace/{record}` the Workspace on a record.

_Why:_ the server serves one page, and redirects a path that no route serves to the hash route of the app, so that a deep link still opens ([API-9](./rest-api.md#every-route)).

**UI-72.** The Explorer's view, page size, sort, filters, free text, semantic search, model and comparison of the splits MUST be read from its route and written to it. Opening a record MUST carry the filters, the free text, the sort, the page size, the view, the model and the comparison of the splits. A record opened for review MUST carry none of them (UI-40).

_Why:_ a link, a reload or Back gives the same list, and the Workspace goes through that list (UI-73). A semantic search is not carried: the Workspace goes through the filtered and sorted list without its ranking, and going back opens the Explorer unranked (`EXPLORER_QUERY_KEYS`, `ui/apps/pixano/src/lib/utils/routes.ts`). The review queue names records of the whole dataset, whatever the Explorer showed. A view that the route does not name is the one the viewer last chose for the dataset, else one that the data decides. Today the route also carries a raw `where`, which the Explorer passes to the routes, until [ARCH-40](./overview.md#security) (target) (`ui/apps/pixano/src/lib/utils/routes.ts`).

**UI-73.** In the Workspace, previous and next MUST open the records around it in the Explorer's filtered and sorted list ([API-62](./rest-api.md#the-records-list-and-the-explorer)), and going back MUST open the Explorer's page that holds it.

_Why:_ the person goes through the records that the Explorer's filters and sort keep, not through the whole dataset (`ui/apps/pixano/src/components/layout/DatasetHeader.svelte`).

### The switch to the new UI

**UI-75.** Until [ARCH-53](./overview.md#repository-packages-and-frontend) (target) removes it, the header MUST show the switch to the new UI only when `GET /app/ui` answers `new_ui_enabled: true`, and MUST hide it when that call fails. The switch MUST set the cookie that the server reads (`pixano_ui_version=next`) and reload the root page.

_Why:_ the deployment turns the new UI on (`ACTIVATE_UI_V1_0`), and the server picks the interface that the root page serves from that cookie (`ui/apps/pixano/src/lib/api/uiOptions.ts`, `ui/apps/pixano/src/lib/utils/uiVersion.ts`). [ARCH-54](./overview.md#repository-packages-and-frontend) (target) forbids a feature that depends on a cookie of the same origin; the switch leaves with ARCH-53.

## Open questions

- **A record held in the review queue by a row the app cannot show.** The server reviews every entity annotation but tracklets, relations and text spans, drawn on a still image, a point cloud or a text (`is_reviewable_annotation`, `is_reviewable_view`, `src/pixano/schemas/annotations/review.py`). The app reviews boxes, masks, keypoints, and polygons and polylines (`multi_path`), in the workspaces that draw on a still image (`isReviewedHere`, `ui/apps/pixano/src/lib/utils/reviewStatus.ts`). A model's classification, message, 3D box or 3D keypoints, and a model row drawn on a text or a point cloud, keep their record in the queue, and "Save & next" then reaches it with nothing the app can decide. Undecided: should the app show such rows, which amends UI-29 (and UI-63 for a point cloud), or the queue leave them out, which amends [API-46](./rest-api.md#the-review-queue) and the definition of a reviewable view in [`rest-api.md`](./rest-api.md#purpose-and-concepts)?
- **An Accept and an edit of the same row.** The app sends both in one update, whichever came first: an Accept over an unsaved edit sends both, and an edit after an Accept keeps it, since the body of an update carries an Accept not saved yet (`withUnsavedAccept`, `ui/apps/pixano/src/lib/api/resourcePayloads.ts`) and the save queue folds a later write of a row into the one not sent yet (`mergeMutation`, `ui/apps/pixano/src/lib/stores/saveQueue.ts`). The design of the review calls this reading of the decision of 2026-10-20 still to confirm (`docs/specs/backend-processing.md`). Undecided: confirm it, or say what an edit after an Accept, or an Accept over an unsaved edit, sends? Either answer amends UI-31.
- **Reviewing a model's rows on a video.** Nothing is designed yet. Until then, the rows that the video tools and the tracking job store stay pending, unless a person edits one, moves it (UI-35) or edits its entity, and the review queue never brings their records. A design that reviews them amends UI-29 and UI-63.
- **Starting the statistics job from the Overview.** The Overview neither starts that job nor follows it. The legacy app has a Jobs panel now, but its generic form cannot build the statistics to compute. Undecided: does the Overview start the job itself?
- **A card per image or per entity filters nothing.** The cards of the images and of the entities name no Explorer column ([API-71](./rest-api.md#the-overview)), so a click on their bars filters nothing. Whether they should filter the records is an open question of [`rest-api.md`](./rest-api.md#open-questions). Undecided for the app: should it hide such cards until that question is answered, which amends UI-15 for the statistics computed per entity?
- **Deleting an entity from the inspector.** The inspector's delete removes an entity, with its sub-entities, without `only_if_unnamed`, and takes the sub-entities' annotations off the screen without deleting them (`deleteEntity`, `ui/apps/pixano/src/lib/utils/entityDeletion.ts`). A row in a table the Workspace did not load, or an annotation of a sub-entity, can then name a deleted entity. No decision covers a person's delete of an entity, as the decision of 2026-10-20 covers a Reject (UI-32). Undecided: should it delete with `only_if_unnamed`, delete what names the entity, or be refused while a row names it? It waits on the open question of [`rest-api.md`](./rest-api.md#open-questions) on a delete that leaves rows naming nothing.
- **Starting the tracking job from the legacy app.** The worker's `tracking` kind follows the entities that its `objects` parameter names, each from a frame (`TrackingParams`, `packages/pixano-worker/src/pixano_worker/kinds/tracking.py`). The Jobs panel's generic form offers the kind, but cannot name an entity or a frame: left to its default, the job tracks every entity a person annotated on a video. Undecided: where does the legacy app start the track of one entity, and how does it show what the job proposed (see Reviewing a model's rows on a video)?
- **Repairing a description of embeddings that cannot be read, once the app computes no embeddings.** UI-25 starts again from nothing through the app's forced computation (`POST /datasets/{id}/embeddings/compute` with `force`, called by `runCompute` in `ui/apps/pixano/src/components/dataset/DatasetExplorer.svelte`), which [ARCH-23](./overview.md#execution-plane) (target) removes. The worker refuses every embeddings job on such a dataset, and its message points to the Explorer (`UNREADABLE_EMBEDDINGS`, `packages/pixano-worker/src/pixano_worker/kinds/embeddings.py`). It matters only if ARCH-23 is reached before [DATA-43](./data-model.md#embeddings-statistics-queries-and-lifecycle-hygiene) (target), whose rows are never half read. Undecided: a flag of the embeddings job that first deletes every model's embeddings ([DATA-43](./data-model.md#embeddings-statistics-queries-and-lifecycle-hygiene)), or a route of its own? Either amends UI-25, and the worker's message follows.
- **The id namespace of an uploaded folder.** Without `ids.namespace`, an import takes the name of its source folder as its namespace, and the folder of an upload session is named after the session's random identifier (`DatasetImporter.effective_namespace`, `src/pixano/datasets/io/importer.py`; `create_upload_session`, `src/pixano/api/routers/data_io.py`). The same folder, sent twice by the wizard and imported in `add`, then doubles every row. Undecided: does the wizard send the name of the folder the person picked as the namespace? The import and export spec weighs it beside its other options.
- **An interrupted import in the tray.** The server keeps an interrupted import among the ones that are not over, and can resume it (`src/pixano/datasets/io/jobs.py`, `src/pixano/api/routers/data_io.py`), as it can one that failed and, later, one that was cancelled ([IO-62](./import-export.md#atomicity-rollback-and-resume)). The tray shows it as failed and stops following it (`isTerminalJob`, `ui/apps/pixano/src/components/library/import-wizard/wizardUtils.ts`). Undecided, for UI-4 and UI-5: what does the tray show of an interrupted import, does it go on following it, and does it offer to resume it?
- **An entity whose row is gone.** When the update of an entity finds its row gone, the save drops it (UI-43), but only an annotation leaves the screen (`forgetGoneAnnotation`, `ui/apps/pixano/src/lib/utils/workspaceRuntimeMutations.ts`): the entity stays, and a create that names it is then refused with a 400 ([API-27](./rest-api.md#resources)). Undecided: what does the Workspace do with such an entity? Stopping the save on such an entity, or writing it again, amends UI-43 and its exception in UI-57.
- **The Pre-annotation panel.** The Workspace still has a Pre-annotation panel, for the rows whose source is named "Pre-annotation", which only an import writes (`getAnnotationsToPreAnnotate`, `ui/apps/pixano/src/lib/utils/entityLookupUtils.ts`). Its Accept marks the row on the screen and its Reject does nothing; neither stages a decision (`ui/apps/pixano/src/components/workspace/PreAnnotation/PreAnnotation.svelte`; `mapAnnotationWithNewStatus`, `ui/apps/pixano/src/lib/utils/annotationMapping.ts`). Undecided: remove the panel, or bring it under UI-30 to UI-32?
- **The annotation tools Setup offers.** The design of the import form says that it does not offer keypoints, relations or classification (`docs/specs/data-import-export.md`), and gives no reason, while the Workspace draws keypoints and reviews a model's (`ui/apps/pixano/src/lib/utils/reviewStatus.ts`). Undecided: does Setup keep these tools out, and why, or offer them?
- **The point cloud workspace.** A dataset whose workspace is `3d` opens a workspace that shows a placeholder text and annotates nothing (`ui/apps/pixano/src/components/workspace/canvas3d/Canvas3D.svelte`). The follow-up notes of 0.9 put 3D annotation outside the scope, in a workstream of its own. Undecided: does the app hide that workspace, or say that it does not show point clouds?
- **An upload session never imported.** A session whose upload ended, and that no import read, stays on the server when the person closes the wizard or the page (`ui/apps/pixano/src/components/library/import-wizard/SourceStep.svelte`). Undecided: does the wizard delete it when it closes without an import?
- **Two writers on the same row.** An update sends the whole row as the Workspace read it (`ui/apps/pixano/src/lib/api/resourcePayloads.ts`), with no revision (`updateResource`, `ui/apps/pixano/src/lib/api/schemaApi.ts`): the last save wins, and a field that another person changed since the record opened is written back. [DATA-41](./data-model.md#concurrency-write-leases-and-read-only-open) (target) has interactive updates verify optimistic revisions, and the Why of [API-25](./rest-api.md#resources) expects clients that send only what they edit. Undecided: does the app send only the fields edited, the revision it read, or both? Sending the revision read amends UI-57: an update that was stored, and sent again unchanged because its answer was lost, would carry a stale revision.
- **The provenance of a person's rows.** The app gives the source `other`, named `Pixano`, to a row a person creates (`PIXANO_SOURCE`, `ui/apps/pixano/src/lib/utils/entityLookupUtils.ts`; `ui/apps/pixano/src/lib/utils/entityOperations.ts`), and to each row it edits on a still image that no model produced, a `ground_truth` row included (`ui/apps/pixano/src/lib/utils/entityAnnotationEditing.ts`), while the schema offers `human` (`src/pixano/schemas/annotations/entity_annotation.py`). A visual Q&A answer takes the source of its question (`ui/apps/pixano/src/lib/stores/workspaceMutations.ts`). Undecided: which source does a row a person creates carry; does an edit keep `ground_truth`; is an answer that a vision-language model proposed, and the person submits, stored as a model's row?
- **Tables and fields read once.** The legacy app reads a dataset's description when it opens the dataset (`getDataset`, called by `ui/apps/pixano/src/routes/explorer/[datasetId]/+layout.ts`), and again each time the Explorer reads its data again: on closing the Jobs panel (`closeJobs`), after setting the default model (UI-78), when the search's own computation of embeddings ends, when the overview is read again, or when the Explorer reads its columns again (UI-14) (`ui/apps/pixano/src/components/dataset/DatasetExplorer.svelte`). A table or a field that a job adds shows at the next of these readings or after a page reload, not when the job ends: a Workspace already open, or the Explorer after a job that an import queued, does not show it until then. Such a table or field is today a first `masks`, `bboxes` or `tracklets` table, which the segmentation or the tracking job creates (`JobWriter.ensure_table`), and the `category` field that the detection job gives entities that hold no text field (`JobWriter.ensure_label_field`, `packages/pixano-worker/src/pixano_worker/writer.py`). Once every annotation table is created with its dataset ([DATA-54](./data-model.md#core-data-model-canonical-tables-and-pure-schemas), target), and no job creates one (the jobs spec), only such a field is left. Undecided: should the app read the dataset's description again when a job ends?
- **The text and the spans of the entity linking workspace.** The app labels an entity by `name` first, so a class written in another field, such as `category`, does not show. Overlapping mentions show one mark per character. A text that an import keeps at its `https://` or `s3://` URI is stored with an empty `content` (`src/pixano/datasets/io/formats/pixano_jsonl/importer.py`), and the workspace, which reads `content` alone, shows nothing of it (`TiptapAnnotator.svelte`, `ui/apps/pixano/src/components/workspace/textAnnotator/`). Undecided: label an entity by the field that holds its class; show overlapping mentions; show a text held by its `uri`, which waits on the open question of [`rest-api.md`](./rest-api.md#open-questions) on how a browser reaches media held outside the dataset.
- **Brightness, contrast, smoothing and the other display settings on a value image.** The Display settings also change the brightness, the contrast, the channels and the histogram of a still image, and smooth every image unless the person turns it off (`ui/apps/pixano/src/components/workspace/Toolbar/DisplaySettings.svelte`). On a value image, each would change the colors painted, which would no longer match the scale (UI-100): enlarged with smoothing, the border between two pixels shows colors that stand for neither. Undecided: are the first four hidden for a value image, whose range and palette do the same work, or kept? Is a value image smoothed?
- **A range for a color image of more than 8 bits.** UI-103 shows a 16-bit color image as an 8-bit one, so one that uses a small part of its 16 bits shows dark. Undecided: does it get a range, which must then reach the previews and the models too (DATA-60, INF-37)? And how does a color image of floating-point numbers show?
- **Declaring pixel values in the import wizard.** For raw media, the wizard uploads the media files alone, without a `dataset.yaml`, and names the views itself when there are several (`matchesUpload`, `buildRawSchemaSpec`, under `ui/apps/pixano/src/components/library/import-wizard/`). A person can then declare pixel values ([IO-144](./import-export.md#the-import-spec), target) only in its Advanced JSON, where they write every view again. Undecided: does Setup offer fields for them, view by view? And does it fill them with the type that it reads in the files chosen?
- **The confidence filter hides boxes with no score.** Such a box holds -1. Moved above zero, the filter hides every box the tracking job proposed. Undecided: should the filter keep boxes with no score?

## Decision log

- 2026-11-25: first draft, taken from what docs/ said (`docs/specs/backend-processing.md`, `docs/specs/data-import-export.md`, `docs/releases/0.9-followups.md`, `docs/OPEN_QUESTIONS.md`, and `docs/running-by-hand.md`) and checked against the code ([#887](https://github.com/pixano/pixano/pull/887)).
- 2026-12-06: the rules taken from open pull requests are removed, the clustering column (UI-17) and tracking to the end (UI-46 to UI-52), until those pull requests bring their own spec PRs. A Reject deletes the entity only when no stored row names it (UI-32, target), as decided on 2026-10-20, which the draft had left open. Starting embeddings again from nothing holds until ARCH-23 moves their computation to the queue (UI-25), and the tools Setup leaves out are an open question ([#887](https://github.com/pixano/pixano/pull/887)).
- 2026-12-06: the spec follows the decisions of 2026-12-02 and 2026-12-04 on the jobs spec: a job only adds, and a rerun of the same model no longer replaces its rows, so the Whys of UI-35 and UI-43 and the question on two writers no longer rest on it; every dataset holds every annotation table, so UI-6's Why and the question on tables read once say what a slot and a job still add; an empty table counts as absent, so the Library's card counts only the kinds a dataset holds rows of (UI-79, target) ([#887](https://github.com/pixano/pixano/pull/887)).
- 2026-12-16: the Workspace shows value images, images of one number per pixel such as `.npy` arrays and 16-bit or floating-point files, on a range and a palette that the person chooses (UI-93 to UI-105, targets), and a job started from the app can take that range (UI-106, target). They replace the 16-bit range from 0 to 65535. Decided by @vmulet-benzo: the person chooses the two ends, and a value beyond one takes its color (UI-93); the range stays from one image to the next (UI-97); it lives in each person's browser (UI-98); a pixel with no value shows a pattern (UI-102); an image that is not a value image, a 16-bit color one included, shows its own colors with no range (UI-103); the models are part of this change (UI-105); the Jobs form starts on the automatic range, and offers the person's own beside it (UI-106). The rest is proposed here, for the tech lead to approve ([#919](https://github.com/pixano/pixano/pull/919)).
- 2026-12-17: the app follows the pixel values that a view declares ([DATA-62](./data-model.md#physical-ai-multimodal-data-calibration-maps-and-media), target): a view opens on its default display range (UI-97 amended), and the value under the pointer says when the pixel holds none (UI-101 amended). Asked by the review of [#919](https://github.com/pixano/pixano/pull/919), which also asked how the Jobs form knows a view that mixes ordinary images and value images. Proposed here, for the tech lead to approve: the slider runs over the valid range of the view (UI-95 amended); its invalid values show the pattern (UI-102 amended); the Jobs form opens no image, and shows a range for each view that declares its pixel values or whose range the browser remembers (UI-106 amended); the converted value shows beside the number, which answers the open question on the unit (UI-107, target); a file that contradicts its view or its recorded size shows as it is, and the app says so (UI-108, target); Review shows the pixel values of each view (UI-109, target), and declaring them in the wizard is an open question.
- 2026-12-21: the introduction names the production database, on PostgreSQL or SQLite, where it named PostgreSQL, as ARCH-2 now does. No rule changes ([#925](https://github.com/pixano/pixano/pull/925)).
- 2026-12-22: the Library creates an empty dataset for collection, and prepares a dataset to receive data: it opens it for collection, makes a collection link and shows it once, as text in a panel with a copy button, and only when the app is reached over HTTPS or at a loopback address. A link opened in a browser lands on a page that explains it, without its key, and says to replace it (UI-110, target; [API-96](./rest-api.md#the-datasets), API-97, API-99, [ING-31](./episode-ingest.md#datasets-that-collect-episodes)) ([#924](https://github.com/pixano/pixano/pull/924)).
- 2026-12-22: the Library shows a dataset from its creation, even empty, and an open dataset shows the records of an import as they arrive, ready to annotate while the import goes on (UI-111, target; [DATA-69](./data-model.md#snapshots-manifests-and-lineage), target). Decided by @jrabary ([#926](https://github.com/pixano/pixano/pull/926)).
- 2026-12-23: starting the embeddings again from nothing holds only as long as a file describes them ([DATA-43](./data-model.md#embeddings-statistics-queries-and-lifecycle-hygiene), target; UI-25 amended) ([#931](https://github.com/pixano/pixano/pull/931)).
- 2026-12-25: the `_Why:_` line of UI-79 and the question on tables read once no longer count on the startup of `pixano-api` to create a table: every table is created with its dataset ([DATA-54](./data-model.md#core-data-model-canonical-tables-and-pure-schemas), target). No rule changes ([#931](https://github.com/pixano/pixano/pull/931)).
- 2026-12-27: the open question on the mode that the wizard sends speaks of `add`, since no import replaces a dataset any more ([IO-53](./import-export.md#add-and-replace), target). No rule changes ([#941](https://github.com/pixano/pixano/pull/941)).
- 2026-12-28: decided by @jrabary: the Library offers "New dataset", which asks what the dataset holds, then its name, and opens it empty, with the ways to fill it. It never asks for a kind of annotation or a tool. A dataset of images offers existing images only (UI-110 amended, where it was about collection alone; UI-6 follows). Proposed here, for @jrabary to approve: a dataset of episodes is opened for collection by "Prepare to receive data", no longer when it is made, the card of a dataset of images does not offer it, and the app refuses to fill another dataset than the one that the person chose (UI-110). Decided by @jrabary the same day: a person works on the first images of a new dataset while the import fills it (UI-111 names [IO-153](./import-export.md#add-and-replace)) ([#943](https://github.com/pixano/pixano/pull/943)).
- 2026-12-28: decided by @jrabary: a person goes on working on the records that a dataset held before an import, as on those that arrive (UI-111 amended; [IO-55](./import-export.md#add-and-replace), target). Proposed here, for @jrabary to approve: the import tray says how many records an import left out because the dataset already holds them, or because they were deleted from it (UI-111) ([#944](https://github.com/pixano/pixano/pull/944)).
- 2027-01-02: proposed here, for @jrabary to approve: what the person clicks decides whether an import makes a dataset or adds to one, never a `dataset.yaml`, and the wizard neither offers to replace a dataset nor takes `overwrite` in the Advanced JSON, as [IO-53](./import-export.md#add-and-replace) (target) has it (UI-112, new). This closes the open question on the mode that the wizard sends ([#958](https://github.com/pixano/pixano/pull/958)).
