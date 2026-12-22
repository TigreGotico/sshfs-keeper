"""Request checks that run before every route: Host, Origin and the API key."""

import hmac
import ipaddress
import logging
import socket
from typing import Callable, Optional
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from sshfs_keeper.config import ApiConfig, is_loopback

log = logging.getLogger(__name__)

OPEN_PATHS = {"/", "/health", "/metrics", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}
"""Paths that answer without the API key: probes, the API schema, and ``/``, which then asks for the key."""

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

_PRIVATE_SUFFIXES = (".local", ".lan", ".internal", ".home.arpa")
"""Suffixes that public DNS never serves."""


def warn_if_exposed(api: ApiConfig) -> None:
    """Log a warning when other machines can reach the daemon and no API key is set."""
    if not api.api_key and not is_loopback(api.host):
        log.warning(
            "The API listens on %s without an API key: any machine that can reach port %d can change "
            "the configuration. Set api_key in the [api] section, or set host to 127.0.0.1.",
            api.host or "all interfaces", api.port,
        )


def has_valid_key(headers: Headers, api: ApiConfig) -> bool:
    """Return True if no key is configured or the ``X-API-Key`` header holds it."""
    if not api.api_key:
        return True
    return hmac.compare_digest(headers.get("x-api-key", "").encode("latin-1"), api.api_key.encode())


def _split_host(netloc: str) -> tuple[str, Optional[int]]:
    """Return the lower-case name and the port of ``host[:port]``; an invalid value gives ``("", None)``."""
    try:
        parts = urlsplit(f"//{netloc}")
        return (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        return "", None


def _is_listed(name: str, api: ApiConfig) -> bool:
    return name in {h.lower().rstrip(".") for h in api.allowed_hosts}


def is_known_host(netloc: str, api: ApiConfig) -> bool:
    """Return True if *netloc*, a ``Host`` header, is a name that belongs to this daemon.

    An IP address is always known, because no DNS answer can change it.
    """
    name, _ = _split_host(netloc)
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    if name == "localhost" or name.endswith(".localhost") or _is_listed(name, api):
        return True
    if not name or is_loopback(api.host):
        return False
    return (
        "." not in name
        or name.endswith(_PRIVATE_SUFFIXES)
        or name in {api.host.lower(), socket.gethostname().lower()}
    )


def is_own_origin(origin: str, netloc: str, api: ApiConfig) -> bool:
    """Return True if *origin* is the page of this daemon, reached as *netloc* or an allowed host."""
    try:
        parts = urlsplit(origin)
        origin_port = parts.port
    except ValueError:
        return False
    default_port = {"http": 80, "https": 443}.get(parts.scheme)
    if default_port is None:
        return False
    name = (parts.hostname or "").rstrip(".")
    if _is_listed(name, api):
        return True
    host_name, host_port = _split_host(netloc)
    return bool(name) and (name, origin_port or default_port) == (host_name, host_port or default_port)


def _without_framing(send: Send) -> Send:
    """Wrap *send* so that each HTTP response tells browsers not to show it in a frame."""

    async def wrapped(message: Message) -> None:
        if message["type"] == "http.response.start":
            headers = MutableHeaders(scope=message)
            headers["X-Frame-Options"] = "DENY"
            headers["Content-Security-Policy"] = "frame-ancestors 'none'"
        await send(message)

    return wrapped


class AccessMiddleware:
    """Refuse requests for other hosts, from other web pages, or without the API key."""

    def __init__(self, app: ASGIApp, get_api_config: Callable[[], Optional[ApiConfig]]) -> None:
        self.app = app
        self.get_api_config = get_api_config

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        api = self.get_api_config()
        if scope["type"] == "http" and api is not None:
            refusal = self._refusal(scope, api)
            if refusal is not None:
                await refusal(scope, receive, _without_framing(send))
                return
        await self.app(scope, receive, _without_framing(send))

    @staticmethod
    def _refusal(scope: Scope, api: ApiConfig) -> Optional[JSONResponse]:
        headers = Headers(scope=scope)
        host = headers.get("host")
        # With a key set, the key alone decides, so a reverse proxy can use any name.
        if not api.api_key and host is not None and not is_known_host(host, api):
            return JSONResponse(
                {"detail": f"Unknown host '{host}'. Add the name to allowed_hosts in the [api] section."},
                status_code=403,
            )
        origin = headers.get("origin")
        if scope["method"] not in _SAFE_METHODS and origin is not None and not is_own_origin(origin, host or "", api):
            return JSONResponse(
                {"detail": f"Origin '{origin}' is not this daemon. Add its host name to allowed_hosts in the [api] section."},
                status_code=403,
            )
        if scope["path"] not in OPEN_PATHS and not has_valid_key(headers, api):
            return JSONResponse({"detail": "Unauthorized"}, status_code=401)
        return None
