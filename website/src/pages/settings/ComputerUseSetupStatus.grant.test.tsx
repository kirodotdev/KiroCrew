import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { grants, setupDoc } from '../../test/computerUseSetupFixtures'
import type { ComputerUsePermissions } from '../../api/client'

vi.mock('../../api/client', () => ({
  api: {
    getComputerUseConfig: vi.fn(),
    saveComputerUseConfig: vi.fn(),
    getComputerUseSetup: vi.fn(),
    runComputerUseSetupAction: vi.fn(),
  },
}))

import { api } from '../../api/client'
import { ComputerUseSetupStatus, GrantAnswerLine } from './ComputerUseSetupStatus'
import { GRANT_ANSWERS, canRequestGrant, grantAnswerFailed, requestGrant, type GrantAnswer } from './computerUseSetup'

const getSetup = api.getComputerUseSetup as ReturnType<typeof vi.fn>
type Win = {
  computerUseGrantAPI?: { ask: (grant: string) => Promise<unknown> }
  gatewayRestartAPI?: { available: () => Promise<unknown> }
}
const win = window as unknown as Win

// Each test sets the document it reads; none may reach the next.
beforeEach(() => getSetup.mockReset())
afterEach(() => {
  delete win.computerUseGrantAPI
  delete win.gatewayRestartAPI
})

/** The desktop app's ask, on a gateway that app started unless `started` is false. */
function withBridge(ask: (grant: string) => Promise<unknown>, started = true) {
  const spy = vi.fn(ask)
  win.computerUseGrantAPI = { ask: spy }
  win.gatewayRestartAPI = { available: vi.fn(async () => started) }
  return spy
}

const MAC = { platform: 'macos' as const, session: { kind: 'aqua' as const }, driver: { kind: 'native' as const } }
/** The desktop app: the holder macOS names on a gateway that app started. */
const THIS_APP = { kind: 'this_app', name: 'Kiro Crew' }
/** The built-in macOS driver at its desktop check: where the grant rows ask for a grant. */
const AT_CHECK = setupDoc('not_configured', { ...MAC, steps: [{ id: 'verify', status: 'current' }, { id: 'ready', status: 'pending' }] })

async function renderCard(
  permissions: ComputerUsePermissions = grants({ accessibility: 'missing', responsible: THIS_APP }),
  { driver = 'native', onOpenSystemSettings = vi.fn() }: { driver?: 'native' | 'none'; onOpenSystemSettings?: () => void } = {},
) {
  getSetup.mockResolvedValue(driver === 'native' ? AT_CHECK : setupDoc('ready', { ...MAC, driver: { kind: driver, installed: false } }))
  const rendered = renderWithProviders(
    <ComputerUseSetupStatus part="details" onOpenSetup={vi.fn()} onOpenSystemSettings={onOpenSystemSettings} permissions={permissions} />,
  )
  await screen.findByTestId('cu-status-accessibility')
  return rendered
}

/** The labels of the card's grant buttons, in order. */
const grantLabels = () => within(screen.getByTestId('cu-status-grant-actions')).getAllByRole('button').map(b => b.textContent)

describe('requestGrant reads only the closed answer set', () => {
  afterEach(() => {
    delete win.computerUseGrantAPI
  })

  it('matches the answers the desktop app gives, one for one', () => {
    const source = readFileSync(resolve(__dirname, '../../../electron/computer-use-grant.js'), 'utf8')
    const block = source.slice(source.indexOf('const GRANT_ANSWERS = Object.freeze(['), source.indexOf(']);'))
    const desktop = [...block.matchAll(/"([a-z_]+)"/g)].map(m => m[1])
    expect([...desktop].sort()).toEqual([...GRANT_ANSWERS].sort())
  })

  it('passes each answer in the set through and asks for Accessibility only', async () => {
    for (const answer of GRANT_ANSWERS) {
      const ask = withBridge(async () => answer)
      expect(await requestGrant('accessibility')).toBe(answer)
      expect(ask).toHaveBeenCalledWith('accessibility')
    }
  })

  it.each([['granted'], [''], [null], [42], [{ code: 'asked' }]])('reads %j as unsupported', async answer => {
    withBridge(async () => answer)
    expect(await requestGrant('accessibility')).toBe('unsupported')
  })

  it('reads a refused call, and a window with no bridge, as unsupported', async () => {
    withBridge(async () => {
      throw new Error('computer-use:ask-grant is restricted to the local dashboard')
    })
    expect(await requestGrant('accessibility')).toBe('unsupported')
    delete win.computerUseGrantAPI
    expect(canRequestGrant()).toBe(false)
    expect(await requestGrant('accessibility')).toBe('unsupported')
  })
})

