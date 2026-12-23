"""Tests for sshfs_keeper.transfer — TransferManager and command builder."""

import asyncio
import os
import time
from pathlib import Path
from typing import AsyncIterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sshfs_keeper.transfer import (
    TransferManager,
    TransferRequest,
    TransferStatus,
    _build_cmd,
)


# ------------------------------------------------------------------
# _build_cmd
# ------------------------------------------------------------------


def test_build_cmd_rsync_ssh_copy() -> None:
    req = TransferRequest(protocol="rsync_ssh", source="user@host:/src", dest="/dst")
    cmd = _build_cmd(req)
    assert cmd[0] == "rsync"
    assert "--progress" in cmd
    assert "--remove-source-files" not in cmd
    assert "/dst" in cmd
    assert "user@host:/src" in cmd


def test_build_cmd_rsync_ssh_move() -> None:
    req = TransferRequest(protocol="rsync_ssh", source="/src", dest="/dst", move=True)
    cmd = _build_cmd(req)
    assert "--remove-source-files" in cmd


def test_build_cmd_rsync_ssh_with_identity() -> None:
    req = TransferRequest(protocol="rsync_ssh", source="/s", dest="/d", identity="/key")
    cmd = _build_cmd(req)
    e_idx = cmd.index("-e")
    assert "-i /key" in cmd[e_idx + 1]


def test_build_cmd_local() -> None:
    req = TransferRequest(protocol="local", source="/a", dest="/b")
    cmd = _build_cmd(req)
    assert cmd[0] == "rsync"
    assert "-e" not in cmd
    assert "/a" in cmd and "/b" in cmd


def test_build_cmd_scp() -> None:
    req = TransferRequest(protocol="scp", source="user@host:/s", dest="/d")
    cmd = _build_cmd(req)
    assert cmd[0] == "scp"
    assert "-r" in cmd


def test_build_cmd_scp_identity() -> None:
    req = TransferRequest(protocol="scp", source="/s", dest="/d", identity="/k")
    cmd = _build_cmd(req)
    assert "-i" in cmd
    assert "/k" in cmd


def test_build_cmd_rclone_copy() -> None:
    req = TransferRequest(protocol="rclone", source="remote:/s", dest="/d")
    cmd = _build_cmd(req)
    assert cmd[0] == "rclone"
    assert "copy" in cmd


def test_build_cmd_rclone_move() -> None:
    req = TransferRequest(protocol="rclone", source="remote:/s", dest="/d", move=True)
    cmd = _build_cmd(req)
    assert "move" in cmd


def test_build_cmd_unknown_protocol() -> None:
    req = TransferRequest(protocol="magic", source="/s", dest="/d")
    with pytest.raises(ValueError, match="Unknown transfer protocol"):
        _build_cmd(req)


def test_build_cmd_extra_options() -> None:
    req = TransferRequest(protocol="local", source="/a", dest="/b", options="--bwlimit=1M --exclude=.DS_Store")
    cmd = _build_cmd(req)
    assert "--bwlimit=1M" in cmd
    assert "--exclude=.DS_Store" in cmd


# ------------------------------------------------------------------
# TransferManager
# ------------------------------------------------------------------


@pytest.fixture
async def manager() -> AsyncIterator[TransferManager]:
    manager = TransferManager()
    yield manager
    await manager.stop()


async def _async_lines(*lines: bytes) -> AsyncIterator[bytes]:
    """Helper: yield bytes lines as an async iterator."""
    for line in lines:
        yield line


def _make_proc(returncode: int, *output_lines: bytes) -> AsyncMock:
    """Build a mock asyncio.subprocess.Process for testing."""
    mock_proc = MagicMock()
    mock_proc.returncode = returncode
    # Make stdout an async iterable
    mock_proc.stdout = _async_lines(*output_lines)
    mock_proc.wait = AsyncMock(return_value=returncode)
    mock_proc.terminate = MagicMock()
    return mock_proc


@pytest.mark.asyncio
async def test_start_creates_transfer(manager: TransferManager) -> None:
    req = TransferRequest(protocol="local", source="/s", dest="/d")

    with patch("asyncio.create_subprocess_exec", return_value=_make_proc(0, b"file1\n", b"100%  1.0MB/s\n")):
        tid = await manager.start(req)
        await asyncio.sleep(0.05)

    assert tid in manager._transfers
    state = manager._transfers[tid]
    assert state.status == TransferStatus.DONE


@pytest.mark.asyncio
async def test_failed_transfer(manager: TransferManager) -> None:
    req = TransferRequest(protocol="rsync_ssh", source="host:/s", dest="/d")

    with patch("asyncio.create_subprocess_exec", return_value=_make_proc(1, b"error: connection refused\n")):
        tid = await manager.start(req)
        await asyncio.sleep(0.05)

    state = manager._transfers[tid]
    assert state.status == TransferStatus.FAILED
    assert state.error is not None


