# Acceptance tests

The acceptance tests of the user stories in [`specs/stories/`](../../specs/stories/README.md). A story is written in Gherkin, and its scenarios are its acceptance tests: pytest-bdd runs them. The story rules say what a test may do (STORY-11 to STORY-19, STORY-23 to STORY-25). This file says how to make the scenarios of a story run, and how they run.

Each step definition comes with the tests of the first story that needs it.

## Make the scenarios of a story run

1. **Bind them.** The test folder of `US-<n>` is `tests/acceptance/us_<n>/`. It holds an `__init__.py` without code, and one module, `test_us_<n>.py`, that does one thing (STORY-14):

   ```python
   """The scenarios of US-3."""

   from pytest_bdd import scenarios


   scenarios("../../../specs/stories/US-3-fill-a-dataset-from-folders-of-images.feature")
   ```

2. **Write the step definitions that are missing.** Run the story: the run names each sentence that no step definition reads. A new step definition goes to the module of its subject in [`steps/`](./steps/), and never changes the sentence (STORY-24):

   ```python
   """Records."""

   from pytest_bdd import parsers, then, when


   @when(parsers.parse("I ask for {size:d} of its records"), target_fixture="answer")
   def ask_for_a_page_of_records(api, dataset_id, size):
       """Asks the REST API for the first records of the dataset, that many at most."""
       return api.get(f"/datasets/{dataset_id}/records", params={"limit": size})


   @then(parsers.parse("the answer has the status {status:d}"))
   def the_answer_has_the_status(answer, status):
       """Checks the HTTP status code of the last answer."""
       assert answer.status_code == status, answer.text
   ```

   - It does one action or one check. Only a `Then` step asserts (STORY-25).
   - `target_fixture` names what it returns, so that a later step can ask for it, like a fixture.
   - A value without a type reads any text, quotes included. `"{record}"` would also read `"cat-1", with the name "Cat"`, and two step definitions could then read one sentence. The run refuses that. For a value between quotes, use `sentence` from [`helpers.py`](./helpers.py), whose type `Text` reads no quote: `@given(sentence('my folder "{folder:Text}" holds {count:d} images'))`.
   - [`conftest.py`](./conftest.py) imports each module of `steps/`. A new module needs its line there.

## How a step reaches Pixano

A step definition imports nothing from Pixano (STORY-14). It asks for these fixtures, from [`conftest.py`](./conftest.py):

| Fixture         | What it gives                                                                                                                                                                                                                                                                  |
| --------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `data_dir`      | A new data directory, made with `pixano init`, whose library holds no dataset.                                                                                                                                                                                                 |
| `server`        | Pixano, started with `pixano server run` on `data_dir`, in a process of its own, with no inference and no job queue. `server.stop()` then `server.start()` restart it. No process is left after the test, unless pytest is killed without a chance to clean up, as by SIGKILL. |
| `api`           | An HTTP client of that server, which reaches it after a restart too. An error in the app is answered 500, and the log of the server is shown with the test that failed.                                                                                                        |
| `pixano`        | Runs the `pixano` command line in a temporary directory: `pixano("data", "formats")` returns its `returncode`, `stdout` and `stderr`.                                                                                                                                          |
| `image_dataset` | Imports an image dataset into `data_dir` with `pixano data import`, and returns its id. A record is a line of the Pixano JSONL format without its `views`: an `id`, and `entities`.                                                                                            |
| `folders`       | Where the user keeps their folders of images. `write_images` of `helpers.py` writes one.                                                                                                                                                                                       |
| `earlier_jobs`  | The ids of the import jobs that the `Given` steps ran to their end. The step that runs one adds its id.                                                                                                                                                                        |
| `earlier_ids`   | The ID of each dataset that the `Given` steps filled, by its name. The step that fills one adds its ID.                                                                                                                                                                        |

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
- a check in a `Given` or a `When` step that fails;
- a test that is no scenario of its story;
- a test that skips or that calls `pytest.xfail()`, and a marker that skips a test or expects it to fail;
- a test folder that holds anything else than the binding module and an empty `__init__.py`.

At the end of the run, the section "acceptance criteria" says, for each story, which of its criteria are met. The run never succeeds when a criterion that it checked is not as it should be. A scenario outline meets its criterion when every row of its examples passes. In CI, a criterion of a `tests_locked` or `verified` story that is not in the run fails it, and so does a story that cannot be read.

```sh
uv run pytest tests/acceptance                                       # every story
uv run pytest tests/acceptance/us_3 --gherkin-terminal-reporter -vv  # one story, with its sentences
```

The tests of the plugin go in `tests/ci/`. They are not shared helpers, so a pull request that changes both is split in two (STORY-6).

## Not done yet

- The quarantine list of STORY-13 is not read: no scenario can be quarantined yet.
- A row of a scenario outline that is deselected with `-k` does not fail the run while another row of it runs.
- No step drives a browser yet: CI has to install one, and to serve the app built with its frontend.
