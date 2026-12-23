"""One-shot file/directory transfers via rsync-over-SSH, SCP, rclone, or local rsync."""

import asyncio
import json
import logging
import signal
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional

from sshfs_keeper.args import check_operand, quote_rsh

log = logging.getLogger(__name__)

_MAX_HISTORY = 50
_MAX_OUTPUT_LINES = 200
_SIGNAL_EXIT_CODES = (20, -signal.SIGTERM, -signal.SIGINT)  # rsync exits with 20
_STOP_TIMEOUT = 5
"""Seconds that a transfer gets to end after SIGTERM."""


class TransferStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


@dataclass
class TransferRequest:
    """Input parameters for a one-shot transfer.

    Attributes:
        protocol: One of ``"rsync_ssh"``, ``"scp"``, ``"rclone"``, ``"local"``.
        source: Source path (local or remote, format depends on protocol).
        dest: Destination path (local or remote).
        move: When ``True`` removes source files after successful transfer.
        identity: Optional path to SSH private key.
        options: Extra flags appended to the command (space-separated).
    """

    protocol: str
    source: str
    dest: str
    move: bool = False
    identity: Optional[str] = None
    options: str = ""


@dataclass
class TransferState:
    """Runtime state for a running or completed transfer.

    Attributes:
        id: Short hex ID unique within this daemon lifetime.
        request: Original :class:`TransferRequest`.
        status: Current :class:`TransferStatus`.
        started_at: Unix timestamp when the subprocess was launched.
        ended_at: Unix timestamp when the subprocess exited or was cancelled.
        output: Last ``_MAX_OUTPUT_LINES`` lines of combined stdout/stderr.
        last_progress: Most recent progress line (contains ``%`` or ``xfr#``).
        error: Human-readable failure reason; ``None`` on success.
    """

    id: str
    request: TransferRequest
    status: TransferStatus = TransferStatus.PENDING
    started_at: Optional[float] = None
    ended_at: Optional[float] = None
    output: list[str] = field(default_factory=list)
    last_progress: str = ""
    error: Optional[str] = None
    _run: int = field(default=0, repr=False)
    """Number of the latest run; a resume starts another one."""
    _proc: Optional["asyncio.subprocess.Process"] = field(default=None, repr=False)  # type: ignore[type-arg]


