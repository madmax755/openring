# Settings in the web UI

Open **Settings** (gear). Stored in `data/webapp/settings.json` — applies immediately, no restart.

## Ring account

Shows whether ring-mqtt is signed in. **Run setup again** replays the [wizard](/guide/installation#setup-wizard) (re-check services or sign in to another account).

## Cameras

Rename or hide cameras. Hidden IDs are stored in `disabled_cameras`; names in `camera_names`.

## Video recording {#recording}

| Setting | Default | Notes |
|---|---|---|
| Record on Motion | on | |
| Record on Doorbell | on | |
| Clip Duration | 60 s | Clamped 10–300 |
| Clip Retention | 30 days | `0` = keep forever |

Clips: `data/videos/<device_id>/`. See [Recording & NAS](/guides/recording).

## Notifications {#notifications}

| Setting | Default | Notes |
|---|---|---|
| This device (Web Push) | Off | **Enable on this device** / **Send test** / **Disable on this device**. Needs HTTPS (and Home Screen install on iOS) — [Phone](/guide/phone) |
| Dashboard address | empty | Under *Links and other services*. Where a tap on an **ntfy/Gotify** alert opens. If it is `https://…` it is also the VAPID `sub` claim. Web Push taps open in the app regardless. |
| ntfy or Gotify URL | empty | Optional server-side channel, with **Send a test to this URL** |
| Notify on Motion / Doorbell / Person / Low battery / Connection lost | on (person on) | |
| Low battery threshold | 20% | |
| Motion cooldown | 5 min | Per camera between motion alerts |
| Quiet hours | off | Local start/end, optional “allow ding” |
| Muted cameras | none | Never alert |
| Snooze | off | Pause all alerts for a while — [Phone](/guide/phone#snooze) |

## Live view & talk

| Setting | Default | Notes |
|---|---|---|
| Ring sign-in for go2rtc | done by the setup wizard | Separate from ring-mqtt's; stored in `data/webapp/talk-auth.json`. **Set up live view** / **Sign in again** when missing or refused; **Remove sign-in** forgets it |
| Start live view automatically | on | `live_autostart`. When the dashboard is visible, start one live view: the camera a link named, otherwise the first |

Talk needs HTTPS for the microphone. See [Live streaming](/guides/streaming), [Phone](/guide/phone#two-way-talk-microphone) and the [design notes](/development/two-way-talk).

## Home Assistant

| Setting | Default | Notes |
|---|---|---|
| URL | empty | e.g. `http://homeassistant.local:8123` |
| Long-lived access token | empty | HA → Profile → Security |
| Entity filter | blank → `ring,doorbell` | Comma-separated match terms |

## App access {#access}

| Setting | Default | Notes |
|---|---|---|
| Password protection | off | bcrypt hash in settings; cookie sessions ~30 days |

One shared password; many concurrent sessions. Changing the password clears existing sessions. Use this if the UI is reachable beyond your LAN — plus HTTPS ([Exposing](/guide/exposing)).
