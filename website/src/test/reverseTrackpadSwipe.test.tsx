// SettingsSelect wraps Radix Select, which needs pointer APIs jsdom lacks; the
// General page renders two (Language, Touch layout), so the same lightweight
// mock GeneralSettings.language.test.tsx uses stands in for it.
vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))

/**
 * The "Reverse trackpad swipe" Settings switch (Settings -> General ->
 * Controls, #38623): off by default, written as `kc-reverse-trackpad-swipe`
 * through usePersistedBool, and read back by lib/scrollTouch `naturalScrolling`
 * as "Natural scrolling is off" only when the desktop shell does not report the
 * setting. Hidden where the shell does report it. The swipe itself is covered
 * in hooks/useTrackpadSwipe.test.ts.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'

import { renderGeneralSettings } from './generalSettingsTestHelpers'
import { REVERSE_TRACKPAD_SWIPE_KEY, naturalScrolling } from '../lib/scrollTouch'

const LABEL = 'Reverse trackpad swipe'

afterEach(() => {
  vi.restoreAllMocks()
  localStorage.removeItem(REVERSE_TRACKPAD_SWIPE_KEY)
  delete (window as Window & { electronAPI?: unknown }).electronAPI
})

describe('Settings → General → Reverse trackpad swipe', () => {
  it('starts off in a browser tab and turns the unknown Natural scrolling into off', () => {
    renderGeneralSettings()
    const toggle = screen.getByRole('switch', { name: LABEL })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(naturalScrolling()).toBeNull()

    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    expect(localStorage.getItem(REVERSE_TRACKPAD_SWIPE_KEY)).toBe('1')
    expect(naturalScrolling()).toBe(false)

    fireEvent.click(toggle)
    expect(localStorage.getItem(REVERSE_TRACKPAD_SWIPE_KEY)).toBe('0')
    expect(naturalScrolling()).toBeNull()
  })

  it('is hidden where the desktop shell reports Natural scrolling, and the shell wins over a stored switch', () => {
    localStorage.setItem(REVERSE_TRACKPAD_SWIPE_KEY, '1')
    ;(window as Window & { electronAPI?: unknown }).electronAPI = { getNaturalScrolling: () => true }
    renderGeneralSettings()
    expect(screen.queryByRole('switch', { name: LABEL })).toBeNull()
    expect(naturalScrolling()).toBe(true)
  })
})
