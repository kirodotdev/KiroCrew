/**
 * The Permissions card: Computer Use's two macOS grants as two rows, each with
 * Allow, reading Allowed, or, for a Screen Recording grant that waits for a
 * restart, a button that quits and reopens the app. An Allow asks for its grant
 * only from the click, and a read never asks. Where the card is
 * not offered (a plain browser tab, a gateway the desktop app did not start),
 * the setup status keeps its holder step and its pane button.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { defaultScheduler, notifyManager, timeoutManager } from '@tanstack/react-query'
import { renderWithProviders } from '../../test/helpers'
import { grants, setupDoc } from '../../test/computerUseSetupFixtures'
import { api } from '../../api/client'
import { newQueryClient } from '../../api/queryClient'
import { PANE_URL } from '../settings/computerUseSetup'
import { ComputerUseSetupStatus } from '../settings/ComputerUseSetupStatus'
import PermissionsCard, { useGrantsNeedPerson } from './PermissionsCard'

type Words = Record<string, unknown>
type Win = {
  computerUseGrantAPI?: {
    ask: (grant: string) => Promise<unknown>
    state?: () => Promise<unknown>
    onChanged?: (cb: () => void) => () => void
  }
  gatewayRestartAPI?: { available: () => Promise<unknown> }
  updateAPI?: { relaunch?: () => Promise<unknown> }
}
const win = window as unknown as Win

/** The desktop app's grant bridge: `readings` answers each read, `answer` each
 *  ask, and `changed()` is the desktop app reporting a change. */
function withBridge(readings: Words | (() => Words), answer: (grant: string) => Promise<unknown> = async () => 'asked') {
  const ask = vi.fn(answer)
  const state = vi.fn(async () => (typeof readings === 'function' ? readings() : readings))
  const listeners = new Set<() => void>()
  const onChanged = vi.fn((cb: () => void) => {
    listeners.add(cb)
    return () => { listeners.delete(cb) }
  })
  win.computerUseGrantAPI = { ask, state, onChanged }
  const changed = () => act(() => { for (const cb of [...listeners]) cb() })
  return { ask, state, onChanged, changed, listening: () => listeners.size }
}

/** The dashboard's own query defaults, under which a query never goes stale by
 *  itself: what the card meets in the app, which the test client's defaults hide. */
const APP_QUERIES = { queryDefaults: { ...newQueryClient().getDefaultOptions().queries } }

const MISSING = { accessibility: 'missing', screen_recording: 'missing' }
const GRANTED = { accessibility: 'granted', screen_recording: 'granted' }

const row = (grant: string) => screen.getByTestId(`permissions-row-${grant}`)
/** A row's buttons outside its label's info tip: the action it offers, if any. */
const actionsOf = (grant: string) => {
  const hint = screen.getByTestId(`permissions-hint-${grant}`)
  return within(row(grant)).queryAllByRole('button').filter(b => !hint.contains(b))
}
const actionOf = (grant: string) => {
  const actions = actionsOf(grant)
  expect(actions).toHaveLength(1)
  return actions[0]
}

/** The desktop app's plain quit and relaunch (`update:relaunch`), answering `answer`. */
function withRelaunch(answer: () => Promise<unknown> = async () => ({ ok: true })) {
  const relaunch = vi.fn(answer)
  win.updateAPI = { relaunch }
  return relaunch
}

const RESTARTING = { accessibility: 'granted', screen_recording: 'restart' }

/** A notice's hand-off in the neutral link colour, apart from the error's own ink. */
function expectNeutralHandoff(notice: HTMLElement) {
  const handoff = within(notice).getByRole('button', { name: /ask the agent/i })
  expect(notice).toHaveClass('text-danger-ink')
  expect(handoff.parentElement).toHaveClass('text-minor-link')
  expect(handoff.parentElement).not.toHaveClass('text-danger-ink')
}

afterEach(() => {
  delete win.computerUseGrantAPI
  delete win.gatewayRestartAPI
  delete win.updateAPI
  vi.restoreAllMocks()
})

/** The panel's card, with the panel's own rereads beside it. */
function OnPanel({ summons = 0 }: { summons?: number }) {
  useGrantsNeedPerson(summons)
  return <PermissionsCard onlyWhenNeeded />
}

