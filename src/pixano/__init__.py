# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import logging


logging.basicConfig(level=logging.INFO)
# Alembic tells each step of its own at INFO, from its import on: `pixano init` says what it did.
logging.getLogger("alembic").setLevel(logging.WARNING)
