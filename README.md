# openring

Self-hosted Ring doorbell dashboard: live view, local recordings, push notifications, and two-way talk — without a Ring Protect subscription.

openring is Max Kendall's fork of [m4rcelnoel/ring-off](https://github.com/m4rcelnoel/ring-off) (MIT). The GitHub repository may still be named `madmax755/ring-off` until it is renamed to `madmax755/openring`.

> **No cloud lock-in for your clips and settings. Your data stays on your machine.**

![openring dashboard](image/webinterface.png)

<!-- Screenshots (placeholders — replace with openring captures when ready)
![Live view](image/screenshot-live.png)
![Recordings](image/screenshot-recordings.png)
![Notifications](image/screenshot-notifications.png)
-->

**Docs** (VitePress under [`docs/`](docs/), also at `/ring-off/docs/` when GitHub Pages is enabled):

| Start here | |
|---|---|
| [Installation](docs/guide/installation.md) | Compose quick start, wizard, Ring / 2FA, ports |
| [Phone setup](docs/guide/phone.md) | PWA on iOS/Android, push, talk, snooze |
| [Exposing](docs/guide/exposing.md) | HTTPS, proxies, Tailscale, security |
| [Environment reference](docs/configuration/environment.md) | Every env var, WebRTC, VAPID files |
| [Updating & backups](docs/guide/updating.md) | Upgrades + what to back up |
| [Troubleshooting](docs/troubleshooting.md) | Live view, push, iOS, token expiry |
| [FAQ](docs/faq.md) | Subscription, devices, privacy, credits |

German translations for older pages live under [`docs/de/`](docs/de/). New English guides above are the source of truth until DE catches up.

---

## Features

- **Live streams** — WebRTC, MSE or MJPEG via go2rtc
- **Snapshot previews** on camera cards before you open a stream
- **Person detection** badges in the event feed
- **Motion & ding recording** — clips on disk, per-type toggles and retention
- **Recordings browser** — play and delete clips from the UI
- **Push notifications** — Web Push, plus optional ntfy / Gotify
- **Two-way talk** (beta) — microphone over HTTPS (see Settings)
- **Auto-discovery** — cameras from MQTT added to go2rtc automatically
- **Password protection** — set during setup (skipping needs an explicit confirmation), bcrypt-hashed
- **Device status** — battery and WiFi where Ring reports them
- **Ring login in the UI** — OAuth with 2FA, no hand-edited tokens
- **Home Assistant panel** — Ring-related entities in the sidebar
- **NAS-ready** — point `/videos` at a share via compose override
- **PWA** — installable on phone and desktop
- **Multi-arch** — amd64 and arm64

---

## openring vs the Ring app

| | Ring app, no subscription | Ring app + Ring Protect | openring |
|---|:-:|:-:|:-:|
| Live view | ✅ | ✅ | ✅ in any browser, installable as an app |
| Two-way talk | ✅ | ✅ | ✅ (beta) |
| Recorded clips | — | ✅ stored in Ring's cloud | ✅ on your own disk or NAS, kept as long as you like |
| Timeline of events with their clips | — | ✅ | ✅ |
| Notifications with a picture | — | ✅ | ✅ Web Push, ntfy or Gotify |
| Quiet hours, per-camera cooldown, snooze | partly | partly | ✅ |
| Home Assistant, MQTT, ntfy, Gotify | — | — | ✅ |
| Monthly cost | free | subscription | free |
| Who holds your recordings | — | Ring | you |

**Good to know**

