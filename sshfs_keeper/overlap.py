"""Which paths the running sync jobs use, so that two jobs never work on the same files."""

import contextlib
import hashlib
import json
import os
import posixpath
import re
from collections.abc import Iterable, Iterator
from pathlib import PurePosixPath

from sshfs_keeper.config import CONFIG_DIR
from sshfs_keeper.mount import IS_MACOS, _parse_proc_mounts

Location = tuple[str, str]
"""A host and a path. The host is empty for a local path."""

_CAN_FREEZE = ("fuse", "nfs", "cifs", "smb", "9p", "ceph", "afs", "autofs")
"""Start of the names of file systems that can stop to answer."""


def _mounts_that_can_freeze() -> set[str]:
    if IS_MACOS:
        return _parse_proc_mounts()
    with open("/proc/mounts") as fh:
        found = {mountpoint for _, mountpoint, kind, *_ in map(str.split, fh) if kind.startswith(_CAN_FREEZE)}
    # the kernel writes a space as \040
    return {re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), mountpoint) for mountpoint in found}


def _resolve(path: str) -> str:
    """Return the absolute *path* without symbolic links.

    Unlike ``os.path.realpath``, it reads nothing in a mount that can freeze, because that would block the daemon.
    """
    mounts = _mounts_that_can_freeze()
    done = "/"
    rest = os.path.join(os.getcwd(), path).split("/")[::-1]
    links = 0
    while rest:
        part = rest.pop()
        if part == "..":
            done = os.path.dirname(done)
            continue
        step = os.path.normpath(os.path.join(done, part))
        if step in mounts:
            return os.path.normpath("/".join([step, *rest[::-1]]))
        try:
            link = os.readlink(step)
        except (OSError, ValueError):  # not a link, or not there
            done = step
            continue
        links += 1
        if links > 40:
            return step  # the links form a circle
        if link.startswith("/"):
            done = "/"
        rest += link.split("/")[::-1]
    return done


def location(path: str) -> Location:
    """Return the location of *path*, a local path or ``user@host:path``."""
    host, colon, remote_path = path.partition(":")
    if not colon or "/" in host:
        return "", _resolve(path)
    remote_path = re.sub(r"^~(/+|$)", "", remote_path)  # the same folder as a relative path
    return host.rpartition("@")[2].lower(), posixpath.normpath(re.sub("/+", "/", remote_path))


def overlap(some: Iterable[Location], others: Iterable[Location]) -> bool:
    """Return True when one of *some* is equal to, inside or around one of *others*."""
    others = [(host, PurePosixPath(path)) for host, path in others]
    for host, name in some:
        path = PurePosixPath(name)
        for other_host, other in others:
            if host != other_host:
                continue
            if path.is_absolute() != other.is_absolute():
                return True  # the home folder on the remote host is not known
            if path.is_relative_to(other) or other.is_relative_to(path):
                return True
    return False


@contextlib.contextmanager
def hold(locations: list[Location]) -> Iterator[int]:
    """Record that a job uses *locations*. Yields a file descriptor that the sync command must inherit.

    The record is a lock, so it stays when the daemon is killed and the command runs on.

    Raises:
        BlockingIOError: When a job with the same locations runs.
    """
    import fcntl  # not on Windows, where install-service still imports this module

    folder = CONFIG_DIR / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    text = json.dumps(locations)
    with open(folder / hashlib.sha256(text.encode()).hexdigest()[:32], "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fh.truncate(0)
        fh.write(text)
        fh.flush()
        yield fh.fileno()


def in_use() -> list[Location]:
    """Return the locations of all running jobs, also of a sync that has outlived a killed daemon."""
    import fcntl

    found: list[Location] = []
    for file in (CONFIG_DIR / "locks").glob("*"):
        with open(file) as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                found += [(host, path) for host, path in json.load(fh)]
    return found
