# Live view and two-way talk on go2rtc's Ring source: research, design and test plan

Status: the **ring-source live view** (video, the doorbell's audio and talk on
one Ring session) was tested by the user with their real doorbell ("it seems
to work") and is now the dashboard's **only** live-view path. The ring-mqtt
live view, the separate talk connection, the live view source setting and the
MJPEG fallback that existed while it was new have been removed (§2.7).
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
small player for the live view, `webapp/frontend/src/lib/ringLive.ts`,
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
| `<stream>_ring` | One go2rtc stream per camera, `ring:?camera_id=…&device_id=…&refresh_token=<key>`, registered with **PATCH** while anyone watches, removed with DELETE after the last one has gone and the linger has passed. Never in `go2rtc.yaml`. |
| `/ws/ring?src=<stream>` | The live view. Registers the stream (shared), tells the browser `{"type":"ringoff/stage","value":"dialing"}`, then relays both ways to go2rtc's `/api/ws?src=<stream>_ring`, **including later offers** (renegotiation). Every message from go2rtc is redacted; go2rtc's reachable address is added as candidates after each answer. Errors carry `code: "setup"` when a Ring sign-in would fix them and `code: "retry"` when go2rtc lost its client for the key (§2.2). |
| `lib/ringLive.ts` | Browser player for `/ws/ring`: one RTCPeerConnection, recvonly video + audio; `attach(track)` renegotiates the audio to sendrecv; `send(track \| null)` switches the microphone on and off. |
| `useTalk(link)` | The first press asks for the microphone and calls `attach` on the live connection; there is no other talk connection. |
| `/api/cameras` → `live` | Per camera: `ready`, `setup` (go2rtc has no Ring sign-in), `reauth` (Ring refused it), `missing` (the sign-in does not see the camera), `unsupported` (a go2rtc stream that is not a Ring camera). The card shows a player only for `ready`, otherwise **Set up live view** / **Sign in again**. |
| `/api/auth/ring` `target` | `ring-mqtt`, `talk` (go2rtc's sign-in) or `both` (setup wizard, §2.8). |
| `live_autostart` | Settings → Live view & talk → *Start live view automatically* (§2.9). |

Unchanged: the recorder and the thumbnail capture use ring-mqtt / go2rtc's
`stream.mp4` and `frame.jpeg` of the normal (ring-mqtt) stream; the recorder
keeps its own RTSP wake-up session on ring-mqtt.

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
- The sign-in leaves a fresh key behind (it is a `GET /api/ring` too), so
  the first live view after it needs no refresh.
- The key lives in memory only. After a webapp restart the first viewer rolls
  over once. After a **go2rtc restart** go2rtc no longer has the client: the
  dial fails with an auth error, the webapp invalidates the key (without
  declaring the stored token dead — it was never used) and sends the error with
  `code: "retry"`; the browser tries once more by itself, and that attempt rolls
  over with the stored token. Only a failed roll-over (`/api/ring` itself
  refused with `invalid_grant`/401/403) marks the sign-in "Sign in again".
- **Refreshes:** at most one per `RING_KEY_FRESH_SECONDS` while someone watches,
  plus one for the first view after an idle period longer than that. With the
  live view starting by itself (§2.9) that is roughly one per dashboard visit
  after a pause, plus one per 30 minutes of watching.
- **Cameras.** The sign-in stores every Ring camera go2rtc sees, not only those
  the dashboard knows at that moment: in the setup wizard it runs before
  ring-mqtt has announced anything. A camera added to the Ring account later
  (`missing`) makes `/ws/ring` roll the key over once, which re-reads the list.

### 2.3 The live view, its stages and failures

- The browser opens `/ws/ring`. Stages shown on the waiting screen: *Contacting
  Ring…* until the backend's `ringoff/stage: dialing` (token and registration
  done, offer forwarded); *Camera waking up…* until go2rtc answers (Ring's
  session is connected, the camera is awake); *Connecting video…* until the
  first frame.
- **No fallback.** An error before the picture, a closed socket before the
  answer, a failed PeerConnection or no picture within **60 s** end in *The
  camera did not respond* and **Try again**, with the connection closed (no
  Ring session is kept busy behind it). The reason is in the browser console.
  An error with `code: "setup"` turns the card into the **Set up live view**
  prompt (the camera list is reloaded); `code: "retry"` is retried once
  silently.
- go2rtc older than 1.10.0 plays the live view but cannot add the microphone;
  the browser notices the answer's different DTLS fingerprint and Talk shows
  *Could not connect to the doorbell speaker*. (The version check that used to
  send such installs to ring-mqtt is gone with the fallback.)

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
  and page-hide stop. If adding the microphone fails, Talk shows the error; the
  picture is not touched.

### 2.5 Sharing, linger and the Stop button

- Every `/ws/ring` on a camera joins one `RingStream` entry; it is registered
  once. Two tabs on one camera are two go2rtc consumers of one
  producer: **one Ring session**.
- Once go2rtc has answered (Ring is connected), the webapp opens a
  DESCRIBE-only RTSP session on go2rtc's own RTSP server
  (`rtsp://go2rtc:8554/<stream>_ring`, override with `GO2RTC_RTSP_URL`) with an
  OPTIONS keep-alive (`talk.RtspKeepAlive`, §1.5). It keeps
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

### 2.6 A recording during a live view

The recorder keeps using ring-mqtt. A ring or motion during a ring-source live
view therefore means **two Ring live sessions on that camera**: go2rtc's (the
live view) and ring-mqtt's (the recording). Conceptually this is the same
situation as talking in the first talk design (ring-mqtt's live view plus
go2rtc's talk session), which the user's test showed working. The two sessions
are independent: the recording does not disturb the view and vice versa.
Opening the live view while ring-mqtt is already streaming for a recording
does not join that stream; it opens go2rtc's own session.

### 2.7 What was removed, and why it is safe

The first version kept the old paths as a fallback until the new one had been
tried with a real doorbell. After that test they were removed:

- the ring-mqtt live view (`/ws/video`, go2rtc's `video-rtc.js` and its
  `/proxy/go2rtc/` script proxy, the webapp's `RtspHold`/`SharedHold` wake-up
  sessions on ring-mqtt, the `stream_status` WebSocket messages and the
  stages and *Live now* label they drove);
- the separate microphone-only talk connection (`/ws/talk`,
  `TALK_MAX_SECONDS`);
- the *Live view source* setting (`live_view_source`, dropped from
  `settings.json` at start-up), the go2rtc version gate, the browser's
  fallback timers (35 s / 12 s) and its 10-minute per-camera memory;
- the MJPEG fallback (`/stream/<name>`, `MJPEG_*`, ffmpeg in the webapp image).

ring-mqtt stays for everything else (events, snapshots, battery/Wi-Fi, the
recorder's stream and the event pictures). Its `stream/attributes` status is
still read, but only for the event pictures.

### 2.8 The sign-in during setup

The wizard's Ring step posts `target: "both"`. The backend signs ring-mqtt in
(2FA as before), saves its token, restarts ring-mqtt, and then immediately
starts go2rtc's sign-in with the **same email and password**, which are still
in memory for that request or in the pending 2FA session (five-minute TTL, as
before). Ring sends a second code for go2rtc's own hardware id; the response
says `{"success": true, "live": {"needs_2fa": true, "session_id": …}}` and the
form asks for *Second verification code*. Without 2FA both finish in one
request. If go2rtc's part fails (go2rtc down, Ring refuses), ring-mqtt's
sign-in stands and the wizard says so and continues; the user can also skip
the second code. Either way each camera card then offers **Set up live view**,
which runs `target: "talk"` (email, password, code).

### 2.9 Starting by itself

- When the dashboard is visible (`document.hidden` false), the settings have
  arrived with `live_autostart` on, the camera list is loaded and no
  `#/live/<id>` link is still waiting, the dashboard starts **one** live view:
  the camera the last link or notification named (`#/live/<id>`, a ding
  toast), otherwise the first camera whose `live` is `ready`. It does so again
  whenever the tab becomes visible, and when the list of playable cameras
  changes (after *Set up live view*).
- Why one: every live view is a Ring session that wakes a battery doorbell and
  keeps it awake; starting every camera would multiply that for views nobody
  asked for. The others start with their button.
- The browser closes media and signalling when the tab becomes hidden, while
  Picture-in-Picture keeps playing. Returning to the dashboard can auto-start the view. Battery cameras
  ask *Still watching?* after 5 minutes and stop a minute later; **Stop** ends
  it and it stays stopped while the tab stays visible; the backend keeps the
  Ring session for the 20 s linger, so a quick reload is instant.
- With auto-start on, closing a large view that a link opened leaves the
  camera playing in its card (it would be restarted anyway).
- Browsers allow only muted autoplay without a gesture, so the view starts
  muted; the sound button (a gesture) turns it on.



## 3. What is tested and what is assumed

Tested, backend (`tests/test_talk.py`, against fakes of `ring_doorbell`, go2rtc's
REST API, its WebSocket and its RTSP server): go2rtc's sign-in on its own and
as part of setup (`target: "both"`: ring-mqtt first, then go2rtc with the same
password and a second code; both at once without 2FA; a failed go2rtc part
does not fail setup; a wrong first code keeps the session); hardware id, 0600
file, every camera kept, `live` per camera (ready / setup / reauth / missing /
unsupported); redaction (URLs, JSON, errors relayed to the browser, the stored
token **and** the key); roll-over refreshes once and stores the rotated token;
five concurrent viewers wait for one refresh; stale or invalidated keys roll
over; the sign-in leaves a fresh key; a refused roll-over marks "Sign in
again", go2rtc being down does not; viewers of one camera share one PATCH
(never PUT) with the key; the linger keeps the stream and the keep-alive, then
DELETEs; coming back during the linger keeps everything; a new viewer waits for
a DELETE in flight; streams are re-patched when the key rolls over; removing
the sign-in drops the streams; the keep-alive DESCRIBEs go2rtc's RTSP stream
with OPTIONS and is not retried; `/ws/ring` registers, relays an offer **and a
second offer on the same upstream socket**, adds candidates, starts the
keep-alive on the answer and cleans up; `code: "setup"` without a working
sign-in, `code: "retry"` on a go2rtc auth error (key invalidated, status stays
ok); a camera added later is looked up again; `/ws/video`, `/ws/talk` and the
live-source route are gone. `tests/test_api.py`: the `live_autostart` key
(default on, off/on, kept when a client leaves it out, validated) and the stale
`live_view_source` key being dropped.

Tested, browser (headless Chromium against a stand-in backend and a fake go2rtc
played by a second Chromium page that really answers WebRTC, including
renegotiation; fake camera and microphone): the dashboard starts the live view
without a click; Talk renegotiates on the same socket and microphone audio
arrives, the live audio is muted while talking and unmuted on release; hidden
for 10 s keeps it, hidden for 30 s stops it, visible again restarts it; Stop
stays stopped while visible; with two cameras only the first starts; a
`#/live/<id>` link starts that camera in the large view only, closing the large
view keeps it playing, and coming back restarts that camera rather than the
first; with the setting off nothing starts, and the switch in Settings saves
`live_autostart` and starts it; without go2rtc's sign-in the card shows *Set up
live view*, nothing is dialled, and the sign-in from the prompt starts the
view; `code: "setup"` turns a card into the prompt; other errors show *Try
again*, which plays; `code: "retry"` is retried once without a visible error.
The setup wizard's second-code step was not driven in the browser (the
backend side is tested). Firefox and Safari were not exercised.

Assumed, not verified:
1. Two concurrent Ring live sessions (go2rtc + ring-mqtt during a recording)
   work on every camera model (the user's tests showed it for theirs).
2. Ring access tokens last an hour, so a 30-minute key is always fresh.
3. go2rtc's RTSP server is enabled on port 8554 inside the Docker network (it is
   by default).
4. Ring's device ids in go2rtc's `/api/ring` equal ring-mqtt's.
5. Browsers decode Ring's H264 over WebRTC (Chrome, Safari: yes; Firefox needs
   its OpenH264 plugin — otherwise go2rtc reports "codecs not matched" and the
   card shows *Try again*).
