# sshfs-keeper
<!-- agent-hint
covers: what sshfs-keeper does, how to install it, and a local quickstart
source: sshfs_keeper/, pyproject.toml
generated: no
verify: python3 -c 'import re,sys,tempfile,pathlib;from sshfs_keeper.config import AppConfig as A;t=open("README.md").read();b=re.findall("```toml\n(.*?)```",t,re.S);d=pathlib.Path(tempfile.mkdtemp());fs=[d/f"{i}.toml" for i in range(len(b))];[f.write_text(x) for f,x in zip(fs,b)];sys.exit(not b or any(A.load(f).validate() for f in fs))'
see: docs/index.md
-->

sshfs-keeper is a daemon that watches SSHFS and rclone mounts and mounts them again when they drop.
It also runs rsync, lsyncd or rclone sync jobs, and serves a web dashboard, an HTTP API and Prometheus metrics.
It runs on Linux and macOS.

> **Warning.** By default the daemon listens on all interfaces (`0.0.0.0:8765`) with no API key.
> Then any machine that reaches the port can change its configuration and make it run commands.
> Set `host = "127.0.0.1"`, and read [Security](docs/security.md) before you open the port.

## Install

The package is not on PyPI. Install it from a clone of this repository:

```bash
uv tool install .
```

Do not install with `--prerelease=allow`. That option selects a prerelease of `httpx`, and the command line client fails.

Mounts need the `sshfs` or `rclone` program. Sync jobs need `rsync`, `lsyncd` or `rclone`.

## Quickstart

This quickstart copies one local directory to another. It needs `rsync` and no server.

1. Write `~/.config/sshfs-keeper/config.toml`:

```toml
[api]
host = "127.0.0.1"
port = 8765

[[sync]]
name = "copy"
source = "/tmp/demo/src/"
target = "/tmp/demo/dst/"
options = "-a --stats"
```

2. Make the directories and start the daemon:

```bash
mkdir -p /tmp/demo/src /tmp/demo/dst && echo hello > /tmp/demo/src/a.txt
sshfs-keeper start
```

3. In a second terminal, after the first run of the job:

```bash
curl -s http://127.0.0.1:8765/health
ls /tmp/demo/dst
```

```text
{"ok":true}
a.txt
```

The dashboard is at <http://127.0.0.1:8765>. To add a mount, see [Getting started](docs/getting-started.md).

## Documentation

| Page | What you get there |
| :--- | :--- |
| [Index](docs/index.md) | The reading order. |
| [Getting started](docs/getting-started.md) | The first mount and the service file. |
| [Configuration](docs/configuration.md) | Each field of `config.toml`. |
| [Command line](docs/cli.md) | Each subcommand. |
| [HTTP API](docs/api.md) | Each route and which routes need the key. |
| [Security](docs/security.md) | What is protected and what is not. |
| [Architecture](docs/architecture.md) | How mounts, sync jobs and reload work. |

## License

The `pyproject.toml` file states Apache-2.0.
