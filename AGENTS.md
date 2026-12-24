# sshfs-keeper

A daemon that keeps SSHFS and rclone mounts alive and runs sync jobs, with a FastAPI dashboard.

## Map

- `sshfs_keeper/`: the package. `docs/architecture.md` names each file.
- `test/`: pytest suite. `test/conftest.py` gives it a temporary home.
- `.github/workflows/build-tests.yml`: the suite on Python 3.11 to 3.14.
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
- `sshfs_keeper/access.py` checks the API key before each route. Only the paths in `OPEN_PATHS` answer without it.
  `docs/api.md` lists each route, and `test/test_access.py` tests the checks.
- A value that goes to ssh, sshfs, rsync, scp, rclone or lsyncd passes through `sshfs_keeper/args.py`.
- Branch from `dev` and open the pull request to `dev`.
