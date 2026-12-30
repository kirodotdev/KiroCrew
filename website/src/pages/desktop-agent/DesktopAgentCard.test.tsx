/**
 * Settings > Computer Use: the desktop agent's setup card. It shows only in the
 * desktop app that started this gateway, and each step calls what it names.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { api } from '../../api/client'
import { DESKTOP_AGENT_CONFIG_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import type { DesktopAgentState } from '../../api/client/browserAndComputerUse'
import { renderWithProviders } from '../../test/helpers'
import { grants } from '../../test/computerUseSetupFixtures'
import { DESKTOP_AGENT_STATE_READ_RETRIES } from '../../hooks/useDesktopAgent'
import { DESKTOP_AGENT_SCREENSHOTS_HIGHLIGHT_ANCHOR } from '../../hooks/settingHighlightIds'
import { i18nT } from '../../i18n/t'
import { PREVIEW_ASK_KIRO_CREW } from '../../utils/previewFlags'
import DesktopAgentCard, { type DesktopAgentCardProps } from './DesktopAgentCard'

const HANDOFF = i18nT('components.askAgent.ask_the_agent')

const STATE: DesktopAgentState = {
  available: true,
  reason: '',
  screenshots: false,
  speak_replies: false,
  preview: true,
  slot: '',
  session_key: '',
  run: { state: 'idle', reason: '', target_app: '' },
}

type Bridge = { [K in keyof DesktopAgentAPI]: ReturnType<typeof vi.fn> }

function installBridge({ offered = true, mic = 'not-determined' as DesktopAgentMicStatus, shortcutOn = false } = {}): Bridge {
  const bridge: Bridge = {
    getConfig: vi.fn(async () => ({ enabled: shortcutOn, hotkey: shortcutOn ? 'Alt+Space' : '', suggested: 'Alt+Space', offered })),
    setConfig: vi.fn(async () => ({ ok: true, error: '' })),
    onShortcut: vi.fn(() => () => {}),
    reportState: vi.fn(async () => true),
    hidePanel: vi.fn(),
    getMicStatus: vi.fn(async () => mic),
    askMic: vi.fn(async () => ({ granted: false, error: 'no_recent_input' })),
    onShellStop: vi.fn(() => () => {}),
    onStopOtherVoice: vi.fn(() => () => {}),
    claimMic: vi.fn(),
  }
  window.desktopAgentAPI = bridge as unknown as DesktopAgentAPI
  localStorage.setItem(PREVIEW_ASK_KIRO_CREW, '1')
  return bridge
}

/** The desktop app's grant bridge, with its own readings of the two grants. */
function installGrantBridge(readings: Record<string, string> = { accessibility: 'missing', screen_recording: 'missing' }) {
  const grant = { ask: vi.fn(async () => 'asked'), state: vi.fn(async () => readings) }
  window.computerUseGrantAPI = grant
  return grant
}

function renderCard(props: Partial<DesktopAgentCardProps> = {}, state: DesktopAgentState | Error = STATE) {
  const read = vi.spyOn(api, 'getDesktopAgentState')
  if (state instanceof Error) read.mockRejectedValue(state)
  else read.mockResolvedValue(state)
  const all: DesktopAgentCardProps = {
    computerUseOn: true,
    permissions: grants(),
    configReadAt: 0,
    saving: false,
    onSave: vi.fn(),
    computerUseLocked: false,
    onOpenSystemSettings: vi.fn(),
    ...props,
  }
  // No wait between the State read's own retries. `read` is this test's own
  // spy on the State read, restored after it (`vi.restoreAllMocks`).
  return { props: all, read, ...renderWithProviders(<DesktopAgentCard {...all} />, { queryDefaults: { retryDelay: 0 } }) }
}

beforeEach(() => {
  vi.spyOn(api, 'patchConfig').mockResolvedValue({ ok: true } as never)
})

