import { useEffect, type RefObject } from 'react'
import RepliesMenu from '@/components/RepliesMenu'
import TalkButton from '@/components/TalkButton'
import { useCannedReplies } from '@/hooks/useCannedReplies'
import { useReplyPlayback } from '@/hooks/useReplyPlayback'
import { useTalk } from '@/hooks/useTalk'
import type { LiveMic } from '@/lib/ringLive'

export default function LiveControls({
  label,
  mediaRoot,
  link,
  compact = false,
}: {
  label: string
  link: LiveMic | null
  mediaRoot: RefObject<HTMLElement | null>
  compact?: boolean
}) {
  const talk = useTalk(link)
  const canned = useCannedReplies(false)
  const { playingId, error: playError, play, stop } = useReplyPlayback(talk.playTrack, talk.stopPlayback)

  useEffect(() => {
    if (talk.transmitting) stop()
  }, [talk.transmitting, stop])

  return (
    <>
      <TalkButton label={label} mediaRoot={mediaRoot} talk={talk} compact={compact} />
      <RepliesMenu
        compact={compact}
        replies={canned.replies}
        loadError={canned.error}
        playingId={playingId}
        playError={playError}
        onOpen={() => {
          void canned.reload()
        }}
        onPlay={reply => void play(reply)}
        onStop={stop}
      />
    </>
  )
}
