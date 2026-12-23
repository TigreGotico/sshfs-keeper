"""Directory mirroring — runs rsync or lsyncd jobs on a per-job interval."""

import asyncio
import contextlib
import hashlib
import logging
import re
import tempfile
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from sshfs_keeper.args import check_operand, quote_lua, quote_rsh
from sshfs_keeper.config import CONFIG_DIR
from sshfs_keeper.process import Tasks, child_process

if TYPE_CHECKING:
    from sshfs_keeper.config import DaemonConfig

log = logging.getLogger(__name__)

# Rsync exit codes that mean "success with warnings" (partial transfer etc.)
_SOFT_EXIT_CODES = {0, 24}  # 24 = vanished source files (non-fatal)


class SyncStatus(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    OK = "ok"
    FAILED = "failed"


@dataclass
class SyncConfig:
    name: str
    source: str          # local path or user@host:/path
    target: str          # local path or user@host:/path (primary target)
    interval: int = 3600 # seconds between runs
    options: str = "-az --delete --stats"
    identity: Optional[str] = None
    enabled: bool = True
    sync_tool: str = "rsync"  # "rsync" | "lsyncd"
    targets: list[str] = field(default_factory=list)  # additional targets to sync to
    source_host: str = ""  # references HostConfig.name for source; empty = manual
    source_path: str = ""  # path on source host (used with source_host)
    target_host: str = ""  # references HostConfig.name for target; empty = manual
    target_path: str = ""  # path on target host (used with target_host)


_MAX_OUTPUT_LINES = 50


@dataclass
class SyncState:
    config: SyncConfig
    status: SyncStatus = SyncStatus.IDLE
    last_run: Optional[float] = None
    last_duration: Optional[float] = None
    last_error: Optional[str] = None
    bytes_sent: Optional[int] = None
    files_transferred: Optional[int] = None
    run_count: int = 0
    fail_count: int = 0
    """Consecutive failure count; resets to 0 on success."""
    last_output: list[str] = field(default_factory=list, repr=False)
    """Last ``_MAX_OUTPUT_LINES`` lines of rsync stdout+stderr from the most recent run."""
    last_progress: str = ""
    """Most recent progress line (contains ``%`` or file transfer info)."""
    progress_pct: Optional[int] = None
    """Extracted integer percentage (0-100) from the last progress line, if available."""
    started_at: Optional[float] = None
    """Unix timestamp when the current run started (``None`` when idle)."""
    _next_run: float = field(default=0.0, repr=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


_REMOTE_RE = re.compile(r"^[^/][^:]*:")


def _is_remote(path: str) -> bool:
    """Return True if *path* looks like a remote rsync path (``user@host:/…``)."""
    return bool(_REMOTE_RE.match(path))


def _build_rsync_cmd(cfg: "SyncConfig") -> list[str]:  # type: ignore[name-defined]
    """Build the rsync command list for *cfg*.

    Automatically injects ``-e ssh`` with BatchMode and StrictHostKeyChecking
    when either source or target is a remote path, so rsync always transfers
    directly over SSH rather than going through the FUSE mount.

    Adds ``--progress`` so that per-file transfer lines are emitted for live
    progress tracking.

    Args:
        cfg: Sync job configuration.

    Returns:
        Argument list suitable for :func:`asyncio.create_subprocess_exec`.
    """
    cmd = ["rsync"] + cfg.options.split() + ["--progress"]
    if _is_remote(cfg.source) or _is_remote(cfg.target):
        ssh = "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new"
        if cfg.identity:
            ssh += f" -i {quote_rsh(cfg.identity)}"
        cmd += ["-e", ssh]
    cmd += [check_operand(cfg.source), check_operand(cfg.target)]
    return cmd


def _build_lsyncd_cmd(cfg: "SyncConfig") -> tuple[list[str], str]:  # type: ignore[name-defined]
    """Build an lsyncd command and a temporary Lua config path for *cfg*.

    Writes a minimal lsyncd Lua config to a temp file and returns the command
    list together with the temp file path (caller is responsible for deletion).

    With ``-onepass`` (lsyncd 2.3.0 and later) it syncs once and exits, as the
    interval-based scheduler needs. Without ``-nodaemon`` it would detach and
    report success before the sync.

    Args:
        cfg: Sync job configuration.

    Returns:
        Tuple of (command list, tmp file path).
    """
    check_operand(cfg.source)
    check_operand(cfg.target)

    # lsyncd adds the options and the key to the rsync --rsh string as they are
    ssh = 'options = {BatchMode = "yes", StrictHostKeyChecking = "accept-new"}'
    if cfg.identity:
        ssh += f", identityFile = {quote_lua(quote_rsh(cfg.identity))}"

    # Determine whether target is remote (user@host:/path) or local
    import re as _re
    remote_m = _re.match(r"^(?:([^@]+)@)?([^:]+):(.+)$", cfg.target)
    if remote_m:
        user_host = (f"{remote_m.group(1)}@" if remote_m.group(1) else "") + remote_m.group(2)
        remote_path = remote_m.group(3)
        sync_block = (
            "sync{\n"
            "  default.rsyncssh,\n"
            f"  source = {quote_lua(cfg.source)},\n"
            f"  host = {quote_lua(user_host)},\n"
            f"  targetdir = {quote_lua(remote_path)},\n"
            f'  rsync = {{archive=true, compress=true}},\n'
            f"  ssh = {{{ssh}}},\n"
            "}"
        )
    else:
        # Local-to-local
        sync_block = (
            "sync{\n"
            "  default.rsync,\n"
            f"  source = {quote_lua(cfg.source)},\n"
            f"  target = {quote_lua(cfg.target)},\n"
            f'  rsync = {{archive=true, compress=true}},\n'
            "}"
        )

    lua = f'settings {{\n  logfile = "/dev/null",\n  statusFile = "/dev/null",\n}}\n{sync_block}\n'

    tmp_fd, tmp_path = tempfile.mkstemp(prefix=f"lsyncd-{cfg.name}-", suffix=".lua")
    try:
        Path(tmp_path).write_text(lua)
    finally:
        import os as _os
        _os.close(tmp_fd)

    return ["lsyncd", "-nodaemon", "-onepass", tmp_path], tmp_path


def _build_rclone_sync_cmd(cfg: "SyncConfig") -> list[str]:  # type: ignore[name-defined]
    """Build a ``rclone sync`` command list for *cfg*.

    Converts SSH-style ``user@host:/path`` remotes to rclone inline SFTP format
    automatically via :func:`sshfs_keeper.mount._ssh_remote_to_rclone`.

    Args:
        cfg: Sync job configuration.

    Returns:
        Argument list suitable for :func:`asyncio.create_subprocess_exec`.
    """
    from sshfs_keeper.mount import _ssh_remote_to_rclone

    check_operand(cfg.source)
    check_operand(cfg.target)
    source = _ssh_remote_to_rclone(cfg.source) if ":" in cfg.source else cfg.source
    target = _ssh_remote_to_rclone(cfg.target) if ":" in cfg.target else cfg.target

    cmd = [
        "rclone", "sync",
        source, target,
        "--stats-one-line",
        "--stats", "2s",
        "--progress",
    ]
    if cfg.identity:
        cmd += ["--sftp-key-file", cfg.identity]
    return cmd


def _parse_rclone_stats(output: str) -> tuple[Optional[int], Optional[int]]:
    """Return (bytes_sent, files_transferred) from rclone --stats output.

    rclone --stats-one-line format: ``Transferred: X.XXX GiB, Y%, X.XXX GiB/s, ETA ...``
    and a separate ``Transferred: N / N, 100%`` line.

    Args:
        output: Combined rclone stdout+stderr.

    Returns:
        Tuple of (bytes_sent, files_transferred), either may be ``None``.
    """
    bytes_sent = None
    files_transferred = None
    for line in output.splitlines():
        # "Transferred:   N / N, 100%"  (file count line)
        m = re.search(r"Transferred:\s+(\d+)\s*/\s*\d+", line)
        if m:
            files_transferred = int(m.group(1))
        # "Transferred:  X.XXX KiB" or "X.XXX GiB" (bytes line — last occurrence wins)
        m = re.search(r"Transferred:\s+([\d.]+)\s*(B|KiB|MiB|GiB|TiB)", line)
        if m:
            val, unit = float(m.group(1)), m.group(2)
            multipliers = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3, "TiB": 1024**4}
            bytes_sent = int(val * multipliers.get(unit, 1))
    return bytes_sent, files_transferred


def _parse_stats(output: str) -> tuple[Optional[int], Optional[int]]:
    """Return (bytes_sent, files_transferred) from rsync --stats output."""
    bytes_sent = None
    files_transferred = None
    for line in output.splitlines():
        m = re.search(r"Total bytes sent:\s+([\d,]+)", line)
        if m:
            bytes_sent = int(m.group(1).replace(",", ""))
        m = re.search(r"Number of regular files transferred:\s+([\d,]+)", line)
        if m:
            files_transferred = int(m.group(1).replace(",", ""))
    return bytes_sent, files_transferred


@contextlib.contextmanager
def _pair_lock(source: str, target: str) -> Iterator[int]:
    """Hold the lock of one source and target. Yields the file descriptor for the sync command.

    The command inherits the lock, so it stays held when the daemon is killed and the command runs on.

    Raises:
        RuntimeError: When a sync of the same source and target runs.
    """
    import fcntl  # not on Windows, where install-service still imports this module

    folder = CONFIG_DIR / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(f"{source}\0{target}".encode()).hexdigest()[:32]
    with open(folder / name, "w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("a sync of the same source and target still runs") from None
        yield fh.fileno()


@contextlib.asynccontextmanager
async def _start(cfg: "SyncConfig", cmd: list[str]) -> AsyncIterator[asyncio.subprocess.Process]:  # type: ignore[name-defined]
    """Run *cmd* while the lock of its source and target is held."""
    with _pair_lock(cfg.source, cfg.target) as lock:
        async with child_process(*cmd, group=True, pass_fds=(lock,)) as proc:
            yield proc


class SyncManager:
    """Runs rsync jobs on their configured intervals.

    Args:
        states: Mapping of job name → :class:`SyncState`.
        daemon_cfg: Optional daemon config supplying ``max_retries`` and
            ``backoff_base`` for exponential back-off on consecutive failures.
            When *None* the defaults from :class:`~sshfs_keeper.config.DaemonConfig`
            (3 retries, 60 s base) are used.
    """

    def __init__(
        self,
        states: dict[str, SyncState],
        daemon_cfg: "Optional[DaemonConfig]" = None,
    ) -> None:
        self.states = states
        self._max_retries: int = daemon_cfg.max_retries if daemon_cfg else 3
        self._backoff_base: int = daemon_cfg.backoff_base if daemon_cfg else 60
        self._running = False
        self._task: Optional[asyncio.Task] = None  # type: ignore[type-arg]
        self._jobs = Tasks()

    async def start(self) -> None:
        self._running = True
        # Stagger initial runs so they don't all fire at once
        now = time.time()
        for i, state in enumerate(self.states.values()):
            state._next_run = now + i * 5
        self._task = asyncio.create_task(self._loop(), name="sync-manager")
        log.info("SyncManager started — %d job(s)", len(self.states))

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self._jobs.stop()

    async def trigger(self, name: str) -> bool:
        """Manually trigger a sync job immediately. Returns True if it ran."""
        state = self.states.get(name)
        if state is None:
            return False
        state._next_run = 0.0
        return True

    def get_snapshot(self) -> list[dict]:  # type: ignore[type-arg]
        now = time.time()
        return [
            {
                "name": s.config.name,
                "source": s.config.source,
                "target": s.config.target,
                "source_host": s.config.source_host,
                "source_path": s.config.source_path,
                "target_host": s.config.target_host,
                "target_path": s.config.target_path,
                "interval": s.config.interval,
                "options": s.config.options,
                "enabled": s.config.enabled,
                "status": s.status.value,
                "last_run": s.last_run,
                "last_duration": s.last_duration,
                "last_error": s.last_error,
                "bytes_sent": s.bytes_sent,
                "files_transferred": s.files_transferred,
                "run_count": s.run_count,
                "fail_count": s.fail_count,
                "sync_tool": s.config.sync_tool,
                "targets": s.config.targets,
                "next_run_in": max(0.0, s._next_run - now) if s.config.enabled else None,
                "last_progress": s.last_progress,
                "progress_pct": s.progress_pct,
                "started_at": s.started_at,
            }
            for s in self.states.values()
        ]

    # ------------------------------------------------------------------

    async def _loop(self) -> None:
        while self._running:
            now = time.time()
            for state in self.states.values():
                if state.config.enabled and now >= state._next_run:
                    self._jobs.start(self._run_job, state)  # a long job does not delay the others
            await asyncio.sleep(5)

    async def _run_job(self, state: SyncState) -> None:
        if state._lock.locked():
            return  # already running
        async with state._lock:
            cfg = state.config
            state.status = SyncStatus.RUNNING
            start = time.time()

            # Collect all targets: primary target + additional targets
            all_targets = [cfg.target]
            if cfg.targets:
                all_targets.extend(cfg.targets)

            total_bytes_sent = 0
            total_files_xfr = 0
            failed_targets = []

            # Sync to each target sequentially
            for target_idx, target in enumerate(all_targets):
                if target_idx == 0:
                    log.info("[sync:%s] starting %s → %s", cfg.name, cfg.source, target)
                else:
                    log.info("[sync:%s] syncing to target %d/%d: → %s", cfg.name, target_idx + 1, len(all_targets), target)

                # Create a temporary config with this target
                target_cfg = SyncConfig(
                    name=cfg.name,
                    source=cfg.source,
                    target=target,
                    interval=cfg.interval,
                    options=cfg.options,
                    identity=cfg.identity,
                    enabled=cfg.enabled,
                    sync_tool=cfg.sync_tool,
                )

                result = await self._sync_single_target(state, target_cfg, start, target_idx, len(all_targets))
                if result:
                    bytes_sent, files_xfr = result
                    total_bytes_sent += bytes_sent
                    total_files_xfr += files_xfr
                else:
                    failed_targets.append(target)

            # Set final state
            if failed_targets:
                state.status = SyncStatus.FAILED
                state.last_error = f"Failed syncing to {len(failed_targets)}/{len(all_targets)} target(s)"
                state.fail_count += 1
                log.warning("[sync:%s] failed on targets: %s", cfg.name, ", ".join(failed_targets))
            else:
                state.status = SyncStatus.OK
                state.last_error = None
                state.fail_count = 0
                log.info("[sync:%s] done syncing to %d target(s) — %d file(s) — %d MB", cfg.name, len(all_targets), total_files_xfr, total_bytes_sent // 1048576)

            state.bytes_sent = total_bytes_sent
            state.files_transferred = total_files_xfr
            state.last_run = start
            state.last_duration = time.time() - start
            state.run_count += 1

            # Set next run based on final status and fail_count (must come after status update)
            if state.status == SyncStatus.FAILED and state.fail_count >= self._max_retries:
                backoff = self._backoff_base * (2 ** (state.fail_count - self._max_retries))
                state._next_run = time.time() + backoff
                log.info(
                    "[sync:%s] backoff — retry in %ds (fail_count=%d)",
                    cfg.name, backoff, state.fail_count,
                )
            else:
                state._next_run = time.time() + cfg.interval

    async def _sync_single_target(self, state: SyncState, target_cfg: "SyncConfig", start: float, idx: int, total: int) -> tuple[int, int] | None:  # type: ignore[name-defined]
        """Sync to a single target. Returns (bytes_sent, files_transferred) or None on failure."""
        _tmp = None

        try:
            if target_cfg.sync_tool == "lsyncd":
                cmd, _tmp = _build_lsyncd_cmd(target_cfg)
            elif target_cfg.sync_tool == "rclone":
                cmd, _tmp = _build_rclone_sync_cmd(target_cfg), None
            else:
                cmd, _tmp = _build_rsync_cmd(target_cfg), None

            async with _start(target_cfg, cmd) as proc:
                if idx == 0:
                    state.started_at = start
                state.last_progress = ""
                state.progress_pct = None
                state.last_output = []
                stdout_lines: list[str] = []
                stderr_lines: list[str] = []

                async def _drain(stream: asyncio.StreamReader, dest: list[str]) -> None:
                    """Read stream chunks, split on \\n and \\r, update progress live."""
                    buf = b""
                    while True:
                        chunk = await stream.read(4096)
                        if not chunk:
                            break
                        buf += chunk
                        while b"\n" in buf or b"\r" in buf:
                            idx_n = buf.find(b"\n")
                            idx_r = buf.find(b"\r")
                            if idx_n == -1:
                                idx_pos = idx_r
                            elif idx_r == -1:
                                idx_pos = idx_n
                            else:
                                idx_pos = min(idx_n, idx_r)
                            line = buf[:idx_pos].decode(errors="replace").strip()
                            buf = buf[idx_pos + 1:]
                            if not line:
                                continue
                            dest.append(line)
                            state.last_output.append(line)
                            if len(state.last_output) > _MAX_OUTPUT_LINES:
                                state.last_output.pop(0)
                            if "%" in line or "xfr#" in line or "Transferred" in line:
                                state.last_progress = line
                                pct_m = re.search(r"(\d+)%", line)
                                if pct_m:
                                    state.progress_pct = int(pct_m.group(1))
                    if buf.strip():
                        line = buf.decode(errors="replace").strip()
                        dest.append(line)
                        state.last_output.append(line)
                        if len(state.last_output) > _MAX_OUTPUT_LINES:
                            state.last_output.pop(0)

                assert proc.stdout is not None
                assert proc.stderr is not None
                # No time limit: a large file can take hours, and a run that is stopped starts it again.
                await asyncio.gather(_drain(proc.stdout, stdout_lines), _drain(proc.stderr, stderr_lines))
                await proc.wait()

                if proc.returncode in _SOFT_EXIT_CODES:
                    combined_stdout = "\n".join(stdout_lines)
                    parser = _parse_rclone_stats if target_cfg.sync_tool == "rclone" else _parse_stats
                    bytes_sent, files_xfr = parser(combined_stdout)
                    log.info("[sync:%s] target %d/%d done — %s file(s)", target_cfg.name, idx + 1, total, files_xfr or 0)
                    return (bytes_sent or 0, files_xfr or 0)
                else:
                    last_err = stderr_lines[-1] if stderr_lines else f"exit {proc.returncode}"
                    log.warning("[sync:%s] target %d/%d failed (exit %d): %s", target_cfg.name, idx + 1, total, proc.returncode, last_err)
                    return None

        except Exception as exc:
            log.warning("[sync:%s] target %d/%d error: %s", target_cfg.name, idx + 1, total, exc)
            return None
        finally:
            # Clean up lsyncd temp config file
            if _tmp:
                import os as _os
                try:
                    _os.unlink(_tmp)
                except OSError:
                    pass
            if idx == total - 1:
                state.started_at = None
