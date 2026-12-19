# Contributing to openring

Thanks for helping. Bug reports, device reports and pull requests are all welcome.

## Reporting things

- **A bug** — open a [bug report](https://github.com/madmax755/ring-off/issues/new?template=bug_report.yml). Include your openring version (Settings → About), the camera model, and the relevant lines from `docker compose logs`.
- **Your camera works (or doesn't)** — a [device report](https://github.com/madmax755/ring-off/issues/new?template=device_report.yml) helps grow the tested hardware list. Reports on two-way talk are especially useful.
- **A security problem** — please don't open an issue. See [SECURITY.md](SECURITY.md).
- **Questions and ideas** — use [Discussions](https://github.com/madmax755/ring-off/discussions).

Before posting logs, **remove tokens and passwords**. `data/` holds your Ring refresh token, and RTSP URLs can contain credentials.

## Development setup

You need [uv](https://docs.astral.sh/uv/), Node 20+, and Docker.

```bash
bun run setup          # uv sync (Python 3.11 env + dev tools), bun install for frontend and docs

# Infrastructure (broker, ring-mqtt, go2rtc) with ports on 127.0.0.1
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d mosquitto ring-mqtt go2rtc

# Backend with hot-reload on :8080
cd webapp && uv run ./dev.sh

# Frontend with hot-reload on :5173, proxying to the backend
bun run dev:frontend
```

Optional: `uvx prek install` (or `pre-commit install`) runs the formatters and linters on every commit.

More detail is in [docs/development.md](docs/development.md).

## Before you open a pull request

```bash
bun run check          # everything CI runs
bun run format         # fix formatting and auto-fixable lint first
```

| | Python (webapp, recorder) | Frontend |
|---|---|---|
| Format | Ruff format | oxfmt |
| Lint | Ruff, every rule except a short documented list | oxlint with type-aware rules (typescript, react, jsx-a11y, import, unicorn, promise) |
| Types | ty | tsc, strict, with `noUncheckedIndexedAccess` |
| Tests | pytest | Vitest |

A suppression (`# noqa: RULE`, `// oxlint-disable-next-line rule`) needs a reason on the same line, and only where fixing the code would be worse.

Dependencies: edit `webapp/pyproject.toml` or `recorder/pyproject.toml`, then `bun run lock`. That updates `uv.lock` and the hash-pinned `requirements.txt` the Docker images install; commit all three.

Checklist:

- [ ] `bun run check` passes
- [ ] Tests for the behaviour you changed (backend in `tests/`, frontend next to the module as `*.test.ts`)
- [ ] A line in `CHANGELOG.md` under `[Unreleased]`, written for users
- [ ] Docs updated if you changed setup, configuration or a user-visible feature
- [ ] Tried on a real Ring device if you touched streaming, recording, talk or Ring sign-in — and say which model in the PR
- [ ] Screenshots in the pull request for a non-trivial UI change (before and after; phone width when the layout is the phone's)

## Architecture

| Path | What it is |
|---|---|
| `webapp/openring/` | The backend, a FastAPI app (`openring.app:app`) |
| `webapp/frontend/` | React + Vite + Tailwind dashboard, installable as a PWA |
| `recorder/recorder.py` | Records a clip on motion and doorbell events |
| `config/` | Mosquitto config and the ring-mqtt start-up script |
| `tests/` | Backend and recorder tests (pytest) |
| `docs/`, `site/` | Documentation (VitePress) and landing page |

The backend is one module per concern; `routes/` holds one `APIRouter` per area and only translates HTTP to calls into the modules beside it.

| Module | Responsibility |
|---|---|
| `config` | Everything read from the environment, once, at start-up |
| `settings_store`, `storage` | `settings.json`; atomic and deferred file writes |
| `event_store`, `visits` | Events, device state and snapshots, in memory and persisted; one event per doorbell visit |
| `mqtt_bridge` | The MQTT connection to ring-mqtt and what its messages change |
| `ring_mqtt`, `ring_auth` | ring-mqtt's files and RTSP URLs; signing in to Ring |
| `go2rtc`, `discovery` | go2rtc's config and API; adding newly found cameras |
| `stream_holds`, `webrtc`, `mjpeg` | Waking cameras and keeping streams up; WebRTC candidates; the MJPEG fallback |
| `alerts`, `alert_rules` | Turning events into notifications; who is told, and when |
| `push`, `webhooks`, `thumbnails` | Web Push; ntfy and Gotify; event pictures |
| `security` | Password, sessions, login throttling, the auth middleware |
| `talk` | Two-way talk through go2rtc's Ring source |
| `wizard`, `recordings` | Setup checks; clips on disk |

Two conventions keep it testable: modules import each other as modules (`settings_store.load_settings()`, not `from … import load_settings`), so a test patches one place; and configuration is read only in `config`.

## Releases

Maintainers bump `webapp/frontend/package.json`, move `[Unreleased]` in `CHANGELOG.md` to the new version, and push a `vX.Y.Z` tag. CI publishes the images and a GitHub release with the changelog section and a ZIP.

## Licence

By contributing you agree that your contribution is licensed under the [MIT License](LICENSE).
