# Development

## Branches

Open pull requests against `main`. CI runs on every pull request; images are only published from `main` and from version tags.

| Ref | CI | Image tag |
|---|---|---|
| pull request | backend tests, frontend typecheck, lint, unit tests, build | — (built, not pushed) |
| `main` | the same, with image builds in parallel, then push | `ghcr.io/…:main` and `:latest` |
| tag `v*` | the same, with image builds in parallel, then push | `:2.0.0`, `:2.0` + GitHub release with a ZIP |

See [CONTRIBUTING.md](https://github.com/madmax755/openring/blob/main/CONTRIBUTING.md) for the checklist.

## Build from source

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
```

This builds `webapp` and `recorder` from source and tags them `ring-off-webapp:dev` / `ring-off-recorder:dev`, and publishes the internal ports on `127.0.0.1`. The other services (`mosquitto`, `ring-mqtt`, `go2rtc`) are unchanged.

## Backend hot-reload

```bash
# Create the shared reply directory as your user before go2rtc mounts it.
mkdir -p data/webapp/replies
# Infrastructure only — the dev override publishes its ports on localhost
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d mosquitto ring-mqtt go2rtc

# Backend with hot-reload
cd webapp
uv run ./dev.sh
```

`dev.sh` wraps `uvicorn openring.app:app --reload --port 8080`. The defaults in `openring/config.py` are container paths (`/config`, `/videos`) and Docker host names (`mosquitto`, `go2rtc`) that don't resolve on a dev machine, so `dev.sh` points them at the repository's own `config/` and `data/` folders and at the ports `docker-compose.dev.yml` publishes on localhost.

The webapp image and `dev.sh` fetch checksum-pinned [OpenCV Zoo](https://github.com/opencv/opencv_zoo) weights and licenses for YuNet and SFace (about 39 MB). A checkout caches them in `webapp/models/`. To prepare them manually, run `uv run python -m openring.face_models` from `webapp/`. Matching runs offline.

Override any variable by exporting it first, e.g. `PORT=8081 ./dev.sh`. See [Environment variables](/configuration/environment) for the full list.


## Frontend hot-reload

```bash
cd webapp/frontend
bun install
bun run dev   # starts on :5173 with a proxy to :8080
```

## Tests

```bash
bun run check   # Ruff, ty, pytest, oxfmt, tsc, oxlint, Vitest and a production build
bun run test    # just pytest, in parallel across CPU cores
```

The suite runs without Docker, a broker or a Ring account: MQTT topic handling is driven through the real `on_message` callback with a stubbed connection, and every config path is redirected to a temporary directory. CI runs it alongside the image builds; images are published only after those checks pass.

## These docs

The documentation is built with [VitePress](https://vitepress.dev) from the Markdown files in `docs/`:

```bash
cd docs
bun install
bun run dev   # http://localhost:5173/openring/docs/
```

English pages live in `docs/`, German translations in `docs/de/` with the same file names. Pushing to `main` publishes the site via GitHub Pages.

## Built with

| Project | License | Purpose |
|---|---|---|
| [ring-mqtt](https://github.com/tsightler/ring-mqtt) | MIT | Ring → MQTT bridge + RTSP server |
| [go2rtc](https://github.com/AlexxIT/go2rtc) | MIT | Live view over its Ring source (WebRTC), RTSP relay for recordings |
| [Eclipse Mosquitto](https://mosquitto.org) | EPL-2.0 | MQTT broker |
| [FastAPI](https://fastapi.tiangolo.com), [uvicorn](https://www.uvicorn.org) | MIT, BSD | Backend |
| [python-ring-doorbell](https://github.com/python-ring-doorbell/python-ring-doorbell) | LGPL-3.0 | Ring API client & OAuth |
| [paho-mqtt](https://eclipse.dev/paho/), [httpx](https://www.python-httpx.org) | EPL-2.0, BSD | MQTT and HTTP clients |
| [ffmpeg](https://ffmpeg.org) | LGPL/GPL | Recording (recorder image) |
| [React](https://react.dev), [Vite](https://vitejs.dev), [Tailwind CSS](https://tailwindcss.com), [Radix UI](https://www.radix-ui.com) | MIT | Frontend |

The full list is in the [README](https://github.com/madmax755/openring#credits--open-source-libraries).
