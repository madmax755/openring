# Live-Streaming

Das Live-Bild läuft über **go2rtcs eigene Ring-Verbindung**: go2rtc spricht WebRTC mit Ring und mit deinem Browser, Bild und Ton der Klingel kommen also ohne Umwandlung an, und der **Talk**-Knopf hängt dein Mikrofon an dieselbe Verbindung. Die RTSP-Streams von ring-mqtt (über go2rtc) dienen den Aufnahmen und Ereignisbildern, nicht dem Live-Bild.

## Die Ring-Anmeldung des Live-Bilds {#live-sign-in}

go2rtc meldet sich getrennt von ring-mqtt bei Ring an (eigenes Token in `data/webapp/talk-auth.json`; Ring führt es unter Control Center → Authorized Client Devices). Der Einrichtungsassistent erledigt beide Anmeldungen mit derselben E-Mail und demselben Passwort; Ring schickt dabei eventuell einen zweiten Bestätigungscode. Bei einer älteren Installation zeigt jede Kamerakarte **Set up live view**, bis du dich einmal angemeldet hast. **Settings → Live view & talk** zeigt den Stand und bietet **Sign in again**, falls Ring die Anmeldung nicht mehr annimmt. Nötig ist go2rtc **1.10.0** oder neuer (wie mitgeliefert).

## So startet ein Stream {#how-a-stream-starts}

1. Ist das Dashboard offen und sichtbar, startet ein Live-Bild von selbst: die Kamera, die ein Link oder eine Benachrichtigung nennt, sonst die erste. Nur eine, denn jedes Live-Bild weckt eine Akku-Klingel; die anderen starten per **Watch live**. Abschalten unter **Settings → Live view & talk → Start live view automatically**.
2. Die Karte zeigt das letzte Vorschaubild mit den Schritten *Contacting Ring…*, *Camera waking up…* und *Connecting video…*. Nach einer Minute ohne Bild erscheint *The camera did not respond* mit **Try again**.
3. Bild und Ton kommen per WebRTC. Browser starten den Ton stumm; der Lautsprecher-Knopf schaltet ihn ein.

WebRTC-Video geht direkt vom Browser zu go2rtc auf Port **8555** (TCP und UDP). Die Signalisierung läuft über die Webapp auf Port 8080 (`/ws/ring`). Siehe [Ports & Sicherheit](/de/configuration/ports). Ohne erreichbaren Port 8555 gibt es kein Live-Bild; einen Ausweg ohne WebRTC gibt es nicht mehr.

Das Live-Bild endet sofort, wenn das Dashboard in den Hintergrund wechselt, etwa beim Sperren des Handys. Bild-in-Bild läuft bis zum Schließen weiter. Beim Zurückkehren startet das Live-Bild erneut, wenn der automatische Start aktiviert ist. Akku-Kameras fragen nach 5 Minuten **Still watching?**. Die Ring-Sitzung einer Kamera bleibt nach dem letzten Zuschauer noch `STREAM_LINGER_SECONDS` (20 s) bestehen.

## Gespeicherte Antworten {#saved-replies}

Unter **Settings → Saved replies** eine kurze Nachricht aufnehmen, benennen und im Live-Bild über den Sprechblasen-Knopf unten rechts durch die Klingel abspielen. Die Aufnahme liegt auf dem Server (`data/webapp/replies/`), höchstens 20 Sekunden.

## Automatische Erkennung {#auto-discovery}

Normalerweise musst du nichts einrichten. openring beobachtet MQTT und trägt jede Kamera automatisch in `config/go2rtc.yaml` ein. Stack starten, anmelden – nach wenigen Sekunden sind die Kameras da.

Umbenennen oder ausblenden geht unter **Settings → Cameras**, ganz ohne Dateien zu bearbeiten.

## Akku-Kameras {#battery-cameras}

Akku-Klingeln schlafen, um Strom zu sparen, und brauchen teils 20 Sekunden oder mehr bis zum ersten Bild; das Live-Bild zeigt solange *Camera waking up…*. Für Aufnahmen weckt der Recorder die Kamera über ring-mqtt und wartet bis zu `STREAM_WAKE_TIMEOUT` Sekunden (standardmäßig 60).

Braucht eine Kamera regelmäßig länger als eine Minute, erhöhe den Wert für den **Recorder** (die Webapp nutzt ihn für Ereignisbilder):

```yaml
# docker-compose.override.yml
services:
  webapp:
    environment:
      - STREAM_WAKE_TIMEOUT=90
  recorder:
    environment:
      - STREAM_WAKE_TIMEOUT=90
```

## Hinter einem Reverse Proxy {#behind-a-reverse-proxy}

Der Browser bekommt gesagt, dass er Port 8555 unter dem Hostnamen erreicht, mit dem du das Dashboard geöffnet hast. Das passt, solange der Proxy auf demselben Rechner wie der Stack läuft. Läuft er auf einem **anderen** Rechner, trage die IP des Docker-Hosts ein:

```yaml
services:
  webapp:
    environment:
      - WEBRTC_CANDIDATE_HOST=192.168.1.20
```

Port 8555 muss vom Browser direkt erreichbar sein; er wird nicht über HTTP weitergeleitet.

## go2rtc-Einträge von Hand {#manual-go2rtc-entries}

`config/go2rtc.yaml` von Hand zu bearbeiten ist nur für Sonderfälle gedacht, etwa Streams, die auf andere Hardware zeigen. Einträge, die openring nicht selbst angelegt hat, lässt es in Ruhe.

### Geräte-IDs finden {#finding-device-ids}

Beobachte MQTT für ein paar Sekunden:

```bash
docker exec ring-mosquitto mosquitto_sub -h 127.0.0.1 -p 1883 -t 'ring/#' -v -W 10
```

Achte auf Topics wie:

```
ring/<location-id>/camera/<DEVICE_ID>/motion/state ON
```

Trage jede `<DEVICE_ID>` in `config/go2rtc.yaml` ein:

```yaml
streams:
  haustuer: rtsp://ring-mqtt:8554/DEVICE_ID_live
  garten:   rtsp://ring-mqtt:8554/DEVICE_ID_live
```

Dann neu starten:

```bash
docker compose restart go2rtc webapp
```

::: info Zugangsdaten
Lass sie weg. Der interne RTSP-Server von ring-mqtt läuft ohne Anmeldung, solange in `data/ring-mqtt/config.json` kein `livestream_user` / `livestream_pass` gesetzt ist – und wenn doch, trägt openring sie automatisch (URL-kodiert) in deine Stream-URLs ein und hält sie aktuell. Es sind **nicht** deine Ring-Zugangsdaten.
:::

Kein Bild? Siehe [Kein Live-Bild / schwarzer Bildschirm](/de/troubleshooting#no-live-stream-black-screen).
