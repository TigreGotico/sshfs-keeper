# sshfs-keeper
<!-- agent-hint
covers: what sshfs-keeper does, how to install it, and a local quickstart
source: sshfs_keeper/, pyproject.toml
generated: no
verify: python3 -c 'import re,sys,os,socket,subprocess as S,tempfile,time,pathlib as P;d=tempfile.mkdtemp();s=socket.socket();s.bind(("127.0.0.1",0));p=str(s.getsockname()[1]);s.close();f=lambda x:x.replace("8765",p).replace("/tmp/demo",d+"/demo");B=lambda k,t:re.findall("```"+k+"\n(.*?)```",t,re.S);r=open("README.md").read();e=dict(os.environ,HOME=d);c=P.Path(d,".config/sshfs-keeper");c.mkdir(parents=True);(c/"config.toml").write_text(f(B("toml",r)[0]));m,g=f(B("bash",r)[1]).strip().split("\n");S.run(m,shell=True,env=e);q=S.Popen(g.split(),env=e);time.sleep(6);o=S.run(f(B("bash",r)[2]),shell=True,env=e,capture_output=True,text=True).stdout;q.terminate();q.wait();sys.exit(o!=B("text",r)[0])'
see: docs/index.md
-->

sshfs-keeper is a daemon that watches SSHFS and rclone mounts and mounts them again when they drop.
It also runs rsync, lsyncd or rclone sync jobs, and serves a web dashboard, an HTTP API and Prometheus metrics.
It runs on Linux and macOS.

> **Warning.** Access to the API equals command access as the user that runs the daemon.
> The daemon listens on `127.0.0.1:8765` by default, with no API key.
> Set `api_key` before you set another `host`, and read [Security](docs/security.md) first.

## Install

The package needs Python 3.11 or later. It is not on PyPI. Install it from a clone of this repository:

```bash
uv tool install .
```

After a change of the source, install it again with `uv tool install --force . --no-cache`.

Mounts need the `sshfs` or `rclone` program. Sync jobs need `rsync`, `rclone`, or `lsyncd` 2.3.0 or later.
Transfers with `scp` need an OpenSSH client that has `scp -s` (8.7 or later).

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
curl -s -w '\n' http://127.0.0.1:8765/health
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
| [Security](docs/security.md) | What the API key protects, and the settings for access from a network. |
| [Architecture](docs/architecture.md) | How mounts, sync jobs and reload work. |

## License

The `pyproject.toml` file states Apache-2.0.
