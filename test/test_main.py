"""Tests for sshfs_keeper/main.py CLI helpers."""

import argparse
import contextlib
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
import pytest

from sshfs_keeper import api as api_module
from sshfs_keeper.config import AppConfig, DaemonConfig, MountConfig
from sshfs_keeper.main import (
    _cmd_start,
    _do_reload,
    _listen,
    _read_daemon_pid,
    _remove_pid,
    _setup_logging,
    _write_pid,
    _cmd_reload,
    _cmd_status,
    _cmd_mount,
    _cmd_unmount,
)
from sshfs_keeper.monitor import Monitor, MountState
from sshfs_keeper.sync import SyncConfig, SyncManager, SyncState


# ------------------------------------------------------------------
# PID file helpers
# ------------------------------------------------------------------


def test_write_and_read_pid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sshfs_keeper.main._PID_FILE", tmp_path / "daemon.pid")
    monkeypatch.setattr("sshfs_keeper.main.CONFIG_DIR", tmp_path)

    _write_pid()
    pid = _read_daemon_pid()
    assert pid == os.getpid()


def test_read_pid_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sshfs_keeper.main._PID_FILE", tmp_path / "no.pid")
    assert _read_daemon_pid() is None


def test_read_pid_invalid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pid_file = tmp_path / "daemon.pid"
    pid_file.write_text("not-a-number")
    monkeypatch.setattr("sshfs_keeper.main._PID_FILE", pid_file)
    assert _read_daemon_pid() is None


def test_remove_pid_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sshfs_keeper.main._PID_FILE", tmp_path / "daemon.pid")
    _remove_pid()  # must not raise


# ------------------------------------------------------------------
# _setup_logging
# ------------------------------------------------------------------


def test_setup_logging_plain(tmp_path: Path) -> None:
    _setup_logging("DEBUG")
    root = logging.getLogger()
    assert root.level == logging.DEBUG


def test_setup_logging_with_file(tmp_path: Path) -> None:
    log_path = str(tmp_path / "app.log")
    _setup_logging("INFO", log_file=log_path)
    root = logging.getLogger()
    handler_types = [type(h).__name__ for h in root.handlers]
    assert "RotatingFileHandler" in handler_types


def test_setup_logging_json() -> None:
    _setup_logging("WARNING", json_logs=True)
    root = logging.getLogger()
    # At least one handler with a JSON-aware formatter
    formatter_classes = [type(h.formatter).__name__ for h in root.handlers if h.formatter]
    assert any("Json" in c for c in formatter_classes)


# ------------------------------------------------------------------
# _do_reload
# ------------------------------------------------------------------


def _make_monitor_for_reload() -> Monitor:
    cfg = AppConfig(
        daemon=DaemonConfig(),
        mounts=[MountConfig(name="a", remote="u@h:/p", local="/mnt/a")],
    )
    return Monitor(cfg)


def test_do_reload_adds_new_mount(tmp_path: Path) -> None:
    toml = tmp_path / "config.toml"
    toml.write_text(
        "[daemon]\n[[mount]]\nname=\"a\"\nremote=\"u@h:/p\"\nlocal=\"/mnt/a\"\n"
        "[[mount]]\nname=\"b\"\nremote=\"u@h:/q\"\nlocal=\"/mnt/b\"\n"
    )
    m = _make_monitor_for_reload()
    m._cfg._path = toml
    _do_reload(m._cfg, m, SyncManager({}))
    assert "b" in m.states


def test_do_reload_removes_deleted_mount(tmp_path: Path) -> None:
    toml = tmp_path / "config.toml"
    toml.write_text("[daemon]\n")  # no mounts
    m = _make_monitor_for_reload()
    m._cfg._path = toml
    _do_reload(m._cfg, m, SyncManager({}))
    assert "a" not in m.states


def test_do_reload_preserves_existing_state(tmp_path: Path) -> None:
    toml = tmp_path / "config.toml"
    toml.write_text(
        "[daemon]\n[[mount]]\nname=\"a\"\nremote=\"u@h:/p\"\nlocal=\"/mnt/a\"\n"
    )
    m = _make_monitor_for_reload()
    m.states["a"].mount_count = 42  # runtime state
    m._cfg._path = toml
    _do_reload(m._cfg, m, SyncManager({}))
    assert m.states["a"].mount_count == 42


