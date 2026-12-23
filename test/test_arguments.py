"""Tests that request and config values reach the external tools as plain values."""

import json
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from sshfs_keeper import api as api_module
from sshfs_keeper import mount as mount_module
from sshfs_keeper.config import AppConfig, HostConfig, MountConfig
from sshfs_keeper.monitor import Monitor
from sshfs_keeper.sync import SyncConfig, _build_lsyncd_cmd, _build_rclone_sync_cmd, _build_rsync_cmd
from sshfs_keeper.transfer import TransferRequest, _build_cmd

# Records its arguments, then does what sshd does: joins the words after the
# destination with spaces and gives the line to a shell.
FAKE_SSH = """#!{python}
import json, os, sys
args = sys.argv[1:]
with open({log!r}, "w") as f:
    json.dump(args, f)
dest = next(i for i, a in enumerate(args) if a.endswith("@remote.invalid"))
os.execv("/bin/sh", ["sh", "-c", " ".join(args[dest + 1:])])
"""


def _install(directory: Path, name: str, text: str) -> None:
    tool = directory / name
    tool.write_text(text)
    tool.chmod(0o755)


@pytest.fixture
def bin_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "bin"
    path.mkdir()
    monkeypatch.setenv("PATH", str(path), prepend=":")
    return path


@pytest.fixture
def ssh_log(tmp_path: Path, bin_dir: Path) -> Path:
    log = tmp_path / "ssh.json"
    _install(bin_dir, "ssh", FAKE_SSH.format(python=sys.executable, log=str(log)))
    return log


def _client(user: str = "u") -> AsyncClient:
    cfg = AppConfig(hosts=[HostConfig(name="nas", hostname="remote.invalid", user=user, port=2222, identity="/k")])
    api_module.setup(Monitor(cfg), cfg)
    return AsyncClient(transport=ASGITransport(app=api_module.app), base_url="http://localhost")


# ------------------------------------------------------------------
# Remote browse
# ------------------------------------------------------------------

