# Pixano frontends

This folder is a pnpm and Turbo workspace. It holds the two frontends of Pixano:

- `apps/pixano` is the legacy app. It is the interface that `pixano server run` serves. Bug
  fixes and new features go here.
- `apps/web` is the new workspace UI. It is leaving this repository, and its docs go with it.

The wheel build (`hatch_build.py`) builds both.

## Develop

Run these commands from this folder:

```sh
pnpm install
pnpm run dev:pixano   # the legacy app, the usual target
pnpm run dev:web      # the new workspace UI
```

The legacy dev server sends its API calls to a backend at `http://127.0.0.1:7492`. Start one
first, from the repository root: `uv run pixano server run /path/to/data`.

Run the tests with `pnpm test`, the linters with `pnpm lint`, the type check of the Svelte
components with `pnpm check`, and the format check with `pnpm format_check`.

[AGENTS.md](../AGENTS.md) has the other commands and the conventions of the repository.
