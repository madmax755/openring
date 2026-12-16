import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Bell,
  Download,
  Footprints,
  Image as ImageIcon,
  Loader2,
  PersonStanding,
  Play,
  RefreshCw,
  Trash2,
  Video,
  X,
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import { buttonVariants } from '@/components/ui/button-variants'
import { api, ApiError, errorMessage } from '@/lib/api'
import { cameraName } from '@/lib/cameras'
import { formatAbsoluteTime, formatClockTime, formatDayLabel, useDocumentVisible, useNow } from '@/lib/time'
import { buildTimeline, clipSeconds, countToday, type ActivityKind, type TimelineItem } from '@/lib/timeline'
import { useLatest } from '@/hooks/useLatest'
import { cn, type EffectCleanup } from '@/lib/utils'
import type { Camera, Clip, RingEvent } from '@/types'

interface Props {
  events: RingEvent[]
  cameras: Camera[]
  /** Time (ms) of the latest motion/ding event; 0 if none since the page loaded. */
  lastEventAt: number
  /** Classes that place the sticky day headings below whatever is above them. */
  stickyClass?: string
  /** Bring this event into view and open it (a #/event/<id> deep link). */
  focusEvent?: { id: string; token: number } | null
}

// A month of clips can be thousands of rows. Rendering them all at once froze
// a phone for seconds; this many are shown, and more on request.
const PAGE_SIZE = 40

// After a motion/ding event a clip is being recorded. The list is re-read at
// these offsets from the event: early enough to show a short clip promptly,
// late enough to catch the longest one (300 s plus the camera's wake-up).
// Four requests at most, and fewer once the list has settled — the listing
// stats every file on the Pi's SD card, so it must not be polled freely.
const FOLLOW_UP_AFTER_MS = [20_000, 80_000, 200_000, 380_000]
const STALE_AFTER_MS = 60_000

type KindFilter = 'all' | ActivityKind

const KIND_FILTERS: { key: KindFilter; label: string }[] = [
  { key: 'all', label: 'All' },
  { key: 'ding', label: 'Rings' },
  { key: 'motion', label: 'Motion' },
  { key: 'person', label: 'People' },
]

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

/** Enough to tell whether a re-read of the list brought anything new. */
function signatureOf(clips: Clip[]): string {
  let bytes = 0
  for (const clip of clips) bytes += clip.size
  return `${clips.length}:${clips[0]?.path ?? ''}:${bytes}`
}

