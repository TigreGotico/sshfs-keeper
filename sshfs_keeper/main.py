"""Entry point — wires config, monitor, and FastAPI together."""

import argparse
import asyncio
import errno
import logging
import logging.handlers
import os
import re
import signal
import socket
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

import psutil
import uvicorn

from sshfs_keeper.access import warn_if_exposed
from sshfs_keeper.config import AppConfig, CONFIG_DIR, find_file, read_tables
from sshfs_keeper.monitor import Monitor, MountState
from sshfs_keeper.sync import SyncManager, SyncState
from sshfs_keeper.transfer import TransferManager
from sshfs_keeper import api as api_module

_PID_FILE = CONFIG_DIR / "daemon.pid"


_MAX_LOG_LINES = 500
"""Maximum number of log lines kept in the in-memory ring buffer."""

_log_buffer: list[str] = []
"""In-memory ring buffer of recent log lines, available via ``GET /api/logs``."""


class _RingBufferHandler(logging.Handler):
    """Logging handler that appends formatted records to :data:`_log_buffer`."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
            _log_buffer.append(line)
            if len(_log_buffer) > _MAX_LOG_LINES:
                del _log_buffer[: len(_log_buffer) - _MAX_LOG_LINES]
        except Exception:
            self.handleError(record)


def get_log_buffer() -> list[str]:
    """Return a copy of the in-memory log buffer (oldest first)."""
    return list(_log_buffer)


def _setup_logging(
    level: str,
    log_file: Optional[str] = None,
    json_logs: bool = False,
) -> None:
    """Configure root logger with optional rotating file handler and JSON formatting.

    Args:
        level: Log level string (e.g. ``"INFO"``).
        log_file: Optional path to a log file. If set, a 5 MB rotating file
            handler (3 backups) is added alongside the console handler.
        json_logs: When ``True`` use ``python-json-logger`` for structured JSON
            output on all handlers. Each log record is a single JSON object with
            keys ``asctime``, ``levelname``, ``name``, and ``message``.
    """
    int_level = getattr(logging, level.upper(), logging.INFO)

    if json_logs:
        try:
            from pythonjsonlogger.json import JsonFormatter  # type: ignore[import-untyped]
            formatter: logging.Formatter = JsonFormatter(
                "%(asctime)s %(levelname)s %(name)s %(message)s",
                datefmt="%Y-%m-%dT%H:%M:%S",
            )
        except ImportError:  # pragma: no cover
            formatter = logging.Formatter(
                "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                datefmt="%Y-%m-%dT%H:%M:%S",
            )
    else:
        formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )

    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_file:
        handlers.append(
            logging.handlers.RotatingFileHandler(
                log_file, maxBytes=5 * 1024 * 1024, backupCount=3
            )
        )
    # In-memory ring buffer — always active, powers the Logs tab in the dashboard
    handlers.append(_RingBufferHandler())
    for h in handlers:
        h.setFormatter(formatter)

    logging.basicConfig(level=int_level, handlers=handlers, force=True)


def _write_pid() -> None:
    """Write the current PID to :data:`_PID_FILE`."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    _PID_FILE.write_text(str(os.getpid()))


def _remove_pid() -> None:
    """Remove :data:`_PID_FILE` when it names this process."""
    if _read_daemon_pid() == os.getpid():
        _PID_FILE.unlink(missing_ok=True)


def _read_daemon_pid() -> Optional[int]:
    """Return the PID from :data:`_PID_FILE` or ``None`` if absent/invalid.

    Returns:
        Integer PID or ``None``.
    """
    try:
        return int(_PID_FILE.read_text().strip())
    except (FileNotFoundError, ValueError):
        return None


def _running_daemon() -> Optional[int]:
    """Return the PID of the daemon that :data:`_PID_FILE` names, when it is alive."""
    pid = _read_daemon_pid()
    try:
        command = " ".join(psutil.Process(pid).cmdline()) if pid else ""
    except psutil.Error:
        return None
    return pid if re.search("sshfs[-_]keeper", command) else None  # else another program got the PID


