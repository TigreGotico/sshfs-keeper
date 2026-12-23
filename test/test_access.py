"""Tests for the bind address, the API key, and the Host and Origin checks."""

import logging
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from sshfs_keeper import api as api_module
from sshfs_keeper import main as main_module
from sshfs_keeper.config import ApiConfig, AppConfig, MountConfig, tomllib
from sshfs_keeper.monitor import Monitor
from sshfs_keeper.sync import SyncManager
from sshfs_keeper.transfer import TransferManager

KEY = "s3cret-kéy"
KEY_HEADER = {"X-API-Key": KEY.encode()}
REPO = Path(__file__).parent.parent


def _client(tmp_path: Path, base_url: str = "http://localhost:8765", **api: object) -> AsyncClient:
    cfg = AppConfig(
        api=ApiConfig(**api),  # type: ignore[arg-type]
        mounts=[MountConfig(name="nas", remote="u@h:/media", local="/mnt/nas")],
    )
    cfg._path = tmp_path / "config.toml"
    api_module.setup(Monitor(cfg), cfg, SyncManager({}), TransferManager())
    return AsyncClient(transport=ASGITransport(app=api_module.app), base_url=base_url)


# ------------------------------------------------------------------
# Bind address
# ------------------------------------------------------------------

def test_default_bind_address_is_loopback() -> None:
    assert ApiConfig().host == "127.0.0.1"
    example = tomllib.loads((REPO / "config.example.toml").read_text())
    assert example["api"]["host"] == "127.0.0.1"


def test_explicit_bind_address_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[api]\nhost = "0.0.0.0"\n')
    assert AppConfig.load(path).api.host == "0.0.0.0"


@pytest.mark.parametrize(
    ("api", "warns"),
    [
        ('host = "0.0.0.0"', True),
        ('host = "::"', True),
        ('host = "192.168.1.5"', True),
        ('host = "0.0.0.0"\napi_key = ""', True),
        ('host = "0.0.0.0"\napi_key = "k"', False),
        ('host = "127.0.0.1"', False),
        ('host = "localhost"', False),
        ('host = "::1"', False),
        ("", False),
    ],
)
def test_start_warns_when_exposed_without_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, api: str, warns: bool,
) -> None:
    """The daemon starts in every case and warns when other machines can reach an API without a key."""
    path = tmp_path / "config.toml"
    path.write_text(f"[api]\n{api}\n")
    started = []

    async def fake_run(config: AppConfig, _sockets: list) -> None:
        started.append(config)

    monkeypatch.setattr(main_module, "_run", fake_run)
    monkeypatch.setattr(main_module, "_listen", lambda _host, _port: [])
    monkeypatch.setattr(main_module, "_setup_logging", lambda *a: None)
    monkeypatch.setattr(main_module, "_write_pid", lambda: None)
    monkeypatch.setattr(main_module, "_remove_pid", lambda: None)
    with caplog.at_level(logging.WARNING), pytest.raises(SystemExit) as exc_info:
        main_module._cmd_start(SimpleNamespace(config=path, check_interval=None, port=None))
    assert exc_info.value.code == 0
    assert len(started) == 1
    assert any("without an API key" in r.message for r in caplog.records) is warns


# ------------------------------------------------------------------
# API key
# ------------------------------------------------------------------

def _all_routes() -> list[tuple[str, str]]:
    """Return every (method, path) under /api and /fragments from the source, not from the running app."""
    source = Path(api_module.__file__).read_text()
    routes = re.findall(r'@app\.(get|post|put|patch|delete)\("(/(?:api|fragments)/[^"]*)"', source)
    return [(m.upper(), re.sub(r"\{\w+\}", "nas", p)) for m, p in routes]


async def test_api_requires_the_key_on_every_route(tmp_path: Path) -> None:
    routes = _all_routes()
    assert len(routes) == 43
    async with _client(tmp_path, api_key=KEY) as c:
        for method, path in routes:
            assert (await c.request(method, path)).status_code == 401, (method, path)
            assert (await c.request(method, path, headers={"X-API-Key": "wrong"})).status_code == 401, (method, path)


async def test_api_answers_with_the_key(tmp_path: Path) -> None:
    async with _client(tmp_path, api_key=KEY) as c:
        assert (await c.get("/api/status", headers=KEY_HEADER)).json()["mounts"][0]["name"] == "nas"
        assert (await c.get("/api/browse", params={"path": str(tmp_path)}, headers=KEY_HEADER)).status_code == 200
        assert (await c.post("/api/mounts/nas/disable", headers=KEY_HEADER)).json()["enabled"] is False


async def test_api_is_open_without_a_configured_key(tmp_path: Path) -> None:
    async with _client(tmp_path) as c:
        assert (await c.get("/api/status")).status_code == 200


async def test_health_and_metrics_need_no_key(tmp_path: Path) -> None:
    async with _client(tmp_path, api_key=KEY) as c:
        assert (await c.get("/health")).status_code == 503  # the mount is down
        metrics = await c.get("/metrics")
    assert metrics.status_code == 200
    assert "u@h:/media" not in metrics.text


