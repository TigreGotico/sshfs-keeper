# sshfs-keeper

A daemon that keeps SSHFS and rclone mounts alive and runs sync jobs, with a FastAPI dashboard.

## Map

- `sshfs_keeper/`: the package. `docs/architecture.md` names each file.
- `test/`: pytest suite.
- `systemd/`, `launchd/`, `install.sh`, `install-macos.sh`: service setup.
- `SKILL.md`: curl recipes for an agent.
- `docs/`: user documentation, index in `docs/index.md`.

## Commands

```bash
uv venv && uv pip install -e '.[dev]'
.venv/bin/pytest
```

## Rules

- No test and no docs check connects to a real host or mounts a real filesystem.
- Do not start a test daemon on port 8765 on a machine that runs the service.
- A route that writes calls `_check_api_key`. `docs/api.md` lists each route.
- Branch from `dev` and open the pull request to `dev`.
