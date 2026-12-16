// SettingsSelect wraps Radix Select, which needs pointer APIs jsdom lacks; the
// General page renders two (Language, Touch layout), so the same lightweight
// mock GeneralSettings.language.test.tsx uses stands in for it.
vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))

/**
 * The "Show search in the top bar" Settings switch (Settings -> General ->
 * Controls): it starts on, writes `mc-topbar-search` through usePersistedBool
 * ('1' / '0'), and a same-tab reader of that key follows it live, even when the
 * store refuses the write. The probe below stands in for useAppShell, which
 * reads the same key; usePersistedBool.test.ts covers the hook itself. The
 * header half (the trigger leaving, the focus-mode toggle moving to the right
 * group, the grid modifier, the shortcuts-off fallback) is in
 * App.topbarAndShortcuts.test.tsx, which carries the full-shell mocks.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'

import { renderGeneralSettings } from './generalSettingsTestHelpers'
import { usePersistedBool } from '../hooks/usePersistedBool'

const KEY = 'mc-topbar-search'

/** A second reader of the key, mounted beside the switch as the header is. */
function HeaderProbe() {
  const [shown] = usePersistedBool(KEY, true)
  return <output data-testid="header-probe">{shown ? 'shown' : 'hidden'}</output>
}

function renderSwitchAndProbe() {
  renderGeneralSettings(<HeaderProbe />)
  return screen.getByRole('switch', { name: 'Show search in the top bar' })
}

afterEach(() => {
  vi.restoreAllMocks()
  localStorage.removeItem(KEY)
})

describe('Settings → General → Controls top bar search switch', () => {
  it('is the first switch under Touch screen layout, starts on, and writes the setting both ways', () => {
    const toggle = renderSwitchAndProbe()
    // Language and Touch screen layout above it are selects, so it is the
    // page's first switch.
    expect(screen.getAllByRole('switch').indexOf(toggle)).toBe(0)
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByTestId('header-probe')).toHaveTextContent('shown')

    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(localStorage.getItem(KEY)).toBe('0')
    expect(screen.getByTestId('header-probe')).toHaveTextContent('hidden')

    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    expect(localStorage.getItem(KEY)).toBe('1')
    expect(screen.getByTestId('header-probe')).toHaveTextContent('shown')
  })

  it('still applies the choice to the page when the store refuses the write', () => {
    const toggle = renderSwitchAndProbe()
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError')
    })
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByTestId('header-probe')).toHaveTextContent('hidden')
    // The mount write stored the default; the refused write left it there.
    expect(localStorage.getItem(KEY)).toBe('1')
  })
})
