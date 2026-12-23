"""Sync jobs and mount attempts leave no process behind when the daemon stops. The processes are real."""

import asyncio
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Coroutine
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sshfs_keeper import mount as mount_module
from sshfs_keeper import process as process_module
from sshfs_keeper.config import AppConfig, DaemonConfig, MountConfig
from sshfs_keeper.main import _cmd_install_service
from sshfs_keeper.monitor import Monitor, MountStatus
from sshfs_keeper.sync import SyncConfig, SyncManager, SyncState

# Records its PID and the PID of its child, then runs until the child ends.
# Like lsyncd, it only waits for the child after a SIGTERM.
WAITS_FOR_ITS_CHILD = """#!/bin/sh
trap : TERM
sleep 60 &
echo $$ $! >> "{pids}"
while kill -0 $! 2>/dev/null; do wait; done
"""

# The first process ends on SIGTERM. Its child ignores SIGTERM and stays in the group.
LEAVES_A_CHILD = """#!/bin/sh
trap "exit 20" TERM
(trap "" TERM; exec sleep 60) >/dev/null 2>&1 &
echo $$ $! >> "{pids}"
while :; do sleep 0.1; done
"""

# The first process has ended. Its child holds the output open, so the job still runs.
HAS_LEFT_A_CHILD = """#!/bin/sh
sleep 60 &
echo $! >> "{pids}"
"""

RUNS_ON = """#!/bin/sh
echo $$ >> "{pids}"
exec sleep 60
"""

IGNORES_SIGTERM = """#!/bin/sh
trap "" TERM
echo $$ >> "{pids}"
for _ in $(seq 600); do sleep 0.1; done
"""


@pytest.fixture
def install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], Path]:
    """Put a script on PATH as rsync and sshfs. Returns the file with the PIDs."""
    pids = tmp_path / "pids"
    pids.touch()
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")

    def write(script: str) -> Path:
        for name in ("rsync", "sshfs", "rclone"):
            (tmp_path / name).write_text(script.format(pids=pids))
            (tmp_path / name).chmod(0o755)
        return pids

    return write