describe('PermissionsCard: its rows', () => {
  it('lists Accessibility and Screen Recording under Permissions, each with Allow while missing', async () => {
    const { ask } = withBridge(MISSING)
    renderWithProviders(<PermissionsCard />)
    const card = await screen.findByTestId('permissions-card')
    expect(card).toHaveTextContent(/^Permissions/)
    expect(row('accessibility')).toHaveTextContent(/^Accessibility/)
    expect(row('screen_recording')).toHaveTextContent(/^Screen Recording/)
    for (const grant of ['accessibility', 'screen_recording']) {
      expect(actionOf(grant)).toHaveTextContent(/^Allow$/)
      expect(row(grant)).toHaveAttribute('data-view', 'allow')
    }
    // Reading the grants asks for nothing.
    expect(ask).not.toHaveBeenCalled()
  })

  it('reads Allowed for a granted row, with no button', async () => {
    withBridge({ accessibility: 'granted', screen_recording: 'missing' })
    renderWithProviders(<PermissionsCard />)
    await screen.findByTestId('permissions-card')
    expect(row('accessibility')).toHaveAttribute('data-view', 'on')
    expect(screen.getByTestId('permissions-on-accessibility')).toHaveTextContent(/^Allowed$/)
    expect(actionsOf('accessibility')).toHaveLength(0)
    expect(screen.getByTestId('permissions-allow-screen_recording')).toBeInTheDocument()
  })

  it('offers Restart Kiro Crew, and says what a restart does, for a Screen Recording grant that waits for one', async () => {
    withBridge(RESTARTING)
    renderWithProviders(<PermissionsCard />)
    await screen.findByTestId('permissions-card')
    expect(row('screen_recording')).toHaveAttribute('data-view', 'restart')
    expect(actionOf('screen_recording')).toHaveTextContent(/^Restart Kiro Crew$/)
    // The grant is on, and stays said so beside the button that applies it.
    const on = screen.getByTestId('permissions-on-screen_recording')
    expect(on).toHaveTextContent(/^Allowed$/)
    expect(on.nextElementSibling).toBe(screen.getByTestId('permissions-restart-screen_recording'))
    expect(row('screen_recording')).toHaveTextContent(/^Screen RecordingAllowedRestart Kiro Crew$/)
    expect(screen.getByTestId('permissions-restart-cost-screen_recording')).toHaveTextContent('Your open chats restart. Your messages stay.')
  })

  it('each row that names an action offers it: Allow, and Restart Kiro Crew', async () => {
    withBridge({ accessibility: 'missing', screen_recording: 'restart' })
    renderWithProviders(<PermissionsCard />)
    await screen.findByTestId('permissions-card')
    expect(actionOf('accessibility')).toHaveTextContent(/^Allow$/)
    expect(actionOf('screen_recording')).toHaveTextContent(/^Restart Kiro Crew$/)
  })

  it.each([
    ['accessibility', 'Lets Kiro Crew click and type for you.'],
    ['screen_recording', 'Lets Kiro Crew see your screen.'],
  ])('puts what %s lets the app do in an info tip on its label, never in the row', async (grant, line) => {
    withBridge(MISSING)
    renderWithProviders(<PermissionsCard />)
    await screen.findByTestId('permissions-card')
    const tip = within(screen.getByTestId(`permissions-hint-${grant}`)).getByRole('button', { name: 'More information' })
    expect(tip).toHaveAttribute('title', line)
    expect(row(grant)).not.toHaveTextContent(line)
    fireEvent.focus(tip)
    expect((await screen.findByRole('tooltip')).textContent).toBe(line)
  })

  it('reads Restart for a Screen Recording turn-on the host saw', async () => {
    withBridge(GRANTED)
    renderWithProviders(<PermissionsCard screenRecordingRestart />)
    await screen.findByTestId('permissions-card')
    expect(row('screen_recording')).toHaveAttribute('data-view', 'restart')
    expect(row('accessibility')).toHaveAttribute('data-view', 'on')
  })
})

