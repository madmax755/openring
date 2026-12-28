# Updating & backups

## Upgrade

```bash
cd openring   # use the directory of your existing clone
git pull
docker compose pull
docker compose up -d
```

Your `data/`, `config/go2rtc.yaml`, `.env`, and `docker-compose.override.yml` stay on disk — Compose recreate does not wipe volumes.

## “Your local changes would be overwritten by merge” {#your-local-changes-would-be-overwritten-by-merge}

You edited `docker-compose.yml`. Move the changes into `docker-compose.override.yml` (gitignored; Compose loads it automatically), then:

```bash
git checkout -- docker-compose.yml
git pull
```

Or keep your edits: `git stash && git pull && git stash pop`. See [Installation](/guide/installation#local-edits).

Read **Upgrading** notes in the [changelog](https://github.com/madmax755/openring/blob/main/CHANGELOG.md) before jumping minor versions.

### Pinning a version

`docker-compose.yml` follows `latest`. To stay on one release, pin it in `docker-compose.override.yml`:

```yaml
services:
  webapp:   { image: ghcr.io/madmax755/ring-off-webapp:2.0.0 }
  recorder: { image: ghcr.io/madmax755/ring-off-recorder:2.0.0 }
```

Tags: `latest` (main), `X.Y.Z`, `X.Y`.

## What to back up

Copy these **before** wiping a disk or moving hosts:

| Path | Why it matters |
|---|---|
| **`data/webapp/vapid.json`** | Web Push **VAPID keypair**. If you lose it, the server generates a new pair and **existing browser push subscriptions stop working** until every device re-enables notifications. |
| **`data/webapp/push_subscriptions.json`** | Registered devices for Web Push. |
| **`data/webapp/settings.json`** | Recording, alerts, password hash, camera names, quiet hours, dashboard URL, snooze. |
| **`data/webapp/faces.json`**, **`clip-faces.sqlite3`**, **`replies/`** | Known face templates, names, rules, recording labels and saved audio. Keep backups private. |
| **`data/webapp/secret.key`** | Signs public thumbnail URLs for notification pictures. |
| **`data/webapp/sessions.json`** | Logged-in dashboard sessions (optional; users can log in again). |
| **`data/webapp/events.json`**, **`snapshots/`**, **`thumbnails/`** | Event feed and images (optional but nice to keep). |
| **`data/ring-mqtt/ring-state.json`** | Ring refresh token — without it you must sign in again. |
| **`data/ring-mqtt/config.json`** | ring-mqtt MQTT URL and livestream credentials. |
| **`data/videos/`** | Recorded clips. |
| **`config/go2rtc.yaml`** | Stream map (auto-maintained; regenerable but worth keeping). |
| **`docker-compose.override.yml`**, **`.env`** | Your local ports, NAS mounts, `WEBRTC_CANDIDATE_HOST`, `TZ`. |

Minimal “get alerts working again after restore” set: **`vapid.json` + `push_subscriptions.json` + `settings.json` + `ring-state.json`**.

::: warning Do not commit `data/`
It contains tokens and keys. Keep backups private.
:::

### Example backup

```bash
tar -czf openring-backup-$(date +%Y%m%d).tgz \
  data/webapp data/ring-mqtt data/videos \
  config/go2rtc.yaml \
  docker-compose.override.yml .env 2>/dev/null
```

Restore onto a fresh clone, then `docker compose up -d` with your local image tags as in [Installation](/guide/installation).

## Related

- [Installation](/guide/installation)  
- [Environment — VAPID files](/configuration/environment#vapid-and-push-files)  
- [Troubleshooting — Ring token](/troubleshooting#ring-mqtt-is-waiting-for-a-ring-token)
