---
name: sshfs-keeper-api
description: >
  Interact with a running sshfs-keeper daemon via its REST API using curl.
  Use when the user asks to check mount status, add/remove/remount mounts,
  manage sync jobs, or configure notifications on a sshfs-keeper instance.
triggers:
  - sshfs-keeper
  - sshfs keeper
  - mount status
  - remount
  - sshfs api
---

# sshfs-keeper API: Agent Quick Reference

## Defaults

```
BASE=http://localhost:8765
# If api_key is set in config:
AUTH="-H 'X-API-Key: YOUR_KEY'"
```

When `api.api_key` is configured, each endpoint under `/api/` requires `X-API-Key`. `/health` and `/metrics` are open.

---

## Health & status

```bash
# Is the daemon healthy? (200 = all mounts up, 503 = something down)
curl -s $BASE/health

# Full mount snapshot (status, errors, disk usage, retry counts)
curl -s $BASE/api/status | python3 -m json.tool

# Daemon version
curl -s $BASE/api/version

# Prometheus metrics (plain text)
curl -s $BASE/metrics

# Live event stream (SSE — Ctrl-C to stop)
curl -sN $BASE/api/events
```

**Mount status values:** `healthy` `unmounted` `stale` `mounting` `disabled` `error`

---

## Mount operations

```bash
# List all mounts and their state
curl -s $BASE/api/status | python3 -c "
import sys,json
for m in json.load(sys.stdin)['mounts']:
    print(m['name'], m['status'], m.get('last_error') or '')
"

# Trigger immediate remount (resets backoff + retry counter)
curl -s -X POST $BASE/api/mounts/NAME/remount

# Force unmount
curl -s -X POST $BASE/api/mounts/NAME/unmount

# Pause monitoring (won't remount, won't alert)
curl -s -X POST $BASE/api/mounts/NAME/disable

# Resume monitoring
curl -s -X POST $BASE/api/mounts/NAME/enable

# Toggle backend sshfs ↔ rclone
curl -s -X PATCH $BASE/api/mounts/NAME/backend
```

---

## Add a mount

```bash
curl -s -X POST $BASE/api/mounts \
  -H 'Content-Type: application/json' \
  -d '{
    "name": "nas",
    "remote": "user@192.168.1.10:/media/data",
    "local": "/mnt/nas",
    "options": "cache=yes,compression=yes,ServerAliveInterval=15,ServerAliveCountMax=3,reconnect",
    "identity": "/home/user/.config/sshfs-keeper/keys/id_ed25519",
    "mount_tool": "sshfs",
    "enabled": true
  }'
```

**FTP via rclone:**
```bash
-d '{"name":"ftp-server","remote":":ftp,host=HOST,user=USER,pass=PASS:/path","local":"/mnt/ftp","mount_tool":"rclone","enabled":true}'
```

**WebDAV via rclone:**
```bash
-d '{"name":"nextcloud","remote":":webdav,url=http://HOST/dav,user=USER,pass=PASS:","local":"/mnt/nc","mount_tool":"rclone","enabled":true}'
```

**SMB via rclone:**
```bash
-d '{"name":"winshare","remote":":smb,host=HOST,user=USER,pass=PASS:/share","local":"/mnt/smb","mount_tool":"rclone","enabled":true}'
```

---

## Update / rename a mount

```bash
curl -s -X PUT $BASE/api/mounts/OLD_NAME \
  -H 'Content-Type: application/json' \
  -d '{"name":"new-name","remote":"user@host:/path","local":"/mnt/new","options":"reconnect","enabled":true,"mount_tool":"sshfs"}'
```

The PUT body needs `name` and `local`. A field that you leave out goes back to its default, so send each field that you want to keep.

---

## Delete a mount

```bash
# Removes from config — does NOT unmount the filesystem
curl -s -X DELETE $BASE/api/mounts/NAME

# To unmount first:
curl -s -X POST $BASE/api/mounts/NAME/unmount
curl -s -X DELETE $BASE/api/mounts/NAME
```

---

## Sync jobs

