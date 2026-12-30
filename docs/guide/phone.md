---
description: Install the openring web app on iPhone or Android, enable Web Push alerts, and set up two-way talk over HTTPS.
---

# Phone setup

Install openring like an app, get doorbell alerts, and use two-way talk.

::: tip HTTPS first
On a real phone (not `localhost`), **install**, **Web Push**, and **microphone** need HTTPS. See [Exposing openring](/guide/exposing).
:::

<!-- TODO: screenshot — Add to Home Screen on iOS -->
<!-- TODO: screenshot — Install app on Android Chrome -->
<!-- TODO: screenshot — Snooze control on the bottom bar -->

## iPhone / iPad (Safari)

1. Open openring in **Safari** over **https://…**.
2. Tap **Share** → **Add to Home Screen** → Add.  
3. Open openring **from the Home Screen icon**. iOS only delivers Web Push to the installed app, not a Safari tab.
4. **Web Push needs iOS 16.4 or later.**
5. In the installed app: **Settings → Notifications → Enable on this device**, tap **Allow** on the system prompt, then **Send test**.

If Settings shows the “Add to Home Screen” steps instead of **Enable on this device**, you are still in the Safari tab. Install first, then reopen from the icon.

If you tapped **Don’t Allow**, the button stays disabled. Re-allow in iOS **Settings → Notifications → openring**.

## Android (Chrome)

1. Open openring over **https://…** in Chrome.  
2. Use the browser menu **Install app** / **Add to Home screen**, or **Settings → Install openring** when Chrome offers an install prompt.  
3. **Settings → Notifications → Enable on this device**, accept the permission, **Send test**.

## Dashboard address

Under **Settings → Notifications → Links and other services**, set **Dashboard address** to the HTTPS URL you use on the phone. Open openring at that address and tap **Use this address (…)** to fill it in.

- It is where a tap on an **ntfy/Gotify** alert opens.  
- When it is `https://…`, it is also the VAPID `sub` claim for Web Push.  
- Web Push taps always open inside the app, whatever this is set to.

On plain HTTP, the Notifications screen shows an **Open the secure address** button when this field holds an `https://` URL.

## Two-way talk (microphone)

1. Talk uses the live view’s own connection (go2rtc’s Ring connection), so it works wherever the live view plays. If the card says **Set up live view**, do that first (one more Ring sign-in).  
2. On a playing live view (the card or the large view), use the talk button: **Hold to talk** on a touch screen (let go to listen), **Click to talk** with a mouse.  
3. Allow **microphone** access when the browser asks.  
4. Limits: the mic is released after 1 minute of speaking, and a microphone session ends after 4 minutes. Press again to carry on. While you speak, the doorbell’s sound is muted (no echo).

A message about needing a secure connection means the page is on plain HTTP (`window.isSecureContext` is false). Switch to HTTPS; the app has no workaround.

Saved replies (a named clip played through the doorbell) need the same HTTPS microphone permission to record. Playing one from the live view does not need the microphone.

## Snooze

Pause **all** alerts (doorbell included) without changing your usual rules.

| Where | Options |
|---|---|
| Bottom bar bell (phone) / header (desktop) | **1 hour**, **Until tomorrow morning**, or **Resume** |
| **Settings → Notifications → Snooze** | Same options |

Snooze is stored as `notify_snooze_until` (unix time) in settings. Max via API is seven days; the UI offers one hour or until morning.

Quiet hours and per-camera mute are separate — see [Settings](/configuration/settings#notifications).

## Optional: ntfy / Gotify

Web Push talks to this phone. You can **also** send server-side alerts to an ntfy topic or Gotify URL. That does not replace Web Push setup above — see [Push notifications](/guides/notifications).
