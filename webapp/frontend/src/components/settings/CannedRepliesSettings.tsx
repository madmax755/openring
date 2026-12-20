import { useState } from 'react'
import { Loader2, MessageSquare, Pencil, Play, Trash2 } from 'lucide-react'
import ReplyRecorderForm from '@/components/replies/ReplyRecorderForm'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Section } from '@/components/SettingsParts'
import type { useCannedReplies } from '@/hooks/useCannedReplies'
import { errorMessage } from '@/lib/api'
import { MAX_REPLY_NAME, formatReplyDuration, replyAudioUrl, trimReplyName } from '@/lib/replies'
import type { CannedReply } from '@/types'

export default function CannedRepliesSettings({ saved }: { saved: ReturnType<typeof useCannedReplies> }) {
  const { replies, error, create, rename, remove } = saved
  const [actionError, setActionError] = useState<string | null>(null)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [draft, setDraft] = useState('')
  const [busyId, setBusyId] = useState<string | null>(null)
  const [previewId, setPreviewId] = useState<string | null>(null)

  async function saveName(reply: CannedReply) {
    const cleaned = trimReplyName(draft)
    if (!cleaned || cleaned === reply.name) {
      setEditingId(null)
      return
    }
    setBusyId(reply.id)
    setActionError(null)
    try {
      await rename(reply.id, cleaned)
      setEditingId(null)
    } catch (e) {
      setActionError(errorMessage(e, 'Could not rename that reply.'))
    } finally {
      setBusyId(null)
    }
  }

  async function removeReply(reply: CannedReply) {
    if (!window.confirm(`Delete "${reply.name}"? This also removes automatic replies using it.`)) return
    setBusyId(reply.id)
    setActionError(null)
    try {
      await remove(reply.id)
      if (previewId === reply.id) setPreviewId(null)
    } catch (e) {
      setActionError(errorMessage(e, 'Could not delete that reply.'))
    } finally {
      setBusyId(null)
    }
  }

  return (
    <Section
      icon={MessageSquare}
      title="Saved replies"
      description="Record a short message, give it a name, and play it through the doorbell from the live view."
    >
      <div className="space-y-3 p-4">
        <ReplyRecorderForm onSave={create} />
        {error && (
          <p role="alert" className="rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive">
            {error}
          </p>
        )}
        {actionError && (
          <p role="alert" className="rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive">
            {actionError}
          </p>
        )}
      </div>
      {replies === null && !error && (
        <output className="flex items-center gap-2 px-4 py-3 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" /> Loading replies…
        </output>
      )}
      {replies && replies.length === 0 && (
        <p className="px-4 py-3 text-[13px] text-muted-foreground">None saved yet.</p>
      )}
      {replies?.map(reply => (
        <div key={reply.id} className="space-y-2 px-4 py-3">
          <div className="flex items-center gap-2">
            {editingId === reply.id ? (
              <Input
                value={draft}
                maxLength={MAX_REPLY_NAME}
                aria-label="New reply name"
                className="h-10"
                onChange={e => setDraft(e.target.value)}
                onBlur={() => void saveName(reply)}
                onKeyDown={e => {
                  if (e.key === 'Enter') void saveName(reply)
                  if (e.key === 'Escape') setEditingId(null)
                }}
              />
            ) : (
              <p className="min-w-0 flex-1 truncate text-[15px]">{reply.name}</p>
            )}
            <span className="shrink-0 text-[13px] tabular-nums text-muted-foreground">
              {formatReplyDuration(reply.duration_ms)}
            </span>
            <Button
              type="button"
              size="icon"
              variant="ghost"
              className="h-10 w-10"
              aria-label={previewId === reply.id ? 'Hide preview' : `Preview ${reply.name}`}
              onClick={() => setPreviewId(current => (current === reply.id ? null : reply.id))}
            >
              <Play className="h-4 w-4" />
            </Button>
            <Button
              type="button"
              size="icon"
              variant="ghost"
              className="h-10 w-10"
              aria-label={`Rename ${reply.name}`}
              disabled={busyId === reply.id}
              onClick={() => {
                setEditingId(reply.id)
                setDraft(reply.name)
              }}
            >
              <Pencil className="h-4 w-4" />
            </Button>
            <Button
              type="button"
              size="icon"
              variant="ghost"
              className="h-10 w-10 text-destructive hover:text-destructive"
              aria-label={`Delete ${reply.name}`}
              disabled={busyId === reply.id}
              onClick={() => void removeReply(reply)}
            >
              {busyId === reply.id ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Trash2 className="h-4 w-4" />
              )}
            </Button>
          </div>
          {previewId === reply.id && (
            // oxlint-disable-next-line jsx-a11y/media-has-caption -- user-recorded doorbell replies have no captions
            <audio className="w-full" controls autoPlay src={replyAudioUrl(reply.id)} />
          )}
        </div>
      ))}
    </Section>
  )
}
