# TypeScript and Svelte

For the Pixano team and its agents. [`AGENTS.md`](../AGENTS.md) sends you here before you write TypeScript or Svelte code.

These conventions hold for both apps under `ui/apps/`. Each one says whether a tool checks it, and in which app. A convention that no tool checks is still a convention: the review checks it.

Code in `ui/apps/web` also follows that app's own `CODING_STANDARDS.md`, kept with its other docs: the project structure section of `AGENTS.md` says where. Its web-only rules are not repeated here. Among them: Svelte 5 runes only, with no legacy stores; stateful classes in `.svelte.ts` files; geometry as precise tuples; Three.js scratch objects allocated ahead, never in a pointer-event or render-loop path.

## Language and tools

- Code is TypeScript and Svelte 5. Both apps depend on Svelte 5 (`ui/apps/pixano/package.json`, `ui/apps/web/package.json`).
- ESLint lints the code, with the shared config [`ui/eslint.config.mjs`](../ui/eslint.config.mjs). Run `pnpm -C ui lint`: it lints the apps that have a `lint` script, which today means `ui/apps/pixano` alone.
- Prettier formats the code, with the shared config [`ui/.prettierrc.cjs`](../ui/.prettierrc.cjs): 2 spaces, double quotes, trailing commas, 100 columns, sorted imports. Run `pnpm -C ui format`. CI checks the whole of `ui/` with `pnpm format_check`. The pre-commit hooks do not run Prettier.
- [`.github/workflows/frontend.yml`](../.github/workflows/frontend.yml) decides which checks CI runs for each app. Its comments say why a check leaves an app out.

## Strict TypeScript

No implicit `any`, no `var`. Prefer `const` and immutability.

- **Implicit `any`:** reported by svelte-check in `ui/apps/web`, whose `tsconfig.json` sets `strict: true`. Run `pnpm -C ui/apps/web run check`. Not checked in `ui/apps/pixano`: its `tsconfig.json` sets `strict: false`, so the compiler accepts an implicit `any` there.
- **Explicit `any`:** ESLint rejects it (`@typescript-eslint/no-explicit-any`), in the apps that ESLint lints.
- **`var`, and a `let` never reassigned:** ESLint rejects them (`no-var`, `prefer-const`), in the `.ts` files of the apps that ESLint lints. No tool checks them in the `<script>` block of a `.svelte` file.
- **Immutability beyond `const`:** no tool checks it.

## No magic numbers

A number with a meaning gets a named constant, in a `*Constants.ts` module. Put the module next to the code that uses it, as `ui/apps/pixano/src/components/workspace/canvas2d/konvaConstants.ts`. In the legacy app, a constant that several parts share goes in the module of `ui/apps/pixano/src/lib/constants/` that fits it, such as `workspaceConstants.ts`.

No tool checks it: the ESLint config does not enable the rule `no-magic-numbers`.

## Names

- A Svelte component is named `PascalCase.svelte`.
- A helper module is named `camelCase.ts`.

No tool checks it. Both apps have the same two exceptions. Many base components under `components/ui/` (`src/components/ui/` in the legacy app, `src/lib/components/ui/` in the web app) are in kebab-case (`card.svelte`, `input.svelte`): a new component there follows its folder. A module that holds one class is named after it (`RectangleToolFSM.ts`, `WidgetRegistry.ts`).

## Tests

Tests use Vitest. A test file is named `*.test.ts` and sits in a `__tests__/` directory under `src/`.

Checked: the `vitest.config.ts` of each app runs only `src/**/__tests__/**/*.test.ts`. A test file anywhere else never runs.

## License header

Every `.ts` and `.svelte` file of the repository starts with the repository's license header, outside `ui/apps/` too (`docs-astro/`, `ui/tools/`). [`check_license_header.py`](../check_license_header.py) holds the exact text for each file type, and the few generated or config files and folders it skips (`vite.config.ts`, `app.d.ts`, `node_modules/`, `.svelte-kit/` and a few more).

Checked: the pre-commit hook `check_license_header` and the CI workflow "License header" run that script.

## UI text

UI text is written as literal strings. Neither app has an i18n layer and none is planned: there is no translation module, no message catalogue and no key indirection. Write the string where it is displayed.

No tool checks it.
