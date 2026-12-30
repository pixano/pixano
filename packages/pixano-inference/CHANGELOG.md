<!---
# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================
--->

# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

An additive release: no wire field is removed or renamed. A model package written against 0.7
works unchanged once its pin admits 0.8, and gets every image as with 0.7.1. To take value
images, it reads them with `read_image`, `VideoReader` and `list_frames` (§2.9 of the custom
model specification) and pins `pixano-inference >= 0.8.0, < 0.9.0`, as the first-party packages
now do.

### Added

- **Value images.** A call may send a value image wherever it sends an image: a `.npy` array, or
  a PNG or a TIFF of one channel of whole numbers of more than 8 bits or of floating-point
  numbers. Every input that takes images (`DetectionInput`, `SegmentationInput`,
  `EmbeddingInput`, `VLMInput`, `TrackingInput` and `TrackingRequestV1`) takes beside them the
  `pixel_values` that their view declares (`PixelValues`: `modality`, `dtype`, `unit`, `scale`,
  `offset`, `valid_range`, `invalid_values`, `default_display_range`) and the `range` to read
  them on. A VLM message carries them on the content part of its image. Every output takes
  `media`, one `ImageRead` per image: the range that the model read it on and the size that the
  server read. `TrackingOutput` also takes the `range` of the video, which a later call on the
  same video sends back. An ordinary image is read as before. A `.npy`, refused until now, and a
  PNG or a TIFF of more than 8 bits or of floating-point numbers are read on their automatic range
  when the call carries no range, and the answer then gives that range and the size read in
  `media`. A 0.7.1 client reads the answers.
- **One helper reads every image for a model.** `pixano_inference.utils.media.read_image` reads
  an ordinary image exactly as `convert_string_to_image` does, and a value image as the model
  asks: its numbers as the file holds them, or a gray image on the range of the call, else on its
  automatic range (from the 1st to the 99th percentile of its valid, finite values, each taken by
  the nearest rank), the minimum and a pixel that holds no value black, the maximum white. The
  type and the size come from the file, and are checked against the media policy before any
  pixel is decoded; a value image of another type than the declared one is refused. The numbers
  are those that the file stores, in the order that it stores them, as Pixano shows them: a TIFF is
  not turned as its orientation says, nor inverted where 0 is white. The server reads the tags of a
  TIFF as Pixano's browser reads them, the first entry of a repeated tag counting, and refuses one
  whose tags the browser cannot read, such as one without its width. It reads each strip or tile
  from the bytes that its byte count gives, cut at the end of the file. It reads an uncompressed
  TIFF itself, and decompresses an LZW, Deflate or PackBits one through libtiff, then undoes its
  predictor and reads its byte order itself: every type of numbers, in strips or in tiles, in
  either byte order and either fill order, classic TIFF or BigTIFF. It refuses any other
  compression, such as JPEG, LZMA, ZSTD or LERC, with a message that says to save it without
  compression, or with LZW, Deflate or PackBits. It reads a `.npy` of the versions 1.0, 2.0 and 3.0.
  It reads a PNG from its first IHDR chunk and its IDAT chunks, whatever its other chunks hold,
  checks its IHDR chunk as libpng does, and checks its image data as zlib reads a whole stream in
  one call before Pillow decodes it. It refuses one whose image data stops before the rows that its
  header says, where Pillow would give 0 for numbers that the file does not store, one whose data
  breaks or whose Adler-32 is wrong, wherever its bytes lie, and one that Pillow cannot decode, with
  a message that says to save it again. Every refusal of a value image says how to save the file.
  The pixel limit of the media policy alone bounds a value image, checked before any pixel is
  decoded, whatever Pillow's own limit says. A `VideoReader` reads the frames of a video, from its
  first frame of two different values on one range, and `list_frames` lists the frames of a
  folder, its value images only when it holds no ordinary one. See §2.9 of the custom model
  specification.
- **Exact numbers.** The numbers of the pixel values and of the ranges keep their exact value: a
  whole number stays an `int`, and JSON writes one beyond ±9007199254740991 as the string of its
  digits, which reads back as that whole number.
