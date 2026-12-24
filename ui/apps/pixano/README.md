# Pixano legacy app

This SvelteKit app is the interface that `pixano server run` serves. Bug fixes and new
features go here. The new workspace UI, `ui/apps/web`, is leaving the repository.

## Develop

Start a backend first, from the repository root: `uv run pixano init /path/to/data`, once, then
`uv run pixano server run /path/to/data`. The dev server sends its API calls to it, at
`http://127.0.0.1:7492`. Then, from `ui/`:

```sh
pnpm install
pnpm run dev:pixano
```

From this folder:

- `pnpm test` runs the unit tests (Vitest).
- `pnpm lint` type-checks the TypeScript files and runs ESLint.
- `pnpm check` type-checks the Svelte components (svelte-check), as CI does.
- `pnpm build` builds the app into `src/pixano/api/legacy_dist`, where the server finds it.

[AGENTS.md](../../../AGENTS.md) has the other commands and the conventions of the repository.
