"""Sync jobs that use the same files run one after the other. The processes and the files are real."""

import asyncio
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from sshfs_keeper import api as api_module
from sshfs_keeper import overlap as overlap_module
from sshfs_keeper.config import AppConfig
from sshfs_keeper.main import _do_reload
from sshfs_keeper.monitor import Monitor
from sshfs_keeper.overlap import location, overlap
from sshfs_keeper.sync import SyncConfig, SyncManager, SyncState

FILES = {f"{n}.txt" for n in range(6)}

# Copies one file, waits for the file "go", then lets the real rsync do the rest
HALF_THEN_ALL = """#!/bin/sh
for target; do source=$last; last=$target; done
echo "start $target" >> "{log}"
[ -d "$source" ] && mkdir -p "$target" && cp "$source/0.txt" "$target"
while [ ! -e "{log}.go" ]; do sleep 0.02; done
"{rsync}" "$@"
status=$?
echo "end $target" >> "{log}"
exit $status
"""


@pytest.fixture
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Replace rsync. Returns the file that names the target at each start and end."""
    log = tmp_path / "bin/log"
    log.parent.mkdir()
    log.touch()
    script = log.parent / "rsync"
    script.write_text(HALF_THEN_ALL.format(log=log, rsync=shutil.which("rsync")))
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(log.parent), prepend=":")
    return log


@pytest.fixture
async def run() -> AsyncIterator[Callable[..., object]]:
    """Start a manager with the given jobs, all due at once. The manager stops after the test."""
    managers: list[SyncManager] = []

    async def start(*jobs: SyncConfig) -> SyncManager:
        manager = SyncManager({job.name: SyncState(config=job) for job in jobs})
        managers.append(manager)
        await manager.start()
        for state in manager.states.values():
            state._next_run = 0
        return manager

    yield start
    for manager in managers:
        await manager.stop()


def _next_tick() -> None:
    """Move the clock of the event loop, so the scheduler looks for due jobs at once."""
    loop = asyncio.get_running_loop()
    clock = loop.time
    loop.time = lambda: clock() + 5  # type: ignore[method-assign]


async def _ticks_until(condition: Callable[[], object]) -> None:
    end = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < end, "time limit"
        _next_tick()
        await asyncio.sleep(0.1)


async def _ticks(number: int = 4) -> None:
    for _ in range(number):
        _next_tick()
        await asyncio.sleep(0.1)


def _folder(path: Path) -> str:
    path.mkdir()
    for name in FILES:
        (path / name).write_text(name)
    return f"{path}/"


def _names(path: Path) -> set[str]:
    return {file.name for file in path.iterdir()} if path.exists() else set()


def _runs(manager: SyncManager) -> list[int]:
    return [state.run_count for state in manager.states.values()]


async def test_three_chained_jobs_run_in_config_order(tmp_path: Path, log: Path, run: Callable) -> None:
    a, c = _folder(tmp_path / "a"), _folder(tmp_path / "c")
    b, d = f"{tmp_path}/b/", f"{tmp_path}/d/"
    manager = await run(SyncConfig("1", a, b), SyncConfig("2", b, c), SyncConfig("3", c, d))
    await _ticks_until(log.read_text)
    await _ticks()
    assert log.read_text().split() == ["start", b]
    assert _names(Path(c)) == FILES  # b holds one file now
    assert [s["waiting"] for s in manager.get_snapshot()] == [False, True, True]

    Path(f"{log}.go").touch()
    await _ticks_until(lambda: _runs(manager) == [1, 1, 1])
    assert log.read_text().split() == [word for t in (b, c, d) for word in ("start", t, "end", t)]
    assert [_names(Path(p)) for p in (b, c, d)] == [FILES] * 3
    assert [(s["status"], s["fail_count"], s["waiting"]) for s in manager.get_snapshot()] == [("ok", 0, False)] * 3


async def test_two_jobs_with_the_same_target_take_turns(tmp_path: Path, log: Path, run: Callable) -> None:
    """Each job is due again when it ends, so the first one could always win."""
    one, two, target = _folder(tmp_path / "one"), _folder(tmp_path / "two"), f"{tmp_path}/target"
    Path(f"{log}.go").touch()
    manager = await run(SyncConfig("1", one, target, interval=0), SyncConfig("2", two, f"{target}/", interval=0))
    await _ticks_until(lambda: min(_runs(manager)) >= 3)
    lines = log.read_text().splitlines()
    pair = [f"{event} {target}{end}" for end in ("", "/") for event in ("start", "end")]
    assert lines[:12] == pair * 3


async def test_a_triggered_job_waits_too(tmp_path: Path, log: Path, run: Callable) -> None:
    a, b, c = _folder(tmp_path / "a"), f"{tmp_path}/b/", _folder(tmp_path / "c")
    manager = await run(SyncConfig("1", a, b), SyncConfig("2", b, c))
    manager.states["2"]._next_run = time.time() + 3600
    await _ticks_until(log.read_text)
    assert await manager.trigger("2")
    await _ticks()
    assert (_runs(manager), log.read_text().split()) == ([0, 0], ["start", b])
    Path(f"{log}.go").touch()
    await _ticks_until(lambda: _runs(manager) == [1, 1])
    assert (manager.states["2"].fail_count, _names(Path(c))) == (0, FILES)


async def test_a_change_applies_to_a_waiting_job(tmp_path: Path, log: Path, run: Callable) -> None:
    a, b = _folder(tmp_path / "a"), f"{tmp_path}/b/"
    jobs = [SyncConfig(name, b, f"{tmp_path}/{name}/") for name in ("off", "gone", "moved")]
    manager = await run(SyncConfig("1", a, b), *jobs)
    await _ticks_until(log.read_text)
    await _ticks()
    jobs[0].enabled = False
    del manager.states["gone"]
    jobs[2].source = a.replace("/a/", "/elsewhere/")
    await _ticks_until(lambda: len(log.read_text().splitlines()) == 2)
    Path(f"{log}.go").touch()
    await _ticks_until(lambda: manager.states["1"].run_count and manager.states["moved"].run_count)
    await _ticks()
    assert {line.split()[1] for line in log.read_text().splitlines()} == {b, f"{tmp_path}/moved/"}


async def test_all_targets_of_a_running_job_are_in_use(tmp_path: Path, log: Path, run: Callable) -> None:
    a, b, c = _folder(tmp_path / "a"), f"{tmp_path}/b/", f"{tmp_path}/c/"
    await run(SyncConfig("1", a, b, targets=[c]), SyncConfig("2", c, f"{tmp_path}/d/"))
    await _ticks_until(log.read_text)
    await _ticks()
    assert log.read_text().split() == ["start", b]


async def test_a_change_does_not_apply_to_a_running_job(tmp_path: Path, log: Path, run: Callable) -> None:
    a, b, c = _folder(tmp_path / "a"), f"{tmp_path}/b/", f"{tmp_path}/c/"
    job = SyncConfig("1", a, b, targets=[c])
    manager = await run(job)
    await _ticks_until(log.read_text)
    job.source = f"{tmp_path}/other/"
    Path(f"{log}.go").touch()
    await _ticks_until(lambda: _runs(manager) == [1])
    assert (manager.states["1"].status.value, _names(Path(c))) == ("ok", FILES)


async def test_an_interval_set_during_a_run_counts_from_its_end(tmp_path: Path, log: Path, run: Callable) -> None:
    job = SyncConfig("1", _folder(tmp_path / "a"), f"{tmp_path}/b/", interval=86400)
    manager = await run(job)
    await _ticks_until(log.read_text)
    job.interval = 60
    Path(f"{log}.go").touch()
    await _ticks_until(lambda: _runs(manager) == [1])
    assert 50 < manager.states["1"]._next_run - time.time() <= 60


async def test_a_sync_that_outlives_a_killed_daemon_still_counts(tmp_path: Path, log: Path, run: Callable) -> None:
    a, b, c = _folder(tmp_path / "a"), f"{tmp_path}/b/", _folder(tmp_path / "c")
    code = """
