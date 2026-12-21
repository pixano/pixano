# Releasing Pixano

This document describes how Pixano is branched, versioned, and released. It is the reference for maintainers, and for anyone picking the project up after a quiet period.

## Principles

1. Development happens on `main`. Every pull request targets it.
2. `main` is releasable at any time. Work that is not ready for users lands behind a feature flag that defaults to off.
3. A release is a tag `vX.Y.Z` on a commit that CI has validated. Publishing the GitHub release for that tag publishes the package, the Docker image, and the documentation.
4. Release branches exist only to patch a published version. They are created from a tag and never merged back.
5. Only the latest minor version receives patch releases.

## Branches and tags

| Name                                                                                                                  | Created from            | Purpose                                 | Lifetime                             |
| --------------------------------------------------------------------------------------------------------------------- | ----------------------- | --------------------------------------- | ------------------------------------ |
| `main`                                                                                                                |                         | The next version, always releasable     | Permanent                            |
| `feat/PM-<n>`, `fix/PM-<n>` (`PIX-<n>` for an issue still in Linear), and the `docs/`, `refactor/`, `chore/` prefixes | `main`                  | One issue, one pull request into `main` | Deleted when the pull request merges |
| `release/X.Y`                                                                                                         | Tag `vX.Y.0`            | Patch releases `vX.Y.1`, `vX.Y.2`, ...  | Until the next minor is released     |
| Tag `vX.Y.Z`                                                                                                          | `main` or `release/X.Y` | A published version                     | Permanent, never moved               |

Rules:

- Release branches are named `release/X.Y`, without `v` and without a patch number. Tags are named `vX.Y.Z`. A branch is never named like a tag, because the name then becomes ambiguous for every `git` command.
- Pull requests into `main` are squash-merged: one pull request, one commit.
- A long-lived branch is never squash-merged into another. Squashing a whole release into one commit makes `git blame` and `git bisect` useless for it.
- Changes reach a release branch by cherry-pick from `main`. A release branch is never merged into `main`.
- No other long-lived branch is created. Work that takes months lands on `main` in increments, behind a flag.

The `v0.6.13` branch is an independent fork of the 0.6 line. It follows its own life, is never merged into `main`, and nothing in this document applies to it. Leave it as it is.

## Keeping `main` releasable

The model only works if `main` can be released on any day, including by someone who has not followed the project for months. That rests on the checks below and on a few rules.

### Checks on every pull request

| Workflow         | What it verifies                                                                                                               |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| `Backend`        | pre-commit (Ruff, mypy, license headers), `pytest` on Python 3.10 to 3.13, the `pixano-worker` tests, and the wheel smoke test |
| `Frontend`       | ESLint, Prettier, `svelte-check`, Vitest, and the production build                                                             |
| `Docker`         | The application and worker images build, the running container answers `/health`, and the compose files resolve                |
| `Documentation`  | The Astro site builds, including the generated API reference                                                                   |
| `License header` | The copyright header is present in `.py`, `.ts`, and `.svelte` files                                                           |
| `Specs`          | A pull request that changes a specification changes nothing else and carries the `spec-change` label                           |

Every one of these workflows runs on every pull request, whatever files it changes, and each one ends with a check named after it: `Backend`, `Frontend`, `Docker`, `Documentation`, `License header`, and `Specs`. A pull request merges only when these six have passed, with one approving review, and with every commit signed off (`git commit -s`). A pull request that changes a path listed in `.github/CODEOWNERS` also needs the approval of that path's owner.

A seventh workflow, `Inference`, holds the tests of `packages/pixano-inference`: its core, its model plug-ins and its image. It runs only on the pull requests that change that directory, so it cannot be a required check: look at its result before you merge one.

A job added to a workflow must also be added to the `needs` list of that workflow's last job. Otherwise its failure does not block the merge.

### Rules

- A bug fix comes with a regression test that fails without the fix.
- New behavior comes with its tests in the same pull request.
- A change that is not ready for users goes behind a feature flag.
- When `main` is red, it is fixed or the offending commit is reverted the same day. Nothing else merges until it is green.
- Published releases load files from `main`. PyPI shows each release's README as it was published, and its logo comes from `raw.githubusercontent.com/pixano/pixano/main/...`: `docs/assets/pixano_wide.png` for the releases from 0.3.1 to 0.8.0, `docs-astro/public/assets/pixano_wide.png` for the later ones. Moving or deleting either file breaks the logo on those PyPI pages, and a published description cannot be changed.

### Feature flags

- A flag defaults to off, so that a release without any configuration behaves like the previous one.
- The flag is documented where it is read, and tested in both states.
- A release is validated with every flag at its default value.
- The flag is removed once the feature is the default.