def test_do_reload_handles_bad_toml(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    toml = tmp_path / "config.toml"
    toml.write_text("this is not valid toml !!!")
    m = _make_monitor_for_reload()
    m._cfg._path = toml
    with caplog.at_level(logging.WARNING):
        _do_reload(m._cfg, m, SyncManager({}))  # must not raise
    assert "a" in m.states  # unchanged


RELOAD_FILE = """
[[host]]
name = "{host}"
hostname = "{host}"
user = "u"

[[mount]]
name = "m"
remote = "u@{host}:/p"
local = "/mnt/m"
host_name = "{host}"
path = "/p"

[[sync]]
name = "s"
source = "/a"
target = "/{host}"
"""


@pytest.fixture
def reloaded(tmp_path: Path) -> tuple[AppConfig, Monitor, SyncManager]:
    """A daemon that started with the host "old" in the file, and reloaded it with the host "new"."""
    path = tmp_path / "config.toml"
    path.write_text(RELOAD_FILE.format(host="old"))
    config = AppConfig.load(path)
    monitor = Monitor(config)
    syncs = SyncManager({s.name: SyncState(config=s) for s in config.syncs})
    monitor.states["m"].mount_count = syncs.states["s"].run_count = 42
    api_module.setup(monitor, config, syncs)
    path.write_text(RELOAD_FILE.format(host="new") + '\n[[sync]]\nname = "added"\nsource = "/a"\ntarget = "/b"\n')
    _do_reload(config, monitor, syncs)
    return config, monitor, syncs


def _facts(path: Path) -> dict[str, object]:
    """Read the file itself: load() adds a host table for each remote."""
    raw = tomllib.loads(path.read_text())
    return {
        "hosts": [h["name"] for h in raw["host"]],
        "mounts": [(m["name"], m["remote"], m["enabled"], m.get("mount_tool", "sshfs")) for m in raw.get("mount", [])],
        "syncs": [(s["name"], s["target"], s["enabled"]) for s in raw["sync"]],
    }


UNCHANGED = {
    "hosts": ["new"],
    "mounts": [("m", "u@new:/p", True, "sshfs")],
    "syncs": [("s", "/new", True), ("added", "/b", True)],
}
EDITED_MOUNT = {"name": "m", "remote": "u@api:/p", "local": "/mnt/m"}
EDITED_SYNC = {"name": "s", "source": "/a", "target": "/api"}


@pytest.mark.parametrize(
    ("method", "url", "body", "change"),
    [
        ("PUT", "/api/settings", {"check_interval": 5}, {}),
        ("PUT", "/api/mounts/m", EDITED_MOUNT, {"mounts": [("m", "u@api:/p", True, "sshfs")]}),
        ("PUT", "/api/mounts/m", {**EDITED_MOUNT, "name": "r"}, {"mounts": [("r", "u@api:/p", True, "sshfs")]}),
        ("POST", "/api/mounts/m/disable", None, {"mounts": [("m", "u@new:/p", False, "sshfs")]}),
        ("PATCH", "/api/mounts/m/backend", None, {"mounts": [("m", "u@new:/p", True, "rclone")]}),
        ("DELETE", "/api/mounts/m", None, {"mounts": []}),
        ("PUT", "/api/syncs/s", EDITED_SYNC, {"syncs": [("s", "/api", True), ("added", "/b", True)]}),
        ("POST", "/api/syncs/s/disable", None, {"syncs": [("s", "/new", False), ("added", "/b", True)]}),
        ("POST", "/api/syncs/added/disable", None, {"syncs": [("s", "/new", True), ("added", "/b", False)]}),
        ("DELETE", "/api/syncs/s", None, {"syncs": [("added", "/b", True)]}),
    ],
)
async def test_an_api_change_after_a_reload_is_saved_and_brings_back_no_old_value(
    reloaded: tuple[AppConfig, Monitor, SyncManager], method: str, url: str, body: object, change: dict[str, object],
) -> None:
    config, _, _ = reloaded
    transport = httpx.ASGITransport(app=api_module.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        assert (await client.request(method, url, json=body)).status_code == 200
    assert _facts(config._path) == {**UNCHANGED, **change}


async def test_enable_after_a_reload_is_saved(reloaded: tuple[AppConfig, Monitor, SyncManager]) -> None:
    config, _, _ = reloaded
    transport = httpx.ASGITransport(app=api_module.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        for action in ("disable", "enable"):
            for url in ("/api/mounts/m/", "/api/syncs/s/"):
                assert (await client.post(url + action)).status_code == 200
    assert _facts(config._path) == UNCHANGED


def test_a_reload_applies_the_file_and_keeps_the_runtime_state(
    reloaded: tuple[AppConfig, Monitor, SyncManager],
) -> None:
    config, monitor, syncs = reloaded
    assert monitor.states["m"].config.remote == "u@new:/p"
    assert syncs.states["s"].config.target == "/new"
    assert (monitor.states["m"].mount_count, syncs.states["s"].run_count) == (42, 42)
    assert config._path is not None
    config._path.write_text(RELOAD_FILE.format(host="new"))
    _do_reload(config, monitor, syncs)
    assert list(syncs.states) == ["s"]


@pytest.mark.parametrize(
    "content", [None, "", RELOAD_FILE.format(host="x") * 2], ids=["missing", "empty", "duplicate-names"],
)
def test_a_reload_without_a_valid_file_changes_nothing(
    reloaded: tuple[AppConfig, Monitor, SyncManager], content: str | None,
) -> None:
    config, monitor, syncs = reloaded
    assert config._path is not None
    config._path.unlink()
    if content is not None:
        config._path.write_text(content)
    _do_reload(config, monitor, syncs)
    config.save()
    assert _facts(config._path) == UNCHANGED
    assert (list(monitor.states), list(syncs.states)) == (["m"], ["s", "added"])


def test_a_reload_restores_nothing_after_a_start_without_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    file = tmp_path / "config.toml"
    monkeypatch.setattr("sshfs_keeper.config.CONFIG_SEARCH_PATHS", [file])
    monkeypatch.setattr("sshfs_keeper.config.CONFIG_DIR", tmp_path)
    config = AppConfig.load()
    config.syncs.append(SyncConfig("s", "/a/", "/b/"))
    config.save()
    config.save()  # writes config.bak
    file.write_text("")
    _do_reload(config, Monitor(config), SyncManager({}))
    assert file.read_text() == ""


def test_a_reload_finds_the_second_search_path_after_a_start_without_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    home, local = tmp_path / "home.toml", tmp_path / "config.toml"
    monkeypatch.setattr("sshfs_keeper.config.CONFIG_SEARCH_PATHS", [home, local])
    config = AppConfig.load()
    local.write_text(f'[[mount]]\nname = "m"\nremote = "u@h:/p"\nlocal = "{tmp_path}/m"\n')
    monitor = Monitor(config)
    _do_reload(config, monitor, SyncManager({}))
    config.save()
    assert list(monitor.states) == ["m"]
    assert (home.exists(), "[[mount]]" in local.read_text()) == (False, True)


def test_a_reload_does_not_restore_a_removed_last_mount(tmp_path: Path) -> None:
    m = _make_monitor_for_reload()
    m._cfg._path = tmp_path / "config.toml"
    m._cfg.save()
    m._cfg.save()  # writes config.bak
    m._cfg._path.write_text("[daemon]\n")
    _do_reload(m._cfg, m, SyncManager({}))
    assert m.states == {}


# ------------------------------------------------------------------
# _cmd_reload
# ------------------------------------------------------------------


def test_cmd_reload_sends_sighup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pid_file = tmp_path / "daemon.pid"
    pid_file.write_text("99999")
    monkeypatch.setattr("sshfs_keeper.main._PID_FILE", pid_file)

    killed: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append((pid, sig)))

    args = SimpleNamespace()
    _cmd_reload(args)
    assert killed == [(99999, signal.SIGHUP)]


def test_cmd_reload_no_pid_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sshfs_keeper.main._PID_FILE", tmp_path / "no.pid")
    with pytest.raises(SystemExit) as exc_info:
        _cmd_reload(SimpleNamespace())
    assert exc_info.value.code == 1


def test_cmd_reload_dead_process(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pid_file = tmp_path / "daemon.pid"
    pid_file.write_text("99999")
    monkeypatch.setattr("sshfs_keeper.main._PID_FILE", pid_file)
    monkeypatch.setattr(os, "kill", MagicMock(side_effect=ProcessLookupError))
    with pytest.raises(SystemExit) as exc_info:
        _cmd_reload(SimpleNamespace())
    assert exc_info.value.code == 1


# ------------------------------------------------------------------
# _cmd_status
# ------------------------------------------------------------------


def _make_args(**kwargs: object) -> SimpleNamespace:
    defaults = {"port": None, "api_key": None}
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def test_cmd_status_prints_table(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    import httpx

    fake_resp = MagicMock()
    fake_resp.json.return_value = {
        "mounts": [
            {
                "name": "nas",
                "status": "healthy",
                "retry_count": 0,
                "mount_count": 5,
                "last_error": None,
            }
        ]
    }
    fake_resp.raise_for_status = MagicMock()

    with patch("httpx.get", return_value=fake_resp):
        _cmd_status(_make_args())

    out = capsys.readouterr().out
    assert "nas" in out
    assert "healthy" in out


def test_cmd_status_no_mounts(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    fake_resp = MagicMock()
    fake_resp.json.return_value = {"mounts": []}
    fake_resp.raise_for_status = MagicMock()

    with patch("httpx.get", return_value=fake_resp):
        _cmd_status(_make_args())

    out = capsys.readouterr().out
    assert "No mounts" in out


def test_cmd_status_connection_error(capsys: pytest.CaptureFixture) -> None:
    with patch("httpx.get", side_effect=Exception("refused")):
        with pytest.raises(SystemExit) as exc_info:
            _cmd_status(_make_args())
    assert exc_info.value.code == 1


# ------------------------------------------------------------------
# _cmd_mount / _cmd_unmount
# ------------------------------------------------------------------


def test_cmd_mount_posts_remount(capsys: pytest.CaptureFixture) -> None:
    fake_resp = MagicMock()
    fake_resp.json.return_value = {"success": True}
    fake_resp.raise_for_status = MagicMock()

    with patch("httpx.post", return_value=fake_resp):
        _cmd_mount(_make_args(name="nas"))

    out = capsys.readouterr().out
    assert "True" in out or "success" in out


def test_cmd_mount_error(capsys: pytest.CaptureFixture) -> None:
    with patch("httpx.post", side_effect=Exception("timeout")):
        with pytest.raises(SystemExit) as exc_info:
            _cmd_mount(_make_args(name="nas"))
    assert exc_info.value.code == 1


def test_cmd_unmount_posts_unmount(capsys: pytest.CaptureFixture) -> None:
    fake_resp = MagicMock()
    fake_resp.json.return_value = {"success": True}
    fake_resp.raise_for_status = MagicMock()

    with patch("httpx.post", return_value=fake_resp):
        _cmd_unmount(_make_args(name="nas"))

    out = capsys.readouterr().out
    assert "True" in out or "success" in out


# ------------------------------------------------------------------
# Shutdown of the real daemon
# ------------------------------------------------------------------

TRANSFER = {"protocol": "local", "source": "/s", "dest": "/d"}

# Holds the request that starts a transfer until the daemon has stopped its transfers once.
LATE_TRANSFER = """
import asyncio, pathlib
from sshfs_keeper.transfer import TransferManager
start, stop, stopped = TransferManager.start, TransferManager.stop, asyncio.Event()

async def late_start(self, request):
    pathlib.Path({marker!r}).touch()
    await stopped.wait()
    return await start(self, request)

async def first_stop(self):
    await stop(self)
    stopped.set()

TransferManager.start, TransferManager.stop = late_start, first_stop
"""


def _wait_until(condition: Callable[[], bool]) -> None:
    end = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < end, "time limit"
        time.sleep(0.05)


@contextlib.contextmanager
def _daemon(tmp_path: Path, setup: str = "") -> Iterator[tuple[subprocess.Popen[bytes], httpx.Client]]:
    """Run the daemon with its own home, a free port and an rsync that runs until SIGTERM."""
    rsync = tmp_path / "bin" / "rsync"
    rsync.parent.mkdir()
    rsync.write_text(f'#!/bin/sh\ntrap "exit 20" TERM\necho $$ > "{tmp_path}/pid"\nwhile :; do sleep 0.1; done\n')
    rsync.chmod(0o755)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    config = tmp_path / "config.toml"
    config.write_text(f'[api]\nhost = "127.0.0.1"\nport = {port}\n')
    env = {**os.environ, "HOME": str(tmp_path), "PATH": f"{rsync.parent}:{os.environ['PATH']}"}
    daemon = subprocess.Popen(
        [sys.executable, "-c", f"{setup}\nfrom sshfs_keeper.main import main\nmain()", "-c", str(config), "start"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
    )

    def answers() -> bool:
        try:
            client.get("/health")
            return True
        except httpx.ConnectError:
            return False

    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=30) as client:
            _wait_until(answers)
            yield daemon, client
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(daemon.pid, signal.SIGKILL)
        daemon.wait()


def _group_is_alive(pid: int) -> bool:
    try:
        os.killpg(pid, 0)
        return True
    except ProcessLookupError:
        return False


def _assert_interrupted(tmp_path: Path, daemon: subprocess.Popen[bytes]) -> None:
    """Check the saved state, and that no process of the ended daemon is left."""
    end = time.monotonic() + 5  # the last "sleep 0.1" of the fake rsync can outlive it
    while (alive := _group_is_alive(daemon.pid)) and time.monotonic() < end:
        time.sleep(0.05)
    records = json.loads((tmp_path / ".config" / "sshfs-keeper" / "transfers.json").read_text())
    assert ([r["status"] for r in records], alive) == (["interrupted"], False)


@pytest.mark.parametrize("whole_group", [False, True], ids=["daemon-only", "daemon-and-rsync"])
def test_shutdown_with_an_open_event_stream_interrupts_transfers(tmp_path: Path, whole_group: bool) -> None:
    """An open dashboard holds /api/events. systemd signals the whole group and kills it after 15 seconds."""
    pid = tmp_path / "pid"
    with _daemon(tmp_path) as (daemon, client), client.stream("GET", "/api/events") as events:
        assert events.status_code == 200
        assert client.post("/api/transfers", json=TRANSFER).status_code == 200
        _wait_until(lambda: pid.exists() and pid.read_text() != "")
        if whole_group:
            os.killpg(daemon.pid, signal.SIGTERM)
        else:
            daemon.terminate()
        assert daemon.wait(timeout=15) == 0
        _assert_interrupted(tmp_path, daemon)


def test_shutdown_interrupts_a_transfer_that_a_late_request_starts(tmp_path: Path) -> None:
    """The server still answers requests while the daemon stops its transfers."""
    marker = tmp_path / "request"
    with (
        _daemon(tmp_path, LATE_TRANSFER.format(marker=str(marker))) as (daemon, client),
        ThreadPoolExecutor(1) as pool,
    ):
        response = pool.submit(client.post, "/api/transfers", json=TRANSFER)
        _wait_until(marker.exists)
        daemon.terminate()
        assert response.result(timeout=30).status_code == 200
        assert daemon.wait(timeout=15) == 0
        _assert_interrupted(tmp_path, daemon)


def test_a_second_daemon_leaves_the_first_one_alone(tmp_path: Path) -> None:
    pid_file = tmp_path / ".config" / "sshfs-keeper" / "daemon.pid"
    with _daemon(tmp_path) as (daemon, _):
        second = subprocess.run(
            [sys.executable, "-m", "sshfs_keeper.main", "-c", str(tmp_path / "config.toml"), "start"],
            env={**os.environ, "HOME": str(tmp_path)}, capture_output=True, text=True, timeout=60,
        )
        assert pid_file.read_text() == str(daemon.pid)
        assert second.returncode == 1
        assert "Address already in use" in second.stderr
        assert f"An sshfs-keeper daemon already runs (PID {daemon.pid})." in second.stderr
        assert "Traceback" not in second.stderr
        daemon.terminate()
        assert daemon.wait(timeout=15) == 0
    assert not pid_file.exists()


@pytest.mark.parametrize("pid", ["", "1"], ids=["no-daemon", "pid-of-another-program"])
def test_a_port_of_another_program_is_not_called_a_daemon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], pid: str,
) -> None:
    monkeypatch.setattr("sshfs_keeper.main._PID_FILE", tmp_path / "daemon.pid")
    (tmp_path / "daemon.pid").write_text(pid)
    with socket.create_server(("127.0.0.1", 0)) as other:
        config = tmp_path / "config.toml"
        config.write_text(f'[api]\nhost = "127.0.0.1"\nport = {other.getsockname()[1]}\n')
        with pytest.raises(SystemExit) as exit_info:
            _cmd_start(SimpleNamespace(config=config, check_interval=None, port=None))
    assert exit_info.value.code == 1
    err = capsys.readouterr().err
    assert ("Cannot listen on 127.0.0.1" in err, "already runs" in err) == (True, False)


def test_listen_opens_each_address_of_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """The second address is not on this machine, like ::1 without IPv6."""
    found = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0)) for ip in ("127.0.0.1", "192.0.2.1", "127.0.0.1")]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: found)
    sockets = _listen("name", 0)
    addresses = [s.getsockname()[0] for s in sockets]
    for s in sockets:
        s.close()
    assert addresses == ["127.0.0.1"]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: found[1:2])
    with pytest.raises(OSError):
        _listen("name", 0)