afterEach(() => {
  delete window.desktopAgentAPI
  delete window.computerUseGrantAPI
  localStorage.removeItem(PREVIEW_ASK_KIRO_CREW)
  vi.restoreAllMocks()
})

describe('DesktopAgentCard: where it shows', () => {
  it('renders nothing in a browser', async () => {
    const spy = vi.spyOn(api, 'getDesktopAgentState')
    renderCard()
    await Promise.resolve()
    expect(screen.queryByTestId('desktop-agent-card')).toBeNull()
    expect(spy).not.toHaveBeenCalled()
  })

  it('renders nothing when the app did not start this gateway', async () => {
    installBridge({ offered: false })
    const { queryClient } = renderCard()
    await waitFor(() => expect(queryClient.getQueryData(DESKTOP_AGENT_CONFIG_QUERY_KEY)).toMatchObject({ offered: false }))
    expect(screen.queryByTestId('desktop-agent-card')).toBeNull()
    expect(api.getDesktopAgentState).not.toHaveBeenCalled()
  })

  it('renders the steps when offered', async () => {
    installBridge()
    installGrantBridge()
    renderCard()
    expect(await screen.findByTestId('desktop-agent-card')).toBeInTheDocument()
    expect(screen.getByText('Shortcut')).toBeInTheDocument()
    expect(screen.getByText('Allow microphone')).toBeInTheDocument()
    const permissions = await screen.findByTestId('permissions-card')
    expect(within(screen.getByTestId('desktop-agent-card')).getByTestId('permissions-card')).toBe(permissions)
  })

  it('keeps the Permissions card in its full layout: the compact one is the panel\'s', async () => {
    installBridge()
    installGrantBridge({ accessibility: 'missing', screen_recording: 'granted' })
    renderCard()
    const permissions = await screen.findByTestId('permissions-card')
    expect(permissions).not.toHaveAttribute('data-compact')
    expect(within(permissions).getByTestId('permissions-row-accessibility')).not.toHaveClass('min-h-7.5')
    expect(within(permissions).getByTestId('permissions-allow-accessibility')).not.toHaveClass('rounded-full')
  })
})

