# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The names of datasets, and the texts that a database can hold."""

import unicodedata


def checked_name(name: str) -> str:
    """A name that a dataset can have: people can read it, and a database can hold it. Any script is one (IO-147).

    Raises:
        ValueError: It is none. The message says what is wrong with it, to be read after what holds the name.
    """
    if not name.strip():
        raise ValueError("must not be empty")
    if any(unicodedata.category(character) == "Cc" for character in name):
        raise ValueError("must not contain a control character")
    return checked_text(name)


def checked_text(text: str) -> str:
    """A text that every database can hold: PostgreSQL takes no null character, and none takes half of a character.

    Raises:
        ValueError: It is none. The message says what is wrong with it, to be read after what holds the text.
    """
    if "\0" in text:
        raise ValueError("must not contain a null character")
    if any(unicodedata.category(character) == "Cs" for character in text):
        raise ValueError("must not contain half of a character, as a text that was cut in an emoji does")
    return text
