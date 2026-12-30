---
description: Set up browser live view and two-way talk for Ring doorbells and cameras in openring, including the Ring sign-in for go2rtc.
---

# Live streaming

The live view plays through **go2rtc's own Ring connection**: go2rtc talks WebRTC to Ring and to your browser, so the doorbell's video and sound reach the browser without being transcoded, and the **Talk** button adds your microphone to the same connection. ring-mqtt's RTSP streams (re-streamed by go2rtc) are used for recordings and event pictures, not for the live view.

## The live view's Ring sign-in

go2rtc signs in to Ring separately from ring-mqtt (its own token in `data/webapp/talk-auth.json`, listed by Ring under Control Center → Authorized Client Devices). The setup wizard does both sign-ins with the same email and password; Ring may send a second verification code for go2rtc's. On an install set up before this, each camera card shows **Set up live view** until you sign in once. **Settings → Live view & talk** shows the sign-in's state and offers **Sign in again** if Ring stops accepting it. go2rtc **1.10.0** or newer is needed (the bundled version).

## How a stream starts

1. When the dashboard is open and visible, one live view starts by itself: the camera a link or notification named, otherwise the first one. Only one, because every live view wakes a battery doorbell; the others start with their **Watch live** button. Turn this off under **Settings → Live view & talk → Start live view automatically**.
2. The card shows the latest snapshot with the stages *Contacting Ring…*, *Camera waking up…* (Ring is waking the camera) and *Connecting video…*. A minute without a picture ends in *The camera did not respond* and **Try again**.
3. Video and sound arrive over WebRTC. Browsers start the sound muted; the speaker button turns it on.

WebRTC media goes straight from the browser to go2rtc on port **8555** (TCP and UDP). Signalling goes through the webapp on port 8080 (`/ws/ring`). See [Ports & security](/configuration/ports). There is no fallback that works without WebRTC: if 8555 is not reachable, the live view does not play.

A camera's Ring session is shared by everyone watching it and kept up for [`STREAM_LINGER_SECONDS`](/configuration/environment#commonly-changed) (20 s) after the last viewer leaves, so Stop then Play, closing the large view or a reload are instant.

## Battery safeguards

- The browser closes the live view as soon as the dashboard goes into the background, including when you lock your phone. Picture-in-Picture keeps playing until you close it. Coming back starts the live view again if auto-start is enabled.
- Battery cameras ask **Still watching?** after 5 minutes and stop a minute later unless you answer.
- **Stop** ends it; it stays stopped while the tab stays open in front of you.

## Auto-discovery

You normally don't configure anything. openring watches MQTT for cameras and adds each one to `config/go2rtc.yaml` automatically (for the recorder and the event pictures). Start the stack, sign in, and the cameras appear within a few seconds.

To rename or hide a camera, use **Settings → Cameras** — no file editing needed.

## Saved replies

Record a short message in **Settings → Saved replies**, give it a name, and play it through the doorbell from a playing live view. A speech-bubble button sits at the **bottom-right** of the picture (next to Talk). The clip is sent over the same talk connection as the microphone, so the live view must be playing first. Replies last up to 20 seconds and are stored on the server (`data/webapp/replies/`), so a recording made on a computer can be played from a phone.

## Battery cameras

Battery doorbells sleep to save power and can take 20 seconds or more to send the first frame; the live view shows *Camera waking up…* meanwhile. For recordings the recorder wakes the camera through ring-mqtt and waits up to [`STREAM_WAKE_TIMEOUT`](/configuration/environment#commonly-changed) seconds (60 by default). If a camera regularly needs longer than a minute, raise it for the recorder (the webapp uses it for event pictures):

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

## Behind a reverse proxy

The browser is told to reach port 8555 on the host name you opened the dashboard with. That works as long as the proxy runs on the same machine as the stack. If it runs on **another** machine, set the Docker host's IP:

```yaml
services:
  webapp:
    environment:
      - WEBRTC_CANDIDATE_HOST=192.168.1.20
```

Port 8555 must be reachable from the browser directly; it is not proxied over HTTP.

## Manual go2rtc entries

Editing `config/go2rtc.yaml` by hand is only for unusual setups. openring leaves entries it did not create alone. A stream that is not a Ring camera is listed on the dashboard but has no live view (the live view needs go2rtc's Ring source).

### Finding device IDs

Watch MQTT for a few seconds:

```bash
docker exec ring-mosquitto mosquitto_sub -h 127.0.0.1 -p 1883 -t 'ring/#' -v -W 10
```

Look for topics like:

```
ring/<location-id>/camera/<DEVICE_ID>/motion/state ON
```

Add each `<DEVICE_ID>` to `config/go2rtc.yaml`:

```yaml
streams:
  front_door: rtsp://ring-mqtt:8554/DEVICE_ID_live
  back_door:  rtsp://ring-mqtt:8554/DEVICE_ID_live
```

Then restart:

```bash
docker compose restart go2rtc webapp
```

::: info Credentials
Leave them out. ring-mqtt's internal RTSP server runs unauthenticated unless `livestream_user` / `livestream_pass` are set in `data/ring-mqtt/config.json` — and if they are, openring fills them into your stream URLs automatically (URL-encoded) and keeps them up to date. They are **not** your Ring account login.
:::

Streams not working? See [No live stream / black screen](/troubleshooting#no-live-stream-black-screen).

## Diagnose one phone

1. In **Settings → Diagnostics**, turn on **Debug mode**. This immediately
   restarts any active live views. Close Settings and reproduce the problem.
2. Return to **Diagnostics** after the timeout. Use **Share** to open the
   phone’s share sheet, or **Save file** to download a text file. If the
   browser opens the file, choose **Share → Save to Files**. File sharing
   may be unavailable on plain HTTP.
3. Turn off debug mode when finished. This stops capture and keeps the report
   available. **Clear** discards the events in this tab. Reloading or closing
   the page also discards them, so export first.

The file combines browser and app version details, playback events, WebRTC
statistics and server timings for this tab’s attempts. It keeps the latest
500 events and reports how many older events were dropped. Each attempt has
its own eight-character ID. Server timings come over the live signalling
connection, so a failure before it opens may leave only browser events.
The report excludes camera names, media, raw signalling and credentials.
Review it before sharing. A second file from a working phone on the same
camera can help isolate the problem.

The `?debug=1` URL shortcut also enables capture. Remove it before reloading
to leave diagnostics off. For additional server logs, replace `abcd1234` with
the ID from the card or report.

```sh
docker compose logs --since 15m webapp | grep 'live-debug abcd1234'
```

At the default INFO log level, the server records registration, the go2rtc
connection, its answer and the number of extra candidates sent. While the
signalling socket is open, the phone also sends status and counters every two
seconds for the first minute. The diagnostic samples exclude raw SDP, candidate
addresses, credentials and media. The last reading stays on screen.

- **ICE checking or failed** after the answer points to connection setup. Compare
  outgoing, incoming and rejected trickled candidates with the working device.
- **ICE connected or completed** with no increase in video packets suggests
  the media is not reaching the receiver.
- **Packets increasing, decoded stuck at zero** points to incomplete frames or
  a decoder problem. Compare codec, frames received and packet loss in the logs.
- **Decoded increasing** with a paused player or `NotAllowedError` points to
  playback. If the video has dimensions and is playing behind the spinner,
  check the player's first-frame detection.

A dash means the browser has not supplied that measurement. A nonzero
`blocked` count with `play=playing` means the muted retry succeeded.
