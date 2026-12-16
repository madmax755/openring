import { useEffect, useRef, useState } from 'react'
import { BellOff, BellRing, Loader2, Moon, Timer } from 'lucide-react'
import { errorMessage } from '@/lib/api'
import { isSnoozed, minutesUntilMorning, snoozeFor, useSnooze } from '@/lib/snooze'
import { formatClockTime, useNow } from '@/lib/time'
import { cn } from '@/lib/utils'

/** "Until 07:00", or a weekday when it is further away than tomorrow. */
export function snoozeLabel(until: number): string {
  const date = new Date(until * 1000)
  const now = new Date()
  const days = Math.round(
    (new Date(date).setHours(0, 0, 0, 0) - new Date(now).setHours(0, 0, 0, 0)) / 86_400_000,
  )
  const time = formatClockTime(until * 1000)
  if (days <= 0) return `until ${time}`
  if (days === 1) return `until tomorrow ${time}`
  return `until ${date.toLocaleDateString(undefined, { weekday: 'short' })} ${time}`
}

/** The three choices, shared by the bottom-bar menu and Settings. */
export function SnoozeOptions({ onDone, className }: { onDone?: () => void; className?: string }) {
  const { until } = useSnooze()
  const now = useNow()
  const [busy, setBusy] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const active = isSnoozed(until, now)
  const morning = minutesUntilMorning()

  async function choose(minutes: number) {
    setBusy(minutes)
    setError(null)
    try {
      await snoozeFor(minutes)
      onDone?.()
    } catch (err) {
      setError(errorMessage(err, 'Could not change the snooze'))
    } finally {
      setBusy(null)
    }
  }

  const option = (minutes: number, Icon: typeof Timer, label: string, hint?: string) => (
    <button
      type="button"
      disabled={busy !== null}
      onClick={() => choose(minutes)}
      className="flex min-h-[48px] w-full items-center gap-3 rounded-xl px-3 text-left text-[15px] transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60"
    >
      {busy === minutes ? (
        <Loader2 className="h-4 w-4 animate-spin" />
      ) : (
        <Icon className="h-4 w-4 text-muted-foreground" />
      )}
      <span className="flex-1">{label}</span>
      {hint && <span className="text-xs text-muted-foreground tabular-nums">{hint}</span>}
    </button>
  )

  return (
    <div className={className}>
      {option(60, Timer, 'Snooze for 1 hour')}
      {option(morning, Moon, 'Until tomorrow morning', formatClockTime(Date.now() + morning * 60000))}
      {active && option(0, BellRing, 'Resume alerts now')}
      {error && (
        <p role="alert" className="px-3 pt-1 text-xs text-destructive">
          {error}
        </p>
      )}
    </div>
  )
}

/**
 * The bell in the bottom bar (phone) or header (desktop). Shows when alerts
 * are snoozed; a tap opens the snooze choices. Hidden against a backend that
 * has no snooze.
 */
export function SnoozeButton({ variant }: { variant: 'nav' | 'header' }) {
  const { supported, until } = useSnooze()
  const now = useNow()
  const [open, setOpen] = useState(false)
  const rootRef = useRef<HTMLDivElement | null>(null)
  const active = isSnoozed(until, now)

  useEffect(() => {
    if (!open) return
    const onPointer = (e: PointerEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    document.addEventListener('pointerdown', onPointer)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('pointerdown', onPointer)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  if (!supported) return null
  const Icon = active ? BellOff : BellRing
  const label = active ? 'Snoozed' : 'Alerts'

  return (
    <div ref={rootRef} className="relative flex">
      <button
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={active ? `Alerts snoozed ${snoozeLabel(until)}. Change` : 'Snooze alerts'}
        onClick={() => setOpen(o => !o)}
        className={
          variant === 'nav'
            ? cn(
                'flex min-h-[56px] w-full flex-col items-center justify-center gap-1 text-[11px] font-medium transition-colors focus-visible:outline-none focus-visible:text-foreground',
                active ? 'text-warning' : 'text-muted-foreground active:text-foreground',
              )
            : cn(
                'flex h-9 items-center gap-1.5 rounded-full px-3 text-[13px] font-medium transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                active ? 'bg-warning/10 text-warning' : 'text-muted-foreground',
              )
        }
      >
        <Icon
          className={variant === 'nav' ? 'h-[22px] w-[22px]' : 'h-[18px] w-[18px]'}
          strokeWidth={variant === 'nav' ? 1.75 : 2}
        />
        {variant === 'nav' ? (
          label
        ) : active ? (
          <span className="tabular-nums">{snoozeLabel(until)}</span>
        ) : (
          <span className="sr-only">{label}</span>
        )}
      </button>
      {open && (
        <div
          role="menu"
          aria-label="Snooze alerts"
          className={cn(
            'absolute z-40 w-[min(18rem,calc(100vw-2rem))] rounded-2xl border bg-elevated p-1.5 shadow-pop animate-pop-in',
            variant === 'nav' ? 'bottom-full left-1/2 mb-2 -translate-x-1/2' : 'right-0 top-full mt-2',
          )}
        >
          <p className="px-3 pb-1 pt-2 text-xs font-medium text-muted-foreground">
            {active
              ? `Alerts are snoozed ${snoozeLabel(until)}`
              : 'Pause all notifications, doorbell included'}
          </p>
          <SnoozeOptions onDone={() => setOpen(false)} />
        </div>
      )}
    </div>
  )
}

/** A visible note while alerts are snoozed — easy to forget otherwise. */
export function SnoozeBanner() {
  const { until } = useSnooze()
  const now = useNow()
  const [busy, setBusy] = useState(false)
  if (!isSnoozed(until, now)) return null
  return (
    <div
      role="status"
      className="mb-4 flex items-center gap-3 rounded-2xl border border-warning/30 bg-warning/10 px-4 py-2.5 text-sm"
    >
      <BellOff className="h-4 w-4 shrink-0 text-warning" aria-hidden />
      <span className="flex-1">
        Alerts snoozed <span className="font-medium tabular-nums">{snoozeLabel(until)}</span>
      </span>
      <button
        type="button"
        disabled={busy}
        onClick={async () => {
          setBusy(true)
          try {
            await snoozeFor(0)
          } catch {
            /* the banner stays */
          } finally {
            setBusy(false)
          }
        }}
        className="-my-1.5 min-h-[44px] shrink-0 rounded-full px-3 font-medium text-warning hover:bg-warning/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : 'Resume'}
      </button>
    </div>
  )
}
