import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { grants, setupDoc } from '../../test/computerUseSetupFixtures'
import type { ComputerUseResponsibleApp } from '../../api/client/browserAndComputerUse'

vi.mock('../../api/client', () => ({
  api: {
    getComputerUseConfig: vi.fn(),
    saveComputerUseConfig: vi.fn(),
    getComputerUseSetup: vi.fn(),
    runComputerUseSetupAction: vi.fn(),
  },
}))

import { api } from '../../api/client'
import { ComputerUseSetupStatus } from './ComputerUseSetupStatus'

const getSetup = api.getComputerUseSetup as ReturnType<typeof vi.fn>
const HINT = 'macOS gives this permission to the app that started Kiro Crew.'
const INSTEAD = 'Or quit Kiro Crew and open it from the Dock or the Applications folder, to use its own permission. A reply in progress stops.'
const HINT_UNKNOWN = 'macOS gives this permission to the app that started Kiro Crew, such as Terminal or the desktop app.'

/** The desktop app's bridge, on a gateway this app started or not. */
function withDesktopApp(started: boolean) {
  vi.stubGlobal('computerUseGrantAPI', { ask: vi.fn(async () => 'asked') })
  vi.stubGlobal('gatewayRestartAPI', { available: vi.fn(async () => started), restart: async () => 'unavailable' })
}

async function holderLine(
  responsible: ComputerUseResponsibleApp,
  driver: 'native' | 'none' = 'native',
  accessibility: 'granted' | 'missing' = 'missing',
) {
  // At the desktop check, where a missing grant is a step: after a passed check the
  // card names no app, since the grants work whatever the probe reads.
  getSetup.mockResolvedValue(
    setupDoc('not_configured', {
      platform: 'macos',
      session: { kind: 'aqua' },
      driver: { kind: driver, installed: driver === 'native' },
      steps: [{ id: 'verify', status: 'current' }, { id: 'ready', status: 'pending' }],
    }),
  )
  renderWithProviders(<ComputerUseSetupStatus part="details" onOpenSetup={vi.fn()} permissions={grants({ accessibility, responsible })} />)
  await screen.findByTestId('cu-status-accessibility')
  return screen.queryByTestId('cu-status-responsible')
}

/** The line's InfoTip text, or null when it has none. */
const hintText = () => screen.queryByTestId('cu-status-hint')?.querySelector('button')?.getAttribute('title') ?? null
/** The card's grant buttons, in order: none where the step asks for a restart. */
const grantLabels = () => {
  const group = screen.queryByTestId('cu-status-grant-actions')
  return group ? within(group).getAllByRole('button').map(b => b.textContent) : []
}

