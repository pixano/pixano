# Acceptance tests

The acceptance tests of the user stories in [`specs/stories/`](../../specs/stories/README.md). A story is written in Gherkin, and its scenarios are its acceptance tests: pytest-bdd runs them. The story rules say what a test may do (STORY-11 to STORY-19, STORY-23 to STORY-25). This file says how to make the scenarios of a story run, and how they run.

To write a story, see the [story rules](../../specs/stories/README.md), and [`STEPS.md`](./STEPS.md) for the sentences that run already.

## Make the scenarios of a story run

1. **Bind them.** The test folder of `US-<n>` is `tests/acceptance/us_<n>/`. It holds an `__init__.py` without code, and one module, `test_us_<n>.py`, that does one thing (STORY-14):

   ```python
   """The scenarios of US-3."""

   from pytest_bdd import scenarios


   scenarios("../../../specs/stories/US-3-list-the-datasets.feature")
   ```

2. **Write the step definitions that are missing.** Run the story: the run names each sentence that no step definition reads. A new step definition goes to the module of its subject in [`steps/`](./steps/), and never changes the sentence (STORY-24):

   ```python
   @when(parsers.parse('I ask for the box "{box:Name}"', TYPES), target_fixture="answer")
   def ask_for_a_box(api, dataset_id, box):
       """Asks the REST API for the box that has this id."""
       return api.get(f"/datasets/{dataset_id}/bboxes/{box}")
   ```

   - It does one action or one check. Only a `Then` step asserts (STORY-25).
   - Its sentence is a plain string or a `parsers.parse` pattern. A text between quotes is a `"{value:Name}"`, and several names are `{values:Names}`: the types are in [`steps/values.py`](./steps/values.py). Without a type, a value runs past its closing quote, and two step definitions can read one sentence.
   - `target_fixture` gives what it returns to the next steps. The steps of today share two values: `dataset_id`, the dataset of the scenario, and `answer`, the last answer of the REST API.
   - Its docstring says what it does, for who writes a story.
   - [`conftest.py`](./conftest.py) imports each module of `steps/`. A new module needs its line there.

3. **Update the list of sentences**: `uv run python -m tests.acceptance.catalogue` writes [`STEPS.md`](./STEPS.md). A test fails when it is out of date.

## How a step reaches Pixano

A step definition imports nothing from Pixano (STORY-14). It asks for these fixtures, from [`conftest.py`](./conftest.py):

| Fixture         | What it gives                                                                                                                                                                       |
| --------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `data_dir`      | A new data directory, made with `pixano init`, whose library holds no dataset.                                                                                                      |
| `api`           | An HTTP client of the app that `pixano server run` serves on `data_dir`, with no inference and no database. An error in the app is answered 500, as a client sees it.               |
| `pixano`        | Runs the `pixano` command line in a temporary directory: `pixano("data", "formats")` returns its `returncode`, `stdout` and `stderr`.                                               |
| `image_dataset` | Imports an image dataset into `data_dir` with `pixano data import`, and returns its id. A record is a line of the Pixano JSONL format without its `views`: an `id`, and `entities`. |

A fixture that cannot build what a scenario starts from raises `SetupError`, which is no `AssertionError`: a locked scenario then fails the run, instead of counting as an expected failure.

A tests PR or a verification PR may add the fixtures that its story needs, in [`conftest.py`](./conftest.py) and [`helpers.py`](./helpers.py). They build data and start Pixano, and never check anything.

## How they run

The status of the story decides, through [`plugin.py`](./plugin.py) (STORY-12):

| Status of the story      | How its scenarios run                                                                                             |
| ------------------------ | ----------------------------------------------------------------------------------------------------------------- |
| `verified`               | As ordinary tests. A scenario that fails fails the run.                                                           |
| `tests_locked`           | As strict expected failures. A scenario passes the run only if a check of a `Then` step fails (`AssertionError`). |
| `ready`, `dropped`, none | Each test is an error that says why.                                                                              |

These fail the run too, and say why:

- a sentence that no step definition reads, or that two read, before the scenario starts;
- a test that is no scenario of its story, a test that skips, and a marker that skips a test or expects it to fail;
- a test folder that holds anything else than the binding module and an empty `__init__.py`.

At the end of the run, the section "acceptance criteria" says, for each story, which of its criteria are met. A scenario outline meets its criterion when every row of its examples passes. In CI, a criterion of a `tests_locked` or `verified` story that is not in the run fails it, and so does a story that cannot be read.

```sh
uv run pytest tests/acceptance                                       # every story
uv run pytest tests/acceptance/us_3 --gherkin-terminal-reporter -vv  # one story, with its sentences
```

## Not done yet

- The quarantine list of STORY-13 is not read: no scenario can be quarantined yet.
- A row of a scenario outline that is deselected with `-k` does not fail the run while another row of it runs.
- No step drives a browser yet: CI has to install one, and to serve the app built with its frontend.