- **The first-party models read value images.** `Sam2ImageModel` and `Sam2VideoModel`
  (`pixano-inference-sam`), `OpenClipEmbeddingModel` (`pixano-inference-clip`),
  `GroundingDINOModel` (`pixano-inference-grounding-dino`), `TransformersVLMModel`
  (`pixano-inference-transformers-vlm`) and `VLLMVLMModel` (`pixano-inference-vllm`), and the
  `YOLOModel`, `YOLOByteTrackModel` and `NumpyDetector` examples, are made for photos. Each gets a
  value image in gray, on the `range` of the call, else on the image's automatic range, and the
  frames of a video as a `VideoReader` reads them. An ordinary image reaches each of them with the
  pixels that 0.7.1 gave it. Each answer gives `media` when the model reads its images itself, and
  a tracker also gives the `range` of the video. A tracking call on a video file, which SAM 2 and
  Ultralytics decode themselves, gives neither. In a folder given as a video, `YOLOByteTrackModel`
  still takes its `.jpg`, `.jpeg`, `.png`, `.bmp` and `.webp` files as frames, and `Sam2VideoModel`
  its `.jpg` files at any depth, or, in a folder that holds none, its PNGs that are value images. A
  folder that holds no ordinary image has its `.npy`, `.tif` and `.tiff` files as frames, and one
  that holds a `.npy` and a `.tif` of one name is refused.

### Changed

- **`NPY` joins the image formats allowed by default** (`PIXANO_INFERENCE_MEDIA_ALLOWED_IMAGE_FORMATS`).
  A deployment that sets the list keeps it, and refuses a `.npy` unless the list names `NPY`.
- **`VLLMVLMModel` reads the images of its messages under the media policy**
  (`pixano-inference-vllm`). The server fetches each http(s) image once and hands vLLM a `data:`
  URI of the bytes that it read, the PNG of the gray image for a value image, so vLLM fetches
  nothing itself. It reads a `file:` URL too when its path is under `PIXANO_INFERENCE_MEDIA_ROOTS`.
  A host that the policy refuses, such as a private address that
  `PIXANO_INFERENCE_MEDIA_URL_HOST_ALLOWLIST` does not name, a format outside
  `PIXANO_INFERENCE_MEDIA_ALLOWED_IMAGE_FORMATS`, or an image over the byte or the pixel cap now
  fails the call, where 0.7.1 left the image to vLLM. Any other `file:` URL still goes to vLLM
  unread, for its own `allowed_local_media_path`.

### Fixed

- **The Docker image installs torch below 2.16,** from the torch index, and from PyPI too when
  `TORCH_INDEX_URL` is empty and the image bundles SAM 2. torch 2.16 removed `torch.jit.script`,
  which sam-2 calls: in an image built with it, `Sam2ImageModel` did not load.

### Packaging / CI

- **Contract 0.8.** The core is `0.8.0`. The model packages (`pixano-inference-sam`,
  `pixano-inference-clip`, `pixano-inference-grounding-dino`, `pixano-inference-transformers-vlm`
  and `pixano-inference-vllm`) are `0.3.0` and pin the core to `>= 0.8.0, < 0.9.0`, as do the two
  examples, now `0.2.0`. The torch helpers and the deprecated `pixano-inference-client` alias
  change only their pin, to `>= 0.7.0, < 0.9.0`, and are `0.2.1`.

## [0.7.1] - 2026-10-08

An additive release: no wire field is removed or renamed, and a model package written against
0.7.0 keeps working unchanged.

### Added

- **A model describes how it is called.** `GET /v1/models` (and the response of `POST /v1/models`)
  carries an `interface` per model: a typed, per-capability descriptor the model declares through
  the new `InferenceModel.interface` property (`TrackingInterface`, `DetectionInterface`,
  `SegmentationInterface`, `VLMInterface`, `EmbeddingInterface`, `NERInterface` in
  `pixano_inference.schemas`, told apart by their `capability`). A tracker says which prompts a
  keyframe may carry and whether it accepts a prompt-free request; a detector says whether it
  detects the classes the request names or has its own class set, and which; and so on, so a
  client knows how to call a given model and what to show for it, where the capability alone
  said neither. The server fetches it once per deployment, after `load_model()`, with a bounded
  wait that never fails a deploy; a model that declares none, or a model package that predates
  the field, is listed with `interface: null`. See §2.11 of the custom model specification.
