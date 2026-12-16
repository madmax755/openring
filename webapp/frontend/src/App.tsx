import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react'
import { api, errorMessage, setUnauthorizedHandler } from '@/lib/api'
import { dropBoot, takeBoot } from '@/lib/boot'
import type { EffectCleanup } from '@/lib/utils'
import type { AppStatus, SetupState } from '@/types'
import AppLogin from '@/components/AppLogin'
import BootShell from '@/components/BootShell'
import Dashboard from '@/components/Dashboard'

// Runs once per install (or on "Run setup again"); no reason for every
// dashboard visit to download it.
const SetupWizard = lazy(() => import('@/components/SetupWizard'))

const BOOT_RETRY_MS = 5000

export default function App() {
  const [appStatus, setAppStatus] = useState<AppStatus | null>(null)
  const [setup, setSetup] = useState<SetupState | null>(null)
  const [bootError, setBootError] = useState<string | null>(null)
  const [bootAttempt, setBootAttempt] = useState(0)

  // Both questions are asked at once — /api/setup/state needs no session, so
  // it never had to wait for the answer to /api/app/status. (Normally neither
  // is even sent from here: index.html fires them while this bundle loads.)
  useEffect(() => {
    let cancelled = false
    const boot = async () => {
      try {
        const [status, setupState] = await Promise.all([
          takeBoot('status', () => api.get<AppStatus>('/api/app/status')),
          takeBoot('setup', () => api.get<SetupState>('/api/setup/state')),
        ])
        if (cancelled) return
        setAppStatus(status)
        setSetup(setupState)
        setBootError(null)
      } catch (err) {
        // A failed status check used to be read as "no password needed", which
        // then died silently on the next request and left a blank page.
        if (!cancelled) setBootError(errorMessage(err, 'Cannot reach openring.'))
      }
    }
    void boot()
    return () => {
      cancelled = true
    }
    // bootAttempt is the retry trigger: each change asks both questions again.
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- see above
  }, [bootAttempt])

  // The Pi may simply still be booting: keep trying while someone is looking.
  useEffect((): EffectCleanup => {
    if (!bootError) return undefined
    const timer = setInterval(() => {
      if (!document.hidden) setBootAttempt(n => n + 1)
    }, BOOT_RETRY_MS)
    return () => clearInterval(timer)
  }, [bootError])

  // A 401 in the middle of a session, or a refused events socket. The status
  // endpoint decides, not the 401 itself: one failed request is not proof
  // that the session is gone.
  const recheck = useRef<Promise<void> | null>(null)
  const recheckAuth = useCallback(() => {
    if (recheck.current) return
    const check = async () => {
      try {
        const status = await api.get<AppStatus>('/api/app/status')
        if (status.auth_required && !status.authenticated) setAppStatus(status)
      } catch {
        /* unreachable: nothing to conclude, the next failure asks again */
      } finally {
        recheck.current = null
      }
    }
    recheck.current = check()
  }, [])

  useEffect(() => {
    setUnauthorizedHandler(recheckAuth)
    return () => setUnauthorizedHandler(null)
  }, [recheckAuth])

  if (!appStatus || !setup) {
    return <BootShell error={bootError} onRetry={() => setBootAttempt(n => n + 1)} />
  }

  // App password required but not authenticated
  if (appStatus.auth_required && !appStatus.authenticated) {
    return <AppLogin onSuccess={() => setAppStatus({ ...appStatus, authenticated: true })} />
  }

  // First run, or the user asked to run setup again. Installs that were already
  // working before the wizard existed are adopted on startup, so they land
  // straight on the dashboard.
  if (!setup.complete) {
    // The camera list fetched at page load predates whatever the wizard changes.
    dropBoot('cameras')
    return (
      <Suspense fallback={<BootShell />}>
        <SetupWizard
          ringAlreadyAuthenticated={setup.ring_authenticated}
          passwordAlreadySet={setup.app_password_set}
          onFinished={() => setSetup({ ...setup, complete: true })}
        />
      </Suspense>
    )
  }

  return <Dashboard onConnectionRefused={recheckAuth} />
}
