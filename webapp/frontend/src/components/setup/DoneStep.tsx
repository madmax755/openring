import { useState } from 'react'
import { Check, Loader2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import type { FinishChoice } from '@/lib/setupFinish'

// ── Step 6: password and finish ───────────────────────────────────────────────

const MIN_PASSWORD_LENGTH = 8

interface Props {
  onFinish: (choice: FinishChoice) => Promise<void>
  /** /api/setup/state's app_password_set: a re-run of setup on a configured install. */
  passwordAlreadySet: boolean
}

export function DoneStep({ onFinish, passwordAlreadySet }: Props) {
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [current, setCurrent] = useState('')
  // When a password exists, the form is hidden until "Change password" is chosen.
  const [changing, setChanging] = useState(false)
  // Leaving the dashboard open is a deliberate choice, never the default: anyone
  // who can reach port 8080 would see the cameras and could set a password first.
  const [skipping, setSkipping] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  const tooShort = password.length > 0 && password.length < MIN_PASSWORD_LENGTH
  const mismatch = confirm.length > 0 && confirm !== password
  const canSet =
    password.length >= MIN_PASSWORD_LENGTH &&
    confirm === password &&
    (!passwordAlreadySet || current.length > 0)

  async function done(choice: FinishChoice) {
    setSaving(true)
    setError('')
    try {
      await onFinish(choice)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not finish setup')
      setSaving(false)
    }
  }

  const errorBox = error && (
    <p className="text-sm text-destructive bg-destructive/10 rounded-md px-3 py-2">{error}</p>
  )

  const header = (
    <>
      <div className="flex justify-center">
        <span className="flex h-12 w-12 items-center justify-center rounded-full bg-success/10 text-success">
          <Check className="h-6 w-6" />
        </span>
      </div>
      <div className="text-center">
        <h2 className="font-medium">Almost there</h2>
        <p className="text-xs text-muted-foreground mt-1 leading-relaxed">
          {passwordAlreadySet
            ? 'This dashboard already has a password, and it stays as it is unless you change it here.'
            : 'Set a dashboard password. Without one, anyone who can reach this server can watch your cameras and recordings.'}
        </p>
      </div>
    </>
  )

  // A password is already set: keep it by default, offer to change it.
  if (passwordAlreadySet && !changing) {
    return (
      <div className="space-y-4">
        {header}
        {errorBox}
        <Button
          className="h-11 w-full rounded-xl"
          disabled={saving}
          onClick={() => {
            void done({ password: '' })
          }}
        >
          {saving && <Loader2 className="h-4 w-4 animate-spin" />}
          Keep current password and finish
        </Button>
        <button
          type="button"
          disabled={saving}
          className="block w-full min-h-[44px] text-xs text-muted-foreground underline-offset-2 hover:underline"
          onClick={() => {
            setChanging(true)
            setError('')
          }}
        >
          Change password…
        </button>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {header}

      {!skipping ? (
        <form
          className="space-y-3"
          onSubmit={e => {
            e.preventDefault()
            if (canSet) void done({ password, currentPassword: current })
          }}
        >
          {passwordAlreadySet && (
            <div className="space-y-1.5">
              <Label htmlFor="w-password-current" className="text-xs">
                Current password
              </Label>
              <Input
                id="w-password-current"
                type="password"
                className="h-11"
                autoComplete="current-password"
                value={current}
                onChange={e => setCurrent(e.target.value)}
              />
            </div>
          )}
          <div className="space-y-1.5">
            <Label htmlFor="w-password" className="text-xs">
              {passwordAlreadySet ? 'New dashboard password' : 'Dashboard password'}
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
              Repeat {passwordAlreadySet ? 'new ' : ''}password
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

          {errorBox}

          <Button type="submit" className="h-11 w-full rounded-xl" disabled={saving || !canSet}>
            {saving && <Loader2 className="h-4 w-4 animate-spin" />}
            {passwordAlreadySet ? 'Change password and finish' : 'Set password and open the dashboard'}
          </Button>
          {passwordAlreadySet ? (
            <button
              type="button"
              disabled={saving}
              className="block w-full min-h-[44px] text-xs text-muted-foreground underline-offset-2 hover:underline"
              onClick={() => {
                setChanging(false)
                setPassword('')
                setConfirm('')
                setCurrent('')
                setError('')
              }}
            >
              Keep the current password instead
            </button>
          ) : (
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
          )}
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

          {errorBox}

          <Button
            variant="destructive"
            className="h-11 w-full rounded-xl"
            disabled={saving}
            onClick={() => {
              void done({ password: '' })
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
