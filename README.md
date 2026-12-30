# openring

openring is a free, open-source dashboard for Ring doorbells and cameras, licensed under MIT. Self-host it with Docker Compose for browser live view, local recordings triggered by motion or doorbell presses, push notifications, and two-way talk. It works with a free Ring account and requires no Ring Protect subscription.

openring is Max Kendall's fork of [m4rcelnoel/ring-off](https://github.com/m4rcelnoel/ring-off) (MIT).

> **No cloud lock-in for your clips and settings. Your data stays on your machine.**

![openring dashboard](image/webinterface.png)

**[Project site](https://madmax755.github.io/openring/) · [Online docs](https://madmax755.github.io/openring/docs/)** (VitePress sources under [`docs/`](docs/)):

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

- **Live view** — starts by itself when you open the dashboard; WebRTC through go2rtc's own Ring connection, picture, sound and talk on one session
- **Snapshot previews** on camera cards before you open a stream
- **Person detection** badges in the event feed
- **[Known faces](docs/configuration/settings.md#known-faces)** — match visitors locally, find their clips by name, and optionally play a saved reply when they arrive or ring
- **One event per visit** — motion walking up and the ring seconds later are one event (and usually one clip); `EVENT_MERGE_WINDOW` (default 60 s)
- **Motion & ding recording** — clips on disk, per-type toggles and retention
- **[Activity calendar](docs/guides/recording.md#find-a-recording)** — jump to a day, filter by camera or visitor, and play, bookmark or download clips
- **Push notifications** — Web Push, plus optional ntfy / Gotify. A tap opens that camera live (Talk ready); **See event** opens the clip
- **Two-way talk** (beta) — microphone over HTTPS; **Talk** on the card live view and the large view, on the live view's own connection
- **Auto-discovery** — cameras from MQTT added to go2rtc automatically
- **Password protection** — set during setup (skipping needs an explicit confirmation), bcrypt-hashed
- **Device status** — battery and WiFi where Ring reports them
- **Ring login in the UI** — OAuth with 2FA, no hand-edited tokens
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
| MQTT, ntfy, Gotify | — | — | ✅ |
| Monthly cost | free | subscription | free |
| Who holds your recordings | — | Ring | you |

**Good to know**

- openring is **not a replacement for Ring's servers.** Your cameras still talk to Ring's cloud, and openring reaches them through [ring-mqtt](https://github.com/tsightler/ring-mqtt) with your Ring account. What it keeps local is the recordings, the event history and your settings.
- It uses Ring's **unofficial** API, the same one ring-mqtt and Home Assistant's Ring integration use. Ring can change that at any time and break things until the community catches up.
- Battery cameras wake up for every live view and recording, which costs battery, just as in the Ring app.
- No telemetry: openring does not phone home.

## FAQ

### Does openring need a Ring Protect subscription?

No. A free Ring account is enough. The cameras still connect through Ring's cloud, and openring saves its own recordings on your server. See the [full FAQ](docs/faq.md).

### Where are recordings stored?

By default, openring saves MP4 clips under `data/videos/` on the Docker host. You can [store clips on a NAS](docs/guides/recording.md) by mounting a share as the recording directory.

### Does openring work on a Raspberry Pi?

Yes. The prebuilt Docker images support x86-64 (amd64) and arm64, including Raspberry Pi 4 and 5 running a 64-bit OS. See the [installation requirements](docs/guide/installation.md#requirements).

### Does openring support two-way talk?

Yes, in beta. Use **Talk** in the live view on a compatible device. The dashboard needs HTTPS and your browser needs microphone permission. See the [live streaming guide](docs/guides/streaming.md).

## Tested hardware

| Device | Status |
|---|---|
| Ring Video Doorbell 3 | ✅ Tested |
| Ring Video Doorbell (2nd Gen) | ✅ Reported working |

Other cameras supported by ring-mqtt should work: battery and wired doorbells, Stick Up, Spotlight and Floodlight cams, indoor cams. Tried yours? Please file a [device report](https://github.com/madmax755/openring/issues/new?template=device_report.yml), whether it worked or not.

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
git clone https://github.com/madmax755/openring.git
cd openring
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

The Ring sign-in signs in twice with the same email and password: once for ring-mqtt (events, snapshots, recordings) and once for go2rtc (the live view and talk). Ring may send a verification code for each. The tokens are stored in `data/ring-mqtt/ring-state.json` and `data/webapp/talk-auth.json`. You only need to sign in once.

---

## Configuration

### Environment variables

Nothing is required for the default compose stack. Override variables under a service's `environment:` in `docker-compose.override.yml`.

| Variable | Default | Description |
|---|---|---|
| `TZ` | `UTC` | Timezone for clip filenames and logs |
| `WEBRTC_CANDIDATE_HOST` | host from the browser | Address(es) for WebRTC to port 8555 (comma-separated). Needed behind a reverse proxy on another host, or Tailscale MagicDNS |
| `WEBRTC_PORT` | `8555` | Published WebRTC port if remapped on the host |
| `STREAM_WAKE_TIMEOUT` | `60` | Seconds the recorder (and an event's thumbnail) wait for a battery camera to wake |
| `STREAM_LINGER_SECONDS` | `20` | Keep a camera's Ring live session up after the last viewer leaves (`0` = stop immediately) |
| `EVENT_MERGE_WINDOW` | `60` | Seconds from the start of an event within which further motion or a ring on the same camera joins it: one doorbell visit is one event and, where possible, one clip. Set on webapp and recorder; `0` keeps them separate |
| `MQTT_HOST` / `MQTT_PORT` | `mosquitto` / `1883` | Broker for webapp and recorder |
| `VIDEO_PATH` | `/videos` | Recordings folder inside the containers |
| `RTSP_HOST` | `ring-mqtt` | How the webapp reaches ring-mqtt (setup checks) |
| `GO2RTC_URL` | `http://go2rtc:1984` | go2rtc API (webapp and recorder) |

Full list: [`docs/configuration/environment.md`](docs/configuration/environment.md).

### Settings (web UI)

Recording toggles, clip duration/retention, notification URL, Web Push, dashboard password, camera rename/hide, **Start live view automatically** — stored in `data/webapp/settings.json`.

### Notifications

Alerts go to every device enabled under **Settings → Notifications** (Web Push) and, optionally, to an ntfy or Gotify URL.

With [**Recognize visitors**](docs/configuration/settings.md#known-faces) on, motion and doorbell alerts can say “Looks like Max is at the door” or “Looks like Max rang the doorbell”. Web Push adds a late match quietly to the same alert. ntfy and Gotify get a low-priority follow-up if the first message has already gone out. Names can appear on lock screens and are visible to anyone who receives those messages.

Each alert is titled with the camera name. Tapping it opens that camera live, with the **Talk** button ready; **See event** opens the event in the timeline with its clip instead. A doorbell alert is sent at once; a picture taken when the camera wakes is added to it a few seconds later (only while the camera is already awake for a recording or a viewer — it is never woken just for a picture). On ntfy the picture is attached as a link when a Dashboard address is set, otherwise uploaded; servers that refuse attachments still get the text.

Rules, all in the same settings section: doorbell, people and other motion separately; a per-camera motion cooldown; muted cameras; quiet hours in your own time zone, optionally letting the doorbell through; and **Snooze** (1 h or until morning), also reachable from the bottom bar.

### Live view and talk

The live view plays through go2rtc's own Ring connection: video, the doorbell's sound and, when you press **Talk**, your microphone share one Ring session (go2rtc 1.10.0 or newer). It needs a Ring sign-in for go2rtc, separate from ring-mqtt's. The setup wizard does both; an install set up before this shows **Set up live view** on its camera cards instead of a player. **Settings → Live view & talk** shows its state and signs in again if Ring stops accepting it.

When the dashboard is open and visible, the live view starts by itself: the camera a link or notification named, otherwise the first one. Only one starts, because every live view wakes a battery doorbell. The live view closes when the tab goes into the background unless you are watching in Picture-in-Picture. It starts again when you come back. Battery cameras ask "Still watching?" after 5 minutes. Turn auto-start off under **Settings → Live view & talk → Start live view automatically**. **Talk** sits on the card's live view and in the large view: hold to talk on a phone, click on a computer.

ring-mqtt still delivers events, snapshots and battery/Wi-Fi status, and its stream is what the recorder records. See [docs/development/two-way-talk.md](docs/development/two-way-talk.md) for how it works and a test plan. Keep go2rtc's port 1984 unpublished: while someone watches, go2rtc's API and error logs can contain the live view's sign-in token.

### Ports

| Service | Port | Published | Purpose |
|---|---|---|---|
| webapp | **8080** | yes | UI + API |
| go2rtc | **8555** tcp+udp | yes | WebRTC media |
| go2rtc | 1984 | no | go2rtc API (used by the webapp) |
| mosquitto | 1883 | no | MQTT |
| ring-mqtt | 8554 | no | RTSP (recorder, via go2rtc) |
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
cd openring   # or whatever path you cloned to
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
bun run setup   # uv sync, then bun install for the frontend and docs
bun run check   # Ruff, ty, pytest · oxfmt, tsc, oxlint, Vitest, build
```

The backend is the `openring` package in `webapp/openring/` (one module per concern, routers in `routes/`), the dashboard is React + Vite in `webapp/frontend/`, and the recorder is `recorder/recorder.py`. Python is managed with [uv](https://docs.astral.sh/uv/), linted and formatted with Ruff and type-checked with ty; the frontend uses oxlint, oxfmt and strict TypeScript. See [CONTRIBUTING.md](CONTRIBUTING.md) for the architecture and workflow, and [`docs/development.md`](docs/development.md) for running it locally.

CI runs all checks on every pull request, then builds and pushes `ghcr.io/madmax755/ring-off-webapp` and `ghcr.io/madmax755/ring-off-recorder` (amd64 + arm64). Tags `vX.Y.Z` publish `X.Y.Z`, `X.Y` and a release ZIP; `main` publishes `latest`.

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
| [go2rtc](https://github.com/AlexxIT/go2rtc) | Live stream relay and automatic reply playback |
| [OpenCV Zoo](https://github.com/opencv/opencv_zoo) | YuNet face detection and SFace recognition |
| [Eclipse Mosquitto](https://mosquitto.org) | MQTT broker |

### Stack

FastAPI, uvicorn, python-ring-doorbell, React, Vite, Tailwind, Radix/shadcn, ffmpeg — see the upstream README history and `LICENSE` for full attribution.

---

## License

MIT © 2026 Marcel Gruber  
MIT © 2026 Max Kendall

See [LICENSE](LICENSE).

> **Disclaimer:** This project is not affiliated with, endorsed by, or connected to Ring LLC or Amazon. Ring is a trademark of its respective owner.
