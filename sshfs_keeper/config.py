"""Configuration loading and models."""

import ipaddress
import logging
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger(__name__)

CONFIG_DIR = Path.home() / ".config" / "sshfs-keeper"
KEYS_DIR = CONFIG_DIR / "keys"

CONFIG_SEARCH_PATHS = [
    Path.home() / ".config" / "sshfs-keeper" / "config.toml",
    Path("config.toml"),
]


def find_file() -> Path:
    """Return the first search path that exists, or the first one of all."""
    return next((p for p in CONFIG_SEARCH_PATHS if p.exists()), CONFIG_SEARCH_PATHS[0])


def read_tables(path: Path) -> dict[str, Any]:
    """Return the content of a TOML file, or an empty dict when it does not exist."""
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _read_backups(path: Path) -> Iterator[tuple[Path, dict[str, Any]]]:
    """Yield the backups of *path* that hold something: config.bak from save(), then config.toml.bak."""
    for backup in (path.with_suffix(".bak"), path.with_suffix(".toml.bak")):
        try:
            raw = read_tables(backup)
        except (OSError, ValueError) as exc:
            log.error("Cannot read the backup %s: %s", backup, exc)
            continue
        if raw:
            yield backup, raw


@dataclass
class HostConfig:
    """Remote SSH host definition."""

    name: str
    hostname: str
    user: str
    port: int = 22
    identity: Optional[str] = None


@dataclass
class MountConfig:
    name: str
    remote: str
    local: str
    options: str = "cache=yes,compression=yes,ServerAliveInterval=15,ServerAliveCountMax=3,reconnect"
    identity: Optional[str] = None
    identity_passphrase: Optional[str] = None
    enabled: bool = True
    mount_tool: str = "sshfs"  # "sshfs" | "rclone"
    host_name: str = ""  # references HostConfig.name; empty = manual remote string
    path: str = ""  # path on the remote host (used with host_name)


@dataclass
class DaemonConfig:
    check_interval: int = 30
    remount_delay: int = 5
    max_retries: int = 3
    backoff_base: int = 60
    log_level: str = "INFO"
    log_file: Optional[str] = None
    json_logs: bool = False


def is_loopback(host: str) -> bool:
    """Return True if *host* is ``localhost`` or a loopback address."""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.lower() == "localhost"


@dataclass
class ApiConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    api_key: Optional[str] = None
    allowed_hosts: list[str] = field(default_factory=list)
    """Extra DNS names under which browsers and clients reach the daemon."""
    ssl_certfile: Optional[str] = None
    ssl_keyfile: Optional[str] = None


@dataclass
class NotificationsConfig:
    """Webhook notification settings.

    ``webhook_url`` accepts any HTTP POST endpoint (Slack incoming webhook,
    Discord webhook, ntfy.sh topic URL, etc.).  The payload is a JSON object
    with keys: ``event``, ``mount``, ``error``, ``timestamp``.
    """

    webhook_url: Optional[str] = None
    on_failure: bool = True
    on_recovery: bool = True
    on_backoff: bool = False


@dataclass
class SyncConfig:
    name: str
    source: str
    target: str
    interval: int = 3600
    options: str = "-az --delete --stats"
    identity: Optional[str] = None
    enabled: bool = True
    sync_tool: str = "rsync"  # "rsync" | "lsyncd"
    targets: list[str] = field(default_factory=list)  # additional targets to sync to
    source_host: str = ""  # references HostConfig.name for source; empty = manual
    source_path: str = ""  # path on source host (used with source_host)
    target_host: str = ""  # references HostConfig.name for target; empty = manual
    target_path: str = ""  # path on target host (used with target_host)


