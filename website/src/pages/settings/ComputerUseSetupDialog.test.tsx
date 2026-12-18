import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import { sseStatus } from '../../store/dashboardSlice'
import { grants, setupDoc } from '../../test/computerUseSetupFixtures'
import type { ComputerUseConfigData, ComputerUseSetupDoc, ComputerUseSetupState } from '../../api/client'

vi.mock('../../api/client', () => ({
  api: {
    getComputerUseConfig: vi.fn(),
    saveComputerUseConfig: vi.fn(),
    getComputerUseSetup: vi.fn(),
    runComputerUseSetupAction: vi.fn(),
  },
}))

import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'
import { ComputerUseSetupDialog } from './ComputerUseSetupDialog'
import { ComputerUseSetupStatus } from './ComputerUseSetupStatus'
import {
  GRANT_POLL_MAX_MS,
  GRANT_POLL_MS,
  PANE_URL,
  SETUP_INSTALL_POLL_MAX_MS,
  SETUP_POLL_MAX_MS,
  SETUP_POLL_MS,
  SETUP_STATES,
  STEP_ACTION_LABEL,
  permissionStep,
  type GrantStep,
  type PermissionAction,
  type SetupView,
} from './computerUseSetup'

const getSetup = api.getComputerUseSetup as ReturnType<typeof vi.fn>
const getConfig = api.getComputerUseConfig as ReturnType<typeof vi.fn>
const runAction = api.runComputerUseSetupAction as ReturnType<typeof vi.fn>
const saveConfig = api.saveComputerUseConfig as ReturnType<typeof vi.fn>

function config(overrides: Partial<ComputerUseConfigData> = {}): ComputerUseConfigData {
  return {
    enabled: false,
    supported: true,
    platform: 'macos',
    reason: '',
    max_tree_nodes: 1200,
    max_tree_depth: 64,
    text_limit: 500,
    attach_screenshot: true,
    screenshot_max_px: 1280,
    screenshot_jpeg_quality: 55,
    cursor_motion: false,
    cursor_motion_supported: true,
    allowed_apps: [],
    extra_denied_apps: [],
    permissions: { accessibility: 'granted', screen_recording: 'granted', responsible: { kind: 'unknown', name: '' } },
    limits: {},
    ...overrides,
  }
}

function renderDialog(
  doc: ComputerUseSetupDoc,
  props: { cfg?: ComputerUseConfigData; onOpenChange?: (o: boolean) => void; store?: ReturnType<typeof createTestStore> } = {},
) {
  getSetup.mockResolvedValue(doc)
  const onOpenChange = props.onOpenChange ?? vi.fn()
  const utils = renderWithProviders(<ComputerUseSetupDialog open onOpenChange={onOpenChange} config={props.cfg ?? config()} />, { store: props.store })
  return { ...utils, onOpenChange }
}

async function view(): Promise<string | null> {
  const dialog = await screen.findByTestId('cu-setup-dialog')
  await waitFor(() => expect(dialog.getAttribute('data-view')).not.toBe('loading'))
  return dialog.getAttribute('data-view')
}

/** Advance fake time inside act, so every timer-driven update is flushed. */
async function tick(ms = 50) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

/** Expected view for each contract state, per platform. The mapping is total. */
const EXPECTED: Record<ComputerUseSetupState, SetupView> = {
  disabled: 'intro',
  not_configured: 'install',
  installing: 'installing',
  install_failed: 'install_failed',
  validating: 'verify',
  ready: 'ready',
  temporarily_unavailable: 'unavailable',
  unsupported: 'unsupported',
  error: 'error',
}

const PLATFORM_DOC: Record<'macos' | 'windows' | 'linux', Parameters<typeof setupDoc>[1]> = {
  // macOS has the built-in driver only: the open-source one is not offered there.
  macos: {
    platform: 'macos',
    session: { kind: 'aqua' },
    driver: { kind: 'native', version: '' },
  },
  windows: {
    platform: 'windows',
    session: { kind: 'windows_interactive' },
  },
  linux: {
    platform: 'linux',
    session: { kind: 'x11', detail: 'DISPLAY=:0, AT-SPI bus up' },
  },
}

