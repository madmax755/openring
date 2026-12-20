import { memo, useRef, useState } from 'react'
import {
  Bell,
  Bookmark,
  Download,
  Footprints,
  Image as ImageIcon,
  Loader2,
  PersonStanding,
  Play,
  ScanFace,
  Trash2,
  X,
} from 'lucide-react'
import AddFaceButton from '@/components/AddFaceButton'
import { Button } from '@/components/ui/button'
import { buttonVariants } from '@/components/ui/button-variants'
import { formatAbsoluteTime, formatClockTime } from '@/lib/time'
import { clipSeconds, clipStart, type ActivityKind, type TimelineItem } from '@/lib/timeline'
import { cn } from '@/lib/utils'
import type { Clip, RingEvent } from '@/types'

const KIND_META: Record<ActivityKind, { title: string; icon: typeof Bell; tint: string }> = {
  ding: { title: 'Doorbell rang', icon: Bell, tint: 'bg-primary/10 text-primary' },
  person: { title: 'Person detected', icon: PersonStanding, tint: 'bg-person/10 text-person' },
  motion: { title: 'Motion detected', icon: Footprints, tint: 'bg-motion/10 text-motion' },
}

function formatBytes(bytes: number): string {
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`
}

function formatDuration(seconds: number): string {
  const m = Math.floor(seconds / 60)
  return `${m}:${String(seconds % 60).padStart(2, '0')}`
}

// Encoded per segment: a device id or file name is not guaranteed URL-safe.
const clipUrl = (clip: Clip) =>
  `/recordings/files/${encodeURIComponent(clip.device_id)}/${encodeURIComponent(clip.filename)}`

const thumbnailUrl = (event: RingEvent) => `/api/events/${encodeURIComponent(event.id)}/thumbnail`

/** One row: a visit with its picture and clips, or a recording on its own. Opens in place. */
const TimelineRow = memo(function TimelineRow({
  item,
  visitor,
  name,
  open,
  deleting,
  onToggle,
  saving,
  onBookmark,
  onDelete,
}: {
  item: TimelineItem
  visitor: string | null
  name: string | null
  open: boolean
  /** Path of the clip being deleted, if any. */
  deleting: string | null
  onToggle: () => void
  saving: string | null
  onBookmark: (clip: Clip) => Promise<void>
  onDelete: (clip: Clip) => void
}) {
  const meta = KIND_META[item.kind]
  const Icon = meta.icon
  const clips = item.clips
  // A visit can have a follow-up clip: they play one after the other.
  const [clipIndex, setClipIndex] = useState(0)
  const index = Math.min(clipIndex, Math.max(clips.length - 1, 0))
  const clip: Clip | undefined = clips[index]
  const lengths = clips.map(c => clipSeconds(c))
  // The visit's total, when every clip's length is known.
  const seconds =
    lengths.length > 0 && lengths.every(l => l !== null) ? lengths.reduce((sum, l) => sum + l, 0) : null
  const [failed, setFailed] = useState(false)
  const media = useRef<HTMLDivElement>(null)
  const [thumbFailed, setThumbFailed] = useState(false)
  // The event's own picture, taken once the camera was awake (backend §1).
  const thumb = item.event?.thumbnail && !thumbFailed ? thumbnailUrl(item.event) : null
  const openable = !!clip || !!thumb
  const time = formatClockTime(item.time)

  return (
    <li
      data-key={item.key}
      className="scroll-mt-[calc(6rem+var(--safe-top))] rounded-2xl border bg-card p-3 shadow-card animate-fade-in"
    >
      <div className="flex items-center gap-3">
        {thumb ? (
          <button
            type="button"
            onClick={onToggle}
            tabIndex={-1}
            aria-hidden
            className="relative h-12 w-18 shrink-0 overflow-hidden rounded-xl bg-muted"
          >
            <img
              src={thumb}
              alt=""
              loading="lazy"
              decoding="async"
              onError={() => setThumbFailed(true)}
              className="h-full w-full object-cover"
            />
            <span
              className={`absolute bottom-1 left-1 flex h-5 w-5 items-center justify-center rounded-md bg-card/90 ${meta.tint.split(' ').find(c => c.startsWith('text-'))}`}
            >
              <Icon className="h-3 w-3" />
            </span>
          </button>
        ) : (
          <span className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl ${meta.tint}`}>
            <Icon className="h-[18px] w-[18px]" aria-hidden />
          </span>
        )}
        <div className="min-w-0 flex-1">
          <p className="truncate text-[15px] font-medium leading-tight">{meta.title}</p>
          {visitor && (
            <p className="mt-1 flex items-center gap-1 text-[13px] font-medium text-person">
              <ScanFace aria-hidden className="h-3.5 w-3.5 shrink-0" />
              <span className={open ? 'break-words min-w-0' : 'truncate'} title={visitor}>
                {visitor}
              </span>
            </p>
          )}
          <p className="mt-0.5 truncate text-[13px] text-muted-foreground">
            <time
              dateTime={new Date(item.time).toISOString()}
              title={formatAbsoluteTime(item.time)}
              className="tabular-nums"
            >
              {time}
            </time>
            {name && <> · {name}</>}
            {item.rangAfter !== null && (
              <span title={`Motion ${item.rangAfter} s before the ring`}> · motion first</span>
            )}
            {clips.length > 1 && <> · {clips.length} clips</>}
            {!item.event && <> · recording</>}
          </p>
        </div>
        {openable && (
          <Button
            variant={open ? 'secondary' : 'soft'}
            className="h-11 shrink-0 rounded-full px-3.5"
            aria-expanded={open}
            aria-label={
              open
                ? 'Close'
                : clips.length > 1
                  ? `Play ${clips.length} clips from ${time}`
                  : clip
                    ? `Play clip from ${time}`
                    : `Show picture from ${time}`
            }
            onClick={() => {
              setFailed(false)
              if (!open) setClipIndex(0)
              onToggle()
            }}
          >
            {open ? (
              <X className="h-4 w-4" />
            ) : clip ? (
              <Play className="h-3.5 w-3.5 fill-current" />
            ) : (
              <ImageIcon className="h-4 w-4" />
            )}
            <span className="tabular-nums">
              {open ? 'Close' : clip ? (seconds !== null ? formatDuration(seconds) : 'Play') : 'View'}
            </span>
          </Button>
        )}
      </div>

      {open && openable && (
        <div ref={media} className="mt-3 animate-fade-in">
          {item.auto_reply && (
            <p className="mb-2 text-[13px] text-muted-foreground">
              {item.auto_reply === 'sent'
                ? 'Automatic reply sent'
                : item.auto_reply === 'unavailable'
                  ? 'Automatic reply unavailable. Set up live view for this camera.'
                  : 'Automatic reply failed. Check the saved reply and camera connection.'}
            </p>
          )}
          {!clip ? (
            <img
              src={thumb ?? undefined}
              alt={`${meta.title} at ${time}`}
              className="max-h-[70vh] w-full rounded-xl bg-black object-contain"
            />
          ) : failed ? (
            <p
              className="rounded-xl bg-muted px-4 py-6 text-center text-sm text-muted-foreground"
              role="alert"
            >
              This clip cannot be played. If it is brand new it may still be recording — try again in a
              minute.
            </p>
          ) : (
            // oxlint-disable-next-line jsx-a11y/media-has-caption -- camera recordings have no captions to offer
            <video
              key={clip.path}
              src={clipUrl(clip)}
              poster={index === 0 ? (thumb ?? undefined) : undefined}
              controls
              autoPlay
              playsInline
              onError={() => setFailed(true)}
              onEnded={() => {
                if (index + 1 < clips.length) setClipIndex(index + 1)
              }}
              // Any clip shape letterboxes instead of being forced into 16:9 (PR #3).
              className="max-h-[70vh] w-full rounded-xl bg-black object-contain"
            />
          )}
          {clips.length > 1 && (
            <div
              // oxlint-disable-next-line jsx-a11y/prefer-tag-over-role -- a <fieldset> cannot be a flex container in older mobile browsers
              role="group"
              aria-label="Clips of this visit"
              className="mt-2 flex gap-1 rounded-xl bg-muted p-1"
            >
              {clips.map((c, i) => {
                const length = lengths[i] ?? null
                return (
                  <button
                    key={c.path}
                    type="button"
                    aria-pressed={i === index}
                    onClick={() => {
                      setFailed(false)
                      setClipIndex(i)
                    }}
                    className={cn(
                      "relative h-9 min-w-0 flex-1 rounded-lg px-2 text-[13px] after:absolute after:-inset-y-1 after:inset-x-0 after:content-[''] font-medium tabular-nums transition-colors focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring",
                      i === index
                        ? 'bg-card text-foreground shadow-card'
                        : 'text-muted-foreground hover:text-foreground',
                    )}
                  >
                    Clip {i + 1}
                    {length !== null && (
                      <span className="text-muted-foreground"> · {formatDuration(length)}</span>
                    )}
                  </button>
                )
              })}
            </div>
          )}
          {clip && (
            <p className="mt-2 pl-1 text-xs text-muted-foreground tabular-nums">
              {formatAbsoluteTime(clips.length > 1 ? clipStart(clip) || item.time : item.time)} ·{' '}
              {formatBytes(clip.size)}
            </p>
          )}
          <div className="mt-2 flex flex-wrap items-center gap-1">
            {(!clip || !failed) && <AddFaceButton key={clip?.path ?? thumb} mediaRoot={media} />}
            {clip && (
              <div className="ml-auto flex items-center gap-1">
                <Button
                  size="icon"
                  variant="ghost"
                  className="h-11 w-11 rounded-full"
                  aria-label={clip.bookmarked ? 'Remove bookmark' : 'Bookmark recording'}
                  title={
                    clip.bookmarked
                      ? 'Remove bookmark and allow deletion'
                      : 'Bookmark to protect from deletion'
                  }
                  disabled={saving !== null || deleting === clip.path}
                  onClick={() => {
                    void onBookmark(clip)
                  }}
                >
                  {saving === clip.path ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Bookmark className={cn('h-4 w-4', clip.bookmarked && 'fill-current text-primary')} />
                  )}
                </Button>
                <a
                  href={clipUrl(clip)}
                  download={clip.filename}
                  className={cn(buttonVariants({ variant: 'ghost', size: 'icon' }), 'h-11 w-11 rounded-full')}
                  title="Download"
                  aria-label={`Download ${clip.filename}`}
                >
                  <Download className="h-4 w-4" />
                </a>
                <Button
                  size="icon"
                  variant="ghost"
                  className="h-11 w-11 rounded-full text-destructive hover:bg-destructive/10 hover:text-destructive"
                  title={clip.bookmarked ? 'Remove bookmark before deleting' : 'Delete recording'}
                  aria-label={`Delete ${clip.filename}`}
                  disabled={clip.bookmarked === true || saving === clip.path || deleting === clip.path}
                  onClick={() => onDelete(clip)}
                >
                  {deleting === clip.path ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Trash2 className="h-4 w-4" />
                  )}
                </Button>
              </div>
            )}
          </div>
        </div>
      )}
    </li>
  )
})

export default TimelineRow
