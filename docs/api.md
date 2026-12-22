# HTTP API
<!-- agent-hint
covers: each HTTP route, what it does and whether it needs the API key
source: sshfs_keeper/api.py, sshfs_keeper/metrics.py
generated: no
verify: python3 -c 'import re,sys;from sshfs_keeper.api import app;r={(m,x.path) for x in app.routes for m in getattr(x,"methods",[])};d=re.findall("^\| `(GET|POST|PUT|PATCH|DELETE)` \| `([^`?]+)",open("docs/api.md").read(),re.M);sys.exit(not d or any(x not in r for x in d))'
see: security.md
-->

The daemon serves the dashboard, a JSON API and metrics on one port. FastAPI also serves its route schema at `/docs`.

## Example

```bash
curl -s http://127.0.0.1:8765/api/version
curl -s -X POST -H "X-API-Key: $KEY" http://127.0.0.1:8765/api/mounts/nas/remount
```

With the daemon of the quickstart, the first command prints:

```text
{"version":"0.1.0"}
```

## Routes without a key

| Method | Path | Returns |
| :--- | :--- | :--- |
| `GET` | `/` | The dashboard. |
| `GET` | `/health` | 200, or 503 with the names of the enabled mounts that are not healthy and not mounting. |
| `GET` | `/metrics` | Prometheus text. |
| `GET` | `/api/version` | Version. |
| `GET` | `/api/status` | State of each mount. |
| `GET` | `/api/events` | Server-sent events for mount changes. |
| `GET` | `/api/syncs` | State of each sync job. |
| `GET` | `/api/syncs/{name}/log` | Last 50 output lines of a job. |
| `GET` | `/api/transfers` | One-time transfers. |
| `GET` | `/api/transfers/{tid}/log` | Output of a transfer. |
| `GET` | `/api/hosts` | Hosts, with the key file paths. |
| `GET` | `/api/hosts/{name}/browse` | A directory on a remote host, over SSH. |
| `GET` | `/api/browse` | A directory on the daemon machine. |
| `GET` | `/api/keys` | Names of the stored keys. |
| `GET` | `/api/notifications` | Webhook URL and flags. |
| `GET` | `/api/logs` | Recent daemon log lines. |

The paths under `/fragments/` return HTML parts for the dashboard.

## Routes that need the key

Send the key in the `X-API-Key` header. With no `api_key` in the file, these routes are open.

| Method | Path | Effect |
| :--- | :--- | :--- |
| `POST` | `/api/mounts` | Add a mount. |
| `PUT` | `/api/mounts/{name}` | Change or rename a mount. |
| `DELETE` | `/api/mounts/{name}` | Remove a mount from the file. It stays mounted. |
| `POST` | `/api/mounts/{name}/remount` | Mount again and reset the backoff. |
| `POST` | `/api/mounts/{name}/unmount` | Force an unmount. |
| `POST` | `/api/mounts/{name}/enable` | Enable. |
| `POST` | `/api/mounts/{name}/disable` | Disable. |
| `PATCH` | `/api/mounts/{name}/backend` | Change between sshfs and rclone. |
| `PUT` | `/api/settings` | Change `[daemon]` fields. |
| `PUT` | `/api/notifications` | Change the webhook settings. |
| `POST` | `/api/keys` | Store a private key (form field `file`), mode 600. |
| `DELETE` | `/api/keys/{name}` | Delete a key. |
| `POST` | `/api/hosts` | Add a host. |
| `PUT` | `/api/hosts/{name}` | Change or rename a host. |
| `DELETE` | `/api/hosts/{name}` | Delete a host that nothing uses. |
| `POST` | `/api/syncs` | Add a sync job. |
| `PUT` | `/api/syncs/{name}` | Change or rename a job. |
| `DELETE` | `/api/syncs/{name}` | Remove a job. |
| `POST` | `/api/syncs/{name}/trigger` | Run a job at the next cycle of the scheduler. |
| `POST` | `/api/syncs/{name}/enable` | Enable a job. |
| `POST` | `/api/syncs/{name}/disable` | Disable a job. |
| `POST` | `/api/transfers` | Start a transfer. `protocol` is `rsync_ssh`, `scp`, `rclone` or `local`. |
| `DELETE` | `/api/transfers/{tid}` | Cancel a transfer. |
| `POST` | `/api/transfers/{tid}/resume` | Run an interrupted, failed or cancelled transfer again. |

## Transfers

The daemon keeps the last 50 transfers in `~/.config/sshfs-keeper/transfers.json`.
With `move`, rsync and rclone remove the source files. `scp` ignores `move` and copies.
The `rclone` protocol takes rclone remotes. It does not change `user@host:/path` to an SFTP remote.

## Metrics

Each metric has a `name` label. Mounts: `sshfs_keeper_mount_healthy`, `_count`, `_retry_count`, `_duration_seconds`.
Sync jobs: `sshfs_keeper_sync_run_count`, `_fail_count`, `_bytes_sent`, `_last_duration_seconds`.

---
[← Prev](cli.md) · [Home](index.md) · [Next →](security.md)
