# Live view and two-way talk on go2rtc's Ring source: research, design and test plan

Status: two-way talk on its own connection was tested by the user against a
real Ring account and works. The **ring-source live view** (video, the
doorbell's audio and talk on one Ring session) is built and tested against
stand-ins only; it is **not yet tested against a real Ring account** (§4).
Everything below about go2rtc comes from reading its source at tag `v1.10.0`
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
  the first refresh. The design below works in both cases.
- **Reading the rotated token back.** `GET /api/ring?refresh_token=X`
  (`internal/ring/ring.go:57-105`) calls `NewRestClient(X)` — a cache hit while
  X's client is fresh, otherwise a new client that refreshes X — then lists the
  cameras and returns one source URL per camera containing
  `ringAPI.RefreshToken`, the client's **current** token (`ring.go:84-96`). This
  is the only way to get a rotated token out of go2rtc.
- **Race:** two `Dial`s with the same token at once both miss the cache when
  there is no fresh client yet (the entry is stored before it has an access
  token, `api.go:206`, and reuse requires one, `:180`), so both refresh the same
  refresh token. With a fresh client cached, both reuse it and neither refreshes.

### 1.2 Which ids it needs

`Dial` requires **three** parameters, not the two the README shows:
`refresh_token`, `device_id` **and `camera_id`** — otherwise `ring: wrong query`
(`pkg/ring/client.go:33-40`). `camera_id` is Ring's numeric doorbot id and is
what is actually used (signalling `doorbot_id`, `ws.go:228`; message filter
`client.go:230-239`). `device_id` is only checked for presence.

Ring's `device_id` field (`api.go:85-91`) is the MAC-like id (e.g.
`343ea47c6123`) that ring-mqtt uses in its MQTT topics and RTSP paths. go2rtc's
own discovery (`/api/ring`) returns URLs with both `camera_id` and `device_id`
(`ring.go:88-96`). So the webapp asks go2rtc's `/api/ring` and maps by
`device_id` onto ring-mqtt's ids.

### 1.3 Media the Ring source offers

The Ring producer offers **sendrecv Opus 48000/2** audio and **recvonly H264**
video (`pkg/ring/client.go:171-193`), and asks Ring for `audio_enabled` and
`video_enabled` (`:203-209`). go2rtc relays both to a browser **without
transcoding**: browsers play H264 and Opus over WebRTC. Browsers also always
offer Opus, so the microphone reaches the doorbell without transcoding. When a
backchannel track is attached, go2rtc sends Ring `camera_options
{stealth_mode: false}` to turn on the doorbell speaker (`client.go:316-326`).

### 1.4 WebRTC renegotiation (go2rtc 1.10.0, "two-way audio" #2545)

The question was whether a browser that is already receiving video and audio
can add its microphone to the same connection. **It can, in 1.10.0**:

- `asyncHandler` (`internal/webrtc/webrtc.go:155-160`): a `webrtc/offer` that
  arrives on a WebSocket which already carries a passive-consumer connection,
  and whose DTLS fingerprint equals that connection's remote description
  (`pkg/webrtc/server.go:57-71`, `IsReOffer`), is handled by `renegotiate()`
  instead of creating a new PeerConnection.