def _is_running(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
    except FileNotFoundError:
        return False


async def _all_end(pids: Path) -> bool:
    """Return True when each recorded process ends within 2 seconds."""
    for _ in range(40):
        if not any(map(_is_running, map(int, pids.read_text().split()))):
            return True
        await asyncio.sleep(0.05)
    return False


def _advance(seconds: float) -> None:
    loop = asyncio.get_running_loop()
    clock = loop.time
    loop.time = lambda: clock() + seconds  # type: ignore[method-assign]


async def _wait_for(condition: Callable[[], object]) -> None:
    end = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < end, "time limit"
        await asyncio.sleep(0.01)


def _sync_manager() -> SyncManager:
    return SyncManager({"j": SyncState(config=SyncConfig(name="j", source="/s", target="/d"))})


def _monitor(tmp_path: Path) -> Monitor:
    mount = MountConfig(name="m", remote="u@h:/p", local=str(tmp_path / "mnt"))
    return Monitor(AppConfig(daemon=DaemonConfig(remount_delay=0), mounts=[mount]))


async def _stop_at(service: SyncManager | Monitor, pids: Path, loop_steps: int | None) -> None:
    await service.start()
    if loop_steps is None:
        async with asyncio.timeout(20):
            while not pids.read_text().endswith("\n"):
                await asyncio.sleep(0.01)
    for _ in range(loop_steps or 0):
        await asyncio.sleep(0)
    async with asyncio.timeout(20):
        await service.stop()


@pytest.mark.parametrize("loop_steps", [0, 1, 2, 3, 4, None])
@pytest.mark.parametrize("kind", ["sync", "mount"])
async def test_stop_ends_the_process_at_any_point(
    tmp_path: Path, install: Callable[[str], Path], kind: str, loop_steps: int | None,
) -> None:
    """None waits until the process runs. Fewer steps stop before or while it starts."""
    pids = install(WAITS_FOR_ITS_CHILD if kind == "sync" else RUNS_ON)
    await _stop_at(_sync_manager() if kind == "sync" else _monitor(tmp_path), pids, loop_steps)
    assert await _all_end(pids)


@pytest.mark.parametrize(
    ("script", "ends_on_sigterm"),
    [(IGNORES_SIGTERM, False), (LEAVES_A_CHILD, False), (HAS_LEFT_A_CHILD, True)],
    ids=["ignores", "leaves-a-child", "has-left-a-child"],
)
async def test_stop_kills_each_process_of_a_sync_after_five_seconds(
    install: Callable[[str], Path], script: str, ends_on_sigterm: bool,
) -> None:
    pids = install(script)
    manager = _sync_manager()
    await manager.start()
    await _wait_for(lambda: pids.read_text().endswith("\n"))
    await asyncio.sleep(0.1)  # the shell sets its trap
    stop = asyncio.create_task(manager.stop())
    await asyncio.sleep(0.1)
    _advance(4)
    await asyncio.sleep(0.2)
    assert stop.done() is ends_on_sigterm
    _advance(1)
    async with asyncio.timeout(20):
        await stop
    assert await _all_end(pids)


async def test_stop_before_the_start_does_nothing(tmp_path: Path) -> None:
    await _sync_manager().stop()
    await _monitor(tmp_path).stop()


@pytest.mark.parametrize("program", [None, "#!/bin/sh\nexit 127\n", "#!/bin/sh\n"], ids=["missing", "broken", "silent"])
async def test_a_probe_that_cannot_run_does_not_unmount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, program: str | None,
) -> None:
    """An upgrade can replace the Python of the running daemon."""
    monitor = _monitor(tmp_path)
    state = monitor.states["m"]
    state.status = MountStatus.HEALTHY
    python = tmp_path / "python"
    if program:
        python.write_text(program)
        python.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(python))
    monkeypatch.setattr(mount_module, "_parse_proc_mounts", lambda: {state.config.local})
    unmounts: list[MountConfig] = []
    monkeypatch.setattr(mount_module, "unmount", unmounts.append)
    await monitor._check_one(state)
    assert (unmounts, state.status) == ([], MountStatus.HEALTHY)
    [snapshot] = await monitor.get_snapshot()
    assert snapshot["usage"] is None
    assert "probe" in snapshot["last_error"]

    monkeypatch.undo()
    monkeypatch.setattr(mount_module, "_parse_proc_mounts", lambda: {state.config.local})
    Path(state.config.local).mkdir()
    await monitor._check_one(state)
    [snapshot] = await monitor.get_snapshot()
    assert snapshot["last_error"] is None


async def test_a_cancelled_mount_command_leaves_its_group_alone(install: Callable[[str], Path]) -> None:
    """The ssh of a live mount stays in the group of the sshfs command, which has ended but still looks alive."""
    pids = install('#!/bin/sh\nsleep 60 >/dev/null 2>&1 &\necho $! >> "{pids}"\n')
    with pytest.raises(asyncio.CancelledError):
        async with process_module.child_process("sshfs", group=False) as proc:
            while not pids.read_text():
                time.sleep(0.01)
            time.sleep(0.3)  # the loop cannot see the exit
            assert proc.returncode is None
            raise asyncio.CancelledError
    await asyncio.sleep(0.2)
    [ssh] = map(int, pids.read_text().split())
    alive = _is_running(ssh)
    os.kill(ssh, signal.SIGKILL)
    assert alive


# ------------------------------------------------------------------
# Time limits. The clock of the event loop jumps, so no test waits for a limit.
# ------------------------------------------------------------------

# Runs until the test makes the file "done"
UNTIL_DONE = """#!/bin/sh
echo $$ >> "{pids}"
while [ ! -e "{pids}.done" ]; do sleep 0.02; done
"""


