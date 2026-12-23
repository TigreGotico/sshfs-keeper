"""Sync jobs and mount attempts leave no process behind when the daemon stops. The processes are real."""

import asyncio
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace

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
        for name in ("rsync", "sshfs"):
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
    pids = install(WAITS_FOR_ITS_CHILD)
    await _stop_at(_sync_manager() if kind == "sync" else _monitor(tmp_path), pids, loop_steps)
    assert await _all_end(pids)


async def test_stop_kills_a_process_that_ignores_sigterm(
    install: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(process_module, "_END_TIMEOUT", 0.2)
    pids = install(IGNORES_SIGTERM)
    await _stop_at(_sync_manager(), pids, None)
    assert await _all_end(pids)


async def test_stop_before_the_start_does_nothing(tmp_path: Path) -> None:
    await _sync_manager().stop()
    await _monitor(tmp_path).stop()


def test_a_blocked_probe_does_not_delay_the_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    """asyncio.run() waits for executor threads, so a stale mount would hold the daemon until systemd kills it."""
    release = threading.Event()
    monkeypatch.setattr(mount_module, "PROBE_TIMEOUT", 0.05)
    monkeypatch.setattr(mount_module.os, "statvfs", lambda _path: release.wait(20))
    try:
        ended = threading.Event()
        result: list[bool] = []

        def run(probe: Callable[[str], Awaitable[bool]]) -> None:
            result.append(asyncio.run(probe("/mnt/stale")))  # type: ignore[arg-type]
            ended.set()

        threading.Thread(target=run, args=(mount_module._probe_path,), daemon=True).start()
        assert ended.wait(10)
        assert result == [False]
    finally:
        release.set()


async def test_a_blocked_usage_read_does_not_block_the_event_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The dashboard reads the usage. A blocked loop does not see the SIGTERM of systemd."""
    release = threading.Event()

    def stale(_path: str) -> None:
        release.wait(3)
        raise OSError("stale")

    monkeypatch.setattr(mount_module, "PROBE_TIMEOUT", 0.2)
    monkeypatch.setattr(mount_module.os, "statvfs", stale)
    monitor = _monitor(tmp_path)
    monitor.states["m"].status = MountStatus.HEALTHY
    try:
        start = time.monotonic()
        [snapshot] = await monitor.get_snapshot()
        assert time.monotonic() - start < 2
        assert snapshot["usage"] is None
    finally:
        release.set()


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
