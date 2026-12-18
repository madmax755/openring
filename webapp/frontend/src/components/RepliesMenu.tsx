import { useEffect, useRef, useState } from 'react'
import { Loader2, MessageSquare, Square } from 'lucide-react'
import { isNode } from '@/lib/guards'
import { formatReplyDuration } from '@/lib/replies'
import type { EffectCleanup } from '@/lib/utils'
import type { CannedReply } from '@/types'

export default function RepliesMenu({
  compact,
  replies,
  loadError,
  playingId,
  playError,
  onOpen,
  onPlay,
  onStop,
}: {
  compact: boolean
  replies: CannedReply[] | null
  loadError: string | null
  playingId: string | null
  playError: string | null
  onOpen: () => void
  onPlay: (reply: CannedReply) => void
  onStop: () => void
}) {
  const [open, setOpen] = useState(false)
  const root = useRef<HTMLDivElement>(null)

  useEffect((): EffectCleanup => {
    if (!open) return undefined
    onOpen()
    const onPointer = (e: PointerEvent) => {
      if (isNode(e.target) && root.current?.contains(e.target)) return
      setOpen(false)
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
  }, [open, onOpen])

  // The panel is a sibling of the button inside a box as wide as the picture.
  // Measuring it from the button alone made it a few dozen pixels wide.
  const place = compact
    ? 'inset-x-3 bottom-3'
    : 'inset-x-3 bottom-[calc(var(--ctl-b,0.75rem)+0.75rem)]'
  const size = compact ? 'h-11 w-11' : 'h-12 w-12'
  const icon = compact ? 'h-4 w-4' : 'h-5 w-5'
  const playing = playingId !== null

  return (
    <div ref={root} className={`pointer-events-none absolute z-20 flex flex-col items-end ${place}`}>
      {open && (
        <div className="pointer-events-auto mb-2 w-full max-w-xs overflow-hidden rounded-2xl bg-black/85 text-white shadow-pop ring-1 ring-white/15 animate-fade-in">
          <p className="px-3 pt-3 text-[11px] font-semibold uppercase tracking-wider text-white/60">
            Saved replies
          </p>
          <div className={`overflow-y-auto overscroll-contain p-2 ${compact ? 'max-h-32' : 'max-h-64'}`}>
            {replies === null && !loadError && (
              <p className="flex items-center gap-2 px-2 py-3 text-sm text-white/70">
                <Loader2 className="h-4 w-4 animate-spin" /> Loading…
              </p>
            )}
            {loadError && <p className="px-2 py-2 text-sm text-red-200">{loadError}</p>}
            {replies && replies.length === 0 && (
              <p className="px-2 py-2 text-sm text-white/70">
                Record named replies in Settings → Saved replies, then play them here.
              </p>
            )}
            {replies?.map(reply => {
              const active = playingId === reply.id
              return (
                <button
                  key={reply.id}
                  type="button"
                  className={`flex w-full items-center gap-2 rounded-xl px-3 py-2.5 text-left text-sm transition-colors ${
                    active ? 'bg-red-600 text-white' : 'hover:bg-white/10'
                  }`}
                  onClick={() => (active ? onStop() : onPlay(reply))}
                >
                  <span className="min-w-0 flex-1 truncate font-medium">{reply.name}</span>
                  <span className="shrink-0 text-xs tabular-nums text-white/60">
                    {active ? 'Playing' : formatReplyDuration(reply.duration_ms)}
                  </span>
                </button>
              )
            })}
          </div>
          {playError && <p className="px-3 pb-2 text-sm text-red-200">{playError}</p>}
        </div>
      )}
      <button
        type="button"
        aria-label={playing ? 'Stop saved reply' : 'Saved replies'}
        aria-expanded={open}
        aria-haspopup="dialog"
        title="Saved replies"
        onClick={() => (playing && !open ? onStop() : setOpen(v => !v))}
        className={`pointer-events-auto flex ${size} select-none items-center justify-center rounded-full text-white shadow-[0_10px_30px_-6px_rgba(0,0,0,0.6)] transition-[transform,background-color] duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring active:scale-95 ${
          playing
            ? 'bg-red-600 ring-4 ring-red-500/40'
            : open
              ? 'bg-black/70 text-white ring-1 ring-white/25'
              : 'bg-black/55 text-white/90 ring-1 ring-white/10 hover:bg-black/70 hover:text-white'
        }`}
      >
        {playing ? (
          <Square className={`relative ${icon} fill-current`} />
        ) : (
          <MessageSquare className={`relative ${icon}`} />
        )}
      </button>
    </div>
  )
}
