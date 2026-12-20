import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Bell,
  CalendarDays,
  ChevronDown,
  Footprints,
  Loader2,
  PersonStanding,
  RefreshCw,
  Video,
  X,
} from 'lucide-react'
import TimelineRow from '@/components/timeline/TimelineRow'
import { Button } from '@/components/ui/button'
import { countDay, itemsOnDay } from '@/lib/activityDates'
import { api, ApiError, errorMessage } from '@/lib/api'
import { cameraName } from '@/lib/cameras'
import { formatDayLabel, localDay, useDocumentVisible, useNow } from '@/lib/time'
import { buildTimeline, faceLabel, type ActivityKind, type TimelineItem } from '@/lib/timeline'
import { useLatest } from '@/hooks/useLatest'
import { cn, type EffectCleanup } from '@/lib/utils'
import type { Camera, Clip, RingEvent } from '@/types'

const ActivityCalendar = lazy(() => import('@/components/timeline/ActivityCalendar'))

interface Props {
  events: RingEvent[]
  faceNames: Record<string, string>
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

type KindFilter = 'all' | 'saved' | ActivityKind

const KIND_FILTERS: { key: KindFilter; label: string }[] = [
  { key: 'all', label: 'All' },
  { key: 'ding', label: 'Rings' },
  { key: 'motion', label: 'Motion' },
  { key: 'person', label: 'People' },
  { key: 'saved', label: 'Saved' },
]

/** Enough to tell whether a re-read of the list brought anything new. */
function signatureOf(clips: Clip[]): string {
  let bytes = 0
  const labels = []
  for (const clip of clips) {
    bytes += clip.size
    if (clip.bookmarked || clip.face_ids?.length) labels.push([clip.path, clip.bookmarked, clip.face_ids])
  }
  return `${clips.length}:${clips[0]?.path ?? ''}:${bytes}:${JSON.stringify(labels)}`
}

export default function Timeline({
  events,
  faceNames,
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
  const toggleRow = useCallback((key: string) => {
    setOpenKey(current => (current === key ? null : key))
  }, [])
  const [deleting, setDeleting] = useState<string | null>(null)
  const [personFilter, setPersonFilter] = useState('')
  const [cameraFilter, setCameraFilter] = useState('all')
  const [kindFilter, setKindFilter] = useState<KindFilter>('all')
  const [selectedDay, setSelectedDay] = useState<number | null>(null)
  const [calendarOpen, setCalendarOpen] = useState(false)
  const [limit, setLimit] = useState(PAGE_SIZE)
  const visible = useDocumentVisible()
  const today = localDay(useNow())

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

  const [saving, setSaving] = useState<string | null>(null)
  const toggleBookmark = useCallback(async (clip: Clip) => {
    setSaving(clip.path)
    setActionError(null)
    try {
      const { bookmarked } = await api.post<{ bookmarked: boolean }>(
        `/api/recordings/${encodeURIComponent(clip.device_id)}/${encodeURIComponent(clip.filename)}/bookmark`,
        { bookmarked: !clip.bookmarked },
      )
      ++loadSeq.current
      setBusy(false)
      setClips(prev => {
        const next = prev?.map(c => (c.path === clip.path ? { ...c, bookmarked } : c)) ?? null
        if (next) signature.current = signatureOf(next)
        return next
      })
    } catch (err) {
      setActionError(`Could not update bookmark: ${errorMessage(err, 'unknown error')}`)
    } finally {
      setSaving(null)
    }
  }, [])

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

  function chooseDay(date: number | null) {
    setCalendarOpen(false)
    setSelectedDay(date)
    setLimit(PAGE_SIZE)
    setOpenKey(null)
  }

  const clearFilters = useCallback(() => {
    setKindFilter('all')
    setCameraFilter('all')
    setPersonFilter('')
    setSelectedDay(null)
    setCalendarOpen(false)
  }, [])

  // Deep link: clear the filters that could hide the event, page far enough
  // down to reach it, open it, and scroll to it once it is rendered.
  const pendingScroll = useRef<string | null>(null)
  useEffect(() => {
    if (!focusEvent) return
    // A deep link arrives from outside (a notification tap): it resets the
    // filters once, as a click on them would, rather than being derived state.
    // oxlint-disable-next-line react/set-state-in-effect -- see above
    clearFilters()
    // Any event of a visit opens the visit's row (older ring/motion pairs
    // are merged on display, under the first one's key).
    const index = itemsRef.current.findIndex(i => i.eventIds.includes(focusEvent.id))
    const key = itemsRef.current[index]?.key ?? `e:${focusEvent.id}`
    if (index >= 0) setLimit(l => Math.max(l, Math.ceil((index + 1) / PAGE_SIZE) * PAGE_SIZE))
    setOpenKey(key)
    pendingScroll.current = key
  }, [focusEvent, itemsRef, clearFilters])
  useEffect(() => {
    const key = pendingScroll.current
    if (!key) return
    const row = document.querySelector(`[data-key="${CSS.escape(key)}"]`)
    if (!row) return
    pendingScroll.current = null
    row.scrollIntoView({ block: 'center', behavior: 'smooth' })
  })
  // Summary cards always cover the whole day, independent of the list filters.
  const summaryDay = selectedDay ?? today
  const counts = useMemo(() => countDay(items, summaryDay), [items, summaryDay])
  const dayLabel = useMemo(() => formatDayLabel(summaryDay, today), [summaryDay, today])
  const dateFilterLabel = selectedDay === null ? 'All dates' : dayLabel

  // Cameras that appear in the data, named where the camera list knows them.
  const deviceIds = useMemo(() => Array.from(new Set(items.map(i => i.device_id))), [items])
  // A filter for a camera whose items are all gone would hide everything.
  const activeCamera = deviceIds.includes(cameraFilter) ? cameraFilter : 'all'

  const people = useMemo(() => {
    const ids = [...new Set(items.flatMap(i => i.face_ids ?? []))].filter(id => faceNames[id])
    ids.sort((a, b) => (faceNames[a] ?? '').localeCompare(faceNames[b] ?? ''))
    return ids
  }, [items, faceNames])
  const activePerson = people.includes(personFilter) ? personFilter : ''

  const matches = useMemo(
    () =>
      (kindFilter === 'saved'
        ? items.map(i => ({ ...i, clips: i.clips.filter(c => c.bookmarked) }))
        : items
      ).filter(
        i =>
          (!activePerson || i.face_ids?.includes(activePerson)) &&
          (activeCamera === 'all' || i.device_id === activeCamera) &&
          (kindFilter === 'all' ||
            (kindFilter === 'saved' && i.clips.length > 0) ||
            i.kind === kindFilter ||
            (kindFilter === 'person' && i.face_detected === true) ||
            // "Motion" includes people: a person is motion with a label on it.
            (kindFilter === 'motion' && i.kind === 'person')),
      ),
    [items, activeCamera, activePerson, kindFilter],
  )

  const filtered = useMemo(
    () => (selectedDay === null ? matches : itemsOnDay(matches, selectedDay)),
    [matches, selectedDay],
  )

  // Only the visible slice is grouped — and only it is ever turned into DOM.
  const days = useMemo(() => {
    const groups: { start: number | null; label: string; items: TimelineItem[] }[] = []
    let last: (typeof groups)[number] | undefined
    for (const item of filtered.slice(0, limit)) {
      const start = item.time ? localDay(item.time) : null
      if (last && last.start === start) last.items.push(item)
      else {
        const label = start === null ? 'Unknown date' : formatDayLabel(start, today)
        last = { start, label, items: [item] }
        groups.push(last)
      }
    }
    return groups
  }, [filtered, limit, today])

  const loading = clips === null && events.length === 0
  const remaining = filtered.length - Math.min(limit, filtered.length)
  const showCameraName = deviceIds.length > 1
  const noBookmarks =
    kindFilter === 'saved' && matches.length === 0 && !activePerson && activeCamera === 'all'

  return (
    <div>
      <div className="mb-2 flex items-center justify-between gap-2">
        <h2 className="text-lg font-semibold tracking-tight">Activity</h2>
        <div className="flex min-w-0 items-center gap-1">
          <Button
            variant={selectedDay === null ? 'outline' : 'soft'}
            className="h-11 min-w-0 rounded-full px-3.5 text-[13px]"
            aria-haspopup="dialog"
            aria-expanded={calendarOpen}
            aria-label={`Filter by date, ${dateFilterLabel}`}
            disabled={matches.length === 0}
            onClick={() => setCalendarOpen(true)}
          >
            <CalendarDays className="h-4 w-4 shrink-0" />
            <span className="truncate">{dateFilterLabel}</span>
            <ChevronDown className="h-3.5 w-3.5 shrink-0" />
          </Button>
          {selectedDay !== null && (
            <Button
              size="icon"
              variant="ghost"
              className="h-11 w-11 shrink-0 rounded-full"
              aria-label="Clear date filter"
              onClick={() => chooseDay(null)}
            >
              <X className="h-4 w-4" />
            </Button>
          )}
        </div>
      </div>
      {calendarOpen && (
        <Suspense fallback={<output className="text-sm text-muted-foreground">Opening calendar…</output>}>
          <ActivityCalendar
            items={matches}
            selected={selectedDay}
            today={today}
            onSelect={chooseDay}
            onClose={() => setCalendarOpen(false)}
          />
        </Suspense>
      )}

      <div className="grid grid-cols-3 gap-2">
        <Stat
          label={counts.ding === 1 ? 'Ring' : 'Rings'}
          value={counts.ding}
          showToday={selectedDay === null}
          tint="text-primary"
          icon={Bell}
        />
        <Stat
          label="Motion"
          value={counts.motion}
          showToday={selectedDay === null}
          tint="text-motion"
          icon={Footprints}
        />
        <Stat
          label={counts.person === 1 ? 'Person' : 'People'}
          value={counts.person}
          showToday={selectedDay === null}
          tint="text-person"
          icon={PersonStanding}
        />
      </div>
      <p className="sr-only">
        {dayLabel}: {counts.ding} rings, {counts.motion} motion, {counts.person} people.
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
                "relative h-9 min-w-0 flex-1 rounded-lg px-0.5 text-xs after:absolute after:-inset-y-1 after:inset-x-0 after:content-[''] font-medium transition-colors focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring",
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
        {people.length > 0 && (
          <select
            aria-label="Filter by person"
            value={activePerson}
            onChange={e => {
              setPersonFilter(e.target.value)
              setLimit(PAGE_SIZE)
            }}
            className="h-11 w-full min-w-0 rounded-xl border border-input bg-card px-3 text-base text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring sm:text-sm"
          >
            <option value="">All visitors</option>
            {people.map(id => (
              <option key={id} value={id}>
                {faceNames[id]}
              </option>
            ))}
          </select>
        )}
        {deviceIds.length > 1 && (
          <select
            aria-label="Filter by camera"
            value={activeCamera}
            onChange={e => {
              setCameraFilter(e.target.value)
              setLimit(PAGE_SIZE)
            }}
            className="h-11 w-full rounded-xl border border-input bg-card px-3 text-base text-foreground sm:text-sm focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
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
            {items.length === 0 ? 'All quiet' : noBookmarks ? 'No saved clips yet' : 'No matching activity'}
          </p>
          <p className="max-w-xs text-sm text-muted-foreground">
            {items.length === 0
              ? 'Rings, motion and their recordings will show up here.'
              : noBookmarks
                ? 'Open a recording and tap the bookmark to keep it here.'
                : 'Try a different date, visitor, type or camera.'}
          </p>
          {items.length > 0 && (
            <Button
              variant="outline"
              className="mt-2 h-11 rounded-full"
              onClick={() => {
                clearFilters()
                setLimit(PAGE_SIZE)
                setOpenKey(null)
              }}
            >
              Clear filters
            </Button>
          )}
        </div>
      ) : (
        <>
          {days.map(day => (
            <section key={day.start ?? 'unknown'} aria-label={day.label} className="mt-4">
              <h3
                className={cn(
                  'sticky z-10 -mx-1 bg-background/90 px-1 py-2 text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground backdrop-blur-sm',
                  stickyClass,
                )}
              >
                {day.label}
                {selectedDay !== null && (
                  <span className="ml-2 font-normal normal-case tracking-normal">
                    · {filtered.length} {filtered.length === 1 ? 'result' : 'results'}
                  </span>
                )}
              </h3>
              <ul className="space-y-2">
                {day.items.map(item => (
                  <TimelineRow
                    key={item.key}
                    item={item}
                    visitor={faceLabel(item, faceNames)}
                    name={showCameraName ? cameraName(cameras, item.device_id) : null}
                    open={openKey === item.key}
                    deleting={deleting}
                    onToggle={toggleRow}
                    saving={saving}
                    onBookmark={toggleBookmark}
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
  showToday,
  tint,
  icon: Icon,
}: {
  label: string
  value: number
  showToday: boolean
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
      {showToday && <p className="text-[11px] text-muted-foreground">today</p>}
    </div>
  )
}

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