async def test_dashboard_asks_for_the_key(tmp_path: Path) -> None:
    async with _client(tmp_path, api_key=KEY) as c:
        locked = await c.get("/")
        unlocked = await c.get("/", headers=KEY_HEADER)
    assert locked.status_code == 401
    assert 'id="unlock-form"' in locked.text
    assert "u@h:/media" not in locked.text
    assert unlocked.status_code == 200
    assert "u@h:/media" in unlocked.text


def test_dashboard_sends_the_key_with_every_request() -> None:
    page = (Path(api_module.__file__).parent / "templates" / "dashboard.html").read_text()
    assert len(re.findall(r"(?<!\w)fetch\(", page)) == 1  # the one inside apiFetch
    assert "e.detail.headers['X-API-Key'] = API_KEY" in page
    assert "htmx.createEventSource" in page


def test_status_command_sends_the_key() -> None:
    response = MagicMock()
    response.json.return_value = {"mounts": []}
    with patch("httpx.get", return_value=response) as get:
        main_module._cmd_status(SimpleNamespace(port=None, api_key="k"))
    assert get.call_args.kwargs["headers"] == {"X-API-Key": "k"}


# ------------------------------------------------------------------
# Host
# ------------------------------------------------------------------

@pytest.mark.parametrize(
    ("bind", "host", "status"),
    [
        ("127.0.0.1", "localhost:8765", 200),
        ("127.0.0.1", "127.0.0.1:8765", 200),
        ("127.0.0.1", "[::1]:8765", 200),
        ("127.0.0.1", "LOCALHOST", 200),
        ("127.0.0.1", "keeper.example.com", 200),  # in allowed_hosts
        ("127.0.0.1", "other.example.com:8765", 403),
        ("127.0.0.1", "nas:8765", 403),
        ("127.0.0.1", "localhost.example.com", 403),
        ("127.0.0.1", "127.0.0.1.example.com", 403),
        ("0.0.0.0", "192.168.1.5:8765", 200),
        ("0.0.0.0", "nas:8765", 200),
        ("0.0.0.0", "nas.local:8765", 200),
        ("0.0.0.0", "nas.lan", 200),
        ("0.0.0.0", "other.example.com:8765", 403),
    ],
)
async def test_host_header_must_name_this_daemon(tmp_path: Path, bind: str, host: str, status: int) -> None:
    async with _client(tmp_path, host=bind, allowed_hosts=["Keeper.example.com"]) as c:
        for path in ("/", "/api/status"):
            assert (await c.get(path, headers={"Host": host})).status_code == status


async def test_any_host_name_works_with_the_key(tmp_path: Path) -> None:
    async with _client(tmp_path, "https://keeper.example.com", api_key=KEY) as c:
        assert (await c.get("/api/status", headers=KEY_HEADER)).status_code == 200


def test_allowed_hosts_survive_a_save(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    cfg = AppConfig(api=ApiConfig(allowed_hosts=["a.example.com", "b.example.com"]))
    cfg._path = path
    cfg.save()
    assert AppConfig.load(path).api.allowed_hosts == ["a.example.com", "b.example.com"]


def test_config_and_backup_are_private_to_the_owner(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[api]\napi_key = "k"\n')
    path.chmod(0o644)
    backup = tmp_path / "config.bak"
    backup.touch(0o644)
    before = path.read_text()
    AppConfig.load(path).save()
    assert backup.read_text() == before
    assert [f.stat().st_mode & 0o777 for f in (path, backup)] == [0o600, 0o600]
    assert sorted(f.name for f in tmp_path.iterdir()) == ["config.bak", "config.toml"]


# ------------------------------------------------------------------
# Origin
# ------------------------------------------------------------------

@pytest.mark.parametrize(
    ("origin", "status"),
    [
        (None, 200),  # curl
        ("http://localhost:8765", 200),
        ("https://keeper.example.com", 200),  # in allowed_hosts
        ("http://localhost:3000", 403),
        ("http://localhost", 403),
        ("https://other.example.com", 403),
        ("null", 403),
        ("", 403),
    ],
)
@pytest.mark.parametrize("key", [None, KEY])
async def test_changes_come_from_the_dashboard_or_a_client_without_origin(
    tmp_path: Path, origin: str | None, status: int, key: str | None,
) -> None:
    headers: dict[str, str | bytes] = dict(KEY_HEADER) if key else {}
    if origin is not None:
        headers["Origin"] = origin
    async with _client(tmp_path, api_key=key, allowed_hosts=["keeper.example.com"]) as c:
        r = await c.post("/api/mounts/nas/disable", headers=headers)
    assert r.status_code == status
    assert api_module._get_config().mounts[0].enabled is (status == 403)


async def test_origin_may_leave_out_the_default_port(tmp_path: Path) -> None:
    async with _client(tmp_path, "http://localhost:80") as c:
        r = await c.post("/api/mounts/nas/disable", headers={"Host": "localhost:80", "Origin": "http://localhost"})
    assert r.status_code == 200