`ACTIVATE_UI_V1_0`, which keeps the new UI hidden, is the model to follow.

## Versioning

- `VERSION` at the repository root is the source of truth. When a pull request into `main` or a release branch changes it, the `Version` workflow copies the value into `src/pixano/__version__.py` and `ui/apps/pixano/package.json`.
- The `Publish` workflow refuses to publish unless the three values agree and the release tag is `v` followed by the content of `VERSION`.
- Versions follow [PEP 440](https://peps.python.org/pep-0440/): `X.Y.Z` for a release, `X.Y.ZrcN` for a release candidate, `X.Y.Z.dev0` for development.
- Between releases, `main` carries the next minor with a `.dev0` suffix: after `0.9.0` is released, `main` is at `0.10.0.dev0`. A build from `main` never reports a published version.
- Before 1.0, a minor version may break compatibility. A removal is announced under "Deprecated" in the changelog of the previous minor.
- A patch version contains fixes only: no new feature, no change to a dataset schema or to the REST API.

## Changelog and release notes

- Each pull request that changes what users see adds a fragment to `changelog.d/`, not a line to `CHANGELOG.md`: one Markdown file holding its entry, named `PM-<n>.<type>.md` after its issue (`PIX-<n>.<type>.md` for an issue still in Linear), where `<type>` is `added`, `changed`, `deprecated`, `removed` or `fixed`. A change without an issue uses `+<short-name>.<type>.md`. Two pull requests never edit the same file, so their changelog entries never conflict. The name only does that: the changelog is for users, and shows the entry without its issue. `changelog.d/README.md` has an example.
- At release, `uvx towncrier build --version X.Y.Z --yes` gathers the fragments into a `## X.Y.Z (YYYY-MM-DD)` section at the top of `CHANGELOG.md`, sorted under "Added", "Changed", "Deprecated", "Removed" and "Fixed", and deletes them. Add `--draft` to see the section without writing anything.
- For a minor version, `docs/releases/X.Y.Z.md` holds a short summary for users: highlights, compatibility changes, known limitations. It becomes the body of the GitHub release. `docs/releases/0.8.0.md` is the example.
- For a patch version, the changelog section is the release body.

## When to release

Pixano is developed in bursts, with quiet periods in between, so there is no release calendar.

- A minor version ships when a burst of work ends. Release before the contributors move on: they are the ones who can validate the result and fix what the release uncovers.
- During an active period, release as soon as `main` has carried unreleased user-visible changes for about six weeks, even if more work is planned. Unfinished work stays behind its flag and ships later.
- A patch version ships as soon as a fix for the published version has landed, in any period.
- A quiet period needs no release.

## Releasing a minor version

Replace `X.Y.0` with the version being released.

### 1. Check that `main` is ready

- The latest runs on `main` are green: `gh run list --branch main --limit 10`.
- No open issue is marked as blocking the release.
- The fragments in `changelog.d/` match what was merged since the previous release (`uvx towncrier build --draft --version X.Y.0` against `git log --oneline v<previous>..origin/main`).
- The wheel needs no manual check: on every pull request, the `Wheel` job of `Backend` builds it, installs it in a clean environment, and starts it.

- The application has been checked by hand, with every feature flag at its default, on a **copy** of a real data directory, since a release must not open a library that a later one has written to. A release opens only the datasets of its own layout version (`spec_version` in their `info.json`): when it changes that version, the datasets of the copy are imported again first, exported with the previous release and imported with this one:
  - the server starts and lists the existing datasets with the right record counts;
  - a dataset opens, media display, and existing annotations render;
  - an annotation can be created, saved, and found again after a reload;
  - a dataset can be imported and exported.

### 2. Open the release pull request

```sh
git fetch origin
git switch -c chore/release-X.Y.0 origin/main
echo "X.Y.0" > VERSION
```

In the same branch:

- gather the changelog: `uvx towncrier build --version X.Y.0 --yes`;
- add `docs/releases/X.Y.0.md`.

Commit with `git commit -s -m "chore: release X.Y.0"` and open the pull request into `main`. The `Version` workflow pushes a commit to the branch that aligns the backend and frontend versions. Merge once the checks pass.

### 3. Publish

Create the GitHub release on the merged release commit, not on whatever `main` points to by then:

```sh
gh release create vX.Y.0 --target <sha of the release commit> --title "vX.Y.0" --notes-file docs/releases/X.Y.0.md
```

This creates the tag and starts the `Publish` workflow, which:

1. checks the versions, builds the wheel, smoke-tests it, and uploads it to PyPI;
2. deploys the documentation site;
3. pushes `pixano/pixano:X.Y.0` to Docker Hub and moves `pixano/pixano:stable` to it.

Follow it with `gh run watch`.

### 4. Verify

- `pip install pixano==X.Y.0` works in a clean environment, and `pixano --help` runs.
- `docker pull pixano/pixano:X.Y.0` works.
- <https://pixano.github.io/pixano> shows the new documentation.

### 5. Reopen `main`

Open a pull request that sets `VERSION` to the next development version (`X.(Y+1).0.dev0`). Merge it before any other pull request.

## Releasing a patch version

Replace `X.Y.Z` with the version being released; `X.Y` is the latest minor.

1. **Fix on `main` first**, through a normal pull request with a regression test. The only exception is a bug whose code no longer exists on `main`: fix it directly on the release branch and say so in the pull request.

2. **Create the release branch** if this is the first patch of the minor:

   ```sh
   git fetch origin --tags
   git branch release/X.Y vX.Y.0
   git push -u origin release/X.Y
   ```

3. **Backport the fix** through a pull request into the release branch:

   ```sh
   git switch -c fix/PM-<n>-backport origin/release/X.Y
   git cherry-pick -x -s <sha of the fix on main>
   gh pr create --base release/X.Y
   ```

4. **Prepare the release** in a second pull request into the release branch: set `VERSION` to `X.Y.Z` and run `uvx towncrier build --version X.Y.Z --yes`, which turns the fragments the backports brought into a `## X.Y.Z (YYYY-MM-DD)` section of `CHANGELOG.md`. The `Version` workflow aligns the backend and frontend versions.

5. **Publish** from the release branch, with the changelog section as the body:

   ```sh
   gh release create vX.Y.Z --target release/X.Y --title "vX.Y.Z" --notes "<changelog section>"
   ```

6. **Verify** as for a minor version.

7. **Copy the changelog section** for `X.Y.Z` into `CHANGELOG.md` on `main`, below the `<!-- towncrier release notes start -->` line, and delete from `changelog.d/` on `main` the fragments it holds, so that the next minor does not list those fixes again.

When the next minor is released, `release/X.Y` receives no further patch. Its tags remain.

## Release candidates

A release candidate is optional. Use one when a minor is large enough to need a stabilization period while development continues.

1. At feature freeze, create `release/X.Y` from `main`, and reopen `main` at `X.(Y+1).0.dev0` as in step 5 above.
2. On the release branch, set the version to `X.Y.0rc1` and publish it as a pre-release:

   ```sh
   gh release create vX.Y.0rc1 --target release/X.Y --title "vX.Y.0rc1" --prerelease --generate-notes
   ```

   PyPI treats it as a pre-release, so `pip` installs it only with `--pre`, and the Docker image is pushed without moving `stable`.

3. Fixes follow the patch procedure: `main` first, then a cherry-pick.
4. When the candidate is good, set the version to `X.Y.0` on the release branch, publish `vX.Y.0` from it, and copy the changelog section to `main` as in step 7 of the patch procedure.

## If a release is broken

- Do not delete or move the tag, and do not reuse the version number. PyPI refuses a second upload of the same version in any case.
- Fix on `main` and ship the next patch version. `0.7.1` followed `0.7.0` on the same day for this reason.
- If installing the broken version is harmful, yank it on PyPI, so that `pip` skips it unless it is requested by exact version, and say so in the notes of its GitHub release.

## Transition

This section lists what the repository still lacks relative to the process above. Remove each item when it is done, and the section when it is empty.

- **Changelog of the work in progress.** `main` carries the work that was developed on `dev/v0.9`, but `changelog.d/` has no fragment for it.
- **0.8 line.** If 0.8 needs a patch, `release/0.8` is created from the `v0.8.0` tag. Its workflows predate this document: they trigger on `releases/**` and do not report the six checks, so both have to be fixed on that branch first. The old `releases/0.8` branch has the same content as the tag but holds the detailed 0.8 history, which the squashed release commit on `main` does not: archive it as a tag before deleting it.
- **Slow and end-to-end tests.** Tests marked `slow`, `hub`, and `e2e` never run in CI, and no test drives the UI in a browser. A scheduled run on `main` is needed, and the manual checks of step 1 should shrink as it grows.
- **Worker package.** `packages/pixano-worker` has its own version and no publication step in `Publish`. Whether it is released together with Pixano is still to be decided.
- **Inference packages.** `packages/pixano-inference` has its own versions too, and no publication step in `Publish`. A checkout of `pixano` and the worker image take it from this repository, but whatever installs the wheel of `pixano` takes it from PyPI: the app image, and the `Wheel` job. A change `pixano` needs there must therefore be on PyPI before the pull request that uses it can merge (PM-100). Its documentation site, <https://pixano.github.io/pixano-inference/>, is not deployed from here either.
