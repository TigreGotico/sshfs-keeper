"""Tests that names, paths and tool output appear in the dashboard as plain text."""

import asyncio
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote

import pytest
from httpx import ASGITransport, AsyncClient

from sshfs_keeper import api as api_module
from sshfs_keeper.config import AppConfig, HostConfig, MountConfig, SyncConfig
from sshfs_keeper.monitor import Monitor
from sshfs_keeper.sync import SyncManager, SyncState
from sshfs_keeper.transfer import TransferManager, TransferRequest, TransferState, TransferStatus

NAME = """it's "a" <b>bold &amp; [x], \\ é\nend"""
TEMPLATES = Path(api_module.__file__).parent / "templates"


class _Page(HTMLParser):
    """Collects the text, the tags and the attributes that a browser reads from a page."""

    def __init__(self, source: str) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.attrs: list[tuple[str, str]] = []
        self.text = ""
        self.feed(source)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self.attrs += [(k, v or "") for k, v in attrs]

    def handle_data(self, data: str) -> None:
        self.text += data

    def call_args(self, function: str) -> list[object]:
        """Return the arguments of the first inline call of *function* that has some. JSON literals are JavaScript literals."""
        call = next(v for _, v in self.attrs if v.startswith(f"{function}(") and v != f"{function}()")
        return json.loads("[" + call[len(function) + 1:-1] + "]")


@pytest.fixture
def client() -> AsyncClient:
    mount = MountConfig(name=NAME, remote=NAME, local=NAME, host_name=NAME, path=NAME, identity=NAME)
    sync = SyncConfig(
        name=NAME, source=NAME, target=NAME, options=NAME, source_host=NAME, source_path=NAME,
        target_host=NAME, target_path=NAME,
    )
    cfg = AppConfig(
        hosts=[HostConfig(name=NAME, hostname=NAME, user=NAME, port=2222, identity=NAME)], mounts=[mount], syncs=[sync],
    )
    monitor = Monitor(cfg)
    monitor.states[NAME].last_error = NAME
    sync_state = SyncState(config=sync, last_error=NAME, last_output=[NAME])  # type: ignore[arg-type]
    transfers = TransferManager()
    request = TransferRequest(protocol="local", source=NAME, dest=NAME)
    transfers._transfers["t1"] = TransferState(
        id="t1", request=request, status=TransferStatus.FAILED, output=[NAME], error=NAME,
    )
    transfers._history.append("t1")
    api_module.setup(monitor, cfg, SyncManager({NAME: sync_state}), transfers)
    return AsyncClient(transport=ASGITransport(app=api_module.app), base_url="http://localhost")


@pytest.mark.parametrize("path", [f"/api/syncs/{quote(NAME)}/log", "/api/transfers/t1/log"])
async def test_tool_output_is_text(client: AsyncClient, path: str) -> None:
    """htmx puts this response into the page as HTML."""
    async with client as c:
        html_response = await c.get(path, headers={"HX-Request": "true"})
        json_response = await c.get(path)
    page = _Page(html_response.text)
    assert page.tags == []
    assert page.text == NAME
    assert json_response.json()["lines"] == [NAME]


@pytest.mark.parametrize("path", ["/", "/fragments/mounts", "/fragments/syncs", "/fragments/transfers"])
async def test_names_paths_and_errors_are_text(client: AsyncClient, path: str) -> None:
    async with client as c:
        r = await c.get(path)
    assert r.status_code == 200
    page = _Page(r.text)
    assert "b" not in page.tags
    assert NAME in page.text


async def test_inline_calls_receive_the_exact_values(client: AsyncClient) -> None:
    async with client as c:
        page = _Page((await c.get("/")).text)
        rows = _Page((await c.get("/fragments/transfers")).text)
    assert page.call_args("openMountModal") == [NAME, NAME, NAME, "sshfs", NAME, NAME, NAME]
    assert page.call_args("openSyncModal") == [NAME, NAME, NAME, 3600, NAME, "rsync", NAME, NAME, NAME, NAME, ""]
    assert page.call_args("openHostModal") == [NAME, NAME, NAME, 2222, NAME]
    assert page.call_args("deleteHost") == [NAME]
    assert rows.call_args("openTransferLog") == ["t1"]
    title = next(v for _, v in page.attrs if "Sync log" in v)
    assert json.loads(title.split("'Sync log — ' + ")[1]) == NAME


def test_no_inline_script_quotes_a_value_by_hand() -> None:
    for template in TEMPLATES.glob("*.html"):
        assert not re.findall(r"""'\{\{[^}]*\}\}""", template.read_text()), template.name


async def test_event_name_matches_the_card_trigger(client: AsyncClient) -> None:
    """htmx reads brackets, commas and spaces in a trigger as syntax, and a line break ends an SSE field."""
    async with client as c:
        page = _Page((await c.get("/fragments/mounts")).text)
        stream = asyncio.create_task(c.get("/api/events"))
        while not api_module._sse_queues:
            await asyncio.sleep(0.01)
        api_module._broadcast_event({"event": "mount_error", "mount": NAME})
        api_module._sse_queues[-1].put_nowait(None)
        text = (await stream).text
    trigger = next(v for k, v in page.attrs if k == "hx-trigger")
    assert trigger == "sse:mount_update_" + quote(NAME)
    assert not set(trigger) & set("[], \n")
    assert ("id", "card-" + quote(NAME)) in page.attrs  # htmx builds a selector from the id
    first, second = text.strip().split("\n\n")
    assert first.split("\n")[0] == "event: mount_error"
    assert "sse:" + second.split("\n")[0].removeprefix("event: ") == trigger
    assert json.loads(second.split("\n")[1].removeprefix("data: "))["mount"] == NAME


def test_page_scripts_set_only_fixed_html() -> None:
    source = (TEMPLATES / "dashboard.html").read_text()
    values = re.findall(r"(?:innerHTML|outerHTML)\s*=\s*([^\n]*)", source)
    assert len(values) == 6
    for value in values:
        assert re.fullmatch(r"'[^']*';|info\.(protoHint|srcHint|dstHint);", value), value


def test_external_scripts_have_integrity_hashes() -> None:
    tags = re.findall(r"<script src=[^>]*>", (TEMPLATES / "dashboard.html").read_text())
    assert len(tags) == 3
    for tag in tags:
        assert re.search(r'integrity="sha384-[\w+/]{64}" crossorigin="anonymous"', tag), tag


@pytest.mark.parametrize(("path", "host", "status"), [("/", "localhost", 200), ("/", "other.example.com", 403)])
async def test_pages_cannot_be_shown_in_a_frame(client: AsyncClient, path: str, host: str, status: int) -> None:
    async with client as c:
        r = await c.get(path, headers={"Host": host})
    assert r.status_code == status
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["Content-Security-Policy"] == "frame-ancestors 'none'"