6. Ring accepts two sign-ins (two 2FA codes) for one account seconds apart in
   the setup wizard.

## 4. Manual test plan

Prerequisites: go2rtc **1.10.0** or newer, the dashboard opened over **HTTPS**
(`tailscale serve`) for talk, a phone and a desktop browser, someone at the
door or a second phone with the Ring app.

Useful commands:

```bash
docker compose logs -f webapp | grep -iE "ring live view|live view:"
docker compose logs -f go2rtc
# Ring streams go2rtc has right now (inside the Docker network):
docker compose exec webapp python -c "import httpx;print([k for k in httpx.get('http://go2rtc:1984/api/streams').json() if k.endswith('_ring')])"
```

**L0: An existing install.** Update without signing in again. Expect each
camera card to show **Set up live view**; events, snapshots and recordings keep
working. Click it, sign in (Ring may send a code). Expect the card to start
playing by itself.

**L1: Opening the dashboard.** Open it (wired camera first, then a battery
one). Expect the stages *Contacting Ring… → Camera waking up… → Connecting
video…* and a picture without pressing anything, muted. Webapp log: `Ring live
view on <stream> started`, once.

**L2: Talk.** Press Talk. Expect *Speaking* within well under a second after
allowing the microphone; the visitor hears you; release → you hear them; one
PeerConnection in `chrome://webrtc-internals`, its audio transceiver `sendrecv`.

