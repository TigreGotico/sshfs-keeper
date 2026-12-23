# HTTP API
<!-- agent-hint
covers: each HTTP route, what it does and whether it needs the API key
source: sshfs_keeper/api.py, sshfs_keeper/access.py, sshfs_keeper/metrics.py
generated: no
verify: HOME=$(mktemp -d) python3 -W ignore -c 'import re,sys,json;from sshfs_keeper import api,access,monitor as MO,sync as SY,transfer as TR;from sshfs_keeper.config import AppConfig as A,MountConfig as MC,SyncConfig as SC;from starlette.testclient import TestClient as T;t=open("docs/api.md").read().split("--"+">",1)[1];o,k=t.split("\n## Routes that need the key");P=lambda s:set(re.findall("^\\| `([A-Z]+)` \\| `([^`?]+)",s,re.M));R=[x for x in api.app.routes if getattr(x,"methods",None)];r={(m,x.path) for x in R for m in x.methods if m!="HEAD" and "/fragments/" not in x.path};c=A(mounts=[MC("nas","h:/x","/x")]);c.api.api_key="k";mo=MO.Monitor(c);st=mo.states["nas"];sy=SY.SyncManager({"s":SY.SyncState(config=SC("s","/a","/b"))});api.setup(mo,c,sy);cu=re.findall("^curl (.*)$",t,re.M);H=[dict([(re.search("-H \"([\\w-]+): [$]KEY\"",u)[1],"k")]) for u in cu];U=[("POST" if "-X POST" in u else "GET",re.search("8765(/\\S*)",u)[1]) for u in cu];b1=len(cu)!=2 or any(not any(m in x.methods and x.path_regex.match(p) for x in R) for m,p in U);q=T(api.app,base_url="http://localhost");v=q.get(U[0][1],headers=H[0]);b2=v.status_code!=200 or v.text+"\n" not in t or H[0]!=H[1] or q.get("/api/version").status_code!=401;n=re.findall("^\\| `(\\w+Payload)` \\| (.*?) \\| (.*?) \\|$",t,re.M);W=lambda s:set(re.findall("`(\\w+)`",s));f=[getattr(api,m).model_fields for m,_,_ in n];b3=len(n)!=6 or any((W(a),W(b))!=({x for x in f[i] if f[i][x].is_required()},{x for x in f[i] if not f[i][x].is_required()}) for i,(_,a,b) in enumerate(n));sv={a:W(b) for a,b in re.findall("^\\| (Mount|Sync job|Transfer) \\| ((?:`\\w+`(?:, )?)+) \\|$",t,re.M)};b4=sv!={"Mount":{x.value for x in MO.MountStatus},"Sync job":{x.value for x in SY.SyncStatus},"Transfer":{x.value for x in TR.TransferStatus}};sd=sy.states["s"];TG=lambda:(q.post("/api/syncs/s/trigger",headers={"X-API-Key":"k"}).status_code,sy._start_due_jobs(),len(sy._jobs._tasks))[::2];sd.config.enabled=False;sd._next_run=9e9;t1=TG();n1=sd._next_run;sd.config.enabled=True;sy._jobs._tasks[id(sd)]=1;t2=TG();b7=(t1,n1,t2)!=((200,0),0,(200,1)) or "no effect on a job that is running. A disabled job does not run" not in t;sd._next_run=0;E=[];mo.add_event_listener(E.append);st.status=MO.MountStatus.HEALTHY;mo._emit("mount_healthy",st);ev=re.search("event: (\\w+)\ndata: (.*)",t);dd=json.loads(ev[2]);b5=ev[1]!=dd["event"] or list(dd)!=list(E[0]) or any(dd[x]!=E[0][x] for x in ("event","mount","status"));st.status=MO.MountStatus.ERROR;K={"X-API-Key":"k"};ms=q.get("/api/status",headers=K).json();ss=q.get("/api/syncs",headers=K).json();F=lambda o:{x for a,b in re.findall("^\\| "+o+" \\| ((?:`\\w+`(?:, )?)+) \\| [^`\\n].*\\|$",t,re.M) for x in W(a)};cf=lambda C:set(C.__dataclass_fields__);fm=set(re.findall("`(\\w+)`"," ".join(re.findall("^\\| Mount \\| (`[^|]*) \\| [A-Z`].*[.] \\|$",t,re.M))));fs=set(re.findall("`(\\w+)`"," ".join(re.findall("^\\| Sync job \\| (`[^|]*) \\| [A-Z`].*[.] \\|$",t,re.M))));b6=set(ms)!={"mounts","timestamp"} or set(ss)!={"syncs"} or fm!=set(ms["mounts"][0])-cf(MC) or fs!=set(ss["syncs"][0])-cf(SC);B=[P(o)|P(k)!=r,{p for _,p in P(o)}!=access.OPEN_PATHS,b1,b2,b3,b4,b5,b6,b7];sys.exit(repr(B) if any(B) else 0)'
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
| `GET` | `/api/status` | [State](#state-of-mounts-and-jobs) of each mount. |
| `GET` | `/api/events` | [Server-sent events](#events) for mount changes. |
| `GET` | `/api/syncs` | [State](#state-of-mounts-and-jobs) of each sync job. |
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
| `DELETE` | `/api/mounts/{name}` | Remove a mount. It stays mounted. |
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
| `POST` | `/api/syncs/{name}/trigger` | Make a job due. It starts in 5 seconds, or after a job that uses the same files. It has no effect on a job that is running. A disabled job does not run: it stays due until you enable it. |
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
| Sync job | `idle`, `running`, `ok`, `failed` |
| Transfer | `pending`, `running`, `done`, `failed`, `cancelled`, `interrupted` |

A disabled sync job keeps its last status. Read `enabled`.

## State of mounts and jobs

`/api/status` returns `{"mounts": [...], "timestamp": ...}`, and `/api/syncs` returns `{"syncs": [...]}`.
Each object holds its configuration and these fields. Times are Unix timestamps in seconds.

| Object | Field | Content |
| :--- | :--- | :--- |
| Mount | `status` | See [status values](#status-values). |
| Mount | `last_check`, `last_mounted` | Time of the last check and of the last mount. |
| Mount | `last_error` | The reason of the last failure, or `null`. |
| Mount | `retry_count`, `mount_count` | Failures in a row, and mounts since the start. |
| Mount | `backoff_remaining` | Seconds until the next attempt. |
| Mount | `mount_duration_seconds` | Duration of the last mount. |
| Mount | `usage` | `total_gb`, `used_gb`, `free_gb` and `percent_used`. It is `null` for a mount that is not healthy or does not answer. The dashboard shows it as a bar. |
| Sync job | `status` | See [status values](#status-values). |
| Sync job | `waiting` | `true` while the job is due and waits for [a job that uses the same files](configuration.md#jobs-that-use-the-same-files). |
| Sync job | `next_run_in` | Seconds until the next run. It is `null` for a disabled job. |
| Sync job | `last_run`, `last_duration`, `started_at` | Start and duration of the last run, and the start of the run in progress. |
| Sync job | `last_error` | How many targets failed, or `null`. The log of the job has the output. |
| Sync job | `run_count`, `fail_count` | Runs since the start, and failures in a row. |
| Sync job | `bytes_sent`, `files_transferred` | Result of the last run. |
| Sync job | `last_progress`, `progress_pct` | Last progress line, and its percentage. |

## Errors

An error returns `{"detail": ...}`.

| Status | Reason |
| :--- | :--- |
| 400 | The key file or the transfer protocol is not valid. |
| 401 | The key is missing or wrong. |
| 403 | The `Host` or the `Origin` is not accepted, or the daemon user cannot read the directory. |
| 404 | No object has that name, or the path does not exist. |
| 409 | The name exists already, or a mount or a job still uses the host. |
| 422 | The body has a missing or wrong field. |

A `PUT` on a mount or a job that answers 409 still changes the other fields. See [issue #9](https://github.com/TigreGotico/sshfs-keeper/issues/9).
A browse of a directory on a mount that does not answer blocks the daemon until the mount answers. See [issue #13](https://github.com/TigreGotico/sshfs-keeper/issues/13).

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
