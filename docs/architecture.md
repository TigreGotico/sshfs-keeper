# Architecture
<!-- agent-hint
covers: how the daemon checks mounts, runs sync jobs and reloads the file
source: sshfs_keeper/main.py, sshfs_keeper/monitor.py, sshfs_keeper/mount.py, sshfs_keeper/sync.py
generated: no
verify: HOME=$(mktemp -d) python3 -W ignore -c 'import re,sys,pathlib as P;from sshfs_keeper import api,main,overlap as OV,mount as MT,process as PR;from sshfs_keeper.config import AppConfig as A;from sshfs_keeper.monitor import Monitor;from sshfs_keeper.sync import SyncManager as Y,SyncState as Z;from starlette.testclient import TestClient as T;t=open("docs/architecture.md").read().split("--"+">",1)[1];f=P.Path.home()/"c.toml";W=lambda r,k,x:f.write_text(f"""[api]\napi_key="{k}"\n[daemon]\nmax_retries={r}\n[[host]]\nname="{k}"\nhostname="{k}"\nuser="u"\n"""+"".join(f"""[[mount]]\nname="{n}"\nremote="u@h:/{k}"\nlocal="/x/{n}"\n""" for n in x)+f"""[[sync]]\nname="s"\nsource="/a"\ntarget="/{k}"\n""");W(1,"k","ab");c=A.load(f);m=Monitor(c);s=Y({"s":Z(config=c.syncs[0])},c.daemon);api.setup(m,c,s);m.states["b"].retry_count=7;W(2,"n","bc");main._do_reload(c,m,s);f.rename(f.with_suffix(".x"));main._do_reload(c,m,s);f.with_suffix(".x").rename(f);q=T(api.app,base_url="http://localhost",headers={"X-API-Key":"n"});r=[q.post("/api/"+u+"/disable").status_code for u in ("mounts/b","mounts/c","syncs/s")];d=A.load(f);e=P.Path.home()/".config/sshfs-keeper/config.toml";e.parent.mkdir(parents=True);E=A.load();E2=A.load(f.with_name("no.toml"));ME=Monitor(E);e.with_suffix(".bak").write_text(f.read_text());main._do_reload(E,ME,Y({}));nb=bool(E.mounts or E.syncs or ME.states or e.exists()) or "not valid, nothing changes" not in t;e.write_text(f.read_text());main._do_reload(E,ME,Y({}));main._do_reload(E2,Monitor(E2),Y({}));nb=nb or not E.mounts or set(ME.states)!={x.name for x in E.mounts} or not E2.mounts or "does not look at the path of `-c`" not in t;L=[("","/a")];h=OV.hold(L);h.__enter__();lk=OV.in_use()!=L;h.__exit__(None,None,None);lk=lk or OV.in_use()!=[];F=set(re.findall("sshfs_keeper/[a-z_]+[.]py",t));G={str(x) for x in P.Path("sshfs_keeper").glob("[a-z]*.py")};B=[F!=G,{n:v.config.remote for n,v in m.states.items()}!={"b":"u@h:/n","c":"u@h:/n"},m.states["b"].retry_count!=7,r!=[200]*3,[x.enabled for x in d.mounts+d.syncs]!=[False]*3,s.states["s"].config.target!="/n",nb,lk,(m._cfg.daemon.max_retries,s._max_retries)!=(2,1),"n" not in [h.name for h in c.hosts],f"mount command has {MT.MOUNT_TIMEOUT} seconds" not in t,f"answers in {MT.PROBE_TIMEOUT} seconds" not in t,f"end in {PR.END_TIMEOUT} seconds" not in t,"KillMode=process" not in open("systemd/sshfs-keeper.service").read()];sys.exit(repr(B) if any(B) else 0)'
see: index.md
-->

One Python process runs a mount monitor, a sync scheduler and a web server in one asyncio loop.

