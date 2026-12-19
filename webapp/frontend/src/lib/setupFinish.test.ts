import { describe, expect, it } from 'vitest'
import { setPasswordBody } from '@/lib/setupFinish'

describe('setPasswordBody', () => {
  it('sets nothing when the current password is kept or setup finishes without one', () => {
    expect(setPasswordBody({ password: '' })).toBeNull()
    expect(setPasswordBody({ password: '', currentPassword: 'ignored' })).toBeNull()
  })

  it('sets a password on a fresh install without a current password', () => {
    expect(setPasswordBody({ password: 'new-password' })).toEqual({
      password: 'new-password',
      current_password: '',
    })
  })

  it('sends the current password when an existing one is changed', () => {
    expect(setPasswordBody({ password: 'new-password', currentPassword: 'old-password' })).toEqual({
      password: 'new-password',
      current_password: 'old-password',
    })
  })
})
