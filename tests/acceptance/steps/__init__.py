# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The step library: the step definitions of every story, one module per subject (STORY-25).

Each step definition does one action or one check, and only a `Then` step asserts. Its sentence is a
plain string or a `parsers.parse` pattern, and its docstring says what it does: the catalogue,
tests/acceptance/STEPS.md, is made of both. The conftest.py of tests/acceptance/ imports each module.
"""
