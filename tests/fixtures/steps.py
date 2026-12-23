# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Something that happens at a chosen instant of what runs: before one line of a module, whichever it is."""

import sys
from collections.abc import Callable
from contextlib import suppress
from types import FrameType, ModuleType


def run_until(module: ModuleType, step: int, happens: Callable[[], object], run: Callable, *args: object) -> bool:
    """Run it, and have something happen before the `step`-th line of this module that it goes through, from 1.

    What it then fails with is passed over: the caller looks at what is left.

    Returns:
        Whether it went through as many lines.
    """
    lines = 0

    def on_line(_frame: FrameType, event: str, _arg: object) -> Callable:
        nonlocal lines
        if event == "line":
            lines += 1
            if lines == step:
                happens()
        return on_line

    def on_call(frame: FrameType, _event: str, _arg: object) -> Callable | None:
        return on_line if frame.f_code.co_filename == module.__file__ else None

    before = sys.gettrace()
    sys.settrace(on_call)
    try:
        with suppress(Exception):
            run(*args)
    finally:
        sys.settrace(before)
    return lines >= step