def _listen(host: str, port: int) -> list[socket.socket]:
    """Open the API port on each address of *host*. Raises OSError when that is not possible."""
    sockets: list[socket.socket] = []
    unavailable: Optional[OSError] = None
    infos = socket.getaddrinfo(host or None, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)
    for family, address in dict.fromkeys((info[0], info[4]) for info in infos):
        try:
            sockets.append(socket.create_server(address, family=family, backlog=2048))
        except OSError as exc:
            if exc.errno in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT):
                unavailable = exc  # "localhost" can name ::1 on a machine without IPv6
                continue
            for sock in sockets:
                sock.close()
            raise
    if unavailable and not sockets:
        raise unavailable
    return sockets


async def _run(config: AppConfig, sockets: list[socket.socket]) -> None:
    """Run the full daemon: monitor + sync manager + API server.

    Args:
        config: Loaded application configuration.
        sockets: Listening sockets for the API server.
    """
    monitor = Monitor(config)
    sync_states = {s.name: SyncState(config=s) for s in config.syncs}
    sync_manager = SyncManager(sync_states, daemon_cfg=config.daemon)
    from sshfs_keeper.config import CONFIG_DIR
    transfer_manager = TransferManager(persist_path=CONFIG_DIR / "transfers.json")
    api_module.setup(monitor, config, sync_manager, transfer_manager)

    await monitor.start()
    await sync_manager.start()

    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()
    reload_event = asyncio.Event()

    def _signal_handler() -> None:
        stop_event.set()

    def _sighup_handler() -> None:
        reload_event.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, _signal_handler)
    loop.add_signal_handler(signal.SIGHUP, _sighup_handler)

    server_config = uvicorn.Config(
        app=api_module.app,
        host=config.api.host,
        port=config.api.port,
        log_level="warning",
        access_log=True,
        ssl_certfile=config.api.ssl_certfile or None,
        ssl_keyfile=config.api.ssl_keyfile or None,
        timeout_graceful_shutdown=3,  # an open dashboard holds an event stream that never ends
    )
    server = uvicorn.Server(server_config)
    server_task = asyncio.create_task(server.serve(sockets=sockets), name="uvicorn")

    log = logging.getLogger(__name__)

    async def _reload_watcher() -> None:
        while not stop_event.is_set():
            await asyncio.sleep(0.5)
            if reload_event.is_set():
                reload_event.clear()
                _do_reload(config, monitor, sync_manager)

    reload_task = asyncio.create_task(_reload_watcher(), name="reload-watcher")

    await stop_event.wait()
    log.info("Shutting down…")

    reload_task.cancel()
    server.should_exit = True
    await asyncio.gather(transfer_manager.stop(), sync_manager.stop(), monitor.stop())
    await server_task
    await transfer_manager.stop()  # a request can start a transfer until the server ends


def _do_reload(config: AppConfig, monitor: Monitor, sync_manager: SyncManager) -> None:
    """Re-read config from disk and update the running mounts and sync jobs in-place.

    The file wins over the running config. A mount or job that exists on both sides
    keeps its runtime state, so retry counts and backoff are preserved. Nothing
    changes when the file is missing, empty or not valid.

    Args:
        config: Currently running :class:`~sshfs_keeper.config.AppConfig` (mutated in-place).
        monitor: Running :class:`~sshfs_keeper.monitor.Monitor` (states dict mutated in-place).
        sync_manager: Running :class:`~sshfs_keeper.sync.SyncManager` (states dict mutated in-place).
    """
    log = logging.getLogger(__name__)
    try:
        path = config._path or find_file()
        if not read_tables(path):
            log.warning("Config reload failed: %s is missing or empty", path)
            return
        fresh = AppConfig.load(path)
    except Exception as exc:
        log.warning("Config reload failed: %s", exc)
        return
    errors = fresh.validate()
    if errors:
        log.warning("Config reload failed: %s", "; ".join(errors))
        return

    config.daemon = fresh.daemon
    config.api = fresh.api
    config.notifications = fresh.notifications
    config.hosts = fresh.hosts
    config.mounts = fresh.mounts
    config.syncs = fresh.syncs
    _update_states("mount", monitor.states, config.mounts, MountState)
    _update_states("sync", sync_manager.states, config.syncs, SyncState)
    log.info("Config reloaded from disk")


