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
- **One event per visit** — motion walking up and the ring seconds later are one event (and usually one clip); `EVENT_MERGE_WINDOW` (default 60 s)
- **Motion & ding recording** — clips on disk, per-type toggles and retention
- **Recordings browser** — play and delete clips from the UI
- **Push notifications** — Web Push, plus optional ntfy / Gotify. A tap opens that camera live (Talk ready); **See event** opens the clip
- **Two-way talk** — microphone over HTTPS; **Talk** on the card live view and the large view (see Settings)
- **Auto-discovery** — cameras from MQTT added to go2rtc automatically
- **Optional password** — bcrypt login for the dashboard
- **Device status** — battery and WiFi where Ring reports them
- **Ring login in the UI** — OAuth with 2FA, no hand-edited tokens
- **Home Assistant panel** — Ring-related entities in the sidebar
- **NAS-ready** — point `/videos` at a share via compose override
- **PWA** — installable on phone and desktop
- **Multi-arch** — amd64 and arm64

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

### 2. Build and start

`docker-compose.yml` still lists historical upstream image names for deploy compatibility. **Do not treat those as openring releases.** Build the webapp and recorder from this repository:

```bash
docker build -t ring-off-webapp:local ./webapp
docker build -t ring-off-recorder:local ./recorder
```

Point Compose at those tags (Compose merges this file automatically; it is gitignored):

```bash
cat > docker-compose.override.yml <<'EOF'
services:
  webapp:
    image: ring-off-webapp:local
  recorder:
    image: ring-off-recorder:local
EOF

docker compose up -d
```

Alternatively, for a local/dev machine that can publish internal ports on localhost:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
```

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
| `EVENT_MERGE_WINDOW` | `60` | Seconds from the start of an event within which further motion or a ring on the same camera joins it: one doorbell visit is one event and, where possible, one clip. Set on webapp and recorder; `0` keeps them separate |
| `MQTT_HOST` / `MQTT_PORT` | `mosquitto` / `1883` | Broker for webapp and recorder |
| `VIDEO_PATH` | `/videos` | Recordings folder inside the containers |
| `RTSP_HOST` | `ring-mqtt` | How the webapp reaches ring-mqtt RTSP |
| `GO2RTC_URL` | `http://go2rtc:1984` | go2rtc API (webapp and recorder) |

Full list: [`docs/configuration/environment.md`](docs/configuration/environment.md).

### Settings (web UI)

Recording toggles, clip duration/retention, notification URL, Web Push, dashboard password, Home Assistant URL/token, camera rename/hide — stored in `data/webapp/settings.json`.

### Notifications

Alerts go to every device enabled under **Settings → Notifications** (Web Push) and, optionally, to an ntfy or Gotify URL.

Each alert is titled with the camera name. Tapping it opens that camera live, with the **Talk** button ready if two-way talk is on — after a ring the camera is already awake, so the picture comes up quickly; **See event** opens the event in the timeline with its clip instead. A doorbell alert is sent at once; a picture taken when the camera wakes is added to it a few seconds later (only while the camera is already awake for a recording or a viewer — it is never woken just for a picture). On ntfy the picture is attached as a link when a Dashboard address is set, otherwise uploaded; servers that refuse attachments still get the text.

Rules, all in the same settings section: doorbell, people and other motion separately; a per-camera motion cooldown; muted cameras; quiet hours in your own time zone, optionally letting the doorbell through; and **Snooze** (1 h or until morning), also reachable from the bottom bar.

Two-way talk is turned on per installation under **Settings → Two-way talk**, with one more Ring sign-in for go2rtc's own Ring connection. A **Talk** button then appears on the camera card's live view and in the large view: hold to talk on a phone, click on a computer. The live view of those cameras then also plays through go2rtc's Ring connection, so video, sound and your microphone share one Ring session and Talk starts at once; if that fails, the view falls back to ring-mqtt by itself. **Live view source → ring-mqtt only** in the same section keeps the live view on ring-mqtt (go2rtc 1.10.0 or newer is needed for the Ring-connection live view). See [docs/development/two-way-talk.md](docs/development/two-way-talk.md) for how it works, a test plan and how to turn it off again. Keep go2rtc's port 1984 unpublished: while someone watches or talks, go2rtc's API and error logs can contain the talk sign-in token.

### Ports

Only two ports are published. Everything else talks over the Docker network.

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

openring has an **optional** dashboard password. It is not a hardened edge gateway.

If you expose it beyond your LAN:

1. **Put HTTPS in front** (reverse proxy or [Tailscale Serve](https://tailscale.com/kb/1312/serve)). Installable PWA, Web Push, and two-way talk need a secure context.
2. **Enable password protection** in Settings.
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
docker build -t ring-off-webapp:local ./webapp
docker build -t ring-off-recorder:local ./recorder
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

CI builds and pushes `ghcr.io/madmax755/ring-off-webapp` and `ghcr.io/madmax755/ring-off-recorder` (image *names* still use the historical `ring-off-*` package slug). Production on this fork builds `:local` tags on the host and does not rely on pulling GHCR for deploy.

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
