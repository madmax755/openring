import { useEffect, useState } from 'react'
import { HomeIcon } from 'lucide-react'
import { api, ApiError } from '@/lib/api'
import type { HAEntity } from '@/types'

export default function HAPanel() {
  const [entities, setEntities] = useState<HAEntity[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    api.get<HAEntity[]>('/api/ha/entities')
      .then(list => { if (!cancelled) setEntities(Array.isArray(list) ? list : []) })
      .catch(e => {
        if (cancelled) return
        // 400 is the backend's "not configured". Anything else is a real
        // failure (HA down, token rejected) and telling the user to configure
        // what they already configured sent them looking in the wrong place.
        setError(e instanceof ApiError && e.status === 400
          ? 'Configure Home Assistant in settings'
          : `Home Assistant could not be reached: ${e instanceof Error ? e.message : 'unknown error'}`)
      })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [])

  if (error) {
    return (
      <div className="flex flex-col items-center justify-center gap-3 px-6 py-12 text-center text-sm text-muted-foreground">
        <span className="flex h-12 w-12 items-center justify-center rounded-2xl bg-muted"><HomeIcon className="h-5 w-5" /></span>
        <span>{error}</span>
      </div>
    )
  }

  // Not "No Ring entities found" while the request is still on its way.
  if (loading) {
    return (
      <div className="flex items-center justify-center h-32 text-muted-foreground text-sm" role="status">
        Loading…
      </div>
    )
  }

  if (!entities.length) {
    return (
      <div className="flex flex-col items-center justify-center gap-3 px-6 py-12 text-center text-sm text-muted-foreground">
        <span className="flex h-12 w-12 items-center justify-center rounded-2xl bg-muted"><HomeIcon className="h-5 w-5" /></span>
        <span>No Ring entities found</span>
      </div>
    )
  }

  return (
    <div className="divide-y divide-border">
      {entities.map(e => {
        const name = e.attributes.friendly_name ?? e.entity_id
        const stateClass =
          e.state === 'on' ? 'text-success bg-success/10' :
          e.state === 'off' ? 'text-muted-foreground bg-muted' :
          'text-primary bg-primary/10'

        return (
          <div key={e.entity_id} className="flex min-h-[52px] items-center justify-between gap-3 px-4 py-2.5">
            <span className="min-w-0 truncate text-[15px]" title={e.entity_id}>{String(name)}</span>
            <span className={`shrink-0 rounded-full px-2.5 py-1 text-xs font-medium ${stateClass}`}>
              {e.state}
            </span>
          </div>
        )
      })}
    </div>
  )
}