describe('ComputerUseSetupStatus names the app macOS holds responsible for the grants', () => {
  beforeEach(() => vi.clearAllMocks())
  afterEach(() => vi.unstubAllGlobals())

  it.each([
    ['this_app', 'Kiro Crew', null],
    ['terminal', 'iTerm', HINT],
    // Not started by the desktop app: quitting the app leaves it, so the hint stays.
    ['other_app', 'Some Launcher', HINT],
    ['program', 'sshd-keygen-wrapper', HINT],
  ])('renders the %s line as the dialog heading, with its name', async (kind, name, hint) => {
    const line = await holderLine({ kind, name })
    // The dialog's heading for the same step, and why that app holds the grant
    // where it is not the desktop app itself; the glyph shows its kind.
    expect(line?.textContent).toBe(`Turn on Accessibility for ${name}`)
    expect(line).toHaveAttribute('data-kind', kind)
    expect(hintText()).toBe(hint)
    expect(screen.queryByTestId('cu-status-instead')).not.toBeInTheDocument()
    expect(grantLabels()).toEqual(['Open System Settings'])
    // Turning a grant on for a holder restarts nothing.
    expect(screen.queryByTestId('cu-status-restart-cost')).not.toBeInTheDocument()
  })

  it('says the other thing to do under a line that names another app, on a gateway the desktop app started', async () => {
    withDesktopApp(true)
    const line = await holderLine({ kind: 'other_app', name: 'Some Launcher', app_started_gateway: true })
    expect(line?.textContent).toBe('Turn on Accessibility for Some Launcher')
    expect(line).toHaveAttribute('data-kind', 'other_app')
    expect((await screen.findByTestId('cu-status-instead')).textContent).toBe(INSTEAD)
    expect(hintText()).toBe(HINT)
    expect(grantLabels()).toEqual(['Ask macOS for Accessibility', 'Open System Settings'])
  })

  it('says no other way in a window on a gateway this app did not start', async () => {
    withDesktopApp(false)
    await holderLine({ kind: 'other_app', name: 'Some Launcher', app_started_gateway: true })
    await waitFor(() => expect(window.gatewayRestartAPI?.available).toHaveBeenCalled())
    await act(async () => {})
    expect(screen.queryByTestId('cu-status-instead')).not.toBeInTheDocument()
    expect(hintText()).toBe(HINT)
  })

  it('shows no line while no grant reads missing', async () => {
    // The line says what to turn on, so with nothing to turn on it has nothing to say.
    expect(await holderLine({ kind: 'terminal', name: 'Terminal' }, 'native', 'granted')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-grant-actions')).not.toBeInTheDocument()
  })

  // The dialog's heading for the same answer, word for word. The fix starts Kiro
  // Crew again, so the next line says what that does to open chats, and no grant
  // button sits under a heading that asks for a restart.
  const SELF_COST = 'Your open chats restart. Your messages stay.'
  const costUnder = (line: HTMLElement | null) => {
    const cost = screen.getByTestId('cu-status-restart-cost')
    expect(line?.parentElement?.nextElementSibling).toBe(cost)
    return cost.textContent
  }

  // Named or not: the name is the live parent's (a Python, say), which nobody quits.
  it.each([
    [{ kind: 'self', name: 'Python' }, 'Start Kiro Crew from the desktop app or a terminal you keep open'],
    [{ kind: 'self', name: 'Kiro Crew' }, 'Start Kiro Crew from the desktop app or a terminal you keep open'],
    [{ kind: 'self', name: '' }, 'Start Kiro Crew from the desktop app or a terminal you keep open'],
  ])('gives the remedy for a self answer (%j), with no grant button', async (responsible, text) => {
    const line = await holderLine(responsible)
    expect(line?.textContent).toBe(text)
    expect(line).toHaveAttribute('data-kind', 'self')
    expect(costUnder(line)).toBe(SELF_COST)
    expect(hintText()).toBeNull()
    expect(grantLabels()).toEqual([])
    expect(screen.queryByTestId('cu-status-open-accessibility')).not.toBeInTheDocument()
    expect(screen.getByTestId('cu-status-grant-help')).toHaveAttribute('data-need', 'start_again')
  })

  it.each([
    ['unknown', ''],
    ['terminal', ''],
    ['admin', 'Terminal'],
    ['toString', 'Terminal'],
  ])('reads %s with name %j as unknown, and says where that app shows', async (kind, name) => {
    const line = await holderLine({ kind, name })
    expect(line?.textContent).toBe('Turn on Accessibility')
    expect(line).toHaveAttribute('data-kind', 'unknown')
    expect(hintText()).toBe(HINT_UNKNOWN)
    expect(grantLabels()).toEqual(['Open System Settings'])
  })

  it('reads a payload without the responsible block as unknown', async () => {
    const line = await holderLine(undefined as unknown as ComputerUseResponsibleApp)
    expect(line?.textContent).toBe('Turn on Accessibility')
    expect(hintText()).toBe(HINT_UNKNOWN)
  })

  it('shows no holder line outside the native driver', async () => {
    expect(await holderLine({ kind: 'terminal', name: 'Terminal' }, 'none')).not.toBeInTheDocument()
  })
})

describe('ComputerUseSetupStatus names the missing grant under the Needs permission badge', () => {
  beforeEach(() => vi.clearAllMocks())
  afterEach(() => vi.unstubAllGlobals())

  async function badgeLine(accessibility: 'granted' | 'missing', screen_recording: 'granted' | 'missing', responsible: ComputerUseResponsibleApp) {
    getSetup.mockResolvedValue(
      setupDoc('not_configured', {
        platform: 'macos',
        session: { kind: 'aqua' },
        driver: { kind: 'native', version: '' },
        steps: [{ id: 'verify', status: 'current' }, { id: 'ready', status: 'pending' }],
      }),
    )
    renderWithProviders(<ComputerUseSetupStatus part="summary" onOpenSetup={vi.fn()} permissions={grants({ accessibility, screen_recording, responsible })} />)
    await screen.findByText('Needs permission')
    return screen.queryByTestId('cu-status-badge-grant')?.textContent ?? null
  }

  it.each([
    ['missing', 'missing', { kind: 'terminal', name: 'iTerm' }, 'Turn on Accessibility for iTerm'],
    ['granted', 'missing', { kind: 'this_app', name: 'Kiro Crew' }, 'Turn on Screen Recording for Kiro Crew'],
    ['missing', 'granted', { kind: 'other_app', name: 'Some Launcher' }, 'Turn on Accessibility for Some Launcher'],
    ['missing', 'granted', { kind: 'unknown', name: '' }, 'Turn on Accessibility'],
    ['missing', 'granted', { kind: 'self', name: 'Python' }, 'Start Kiro Crew from the desktop app or a terminal you keep open'],
  ] as const)('accessibility %s, screen recording %s, holder %j: %s', async (a, s, responsible, text) => {
    expect(await badgeLine(a, s, responsible)).toBe(text)
    expect(screen.queryByTestId('cu-status-badge-instead')).not.toBeInTheDocument()
  })

  it.each([
    ['missing', 'missing', 'Turn on Accessibility for Some Launcher'],
    ['granted', 'missing', 'Turn on Screen Recording for Some Launcher'],
  ] as const)('says the other thing to do when another app started Kiro Crew (accessibility %s, screen recording %s)', async (a, s, text) => {
    withDesktopApp(true)
    expect(await badgeLine(a, s, { kind: 'other_app', name: 'Some Launcher', app_started_gateway: true })).toBe(text)
    expect((await screen.findByTestId('cu-status-badge-instead')).textContent).toBe(INSTEAD)
  })
})
