---
description: Find and play openring event clips, manage recording and retention settings, and store clips on a NAS.
---

# Recording & NAS

The **recorder** service listens for motion and doorbell events on MQTT and saves clips locally. Open **Activity** to browse them. On a phone, tap **Activity** in the bottom bar.

## Find a recording

1. Choose **All dates** beside **Activity**. The number under each date counts matching timeline rows. A visit with several clips counts once.
2. Use the arrows to skip to the previous or next month with matches, or choose a month by name. Select a highlighted day to see its activity.
3. Tap a recording to play it. Use the **×** beside the date to return to all dates and keep your other filters.

You can filter by event type, **Saved**, visitor or camera before opening the calendar. The calendar counts update with those filters. The three summary cards always show totals for the whole selected day, or today when viewing all dates.

Dates follow the time zone of the phone or computer viewing the dashboard. A visit that crosses midnight stays on the day it started. A notification's **See event** action clears the filters to open that visit.

## What gets recorded

Configure it in [Settings → Video Recording](/configuration/settings#recording):

- **Record on Motion** and **Record on Doorbell** — switch each event type on or off
- **Clip Duration** — 10 to 300 seconds, 60 by default
- **Clip Retention** — clips older than this many days are deleted automatically (0 keeps them forever)

A few rules worth knowing:

- One recording per camera at a time. Motion walking up and a ring a few seconds later are the same **visit** (`EVENT_MERGE_WINDOW`, default 60 s, set on webapp **and** recorder): if the running clip already showed the visitor at the door for ~30 s, there is no second clip; a late ding still gets a follow-up (at most two extra clips).
- A failed attempt is retried three times; the log shows ffmpeg's last error line.
- The recorder keeps **512 MB free** on the recordings volume by deleting the oldest unbookmarked clips. It only skips a recording (log: `not recording`) when deleting would not free enough, e.g. something else filled the disk.

## Saving a clip

Open a recording in the timeline and select the bookmark beside Download. **Saved** shows bookmarked clips across cameras. Bookmark each clip you want to keep, including any follow-ups in the same visit.

Bookmarks protect the original video from manual deletion, retention and low-disk cleanup. Remove the bookmark to allow deletion again. If protected clips fill the disk, new recordings may stop. When moving recordings, keep each `.mp4.bookmark` file beside its video.

## Where clips are stored

By default in `data/videos/`, one folder per camera:

```
data/videos/
└── <device_id>/
    ├── 20260316_124334_motion.mp4
    └── 20260316_134512_ding.mp4
```

Filenames use the container's local time — set [`TZ`](/configuration/environment#tz) so they match yours.

## Store recordings on a NAS

Point **both** the recorder and the webapp at your NAS mount. The recorder writes the clips and the webapp lists, plays and deletes them. If only the recorder moves, new clips are saved but do not appear in Activity.

Put this in `docker-compose.override.yml`, not in `docker-compose.yml`, so updates keep working:

```yaml
services:
  recorder:
    volumes:
      - /mnt/nas/ring-videos:/videos   # ← your NAS mount point
  webapp:
    volumes:
      - /mnt/nas/ring-videos:/videos   # ← the same folder
```

```bash
docker compose up -d
```

Compose replaces the default `./data/videos:/videos` mount with this one, because both target `/videos`.

::: tip Keep existing clips
Clips are not moved automatically. Copy `data/videos/*` to the NAS folder if you want to keep them.
:::

The NAS share must be mounted on the Docker host (e.g. via `/etc/fstab`) before the containers start, and the containers must be able to write to it.

## Turning recording off

To run openring without recording at all, disable the recorder service in `docker-compose.override.yml`:

```yaml
services:
  recorder:
    profiles: ["disabled"]
```

Recordings missing? See [Recordings are not being saved](/troubleshooting#recordings-are-not-being-saved).