def _update_states(kind: str, states: dict[str, Any], configs: list[Any], new_state: Callable[..., Any]) -> None:
    """Make *states* hold one state for each of *configs*, with that same config object.

    The API edits the config of a state and then saves the AppConfig, so both must share the object.
    """
    log = logging.getLogger(__name__)
    old = dict(states)
    states.clear()  # sync jobs run in the order of the file
    for cfg in configs:
        if cfg.name in old:
            states[cfg.name] = old[cfg.name]
            states[cfg.name].config = cfg
        else:
            states[cfg.name] = new_state(config=cfg)
            log.info("[reload] added %s '%s'", kind, cfg.name)
    for name in old.keys() - states.keys():
        log.info("[reload] removed %s '%s'", kind, name)


def _cmd_start(args: argparse.Namespace) -> None:
    """Start the daemon process.

    Args:
        args: Parsed CLI arguments.
    """
    _setup_logging("WARNING")  # for the messages of load()
    config = AppConfig.load(args.config)
    if args.check_interval is not None:
        config.daemon.check_interval = args.check_interval
    if args.port is not None:
        config.api.port = args.port

    _setup_logging(config.daemon.log_level, config.daemon.log_file, config.daemon.json_logs)
    log = logging.getLogger(__name__)

    errors = config.validate()
    if errors:
        for e in errors:
            log.error("Config error: %s", e)
        print(f"Config has {len(errors)} error(s) — fix before starting:", file=sys.stderr)
        for e in errors:
            print(f"  • {e}", file=sys.stderr)
        sys.exit(1)

    try:
        sockets = _listen(config.api.host, config.api.port)
    except OSError as exc:
        print(f"Cannot listen on {config.api.host}:{config.api.port}: {exc.strerror}", file=sys.stderr)
        pid = _running_daemon()
        if pid:
            print(f"An sshfs-keeper daemon already runs (PID {pid}).", file=sys.stderr)
        sys.exit(1)

    log.info(
        "sshfs-keeper starting — %d mount(s), web UI on http://%s:%d",
        len(config.mounts),
        config.api.host,
        config.api.port,
    )
    warn_if_exposed(config.api)

    _write_pid()
    try:
        asyncio.run(_run(config, sockets))
    except KeyboardInterrupt:
        pass
    finally:
        _remove_pid()
    sys.exit(0)


def _cmd_status(args: argparse.Namespace) -> None:
    """Print mount status from the running daemon.

    Args:
        args: Parsed CLI arguments (uses ``--port`` override if provided).
    """
    import httpx

    port = args.port or 8765
    url = f"http://127.0.0.1:{port}/api/status"
    headers = {"X-API-Key": args.api_key} if args.api_key else {}
    try:
        resp = httpx.get(url, headers=headers, timeout=5)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    mounts = data.get("mounts", [])
    if not mounts:
        print("No mounts configured.")
        return

    col_w = [24, 12, 10, 8, 20]
    hdr = f"{'NAME':<{col_w[0]}}{'STATUS':<{col_w[1]}}{'RETRIES':<{col_w[2]}}{'COUNT':<{col_w[3]}}{'LAST ERROR'}"
    print(hdr)
    print("-" * sum(col_w))
    for m in mounts:
        err = (m.get("last_error") or "")[:30]
        print(
            f"{m['name']:<{col_w[0]}}{m['status']:<{col_w[1]}}{m['retry_count']:<{col_w[2]}}{m['mount_count']:<{col_w[3]}}{err}"
        )