import asyncio, sys
from sshfs_keeper.sync import SyncConfig, SyncManager, SyncState
async def main():
    await SyncManager({"1": SyncState(config=SyncConfig("1", *sys.argv[1:]))}).start()
    await asyncio.sleep(60)
asyncio.run(main())
"""
    daemon = subprocess.Popen([sys.executable, "-c", code, a, b])
    try:
        await _ticks_until(log.read_text)
    finally:
        os.kill(daemon.pid, signal.SIGKILL)
        daemon.wait()
    manager = await run(SyncConfig("1", a, b), SyncConfig("2", b, c))
    await _ticks()
    assert (_runs(manager), log.read_text().split(), _names(Path(c))) == ([0, 0], ["start", b], FILES)
    Path(f"{log}.go").touch()
    await _ticks_until(lambda: _runs(manager) == [1, 1])
    assert [s.status.value for s in manager.states.values()] == ["ok", "ok"]


async def test_one_bad_moment_does_not_end_the_scheduler(
    tmp_path: Path, log: Path, run: Callable, monkeypatch: pytest.MonkeyPatch,
) -> None:
    Path(f"{log}.go").touch()
    monkeypatch.setattr("sshfs_keeper.sync.in_use", lambda: 1 / 0)
    manager = await run(SyncConfig("1", _folder(tmp_path / "a"), f"{tmp_path}/b/"))
    await _ticks()
    monkeypatch.setattr("sshfs_keeper.sync.in_use", list)
    await _ticks_until(lambda: _runs(manager) == [1])


@pytest.mark.parametrize(("one", "other", "expected"), [
    ("/x/b", "/x/b/", True),
    ("/x/b", "/x/b/c", True),
    ("/x/b/c", "/x/b", True),
    ("/x/b", "/x/bc", False),
    ("/x/b", "/x/c/../b", True),
    ("/", "/x", True),
    ("u@nas:/b", "NAS:/b/", True),
    ("nas:/b//c", "other@nas:/b", True),
    ("nas:/b", "nas:/c", False),
    ("nas:/b", "nas2:/b", False),
    ("nas:/b", "/b", False),
    ("nas:docs", "nas:~/docs/old", True),
    ("nas:docs", "nas:music", False),
    ("nas:", "nas:docs", True),
    ("nas:docs", "nas:/home/u", True),  # the home folder is not known
    ("/x/a:b", "/x/a:b/c", True),
])
def test_overlap(one: str, other: str, expected: bool) -> None:
    assert overlap([location(one)], [location(other)]) is expected
    assert overlap([location(other)], [location(one)]) is expected


def test_symbolic_links_are_followed(tmp_path: Path) -> None:
    (tmp_path / "real/sub").mkdir(parents=True)
    (tmp_path / "link").symlink_to("real/sub")
    (tmp_path / "circle").symlink_to("circle")
    real = os.path.realpath(tmp_path)
    assert location(f"{tmp_path}/link/new/") == ("", f"{real}/real/sub/new")
    assert location(f"{tmp_path}/link/../x") == ("", f"{real}/real/x")
    assert location(f"{tmp_path}/circle/x")[0] == ""


def test_no_look_into_a_mount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A frozen mount would block the daemon."""
    mount = f"{os.path.realpath(tmp_path)}/a mount"
    (tmp_path / "link").symlink_to(mount)
    table = tmp_path / "mounts"
    table.write_text(f"u@h:/ {mount.replace(' ', chr(92) + '040')} fuse.sshfs rw 0 0\n/dev/sda1 / ext4 rw 0 0\n")
    monkeypatch.setattr(overlap_module, "IS_MACOS", False)
    monkeypatch.setattr(overlap_module, "open", lambda _: table.open(), raising=False)
    seen: list[str] = []
    readlink = os.readlink
    monkeypatch.setattr(os, "readlink", lambda path: (seen.append(path), readlink(path))[1])
    assert location(f"{tmp_path}/link/docs/") == ("", f"{mount}/docs")
    assert seen
    assert not [path for path in seen if path.startswith(mount)]