- **The first-party models declare theirs.** `Sam2VideoModel` takes `points`, `box` or `mask`
  keyframes and honours the interval; `YOLOByteTrackModel` is `promptFree` with the detector's
  `classNames`; `Sam2ImageModel` returns candidate masks and reusable embeddings;
  `GroundingDINOModel` is open-vocabulary with box and text thresholds; `OpenClipEmbeddingModel`
  embeds images and text and reports its `dim`; the Transformers and vLLM VLMs say which prompt
  forms they accept; the YOLO and numpy example detectors publish their class set. The model
  packages are `0.2.1` and require `pixano-inference >= 0.7.1`.

### Changed

- **The job payload is typed.** `JobStatus.data` is a `TrackingOutput | None` (jobs run tracking
  requests, and the server already sent exactly that output), so a client reads
  `job.data.frames` as it does `response.data` from the synchronous route instead of re-validating
  a `dict`. `JobStatus` also carries the `timestamp` the server always sent, and the job routes
  declare it as their response model, so `docs/openapi.json` now describes them. The wire shape is
  unchanged.

### Fixed

- A successful response whose body did not match its schema escaped the client as a raw
  `pydantic.ValidationError`, unlike every other failure. Both clients now raise
  `PixanoInferenceError` with the code `invalid_response` (the status code, the request id and a
  summary of the fields that do not match), for the inference, job and admin calls alike, so a
  caller handles one exception type.

## [0.7.0] - 2026-10-06

The wire contract moves back into the core, and the server becomes an extra: one distribution owns
the model `Input`/`Output` types, the model API and the client, and an application that only calls
a server installs it without Ray or FastAPI.

> **Upgrading:** to run a server, install a model extra as before (`pixano-inference[sam]`, ...) or
> `pixano-inference[server]` for your own models. Applications that call a server replace
> `pixano-inference-client` with `pixano-inference` and import from `pixano_inference.client` and
> `pixano_inference.schemas`.

### ⚠️ Breaking changes

- **The server is the `server` extra.** `pip install pixano-inference` installs the client, the
  wire schemas and the model API on httpx, pydantic and numpy only. Ray Serve, FastAPI, uvicorn
  and the `pixano-inference` command come with `pixano-inference[server]`; mask encoding and
  decoding (Pillow, pycocotools) with `pixano-inference[masks]`, which `server` includes. Every
  first-party model package depends on `pixano-inference[server]`, so
  `pip install "pixano-inference[sam]"` still yields a working server. A custom model package
  that pins plain `pixano-inference` must switch to `pixano-inference[server]` to keep one.
  Without the extra, the `pixano-inference` command prints how to install it.
- **The wire contract and the client are defined in the core again.** The capability
  `Input`/`Output` types, `NDArray`, `CompressedRLE`, the request/response envelopes and the
  admin/job types live in `pixano_inference.schemas`, and the HTTP client in
  `pixano_inference.client`; `pixano_inference.models` re-exports the I/O types next to the
  capability base classes. In 0.6 they were owned and versioned by `pixano-inference-client`,
  so the contract a model implements was pinned by a package the model packages never named.
  The core no longer depends on `pixano-inference-client`. The camelCase base model
  (`CamelModel` in 0.6) is private to the schemas (`_BaseModel`) and no longer exported.
- **`pixano-inference-client` is a deprecated alias.** Version 0.2.0 depends on
  `pixano-inference >= 0.7, < 0.8` and re-exports the same names as 0.1.0, with a
  `DeprecationWarning` on import. Import from `pixano_inference.client` and
  `pixano_inference.schemas` instead. Do not combine `pixano-inference-client` 0.1 with
  `pixano-inference` 0.7: each would carry its own copy of the wire types.

- **`TrackingOutput` is grouped by frame.** The response of `/v1/inference/tracking` (and the
  `data` of a tracking job) is `{"frames": [{"frameIndex", "objects": [{"trackId", "box",
"score", "class", "mask"}]}]}` instead of the parallel `objectsIds` / `frameIndexes` / `masks`
  lists. Each frame lists the objects tracked in it; SAM2 fills `mask`, and `trackId` is the
  object ID of the request. A consumer reads `frames[].objects[]`, or `TrackingOutput.tracks()`
  for the same result grouped by track.

