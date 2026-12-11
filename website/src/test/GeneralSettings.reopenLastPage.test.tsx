// Radix Select needs pointer APIs jsdom lacks; the General page renders one.
vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))

/**
 * Settings -> General -> Controls: "Reopen where I left off" (#29497 decision).
 * Shown only in the installed app, off by default, stored per device under
 * STANDALONE_REOPEN_KEY ('1' / '0'), the key lib/standaloneLastRoute.ts reads.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'

import { renderGeneralSettings } from './generalSettingsTestHelpers'
import { STANDALONE_REOPEN_KEY } from '../lib/standaloneLastRoute'

const NAME = 'Reopen where I left off'

function setStandalone(on: boolean): void {
  const real = window.matchMedia
  vi.spyOn(window, 'matchMedia').mockImplementation((query: string) =>
    query === '(display-mode: standalone)'
      ? ({ matches: on, media: query, addEventListener: () => {}, removeEventListener: () => {} } as unknown as MediaQueryList)
      : real.call(window, query),
  )
}

afterEach(() => {
  vi.restoreAllMocks()
  localStorage.removeItem(STANDALONE_REOPEN_KEY)
})

describe('Settings → General → Reopen where I left off', () => {
  it('is not offered in a browser tab', () => {
    setStandalone(false)
    renderGeneralSettings()
    expect(screen.queryByRole('switch', { name: NAME })).toBeNull()
  })

  it('is offered in the installed app, starts off, and stores the choice per device', () => {
    setStandalone(true)
    renderGeneralSettings()
    const toggle = screen.getByRole('switch', { name: NAME })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    expect(localStorage.getItem(STANDALONE_REOPEN_KEY)).toBe('1')
    fireEvent.click(toggle)
    expect(localStorage.getItem(STANDALONE_REOPEN_KEY)).toBe('0')
  })
})