- `renegotiate()` (`webrtc.go:259-299`) calls `SetReOffer` (`server.go:27-55`),
  which adds transceivers only for new mids and returns only the **new**
  medias. A browser audio m-line that goes from `recvonly` to `sendrecv`
  yields one new media (go2rtc's `recvonly`, i.e. the backchannel), matched to
  the producer with `stream.AddConsumerMedias` (`internal/streams/add_consumer.go:15-19`).
  For the Ring producer that is `Client.AddTrack` → speaker on. Already matched
  medias (the video and the doorbell's audio) keep running untouched.
- The answer is sent on the same socket (as `webrtc/answer`), followed by
  go2rtc's configured candidates. `GetAnswer` restarts senders when the
  connection is already connected (`server.go` `GetAnswer`), and the passive
  consumer's `GetTrack` keeps the codec of the track already sent on that
  transceiver (`pkg/webrtc/producer.go`).
- `pkg/webrtc/renegotiation_test.go` is exactly this case: a browser starts
  with recvonly audio, then adds a microphone track on the same transceiver,
  re-offers, and media flows both ways on the one connection.
- Constraints: the re-offer must come **on the same WebSocket** (go2rtc finds
  the connection in that socket's context, `getConn`), and before go2rtc 1.10.0
  a second offer creates a second PeerConnection.

go2rtc's own `video-rtc.js` cannot be used for this: it **closes its
WebSocket** as soon as WebRTC plays (`www/video-rtc.js:596-602`), and it runs
an MSE stream next to WebRTC until one wins. openring therefore has its own
small player for the ring-source live view, `webapp/frontend/src/lib/ringLive.ts`,
which speaks the same signalling (`webrtc/offer`, `webrtc/answer`,
`webrtc/candidate`) and keeps the socket open for the renegotiation.

**Approach chosen: renegotiation.** The alternatives were (a) a sendrecv audio
transceiver negotiated from the start with no track, `replaceTrack` on the
first press, or (b) a muted microphone track from the start. (a) would make
go2rtc attach the backchannel — and send Ring `stealth_mode: false` — for every
live view, talk or not, and it relies on pion demultiplexing RTP for an m-line
that declared no SSRC. (b) needs the microphone permission and an open
microphone (with the browser's recording indicator) for every live view. With
renegotiation the live view is plain receive-only, the permission is asked on
the first press only, and the microphone track is declared in the re-offer.
Between presses the sender's track is replaced with `null`, so nothing at all
is sent (not even the silence a disabled track sends) and the transceiver stays
negotiated: later presses are a local `replaceTrack`, no signalling.

### 1.5 Sessions and concurrency

- `ring.Dial` opens Ring's signalling WebSocket (`ws.go:102-135`), sends a
  `live_view` offer (`client.go:202-214`), and **blocks until the
  PeerConnection is connected** (`client.go:218`). go2rtc therefore answers a
  browser's offer only once Ring's session is up — which includes waking a
  battery doorbell.
- One go2rtc *stream* has one producer shared by all its consumers
  (`internal/streams/add_consumer.go`), so **two tabs on the same camera share
  one Ring session**. A new consumer of a running source triggers a keyframe
  request (`add_consumer.go:84-87`), so the second tab gets a picture quickly.
  The producer stops when the last consumer leaves
  (`internal/streams/stream.go:64-76, 97-119`).
- If a session drops while consumers remain, go2rtc re-dials from the stream's
  source URL with backoff (`internal/streams/producer.go:166-250`).
- `PATCH /api/streams` on an existing stream only swaps its source URL
  (`internal/streams/streams.go:73-110`, `SetSource`); a running session carries on.
- go2rtc's RTSP server adds a consumer on `DESCRIBE` (`internal/rtsp/rtsp.go:167-231`)
  and drops packets until `PLAY` (`pkg/rtsp/consumer.go` `packetWriter`), with a
  5 s read deadline between requests (`core.ConnDeadline`). A DESCRIBE-only
  session with an OPTIONS keep-alive therefore holds a producer at no cost.
- A failed or abandoned browser PeerConnection is closed by go2rtc
  (`pkg/webrtc/conn.go:153-157`) and its consumer removed.

### 1.6 Battery doorbells and timeouts

`pkg/ring` sets no timeout for the session: `Dial` waits on `connected.Wait()`
until Ring connects, Ring sends `close` (reason 6 = timeout, `ws.go:96-100`), the
signalling WebSocket errors, or the PeerConnection fails (`client.go:115-166`).
The HTTP client has a 20 s timeout with 3 retries (`api.go:150-152, 435-443`).
openring bounds the wait in the browser (§2.3).

### 1.7 Where tokens could leak in go2rtc

- `PUT /api/streams` writes the source into `go2rtc.yaml` (`internal/streams/api.go:49-62`).
  `PATCH` keeps it in memory only (`:64-74`). openring only ever PATCHes.
- `GET /api/streams` returns source URLs. Only registered secrets and URL
  userinfo are masked (`pkg/creds/secrets.go`), not a `refresh_token=` query.
- go2rtc logs `url=<source>` on producer errors at **warn** level
  (`internal/streams/producer.go:177`) and at debug level elsewhere, so go2rtc's
  own container log can contain a Ring token. openring cannot prevent this.
- WebSocket errors to the browser pass through `creds.SecretString`
  (`internal/api/ws/ws.go:136`), which does not know the token either. openring
  redacts every message from go2rtc in its proxy.

## 2. Design

### 2.1 Overview

| Piece | What it does |
|---|---|
| `<stream>_ring` | One go2rtc stream per camera, `ring:?camera_id=…&device_id=…&refresh_token=<key>`, registered with **PATCH** while anyone watches or talks, removed with DELETE after the last one has gone and the linger has passed. Never in `go2rtc.yaml`. |
| `/ws/ring?src=<stream>` | The ring-source live view. Registers the stream (shared), tells the browser `{"type":"ringoff/stage","value":"dialing"}`, then relays both ways to go2rtc's `/api/ws?src=<stream>_ring`, **including later offers** (renegotiation). Every message from go2rtc is redacted; go2rtc's reachable address is added as candidates after each answer. |
| `/ws/talk?src=<stream>` | Talk while the live view plays from ring-mqtt (the fallback): a microphone-only connection to the **same** `<stream>_ring`, capped at `TALK_MAX_SECONDS` (300 s). |
| `lib/ringLive.ts` | Browser player for `/ws/ring`: one RTCPeerConnection, recvonly video + audio; `attach(track)` renegotiates the audio to sendrecv; `send(track \| null)` switches the microphone on and off. |
| `useTalk(stream, link)` | With a `link` (the ring-source player) the first press asks for the microphone and calls `attach`; without one, or if `attach` fails, it opens `/ws/talk` as before. |
| Settings → Two-way talk → **Live view source** | *Automatic* (default when talk is enabled) or *ring-mqtt only*. Stored as `live_view_source` in `settings.json`; `/api/cameras` reports `live_source: "ring" \| "ring-mqtt"` per camera. |

Unchanged: the recorder and the thumbnail capture use ring-mqtt / go2rtc's
`frame.jpeg` of the normal (ring-mqtt) stream; cameras without talk, and every
camera with *ring-mqtt only*, use the existing `/ws/video` path exactly as
before.

### 2.2 Token handling: one refresh per key, shared by everything

Opening live views through go2rtc would rotate the Ring token far more often
than talk did if every view registered the stream with the stored token
(each new go2rtc client refreshes, §1.1). Instead:

- The stored token (`talk-auth.json`, mode 0600) is a token **go2rtc has not
  used yet**.
- **Rolling over** (`talk.fresh_key()`): under one asyncio lock, `GET
  /api/ring?refresh_token=<stored>`. go2rtc refreshes it once, caches that
  client under `<stored>`, and returns what it rotated to. The webapp stores
  the rotated token and keeps `<stored>` in memory as the **key**.
- Every `<stream>_ring` is registered with the key. Any `Dial` with it — any
  camera, any number of viewers at once, go2rtc's own re-dials — finds the fresh
  cached client and **does not refresh** (§1.1). So there is no double-refresh
  race and no lock around the (slow) Ring dial itself.
- A key is used for `RING_KEY_FRESH_SECONDS` (default 1800 s, half of Ring's
  one-hour access token). While streams are registered, a background loop
  checks once a minute and rolls over in time, then re-PATCHes the running
  streams with the new key (a running session is not interrupted, §1.5), so a
  go2rtc re-dial never uses an expired key.
- The talk sign-in leaves a fresh key behind (it is a `GET /api/ring` too), so
  the first live view after enabling needs no refresh.
- The key lives in memory only. After a webapp restart the first viewer rolls
  over once. After a **go2rtc restart** go2rtc no longer has the client: the
  dial fails with an auth error, the webapp invalidates the key (without
  declaring the stored token dead — it was never used), the browser falls back
  to ring-mqtt, and the next view rolls over with the stored token. Only a
  failed roll-over (`/api/ring` itself refused with `invalid_grant`/401/403)
  marks talk as "Sign in again".
- **Refreshes:** at most one per `RING_KEY_FRESH_SECONDS` while someone watches
  or talks, plus one for the first view after an idle period longer than that.
  That is fewer than the one refresh per talk session of the previous design.

### 2.3 The live view, its stages and the fallback

- The browser opens `/ws/ring`. Stages shown on the waiting screen: *Contacting
  Ring…* until the backend's `ringoff/stage: dialing` (token and registration
  done, offer forwarded); *Camera waking up…* until go2rtc answers (Ring's
  session is connected, the camera is awake); *Connecting video…* until the
  first frame. ring-mqtt's `stream_status` is ignored for this view: it says
  nothing about go2rtc's session.
- **Fallback to ring-mqtt** (`/ws/video` with go2rtc's `video-rtc.js`, exactly
  the old path) for that view when: the backend or go2rtc report an error before
  the answer (talk not set up, *ring-mqtt only*, go2rtc older than 1.10.0,
  registration refused, Ring refused the key, codecs not matched…); the socket
  closes before the answer; the PeerConnection fails at any time; no answer
  within **35 s**; or no picture within **12 s** of the answer. The reason is
  logged in the browser console (`Live view of …: go2rtc's Ring source failed
  (…); using ring-mqtt.`). A camera that failed is played from ring-mqtt for the
  next **10 minutes** of that page, so reopening does not wait for the same
  failure again. The MJPEG switch works as before (it is ring-mqtt).
- After a fallback the Talk button is in its old two-connection mode
  (`/ws/talk`). If adding the microphone to the ring-source connection fails
  (renegotiation refused, timed out after 10 s, or answered with a different
  DTLS fingerprint, which is what a go2rtc without renegotiation would do), that
  press also falls back to `/ws/talk` without touching the picture.
- The backend refuses `/ws/ring` when go2rtc reports a version below 1.10.0
  (`GET /api`, cached 5 min); an unknown version is allowed, because the
  browser's fingerprint check catches it.

### 2.4 Talk on the live connection

- First press: microphone permission → `attach(track)` (one renegotiation, a
  local round trip; go2rtc binds the backchannel and turns the doorbell speaker
  on) → *Speaking*. Later presses within the session: `replaceTrack` only.
- Release: `replaceTrack(null)`, nothing is sent. The microphone itself stays
  open until `TALK_IDLE_CLOSE_MS` (20 s) after the last release, as before; then
  it is stopped (indicator off). The next press asks for a new track and
  attaches it without renegotiating.
- Unchanged: hold (touch) / click (mouse), 60 s per press, 4 min per microphone
  session, half-duplex muting of the live audio while transmitting, the button
  in the card and in the large view (same element, same connection), hidden-tab
  and page-hide stop.

### 2.5 Sharing, linger and the Stop button

- Every `/ws/ring` and `/ws/talk` on a camera joins one `RingStream` entry; it
  is registered once. Two tabs on one camera are two go2rtc consumers of one
  producer: **one Ring session**.
- Once go2rtc has answered (Ring is connected), the webapp opens a
  DESCRIBE-only RTSP session on go2rtc's own RTSP server
  (`rtsp://go2rtc:8554/<stream>_ring`, override with `GO2RTC_RTSP_URL`) with an
  OPTIONS keep-alive — the same trick as `RtspHold` on ring-mqtt (§1.5). It keeps
  the Ring session up for **`STREAM_LINGER_SECONDS`** (default 20 s, the same
  setting as ring-mqtt's linger) after the last viewer leaves: Stop then Play,
  closing and reopening the large view, or a page reload within it is instant.
  Then the hold is closed (go2rtc ends the Ring session) and the stream is
  DELETEd. A new viewer during a DELETE waits for it, so a removal can never
  land after a new registration. If go2rtc's RTSP server is unreachable the
  linger only keeps the registration, and the Ring session ends with its last
  viewer (logged once per stream).
- Stop and the hidden-tab stop unmount the player, which closes the socket and
  the PeerConnection; go2rtc removes the consumer at once.

### 2.6 A recording during a ring-source live view

The recorder keeps using ring-mqtt. A ring or motion during a ring-source live
view therefore means **two Ring live sessions on that camera**: go2rtc's (the
live view) and ring-mqtt's (the recording). Conceptually this is the same
situation as talking in the old design (ring-mqtt's live view plus go2rtc's talk
session), which the user's test showed working. The two sessions are
independent: the recording does not disturb the view and vice versa. Note the
reverse case too: opening the live view while ring-mqtt is already streaming
for a recording no longer joins that running stream ("Live now · starts
instantly" still describes ring-mqtt's stream); it opens go2rtc's own session.

## 3. What is tested and what is assumed

Tested, backend (`tests/test_talk.py`, against fakes of `ring_doorbell`, go2rtc's
REST API, its WebSocket and its RTSP server): sign-in, hardware id, 0600 file,
camera matching, redaction (URLs, JSON, errors relayed to the browser, the
stored token **and** the key); roll-over refreshes once and stores the rotated
token; five concurrent viewers wait for one refresh; stale or invalidated keys
roll over; the sign-in leaves a fresh key; a refused roll-over marks "Sign in
again", go2rtc being down does not; viewers of one camera share one PATCH (never
PUT) with the key; the linger keeps the stream and the keep-alive, then DELETEs;
coming back during the linger keeps everything; a new viewer waits for a DELETE
in flight; streams are re-patched when the key rolls over; disabling drops the
streams; the keep-alive DESCRIBEs go2rtc's RTSP stream with OPTIONS and is not
retried when refused; `/ws/ring` registers, relays an offer **and a second
offer on the same upstream socket**, adds candidates, starts the keep-alive on
the answer and cleans up; fallback signalling (talk not set up, *ring-mqtt
only*, go2rtc < 1.10.0, registration refused, go2rtc auth error → key
invalidated, status stays ok); `/ws/talk` uses the same `_ring` stream and its
time limit; authentication on the new socket and setting; `/api/cameras`
`live_source`, and a configured camera whose name ends in `_ring` stays a camera.

Tested, browser (headless Chromium against a stand-in backend and a fake
go2rtc played by a second Chromium page that really answers WebRTC, including
renegotiation; fake camera and microphone): the live view plays from `/ws/ring`
with one connection; the initial offer is recvonly video + audio; the first
Talk press renegotiates on the same socket (audio sendrecv) with no `/ws/talk`,
reaches *Speaking* in ~50 ms after the stand-in answered, microphone audio
arrives at the fake go2rtc, the video keeps playing, the live audio is muted
while talking and unmuted on release; on release no audio at all is sent; the
second press is instant with no new offer; after the 20 s idle close the next
press re-attaches without an offer; expanding keeps the connection and shows
the button; Stop closes the socket; an error falls back to ring-mqtt with a
picture, a console line, and Talk on `/ws/talk`; a reopen after a failure goes
to ring-mqtt at once; two tabs each play, and only the one that talks sends
audio. `npm run build` is clean. Firefox and Safari were not exercised.

Assumed, not verified:
1. go2rtc 1.10.0's renegotiation works against Ring the way its own test shows
   for a generic source (§1.4) — in particular that `AddConsumerMedias` binds the
   Ring backchannel mid-session. (If it does not, the user hears nothing; the
   answer cannot tell. Test L3.)
2. Two concurrent Ring live sessions (go2rtc + ring-mqtt during a recording)
   work on every camera model (the user's talk test showed it for theirs).
3. Ring access tokens last an hour, so a 30-minute key is always fresh.
4. go2rtc's RTSP server is enabled on port 8554 inside the Docker network (it is
   by default).
5. Ring's device ids in go2rtc's `/api/ring` equal ring-mqtt's.
6. Browsers decode Ring's H264 over WebRTC (Chrome, Safari: yes; Firefox needs
   its OpenH264 plugin — otherwise go2rtc reports "codecs not matched" and the
   view falls back).

## 4. Manual test plan

Prerequisites: go2rtc **1.10.0** or newer, talk enabled (Settings → Two-way
talk), the dashboard opened over **HTTPS** (`tailscale serve`), a phone and a
desktop browser, someone at the door or a second phone with the Ring app.

Useful commands:

```bash
docker compose logs -f webapp | grep -iE "ring (live view|talk)|talk:"
docker compose logs -f go2rtc
# Ring streams go2rtc has right now (inside the Docker network):
docker compose exec webapp python -c "import httpx;print([k for k in httpx.get('http://go2rtc:1984/api/streams').json() if k.endswith('_ring')])"
```

In the browser, `chrome://webrtc-internals` shows the connection, and the
player's element carries `data-live-source="ring"` or `"ring-mqtt"` (Elements
panel), which tells you which path is playing.

**L1: First picture time.** Settings → Two-way talk → Live view source shows
*Automatic*. Open a camera's live view (wired camera first, then a battery one).
- Expect the stages *Contacting Ring… → Camera waking up… → Connecting video…*,
  then a picture. Note the seconds shown; compare with *ring-mqtt only* (switch
  the setting, reload, repeat). Expect the ring source to be faster (no
  ring-mqtt start-up and transcode).
- Webapp log: `Ring live view on <stream> started`, once per view; on the first
  view after start-up also `Talk: Ring sign-in refreshed through go2rtc`.
- `data-live-source="ring"` on the player.

**L2: Talk press latency.** With the ring-source view playing, press Talk.
- Expect *Speaking* within well under a second after allowing the microphone
  (the first press shows the permission prompt; the second press should be
  immediate). The visitor hears you; release → you hear them.
- Webapp log: **no** `Ring talk on …` line (that would be the separate
  connection). `chrome://webrtc-internals`: one PeerConnection, its audio
  transceiver now `sendrecv`, outbound `opus/48000/2`.

**L3: The doorbell hears you.** Confirm with the person at the door (or the
Ring app on a second phone) that your voice comes out of the doorbell on the
first press and on later presses, and that nothing comes out between presses.

**L4: Two tabs.** Open the same camera's live view in two tabs (or phone +
desktop).
- Expect both to play; the second should start faster (the session is
  already up). `/api/streams` shows **one** `<stream>_ring` with one producer and
  two consumers. Talk from one tab: the doorbell hears it; then from the other.
  (Talking from both at the same moment mixes badly; don't.)

**L5: Linger.** Stop the view, wait ~5 s, start it again → near-instant picture.
Stop and wait 30 s → `<stream>_ring` is gone from `/api/streams`.

**L6: Recording during a live view.** With a ring-source view open, trigger a
ring or motion.
- Expect the live view to keep playing and the recording to be made as usual
  (ring-mqtt's log shows its stream starting). These are two Ring sessions on
  the camera. Check that neither drops. Repeat on a battery camera.

**L7: Fallback when the token is revoked.** In the Ring app → Control Center →
Authorized Client Devices, remove the talk device. Restart the webapp (so it
has to refresh), then open a live view.
- Expect a picture anyway (from ring-mqtt), after at most a few seconds; the
  browser console says `go2rtc's Ring source failed (…); using ring-mqtt`;
  Settings shows talk as *Sign in again*; `/api/cameras` reports
  `live_source: "ring-mqtt"`. Sign in again to restore.
- Also try: restart go2rtc while no view is open, then open one. go2rtc has
  lost its cached client, so this view may fall back to ring-mqtt once; the
  next view rolls over and plays from the ring source again.

**L8: Battery camera and long views.** Keep a ring-source view of a mains
camera open for more than an hour. Expect `Talk: Ring sign-in refreshed through
go2rtc` about every 30 minutes and no interruption.

**L9: The old talk checks** (unchanged): hold longer than 60 s → auto-release;
idle 20 s → microphone indicator off; lock the phone mid-talk → ends;
plain HTTP → Talk greyed out; Settings → Turn off → the button disappears.

### Switching back to ring-mqtt only

- Settings → Two-way talk → **Live view source → ring-mqtt only**. Reopen the
  view: it plays from ring-mqtt exactly as before this change, and Talk opens
  its own connection (the tested two-connection mode).
- Turning talk off also returns every camera to ring-mqtt.
- `<stream>_ring` streams are never in `go2rtc.yaml`; a go2rtc restart clears
  any leftover.

### Rollback

Deploy the previous webapp image; nothing else needs undoing. Remove the talk
device under Ring app → Control Center → Authorized Client Devices if talk is
no longer wanted.

## 5. Risks

- **Token rotation.** At most one Ring refresh per 30 minutes of viewing, but
  the chain still lives partly in go2rtc's memory: if go2rtc's cached client
  refreshes on its own (only after its access token expired, which the key
  roll-over is designed to prevent) or Ring's access tokens last less than
  `RING_KEY_FRESH_SECONDS`, the stored token may be consumed behind the
  webapp's back; the next roll-over then fails and talk asks for a new sign-in
  (with 2FA). Lower `RING_KEY_FRESH_SECONDS` if that happens. A go2rtc change that
  persists `onTokenRefresh` would remove this fragility.
- **Token in go2rtc's logs and API.** While a `_ring` stream exists, go2rtc's
  `/api/streams` (port 1984, unpublished by default) shows the key. go2rtc logs
  it at warn level on a producer error (§1.7). Do not publish 1984, and treat
  go2rtc's logs as secret. openring itself never logs or returns a token.
- **The existing live view.** Cameras with talk now play through a new player
  and a new backend path by default. Any failure falls back to the old path, but
  a failure that does not look like one — a picture that plays while the
  doorbell does not hear the microphone (assumption 1) — would not. *ring-mqtt
  only* restores the old behaviour completely.
- **Battery-camera wake.** go2rtc's Ring dial wakes the camera itself. The
  35 s answer limit is generous for the ~26 s measured worst case; if a camera
  is slower, the view falls back to ring-mqtt (which then finds the camera
  awake), and go2rtc's abandoned dial costs that camera a session for up to
  ~30 s more before go2rtc closes the unconnected consumer (§1.5).
- **Two Ring sessions** whenever a recording runs during a ring-source view
  (§2.6), and the live view no longer joins a recording's running stream.
- **Two talkers at once** on one camera (two tabs) interleave their audio into
  the one backchannel. Between presses nothing is sent, so taking turns works.
- **go2rtc < 1.10.0** would answer a re-offer with a second connection. The
  backend refuses the ring-source view on those versions and the browser checks
  the answer's fingerprint, falling back to the separate talk connection.
- **Echo.** AEC quality varies by device; half-duplex remains the mitigation.
- `/ws/video?src=<anything>` already lets a logged-in user open any go2rtc
  source (go2rtc's `GetOrPatch`, `internal/streams/streams.go:118-137`). This
  predates the feature, but it means `<stream>_ring` is reachable there too while
  registered.