- openring is **not a replacement for Ring's servers.** Your cameras still talk to Ring's cloud, and openring reaches them through [ring-mqtt](https://github.com/tsightler/ring-mqtt) with your Ring account. What it keeps local is the recordings, the event history and your settings.
- It uses Ring's **unofficial** API, the same one ring-mqtt and Home Assistant's Ring integration use. Ring can change that at any time and break things until the community catches up.
- Battery cameras wake up for every live view and recording, which costs battery, just as in the Ring app.
- No telemetry: openring does not phone home.

## Tested hardware

| Device | Status |
|---|---|
| Ring Video Doorbell 3 | ✅ Tested |
| Ring Video Doorbell (2nd Gen) | ✅ Reported working |

Other cameras supported by ring-mqtt should work: battery and wired doorbells, Stick Up, Spotlight and Floodlight cams, indoor cams. Tried yours? Please file a [device report](https://github.com/madmax755/ring-off/issues/new?template=device_report.yml), whether it worked or not.

---

## Quick start

### Prerequisites

| Requirement | Version |
|---|---|
| Docker | 24+ |
| Docker Compose | v2.20+ (plugin) |
| Ring account | any — subscription **not** required |

### 1. Clone

```bash
git clone https://github.com/madmax755/ring-off.git
cd ring-off
```

### 2. Start

```bash
docker compose up -d
```

This pulls the prebuilt multi-arch images (`ghcr.io/madmax755/ring-off-webapp` and `…-recorder`, amd64 + arm64) plus ring-mqtt, go2rtc and Mosquitto.

<details>
<summary>Build from source instead</summary>

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
```

The dev override builds webapp and recorder from this checkout and also publishes the internal ports on `127.0.0.1` for local development.
</details>

> **No config files to copy.** `config/go2rtc.yaml` is created on first start. There is no required `.env` for a basic install — ring-mqtt generates its own RTSP credentials and openring picks them up.

Optional: disable `go2rtc` or `recorder` with an inactive profile in `docker-compose.override.yml`:

```yaml
services:
  recorder:
    profiles: ["disabled"]
```

### 3. Open the UI

Go to **http://\<your-server-ip\>:8080** and follow the setup wizard (health checks → Ring sign-in → devices → cameras → alerts → optional password).

The refresh token is stored in `data/ring-mqtt/ring-state.json`. You only need to sign in once.

---

## Configuration

### Environment variables

Nothing is required for the default compose stack. Override variables under a service's `environment:` in `docker-compose.override.yml`.

| Variable | Default | Description |
|---|---|---|
| `TZ` | `UTC` | Timezone for clip filenames and logs |
| `WEBRTC_CANDIDATE_HOST` | host from the browser | Address(es) for WebRTC to port 8555 (comma-separated). Needed behind a reverse proxy on another host, or Tailscale MagicDNS |
| `WEBRTC_PORT` | `8555` | Published WebRTC port if remapped on the host |
| `STREAM_WAKE_TIMEOUT` | `60` | Seconds to wait for a battery camera to wake |
| `STREAM_LINGER_SECONDS` | `20` | Keep a stream warm after the last viewer leaves (`0` = stop immediately) |
| `MQTT_HOST` / `MQTT_PORT` | `mosquitto` / `1883` | Broker for webapp and recorder |
| `VIDEO_PATH` | `/videos` | Recordings folder inside the containers |
| `RTSP_HOST` | `ring-mqtt` | How the webapp reaches ring-mqtt RTSP |
| `GO2RTC_URL` | `http://go2rtc:1984` | go2rtc API (webapp and recorder) |

Full list: [`docs/configuration/environment.md`](docs/configuration/environment.md).

### Settings (web UI)

Recording toggles, clip duration/retention, notification URL, Web Push, dashboard password, Home Assistant URL/token, camera rename/hide — stored in `data/webapp/settings.json`.

### Ports

| Service | Port | Published | Purpose |
|---|---|---|---|
| webapp | **8080** | yes | UI + API |
| go2rtc | **8555** tcp+udp | yes | WebRTC media |
| go2rtc | 1984 | no | go2rtc API (proxied by webapp) |
| mosquitto | 1883 | no | MQTT |
| ring-mqtt | 8554 | no | RTSP |
| ring-mqtt | 55123 | no | ring-mqtt token UI (fallback only) |

Persistent data lives under `data/` (gitignored) and `config/go2rtc.yaml`.

---

## Security notes (exposing publicly)

The setup wizard asks for a dashboard password; skipping it takes an explicit confirmation. The password is not a hardened edge gateway.

If you expose it beyond your LAN:

1. **Put HTTPS in front** (reverse proxy or [Tailscale Serve](https://tailscale.com/kb/1312/serve)). Installable PWA, Web Push, and two-way talk need a secure context.
2. **Keep the dashboard password set** (Settings → Dashboard password, if you skipped it during setup).
3. **Do not publish** Mosquitto (1883), go2rtc's API (1984), or ring-mqtt's token UI (55123) to the internet. The broker allows anonymous access by default; the token UI has no auth.
4. Prefer a VPN / Tailscale over a raw public port when you can.
5. Keep the Docker socket **unmounted** on the webapp (default). Mounting it is root-equivalent on the host.

```bash
# Simplest private HTTPS on the Docker host:
tailscale serve --bg 8080
```

Then set `WEBRTC_CANDIDATE_HOST` to the host's Tailscale (and optionally LAN) IP, and set the dashboard HTTPS URL under **Settings → Notifications**.

---

## Updating

```bash
cd ring-off   # or whatever path you cloned to
git pull
docker compose pull
docker compose up -d
```

Keep local edits in `docker-compose.override.yml`, not in `docker-compose.yml`.

---

## Architecture

Five containers: **webapp** (FastAPI + React), **recorder** (ffmpeg clips), **ring-mqtt**, **mosquitto**, **go2rtc**. Only 8080 and 8555 are published by default. Details: [`docs/guide/architecture.md`](docs/guide/architecture.md).

---

## Development

```bash
# Infra + local image builds (publishes internal ports on localhost)
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build

# Backend hot-reload
cd webapp && pip install -r requirements.txt && ./dev.sh

# Frontend
cd webapp/frontend && npm install && npm run dev

# Tests
pip install -r webapp/requirements.txt -r recorder/requirements.txt -r requirements-dev.txt
pytest
cd webapp/frontend && npx tsc --noEmit
```

CI runs the backend tests, the frontend typecheck, lint, unit tests and production build, then builds and pushes `ghcr.io/madmax755/ring-off-webapp` and `ghcr.io/madmax755/ring-off-recorder` (the package names keep the historical `ring-off-*` slug). Tags `vX.Y.Z` publish `X.Y.Z`, `X.Y` and a release ZIP; `main` publishes `latest`.

---

## Contributing

Bug reports, device reports and pull requests are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md). Please report security problems privately as described in [SECURITY.md](SECURITY.md).

---

## Credits

openring is based on **[Ring Off](https://github.com/m4rcelnoel/ring-off)** by Marcel Gruber (MIT). Thank you for the original project.

### Core services

| Project | Purpose |
|---|---|
| [ring-mqtt](https://github.com/tsightler/ring-mqtt) | Ring ↔ MQTT + RTSP |
| [go2rtc](https://github.com/AlexxIT/go2rtc) | Live stream relay |
| [Eclipse Mosquitto](https://mosquitto.org) | MQTT broker |

### Stack

FastAPI, uvicorn, python-ring-doorbell, React, Vite, Tailwind, Radix/shadcn, ffmpeg — see the upstream README history and `LICENSE` for full attribution.

---

## License

MIT © 2026 Marcel Gruber  
MIT © 2026 Max Kendall

See [LICENSE](LICENSE).

> **Disclaimer:** This project is not affiliated with, endorsed by, or connected to Ring LLC or Amazon. Ring is a trademark of its respective owner.
