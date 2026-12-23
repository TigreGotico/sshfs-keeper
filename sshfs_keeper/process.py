"""Child processes that end with the code that waits for them."""

import asyncio
import contextlib
import os
import signal
from collections.abc import AsyncIterator

_END_TIMEOUT = 5
"""Seconds that a process gets to end after SIGTERM."""


@contextlib.asynccontextmanager
async def child_process(*cmd: str) -> AsyncIterator[asyncio.subprocess.Process]:
    """Run *cmd* in its own process group, and end the group when the block ends before the process."""
    start = asyncio.ensure_future(
        asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    )
    try:
        proc = await asyncio.shield(start)
    except asyncio.CancelledError:
        with contextlib.suppress(OSError):  # the program can be missing
            await _end(await start)
        raise
    try:
        yield proc
    finally:
        await _end(proc)


async def _end(proc: asyncio.subprocess.Process) -> None:
    """Send SIGTERM to the group of a running *proc*, then SIGKILL after the time limit.

    The group matters for lsyncd: it waits for its rsync after a SIGTERM.
    """
    if proc.returncode is not None:
        return
    _signal_group(proc, signal.SIGTERM)
    try:
        async with asyncio.timeout(_END_TIMEOUT):
            await proc.communicate()
    except TimeoutError:
        pass
    finally:
        if proc.returncode is None:
            _signal_group(proc, signal.SIGKILL)


def _signal_group(proc: asyncio.subprocess.Process, sig: signal.Signals) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, sig)
