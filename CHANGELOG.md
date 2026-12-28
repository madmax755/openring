# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Visitor names in alerts** — with **Recognize visitors** on, motion and doorbell alerts can say “Looks like Max is at the door”. Web Push updates quietly. If the name comes later, ntfy and Gotify get a low-priority follow-up.
- **Activity calendar** — choose **All dates** to jump to a day. The calendar shows how many visits and recordings match your filters on each date.
- **Add face** — pause a recording, frame one face, and save it to a new or existing person. You can also use an event picture, camera snapshot or live view.
- **Known faces** — opt in under Settings to match doorbell and motion events locally. Filter activity and recordings by name and optionally play a saved reply for a visitor. Automatic playback needs live view and the updated go2rtc volume in `docker-compose.yml`.
- **Saved replies** — record a short named message in Settings → Saved replies and play it through the doorbell from the speech-bubble button at the bottom-right of a playing live view. Stored in `data/webapp/replies/`.

### Changed

- Activity loads faster with large recording libraries. Camera status updates no longer redraw unchanged timeline rows.
- Dashboard frontend now runs on React 19, lucide-react 1.x, and newer Radix UI packages.
- Frontend toolchain: Tailwind CSS 4 (Vite plugin, CSS-first theme), Vite 8, Vitest 5, TypeScript 7, and `tailwind-merge` 3.

### Fixed

- The English and German docs now load their styles, scripts, fonts, and logo from the current GitHub Pages URL. The homepage badge shows v2.0.0 in both languages.
- The dashboard now asks search engines to exclude its pages, including the login screen, from search results.
- **Start live view automatically** now enables Save when changed on its own and keeps your choice after a reload.
- Live view closes when the dashboard goes into the background, including when a phone locks. A late answer from an abandoned retry can no longer leave a Ring stream running after the last viewer leaves.
- Setup wizard: re-running setup on an install that already has a dashboard password no longer fails at the last step with "Current password is incorrect". The last step now offers **Keep current password and finish**, with an optional **Change password** that asks for the current password. **Continue without a password** is only shown when no password is set. The **Run setup again** confirmation now says that the password and Ring sign-in are kept.

## [2.0.0] - 2026-12-16

