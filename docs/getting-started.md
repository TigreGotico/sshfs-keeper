# Getting started
<!-- agent-hint
covers: how to add the first mount and run the daemon as a service
source: sshfs_keeper/main.py, sshfs_keeper/mount.py
generated: no
verify: python3 -c 'import re,sys,tempfile,pathlib;from sshfs_keeper.config import AppConfig as A;t=open("docs/getting-started.md").read();b=re.findall("```toml\n(.*?)```",t,re.S);d=pathlib.Path(tempfile.mkdtemp());fs=[d/f"{i}.toml" for i in range(len(b))];[f.write_text(x) for f,x in zip(fs,b)];sys.exit(not b or any(A.load(f).validate() for f in fs))'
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

1. Install `sshfs`, then [install sshfs-keeper](../README.md#install).
2. Write the file above to `~/.config/sshfs-keeper/config.toml`. Run `chmod 600` on it.
3. Write `remote` for each mount. The daemon mounts that string.
4. Run `sshfs-keeper start`.
5. In a second terminal, run `sshfs-keeper status`.
6. Run `sshfs-keeper install-service`, then run the command that it prints.

## Service files

| System | File that `install-service` writes |
| :--- | :--- |
| Linux | `~/.config/systemd/user/sshfs-keeper.service` |
| macOS | `~/Library/LaunchAgents/com.sshfs-keeper.plist` |

The scripts `install.sh` (Linux) and `install-macos.sh` (macOS) install the package and the service in one step.
`install.sh` also turns on lingering, so the service starts without a login.
On macOS, sshfs needs macFUSE: `brew install macfuse sshfs`. Allow macFUSE in System Settings, under Privacy & Security.
Both scripts make an example `config.toml` with mode 600 when there is none.
The daemon does not run on Windows, because it registers a `SIGHUP` handler.

---
[Home](index.md) · [Next →](configuration.md)