def _cmd_syncs(args: argparse.Namespace) -> None:
    """List sync job status or trigger a named job via the running daemon API.

    Args:
        args: Parsed CLI arguments. ``args.trigger`` is an optional job name to
            run immediately; ``--port`` overrides the API port.
    """
    import httpx

    port = args.port or 8765
    headers = {"X-API-Key": args.api_key} if args.api_key else {}

    if args.trigger:
        url = f"http://127.0.0.1:{port}/api/syncs/{args.trigger}/trigger"
        try:
            resp = httpx.post(url, headers=headers, timeout=10)
            resp.raise_for_status()
            print(resp.json())
        except Exception as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        return

    url = f"http://127.0.0.1:{port}/api/syncs"
    try:
        resp = httpx.get(url, headers=headers, timeout=5)
        resp.raise_for_status()
        syncs = resp.json()["syncs"]
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    if not syncs:
        print("No sync jobs configured.")
        return

    col_w = [24, 10, 8, 8, 12, 20]
    hdr = (
        f"{'NAME':<{col_w[0]}}{'STATUS':<{col_w[1]}}{'RUNS':<{col_w[2]}}"
        f"{'FAILS':<{col_w[3]}}{'NEXT IN':<{col_w[4]}}{'LAST ERROR'}"
    )
    print(hdr)
    print("-" * sum(col_w))
    for s in syncs:
        next_in = s.get("next_run_in")
        next_str = f"{int(next_in)}s" if next_in is not None else "—"
        err = (s.get("last_error") or "")[:30]
        print(
            f"{s['name']:<{col_w[0]}}{s['status']:<{col_w[1]}}{s['run_count']:<{col_w[2]}}"
            f"{s['fail_count']:<{col_w[3]}}{next_str:<{col_w[4]}}{err}"
        )


def _cmd_mount(args: argparse.Namespace) -> None:
    """Trigger a remount of the named mount via the running daemon API.

    Args:
        args: Parsed CLI arguments; uses ``args.name`` and optional ``--port``.
    """
    import httpx

    port = args.port or 8765
    url = f"http://127.0.0.1:{port}/api/mounts/{args.name}/remount"
    headers = {"X-API-Key": args.api_key} if args.api_key else {}
    try:
        resp = httpx.post(url, headers=headers, timeout=10)
        resp.raise_for_status()
        print(resp.json())
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


def _cmd_unmount(args: argparse.Namespace) -> None:
    """Force-unmount the named mount via the running daemon API.

    Args:
        args: Parsed CLI arguments; uses ``args.name`` and optional ``--port``.
    """
    import httpx

    port = args.port or 8765
    url = f"http://127.0.0.1:{port}/api/mounts/{args.name}/unmount"
    headers = {"X-API-Key": args.api_key} if args.api_key else {}
    try:
        resp = httpx.post(url, headers=headers, timeout=10)
        resp.raise_for_status()
        print(resp.json())
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


def _cmd_install_service(args: argparse.Namespace) -> None:
    """Write an OS-appropriate service unit for the sshfs-keeper daemon.

    - **Linux**: systemd user unit written to
      ``~/.config/systemd/user/sshfs-keeper.service``.
      Enable with ``systemctl --user enable --now sshfs-keeper``.
    - **macOS**: launchd plist written to
      ``~/Library/LaunchAgents/com.sshfs-keeper.plist``.
      Load with ``launchctl load ~/Library/LaunchAgents/com.sshfs-keeper.plist``.
    - **Windows**: batch script written to
      ``%APPDATA%\\sshfs-keeper\\install-service.bat``.
      Requires `NSSM <https://nssm.cc/>`_; the script calls ``nssm install``.

    Args:
        args: Parsed CLI arguments (unused beyond the parsed namespace).
    """
    import shutil
    import platform as _platform

    exe = shutil.which("sshfs-keeper") or sys.executable + " -m sshfs_keeper.main"
    system = _platform.system()

    if system == "Linux":
        unit_dir = Path.home() / ".config" / "systemd" / "user"
        unit_dir.mkdir(parents=True, exist_ok=True)
        unit_path = unit_dir / "sshfs-keeper.service"
        unit_path.write_text(
            "[Unit]\n"
            "Description=sshfs-keeper — self-healing SSHFS mount daemon\n"
            "After=network-online.target\n"
            "\n"
            "[Service]\n"
            "Type=simple\n"
            f"ExecStart={exe} start\n"
            "Restart=on-failure\n"
            "RestartSec=10\n"
            "# Keep the sshfs and rclone mounts when the service stops. The daemon ends its other children.\n"
            "KillMode=process\n"
            "TimeoutStopSec=30\n"
            "\n"
            "[Install]\n"
            "WantedBy=default.target\n"
        )
        print(f"Wrote {unit_path}")
        print("Enable with: systemctl --user enable --now sshfs-keeper")

    elif system == "Darwin":
        launch_dir = Path.home() / "Library" / "LaunchAgents"
        launch_dir.mkdir(parents=True, exist_ok=True)
        plist_path = launch_dir / "com.sshfs-keeper.plist"
        plist_path.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"'
            ' "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0">\n'
            '<dict>\n'
            '  <key>Label</key><string>com.sshfs-keeper</string>\n'
            '  <key>ProgramArguments</key>\n'
            '  <array>\n'
            f'    <string>{exe}</string>\n'
            '    <string>start</string>\n'
            '  </array>\n'
            '  <key>RunAtLoad</key><true/>\n'
            '  <key>KeepAlive</key><true/>\n'
            '  <key>StandardErrorPath</key>'
            '<string>/tmp/sshfs-keeper.err</string>\n'
            '</dict>\n'
            '</plist>\n'
        )
        print(f"Wrote {plist_path}")
        print(f"Load with: launchctl load {plist_path}")

    elif system == "Windows":
        bat_dir = Path(os.environ.get("APPDATA", Path.home())) / "sshfs-keeper"
        bat_dir.mkdir(parents=True, exist_ok=True)
        bat_path = bat_dir / "install-service.bat"
        bat_path.write_text(
            "@echo off\n"
            "REM Requires NSSM: https://nssm.cc/\n"
            f'nssm install sshfs-keeper "{exe}" start\n'
            "nssm set sshfs-keeper AppRestartDelay 10000\n"
            "nssm start sshfs-keeper\n"
            'echo Service installed. Run "nssm edit sshfs-keeper" to adjust.\n'
        )
        print(f"Wrote {bat_path}")
        print("Run install-service.bat as Administrator (requires NSSM).")

    else:
        print(f"Unsupported platform: {system}", file=sys.stderr)
        sys.exit(1)


