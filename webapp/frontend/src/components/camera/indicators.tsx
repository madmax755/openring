import type { ReactNode } from 'react'
import { BatteryFull, BatteryLow, BatteryMedium, Wifi, WifiLow, type LucideIcon } from 'lucide-react'
import { formatAbsoluteTime, formatRelativeTime, useNow } from '@/lib/time'
import { eventKind, faceLabel } from '@/lib/timeline'
import type { RingEvent } from '@/types'

const TONE = {
  good: 'text-success',
  fair: 'text-warning',
  poor: 'text-destructive',
} as const

function Chip({
  icon: Icon,
  tone,
  title,
  children,
}: {
  icon: LucideIcon
  tone: keyof typeof TONE
  title: string
  children: ReactNode
}) {
  return (
    <span
      title={title}
      className="inline-flex h-7 items-center gap-1.5 rounded-full bg-muted px-2.5 text-xs font-medium tabular-nums text-foreground"
    >
      <Icon className={`h-3.5 w-3.5 ${TONE[tone]}`} aria-hidden />
      {children}
    </span>
  )
}

export function BatteryIndicator({ level }: { level: number }) {
  const tone = level <= 20 ? 'poor' : level <= 40 ? 'fair' : 'good'
  const icon = level <= 20 ? BatteryLow : level <= 60 ? BatteryMedium : BatteryFull
  return (
    <Chip icon={icon} tone={tone} title={`Battery ${level}%`}>
      <span className="sr-only">Battery </span>
      {level}%
    </Chip>
  )
}

export function WifiIndicator({ signal }: { signal: number }) {
  const tone = signal >= -60 ? 'good' : signal >= -75 ? 'fair' : 'poor'
  const label = tone === 'good' ? 'Strong' : tone === 'fair' ? 'Fair' : 'Weak'
  return (
    <Chip icon={tone === 'good' ? Wifi : WifiLow} tone={tone} title={`Wi-Fi signal ${signal} dBm`}>
      <span className="sr-only">Wi-Fi </span>
      {label}
    </Chip>
  )
}

/** Its own component so the 30 s clock re-renders this label, not the card. */
export function SnapshotAge({ takenAt }: { takenAt: number }) {
  const now = useNow()
  return (
    <span
      className="absolute bottom-3 left-3 rounded-full bg-black/55 px-2.5 py-1 text-[11px] font-medium text-white/90 ring-1 ring-white/10"
      title={formatAbsoluteTime(takenAt)}
    >
      Snapshot · {formatRelativeTime(takenAt, now)}
    </span>
  )
}

const ACTIVITY_VERB: Record<string, string> = {
  ding: 'Doorbell rang',
  person: 'Person seen',
  motion: 'Motion',
}

/** "Doorbell rang 4 min ago" — ticks with the shared clock. */
export function LastActivity({ event, faceNames }: { event?: RingEvent; faceNames: Record<string, string> }) {
  const now = useNow()
  if (!event) return <p className="mt-0.5 text-[13px] text-muted-foreground">No activity yet</p>
  const kind = eventKind(event)
  const label = faceLabel(event, faceNames)
  return (
    <p
      className="mt-0.5 truncate text-[13px] text-muted-foreground"
      title={formatAbsoluteTime(event.timestamp)}
    >
      {label && <span className="font-medium text-person">{label} · </span>}
      {ACTIVITY_VERB[kind]} {formatRelativeTime(event.timestamp, now)}
    </p>
  )
}