**L3: Background and back.** Switch to another app for a minute. Webapp log:
the view ends ~30 s later, the `_ring` stream ~20 s after that. Come back:
the view starts again by itself.

**L4: Several cameras and links.** With two cameras, only the first starts.
Open a doorbell notification for the second: it opens large; close it, switch
away and back: the second one starts again, not the first.

**L5: Setting off.** Settings → Live view & talk → *Start live view
automatically* off, save, reload: nothing starts until Play.

**L6: Recording during a live view.** With a view open, trigger a ring or
motion. Expect the view to keep playing and the recording to be made as usual.
Repeat on a battery camera.

**L7: Sign-in refused.** Remove the go2rtc device in the Ring app → Control
Center → Authorized Client Devices, restart the webapp, open the dashboard.
Expect the card to turn into **Sign in again** after the failed attempt.
Also: restart go2rtc while no view is open, then open one. Expect a picture
after one silent retry (console: `trying again`).

**L8: Long views.** Keep a view of a mains camera open for more than an hour.
Expect `Live view: Ring sign-in refreshed through go2rtc` about every 30
minutes and no interruption.

**L9: Fresh setup.** Run setup again (Settings → Run setup again) and sign in:
Ring sends two codes; the second is asked for as *Second verification code*.

### Rollback

Deploy the previous webapp image; nothing else needs undoing (the previous
image still has the ring-mqtt live view and MJPEG). Remove the go2rtc device
under Ring app → Control Center → Authorized Client Devices if it is no longer
wanted.

