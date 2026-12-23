"""Child processes that end with the code that waits for them, and the bookkeeping of parallel tasks."""

import asyncio
import contextlib
import logging
import os
import signal
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

log = logging.getLogger(__name__)

END_TIMEOUT = 5
"""Seconds that a process gets to end after SIGTERM."""


@contextlib.asynccontextmanager
async def child_process(
    *cmd: str, group: bool, end_timeout: float | None = None, pass_fds: tuple[int, ...] = (),
) -> AsyncIterator[asyncio.subprocess.Process]:
    """Run *cmd* in a session of its own, and end it when the block raises or is cancelled.

    With *group*, the signals go to all processes of the session. Do not set it for a mount
    command: the ssh of a live mount stays in the group of the sshfs command that has ended.
    """
    start = asyncio.ensure_future(
        asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            pass_fds=pass_fds,
        )
    )
    timeout = END_TIMEOUT if end_timeout is None else end_timeout
    try:
        proc = await asyncio.shield(start)
    except asyncio.CancelledError:
        with contextlib.suppress(OSError):  # the program can be missing
            await _end(await start, group, timeout)
        raise
    try:
        yield proc
    except BaseException:
        await _end(proc, group, timeout)
        raise


async def _end(proc: asyncio.subprocess.Process, group: bool, timeout: float) -> None:
    """Send SIGTERM, then SIGKILL to what is left after *timeout* seconds.

    A group can outlive its first process: lsyncd leaves its rsync behind, for example.
    """

    def send(sig: int) -> bool:
        """Return False when no process is left."""
        try:
            if group:
                os.killpg(proc.pid, sig)
            elif proc.returncode is None:
                os.kill(proc.pid, sig)
            else:
                return False
            return True
        except (ProcessLookupError, PermissionError):  # macOS: EPERM for a group of zombies
            return False

    async def wait(seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                while proc.returncode is None or send(0):
                    await asyncio.sleep(0.02)

    send(signal.SIGTERM)
    output = asyncio.ensure_future(proc.communicate())  # a full pipe would block the exit
    try:
        await wait(timeout)
    finally:
        if send(signal.SIGKILL):
            await wait(1)
        output.cancel()
        await asyncio.gather(output, return_exceptions=True)


class Tasks:
    """Background tasks, at most one for each state object."""

    def __init__(self) -> None:
        self._tasks: dict[int, asyncio.Task[Any]] = {}

    def __contains__(self, state: Any) -> bool:
        return id(state) in self._tasks

    def start(self, function: Callable[..., Coroutine[Any, Any, Any]], state: Any, *arguments: Any) -> None:
        """Run *function* with *state* and *arguments*, unless a task for this same state still runs."""
        key = id(state)
        if key in self._tasks:
            return
        task = asyncio.create_task(function(state, *arguments))
        self._tasks[key] = task
        task.add_done_callback(lambda _: self._done(key))

    def _done(self, key: int) -> None:
        task = self._tasks.pop(key)
        if not task.cancelled() and task.exception():
            log.error("Background task failed", exc_info=task.exception())

    async def stop(self) -> None:
        """Cancel the tasks and wait until they have ended their processes."""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
