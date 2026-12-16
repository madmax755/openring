# Contributing to openring

Thanks for helping. Bug reports, device reports and pull requests are all welcome.

## Reporting things

- **A bug** — open a [bug report](https://github.com/madmax755/ring-off/issues/new?template=bug_report.yml). Include your openring version (Settings → About), the camera model, and the relevant lines from `docker compose logs`.
- **Your camera works (or doesn't)** — a [device report](https://github.com/madmax755/ring-off/issues/new?template=device_report.yml) helps grow the tested hardware list. Reports on two-way talk are especially useful.
- **A security problem** — please don't open an issue. See [SECURITY.md](SECURITY.md).
- **Questions and ideas** — use [Discussions](https://github.com/madmax755/ring-off/discussions).

Before posting logs, **remove tokens and passwords**. `data/` holds your Ring refresh token, and RTSP URLs can contain credentials.

## Development setup

```bash
# Build webapp and recorder from source; publishes internal ports on 127.0.0.1
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build

# Backend with hot-reload (needs the infrastructure above)
cd webapp && pip install -r requirements.txt && ./dev.sh

# Frontend with hot-reload, proxying to the backend on :8080
cd webapp/frontend && npm ci && npm run dev
```

More detail is in [docs/development.md](docs/development.md).

## Before you open a pull request

CI runs all of these; running them locally first saves a round trip.

```bash
# Backend and recorder
pip install -r webapp/requirements.txt -r recorder/requirements.txt -r requirements-dev.txt
pytest

# Frontend
cd webapp/frontend
npx tsc --noEmit
npm run lint
npm test
npx vite build
```

Checklist:

- [ ] Tests for the behaviour you changed (backend in `tests/`, frontend next to the module as `*.test.ts`)
- [ ] A line in `CHANGELOG.md` under `[Unreleased]`, written for users
- [ ] Docs updated if you changed setup, configuration or a user-visible feature
- [ ] Tried on a real Ring device if you touched streaming, recording, talk or Ring sign-in — and say which model in the PR

## Project layout

| Path | What it is |
|---|---|
| `webapp/main.py` | FastAPI backend: API, auth, MQTT, go2rtc, notifications, Web Push |
| `webapp/talk.py` | Two-way talk via go2rtc's Ring source |
| `webapp/frontend/` | React + Vite + Tailwind dashboard (PWA) |
| `recorder/recorder.py` | Records clips on motion and doorbell events |
| `config/` | Mosquitto config and the ring-mqtt start-up script |
| `docs/` | VitePress documentation site |
| `site/` | Landing page |

## Style

- Python: match the surrounding code; comments explain *why*, not what.
- TypeScript: `npm run lint` must pass with no errors.
- Commit messages: a short imperative summary of what changes for the user.

## Releases

Maintainers bump `webapp/frontend/package.json`, move `[Unreleased]` in `CHANGELOG.md` to the new version, and push a `vX.Y.Z` tag. CI publishes the images and a GitHub release with the changelog section and a ZIP.

## Licence

By contributing you agree that your contribution is licensed under the [MIT License](LICENSE).