export default function Timeline({
  events,
  cameras,
  lastEventAt,
  stickyClass = 'top-0',
  focusEvent = null,
}: Props) {
  // null until the first load has finished (successfully or not).
  const [clips, setClips] = useState<Clip[] | null>(null)
  const [busy, setBusy] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  // The one row that is open: its clip playing, or its picture shown large.
  const [openKey, setOpenKey] = useState<string | null>(null)
  const [deleting, setDeleting] = useState<string | null>(null)
  const [cameraFilter, setCameraFilter] = useState('all')
  const [kindFilter, setKindFilter] = useState<KindFilter>('all')
  const [limit, setLimit] = useState(PAGE_SIZE)
  const visible = useDocumentVisible()
  const now = useNow()

  const loadSeq = useRef(0)
  const loadedAt = useRef(0)
  const signature = useRef('')

  /** Resolves to the list's signature, or null if the load failed or was superseded. */
  const load = useCallback(async (): Promise<string | null> => {
    const seq = ++loadSeq.current
    setBusy(true)
    try {
      const data = await api.get<Clip[]>('/api/recordings')
      if (seq !== loadSeq.current) return null
      const list = Array.isArray(data) ? data : []
      const sig = signatureOf(list)
      // An unchanged list keeps its identity, so nothing below re-renders.
      if (sig !== signature.current || loadedAt.current === 0) setClips(list)
      signature.current = sig
      loadedAt.current = Date.now()
      setLoadError(null)
      return sig
    } catch (err) {
      if (seq !== loadSeq.current) return null
      setLoadError(`Could not load the recordings: ${errorMessage(err, 'unknown error')}`)
      setClips(prev => prev ?? [])
      return null
    } finally {
      if (seq === loadSeq.current) setBusy(false)
    }
  }, [])

  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect -- the first load shows the busy state as it starts, as every load does
    void load()
  }, [load])

  // New clips appear by themselves: follow each event with a few re-reads.
  useEffect((): EffectCleanup => {
    if (!lastEventAt) return undefined
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | undefined
    let step = 0
    let changed = false
    let previous = signature.current
    /** When the next re-read is due, or null once they have all run. */
    const nextDue = () => {
      const after = FOLLOW_UP_AFTER_MS[step]
      return after === undefined ? null : lastEventAt + after
    }
    // Opened long after the event: the load on mount already covers the past.
    for (let due = nextDue(); due !== null && due <= Date.now(); due = nextDue()) step++

    const schedule = () => {
      if (cancelled) return
      const due = nextDue()
      if (due === null) return
      step++
      timer = setTimeout(
        () => {
          void run()
        },
        Math.max(due - Date.now(), 0),
      )
    }
    const run = async () => {
      // Hidden: skip this one; becoming visible re-reads a stale list anyway.
      if (!document.hidden) {
        const sig = await load()
        if (cancelled) return
        if (sig !== null) {
          if (sig !== previous) {
            changed = true
            previous = sig
          }
          // The clip showed up (or grew) and has now stopped changing: done.
          else if (changed) return
        }
      }
      schedule()
    }
    schedule()
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [lastEventAt, load])

  // Back from the background with a list that may have aged meanwhile.
  useEffect(() => {
    if (visible && loadedAt.current && Date.now() - loadedAt.current > STALE_AFTER_MS) void load()
  }, [visible, load])

  const deleteClip = useCallback(async (clip: Clip) => {
    if (!window.confirm(`Delete this recording (${clip.filename})? This cannot be undone.`)) return
    setDeleting(clip.path)
    setActionError(null)
    const remove = () =>
      setClips(prev => {
        const next = prev?.filter(c => c.path !== clip.path) ?? null
        if (next) signature.current = signatureOf(next)
        return next
      })
    try {
      await api.delete(
        `/api/recordings/${encodeURIComponent(clip.device_id)}/${encodeURIComponent(clip.filename)}`,
      )
      remove()
      setOpenKey(key => (key === `c:${clip.path}` ? null : key))
    } catch (err) {
      // Already gone (retention, or deleted from another device) is not a failure.
      if (err instanceof ApiError && err.status === 404) remove()
      else setActionError(`Could not delete the recording: ${errorMessage(err, 'unknown error')}`)
    } finally {
      setDeleting(null)
    }
  }, [])

  const onDeleteClip = useCallback(
    (clip: Clip) => {
      void deleteClip(clip)
    },
    [deleteClip],
  )

  const items = useMemo(() => buildTimeline(events, clips ?? []), [events, clips])
  const itemsRef = useLatest(items)

  // Deep link: clear the filters that could hide the event, page far enough
  // down to reach it, open it, and scroll to it once it is rendered.
  const pendingScroll = useRef<string | null>(null)
  useEffect(() => {
    if (!focusEvent) return
    const key = `e:${focusEvent.id}`
    // A deep link arrives from outside (a notification tap): it resets the
    // filters once, as a click on them would, rather than being derived state.
    // oxlint-disable-next-line react/set-state-in-effect -- see above
    setKindFilter('all')
    setCameraFilter('all')
    const index = itemsRef.current.findIndex(i => i.key === key)
    if (index >= 0) setLimit(l => Math.max(l, Math.ceil((index + 1) / PAGE_SIZE) * PAGE_SIZE))
    setOpenKey(key)
    pendingScroll.current = key
  }, [focusEvent, itemsRef])
  useEffect(() => {
    const key = pendingScroll.current
    if (!key) return
    const row = document.querySelector(`[data-key="${CSS.escape(key)}"]`)
    if (!row) return
    pendingScroll.current = null
    row.scrollIntoView({ block: 'center', behavior: 'smooth' })
  })
  const today = useMemo(() => countToday(items, now), [items, now])

  // Cameras that appear in the data, named where the camera list knows them.
  const deviceIds = useMemo(() => Array.from(new Set(items.map(i => i.device_id))), [items])
  // A filter for a camera whose items are all gone would hide everything.
  const activeCamera = deviceIds.includes(cameraFilter) ? cameraFilter : 'all'

  const filtered = useMemo(
    () =>
      items.filter(
        i =>
          (activeCamera === 'all' || i.device_id === activeCamera) &&
          (kindFilter === 'all' ||
            i.kind === kindFilter ||
            // "Motion" includes people: a person is motion with a label on it.
            (kindFilter === 'motion' && i.kind === 'person')),
      ),
    [items, activeCamera, kindFilter],
  )

  // Only the visible slice is grouped — and only it is ever turned into DOM.
  const days = useMemo(() => {
    const groups: { label: string; items: TimelineItem[] }[] = []
    let last: (typeof groups)[number] | undefined
    for (const item of filtered.slice(0, limit)) {
      const label = formatDayLabel(item.time, now)
      if (last && last.label === label) last.items.push(item)
      else {
        last = { label, items: [item] }
        groups.push(last)
      }
    }
    return groups
  }, [filtered, limit, now])

  const loading = clips === null && events.length === 0
  const remaining = filtered.length - Math.min(limit, filtered.length)
  const showCameraName = deviceIds.length > 1

  return (
    <div>
      {/* Today at a glance */}
      <div className="grid grid-cols-3 gap-2">
        <Stat
          label={today.ding === 1 ? 'Ring' : 'Rings'}
          value={today.ding}
          tint="text-primary"
          icon={Bell}
        />
        <Stat label="Motion" value={today.motion} tint="text-motion" icon={Footprints} />
        <Stat
          label={today.person === 1 ? 'Person' : 'People'}
          value={today.person}
          tint="text-person"
          icon={PersonStanding}
        />
      </div>
      <p className="sr-only">
        Today: {today.ding} rings, {today.motion} motion, {today.person} people.
      </p>

      {/* Filters */}
      <div className="mt-4 flex flex-wrap items-center gap-2">
        {/* oxlint-disable-next-line jsx-a11y/prefer-tag-over-role -- a <fieldset> cannot be a flex container in older mobile browsers */}
        <div role="group" aria-label="Filter by type" className="flex min-w-0 flex-1 rounded-xl bg-muted p-1">
          {KIND_FILTERS.map(f => (
            <button
              key={f.key}
              type="button"
              aria-pressed={kindFilter === f.key}
              onClick={() => {
                setKindFilter(f.key)
                setLimit(PAGE_SIZE)
              }}
              className={cn(
                "relative h-9 min-w-0 flex-1 rounded-lg px-2 text-[13px] after:absolute after:-inset-y-1 after:inset-x-0 after:content-[''] font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                kindFilter === f.key
                  ? 'bg-card text-foreground shadow-card'
                  : 'text-muted-foreground hover:text-foreground',
              )}
            >
              {f.label}
            </button>
          ))}
        </div>
        <Button
          size="icon"
          variant="ghost"
          className="h-11 w-11 shrink-0 rounded-xl"
          title="Reload recordings"
          aria-label="Reload recordings"
          disabled={busy}
          onClick={() => {
            void load()
          }}
        >
          <RefreshCw className={`h-4 w-4 ${busy ? 'animate-spin' : ''}`} />
        </Button>
        {deviceIds.length > 1 && (
          <select
            aria-label="Filter by camera"
            value={activeCamera}
            onChange={e => {
              setCameraFilter(e.target.value)
              setLimit(PAGE_SIZE)
            }}
            className="h-11 w-full rounded-xl border border-input bg-card px-3 text-base text-foreground sm:text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <option value="all">All cameras</option>
            {deviceIds.map(id => (
              <option key={id} value={id}>
                {cameraName(cameras, id)}
              </option>
            ))}
          </select>
        )}
      </div>

      {(!!loadError || !!actionError) && (
        <div
          role="alert"
          className="mt-3 flex items-start justify-between gap-3 rounded-xl bg-destructive/10 px-4 py-3 text-sm text-destructive"
        >
          <span>{actionError ?? loadError}</span>
          <button
            type="button"
            className="-my-3 min-h-[44px] shrink-0 px-1 font-medium underline underline-offset-2"
            onClick={() => {
              if (actionError) setActionError(null)
              else void load()
            }}
          >
            {actionError ? 'Dismiss' : 'Retry'}
          </button>
        </div>
      )}

      {loading ? (
        <TimelineSkeleton />
      ) : filtered.length === 0 ? (
        <div className="mt-4 flex flex-col items-center justify-center gap-2 rounded-2xl border border-dashed px-6 py-12 text-center">
          <span className="flex h-12 w-12 items-center justify-center rounded-2xl bg-muted">
            <Video className="h-5 w-5 text-muted-foreground" />
          </span>
          <p className="mt-1 text-[15px] font-medium">
            {items.length === 0 ? 'All quiet' : 'Nothing matches this filter'}
          </p>
          <p className="max-w-xs text-sm text-muted-foreground">
            {items.length === 0
              ? 'Rings, motion and their recordings will show up here.'
              : 'Try another type or camera.'}
          </p>
        </div>
      ) : (
        <>
          {days.map(day => (
            <section key={day.label} aria-label={day.label} className="mt-4">
              <h3
                className={cn(
                  'sticky z-10 -mx-1 bg-background/90 px-1 py-2 text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground backdrop-blur',
                  stickyClass,
                )}
              >
                {day.label}
              </h3>
              <ul className="space-y-2">
                {day.items.map(item => (
                  <TimelineRow
                    key={item.key}
                    item={item}
                    name={showCameraName ? cameraName(cameras, item.device_id) : null}
                    open={openKey === item.key}
                    deleting={!!item.clip && deleting === item.clip.path}
                    onToggle={() => setOpenKey(k => (k === item.key ? null : item.key))}
                    onDelete={onDeleteClip}
                  />
                ))}
              </ul>
            </section>
          ))}

          {remaining > 0 && (
            <Button
              variant="outline"
              className="mt-4 h-11 w-full rounded-xl"
              onClick={() => setLimit(n => n + PAGE_SIZE)}
            >
              Show {Math.min(PAGE_SIZE, remaining)} more
              <span className="text-muted-foreground">· {remaining} older</span>
            </Button>
          )}
          {clips === null && (
            <output className="mt-3 flex items-center justify-center gap-2 text-xs text-muted-foreground">
              <Loader2 className="h-3.5 w-3.5 animate-spin" /> Loading recordings…
            </output>
          )}
        </>
      )}
    </div>
  )
}