describe('PermissionsCard: Allow', () => {
  it('asks for its own grant from the click, and reads the grants again once asked', async () => {
    const { ask, state } = withBridge(MISSING)
    const onAsked = vi.fn()
    renderWithProviders(<PermissionsCard onAsked={onAsked} />)
    fireEvent.click(await screen.findByTestId('permissions-allow-screen_recording'))
    await waitFor(() => expect(ask).toHaveBeenCalledWith('screen_recording'))
    expect(await screen.findByTestId('permissions-answer-screen_recording')).toHaveTextContent('macOS is asking now.')
    await waitFor(() => expect(state).toHaveBeenCalledTimes(2))
    expect(onAsked).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByTestId('permissions-allow-accessibility'))
    await waitFor(() => expect(ask).toHaveBeenLastCalledWith('accessibility'))
    expect(ask).toHaveBeenCalledTimes(2)
  })

  it.each([
    ['already_asked', 'Already asked. Turn it on in System Settings.'],
    ['already_granted', 'Already allowed.'],
  ])('a click that answers %s says so and keeps Allow, which opens the pane and the guide again', async (answer, text) => {
    withBridge(MISSING, async () => answer)
    const onAsked = vi.fn()
    renderWithProviders(<PermissionsCard onAsked={onAsked} />)
    fireEvent.click(await screen.findByTestId('permissions-allow-accessibility'))
    const line = await screen.findByTestId('permissions-answer-accessibility')
    expect(line).toHaveTextContent(text)
    expect(line).toHaveAttribute('role', 'status')
    expect(onAsked).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('permissions-allow-accessibility')).toBeInTheDocument()
  })

  it('a click the app did not see names the button to click again', async () => {
    withBridge(MISSING, async () => 'no_click')
    const onAsked = vi.fn()
    renderWithProviders(<PermissionsCard onAsked={onAsked} />)
    fireEvent.click(await screen.findByTestId('permissions-allow-accessibility'))
    const line = await screen.findByTestId('permissions-answer-accessibility')
    expect(within(line).getByRole('alert')).toHaveTextContent('Click Allow again.')
    expect(screen.getByTestId('permissions-allow-accessibility')).toBeInTheDocument()
    expect(onAsked).not.toHaveBeenCalled()
  })

  it.each([
    ['not_owner', 'Click Open System Settings, then turn it on for the app that started Kiro Crew.'],
    ['unsupported', 'The desktop app cannot ask macOS. Click Open System Settings.'],
  ])('an ask the app refused (%s) leaves the pane button its line names', async (answer, text) => {
    withBridge(MISSING, async () => answer)
    const onAsked = vi.fn()
    renderWithProviders(<PermissionsCard onAsked={onAsked} />)
    fireEvent.click(await screen.findByTestId('permissions-allow-screen_recording'))
    const line = await screen.findByTestId('permissions-answer-screen_recording')
    expect(within(line).getByRole('alert')).toHaveTextContent(text)
    expect(screen.queryByTestId('permissions-allow-screen_recording')).toBeNull()
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    fireEvent.click(screen.getByTestId('permissions-open-screen_recording'))
    expect(open).toHaveBeenCalledWith(PANE_URL.screen_recording, '_blank', 'noopener,noreferrer')
    expect(onAsked).toHaveBeenCalledTimes(1)
  })

  it('holds the button while the app answers', async () => {
    let finish: (value: string) => void = () => {}
    withBridge(MISSING, () => new Promise(resolve => { finish = resolve }))
    renderWithProviders(<PermissionsCard />)
    const button = await screen.findByTestId('permissions-allow-accessibility')
    fireEvent.click(button)
    await waitFor(() => expect(button).toBeDisabled())
    finish('no_click')
    await waitFor(() => expect(button).not.toBeDisabled())
  })
})

