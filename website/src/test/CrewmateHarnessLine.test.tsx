/**
 * The Agent Harness line names the Bots with no pin that their own settings keep
 * on Kiro Agent (`kept_on_kas`), and while the gateway says Bots on Kiro Agent
 * cannot start for want of a Kiro sign-in (`bots_need_sign_in`), says so and
 * links the sign-in.
 */
import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { CrewmateHarnessLine } from '../pages/developer/CrewmateHarnessLine'
import { KIRO_SIGN_IN_PATH } from '../pages/developer/kiroSignInLink'
import { acpBackendName } from '../api/acpBackend'
import type { CrewmateHarnessReadout } from '../api/client'

const ON_CLAUDE: CrewmateHarnessReadout = { harness: 'claude', source: 'settings', settings_harness: 'claude' }
const KEPT: CrewmateHarnessReadout = { ...ON_CLAUDE, kept_on_kas: ['atlas'], bots_need_sign_in: false }
const nameOf = (id: string) => acpBackendName({ id })

afterEach(() => {
  cleanup()
})

describe('CrewmateHarnessLine', () => {
  it('names the Bots their own settings keep on Kiro Agent', () => {
    renderWithProviders(
      <CrewmateHarnessLine readout={{ ...KEPT, kept_on_kas: ['atlas', 'nova'] }} nameOf={nameOf} />,
    )
    expect(screen.getByTestId('crewmate-harness').textContent).toBe(
      "Bots use Claude Code too, except atlas and nova: their own settings keep them on Kiro Agent. To give one bot a different agent, change it in that bot's settings.",
    )
  })

  it('says Bots on Kiro Agent cannot start while the gateway says they have no Kiro sign-in', () => {
    renderWithProviders(<CrewmateHarnessLine readout={{ ...KEPT, bots_need_sign_in: true }} nameOf={nameOf} />)
    const warning = screen.getByTestId('crewmate-harness-sign-in')
    // The shared error surface at `partial`: only the Bots on Kiro Agent are stopped.
    expect(warning.getAttribute('role')).toBe('status')
    expect(warning.className).toContain('bg-warn-subtle')
    // The main chat agent runs on Claude Code, not the lapsed Kiro sign-in, so it can take the hand-off.
    expect(screen.getByRole('button', { name: /ask the agent/i })).toBeInTheDocument()
    expect(warning).toHaveTextContent("Bots that use Kiro Agent can't start until you sign in to Kiro.")
    expect(screen.getByRole('link', { name: 'Go to Kiro account' })).toHaveAttribute('href', KIRO_SIGN_IN_PATH)
  })

  it('offers no hand-off while the main chat agent runs on Kiro Agent, as the lapsed sign-in', () => {
    renderWithProviders(
      <CrewmateHarnessLine
        readout={{ harness: 'kas', source: 'settings', settings_harness: 'kas', bots_need_sign_in: true }}
        nameOf={nameOf}
      />,
    )
    const warning = screen.getByTestId('crewmate-harness-sign-in')
    expect(warning.getAttribute('role')).toBe('status')
    expect(warning.className).toContain('bg-warn-subtle')
    expect(screen.queryByRole('button', { name: /ask the agent/i })).toBeNull()
  })

  it('says nothing of a sign-in while the gateway says the Bots can start, or cannot tell', () => {
    renderWithProviders(
      <CrewmateHarnessLine readout={{ ...ON_CLAUDE, kept_on_kas: [], bots_need_sign_in: false }} nameOf={nameOf} />,
    )
    // Nor of the harness itself: every bot follows the default, which the page already shows.
    expect(screen.queryByTestId('crewmate-harness')).toBeNull()
    expect(screen.queryByTestId('crewmate-harness-sign-in')).toBeNull()
  })
})
