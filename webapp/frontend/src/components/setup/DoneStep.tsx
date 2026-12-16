import { useState } from 'react'
import { Check, Loader2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'

// ── Step 6: password and finish ───────────────────────────────────────────────

const MIN_PASSWORD_LENGTH = 8

export function DoneStep({ onFinish }: { onFinish: (password: string) => Promise<void> }) {
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  // Leaving the dashboard open is a deliberate choice, never the default: anyone
  // who can reach port 8080 would see the cameras and could set a password first.
  const [skipping, setSkipping] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  const tooShort = password.length > 0 && password.length < MIN_PASSWORD_LENGTH
  const mismatch = confirm.length > 0 && confirm !== password
  const canSet = password.length >= MIN_PASSWORD_LENGTH && confirm === password

  async function done(pw: string) {
    setSaving(true)
    setError('')
    try {
      await onFinish(pw)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not finish setup')
      setSaving(false)
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex justify-center">
        <span className="flex h-12 w-12 items-center justify-center rounded-full bg-success/10 text-success">
          <Check className="h-6 w-6" />
        </span>
      </div>
      <div className="text-center">
        <h2 className="font-medium">Almost there</h2>
        <p className="text-xs text-muted-foreground mt-1 leading-relaxed">
          Set a dashboard password. Without one, anyone who can reach this server can watch your cameras and
          recordings.
        </p>
      </div>

      {!skipping ? (
        <form
          className="space-y-3"
          onSubmit={e => {
            e.preventDefault()
            if (canSet) void done(password)
          }}
        >
          <div className="space-y-1.5">
            <Label htmlFor="w-password" className="text-xs">
              Dashboard password
            </Label>
            <Input
              id="w-password"
              type="password"
              className="h-11"
              placeholder={`At least ${MIN_PASSWORD_LENGTH} characters`}
              autoComplete="new-password"
              // oxlint-disable-next-line jsx-a11y/no-autofocus -- the password is all this step asks for, and the step only appears after a press of Continue
              autoFocus
              value={password}
              onChange={e => setPassword(e.target.value)}
            />
            {tooShort && (
              <p className="text-xs text-muted-foreground">
                {MIN_PASSWORD_LENGTH - password.length} more character
                {MIN_PASSWORD_LENGTH - password.length === 1 ? '' : 's'}
              </p>
            )}
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="w-password-confirm" className="text-xs">
              Repeat password
            </Label>
            <Input
              id="w-password-confirm"
              type="password"
              className="h-11"
              autoComplete="new-password"
              value={confirm}
              onChange={e => setConfirm(e.target.value)}
            />
            {mismatch && <p className="text-xs text-destructive">The passwords do not match</p>}
          </div>

          {error && (
            <p className="text-sm text-destructive bg-destructive/10 rounded-md px-3 py-2">{error}</p>
          )}

          <Button type="submit" className="h-11 w-full rounded-xl" disabled={saving || !canSet}>
            {saving && <Loader2 className="h-4 w-4 animate-spin" />}
            Set password and open the dashboard
          </Button>
          <button
            type="button"
            disabled={saving}
            className="block w-full min-h-[44px] text-xs text-muted-foreground underline-offset-2 hover:underline"
            onClick={() => {
              setSkipping(true)
              setError('')
            }}
          >
            Continue without a password…
          </button>
        </form>
      ) : (
        <div className="space-y-3">
          <div className="rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2.5 text-xs leading-relaxed">
            <p className="font-medium text-destructive">
              The dashboard will be open to anyone who can reach it.
            </p>
            <p className="mt-1 text-muted-foreground">
              Only do this on a network where you trust every device, and never expose port 8080 to the
              internet without a password. You can set one later under Settings.
            </p>
          </div>

          {error && (
            <p className="text-sm text-destructive bg-destructive/10 rounded-md px-3 py-2">{error}</p>
          )}

          <Button
            variant="destructive"
            className="h-11 w-full rounded-xl"
            disabled={saving}
            onClick={() => {
              void done('')
            }}
          >
            {saving && <Loader2 className="h-4 w-4 animate-spin" />}I understand, open without a password
          </Button>
          <Button
            variant="outline"
            className="h-11 w-full rounded-xl"
            disabled={saving}
            onClick={() => setSkipping(false)}
          >
            Back to setting a password
          </Button>
        </div>
      )}
    </div>
  )
}