## 5. Risks

- **Installs that never did the second sign-in** have no live view until they
  do: the card says **Set up live view** and needs the Ring password and
  possibly a 2FA code. Nothing else depends on it.
- **No fallback.** When go2rtc's Ring source fails for reasons a retry does
  not fix (Ring outage, a codec the browser lacks, port 8555 unreachable),
  there is no picture at all; before, ring-mqtt or MJPEG might have shown one.
- **Token rotation.** At most one Ring refresh per 30 minutes of viewing, but
  the chain still lives partly in go2rtc's memory: if go2rtc's cached client
  refreshes on its own or Ring's access tokens last less than
  `RING_KEY_FRESH_SECONDS`, the stored token may be consumed behind the
  webapp's back; the next roll-over then fails and the card asks to sign in
  again (with 2FA). Lower `RING_KEY_FRESH_SECONDS` if that happens.
- **Auto-start costs.** Every dashboard visit with a battery doorbell now
  wakes it (one camera), and after an idle period it costs one Ring token
  refresh. Wall tablets showing the dashboard all day keep a mains camera
  streaming; battery cameras still ask *Still watching?*. The setting turns it
  off.
- **Token in go2rtc's logs and API.** While a `_ring` stream exists, go2rtc's
  `/api/streams` (port 1984, unpublished by default) shows the key. go2rtc logs
  it at warn level on a producer error (§1.7). Do not publish 1984, and treat
  go2rtc's logs as secret. openring itself never logs or returns a token.
- **Two Ring sessions** whenever a recording runs during a live view (§2.6).
- **Two talkers at once** on one camera (two tabs) interleave their audio into
  the one backchannel. Between presses nothing is sent, so taking turns works.
- **Echo.** AEC quality varies by device; half-duplex remains the mitigation.