### Added

- **Multi-object tracking by detection.** The tracking output can carry what a
  ByteTrack-style model produces: any number of tracks, each with a bounding box
  (`[x1, y1, x2, y2]` in pixels), a score and a class per frame, with or without a mask. A
  tracking request no longer has to name objects: `objectsIds`, `frameIndexes` and `keyframes`
  are optional, and `classes` and `boxThreshold` select what a prompt-free model detects and
  tracks. Prompted requests are validated as before, and a request with prompts but no object
  ID is now rejected with a 422 when it is parsed (it failed inside the route before).
  `Sam2VideoModel` still requires prompts.
- **YOLO + ByteTrack example.** `examples/yolo` ships `YOLOByteTrackModel`, a tracking-by-detection
  model built on the track mode of Ultralytics: it takes a list of frames or a single video and
  returns the box, score and class of every track, frame by frame. `config_tracking.py` and
  `test_tracking.py` deploy and call it.

### Changed

- `ResourceConfig`, `AutoscalingConfig` and `ModelDeploymentConfig` live in
  `pixano_inference.configs` (still importable from `pixano_inference.ray.config`), so a model
  package no longer imports the Ray layer to type its constructor.
- Each capability is declared once, in `pixano_inference.models.capabilities.CAPABILITIES`: its
  model base class, `Input`/`Output` types, request and response, default timeout and binary
  upload field. The `/v1/inference/*` routes, the capability of a model class and the default
  timeouts are derived from that table instead of being repeated by hand, with the same routes
  and schemas.
- `InferenceModel` is generic in its input and output types, and each capability base class
  fixes them (`DetectionModel` is `InferenceModel[DetectionInput, DetectionOutput]`) instead of
  re-declaring `predict` with a narrower signature. Existing models need no change.

### Fixed

- A base64 data URI whose media subtype contains a digit or `+`, `.`, `-` was not recognised as
  base64 and was treated as a file path, so a video sent as `data:video/mp4;base64,...` was
  rejected. Any `type/subtype` is now accepted.
- `POST /v1/inference/detection/binary` and `/vlm/binary` failed with a 500 on any real image:
  `DetectionInput.image` and `VLMInput.images` did not accept bytes. Both now do, like the
  segmentation, embedding and tracking inputs, and the OpenAPI schema lists the binary form.
- A `/binary` upload rejected by validation returned a 500 instead of a 422, because the error
  body echoed the uploaded bytes and could not be encoded as JSON. The error no longer includes
  the input.

### Packaging / CI

- **Contract 0.7.** The core is `0.7.0`; the model packages and the torch helpers are `0.2.0` and
  pin the core to `>= 0.7.0, < 0.8.0`. A test (`tests/test_release_pins.py`) fails when a package
  under `packages/` or `examples/` pins a range that excludes the current core.
- The release workflow publishes the model packages, then the core, then the
  `pixano-inference-client` alias.
- CI installs the base distribution alone (`light_install`) and checks that the server stack is
  absent, that the client, schemas, model API and configs import, and that the command reports
  the missing extra. `pixano-inference-torch` depends on the base install only.

## [0.6.0] - 2026-09-23

Major release. The serving stack is rebuilt on **real Ray Serve** behind a versioned, camelCase
**`/v1`** HTTP API, with a security baseline, a standalone client distribution, single-node
Docker deployment and observability. The core is now the contract only: it ships no model and
depends on no ML framework, not even through an extra. Every model is a self-contained package
with its own `pyproject.toml`, `uv.lock` and tests, plugged in at runtime.

> **Upgrading:** the HTTP API and the Python client are intentionally breaking. Server operators
> install `pixano-inference` plus one extra per model (`[sam]`, `[clip]`, `[grounding-dino]`,
> `[transformers-vlm]`, `[vllm]`); apps that only _call_ a server install the lightweight
> **`pixano-inference-client`** instead.

### ⚠️ Breaking changes