function Stat({
  label,
  value,
  tint,
  icon: Icon,
}: {
  label: string
  value: number
  tint: string
  icon: typeof Bell
}) {
  return (
    <div className="rounded-2xl border bg-card px-3 py-3 shadow-card">
      <div className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
        <Icon className={`h-3.5 w-3.5 ${tint}`} aria-hidden />
        <span className="truncate">{label}</span>
      </div>
      <p className="mt-1 text-2xl font-semibold tabular-nums tracking-tight">{value}</p>
      <p className="text-[11px] text-muted-foreground">today</p>
    </div>
  )
}

const thumbnailUrl = (event: RingEvent) => `/api/events/${encodeURIComponent(event.id)}/thumbnail`

const TimelineRow = memo(function TimelineRow({
  item,
  name,
  open,
  deleting,
  onToggle,
  onDelete,
}: {
  item: TimelineItem
  name: string | null
  open: boolean
  deleting: boolean
  onToggle: () => void
  onDelete: (clip: Clip) => void
}) {
  const meta = KIND_META[item.kind]
  const Icon = meta.icon
  const clip = item.clip
  const seconds = clip ? clipSeconds(clip) : null
  const [failed, setFailed] = useState(false)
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
            className="relative h-12 w-[4.5rem] shrink-0 overflow-hidden rounded-xl bg-muted"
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
          <p className="mt-0.5 truncate text-[13px] text-muted-foreground">
            <time
              dateTime={new Date(item.time).toISOString()}
              title={formatAbsoluteTime(item.time)}
              className="tabular-nums"
            >
              {time}
            </time>
            {name && <> · {name}</>}
            {!item.event && <> · recording</>}
          </p>
        </div>
        {openable && (
          <Button
            variant={open ? 'secondary' : 'soft'}
            className="h-11 shrink-0 rounded-full px-3.5"
            aria-expanded={open}
            aria-label={open ? 'Close' : clip ? `Play clip from ${time}` : `Show picture from ${time}`}
            onClick={() => {
              setFailed(false)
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
        <div className="mt-3 animate-fade-in">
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
              src={clipUrl(clip)}
              poster={thumb ?? undefined}
              controls
              autoPlay
              playsInline
              onError={() => setFailed(true)}
              // Any clip shape letterboxes instead of being forced into 16:9 (PR #3).
              className="max-h-[70vh] w-full rounded-xl bg-black object-contain"
            />
          )}
          {clip && (
            <div className="mt-2 flex items-center gap-1">
              <span className="flex-1 truncate pl-1 text-xs text-muted-foreground tabular-nums">
                {formatAbsoluteTime(item.time)} · {formatBytes(clip.size)}
              </span>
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
                title="Delete recording"
                aria-label={`Delete ${clip.filename}`}
                disabled={deleting}
                onClick={() => onDelete(clip)}
              >
                {deleting ? <Loader2 className="h-4 w-4 animate-spin" /> : <Trash2 className="h-4 w-4" />}
              </Button>
            </div>
          )}
        </div>
      )}
    </li>
  )
})

function TimelineSkeleton() {
  return (
    <output className="block mt-4 space-y-2" aria-label="Loading activity">
      {[0, 1, 2].map(i => (
        <div key={i} className="flex items-center gap-3 rounded-2xl border bg-card p-3">
          <div className="h-10 w-10 animate-pulse rounded-xl bg-muted" />
          <div className="flex-1 space-y-2">
            <div className="h-3.5 w-32 animate-pulse rounded bg-muted" />
            <div className="h-3 w-20 animate-pulse rounded bg-muted" />
          </div>
        </div>
      ))}
    </output>
  )
}
