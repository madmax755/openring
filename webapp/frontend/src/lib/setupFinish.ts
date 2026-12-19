/**
 * What the setup wizard's last step sends before marking setup complete.
 *
 * A fresh install posts the new password (or none). Re-running setup on an
 * install that already has a password must send the current one too, or the
 * backend refuses the change with 403 "Current password is incorrect".
 */
export interface FinishChoice {
  password: string
  currentPassword?: string
}

export interface SetPasswordBody {
  password: string
  current_password: string
}

/** The /api/app/set-password body, or null when no password is being set or changed. */
export function setPasswordBody({ password, currentPassword = '' }: FinishChoice): SetPasswordBody | null {
  if (!password) return null
  return { password, current_password: currentPassword }
}