describe('ComputerUseSetupDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    // Several tests set a config answer of their own; none may reach the next.
    getConfig.mockReset()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  describe.each(['macos', 'windows', 'linux'] as const)('on %s', platform => {
    it.each(SETUP_STATES)('renders a specific, actionable view for %s', async state => {
      renderDialog(setupDoc(state, PLATFORM_DOC[platform]))
      expect(await view()).toBe(EXPECTED[state])
      const heading = screen.getByRole('heading', { level: 3 })
      expect(heading.textContent?.trim()).toBeTruthy()
      // Never "ready" for a state that is not `ready`.
      if (state !== 'ready') expect(screen.queryByText(/computer use is ready/i)).not.toBeInTheDocument()
      // Every view offers at least one way forward or out.
      expect(within(screen.getByTestId('cu-setup-dialog')).getAllByRole('button').length).toBeGreaterThan(0)
      // And holds two buttons at most in its one action group.
      const actions = screen.queryByTestId('cu-setup-actions')
      if (actions) expect(within(actions).getAllByRole('button').length).toBeLessThanOrEqual(2)
    })

    it('lists only the steps that exist on this platform', async () => {
      renderDialog(setupDoc('not_configured', PLATFORM_DOC[platform]))
      await view()
      const rail = screen.getByTestId('cu-setup-steps')
      const ids = Array.from(rail.querySelectorAll('li')).map(li => li.getAttribute('data-step'))
      if (platform === 'macos') expect(ids).toEqual(['verify', 'ready'])
      else expect(ids).toEqual(['install', 'session', 'verify', 'ready'])
    })
  })

  it('explains on a Mac that the open-source driver is not offered and offers the built-in one', async () => {
    runAction.mockResolvedValue(setupDoc('ready', { ...PLATFORM_DOC.macos }))
    renderDialog(
      setupDoc('unsupported', {
        platform: 'macos',
        session: { kind: 'aqua' },
        driver: { kind: 'upstream', version: '', installed: false, healthy: false },
        problem: { code: 'unsupported_platform', message: 'not offered on macOS', recoverable: false },
        steps: [{ id: 'verify', status: 'failed' }, { id: 'ready', status: 'pending' }],
      }),
    )
    expect(await view()).toBe('unsupported')
    const dialog = screen.getByTestId('cu-setup-dialog')
    expect(within(dialog).getByText('The open-source driver is not offered on macOS.')).toBeInTheDocument()
    // The heading says what to do; it never says Computer Use is unavailable.
    expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Switch to the built-in driver')
    expect(within(dialog).queryByText(/not available here/i)).not.toBeInTheDocument()
    // Said once, in the body: the backend's sentence is not repeated as a notice.
    expect(within(dialog).queryByTestId('cu-setup-problem')).not.toBeInTheDocument()
    // No install step anywhere on a Mac.
    const ids = Array.from(screen.getByTestId('cu-setup-steps').querySelectorAll('li')).map(li => li.getAttribute('data-step'))
    expect(ids).toEqual(['verify', 'ready'])
    fireEvent.click(screen.getByTestId('cu-use-builtin'))
    await waitFor(() => expect(runAction).toHaveBeenCalledWith('use_builtin_driver'))
  })

  it('offers no built-in driver switch on an unsupported Linux desktop', async () => {
    renderDialog(setupDoc('unsupported', { ...PLATFORM_DOC.linux, problem: { code: 'unsupported_session', message: 'x', recoverable: false } }))
    expect(await view()).not.toBe('install')
    expect(screen.queryByTestId('cu-use-builtin')).not.toBeInTheDocument()
  })

  it.each(['macos', 'windows', 'linux'] as const)('never labels the %s driver a preview', async platform => {
    getSetup.mockResolvedValue(setupDoc('ready', PLATFORM_DOC[platform]))
    renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} />)
    const row = await screen.findByTestId('cu-status-driver')
    expect(row.textContent).not.toMatch(/preview/i)
  })

  it('stops polling a moving state at its bound and says so', async () => {
    vi.useFakeTimers()
    renderDialog(setupDoc('validating'))
    await tick()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SETUP_POLL_MS * 3)
    })
    expect(getSetup.mock.calls.length).toBeGreaterThan(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SETUP_POLL_MAX_MS)
    })
    const atBound = getSetup.mock.calls.length
    expect(screen.getByText(/taking longer than expected/i)).toBeInTheDocument()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SETUP_POLL_MAX_MS)
    })
    expect(getSetup.mock.calls.length).toBe(atBound)
  })

  it('bounds the install wait too, then offers to retry', async () => {
    vi.useFakeTimers()
    renderDialog(setupDoc('installing', { driver: { installed: false, healthy: false } }))
    await tick()
    expect(screen.queryByRole('button', { name: /try the install again/i })).not.toBeInTheDocument()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SETUP_INSTALL_POLL_MAX_MS + 100)
    })
    expect(screen.getByText(/taking longer than expected/i)).toBeInTheDocument()
    runAction.mockResolvedValue(setupDoc('installing'))
    fireEvent.click(screen.getByRole('button', { name: /try the install again/i }))
    await tick()
    expect(runAction).toHaveBeenCalledWith('install')
  })

  it('resumes where it was after being closed', async () => {
    getSetup.mockResolvedValue(setupDoc('install_failed'))
    const { rerender } = renderWithProviders(<ComputerUseSetupDialog open onOpenChange={() => {}} config={config()} />)
    expect(await view()).toBe('install_failed')
    rerender(<ComputerUseSetupDialog open={false} onOpenChange={() => {}} config={config()} />)
    await waitFor(() => expect(screen.queryByTestId('cu-setup-dialog')).not.toBeInTheDocument())
    rerender(<ComputerUseSetupDialog open onOpenChange={() => {}} config={config()} />)
    expect(await view()).toBe('install_failed')
    // Reopening re-ran nothing: no install, no reset.
    expect(runAction).not.toHaveBeenCalled()
  })

  // Two ways to close: the `open` prop keeps the observer (an `enabled` change),
  // and the Settings panel unmounts the dialog (a new observer on reopen).
  it.each([
    { how: 'its open prop', unmount: false },
    { how: 'unmounting it, as the Settings panel does', unmount: true },
  ])('re-reads a cached ready document when reopened after closing through $how', async ({ unmount }) => {
    const dialog = (open: boolean) => <ComputerUseSetupDialog open={open} onOpenChange={() => {}} config={config()} />
    getSetup.mockResolvedValue(setupDoc('ready'))
    // The shipped client's staleTime, under which a cached entry never ages.
    const { rerender } = renderWithProviders(dialog(true), { queryDefaults: { staleTime: Infinity } })
    expect(await view()).toBe('ready')
    rerender(unmount ? <></> : dialog(false))
    await waitFor(() => expect(screen.queryByTestId('cu-setup-dialog')).not.toBeInTheDocument())
    // The driver stopped answering after that read.
    getSetup.mockResolvedValue(setupDoc('temporarily_unavailable', { problem: { code: 'crash_loop', message: 'x', recoverable: true } }))
    rerender(dialog(true))
    await waitFor(() => expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'unavailable'))
    expect(screen.getByRole('button', { name: /restart driver/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^done$/i })).not.toBeInTheDocument()
    expect(runAction).not.toHaveBeenCalled()
  })

  it("keeps the reset's document when a status read started before it answers after it", async () => {
    // Fake timers, so `tick` flushes React Query's setTimeout(0) render notify:
    // without it a stale write would sit in the cache, unrendered, and pass.
    vi.useFakeTimers()
    const dialog = (open: boolean) => <ComputerUseSetupDialog open={open} onOpenChange={() => {}} config={config()} />
    const failed = setupDoc('error', { problem: { code: 'verify_failed', message: 'x', recoverable: true } })
    getSetup.mockResolvedValue(failed)
    const { rerender } = renderWithProviders(dialog(true), { queryDefaults: { staleTime: Infinity } })
    await tick()
    expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'error')
    rerender(dialog(false))
    await tick()
    expect(screen.queryByTestId('cu-setup-dialog')).not.toBeInTheDocument()
    // The reopen's read is held until the reset has answered.
    let releaseStale: (doc: ComputerUseSetupDoc) => void = () => {}
    getSetup.mockImplementationOnce(() => new Promise<ComputerUseSetupDoc>(resolve => { releaseStale = resolve }))
    rerender(dialog(true))
    await tick()
    expect(getSetup).toHaveBeenCalledTimes(2)
    expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'error')
    runAction.mockResolvedValue(setupDoc('not_configured', { driver: { installed: false, healthy: false } }))
    fireEvent.click(screen.getByRole('button', { name: /reset setup/i }))
    await tick()
    expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'install')
    await act(async () => {
      releaseStale(failed)
    })
    await tick()
    expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'install')
    expect(runAction).toHaveBeenCalledTimes(1)
    expect(runAction).toHaveBeenCalledWith('reset')
  })

  it('turns the feature on from the intro through the existing config save', async () => {
    saveConfig.mockResolvedValue(config({ enabled: true, sessions_reset: 1 }))
    renderDialog(setupDoc('disabled'))
    await view()
    getSetup.mockResolvedValue(setupDoc('not_configured', { driver: { installed: false, healthy: false } }))
    // What the click costs, before it: open chats restart.
    expect(screen.getByText('Turning it on restarts your open chats. Your messages stay.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Turn on Computer Use' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: /turn on computer use/i }))
    await waitFor(() => expect(saveConfig).toHaveBeenCalledWith({ enabled: true }))
    await waitFor(() => expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'install'))
    expect(runAction).not.toHaveBeenCalled()
  })

  it('says so when the enable saved but the agent spec was not rewritten', async () => {
    saveConfig.mockResolvedValue(config({ enabled: true, agent_spec_rewritten: false } as Partial<ComputerUseConfigData>))
    renderDialog(setupDoc('disabled'))
    await view()
    getSetup.mockResolvedValue(setupDoc('not_configured', { driver: { installed: false, healthy: false } }))
    fireEvent.click(screen.getByRole('button', { name: /turn on computer use/i }))
    const notice = await screen.findByTestId('agent-spec-not-rewritten')
    expect(within(notice).getByRole('button', { name: /ask the agent/i })).toBeInTheDocument()
  })

  it('keeps Turn on Computer Use disabled when policy locks the feature', async () => {
    renderDialog(setupDoc('disabled'), { cfg: config({ locked_by_policy: true }) })
    await view()
    expect(screen.getByRole('button', { name: /turn on computer use/i })).toBeDisabled()
    expect(screen.getByText(/policy on this build/i)).toBeInTheDocument()
  })

  it('Not now closes without changing anything', async () => {
    const { onOpenChange } = renderDialog(setupDoc('disabled'))
    await view()
    fireEvent.click(screen.getByRole('button', { name: /not now/i }))
    expect(onOpenChange).toHaveBeenCalledWith(false)
    expect(saveConfig).not.toHaveBeenCalled()
    expect(runAction).not.toHaveBeenCalled()
  })

  it.each([
    ['not_configured', /install driver/i, 'install'],
    ['install_failed', /try the install again/i, 'install'],
    ['validating', /run check/i, 'verify'],
    ['temporarily_unavailable', /restart driver/i, 'restart_driver'],
    ['error', /reset setup/i, 'reset'],
  ] as const)('%s posts its one action', async (state, name, action) => {
    runAction.mockResolvedValue(setupDoc('ready'))
    renderDialog(setupDoc(state))
    await view()
    fireEvent.click(screen.getByRole('button', { name }))
    await waitFor(() => expect(runAction).toHaveBeenCalledWith(action))
    await waitFor(() => expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'ready'))
  })

  it('shows a failed action as a notice and stays on the step', async () => {
    runAction.mockRejectedValue(new Error('network'))
    renderDialog(setupDoc('not_configured'))
    await view()
    fireEvent.click(screen.getByRole('button', { name: /install driver/i }))
    expect(await screen.findByText('Make sure Kiro Crew is running, then try again.')).toBeInTheDocument()
    expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'install')
  })

  it('names endpoint security software, not a version, when the driver was stopped at launch', async () => {
    renderDialog(setupDoc('install_failed', { blocked: 'signal 9', user_action: 'English only' }))
    expect(await view()).toBe('install_failed')
    expect(screen.getByText('The driver was stopped (signal 9). Ask your IT team to allow it.')).toBeInTheDocument()
    // The way forward without IT is the built-in driver, one click away.
    expect(screen.getByTestId('cu-use-builtin')).toBeInTheDocument()
    expect(screen.queryByText('English only')).not.toBeInTheDocument()
    expect(screen.queryByText(/version/i)).not.toBeInTheDocument()
  })

  it('says the built-in driver is in use when the upstream one was blocked', async () => {
    getSetup.mockResolvedValue(setupDoc('ready', { platform: 'windows', blocked: 'access denied', driver: { kind: 'native' } }))
    renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} part="summary" />)
    const notice = await screen.findByTestId('cu-status-blocked')
    expect(notice).toHaveTextContent('The open-source driver was stopped (access denied). Computer Use uses the built-in driver.')
    expect(notice).toHaveAttribute('role', 'status')
    expect(screen.queryByTestId('cu-open-setup')).not.toBeInTheDocument()
  })

  it('offers Restart driver and Run check with no line explaining them', async () => {
    getSetup.mockResolvedValue(setupDoc('ready', { driver: { kind: 'upstream', installed: true, healthy: true } }))
    renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} part="details" />)
    const restart = await screen.findByRole('button', { name: /restart driver/i })
    const check = screen.getByRole('button', { name: /run check/i })
    // The two buttons share one row, with nothing between or under them.
    expect(restart.parentElement).toBe(check.parentElement)
    expect(restart.parentElement?.children).toHaveLength(2)
  })

  it('shows the setup problem through an error notice in the card, never as a limitation', async () => {
    getSetup.mockResolvedValue(
      setupDoc('error', {
        platform: 'linux',
        problem: { code: 'verify_failed', message: 'no on-screen window was found to read', recoverable: true },
        user_action: 'Fix the reason above, then check again.',
        limitations: ['Key presses in the background need /dev/uinput.'],
      }),
    )
    renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} />)
    const notice = await screen.findByTestId('cu-status-problem')
    expect(within(notice).getByRole('alert')).toHaveTextContent(/^no on-screen window was found to read/i)
    // The backend's English next step is for the CLI and the agent; Continue setup is the card's.
    expect(screen.queryByText(/Fix the reason above/)).not.toBeInTheDocument()
    // The standing limit is listed in the folded diagnostics, and the failure is not.
    const limits = screen.getByTestId('cu-status-limitations')
    expect(limits.closest('details')).toBe(screen.getByTestId('cu-status-diagnostics'))
    expect(within(limits).getByText(/background need \/dev\/uinput/i)).toBeInTheDocument()
    expect(within(limits).queryByText(/no on-screen window/i)).not.toBeInTheDocument()
  })

  it("shows no line of the backend's next step on the card", async () => {
    getSetup.mockResolvedValue(
      setupDoc('not_configured', {
        driver: { installed: false },
        user_action: 'Install the open-source driver (downloaded from its official release).',
        steps: [{ id: 'install', status: 'current' }],
      }),
    )
    renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} part="summary" />)
    expect(await screen.findByTestId('cu-open-setup')).toHaveTextContent('Continue setup')
    expect(screen.queryByText(/open-source driver/)).not.toBeInTheDocument()
  })

  it('shows the problem in the dialog once, as an error notice', async () => {
    renderDialog(
      setupDoc('unsupported', {
        platform: 'linux',
        session: { kind: 'wayland' },
        problem: { code: 'unsupported_session', message: 'this Wayland session has no X server', recoverable: false },
        user_action: 'this Wayland session has no X server',
      }),
    )
    await view()
    const notice = screen.getByTestId('cu-setup-problem')
    expect(within(notice).getByRole('alert')).toHaveTextContent('this Wayland session has no X server')
    expect(screen.getAllByText('this Wayland session has no X server')).toHaveLength(1)
    expect(screen.queryByTestId('cu-setup-user-action')).not.toBeInTheDocument()
  })

  it.each([
    ['The download was blocked before it finished.', 'The download was blocked before it finished.'],
    // A driver or OS reason with no stop gets one, so two sentences never run together.
    ['download failed: HTTP 403', 'download failed: HTTP 403.'],
  ])('merges the install failure reason %j and the hosts to allow into one notice', async (reason, shown) => {
    renderDialog(
      setupDoc('install_failed', {
        problem: { code: 'install_failed', message: reason, recoverable: true },
        user_action: 'Try the install again.',
      }),
    )
    expect(await view()).toBe('install_failed')
    const alerts = screen.getAllByRole('alert')
    expect(alerts).toHaveLength(1)
    // The Try the install again button says the next step; the notice does not repeat it.
    expect(alerts[0]).toHaveTextContent(`${shown} If your network blocks GitHub, allow github.com and objects.githubusercontent.com.`)
    expect(alerts[0]).not.toHaveTextContent('Try the install again')
    expect(screen.getByRole('button', { name: 'Try the install again' })).toBeInTheDocument()
  })

  it.each([
    ['verify_failed', 'no on-screen window was found to read', 'Fix the reason above, then check again.'],
    ['driver_check_failed', 'the driver did not answer its health check', 'Reset setup, then install the driver again; your permissions stay.'],
  ])("shows a %s error's reason without the backend's next step", async (code, reason, next) => {
    renderDialog(setupDoc('error', { platform: 'linux', problem: { code, message: reason, recoverable: true }, user_action: next }))
    expect(await view()).toBe('error')
    expect(screen.getByRole('alert')).toHaveTextContent(reason)
    expect(screen.getByTestId('cu-setup-dialog')).not.toHaveTextContent(next)
  })

  it.each([
    ['install', setupDoc('not_configured', { driver: { installed: false }, user_action: 'Install the open-source driver (downloaded from its official release).' })],
    [
      'verify',
      setupDoc('not_configured', {
        user_action: 'Run the desktop check.',
        steps: [{ id: 'install', status: 'done' }, { id: 'session', status: 'done' }, { id: 'verify', status: 'current' }, { id: 'ready', status: 'pending' }],
      }),
    ],
  ] as const)("shows the %s view as its heading and button, with no line of the backend's next step", async (expected, doc) => {
    renderDialog(doc)
    expect(await view()).toBe(expected)
    expect(screen.queryByText(doc.user_action)).not.toBeInTheDocument()
    const section = screen.getByRole('heading', { level: 3 }).parentElement as HTMLElement
    // The section holds the heading alone: no body, no notice, no desktop facts.
    expect(section.children).toHaveLength(1)
  })

  it('offers the built-in driver when the upstream one was blocked at launch', async () => {
    runAction.mockResolvedValue(setupDoc('ready', { driver: { kind: 'native' } }))
    renderDialog(setupDoc('install_failed', { blocked: 'signal 9', problem: { code: 'install_blocked', message: 'x', recoverable: true } }))
    expect(await view()).toBe('install_failed')
    fireEvent.click(screen.getByTestId('cu-use-builtin'))
    await waitFor(() => expect(runAction).toHaveBeenCalledWith('use_builtin_driver'))
  })

  it('offers the built-in driver on Linux too, where it is the default', async () => {
    runAction.mockResolvedValue(setupDoc('ready', { platform: 'linux', driver: { kind: 'native' } }))
    renderDialog(
      setupDoc('temporarily_unavailable', {
        platform: 'linux',
        blocked: 'signal 9',
        problem: { code: 'launch_blocked', message: 'x', recoverable: true },
      }),
    )
    expect(await view()).toBe('unavailable')
    expect(screen.getByText('The driver was stopped (signal 9). Ask your IT team to allow it.')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('cu-use-builtin'))
    await waitFor(() => expect(runAction).toHaveBeenCalledWith('use_builtin_driver'))
  })

  it('names a blocked launch in the heading', async () => {
    renderDialog(setupDoc('temporarily_unavailable', { blocked: 'signal 9', problem: { code: 'launch_blocked', message: 'x', recoverable: true } }))
    expect(await view()).toBe('unavailable')
    expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Allow the open-source driver')
  })

  it('asks for a driver restart when nothing blocked the driver', async () => {
    renderDialog(setupDoc('temporarily_unavailable', { problem: { code: 'crash_loop', message: 'x', recoverable: true } }))
    expect(await view()).toBe('unavailable')
    expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Restart the driver')
  })

  it('keeps the blocked-driver view to two actions: retry, and the built-in driver', async () => {
    renderDialog(setupDoc('temporarily_unavailable', { blocked: 'signal 9', problem: { code: 'launch_blocked', message: 'x', recoverable: true } }))
    expect(await view()).toBe('unavailable')
    const footer = screen.getByTestId('cu-use-builtin').parentElement as HTMLElement
    expect(within(footer).getAllByRole('button')).toHaveLength(2)
    expect(within(footer).queryByRole('button', { name: /check again/i })).not.toBeInTheDocument()
  })

  it.each(['verify_failed', 'verify_waiting'])('reruns the desktop check from Run check after a %s check', async code => {
    runAction.mockResolvedValue(setupDoc('ready'))
    renderDialog(setupDoc('error', { problem: { code, message: 'no on-screen window', recoverable: true } }))
    expect(await view()).toBe('error')
    // One name for the one action: the button runs the check, so it is Run check.
    expect(screen.queryByRole('button', { name: /check again/i })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /run check/i }))
    await waitFor(() => expect(runAction).toHaveBeenCalledWith('verify'))
  })

  it('re-reads the document from Check again, posting nothing, when no check failed', async () => {
    renderDialog(setupDoc('temporarily_unavailable', { platform: 'windows', session: { kind: 'session0' } }))
    expect(await view()).toBe('session0')
    const reads = getSetup.mock.calls.length
    getSetup.mockResolvedValue(setupDoc('ready'))
    fireEvent.click(screen.getByRole('button', { name: /check again/i }))
    await waitFor(() => expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'ready'))
    expect(getSetup.mock.calls.length).toBeGreaterThan(reads)
    expect(runAction).not.toHaveBeenCalled()
  })

  it('shows Check again busy only for the read its own click started', async () => {
    const doc = setupDoc('temporarily_unavailable', { platform: 'windows', session: { kind: 'session0' } })
    const { queryClient } = renderDialog(doc)
    expect(await view()).toBe('session0')
    const answers: Array<(d: ComputerUseSetupDoc) => void> = []
    const held = () => new Promise<ComputerUseSetupDoc>(resolve => answers.push(resolve))
    // One for each read below, so no held answer outlives this test.
    getSetup.mockImplementationOnce(held).mockImplementationOnce(held)
    const button = screen.getByRole('button', { name: /check again/i })
    // A read some other observer started (a focus, the card) is not the button's.
    act(() => void queryClient.invalidateQueries({ queryKey: ['computer-use-setup'] }))
    await waitFor(() => expect(answers).toHaveLength(1))
    await act(async () => {})
    expect(button).not.toHaveAttribute('aria-busy')
    await act(async () => answers[0](doc))
    fireEvent.click(button)
    await waitFor(() => expect(answers).toHaveLength(2))
    expect(button).toHaveAttribute('aria-busy', 'true')
    await act(async () => answers[1](doc))
    await waitFor(() => expect(button).not.toHaveAttribute('aria-busy'))
  })

  it('offers Run check in the card after a failed desktop check', async () => {
    getSetup.mockResolvedValue(setupDoc('error', { platform: 'linux', problem: { code: 'verify_failed', message: 'x', recoverable: true } }))
    renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} part="details" />)
    expect(await screen.findByRole('button', { name: /run check/i })).toBeInTheDocument()
  })

  it('shows the install as one status line, with nothing to click while it runs', async () => {
    renderDialog(setupDoc('installing', { driver: { installed: false } }))
    expect(await view()).toBe('installing')
    expect(screen.getByRole('status')).toHaveTextContent('Downloading and checking the driver…')
    expect(screen.queryByRole('button', { name: /try the install again|check again/i })).not.toBeInTheDocument()
  })

  it('shows a failed Restart driver under More, where the button is', async () => {
    getSetup.mockResolvedValue(setupDoc('ready', { driver: { kind: 'upstream', installed: true, healthy: true } }))
    runAction.mockRejectedValue(new Error('network'))
    renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} part="details" />)
    fireEvent.click(await screen.findByRole('button', { name: /restart driver/i }))
    expect(await screen.findByText('Make sure Kiro Crew is running, then try again.')).toBeInTheDocument()
  })

  it('renders a failed status read with Check again, never a spinner', async () => {
    getSetup.mockRejectedValue(new Error('down'))
    renderWithProviders(<ComputerUseSetupDialog open onOpenChange={() => {}} config={config()} />)
    await waitFor(() => expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'load_error'))
    getSetup.mockResolvedValue(setupDoc('ready'))
    fireEvent.click(screen.getByRole('button', { name: /check again/i }))
    await waitFor(() => expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'ready'))
    expect(runAction).not.toHaveBeenCalled()
  })

  // The backend's own Windows reasons (windows_desktop.SESSION0_REASON and UNREADABLE_REASON).
  const SESSION0_REASON =
    'Kiro Crew is running in Windows Session 0, which has no desktop; start it from a signed-in desktop session (not as a service or over SSH)'
  const UNREADABLE_REASON =
    'Kiro Crew could not read which Windows session it runs in, so it cannot tell whether a desktop is there; start it from a signed-in desktop session'

  it('asks to start from the Windows desktop on Session 0, naming the session once, without the server sentence', async () => {
    renderDialog(
      setupDoc('temporarily_unavailable', {
        platform: 'windows',
        session: { kind: 'session0', detail: 'Windows Session 0 (a service or a remote shell)' },
        problem: { code: 'no_desktop_session', message: SESSION0_REASON, recoverable: true },
        user_action: SESSION0_REASON,
      }),
    )
    expect(await view()).toBe('session0')
    expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Start Kiro Crew from your Windows desktop')
    expect(screen.getByTestId('cu-setup-desktop').textContent).toBe('Desktop: Background service (Session 0)')
    expect(screen.queryByTestId('cu-setup-problem')).not.toBeInTheDocument()
    expect(screen.queryByText(/signed-in desktop session/)).not.toBeInTheDocument()
    expect(screen.queryByText(/a service or a remote shell/)).not.toBeInTheDocument()
  })

  it('asks a Windows user with no desktop to sign in, in its own words instead of the server sentence', async () => {
    renderDialog(
      setupDoc('temporarily_unavailable', {
        platform: 'windows',
        session: { kind: 'none', detail: 'Windows session id could not be read' },
        problem: { code: 'no_desktop_session', message: UNREADABLE_REASON, recoverable: true },
        user_action: UNREADABLE_REASON,
      }),
    )
    expect(await view()).toBe('no_desktop')
    expect(screen.getByTestId('cu-no-desktop-body')).toHaveTextContent('Sign in to Windows and start Kiro Crew there.')
    expect(screen.queryByTestId('cu-setup-problem')).not.toBeInTheDocument()
    expect(screen.queryByText(/could not read which Windows session/)).not.toBeInTheDocument()
    expect(screen.queryByTestId('cu-setup-desktop')).not.toBeInTheDocument()
  })

  it('asks to start from the desktop session when Linux has none', async () => {
    renderDialog(setupDoc('temporarily_unavailable', { platform: 'linux', session: { kind: 'none' } }))
    expect(await view()).toBe('no_desktop')
    expect(screen.getByTestId('cu-no-desktop-body')).toHaveTextContent('Start Kiro Crew from inside your desktop session.')
    // Starting from a desktop session is the fix, not restarting the driver.
    expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('No desktop session found')
    expect(screen.queryByRole('button', { name: /restart driver/i })).not.toBeInTheDocument()
  })

  it('asks an open-source driver user on Linux to start from the desktop in its own words, not the server sentence', async () => {
    // The open-source driver's one no-desktop reason (driver_runtime/session.py) names no cause.
    const generic = 'start Kiro Crew from inside a desktop session to use computer use'
    renderDialog(
      setupDoc('temporarily_unavailable', {
        platform: 'linux',
        session: { kind: 'none', detail: 'no graphical session (neither DISPLAY nor WAYLAND_DISPLAY is set)' },
        problem: { code: 'no_desktop_session', message: generic, recoverable: true },
        user_action: generic,
      }),
    )
    expect(await view()).toBe('no_desktop')
    expect(screen.getByTestId('cu-no-desktop-body')).toHaveTextContent('Start Kiro Crew from inside your desktop session.')
    expect(screen.queryByTestId('cu-setup-problem')).not.toBeInTheDocument()
    expect(screen.queryByText(generic)).not.toBeInTheDocument()
  })

  it("shows the built-in Linux driver's cause alone, not the generic line over it", async () => {
    // linux_session.R_NO_DISPLAY: the built-in driver names what is missing.
    const cause = 'no X11 display was found: DISPLAY is not set. Start Kiro Crew from inside your graphical session, so it sees DISPLAY.'
    renderDialog(
      setupDoc('temporarily_unavailable', {
        platform: 'linux',
        driver: { kind: 'native', version: '', healthy: false },
        session: { kind: 'none' },
        problem: { code: 'no_desktop_session', message: cause, recoverable: true },
        user_action: cause,
      }),
    )
    expect(await view()).toBe('no_desktop')
    expect(screen.getByTestId('cu-setup-problem')).toHaveTextContent(cause)
    expect(screen.queryByText('Start Kiro Crew from inside your desktop session.')).not.toBeInTheDocument()
    expect(screen.getAllByText(cause, { exact: false })).toHaveLength(1)
  })

  describe('a Mac with no desktop session it can use', () => {
    const SERVER_SENTENCE = "sign in at the Mac's login window, then start Kiro Crew there"
    const macNoDesktop = (cause: ComputerUseSetupDoc['session']['cause']) =>
      setupDoc('temporarily_unavailable', {
        platform: 'macos',
        driver: { kind: 'native', version: '' },
        session: { kind: 'none', cause },
        problem: { code: 'no_desktop_session', message: SERVER_SENTENCE, recoverable: true },
      })

    it.each([
      ['nobody_signed_in', 'Sign in at this Mac, then start Kiro Crew there.'],
      ['other_user_at_console', 'Switch back to your user at this Mac.'],
      ['outside_window_server', 'Start Kiro Crew from Terminal at this Mac, not over SSH.'],
    ] as const)('says what to do (%s) in its own words, not the server sentence', async (cause, words) => {
      renderDialog(macNoDesktop(cause))
      expect(await view()).toBe('no_desktop')
      expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('No desktop session found')
      expect(screen.getByTestId('cu-no-desktop-body')).toHaveTextContent(words)
      expect(screen.queryByTestId('cu-setup-problem')).not.toBeInTheDocument()
      expect(screen.queryByText(SERVER_SENTENCE)).not.toBeInTheDocument()
      // A session, not a driver restart: Restart driver does nothing for the built-in driver.
      expect(screen.getByRole('button', { name: /check again/i })).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /restart driver/i })).not.toBeInTheDocument()
      // The other bodies name another OS.
      expect(screen.queryByText('Start Kiro Crew from inside your desktop session.')).not.toBeInTheDocument()
      expect(screen.queryByText('Sign in to Windows and start Kiro Crew there.')).not.toBeInTheDocument()
    })

    it('falls back to the server sentence when the document names no cause', async () => {
      renderDialog(macNoDesktop(''))
      expect(await view()).toBe('no_desktop')
      expect(screen.queryByTestId('cu-no-desktop-body')).not.toBeInTheDocument()
      expect(screen.getByTestId('cu-setup-problem')).toHaveTextContent("sign in at the Mac's login window")
    })
  })

  describe('on the built-in Windows driver, which runs no desktop check yet', () => {
    const NATIVE_DOC = (platform: 'macos' | 'windows') => ({ ...PLATFORM_DOC[platform], driver: { kind: 'native' as const, version: '', healthy: false } })
    const railOf = () =>
      Array.from(screen.getByTestId('cu-setup-steps').querySelectorAll('li')).map(li => [li.getAttribute('data-step'), li.getAttribute('data-status')])

    it('says Ready with no Verify step and no check to run', async () => {
      renderDialog(
        setupDoc('ready', {
          ...NATIVE_DOC('windows'),
          steps: [{ id: 'verify', status: 'not_applicable' }, { id: 'ready', status: 'done' }],
        }),
      )
      expect(await view()).toBe('ready')
      expect(railOf()).toEqual([['ready', 'done']])
      const dialog = screen.getByTestId('cu-setup-dialog')
      expect(within(dialog).queryByText('Verify')).not.toBeInTheDocument()
      expect(within(dialog).queryByRole('button', { name: /run check/i })).not.toBeInTheDocument()
    })

    it('marks a built-in driver failure on the Ready step', async () => {
      renderDialog(
        setupDoc('temporarily_unavailable', {
          ...NATIVE_DOC('macos'),
          session: { kind: 'none' },
          problem: { code: 'no_desktop_session', message: "sign in at the Mac's login window", recoverable: true },
          steps: [{ id: 'verify', status: 'pending' }, { id: 'ready', status: 'failed' }],
        }),
      )
      expect(await view()).toBe('no_desktop')
      expect(railOf()).toEqual([['verify', 'pending'], ['ready', 'failed']])
      // Check again re-reads the document: a missing desktop is no failed check.
      fireEvent.click(screen.getByRole('button', { name: /check again/i }))
      await waitFor(() => expect(getSetup.mock.calls.length).toBeGreaterThan(1))
      expect(runAction).not.toHaveBeenCalled()
    })

    it('offers neither Run check nor Restart driver on the card', async () => {
      getSetup.mockResolvedValue(
        setupDoc('ready', {
          ...NATIVE_DOC('windows'),
          steps: [{ id: 'verify', status: 'not_applicable' }, { id: 'ready', status: 'done' }],
        }),
      )
      renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} part="details" />)
      expect(await screen.findByTestId('cu-status-diagnostics')).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /run check/i })).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /restart driver/i })).not.toBeInTheDocument()
    })
  })

  describe('on the built-in macOS driver, which runs a desktop check', () => {
    const MAC_NATIVE = { ...PLATFORM_DOC.macos, driver: { kind: 'native' as const, version: '', healthy: false } }
    const VERIFY_FAILED = { code: 'verify_failed' as const, message: "the capture of 'TextEdit' brought no image: the capture failed", recoverable: true }

    it('asks to stay at the Mac for the questions macOS may ask, and runs the check', async () => {
      runAction.mockResolvedValue(setupDoc('ready', { ...MAC_NATIVE, steps: [{ id: 'verify', status: 'done' }, { id: 'ready', status: 'done' }] }))
      renderDialog(
        setupDoc('not_configured', {
          ...MAC_NATIVE,
          steps: [{ id: 'verify', status: 'current' }, { id: 'ready', status: 'pending' }],
        }),
      )
      expect(await view()).toBe('verify')
      expect(screen.getByTestId('cu-verify-allow-macos')).toHaveTextContent('Stay at this Mac and choose Allow if macOS asks.')
      fireEvent.click(screen.getByRole('button', { name: /run check/i }))
      await waitFor(() => expect(runAction).toHaveBeenCalledWith('verify'))
      await waitFor(() => expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'ready'))
    })

    it('reads a failed Mac check as one plain step, keeps its reason off the notice, and checks again for real', async () => {
      renderDialog(
        setupDoc('error', {
          ...MAC_NATIVE,
          problem: VERIFY_FAILED,
          steps: [{ id: 'verify', status: 'failed' }, { id: 'ready', status: 'pending' }],
        }),
      )
      expect(await view()).toBe('error')
      // The notice is the step to take; the check's own reason stays in the card's Diagnostics.
      const notice = screen.getByRole('alert')
      expect(notice).toHaveAttribute('data-testid', 'cu-verify-failed-macos')
      expect(notice).toHaveTextContent('Open a window in another app for the check to read, then run the check.')
      expect(notice).not.toHaveTextContent(/brought no image/)
      expect(screen.queryByTestId('cu-reset')).not.toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: /run check/i }))
      await waitFor(() => expect(runAction).toHaveBeenCalledWith('verify'))
    })

    it('says to answer macOS for a check that had not ended, whatever the grants read, and runs it again', async () => {
      const waiting = setupDoc('error', {
        ...MAC_NATIVE,
        problem: { code: 'verify_waiting', message: 'the check did not finish within 20 seconds', recoverable: true },
        steps: [{ id: 'verify', status: 'failed' }, { id: 'ready', status: 'pending' }],
      })
      // Screen Recording reads missing while macOS still shows its question about it.
      renderDialog(waiting, { cfg: config({ enabled: true, permissions: grants({ screen_recording: 'missing' }) }) })
      expect(await view()).toBe('error')
      const notice = screen.getByRole('alert')
      expect(notice).toHaveAttribute('data-testid', 'cu-verify-waiting-macos')
      expect(notice).toHaveTextContent('Answer the question macOS shows, then run the check.')
      expect(notice).not.toHaveTextContent(/Accessibility|Screen Recording|did not finish/)
      expect(within(screen.getByTestId('cu-setup-actions')).getAllByRole('button').map(b => b.textContent)).toEqual(['Run check'])
      fireEvent.click(screen.getByRole('button', { name: /run check/i }))
      await waitFor(() => expect(runAction).toHaveBeenCalledWith('verify'))
    })

    it.each([
      ['another problem on a Mac', { ...MAC_NATIVE, problem: { code: 'action_failed' as const, message: 'verify failed: x', recoverable: true } }],
      ['a failed check on Linux', { ...PLATFORM_DOC.linux, driver: { kind: 'native' as const, version: '', healthy: false }, problem: VERIFY_FAILED }],
    ])('says nothing about a macOS question for %s', async (_label, overrides) => {
      renderDialog(setupDoc('error', overrides))
      expect(await view()).toBe('error')
      expect(screen.queryByTestId('cu-verify-failed-macos')).not.toBeInTheDocument()
    })

    it.each([
      ['ready', null],
      ['error', VERIFY_FAILED],
    ] as const)('offers Run check on the card when %s', async (state, problem) => {
      getSetup.mockResolvedValue(setupDoc(state, { ...MAC_NATIVE, problem }))
      renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} part="details" />)
      fireEvent.click(await screen.findByRole('button', { name: /run check/i }))
      await waitFor(() => expect(runAction).toHaveBeenCalledWith('verify'))
      expect(screen.queryByRole('button', { name: /restart driver/i })).not.toBeInTheDocument()
    })
  })

  describe('on the built-in macOS driver, the permission steps', () => {
    const MAC_NATIVE = { ...PLATFORM_DOC.macos, driver: { kind: 'native' as const, version: '', healthy: false } }
    const AT_CHECK = setupDoc('not_configured', {
      ...MAC_NATIVE,
      user_action: 'Run the desktop check.',
      steps: [{ id: 'verify', status: 'current' }, { id: 'ready', status: 'pending' }],
    })
    const TERMINAL = { kind: 'terminal' as const, name: 'Terminal' }
    type Win = {
      computerUseGrantAPI?: { ask: (grant: string) => Promise<unknown> }
      gatewayRestartAPI?: { available: () => Promise<unknown>; restart: () => Promise<unknown> }
    }
    const win = window as unknown as Win
    /** The labels of the dialog's action group, in order. */
    const actionLabels = () => within(screen.getByTestId('cu-setup-actions')).getAllByRole('button').map(b => b.textContent)
    /** The heading's InfoTip text, or null when the step has none. */
    const hintText = () => screen.queryByTestId('cu-setup-hint')?.querySelector('button')?.getAttribute('title') ?? null
    const HOLDER_HINT = 'macOS gives this permission to the app that started Kiro Crew.'
    const HOLDER_HINT_UNKNOWN = 'macOS gives this permission to the app that started Kiro Crew, such as Terminal or the desktop app.'
    let openSpy: ReturnType<typeof vi.spyOn>
    beforeEach(() => {
      openSpy = vi.spyOn(window, 'open').mockReturnValue(null)
    })
    afterEach(() => {
      openSpy.mockRestore()
      delete win.computerUseGrantAPI
      delete win.gatewayRestartAPI
    })
    const cfgWith = (accessibility: 'granted' | 'missing', screen_recording: 'granted' | 'missing') =>
      config({ enabled: true, permissions: { accessibility, screen_recording, responsible: TERMINAL } })
    /** The desktop app's ask, on a gateway that app started unless `started` is false. */
    const withAsk = (ask: (grant: string) => Promise<unknown>, started = true) => {
      win.computerUseGrantAPI = { ask }
      win.gatewayRestartAPI = { available: vi.fn(async () => started), restart: async () => 'unavailable' }
    }

    it('asks for Accessibility first, names the app that holds it, and opens its pane from the one primary', async () => {
      renderDialog(AT_CHECK, { cfg: cfgWith('missing', 'missing') })
      expect(await view()).toBe('permission')
      // The heading names the app, so no holder line repeats it.
      expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Turn on Accessibility for Terminal')
      expect(screen.queryByTestId('cu-status-responsible')).not.toBeInTheDocument()
      // Why that app, once, beside the heading.
      expect(hintText()).toBe(HOLDER_HINT)
      // The server's English next step is not shown over the heading.
      expect(screen.queryByTestId('cu-setup-user-action')).not.toBeInTheDocument()
      // With no desktop app bridge, the pane button is the primary and there is no ask.
      expect(screen.queryByTestId('cu-permission-ask-accessibility')).not.toBeInTheDocument()
      const open = screen.getByTestId('cu-permission-open-accessibility')
      expect(open.textContent).toBe('Open System Settings')
      expect(open).toHaveClass('busy-cue-primary')
      // A grant can read missing and still work, so the check stays one click away.
      expect(actionLabels()).toEqual(['Run check', 'Open System Settings'])
      expect(screen.getByTestId('cu-permission-run-check')).not.toHaveClass('busy-cue-primary')
      fireEvent.click(open)
      expect(openSpy).toHaveBeenCalledWith(PANE_URL.accessibility, '_blank', 'noopener,noreferrer')
      expect(runAction).not.toHaveBeenCalled()
    })

    it('runs the check from a grant step, shows the check while it runs, and a pass wins over a missing reading', async () => {
      const passed = setupDoc('ready', { ...MAC_NATIVE, steps: [{ id: 'verify', status: 'done' }, { id: 'ready', status: 'done' }] })
      let answer: (doc: ComputerUseSetupDoc) => void = () => {}
      runAction.mockImplementation(() => new Promise<ComputerUseSetupDoc>(resolve => (answer = resolve)))
      // The probe keeps reading both grants missing.
      getConfig.mockResolvedValue(cfgWith('missing', 'missing'))
      renderDialog(AT_CHECK, { cfg: cfgWith('missing', 'missing') })
      expect(await view()).toBe('permission')
      fireEvent.click(screen.getByTestId('cu-permission-run-check'))
      await waitFor(() => expect(runAction).toHaveBeenCalledWith('verify'))
      // The check's own view while it runs, with its Allow line: macOS may ask now.
      await waitFor(() => expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'verify'))
      expect(screen.getByTestId('cu-verify-allow-macos')).toBeInTheDocument()
      expect(getConfig).toHaveBeenCalled()
      getSetup.mockResolvedValue(passed)
      await act(async () => answer(passed))
      await waitFor(() => expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'ready'))
      expect(screen.queryByTestId('cu-permission-open-accessibility')).not.toBeInTheDocument()
    })

    it('makes the desktop app ask the primary, keeps the pane beside it, and shows the answer', async () => {
      const ask = vi.fn(async () => 'asked')
      withAsk(ask)
      renderDialog(AT_CHECK, { cfg: cfgWith('missing', 'granted') })
      expect(await view()).toBe('permission')
      const askBtn = await screen.findByTestId('cu-permission-ask-accessibility')
      expect(askBtn.textContent).toBe('Ask macOS for Accessibility')
      expect(askBtn).toHaveClass('busy-cue-primary')
      expect(screen.getByTestId('cu-permission-open-accessibility')).not.toHaveClass('busy-cue-primary')
      // Two buttons: the ask runs no check, and no third button runs one.
      expect(actionLabels()).toEqual(['Open System Settings', 'Ask macOS for Accessibility'])
      expect(screen.queryByTestId('cu-permission-run-check')).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /run check/i })).not.toBeInTheDocument()
      // Nothing asks before the click.
      expect(ask).not.toHaveBeenCalled()
      fireEvent.click(askBtn)
      expect(ask).toHaveBeenCalledWith('accessibility')
      const line = await screen.findByTestId('cu-permission-grant-answer')
      expect(line).toHaveAttribute('data-answer', 'asked')
      expect(line).toHaveAttribute('role', 'status')
      expect(line).toHaveTextContent('macOS is asking now.')
    })

    it("names the dialog's own button when the click did not reach the app, and keeps the ask", async () => {
      withAsk(vi.fn(async () => 'no_click'))
      renderDialog(AT_CHECK, { cfg: cfgWith('missing', 'granted') })
      expect(await view()).toBe('permission')
      fireEvent.click(await screen.findByTestId('cu-permission-ask-accessibility'))
      const line = await screen.findByTestId('cu-permission-grant-answer')
      expect(within(line).getByRole('alert')).toHaveTextContent('Click Ask macOS for Accessibility again.')
      // The app saw no click, so another one can still ask.
      expect(actionLabels()).toEqual(['Open System Settings', 'Ask macOS for Accessibility'])
      expect(screen.getByTestId('cu-permission-ask-accessibility')).toHaveClass('busy-cue-primary')
    })

    it.each(['asked', 'already_granted', 'already_asked', 'not_owner', 'unsupported'])(
      'offers no ask once the app answered %s, and makes the pane the one primary',
      async answer => {
        withAsk(vi.fn(async () => answer))
        renderDialog(AT_CHECK, { cfg: cfgWith('missing', 'granted') })
        expect(await view()).toBe('permission')
        fireEvent.click(await screen.findByTestId('cu-permission-ask-accessibility'))
        expect(await screen.findByTestId('cu-permission-grant-answer')).toHaveAttribute('data-answer', answer)
        // No later click can have macOS ask, so System Settings is the way on.
        expect(screen.queryByTestId('cu-permission-ask-accessibility')).not.toBeInTheDocument()
        expect(actionLabels()).toEqual(['Run check', 'Open System Settings'])
        expect(screen.getByTestId('cu-permission-open-accessibility')).toHaveClass('busy-cue-primary')
        expect(screen.getAllByTestId('cu-permission-run-check')).toHaveLength(1)
      },
    )

    it.each([
      ['asked', 'macOS is asking now.', false],
      ['already_granted', 'Already allowed.', false],
      ['already_asked', 'Already asked. Turn it on in System Settings.', false],
      // The config's reading names the app macOS holds responsible.
      ['not_owner', 'Click Open System Settings, then turn it on for Terminal.', true],
      ['no_click', 'Click Ask macOS for Accessibility again.', true],
      ['unsupported', 'The desktop app cannot ask macOS. Click Open System Settings.', true],
    ])('shows the answer %s through ErrorNotice only when the ask failed', async (answer, text, failed) => {
      withAsk(vi.fn(async () => answer))
      renderDialog(AT_CHECK, { cfg: cfgWith('missing', 'granted') })
      expect(await view()).toBe('permission')
      fireEvent.click(await screen.findByTestId('cu-permission-ask-accessibility'))
      const line = await screen.findByTestId('cu-permission-grant-answer')
      expect(line).toHaveTextContent(text)
      if (failed) {
        // The dialog holds no draft, so the notice hands the failure to the agent.
        expect(line).not.toHaveAttribute('role')
        expect(within(line).getByRole('alert')).toHaveTextContent(text)
        // In the neutral link colour, so the hand-off does not read as part of the error.
        expect(within(line).getByRole('button', { name: /ask the agent/i }).parentElement).toHaveClass('text-minor-link')
      } else {
        expect(line).toHaveAttribute('role', 'status')
        expect(within(line).queryByRole('alert')).not.toBeInTheDocument()
        expect(within(line).queryByRole('button', { name: /ask the agent/i })).not.toBeInTheDocument()
      }
    })

    it('offers no ask on a gateway the desktop app did not start, and makes the pane the one primary', async () => {
      // A gateway started from a terminal, which the app adopted: a click would answer not_owner.
      const ask = vi.fn(async () => 'not_owner')
      withAsk(ask, false)
      const { queryClient } = renderDialog(AT_CHECK, { cfg: cfgWith('missing', 'granted') })
      expect(await view()).toBe('permission')
      expect(screen.queryByTestId('cu-permission-ask-accessibility')).not.toBeInTheDocument()
      await waitFor(() => expect(win.gatewayRestartAPI?.available).toHaveBeenCalled())
      await waitFor(() => expect(queryClient.getQueryState(['computer-use-grant-askable'])?.status).toBe('success'))
      expect(screen.queryByTestId('cu-permission-ask-accessibility')).not.toBeInTheDocument()
      expect(actionLabels()).toEqual(['Run check', 'Open System Settings'])
      expect(screen.getByTestId('cu-permission-open-accessibility')).toHaveClass('busy-cue-primary')
      // Nothing was asked, so nothing failed.
      expect(screen.queryByTestId('cu-permission-grant-answer')).not.toBeInTheDocument()
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      expect(ask).not.toHaveBeenCalled()
    })

    it('walks Accessibility, then Screen Recording, then the restart, as the re-read grants turn on', async () => {
      vi.useFakeTimers()
      getConfig.mockResolvedValueOnce(cfgWith('granted', 'missing')).mockResolvedValue(cfgWith('granted', 'granted'))
      runAction.mockResolvedValue(setupDoc('validating', { ...MAC_NATIVE, steps: [{ id: 'verify', status: 'current' }] }))
      const { onOpenChange } = renderDialog(AT_CHECK, { cfg: cfgWith('missing', 'missing') })
      await tick()
      expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Turn on Accessibility for Terminal')
      expect(getConfig).not.toHaveBeenCalled()
      await tick(GRANT_POLL_MS)
      await tick()
      expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Turn on Screen Recording for Terminal')
      expect(screen.getByTestId('cu-permission-open-screen_recording').textContent).toBe('Open System Settings')
      expect(screen.queryByTestId('cu-permission-open-accessibility')).not.toBeInTheDocument()
      expect(actionLabels()).toEqual(['Run check', 'Open System Settings'])
      await tick(GRANT_POLL_MS)
      await tick()
      expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Quit and reopen Terminal')
      // A new heading for each step, for a keyboard or screen-reader user.
      expect(document.activeElement?.id).toBe('cu-setup-view-title')
      // Only the person can restart a terminal: nothing more to wait for, and no
      // check, which would run before the restart. Close is the one button.
      const calls = getConfig.mock.calls.length
      await tick(GRANT_POLL_MS * 3)
      expect(getConfig.mock.calls.length).toBe(calls)
      expect(actionLabels()).toEqual(['Close'])
      expect(screen.getByTestId('cu-permission-close')).toHaveClass('busy-cue-primary')
      expect(screen.getByTestId('cu-permission-restart-cost').textContent).toBe('Your open chats restart. Your messages stay.')
      expect(screen.queryByRole('button', { name: /run check/i })).not.toBeInTheDocument()
      expect(screen.queryByTestId('cu-permission-open-screen_recording')).not.toBeInTheDocument()
      fireEvent.click(screen.getByTestId('cu-permission-close'))
      await tick()
      expect(onOpenChange).toHaveBeenCalledWith(false)
      expect(getConfig.mock.calls.length).toBe(calls)
      expect(runAction).not.toHaveBeenCalled()
    })

    describe('the restart step once Kiro Crew starts again', () => {
      /** A status push from the gateway that started at `start_time`. */
      const startedAt = (start_time: number) =>
        sseStatus({ uptime: '1m', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0, start_time } as never)
      const viewNow = () => screen.getByTestId('cu-setup-dialog').getAttribute('data-view')
      async function atRestart(store: ReturnType<typeof createTestStore>) {
        vi.useFakeTimers()
        getConfig.mockResolvedValue(cfgWith('granted', 'granted'))
        renderDialog(AT_CHECK, { cfg: cfgWith('granted', 'missing'), store })
        await tick()
        await tick(GRANT_POLL_MS)
        await tick()
        expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Quit and reopen Terminal')
      }
      async function push(store: ReturnType<typeof createTestStore>, start: number) {
        act(() => {
          store.dispatch(startedAt(start))
        })
        await tick()
      }

      it('ends when the gateway reports a new start, and then offers Run check', async () => {
        const store = createTestStore()
        store.dispatch(startedAt(1000))
        await atRestart(store)
        // The same gateway's next push is no restart.
        await push(store, 1000)
        expect(viewNow()).toBe('permission')
        expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Quit and reopen Terminal')
        expect(actionLabels()).toEqual(['Close'])
        // Nothing but the push ends the step: no button reads the grants again.
        const reads = getConfig.mock.calls.length
        await tick(GRANT_POLL_MS * 3)
        expect(getConfig.mock.calls.length).toBe(reads)
        expect(viewNow()).toBe('permission')
        await push(store, 2000)
        expect(viewNow()).toBe('verify')
        expect(document.activeElement?.id).toBe('cu-setup-view-title')
        expect(screen.getByRole('button', { name: /run check/i })).toBeInTheDocument()
        // The view offers the check; nothing runs it before the click.
        expect(runAction).not.toHaveBeenCalled()
      })

      it('takes the first start it learns of as the gateway that was running', async () => {
        const store = createTestStore()
        await atRestart(store)
        await push(store, 1000)
        expect(viewNow()).toBe('permission')
        await push(store, 2000)
        expect(viewNow()).toBe('verify')
      })

      it('asks for no second restart from a reading taken before Kiro Crew started again', async () => {
        const store = createTestStore()
        store.dispatch(startedAt(1000))
        vi.useFakeTimers()
        // Screen Recording reads missing until Kiro Crew starts again, and granted after.
        let reading = cfgWith('granted', 'missing')
        getConfig.mockImplementation(async () => reading)
        const { queryClient } = renderDialog(AT_CHECK, { cfg: cfgWith('granted', 'missing'), store })
        await tick()
        await tick(GRANT_POLL_MS)
        expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Turn on Screen Recording for Terminal')
        const cachedAt = queryClient.getQueryState(['computer-use-config'])?.dataUpdatedAt
        // The status push names the new gateway before any reading from it arrives,
        // and the cache hands out the earlier gateway's reading again.
        await push(store, 2000)
        act(() => {
          queryClient.setQueryData(['computer-use-config'], cfgWith('granted', 'missing'), { updatedAt: cachedAt })
        })
        await tick()
        expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Turn on Screen Recording for Terminal')
        reading = cfgWith('granted', 'granted')
        await tick(GRANT_POLL_MS)
        await tick()
        // The new gateway started after the grant turned on: nothing is left to restart.
        expect(viewNow()).toBe('verify')
        expect(screen.getByRole('button', { name: /run check/i })).toBeInTheDocument()
        expect(screen.queryByTestId('cu-permission-close')).not.toBeInTheDocument()
      })

      it('asks for the restart again when Kiro Crew started again still reads Screen Recording missing', async () => {
        const store = createTestStore()
        store.dispatch(startedAt(1000))
        vi.useFakeTimers()
        let reading = cfgWith('granted', 'missing')
        getConfig.mockImplementation(async () => reading)
        renderDialog(AT_CHECK, { cfg: cfgWith('granted', 'missing'), store })
        await tick()
        await push(store, 2000)
        // The gateway that started again reads it missing too; then it turns on.
        await tick(GRANT_POLL_MS)
        expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Turn on Screen Recording for Terminal')
        reading = cfgWith('granted', 'granted')
        await tick(GRANT_POLL_MS)
        await tick()
        expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Quit and reopen Terminal')
        expect(actionLabels()).toEqual(['Close'])
      })

      it('is known only to the open dialog: reopened, it offers Run check', async () => {
        const store = createTestStore()
        store.dispatch(startedAt(1000))
        await atRestart(store)
        cleanup()
        renderDialog(AT_CHECK, { cfg: cfgWith('granted', 'granted'), store })
        await tick()
        expect(viewNow()).toBe('verify')
        expect(screen.getByRole('button', { name: /run check/i })).toBeInTheDocument()
      })
    })

    it('keeps the restart heading over a check still running when Screen Recording turns on', async () => {
      vi.useFakeTimers()
      let answer: (doc: ComputerUseSetupDoc) => void = () => {}
      runAction.mockImplementation(() => new Promise<ComputerUseSetupDoc>(resolve => (answer = resolve)))
      // The reading Run check takes beside the check finds Screen Recording on.
      getConfig.mockResolvedValue(cfgWith('granted', 'granted'))
      renderDialog(AT_CHECK, { cfg: cfgWith('granted', 'missing') })
      await tick()
      expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Turn on Screen Recording for Terminal')
      fireEvent.click(screen.getByTestId('cu-permission-run-check'))
      await tick()
      expect(runAction).toHaveBeenCalledWith('verify')
      // The check cannot see the grant before the restart, so the restart step shows
      // while it runs, not the check's own view.
      expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'permission')
      expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent('Quit and reopen Terminal')
      expect(actionLabels()).toEqual(['Close'])
      await act(async () => answer(AT_CHECK))
    })

    it('shows no failed check under a step that asks for a restart, since its heading is the fix', async () => {
      renderDialog(
        setupDoc('error', {
          ...MAC_NATIVE,
          problem: { code: 'verify_failed', message: "the accessibility tree of 'TextEdit' could not be read", recoverable: true },
          steps: [{ id: 'verify', status: 'failed' }, { id: 'ready', status: 'pending' }],
        }),
        { cfg: config({ enabled: true, permissions: { accessibility: 'missing', screen_recording: 'granted', responsible: { kind: 'self', name: 'Python' } } }) },
      )
      expect(await view()).toBe('permission')
      // The self answer names a program nobody quits: the step starts Kiro Crew again.
      expect(screen.getByRole('heading', { level: 3 }).textContent).toBe('Start Kiro Crew from the desktop app or a terminal you keep open')
      expect(actionLabels()).toEqual(['Close'])
      // Its line is what the restart does; no notice asks for a check it does not offer.
      expect(screen.getByTestId('cu-permission-restart-cost')).toBeInTheDocument()
      expect(screen.queryByTestId('cu-setup-problem')).not.toBeInTheDocument()
      expect(screen.queryByText('Open a window in another app for the check to read, then run the check.')).not.toBeInTheDocument()
    })

    // Each step x each answer macOS gives x the ask offered or not, rendered: the
    // heading, the hint and the buttons all come from the one table, a heading that
    // asks for a restart comes with Close alone, and only Run check runs the check.
    describe('the permission step table, rendered', () => {
      // Each button's words from the one registry the card and the dialog label from.
      const label = (action: PermissionAction) => i18nT(STEP_ACTION_LABEL[action])
      const ANSWERS = [
        { kind: 'terminal', name: 'Terminal' },
        { kind: 'this_app', name: 'Kiro Crew' },
        { kind: 'other_app', name: 'Some Editor' },
        { kind: 'program', name: 'sshd-keygen-wrapper' },
        { kind: 'unknown', name: '' },
        { kind: 'self', name: 'Python' },
        { kind: 'self', name: '' },
      ]
      const STEPS: GrantStep[] = ['accessibility', 'screen_recording', 'restart']
      const CASES = STEPS.flatMap(step => ANSWERS.flatMap(responsible => [false, true].map(ask => [step, responsible, ask] as const)))

      it.each(CASES)('renders the %s step for %j (ask offered: %s) from the table', async (step, responsible, ask) => {
        vi.useFakeTimers()
        if (ask) withAsk(vi.fn(async () => 'asked'))
        const cfgOf = (accessibility: 'granted' | 'missing', screen_recording: 'granted' | 'missing') =>
          config({ enabled: true, permissions: { accessibility, screen_recording, responsible } })
        const start = step === 'accessibility' ? cfgOf('missing', 'missing') : cfgOf('granted', 'missing')
        getConfig.mockResolvedValue(step === 'restart' ? cfgOf('granted', 'granted') : start)
        const { onOpenChange } = renderDialog(AT_CHECK, { cfg: start })
        await tick()
        if (step === 'restart') {
          await tick(GRANT_POLL_MS)
          await tick()
        }
        expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'permission')
        // The ask is offered on a gateway the desktop app started, for Accessibility.
        const want = permissionStep(step, responsible, ask && step === 'accessibility')
        const restartTitle = want.need !== 'grant'
        expect(screen.getByRole('heading', { level: 3 }).textContent).toMatch(restartTitle ? /^(Quit and reopen|Start) / : /^Turn on /)
        const labels = [want.secondary, want.primary].filter((a): a is PermissionAction => a !== null).map(label)
        expect(actionLabels()).toEqual(labels)
        if (restartTitle) expect(labels).toEqual(['Close'])
        expect(hintText()).toBe(want.hint === null ? null : want.hint.endsWith('_unknown') ? HOLDER_HINT_UNKNOWN : HOLDER_HINT)
        expect(screen.queryByTestId('cu-permission-restart-cost') !== null).toBe(want.line === 'restart_cost')
        // Every button but Run check runs no check.
        for (const label of labels.filter(l => l !== 'Run check')) {
          fireEvent.click(within(screen.getByTestId('cu-setup-actions')).getByRole('button', { name: label }))
          await tick()
          expect(runAction).not.toHaveBeenCalled()
        }
        expect(onOpenChange.mock.calls).toEqual(restartTitle ? [[false]] : [])
        if (labels.includes('Run check')) {
          fireEvent.click(within(screen.getByTestId('cu-setup-actions')).getByRole('button', { name: 'Run check' }))
          await tick()
          expect(runAction).toHaveBeenCalledWith('verify')
        }
      })
    })

    // macOS holds Kiro Crew itself responsible: no app can take the grant, so the
    // heading is the fix the person can do, whatever program the answer names (its
    // live parent, which nobody quits). That fix starts Kiro Crew again, so the one
    // line under it is what that does to open chats, as on the restart step.
    const START_AGAIN = 'Start Kiro Crew from the desktop app or a terminal you keep open'
    it.each([
      [{ kind: 'self', name: 'Python' }, START_AGAIN],
      [{ kind: 'self', name: 'Kiro Crew' }, START_AGAIN],
      [{ kind: 'self', name: '' }, START_AGAIN],
    ])('makes the fix the heading of each grant step for a self answer (%j), with Close alone', async (responsible, heading) => {
      vi.useFakeTimers()
      const cfgOf = (accessibility: 'granted' | 'missing') =>
        config({ enabled: true, permissions: { accessibility, screen_recording: 'missing', responsible } })
      getConfig.mockResolvedValue(cfgOf('granted'))
      renderDialog(AT_CHECK, { cfg: cfgOf('missing') })
      await tick()
      for (const pane of ['accessibility', 'screen_recording']) {
        expect(screen.getByRole('heading', { level: 3 }).textContent).toBe(heading)
        expect(actionLabels()).toEqual(['Close'])
        expect(screen.queryByTestId(`cu-permission-open-${pane}`)).not.toBeInTheDocument()
        expect(screen.queryByTestId('cu-permission-run-check')).not.toBeInTheDocument()
        const cost = screen.getByTestId('cu-permission-restart-cost')
        expect(cost.textContent).toBe('Your open chats restart. Your messages stay.')
        expect(cost.closest('section')).toBe(screen.getByRole('heading', { level: 3 }).closest('section'))
        expect(hintText()).toBeNull()
        expect(screen.queryByTestId('cu-status-responsible')).not.toBeInTheDocument()
        await tick(GRANT_POLL_MS)
        await tick()
      }
    })

    it.each(['Turn on Accessibility', 'Turn on Screen Recording'])(
      'says in the hint where the app to switch on shows under %j when macOS names none',
      async heading => {
        const accessibility = heading === 'Turn on Accessibility' ? 'missing' : 'granted'
        renderDialog(AT_CHECK, { cfg: config({ enabled: true, permissions: { accessibility, screen_recording: 'missing', responsible: { kind: 'unknown', name: '' } } }) })
        expect(await view()).toBe('permission')
        expect(screen.getByRole('heading', { level: 3 }).textContent).toBe(heading)
        expect(hintText()).toBe(HOLDER_HINT_UNKNOWN)
        // The hint is the one description: no line under the heading repeats it.
        expect(screen.queryByText(HOLDER_HINT_UNKNOWN)).not.toBeInTheDocument()
        expect(actionLabels()).toEqual(['Run check', 'Open System Settings'])
        // Turning a grant on restarts nothing, so the step says nothing about chats.
        expect(screen.queryByTestId('cu-permission-restart-cost')).not.toBeInTheDocument()
      },
    )

    it.each([
      [{ kind: 'self', name: 'Python' }, /^Start Kiro Crew from the desktop app or a terminal you keep open$/, null],
      [{ kind: 'self', name: 'Kiro Crew' }, /^Start Kiro Crew from the desktop app or a terminal you keep open$/, null],
      [{ kind: 'self', name: '' }, /^Start Kiro Crew from the desktop app or a terminal you keep open$/, null],
      [{ kind: 'unknown', name: '' }, /^Quit and reopen the app that started Kiro Crew$/, 'macOS gives this permission to the app that started Kiro Crew.'],
      [{ kind: 'this_app', name: 'Kiro Crew' }, /^Quit and reopen Kiro Crew$/, null],
    ])('says in the restart heading what to quit and reopen (%j)', async (responsible, heading, hint) => {
      vi.useFakeTimers()
      const cfgOf = (screen_recording: 'granted' | 'missing') =>
        config({ enabled: true, permissions: { accessibility: 'granted', screen_recording, responsible } })
      getConfig.mockResolvedValue(cfgOf('granted'))
      renderDialog(AT_CHECK, { cfg: cfgOf('missing') })
      await tick()
      await tick(GRANT_POLL_MS)
      await tick()
      expect(actionLabels()).toEqual(['Close'])
      expect(screen.getByRole('heading', { level: 3 })).toHaveTextContent(heading)
      expect(hintText()).toBe(hint)
      // The heading says it all: no holder line under it.
      expect(screen.queryByTestId('cu-status-responsible')).not.toBeInTheDocument()
    })

    it('shows no restart step when Screen Recording was already on, and none after a passed check', async () => {
      renderDialog(AT_CHECK, { cfg: cfgWith('granted', 'granted') })
      expect(await view()).toBe('verify')
    })

    it('stops re-reading the grants at its bound, and Run check reads them again beside the check', async () => {
      vi.useFakeTimers()
      getConfig.mockResolvedValue(cfgWith('missing', 'granted'))
      renderDialog(AT_CHECK, { cfg: cfgWith('missing', 'granted') })
      await tick()
      await tick(GRANT_POLL_MAX_MS)
      const atBound = getConfig.mock.calls.length
      expect(atBound).toBeGreaterThan(1)
      await tick(GRANT_POLL_MAX_MS)
      expect(getConfig.mock.calls.length).toBe(atBound)
      runAction.mockResolvedValue(
        setupDoc('error', {
          ...MAC_NATIVE,
          problem: { code: 'verify_failed', message: "the accessibility tree of 'TextEdit' could not be read", recoverable: true },
          steps: [{ id: 'verify', status: 'failed' }, { id: 'ready', status: 'pending' }],
        }),
      )
      fireEvent.click(screen.getByTestId('cu-permission-run-check'))
      await tick()
      expect(getConfig.mock.calls.length).toBe(atBound + 1)
      expect(runAction).toHaveBeenCalledWith('verify')
      // The check failed and the grant still reads missing: the same step.
      expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'permission')
      // The click restarts the bound.
      await tick(GRANT_POLL_MS)
      expect(getConfig.mock.calls.length).toBe(atBound + 2)
    })

    it('keeps a failed check on the permission step while a grant reads missing, as one plain step', async () => {
      renderDialog(
        setupDoc('error', {
          ...MAC_NATIVE,
          problem: { code: 'verify_failed', message: "the accessibility tree of 'TextEdit' could not be read", recoverable: true },
          steps: [{ id: 'verify', status: 'failed' }, { id: 'ready', status: 'pending' }],
        }),
        { cfg: cfgWith('missing', 'granted') },
      )
      expect(await view()).toBe('permission')
      expect(screen.getByTestId('cu-setup-problem')).toHaveTextContent(
        'Open a window in another app for the check to read, then run the check.',
      )
      expect(screen.queryByText(/could not be read/)).not.toBeInTheDocument()
      expect(actionLabels()).toEqual(['Run check', 'Open System Settings'])
    })
  })

  describe('on the built-in Linux driver, which runs a desktop check', () => {
    const LINUX_NATIVE = { ...PLATFORM_DOC.linux, driver: { kind: 'native' as const, version: '', healthy: false } }
    const VERIFY_FAILED = { code: 'verify_failed' as const, message: "the accessibility tree of 'gedit' could not be read", recoverable: true }

    it('asks for the check with its title and button alone, and runs it', async () => {
      runAction.mockResolvedValue(setupDoc('ready', { ...LINUX_NATIVE, steps: [{ id: 'verify', status: 'done' }, { id: 'ready', status: 'done' }] }))
      renderDialog(
        setupDoc('not_configured', {
          ...LINUX_NATIVE,
          steps: [{ id: 'verify', status: 'current' }, { id: 'ready', status: 'pending' }],
        }),
      )
      expect(await view()).toBe('verify')
      // The macOS line names questions a Linux desktop does not ask.
      expect(screen.queryByTestId('cu-verify-allow-macos')).not.toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: /run check/i }))
      await waitFor(() => expect(runAction).toHaveBeenCalledWith('verify'))
      await waitFor(() => expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'ready'))
    })

    it('says nothing about macOS for the open-source driver', async () => {
      renderDialog(
        setupDoc('not_configured', {
          ...PLATFORM_DOC.linux,
          steps: [
            { id: 'install', status: 'done' },
            { id: 'session', status: 'done' },
            { id: 'verify', status: 'current' },
            { id: 'ready', status: 'pending' },
          ],
        }),
      )
      expect(await view()).toBe('verify')
      expect(screen.queryByTestId('cu-verify-allow-macos')).not.toBeInTheDocument()
    })

    it('offers Run check and no Reset after a failed check', async () => {
      renderDialog(
        setupDoc('error', {
          ...LINUX_NATIVE,
          problem: VERIFY_FAILED,
          steps: [{ id: 'verify', status: 'failed' }, { id: 'ready', status: 'pending' }],
        }),
      )
      expect(await view()).toBe('error')
      expect(screen.getByText(/could not be read/)).toBeInTheDocument()
      // Reset removes the open-source driver's install, which the built-in driver has none of.
      expect(screen.queryByTestId('cu-reset')).not.toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: /run check/i }))
      await waitFor(() => expect(runAction).toHaveBeenCalledWith('verify'))
    })

    it('still offers Reset on the open-source driver', async () => {
      renderDialog(setupDoc('error', { ...PLATFORM_DOC.linux, problem: VERIFY_FAILED }))
      expect(await view()).toBe('error')
      expect(screen.getByTestId('cu-reset')).toBeInTheDocument()
    })

    // A Wayland desktop whose compositor was not read: no record could name it, so
    // the backend runs no check there and the document asks for none.
    const UNNAMED = {
      code: 'unnamed_desktop',
      message: 'Kiro Crew could not read which compositor runs this Wayland desktop, so it cannot keep a desktop check for it',
      recoverable: true,
    }
    const UNNAMED_DOC = {
      ...LINUX_NATIVE,
      session: { kind: 'wayland' as const, detail: 'Wayland session' },
      problem: UNNAMED,
      user_action: UNNAMED.message,
      steps: [{ id: 'verify' as const, status: 'failed' as const }, { id: 'ready' as const, status: 'pending' as const }],
    }

    it('offers no Run check where no check can be kept, and Check again only re-reads', async () => {
      renderDialog(setupDoc('error', UNNAMED_DOC))
      expect(await view()).toBe('error')
      expect(screen.getByText(/could not read which compositor/)).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /run check/i })).not.toBeInTheDocument()
      const reads = getSetup.mock.calls.length
      fireEvent.click(screen.getByRole('button', { name: /check again/i }))
      await waitFor(() => expect(getSetup.mock.calls.length).toBeGreaterThan(reads))
      expect(runAction).not.toHaveBeenCalled()
    })

    it('offers no Run check on the card where no check can be kept', async () => {
      getSetup.mockResolvedValue(setupDoc('error', UNNAMED_DOC))
      renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} part="details" />)
      expect(await screen.findByTestId('cu-status-diagnostics')).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /run check/i })).not.toBeInTheDocument()
    })

    it.each([
      ['ready', null],
      ['error', VERIFY_FAILED],
    ] as const)('offers Run check on the card when %s', async (state, problem) => {
      getSetup.mockResolvedValue(setupDoc(state, { ...LINUX_NATIVE, problem }))
      renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} part="details" />)
      fireEvent.click(await screen.findByRole('button', { name: /run check/i }))
      await waitFor(() => expect(runAction).toHaveBeenCalledWith('verify'))
      // The built-in driver has nothing to restart.
      expect(screen.queryByRole('button', { name: /restart driver/i })).not.toBeInTheDocument()
    })
  })

  it('asks a Wayland user of the open-source driver to allow screen sharing at the check, and lists no limitation', async () => {
    const limit = 'background clicks on some surfaces (browsers, GTK, WPF text) are refused; the model must address the control by element instead'
    renderDialog(
      setupDoc('validating', {
        platform: 'linux',
        session: { kind: 'wayland', detail: 'GNOME Shell' },
        limitations: [limit],
      }),
    )
    expect(await view()).toBe('verify')
    expect(screen.getByTestId('cu-verify-allow-wayland')).toHaveTextContent('Choose Allow if your desktop asks to share the screen.')
    // Limitations and the session detail are reference for the card's diagnostics and the agent.
    expect(screen.queryByText(limit)).not.toBeInTheDocument()
    expect(screen.queryByText(/GNOME Shell/)).not.toBeInTheDocument()
    expect(screen.queryByText('What works differently here')).not.toBeInTheDocument()
  })

  it.each([
    ['ready on the open-source driver', setupDoc('ready', { platform: 'linux', session: { kind: 'wayland', detail: 'GNOME Shell' } })],
    [
      'the check on the built-in driver, which captures nothing on Wayland',
      setupDoc('not_configured', {
        platform: 'linux',
        driver: { kind: 'native', version: '', healthy: false },
        session: { kind: 'wayland', detail: 'Wayland session' },
        capabilities: { screenshot: false, background_input: false, foreground_input: false, window_capture: false },
        limitations: ["On a Wayland desktop Kiro Crew's built-in Linux driver never sends keystrokes or clicks at a point and never captures a window."],
        steps: [{ id: 'verify', status: 'current' }, { id: 'ready', status: 'pending' }],
      }),
    ],
  ] as const)('says nothing about screen sharing for %s', async (_label, doc) => {
    renderDialog(doc)
    await view()
    expect(screen.queryByText(/share the screen/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/never captures a window/i)).not.toBeInTheDocument()
  })

  it('marks the current step for assistive technology', async () => {
    renderDialog(
      setupDoc('not_configured', {
        platform: 'linux',
        steps: [
          { id: 'install', status: 'done' },
          { id: 'session', status: 'done' },
          { id: 'verify', status: 'current' },
          { id: 'ready', status: 'pending' },
        ],
      }),
    )
    await view()
    const current = screen.getByTestId('cu-setup-steps').querySelector('[aria-current="step"]')
    expect(current?.getAttribute('data-step')).toBe('verify')
  })

  it('moves focus to the new step heading when the view changes', async () => {
    runAction.mockResolvedValue(setupDoc('install_failed'))
    renderDialog(setupDoc('not_configured'))
    await view()
    fireEvent.click(screen.getByRole('button', { name: /install driver/i }))
    await waitFor(() => expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'install_failed'))
    await waitFor(() => expect(document.activeElement?.id).toBe('cu-setup-view-title'))
  })
})