describe('PermissionsCard: Restart', () => {
  it('quits and reopens the app from the click, and holds the button from then on', async () => {
    // React Query hands a settled mutation to React on a setTimeout(0); as microtasks,
    // the act() below delivers the accepted relaunch before the button is read again.
    notifyManager.setScheduler(queueMicrotask)
    onTestFinished(() => notifyManager.setScheduler(defaultScheduler))
    let finish: (value: unknown) => void = () => {}
    const relaunch = withRelaunch(() => new Promise(resolve => { finish = resolve }))
    const { ask } = withBridge(RESTARTING)
    renderWithProviders(<PermissionsCard />)
    const button = await screen.findByTestId('permissions-restart-screen_recording')
    expect(relaunch).not.toHaveBeenCalled()
    fireEvent.click(button)
    await waitFor(() => expect(relaunch).toHaveBeenCalledTimes(1))
    expect(button).toBeDisabled()
    fireEvent.click(button)
    // The app quits once the relaunch is accepted, so the button stays held.
    await act(async () => { finish({ ok: true }) })
    expect(button).toBeDisabled()
    expect(relaunch).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('permissions-restart-error-screen_recording')).toBeNull()
    expect(ask).not.toHaveBeenCalled()
  })

  it.each([
    ['a refusal', () => withRelaunch(async () => ({ ok: false, error: 'relaunch is only available from the local dashboard' }))],
    ['a failed call', () => withRelaunch(async () => { throw new Error('update:relaunch failed') })],
    ['an app without the call', () => {}],
  ])('a restart that does not run (%s) says so, and the button can try again', async (_case, setUp) => {
    setUp()
    withBridge(RESTARTING)
    renderWithProviders(<PermissionsCard />)
    fireEvent.click(await screen.findByTestId('permissions-restart-screen_recording'))
    const notice = await screen.findByTestId('permissions-restart-error-screen_recording')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(notice).toHaveTextContent('Could not restart Kiro Crew. Quit it and open it again.')
    // The host gave no hand-off.
    expect(within(notice).queryByRole('button', { name: /ask the agent/i })).toBeNull()
    expect(screen.getByTestId('permissions-restart-screen_recording')).not.toBeDisabled()
    expect(screen.getByTestId('permissions-restart-cost-screen_recording')).toBeInTheDocument()
  })

  it('the restart failure offers Ask the agent only when the host allows the hand-off', async () => {
    withRelaunch(async () => ({ ok: false, error: 'relaunch is only available from the local dashboard' }))
    withBridge(RESTARTING)
    renderWithProviders(<PermissionsCard handoff />)
    fireEvent.click(await screen.findByTestId('permissions-restart-screen_recording'))
    const notice = await screen.findByTestId('permissions-restart-error-screen_recording')
    expectNeutralHandoff(notice)
  })
})

describe('PermissionsCard: when it reads the grants, under the app\'s query client', () => {
  it('reads them again on each mount', async () => {
    const { state } = withBridge(MISSING)
    const { rerender } = renderWithProviders(<PermissionsCard key="a" />, APP_QUERIES)
    await screen.findByTestId('permissions-card')
    expect(state).toHaveBeenCalledTimes(1)
    rerender(<PermissionsCard key="b" />)
    await waitFor(() => expect(state).toHaveBeenCalledTimes(2))
  })

  it('a grant turned on elsewhere shows once the window takes focus', async () => {
    let readings: Words = MISSING
    const { state } = withBridge(() => readings)
    renderWithProviders(<PermissionsCard />, APP_QUERIES)
    await screen.findByTestId('permissions-allow-accessibility')
    readings = { accessibility: 'granted', screen_recording: 'missing' }
    fireEvent.focus(window)
    await waitFor(() => expect(row('accessibility')).toHaveAttribute('data-view', 'on'))
    expect(state).toHaveBeenCalledTimes(2)
  })

  it('in the panel, a summon reads them again: a grant turned on hides the card, one turned off brings it back', async () => {
    let readings: Words = { accessibility: 'missing', screen_recording: 'granted' }
    const { state } = withBridge(() => readings)
    const { rerender } = renderWithProviders(<OnPanel summons={0} />, APP_QUERIES)
    await screen.findByTestId('permissions-card')
    readings = GRANTED
    rerender(<OnPanel summons={0} />)
    await act(async () => {})
    expect(state).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('permissions-card')).toBeInTheDocument()
    rerender(<OnPanel summons={1} />)
    await waitFor(() => expect(screen.queryByTestId('permissions-card')).toBeNull())
    readings = { accessibility: 'missing', screen_recording: 'granted' }
    rerender(<OnPanel summons={2} />)
    expect(await screen.findByTestId('permissions-allow-accessibility')).toBeInTheDocument()
    expect(state).toHaveBeenCalledTimes(3)
  })

  it('a change the desktop app reports reads them again, and an unmount stops listening', async () => {
    let readings: Words = MISSING
    const { state, changed, listening } = withBridge(() => readings)
    const { unmount } = renderWithProviders(<PermissionsCard />, APP_QUERIES)
    await screen.findByTestId('permissions-allow-screen_recording')
    readings = { accessibility: 'missing', screen_recording: 'granted' }
    changed()
    await waitFor(() => expect(row('screen_recording')).toHaveAttribute('data-view', 'on'))
    expect(state).toHaveBeenCalledTimes(2)
    unmount()
    expect(listening()).toBe(0)
  })

  it('reads on no timer: after an Allow, nothing schedules another read', async () => {
    const intervals = vi.spyOn(timeoutManager, 'setInterval')
    const { state, ask } = withBridge(MISSING)
    renderWithProviders(<PermissionsCard />, APP_QUERIES)
    fireEvent.click(await screen.findByTestId('permissions-allow-accessibility'))
    await waitFor(() => expect(ask).toHaveBeenCalledWith('accessibility'))
    await waitFor(() => expect(state).toHaveBeenCalledTimes(2))
    expect(intervals).not.toHaveBeenCalled()
  })
})