@pytest.mark.asyncio
async def test_cancel_running_transfer(manager: TransferManager) -> None:
    req = TransferRequest(protocol="local", source="/s", dest="/d")

    terminated = asyncio.Event()

    async def _slow_stdout() -> AsyncIterator[bytes]:
        await terminated.wait()
        return
        yield b""  # make it an async generator

    slow_proc = MagicMock()
    slow_proc.returncode = None
    slow_proc.stdout = _slow_stdout()
    slow_proc.wait = AsyncMock(return_value=0)
    slow_proc.terminate = MagicMock(side_effect=terminated.set)

    with patch("asyncio.create_subprocess_exec", return_value=slow_proc):
        tid = await manager.start(req)
        await asyncio.sleep(0.01)

    ok = await manager.cancel(tid)
    assert ok is True
    assert manager._transfers[tid].status == TransferStatus.CANCELLED


@pytest.mark.asyncio
async def test_cancel_finished_transfer(manager: TransferManager) -> None:
    req = TransferRequest(protocol="local", source="/s", dest="/d")

    with patch("asyncio.create_subprocess_exec", return_value=_make_proc(0)):
        tid = await manager.start(req)
        await asyncio.sleep(0.05)

    ok = await manager.cancel(tid)
    assert ok is False  # already done


@pytest.mark.asyncio
async def test_tool_not_found(manager: TransferManager) -> None:
    req = TransferRequest(protocol="rclone", source="remote:/s", dest="/d")

    with patch("asyncio.create_subprocess_exec", side_effect=FileNotFoundError):
        tid = await manager.start(req)
        await asyncio.sleep(0.05)

    state = manager._transfers[tid]
    assert state.status == TransferStatus.FAILED
    assert "rclone" in (state.error or "").lower()


@pytest.mark.asyncio
async def test_history_limit(manager: TransferManager) -> None:
    """History is capped at _MAX_HISTORY entries."""
    from sshfs_keeper.transfer import _MAX_HISTORY

    req = TransferRequest(protocol="local", source="/s", dest="/d")
    with patch("asyncio.create_subprocess_exec", side_effect=lambda *a, **k: _make_proc(0)):
        for _ in range(_MAX_HISTORY + 5):
            await manager.start(req)
        await asyncio.gather(*manager._tasks)  # a task that outlives the patch starts a real rsync

    assert len(manager._history) == _MAX_HISTORY
    assert len(manager._transfers) == _MAX_HISTORY


async def test_get_output_missing(manager: TransferManager) -> None:
    assert manager.get_output("nonexistent") is None


@pytest.mark.asyncio
async def test_get_snapshot_order(manager: TransferManager) -> None:
    """Snapshot returns newest-first."""
    req = TransferRequest(protocol="local", source="/s", dest="/d")
    ids = []
    with patch("asyncio.create_subprocess_exec", side_effect=lambda *a, **k: _make_proc(0)):
        for _ in range(3):
            ids.append(await manager.start(req))
            await asyncio.sleep(0.01)

    snap = manager.get_snapshot()
    assert [s["id"] for s in snap] == list(reversed(ids))


# ------------------------------------------------------------------
# Stop and cancel, with real processes
# ------------------------------------------------------------------

@pytest.fixture
def rsync_pids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put an rsync on PATH that records its PID and then runs until a signal ends it."""
    pids = tmp_path / "pids"
    pids.touch()
    tool = tmp_path / "rsync"
    tool.write_text(f'#!/bin/sh\necho $$ >> "{pids}"\nexec sleep 60\n')
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    return pids


def _alive(pids: Path) -> list[int]:
    alive = []
    for pid in map(int, pids.read_text().split()):
        try:
            os.kill(pid, 0)
            alive.append(pid)
        except ProcessLookupError:
            pass
    return alive


@pytest.mark.parametrize("loop_steps", [0, 1, 2, 3, None])
async def test_stop_interrupts_a_transfer_at_any_point(
    tmp_path: Path, rsync_pids: Path, loop_steps: int | None,
) -> None:
    """None waits until the process runs. Fewer steps stop the transfer before or while it starts."""
    path = tmp_path / "transfers.json"
    manager = TransferManager(persist_path=path)
    tid = await manager.start(TransferRequest(protocol="local", source="/s", dest="/d"))
    if loop_steps is None:
        async with asyncio.timeout(20):
            while not rsync_pids.read_text():
                await asyncio.sleep(0.01)
    for _ in range(loop_steps or 0):
        await asyncio.sleep(0)
    await asyncio.wait_for(manager.stop(), timeout=20)
    assert manager._tasks == {}
    assert _alive(rsync_pids) == []
    assert manager._transfers[tid].status == TransferStatus.INTERRUPTED
    assert TransferManager(persist_path=path)._transfers[tid].status == TransferStatus.INTERRUPTED


@pytest.mark.parametrize("loop_steps", [0, 1, 2, 3])
async def test_cancel_works_before_the_process_runs(
    manager: TransferManager, rsync_pids: Path, loop_steps: int,
) -> None:
    tid = await manager.start(TransferRequest(protocol="local", source="/s", dest="/d"))
    for _ in range(loop_steps):
        await asyncio.sleep(0)
    assert await manager.cancel(tid) is True
    await asyncio.wait_for(asyncio.gather(*manager._tasks), timeout=20)
    assert _alive(rsync_pids) == []
    assert manager._transfers[tid].status == TransferStatus.CANCELLED


# The first run writes a line and stays until SIGTERM. A later run
# outlasts the slow exit of the first one and then writes more than a pipe holds.
TWO_RUNS = """#!/bin/sh
echo $$ >> "{dir}/pids"
if [ "$(wc -l < "{dir}/pids")" -eq 1 ]; then
  trap '{on_term}' TERM
  echo first
  touch "{dir}/ready"
  while :; do sleep 0.1; done