- **Versioned `/v1` API.** All inference/admin/service routes live under `/v1`, are typed
  (`response_model`), and are **camelCase on the wire** (snake_case stays in Python). Errors use
  a single envelope `{"error": {code, message, requestId}}`; 500s never leak exception text. The
  old unversioned, snake_case routes are removed.
- **Binary `NDArray` wire format.** Arrays serialize as `{shape, dtype, data}` (base64 raw
  bytes) instead of JSON float lists — orders of magnitude smaller for embeddings/masks.
- **Client rewritten and split out.** `PixanoInferenceClient` / `SyncPixanoInferenceClient`
  (httpx-only: pooled transport, retries/backoff, API key, typed methods, jobs) now ship as a
  **separate `pixano-inference-client` distribution** (deps: httpx/pydantic/numpy only — no Ray,
  FastAPI, or torch). `from pixano_inference.client import PixanoInferenceClient` still works
  when the full package is installed.
- **Every model is a separate package**, discovered through the `pixano_inference.models` entry
  point: `pixano-inference-sam` (SAM2 image and video), `pixano-inference-clip`,
  `pixano-inference-grounding-dino`, `pixano-inference-transformers-vlm` and
  `pixano-inference-vllm`. The core bundles none of them. Extras map to those packages:
  `pip install pixano-inference[sam]` (was `[sam2]`/`[sam3]`), `[clip]`, `[grounding-dino]` and
  `[transformers-vlm]` (replace `[transformers]`), `[vllm]`; `[torch]` installs the
  `pixano-inference-torch` helpers. The `jax`, `tensorflow`, `mlx` and `ultralytics` extras are
  gone. Model-specific params are imported from their package
  (`from pixano_inference_grounding_dino import GroundingDINOParams`), no longer from
  `pixano_inference.configs`; model class names are unchanged, so configs that reference a
  model by name keep working once its package is installed.
- **Framework-free core.** The core depends on numpy only. The PyTorch helpers
  (`resolve_device`, `resolve_torch_dtype`, `should_compile`, tensor conversions) live in
  `pixano-inference-torch`, and `pixano_inference.utils` no longer exposes the per-framework
  `is_*_installed` / `assert_*_installed` helpers (the generic `is_package_installed` /
  `assert_package_installed` remain).
- **Custom models are installable plugin packages** that follow the
  [custom model specification](docs/ray_serve/custom_model_spec.md). The broken
  `--module-path` flag is removed.
- **Secure defaults.** The server binds `127.0.0.1` by default; exposing it externally requires
  configuring API keys. Request images must be in `media_allowed_image_formats` (default JPEG,
  JPEG2000, PNG, BMP, GIF, TIFF, WEBP; empty accepts anything Pillow supports) and under
  `media_max_image_pixels` (default 100M).

### Added

- **Real Ray Serve backend** — working autoscaling, replicas, `@serve.batch`, health checks, and
  crash-restarts; one Serve app per model; graceful lifecycle (SIGTERM drain); pre-flight
  resource checks; runtime deploy/undeploy admin routes (`POST /v1/models`, so `--config` is
  optional); an async `JobManager` (TTL + bounded) for long-running tracking jobs;
  per-capability inference timeouts (504 on hang).
- **Bounded, interruptible startup.** Ctrl-C works during startup, and every wait on Ray is
  bounded (`serve_start_timeout_s`, `deploy_timeout_s`) with a diagnostic pointing at the raylet
  log instead of hanging forever when a node dies.
- **`--num-gpus` CLI flag**, to pin the GPU count when Ray's accelerator autodetection is wrong.
- **Embedding capability** — one `embedding` capability that maps image **or** text into a shared
  CLIP space, plus the `pixano-inference-clip` package (MobileCLIP2 via open_clip, CPU-friendly).
- **NER capability.**
- **Security baseline** — optional API-key auth (`X-API-Key` / Bearer, constant-time), optional
  CORS, request body-size limits, and an SSRF-guarded media resolver (`MediaPolicy`: http/https
  only, private/loopback/link-local blocks with allowlist, timeouts, streamed size caps,
  redirect re-validation, media-root path containment, image format allowlist and pixel cap).
