<div align="center">

<img src="https://raw.githubusercontent.com/pixano/pixano/main/docs-astro/public/assets/pixano_wide.png" alt="Pixano" height="100"/>

<br/>
<br/>

**Data-centric AI building blocks for computer vision applications**

**_Under active development, subject to API change_**

[![GitHub version](https://img.shields.io/github/v/release/pixano/pixano?label=release&logo=github)](https://github.com/pixano/pixano/releases)
[![PyPI version](https://img.shields.io/pypi/v/pixano?label=release&logo=pypi&logoColor=white)](https://pypi.org/project/pixano/)
[![Docker](https://img.shields.io/docker/v/pixano/pixano?sort=semver&label=release&logo=docker&logoColor=white)](https://hub.docker.com/r/pixano/pixano/)
[![Coverage](https://img.shields.io/codecov/c/github/pixano/pixano/main?logo=codecov&logoColor=white)](https://codecov.io/github/pixano/pixano)
[![Tests](https://img.shields.io/github/actions/workflow/status/pixano/pixano/backend.yml?label=tests&branch=main)](https://github.com/pixano/pixano/actions/workflows/backend.yml)
[![Documentation](https://img.shields.io/website?url=https%3A%2F%2Fpixano.github.io%2Fpixano%2F&up_message=online&down_message=offline&label=docs)](https://pixano.github.io/pixano/)
[![Python version](https://img.shields.io/pypi/pyversions/pixano?color=blue&logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-CeCILL--C-blue.svg)](LICENSE)

</div>

<hr />

Pixano is an open-source tool by CEA List for exploring and annotating your dataset using AI features:

- **Fast dataset navigation** using the the modern storage format _Lance_
- **Multi-view datasets** support for _text_, _images_ and _videos_, and soon for _3D point clouds_
- **Import and export** support for dataset formats like _COCO_
- **Semantic search** using models like _CLIP_
- **Smart segmentation** using models like _SAM_

# Installing Pixano

## Production

We recommend installing the published Pixano package in a dedicated Python virtual environment (Python >= 3.10, < 3.14).

For example, with <a href="https://conda.io/projects/conda/en/latest/user-guide/install/index.html" target="_blank">conda</a>:

```shell
conda create -n pixano_env python=3.10
conda activate pixano_env
```

Then, install Pixano with pip:

```shell
pip install pixano
```

Create a data directory and start the Pixano server, then open http://127.0.0.1:7492:

```shell
pixano init ./my_data
pixano server run ./my_data
```

Pixano is also available on the [Docker Hub](https://hub.docker.com/r/pixano/pixano) for official releases:

```shell
docker pull pixano/pixano:stable
mkdir -p my_data
docker run --rm -e DATA_DIR=/library -v "$(pwd)/my_data:/library" pixano/pixano:stable pixano init /library
docker run -d --name pixano -e DATA_DIR=/library -p 7492:7492 -v "$(pwd)/my_data:/library" pixano/pixano:stable
```

`my_data` is a folder on your machine where Pixano keeps your datasets. The container does not run as root: on Linux it writes there as user 1000, so if your own user has another number (`id -u`), add `--user "$(id -u):$(id -g)"` to both `docker run` commands.

`pixano init` creates the database that Pixano keeps in `my_data`, or upgrades it. Run it once at the install, and again after each upgrade of Pixano, before you start the server.

## Development (from source)

To run the latest version of Pixano from source, you need [uv](https://docs.astral.sh/uv/). Install it if you haven't already:

```shell
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Then, clone the repository and install all dependencies:

```shell
git clone https://github.com/pixano/pixano.git
cd pixano
uv sync
```

This installs the project in editable mode with all dependencies pinned via `uv.lock`. Your local changes are taken into account each time you run your environment.

Build the frontend UI assets:

```shell
pnpm -C ui install
pnpm -C ui/apps/pixano run build
```

Create a data directory and start the Pixano server:

```shell
uv run pixano init ./my_data
uv run pixano server run ./my_data
```

For the other development commands (the frontend dev servers, the tests), see [AGENTS.md](AGENTS.md#build-test-and-development-commands). To contribute, read [CONTRIBUTING.md](CONTRIBUTING.md): its rules, and how to format and lint the code.

# Using Pixano

Please refer to our <a href="https://pixano.github.io/pixano/getting_started/" target="_blank">Getting started</a> guide for information on how to launch and use the Pixano app, and how to create and use Pixano datasets.

# Contributing

Please refer to our [CONTRIBUTING.md](CONTRIBUTING.md) for information on running Pixano locally and guidelines on how to publish your contributions.

# License

Pixano is licensed under the [CeCILL-C license](LICENSE).
