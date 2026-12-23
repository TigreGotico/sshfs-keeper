# Security
<!-- agent-hint
covers: what the API key protects, how to open the daemon to a network, where secrets are, SSH host keys
source: sshfs_keeper/access.py, sshfs_keeper/api.py, sshfs_keeper/config.py, sshfs_keeper/mount.py, sshfs_keeper/sync.py, sshfs_keeper/transfer.py
generated: no
verify: HOME=$(mktemp -d) python3 -W ignore -c 'import re,sys,os,pathlib as P;from sshfs_keeper import api;from sshfs_keeper.config import AppConfig as A;from sshfs_keeper.monitor import Monitor;from starlette.testclient import TestClient as T;t=open("docs/security.md").read().split("--"+">")[1];f=P.Path.home()/"config.toml";f.write_text(re.findall("```toml\n(.*?)```",t,re.S)[0]);d=A().api;c=A.load(f);api.setup(Monitor(c),c);q=T(api.app,base_url="http://nas.example.com");K={"X-API-Key":c.api.api_key};r=[q.get("/api/status").status_code,q.get("/api/status",headers=K).status_code,q.get("/metrics").status_code];H=q.get("/health").headers;c.save();c.save();m=[os.stat(f.with_suffix(s)).st_mode&511 for s in (".toml",".bak")];n=[x for x in ("api","mount","sync","transfer") if "StrictHostKeyChecking=accept-new" not in open(f"sshfs_keeper/{x}.py").read()];sys.exit((d.host,d.api_key)!=("127.0.0.1",None) or "`127.0.0.1:8765`" not in t or r!=[401,200,200] or m!=[384,384] or bool(n) or H["x-frame-options"]!="DENY")'
see: api.md
-->

This page tells you what the daemon protects and which settings you need.
Access to the API equals command access as the user that runs the daemon. Give it only to people who may use that account.

## Defaults

The daemon listens on `127.0.0.1:8765`, with no key and no TLS. Other machines cannot reach that address.
Other users of the same machine can reach it, so set `api_key` on a machine that you share.

For access from another machine, use an SSH tunnel and keep the default address:

```bash
ssh -L 8765:127.0.0.1:8765 user@nas.example.com
```

## Open the daemon to a network

1. Set a long random `api_key`.
2. Set `host`.
3. Set a TLS certificate, or put the daemon behind a reverse proxy that has one. Without TLS, the key goes over the network as clear text.
4. Behind a reverse proxy, put its DNS name in `allowed_hosts`.
5. Restart the daemon.

```toml
[api]
host = "0.0.0.0"
api_key = "replace-with-a-long-random-string"
allowed_hosts = ["nas.example.com"]
ssl_certfile = "/etc/ssl/certs/nas.pem"
ssl_keyfile = "/etc/ssl/private/nas.key"
```

When the address is not a loopback address and no key is set, the daemon starts and writes a warning to the log.

## What the API key does

With `api_key` set, the dashboard and each route under `/api/` and `/fragments/` need the key.
`/health`, `/metrics` and the pages with the route schema stay open. `/health` and `/metrics` show the names of the mounts,
and `/metrics` also shows the names of the sync jobs. [HTTP API](api.md#open-routes) lists the open routes.

The daemon also checks the [`Host` and `Origin` headers](api.md#host-and-origin-checks) of a request.
Each response tells the browser not to show it in a frame.

The dashboard loads its scripts from `unpkg.com`, with an integrity hash for each file.

## Secrets on disk

- `config.toml` holds `api_key`, `webhook_url` and `identity_passphrase` in plain text, and `config.bak` holds the previous version.
  The daemon writes both with mode 600. Run `chmod 600` on a file that you write.
- Uploaded keys are in `~/.config/sshfs-keeper/keys/`, with mode 600.

## SSH host keys

For `sshfs`, `ssh`, `rsync`, `scp` and `lsyncd`, the daemon sets `StrictHostKeyChecking=accept-new`.
SSH then accepts the key of a host at the first connection, and refuses a changed key.

The daemon sets no host key option for `rclone`. rclone checks the host key of an SFTP remote only when you set
`known_hosts_file`: in the rclone remote, or with the environment variable `RCLONE_SFTP_KNOWN_HOSTS_FILE` of the daemon.

---
[← Prev](api.md) · [Home](index.md) · [Next →](architecture.md)