async def _ends_after(
    call: Coroutine[Any, Any, Any], pids: Path, seconds: float,
) -> tuple[bool, asyncio.Task[Any]]:
    """Start *call*, let *seconds* pass while its program runs, and tell whether the call has ended."""
    task = asyncio.create_task(call)
    await _wait_for(pids.read_text)
    _advance(seconds)
    for _ in range(10):
        await asyncio.sleep(0.05)
    return task.done(), task


async def test_a_sync_has_no_time_limit(install: Callable[[str], Path]) -> None:
    pids = install(UNTIL_DONE)
    manager = _sync_manager()
    ended, task = await _ends_after(manager._run_job(manager.states["j"], manager.states["j"].config, []), pids, 30 * 86400)
    assert not ended
    Path(f"{pids}.done").touch()
    await task
    assert manager.states["j"].status.value == "ok"


@pytest.mark.parametrize("tool", ["sshfs", "rclone"])
@pytest.mark.parametrize(("seconds", "in_time"), [(110, True), (121, False)])
async def test_a_mount_command_has_two_minutes(
    tmp_path: Path, install: Callable[[str], Path], tool: str, seconds: int, in_time: bool,
) -> None:
    pids = install(UNTIL_DONE)
    cfg = MountConfig(name="m", remote="u@h:/p", local=str(tmp_path / "mnt"), mount_tool=tool)
    ended, task = await _ends_after(mount_module.mount(cfg), pids, seconds)
    assert ended is not in_time
    Path(f"{pids}.done").touch()
    assert await task == ((True, None) if in_time else (False, f"{tool} timed out after 120s"))
    assert await _all_end(pids)


@pytest.mark.parametrize(("seconds", "in_time"), [(8, True), (11, False)])
async def test_a_mounted_path_has_ten_seconds_to_answer(
    install: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch, seconds: int, in_time: bool,
) -> None:
    """The probe is a process of its own: a frozen mount can keep the process that asks it from exiting."""
    pids = install("#!/bin/sh\necho started\n" + UNTIL_DONE + "echo 4096 262144 131072\n")
    monkeypatch.setattr(sys, "executable", str(pids.parent / "sshfs"))
    ended, task = await _ends_after(mount_module.get_usage("/mnt/m"), pids, seconds)
    assert ended is not in_time
    Path(f"{pids}.done").touch()
    usage = {"total_gb": 1.0, "used_gb": 0.5, "free_gb": 0.5, "percent_used": 50.0}
    assert await task == (usage if in_time else None)
    assert await _all_end(pids)


