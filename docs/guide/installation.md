---
title: Install with Docker Compose
description: Install openring on an x86-64 or arm64 host, start the Docker Compose stack, and connect your Ring account in the setup wizard.
---

# Installation

Phone-friendly checklist for getting openring running on a home server, NAS, or Raspberry Pi.

## Requirements

| Need | Notes |
|---|---|
| Docker 24+ | With the Compose **plugin** (v2.20+) |
| Ring account | Free account is enough — **no Protect subscription** |
| CPU | x86-64 or arm64 (Pi 4/5 is fine) |
| Disk | Room for MP4 clips under `data/videos/` (or a NAS mount) |

## Quick start (Docker Compose)

### 1. Clone

```bash
git clone https://github.com/madmax755/openring.git
cd openring
```

### 2. Start

```bash
docker compose up -d
```

This pulls the prebuilt multi-arch images (amd64 and arm64) for the webapp and recorder from `ghcr.io/madmax755`, plus ring-mqtt, go2rtc and Mosquitto.

::: details Build from source instead
```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
```
The dev override builds webapp and recorder from your checkout and publishes the internal ports on `127.0.0.1`.
:::

Check the five containers:

```bash
docker compose ps
```

You should see `ring-webapp`, `ring-recorder`, `ring-mqtt`, `ring-go2rtc`, and `ring-mosquitto` up.

::: tip No `.env` required
`config/go2rtc.yaml` is created on first start. ring-mqtt generates its own RTSP credentials; openring picks them up automatically.
:::

### 3. Open the dashboard

On your phone or computer, open:

```
http://<server-ip>:8080
```

<!-- TODO: screenshot — setup wizard Checks step -->

## First run — setup wizard {#setup-wizard}

The wizard runs once (or again from **Settings → Run setup again**).

| Step | What happens |
|---|---|
| **Checks** | Health of MQTT, ring-mqtt, go2rtc, and data folders. Fix anything red before continuing. |
| **Ring** | Email + password, used for two sign-ins: ring-mqtt, then go2rtc for the live view. If Ring asks for 2FA, enter the code; it may send a second one for go2rtc. |
| **Devices** | Cameras and chimes appear as ring-mqtt announces them (can take a short while). |
| **Cameras** | Rename (“Front Door”) and hide ones you don’t want on the dashboard. |
| **Alerts** | Optional recording + notifications; send a test. |
| **Finish** | Dashboard password (at least 8 characters). Skipping it needs an explicit confirmation. |

### How Ring login / 2FA works

1. You submit email and password in the wizard (`POST /api/auth/ring`).
2. If Ring requires 2FA, the UI asks for a code (`POST /api/auth/ring/verify`). The pending login lives in **memory for five minutes**, not on disk.
3. On success, openring writes a refresh token to **`data/ring-mqtt/ring-state.json`** (field `ring_token`).
4. `config/ring-mqtt-init.sh` notices the token and restarts ring-mqtt so it loads it. You normally only do this once.
5. The same email and password then sign go2rtc in (`target: "both"`); Ring may send a second code. go2rtc's token goes to **`data/webapp/talk-auth.json`**. If this part fails or is skipped, setup carries on and each camera card offers **Set up live view** later.

::: warning Token file
The token is in **`ring-state.json`**, not `config.json`. Back that file up with the rest of `data/` — see [Updating & backups](/guide/updating).
:::

### Where recordings are stored

| Inside the container | On the host (default compose) |
|---|---|
| `/videos` | `./data/videos/<device_id>/…_motion.mp4` / `…_ding.mp4` |

Settings for record-on-motion/ding, clip length, and retention live in **`data/webapp/settings.json`**. To put clips on a NAS, see [Recording & NAS](/guides/recording).

### Ports you care about

| Port | Open to LAN? | Used for |
|---|---|---|
| **8080** | Yes | Web UI + API |
| **8555** TCP **and** UDP | Yes | Live video (WebRTC). Both protocols matter. |
| 1883, 8554, 1984, 55123 | No (by default) | Internal only — keep them closed on the internet |

Full table and hardening: [Ports & security](/configuration/ports). Reaching openring from outside your LAN: [Exposing openring](/guide/exposing).

## Optional: turn off live video or recording {#optional-services}

```yaml
# docker-compose.override.yml
services:
  recorder:
    profiles: ["disabled"]
```

Same pattern works for `go2rtc` if you only want events without live view.

## Keep local edits out of `docker-compose.yml` {#local-edits}

Put NAS paths, ports, and env vars in **`docker-compose.override.yml`** (gitignored). Copy the example:

```bash
cp docker-compose.override.yml.example docker-compose.override.yml
```

## Next steps

- [Phone setup](/guide/phone) — install as an app and enable push  
- [Exposing openring](/guide/exposing) — HTTPS for push, PWA, and talk  
- Set [`TZ`](/configuration/environment#tz) so clip names match local time  
- [FAQ](/faq)
