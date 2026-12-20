# Troubleshooting

## Quick health check

```bash
docker compose ps
docker compose logs --tail=50 webapp
docker compose logs --tail=50 ring-mqtt
```

Or **Settings → Run setup again** → **Checks**.

---

## No live stream / black screen {#no-live-stream-black-screen}

1. **“Set up live view” on the card** — go2rtc has no Ring sign-in of its own yet (installs from before it was part of setup). Click it and sign in; **Sign in again** means Ring no longer accepts it. **Settings → Live view & talk** shows the state.
2. **The live view’s log** — `docker compose logs webapp | grep -i 'ring live view\|live view:'` and `docker compose logs go2rtc`. go2rtc **1.10.0** or newer is needed.
3. **Port 8555** reachable from the phone: **TCP and UDP**, at an address the browser can use. There is no fallback without WebRTC.
4. **`WEBRTC_CANDIDATE_HOST`** — if you use Tailscale MagicDNS, a public hostname, or a reverse proxy on another machine, set this to the Docker host’s Tailscale/LAN IP(s). Setup preflight warns when the browser host cannot be resolved inside the container. See [Exposing → WebRTC](/guide/exposing#webrtc-candidate-host).
5. **Firefox** needs its OpenH264 plugin for Ring’s H.264 video (go2rtc then reports “codecs not matched”).
6. **Battery cameras** can take 20–30 s (*Camera waking up…*); after a minute without a picture the card offers **Try again**.
7. go2rtc logs should show **both** WebRTC listeners (TCP and UDP on 8555).

### Connected with audio but zero video packets

Some Ring cameras answer with both H.264 and H.265, then send video only on
H.265 while go2rtc forwards an empty H.264 track ([go2rtc #1961](https://github.com/AlexxIT/go2rtc/issues/1961)).
If this affects your camera, try the optional build below. It limits the offer
to Ring to H.264 for **all** live Ring cameras on this server. Audio, other
sources and browser codec negotiation stay unchanged. Cameras that require
H.265 may fail with this option.

Merge this service into `docker-compose.override.yml` and run
`docker compose up -d --no-deps go2rtc` when no one is watching. The first
build downloads the pinned upstream source and compiles it locally.

```yaml
services:
  go2rtc:
    build: ./go2rtc
    image: ring-off-go2rtc:1.10.0-h264
    pull_policy: build
```

To return to stock go2rtc, remove those three settings and repeat the command.

## Battery drains while the dashboard is idle

Compare the doorbell's battery readings with the logs for the same time window. Run `docker compose logs --timestamps --since <start> --until <end> webapp go2rtc ring-mqtt recorder` with dates and an explicit time zone. The webapp logs when each live viewer starts and ends. go2rtc may continue holding the camera for `STREAM_LINGER_SECONDS` after the last viewer. The recorder's logs show when event clips started and finished. For the battery percentage, look for `batteryLevel` in ring-mqtt's `info/state` messages. Use the message's `lastUpdate` to tell when the doorbell produced that reading.

To measure idle drain, recharge the doorbell and compare its battery readings over a similar window with the openring stack stopped. Local recording and openring notifications pause while the stack is stopped. Ring's own app can still show the battery and feature power usage under **Power Settings**.

---

## Push notifications not delivered {#push-notifications-are-not-delivered}

### Web Push

1. Dashboard opened over **HTTPS**?  
2. **iOS:** app added to Home Screen, opened from the icon, **iOS 16.4+**?  
3. **Settings → Notifications → Enable on this device** and system permission allowed?  
4. **Dashboard address** set to your HTTPS origin?  
5. Did you restore a backup **without** `data/webapp/vapid.json`? New keys → every device must Enable again.  
6. Snooze / quiet hours / muted camera hiding the alert?

### ntfy / Gotify

```bash
docker exec ring-webapp python -c "import httpx; print(httpx.post('https://ntfy.sh/your-topic', content=b'test').status_code)"
```

The server must reach the URL. Check `docker compose logs webapp | grep -i notif`.

---

## iOS quirks

| Symptom | Likely cause |
|---|---|
| No “Enable on this device” | Still in Safari tab — Add to Home Screen, open icon |
| No pushes after Enable | iOS &lt; 16.4, or not standalone |
| Install / mic / push greyed out | Plain `http://` — need HTTPS |
| Talk asks for secure connection | Same — `isSecureContext` is false |

See [Phone setup](/guide/phone).

---

## Ring auth / token expiry {#ring-mqtt-is-waiting-for-a-ring-token}

**Symptom:** ring-mqtt logs mention no refresh token / waiting for Web UI on `:55123`. No cameras.

**Fresh install:** expected until you complete the wizard on port **8080**. Token → `data/ring-mqtt/ring-state.json`; init script restarts ring-mqtt within seconds.

**Later expiry / revoked token:**

```bash
docker compose logs ring-mqtt | grep -E "Ring API|token"
```

Sign in again: **Settings → Run setup again** → Ring step (2FA if required).

::: info File location
Token is in **`ring-state.json`**, not `config.json`.
:::

---

## Cameras missing on the dashboard

1. Ring sign-in done (above).  
2. ring-mqtt connected to MQTT (`Successfully connected to MQTT broker`).  
3. Topics present:  
   `docker exec ring-mosquitto mosquitto_sub -h 127.0.0.1 -p 1883 -t 'ring/#' -v -W 10`  
4. Cameras not disabled under **Settings → Cameras**.

---

## Recordings missing {#recordings-are-not-being-saved}

1. `docker compose logs recorder`  
2. Record-on-motion / ding enabled.  
3. Disk space — the recorder keeps **512 MB free** on the recordings volume. When space runs low it **deletes the oldest clips** to make room; it only skips a recording (log: `not recording`) when deleting clips would not free enough, e.g. something else filled the disk.  
4. NAS: **both** webapp and recorder must mount the same `/videos` path.  
5. One clip per camera at a time. A ring during the visit’s first clip is usually covered by that clip (`EVENT_MERGE_WINDOW`); a late event can start a follow-up. Check recorder logs for `no follow-up` vs `already recording`.

---

## ring-mqtt / Mosquitto startup issues

| Symptom | Fix |
|---|---|
| `Unable to connect to MQTT broker` | Restart ring-mqtt; check `mqtt_url` in `data/ring-mqtt/config.json` (`mqtt://mosquitto:1883`) |
| `Invalid URL` | Empty `mqtt_url` — same |
| Restart loop, no `config.json` | Need `config/ring-mqtt-init.sh` (current openring) or create a minimal config |
| Mosquitto can’t write log file | Remove `log_dest file` from `config/mosquitto.conf`, or fix ownership of the log dir |

---

## Still stuck?

[Open an issue](https://github.com/madmax755/ring-off/issues) with openring version, camera model, and relevant `docker compose logs`.
