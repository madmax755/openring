import { Share, Smartphone, SquarePlus } from 'lucide-react'

/** iOS has no install prompt: it has to be done by hand from the Share menu. */
export function IosInstallGuide({ reason }: { reason: 'push' | 'install' }) {
  return (
    <div className="space-y-3 p-4 text-[13px] leading-relaxed text-muted-foreground">
      <p>
        {reason === 'push'
          ? 'On iPhone and iPad, notifications only reach openring once it is on your Home Screen (iOS 16.4 or later).'
          : 'Add openring to your Home Screen to open it like an app, full screen.'}
      </p>
      <ol className="space-y-2">
        <li className="flex items-center gap-3">
          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-muted">
            <Share className="h-4 w-4 text-primary" />
          </span>
          <span>
            Tap <span className="font-medium text-foreground">Share</span> in Safari&apos;s toolbar
          </span>
        </li>
        <li className="flex items-center gap-3">
          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-muted">
            <SquarePlus className="h-4 w-4 text-primary" />
          </span>
          <span>
            Choose <span className="font-medium text-foreground">Add to Home Screen</span>
          </span>
        </li>
        <li className="flex items-center gap-3">
          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-muted">
            <Smartphone className="h-4 w-4 text-primary" />
          </span>
          <span>Open openring from the Home Screen{reason === 'push' ? ' and come back here' : ''}</span>
        </li>
      </ol>
    </div>
  )
}