def _cmd_reload(_args: argparse.Namespace) -> None:
    """Send SIGHUP to the running daemon to trigger a config reload.

    Args:
        _args: Unused parsed CLI arguments.
    """
    pid = _read_daemon_pid()
    if pid is None:
        print("No running daemon found (no PID file).", file=sys.stderr)
        sys.exit(1)
    try:
        os.kill(pid, signal.SIGHUP)
        print(f"Sent SIGHUP to daemon PID {pid}")
    except ProcessLookupError:
        print(f"No process with PID {pid}", file=sys.stderr)
        sys.exit(1)


def main() -> None:
    """CLI entry point — dispatches to subcommand handlers."""
    parser = argparse.ArgumentParser(description="sshfs-keeper daemon and control CLI")
    parser.add_argument("-c", "--config", type=Path, default=None, help="Path to config.toml")
    parser.add_argument("--port", type=int, default=None, help="API port (default: 8765)")
    parser.add_argument("--api-key", default=None, help="The api_key of the daemon, when its config sets one")

    sub = parser.add_subparsers(dest="command")

    start_p = sub.add_parser("start", help="Start the daemon (default if no subcommand)")
    start_p.add_argument("--check-interval", type=int, default=None, help="Override check_interval")

    sub.add_parser("status", help="Show mount status from the running daemon")
    sub.add_parser("reload", help="Send SIGHUP to reload config without restarting")

    mount_p = sub.add_parser("mount", help="Trigger a remount for a named mount")
    mount_p.add_argument("name", help="Mount name")

    unmount_p = sub.add_parser("unmount", help="Force-unmount a named mount")
    unmount_p.add_argument("name", help="Mount name")

    syncs_p = sub.add_parser("syncs", help="List sync job status or trigger a job")
    syncs_p.add_argument("--trigger", metavar="NAME", default=None, help="Trigger a named sync job immediately")

    sub.add_parser("install-service", help="Write a systemd/launchd/NSSM service unit for the current OS")

    args = parser.parse_args()

    if args.command is None or args.command == "start":
        # Ensure start_p defaults are available even when invoked without subcommand
        if not hasattr(args, "check_interval"):
            args.check_interval = None
        _cmd_start(args)
    elif args.command == "status":
        _cmd_status(args)
    elif args.command == "mount":
        _cmd_mount(args)
    elif args.command == "unmount":
        _cmd_unmount(args)
    elif args.command == "reload":
        _cmd_reload(args)
    elif args.command == "syncs":
        _cmd_syncs(args)
    elif args.command == "install-service":
        _cmd_install_service(args)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