describe('DesktopAgentCard: each step', () => {
  it('the Computer Use step says what it hands over, and its button says Turn on', async () => {
    installBridge()
    renderCard({ computerUseOn: false })
    const step = await screen.findByTestId('desktop-agent-step-computer-use')
    expect(step).toHaveTextContent('Let Kiro Crew click and type in your apps')
    expect(within(step).getByTestId('desktop-agent-turn-on-computer-use')).toHaveTextContent(/^Turn on$/)
  })

  it('the Computer Use step: Turn on makes the switch\'s own save, Computer Use on', async () => {
    installBridge()
    const { props } = renderCard({ computerUseOn: false })
    const turnOn = await screen.findByTestId('desktop-agent-turn-on-computer-use')
    expect(turnOn).toHaveTextContent(/^Turn on$/)
    fireEvent.click(turnOn)
    expect(props.onSave).toHaveBeenCalledTimes(1)
    expect(props.onSave).toHaveBeenCalledWith({ enabled: true })
  })

  it('Turn on waits while a save is out, and stays off while a policy holds Computer Use off', async () => {
    installBridge()
    const { rerender, props } = renderCard({ computerUseOn: false, saving: true })
    expect(await screen.findByTestId('desktop-agent-turn-on-computer-use')).toBeDisabled()
    rerender(<DesktopAgentCard {...props} saving={false} computerUseLocked />)
    expect(screen.getByTestId('desktop-agent-turn-on-computer-use')).toBeDisabled()
    rerender(<DesktopAgentCard {...props} saving={false} computerUseLocked={false} />)
    expect(screen.getByTestId('desktop-agent-turn-on-computer-use')).not.toBeDisabled()
  })

  it('the Computer Use step reads as done once it is on', async () => {
    installBridge()
    renderCard({ computerUseOn: true })
    expect(await screen.findByTestId('desktop-agent-step-computer-use')).toHaveAttribute('data-done', 'true')
    expect(screen.queryByTestId('desktop-agent-turn-on-computer-use')).toBeNull()
  })

  it('the Computer Use step names what the person keeps, on one line under it, off and on', async () => {
    installBridge()
    const { rerender, props } = renderCard({ computerUseOn: false })
    const hint = await screen.findByTestId('desktop-agent-step-computer-use-hint')
    expect(hint).toHaveTextContent(/^Stop it anytime, or click or type in the app it uses to pause it$/)
    expect(within(screen.getByTestId('desktop-agent-step-computer-use')).getAllByTestId(/-hint$/)).toHaveLength(1)
    rerender(<DesktopAgentCard {...props} computerUseOn />)
    expect(screen.getByTestId('desktop-agent-step-computer-use-hint')).toHaveTextContent(/^Stop it anytime/)
  })

  it('once on, the Computer Use step shows Turn off, which makes the switch\'s own save, Computer Use off', async () => {
    installBridge()
    const { rerender, props } = renderCard({ computerUseOn: true })
    const step = await screen.findByTestId('desktop-agent-step-computer-use')
    const turnOff = within(step).getByTestId('desktop-agent-turn-off-computer-use')
    expect(turnOff).toHaveTextContent(/^Turn off$/)
    fireEvent.click(turnOff)
    expect(props.onSave).toHaveBeenCalledTimes(1)
    expect(props.onSave).toHaveBeenCalledWith({ enabled: false })
    // It waits while a save is out, and stays put while a policy holds Computer Use.
    rerender(<DesktopAgentCard {...props} saving />)
    expect(screen.getByTestId('desktop-agent-turn-off-computer-use')).toBeDisabled()
    rerender(<DesktopAgentCard {...props} saving={false} computerUseLocked />)
    expect(screen.getByTestId('desktop-agent-turn-off-computer-use')).toBeDisabled()
    // Off again: Turn on is back, and Turn off is gone.
    rerender(<DesktopAgentCard {...props} computerUseOn={false} computerUseLocked={false} />)
    expect(screen.queryByTestId('desktop-agent-turn-off-computer-use')).toBeNull()
    expect(screen.getByTestId('desktop-agent-turn-on-computer-use')).toBeInTheDocument()
  })

  it('the two Turn on buttons one row apart say what each turns on', async () => {
    installBridge()
    renderCard({ computerUseOn: false })
    expect(await screen.findByTestId('desktop-agent-turn-on-computer-use')).toHaveTextContent(/^Turn on$/)
    expect(await screen.findByTestId('desktop-agent-shortcut-turn-on')).toHaveTextContent(/^Turn on shortcut$/)
  })

  it('Shortcut: Turn on saves the suggested chord, a refusal shows short text', async () => {
    const bridge = installBridge()
    bridge.setConfig.mockResolvedValue({ ok: false, error: 'reserved' })
    renderCard()
    fireEvent.click(await screen.findByTestId('desktop-agent-shortcut-turn-on'))
    expect(bridge.setConfig).toHaveBeenCalledWith({ hotkey: 'Alt+Space', enabled: true })
    const error = await screen.findByTestId('desktop-agent-shortcut-error')
    expect(error).toHaveTextContent('Another shortcut already uses this')
    // The page's limit fields hold drafts: no hand-off here.
    expect(error).not.toHaveTextContent(HANDOFF)
  })

  it('the Shortcut step is titled Shortcut and says Off until the shortcut is on', async () => {
    installBridge()
    renderCard()
    const row = await screen.findByTestId('desktop-agent-shortcut-row')
    expect(row).toHaveTextContent(/^Shortcut/)
    expect(within(row).getByTestId('desktop-agent-shortcut-off')).toHaveTextContent('Off')
    expect(row).not.toHaveTextContent('Done')
  })

  it('Shortcut reads as done once the shortcut is on', async () => {
    installBridge({ shortcutOn: true })
    renderCard()
    const row = await screen.findByTestId('desktop-agent-shortcut-row')
    await waitFor(() => expect(row).toHaveAttribute('data-enabled', 'true'))
    expect(within(row).queryByTestId('desktop-agent-shortcut-off')).toBeNull()
    expect(row).toHaveTextContent('Done')
  })

  it('Allow microphone asks macOS from the click and says what to do next', async () => {
    const bridge = installBridge()
    renderCard()
    fireEvent.click(await screen.findByTestId('desktop-agent-ask-mic'))
    expect(bridge.askMic).toHaveBeenCalledTimes(1)
    const error = await screen.findByTestId('desktop-agent-mic-error')
    expect(error).toHaveTextContent('Click Allow again')
    expect(error).not.toHaveTextContent(HANDOFF)
    // Mounting read the status; the answer reads it again. Neither asks.
    await waitFor(() => expect(bridge.getMicStatus).toHaveBeenCalledTimes(2))
  })

  it('Allow microphone reads as done once granted, and is never asked on mount', async () => {
    const bridge = installBridge({ mic: 'granted' })
    renderCard()
    await waitFor(() => expect(screen.getByTestId('desktop-agent-step-mic')).toHaveAttribute('data-done', 'true'))
    expect(screen.queryByTestId('desktop-agent-ask-mic')).toBeNull()
    expect(bridge.askMic).not.toHaveBeenCalled()
  })

  it('the permission step is the Permissions card, whose Allow restarts the page\'s grant poll', async () => {
    installBridge()
    const grant = installGrantBridge({ accessibility: 'missing', screen_recording: 'granted' })
    const { props } = renderCard()
    const card = await screen.findByTestId('permissions-card')
    expect(within(card).getByTestId('permissions-row-accessibility')).toHaveAttribute('data-view', 'allow')
    expect(within(card).getByTestId('permissions-row-screen_recording')).toHaveAttribute('data-view', 'on')
    expect(grant.ask).not.toHaveBeenCalled()
    fireEvent.click(within(card).getByTestId('permissions-allow-accessibility'))
    await waitFor(() => expect(grant.ask).toHaveBeenCalledWith('accessibility'))
    await waitFor(() => expect(props.onOpenSystemSettings).toHaveBeenCalledTimes(1))
  })

  it('a Screen Recording turn-on the gateway\'s probe saw reads Restart on its row', async () => {
    installBridge()
    installGrantBridge({ accessibility: 'granted', screen_recording: 'granted' })
    const { rerender, props } = renderCard({ permissions: grants({ screen_recording: 'missing' }), configReadAt: 1 })
    expect(await screen.findByTestId('permissions-row-screen_recording')).toHaveAttribute('data-view', 'on')
    rerender(<DesktopAgentCard {...props} permissions={grants()} configReadAt={2} />)
    await waitFor(() => expect(screen.getByTestId('permissions-row-screen_recording')).toHaveAttribute('data-view', 'restart'))
    expect(screen.getByTestId('permissions-restart-cost-screen_recording')).toHaveTextContent('Your open chats restart. Your messages stay.')
  })

  it('a grant read that fails says so in the permission step, with no hand-off', async () => {
    installBridge()
    const grant = installGrantBridge()
    grant.state.mockRejectedValue(new Error('computer-use:grant-state is restricted to the local dashboard'))
    renderCard()
    const notice = await screen.findByTestId('permissions-read-error')
    expect(within(screen.getByTestId('desktop-agent-card')).getByTestId('permissions-read-error')).toBe(notice)
    expect(notice).toHaveTextContent('Could not check permissions')
    expect(within(notice).queryByRole('button', { name: HANDOFF })).toBeNull()
    expect(screen.getByTestId('permissions-retry')).toBeInTheDocument()
  })

  it('a desktop app with no grant readings shows no permission step', async () => {
    installBridge()
    renderCard()
    expect(await screen.findByTestId('desktop-agent-card')).toBeInTheDocument()
    expect(screen.queryByTestId('permissions-card')).toBeNull()
  })

  it('Screenshots from Ask Kiro Crew requests is off by default and writes the keystone leaf, its own switch beside the Screen Recording row', async () => {
    installBridge()
    installGrantBridge()
    const { props } = renderCard()
    const toggle = await screen.findByRole('switch', { name: 'Screenshots from Ask Kiro Crew requests' })
    await waitFor(() => expect(toggle).not.toBeDisabled())
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    // The row the chat's live card links to, and that row alone.
    const row = document.querySelectorAll<HTMLElement>(`[data-setting-key="${DESKTOP_AGENT_SCREENSHOTS_HIGHLIGHT_ANCHOR}"]`)
    expect(row).toHaveLength(1)
    expect(within(row[0]).getAllByRole('switch')).toEqual([toggle])
    // The Screen Recording row shows whatever the switch says.
    expect(await screen.findByTestId('permissions-row-screen_recording')).toBeInTheDocument()
    fireEvent.click(toggle)
    expect(props.onSave).toHaveBeenCalledWith({ desktop_agent_screenshots: true })
    expect(screen.getByTestId('permissions-row-screen_recording')).toBeInTheDocument()
  })

  it('Speak replies writes its config key', async () => {
    installBridge()
    renderCard()
    const toggle = await screen.findByRole('switch', { name: 'Speak replies' })
    await waitFor(() => expect(toggle).not.toBeDisabled())
    fireEvent.click(toggle)
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith('computer_use.desktop_agent.speak_replies', true))
  })

  it('a Speak replies save that fails shows short text with no hand-off', async () => {
    installBridge()
    vi.spyOn(api, 'patchConfig').mockRejectedValue(new Error('down'))
    renderCard()
    const toggle = await screen.findByRole('switch', { name: 'Speak replies' })
    await waitFor(() => expect(toggle).not.toBeDisabled())
    fireEvent.click(toggle)
    const error = await screen.findByTestId('desktop-agent-speak-error')
    expect(error).toHaveTextContent('Could not save. Try again.')
    expect(error).not.toHaveTextContent(HANDOFF)
  })
})