describe('ComputerUseSetupStatus asks macOS for Accessibility only from its button', () => {
  beforeEach(() => vi.clearAllMocks())
  afterEach(() => {
    delete win.computerUseGrantAPI
  })

  it('offers the ask beside the pane button in the desktop app, and asks nothing on render', async () => {
    const ask = withBridge(async () => 'asked')
    await renderCard()
    expect(await screen.findByTestId('cu-status-ask-accessibility')).toHaveTextContent('Ask macOS for Accessibility')
    expect(screen.getByTestId('cu-status-open-accessibility')).toBeInTheDocument()
    expect(grantLabels()).toEqual(['Ask macOS for Accessibility', 'Open System Settings'])
    expect(ask).not.toHaveBeenCalled()
  })

  it('offers only the first missing grant its buttons, two at most', async () => {
    withBridge(async () => 'asked')
    await renderCard(grants({ accessibility: 'missing', screen_recording: 'missing', responsible: THIS_APP }))
    await screen.findByTestId('cu-status-ask-accessibility')
    expect(grantLabels()).toEqual(['Ask macOS for Accessibility', 'Open System Settings'])
    expect(screen.getByTestId('cu-status-open-accessibility')).toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-open-screen_recording')).not.toBeInTheDocument()
  })

  it('offers the first missing grant its pane alone in a plain browser', async () => {
    await renderCard(grants({ accessibility: 'missing', screen_recording: 'missing' }))
    expect(grantLabels()).toEqual(['Open System Settings'])
    expect(screen.queryByTestId('cu-status-open-screen_recording')).not.toBeInTheDocument()
  })

  it('has no ask in a plain browser, only the pane button', async () => {
    await renderCard()
    expect(screen.queryByTestId('cu-status-ask-accessibility')).not.toBeInTheDocument()
    expect(screen.getByTestId('cu-status-open-accessibility')).toBeInTheDocument()
  })

  it('has no ask, and no error, on a gateway the desktop app did not start', async () => {
    // A gateway started from a terminal, which the app adopted: a click would answer not_owner.
    const ask = withBridge(async () => 'not_owner', false)
    const { queryClient } = await renderCard()
    expect(screen.queryByTestId('cu-status-ask-accessibility')).not.toBeInTheDocument()
    await waitFor(() => expect(win.gatewayRestartAPI?.available).toHaveBeenCalled())
    await waitFor(() => expect(queryClient.getQueryState(['computer-use-grant-askable'])?.status).toBe('success'))
    expect(screen.queryByTestId('cu-status-ask-accessibility')).not.toBeInTheDocument()
    expect(grantLabels()).toEqual(['Open System Settings'])
    expect(screen.queryByTestId('cu-status-grant-answer')).not.toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(ask).not.toHaveBeenCalled()
  })

  it('has no ask while macOS names no holder, and says where that app shows', async () => {
    withBridge(async () => 'asked')
    const { queryClient } = await renderCard(grants({ accessibility: 'missing' }))
    await waitFor(() => expect(queryClient.getQueryState(['computer-use-grant-askable'])?.status).toBe('success'))
    expect(screen.queryByTestId('cu-status-ask-accessibility')).not.toBeInTheDocument()
    expect(grantLabels()).toEqual(['Open System Settings'])
    expect(screen.getByTestId('cu-status-responsible').textContent).toBe('Turn on Accessibility')
  })

  it('asks for Screen Recording once Accessibility reads allowed', async () => {
    const ask = withBridge(async () => 'no_click')
    await renderCard(grants({ screen_recording: 'missing', responsible: THIS_APP }))
    fireEvent.click(await screen.findByTestId('cu-status-ask-screen_recording'))
    expect(await screen.findByTestId('cu-status-grant-answer')).toHaveTextContent('Click Ask macOS for Screen Recording again.')
    expect(ask).toHaveBeenCalledWith('screen_recording')
    expect(screen.queryByTestId('cu-status-ask-accessibility')).not.toBeInTheDocument()
    expect(grantLabels()).toEqual(['Ask macOS for Screen Recording', 'Open System Settings'])
  })

  it('has no ask on a document that names no driver', async () => {
    withBridge(async () => 'asked')
    await renderCard(grants({ accessibility: 'missing', responsible: THIS_APP }), { driver: 'none' })
    expect(screen.queryByTestId('cu-status-ask-accessibility')).not.toBeInTheDocument()
  })

  it.each([
    ['asked', 'macOS is asking now.', true, false],
    ['already_granted', 'Already allowed.', true, false],
    // The app opens the pane after an earlier ask too, so the poll restarts.
    ['already_asked', 'Already asked. Turn it on in System Settings.', true, false],
    // The gateway's reading names the app macOS holds responsible.
    ['not_owner', 'Click Open System Settings, then turn it on for Kiro Crew.', false, false],
    // The card's own button label, so the person knows which button to click.
    ['no_click', 'Click Ask macOS for Accessibility again.', false, true],
    ['unsupported', 'The desktop app cannot ask macOS. Click Open System Settings.', false, false],
  ])('a click that answers %s says so', async (answer, text, restartsPoll, asksAgain) => {
    const ask = withBridge(async () => answer)
    const onOpenSystemSettings = vi.fn()
    await renderCard(grants({ accessibility: 'missing', responsible: THIS_APP }), { onOpenSystemSettings })
    fireEvent.click(await screen.findByTestId('cu-status-ask-accessibility'))
    const line = await screen.findByTestId('cu-status-grant-answer')
    expect(line).toHaveTextContent(text)
    expect(line).toHaveAttribute('data-answer', answer)
    expect(ask).toHaveBeenCalledTimes(1)
    expect(ask).toHaveBeenCalledWith('accessibility')
    expect(onOpenSystemSettings).toHaveBeenCalledTimes(restartsPoll ? 1 : 0)
    // The pane button stays in every answer: macOS asks once, and a Deny leaves only the pane.
    // The ask stays only where the app saw no click, since no other answer lets a click ask.
    expect(grantLabels()).toEqual(asksAgain ? ['Ask macOS for Accessibility', 'Open System Settings'] : ['Open System Settings'])
  })

  it.each([
    ['asked', 'macOS is asking now.', false],
    ['already_granted', 'Already allowed.', false],
    ['already_asked', 'Already asked. Turn it on in System Settings.', false],
    ['not_owner', 'Click Open System Settings, then turn it on for Kiro Crew.', true],
    ['no_click', 'Click Ask macOS for Accessibility again.', true],
    ['unsupported', 'The desktop app cannot ask macOS. Click Open System Settings.', true],
  ])('shows the answer %s through ErrorNotice only when the ask failed', async (answer, text, failed) => {
    // A refused click and an ask the app could not make are failures; the rest is status.
    expect(grantAnswerFailed(answer as GrantAnswer)).toBe(failed)
    withBridge(async () => answer)
    await renderCard()
    fireEvent.click(await screen.findByTestId('cu-status-ask-accessibility'))
    const line = await screen.findByTestId('cu-status-grant-answer')
    if (failed) {
      expect(line).not.toHaveAttribute('role')
      expect(within(line).getByRole('alert')).toHaveTextContent(text)
      // More holds the limit drafts, so the card's notice gives no hand-off there.
      expect(within(line).queryByRole('button', { name: /ask the agent/i })).not.toBeInTheDocument()
    } else {
      expect(line).toHaveAttribute('role', 'status')
      expect(line).toHaveTextContent(text)
      expect(within(line).queryByRole('alert')).not.toBeInTheDocument()
    }
  })

  it.each([
    ['no holder', undefined, 'not_owner', 'Click Open System Settings, then turn it on for the app that started Kiro Crew.'],
    ['an empty holder', '', 'not_owner', 'Click Open System Settings, then turn it on for the app that started Kiro Crew.'],
    ['a holder', 'iTerm', 'not_owner', 'Click Open System Settings, then turn it on for iTerm.'],
    ['a holder, on another answer', 'iTerm', 'unsupported', 'The desktop app cannot ask macOS. Click Open System Settings.'],
  ])('the answer line given %s reads its own line', (_case, holder, answer, text) => {
    renderWithProviders(<GrantAnswerLine answer={answer as GrantAnswer} handoff={false} holder={holder} testId="line" />)
    expect(screen.getByTestId('line').textContent).toBe(text)
  })

  it('a not_owner answer names the holder the reading names', async () => {
    withBridge(async () => 'not_owner')
    await renderCard(grants({ accessibility: 'missing', responsible: { kind: 'terminal', name: 'iTerm' } }))
    fireEvent.click(await screen.findByTestId('cu-status-ask-accessibility'))
    expect(await screen.findByTestId('cu-status-grant-answer')).toHaveTextContent(/^Click Open System Settings, then turn it on for iTerm\.$/)
  })

  it('holds the button while the app answers', async () => {
    let finish: (value: string) => void = () => {}
    withBridge(() => new Promise(resolveAnswer => { finish = resolveAnswer }))
    await renderCard()
    const button = await screen.findByTestId('cu-status-ask-accessibility')
    fireEvent.click(button)
    await waitFor(() => expect(button).toBeDisabled())
    finish('no_click')
    await waitFor(() => expect(button).not.toBeDisabled())
  })
})

