# Two-way talk: research, design and test plan

Status: built, **not yet tested against a real Ring account**. Everything below
about go2rtc comes from reading its source at tag `v1.10.0`
(commit `e220416f`, cloned from `github.com/AlexxIT/go2rtc`). Line numbers refer
to that tag.

## 1. What go2rtc's Ring source actually does

### 1.1 Authentication and token rotation

- **Token format.** `refresh_token` is base64 of `{"rt": <Ring refresh token>, "hid": <hardware id>}`
  (`pkg/ring/api.go:663-681`, `parseAuthConfig` / `encodeAuthConfig`). A raw Ring
  token is accepted as a "legacy" format (`api.go:671-672`), but then the
  hardware id is **empty**: `client.hardwareID = config.HID` (`api.go:202`) and
  that empty value goes into the `hardware_id` header and Ring session payload
  (`api.go:526-551`). So we always hand go2rtc the encoded form.
- **Every new client refreshes first.** A client with no access token calls
  `ensureAuth()`, which does an OAuth `grant_type=refresh_token` with
  `client_id=ring_official_android` (`api.go:580-661`). Ring answers with a new
  refresh token; go2rtc stores it in the client (`api.go:636-653`).
- **Rotated tokens are kept in memory only.** `ensureAuth` calls
  `onTokenRefresh` only if one is set (`api.go:646-650`), and the Ring source
  creates its client with `nil` (`pkg/ring/client.go:56`); the `/api/ring` API
  does the same (`internal/ring/ring.go:34-37`, `:65-67`). Nothing writes the token
  back to `go2rtc.yaml`.
- **Client cache.** Clients are cached in a process-global map keyed by the
  *original* token string (`api.go:18, 157-208`). A cached client is reused only
  while its access token is unexpired (`api.go:178-183`; expiry = `expires_in`
  minus 60 s, `api.go:642-644`). After that, the next `Dial` builds a **new**
  client from the original token in the source URL and refreshes *that* again.
- **After a restart** go2rtc starts again from whatever token is in its source
  URL. If Ring's refresh tokens are single-use (community report; not
  verifiable here), a static `ring:` URL in `go2rtc.yaml` stops working after
  the first refresh, i.e. after the first use/restart/hour. If they are
  reusable for a while, it keeps working until Ring expires it. The design
  below works in both cases.
- **Reading the rotated token back.** `GET /api/ring?refresh_token=X`
  (`internal/ring/ring.go:57-105`) calls `NewRestClient(X)` — a cache hit while
  X's client is fresh — then lists the cameras and returns one source URL per
  camera containing `ringAPI.RefreshToken`, the client's **current** token
  (`ring.go:84-96`). This is the only way to get a rotated token out of go2rtc.
- **Race:** two `Dial`s with the same token at once both miss the cache (the
  entry is stored before it has an access token, `api.go:206`, and reuse
  requires one, `:180`), so both refresh the same refresh token.

### 1.2 Which ids it needs

`Dial` requires **three** parameters, not the two the README shows:
`refresh_token`, `device_id` **and `camera_id`** — otherwise `ring: wrong query`
(`pkg/ring/client.go:33-40`). `camera_id` is Ring's numeric doorbot id and is
what is actually used (signalling `doorbot_id`, `ws.go:228`; message filter
`client.go:230-239`). `device_id` is only checked for presence.

