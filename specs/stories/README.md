# User stories

**Status:** Draft
**Owner:** @jrabary
**Last agreed change:** 2026-12-12
**Covers:** `specs/stories/`, `tests/acceptance/`, `scripts/verify_story.py`

## Purpose and concepts

A user story says what Pixano must do for the people who use it, and how to tell that it does. The product owner decides it and writes it, in Gherkin: each criterion is a scenario, in sentences that anyone can read. The scenarios run as the acceptance tests of the story. Agents write the step definitions that make each sentence run, and the code that makes the scenarios pass. They cannot reinterpret the story: its scenarios run as the product owner wrote them, their steps are approved and locked before the code exists, and the code is accepted only when they pass in CI. A story can also describe what Pixano already does, so that it is written down and guarded from then on: its tests then show that Pixano meets it (STORY-22).

A story says what to build. The specs say how Pixano is built, and they come first ([SPEC-2](../README.md#rules)). Every accepted story is validated by code: each of its criteria has a test, and that test runs on every pull request until a later story replaces the criterion. No manual check and no approval replaces them. To know what Pixano does, a person reads the scenarios. To trust them, the step definitions: each is a few lines, and every story shares them.

The words used here:

- A **story** is one feature that the product owner decided. It lives in one **story file**, `specs/stories/US-<n>-<slug>.feature`, written in [Gherkin](https://cucumber.io/docs/gherkin/reference/), and its **ID** is `US-<n>`. A story file is not a spec: SPEC-3, SPEC-4, SPEC-5 and SPEC-12 do not bind it. These rules do.
- An **acceptance criterion** is one result that the story promises, and that a client can observe. It is written as one scenario of the story, or one scenario outline, tagged with its ID: `@AC-1`, `@AC-2`, and so on, within its story. A criterion is **live** until a later story replaces it (STORY-8).
- A **step** is one line of a scenario: a `Given`, a `When`, a `Then`, or an `And` or a `But` that continues the line above.
- A **step definition** is the code that runs one step: one action, or one check. The **step library**, `tests/acceptance/steps/`, holds every step definition.
- An **acceptance test** is a scenario as it runs: each of its steps runs the step definition that reads it. It checks its criterion from outside Pixano, as a client would. A scenario outline runs once per row of its examples.
- The **test folder** of `US-<n>`, `tests/acceptance/us_<n>/`, holds the module that binds the scenarios of the story to the test run.
- The **shared helpers** are the rest of `tests/acceptance/`: the step library, the fixtures, and the code that the tests of every story use. The **quarantine list**, `tests/acceptance/quarantine.toml`, is not one of them.
- The **card** of a story is an issue on the team's board, `PM-<n>`, that only links to the story file. A story is public. The discussion that is not public stays on its card.
- The **product owner** decides what Pixano does for the people who use it. The **tech lead** decides how it is built ([README](../README.md#purpose-and-concepts)). Today they are the same person.
- The **allowed paths** of a story are the paths that its implementation may change (STORY-19).

A story has one of four statuses:

| Status         | Meaning                                                                                                                                                                                   |
| -------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ready`        | The story is merged, and each of its criteria can be checked by a test. Its scenarios do not run yet.                                                                                     |
| `tests_locked` | Its scenarios run, each step read by a step definition, and they fail. On `main`, they run as expected failures.                                                                          |
| `verified`     | The acceptance tests pass in CI, with the code that the story asked for, or with the code that was already there (STORY-22). From then on, they run on every pull request and every push. |
| `dropped`      | The product owner gave the story up before it was verified. Its test folder is deleted. Its file stays, so that its ID is never used again.                                               |

A story being drafted is an open story PR: it has no status of its own. A story in progress is a story whose implementation PR or verification PR is open. Its card shows it.

## Rules

### Writing a story

**STORY-1.** Every story MUST be written by the product owner. An agent MAY draft one only when the product owner asks for it, from what the product owner says in the session. It MUST NOT draft one from the text of a private issue.

_Why:_ a story is a feature decided for the product. Written by anyone else, it is a guess. A story is public, and a private issue is not.

**STORY-2.** A story file MUST be named `US-<n>-<slug>.feature`, directly in `specs/stories/`: `<n>` is a number without leading zeros that no other story ever had, and `<slug>` is lowercase letters and digits, in words joined by single hyphens. The name matches `US-[1-9][0-9]*-[a-z0-9]+(-[a-z0-9]+)*\.feature`. A story file MUST NOT be deleted, and MUST NOT be renamed, except to give a `ready` story a free number when another story took its number first. `specs/stories/` MUST hold nothing but story files, this file and `_TEMPLATE.feature`.

_Why:_ tests, cards and pull requests cite a story by its ID. A reused or changed ID makes an old citation point to another story. A file that is almost a story file is no story file: it stays protected like a spec (SPEC-8), so a near miss cannot pass for a story.

**STORY-3.** A story MUST follow [the template](./_TEMPLATE.feature): valid Gherkin with its English keywords, the header of the template in comment lines, then one `Feature` named with the title of the story, and at least one acceptance criterion. It MUST be written in English and in plain words.

_Why:_ a tool reads the header and the criteria of every story, and the scenarios run, so they have one format. A story without a criterion would be verified with no test.

**STORY-4.** When the story is written, each criterion MUST be checkable by an automated test that CI runs, with the tools the repository has. It MUST say what Pixano must do, as the product owner wants it, whether Pixano does it already or not. A story with a criterion that breaks this MUST NOT be `ready`: the criterion is rewritten as a measurable one, moved to a story of its own, or the story waits.

_Why:_ a story is validated by code only (STORY-10). A criterion that no test can check would be accepted on someone's word. A criterion read off the code would turn its bugs into features. For example, "the error is clear" is not a criterion. "The answer has the status `404`, and its message names the missing dataset" is one.

**STORY-5.** A story MUST list in `specs` the IDs of the rules it relies on. It MAY fix the interface of its own feature, as its clients see it: a route, a payload, a status code, a command and what it prints. That interface MUST follow the rules that apply to it, and the tech lead MUST approve it. A story MUST NOT state a rule that binds other code: such a rule goes to a spec first (SPEC-1, SPEC-11).

_Why:_ the cited rules tell whoever writes the tests and the code what else to read. A story fixes what its own tests check, and nothing beyond its feature. A rule written in a story would bind other code without being agreed as a design decision.

**STORY-23.** The feature MUST carry one tag, the ID of its story, `@US-<n>`. Each criterion MUST be one `Scenario` or one `Scenario Outline`, which carries one tag, its ID, and no other. Every scenario of a story MUST be a criterion. A step MUST say what the user does or observes through the interface of the story, and MUST NOT say how that interface is built: no selector, no element ID, no code, no wait.

_Why:_ a criterion is a result that a user sees. A scenario that names the parts of a page breaks when the page changes while the feature still works, and tells its reader nothing about the product. Any other tag could select a scenario, skip it, or change how it runs.

**STORY-24.** The wording of a scenario MUST be the product owner's. A tests PR or a verification PR MUST NOT change a scenario to fit a step definition: it reuses the step definition that reads the sentence as it is written, or writes one. When a sentence is unclear, or no test can check it, the agent stops and asks, and the product owner changes the story in a story PR.

_Why:_ the scenario is what the product owner reads, and what runs. Reworded to fit the code, it would say what the agent checked, not what was asked.

### How a story moves

**STORY-6.** A pull request that changes a story file, a test folder, the shared helpers or the quarantine list MUST be exactly one of the kinds in this table, and MUST NOT change anything that its row does not list. `dropped` is final.

| Kind              | Status change                                     | What it may change, and nothing else                                                                                                                      |
| ----------------- | ------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Story PR          | None. A new story starts `ready`.                 | New stories. `ready` stories, but not their status. The `allowed_paths` of a `tests_locked` story.                                                        |
| Tests PR          | One story, `ready` → `tests_locked`.              | In that story, `status` and `allowed_paths`. Its test folder, which it creates. The shared helpers.                                                       |
| Implementation PR | One story, `tests_locked` → `verified`.           | In that story, `status`. The paths that STORY-19 allows. In the stories that its `replaces` names, what STORY-8 says.                                     |
| Verification PR   | One story, `ready` → `verified`.                  | In that story, `status`. Its test folder, which it creates. The shared helpers.                                                                           |
| Unlock PR         | One story, `tests_locked` → `ready`.              | In that story, `status`. It deletes the test folder of the story.                                                                                         |
| Drop PR           | One story, `ready` or `tests_locked` → `dropped`. | In that story, `status`. It deletes the test folder of the story, if it has one.                                                                          |
| Maintenance PR    | None.                                             | The shared helpers, the step library included. The test folders of `tests_locked` and `verified` stories, each still binding every scenario of its story. |
| Quarantine PR     | None.                                             | The entries of the quarantine list.                                                                                                                       |

_Why:_ each kind answers one question for its reviewer: is this the feature, are these the right tests, do these changes pass them, does Pixano already pass them. A pull request that mixes two kinds hides one change behind the other.

**STORY-7.** A story MUST be implemented in one implementation PR, or verified in one verification PR. While the story is `ready` or `tests_locked`, another pull request MUST NOT add what its criteria describe. A story that does not fit in one pull request is split by the product owner, after an unlock PR if its tests are locked.

_Why:_ the tests of a locked story are strict expected failures: a pull request that makes some of them pass, and not all, fails CI. One pull request per story keeps its scope and its review whole.

**STORY-8.** A behaviour that a criterion of a `verified` story fixes MUST change only through a new story whose `replaces` names that criterion, even when the change removes the behaviour: the criteria of the new story then say what a client sees instead. The implementation PR of the new story MUST delete the scenario of each replaced criterion from the old story, and MUST leave in its place the comment `# AC-<k>: Replaced by US-<m> on YYYY-MM-DD.` It MUST NOT change anything else in the old story. A replaced criterion keeps its ID, and needs no test. A `verified` story MUST NOT be dropped: once all its criteria are replaced, it stays `verified`, with no scenario left.

_Why:_ the old tests keep guarding the old behaviour until the pull request that changes it. A new story that is unlocked or dropped before its code leaves the old story whole. A verified story that could be dropped would take its tests with it, and its behaviour could then change with no story to say so.

**STORY-9.** The acceptance tests and the implementation of a story MUST be written in different sessions. Each tests PR, implementation PR, verification PR and maintenance PR MUST be audited by a session that starts fresh and changes nothing, against the story and the rules it cites. The findings of the audit go in the pull request.

_Why:_ a session that wrote the tests would write the code to fit them, and a session that reviews its own work reads what it meant, not what it wrote. The audit of a tests PR or of a verification PR also checks that the tests invent no design (STORY-17).

### Validated by code

**STORY-10.** A story MUST be set to `verified` only by its implementation PR or its verification PR, and only when its acceptance tests pass in CI. A manual check or an approval MUST NOT replace them. The product owner's approval of the tests PR accepts the tests, and their approval of the implementation PR accepts the result. Their approval of a verification PR accepts both.

_Why:_ what the product owner asked for holds as far as something checks it. A test runs on every pull request, and a manual check runs once.

**STORY-22.** A verification PR MUST be used only for a `ready` story whose `replaces` is empty. Its step definitions MUST be written from the scenarios, not from the code. For each criterion, the description of the pull request MUST show that its scenario fails when the behaviour it describes is broken on purpose, by a change to the code that the pull request does not carry. A scenario that fails because Pixano does not do what it says MUST NOT be made to pass by changing its steps: the criterion is a gap, reported in the pull request. The product owner then moves it to a story of its own, or rewrites it, in a story PR. When every criterion of the story is a gap, its scenarios MAY lock it instead, in a tests PR.

_Why:_ the tests of a verification PR are never seen failing first, and a test that never failed may check nothing: a wrong route or a weak assertion passes too. Breaking the behaviour on purpose shows that the test sees it. A test bent to pass would record what the code does, bugs included, as what the product owner asked for. A story that replaces criteria changes a behaviour, so it takes the locked path, where the old tests guard the old behaviour until the code changes (STORY-8).

**STORY-11.** Each live criterion of a `tests_locked` or `verified` story MUST be checked by its scenario: the test folder of the story MUST bind every scenario of the story, and each step of these scenarios MUST be read by a step definition. No other acceptance test checks a criterion.

_Why:_ a criterion whose scenario does not run, or whose step no code reads, is not validated. With one test per criterion, written by the product owner, no test checks something that nobody asked for.

**STORY-12 (target).** In CI, the acceptance tests of a `tests_locked` story MUST run as strict expected failures that fail with an `AssertionError`: a test that passes, or that fails in another way, fails the run. The acceptance tests of a `verified` story MUST run as ordinary tests, on every pull request and every push. A test of either that is skipped, deselected or not collected MUST fail the run, unless it is quarantined (STORY-13). The run MUST say, for each story, which of its criteria are met: a criterion is met when its scenario passes, on every row of its examples.

_Why:_ `main` stays green while the tests wait for their code, and a test that fails for a wrong reason, such as an import error or a typo, is caught before the code is written. A test that quietly stops running validates nothing.

_Today:_ `tests/acceptance/plugin.py` runs the acceptance tests as this rule says, in the `Backend` check, with three gaps. The quarantine list is not read, so no scenario can be quarantined. A row of a scenario outline that is deselected does not fail the run while another row of it runs. The tests run on every pull request, but on a push only when a path listed in `.github/workflows/backend.yml` changes: a push that changes only `specs/` or `ui/` does not run them. No CI job runs browser tests.

**STORY-13.** A scenario MUST be quarantined only if it belongs to a `verified` story and sometimes fails when nothing changed. Its entry in the quarantine list MUST name that one scenario and one issue. A quarantined scenario is skipped, and the run reports its criterion as not met.

_Why:_ a flaky test must not block every pull request, nor stop counting without anyone seeing it. A flaky test of a locked story is a wrong test: an unlock PR takes it back.

### Acceptance tests

**STORY-14.** An acceptance test MUST reach Pixano only the way a client does: through HTTP, the command line, or a browser, which the step definitions drive with Playwright for Python. A step definition and a binding module MUST import only the standard library, their test frameworks (pytest, pytest-bdd and Playwright) and the shared helpers. The other shared helpers MAY import Pixano, to build data or start the app, and MUST NOT assert anything. A test folder MUST hold only the module that binds the scenarios of its story, and its `__init__.py`: no `conftest.py`, no pytest hook, no step definition.

_Why:_ a test that imports Pixano's code breaks when that code moves, with an import error instead of a failed criterion, and it checks the code instead of what users see. What a test expects must be in its scenario and in the `Then` steps that check it, where its reviewers read it. A hook or a step in a test folder could change the outcome of the scenarios next to it, out of the library that every story shares.

**STORY-25.** Every step definition MUST be in the step library, and MUST do one action or one check: a `Given` step builds what the scenario starts from, a `When` step does what the user does, and a `Then` step checks what the user observes. Only a `Then` step MAY assert anything. A sentence MUST be read by one step definition and no other.

_Why:_ one library makes a sentence mean the same in every story. A step definition is read once by its reviewers, and every scenario that uses it relies on it, so what they review stays short. A sentence that two step definitions read would mean whatever the first one found says.

**STORY-15.** Acceptance tests MUST use real Lance datasets and the real REST API. Only a service outside Pixano, such as the inference server, MAY be faked.

_Why:_ a test against a fake checks the fake. A service that Pixano does not own is faked so that the tests run anywhere.

**STORY-16.** A story file, a test folder and a step definition MUST NOT skip a scenario, deselect it, or expect it to fail: no `skip`, `skipif`, `xfail` or `importorskip`, and no marker that CI deselects (`slow` and `hub` today). The status of the story decides how its scenarios run (STORY-12).

_Why:_ each of them would let a test of a locked or verified story stop counting, without the product owner's approval.

**STORY-17.** A step definition MUST NOT fix a route, a payload, a status code or a command that neither a rule nor the story states. When it needs one, the tests PR MUST wait until the tech lead decides it, in a spec PR or in a story PR.

_Why:_ a test fixes the interface that the code must have. An interface invented in a step definition is a design decision that nobody agreed (SPEC-11).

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
- `tests/acceptance/`;
- `.github/`, `tests/ci/` and `scripts/verify_story.py`;
- the pytest configuration that reaches the acceptance tests: `conftest.py`, `pytest.ini`, `tox.ini` and `setup.cfg` at the root or in `tests/`, `tests/fixtures/`, and the table `[tool.pytest.ini_options]` of `pyproject.toml`.

A new dependency MUST land first, in a pull request of its own.

_Why:_ an area lets the code take the shape it needs, where a list of files would be guessed before the code exists. The paths that are always refused decide whether the implementation passes, so the implementation must not touch them. A dependency is a choice for the whole repository, and its files are no area.

### Gates

**STORY-20 (target).** The `Specs` check MUST refuse a pull request that breaks a story rule that its diff shows, and MUST name the rule. It MUST judge a pull request with the verifier of its base branch, not with the one that the pull request brings. On every push to `main`, it MUST check the names, the headers and the IDs of the stories, that each rule ID they cite exists, the links between the files of `specs/`, that each live criterion of a `tests_locked` or `verified` story has its scenario bound, and that each sentence of their scenarios is read by one step definition.

_Why:_ a gate holds when no agent can skip it. A rule that no check enforces is followed only by whoever remembers it.

_Today:_ the check tells a story file from a specification by its name (`.github/scripts/check_specs_pr.py`): a story file changes without the `spec-change` label, next to tests and code, and a name that is almost a story name stays protected. It does not read what a pull request does to a story: `scripts/verify_story.py` does not exist yet, and only the product owner's review guards the other story rules. It checks nothing on a push to `main`. The run of the acceptance tests (STORY-12) already refuses a part of what this rule lists: two stories with one number, a story without a known status, a wrong tag on a feature or a scenario, a live criterion of a `tests_locked` or `verified` story whose scenario is not bound, and a sentence of these scenarios that no step definition reads, or that several read.

**STORY-21.** CODEOWNERS MUST ask for the product owner's review on `specs/stories/` and `tests/acceptance/`, the step library included, and for the tech lead's review on `scripts/verify_story.py`.

_Why:_ the product owner accepts the stories, the steps that run them, and their results (STORY-10). The verifier decides what passes.

## How a story moves

1. **Ready.** The product owner writes the story in Gherkin, in a story PR, and opens its card. Once the pull request merges, the story is `ready`.
2. **Tests locked.** In a tests PR, an agent binds the scenarios of the story in its test folder, writes the step definitions that the step library lacks, and shows in the pull request that the scenarios fail for the right reason. It sets `allowed_paths`. A fresh session audits the pull request. The product owner approves it, and the story is `tests_locked`.
3. **Implementation.** In another session, ideally with another tool, an agent makes the tests pass. It changes no scenario and no step definition, and only the paths that the story allows. The pull request sets the story to `verified`, and closes its card.
4. **Audit.** A fresh session audits the implementation PR against the story and the rules it cites.
5. **Verified.** The acceptance tests pass in CI: that is the validation. The product owner approves, and the pull request merges. From then on, the tests run on every pull request.

A story that Pixano may already meet takes a shorter path. After step 1, an agent binds its scenarios and writes the step definitions they lack in a verification PR, shows that each scenario fails when its behaviour is broken on purpose, and sets the story to `verified`. A fresh session audits the pull request. When the scenarios pass in CI and the product owner approves, the story is verified. A scenario that fails is a gap: the product owner moves its criterion to a story of its own, which takes steps 2 to 5 (STORY-22).

## The template

[`_TEMPLATE.feature`](./_TEMPLATE.feature) is the start of every story. Copy it to `US-<n>-<slug>.feature`, and fill it in.

How to fill it:

- **The header** is the five comment lines of the template, in the same order, each as `# key: value`. A value holds no `: ` and no `#`. A list is written on its line, as `[A, B]`, or `[]` when it is empty.
- **status** is `ready` in a story PR. The other kinds of pull request change it (STORY-6).
- **card** is the issue on the team's board that links to this file, as `PM-<n>`.
- **specs** lists the IDs of the rules that the story relies on (STORY-5).
- **allowed_paths** lists the areas that the implementation may change (STORY-19). The tests PR sets it, if the story PR did not.
- **replaces** lists the criteria of verified stories that this story changes, as `US-<m> AC-<k>` (STORY-8). It is `[]` for most stories.
- **The tag of the feature** is the ID of the story, `@US-<n>`, with the number of the file name. Take the next number that no story has.
- **The name of the feature** is the title of the story: what the user can do, in a few words.
- **The description**, under the feature, says who wants what, and why: "As a …, I want …, so that …". Then what the story does not do, so that nobody builds it.
- **Each criterion** is one `Scenario`, tagged with its ID, and named with the result that a client observes, in one line. Its `Given` steps say the state before: the datasets, the records, the settings. Its `When` steps say what the user or a client does: a request, a command, an action in the app. Its `Then` steps say what they observe: the answer and its status code, what the command prints, what the app shows. `And` and `But` continue the step above. Each criterion is checkable by a test (STORY-4).
- **A criterion checked on several values** is one `Scenario Outline`, with its values in a table of `Examples`. A `Background` holds the `Given` steps that every scenario of the story starts with.
- **The sentences** say what the user does and sees, never how (STORY-23). Where a sentence that the step library already reads says what you mean, use it: each new sentence needs a new step definition.

## Open questions

- Two story PRs can take the same number before either merges, since a branch need not be up to date to merge. The check on pushes to `main` catches it after the fact, and STORY-2 lets the later `ready` story take a free number. Is that enough?
- Acceptance tests never skip, so a story whose criteria need the job queue or a worker needs PostgreSQL wherever its tests run. How do they run on a developer's machine?
- Browser scenarios run in the same test run as the others, with Playwright for Python. How does CI install the browser, and serve the app built with its frontend? Should the browser tests of the legacy app that no story asks for use the same setup, so that the repository has one?
- How does the product owner find the sentences that the step library reads, without reading code?
- Outside of stories, which pull requests may change the files that run the checks, and who approves them?
- Should a quarantine entry expire? If it does, what happens when it expires while nobody works on the repository?

## Decision log

- 2026-12-02: first version: the stories, their statuses, the kinds of pull request that change them, their acceptance tests, and the checks that enforce them (`STORY-1` to `STORY-21`) ([#884](https://github.com/pixano/pixano/pull/884)).
- 2026-12-09: a story may describe what Pixano already does. A verification PR writes its tests, shows that they can fail, and sets the story `verified` when they pass (STORY-22, STORY-4, STORY-6, STORY-7, STORY-9, STORY-10). STORY-21 is no longer a target: CODEOWNERS follows it since [#903](https://github.com/pixano/pixano/pull/903) ([#904](https://github.com/pixano/pixano/pull/904)).
- 2026-12-09: stories are written in Gherkin, and their scenarios run as their acceptance tests. A criterion is a scenario tagged with its ID, in the product owner's words, and one library of step definitions runs every story (STORY-23 to STORY-25; STORY-2, STORY-3, STORY-8, STORY-11, STORY-13, STORY-14, STORY-16, STORY-17, STORY-19 to STORY-22). Browser tests have no folder of their own: their steps drive the browser with Playwright for Python ([#912](https://github.com/pixano/pixano/pull/912)).
- 2026-12-12: the `_Today:_` lines of STORY-12 and STORY-20 say what the plugin of the acceptance tests and the `Specs` check do now. No rule changes ([#917](https://github.com/pixano/pixano/pull/917)).