fi
sleep 1
i=0
while [ $i -lt 6000 ]; do i=$((i+1)); echo "file number $i of the second run 100%"; done
"""
SLOW_EXIT = "sleep 0.5; exit 20"


async def _start_first_run(manager: TransferManager, directory: Path, on_term: str) -> str:
    tool = directory / "rsync"
    tool.write_text(TWO_RUNS.format(dir=directory, on_term=on_term))
    tid = await manager.start(TransferRequest(protocol="local", source="/s", dest="/d"))
    async with asyncio.timeout(20):
        while not (directory / "ready").exists():
            await asyncio.sleep(0.01)
    return tid


async def _all_runs_end(manager: TransferManager) -> None:
    while manager._tasks:
        await asyncio.sleep(0.01)


@pytest.mark.parametrize("on_term", [SLOW_EXIT, ""], ids=["slow-exit", "ignores-sigterm"])
@pytest.mark.parametrize("delay", [0, 0.2])
async def test_resume_while_the_old_process_still_exits(
    manager: TransferManager, tmp_path: Path, rsync_pids: Path, monkeypatch: pytest.MonkeyPatch,
    on_term: str, delay: float,
) -> None:
    monkeypatch.setattr("sshfs_keeper.transfer._STOP_TIMEOUT", 2)
    tid = await _start_first_run(manager, tmp_path, on_term)
    assert await manager.cancel(tid) is True
    await asyncio.sleep(delay)
    before = time.monotonic()
    assert await manager.resume(tid) is True
    assert time.monotonic() - before < 0.4  # the web request does not wait for the old process
    assert manager._transfers[tid].status == TransferStatus.PENDING

    await asyncio.wait_for(_all_runs_end(manager), timeout=20)
    state = manager._transfers[tid]
    assert state.status == TransferStatus.DONE
    assert state.error is None
    assert state.output[-1] == "file number 6000 of the second run 100%"
    assert "first" not in state.output
    assert len(rsync_pids.read_text().split()) == 2
    assert _alive(rsync_pids) == []


async def test_only_the_last_of_several_resumes_runs(
    manager: TransferManager, tmp_path: Path, rsync_pids: Path,
) -> None:
    tid = await _start_first_run(manager, tmp_path, SLOW_EXIT)
    for _ in range(3):
        assert await manager.cancel(tid) is True
        assert await manager.resume(tid) is True
        await asyncio.sleep(0)
    await asyncio.wait_for(_all_runs_end(manager), timeout=20)
    assert manager._transfers[tid].status == TransferStatus.DONE
    assert len(rsync_pids.read_text().split()) == 2


@pytest.mark.parametrize("resume", [False, True])
async def test_stop_ends_a_process_that_ignores_sigterm(
    manager: TransferManager, tmp_path: Path, rsync_pids: Path, monkeypatch: pytest.MonkeyPatch, resume: bool,
) -> None:
    monkeypatch.setattr("sshfs_keeper.transfer._STOP_TIMEOUT", 0.5)
    tid = await _start_first_run(manager, tmp_path, "")
    await manager.cancel(tid)
    if resume:
        await manager.resume(tid)
    await asyncio.wait_for(manager.stop(), timeout=20)
    assert _alive(rsync_pids) == []
    assert len(rsync_pids.read_text().split()) == 1
    expected = TransferStatus.INTERRUPTED if resume else TransferStatus.CANCELLED
    assert manager._transfers[tid].status == expected


@pytest.mark.parametrize(("code", "status"), [(20, "interrupted"), (-15, "interrupted"), (23, "failed")])
async def test_a_signal_interrupts_a_transfer(manager: TransferManager, code: int, status: str) -> None:
    """systemd sends SIGTERM to the daemon and to its rsync at the same time."""
    with patch("asyncio.create_subprocess_exec", return_value=_make_proc(code, b"text\n")):
        tid = await manager.start(TransferRequest(protocol="local", source="/s", dest="/d"))
        await asyncio.gather(*manager._tasks)
    assert manager._transfers[tid].status.value == status
