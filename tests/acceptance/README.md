# Acceptance tests

The acceptance tests of the user stories in [`specs/stories/`](../../specs/stories/README.md). The story rules say what a test may do (STORY-11 to STORY-19). This file says how to write one, and how they run.

## Where a test goes

The tests of `US-<n>` go in `tests/acceptance/us_<n>/`, in files named `test_<what>.py`, with an `__init__.py` so that two stories may use the same file names. A test folder holds no `conftest.py` (STORY-14).

Each test names the criteria it checks, on its function, one marker per criterion (STORY-11):

```python
import pytest


@pytest.mark.criterion("AC-1")
def test_a_new_dataset_is_listed(api, image_dataset):
    dataset_id = image_dataset("pets", [{"id": "cat-1"}, {"id": "dog-1"}])

    answer = api.get("/datasets")

    assert answer.status_code == 200
    assert dataset_id in [dataset["id"] for dataset in answer.json()]
```

## How a test reaches Pixano

A test imports nothing from Pixano (STORY-14). It asks for these fixtures, from [`conftest.py`](./conftest.py):

| Fixture         | What it gives                                                                                                                                                                       |
| --------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `data_dir`      | A new data directory, made with `pixano init`, whose library holds no dataset.                                                                                                      |
| `api`           | An HTTP client of the app that `pixano server run` serves on `data_dir`, with no inference and no database. An error in the app is answered 500, as a client sees it.               |
| `pixano`        | Runs the `pixano` command line in a temporary directory: `pixano("data", "formats")` returns its `returncode`, `stdout` and `stderr`.                                               |
| `image_dataset` | Imports an image dataset into `data_dir` with `pixano data import`, and returns its id. A record is a line of the Pixano JSONL format without its `views`: an `id`, and `entities`. |

A fixture that cannot build what a test starts from raises `SetupError`, which is no `AssertionError`: a test of a locked story then fails the run, instead of counting as an expected failure.

A tests PR or a verification PR may add the fixtures that its story needs, in [`conftest.py`](./conftest.py) and [`helpers.py`](./helpers.py). They build data and start Pixano, and never check anything.

## How they run

The status of the story decides, through [`plugin.py`](./plugin.py) (STORY-12):

| Status of the story      | How its tests run                                                                             |
| ------------------------ | --------------------------------------------------------------------------------------------- |
| `verified`               | As ordinary tests. A test that fails fails the run.                                           |
| `tests_locked`           | As strict expected failures. A test passes the run only if it fails with an `AssertionError`. |
| `ready`, `dropped`, none | Each test is an error that says why.                                                          |

A test that skips, a marker that skips a test or expects it to fail, a test that names no criterion or a criterion that its story does not have: each is an error that says why.

At the end of the run, the section "acceptance criteria" says, for each story, which of its criteria are met. In CI, a live criterion of a `tests_locked` or `verified` story that no test of the run names fails the run. Elsewhere, it only warns, so that you can run one test.

```sh
uv run pytest tests/acceptance            # every story
uv run pytest tests/acceptance/us_3       # one story
```

## Not done yet

- The quarantine list of STORY-13 is not read: no test can be quarantined yet.
- A test deselected with `-k` or `-m` fails the run only when its criterion has no other test in the run.
- Browser acceptance tests wait for a harness that runs browser tests.
