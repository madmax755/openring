import { useCallback, useEffect, useState } from 'react'
import { errorMessage } from '@/lib/api'
import { createReply, deleteReply, listReplies, renameReply } from '@/lib/replies'
import type { CannedReply } from '@/types'

export function useCannedReplies(autoload = true) {
  const [replies, setReplies] = useState<CannedReply[] | null>(null)
  const [error, setError] = useState<string | null>(null)

  const reload = useCallback(async () => {
    try {
      const listed = await listReplies()
      setReplies(listed)
      setError(null)
    } catch (e) {
      setError(`Could not load saved replies: ${errorMessage(e, 'unknown error')}`)
    }
  }, [])

  useEffect(() => {
    if (!autoload) return
    // oxlint-disable-next-line react/set-state-in-effect -- first fetch of the saved-reply list, same as other settings panels
    void reload()
  }, [autoload, reload])

  const create = useCallback(async (name: string, blob: Blob, durationMs: number) => {
    const created = await createReply(name, blob, durationMs)
    setReplies(current => (current ? [...current, created] : [created]))
    return created
  }, [])

  const rename = useCallback(async (id: string, name: string) => {
    const updated = await renameReply(id, name)
    setReplies(current => current?.map(reply => (reply.id === id ? updated : reply)) ?? [updated])
    return updated
  }, [])

  const remove = useCallback(async (id: string) => {
    await deleteReply(id)
    setReplies(current => current?.filter(reply => reply.id !== id) ?? [])
  }, [])

  return { replies, error, reload, create, rename, remove }
}
