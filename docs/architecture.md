# Architecture
<!-- agent-hint
covers: how the daemon checks mounts, runs sync jobs and reloads the file
source: sshfs_keeper/main.py, sshfs_keeper/monitor.py, sshfs_keeper/mount.py, sshfs_keeper/sync.py
generated: no
verify: HOME=$(mktemp -d) python3 -W ignore -c 'import re,sys,os,pathlib as P;from sshfs_keeper import api,main;from sshfs_keeper.config import AppConfig as A;from sshfs_keeper.monitor import Monitor;from sshfs_keeper.sync import SyncManager as Y,SyncState as Z;from starlette.testclient import TestClient as T;t=open("docs/architecture.md").read();f=P.Path.home()/"c.toml";W=lambda r,k,x:f.write_text(f"""[api]\napi_key="{k}"\n[daemon]\nmax_retries={r}\n"""+"".join(f"""[[mount]]\nname="{n}"\nremote="u@h:/{k}"\nlocal="/x/{n}"\n""" for n in x)+f"""[[sync]]\nname="s"\nsource="/a"\ntarget="/{k}"\n""");W(1,"k","ab");c=A.load(f);m=Monitor(c);s=Y({"s":Z(config=c.syncs[0])},c.daemon);api.setup(m,c,s);W(2,"n","bc");main._do_reload(c,m);q=T(api.app,base_url="http://localhost",headers={"X-API-Key":"n"});r=[q.post("/api/"+u+"/disable").status_code for u in ("mounts/b","mounts/c","syncs/s")];d=A.load(f);sys.exit(any(not P.Path(p).is_file() for p in re.findall("sshfs_keeper/[a-z_]+[.]py",t)) or {n:v.config.remote for n,v in m.states.items()}!={"b":"u@h:/k","c":"u@h:/n"} or r!=[200]*3 or [x.enabled for x in d.mounts+d.syncs]!=[True,False,True] or s.states["s"].config.target!="/k" or (m._cfg.daemon.max_retries,s._max_retries)!=(2,1))'
see: index.md
-->

One Python process runs a mount monitor, a sync scheduler and a web server in one asyncio loop.

| File | Content |
| :--- | :--- |
| `sshfs_keeper/main.py` | Command line, start, stop and reload. |
| `sshfs_keeper/monitor.py` | Mount checks, remount and backoff. |
| `sshfs_keeper/mount.py` | sshfs, rclone and unmount commands. |
| `sshfs_keeper/sync.py` | Sync jobs. |
| `sshfs_keeper/transfer.py` | One-time transfers. |
| `sshfs_keeper/access.py` | API key, `Host` and `Origin` checks, before each route. |
| `sshfs_keeper/api.py` | Routes and dashboard. |
| `sshfs_keeper/args.py` | Quoting of the values that go to other programs. |
| `sshfs_keeper/config.py` | Load, save and validate `config.toml`. |
| `sshfs_keeper/metrics.py`, `sshfs_keeper/notify.py` | Prometheus text and webhooks. |

## Mount checks

```mermaid
flowchart TD
    A[check] --> B{enabled?}
    B -- no --> D[disabled]
    B -- yes --> C{listed in the mount table and readable?}
    C -- yes --> H[healthy]
    C -- "listed, not readable" --> S[stale: force unmount]
    C -- "not listed" --> U[unmounted]
    S --> W{in backoff?}
    U --> W
    W -- no --> M[mount]
    M -- success --> H
    M -- failure --> E[error]
```

A path is readable when `statvfs` answers in 10 seconds. A mount command has 30 seconds.
When the daemon cannot make the mount point, the mount gets the status `error` with the reason.
On Linux, the daemon marks a path under an autofs mount as healthy, and leaves it to autofs.
An unmount uses `fusermount3 -uz` or `fusermount -uz` on Linux, and `umount -f` or `diskutil` on macOS.

## Sync jobs

At the start, the first runs are 5 seconds apart. The scheduler looks for due jobs each 5 seconds.
It waits for the due jobs to end before it looks again, so a long job delays the others.
After `max_retries` failures, a job waits `backoff_base * 2^(failures - max_retries)` seconds.

## Stop

On `SIGTERM` or `SIGINT`, the daemon stops the active transfers and saves them as `interrupted`.
A transfer that does not end in 5 seconds is killed. Then the daemon stops the web server, the monitor and the scheduler. The mounts stay mounted.

## Reload

`sshfs-keeper reload` sends `SIGHUP`, and the daemon reads the file again. The reload is partial:

| Part of the file | Effect of a reload |
| :--- | :--- |
| Added or deleted `[[mount]]` | Applied. A deleted mount stays mounted. |
| Changed `[[mount]]` | Not applied. |
| `[[sync]]`, `[[host]]` | Not applied. |
| `[api]` | `api_key` and `allowed_hosts` are applied. `host`, `port` and the TLS files need a restart. |
| `[notifications]` | Applied. |
| `[daemon]` | `check_interval` and `remount_delay` are applied. `max_retries` and `backoff_base` are applied for mounts only. The log fields need a restart. |

After a reload, the daemon does not save changes that you make in the dashboard or the API to a mount or a sync job
that was there before the reload. They answer with success and last until the daemon stops.
The next save also writes the hosts from before the reload to the file.

Restart the daemon to apply all changes.

---
[← Prev](security.md) · [Home](index.md)