def test_syncs_prints_the_jobs_of_a_real_daemon(tmp_path: Path) -> None:
    with _daemon(tmp_path) as (_, client):
        port = client.base_url.port
        assert client.post("/api/syncs", json={"name": "job", "source": "/a", "target": "/b", "enabled": False}).status_code == 200
        listed = subprocess.run(
            [sys.executable, "-m", "sshfs_keeper.main", "--port", str(port), "syncs"],
            capture_output=True, text=True, timeout=60,
        )
    assert (listed.returncode, listed.stderr) == (0, "")
    assert listed.stdout.splitlines()[2].split() == ["job", "idle", "0", "0", "\u2014"]


def test_a_restored_sync_job_does_not_run(tmp_path: Path) -> None:
    """The sync could delete files at its target."""
    folder = tmp_path / ".config" / "sshfs-keeper"
    folder.mkdir(parents=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    (folder / "config.bak").write_text(
        f'[api]\nport = {port}\n[[sync]]\nname = "job"\nsource = "/a"\ntarget = "/b"\n'
    )
    rsync = tmp_path / "bin" / "rsync"
    rsync.parent.mkdir()
    rsync.write_text(f'#!/bin/sh\ntouch "{tmp_path}/ran"\n')
    rsync.chmod(0o755)
    daemon = subprocess.Popen(
        [sys.executable, "-m", "sshfs_keeper.main", "start"], cwd=tmp_path, stderr=subprocess.PIPE, text=True,
        env={**os.environ, "HOME": str(tmp_path), "PATH": f"{rsync.parent}:{os.environ['PATH']}"},
    )
    try:
        url = f"http://127.0.0.1:{port}/api/syncs"

        def job() -> dict[str, object]:
            try:
                return httpx.get(url).json()["syncs"][0]
            except httpx.ConnectError:
                return {}

        _wait_until(lambda: bool(job()))
        time.sleep(1)  # an enabled job runs in the first step of the scheduler
        assert (job()["enabled"], (tmp_path / "ran").exists()) == (False, False)
    finally:
        daemon.terminate()
        _, log = daemon.communicate(timeout=20)
    assert "sync 'job': disabled" in log
