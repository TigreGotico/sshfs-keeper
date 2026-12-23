# HTTP API
<!-- agent-hint
covers: each HTTP route, what it does and whether it needs the API key
source: sshfs_keeper/api.py, sshfs_keeper/access.py, sshfs_keeper/metrics.py
generated: no
verify: HOME=$(mktemp -d) python3 -W ignore -c 'import re,sys;from sshfs_keeper import api,access;from sshfs_keeper.config import AppConfig as A;from sshfs_keeper.monitor import Monitor;from starlette.testclient import TestClient as T;t=open("docs/api.md").read();o,k=t.split("\n## Routes that need the key");P=lambda s:set(re.findall("^\| `([A-Z]+)` \| `([^`?]+)",s,re.M));r={(m,x.path) for x in api.app.routes for m in getattr(x,"methods",None) or [] if m!="HEAD" and "/fragments/" not in x.path};c=A();api.setup(Monitor(c),c);v=T(api.app,base_url="http://localhost").get("/api/version").text;n=re.findall("^\| `(\w+)` \| (.*?) \| (.*?) \|$",t.split("\n## Request bodies")[1],re.M);W=lambda s:set(re.findall("`(\w+)`",s));q=[getattr(api,m).model_fields for m,_,_ in n];sys.exit(P(o)|P(k)!=r or {p for _,p in P(o)}!=access.OPEN_PATHS or v+"\n" not in t or len(n)!=6 or any((W(a),W(b))!=({f for f in q[i] if q[i][f].is_required()},{f for f in q[i] if not q[i][f].is_required()}) for i,(_,a,b) in enumerate(n)))'
see: security.md
-->

The daemon serves the dashboard, a JSON API and metrics on one port. The default address is `http://127.0.0.1:8765`.

## Example

```bash
curl -s -H "X-API-Key: $KEY" http://127.0.0.1:8765/api/version
curl -s -X POST -H "X-API-Key: $KEY" http://127.0.0.1:8765/api/mounts/nas/remount
```

With no `api_key` in the file, the header is not necessary. The first command prints:

```text
{"version":"0.1.0"}
```

## Authentication

With `api_key` set, each route under `/api/` and `/fragments/` needs the key in the `X-API-Key` header.
A missing or wrong key gives status 401. With no `api_key`, all routes are open.

The dashboard at `/` asks for the key. It keeps the key in the session storage of the browser tab,
and sends it with each request.

> **Warning.** Access to the API equals command access as the user that runs the daemon.
> Give the key only to people who may use that account.

## Host and origin checks

The daemon also checks two headers. A value that it does not accept gives status 403.

- **`Host`**, only when no key is set. An IP address, `localhost` and each name in `allowed_hosts` are accepted.
  When the daemon listens on a network address, it also accepts names without a dot, the name of the machine,
  and names that end in `.local`, `.lan`, `.internal` or `.home.arpa`.
- **`Origin`**, on `POST`, `PUT`, `PATCH` and `DELETE`. The value must be the address of the daemon, or a name in `allowed_hosts`.
  A client that sends no `Origin`, such as `curl`, passes this check.

