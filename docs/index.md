# sshfs-keeper documentation
<!-- agent-hint
covers: the reading order of the docs and one line for each page
source: docs/
generated: no
verify: diff <(ls docs/*.md | grep -v index.md | xargs -n1 basename | sort) <(grep -o '([a-z0-9_-]*\.md)' docs/index.md | tr -d '()' | sort -u)
see: ../README.md
-->

sshfs-keeper mounts your SSHFS and rclone directories again when they drop, and runs your sync jobs.

One daemon serves **46 HTTP routes** on port 8765: dashboard, API and metrics. Read [Security](security.md) first.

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
| [Security](security.md) | What is protected and what is not. |
| [Architecture](architecture.md) | How mounts, sync jobs and reload work. |
