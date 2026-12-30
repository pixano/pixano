# Pixano-Inference Guidelines

## Project Overview

Pixano-Inference serves AI models for Pixano through Ray Serve, a REST API, and a Python client. The core has no ML framework dependency; model implementations are installed as separate plugin packages.

## Project Structure & Module Organization

This directory contains the core Python distribution, independent packages under `packages/`, and example plugins under `examples/`. Every path below is relative to it.

- `src/pixano_inference/api/v1/`: FastAPI routes, request handling, and API schemas.
- `src/pixano_inference/ray/`: Ray Serve application, deployments, configuration, and server lifecycle.
- `src/pixano_inference/models/`: capability base classes and model registry; concrete models live in plugin packages.
- `src/pixano_inference/schemas/`: the wire contract (capability input/output types, requests and responses, `NDArray`, `CompressedRLE`); it imports nothing else from the project.
- `src/pixano_inference/configs/`: model and deployment configuration.
- `src/pixano_inference/client.py`: HTTP client; it depends on the schemas only.
- `src/pixano_inference/plugins.py`: discovery through the `pixano_inference.models` entry-point group.
- `src/pixano_inference/main.py`: Typer CLI entry point; `cli.py` launches it and reports a missing `server` extra.
- `src/pixano_inference/utils/`: media loading, media security, and other shared helpers.
- `packages/pixano-inference-client/`: deprecated alias that re-exports the client and the schemas from the core.
- `packages/pixano-inference-torch/`: optional PyTorch helpers.
- Other `packages/pixano-inference-*/` directories: SAM2, CLIP, Grounding DINO, Transformers VLM, and vLLM implementations.
- `tests/`: core unit tests and Ray Serve integration tests; package tests live alongside their own packages.
- `examples/numpy_detector/` and `examples/yolo/`: reference custom model packages.
- `docs/` and `mkdocs.yml`: MkDocs documentation; `scripts/gen_openapi.py` generates `docs/openapi.json`.
- `Dockerfile`, `docker/`, and `docker-compose.yml`: container setup and example deployment configurations.

Before changing plugin discovery or implementing a model, read the [custom model specification](docs/ray_serve/custom_model_spec.md) and [custom models guide](docs/ray_serve/custom_models.md).

## Tech Stack & Package Boundaries

Python 3.10–3.13, FastAPI, Pydantic v2, Ray Serve, and Typer form the server stack. Use `uv` for dependency management and Hatchling for builds. Documentation uses MkDocs Material.

- Keep the core free of ML frameworks such as PyTorch, TensorFlow, JAX, MLX, Transformers, and vLLM.
- Keep the base install (no extra) usable without Ray, FastAPI, Pillow, or an ML framework: `schemas`, `models`, `configs`, `client`, `plugins`, and `utils` must import with httpx, pydantic, and numpy only. The server stack belongs to the `server` extra; only `ray/`, `api/`, `jobs.py`, `main.py`, `security.py`, `observability.py`, and `server_settings.py` may import it.
- Keep the layers apart: `schemas` imports no other project module, the client imports `schemas` only, and model packages import `models`, `configs`, and `schemas`, never `pixano_inference.ray`.
- Declare model dependencies in the model package's `pyproject.toml`. Model packages must not import other model packages.
- Discover models through entry points and registration decorators. Import frameworks lazily inside model lifecycle methods, as specified in the model contract.
- Use the shared media-loading helpers so model inputs follow the server's URL, local-path, and size policies.

## Build, Test, and Development Commands

Run these commands from this directory, `packages/pixano-inference/`, unless stated otherwise. Install the core development environment and start a CPU server with the NumPy example model:

```sh
uv sync
uv run pixano-inference --config docker/models.numpy.py --num-gpus 0
```

The default server address is `http://127.0.0.1:7463`; readiness is exposed at `/v1/ready`. The default development group installs the NumPy example plugin without an ML framework.

Run core unit tests and, when relevant, the separate integration suite:

```sh
uv run pytest --cov=pixano_inference -m "not integration" tests/
uv run pytest -m integration tests/integration/
```

Develop model packages in their own environments. For example:

```sh
uv run --project packages/pixano-inference-sam pytest packages/pixano-inference-sam/tests/
```

Read the affected package's README and `pyproject.toml` for framework, platform, and model-weight requirements. Package CI uses CPU dependencies where possible and mocks vLLM; follow [`.github/workflows/inference.yml`](../../.github/workflows/inference.yml) when reproducing those environments.

Build the core distribution and documentation:

```sh
uv build
uv run mkdocs build
```

After changing API routes or wire schemas, regenerate and check the OpenAPI document using the locked root environment:

```sh
uv run python scripts/gen_openapi.py
uv run python scripts/gen_openapi.py --check
```

Follow [RELEASING.md](RELEASING.md) for package versions, dependency compatibility pins, and release steps.

## Coding Style & Naming Conventions

Ruff enforces Python formatting and lint rules: a 119-character line limit, double quotes, and Google-style docstrings. Use `snake_case` for functions and modules and `PascalCase` for classes. Follow the existing typed interfaces and Pydantic schema patterns.

Preserve the CEA-LIST copyright and CeCILL-C license headers in Python, YAML, and Markdown files. `check_license_header.py` defines the required headers and exceptions. Top-level Markdown and YAML and documentation Markdown are formatted with Prettier 2.8.8 in CI.

## Testing Guidelines

Add or update tests for behavior changes in the matching `tests/` directory. Use `test_*.py` names. Keep framework-dependent tests in the affected package and use lightweight fakes for core unit tests.

Tests marked `integration` start a real local Ray Serve runtime. The core integration suite uses CPU-only NumPy models; model-package integration tests may need additional dependencies or downloaded weights. Check the affected tests before running them.

Preserve the framework-free core and light-install checks in `tests/test_core_framework_free.py`, `tests/test_light_imports.py`, and `tests/test_light_install.py`. Validate the base install in an environment containing only the core without extras and its test dependencies, following the `light_install` CI job.

Run checks relevant to the change and report any checks that could not run. Documentation-only changes need formatting and license-header checks, rather than model inference tests.

## Git Workflow, Pull Requests and Pre-commit Hooks

They are the ones of the whole repository: see the [`AGENTS.md`](../../AGENTS.md) at its root. One exception, the changelog: a change to these packages goes under `[Unreleased]` in the `CHANGELOG.md` of this directory, as [RELEASING.md](RELEASING.md) expects. Add a fragment to the root `changelog.d/` too when it changes something for the users of Pixano. The pre-commit hooks run from there too, with a mypy run and a license-header check of their own for this directory.
