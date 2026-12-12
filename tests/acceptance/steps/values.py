# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What a sentence can hold besides a number or a name: the types that its pattern names."""

import re
from typing import Any


def _name(text: str) -> str:
    """Read what is between two quotes of the sentence, which holds no quote itself."""
    return text


def _names(text: str) -> list[str]:
    """Read names between quotes, as in `"a", "b" and "c"`."""
    return re.findall(r'"([^"]+)"', text)


# parsers.parse reads a value of each type with this pattern, and nothing else.
_name.pattern = r'[^"]+'  # type: ignore[attr-defined]
_names.pattern = r'"[^"]+"(?:(?:, | and )"[^"]+")*'  # type: ignore[attr-defined]

# Given to parsers.parse as its `extra_types`. `"{name:Name}"` is the text between two quotes: without
# the type, it would run past the closing quote. `{names:Names}` is a list of names.
TYPES: dict[str, Any] = {"Name": _name, "Names": _names}
