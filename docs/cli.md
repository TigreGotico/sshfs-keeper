# Command line
<!-- agent-hint
covers: each subcommand of sshfs-keeper and its global options
source: sshfs_keeper/main.py
generated: no
verify: for c in $(grep -o "^sshfs-keeper [a-z-]*" docs/cli.md | cut -d" " -f2 | grep -v "^-"); do sshfs-keeper "$c" -h >/dev/null || exit 1; done
see: api.md
-->

The `sshfs-keeper` program starts the daemon and controls a running one.

## Example

```bash
sshfs-keeper status
sshfs-keeper syncs --trigger copy
```

With the daemon of the [quickstart](../README.md#quickstart), the output is:

```text
No mounts configured.
{'name': 'copy', 'triggered': True}
```

## Subcommands

```bash
sshfs-keeper start            # run the daemon (the default); takes --check-interval N
sshfs-keeper status           # table of the mounts
sshfs-keeper syncs            # fails, see below; with --trigger NAME, run one job
sshfs-keeper mount NAME       # mount again and reset the backoff
sshfs-keeper unmount NAME     # force an unmount
sshfs-keeper reload           # send SIGHUP to the daemon
sshfs-keeper install-service  # write the service file
```

`sshfs-keeper syncs` without `--trigger` stops with `AttributeError`.
Use `curl http://127.0.0.1:8765/api/syncs` for the job list.

## Global options

Write them before the subcommand.

| Option | Effect |
| :--- | :--- |
| `-c PATH` | Configuration file, for `start`. |
| `--port N` | Port of the daemon. The client default is 8765, whatever the file says. |
| `--api-key KEY` | Key for `mount`, `unmount` and `syncs`. |

The client connects to `http://127.0.0.1`. It does not work with a daemon that uses TLS.

---
[← Prev](configuration.md) · [Home](index.md) · [Next →](api.md)
