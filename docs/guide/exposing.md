# Exposing openring

How to reach the dashboard safely from phones away from home.

::: danger Do not publish plain HTTP to the internet
PWA install, Web Push, and the microphone for two-way talk need a **secure context** (HTTPS or localhost). The dashboard password is **not** a full edge firewall. Prefer a VPN (Tailscale) or a reverse proxy with TLS.
:::

## What must stay reachable

| Port | Protocol | Why |
|---|---|---|
| **8080** (or your proxy → webapp) | TCP | UI, API, WebSockets (`/ws/…`) |
| **8555** | **TCP and UDP** | Browser ↔ go2rtc WebRTC media. Often **not** behind the same HTTPS proxy — browsers dial this port directly. |

Do **not** publish Mosquitto (1883), go2rtc’s API (1984), or ring-mqtt’s token UI (55123) to the public internet.

## HTTPS is required for

- Installing openring as a PWA  
- Web Push to the phone itself  
- Two-way talk (microphone)

Over `http://lan-ip:8080` everything else still works; Settings explains what is missing.

## WebRTC candidate host (LAN / Tailscale / public) {#webrtc-candidate-host}

Live video ICE candidates always include the host from the browser’s request. Set **`WEBRTC_CANDIDATE_HOST`** on the **webapp** when that hostname is not a usable address for port 8555 (MagicDNS, reverse proxy on another machine, etc.). Comma-separated hosts/IPs are allowed — the browser ignores ones it cannot reach.

```yaml
# docker-compose.override.yml
services:
  webapp:
    environment:
      # Tailscale IP and/or LAN IP of the Docker host
      - WEBRTC_CANDIDATE_HOST=100.x.y.z,192.168.1.20
```

| Access pattern | Typical setting |
|---|---|
| Same LAN, `http://192.168.x.x:8080` | Leave unset |
| Tailscale Serve / MagicDNS HTTPS name | Set to the machine’s Tailscale IP (and LAN IP if useful) |
| HTTPS proxy on **another** host than Docker | Set to the Docker host’s IP as seen by clients |
| Remapped WebRTC port | Also set `WEBRTC_PORT` to the published host port |

Details: [Environment variables](/configuration/environment#webrtc).

## Tailscale (simplest private HTTPS)

On the Docker host:

```bash
tailscale serve --bg 8080
```

Open `https://<machine>.<tailnet>.ts.net`, set `WEBRTC_CANDIDATE_HOST` to the Tailscale IP, and under **Settings → Notifications** set the dashboard address to that HTTPS URL.

## Reverse proxy examples

Forward **WebSockets** for `/ws/` (events, live video signalling, talk). Keep **8555/tcp+udp** published on the Docker host (or forwarded separately) — WebRTC media does not go through these HTTP proxies.

### Caddy

```text
openring.example.com {
  reverse_proxy 192.168.1.20:8080
}
```

### nginx

```nginx
server {
  listen 443 ssl http2;
  server_name openring.example.com;
  # ssl_certificate / ssl_certificate_key …

  location / {
    proxy_pass http://192.168.1.20:8080;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
  }
}
```

### Traefik (label sketch)

```yaml
# On the webapp service — adjust to your Traefik setup
labels:
  - traefik.enable=true
  - traefik.http.routers.openring.rule=Host(`openring.example.com`)
  - traefik.http.routers.openring.entrypoints=websecure
  - traefik.http.routers.openring.tls.certresolver=letsencrypt
  - traefik.http.services.openring.loadbalancer.server.port=8080
```

After HTTPS works: set **Dashboard address** in Settings, install the PWA, enable push — see [Phone setup](/guide/phone).

## Cloudflare

- **Tunnel / proxy (orange cloud)** to port 8080 is fine for the UI.  
- **WebRTC on 8555** still needs a path to the Docker host (UDP+TCP). Cloudflare’s HTTP proxy does **not** replace that. Common patterns: split DNS / direct IP for 8555, or keep live view on Tailscale/LAN only.  
- If the browser opens a Cloudflare hostname the container cannot resolve into a usable ICE address, set `WEBRTC_CANDIDATE_HOST` to a reachable host IP.

## Security checklist

1. Prefer Tailscale or another VPN over a raw public port.  
2. Enable **Password protection** in Settings (bcrypt; one shared password; multiple browser sessions OK).  
3. Use HTTPS for anything beyond your LAN. The login cookie (`ring_session`, 30 days, `HttpOnly`, `SameSite=Lax`) is **not** flagged `Secure`, so over plain HTTP it travels unencrypted.  
4. Never mount the Docker socket on the webapp: it is root-equivalent access to the host, and openring does not need it ([Ports](/configuration/ports#docker-socket)).  
5. Do not publish the MQTT broker without a password.  
6. Keep `data/` (tokens, VAPID keys, settings) off public shares.

### Login lockout behind a proxy

After **10 wrong passwords in 5 minutes** from one client address, logins from that address are refused (HTTP 429) until the window passes. The address is the TCP peer the webapp sees. With the stock image, uvicorn only trusts `X-Forwarded-For` from `127.0.0.1`, so behind a reverse proxy in another container or on another host **every visitor shares the proxy's address**. Someone hammering the login can then lock everyone out for up to five minutes.

If that matters to you, uvicorn reads `FORWARDED_ALLOW_IPS` from the environment. Set it on the webapp to your proxy's IP so real client IPs are used. This is a uvicorn setting, not an openring one.

```yaml
services:
  webapp:
    environment:
      - FORWARDED_ALLOW_IPS=172.18.0.5   # your proxy's address as the webapp sees it
```

## Related

- [Phone setup](/guide/phone)  
- [Environment variables — WebRTC](/configuration/environment#webrtc)  
- [Troubleshooting — live view](/troubleshooting#no-live-stream-black-screen)
