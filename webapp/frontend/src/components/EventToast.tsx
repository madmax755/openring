import { Bell, Footprints, PersonStanding, X } from 'lucide-react'
import { eventKind, faceLabel } from '@/lib/timeline'
import { cn } from '@/lib/utils'
import type { Camera, RingEvent } from '@/types'

/** A ring or motion toast; a ring offers the camera's large live view. */
export default function EventToast({
  event,
  faceNames,
  camera,
  onWatch,
  onDismiss,
}: {
  event: RingEvent
  faceNames: Record<string, string>
  camera: Camera | undefined
  onWatch: (cameraId: string, toastId: string) => void
  onDismiss: (toastId: string) => void
}) {
  const label = faceLabel(event, faceNames)
  const isPerson = eventKind(event) === 'person'
  const tint =
    event.kind === 'ding'
      ? 'bg-primary/10 text-primary'
      : isPerson
        ? 'bg-person/10 text-person'
        : 'bg-motion/10 text-motion'
  const Icon = event.kind === 'ding' ? Bell : isPerson ? PersonStanding : Footprints
  // Someone is at the door: one tap to the large live view. The stream
  // is usually already running for the recording, so it starts fast.
  // Only ever on a tap — nothing here wakes a camera by itself.
  const watch = event.kind === 'ding' && camera ? () => onWatch(camera.id, event.id) : null
  return (
    <div
      className={cn(
        'pointer-events-auto flex items-stretch rounded-2xl border bg-elevated shadow-pop animate-rise-in',
        event.kind === 'ding' && 'border-primary/40',
      )}
    >
      <button
        type="button"
        className="flex min-w-0 flex-1 items-center gap-3 rounded-l-2xl py-3 pl-3 pr-2 text-left focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
        title={watch ? 'Watch live' : 'Dismiss'}
        onClick={watch ?? (() => onDismiss(event.id))}
      >
        <span className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl ${tint}`}>
          <Icon className="h-[18px] w-[18px]" />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[15px] font-semibold">
            {event.kind === 'motion' ? (isPerson ? 'Person detected' : 'Motion detected') : 'Doorbell rang'}
          </span>
          <span className="block truncate text-[13px] text-muted-foreground">
            {label && <span className="font-medium text-person">{label} · </span>}
            {camera?.name ?? event.device_id}
            {watch && <span className="font-medium text-primary"> · Tap to watch live</span>}
          </span>
        </span>
      </button>
      <button
        type="button"
        aria-label="Dismiss notification"
        title="Dismiss"
        className="flex w-12 shrink-0 items-center justify-center rounded-r-2xl text-muted-foreground hover:text-foreground focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
        onClick={() => onDismiss(event.id)}
      >
        <X className="h-4 w-4" />
      </button>
    </div>
  )
}
