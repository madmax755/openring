---
title: openring documentation
titleTemplate: false
---

# openring docs

Self-hosted Ring doorbell dashboard: live view, local recordings, push notifications, and two-way talk — without a Ring Protect subscription.

::: tip Not affiliated with Ring
openring is an **unofficial** community project. It is not affiliated with, endorsed by, or sponsored by Ring LLC or Amazon.
:::

![openring dashboard](https://madmax755.github.io/openring/webinterface.png)

<!-- TODO: screenshot — live camera card on a phone -->
<!-- TODO: screenshot — recordings list -->
<!-- TODO: screenshot — notification on lock screen -->

## Start here

| Page | What you’ll learn |
|---|---|
| [Installation](/guide/installation) | Requirements, Docker Compose quick start, first-run wizard, Ring login / 2FA, where clips live, ports |
| [Phone setup](/guide/phone) | Install as an app (iPhone & Android), notifications, microphone for talk, snooze |
| [Exposing openring](/guide/exposing) | HTTPS, reverse proxies (nginx / Caddy / Traefik), Tailscale, Cloudflare, security |
| [FAQ](/faq) | Official?, subscription?, devices, privacy, credit to upstream |

[AI reference (llms.txt)](https://madmax755.github.io/openring/llms.txt)

## Configure

| Page | What you’ll learn |
|---|---|
| [Environment variables](/configuration/environment) | Every env var, defaults, WebRTC candidate host, VAPID / push files |
| [Settings in the web UI](/configuration/settings) | Recording, alerts, password, cameras, quiet hours |
| [Ports & security](/configuration/ports) | What is published and what must stay closed |

## Day-to-day

| Page | What you’ll learn |
|---|---|
| [Live streaming](/guides/streaming) | The live view, its Ring sign-in, auto-start, battery safeguards |
| [Recording & NAS](/guides/recording) | Clips on disk or a network share |
| [Push notifications](/guides/notifications) | Web Push, ntfy, Gotify |
| [Updating & backups](/guide/updating) | Upgrade steps and what to back up (including VAPID keys) |

## Help

| Page | What you’ll learn |
|---|---|
| [Troubleshooting](/troubleshooting) | Live view, push, iOS quirks, Ring token expiry |
| [Architecture](/guide/architecture) | Containers and data folders |
| [Development](/development) | Building from source and tests |

## Tested hardware

| Device | Status |
|---|---|
| Ring Video Doorbell 3 | Tested |
| Ring Video Doorbell (2nd Gen) | Reported working |

Other cameras that work with [ring-mqtt](https://github.com/tsightler/ring-mqtt) usually work here too. Ring cameras still talk to the Ring cloud; openring stores clips, events and settings on **your** machine.