describe('PermissionsCard: where it shows', () => {
  it('renders nothing without the readings: a plain browser tab, a remote window, an older desktop app', async () => {
    renderWithProviders(<PermissionsCard />)
    await Promise.resolve()
    expect(screen.queryByTestId('permissions-card')).toBeNull()
    win.computerUseGrantAPI = { ask: vi.fn(async () => 'asked') }
    renderWithProviders(<PermissionsCard />)
    await Promise.resolve()
    expect(screen.queryByTestId('permissions-card')).toBeNull()
  })

  it.each([
    ['a refused call', (state: ReturnType<typeof withBridge>['state']) => state.mockRejectedValueOnce(new Error('computer-use:grant-state is restricted to the local dashboard'))],
    ['an answer with no readings', (state: ReturnType<typeof withBridge>['state']) => state.mockResolvedValueOnce(null as unknown as Words)],
  ])('a read that fails (%s) says so under Permissions, with Retry, which reads again', async (_case, fail) => {
    const { state, ask } = withBridge(MISSING)
    fail(state)
    renderWithProviders(<PermissionsCard />)
    const card = await screen.findByTestId('permissions-card')
    expect(card).toHaveAttribute('data-state', 'error')
    expect(card).toHaveTextContent(/^Permissions/)
    expect(within(screen.getByTestId('permissions-read-error')).getByText('Could not check permissions')).toBeInTheDocument()
    expect(screen.getByTestId('permissions-read-error')).toHaveAttribute('role', 'alert')
    expect(screen.queryByTestId('permissions-row-accessibility')).toBeNull()
    // The host gave no hand-off.
    expect(within(card).queryByRole('button', { name: /ask the agent/i })).toBeNull()
    fireEvent.click(screen.getByTestId('permissions-retry'))
    expect(await screen.findByTestId('permissions-allow-accessibility')).toBeInTheDocument()
    expect(screen.queryByTestId('permissions-read-error')).toBeNull()
    expect(state).toHaveBeenCalledTimes(2)
    expect(ask).not.toHaveBeenCalled()
  })

  it('a re-read that fails replaces the rows it may no longer match, and a focus reads again', async () => {
    const { state } = withBridge(MISSING)
    renderWithProviders(<PermissionsCard />, APP_QUERIES)
    await screen.findByTestId('permissions-allow-accessibility')
    state.mockRejectedValueOnce(new Error('computer-use:grant-state is restricted to the local dashboard'))
    fireEvent.focus(window)
    expect(await screen.findByTestId('permissions-read-error')).toBeInTheDocument()
    expect(screen.queryByTestId('permissions-row-accessibility')).toBeNull()
    fireEvent.focus(window)
    expect(await screen.findByTestId('permissions-allow-accessibility')).toBeInTheDocument()
    expect(state).toHaveBeenCalledTimes(3)
  })

  it('the failed read\'s notice offers Ask the agent only when the host allows the hand-off', async () => {
    const { state } = withBridge(MISSING)
    state.mockRejectedValue(new Error('computer-use:grant-state is restricted to the local dashboard'))
    renderWithProviders(<PermissionsCard handoff />)
    const notice = await screen.findByTestId('permissions-read-error')
    expectNeutralHandoff(notice)
  })

  it('in the panel, a read that fails shows too, even after a read that hid the card', async () => {
    let fail = true
    const { state } = withBridge(() => {
      if (fail) throw new Error('computer-use:grant-state is restricted to the local dashboard')
      return GRANTED
    })
    const { rerender } = renderWithProviders(<OnPanel summons={0} />, APP_QUERIES)
    expect(await screen.findByTestId('permissions-read-error')).toBeInTheDocument()
    fail = false
    fireEvent.click(screen.getByTestId('permissions-retry'))
    await waitFor(() => expect(screen.queryByTestId('permissions-card')).toBeNull())
    fail = true
    rerender(<OnPanel summons={1} />)
    expect(await screen.findByTestId('permissions-read-error')).toBeInTheDocument()
    expect(state).toHaveBeenCalledTimes(3)
  })

  it('in the panel, shows only while a grant needs the person', async () => {
    withBridge(GRANTED)
    const { unmount } = renderWithProviders(<OnPanel />)
    await waitFor(() => expect(win.computerUseGrantAPI?.state).toHaveBeenCalled())
    expect(screen.queryByTestId('permissions-card')).toBeNull()
    unmount()
    for (const readings of [
      { accessibility: 'missing', screen_recording: 'granted' },
      { accessibility: 'granted', screen_recording: 'restart' },
    ]) {
      withBridge(readings)
      const shown = renderWithProviders(<OnPanel />)
      expect(await screen.findByTestId('permissions-card')).toBeInTheDocument()
      shown.unmount()
    }
    // A grant that could not be read keeps its Allow, in the panel too.
    withBridge({ accessibility: 'unknown', screen_recording: 'granted' })
    renderWithProviders(<OnPanel />)
    expect(await screen.findByTestId('permissions-allow-accessibility')).toBeInTheDocument()
  })
})

