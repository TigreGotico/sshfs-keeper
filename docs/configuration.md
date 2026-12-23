# Configuration
<!-- agent-hint
covers: each table and field of config.toml, with its default
source: sshfs_keeper/config.py, sshfs_keeper/mount.py, sshfs_keeper/sync.py, sshfs_keeper/notify.py
generated: no
verify: HOME=$(mktemp -d) python3 -c 'import re,sys,tempfile,pathlib;from sshfs_keeper import config as C;t=open("docs/configuration.md").read();b=re.findall("```toml\n(.*?)```",t,re.S);d=pathlib.Path(tempfile.mkdtemp());fs=[d/f"{i}.toml" for i in range(len(b))];[f.write_text(x) for f,x in zip(fs,b)];M={"[daemon]":C.DaemonConfig,"[api]":C.ApiConfig,"[notifications]":C.NotificationsConfig,"[[mount]]":C.MountConfig,"[[sync]]":C.SyncConfig};N={"required":C.field().default,"none":None,"true":True,"false":False,"`[]`":C.field().default};V=lambda s:N[s.strip("`") if s!="`[]`" else s] if (s.strip("`") in N or s in N) else int(s.strip("`")) if s.strip("`").isdigit() else s.strip("`").strip(chr(34));S={h:re.findall("^\| (`.*?`) \| (.*?) \|",t.split("## "+h+"\n")[1].split("\n## ")[0],re.M) for h in M};R=[(M[h].__dataclass_fields__[n],v) for h in M for k,v in S[h] for n in re.findall("`(\w+)`",k)];sys.exit(not b or any(C.AppConfig.load(f).validate() for f in fs) or len(R)<30 or any(f.default!=V(v) for f,v in R) or {n for k,v in S["[api]"] for n in re.findall("`(\w+)`",k)}!=set(C.ApiConfig.__dataclass_fields__))'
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

With no file, the daemon starts with the defaults and no mounts. The dashboard and the API write the file.
A write goes to a temporary file first, then replaces the old file, and keeps the old one as `config.bak`.
Both files get mode 600. The written file does not keep your comments.

The daemon does not write a file without mounts over a file that has mounts. When you delete the last mount
with the dashboard or the API, the file keeps it, and later changes are not saved until a mount exists again.
To remove the last mount, stop the daemon and edit the file.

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

## [notifications]

| Field | Default | Effect |
| :--- | :--- | :--- |
| `webhook_url` | none | URL that gets a JSON `POST`. With no URL, the daemon sends nothing. |
| `on_failure` | `true` | Send when a mount attempt fails. |
| `on_recovery` | `true` | Send when a mount attempt succeeds. |
| `on_backoff` | `false` | Send when the backoff starts or grows. |

The body holds `event` (`failure`, `recovery` or `backoff`), `mount`, `error` and `timestamp`:

```json
{"event": "failure", "mount": "nas", "error": "sshfs timed out after 30s", "timestamp": "2024-03-23T22:56:07+00:00"}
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

The user, the host and the path in `remote`, and the path in `local`, must not start with `-`.
The same rule applies to `source` and `target` of a sync job. For a local path, write `./-name`.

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

> **Warning.** The default rsync options hold `--delete`, and `rclone sync` also deletes.
> Files in the target that are not in the source are removed.

rsync, lsyncd and rclone exit codes 0 and 24 count as success.
The daemon stops the wait for one target after 1 hour.
For lsyncd, the daemon runs `lsyncd --oneshot` at each interval. It does not watch for file changes.

## [[host]]

A `[[host]]` table holds `name`, `hostname`, `user`, `port` (default 22) and `identity`.
The dashboard and the API use it to build `user@hostname:path` strings.
When the daemon loads a `remote`, `source` or `target` that names a host, it adds the host table itself.

The file still needs `remote`, `source` and `target`. A mount with only `host_name` and `path` stops the start.
A change to a `[[host]]` table in the file does not change those strings.
Only the remote file browser uses `port`. Set other ports in your SSH configuration.

---
[← Prev](getting-started.md) · [Home](index.md) · [Next →](cli.md)
