import { useState } from 'react'
import { Loader2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { api } from '@/lib/api'

/** What a finished sign-in reports. `liveError`: with target "both", ring-mqtt
 *  is signed in but go2rtc's sign-in for the live view failed. */
export interface SignInResult {
  liveError?: string
}

interface Props {
  onSuccess: (result: SignInResult) => void
  /**
   * Whose token this is: ring-mqtt, go2rtc's live view and talk ("talk"), or
   * both one after the other (the setup wizard) with the same email and
   * password — Ring then asks for a second code for go2rtc's sign-in.
   */
  target?: 'ring-mqtt' | 'talk' | 'both'
}

interface SignInResponse {
  success?: boolean
  needs_2fa?: boolean
  session_id?: string
  /** target "both": how go2rtc's sign-in went, once ring-mqtt's is done. */
  live?: SignInResponse & { error?: string }
}

/** Ring OAuth sign-in with 2FA, shared by the standalone login, the wizard
 *  and the live view's own sign-in. */
export default function RingAuthForm({ onSuccess, target = 'ring-mqtt' }: Props) {
  // '2fa-live': ring-mqtt is signed in; Ring sent a second code for go2rtc.
  const [step, setStep] = useState<'login' | '2fa' | '2fa-live'>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [sessionId, setSessionId] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  /** A sign-in step answered: finished, or another code to ask for. */
  function next(res: SignInResponse) {
    if (res.needs_2fa && res.session_id) {
      setSessionId(res.session_id)
      setCode('')
      setStep('2fa')
      return
    }
    const live = res.live
    if (live?.needs_2fa && live.session_id) {
      setSessionId(live.session_id)
      setCode('')
      setStep('2fa-live')
      return
    }
    if (res.success) {
      onSuccess(live && !live.success ? { liveError: live.error ?? 'The live view sign-in failed.' } : {})
    }
  }

  async function handleLogin(e: React.SubmitEvent<HTMLFormElement>) {
    e.preventDefault()
    setLoading(true)
    setError('')
    try {
      next(await api.post<SignInResponse>('/api/auth/ring', { email, password, target }))
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Login failed')
    } finally {
      setLoading(false)
    }
  }

  async function handleVerify(e: React.SubmitEvent<HTMLFormElement>) {
    e.preventDefault()
    setLoading(true)
    setError('')
    try {
      next(await api.post<SignInResponse>('/api/auth/ring/verify', { session_id: sessionId, code }))
    } catch (err) {
      // The session survives a failed code, so stay on this step and let the
      // user retry without re-entering their email and password.
      setError(err instanceof Error ? err.message : 'Verification failed')
    } finally {
      setLoading(false)
    }
  }

  if (step === 'login') {
    return (
      <form
        onSubmit={e => {
          void handleLogin(e)
        }}
        className="space-y-4"
      >
        <div className="space-y-2">
          <Label htmlFor="email">Email</Label>
          <Input
            id="email"
            type="email"
            placeholder="you@example.com"
            value={email}
            onChange={e => setEmail(e.target.value)}
            required
            // oxlint-disable-next-line jsx-a11y/no-autofocus -- the form is opened by a press of "Sign in"; the email comes first
            autoFocus
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor="password">Password</Label>
          <Input
            id="password"
            type="password"
            placeholder="••••••••"
            value={password}
            onChange={e => setPassword(e.target.value)}
            required
          />
        </div>
        {error && <p className="text-sm text-destructive bg-destructive/10 rounded-md px-3 py-2">{error}</p>}
        <Button type="submit" className="h-11 rounded-xl w-full" disabled={loading}>
          {loading && <Loader2 className="h-4 w-4 animate-spin" />}
          {loading ? 'Signing in…' : 'Sign In'}
        </Button>
        <p className="text-xs text-muted-foreground text-center">
          Your credentials go straight to Ring. Only the resulting token is stored, on this machine.
        </p>
      </form>
    )
  }

  const live = step === '2fa-live'
  return (
    <form
      onSubmit={e => {
        void handleVerify(e)
      }}
      className="space-y-4"
    >
      <p className="text-sm text-muted-foreground text-center">
        {live
          ? 'Signed in. Ring has sent a second code, for the live view (go2rtc signs in separately). Enter the new one.'
          : 'Check your phone or authenticator app for the verification code'}
      </p>
      <div className="space-y-2">
        <Label htmlFor="code">Verification Code</Label>
        <Input
          id="code"
          type="text"
          inputMode="numeric"
          placeholder="123456"
          maxLength={6}
          value={code}
          onChange={e => setCode(e.target.value)}
          required
          // oxlint-disable-next-line jsx-a11y/no-autofocus -- this step appears after sign-in and asks for nothing but the code
          autoFocus
          className="text-center text-lg tracking-widest"
        />
      </div>
      {error && <p className="text-sm text-destructive bg-destructive/10 rounded-md px-3 py-2">{error}</p>}
      <Button type="submit" className="h-11 rounded-xl w-full" disabled={loading}>
        {loading && <Loader2 className="h-4 w-4 animate-spin" />}
        {loading ? 'Verifying…' : 'Verify'}
      </Button>
      {live ? (
        // ring-mqtt is already signed in; the live view can be set up later
        // from its camera card.
        <Button
          type="button"
          variant="ghost"
          className="h-11 rounded-xl w-full text-muted-foreground"
          onClick={() => onSuccess({ liveError: 'Skipped. Set up the live view later from a camera card.' })}
        >
          Skip for now
        </Button>
      ) : (
        <Button
          type="button"
          variant="ghost"
          className="h-11 rounded-xl w-full text-muted-foreground"
          onClick={() => {
            setStep('login')
            setError('')
            setCode('')
          }}
        >
          ← Back to login
        </Button>
      )}
    </form>
  )
}