@pytest.mark.parametrize(
    "name", ["plain", "two  words", "it's", 'say "hi"', "-la", "a;b", "$HOME", "a&b|c", "`x`", "back\\slash", "*"],
)
async def test_browse_lists_the_directory_with_that_name(
    tmp_path: Path, ssh_log: Path, monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    root = tmp_path / "root"
    (root / name / "sub dir").mkdir(parents=True)
    (root / name / " file").touch()
    monkeypatch.chdir(root)
    async with _client() as c:
        for path in (name, f"{root}/{name}"):
            r = await c.get("/api/hosts/nas/browse", params={"path": path})
            assert r.status_code == 200, r.text
            assert r.json()["path"] == path
            assert sorted(e["name"] for e in r.json()["entries"]) == [" file", "sub dir"]
            command = json.loads(ssh_log.read_text())[-1]
            assert shlex.split(command) == ["ls", "-1p", "--color=never", "--", path]


async def test_browse_passes_the_destination_after_the_options(ssh_log: Path) -> None:
    async with _client(user="-v") as c:
        await c.get("/api/hosts/nas/browse")
    args = json.loads(ssh_log.read_text())
    assert args[args.index("--") + 1:-1] == ["-v@remote.invalid"]
    assert args[args.index("-p") + 1] == "2222"
    assert args[args.index("-i") + 1] == "/k"


async def test_browse_has_a_time_limit(bin_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install(bin_dir, "ssh", "#!/bin/sh\nexec sleep 20\n")
    monkeypatch.setattr(api_module, "BROWSE_TIMEOUT", 0.2, raising=False)
    start = time.monotonic()
    async with _client() as c:
        r = await c.get("/api/hosts/nas/browse")
    assert r.status_code == 504
    assert time.monotonic() - start < 10


# ------------------------------------------------------------------
# Leading dash
# ------------------------------------------------------------------

DASHED = ["-x", "-x:/p", "-x@h:/p", "u@-x:/p"]


@pytest.mark.parametrize("value", DASHED)
@pytest.mark.parametrize("protocol", ["rsync_ssh", "scp", "rclone", "local"])
def test_transfer_refuses_a_leading_dash(protocol: str, value: str) -> None:
    for source, dest in ((value, "/d"), ("/s", value)):
        with pytest.raises(ValueError, match="must not start with '-'"):
            _build_cmd(TransferRequest(protocol=protocol, source=source, dest=dest))


@pytest.mark.parametrize("value", DASHED)
@pytest.mark.parametrize("build", [_build_rsync_cmd, _build_lsyncd_cmd, _build_rclone_sync_cmd])
def test_sync_refuses_a_leading_dash(build, value: str) -> None:  # type: ignore[no-untyped-def]
    for source, target in ((value, "/d"), ("/s", value)):
        with pytest.raises(ValueError, match="must not start with '-'"):
            build(SyncConfig(name="j", source=source, target=target))


@pytest.mark.parametrize("tool", ["sshfs", "rclone"])
@pytest.mark.parametrize("field", ["remote", "local"])
async def test_mount_refuses_a_leading_dash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str, field: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    values = {"remote": "u@h:/p", "local": str(tmp_path / "m"), field: "-x:/p"}
    with patch("asyncio.create_subprocess_exec", new=AsyncMock()) as run:
        ok, error = await mount_module.mount(MountConfig(name="m", mount_tool=tool, **values))
    assert not ok
    assert "must not start with '-'" in (error or "")
    run.assert_not_called()


@pytest.mark.parametrize("value", ["/a/-x", "./-x", "/a@-b:c", "h:-x", "u@h:/a b", "my-nas:/p", ":ftp,host=h:/p"])
def test_other_paths_stay_as_they_are(value: str) -> None:
    assert _build_cmd(TransferRequest(protocol="rsync_ssh", source=value, dest="/d"))[-2:] == [value, "/d"]


# ------------------------------------------------------------------
# Quoting for each tool
# ------------------------------------------------------------------

IDENTITY = "/my keys/it's \"mine\""


def _rsync_commands() -> list[list[str]]:
    return [
        _build_cmd(TransferRequest(protocol="rsync_ssh", source="u@remote.invalid:/p", dest="/d", identity=IDENTITY)),
        _build_rsync_cmd(SyncConfig(name="j", source="u@remote.invalid:/p", target="/d", identity=IDENTITY)),
    ]


@pytest.mark.skipif(shutil.which("rsync") is None, reason="needs the rsync program")
@pytest.mark.parametrize("index", [0, 1])
def test_rsync_gives_ssh_the_whole_identity_path(tmp_path: Path, bin_dir: Path, index: int) -> None:
    log = tmp_path / "args.json"
    _install(bin_dir, "ssh", f"#!{sys.executable}\nimport json, sys\njson.dump(sys.argv[1:], open({str(log)!r}, 'w'))\n")
    subprocess.run([*_rsync_commands()[index][:-1], str(tmp_path / "d")], capture_output=True, timeout=60)
    args = json.loads(log.read_text())
    assert args[args.index("-i") + 1] == IDENTITY


def test_rsync_shell_string_doubles_quotes() -> None:
    """rsync has no backslash escape: a doubled quote is a literal quote (rsync(1), --rsh)."""
    for cmd in _rsync_commands():
        assert cmd[cmd.index("-e") + 1].endswith(""" -i '/my keys/it''s "mine"'""")


def test_scp_uses_the_sftp_protocol() -> None:
    cmd = _build_cmd(TransferRequest(protocol="scp", source="u@h:/a b", dest="/d", options="-O"))
    assert cmd.index("-s") < cmd.index("-O")  # the options field can still choose the old protocol
    assert cmd[-2:] == ["u@h:/a b", "/d"]


def test_scp_checks_host_keys_like_the_other_ssh_calls() -> None:
    cmd = _build_cmd(TransferRequest(protocol="scp", source="u@h:/a", dest="/d"))
    options = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-o"]
    assert options == ["BatchMode=yes", "StrictHostKeyChecking=accept-new"]


async def _mount_args(cfg: MountConfig) -> list[list[str]]:
    with patch("asyncio.create_subprocess_exec", new=AsyncMock(side_effect=FileNotFoundError)) as run:
        await mount_module.mount(cfg)
    return [list(call.args) for call in run.call_args_list]


async def test_sshfs_identity_with_a_comma_is_one_option(tmp_path: Path) -> None:
    cfg = MountConfig(name="m", remote="u@h:/p", local=str(tmp_path / "m"), identity="/k,a\\b", identity_passphrase="p")
    ssh_add, sshfs = await _mount_args(cfg)
    assert ssh_add == ["ssh-add", "--", "/k,a\\b"]
    assert "IdentityFile=/k\\,a\\\\b" in sshfs


async def test_rclone_host_and_user_are_single_values(tmp_path: Path) -> None:
    cfg = MountConfig(name="m", remote='a,b"c@h,x=y:/p', local=str(tmp_path / "m"), mount_tool="rclone")
    [cmd] = await _mount_args(cfg)
    assert cmd[2] == ':sftp,host="h,x=y",user="a,b""c":/p'


def test_lsyncd_config_holds_the_values_as_strings() -> None:
    cfg = SyncConfig(name="j", source='/a "b"\\', target='u@h:/c"d', identity="/k")
    cmd, path = _build_lsyncd_cmd(cfg)
    text = Path(path).read_text()
    Path(path).unlink()
    assert cmd == ["lsyncd", "-nodaemon", "-onepass", path]
    assert '  source = "/a \\"b\\"\\\\",\n' in text
    assert '  host = "u@h",\n' in text
    assert '  targetdir = "/c\\"d",\n' in text


def test_lsyncd_ssh_settings_have_the_types_that_lsyncd_reads() -> None:
    """default-rsyncssh.lua walks ``options`` with pairs() and adds ``-i identityFile`` to the rsync --rsh string."""
    cfg = SyncConfig(name="j", source="/a", target="u@h:/b", identity="/my 'k'")
    _, path = _build_lsyncd_cmd(cfg)
    text = Path(path).read_text()
    Path(path).unlink()
    assert (
        '  ssh = {options = {BatchMode = "yes", StrictHostKeyChecking = "accept-new"},'
        " identityFile = \"'/my ''k'''\"},\n"
    ) in text