For a reverse proxy, put its DNS name in [`allowed_hosts`](configuration.md#api).

## Open routes

These routes answer without the key.

| Method | Path | Returns |
| :--- | :--- | :--- |
| `GET` | `/` | The dashboard. Without the key, status 401 and a page that asks for it. |
| `GET` | `/health` | 200, or 503 with the names of the enabled mounts that are not healthy and not mounting. |
| `GET` | `/metrics` | Prometheus text. |
| `GET` | `/docs` | The route schema as a web page. |
| `GET` | `/docs/oauth2-redirect` | A helper page of `/docs`. |
| `GET` | `/redoc` | The route schema as a web page. |
| `GET` | `/openapi.json` | The route schema. |

## Routes that need the key

| Method | Path | Effect |
| :--- | :--- | :--- |
| `GET` | `/api/version` | Version. |
| `GET` | `/api/status` | State of each mount. |
| `GET` | `/api/events` | [Server-sent events](#events) for mount changes. |
| `GET` | `/api/syncs` | State of each sync job. |
| `GET` | `/api/syncs/{name}/log` | Last 50 output lines of a job. |
| `GET` | `/api/transfers` | One-time transfers. |
| `GET` | `/api/transfers/{tid}/log` | Last 200 output lines of a transfer. |
| `GET` | `/api/hosts` | Hosts, with the key file paths. |
| `GET` | `/api/hosts/{name}/browse?path=` | A directory on a remote host, over SSH. After 30 seconds, status 504. |
| `GET` | `/api/browse?path=` | A directory on the daemon machine. |
| `GET` | `/api/keys` | Names of the stored keys. |
| `GET` | `/api/notifications` | Webhook URL and flags. |
| `GET` | `/api/logs?lines=` | Recent daemon log lines: 200 by default, 500 at most. |
| `POST` | `/api/mounts` | Add a mount. |
| `PUT` | `/api/mounts/{name}` | Change or rename a mount. |
| `DELETE` | `/api/mounts/{name}` | Remove a mount. It stays mounted. See [the last mount](configuration.md#file-location). |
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

The paths under `/fragments/` return HTML parts for the dashboard. They need the key too.

## Request bodies

The body is a JSON object. `POST /api/keys` takes a form instead.

| Model | Required fields | Optional fields |
| :--- | :--- | :--- |
| `MountPayload` | `name`, `local` | `remote`, `host_name`, `path`, `options`, `identity`, `enabled`, `mount_tool` |
| `SyncPayload` | `name` | `source`, `target`, `source_host`, `source_path`, `target_host`, `target_path`, `interval`, `options`, `identity`, `enabled`, `sync_tool` |
| `HostPayload` | `name`, `hostname`, `user` | `port`, `identity` |
| `TransferPayload` | `protocol` | `source`, `dest`, `source_host`, `source_path`, `dest_host`, `dest_path`, `move`, `identity`, `options` |
| `DaemonSettingsPayload` | none | `check_interval`, `remount_delay`, `max_retries`, `backoff_base`, `log_level`, `json_logs` |
| `NotificationsPayload` | none | `webhook_url`, `on_failure`, `on_recovery`, `on_backoff` |

[Configuration](configuration.md) gives the meaning and the default of each field.
A mount needs `remote`, or `host_name` with `path`. A sync job and a transfer take a host in the same way for each side.
A `PUT` on a mount, a job, a host or the notifications sets each field of its row.
An optional field that you leave out goes back to its default. `PUT /api/settings` changes only the fields that you send.

## Status values

| Object | Values of `status` |
| :--- | :--- |
| Mount | `healthy`, `unmounted`, `stale`, `mounting`, `disabled`, `error` |
| Sync job | `idle`, `running`, `ok`, `failed`, `disabled` |
| Transfer | `pending`, `running`, `done`, `failed`, `cancelled`, `interrupted` |

## Events

`/api/events` sends each mount change two times: as `mount_healthy` or `mount_error`, and as `mount_update_<name>`,
with the mount name percent-encoded. The `data` line holds `event`, `mount`, `status` and `timestamp`:

```text
event: mount_healthy
data: {"event": "mount_healthy", "mount": "nas", "status": "healthy", "timestamp": 1711234567.1}
```

After 30 seconds without an event, the stream sends the comment `: keepalive`.

## Transfers

The daemon keeps the last 50 transfers in `~/.config/sshfs-keeper/transfers.json`.
With `move`, rsync and rclone remove the source files. `scp` ignores `move` and copies.
The `rclone` protocol takes rclone remotes. It does not change `user@host:/path` to an SFTP remote.
`scp` runs with `-s`, the SFTP protocol. This needs an OpenSSH client that has the option (8.7 or later).

When the daemon stops, it stops the active transfers and gives them the status `interrupted`.
`resume` runs a transfer again after its earlier run has ended.

## Metrics

Each metric has a `name` label. Mounts: `sshfs_keeper_mount_healthy`, `_count`, `_retry_count`, `_duration_seconds`.
Sync jobs: `sshfs_keeper_sync_run_count`, `_fail_count`, `_bytes_sent`, `_last_duration_seconds`.

---
[← Prev](cli.md) · [Home](index.md) · [Next →](security.md)
