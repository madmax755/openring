# Environment variables

**None are required** for the default Compose stack. Set overrides under `environment:` in `docker-compose.override.yml`, then `docker compose up -d`.

::: tip Same variable on two services?
Where both **webapp** and **recorder** read a name (`TZ`, `STREAM_WAKE_TIMEOUT`, `MQTT_*`, `VIDEO_PATH`, …), set it on **both** or they disagree.
:::

`TZ` can also come from a shell `.env` next to `docker-compose.yml` (`TZ=Europe/London docker compose up -d`).

## Commonly changed

| Variable | Service | Default | Meaning |
|---|---|---|---|
| `TZ` | webapp, recorder | `UTC` | Timezone for clip filenames and logs |
| `WEBRTC_CANDIDATE_HOST` | webapp | _(empty)_ | Extra host(s)/IP(s) for WebRTC ICE — see [WebRTC](#webrtc) |
| `WEBRTC_PORT` | webapp | `8555` | Host port browsers use for WebRTC (if you remap 8555) |
| `STREAM_WAKE_TIMEOUT` | webapp, recorder | `60` | Seconds to wait for a camera to start streaming |
| `STREAM_LINGER_SECONDS` | webapp | `20` | Keep a stream warm after the last viewer leaves (`0` = stop immediately) |
| `EVENT_MERGE_WINDOW` | webapp, recorder | `60` | Seconds from the start of an event within which further motion or a ring on the same camera joins it: one visit is one event and, where possible, one clip. `0` keeps them separate. Set on **both** services. |
| `MQTT_HOST` / `MQTT_PORT` | webapp, recorder | `mosquitto` / `1883` | Broker address |
| `VIDEO_PATH` | webapp, recorder | `/videos` | Recordings directory **inside** the container |

### `TZ`

```bash
echo "TZ=Europe/London" > .env
docker compose up -d
```

## WebRTC {#webrtc}

Live video uses go2rtc on port **8555** (TCP+UDP). After WebRTC answer, the webapp injects ICE **host** candidates.

| Behaviour | Detail |
|---|---|
| Always | Adds candidates for the browser’s `Host` / `X-Forwarded-Host` hostname, resolved from inside the webapp container |
| If set | `WEBRTC_CANDIDATE_HOST` **adds** more addresses (comma-separated); it does not replace the browser host |
| Unresolved name | Logged once; setup preflight warns — set `WEBRTC_CANDIDATE_HOST` to a reachable IP |

| Scenario | Example |
|---|---|
| LAN only | Leave unset |
| Tailscale HTTPS name | `WEBRTC_CANDIDATE_HOST=100.x.y.z` |
| Proxy on another machine | Docker host LAN IP as seen by clients |
| LAN + Tailscale | `192.168.1.20,100.x.y.z` |

See [Exposing openring](/guide/exposing#webrtc-candidate-host).

## VAPID and push files {#vapid-and-push-files}

Web Push uses a server keypair created on first use.

| Variable | Service | Default | Meaning |
|---|---|---|---|
| `VAPID_FILE` | webapp | next to settings → `vapid.json` | Private PEM + public key (mode `0600`). **Back this up.** Losing it issues a new keypair; phones must re-subscribe. |
| `PUSH_FILE` | webapp | next to settings → `push_subscriptions.json` | Device subscriptions |

In the default Compose layout that is:

- `data/webapp/vapid.json`  
- `data/webapp/push_subscriptions.json`  

**VAPID JWT `sub`:** if **Settings → Dashboard address** is an `https://` URL, that origin is used; otherwise the built-in default contact URL. An `http://` dashboard URL is **not** used as `sub`.

There are **no** env vars to paste VAPID keys by hand — only the file path. Generate/rotate by removing `vapid.json` (then re-enable push on every device).

## Stream connections

| Variable | Service | Default | Meaning |
|---|---|---|---|
| `RTSP_HOST` / `RTSP_PORT` | webapp, recorder | `ring-mqtt` / `8554` | How this process reaches ring-mqtt RTSP |
| `GO2RTC_RTSP_HOST` | webapp | `ring-mqtt` | Host written into `go2rtc.yaml` (must resolve **inside** go2rtc) |
| `RTSP_USER` / `RTSP_PASS` | webapp, recorder | empty | Fallback only; normally read from ring-mqtt `config.json` — **not** your Ring login |
| `GO2RTC_URL` | webapp, recorder | `http://go2rtc:1984` | go2rtc HTTP API |
| `GO2RTC_WS_URL` | webapp | `ws://go2rtc:1984` | go2rtc WebSocket (signalling) |
| `GO2RTC_CONFIG` | webapp, recorder | `/config/go2rtc.yaml` | Stream config file |
| `RING_MQTT_UI_PORT` | webapp | `55123` | Used by setup health checks |

## MJPEG fallback (webapp)

Software transcode for the MJPEG button. Defaults are sized for small SBCs.

| Variable | Default | Range / notes |
|---|---|---|
| `MJPEG_FPS` | `5` | 1–30 |
| `MJPEG_HEIGHT` | `480` | 0 = source height |
| `MJPEG_QUALITY` | `8` | ffmpeg `-q:v` (lower is better quality) |
| `MJPEG_MAX_PER_STREAM` | `2` | Concurrent viewers per stream; `0` = unlimited |
| `MJPEG_MAX_TOTAL` | `4` | Concurrent viewers total; `0` = unlimited |

## Two-way talk (webapp)

| Variable | Default | Meaning |
|---|---|---|
| `TALK_MAX_SECONDS` | `300` | Server-side cap on one talk connection |
| `TALK_CONNECT_TIMEOUT` | `90` | Seconds to wait for go2rtc to answer (includes waking a battery doorbell) |

The browser has its own, shorter limits: the mic is released after 1 minute of speaking and a session ends after 4 minutes.

## Files and paths

| Variable | Service | Default | Meaning |
|---|---|---|---|
| `RING_MQTT_CONFIG` | webapp, recorder | `/ring-mqtt-data/config.json` | ring-mqtt config (livestream credentials) |
| `RING_MQTT_STATE` | webapp | next to config → `ring-state.json` | Ring refresh token |
| `SETTINGS_FILE` | webapp, recorder | `/app/data/settings.json` | UI settings |
| `EVENTS_FILE` | webapp | next to settings → `events.json` | Event feed |
| `SNAPSHOT_DIR` | webapp | `…/snapshots` | Camera thumbnails |
| `THUMB_DIR` | webapp | `…/thumbnails` | Event notification thumbnails |
| `SESSIONS_FILE` | webapp | `…/sessions.json` | Dashboard login sessions |
| `SECRET_FILE` | webapp | `…/secret.key` | HMAC for public thumb URLs |
| `TALK_AUTH_FILE` | webapp | next to settings → `talk-auth.json` | Two-way talk Ring token / camera map |
| `STATIC_DIR` | webapp | `static` | Built frontend (optional in dev) |

## Rarely needed

| Variable | Service | Default | Meaning |
|---|---|---|---|
| `RING_CONTAINER` | webapp | `ring-mqtt` | Docker restart target if socket mounted |
| `GO2RTC_CONTAINER` | webapp | `ring-go2rtc` | Same for go2rtc |
| `APP_VERSION` | webapp | from image / package.json | Version shown in UI and Ring User-Agent |

::: info ring-mqtt
Configured via `data/ring-mqtt/config.json`, not these variables. `config/ring-mqtt-init.sh` fills missing fields on start. Other broker: [Existing MQTT broker](/guides/mqtt-broker).
:::
