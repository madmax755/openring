import { KeyRound } from 'lucide-react'
import { Button } from '@/components/ui/button'
import type { LiveState } from '@/types'

type SetupState = Exclude<LiveState, 'ready' | 'unsupported'>

const SETUP_TEXT: Record<SetupState, { title: string; body: string; action: string }> = {
  setup: {
    title: 'Set up live view',
    body: 'The live view uses its own Ring sign-in. It takes a minute, once.',
    action: 'Set up live view',
  },
  reauth: {
    title: 'Sign in to Ring again',
    body: 'Ring no longer accepts the live view’s sign-in.',
    action: 'Sign in again',
  },
  missing: {
    title: 'Camera not in the live view’s sign-in',
    body: 'Sign in again with the Ring account this camera belongs to.',
    action: 'Sign in again',
  },
}

/** In place of the Play button while the live view cannot start yet. */
export default function LiveSetupPrompt({
  live,
  cameraName,
  onSetUp,
}: {
  live: Exclude<LiveState, 'ready'>
  cameraName: string
  onSetUp?: () => void
}) {
  if (live === 'unsupported') {
    return (
      <span className="absolute inset-0 flex items-center justify-center px-6 text-center">
        <span className="rounded-full bg-black/55 px-3 py-1 text-xs font-medium text-white ring-1 ring-white/10">
          Live view is only available for Ring cameras
        </span>
      </span>
    )
  }
  const text = SETUP_TEXT[live]
  return (
    <span className="absolute inset-0 flex flex-col items-center justify-center gap-2 px-6 text-center text-white">
      <span className="text-sm font-semibold">{text.title}</span>
      <span className="max-w-xs text-xs text-white/75">{text.body}</span>
      <Button
        size="sm"
        className="mt-1 h-11 rounded-full px-4"
        aria-label={`${text.action}: ${cameraName}`}
        onClick={onSetUp}
      >
        <KeyRound className="h-4 w-4" /> {text.action}
      </Button>
    </span>
  )
}