def _build_cmd(req: TransferRequest) -> list[str]:
    """Build the subprocess command list for *req*.

    Args:
        req: Transfer request describing protocol, paths, and options.

    Returns:
        Argument list for :func:`asyncio.create_subprocess_exec`.

    Raises:
        ValueError: When ``req.protocol`` is not recognised, or a path reads as an option.
    """
    extra = req.options.split() if req.options.strip() else []
    operands = [check_operand(req.source), check_operand(req.dest)]

    if req.protocol == "local":
        cmd = ["rsync", "-az", "--partial", "--progress", "-v"]
        if req.move:
            cmd.append("--remove-source-files")
        return cmd + extra + operands

    if req.protocol == "rsync_ssh":
        cmd = ["rsync", "-az", "--partial", "--progress", "-v"]
        if req.move:
            cmd.append("--remove-source-files")
        ssh = "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new"
        if req.identity:
            ssh += f" -i {quote_rsh(req.identity)}"
        cmd += ["-e", ssh]
        return cmd + extra + operands

    if req.protocol == "scp":
        # -s selects the SFTP protocol, where no remote shell reads the path.
        cmd = ["scp", "-r", "-s", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new"]
        if req.identity:
            cmd += ["-i", req.identity]
        return cmd + extra + operands

    if req.protocol == "rclone":
        verb = "move" if req.move else "copy"
        cmd = ["rclone", verb, "--progress", "--stats-one-line"]
        if req.identity:
            cmd += ["--sftp-key-file", req.identity]
        return cmd + extra + operands

    raise ValueError(f"Unknown transfer protocol: {req.protocol!r}")


class TransferManager:
    """Manages a bounded history of one-shot file transfers.

    At most ``_MAX_HISTORY`` transfers are retained in memory.  State is
    persisted to ``transfers.json`` in the config directory so that
    interrupted transfers can be resumed after a daemon restart.
    """

    def __init__(self, persist_path: Optional[Path] = None) -> None:
        self._transfers: dict[str, TransferState] = {}
        self._history: list[str] = []  # newest-first list of IDs
        self._tasks: dict[asyncio.Task[None], TransferState] = {}
        self._persist_path = persist_path
        if persist_path:
            self._load_from_disk()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _save_to_disk(self) -> None:
        """Persist transfer history to JSON."""
        if not self._persist_path:
            return
        records = []
        for tid in self._history:
            t = self._transfers.get(tid)
            if t is None:
                continue
            records.append({
                "id": t.id,
                "request": {
                    "protocol": t.request.protocol,
                    "source": t.request.source,
                    "dest": t.request.dest,
                    "move": t.request.move,
                    "identity": t.request.identity,
                    "options": t.request.options,
                },
                "status": t.status.value,
                "started_at": t.started_at,
                "ended_at": t.ended_at,
                "error": t.error,
                "last_progress": t.last_progress,
            })
        try:
            self._persist_path.parent.mkdir(parents=True, exist_ok=True)
            self._persist_path.write_text(json.dumps(records, indent=2))
        except Exception as exc:
            log.warning("Failed to persist transfers: %s", exc)

    def _load_from_disk(self) -> None:
        """Load transfer history from JSON, marking in-progress ones as interrupted."""
        if not self._persist_path or not self._persist_path.exists():
            return
        try:
            records = json.loads(self._persist_path.read_text())
        except Exception as exc:
            log.warning("Failed to load transfers: %s", exc)
            return
        for rec in records:
            req = TransferRequest(
                protocol=rec["request"]["protocol"],
                source=rec["request"]["source"],
                dest=rec["request"]["dest"],
                move=rec["request"].get("move", False),
                identity=rec["request"].get("identity"),
                options=rec["request"].get("options", ""),
            )
            status_str = rec.get("status", "failed")
            # Mark previously running/pending transfers as interrupted
            if status_str in ("running", "pending"):
                status = TransferStatus.INTERRUPTED
            else:
                status = TransferStatus(status_str)
            state = TransferState(
                id=rec["id"],
                request=req,
                status=status,
                started_at=rec.get("started_at"),
                ended_at=rec.get("ended_at") or (time.time() if status == TransferStatus.INTERRUPTED else None),
                error=rec.get("error") or ("Daemon restarted while transfer was in progress" if status == TransferStatus.INTERRUPTED else None),
                last_progress=rec.get("last_progress", ""),
            )
            self._transfers[state.id] = state
            self._history.append(state.id)
        if self._history:
            log.info(
                "Loaded %d transfer(s) from disk (%d interrupted)",
                len(self._history),
                sum(1 for t in self._transfers.values() if t.status == TransferStatus.INTERRUPTED),
            )

    # ------------------------------------------------------------------

    def get_snapshot(self) -> list[dict]:  # type: ignore[type-arg]
        """Return a JSON-serialisable list of all transfers, newest first."""
        result = []
        for tid in self._history:
            t = self._transfers.get(tid)
            if t is None:
                continue
            duration: Optional[float] = None
            if t.started_at and t.ended_at:
                duration = round(t.ended_at - t.started_at, 1)
            result.append(
                {
                    "id": t.id,
                    "protocol": t.request.protocol,
                    "source": t.request.source,
                    "dest": t.request.dest,
                    "move": t.request.move,
                    "status": t.status.value,
                    "started_at": t.started_at,
                    "ended_at": t.ended_at,
                    "duration": duration,
                    "last_progress": t.last_progress,
                    "error": t.error,
                }
            )
        return result

    def get_output(self, tid: str) -> Optional[list[str]]:
        """Return captured output lines for transfer *tid*, or ``None`` if not found.

        Args:
            tid: Transfer ID returned by :meth:`start`.

        Returns:
            List of output lines or ``None``.
        """
        t = self._transfers.get(tid)
        return t.output if t else None

    async def start(self, req: TransferRequest) -> str:
        """Enqueue and start a transfer asynchronously.

        Args:
            req: Transfer parameters.

        Returns:
            Short hex ID string for the new transfer.
        """
        tid = uuid.uuid4().hex[:8]
        state = TransferState(id=tid, request=req)
        self._transfers[tid] = state
        self._history.insert(0, tid)

        if len(self._history) > _MAX_HISTORY:
            old = self._history.pop()
            self._transfers.pop(old, None)

        self._save_to_disk()
        self._launch(state)
        return tid

    async def resume(self, tid: str) -> bool:
        """Resume an interrupted transfer.

        Re-runs the same command (rsync ``--partial`` handles resuming).

        Args:
            tid: Transfer ID.

        Returns:
            ``True`` if the transfer was found and resumed.
        """
        state = self._transfers.get(tid)
        if state is None or state.status not in (
            TransferStatus.INTERRUPTED, TransferStatus.FAILED, TransferStatus.CANCELLED,
        ):
            return False
        state.status = TransferStatus.PENDING
        state.started_at = None
        state.ended_at = None
        state.error = None
        state.output.clear()
        state.last_progress = ""
        # Move to front of history
        if tid in self._history:
            self._history.remove(tid)
        self._history.insert(0, tid)
        self._save_to_disk()
        self._launch(state)
        return True

    async def cancel(self, tid: str) -> bool:
        """Cancel a pending or running transfer.

        Sends SIGTERM to the subprocess if it is still running.

        Args:
            tid: Transfer ID.

        Returns:
            ``True`` if the transfer was found and cancellation was requested;
            ``False`` if it was already finished or not found.
        """
        state = self._transfers.get(tid)
        if state is None or state.status not in (
            TransferStatus.PENDING,
            TransferStatus.RUNNING,
        ):
            return False
        if state._proc and state._proc.returncode is None:
            state._proc.terminate()
        state.status = TransferStatus.CANCELLED
        state.ended_at = time.time()
        self._save_to_disk()
        return True

    async def stop(self) -> None:
        """Interrupt the active transfers and wait until their processes end."""
        for state in self._tasks.values():
            if state.status in (TransferStatus.PENDING, TransferStatus.RUNNING):
                state.status = TransferStatus.INTERRUPTED
                state.error = "Daemon stopped while transfer was in progress"
                state.ended_at = time.time()
            if state._proc and state._proc.returncode is None:
                state._proc.terminate()
        await self._wait_for_end(list(self._tasks))
        self._save_to_disk()

    # ------------------------------------------------------------------

    async def _wait_for_end(self, tasks: "list[asyncio.Task[None]]") -> None:
        """Wait until *tasks* end, and kill the processes that outlast the time limit.

        Cancelling a task while asyncio starts its process can block forever,
        so cancellation is the last step, for output that stays open after the kill.
        """
        if not tasks:
            return
        _, late = await asyncio.wait(tasks, timeout=_STOP_TIMEOUT)
        if not late:
            return
        for task in late:
            proc = self._tasks[task]._proc
            if proc and proc.returncode is None:
                proc.kill()
        _, late = await asyncio.wait(late, timeout=1)
        for task in late:
            task.cancel()

    def _launch(self, state: TransferState) -> None:
        """Start a run of *state* that begins when its earlier runs have ended."""
        earlier = [task for task, other in self._tasks.items() if other is state]
        state._run += 1
        task = asyncio.create_task(self._run(state, state._run, earlier), name=f"transfer-{state.id}")
        self._tasks[task] = state
        task.add_done_callback(self._tasks.pop)

    async def _run(self, state: TransferState, run: int, earlier: "list[asyncio.Task[None]]") -> None:
        await self._wait_for_end(earlier)
        if state._run != run or state.status != TransferStatus.PENDING:
            return  # cancelled, interrupted or resumed again before the start

        def is_active() -> bool:
            return state._run == run and state.status == TransferStatus.RUNNING

        state.output.clear()
        state.status = TransferStatus.RUNNING
        state.started_at = time.time()

        try:
            cmd = _build_cmd(state.request)
        except ValueError as exc:
            state.status = TransferStatus.FAILED
            state.error = str(exc)
            state.ended_at = time.time()
            return

        log.info(
            "[transfer:%s] %s → %s via %s",
            state.id,
            state.request.source,
            state.request.dest,
            state.request.protocol,
        )

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            state._proc = proc
            if not is_active() and proc.returncode is None:
                proc.terminate()  # cancelled or interrupted while the process started

            async def _drain(stream: object) -> None:
                """Read stream chunks (split on \\n or \\r) into state.

                Supports both asyncio.StreamReader (real subprocess) and
                async iterables of bytes (test mocks).
                """
                buf = b""

                from typing import AsyncGenerator as _AG

                async def _chunks() -> _AG[bytes, None]:
                    if isinstance(stream, asyncio.StreamReader):
                        # Real asyncio.StreamReader
                        while True:
                            chunk = await stream.read(4096)
                            if not chunk:
                                return
                            yield chunk
                    else:
                        # Async iterable (test mock yields whole lines)
                        async for line in stream:  # type: ignore[union-attr]
                            yield line

                async for chunk in _chunks():
                    buf += chunk
                    while True:
                        next_sep = -1
                        for sep in (b"\n", b"\r"):
                            idx = buf.find(sep)
                            if idx >= 0 and (next_sep < 0 or idx < next_sep):
                                next_sep = idx
                        if next_sep < 0:
                            break
                        raw_line = buf[:next_sep]
                        buf = buf[next_sep + 1:]
                        line = raw_line.decode(errors="replace").strip()
                        if not line or not is_active():
                            continue  # a process that ends still needs its output read
                        state.output.append(line)
                        if len(state.output) > _MAX_OUTPUT_LINES:
                            state.output.pop(0)
                        if "%" in line or "xfr#" in line or "Transferred" in line:
                            state.last_progress = line
                # flush remainder
                if buf:
                    line = buf.decode(errors="replace").strip()
                    if line and is_active():
                        state.output.append(line)

            assert proc.stdout is not None
            assert proc.stderr is not None
            await asyncio.gather(_drain(proc.stdout), _drain(proc.stderr))
            await proc.wait()

            if not is_active():
                return

            # rsync exit 24 = "vanished source files" — treated as success
            if proc.returncode in (0, 24):
                state.status = TransferStatus.DONE
                log.info("[transfer:%s] done (exit %d)", state.id, proc.returncode)
            elif proc.returncode in _SIGNAL_EXIT_CODES:
                state.status = TransferStatus.INTERRUPTED
                state.error = "A signal stopped the transfer"
                log.warning("[transfer:%s] stopped by a signal (exit %d)", state.id, proc.returncode)
            else:
                state.status = TransferStatus.FAILED
                state.error = (
                    state.output[-1] if state.output else f"exit {proc.returncode}"
                )
                log.warning(
                    "[transfer:%s] failed (exit %d): %s",
                    state.id,
                    proc.returncode,
                    state.error,
                )

        except FileNotFoundError:
            proto_tool = {
                "rsync_ssh": "rsync",
                "scp": "scp",
                "rclone": "rclone",
                "local": "rsync",
            }.get(state.request.protocol, state.request.protocol)
            error = f"{proto_tool} not found — is it installed?"
            log.error("[transfer:%s] %s", state.id, error)
            if is_active():
                state.status = TransferStatus.FAILED
                state.error = error

        except Exception as exc:
            if is_active():
                state.status = TransferStatus.FAILED
                state.error = str(exc)
            log.error("[transfer:%s] unexpected error: %s", state.id, exc)

        finally:
            if state._run == run and state.ended_at is None:
                state.ended_at = time.time()
            self._save_to_disk()
