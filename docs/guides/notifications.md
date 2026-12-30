---
description: Set up Web Push or optional ntfy and Gotify alerts in openring, and configure event types, quiet hours and snooze.
---

# Push notifications

Two channels:

1. **Web Push** — alerts on this phone/computer (needs HTTPS + installed PWA on iOS).  
2. **ntfy / Gotify** — optional URL the **server** POSTs to.

<!-- TODO: screenshot — Settings → Notifications → This device -->

## Web Push (recommended on the phone)

1. Serve openring over **HTTPS** ([Exposing](/guide/exposing)).  
2. [Install as an app](/guide/phone).  
3. **Settings → Notifications** → set **Dashboard address** → **Enable on this device** → allow permission → **Send test**.

Keys live in `data/webapp/vapid.json` (auto-generated). **Back them up** or every device must re-subscribe after restore — [Updating & backups](/guide/updating#what-to-back-up).

| Event toggles (defaults on) | |
|---|---|
| Doorbell | Ding |
| Motion | Motion (with cooldown / person / mute options) |
| Person | Can alert even if general motion is off |
| Low battery | Below threshold (default 20%) |
| Connection lost | Device offline |

Each alert is titled with the camera name. Tapping it opens that camera live, with the **Talk** button ready if two-way talk is on; **See event** opens the event in the timeline with its clip. A doorbell alert is sent at once, and a picture is added a few seconds later when the camera is awake anyway (it is never woken just for a picture).

With [**Known faces → Recognize visitors**](/configuration/settings#known-faces) on, a motion or person alert can say “Looks like Max is at the door”. A ring can say “Looks like Max rang the doorbell”. If the match comes later, Web Push updates the same alert quietly. Without a clear match, the usual alert text stays in place.

If you use **ntfy or Gotify**, motion alerts wait up to 20 seconds for a picture and a name. Rings go out immediately. If a match arrives after the message, openring sends a low-priority follow-up. Updates stop one minute after the visit began. Names can appear on lock screens and are visible to anyone with access to the topic or app.

Also: **quiet hours**, **muted cameras**, and **snooze** — [Phone setup → Snooze](/guide/phone#snooze) and [Settings](/configuration/settings#notifications).

## ntfy

Free public topics on [ntfy.sh](https://ntfy.sh) (or your own server).

1. Subscribe in the ntfy app to a long random topic name.  
2. Paste into **Settings → Notification URL**:

```
https://ntfy.sh/your-secret-topic
```

::: warning Topic names are passwords
Anyone who knows a public topic can read it.
:::

## Gotify

Self-hosted. Create an app, then:

```
https://gotify.yourhost.com/message?token=YOUR_APP_TOKEN
```

## Test

Wizard **Alerts** step, or **Settings → Run setup again** → send test. For ntfy/Gotify the HTTP call leaves from the **server**, so that host must reach the URL.

Nothing arriving? [Troubleshooting](/troubleshooting#push-notifications-are-not-delivered).