async def test_a_slow_start_of_the_probe_does_not_unmount(
    tmp_path: Path, install: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A machine that swaps can need more than ten seconds to start Python. The mount is alive."""
    pids = install(UNTIL_DONE + "echo started\necho 4096 262144 131072\n")
    monitor = _monitor(tmp_path)
    state = monitor.states["m"]
    state.status = MountStatus.HEALTHY
    monkeypatch.setattr(sys, "executable", str(pids.parent / "sshfs"))
    monkeypatch.setattr(mount_module, "_parse_proc_mounts", lambda: {state.config.local})
    unmounts: list[MountConfig] = []

    async def unmount(cfg: MountConfig) -> bool:
        unmounts.append(cfg)
        return True

    monkeypatch.setattr(mount_module, "unmount", unmount)
    ended, task = await _ends_after(monitor._check_one(state), pids, 11)
    Path(f"{pids}.done").touch()
    await task
    assert (ended, unmounts, state.status) == (True, [], MountStatus.HEALTHY)
    assert "did not start in 10s" in (state.last_error or "")
    assert await _all_end(pids)


async def test_the_start_of_the_probe_takes_no_time_from_the_answer(
    install: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    pids = install(UNTIL_DONE + """echo started
echo $$ >> "{pids}"
while [ ! -e "{pids}.answer" ]; do sleep 0.02; done
echo 4096 262144 131072
""")
    monkeypatch.setattr(sys, "executable", str(pids.parent / "sshfs"))
    ended, task = await _ends_after(mount_module.get_usage("/mnt/m"), pids, 8)
    Path(f"{pids}.done").touch()
    await _wait_for(lambda: len(pids.read_text().split()) == 2)
    await asyncio.sleep(0.1)
    _advance(8)
    await asyncio.sleep(0.2)
    Path(f"{pids}.answer").touch()
    usage = await task
    assert (ended, usage and usage["total_gb"]) == (False, 1.0)


@pytest.mark.parametrize(("seconds", "in_time"), [(13, True), (16, False)])
async def test_an_unmount_command_has_fifteen_seconds(
    install: Callable[[str], Path], seconds: int, in_time: bool,
) -> None:
    pids = install(UNTIL_DONE)
    (pids.parent / "fusermount3").symlink_to(pids.parent / "sshfs")
    (pids.parent / "fusermount").write_text("#!/bin/sh\nexit 1\n")
    (pids.parent / "fusermount").chmod(0o755)
    ended, task = await _ends_after(mount_module.unmount(MountConfig("m", "u@h:/p", "/mnt/m")), pids, seconds)
    assert ended is not in_time
    Path(f"{pids}.done").touch()
    assert await task is in_time


@pytest.mark.parametrize(("seconds", "in_time"), [(8, True), (11, False)])
async def test_ssh_add_has_ten_seconds(
    install: Callable[[str], Path], seconds: int, in_time: bool,
) -> None:
    pids = install(UNTIL_DONE)
    (pids.parent / "ssh-add").symlink_to(pids.parent / "sshfs")
    ended, task = await _ends_after(mount_module._add_key_to_agent("/k", "p", "m"), pids, seconds)
    assert ended is not in_time
    Path(f"{pids}.done").touch()
    await task


# ------------------------------------------------------------------
# One slow job or host
# ------------------------------------------------------------------

async def test_a_long_sync_does_not_delay_the_other_jobs(install: Callable[[str], Path]) -> None:
    pids = install('#!/bin/sh\nfor last; do :; done\n[ "$last" = /quick ] && exit\n' + RUNS_ON.partition("\n")[2])
    jobs = [SyncConfig(name="long", source="/s1", target="/long"), SyncConfig("quick", "/s2", "/quick", interval=0)]
    manager = SyncManager({job.name: SyncState(config=job) for job in jobs})
    await manager.start()
    manager.states["quick"]._next_run = 0
    try:
        await _wait_for(lambda: pids.read_text() and manager.states["quick"].run_count == 1)
        _advance(6)
        await _wait_for(lambda: manager.states["quick"].run_count == 2)
        assert manager.states["long"].status.value == "running"
    finally:
        await manager.stop()


async def test_a_slow_host_does_not_delay_the_other_mounts(
    tmp_path: Path, install: Callable[[str], Path],
) -> None:
    pids = install('#!/bin/sh\n[ "$1" = u@quick:/p ] && exit 1\n' + RUNS_ON.partition("\n")[2])
    mounts = [MountConfig(name=n, remote=f"u@{n}:/p", local=str(tmp_path / n)) for n in ("slow", "quick")]
    monitor = Monitor(AppConfig(daemon=DaemonConfig(check_interval=5, remount_delay=0), mounts=mounts))
    await monitor.start()
    try:
        await _wait_for(lambda: pids.read_text() and monitor.states["quick"].retry_count == 1)
        _advance(6)
        await _wait_for(lambda: monitor.states["quick"].retry_count == 2)
        assert monitor.states["slow"].status == MountStatus.MOUNTING
    finally:
        await monitor.stop()


def test_the_systemd_units_keep_the_mounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    _cmd_install_service(SimpleNamespace())
    written = tmp_path / ".config/systemd/user/sshfs-keeper.service"
    shipped = Path(__file__).parent.parent / "systemd/sshfs-keeper.service"
    for unit in (written, shipped):
        lines = unit.read_text().splitlines()
        assert "KillMode=process" in lines
        assert "TimeoutStopSec=30" in lines
