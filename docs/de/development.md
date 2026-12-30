# Entwicklung

## Branches {#branches}

Pull Requests gehen gegen `main`. Die CI läuft bei jedem Pull Request; Images werden nur von `main` und von Versions-Tags veröffentlicht.

| Ref | CI | Image-Tag |
|---|---|---|
| Pull Request | Backend-Tests, Frontend-Typecheck, Lint, Unit-Tests, Build | – (gebaut, nicht gepusht) |
| `main` | dasselbe, Image-Builds parallel, dann Push | `ghcr.io/…:main` und `:latest` |
| Tag `v*` | dasselbe, Image-Builds parallel, dann Push | `:2.0.0`, `:2.0` + GitHub-Release mit ZIP |

Die Checkliste steht in [CONTRIBUTING.md](https://github.com/madmax755/openring/blob/main/CONTRIBUTING.md).

## Aus dem Quellcode bauen {#build-from-source}

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d
```

Das baut `webapp` und `recorder` aus dem Quellcode und taggt sie als `ring-off-webapp:dev` / `ring-off-recorder:dev`. Die übrigen Dienste (`mosquitto`, `ring-mqtt`, `go2rtc`) bleiben unverändert.

## Backend mit Hot-Reload {#backend-hot-reload}

```bash
# Nur die Infrastruktur – der Dev-Override gibt ihre Ports auf localhost frei
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d mosquitto ring-mqtt go2rtc

# Backend mit Hot-Reload
cd webapp
pip install -r requirements.txt
./dev.sh
```

`dev.sh` ist ein Wrapper um `uvicorn openring.app:app --reload --port 8080`. Die in `openring/config.py` eingebauten Standardwerte sind Container-Pfade (`/config`, `/videos`) und Docker-Hostnamen (`mosquitto`, `go2rtc`), die auf einem Entwicklungsrechner nicht auflösen. `dev.sh` biegt sie auf die Ordner `config/` und `data/` im Repository und auf die Ports um, die `docker-compose.dev.yml` auf localhost freigibt.

Jede Variable lässt sich vorher exportieren, z. B. `PORT=8081 ./dev.sh`. Die vollständige Liste steht unter [Umgebungsvariablen](/de/configuration/environment).


## Frontend mit Hot-Reload {#frontend-hot-reload}

```bash
cd webapp/frontend
bun install
bun run dev   # läuft auf :5173 mit Proxy auf :8080
```

## Tests {#tests}

```bash
pip install -r webapp/requirements.txt -r recorder/requirements.txt -r requirements-dev.txt
pytest
```

Die Tests laufen ohne Docker, Broker oder Ring-Konto: Die MQTT-Verarbeitung wird über den echten `on_message`-Callback mit einer simulierten Verbindung getestet, und jeder Config-Pfad zeigt auf ein temporäres Verzeichnis. Die CI führt sie parallel zu den Image-Builds aus; veröffentlicht wird erst, wenn diese Checks bestanden sind.

## Diese Dokumentation {#these-docs}

Die Dokumentation wird mit [VitePress](https://vitepress.dev) aus den Markdown-Dateien in `docs/` gebaut:

```bash
cd docs
bun install
bun run dev   # http://localhost:5173/openring/docs/
```

Englische Seiten liegen in `docs/`, deutsche Übersetzungen in `docs/de/` mit denselben Dateinamen. Ein Push auf `main` veröffentlicht die Seite über GitHub Pages.

## Gebaut mit {#built-with}

| Projekt | Lizenz | Zweck |
|---|---|---|
| [ring-mqtt](https://github.com/tsightler/ring-mqtt) | MIT | Ring → MQTT-Brücke + RTSP-Server |
| [go2rtc](https://github.com/AlexxIT/go2rtc) | MIT | Live-Bild über die Ring-Quelle (WebRTC), RTSP-Relay für Aufnahmen |
| [Eclipse Mosquitto](https://mosquitto.org) | EPL-2.0 | MQTT-Broker |
| [FastAPI](https://fastapi.tiangolo.com), [uvicorn](https://www.uvicorn.org) | MIT, BSD | Backend |
| [python-ring-doorbell](https://github.com/python-ring-doorbell/python-ring-doorbell) | LGPL-3.0 | Ring-API-Client & OAuth |
| [paho-mqtt](https://eclipse.dev/paho/), [httpx](https://www.python-httpx.org) | EPL-2.0, BSD | MQTT- und HTTP-Clients |
| [ffmpeg](https://ffmpeg.org) | LGPL/GPL | Aufnahme (Recorder-Image) |
| [React](https://react.dev), [Vite](https://vitejs.dev), [Tailwind CSS](https://tailwindcss.com), [Radix UI](https://www.radix-ui.com) | MIT | Frontend |

Die vollständige Liste steht im [README](https://github.com/madmax755/openring#credits--open-source-libraries).
