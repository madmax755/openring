import { useEffect, useRef, useState, type RefObject } from 'react'
import { Loader2, Mic, MicOff } from 'lucide-react'
import { PROBLEM_TEXT, useTalk } from '@/hooks/useTalk'
import type { LiveMic } from '@/lib/ringLive'
import type { EffectCleanup } from '@/lib/utils'

/**
 * Hold (phones) or click (desktop) to speak through the doorbell.
 *
 * Shown in the large live view of a camera that has talk enabled. While the
 * microphone is open the live view's own sound is muted, walkie-talkie style:
 * a phone speaker playing the visitor right next to its microphone otherwise
 * feeds them back to the doorbell. Letting go unmutes it, so the reply is heard
 * even when the player started muted (browsers' autoplay rule).
 */
export default function TalkButton({
  stream,
  label,
  mediaRoot,
  link = null,
  compact = false,
}: {
  stream: string
  label: string
  /**
   * The live view's own connection when it plays through go2rtc's Ring
   * source: the microphone is then added to it, and a press is instant.
   */
  link?: LiveMic | null
  /** Contains the live view's <video>, which is muted while transmitting. */
  mediaRoot: RefObject<HTMLElement | null>
  /**
   * In the dashboard card rather than the large view: a smaller button, and
   * the hint pill only when there is something to say — on a phone the card's
   * picture is about 200 px tall and shares its edges with other controls.
   */
  compact?: boolean
}) {
  const talk = useTalk(stream, link)
  const holdMode = useHoldMode()
  const pointerActive = useRef(false)

  // Half duplex: mute the live audio while the microphone is open.
  useEffect((): EffectCleanup => {
    const videos = Array.from(mediaRoot.current?.querySelectorAll('video') ?? [])
    if (!talk.transmitting) return undefined
    videos.forEach(v => {
      v.muted = true
    })
    return () => {
      videos.forEach(v => {
        v.muted = false
      })
    }
  }, [talk.transmitting, mediaRoot])

  const busy = talk.phase === 'starting' || talk.phase === 'connecting'
  const unavailable = talk.problem === 'insecure' || talk.problem === 'unsupported'
  const action = holdMode ? 'Hold to talk' : 'Click to talk'

  let text: string
  if (talk.problem && (talk.phase === 'error' || unavailable)) text = PROBLEM_TEXT[talk.problem]
  else if (talk.phase === 'starting') text = 'Allow the microphone…'
  else if (talk.phase === 'connecting') text = 'Connecting to the doorbell…'
  else if (talk.transmitting) text = holdMode ? 'Speaking · let go to listen' : 'Speaking · click to stop'
  else text = talk.notice ?? action

  const onClick = (e: React.MouseEvent) => {
    // On touch screens the press and release already did the work; a click
    // with detail 0 comes from the keyboard and toggles everywhere.
    if (holdMode && e.detail !== 0 && pointerActive.current) {
      pointerActive.current = false
      return
    }
    if (talk.phase === 'error' && !unavailable) {
      talk.reset()
      return
    }
    if (unavailable) return
    talk.toggle()
  }

  const onPointerDown = (e: React.PointerEvent<HTMLButtonElement>) => {
    if (!holdMode || e.pointerType === 'mouse' || unavailable) return
    pointerActive.current = true
    if (talk.phase === 'error') {
      talk.reset()
    }
    if ('setPointerCapture' in e.currentTarget) e.currentTarget.setPointerCapture(e.pointerId)
    talk.press()
  }
  const onPointerEnd = () => {
    if (!holdMode || !pointerActive.current) return
    talk.release()
  }

  const transmittingLive = talk.transmitting && talk.phase === 'live'
  // The resting "Hold to talk" hint is left out of the small card; the button's
  // label and tooltip still say it. Anything else (connecting, speaking, an
  // error) is always shown.
  const showText = !compact || text !== action
  const size = compact ? 'h-12 w-12' : 'h-16 w-16'
  const icon = compact ? 'h-5 w-5' : 'h-7 w-7'

  return (
    <div
      className={`pointer-events-none absolute inset-x-0 z-10 flex flex-col items-center gap-2 px-16 ${
        compact ? 'bottom-3' : 'bottom-[calc(var(--ctl-b,0.75rem)+0.75rem)]'
      }`}
    >
      {/* Always in the tree so screen readers hear changes; hidden when idle in the card. */}
      <output
        aria-live="polite"
        className={`block max-w-xs rounded-full px-3 py-1 text-center text-xs font-medium ring-1 animate-fade-in ${
          showText ? '' : 'sr-only'
        } ${
          talk.phase === 'error' || unavailable
            ? 'bg-black/75 text-white ring-white/15 rounded-2xl'
            : transmittingLive
              ? 'bg-red-600 text-white ring-red-400/40'
              : 'bg-black/60 text-white/90 ring-white/10'
        }`}
        title={talk.detail ?? undefined}
      >
        {text}
      </output>
      <button
        type="button"
        aria-label={`${transmittingLive ? 'Stop talking' : 'Talk'} through ${label}`}
        aria-pressed={talk.transmitting}
        aria-disabled={unavailable || undefined}
        onClick={onClick}
        onPointerDown={onPointerDown}
        onPointerUp={onPointerEnd}
        onPointerCancel={onPointerEnd}
        onLostPointerCapture={onPointerEnd}
        onContextMenu={e => e.preventDefault()}
        title={showText ? undefined : action}
        className={`pointer-events-auto relative flex ${size} touch-none select-none items-center justify-center rounded-full text-white shadow-[0_10px_30px_-6px_rgba(0,0,0,0.6)] transition-[transform,background-color] duration-150 [-webkit-touch-callout:none] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring active:scale-95 ${
          transmittingLive
            ? 'scale-105 bg-red-600 ring-4 ring-red-500/40'
            : talk.transmitting
              ? 'bg-red-600/70 ring-1 ring-white/20'
              : unavailable
                ? 'cursor-not-allowed bg-black/50 text-white/50 ring-1 ring-white/10'
                : 'bg-black/50 ring-1 ring-white/15 backdrop-blur hover:bg-black/70'
        }`}
      >
        {transmittingLive && (
          <span aria-hidden className="absolute inset-0 rounded-full bg-red-500/40 animate-ping" />
        )}
        {busy ? (
          <Loader2 className={`relative ${icon} animate-spin`} />
        ) : talk.phase === 'error' || unavailable ? (
          <MicOff className={`relative ${icon}`} />
        ) : (
          <Mic className={`relative ${icon}`} />
        )}
      </button>
    </div>
  )
}

/** Touch-first devices hold the button; mouse users click it on and off. */
function useHoldMode(): boolean {
  const query = '(pointer: coarse)'
  const [coarse, setCoarse] = useState(() => typeof matchMedia !== 'undefined' && matchMedia(query).matches)
  useEffect((): EffectCleanup => {
    if (typeof matchMedia === 'undefined') return undefined
    const mql = matchMedia(query)
    const update = () => setCoarse(mql.matches)
    // Safari before 14 has only addListener: no live updates there.
    if (!('addEventListener' in mql)) return undefined
    mql.addEventListener('change', update)
    return () => mql.removeEventListener('change', update)
  }, [])
  return coarse
}
