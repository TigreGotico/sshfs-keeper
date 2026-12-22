# Security
<!-- agent-hint
covers: what the API key protects, what stays open and where secrets are
source: sshfs_keeper/api.py, sshfs_keeper/config.py, sshfs_keeper/mount.py
generated: no
verify: for f in $(grep -o "sshfs_keeper/[a-z_]*\.py" docs/security.md); do test -f "$f" || exit 1; done
see: architecture.md
-->

This page tells you what the daemon protects. Treat access to its port as access to your user account.

## Defaults

The daemon listens on `0.0.0.0:8765`, with no key and no TLS. Change this before you use it on a shared network:

1. Set `host = "127.0.0.1"` in `[api]`.
2. For remote access, use an SSH tunnel.

## What the API key does

With `api_key` set, the `POST`, `PUT`, `PATCH` and `DELETE` routes need the `X-API-Key` header.

The key does **not** protect the `GET` routes. A client that reaches the port can, without the key:

- read the mounts, the sync jobs, the hosts and their key file paths;
- read the daemon log, the job output and the webhook URL;
- list any directory that the daemon user can read;
- list directories on each configured host, with your SSH key.

Do not give an untrusted client access to the port, with or without a key.

A client that can use the write routes controls the arguments of `sshfs` and `rsync`.
Thus it can run commands as the daemon user.

The dashboard does not send the key. With `api_key` set, its write actions get `401`.

## Secrets on disk

- `config.toml` holds `api_key`, `webhook_url` and `identity_passphrase` in plain text.
  The daemon writes it with mode 600. Run `chmod 600` on a file that you write.
- Uploaded keys are in `~/.config/sshfs-keeper/keys/`, with mode 600.

## SSH host keys

The daemon uses `StrictHostKeyChecking=accept-new`. It accepts the key of a host at the first connection,
and refuses a changed key. The code is in `sshfs_keeper/mount.py`.

---
[← Prev](api.md) · [Home](index.md) · [Next →](architecture.md)
