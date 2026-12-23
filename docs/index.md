# sshfs-keeper documentation
<!-- agent-hint
covers: the reading order of the docs and one line for each page
source: docs/
generated: no
verify: diff <(ls docs/*.md | grep -v index.md | xargs -n1 basename | sort) <(grep -o '([a-z0-9_-]*\.md)' docs/index.md | tr -d '()' | sort -u) && diff <(COLUMNS=80 sshfs-keeper -h | head -1) <(grep '^usage:' docs/index.md) && HOME=$(mktemp -d) python3 -c 'import re,sys;from sshfs_keeper.api import app;from sshfs_keeper.config import ApiConfig as C;t=open("docs/index.md").read();n=sum(m!="HEAD" for r in app.routes if r.path=="/" or r.path=="/metrics" or r.path=="/health" or r.path.startswith(("/api/","/fragments/")) for m in r.methods);sys.exit(f"**{n} HTTP routes**" not in t or f"{C().host}:{C().port}" not in t)'
see: ../README.md
-->

sshfs-keeper mounts your SSHFS and rclone directories again when they drop, and runs your sync jobs.

One daemon serves **46 HTTP routes** on `127.0.0.1:8765`: dashboard, API and metrics.
Read [Security](security.md) before you open it to a network.

## Quickstart

```bash
uv tool install .
sshfs-keeper -h | head -1
```

```text
usage: sshfs-keeper [-h] [-c CONFIG] [--port PORT] [--api-key API_KEY]
```

## Pages

| Page | What you get there |
| :--- | :--- |
| [Getting started](getting-started.md) | The first mount and the service file. |
| [Configuration](configuration.md) | Each field of `config.toml`. |
| [Command line](cli.md) | Each subcommand. |
| [HTTP API](api.md) | Each route and which routes need the key. |
| [Security](security.md) | What the API key protects, and the settings for access from a network. |
| [Architecture](architecture.md) | How mounts, sync jobs and reload work. |