describe('where the card is not offered, the setup status keeps its own step', () => {
  const MAC = { platform: 'macos' as const, session: { kind: 'aqua' as const }, driver: { kind: 'native' as const, version: '' } }
  const AT_CHECK = setupDoc('not_configured', { ...MAC, steps: [{ id: 'verify', status: 'current' }, { id: 'ready', status: 'pending' }] })

  beforeEach(() => {
    vi.spyOn(api, 'getComputerUseSetup').mockResolvedValue(AT_CHECK)
  })

  const renderBoth = (permissions = grants({ accessibility: 'missing', responsible: { kind: 'terminal', name: 'Terminal' } })) => renderWithProviders(
    <>
      <PermissionsCard />
      <ComputerUseSetupStatus part="details" onOpenSetup={vi.fn()} onOpenSystemSettings={vi.fn()} permissions={permissions} />
    </>,
  )
  const grantLabels = () => within(screen.getByTestId('cu-status-grant-actions')).getAllByRole('button').map(b => b.textContent)

  it('a plain browser tab offers the pane button only', async () => {
    renderBoth()
    await screen.findByTestId('cu-status-accessibility')
    expect(screen.queryByTestId('permissions-card')).toBeNull()
    expect(grantLabels()).toEqual(['Open System Settings'])
  })

  it('a gateway the desktop app did not start keeps the step that names the holder, with Open System Settings', async () => {
    // The desktop app's window, on a gateway it did not start: its host offers no
    // Permissions card there (the desktop agent is not offered), and the status
    // keeps the holder step.
    win.computerUseGrantAPI = { ask: vi.fn(async () => 'not_owner') }
    win.gatewayRestartAPI = { available: vi.fn(async () => false) }
    renderBoth()
    expect(await screen.findByTestId('cu-status-responsible')).toHaveTextContent('Turn on Accessibility for Terminal')
    await waitFor(() => expect(win.gatewayRestartAPI?.available).toHaveBeenCalled())
    expect(screen.queryByTestId('permissions-card')).toBeNull()
    expect(grantLabels()).toEqual(['Open System Settings'])
    expect(win.computerUseGrantAPI?.ask).not.toHaveBeenCalled()
  })
})