def test_a_reload_takes_the_order_of_the_file(tmp_path: Path) -> None:
    file = tmp_path / "config.toml"
    job = '[[sync]]\nname = "{0}"\nsource = "/s{0}"\ntarget = "/t{0}"\n'
    file.write_text(job.format(1) + job.format(3))
    config = AppConfig.load(file)
    manager = SyncManager({s.name: SyncState(config=s) for s in config.syncs})
    first = manager.states["1"]
    file.write_text(job.format(1) + job.format(2) + job.format(3))
    _do_reload(config, Monitor(config), manager)
    assert (list(manager.states), manager.states["1"] is first) == (["1", "2", "3"], True)


async def test_the_api_shows_the_wait_and_keeps_the_order(tmp_path: Path) -> None:
    jobs = [SyncConfig(name, f"/{name}", f"/t{name}") for name in ("1", "2", "3")]
    config = AppConfig(syncs=jobs, _path=tmp_path / "config.toml")
    manager = SyncManager({job.name: SyncState(config=job) for job in jobs})
    manager.states["1"]._due_since = time.time()
    api_module.setup(Monitor(config), config, manager)
    async with AsyncClient(transport=ASGITransport(app=api_module.app), base_url="http://localhost") as client:
        answer = await client.get("/api/syncs")
        cards = [(await client.get(f"/fragments/syncs/{name}")).text for name in ("1", "2")]
        renamed = await client.put("/api/syncs/1", json={"name": "one", "source": "/1", "target": "/t1"})
    assert [s["waiting"] for s in answer.json()["syncs"]] == [True, False, False]
    assert ["waits for a job that uses the same files" in card for card in cards] == [True, False]
    assert (renamed.status_code, list(manager.states)) == (200, ["one", "2", "3"])
