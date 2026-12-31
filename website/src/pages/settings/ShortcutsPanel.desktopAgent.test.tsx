/**
 * Settings > Shortcuts, Desktop App: the desktop agent's shortcut row. It shows
 * only in the desktop app that started this gateway, prefilled with the chord
 * the app suggests, and every change goes through the app's `setConfig`.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { ShortcutsPanel } from './ShortcutsPanel'
import { DesktopAgentShortcutRow } from '../desktop-agent/DesktopAgentShortcutRow'
import { i18nT } from '../../i18n/t'
import { cachePreviewFlag, PREVIEW_ASK_KIRO_CREW } from '../../utils/previewFlags'
import { DESKTOP_AGENT_CONFIG_QUERY_KEY } from '../../api/desktopAgentStateQuery'

type Config = { enabled: boolean; hotkey: string; suggested: string; offered: boolean }

function installBridge(config: Config, answer: () => Promise<{ ok: boolean; error: DesktopAgentConfigError }> = async () => ({ ok: true, error: '' })) {
  localStorage.setItem(PREVIEW_ASK_KIRO_CREW, '1')
  let current = config
  const setConfig = vi.fn(async (cfg: { enabled?: boolean; hotkey?: string }) => {
    const result = await answer()
    if (result.ok) current = { ...current, ...cfg }
    return result
  })
  window.desktopAgentAPI = {
    getConfig: vi.fn(async () => current),
    setConfig,
    onShortcut: () => () => {},
    reportState: async () => true,
    hidePanel: () => {},
    getMicStatus: async () => 'granted',
    askMic: async () => ({ granted: true, error: '' }),
    onShellStop: () => () => {},
    onStopOtherVoice: () => () => {},
    claimMic: () => {},
  }
  return setConfig
}

const OFF: Config = { enabled: false, hotkey: '', suggested: 'Alt+Space', offered: true }
const row = () => screen.findByTestId('desktop-agent-shortcut-row')
const recordButton = (el: HTMLElement) => within(el).getByRole('button', { name: 'Press keys…' })

afterEach(() => {
  delete window.desktopAgentAPI
  localStorage.removeItem(PREVIEW_ASK_KIRO_CREW)
})

describe('Settings > Shortcuts: desktop agent shortcut', () => {
  it('is absent in a browser and where the app did not start this gateway', async () => {
    const { unmount } = renderWithProviders(<ShortcutsPanel />)
    expect(screen.queryByTestId('desktop-agent-shortcut-row')).toBeNull()
    unmount()

    const set = installBridge({ ...OFF, offered: false })
    renderWithProviders(<ShortcutsPanel />)
    await waitFor(() => expect(window.desktopAgentAPI?.getConfig).toHaveBeenCalled())
    expect(screen.queryByTestId('desktop-agent-shortcut-row')).toBeNull()
    expect(set).not.toHaveBeenCalled()
  })

  it('shows only while the feature preview is on, and follows the switch', async () => {
    installBridge(OFF)
    cachePreviewFlag(PREVIEW_ASK_KIRO_CREW, false)
    renderWithProviders(<ShortcutsPanel />)
    await waitFor(() => expect(window.desktopAgentAPI?.getConfig).toHaveBeenCalled())
    expect(screen.queryByTestId('desktop-agent-shortcut-row')).toBeNull()
    act(() => { cachePreviewFlag(PREVIEW_ASK_KIRO_CREW, true) })
    expect(await row()).toBeInTheDocument()
    act(() => { cachePreviewFlag(PREVIEW_ASK_KIRO_CREW, false) })
    expect(screen.queryByTestId('desktop-agent-shortcut-row')).toBeNull()
  })

  it('the row itself renders nothing where the app did not start this gateway', async () => {
    installBridge({ ...OFF, offered: false })
    const { queryClient } = renderWithProviders(<DesktopAgentShortcutRow label="Ask" handoff />)
    await waitFor(() => expect(queryClient.getQueryData(DESKTOP_AGENT_CONFIG_QUERY_KEY)).toMatchObject({ offered: false }))
    expect(screen.queryByTestId('desktop-agent-shortcut-row')).toBeNull()
  })

  it('shows the suggested chord, and Turn on binds it', async () => {
    const set = installBridge(OFF)
    renderWithProviders(<ShortcutsPanel />)
    const el = await row()
    expect(el).toHaveAttribute('data-enabled', 'false')
    expect(within(el).getByText('Ask Kiro Crew')).toBeInTheDocument()
    expect(recordButton(el)).toHaveTextContent('Space')
    expect(within(el).getByTestId('desktop-agent-shortcut-turn-on')).toHaveTextContent(/^Turn on shortcut$/)
    fireEvent.click(within(el).getByTestId('desktop-agent-shortcut-turn-on'))
    expect(set).toHaveBeenCalledExactlyOnceWith({ hotkey: 'Alt+Space', enabled: true })
    await waitFor(() => expect(el).toHaveAttribute('data-enabled', 'true'))
  })

  it('records a new chord, then Clear turns it off', async () => {
    const set = installBridge({ ...OFF, enabled: true, hotkey: 'Alt+Space' })
    renderWithProviders(<ShortcutsPanel />)
    const el = await row()
    await waitFor(() => expect(el).toHaveAttribute('data-enabled', 'true'))
    fireEvent.click(recordButton(el))
    fireEvent.keyDown(window, { key: 'J', code: 'KeyJ', altKey: true, shiftKey: true })
    expect(set).toHaveBeenCalledExactlyOnceWith({ hotkey: 'Alt+Shift+J', enabled: true })
    await waitFor(() => expect(recordButton(el)).toHaveTextContent('J'))

    fireEvent.click(within(el).getByTestId('desktop-agent-shortcut-clear'))
    expect(set).toHaveBeenLastCalledWith({ enabled: false })
    await waitFor(() => expect(el).toHaveAttribute('data-enabled', 'false'))
  })

  it('shows each refusal as short text, with the hand-off this page offers', async () => {
    installBridge(OFF, async () => ({ ok: false, error: 'unavailable' }))
    renderWithProviders(<ShortcutsPanel />)
    fireEvent.click(within(await row()).getByTestId('desktop-agent-shortcut-turn-on'))
    const error = await screen.findByTestId('desktop-agent-shortcut-error')
    expect(error).toHaveTextContent('macOS would not take this shortcut')
    expect(within(error).getByText(i18nT('components.askAgent.ask_the_agent'))).toBeInTheDocument()
  })

  it('Settings > Shortcuts shows no setup-step state on the row', async () => {
    installBridge(OFF)
    renderWithProviders(<ShortcutsPanel />)
    expect(within(await row()).queryByTestId('desktop-agent-shortcut-off')).toBeNull()
  })

  it('reads a failed call as unavailable', async () => {
    installBridge(OFF, async () => { throw new Error('ipc gone') })
    renderWithProviders(<ShortcutsPanel />)
    fireEvent.click(within(await row()).getByTestId('desktop-agent-shortcut-turn-on'))
    expect(await screen.findByTestId('desktop-agent-shortcut-error')).toHaveTextContent('macOS would not take this shortcut')
  })

  it('Escape while recording saves nothing', async () => {
    const set = installBridge(OFF)
    renderWithProviders(<ShortcutsPanel />)
    const el = await row()
    fireEvent.click(recordButton(el))
    fireEvent.keyDown(window, { key: 'Escape', code: 'Escape' })
    expect(set).not.toHaveBeenCalled()
    expect(within(el).getByTestId('desktop-agent-shortcut-turn-on')).toBeInTheDocument()
  })
})
