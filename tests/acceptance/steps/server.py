# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The server: Pixano as it stops and starts."""

from pytest_bdd import when


@when("I restart Pixano")
def i_restart_pixano(server):
    """Stops the server, then starts it again, in a new process, on the same data directory."""
    server.stop()
    server.start()