First release as **openring**, a fork of [Ring Off](https://github.com/m4rcelnoel/ring-off) by Marcel Gruber.

### Upgrading

**Coming from Ring Off:** the images now come from `ghcr.io/madmax755/ring-off-webapp` and `ghcr.io/madmax755/ring-off-recorder`. Point your clone at this repository (`git remote set-url origin https://github.com/madmax755/ring-off.git`), then `git pull && docker compose pull && docker compose up -d`. Your `data/` and `config/` carry over unchanged. If you pinned images in `docker-compose.override.yml`, update those names too.

Logs now come from Python's logging module, as `2026-12-16 20:21:03,295 INFO openring.go2rtc: …`; set `LOG_LEVEL=DEBUG` on the webapp or recorder for more. If you mounted the Docker socket into the webapp, remove the mount: nothing uses it any more, and the `RING_CONTAINER` and `GO2RTC_CONTAINER` variables are gone.

ring-mqtt, go2rtc and Mosquitto are now pinned (`5.9.3`, `1.10.0`, `2.0.23`) instead of following `latest`. If you had moved to a newer go2rtc by hand, pin it in `docker-compose.override.yml`.

Pull the updated `docker-compose.yml`: the recorder now mounts `./config` read-only and gets `GO2RTC_URL`/`GO2RTC_CONFIG`, so it can record through go2rtc. Without them it still works, using ffmpeg as before. Logins now persist in `data/webapp/sessions.json`; everyone is signed out once more by this update, and never again by later ones.

**The live view needs one more Ring sign-in.** It now plays only through go2rtc's own Ring connection (go2rtc 1.10.0, as in `docker-compose.yml`), which signs in to Ring separately from ring-mqtt. New installs do both in the setup wizard. On an existing install each camera card shows **Set up live view** until you sign in once (same Ring account; Ring may send a 2FA code). Events, snapshots, recordings and notifications keep working without it. The MJPEG fallback and the `MJPEG_*` variables are gone, and the webapp image no longer contains ffmpeg; remove `MJPEG_*` from `docker-compose.override.yml` if you set them (they are ignored).

If you open the dashboard by a name the webapp container cannot resolve (for example a Tailscale MagicDNS name such as `http://pi:8080`), set `WEBRTC_CANDIDATE_HOST` to the host's IP — or several, comma-separated. Without it, the live view cannot connect. The setup preflight now reports this.

The installable app, push notifications and two-way talk need the dashboard on **HTTPS** — see *HTTPS, the installable app and two-way talk* in the README (Tailscale Serve is enough). New files in `data/webapp/`: `vapid.json`, `push_subscriptions.json`, `secret.key`, `thumbnails/` and `talk-auth.json` (go2rtc's Ring sign-in for the live view). The webapp image gains `pywebpush` and `tzdata`.

### Added
- **Installable app (PWA)** — install Ring Off to the home screen on Android, iOS and desktop; it opens full-screen, keeps a small offline shell and offers *Update available — Reload* after an upgrade.
- **Push notifications to the phone itself** — enable per device in Settings → Notifications, with a device list and *Send test*. No ntfy needed (it still works alongside).
- **Notifications you can act on** — titled with the camera name; *View live* and *Play clip* buttons and taps open the camera's live view or the event in the timeline; a picture taken when the camera wakes is added to a doorbell alert in place a few seconds later; ntfy gets the picture and the same actions, Gotify a click link and image.
- **Alert rules** — doorbell, people and other motion separately, per-camera motion cooldown and mute, quiet hours in your own time zone (optionally letting the doorbell through), and *Snooze* for an hour or until morning from the bottom bar.
- **Event pictures in the timeline**, captured only while a camera is already awake.
- **Live view through go2rtc's own Ring connection** — video, the doorbell's audio and, with *Talk*, your microphone on one WebRTC connection and one Ring session (go2rtc 1.10.0 renegotiation), with no ring-mqtt transcode in between. It needs a second Ring sign-in for go2rtc: part of the setup wizard (same email and password, Ring's second code if it sends one), or **Set up live view** on a camera card. ring-mqtt keeps delivering events, snapshots, device status and the recorder's stream. Tested by the maintainer with a real doorbell; see `docs/development/two-way-talk.md`.
- **Two-way talk** — a *Talk* button on the card's live view and in the large view (hold on phones, toggle on desktop), half-duplex, at most 60 s per press and 4 minutes per microphone session.
- **The live view starts by itself** — when the dashboard is open and visible, one camera starts without a tap: the one a link or notification named, otherwise the first. A background tab still stops it after 30 s, and it starts again when you come back. Settings → Live view & talk → *Start live view automatically* (default on; `live_autostart` in `settings.json`).
- **Redesigned dashboard** — camera-first layout with a large live/snapshot hero, battery and Wi-Fi chips and last-activity time; light and dark themes (following the system, with a toggle); a connection-health indicator with an on-demand service check; reorganised settings with a sticky save bar and a test-notification button.
- **One activity timeline** — doorbell, motion and person events are listed together with the clip each one triggered, playable in place, grouped by day, filterable, with today's counts at a glance. `/api/recordings` gains `started`, the clip's start time.
- **Real stream progress** — the player shows *Contacting Ring…*, *Camera waking up…* and *Connecting video…* over the last snapshot, and the doorbell toast opens the live view.
- **Live sessions linger** — a camera's Ring live session stays up for `STREAM_LINGER_SECONDS` (20 s) after the last viewer, and all viewers of a camera share one session, so reopening, expanding or reloading no longer costs another full wake.
- **Snapshots refresh live** — new snapshots are pushed over the WebSocket and served with ETags.
- **One event per doorbell visit** — the motion of someone walking up and their ring seconds later are one event (`EVENT_MERGE_WINDOW`, 60 s from its start), labelled by the most important part (ring > person > motion) and listing what happened (`kinds`, `parts`). A ring after motion still alerts, replacing the motion notification; further motion in the visit does not. The recorder adds no second clip for a ring its running clip already showed for 30 s, and the timeline shows a visit as one row with all its clips — older duplicate ring/motion pairs included.

### Fixed
- **Doorbell clips missed the visitor** — the recorder started ffmpeg first and only then woke the camera; on a Raspberry Pi Zero ffmpeg alone took up to 10 s to start, so a clip began 14 s after the press. The recorder now wakes the camera the moment the event arrives and records through the already-running go2rtc, falling back to ffmpeg. Clips are written under a temporary name and renamed when complete, and are rewritten in the background for smooth seeking.
- **Recording right after another stream failed** — ring-mqtt answers 404 while a previous stream is still shutting down; the recorder's wake-up now retries within `STREAM_WAKE_TIMEOUT`.
- **The dashboard waited on go2rtc** — `/api/cameras` answers from `go2rtc.yaml` immediately; blocking disk, bcrypt and Docker work no longer stalls the server.
- **Hidden cameras were still recorded**, the retention sweep first ran an hour after start, a full disk stopped recording instead of dropping the oldest clips, the recorder crashed if the broker was not up yet, and ffmpeg errors logged the RTSP password.
- **A forgotten tab kept a battery doorbell streaming** — streams stop after 30 s in a hidden tab (not in Picture-in-Picture), and battery cameras ask *Still watching?* after 5 minutes.
- **Notifications named the device ID** instead of the camera's name.
- **Every update signed everyone out** — sessions are persisted (hashed, 0600), and discarded if the password is changed by hand.

### Removed
- **The Home Assistant panel** and its settings (URL, token, entity filter). A saved Home Assistant token is deleted from `settings.json` on the next save. ring-mqtt can still feed Home Assistant over MQTT; see the MQTT broker guide.

### Security
- **The setup wizard asks for a dashboard password** (at least 8 characters, entered twice). Continuing without one takes an explicit confirmation. The API refuses new passwords shorter than 8 characters; existing ones keep working.
- **The session cookie is marked `Secure`** when the dashboard is reached over HTTPS, directly or through a reverse proxy that sets `X-Forwarded-Proto`.

### Changed
- **Renamed to openring**, with its own images, documentation and issue tracker.
- **The backend is a package**, `webapp/openring/`, with one module per concern and a router per area, instead of one 4,000-line file. Diagnostics go through `logging` with levels.
- **Reproducible images** — Python dependencies are locked with uv and installed hash-pinned; the Docker SDK and the optional container restarts through the Docker socket are removed.
- **Strict tooling** — Ruff (all rules), ty and pytest for Python; oxlint with type-aware rules, oxfmt, strict TypeScript and Vitest for the frontend; `bun run check` runs what CI runs.
- **Pinned third-party images**, updated through Dependabot, so a new upstream release cannot break a working install on the next pull.
- **Two-way talk is marked beta** in Settings until it has been confirmed on more devices.
- **Contributor guide, security policy and issue templates** added.
- **Lighter on small hosts** — gzip for the UI and API; no transcoding in the webapp at all; the frontend loads its admin and panel code lazily; container health checks run every 30 s instead of 10.
- **Settings → Two-way talk is now Settings → Live view & talk**, showing the state of go2rtc's Ring sign-in and the auto-start switch.
- **The ring-mqtt live view** — `/ws/video`, go2rtc's `video-rtc.js` player and its `/proxy/go2rtc/` script proxy, and the webapp's RTSP wake-up session for viewers (added in 1.4.2; the recorder keeps its own). ring-mqtt's stream is now used only for recordings and event pictures.
- **The MJPEG fallback** — `/stream/<name>`, the WebRTC/MJPEG switch and `MJPEG_FPS`, `MJPEG_HEIGHT`, `MJPEG_QUALITY`, `MJPEG_MAX_PER_STREAM`, `MJPEG_MAX_TOTAL`. ffmpeg leaves the webapp image.
- From the unreleased talk feature: the separate talk connection (`/ws/talk`, `TALK_MAX_SECONDS`), the *Live view source* setting (`live_view_source`, dropped from `settings.json` on start) and the automatic fallback to ring-mqtt.
- The unused `aiofiles` requirement and ring-doorbell's `[listen]` extra.

## [1.4.2] - 2026-11-16

### Upgrading

Nothing to do: no configuration, ports or data change. If a camera regularly needs more than a minute to wake up, raise the new `STREAM_WAKE_TIMEOUT` (seconds, default 60) for the webapp and the recorder in `docker-compose.override.yml`.

This release fixes the known issue from 1.4.0 and 1.4.1, battery cameras that wake slowly and never streamed.

### Fixed
- **Slow-waking battery cameras never streamed** — go2rtc waits a fixed 5 seconds for ring-mqtt to answer an RTSP request, and its `#timeout=` option does not change that, but ring-mqtt answers only once the camera sends video: over 20 seconds for a battery doorbell that has to wake up. go2rtc gave up, ring-mqtt stopped the half-started stream, and every retry started over. The webapp now wakes the camera itself first, holding an RTSP session on ring-mqtt for up to `STREAM_WAKE_TIMEOUT` (60 s), and only then connects the player to go2rtc. The session lasts as long as someone watches and closes with the viewer — or with the webapp, so a crash cannot leave a camera streaming. If the viewer leaves while the camera wakes, waking is cancelled.
- **Recordings and the MJPEG fallback failed for the same cameras** — ffmpeg's socket timeout (15 s for the recorder, 30 s for MJPEG) also limited the wait for the stream to start. Both now use `STREAM_WAKE_TIMEOUT`.
- **The player stayed black while a camera woke up** — with no feedback for up to half a minute, a waking battery doorbell looked broken. The player now shows a spinner, then *Waking up the camera…* after 3 seconds, and after 75 seconds without a picture *The camera did not respond* with a **Try again** button. This works for WebRTC, MSE and the MJPEG fallback.
- **Webapp log messages appeared late or not at all** — Python buffered `print()` output in the container. The image now sets `PYTHONUNBUFFERED=1`.

## [1.4.1] - 2026-11-15

### Upgrading

**Reload the dashboard once after updating.** Earlier versions served `index.html` without cache headers, so a browser may still show the 1.4.0 interface until it is reloaded. From this version on, updates show up without that step.

Nothing else changes: no configuration, ports or data are affected.

### Fixed
- **Events, recordings and the HA panel were unreachable on phones** — the sidebar is hidden below 1024 px and nothing replaced it. Phones and narrow windows now get a bottom navigation bar that opens each panel full-screen. The layout also uses the dynamic viewport height, so mobile browser toolbars no longer cut off the bottom of the page, and toasts sit above the navigation bar.
- **Recordings could be deleted unseen on touch screens** — the play and delete buttons only appeared on hover, but stayed tappable while invisible. They are now always shown on touch devices and narrow screens, tapping a recording plays it, and deleting asks for confirmation.
- **Browsers kept showing the old UI after an update** — `index.html` was served without `Cache-Control`, so browsers cached it heuristically and loaded the previous bundle (or a blank page once it was gone). It is now revalidated on every load; hashed assets are cached permanently. After updating to this version, reload the page once.
- **Camera tiles became small in 1.4.0** — the grid switched to fixed three and four columns by window width, ignoring the sidebar, so two cameras showed as 256 px tiles next to empty space. Columns now follow the available space and the number of cameras: two cameras share the row (about 530 px each at 1440 px, 770 px at 1920 px), four still fit side by side on a wide screen, and each camera keeps its own aspect ratio.

### Changed
- **Documentation brought up to date with 1.4** — the architecture diagram now shows the real data flows (WebRTC media straight from the browser to go2rtc on 8555, the MJPEG fallback pulling RTSP from ring-mqtt, only 8080 and 8555 published). Removed steps that no longer work: opening go2rtc on `:1984`, `curl` in the webapp image, a `ring_token` field in `config.json`, and a broker patch that could empty `config.json`. Local changes, optional services and the ring-mqtt fallback UI are documented via `docker-compose.override.yml`, and the image tags are current.
- **Ring Video Doorbell (2nd Gen)** added to the compatible hardware list, reported working by a user.

### Known issues
- **Slow-waking battery cameras may not stream** — unchanged from 1.4.0; see the troubleshooting section of the README.

## [1.4.0] - 2026-11-15

### Upgrading

**Ports 1883, 1984, 8554 and 55123 are no longer published.** Only 8080 and 8555 are. If you point Home Assistant at the bundled broker, or open the go2rtc UI directly, re-add the mapping you need in `docker-compose.override.yml` (see the example file) — and set a Mosquitto password before exposing 1883.

**The Docker socket is no longer mounted.** Nothing needs it: after a Ring sign-in, `config/ring-mqtt-init.sh` restarts ring-mqtt inside its own container once the token appears. Uncomment the mount to get the old behaviour back.

For development against a host-run backend, `docker-compose.dev.yml` republishes the internal ports on `127.0.0.1`:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d
```

**Logged-in browsers are signed out once** — sessions are held in memory, so the update ends them. Sign in again with the same password.

**Anything that used ports 1883 or 8554 directly loses access** — Home Assistant pointed at the bundled broker, or Frigate/another NVR pulling `rtsp://<host>:8554/…`. Re-publish the port in `docker-compose.override.yml` (see the example file).

**Edited `docker-compose.yml`? Move your changes to `docker-compose.override.yml`** before `git pull`, or the pull stops with a merge error. See *Updating* in the README.

### Security

- **Internal ports are closed** — Mosquitto accepts anonymous connections and ring-mqtt's token UI has no authentication, so publishing them exposed every Ring topic and the RTSP streams to anyone on the network. Both, plus go2rtc's API, are now reachable only over the Docker network.
- **The Docker socket mount is gone** — it granted root-equivalent host access to the container that parses browser input. Its two uses are obsolete: go2rtc is updated over its REST API, and ring-mqtt is restarted from inside its own container when the wizard writes a token.
- **Login throttling** — ten failed attempts per five minutes locks a client out with a 429. Previously the bcrypt hash could be guessed at unlimited speed.
- **Sessions expire** — tokens now carry a 30-day expiry matching the cookie and are pruned as they lapse, instead of living in a set until the process restarted.
- **Changing the password requires the current one**, and doing so invalidates every existing session. A session alone used to be enough, so a borrowed browser could lock the owner out.
- **WebSockets now require a session** — Starlette's `BaseHTTPMiddleware` never sees WebSocket handshakes, so with a password set `/ws/events` (event history, device states) and `/ws/video` (live video) were still open to anyone. Both endpoints now check the session themselves and close with 1008 otherwise.
- **The go2rtc proxy is locked down** — `/proxy/go2rtc/` was outside the protected prefixes and forwarded any GET/POST to go2rtc, exposing its REST API (`/api/config` with the RTSP credentials, `POST /api/streams` to register arbitrary sources) without login. It now requires a session, only serves go2rtc's player scripts (`*.js`) via GET, and no longer forwards the session cookie upstream.
- **The video WebSocket encodes its `src` parameter** before building the upstream go2rtc URL, so `&`/`#` can no longer inject extra parameters.
- **Abandoned 2FA sessions are dropped after five minutes** — they hold the Ring email and password in plaintext in memory, and were previously kept until the process exited.

### Fixed
- **Cards without a cached snapshot logged a 404** — the card requested `/api/snapshot/<id>` for every camera although `/api/cameras` already reports `has_snapshot`; battery cameras in ring-mqtt's `Auto` mode, for example, have none until their first event. It now checks first, like the camera editor. Contributed by raidel-a in #1.
- **Camera tiles forced every feed into 16:9** — square "head-to-toe" doorbells were cropped. Tiles, the expanded view and the recording player now take each camera's real shape from its snapshot and live video (16:9 until known), and the grid shows up to four cameras per row on wide screens. Based on an idea and the grid change by wvbigdave in #3.
- **The NAS instructions only moved the recorder's folder**, so clips were saved to the NAS but the Recordings panel stayed empty. Both services must mount it; `docker-compose.override.yml.example` shows how.
- **Recordings stalled after the first frame in the browser** — clips were muxed with the MP4 index (`moov`) at the end of the file, behind all the media data. The recorder now writes them with `-movflags +faststart` (lossless). Clips recorded before this update keep the old layout. Contributed by wvbigdave in #2.
- **WebRTC never connected in the Docker setup** — go2rtc sits on a bridge network and only advertised its container IP and its STUN-discovered public IP with random ports, neither reachable from a browser on the LAN. The player fell back to MSE, which macOS hardware decoding rejects for Ring's H.264 after about a second: the stream "played briefly, then errored". The video proxy now adds ICE candidates for the published port 8555 on the host the browser used to open Ring Off (resolved server-side, `X-Forwarded-Host` respected). `WEBRTC_CANDIDATE_HOST` overrides it, e.g. behind a reverse proxy on another machine.
- **Closing a stream left the Ring livestream running** — the video proxy waited for both directions to finish, but once WebRTC is up go2rtc sends nothing more over the signaling socket, so the upstream session never closed. Either side ending now ends both.
- **The MJPEG fallback also kept it running** — the player rendered the MJPEG `<img>` while `video-rtc.js` was still loading, and Chrome keeps such a stream downloading after the image leaves the page, so its backend ffmpeg held the doorbell's livestream open after **Stop**. The player now waits for the script, and an MJPEG image aborts its request when removed. The livestream now ends about eight seconds after Stop.
- **Fresh installs hung on "Waiting for the first device…" forever** — ring-mqtt started without a token never re-reads its state file (its 60-second retry only covers a token that existed and failed), and since the Docker socket is gone nothing restarted it after the wizard saved the token. `config/ring-mqtt-init.sh` now watches for the token and restarts ring-mqtt via s6 within about three seconds.
- **The setup wizard's first step could never pass on a fresh install** — the ring-mqtt check probed the RTSP port, which ring-mqtt only opens after authenticating with Ring, so Continue stayed disabled ahead of the very sign-in step that would open it. The check now also accepts ring-mqtt's web UI port (55123).
- **Two recordings of the same camera at once** — a doorbell press publishes motion and ding together, and the duplicate check only saw a running ffmpeg, not one being started or waiting between retries. A camera is now marked busy for the whole recording job.
- **A non-UTF-8 MQTT payload crashed the recorder** — the exception escaped `loop_forever()`. Payloads are decoded leniently and a failure to start a recording is logged instead.
- **Range requests past the end of a clip returned 500** — they now return `416 Range Not Satisfiable`.
- **Deleting recordings accepted any file** in a camera folder (and the recordings root via `.`). Only `.mp4` clips inside a camera folder can be served or deleted.
- **`settings.json` and `events.json` are written atomically** — the recorder reads settings from another container on every event, and a read during a plain write fell back to defaults. A corrupt `settings.json` also no longer stops the webapp from starting.
- **Failed recordings were reported as saved** — the recorder never checked ffmpeg's exit code, so a refused RTSP connection or a stream that dropped instantly still logged `saved <clip>.mp4`, sometimes leaving a zero-byte file behind. Exit codes and the resulting file size are now both checked, the last line of ffmpeg's stderr is reported, and empty files are removed.
- **A failed recording was never retried** — Ring's livestream usually is not up the moment an event fires, so the one attempt could miss the event entirely. Three attempts are made, four seconds apart. A hung ffmpeg is also killed now: `-t` does not help when the input never opens.
- **Clip filenames used the container clock** — that is UTC unless told otherwise, so names disagreed with the timestamps shown in the UI. `TZ` is passed to the webapp and recorder (`TZ=Europe/Berlin docker compose up -d`, or set it in the compose file).
- **The event feed and camera thumbnails were wiped by every restart** — both lived only in memory, so updating the containers emptied the sidebar and left `/api/snapshot/<id>` returning 404 until ring-mqtt happened to republish. Events are stored in `data/webapp/events.json` and the latest JPEG per camera under `data/webapp/snapshots/`, and both are restored on start. Switching a camera off now also clears its stored state.
- **The Ring API was told the wrong version** — the User-Agent was the literal `ring-off/1.1` and had not moved since. It, the dashboard footer and the image now all come from one place: the frontend's `package.json`, copied into the backend image at build time and read from the checkout otherwise. Bumping a release means editing one number.
- **Home Assistant entities were filtered by a hardcoded German word** — the match list was `ring`, `doorbell` and `haustür`, the last taken from the author's own setup, where it matched nothing for anyone else and could not be changed. The terms are now a comma-separated setting (**Settings → Home Assistant → Entity Filter**), defaulting to `ring, doorbell`, matched against both entity ids and friendly names.
- **Ring sign-in no longer depends on a private attribute** — the refresh token was read from `auth._token`, an internal of python-ring-doorbell, while the constructor's token-updater callback was passed a no-op lambda. A routine dependency bump could have broken login silently. The callback now captures the token, with the old path kept as a fallback for older releases.

### Changed
- **Settings are cached** until `settings.json` changes on disk. The auth middleware read and parsed it on every single HTTP request — including every MJPEG frame — and the MQTT handler did the same per message. Hand-editing the file still works, via an mtime check.

### Known issues
- **Slow-waking battery cameras may not stream** — some battery doorbells take 20 seconds or more to deliver the first frame after a livestream is requested, while go2rtc gives up on the RTSP connection after a few seconds, so the player stays black. Cameras that wake faster are unaffected. This also affected 1.3.0.

## [1.3.0] - 2026-08-05

### Upgrading

**Update `docker-compose.yml` — new images alone are not enough.** Three changes live there, and skipping them leaves live video broken:

- go2rtc now mounts the `config` **directory** (`./config:/config:ro`) instead of the single `go2rtc.yaml` file, so a missing file no longer makes Docker create a directory in its place
- port 8555 is published as **both TCP and UDP** for WebRTC; only TCP was mapped before
- `RTSP_USER` / `RTSP_PASS` are gone from the service environments

```bash
git pull && docker compose up -d
```

**Delete `rtsp: listen: ':8555'` from `config/go2rtc.yaml` if it is there.** That line came from the old example, collides with go2rtc's WebRTC port and stops the WebRTC TCP listener from binding. Existing files are not rewritten automatically. Confirm with `docker compose logs go2rtc`, which should show both a `[webrtc] listen tcp` and a `[webrtc] listen udp` line.

`.env` is no longer read and can be deleted. Stream URLs holding `${RTSP_USER}` placeholders are repaired on start, and installs that already work skip the new setup wizard.

### Added
- **Guided setup wizard** — first run is now a walkthrough at `:8080` instead of a README checklist across two ports. It checks the services it depends on (naming the fix for each failure, and treating go2rtc and the recordings folder as optional), takes the Ring sign-in including 2FA, shows devices arriving over MQTT live, and lets each camera be named and switched on or off. Installs that were already working are adopted on startup so upgrading users are not sent back through onboarding; "Run setup again" in Settings replaces the old "Re-authenticate with Ring" button, which was wired to a flag nothing read and did nothing when clicked.
- **Camera names** — cameras can be given a real name instead of the generated `Camera 169F41`, both during setup and afterwards from **Settings → Cameras**, so changing a name never means re-running the wizard. The name is stored separately from the go2rtc stream id, so non-ASCII names survive: "Haustür" displays as written while the stream is `haustur`. Renaming re-registers the stream through go2rtc's API without a restart and the dashboard updates immediately; a camera switched off stays off rather than being re-added by auto-discovery on the next MQTT message.
- **Test notifications** — a "Send a test notification" button in the wizard and a shared delivery helper that returns the real HTTP status. A wrong ntfy or Gotify URL now says so on screen instead of failing into a log line nobody reads, which previously meant discovering it only when a real event was missed.
- **Test suite and CI gate** — 114 tests covering MQTT topic handling, go2rtc config generation and repair, RTSP URL construction, Ring token storage, settings validation, recordings path traversal and the auth middleware. They need no Docker, broker or Ring account. The build workflow now runs them, plus a frontend typecheck, before any image is published.

### Fixed
- **"Notify on connection lost" never fired** — the MQTT handler matched a six-segment topic ending in `availability`, but ring-mqtt publishes device availability to `${deviceTopic}/status`, which has five segments and ends in `status` (`devices/base-ring-device.js`). The branch was unreachable, so a device going offline produced no alert and `_device_availability` stayed empty. Found by the new test suite on its first run.
- **ring-mqtt crash-looped on every fresh deployment** — ring-mqtt 5.9.3 refuses to start when `/data/config.json` is absent ("No configuration file found… shutting down container"), and nothing in the project ever created it. The container therefore restarted forever, and the token setup UI on `:55123` — the very thing the README sends you to in order to produce that file — never came up. `config/ring-mqtt-init.sh` now writes a complete default config when none exists, using ring-mqtt's own schema.
- **The in-app Ring login never actually authenticated ring-mqtt** — `save_ring_token()` wrote the refresh token to `config.json`, but ring-mqtt reads it from `ring-state.json` (`lib/state.js` → `lib/ring.js`); `config.json` has no `ring_token` field at all. Signing in through the web UI appeared to succeed and flipped `ring_configured` to true, so the dashboard loaded — while ring-mqtt kept reporting "No refresh token was found" and no cameras ever appeared. The token is now written to the state file in ring-mqtt's schema, and `/api/status` reports on that file.
- **A failed 2FA code discarded the login session** — `/api/auth/ring/verify` popped the pending session before using it, so a mistyped verification code (or any error while saving the token) forced the user back to re-entering their email and password. The session is now kept until verification actually succeeds.
- **The `<video-rtc>` element was never registered** — `useVideoRtc` injected go2rtc's `video-rtc.js` as a script tag and then polled `customElements.get('video-rtc')` forever. That file only *exports* the `VideoRTC` class; the `customElements.define()` call lives in go2rtc's separate `video-stream.js`. The element therefore never registered, `rtcReady` never became true, and every camera silently rendered the MJPEG fallback instead — WebRTC never ran at all. The module is now imported and the element registered explicitly.
- **The stream URL was set as an attribute the player ignores** — `VideoRTC` starts its connection from a `set src()` property accessor and defines no `attributeChangedCallback`, but React 18 writes unknown custom-element props as attributes. The setter never ran, `wsURL` stayed undefined, and `onconnect()` returned early on every attempt. `src` is now assigned as a property via a ref.
- **Live video was always a black screen** — the `/ws/video` proxy forwarded the browser→go2rtc direction with `websocket.iter_bytes()`, but go2rtc's signaling protocol is JSON *text* frames. Starlette raises on a text message there, the bare `except` swallowed it, and the browser's WebRTC offer never reached go2rtc, so no stream was ever negotiated. The proxy now forwards whichever frame type actually arrives; verified by driving it with a real signaling exchange and receiving fMP4 media back.
- **go2rtc had no WebRTC TCP listener** — `config/go2rtc.yaml.example` set `rtsp: listen: ':8555'`, which collides with go2rtc's default WebRTC port. The TCP listener therefore failed to bind, leaving only a UDP candidate advertising the container's internal Docker IP, which no browser can reach. go2rtc's RTSP server now stays on its default port (unpublished — nothing needs it) and `:8555` is declared for WebRTC. `docker-compose.yml` publishes it as both TCP and UDP; previously only TCP was mapped, so even a working WebRTC setup could not use UDP.
- **The events WebSocket leaked a connection on every unmount** — the cleanup in `useEvents` cleared the reconnect timer before calling `ws.close()`, but `onclose` runs afterwards and scheduled a fresh 3-second reconnect that nothing cancelled. Each unmount left an orphaned socket reconnecting forever, two per React StrictMode double-mount in development.
- **Live events never reached the browser** — `broadcast()` performed an augmented assignment (`ws_clients -= dead`) on a module-level name, which made `ws_clients` a function local and raised `UnboundLocalError` on the loop above it, on every single call. Because the coroutine was only ever scheduled via `asyncio.run_coroutine_threadsafe()` and the resulting future was never awaited, the exception was swallowed silently. Motion/doorbell toasts and live battery/WiFi updates therefore never arrived — the dashboard only ever showed the snapshot of state sent when the WebSocket connected, so a page reload made it look like it worked. Background coroutines scheduled from the MQTT thread now log their failures instead of discarding them.
- **RTSP credentials came from the wrong place, in a form that could not work** — the webapp and recorder read `livestream_user`/`livestream_pass` from ring-mqtt's `config.json`, but go2rtc received `${RTSP_USER}`/`${RTSP_PASS}` from `.env`, and auto-discovery wrote those placeholders into `go2rtc.yaml`. The documented values (Ring account email and password) were never the credentials ring-mqtt's RTSP server expects — and an email address in the userinfo puts a second `@` in the URL, making it unparseable for both ffmpeg and go2rtc. All stream URLs are now built from ring-mqtt's own credentials with percent-encoding, omitting authentication entirely when ring-mqtt has none configured. Existing `go2rtc.yaml` entries, including ones still holding `${RTSP_USER}` placeholders, are repaired automatically on start and whenever the dashboard loads.
- **MJPEG fallback returned 404 whenever it was actually needed** — `/stream/{name}` resolved the device id only from go2rtc's `producers` list, which is empty unless the stream is already being viewed (go2rtc opens RTSP connections lazily). This is the same root cause fixed for `/api/cameras` in 1.2.2, which was never applied here. Both paths now share one `go2rtc.yaml` lookup, with producers kept as a fallback.
- **The backend could not start outside Docker** — `main.py` mounted `static/` unconditionally, a directory that only exists in the built image. Running `uvicorn main:app --reload` for backend development (as documented in the README) crashed on import, and because the reloader keeps the port bound, the vite dev proxy reported `ECONNREFUSED` rather than anything pointing at the real cause. The mount is now skipped when the directory is absent, and its location is overridable via `STATIC_DIR`.
- **A missing `config/go2rtc.yaml` broke go2rtc confusingly** — the file was bind-mounted individually, so if it had not been copied from the `.example` first, Docker silently created a *directory* in its place. go2rtc now mounts the `config` directory, and the webapp creates `go2rtc.yaml` on first start if it is absent.

### Added
- **`GO2RTC_RTSP_HOST`** — how go2rtc reaches ring-mqtt's RTSP server, separate from `RTSP_HOST`, which is how the webapp reaches it for its own MJPEG transcoding. They are identical in Docker (`ring-mqtt`) and differ only when the backend runs on the host for development, where writing `localhost` into `go2rtc.yaml` would point go2rtc at itself and produce a black screen. Existing entries naming either host are corrected automatically.
- **`webapp/dev.sh`** — runs the backend against the repository's own `config/` and `data/` directories instead of the container paths compiled into `main.py`, so the documented hot-reload workflow works without hand-exporting six environment variables.

### Changed
- **New cameras no longer restart go2rtc** — auto-discovery registers the stream through go2rtc's REST API, so adding a camera no longer drops everyone currently watching one. A container restart remains as a fallback if the API call fails.
- **`.env` is gone** — it only ever held `RTSP_USER`/`RTSP_PASS`, which are now sourced from ring-mqtt. `.env.example` has been removed and the Quick Start is two steps shorter: there are no config files to copy before the first `docker compose up`. Both variables are still honoured as an explicit fallback for hand-configured RTSP authentication.
- `config/go2rtc.yaml.example` ships with an empty `streams:` map — the previous placeholder entry produced a permanently broken camera card on every fresh install.

## [1.2.5] - 2026-04-03

### Fixed
- **go2rtc health check failing** — the health check used `wget`, which is not available in the `alexxit/go2rtc` image. Replaced with `nc -z 127.0.0.1 1984` (netcat TCP check) which works in the Alpine-based image.

### Documentation
- **Initial Ring authentication documented** — Quick Start now has an explicit step 4 to authenticate ring-mqtt via its web UI at `:55123` before opening the Ring Off dashboard at `:8080`. Added a dedicated troubleshooting entry for the "no refresh token" case with the correct port.
- **RTSP credentials must be set before starting** — Quick Start step 2 now explicitly instructs users to fill in `RTSP_USER` / `RTSP_PASS` in `.env` with their Ring account email and password. Previously the step said "you can leave it empty for now", which caused streams to fail silently. The `.env.example` comment has been corrected to match.

## [1.2.4] - 2026-04-03

### Fixed
- **Auto-discovery never ran on startup** — camera discovery was only triggered inside the `motion`/`ding` MQTT event handler, meaning cameras were never added to `go2rtc.yaml` until a motion or doorbell event fired. ring-mqtt publishes `info/state` for every camera immediately when it connects to the broker; auto-discovery now also runs there (cameras only, not chimes), so streams are configured as soon as ring-mqtt starts.

## [1.2.3] - 2026-04-03

### Added
- **Docker Compose profiles** — `go2rtc` and `recorder` are now optional. Use `--profile streaming` for live video, `--profile recording` for clip saving, or `--profile full` for everything. A plain `docker compose up` starts only the core stack (mosquitto, ring-mqtt, webapp).
- **Health checks** — mosquitto now has a proper health check (`mosquitto_sub` on `$SYS/#`); go2rtc checks its REST API endpoint. `ring-mqtt` and downstream services wait for `service_healthy` before starting, eliminating the startup race condition where ring-mqtt tried to connect before mosquitto was ready.

### Fixed
- **"Using an Existing MQTT Broker" documentation was incorrect** — the section told users to set `MQTTHOST`/`MQTTPORT` environment variables on ring-mqtt, but ring-mqtt's Docker mode ignores these variables entirely. Corrected to show how to set `mqtt_url` directly in `data/ring-mqtt/config.json`, including examples for authenticated and TLS brokers.

## [1.2.2] - 2026-04-03

### Fixed
- **Battery and WiFi info never showing on camera cards** — `/api/cameras` was extracting `device_id` from go2rtc's active `producers` list, which is only populated while a stream is actively being viewed (go2rtc uses lazy RTSP connections). On a freshly loaded dashboard with no active stream, `producers` was always empty, `device_id` was `null` for every camera, and `cameraDeviceState()` returned `undefined` — so battery level, WiFi signal, and signal strength were never rendered. Fixed by parsing `go2rtc.yaml` directly to extract device IDs, with active producers kept as a fallback.

## [1.2.1] - 2026-04-03

### Fixed
- **ring-mqtt MQTT broker connection failure on fresh deployments** — ring-mqtt's first-run token setup (port 55123) writes a minimal `config.json` containing only `ring_token`, omitting `mqtt_url` and other required fields. This caused an `Invalid URL` error in ring-mqtt's `Config.init` and prevented it from ever connecting to the Mosquitto broker. A startup wrapper script (`config/ring-mqtt-init.sh`) now patches `config.json` with the correct defaults before ring-mqtt starts, without affecting any existing values.
- **Mosquitto log file error on startup** — removed `log_dest file` directive from `mosquitto.conf`; Docker captures stdout already, so the log volume mount is no longer needed.

## [1.2.0] - 2026-03-18

### Added
- **Low battery notifications** — push alert when a device battery drops below a configurable threshold (default 20%); alert resets automatically once the battery recovers
- **Connection lost notifications** — push alert when a device goes offline (via ring-mqtt availability topic); re-fires only after the device reconnects and drops again
- Both alerts use the existing ntfy.sh / Gotify notification URL and are individually toggleable in Settings

## [1.1.0] - 2026-03-16

### Added
- **Snapshot preview** — MJPEG placeholder thumbnail shown on camera card before stream starts (sourced from ring-mqtt MQTT binary JPEG topic `ring/.../snapshot/image`)
- **Person detection** — motion events with a detected person show a distinct "person" badge and icon in the event feed and toast notifications (from `motion/attributes` MQTT topic)
- **Clip retention policy** — configurable auto-delete of old recordings (default 30 days); hourly background cleanup in the recorder container; set to 0 to keep indefinitely
- **Recordings browser** — new "Recordings" tab in sidebar; lists all clips with camera name, timestamp, and size; click to play inline; delete clips directly from the UI
- **Auto-discovery of cameras** — webapp watches for new device IDs in MQTT topics; automatically appends them to `config/go2rtc.yaml` and restarts go2rtc (no manual config required for new cameras)
- **Push notifications** — send motion/ding alerts via ntfy.sh or Gotify; configure URL and per-event-type toggles in Settings
- **App-level password protection** — optional bcrypt password stored in settings; session cookie auth; login screen shown before Ring credentials; manage via Settings panel
- **WebRTC streaming** — camera streams now use go2rtc's `video-rtc.js` WebRTC custom element for low-latency playback; MJPEG fallback button retained for compatibility
- **Range request support** — recording playback supports HTTP Range headers for video scrubbing
- **`/api/snapshot/{device_id}`** — serve latest JPEG snapshot from MQTT memory
- **`/api/recordings`** — list all recorded clips
- **`GET /recordings/files/{device_id}/{filename}`** — serve video files with Range support
- **`DELETE /api/recordings/{device_id}/{filename}`** — delete individual clips
- **`/api/app/status`**, **`/api/app/login`**, **`/api/app/logout`**, **`/api/app/set-password`** — app auth endpoints
- `pyyaml` and `bcrypt` added to webapp dependencies

### Changed
- `docker-compose.yml`: webapp now mounts `./config` (writable, for auto-discovery) and `./data/videos` (recordings browser); added `GO2RTC_CONFIG`, `GO2RTC_CONTAINER`, `VIDEO_PATH` env vars
- Settings panel expanded with retention, notifications, and app password sections
- Sidebar replaced single Events panel with a tabbed Events / Recordings / HA layout
- Event objects now include `person_detected: bool`
- `/api/cameras` response includes `has_snapshot` field
- Version bumped to 1.1.0

## [1.0.0] - 2026-03-16

### Added
- **Live camera streaming** via MJPEG over ffmpeg — works with a plain `<img>` tag, no plugin required
- **Motion & ding event detection** via MQTT subscription to ring-mqtt topics
- **Local video recording** on motion/ding events using ffmpeg (configurable duration, per-event-type toggle)
- **Device status panel** — battery level and WiFi signal strength for cameras; WiFi signal for chimes
- **Chime device listing** — all Ring Chime devices shown with firmware and network info
- **Real-time WebSocket feed** — events and device state pushed to all connected browsers instantly
- **Ring OAuth login** built into the web UI with 2FA support — no config file editing required
- **Settings panel** — toggle motion/ding recording, set clip duration, configure Home Assistant
- **Home Assistant integration** — browse and display Ring-related HA entities from the web UI
- **go2rtc proxy** — HTTP and WebSocket proxy endpoints for the go2rtc RTSP relay
- **Multi-service Docker Compose stack**: mosquitto, ring-mqtt, go2rtc, webapp, recorder
- **Multi-stage Docker build** — Node 20 builds React frontend, Python 3.11 serves it
- **Multi-platform Docker images** (linux/amd64, linux/arm64) via GitHub Actions
