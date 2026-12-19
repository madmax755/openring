import { useState } from 'react'
import { Loader2 } from 'lucide-react'
import { LogoMark } from '@/components/Brand'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { api } from '@/lib/api'

interface Props {
  onSuccess: () => void
}

export default function AppLogin({ onSuccess }: Props) {
  const [password, setPassword] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  async function submit(e: React.SubmitEvent<HTMLFormElement>) {
    e.preventDefault()
    setLoading(true)
    setError('')
    try {
      await api.post('/api/app/login', { password })
      onSuccess()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Login failed')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="flex min-h-[100dvh] items-center justify-center bg-[radial-gradient(ellipse_at_50%_-10%,hsl(var(--primary)/0.12),transparent_55%)] p-4">
      <div className="w-full max-w-sm space-y-7">
        {/* Logo */}
        <div className="flex flex-col items-center gap-3">
          <LogoMark className="h-14 w-14 rounded-2xl" />
          <div className="text-center">
            <h1 className="text-2xl font-semibold tracking-tight">openring</h1>
            <p className="text-sm text-muted-foreground mt-1">Enter your password to continue</p>
          </div>
        </div>

        {/* Form */}
        <form
          onSubmit={e => {
            void submit(e)
          }}
          className="space-y-4 rounded-2xl border bg-card p-5 shadow-pop"
        >
          <div className="space-y-2">
            <Label htmlFor="password">Password</Label>
            <Input
              id="password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={e => setPassword(e.target.value)}
              placeholder="••••••••"
              className="h-11"
              // oxlint-disable-next-line jsx-a11y/no-autofocus -- the password is the only thing this screen asks for
              autoFocus
              required
            />
          </div>

          {error && (
            <p role="alert" className="text-sm text-destructive bg-destructive/10 rounded-lg px-3 py-2">
              {error}
            </p>
          )}

          <Button className="h-11 w-full rounded-xl" type="submit" disabled={loading || !password}>
            {loading && <Loader2 className="h-4 w-4 animate-spin" />}
            {loading ? 'Signing in…' : 'Sign In'}
          </Button>
        </form>
      </div>
    </div>
  )
}
