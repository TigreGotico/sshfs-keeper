# Configuration
<!-- agent-hint
covers: each table and field of config.toml, with its default
source: sshfs_keeper/config.py, sshfs_keeper/mount.py, sshfs_keeper/sync.py, sshfs_keeper/notify.py
generated: no
verify: HOME=$(mktemp -d) python3 -W ignore -c 'import re,sys,tempfile,pathlib;from sshfs_keeper import config as C;t=open("docs/configuration.md").read().split("--"+">",1)[1];b=re.findall("```toml\n(.*?)```",t,re.S);d=pathlib.Path(tempfile.mkdtemp());fs=[d/f"{i}.toml" for i in range(len(b))];[f.write_text(x) for f,x in zip(fs,b)];M={"[daemon]":C.DaemonConfig,"[api]":C.ApiConfig,"[notifications]":C.NotificationsConfig,"[[mount]]":C.MountConfig,"[[sync]]":C.SyncConfig};N={"required":C.field().default,"none":None,"true":True,"false":False,"`[]`":C.field().default};V=lambda s:N[s.strip("`") if s!="`[]`" else s] if (s.strip("`") in N or s in N) else int(s.strip("`")) if s.strip("`").isdigit() else s.strip("`").strip(chr(34));S={h:re.findall("^\| (`.*?`) \| (.*?) \|",t.split("## "+h+"\n")[1].split("\n## ")[0],re.M) for h in M};R=[(M[h].__dataclass_fields__[n],v) for h in M for k,v in S[h] for n in re.findall("`(\w+)`",k)];bad=not b or any(C.AppConfig.load(f).validate() for f in fs);import json,asyncio,functools,logging,httpx;from sshfs_keeper import notify,mount,overlap as O,sync;LG=[];lh=logging.Handler();lh.emit=lambda r:LG.append(r.getMessage());logging.getLogger().addHandler(lh);J=[];httpx.AsyncClient=functools.partial(httpx.AsyncClient,transport=httpx.MockTransport(lambda r:(J.append(json.loads(r.content)),httpx.Response(200))[1]));asyncio.run(notify.send_webhook("http://x.example","failure","nas",f"sshfs timed out after {mount.MOUNT_TIMEOUT}s"));w=json.loads(re.findall("```json\n(.*?)```",t,re.S)[0]);bw=list(w)!=list(J[0]) or any(w[k]!=J[0][k] for k in ("event","mount","error"));X=re.findall("^\\| `(.*?)` \\| `(.*?)` \\| [*]*(yes|no)[*]* \\|$",t,re.M);bo=len(X)!=5 or any(O.overlap([O.location(a)],[O.location(b)])!=(y=="yes") for a,b,y in X);bl="`"+" ".join(sync._build_lsyncd_cmd(C.SyncConfig("x","/a","/b"))[0][:-1])+"`" not in t;p=d/"r"/"config.toml";p.parent.mkdir();bak=p.with_suffix(".bak");bak.write_text(b[0]);r=C.AppConfig.load(p);br=[m.enabled for m in r.mounts]!=[True] or [s.enabled for s in r.syncs]!=[False];ln=any(f"{k} {chr(39)}{n}{chr(39)}" not in " ".join(LG) for k,n in [("host",r.hosts[0].name),("mount","nas"),("sync","backup")]) or "names each restored host, mount and sync job" not in t;p.write_text("# a comment\n");ln=ln or C.AppConfig.load(p).mounts==[] or "missing or has no table" not in t;p.write_text("[daemon]\n");br=br or C.AppConfig.load(p).mounts!=[];L=C.AppConfig.load(fs[0]);L.mounts=[];L.save();g1=bool(C.AppConfig.load(fs[0]).mounts);L.save(last_mount_deleted=True);g2=bool(C.AppConfig.load(fs[0]).mounts);Z=[bw,bo,bl,br,ln,not g1,g2,bad or len(R)<30 or any(f.default!=V(v) for f,v in R) or {n for k,v in S["[api]"] for n in re.findall("`(\w+)`",k)}!=set(C.ApiConfig.__dataclass_fields__)];sys.exit(repr(Z) if any(Z) else 0)'
see: cli.md
-->

The daemon reads one TOML file. This page lists each field.

## Example

