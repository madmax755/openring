# Settings in the web UI

Open **Settings** (gear). Stored in `data/webapp/settings.json` — applies immediately, no restart.

## Ring account

Shows whether ring-mqtt is signed in. **Run setup again** replays the [wizard](/guide/installation#setup-wizard) (re-check services or sign in to another account).

## Cameras

Rename or hide cameras. Hidden IDs are stored in `disabled_cameras`; names in `camera_names`.

## Video recording {#recording}

| Setting | Default | Notes |
|---|---|---|
| Record on Motion | on | |
| Record on Doorbell | on | |
| Clip Duration | 60 s | Clamped 10–300 |
| Clip Retention | 30 days | `0` = keep forever |

Clips: `data/videos/<device_id>/`. See [Recording & NAS](/guides/recording).

## Notifications {#notifications}

| Setting | Default | Notes |
|---|---|---|
| This device (Web Push) | Off | **Enable on this device** / **Send test** / **Disable on this device**. Needs HTTPS (and Home Screen install on iOS) — [Phone](/guide/phone) |
| Dashboard address | empty | Under *Links and other services*. Where a tap on an **ntfy/Gotify** alert opens. If it is `https://…` it is also the VAPID `sub` claim. Web Push taps open in the app regardless. |
| ntfy or Gotify URL | empty | Optional server-side channel, with **Send a test to this URL** |
| Notify on Motion / Doorbell / Person / Low battery / Connection lost | on (person on) | |
| Low battery threshold | 20% | |
| Motion cooldown | 5 min | Per camera between motion alerts |
| Quiet hours | off | Local start/end, optional “allow ding” |
| Muted cameras | none | Never alert |
| Snooze | off | Pause all alerts for a while — [Phone](/guide/phone#snooze) |

## Live view & talk

| Setting | Default | Notes |
|---|---|---|
| Ring sign-in for go2rtc | done by the setup wizard | Separate from ring-mqtt's; stored in `data/webapp/talk-auth.json`. **Set up live view** / **Sign in again** when missing or refused; **Remove sign-in** forgets it |
| Start live view automatically | on | `live_autostart`. When the dashboard is visible, start one live view: the camera a link named, otherwise the first |

To browse recordings without waking a battery camera each time you open the dashboard, turn off **Start live view automatically** and select **Save**. You can still start a camera with **Watch live**.

Talk needs HTTPS for the microphone. See [Live streaming](/guides/streaming), [Phone](/guide/phone#two-way-talk-microphone) and the [design notes](/development/two-way-talk).

## Saved replies

Named clips recorded in the dashboard and played through the doorbell from the live view. Stored in `data/webapp/replies/` (audio files plus `index.json`). Up to 30 replies, 20 seconds each. Recording needs HTTPS, the same as Talk.

## Known faces {#known-faces}

Face recognition starts **off**. It runs on the webapp server using OpenCV YuNet and SFace. No API key is needed.

1. Turn on **Recognize visitors**. Add a name and a clear photo of one person who has agreed to be added. Use JPEG, PNG or WebP up to 8 MB and 16 megapixels.
2. Open a person's row to rename them or add photos in different lighting. You can save up to five photos per person and 50 people.
3. For an automatic greeting, record a message under **Saved replies**. Choose it under **Automatic reply**, choose **Motion or doorbell ring** or **Doorbell ring only**, and optionally limit the rule to one camera. Select **Save changes**. Choose **Off** to remove the rule.

New visits use the event picture and, when available, a second frame about three seconds later. Matching uses an active recording stream or a recent Ring snapshot. A sleeping camera stays asleep if there is no recording. Without a fresh image, the visit stays unlabeled. Existing clips are not rescanned.

Look for **Looks like Ben** on camera cards, in-app alerts and timeline rows. Use **All visitors** in Activity to filter by name. A detected face without a clear match is labeled **Unrecognized face**.

[Motion and doorbell alerts](/guides/notifications) include recognized names. Names can appear on lock screens and go to your configured ntfy or Gotify server. Anyone with access to that topic or app can see them. Turning recognition off or forgetting a person leaves messages already sent on those devices and services.

### Add a face from a recording

1. In **Activity**, open a clip. Choose **Saved** to find bookmarked clips. Seek to a clear view of someone who has agreed to be added, then select **Add face**. This pauses the clip at that frame.
2. Tap or drag the square over one face. Use **Crop size** to leave a little room around the head. Check the preview. On a keyboard, use the arrow keys to move the square.
3. Enter a name and select **Save face**, or choose someone under **Add to** and select **Add photo**. For a group, choose **Add another face** to reuse the same frame.

You can also open an event picture in **Activity** or use the face icon beside the camera name on a snapshot or live camera card. The live stream keeps playing while you edit the frozen picture.

Only the crop goes to your server when you save. The original recording and its labels stay as they were. Saving a face leaves recognition and reply settings unchanged. To match future visits, turn on **Settings → Known faces → Recognize visitors**.

### Automatic playback

The server sends the reply through the camera that saw the person, even with the dashboard closed. Set up **Live view & talk** for that camera. Use the updated Compose file so go2rtc can read `./data/webapp/replies` at `/replies` read-only. If you moved the reply folder, update that mount as well.

Playback requires a stronger match than a label. Groups and ambiguous matches skip the greeting. A visit can trigger one attempt, with a one-minute cooldown per camera. Open the visit for the send result. A sent message means go2rtc accepted playback. Notification snooze and quiet hours only affect notifications.

Treat matches as suggestions. A photograph or a similar-looking person can fool the model. Anyone nearby can hear an automatic reply, so avoid private information and entry codes.

### Stored data

The server discards uploaded photos after extracting numeric face templates. Names, templates and rules live in `data/webapp/faces.json`. Visits and the recording index use person IDs. Protect dashboard access and backups. Turning recognition off pauses matching and replies. **Forget** removes that person's templates, rule and name from the dashboard. Existing camera pictures, clips and previous backups remain.

## App access {#access}

| Setting | Default | Notes |
|---|---|---|
| Password protection | off | bcrypt hash in settings; cookie sessions ~30 days |

One shared password; many concurrent sessions. Changing the password clears existing sessions. Use this if the UI is reachable beyond your LAN — plus HTTPS ([Exposing](/guide/exposing)).
