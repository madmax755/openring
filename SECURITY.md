# Security policy

openring runs on your own hardware and handles sensitive things: your Ring refresh token, live video from inside and outside your home, and recordings. Security reports are taken seriously.

## Reporting a vulnerability

**Please do not open a public issue.** Use GitHub's private reporting instead:

1. Go to the [Security tab](https://github.com/madmax755/ring-off/security) of this repository.
2. Click **Report a vulnerability**.

Include the affected version, what an attacker needs (same LAN, internet access to port 8080, a logged-in session…), and steps to reproduce. You should get a reply within a week. Once a fix is released you'll be credited in the changelog unless you'd rather not be.

## Supported versions

Only the latest release gets security fixes. Update with `git pull && docker compose pull && docker compose up -d`.

## Hardening your install

- **Set a dashboard password.** The setup wizard asks for one; you can skip it only after a warning.
- **Don't publish port 8080 to the internet as plain HTTP.** Use Tailscale or a reverse proxy with TLS — see [Exposing openring](docs/guide/exposing.md).
- **Keep the internal ports internal.** Mosquitto (1883) allows anonymous access, and ring-mqtt's token UI (55123) has no authentication. Neither is published by default.
- **Don't mount the Docker socket** into the webapp container. It is root-equivalent access to the host.
- **Keep `data/` private and backed up.** It contains your Ring token, Web Push keys and session secrets.

## Scope

openring relies on [ring-mqtt](https://github.com/tsightler/ring-mqtt), [go2rtc](https://github.com/AlexxIT/go2rtc) and [Eclipse Mosquitto](https://mosquitto.org). Please report vulnerabilities in those projects to them directly; if openring's configuration makes one exploitable, report that here.
