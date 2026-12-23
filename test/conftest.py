"""Gives the suite a temporary home: the package reads HOME when it is imported."""

import os
import tempfile

_home = tempfile.TemporaryDirectory(prefix="sshfs-keeper-test-")
os.environ["HOME"] = _home.name