```toml
[daemon]
check_interval = 30

[api]
host = "127.0.0.1"
api_key = "replace-with-a-long-random-string"

[notifications]
webhook_url = "https://ntfy.sh/my-topic"

[[mount]]
name = "nas"
remote = "user@nas.example:/media"
local = "/mnt/nas"

[[sync]]
name = "backup"
source = "/home/user/data/"
target = "user@nas.example:/backup/"
targets = ["user@second.example:/backup/"]
interval = 3600
```

## File location

1. The path that you give with `sshfs-keeper -c <path> start`.
2. Else `~/.config/sshfs-keeper/config.toml`.
3. Else `./config.toml`.

The dashboard and the API write the file.
A write goes to a temporary file first, then replaces the old file, and keeps the old one as `config.bak`.
Both files get mode 600. The written file does not keep your comments.
A value that holds a `"` or a `\` makes the written file unreadable. See [issue #7](https://github.com/TigreGotico/sshfs-keeper/issues/7).

Each write holds the whole configuration of the running daemon, so it replaces an edit that the daemon has not read.
After an edit by hand, run `sshfs-keeper reload`. While the daemon has no mounts and the file has some,
the daemon does not write the file. The delete of the last mount in the dashboard or the API is the exception.

### Errors at the start

These errors stop the daemon with status 1: a duplicate name, an unknown tool, an unknown field,
a missing or empty required field, or an `interval` below 1.

### Restore from the backup

When the file is missing or has no table at the start, the daemon restores the first valid backup next to it:
`config.bak`, then `config.toml.bak`. With no backup, it starts with the defaults and no mounts.

- The mounts, the hosts and the other settings come back as they were.
- **All sync jobs come back with `enabled = false`**, because a sync can delete files at its target. Look at each job, then enable it.
- The log names each restored host, mount and sync job.

A file with any table takes nothing from the backup. When it has no mounts and the backup has some, the log says so.
A reload never restores a backup.

## [daemon]

| Field | Default | Effect |
| :--- | :--- | :--- |
| `check_interval` | `30` | Seconds between two health checks. |
| `remount_delay` | `5` | Seconds to wait before a remount. |
| `max_retries` | `3` | Failures before the backoff starts. |
| `backoff_base` | `60` | Backoff in seconds: `backoff_base * 2^(failures - max_retries)`. |
| `log_level` | `"INFO"` | Python log level. |
| `log_file` | none | A log file. It rotates at 5 MB and keeps 3 old files. |
| `json_logs` | `false` | Write the logs as JSON lines. |

## [api]

| Field | Default | Effect |
| :--- | :--- | :--- |
| `host` | `"127.0.0.1"` | Listen address. For access from the network, set `"0.0.0.0"` and an `api_key`. |
| `port` | `8765` | Listen port. |
| `api_key` | none | Key for the dashboard, `/api/` and `/fragments/`. See [Authentication](api.md#authentication). |
| `allowed_hosts` | `[]` | More names that clients use for the daemon, such as the DNS name of a reverse proxy. See [Host and origin checks](api.md#host-and-origin-checks). |
| `ssl_certfile`, `ssl_keyfile` | none | TLS certificate and key. Set both. |

When the daemon cannot read a TLS file, it runs without a web server. See [issue #10](https://github.com/TigreGotico/sshfs-keeper/issues/10).

## [notifications]

| Field | Default | Effect |
| :--- | :--- | :--- |
| `webhook_url` | none | URL that gets a JSON `POST`. With no URL, the daemon sends nothing. |
| `on_failure` | `true` | Send when a mount attempt fails. |
| `on_recovery` | `true` | Send when a mount attempt succeeds. |
| `on_backoff` | `false` | Send when the backoff starts or grows. |

The body holds `event` (`failure`, `recovery` or `backoff`), `mount`, `error` and `timestamp`:

```json
{"event": "failure", "mount": "nas", "error": "sshfs timed out after 120s", "timestamp": "2024-03-23T22:56:07+00:00"}
```

The daemon cannot change this format. Slack webhooks read a `text` field and Discord webhooks read a `content` field,
so these services need a relay that changes the body.

## [[mount]]

| Field | Default | Effect |
| :--- | :--- | :--- |
| `name` | required | Unique name. |
| `remote` | required | `user@host:/path` or an rclone remote. |
| `local` | required | Mount point. The daemon makes the directory. |
| `mount_tool` | `"sshfs"` | `"sshfs"` or `"rclone"`. |
| `options` | `cache=yes,compression=yes,ServerAliveInterval=15,ServerAliveCountMax=3,reconnect` | The `sshfs -o` string. rclone ignores it. |
| `identity` | none | SSH private key file. |
| `identity_passphrase` | none | Passphrase of the key, in plain text. sshfs mounts only: the daemon runs `ssh-add` before each attempt, so it needs a running ssh agent. |
| `enabled` | `true` | With `false`, the daemon does not check the mount. |

The user and the host in `remote`, and a local path, must not start with `-`.
The same rule applies to `source` and `target` of a sync job. For a local path, write `./-name`.

Do not use a space in `local`: the daemon does not see that mount, and mounts it again at each check. See [issue #14](https://github.com/TigreGotico/sshfs-keeper/issues/14).

For sshfs, the daemon adds `StrictHostKeyChecking=accept-new` and `BatchMode=yes`.

For rclone, the daemon runs `rclone mount --daemon --allow-other --vfs-cache-mode writes`.
`--allow-other` needs `user_allow_other` in `/etc/fuse.conf`.
The daemon changes `user@host:/path` to an rclone SFTP remote.
An rclone remote can also use another backend, such as `:ftp,host=...:/path` or `myremote:path`.

## [[sync]]

| Field | Default | Effect |
| :--- | :--- | :--- |
| `name` | required | Unique name. |
| `source`, `target` | required | A local path or `user@host:/path`. |
| `targets` | `[]` | More targets. The daemon syncs to each one in turn. |
| `interval` | `3600` | Seconds between two runs. At least 1. |
| `sync_tool` | `"rsync"` | `"rsync"`, `"lsyncd"` or `"rclone"`. |
| `options` | `"-az --delete --stats"` | rsync arguments, split at spaces. lsyncd and rclone ignore them. |
| `identity` | none | SSH private key file. |
| `enabled` | `true` | With `false`, the job does not run. |

> **Warning.** A sync deletes files in the target that are not in the source.
> For rsync, this comes from `--delete` in the default `options`, and you can remove it.
> lsyncd and rclone always delete, and no field turns this off.

rsync, lsyncd and rclone exit codes 0 and 24 count as success.
A sync has no time limit. An `interval` counts from the end of a run.
For lsyncd, the daemon runs `lsyncd -nodaemon -onepass` at each interval, which needs lsyncd 2.3.0 or later.
It does not watch for file changes.

### Jobs that use the same files

A job does not start while another job uses the same files. The daemon compares the source and all targets of both jobs.
Two paths match when they are equal, or when one is inside the other. Two jobs with only the same source match too.

A job that must wait stays due, and it is not a failure. The dashboard and the field `waiting` of the API show it.
Jobs that wait run in the order in which they became due. Jobs that became due together run in the order of the file.
A job that you start by hand waits too.

| One path | Other path | Match |
| :--- | :--- | :--- |
| `/srv/data` | `/srv/data/photos` | yes |
| `user@nas:/data` | `other@NAS:/data/photos` | yes |
| `nas:/data` | `nas:photos` | yes |
| `localhost:/data` | `/data` | **no** |
| `nas:/data` | `nas.example:/data` | **no** |

The daemon ignores the user, and follows symbolic links of local paths.
A remote path without a `/` at the start is in the home directory, which the daemon does not know. It matches each absolute path on that host. See [issue #16](https://github.com/TigreGotico/sshfs-keeper/issues/16).

When the daemon cannot write to `locks/`, for example on a full disk, the job does not run and the log gets an error every 5 seconds. See [issue #16](https://github.com/TigreGotico/sshfs-keeper/issues/16).

The daemon does **not** see that these are the same files:

- two names of one host, or `localhost:/x` and `/x`;
- a mounted directory and its `host:/path`;
- a symbolic link on a remote host or inside a network mount.

It also does not compare one-time transfers with the jobs. In these cases, make sure yourself that no two of them run together.

## [[host]]

A `[[host]]` table holds `name`, `hostname`, `user`, `port` (default 22) and `identity`.
The dashboard and the API use it to build `user@hostname:path` strings.
When the daemon loads a `remote`, `source` or `target` that names a host, it adds the host table itself.
This can give two hosts with one name. See [issue #8](https://github.com/TigreGotico/sshfs-keeper/issues/8).

The file still needs `remote`, `source` and `target`. A mount with only `host_name` and `path` stops the start.
A change to a `[[host]]` table in the file does not change those strings.
Only the remote file browser uses `port`. Set other ports in your SSH configuration.

---
[← Prev](getting-started.md) · [Home](index.md) · [Next →](cli.md)