- **Install from source, publishing optional.** A model package installs from a local
  directory, a (private) git repository, a `#subdirectory=` of a monorepo, or a directory of
  wheels; `uv` follows the package's `[tool.uv.sources]` to the core it depends on.
- **Docker deployment** — multi-stage `Dockerfile` (CUDA torch wheels, non-root, `HF_HOME`
  volume, healthcheck) and `docker-compose.yml`; build args `TORCH_INDEX_URL`, `MODEL_PACKAGES`
  (which model packages to bundle), `EXTRA_PACKAGES` (a private model from a git URL or an index)
  and `INSTALL_EXAMPLE`; the runtime image ships `git` so a derived image can `pip install` a
  private model.
- **Plugin diagnostics.** Discovery logs which model plugins loaded, and an unknown
  `model_class` error lists the registered classes and the plugins that failed to load, with
  the reason.
- **Observability** — `X-Request-ID` propagation middleware, Prometheus HTTP metrics at
  `/v1/metrics`, and request-id-aware logging (`configure_logging`, plain or JSON).
- **Committed OpenAPI schema** (`docs/openapi.json`) with a generator, kept in sync by CI — a
  stable source for generated frontend types.
- **`scripts/load_test.py`** — an async load generator reporting throughput and latency
  percentiles.
- **Custom model specification** (`docs/ray_serve/custom_model_spec.md`), with
  `examples/numpy_detector` as the reference implementation, alongside the guide.
- **New distributions:** `pixano-inference-client`, `pixano-inference-torch`,
  `pixano-inference-sam`, `pixano-inference-clip`, `pixano-inference-grounding-dino`,
  `pixano-inference-transformers-vlm`, `pixano-inference-vllm`.

### Changed

- `torch.compile` on the transformers-based models is gated (explicit flag, else auto = GPU
  only) — it was compiling unconditionally, a slow no-win or outright failure on CPU.
- `/ready` returns 503 unless every configured model is `RUNNING`; `/health` is a cheap liveness
  probe; `/info` reports live cluster/model status.
- Dependencies raised past published advisories (154 of the 158 Dependabot alerts on the
  previous lock): `ray[serve] >= 2.56`, `transformers >= 5.10`, `vllm >= 0.28`, `Pillow >= 12.3`,
  `python-multipart >= 0.0.30`, `pydantic-settings >= 2.14.2`, `requests >= 2.33`,
  `python-dotenv >= 1.2.2`. The server's `numpy < 2` cap is lifted: server and client accept
  `numpy >= 1.26, < 3`.

### Fixed

- Plugin param defaults now resolve when a model is referenced from a config file (previously the
  replica failed at load with `KeyError` on a defaulted param such as the checkpoint path).
- The `/v1` error envelope JSON-encodes validation error context (a raised `ValueError` no longer
  500s the handler).
- `GroundingDINOModel` called `post_process_grounded_object_detection` with `box_threshold`,
  which transformers no longer accepts (every detection raised `TypeError`).
- `TransformersVLMModel` passed the prompt where processors expect images, and its generic
  fallback used `AutoModelForVision2Seq`, removed in transformers 5
  (now `AutoModelForImageTextToText`).
- `VLLMVLMModel` passed a `device` argument that `vllm.LLM` rejects.

### Packaging / CI

- Published wheels are PyPI-clean (no direct/VCS references); the git-only `sam-2` dependency
  lives in the SAM package's dev group and the Docker image only. The core sdist contains the
  core sources only. Model packages pin the core to `>= 0.6.0, < 0.7.0`, and the core pins the
  client to `>= 0.1.0, < 0.2.0`: a package never resolves a core of another contract.
- CI tests the core with no ML framework installed, every model package from its own lock file
  and environment, a Ray Serve integration job, the three install-from-source paths, the
  standalone client, the OpenAPI schema and a Docker build-and-smoke. The release workflow
  publishes all nine distributions and refuses a tag that does not match `__version__`
  (see `RELEASING.md`).

[0.7.1]: https://github.com/pixano/pixano-inference/releases/tag/v0.7.1
[0.7.0]: https://github.com/pixano/pixano-inference/releases/tag/v0.7.0
[0.6.0]: https://github.com/pixano/pixano-inference/releases/tag/v0.6.0