describe('the card while a grant reads missing', () => {
  it('reads Needs permission at the check and offers Continue setup as its one primary', async () => {
    getSetup.mockResolvedValue(AT_CHECK)
    const onOpenSetup = vi.fn()
    renderWithProviders(<ComputerUseSetupStatus part="summary" onOpenSetup={onOpenSetup} permissions={grants({ screen_recording: 'missing' })} />)
    const primary = await screen.findByTestId('cu-open-setup')
    expect(primary).toHaveTextContent('Continue setup')
    expect(primary).toHaveClass('busy-cue-primary')
    expect(screen.getByText('Needs permission')).toBeInTheDocument()
    fireEvent.click(primary)
    expect(onOpenSetup).toHaveBeenCalledTimes(1)
  })

  it('offers no primary while policy locks the page', async () => {
    getSetup.mockResolvedValue(AT_CHECK)
    renderWithProviders(<ComputerUseSetupStatus part="summary" onOpenSetup={vi.fn()} locked permissions={grants({ accessibility: 'missing' })} />)
    await screen.findByText('Needs permission')
    expect(screen.queryByTestId('cu-open-setup')).not.toBeInTheDocument()
  })

  it('reads Ready after a passed check, with no grant reading on the card', async () => {
    // The probe reads both grants missing, though the check passed for this install.
    withBridge(async () => 'asked')
    getSetup.mockResolvedValue(setupDoc('ready', MAC))
    renderWithProviders(
      <ComputerUseSetupStatus part="all" onOpenSetup={vi.fn()} permissions={grants({ accessibility: 'missing', screen_recording: 'missing', responsible: { kind: 'terminal', name: 'Terminal' } })} />,
    )
    expect(await screen.findByText('Ready')).toBeInTheDocument()
    expect(screen.queryByText('Needs permission')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cu-open-setup')).not.toBeInTheDocument()
    // Ready is the one status: no grant row, no badge, no line naming an app, no pane or ask button.
    expect(screen.queryByTestId('cu-status-accessibility')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-screen-recording')).not.toBeInTheDocument()
    expect(screen.queryByText('Not allowed')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-grant-help')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-responsible')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-open-accessibility')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-ask-accessibility')).not.toBeInTheDocument()
    expect(within(screen.getByTestId('cu-status-diagnostics')).queryByText(/Not allowed|missing/)).not.toBeInTheDocument()
    // Run check stays a plain re-run of the check, as on every Ready card that has one.
    const runCheck = screen.getByRole('button', { name: /run check/i })
    expect(runCheck).not.toHaveClass('busy-cue-primary')
    fireEvent.click(runCheck)
    await waitFor(() => expect(api.runComputerUseSetupAction).toHaveBeenCalledWith('verify'))
  })

  it('shows no grant row after a passed check with both grants allowed too', async () => {
    getSetup.mockResolvedValue(setupDoc('ready', MAC))
    renderWithProviders(<ComputerUseSetupStatus part="details" onOpenSetup={vi.fn()} permissions={grants()} />)
    expect(await screen.findByTestId('cu-setup-status')).toHaveAttribute('data-state', 'ready')
    expect(screen.queryByTestId('cu-status-accessibility')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-screen-recording')).not.toBeInTheDocument()
  })

  it('marks a missing reading as a step to take at the check', async () => {
    getSetup.mockResolvedValue(AT_CHECK)
    renderWithProviders(<ComputerUseSetupStatus part="details" onOpenSetup={vi.fn()} permissions={grants({ accessibility: 'missing' })} />)
    const badge = within(await screen.findByTestId('cu-status-accessibility')).getByText('Not allowed')
    expect(badge).toHaveClass('bg-warn-subtle')
    expect(within(screen.getByTestId('cu-status-screen-recording')).getByText('Allowed')).toHaveClass('bg-ok-subtle')
  })

  it.each([
    ['accessibility', grants({ accessibility: 'missing', screen_recording: 'missing' }), 'cu-status-accessibility', 'cu-status-screen-recording'],
    ['screen_recording', grants({ screen_recording: 'missing' }), 'cu-status-screen-recording', null],
  ] as const)('puts the line and buttons for %s under its own row', async (pane, permissions, own, next) => {
    getSetup.mockResolvedValue(AT_CHECK)
    renderWithProviders(<ComputerUseSetupStatus part="details" onOpenSetup={vi.fn()} permissions={permissions} />)
    const help = await screen.findByTestId('cu-status-grant-help')
    expect(help).toHaveAttribute('data-pane', pane)
    expect(within(help).getByTestId(`cu-status-open-${pane}`)).toBeInTheDocument()
    expect(within(help).getByTestId('cu-status-responsible')).toBeInTheDocument()
    // Right after its own row, and before the next one.
    expect(screen.getByTestId(own).nextElementSibling).toBe(help)
    if (next) expect(help.nextElementSibling).toBe(screen.getByTestId(next))
  })

  it("keeps a failed Mac check's own reason in Diagnostics, under a notice that says the step", async () => {
    getSetup.mockResolvedValue(
      setupDoc('error', {
        ...MAC,
        problem: { code: 'verify_failed', message: "the accessibility tree of 'Finder' holds no controls", recoverable: true },
        steps: [{ id: 'verify', status: 'failed' }, { id: 'ready', status: 'pending' }],
      }),
    )
    renderWithProviders(<ComputerUseSetupStatus part="all" onOpenSetup={vi.fn()} permissions={grants()} />)
    const notice = await screen.findByTestId('cu-status-problem')
    expect(notice).toHaveTextContent('Open a window in another app for the check to read, then run the check.')
    expect(notice).not.toHaveTextContent(/holds no controls/)
    expect(screen.getByTestId('cu-status-diag-problem')).toHaveTextContent("verify_failed: the accessibility tree of 'Finder' holds no controls")
  })

  it.each(['accessibility', 'screen_recording'] as const)('asks for no window after a failed Mac check while %s reads missing', async grant => {
    getSetup.mockResolvedValue(
      setupDoc('error', {
        ...MAC,
        problem: { code: 'verify_failed', message: "the accessibility tree of 'Finder' holds no controls", recoverable: true },
        steps: [{ id: 'verify', status: 'failed' }, { id: 'ready', status: 'pending' }],
      }),
    )
    renderWithProviders(<ComputerUseSetupStatus part="all" onOpenSetup={vi.fn()} permissions={grants({ [grant]: 'missing' })} />)
    expect(await screen.findByText('Needs permission')).toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-problem')).not.toBeInTheDocument()
    // The reason stays in Diagnostics, and the check stays one click away.
    expect(screen.getByTestId('cu-status-diag-problem')).toHaveTextContent('holds no controls')
    expect(screen.getByRole('button', { name: /run check/i })).toBeEnabled()
  })

  it('says to answer macOS for a check that had not ended, and offers Run check', async () => {
    getSetup.mockResolvedValue(
      setupDoc('error', {
        ...MAC,
        problem: { code: 'verify_waiting', message: 'the check did not finish within 20 seconds', recoverable: true },
        steps: [{ id: 'verify', status: 'failed' }, { id: 'ready', status: 'pending' }],
      }),
    )
    renderWithProviders(<ComputerUseSetupStatus part="all" onOpenSetup={vi.fn()} permissions={grants()} />)
    const notice = await screen.findByTestId('cu-status-problem')
    expect(notice).toHaveTextContent('Answer the question macOS shows, then run the check.')
    expect(notice).not.toHaveTextContent(/Accessibility|Screen Recording|did not finish/)
    expect(screen.getByTestId('cu-status-diag-problem')).toHaveTextContent('verify_waiting: the check did not finish within 20 seconds')
    fireEvent.click(screen.getByRole('button', { name: /run check/i }))
    await waitFor(() => expect(api.runComputerUseSetupAction).toHaveBeenCalledWith('verify'))
  })
})