| File | Content |
| :--- | :--- |
| `sshfs_keeper/main.py` | Command line, start, stop and reload. |
| `sshfs_keeper/monitor.py` | Mount checks, remount and backoff. |
| `sshfs_keeper/mount.py` | sshfs, rclone and unmount commands. |
| `sshfs_keeper/sync.py` | Sync jobs. |
| `sshfs_keeper/overlap.py` | Which files the running sync jobs use. |
| `sshfs_keeper/process.py` | Child processes, and how they end. |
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

A path is readable when `statvfs` answers in 10 seconds. A separate process asks, and it has 10 seconds of its own to start.
When that process does not run, the check says nothing about the mount: the daemon writes the reason to `last_error` and changes nothing else.
A mount command has 120 seconds, then the daemon ends it. Each mount has its own check, so a slow host does not delay the others.
A failed sshfs command can leave its `ssh` process behind. See [issue #15](https://github.com/TigreGotico/sshfs-keeper/issues/15).

When the daemon cannot make the mount point, the mount gets the status `error` with the reason.
On Linux, the daemon marks a path under an autofs mount as healthy, and leaves it to autofs.
An unmount uses `fusermount3 -uz` or `fusermount -uz` on Linux, and `umount -f` or `diskutil` on macOS.

## Sync jobs

At the start, the first runs are 5 seconds apart. The scheduler looks for due jobs each 5 seconds.
Jobs run in parallel. A long job delays only the jobs that [use the same files](configuration.md#jobs-that-use-the-same-files).
After `max_retries` failures, a job waits `backoff_base * 2^(failures - max_retries)` seconds.

## Stop

On `SIGTERM` or `SIGINT`, the daemon stops the active transfers and saves them as `interrupted`.
At the same time, it ends the sync jobs and the mount commands that still run. A process that does not end in 5 seconds is killed.

The daemon does not unmount. The systemd service files hold `KillMode=process`, so the mounts also stay when the service stops.
An older service file needs [one more `install-service`](getting-started.md#service-files).
To end a mount yourself, run `fusermount3 -u <path>` on Linux.

When the daemon is killed, a sync process can run on for a short time. rsync ends at its next line of output.
While the process runs, its lock in `locks/` stays, so the next daemon starts no job that uses the same files.

## Files

The daemon keeps these files in `~/.config/sshfs-keeper/`:

| Path | Content |
| :--- | :--- |
| `config.toml`, `config.bak` | The configuration and its previous version. With `-c PATH`, both are in the directory of that file. |
| `keys/` | Uploaded SSH keys. |
| `daemon.pid` | The process ID of the daemon. |
| `transfers.json` | The last 50 transfers. |
| `locks/` | One file for each set of paths that a sync job has used. It holds the paths, and it stays after the run. A running sync holds a lock on its file. |

## Reload

`sshfs-keeper reload` sends `SIGHUP`, and the daemon reads the file again. The file wins over the running configuration:

| Part of the file | Effect of a reload |
| :--- | :--- |
| `[[mount]]` | Applied. The daemon uses changed fields at the next mount. A deleted mount stays mounted. |
| `[[sync]]` | Applied. A running job ends with its old fields. An added job is due at once. |
| `[[host]]`, `[notifications]` | Applied. |
| `[api]` | `api_key` and `allowed_hosts` are applied. `host`, `port` and the TLS files need a restart. |
| `[daemon]` | `check_interval` and `remount_delay` are applied. `max_retries` and `backoff_base` are applied for mounts only. The log fields need a restart. |

A mount or a job that was there before keeps its status, its counters and its backoff.
When the file is missing, empty or not valid, nothing changes, and the log gives the reason.

After a start without a file, a reload looks for `~/.config/sshfs-keeper/config.toml`, then for `./config.toml`, and reads the first one that exists.
It does not look at the path of `-c`. A reload never restores a [backup](configuration.md#restore-from-the-backup).

---
[← Prev](security.md) · [Home](index.md)