describe('DesktopAgentCard: the approval mode of new chats', () => {
  it('stands on the card', async () => {
    installBridge()
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ computer_use: { desktop_agent: { start_mode: 'normal' } } })
    renderCard()
    // Two reads in turn: the bridge's config mounts the card, then the row reads its own.
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled(), { timeout: 10_000 })
    expect(screen.getByRole('combobox', { name: 'Approval mode for new chats' })).toBeInTheDocument()
  })
})

describe('DesktopAgentCard: a State read that fails', () => {
  it('says so where its switches are, with no hand-off, and Retry reads it again', async () => {
    installBridge()
    const { read } = renderCard({}, new Error('down'))
    const error = await screen.findByTestId('desktop-agent-state-error')
    expect(error).toHaveTextContent('Could not load the switches below')
    // The page's limit fields hold drafts: no hand-off here.
    expect(error).not.toHaveTextContent(HANDOFF)
    expect(read).toHaveBeenCalledTimes(1 + DESKTOP_AGENT_STATE_READ_RETRIES)
    read.mockResolvedValue({ ...STATE, screenshots: true, speak_replies: true })
    fireEvent.click(screen.getByTestId('desktop-agent-state-retry'))
    await waitFor(() => expect(screen.getByRole('switch', { name: 'Speak replies' })).toHaveAttribute('aria-checked', 'true'))
    expect(screen.getByRole('switch', { name: 'Screenshots from Ask Kiro Crew requests' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.queryByTestId('desktop-agent-state-error')).toBeNull()
    expect(screen.queryByTestId('desktop-agent-state-retry')).toBeNull()
  })

  it('shows nothing while the State reads fine', async () => {
    installBridge()
    renderCard()
    const toggle = await screen.findByRole('switch', { name: 'Speak replies' })
    await waitFor(() => expect(toggle).not.toBeDisabled())
    expect(screen.queryByTestId('desktop-agent-state-error')).toBeNull()
  })
})