Ring's `device_id` field (`api.go:85-91`) is the MAC-like id (e.g.
`343ea47c6123`) that ring-mqtt uses in its MQTT topics and RTSP paths. go2rtc's
own discovery (`/api/ring`, the WebUI's "Add → Ring") returns URLs with both
`camera_id` and `device_id` (`ring.go:88-96`). So the webapp asks go2rtc's
`/api/ring` and maps by `device_id` onto ring-mqtt's ids. No ring-mqtt MQTT
attribute or extra `ring_doorbell` device call is needed.

### 1.3 How the browser sends its microphone

- `video-rtc.js` has a `media` property, default `'video,audio'`
  (`www/video-rtc.js:42-45`). When it includes `microphone`, `createOffer` calls
  `getUserMedia({audio: true})` and adds the track as a `sendonly`
  transceiver (`:548-553`), before the `recvonly` video/audio ones (`:559-563`).
- `getUserMedia` errors are only `console.warn`ed (`:555-557`), so a blocked
  microphone still sends an offer without it.
- The player only finishes setup when a received track plays (`:488-498`). With
  `media='microphone'` alone that never happens, and the element reconnects by
  itself.
- go2rtc 1.10.0 supports **renegotiation** on the same WebSocket: a second
  offer from the same peer adds media, e.g. switching audio to sendrecv later
  (`internal/webrtc/webrtc.go:154-159, 259-287`; `pkg/webrtc/server.go:27`). The
  1.10.0 `video-rtc.js` does not use it.
- The server side inverts the browser's directions (`pkg/webrtc/helpers.go:20-50`).
  A browser `sendonly` track becomes a backchannel that is matched to a producer
  media go2rtc sends into, and handed to the producer's `AddTrack`
  (`internal/streams/add_consumer.go:90-102`).

For those reasons openring does not use `video-rtc.js` for talking. It speaks the
same protocol (`webrtc/offer` → `webrtc/answer`, `webrtc/candidate` both ways)
from a small hook, `webapp/frontend/src/hooks/useTalk.ts`.

### 1.4 Codecs for the Ring backchannel

The Ring producer offers exactly one audio media, **sendrecv Opus 48000/2**,
plus recvonly H264 (`pkg/ring/client.go:171-193`). Browsers always offer Opus,
so the microphone is relayed **without transcoding**. When the backchannel track
is attached, go2rtc sends Ring `camera_options {stealth_mode: false}` to turn on
the doorbell speaker (`client.go:316-326`).

### 1.5 Sessions and concurrency

- `ring.Dial` opens Ring's signalling WebSocket (`ws.go:102-135`), sends a
  `live_view` offer with audio+video enabled (`client.go:202-214`), and
  **blocks until the PeerConnection is connected** (`client.go:218`).
- One go2rtc *stream* has one producer shared by all its consumers
  (`internal/streams/add_consumer.go`), so all talkers on one camera share one
  Ring session. The producer stops when the last consumer leaves
  (`internal/streams/stream.go:64-76, 97`).
- The ring-mqtt live view is a separate Ring live session. **While someone talks
  there are therefore two Ring live sessions on that camera** (ring-mqtt's and
  go2rtc's). Ring's own app allows several viewers at once, but nothing here
  proves it for every model. This is test item T5 below.
- If a session drops while consumers remain, go2rtc re-dials with backoff
  (1 s for 5 tries, then 1 min: `internal/streams/producer.go:166-200`).

### 1.6 Battery doorbells and timeouts

`pkg/ring` sets no timeout for the session: `Dial` waits on `connected.Wait()`
until Ring connects, Ring sends `close` (reason 6 = timeout, `ws.go:96-100`), the
signalling WebSocket errors, or the PeerConnection fails (`client.go:115-166`).
The HTTP client has a 20 s timeout with 3 retries (`api.go:150-152, 435-443`).
A waking battery doorbell is simply waited for. openring bounds the wait itself
(browser 60 s, server 90 s), and the Talk button only appears once the live
picture is up. By then the camera is awake.

### 1.7 Where tokens could leak in go2rtc

- `PUT /api/streams` writes the source into `go2rtc.yaml` (`internal/streams/api.go:49-62`).
  `PATCH` keeps it in memory only (`:64-74`).
- `GET /api/streams` returns source URLs. Only registered secrets and URL
  userinfo are masked (`pkg/creds/secrets.go`), not a `refresh_token=` query.
- go2rtc logs `url=<source>` on producer errors at **warn** level
  (`internal/streams/producer.go:177`) and at debug level elsewhere. On a talk
  failure, go2rtc's own container log can therefore contain the talk refresh
  token. openring cannot prevent this. See Risks.
- WebSocket errors to the browser pass through `creds.SecretString`
  (`internal/api/ws/ws.go:136`), which also does not know the token. openring
  redacts them in its proxy.

## 2. Design

| Decision | Why |
|---|---|
| Live video stays on ring-mqtt's RTSP stream. Talk uses a separate go2rtc stream `<stream>_talk: ring:?camera_id=…&device_id=…&refresh_token=…`. | ring-mqtt's live path is proven. A single `ring:` stream could carry video, audio and the microphone on one Ring session, but it would replace the working live path, the recorder and `RtspHold` wake logic, and it would depend on the token chain for *every* view. |
| The talk stream exists in go2rtc **only while someone talks**: registered with `PATCH /api/streams`, removed with `DELETE` when the last talker leaves. It is **not written to `go2rtc.yaml`**. | go2rtc mounts `/config` read-only (`docker-compose.yml`), so its `PUT` cannot persist anyway. A yaml copy would be stale after the first rotation, and `go2rtc.yaml` is not a private file. It also keeps the token out of go2rtc's `/api/streams` and WebUI between sessions. No go2rtc restart is ever needed. |
| A **second Ring sign-in** (with 2FA) for go2rtc, through the existing `/api/auth/ring` + `/verify` endpoints with `target: "talk"`. It uses its own persistent hardware id. | Refresh tokens must not be shared with ring-mqtt. The hardware id keeps Ring's "authorized client device" for talk separate and stable across re-sign-ins. The default `target` is unchanged, so setup and ring-mqtt behave exactly as before. |
| The **webapp owns the token chain**. It is stored in `data/webapp/talk-auth.json` (mode 0600) in go2rtc's encoded format. Right after sign-in, and after every talk session, the webapp calls go2rtc's `GET /api/ring?refresh_token=<token it gave go2rtc>` and stores the token returned (§1.1). | go2rtc never persists rotations. This keeps the stored token equal to go2rtc's current one, whether Ring's tokens are single-use or not. Doing it at sign-in also proves that go2rtc accepts the token before talk is reported as enabled. |
| A dial lock serialises the first `Dial` per token until go2rtc's answer arrives. Read-back runs once when the last talk session ends. | This avoids the double-refresh race in §1.1. |
| Browser: one WebSocket (`/ws/talk?src=<stream>`) and one PeerConnection with a single send-only Opus track. It opens on the first press. The track is disabled between presses. The session closes after 20 s idle, 4 min total, on page hide or when the view closes (server cap 5 min, `TALK_MAX_SECONDS`). | Exactly one extra connection while talking and none otherwise. Short pauses between turns do not need a new Ring session. |
| Half-duplex: the live view is muted while the mic is open and unmuted on release. | This prevents echo through a phone speaker, and on release the user hears the reply even if the player had autoplay-muted. `echoCancellation` is also requested. |

Alternative considered: let the webapp refresh the token itself before each
session. This does not work: go2rtc always refreshes whatever token it is given
on a new client (§1.1), so the chain would fork. Read-back is the only
consistent option with an unmodified go2rtc.

### Pieces

- `webapp/openring/talk.py`: token format, `talk-auth.json`, `redact()`, go2rtc calls
  (`/api/ring`, `PATCH`/`DELETE /api/streams`), the `/ws/talk` proxy, and
  `GET /api/talk/status` / `DELETE /api/talk`.
- `webapp/openring/routes/ring.py` and `ring_auth.py`: `target` on
  `RingLoginRequest`, `_capture_token(hardware_id)`, `_finish_ring_sign_in()`;
  `routes/cameras.py`: the `talk` field and `_talk` filtering in `/api/cameras`.
- Frontend: `hooks/useTalk.ts`, `components/TalkButton.tsx` (in the expanded
  `CameraCard`), `components/TalkSettings.tsx` (in `SettingsSheet`),
  `RingAuthForm` `target` prop.
- `webapp/Dockerfile` copies `talk.py`.

## 3. What is tested and what is assumed

Tested (`tests/test_talk.py`, against fakes of `ring_doorbell` and go2rtc):
2FA sign-in for talk, its own and stable hardware id, ring-mqtt's state left
untouched, the default sign-in unchanged, token format, 0600 file, camera
matching, read-back storing the rotated token, `reauth` marking, redaction
(URLs, JSON, errors relayed to the browser), status and `/api/cameras` never
containing the token, talk streams hidden from the camera list, proxy whitelist
still blocking `/api/ring`, `/api/config` and `/api/streams`, the WebSocket
session (PATCH, not PUT, relays, candidates, cleanup), the time limit, and
refusal for disabled or unknown cameras. The frontend builds cleanly; it has no
automated tests.

Assumed, not verified:
1. Ring's `device_id` in go2rtc's `/api/ring` equals ring-mqtt's id. Both are
   Ring's `device_id` field; unmatched cameras are listed in Settings.
2. Two concurrent Ring live sessions (ring-mqtt + go2rtc) work on your cameras.
3. Ring access tokens last long enough (typically 1 h) for read-back right after
   a session.
4. Ring accepts a refresh grant on the hardware id from the `ring_doorbell` sign-in.
5. The browser's echo cancellation copes with the live view being played by a
   `<video>` element.

## 4. Manual test plan (first real test)

Prerequisites: go2rtc ≥ 1.9.13 (production: 1.10.0), the dashboard opened over
**HTTPS** (`tailscale serve`), a phone and a desktop browser, and someone at the
door, or a second phone with the Ring app to listen to the doorbell.

Useful log commands:

```bash
docker compose logs -f webapp | grep -i talk
docker compose logs -f go2rtc
# go2rtc's view of the talk stream while talking (inside the Docker network):
docker compose exec webapp python -c "import httpx;print(httpx.get('http://go2rtc:1984/api/streams').json().keys())"
```

**T1: Enable.** Settings → Two-way talk → Enable talk → Ring email and
password → 2FA code.
- Expect: "On for N cameras". Webapp log: `Talk enabled for N camera(s)`.
- `data/webapp/talk-auth.json` exists with mode `-rw-------`.
- ring-mqtt keeps working: live view still plays, and there is no ring-mqtt
  restart in its log.
- Ring app → Control Center → Authorized Client Devices shows one new device.
- If it fails, the error shown comes from go2rtc's `/api/ring` (redacted). "go2rtc
  could not use the Ring sign-in: 404 page not found" means go2rtc is too old.

**T2: First talk (wired camera if available).** Ring the bell → open the
notification → large view → wait for the picture → Talk button appears →
hold (phone) or click (desktop).
- Expect, in order: the browser asks for the microphone; "Connecting to the
  doorbell…" (a few seconds); then a red pulsing button and "Speaking"; the
  visitor hears you.
- Webapp log: `Talk session started on <stream>`.
- go2rtc log: no warnings. Any `url=ring:?…` line in go2rtc's log contains the
  token; see Risks.
- Release → live audio unmutes → you hear the reply.
- Close the view → within ~1 s the webapp logs `Talk session … ended`, then
  `Talk: stored the Ring token go2rtc rotated to`.
  - `token_updated_at` in `/api/talk/status` changes.
  - `<stream>_talk` is gone from go2rtc's `/api/streams`.

**T3: Token persistence across restarts.** After T2, run `docker compose restart go2rtc webapp`,
then talk again.
- Expect it to work. If it fails with `invalid_grant`/400: read-back did not
  happen or the token was used twice. Settings shows "Sign in again". Note what
  the logs show.

**T4: Rotation over time.** Leave it for 2 h or more (past the access-token lifetime), then talk
again. Repeat the next day.

**T5: Two sessions at once.** During T2, check that the live video **keeps
playing** while talk connects. Check that ring-mqtt's log shows no stream error.
Test on a battery doorbell too.
- If live video stops whenever talk starts, the concurrent-session assumption
  is wrong. Fallback: switch the expanded player to the `_talk` stream
  (video+audio+microphone on one Ring session) while talking.

**T6: Battery doorbell.** As T2, on a battery camera. Note the seconds from
press to "Speaking".
- The 60 s browser limit should not be hit, since the camera is already awake.

**T7: Echo and codec.**
- Phone on speaker: the visitor should not hear themselves (half-duplex mutes the
  live audio while you speak). You should not hear yourself back after release.
- Desktop with speakers: same check.
- In `chrome://webrtc-internals` the outbound audio codec should be `opus/48000/2`.

**T8: Limits.** Hold for longer than 60 s → auto-release with a notice. Leave it
idle for 20 s → the mic indicator turns off. Lock the phone mid-talk → the session
ends (pagehide).

**T9: Plain HTTP.** Open via `http://<lan-ip>:8080` → the Talk button is greyed
out and explains that HTTPS is needed. No permission prompt appears.

**T10: Disable.** Settings → Turn off → `talk-auth.json` is gone and the Talk
button disappears. Remove the device in the Ring app as well.

### Rollback

- Fast: Settings → Two-way talk → Turn off (or delete
  `data/webapp/talk-auth.json`). Talk streams are never in `go2rtc.yaml`, so
  there is nothing to clean up there. Restarting go2rtc clears any leftover
  in-memory `_talk` stream.
- Full: deploy the previous webapp image. ring-mqtt's token and the live view
  are untouched by this feature.
- Remove the talk device under Ring app → Control Center → Authorized Client
  Devices.

## 5. Risks

- **Token rotation.** Read-back depends on go2rtc's in-memory cache. If go2rtc
  restarts *during* a session, or the webapp dies before read-back, and Ring's
  tokens are single-use, the stored token is dead. Settings then asks for a new
  sign-in (with 2FA). A go2rtc change that persists `onTokenRefresh` would
  remove this fragility.
- **Token in go2rtc's logs and API.** While a talk stream exists, go2rtc's
  `/api/streams` (port 1984, unpublished by default) shows the token. go2rtc
  logs it at warn level on a talk producer error (§1.7). Do not publish 1984,
  and treat go2rtc's logs as secret.
- **Two Ring sessions** during talk (T5). There is also a stuck-producer edge
  case: if the browser gives up while go2rtc is still dialling, go2rtc may add
  the consumer after its PeerConnection has died and keep the Ring session up,
  re-dialling (§1.5). Mitigation: generous timeouts and showing Talk only once
  the camera is awake. Check with `/api/streams` after T2/T6; a go2rtc restart
  clears it.
- **Battery wake.** No timeout in go2rtc. A doorbell that never connects ties up
  the talk dial lock for up to 90 s (`TALK_CONNECT_TIMEOUT`).
- **Echo.** AEC quality varies by device. iOS Safari may also lower playback
  volume or route audio to the earpiece while the mic is active. Half-duplex is
  the mitigation.
- **Existing live view and ring-mqtt login:** unchanged code paths. The only
  shared changes are `/api/cameras` (adds `talk`, hides `*_talk` names) and the
  sign-in handlers (default target identical; covered by the existing tests).
- `/ws/video?src=<anything>` already lets a logged-in user open any go2rtc
  source (go2rtc's `GetOrPatch`, `internal/streams/streams.go:118-137`). This
  predates the feature, but it means `<stream>_talk` is reachable there too
  while registered.
