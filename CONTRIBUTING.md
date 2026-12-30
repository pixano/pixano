# Contributing to Pixano

Thank you for your interest in Pixano! Here you will find information on running Pixano locally and guidelines on how to publish your contributions.

## Getting started

### Issue and suggestions

If you find a bug or you think of some missing features that could be useful while using Pixano, please [open an issue](https://github.com/pixano/pixano/issues)!

### Modifications

To contribute more actively to the project, you are welcome to develop the fix or the feature you have in mind, and [create a pull request](https://github.com/pixano/pixano/pulls)!

Pull requests target the `main` branch. [RELEASING.md](./RELEASING.md) describes how branches, versions, and releases are managed.

And if you want to change the application to your liking, feel free to [fork this repository](https://github.com/pixano/pixano/fork)!

## Changing a specification

The specifications in [`specs/`](./specs/README.md) say what Pixano is and how it is built. The code follows them, so a specification never changes in the same pull request as code:

1. Open a pull request that changes only `specs/`, and give it the `spec-change` label. Say what changes, why, and which code will rely on it.
2. Discuss it with the developers, in the pull request.
3. The tech lead approves it. [`.github/CODEOWNERS`](./.github/CODEOWNERS) asks for this review.
4. Once it is merged, write the code in another pull request, and cite the rules it follows.

The `Specs` check fails a pull request that changes a specification together with anything else, or without the label.

A user story is the one exception. The stories in [`specs/stories/`](./specs/stories/README.md) say what Pixano must do for the people who use it, and the product owner writes them in Gherkin. A story file, `specs/stories/US-<n>-<slug>.feature`, changes in the same pull request as its tests or its code, without the label, and only as [the story rules](./specs/stories/README.md) allow. Everything else under `specs/` stays a specification, the story rules and their template included.

When your change needs a design decision that no specification states, ask before writing the code. [`specs/README.md`](./specs/README.md) has the full rules, the index of the specifications and their template.

## Running Pixano locally

To develop Pixano, run it from a clone of this repository. You need [uv](https://docs.astral.sh/uv/), Node.js 23 (the version CI uses) and pnpm 10.4.1 (the `packageManager` of `ui/package.json`).

- [README.md](./README.md#development-from-source) installs the dependencies, builds the interface and starts the server.
- [AGENTS.md](./AGENTS.md#build-test-and-development-commands) has the other development commands: the frontend dev servers, the whole stack with Docker Compose, and the worker.

`pixano server run` serves the interface as it was last built. To see a frontend change as you make it, run the dev server of the app you work on, next to the server.

`pixano server run` does not reload the Python code. To restart the API on each change to it, run the app factory with uvicorn in place of `pixano server run`, on a data directory that `pixano init` has set up:

```bash
uv run pixano init ./my_data
DATA_DIR=./my_data uv run uvicorn pixano.api.main:create_app --factory --reload --port 7492
```

It serves the API only, with no page at `/`: open the app through the dev server of the legacy app, which sends its API calls to port 7492.

## Testing the code

Add or update tests with the code you change:

- Backend tests are `test_*.py` files under `tests/`, run with pytest.
- The worker, in `packages/pixano-worker/`, has its own test suite.
- Frontend tests are Vitest files, `*.test.ts`, in `__tests__` folders next to the code.

Some tests need a live PostgreSQL, and the tests marked `e2e` need a live inference server. [AGENTS.md](./AGENTS.md#build-test-and-development-commands) gives the command for each suite, and how to set up a test database.

## Formatting and linting the code

### Backend

We format and lint backend files (Python, Jupyter notebooks) with **Ruff**.

You can install the [Visual Studio Extension](https://marketplace.visualstudio.com/items?itemName=charliermarsh.ruff) and set it to format files automatically on save with the following configuration in your VSCode `settings.json`:

```json
{
  "notebook.formatOnSave.enabled": true,
  "notebook.codeActionsOnSave": {
    "notebook.source.fixAll": "explicit",
    "notebook.source.organizeImports": "explicit"
  },
  "[python]": {
    "editor.formatOnSave": true,
    "editor.codeActionsOnSave": {
      "source.fixAll": "explicit",
      "source.organizeImports": "explicit"
    },
    "editor.defaultFormatter": "charliermarsh.ruff"
  }
}
```

You can also use our **pre-commit** configuration to format and lint all backend files before commiting your changes:

```bash
uv tool run pre-commit run --all-files
```

You can also install the pre-commit hook if you want it to run automatically on `git commit`:

```bash
uv tool install pre-commit
pre-commit install
```

If this command fails and/or format some files, you need to `git add` the files that you manually fixed and/or were modified by `pre-commit` before trying to commit again.

### Frontend

We format frontend files (Typescript, Javascript, Svelte, HTML, CSS, JSON, YAML, Markdown) with the **Prettier formatter**.

You can install the <a href="https://marketplace.visualstudio.com/items?itemName=esbenp.prettier-vscode" target="_blank">Visual Studio Extension</a> (and <a href="https://marketplace.visualstudio.com/items?itemName=svelte.svelte-vscode
" target="_blank">this Extension</a> for Svelte) and set them to format files automatically on save with the following configuration in your VSCode `settings.json`:

```json
{
  "[svelte]": {
    "editor.defaultFormatter": "svelte.svelte-vscode",
    "editor.formatOnSave": true
  },
  "[javascript]": {
    "editor.defaultFormatter": "esbenp.prettier-vscode",
    "editor.formatOnSave": true
  },
  "[typescript]": {
    "editor.defaultFormatter": "esbenp.prettier-vscode",
    "editor.formatOnSave": true
  },
  "[typescriptreact]": {
    "editor.defaultFormatter": "esbenp.prettier-vscode",
    "editor.formatOnSave": true
  },
  "[jsonc]": {
    "editor.defaultFormatter": "esbenp.prettier-vscode",
    "editor.formatOnSave": true
  },
  "[json]": {
    "editor.defaultFormatter": "esbenp.prettier-vscode",
    "editor.formatOnSave": true
  },
  "[markdown]": {
    "editor.defaultFormatter": "esbenp.prettier-vscode",
    "editor.formatOnSave": true
  },
  "[yaml]": {
    "editor.defaultFormatter": "esbenp.prettier-vscode",
    "editor.formatOnSave": true
  },
  "[github-actions-workflow]": {
    "editor.defaultFormatter": "esbenp.prettier-vscode",
    "editor.formatOnSave": true
  },
  "[html]": {
    "editor.defaultFormatter": "esbenp.prettier-vscode",
    "editor.formatOnSave": true
  },
  "[css]": {
    "editor.defaultFormatter": "esbenp.prettier-vscode",
    "editor.formatOnSave": true
  }
}
```

You can also use the command lines we have set up to format and lint all frontend files before commiting your changes:

```bash
cd ui/
pnpm exec prettier --check --ignore-unknown --write apps/pixano
pnpm format
pnpm lint
pnpm -C apps/pixano run check
```
