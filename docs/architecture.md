# Architecture
<!-- agent-hint
covers: how the daemon checks mounts, runs sync jobs and reloads the file
source: sshfs_keeper/main.py, sshfs_keeper/monitor.py, sshfs_keeper/mount.py, sshfs_keeper/sync.py
generated: no
verify: for f in $(grep -o "sshfs_keeper/[a-z_]*\.py" docs/architecture.md); do test -f "$f" || exit 1; done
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
| `sshfs_keeper/api.py` | Routes and dashboard. |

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
On Linux, the daemon marks a path under an autofs mount as healthy, and leaves it to autofs.
An unmount uses `fusermount3 -uz` or `fusermount -uz` on Linux, and `umount -f` or `diskutil` on macOS.

## Sync jobs

At the start, the first runs are 5 seconds apart. The scheduler looks for due jobs each 5 seconds.
It waits for the due jobs to end before it looks again, so a long job delays the others.
After `max_retries` failures, a job waits `backoff_base * 2^(failures - max_retries)` seconds.

## Reload

`sshfs-keeper reload` sends `SIGHUP`. The reload is partial:

- It adds new mounts and removes deleted mounts.
- It does **not** apply a change to a mount that exists.
- It does **not** apply a change to the sync jobs or the hosts.
- After a reload, `enable` and `disable` of an existing mount are not saved to the file.

Restart the daemon to apply a change.

---
[← Prev](security.md) · [Home](index.md)
