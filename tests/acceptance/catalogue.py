# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""List the sentences that the step library reads, for who writes a story.

    uv run python -m tests.acceptance.catalogue

writes tests/acceptance/STEPS.md. A test fails when that file is out of date.
"""

import importlib
import inspect
import pkgutil
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from pytest_bdd.parsers import StepParser
from pytest_bdd.steps import step_function_context_registry

from tests.acceptance import steps


CATALOGUE = Path(__file__).parent / "STEPS.md"
# The type of a value in a pattern, which says nothing to who writes a story: `{count:d}`.
VALUE_TYPE = re.compile(r"\{(\w+):[^}]*\}")
INTRODUCTION = (
    "# Sentences for the stories\n\n"
    "<!-- Written by `uv run python -m tests.acceptance.catalogue`. Do not edit it by hand. -->\n\n"
    "The sentences that the step definitions of [`steps/`](./steps/) read today. A scenario may use any other "
    "sentence: it then needs a new step definition, which comes with the tests of its story (STORY-24).\n\n"
    "A name in braces stands for a value: a number, a text between quotes, or `{names}`, several names between "
    'quotes as in `"a", "b" and "c"`. An `And` or a `But` continues the step above it, so it uses the sentences of '
    "the same list.\n"
)


@dataclass(frozen=True)
class StepDefinition:
    """One sentence that the step library reads.

    Attributes:
        keyword: `given`, `when` or `then`, or None for a step definition that reads any of them.
        parser: What reads the sentence. Its `name` is the sentence, as the decorator gives it.
        function: What the step runs.
    """

    keyword: str | None
    parser: StepParser
    function: Callable[..., Any]

    @property
    def sentence(self) -> str:
        """The sentence, as who writes a story reads it."""
        return VALUE_TYPE.sub(r"{\1}", self.parser.name)


def step_modules() -> list[ModuleType]:
    """Import the modules of the step library."""
    return [
        importlib.import_module(f"{steps.__name__}.{module.name}") for module in pkgutil.iter_modules(steps.__path__)
    ]


def definitions(module: ModuleType) -> list[StepDefinition]:
    """List the step definitions of a module, in the order of the file."""
    found = [
        StepDefinition(context.type, context.parser, context.step_func)
        for context in step_function_context_registry.values()
        if context.step_func.__module__ == module.__name__
    ]
    return sorted(found, key=lambda step: (inspect.getsourcelines(step.function)[1], step.sentence))


def catalogue() -> Iterator[str]:
    """Write the catalogue: the sentences by keyword, then by subject."""
    yield INTRODUCTION
    for keyword, meaning in (
        ("given", "what the scenario starts from"),
        ("when", "what the user does"),
        ("then", "what the user observes"),
    ):
        yield f"## {keyword.capitalize()}: {meaning}\n"
        for module in step_modules():
            chosen = [step for step in definitions(module) if step.keyword == keyword]
            if not chosen:
                continue
            yield f"### {(inspect.getdoc(module) or '').splitlines()[0].rstrip('.')}\n"
            functions = list(dict.fromkeys(step.function for step in chosen))
            yield "".join(
                f"- {' or '.join(f'`{step.sentence}`' for step in chosen if step.function is function)}: "
                f"{' '.join((inspect.getdoc(function) or '').split())}\n"
                for function in functions
            )


def text() -> str:
    """Return the whole catalogue, as its file holds it."""
    return "\n".join(catalogue())


if __name__ == "__main__":
    CATALOGUE.write_text(text(), encoding="utf-8")
