# User stories

**Status:** Draft
**Owner:** @jrabary
**Last agreed change:** 2026-12-09
**Covers:** `specs/stories/`, `tests/acceptance/`, `ui/apps/pixano/e2e/acceptance/`, `scripts/verify_story.py`

## Purpose and concepts

A user story says what Pixano must do for the people who use it, and how to tell that it does. The product owner decides it and writes it. Agents then write its acceptance tests, and the code that makes them pass. They cannot reinterpret the story: its tests are approved and locked before the code exists, and the code is accepted only when they pass in CI. A story can also describe what Pixano already does, so that it is written down and guarded from then on: its tests then show that Pixano meets it (STORY-22).

A story says what to build. The specs say how Pixano is built, and they come first ([SPEC-2](../README.md#rules)). Every accepted story is validated by code: each of its criteria has a test, and that test runs on every pull request until a later story replaces the criterion. No manual check and no approval replaces them.

The words used here:

- A **story** is one feature that the product owner decided. It lives in one **story file**, `specs/stories/US-<n>-<slug>.md`, and its **ID** is `US-<n>`. A story file is not a spec: SPEC-3, SPEC-4, SPEC-5 and SPEC-12 do not bind it. These rules do.
- An **acceptance criterion** is one result that the story promises, and that a client can observe. Its ID is `AC-1`, `AC-2`, and so on, within its story. A criterion is **live** until a later story replaces it (STORY-8).
- An **acceptance test** checks criteria from outside Pixano, as a client would.
- The **test folders** of `US-<n>` hold its acceptance tests: `tests/acceptance/us_<n>/`, and `ui/apps/pixano/e2e/acceptance/us-<n>/` for the browser.
- The **shared helpers** are the rest of `tests/acceptance/` and of `ui/apps/pixano/e2e/acceptance/`: the fixtures and the code that the tests of every story use. The **quarantine list**, `tests/acceptance/quarantine.toml`, is not one of them.
- The **card** of a story is an issue on the team's board, `PM-<n>`, that only links to the story file. A story is public. The discussion that is not public stays on its card.
- The **product owner** decides what Pixano does for the people who use it. The **tech lead** decides how it is built ([README](../README.md#purpose-and-concepts)). Today they are the same person.
- The **allowed paths** of a story are the paths that its implementation may change (STORY-19).

A story has one of four statuses:

| Status         | Meaning                                                                                                                                                                                   |
| -------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ready`        | The story is merged, and each of its criteria can be checked by a test. It has no acceptance test yet.                                                                                    |
| `tests_locked` | Its acceptance tests are merged, at least one for each criterion, and they fail. On `main`, they run as expected failures.                                                                |
| `verified`     | The acceptance tests pass in CI, with the code that the story asked for, or with the code that was already there (STORY-22). From then on, they run on every pull request and every push. |
| `dropped`      | The product owner gave the story up before it was verified. Its tests are deleted. Its file stays, so that its ID is never used again.                                                    |

A story being drafted is an open story PR: it has no status of its own. A story in progress is a story whose implementation PR or verification PR is open. Its card shows it.

## Rules

### Writing a story

**STORY-1.** Every story MUST be written by the product owner. An agent MAY draft one only when the product owner asks for it, from what the product owner says in the session. It MUST NOT draft one from the text of a private issue.

_Why:_ a story is a feature decided for the product. Written by anyone else, it is a guess. A story is public, and a private issue is not.

**STORY-2.** A story file MUST be named `US-<n>-<slug>.md`, directly in `specs/stories/`: `<n>` is a number without leading zeros that no other story ever had, and `<slug>` is lowercase letters and digits, in words joined by single hyphens. The name matches `US-[1-9][0-9]*-[a-z0-9]+(-[a-z0-9]+)*\.md`. A story file MUST NOT be deleted, and MUST NOT be renamed, except to give a `ready` story a free number when another story took its number first. `specs/stories/` MUST hold nothing but story files, this file and `_TEMPLATE.md`.

_Why:_ tests, cards and pull requests cite a story by its ID. A reused or changed ID makes an old citation point to another story. A file that is almost a story file is no story file: it stays protected like a spec (SPEC-8), so a near miss cannot pass for a story.

**STORY-3.** A story MUST follow [the template](./_TEMPLATE.md), in English and in plain words, and MUST have at least one acceptance criterion.

_Why:_ a tool reads the frontmatter and the criteria of every story, so they have one format. A story without a criterion would be verified with no test.

**STORY-4.** When the story is written, each criterion MUST be checkable by an automated test that CI runs, with the tools the repository has. It MUST say what Pixano must do, as the product owner wants it, whether Pixano does it already or not. A story with a criterion that breaks this MUST NOT be `ready`: the criterion is rewritten as a measurable one, moved to a story of its own, or the story waits.

_Why:_ a story is validated by code only (STORY-10). A criterion that no test can check would be accepted on someone's word. A criterion read off the code would turn its bugs into features. For example, "the error is clear" is not a criterion. "The answer has the status `404`, and its message names the missing dataset" is one.

**STORY-5.** A story MUST list in `specs` the IDs of the rules it relies on. It MAY fix the interface of its own feature, as its clients see it: a route, a payload, a status code, a command and what it prints. That interface MUST follow the rules that apply to it, and the tech lead MUST approve it. A story MUST NOT state a rule that binds other code: such a rule goes to a spec first (SPEC-1, SPEC-11).

_Why:_ the cited rules tell whoever writes the tests and the code what else to read. A story fixes what its own tests check, and nothing beyond its feature. A rule written in a story would bind other code without being agreed as a design decision.

### How a story moves

**STORY-6.** A pull request that changes a story file, a test folder, the shared helpers or the quarantine list MUST be exactly one of the kinds in this table, and MUST NOT change anything that its row does not list. `dropped` is final.

| Kind              | Status change                                     | What it may change, and nothing else                                                                                                                                      |
| ----------------- | ------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Story PR          | None. A new story starts `ready`.                 | New stories. `ready` stories, but not their status. The `allowed_paths` of a `tests_locked` story.                                                                        |
| Tests PR          | One story, `ready` → `tests_locked`.              | In that story, `status` and `allowed_paths`. Its test folders, which it creates. The shared helpers. The tests of the stories that its `replaces` names, as STORY-8 says. |
| Implementation PR | One story, `tests_locked` → `verified`.           | In that story, `status`. The paths that STORY-19 allows. In the stories that its `replaces` names, what STORY-8 says.                                                     |
| Verification PR   | One story, `ready` → `verified`.                  | In that story, `status`. Its test folders, which it creates. The shared helpers.                                                                                          |
| Unlock PR         | One story, `tests_locked` → `ready`.              | In that story, `status`. It deletes the test folders of the story.                                                                                                        |
| Drop PR           | One story, `ready` or `tests_locked` → `dropped`. | In that story, `status`. It deletes the test folders of the story, if it has any.                                                                                         |
| Maintenance PR    | None.                                             | The shared helpers. The tests of `tests_locked` and `verified` stories, each test still naming the same criteria.                                                         |
| Quarantine PR     | None.                                             | The entries of the quarantine list.                                                                                                                                       |

_Why:_ each kind answers one question for its reviewer: is this the feature, are these the right tests, do these changes pass them, does Pixano already pass them. A pull request that mixes two kinds hides one change behind the other.

**STORY-7.** A story MUST be implemented in one implementation PR, or verified in one verification PR. While the story is `ready` or `tests_locked`, another pull request MUST NOT add what its criteria describe. A story that does not fit in one pull request is split by the product owner, after an unlock PR if its tests are locked.

_Why:_ the tests of a locked story are strict expected failures: a pull request that makes some of them pass, and not all, fails CI. One pull request per story keeps its scope and its review whole.

**STORY-8.** A behaviour that a criterion of a `verified` story fixes MUST change only through a new story whose `replaces` names that criterion, even when the change removes the behaviour: the criteria of the new story then say what a client sees instead. The tests PR of the new story MAY regroup the tests of the old story, so that each test that names a replaced criterion names no other, and MUST NOT change them otherwise. Its implementation PR MUST delete the tests that name only replaced criteria, and MUST mark each replaced criterion in place, as `**AC-<k>.** Replaced by [US-<m>](./US-<m>-<slug>.md) on YYYY-MM-DD.` It MUST NOT change anything else in the old story. A replaced criterion keeps its ID, and needs no test. A `verified` story MUST NOT be dropped: once all its criteria are replaced, it stays `verified`, with no test left.

_Why:_ the old tests keep guarding the old behaviour until the pull request that changes it. A new story that is unlocked or dropped before its code leaves the old story whole. A verified story that could be dropped would take its tests with it, and its behaviour could then change with no story to say so.

**STORY-9.** The acceptance tests and the implementation of a story MUST be written in different sessions. Each tests PR, implementation PR, verification PR and maintenance PR MUST be audited by a session that starts fresh and changes nothing, against the story and the rules it cites. The findings of the audit go in the pull request.

_Why:_ a session that wrote the tests would write the code to fit them, and a session that reviews its own work reads what it meant, not what it wrote. The audit of a tests PR or of a verification PR also checks that the tests invent no design (STORY-17).

### Validated by code

**STORY-10.** A story MUST be set to `verified` only by its implementation PR or its verification PR, and only when its acceptance tests pass in CI. A manual check or an approval MUST NOT replace them. The product owner's approval of the tests PR accepts the tests, and their approval of the implementation PR accepts the result. Their approval of a verification PR accepts both.

_Why:_ what the product owner asked for holds as far as something checks it. A test runs on every pull request, and a manual check runs once.

**STORY-22.** A verification PR MUST be used only for a `ready` story whose `replaces` is empty. Its acceptance tests MUST be written from the criteria, not from the code. For each criterion, the description of the pull request MUST show that its tests fail when the behaviour it describes is broken on purpose, by a change to the code that the pull request does not carry. A test that fails because Pixano does not do what its criterion says MUST NOT be changed to pass: the criterion is a gap, reported in the pull request. The product owner then moves it to a story of its own, or rewrites it, in a story PR. When every criterion of the story is a gap, its tests MAY lock it instead, in a tests PR.

_Why:_ the tests of a verification PR are never seen failing first, and a test that never failed may check nothing: a wrong route or a weak assertion passes too. Breaking the behaviour on purpose shows that the test sees it. A test bent to pass would record what the code does, bugs included, as what the product owner asked for. A story that replaces criteria changes a behaviour, so it takes the locked path, where the old tests guard the old behaviour until the code changes (STORY-8).

**STORY-11.** Each live criterion of a `tests_locked` or `verified` story MUST be checked by at least one acceptance test that names it. Each acceptance test MUST name the criteria it checks, and only criteria of its own story: a pytest test with the marker `@pytest.mark.criterion("AC-<n>")` on its function, one marker per criterion; a browser test with the tag `@AC-<n>`. The IDs MUST be written as literal strings.

_Why:_ a criterion that no test names is not validated, and a test that names no criterion checks something that nobody asked for. Literal IDs let a tool check this without running the tests.

**STORY-12 (target).** In CI, the acceptance tests of a `tests_locked` story MUST run as strict expected failures that fail with an `AssertionError`: a test that passes, or that fails in another way, fails the run. The acceptance tests of a `verified` story MUST run as ordinary tests, on every pull request and every push. A test of either that is skipped, deselected or not collected MUST fail the run, unless it is quarantined (STORY-13). The run MUST say, for each story, which of its criteria are met: a criterion is met when every test that names it passes.

_Why:_ `main` stays green while the tests wait for their code, and a test that fails for a wrong reason, such as an import error or a typo, is caught before the code is written. A test that quietly stops running validates nothing.

_Today:_ `tests/acceptance/` does not exist, and no test reads the status of a story. No CI job runs browser tests.

**STORY-13.** A test MUST be quarantined only if it belongs to a `verified` story and sometimes fails when nothing changed. Its entry in the quarantine list MUST name that one test and one issue. A quarantined test is skipped, and the run reports its criteria as not met.

_Why:_ a flaky test must not block every pull request, nor stop counting without anyone seeing it. A flaky test of a locked story is a wrong test: an unlock PR takes it back.

### Acceptance tests

**STORY-14.** An acceptance test MUST reach Pixano only the way a client does: through HTTP, the command line, or a browser. A test file MUST import only the standard library, its test framework and the shared helpers. The shared helpers MAY import Pixano, to build data or start the app, but MUST NOT assert anything. A test folder MUST NOT hold a `conftest.py`, or define a pytest hook.

_Why:_ a test that imports Pixano's code breaks when that code moves, with an import error instead of a failed criterion, and it checks the code instead of what users see. What a test expects must be in the test file, where its reviewers read it. A hook in a test folder could change the outcome of the tests next to it.

**STORY-15.** Acceptance tests MUST use real Lance datasets and the real REST API. Only a service outside Pixano, such as the inference server, MAY be faked.

_Why:_ a test against a fake checks the fake. A service that Pixano does not own is faked so that the tests run anywhere.

**STORY-16.** An acceptance test file MUST NOT skip a test, deselect it, or expect it to fail: no `skip`, `skipif`, `xfail` or `importorskip`, no `only`, `fixme` or `fail`, and no marker that CI deselects (`slow` and `hub` today). The status of the story decides how its tests run (STORY-12).

_Why:_ each of them would let a test of a locked or verified story stop counting, without the product owner's approval.

**STORY-17.** An acceptance test MUST NOT fix a route, a payload, a status code or a command that neither a rule nor its story states. When it needs one, the tests PR MUST wait until the tech lead decides it, in a spec PR or in a story PR.

_Why:_ a test fixes the interface that the code must have. An interface invented in a test is a design decision that nobody agreed (SPEC-11).

**STORY-18.** Code outside the tests MUST NOT detect that a test is running, or which test, story or criterion runs.

_Why:_ the acceptance tests would then check a path that users never take.

### Scope

**STORY-19.** Each glob of `allowed_paths` MUST name an area: a folder at least two levels deep, followed by `/**`, as in `src/pixano/api/**`. Besides those paths, an implementation PR MAY change:

- the `status` of its story;
- `changelog.d/` and `docs-astro/`;
- unit tests: `tests/`, `packages/*/tests/`, and the `__tests__/` folders under `ui/`;
- the OpenAPI document, once one is committed.

An implementation PR MUST NOT change these paths, whatever its story allows. This list wins over the one above:

- `specs/`, except the status of its story and what STORY-8 allows;
- `tests/acceptance/` and `ui/apps/pixano/e2e/acceptance/`, except what STORY-8 allows;
- `.github/`, `tests/ci/` and `scripts/verify_story.py`;
- the pytest configuration that reaches the acceptance tests: `conftest.py`, `pytest.ini`, `tox.ini` and `setup.cfg` at the root or in `tests/`, `tests/fixtures/`, and the table `[tool.pytest.ini_options]` of `pyproject.toml`.

A new dependency MUST land first, in a pull request of its own.

_Why:_ an area lets the code take the shape it needs, where a list of files would be guessed before the code exists. The paths that are always refused decide whether the implementation passes, so the implementation must not touch them. A dependency is a choice for the whole repository, and its files are no area.

### Gates

**STORY-20 (target).** The `Specs` check MUST refuse a pull request that breaks a story rule that its diff shows, and MUST name the rule. It MUST judge a pull request with the verifier of its base branch, not with the one that the pull request brings. On every push to `main`, it MUST check the names, the frontmatter and the IDs of the stories, that each rule ID they cite exists, the links between the files of `specs/`, and that each live criterion of a `tests_locked` or `verified` story has a test.

_Why:_ a gate holds when no agent can skip it. A rule that no check enforces is followed only by whoever remembers it.

_Today:_ the check tells a story file from a specification (`.github/scripts/check_specs_pr.py`): a story file changes without the `spec-change` label, next to tests and code, and a name that is almost a story name stays protected. It does not read what a pull request does to a story: `scripts/verify_story.py` does not exist yet, and only the product owner's review guards the other story rules. Nothing is checked on a push to `main`.

**STORY-21.** CODEOWNERS MUST ask for the product owner's review on `specs/stories/`, `tests/acceptance/` and `ui/apps/pixano/e2e/acceptance/`, and for the tech lead's review on `scripts/verify_story.py`.

_Why:_ the product owner accepts the stories, their tests and their results (STORY-10). The verifier decides what passes.

## How a story moves

1. **Ready.** The product owner writes the story in a story PR, and opens its card. Once the pull request merges, the story is `ready`.
2. **Tests locked.** In a tests PR, an agent writes the acceptance tests of the story in its test folders, at least one for each criterion, and shows in the pull request that they fail for the right reason. It sets `allowed_paths`. A fresh session audits the pull request. The product owner approves it, and the story is `tests_locked`.
3. **Implementation.** In another session, ideally with another tool, an agent makes the tests pass. It changes no acceptance test, and only the paths that the story allows. The pull request sets the story to `verified`, and closes its card.
4. **Audit.** A fresh session audits the implementation PR against the story and the rules it cites.
5. **Verified.** The acceptance tests pass in CI: that is the validation. The product owner approves, and the pull request merges. From then on, the tests run on every pull request.

A story that Pixano may already meet takes a shorter path. After step 1, an agent writes its acceptance tests in a verification PR, shows that each of them fails when its behaviour is broken on purpose, and sets the story to `verified`. A fresh session audits the pull request. When the tests pass in CI and the product owner approves, the story is verified. A test that fails is a gap: the product owner moves its criterion to a story of its own, which takes steps 2 to 5 (STORY-22).

## The template

[`_TEMPLATE.md`](./_TEMPLATE.md) is the start of every story. Copy it to `US-<n>-<slug>.md`, and fill it in.

How to fill it:

- **The frontmatter** has the seven keys of the template, in the same order, each on its own line as `key: value`. A value holds no `: ` and no `#`. A list is written on its line, as `[A, B]`, or `[]` when it is empty.
- **id** is `US-<n>`, with the number of the file name. Take the next number that no story has.
- **title** says, in a few words, what the user can do.
- **status** is `ready` in a story PR. The other kinds of pull request change it (STORY-6).
- **card** is the issue on the team's board that links to this file, as `PM-<n>`.
- **specs** lists the IDs of the rules that the story relies on (STORY-5).
- **allowed_paths** lists the areas that the implementation may change (STORY-19). The tests PR sets it, if the story PR did not.
- **replaces** lists the criteria of verified stories that this story changes, as `US-<m> AC-<k>` (STORY-8). It is `[]` for most stories.
- **The heading** repeats the ID and the title, as `US-<n>: <title>`.
- **The story** says who wants what, and why: "As a …, I want …, so that …".
- **Out of scope** says what the story does not do, so that nobody builds it.
- **Each criterion** is one result that a client can observe, in **Given**, **When** and **Then** lines, and checkable by a test (STORY-4).

## Open questions

- Two story PRs can take the same number before either merges, since a branch need not be up to date to merge. The check on pushes to `main` catches it after the fact, and STORY-2 lets the later `ready` story take a free number. Is that enough?
- Acceptance tests never skip, so a story whose criteria need the job queue or a worker needs PostgreSQL wherever its tests run. How do they run on a developer's machine?
- Browser acceptance tests wait for a CI job that runs browser tests. Their folder and the tag `@AC-<n>` are to be confirmed then.
- Outside of stories, which pull requests may change the files that run the checks, and who approves them?
- Should a quarantine entry expire? If it does, what happens when it expires while nobody works on the repository?

## Decision log

- 2026-12-02: first version: the stories, their statuses, the kinds of pull request that change them, their acceptance tests, and the checks that enforce them (`STORY-1` to `STORY-21`) ([#884](https://github.com/pixano/pixano/pull/884)).
- 2026-12-09: a story may describe what Pixano already does. A verification PR writes its tests, shows that they can fail, and sets the story `verified` when they pass (STORY-22, STORY-4, STORY-6, STORY-7, STORY-9, STORY-10). STORY-21 is no longer a target: CODEOWNERS follows it since [#903](https://github.com/pixano/pixano/pull/903) ([#904](https://github.com/pixano/pixano/pull/904)).
