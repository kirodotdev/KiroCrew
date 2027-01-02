/**
 * Settings > Computer Use's Open for the Ask {{productName}} app: in the
 * desktop app that runs this gateway only, in the heading of the Ask
 * {{productName}} section, and only while the desktop agent is offered and on;
 * the shortcut step in that section is the way to turn it on. Like the
 * section's other steps it does not follow Computer Use, and neither does the
 * app, which checks only that the desktop agent is offered and on
 * (electron/test/desktop-agent-ask-app.test.js).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import type { ComputerUseConfigData } from '../../api/client'

vi.mock('../../api/client', () => ({
  api: {
    getComputerUseConfig: vi.fn(),
    saveComputerUseConfig: vi.fn(),
    getComputerUseSetup: vi.fn(),
    runComputerUseSetupAction: vi.fn(),
    getDesktopAgentState: vi.fn(),
    patchConfig: vi.fn(),
  },
}))

import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'
import { PREVIEW_ASK_KIRO_CREW } from '../../utils/previewFlags'
import { ComputerUsePanel } from './ComputerUsePanel'
import { setupDoc } from '../../test/computerUseSetupFixtures'

function snapshot(enabled: boolean): ComputerUseConfigData {
  return {
    enabled,
    supported: true,
    platform: 'macos',
    reason: '',
    max_tree_nodes: 1200,
    max_tree_depth: 64,
    text_limit: 500,
    attach_screenshot: true,
    screenshot_max_px: 1280,
    screenshot_jpeg_quality: 55,
    allowed_apps: [],
    extra_denied_apps: [],
    permissions: { accessibility: 'granted', screen_recording: 'granted', responsible: { kind: 'unknown', name: '' } },
    limits: { max_tree_nodes: [1, 5000], screenshot_max_px: [320, 4096] },
  }
}

function installBridge({
  offered = true,
  enabled = true,
  hotkey = enabled ? 'Alt+Space' : '',
  suggested = 'Alt+Space',
  config = { askApp: true } as Pick<DesktopAgentConfig, 'askApp'>,
  openAskApp = vi.fn(async () => true) as DesktopAgentAPI['openAskApp'],
} = {}) {
  localStorage.setItem(PREVIEW_ASK_KIRO_CREW, '1')
  // The app's config, which an accepted setConfig changes as the app does.
  const held = { enabled, hotkey }
  window.desktopAgentAPI = {
    getConfig: vi.fn(async () => ({ ...held, suggested, offered, ...config })),
    setConfig: vi.fn(async (cfg: { enabled?: boolean; hotkey?: string }) => {
      Object.assign(held, cfg)
      return { ok: true, error: '' as const }
    }),
    openAskApp,
    onShortcut: vi.fn(() => () => {}),
    reportState: vi.fn(async () => true),
    hidePanel: vi.fn(),
    getMicStatus: vi.fn(async () => 'granted' as const),
    askMic: vi.fn(async () => ({ granted: true, error: '' as const })),
    onShellStop: vi.fn(() => () => {}),
    onStopOtherVoice: vi.fn(() => () => {}),
    claimMic: vi.fn(),
  }
  return openAskApp
}

async function renderPanel(computerUseOn: boolean) {
  ;(api.getComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue(snapshot(computerUseOn))
  ;(api.getComputerUseSetup as ReturnType<typeof vi.fn>).mockResolvedValue(setupDoc('disabled'))
  renderWithProviders(<ComputerUsePanel />, { route: '/settings/computer-use' })
  await screen.findByTestId('cu-main-card')
}

const open = () => screen.getByTestId('desktop-agent-open-ask-app')
const shown = () => screen.queryByTestId('desktop-agent-open-ask-app')
/** Open once the app's config is read: until then it is not there. */
const settled = async () => {
  await screen.findByTestId('desktop-agent-open-ask-app')
  await waitFor(() => expect(open()).toBeEnabled())
}

