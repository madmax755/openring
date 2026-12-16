import { RefreshCw, X } from 'lucide-react'
import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { applyUpdate, usePwa } from '@/lib/pwa'

/**
 * A new version has been installed in the background. It takes over only
 * when the user says so — swapping it in under a running page could mix the
 * old page with new assets, and reloading unasked would cut a live view off.
 */
export default function UpdatePrompt() {
  const { updateWaiting } = usePwa()
  const [dismissed, setDismissed] = useState<ServiceWorker | null>(null)
  if (!updateWaiting || dismissed === updateWaiting) return null
  return (
    <div
      role="status"
      className="fixed inset-x-3 top-[calc(4rem+var(--safe-top))] z-50 mx-auto flex max-w-md items-center gap-3 rounded-2xl border bg-elevated py-2 pl-4 pr-2 shadow-pop animate-pop-in"
    >
      <RefreshCw className="h-4 w-4 shrink-0 text-primary" aria-hidden />
      <p className="flex-1 text-sm font-medium">Update available</p>
      <Button size="sm" className="h-11 rounded-full px-4" onClick={applyUpdate}>
        Reload
      </Button>
      <Button
        size="icon"
        variant="ghost"
        className="h-11 w-11 rounded-full"
        aria-label="Later"
        title="Later"
        onClick={() => setDismissed(updateWaiting)}
      >
        <X className="h-4 w-4" />
      </Button>
    </div>
  )
}