@dataclass
class AppConfig:
    daemon: DaemonConfig = field(default_factory=DaemonConfig)
    api: ApiConfig = field(default_factory=ApiConfig)
    notifications: NotificationsConfig = field(default_factory=NotificationsConfig)
    hosts: list[HostConfig] = field(default_factory=list)
    mounts: list[MountConfig] = field(default_factory=list)
    syncs: list[SyncConfig] = field(default_factory=list)
    _path: Optional[Path] = field(default=None, repr=False, compare=False)

    def save(self, *, last_mount_deleted: bool = False, backup: bool = True) -> None:
        """Write the current config back to disk as TOML.

        A config without mounts replaces a file that has mounts only when *last_mount_deleted* is set.
        With *backup*, the old file is kept as config.bak.
        """
        import traceback as _tb

        # Guard against wiping mounts: refuse to save 0 mounts if disk has mounts
        if not self.mounts and not last_mount_deleted:
            path = self._path
            if path is None:
                for candidate in CONFIG_SEARCH_PATHS:
                    if candidate.exists():
                        path = candidate
                        break
            if path and path.exists():
                try:
                    with open(path, "rb") as _fh:
                        _raw = tomllib.load(_fh)
                    if _raw.get("mount"):
                        log.error(
                            "save() called with 0 mounts but on-disk config at %s has %d mount(s) — refusing to overwrite! Stack:\n%s",
                            path, len(_raw["mount"]), "".join(_tb.format_stack()),
                        )
                        return
                except Exception as e:
                    log.warning("Could not check on-disk config during save guard: %s", e)
            log.warning(
                "save() called with 0 mounts — stack:\n%s",
                "".join(_tb.format_stack()),
            )
        path = self._path
        if path is None:
            for candidate in CONFIG_SEARCH_PATHS:
                if candidate.exists():
                    path = candidate
                    break
        if path is None:
            path = CONFIG_DIR / "config.toml"

        path.parent.mkdir(parents=True, exist_ok=True)

        lines: list[str] = []
        lines.append("[daemon]")
        lines.append(f"check_interval = {self.daemon.check_interval}")
        lines.append(f"remount_delay = {self.daemon.remount_delay}")
        lines.append(f"max_retries = {self.daemon.max_retries}")
        lines.append(f"backoff_base = {self.daemon.backoff_base}")
        lines.append(f'log_level = "{self.daemon.log_level}"')
        if self.daemon.log_file:
            lines.append(f'log_file = "{self.daemon.log_file}"')
        lines.append(f"json_logs = {'true' if self.daemon.json_logs else 'false'}")
        lines.append("")
        lines.append("[api]")
        lines.append(f'host = "{self.api.host}"')
        lines.append(f"port = {self.api.port}")
        if self.api.api_key:
            lines.append(f'api_key = "{self.api.api_key}"')
        if self.api.allowed_hosts:
            hosts_str = ", ".join(f'"{h}"' for h in self.api.allowed_hosts)
            lines.append(f"allowed_hosts = [{hosts_str}]")
        if self.api.ssl_certfile:
            lines.append(f'ssl_certfile = "{self.api.ssl_certfile}"')
        if self.api.ssl_keyfile:
            lines.append(f'ssl_keyfile = "{self.api.ssl_keyfile}"')
        lines.append("")
        lines.append("[notifications]")
        if self.notifications.webhook_url:
            lines.append(f'webhook_url = "{self.notifications.webhook_url}"')
        lines.append(f"on_failure = {'true' if self.notifications.on_failure else 'false'}")
        lines.append(f"on_recovery = {'true' if self.notifications.on_recovery else 'false'}")
        lines.append(f"on_backoff = {'true' if self.notifications.on_backoff else 'false'}")
        lines.append("")
        for h in self.hosts:
            lines.append("[[host]]")
            lines.append(f'name = "{h.name}"')
            lines.append(f'hostname = "{h.hostname}"')
            lines.append(f'user = "{h.user}"')
            if h.port != 22:
                lines.append(f"port = {h.port}")
            if h.identity:
                lines.append(f'identity = "{h.identity}"')
            lines.append("")
        for m in self.mounts:
            lines.append("[[mount]]")
            lines.append(f'name = "{m.name}"')
            if m.host_name:
                lines.append(f'host_name = "{m.host_name}"')
                lines.append(f'path = "{m.path}"')
            lines.append(f'remote = "{m.remote}"')
            lines.append(f'local = "{m.local}"')
            lines.append(f'options = "{m.options}"')
            if m.identity:
                lines.append(f'identity = "{m.identity}"')
            if m.identity_passphrase:
                lines.append(f'identity_passphrase = "{m.identity_passphrase}"')
            lines.append(f"enabled = {'true' if m.enabled else 'false'}")
            if m.mount_tool != "sshfs":
                lines.append(f'mount_tool = "{m.mount_tool}"')
            lines.append("")

        for s in self.syncs:
            lines.append("[[sync]]")
            lines.append(f'name = "{s.name}"')
            if s.source_host:
                lines.append(f'source_host = "{s.source_host}"')
                lines.append(f'source_path = "{s.source_path}"')
            if s.target_host:
                lines.append(f'target_host = "{s.target_host}"')
                lines.append(f'target_path = "{s.target_path}"')
            lines.append(f'source = "{s.source}"')
            lines.append(f'target = "{s.target}"')
            lines.append(f"interval = {s.interval}")
            lines.append(f'options = "{s.options}"')
            if s.identity:
                lines.append(f'identity = "{s.identity}"')
            lines.append(f"enabled = {'true' if s.enabled else 'false'}")
            if s.sync_tool != "rsync":
                lines.append(f'sync_tool = "{s.sync_tool}"')
            if s.targets:
                targets_str = ', '.join(f'"{t}"' for t in s.targets)
                lines.append(f"targets = [{targets_str}]")
            lines.append("")

        content = "\n".join(lines)
        # Atomic write: write to a sibling temp file then os.replace() so a
        # mid-write SIGKILL never leaves a truncated/empty config.toml.
        import os as _os
        import tempfile as _tempfile
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = _tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".tmp")
        try:
            _os.write(fd, content.encode())
            _os.fsync(fd)
            _os.close(fd)
            # Keep one backup of the previous config before replacing
            if backup and path.exists():
                # mkstemp creates the file with mode 0600: the backup holds the same secrets
                bak_fd, bak_tmp = _tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".tmp")
                with _os.fdopen(bak_fd, "wb") as bak_fh:
                    bak_fh.write(path.read_bytes())
                _os.replace(bak_tmp, path.with_suffix(".bak"))
            _os.replace(tmp, path)
        except Exception:
            try:
                _os.close(fd)
            except OSError:
                pass
            try:
                _os.unlink(tmp)
            except OSError:
                pass
            raise
        log.info("Config saved to %s", path)

    def validate(self) -> list[str]:
        """Return a list of validation error strings (empty = valid).

        Checks for duplicate names, unknown tool values, and missing required
        fields. Does not raise — callers decide how to handle errors.
        """
        errors: list[str] = []
        _valid_mount_tools = {"sshfs", "rclone"}
        _valid_sync_tools = {"rsync", "lsyncd", "rclone"}

        mount_names: set[str] = set()
        for m in self.mounts:
            if not m.name:
                errors.append("Mount has empty name")
            elif m.name in mount_names:
                errors.append(f"Duplicate mount name: '{m.name}'")
            else:
                mount_names.add(m.name)
            if not m.remote:
                errors.append(f"Mount '{m.name}': remote is required")
            if not m.local:
                errors.append(f"Mount '{m.name}': local is required")
            if m.mount_tool not in _valid_mount_tools:
                errors.append(f"Mount '{m.name}': unknown mount_tool '{m.mount_tool}' (valid: {sorted(_valid_mount_tools)})")

        sync_names: set[str] = set()
        for s in self.syncs:
            if not s.name:
                errors.append("Sync job has empty name")
            elif s.name in sync_names:
                errors.append(f"Duplicate sync name: '{s.name}'")
            else:
                sync_names.add(s.name)
            if not s.source:
                errors.append(f"Sync '{s.name}': source is required")
            if not s.target:
                errors.append(f"Sync '{s.name}': target is required")
            if s.sync_tool not in _valid_sync_tools:
                errors.append(f"Sync '{s.name}': unknown sync_tool '{s.sync_tool}' (valid: {sorted(_valid_sync_tools)})")
            if s.interval < 1:
                errors.append(f"Sync '{s.name}': interval must be >= 1 second")

        return errors

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "AppConfig":
        """Load config from *path* or the first existing search path.

        A missing or empty file is restored from its backup. A file with any table is what
        the user wants, so nothing is added to it.
        """
        if path is None:
            path = find_file()

        raw = read_tables(path)
        if not raw:
            restored = cls._restore(path)
            if restored:
                return restored
            if not path.exists():
                log.warning("No config file found; using defaults with no mounts.")
                return cls()

        log.info("Loading config from %s", path)
        if raw and not raw.get("mount"):
            for backup, old in _read_backups(path):
                if old.get("mount"):
                    log.warning("Config at %s has no mounts. Its backup %s holds %d.", path, backup, len(old["mount"]))
                    break
        config = cls._from_tables(raw)
        config._path = path
        return config

    @classmethod
    def _from_tables(cls, raw: dict[str, Any]) -> "AppConfig":
        """Build the config from the tables of a file. Raises TypeError for an unknown field."""
        # Auto-migrate old format (free-text remote) to structured hosts
        hosts, mounts, syncs = cls._migrate_to_hosts(
            [HostConfig(**h) for h in raw.get("host", [])],
            [MountConfig(**m) for m in raw.get("mount", [])],
            [SyncConfig(**s) for s in raw.get("sync", [])],
        )
        return cls(
            daemon=DaemonConfig(**raw.get("daemon", {})),
            api=ApiConfig(**raw.get("api", {})),
            notifications=NotificationsConfig(**raw.get("notifications", {})),
            hosts=hosts,
            mounts=mounts,
            syncs=syncs,
        )

    @classmethod
    def _restore(cls, path: Path) -> Optional["AppConfig"]:
        """Write the first valid backup of *path* to *path*, with all sync jobs disabled.

        A sync can delete files at its target, so a person must enable a restored job.
        """
        for backup, raw in _read_backups(path):
            try:
                config = cls._from_tables(raw)
            except TypeError as exc:
                log.error("Cannot restore %s: %s", backup, exc)
                continue
            errors = config.validate()
            if errors:
                log.error("Cannot restore %s: %s", backup, "; ".join(errors))
                continue
            for sync in config.syncs:
                sync.enabled = False
            log.warning("Config at %s is missing or empty. Restored it from %s:", path, backup)
            log.warning("  API: %s:%d, %s", config.api.host, config.api.port, "with a key" if config.api.api_key else "no key")
            for host in config.hosts:
                log.warning("  host '%s'", host.name)
            for mount in config.mounts:
                log.warning("  mount '%s' (%s)", mount.name, "enabled" if mount.enabled else "disabled")
            for sync in config.syncs:
                log.warning("  sync '%s': disabled, enable it when you want it to run", sync.name)
            config._path = path
            try:
                config.save(backup=False)
            except OSError as exc:
                log.warning("Cannot write the restored config to %s: %s", path, exc)
            return config
        return None

    @classmethod
    def _migrate_to_hosts(
        cls,
        hosts: list[HostConfig],
        mounts: list[MountConfig],
        syncs: list[SyncConfig],
    ) -> tuple[list[HostConfig], list[MountConfig], list[SyncConfig]]:
        """Migrate old free-text remote format to structured host references.

        For any mount/sync that has a free-text remote/source/target but no host_name,
        parse the remote string, create or reuse a HostConfig, and update the mount/sync
        to reference it. This allows old configs to transparently upgrade.

        Returns: (updated_hosts, updated_mounts, updated_syncs)
        """
        host_map: dict[str, HostConfig] = {h.name: h for h in hosts}
        migrated_mounts: list[MountConfig] = []
        migrated_syncs: list[SyncConfig] = []

        # Migrate mounts
        for m in mounts:
            if not m.host_name and m.remote:
                # Parse remote string: user@host:/path or /path
                host_name, path = cls._parse_remote(m.remote)
                if host_name:
                    # Extract user and hostname
                    if "@" in host_name:
                        user, hostname = host_name.rsplit("@", 1)
                    else:
                        user = "root"
                        hostname = host_name
                    # Create or reuse host
                    host_key = f"{user}@{hostname}"
                    if host_key not in host_map:
                        new_host = HostConfig(
                            name=hostname,  # use hostname as the host name
                            hostname=hostname,
                            user=user,
                            identity=m.identity,  # inherit mount's identity if set
                        )
                        host_map[host_key] = new_host
                        log.info("Auto-migrated mount '%s': created host '%s'", m.name, host_key)
                    # Update mount to reference the host
                    m.host_name = host_map[host_key].name
                    m.path = path
            migrated_mounts.append(m)

        # Migrate syncs
        for s in syncs:
            migrated = False
            # Migrate source
            if not s.source_host and s.source:
                host_name, path = cls._parse_remote(s.source)
                if host_name:
                    if "@" in host_name:
                        user, hostname = host_name.rsplit("@", 1)
                    else:
                        user = "root"
                        hostname = host_name
                    host_key = f"{user}@{hostname}"
                    if host_key not in host_map:
                        new_host = HostConfig(
                            name=hostname,
                            hostname=hostname,
                            user=user,
                            identity=s.identity,
                        )
                        host_map[host_key] = new_host
                        log.info("Auto-migrated sync '%s' source: created host '%s'", s.name, host_key)
                    s.source_host = host_map[host_key].name
                    s.source_path = path
                    migrated = True
            # Migrate target
            if not s.target_host and s.target:
                host_name, path = cls._parse_remote(s.target)
                if host_name:
                    if "@" in host_name:
                        user, hostname = host_name.rsplit("@", 1)
                    else:
                        user = "root"
                        hostname = host_name
                    host_key = f"{user}@{hostname}"
                    if host_key not in host_map:
                        new_host = HostConfig(
                            name=hostname,
                            hostname=hostname,
                            user=user,
                            identity=s.identity,
                        )
                        host_map[host_key] = new_host
                        log.info("Auto-migrated sync '%s' target: created host '%s'", s.name, host_key)
                    s.target_host = host_map[host_key].name
                    s.target_path = path
                    migrated = True
            migrated_syncs.append(s)

        return list(host_map.values()), migrated_mounts, migrated_syncs

    @staticmethod
    def _parse_remote(remote: str) -> tuple[Optional[str], str]:
        """Parse a remote string into (host_part, path).

        Examples:
            "user@host:/media/data" -> ("user@host", "/media/data")
            "/local/path" -> (None, "/local/path")
            "user@host:relative/path" -> ("user@host", "relative/path")
        """
        if ":" in remote:
            parts = remote.split(":", 1)
            return parts[0] if parts[0] else None, parts[1]
        # Local path (no colon)
        return None, remote