describe('ComputerUsePanel: the Ask app Open', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    ;(api.getDesktopAgentState as ReturnType<typeof vi.fn>).mockResolvedValue({
      available: true, reason: '', screenshots: false, speak_replies: false, preview: true, slot: '', session_key: '',
      run: { state: 'idle', reason: '', target_app: '' },
    })
  })
  afterEach(() => {
    delete window.desktopAgentAPI
    delete window.computerUseGrantAPI
    localStorage.removeItem(PREVIEW_ASK_KIRO_CREW)
  })

  it('sits in the heading of the section that names the app, not in the Computer Use card, and starts the Ask app with no argument', async () => {
    const openAskApp = installBridge()
    await renderPanel(true)
    await settled()
    const heading = screen.getByRole('heading', { name: i18nT('desktopAgent.ask') })
    expect(heading.parentElement).toContainElement(open())
    expect(within(screen.getByTestId('cu-main-card')).queryByTestId('desktop-agent-open-ask-app')).toBeNull()
    expect(screen.getAllByRole('heading', { name: i18nT('desktopAgent.ask') })).toHaveLength(1)
    expect(open()).toHaveTextContent(i18nT('desktopAgent.open_ask_app'))
    fireEvent.click(open())
    await waitFor(() => expect(openAskApp).toHaveBeenCalledTimes(1))
    expect(openAskApp).toHaveBeenCalledWith()
    await waitFor(() => expect(open()).toBeEnabled())
    expect(screen.queryByTestId('desktop-agent-open-ask-app-error')).toBeNull()
  })

  it('waits for the answer before Open takes another click', async () => {
    let answer: (opened: boolean) => void = () => {}
    const openAskApp = installBridge({ openAskApp: vi.fn(() => new Promise<boolean>((resolve) => { answer = resolve })) })
    await renderPanel(true)
    await settled()
    fireEvent.click(open())
    await waitFor(() => expect(open()).toBeDisabled())
    fireEvent.click(open())
    expect(openAskApp).toHaveBeenCalledTimes(1)
    answer(true)
    await waitFor(() => expect(open()).toBeEnabled())
  })

  it.each([
    ['answers no', () => Promise.resolve(false)],
    ['fails', () => Promise.reject(new Error('openPath failed'))],
  ] as const)('says so in one line when Open %s, and a later open clears it', async (_case, answer) => {
    const openAskApp = installBridge({ openAskApp: vi.fn(answer) })
    await renderPanel(true)
    await settled()
    expect(screen.queryByTestId('desktop-agent-open-ask-app-error')).toBeNull()
    fireEvent.click(open())
    const error = await screen.findByTestId('desktop-agent-open-ask-app-error')
    expect(error).toHaveTextContent(i18nT('desktopAgent.open_ask_app_failed'))
    // Under the heading, before the section's steps.
    const heading = screen.getByRole('heading', { name: i18nT('desktopAgent.ask') })
    expect(heading.parentElement!.nextElementSibling!.firstElementChild).toContainElement(error)
    expect(error).toHaveTextContent(i18nT('desktopAgent.ask'))
    expect(within(screen.getByTestId('cu-main-card')).queryByTestId('desktop-agent-open-ask-app-error')).toBeNull()
    openAskApp.mockImplementation(async () => true)
    fireEvent.click(open())
    await waitFor(() => expect(openAskApp).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-open-ask-app-error')).toBeNull())
  })

  it('keeps Open enabled while Computer Use is off, like the steps beside it', async () => {
    // The panel the Ask app shows then says to turn on Computer Use in Settings.
    const openAskApp = installBridge()
    await renderPanel(false)
    await settled()
    fireEvent.click(open())
    await waitFor(() => expect(openAskApp).toHaveBeenCalledTimes(1))
  })

  it.each([
    ['on', true],
    ['off', false],
  ] as const)('is not shown while the desktop agent is off, with Computer Use %s: the shortcut row turns it on', async (_case, computerUseOn) => {
    const openAskApp = installBridge({ enabled: false })
    await renderPanel(computerUseOn)
    // The shortcut row has read the same config and offers its Turn on shortcut.
    const shortcut = await screen.findByTestId('desktop-agent-shortcut-row')
    expect(within(shortcut).getByTestId('desktop-agent-shortcut-turn-on')).toBeEnabled()
    expect(shown()).toBeNull()
    expect(openAskApp).not.toHaveBeenCalled()
  })

  it('is not shown while the desktop agent is not offered', async () => {
    installBridge({ offered: false })
    await renderPanel(true)
    await waitFor(() => expect(window.desktopAgentAPI!.getConfig).toHaveBeenCalled())
    expect(shown()).toBeNull()
  })

  it.each([['does not carry the Ask app', { askApp: false }], ['predates the answer', {}]])(
    'is not shown by a build that %s', async (_case, config) => {
      installBridge({ config })
      await renderPanel(true)
      // The row waits for the shell's config and the lazy DesktopAgentCard.
      expect(await screen.findByTestId('desktop-agent-shortcut-row', undefined, { timeout: 10_000 })).toBeInTheDocument()
      expect(shown()).toBeNull()
    })

  it.each([true, false])('leaves a missing restart to the Restart button in the Permissions below, when that shows: %s', async rows => {
    installBridge()
    const readings = { accessibility: 'granted', screen_recording: 'granted' } as const
    if (rows) window.computerUseGrantAPI = { ask: vi.fn(async () => 'asked' as const), state: vi.fn(async () => readings) }
    const permissions = { ...readings, may_record: false, responsible: { kind: 'this_app', name: 'Kiro Crew' } } as const
    ;(api.getComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue({ ...snapshot(true), permissions })
    ;(api.getComputerUseSetup as ReturnType<typeof vi.fn>).mockResolvedValue(setupDoc('ready', { platform: 'macos', session: { kind: 'aqua' }, driver: { kind: 'native' } }))
    renderWithProviders(<ComputerUsePanel />, { route: '/settings/computer-use' })
    expect(await screen.findByText('Needs restart')).toBeInTheDocument()
    await screen.findByTestId('desktop-agent-shortcut-row', undefined, { timeout: 10_000 })
    if (rows) {
      expect(await screen.findByTestId('permissions-row-screen_recording')).toHaveAttribute('data-view', 'restart')
      expect(screen.queryByTestId('cu-status-badge-grant')).toBeNull()
    } else {
      expect(screen.queryByTestId('permissions-row-screen_recording')).toBeNull()
      expect(screen.getByTestId('cu-status-badge-grant')).toBeInTheDocument()
    }
  })

  it.each([
    ['this app holds the grant', 'this_app', null],
    ['another app holds it', 'other_app', 'Turn on Screen Recording for Some Launcher'],
  ] as const)('leaves a missing grant to its row in the Permissions below when %s', async (_case, kind, line) => {
    installBridge()
    const readings = { accessibility: 'granted', screen_recording: 'missing' } as const
    window.computerUseGrantAPI = { ask: vi.fn(async () => 'asked' as const), state: vi.fn(async () => readings) }
    const permissions = { ...readings, may_record: false, responsible: { kind, name: kind === 'this_app' ? 'Kiro Crew' : 'Some Launcher' } } as const
    ;(api.getComputerUseConfig as ReturnType<typeof vi.fn>).mockResolvedValue({ ...snapshot(true), permissions })
    ;(api.getComputerUseSetup as ReturnType<typeof vi.fn>).mockResolvedValue(setupDoc('ready', { platform: 'macos', session: { kind: 'aqua' }, driver: { kind: 'native' } }))
    renderWithProviders(<ComputerUsePanel />, { route: '/settings/computer-use' })
    expect(await screen.findByText('Needs permission')).toBeInTheDocument()
    expect(await screen.findByTestId('permissions-row-screen_recording', undefined, { timeout: 10_000 })).toHaveAttribute('data-view', 'allow')
    expect(screen.queryByTestId('cu-status-badge-grant')?.textContent ?? null).toBe(line)
  })

  it('is not shown before the app answers with its config', async () => {
    installBridge()
    window.desktopAgentAPI!.getConfig = vi.fn(() => new Promise<DesktopAgentConfig>(() => {}))
    await renderPanel(true)
    await waitFor(() => expect(window.desktopAgentAPI!.getConfig).toHaveBeenCalled())
    expect(shown()).toBeNull()
  })

  it('is not shown outside the desktop app', async () => {
    await renderPanel(true)
    expect(shown()).toBeNull()
  })

  it('is not shown by an app that predates the Ask app', async () => {
    installBridge()
    delete window.desktopAgentAPI!.openAskApp
    await renderPanel(true)
    await waitFor(() => expect(window.desktopAgentAPI!.getConfig).toHaveBeenCalled())
    expect(shown()).toBeNull()
  })
})
