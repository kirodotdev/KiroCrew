/**
 * Phone-access built-in suppression seam, at the render site.
 *
 * `extensionSeams.test.tsx` pins the registry's own behaviour. This file pins the
 * thing that actually matters to a downstream distribution: that
 * `suppressOverviewBuiltin('tailnet-mobile')` removes the card from Settings >
 * Remote Crew (`PhoneAccessSection`), and that the stock build still renders it.
 *
 * Two things make these tests non-vacuous:
 *
 *  - **A positive control.** `TailnetMobileCard` is replaced by a sentinel that
 *    always renders, so its absence can only be the seam (the real card renders
 *    nothing for many unrelated reasons, and its ErrorBoundary swallows them).
 *  - **Module isolation per case.** Suppression is deliberately one-way (see
 *    `overviewBuiltins.ts`), so each case re-imports the registry and the section
 *    after `vi.resetModules()`, and the order of the cases cannot decide the result.
 */
import { describe, it, expect, vi } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'

vi.mock('../components/TailnetMobileCard', () => ({
  TailnetMobileCard: () => <div data-testid="tailnet-mobile-card" />,
}))

/** Mount the section against a FRESH suppression registry. */
async function mountFresh(suppress: boolean) {
  vi.resetModules()
  const { suppressOverviewBuiltin } = await import('../pages/overviewBuiltins')
  if (suppress) suppressOverviewBuiltin('tailnet-mobile')
  const { PhoneAccessSection } = await import('../pages/settings/PhoneAccessSection')
  return renderWithProviders(<PhoneAccessSection />)
}

describe('PhoneAccessSection — tailnet-mobile suppression seam', () => {
  it('renders the phone-access card in the stock build, inside its spacing wrapper', async () => {
    await mountFresh(false)
    const card = screen.getByTestId('tailnet-mobile-card')
    expect(card).toBeInTheDocument()
    expect(card.closest('div.mt-6')).not.toBeNull()
  })

  it('renders no phone-access card once a distribution suppresses it', async () => {
    await mountFresh(true)
    expect(screen.queryByTestId('tailnet-mobile-card')).toBeNull()
  })

  it.each([false, true])('is offered by Settings search only while the build draws it (suppressed: %s)', async (suppress) => {
    await mountFresh(suppress)
    const { SETTINGS_REGISTRY } = await import('../components/commandPalette/settingsRegistry.gen')
    const { settingEntryOffered } = await import('../components/commandPalette/settingsSearchCore')
    const entry = SETTINGS_REGISTRY.find(e => e.id === 'instances.phone-access')!
    const governance = { decisionsEnabled: true, tipsEnabled: true, updateSwitches: { app: true, gateway: true } }
    expect(settingEntryOffered(entry, governance)).toBe(!suppress)
  })

  it('leaves no empty spacing wrapper behind when suppressed', async () => {
    // The gate sits OUTSIDE the wrapper, so a suppressed build leaves no gap.
    const { container } = await mountFresh(true)
    expect(container.querySelector('div.mt-6')).toBeNull()
  })
})
