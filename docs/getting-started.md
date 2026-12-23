# Getting started
<!-- agent-hint
covers: how to add the first mount and run the daemon as a service
source: sshfs_keeper/main.py, sshfs_keeper/mount.py
generated: no
verify: HOME=$(mktemp -d) python3 -W ignore -c 'import re,sys,platform,subprocess as S,pathlib as P;from sshfs_keeper.config import AppConfig as A;h=P.Path.home();t=open("docs/getting-started.md").read().split("--"+">",1)[1];c=h/"c.toml";c.write_text(re.findall("```toml\n(.*?)```",t,re.S)[0]);y=platform.system().replace("Darwin","macOS");u=h/re.search("^\\| "+y+" \\| `~/(.*?)` \\|",t,re.M)[1];b=re.findall("```bash\n(.*?)```",t,re.S)[0].split("\n");r=S.run(b[0],shell=True,capture_output=True).returncode;x=A.load(c);sys.exit(bool(x.validate()) or len(x.mounts)!=1 or r!=0 or not u.is_file() or y=="Linux" and re.search("`(KillMode=\\w+)`",t)[1] not in u.read_text())'
see: configuration.md
-->

This page adds one mount and installs the daemon as a service. You need a host that accepts your SSH key.

## Example

```toml
[api]
host = "127.0.0.1"

[[mount]]
name = "nas"
remote = "user@nas.example:/media"
local = "/home/user/mnt/nas"
identity = "/home/user/.ssh/id_ed25519"
```

## Steps

1. Install `sshfs`. On macOS, install macFUSE and the SSHFS package from <https://macfuse.github.io>. Then [install sshfs-keeper](../README.md#install).
2. Write the file above to `~/.config/sshfs-keeper/config.toml`. Run `chmod 600` on it.
3. Write `remote` for each mount. The daemon mounts that string.
4. Run `sshfs-keeper start`.
5. In a second terminal, run `sshfs-keeper status`.
6. Stop the daemon of step 4 with Ctrl+C. Run `sshfs-keeper install-service`, then run the command that it prints.

## Service files

| System | File that `install-service` writes |
| :--- | :--- |
| Linux | `~/.config/systemd/user/sshfs-keeper.service` |
| macOS | `~/Library/LaunchAgents/com.sshfs-keeper.plist` |

The scripts `install.sh` (Linux) and `install-macos.sh` (macOS) install the package and the service in one step.
`install.sh` also turns on lingering, so the service starts without a login.
On macOS, also allow macFUSE in System Settings, under Privacy & Security.
Both scripts make an example `config.toml` with mode 600 when there is none.

The systemd service keeps the mounts when it stops. This needs the line `KillMode=process` in the service file.
An installed file does not change by itself. If yours does not have the line, write the file again:

```bash
sshfs-keeper install-service
systemctl --user daemon-reload
```

The macOS file has no such setting, and a stop of that service is not tested. See [issue #11](https://github.com/TigreGotico/sshfs-keeper/issues/11).

The daemon does not run on Windows, because it registers a `SIGHUP` handler.

---
[Home](index.md) · [Next →](configuration.md)
