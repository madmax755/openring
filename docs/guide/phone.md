# Phone setup

Install openring like an app, get doorbell alerts, and use two-way talk.

::: tip HTTPS first
On a real phone (not `localhost`), **install**, **Web Push**, and **microphone** need HTTPS. See [Exposing openring](/guide/exposing).
:::

<!-- TODO: screenshot — Add to Home Screen on iOS -->
<!-- TODO: screenshot — Install app on Android Chrome -->
<!-- TODO: screenshot — Snooze control on the bottom bar -->

## iPhone / iPad (Safari)

1. Open openring in **Safari** over **https://…** (not Chrome’s share sheet for “Add to Home Screen”).
2. Tap **Share** → **Add to Home Screen** → Add.  
3. Open openring **from the Home Screen icon** (standalone). The browser tab alone is not enough for reliable Web Push.
4. **Web Push needs iOS 16.4 or later**, and the app must be installed as above.
5. In the installed app: **Settings → Notifications → Enable on this device**, allow the system permission prompt, then **Send test**.

If Settings shows an “Add to Home Screen” guide instead of Enable, you are still in the browser tab — install first, then reopen from the icon.

## Android (Chrome)

1. Open openring over **https://…** in Chrome.  
2. Use the browser menu **Install app** / **Add to Home screen**, or **Settings → Install openring** when Chrome offers an install prompt.  
3. **Settings → Notifications → Enable on this device**, accept the permission, **Send test**.

## Dashboard address

Under **Settings → Notifications**, set **Dashboard address** to the HTTPS URL you use on the phone (there is a “Use this address” button when it matches the current origin).

That URL is used for notification deep links and, when it is `https://…`, as the VAPID JWT `sub` claim. See [Push notifications](/guides/notifications) and [Environment — VAPID](/configuration/environment#vapid-and-push-files).

## Two-way talk (microphone)

1. Complete **Settings → Two-way talk** (a separate Ring sign-in for go2rtc’s talk connection).  
2. Open a camera’s large live view and use **Talk** (hold on phone, click on desktop).  
3. The browser will ask for **microphone** permission.  
4. If you see a message about needing a secure connection, you are on plain HTTP — switch to HTTPS.

Talk uses `window.isSecureContext`; there is no workaround in the app.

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