```bash
# List sync jobs
curl -s $BASE/api/syncs | python3 -m json.tool

# Trigger a sync job immediately
curl -s -X POST $BASE/api/syncs/JOBNAME/trigger

# View last sync output (last 50 lines of rsync/rclone stdout)
curl -s $BASE/api/syncs/JOBNAME/log

# Add a sync job
curl -s -X POST $BASE/api/syncs \
  -H 'Content-Type: application/json' \
  -d '{
    "name": "photos-backup",
    "source": "/mnt/nas/photos/",
    "target": "/mnt/backup/photos/",
    "interval": 3600,
    "options": "-az --delete --stats",
    "sync_tool": "rsync",
    "enabled": true
  }'

# Enable / disable
curl -s -X POST $BASE/api/syncs/JOBNAME/enable
curl -s -X POST $BASE/api/syncs/JOBNAME/disable

# Delete
curl -s -X DELETE $BASE/api/syncs/JOBNAME
```

**Sync status values:** `idle` `running` `ok` `failed`. A disabled job keeps its last status: read `enabled`. `waiting` is true while the job waits for a job that uses the same files.

---

## Daemon settings

```bash
# Update settings (all fields optional):
curl -s -X PUT $BASE/api/settings \
  -H 'Content-Type: application/json' \
  -d '{"check_interval":30,"remount_delay":5,"max_retries":3,"backoff_base":60,"log_level":"INFO","json_logs":false}'
```

---

## Notifications (webhooks)

```bash
# Read
curl -s $BASE/api/notifications

# Configure (ntfy.sh example)
curl -s -X PUT $BASE/api/notifications \
  -H 'Content-Type: application/json' \
  -d '{"webhook_url":"https://ntfy.sh/my-topic","on_failure":true,"on_recovery":true,"on_backoff":false}'

# Disable
curl -s -X PUT $BASE/api/notifications \
  -H 'Content-Type: application/json' \
  -d '{"webhook_url":null,"on_failure":true,"on_recovery":true,"on_backoff":false}'
```

---

## SSH key management

```bash
# List stored keys
curl -s $BASE/api/keys

# Upload a private key
curl -s -X POST $BASE/api/keys \
  -F "file=@/path/to/id_ed25519"

# Delete a key
curl -s -X DELETE $BASE/api/keys/id_ed25519
```

Keys are stored at `~/.config/sshfs-keeper/keys/` (mode 600). Reference them in mount configs as the full path.

---

## Common patterns

**Check if a specific mount is healthy:**
```bash
curl -s $BASE/api/status | python3 -c "
import sys,json
m = next(m for m in json.load(sys.stdin)['mounts'] if m['name']=='NAME')
print(m['status'], m.get('last_error') or 'no error')
"
```

**Remount all unhealthy mounts:**
```bash
curl -s $BASE/api/status | python3 -c "
import sys,json,subprocess
for m in json.load(sys.stdin)['mounts']:
    if m['status'] not in ('healthy','disabled','mounting'):
        subprocess.run(['curl','-s','-X','POST',f'$BASE/api/mounts/{m[\"name\"]}/remount'])
        print('remounted', m['name'])
"
```

**Wait for a mount to become healthy (polling):**
```bash
while true; do
  status=$(curl -s $BASE/api/status | python3 -c "import sys,json; print(next(m['status'] for m in json.load(sys.stdin)['mounts'] if m['name']=='NAME'))")
  echo "$(date): $status"
  [ "$status" = "healthy" ] && break
  sleep 5
done
```

**Bulk-add mounts from a shell array:**
```bash
declare -A MOUNTS=(
  ["nas"]="user@192.168.1.10:/media/nas /mnt/nas"
  ["backup"]="user@192.168.1.10:/media/backup /mnt/backup"
)
for name in "${!MOUNTS[@]}"; do
  read remote local <<< "${MOUNTS[$name]}"
  curl -s -X POST $BASE/api/mounts \
    -H 'Content-Type: application/json' \
    -d "{\"name\":\"$name\",\"remote\":\"$remote\",\"local\":\"$local\",\"enabled\":true,\"mount_tool\":\"sshfs\"}"
done
```

---

## Error responses

| HTTP | Meaning |
|------|---------|
| 401 | Missing or wrong `X-API-Key` |
| 404 | Mount/sync name not found |
| 409 | Name already exists (duplicate) |
| 400 | Invalid request (e.g. uploading a public key instead of private) |
| 503 | `/health`: one or more mounts unhealthy |

All errors return `{"detail": "message"}`.
