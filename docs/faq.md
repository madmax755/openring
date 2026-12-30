---
description: Answers about using openring without Ring Protect, supported Ring devices, where recordings are stored, and how openring connects to Ring.
---

# FAQ

Short answers. Details live in the linked guides.

## Is openring official Ring software?

**No.** openring is an unofficial, community / self-hosted project. It is **not affiliated with, endorsed by, or sponsored by Ring LLC or Amazon.** “Ring” is a trademark of its respective owner.

## Do I need a Ring Protect subscription?

**No.** A normal free Ring account is enough. Recordings, history, and notifications in openring are handled on **your** server, not via Protect.

## Which devices work?

Anything that works with [ring-mqtt](https://github.com/tsightler/ring-mqtt) is a candidate. Confirmed in practice:

| Device | Status |
|---|---|
| Ring Video Doorbell 3 | Tested |
| Ring Video Doorbell (2nd Gen) | Reported working |

Battery cameras, wired doorbells, and indoor/outdoor cams that ring-mqtt supports should work. If you verify another model, open an issue or PR.

## Do my cameras still talk to Ring’s cloud?

**Yes.** Ring cameras connect through Ring’s cloud; that cannot be bypassed. openring pulls video and events via **ring-mqtt** and stores clips, events, and settings only on your machine.

## Can multiple people use it?

There is **one shared dashboard password** (set during setup), not separate user accounts. Several browsers can stay logged in at once (each gets its own session cookie, up to 30 days). Everyone shares the same cameras, settings, and recordings.

## Where is my data? Is it private?

On the host under **`data/`** (and `config/go2rtc.yaml`):

| Path | Contents |
|---|---|
| `data/ring-mqtt/` | Ring refresh token (`ring-state.json`), ring-mqtt config |
| `data/webapp/` | Settings, events, VAPID keys, push subscriptions, sessions, snapshots |
| `data/videos/` | MP4 clips |
| `data/mosquitto/` | Broker persistence |

openring’s authors do not receive data from your install. If you expose the UI to the internet, **you** are responsible for HTTPS and access control — see [Exposing openring](/guide/exposing).

## How does this relate to ring-mqtt and Home Assistant?

- **ring-mqtt** is the bridge to Ring (MQTT + RTSP). openring runs it in Compose by default.  
- **Home Assistant** is separate: openring has no HA panel. ring-mqtt can still publish your devices to Home Assistant if you point both at the same MQTT broker — see [Existing MQTT broker](/guides/mqtt-broker).

openring does **not** replace the official Ring app or HA’s own Ring integrations; it is a focused self-hosted dashboard.

## Credit — where did this come from?

openring is Max Kendall’s fork of **[Ring Off](https://github.com/m4rcelnoel/ring-off)** by Marcel Gruber (MIT). Thank you to the upstream project and to [ring-mqtt](https://github.com/tsightler/ring-mqtt), [go2rtc](https://github.com/AlexxIT/go2rtc), and Mosquitto.

## Where do I get help?

- [Troubleshooting](/troubleshooting)  
- [GitHub issues](https://github.com/madmax755/openring/issues)
