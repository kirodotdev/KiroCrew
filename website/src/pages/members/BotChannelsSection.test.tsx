// A Bot's Channels group on its Profile card (BotChannelsSection): one row that
// leads to Feature Preview until the Channel servers preview is on, says a restart
// is needed and offers it, and sends tokens only on save, never reading one back.
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import BotChannelsSection, { botChannelsQueryKey } from './BotChannelsSection'
import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import type { BotChannelsRead } from '../../api/client/agents'
import { i18nT } from '../../i18n/t'
import { setUpdateProgress } from '../../store/dashboardSlice'
import { PREVIEW_MCP_EVENTS, PREVIEW_SLACK_V2, PREVIEW_WECOM_V2, setPreviewFlag } from '../../utils/previewFlags'
import { timeAgo } from '../../utils/timeAgo'

vi.mock('../../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../../api/client')>()
  return {
    ...mod,
    api: { ...mod.api, botChannels: vi.fn(), saveBotChannel: vi.fn(), removeBotChannel: vi.fn(), restartBotChannel: vi.fn(), restartGateway: vi.fn() },
  }
})

/** A fixed moment, in epoch seconds, for the refused senders' times. */
const PINNED_NOW = Date.UTC(2026, 11, 25, 12, 0, 0) / 1000

const EMPTY: BotChannelsRead = { preview: true, channel_types: ['slack'], connections: [] }
const SAVED: BotChannelsRead = {
  preview: true,
  channel_types: ['slack'],
  connections: [{
    entry: 'slack-momo', server: 'slack-momo', channel_type: 'slack', managed: true, valid: true,
    allow_senders: ['W0177LYHHB9'], restart_needed: true,
    has_bot_token: true, has_app_token: true,
  }],
}

beforeEach(() => {
  vi.mocked(api.botChannels).mockReset()
  vi.mocked(api.saveBotChannel).mockReset()
  vi.mocked(api.removeBotChannel).mockReset()
  vi.mocked(api.restartBotChannel).mockReset()
  vi.mocked(api.restartGateway).mockReset()
  // Slack v2 needs MCP events on; the off case below turns Slack v2 itself off.
  setPreviewFlag(PREVIEW_MCP_EVENTS, true)
})
afterEach(() => { setPreviewFlag(PREVIEW_SLACK_V2, false); setPreviewFlag(PREVIEW_WECOM_V2, false); setPreviewFlag(PREVIEW_MCP_EVENTS, false) })

describe('BotChannelsSection', () => {

  describe('WeCom (wecom_v2)', () => {
    const WECOM = {
      entry: 'wecom-momo', server: 'wecom-momo', channel_type: 'wecom', managed: true, valid: true,
      allow_senders: ['zhangsan'], restart_needed: false, has_bot_id: true, has_secret: true,
    }

    it('shows under WeCom v2 alone and asks for the Bot ID and Secret', async () => {
      setPreviewFlag(PREVIEW_WECOM_V2, true)
      vi.mocked(api.botChannels).mockResolvedValue({ preview: true, proves_live: true, channel_types: ['wecom'], connections: [] })
      renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      fireEvent.click(await screen.findByTestId('bot-channel-connect-wecom'))
      const dialog = await screen.findByTestId('bot-channel-dialog')
      expect(within(dialog).getByTestId('bot-channel-bot_id')).toBeTruthy()
      expect(within(dialog).getByTestId('bot-channel-secret')).toBeTruthy()
      // Its own Trust hint, read with the field; Slack's names channels and bots.
      expect(within(dialog).getByText('On Trust, anyone you list here can run tools without asking you.').id).toBe('bot-channel-senders-trust-hint')
      expect(within(dialog).getByTestId('bot-channel-allow_senders').getAttribute('aria-describedby')).toBe('bot-channel-senders-hint bot-channel-senders-trust-hint')
      // One-to-one chats only: no conversation list.
      expect(within(dialog).queryByTestId('bot-channel-allow_conversations')).toBeNull()
      expect(dialog.textContent).not.toContain(i18nT('pages.membersPage.bot_channels_senders_trust_hint', { trust: i18nT('components.approvalModePicker.trust_label') }))
      // The built-in Slack's owner id is no WeCom id: not offered here.
      expect(within(dialog).queryByTestId('bot-channel-owner-use-saved')).toBeNull()
    })

    it.each([
      { proves_live: true, held: '' as const, creating: false, shown: true },
      { proves_live: true, held: '' as const, creating: true, shown: true },
      { proves_live: false, held: '' as const, creating: false, shown: false },
      { proves_live: undefined, held: '' as const, creating: false, shown: false },
      { proves_live: false, held: '' as const, creating: true, shown: false },
      { proves_live: undefined, held: '' as const, creating: true, shown: false },
      { proves_live: true, held: 'preview_off' as const, creating: false, shown: true },
      { proves_live: true, held: 'builtin_same_bot' as const, creating: false, shown: false },
      { proves_live: true, held: 'same_bot_twice' as const, creating: false, shown: false },
      { proves_live: true, held: '' as const, denied: true, creating: false, shown: false },
      { proves_live: true, held: '' as const, refused: 'shared_conversation' as const, creating: false, shown: false },
      { proves_live: true, held: '' as const, refused: 'shared_no_list' as const, creating: false, shown: false },
      { proves_live: true, held: '' as const, valid: false, creating: false, shown: false },
      { proves_live: true, held: '' as const, bot_id_changed: true, creating: false, shown: false },
      { proves_live: true, held: '' as const, credentials_rejected: true, creating: false, shown: false },
      { proves_live: true, held: '' as const, restart_needed: true, creating: false, shown: true },
      { proves_live: true, held: '' as const, taken_over: true, creating: false, shown: true },
      { proves_live: true, held: '' as const, unreachable: true, creating: false, shown: true },
      { proves_live: true, held: '' as const, connecting: true, creating: false, shown: true },
      { proves_live: true, held: '' as const, inbox_unreadable: true, creating: false, shown: true },
    ])('gates the WeCom Trust hint and its description: %o', async ({ proves_live, creating, shown, ...state }) => {
      setPreviewFlag(PREVIEW_WECOM_V2, true)
      vi.mocked(api.botChannels).mockResolvedValue({
        preview: true, channel_types: ['wecom'],
        ...(proves_live === undefined ? {} : { proves_live }),
        connections: creating ? [] : [{ ...WECOM, ...state }],
      })
      renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      if (state.valid === false) {
        // Invalid entries already have no edit dialog, so cannot show its hint.
        fireEvent.click(await screen.findByTestId('bot-channel-wecom-momo'))
        expect(screen.queryByTestId('bot-channel-dialog')).toBeNull()
        expect(screen.queryByText('On Trust, anyone you list here can run tools without asking you.')).toBeNull()
        return
      }
      fireEvent.click(await screen.findByTestId(creating ? 'bot-channel-connect-wecom' : 'bot-channel-wecom'))
      const dialog = await screen.findByTestId('bot-channel-dialog')
      expect(!!within(dialog).queryByText('On Trust, anyone you list here can run tools without asking you.')).toBe(shown)
      expect(within(dialog).getByTestId('bot-channel-allow_senders').getAttribute('aria-describedby'))
        .toBe(`bot-channel-senders-hint${shown ? ' bot-channel-senders-trust-hint' : ''}`)
    })

    it.each([
      { state: { credentials_rejected: true }, type: 'secret', shown: true },
      { state: { credentials_rejected: true }, type: 'bot_id', shown: true },
      { state: { bot_id_changed: true }, type: 'bot_id', shown: true },
      { state: { bot_id_changed: true }, type: 'secret', shown: false },
      { state: { held: 'same_bot_twice' as const }, type: 'bot_id', shown: true },
      { state: { held: 'same_bot_twice' as const }, type: 'secret', shown: false },
      { state: { held: 'builtin_same_bot' as const }, type: 'bot_id', shown: true },
      { state: { held: 'preview_off' as const }, type: 'bot_id', shown: true },
      { state: { denied: true }, type: 'bot_id', shown: false },
    ])('judges the Trust hint by what the typed credentials fix: %o', async ({ state, type, shown }) => {
      setPreviewFlag(PREVIEW_WECOM_V2, true)
      vi.mocked(api.botChannels).mockResolvedValue({
        preview: true, proves_live: true, channel_types: ['wecom'], connections: [{ ...WECOM, ...state }],
      })
      renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      fireEvent.click(await screen.findByTestId('bot-channel-wecom'))
      const dialog = await screen.findByTestId('bot-channel-dialog')
      const hint = () => !!within(dialog).queryByText('On Trust, anyone you list here can run tools without asking you.')
      expect(hint()).toBe(state.held === 'preview_off')
      fireEvent.change(within(dialog).getByTestId(`bot-channel-${type}`), { target: { value: 'new' } })
      expect(hint()).toBe(shown)
      fireEvent.change(within(dialog).getByTestId(`bot-channel-${type}`), { target: { value: ' ' } })
      expect(hint()).toBe(state.held === 'preview_off')
    })

    it.each([
      { proves_live: true, state: {}, shown: true },
      { proves_live: false, state: {}, shown: false },
      { proves_live: true, state: { denied: true }, shown: false },
      { proves_live: true, state: { held: 'preview_off' as const }, shown: true },
      { proves_live: true, state: { held: 'builtin_same_bot' as const }, shown: false },
      { proves_live: true, state: { held: 'same_bot_twice' as const }, shown: false },
    ])('says beside Add what a listed sender may do on Trust: %o', async ({ proves_live, state, shown }) => {
      vi.setSystemTime(new Date(PINNED_NOW * 1000))
      onTestFinished(() => vi.useRealTimers())
      setPreviewFlag(PREVIEW_WECOM_V2, true)
      vi.mocked(api.botChannels).mockResolvedValue({
        preview: true, proves_live, channel_types: ['wecom'],
        connections: [{ ...WECOM, ...state, refused_senders: [{ id: 'lisi', at: PINNED_NOW }, { id: 'wangwu', at: PINNED_NOW }] }],
      })
      renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      const add = await screen.findByTestId('bot-channel-wecom-add-lisi')
      const hints = screen.queryAllByText('On Trust, anyone you list here can run tools without asking you.')
      expect(hints).toHaveLength(shown ? 1 : 0)
      expect(add.getAttribute('aria-describedby')).toBe(shown ? hints[0].id : null)
    })

    it.each(['', 'preview_off'] as const)('hides both save notes when WeCom preview is turned off, held=%s', async (held) => {
      setPreviewFlag(PREVIEW_SLACK_V2, true)
      setPreviewFlag(PREVIEW_WECOM_V2, true)
      vi.setSystemTime(new Date(PINNED_NOW * 1000))
      onTestFinished(() => vi.useRealTimers())
      vi.mocked(api.botChannels).mockResolvedValue({
        preview: true, proves_live: true, live: true, channel_types: ['wecom'],
        connections: [{ ...WECOM, held, refused_senders: [{ id: 'lisi', at: PINNED_NOW }] }],
      })
      renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      fireEvent.click(await screen.findByTestId('bot-channel-wecom'))
      const dialog = await screen.findByTestId('bot-channel-dialog')
      act(() => setPreviewFlag(PREVIEW_WECOM_V2, false))
      expect(screen.queryAllByText('On Trust, anyone you list here can run tools without asking you.')).toHaveLength(0)
      expect(within(dialog).getByTestId('bot-channel-allow_senders').getAttribute('aria-describedby')).toBe('bot-channel-senders-hint')
      expect(screen.getByTestId('bot-channel-wecom-add-lisi')).not.toHaveAttribute('aria-describedby')
    })

    it('uses a repair from another tab for the note without changing the form baseline', async () => {
      setPreviewFlag(PREVIEW_WECOM_V2, true)
      const read = { preview: true, proves_live: true, channel_types: ['wecom'], connections: [{ ...WECOM, credentials_rejected: true }] }
      vi.mocked(api.botChannels).mockResolvedValue(read)
      const { queryClient } = renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      fireEvent.click(await screen.findByTestId('bot-channel-wecom'))
      const dialog = await screen.findByTestId('bot-channel-dialog')
      expect(within(dialog).queryByText('On Trust, anyone you list here can run tools without asking you.')).toBeNull()
      const repaired = { ...read, connections: [{ ...WECOM, server: 'wecom-repaired', allow_senders: ['wangwu'] }] }
      await act(async () => queryClient.setQueryData(botChannelsQueryKey('momo', 'momo'), repaired))
      await waitFor(() => expect(within(dialog).getByText('On Trust, anyone you list here can run tools without asking you.')).toBeTruthy())
      const senders = within(dialog).getByTestId('bot-channel-allow_senders')
      expect(senders).toHaveValue('zhangsan')
      fireEvent.change(senders, { target: { value: 'zhangsan, lisi' } })
      vi.mocked(api.saveBotChannel).mockResolvedValue(repaired)
      fireEvent.click(within(dialog).getByTestId('bot-channel-save'))
      await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalledWith('momo', 'wecom', {
        member: 'momo', create: false, entry: WECOM.entry, tokens: {}, add_senders: ['lisi'], remove_senders: [],
      }))
    })

    it.each([
      [{ held: 'builtin_same_bot' as const }, 'pages.membersPage.bot_channels_status_builtin_same_bot', false],
      [{ held: 'same_bot_twice' as const, held_by: 'Kiki' }, 'pages.membersPage.bot_channels_status_same_bot_twice', false],
      [{ taken_over: true }, 'pages.membersPage.bot_channels_status_taken_over', true],
      [{ credentials_rejected: true }, 'pages.membersPage.bot_channels_status_credentials_rejected', true],
      [{ unreachable: true }, 'pages.membersPage.bot_channels_status_unreachable', true],
      [{ connecting: true }, 'pages.membersPage.bot_channels_status_connecting', true],
      [{ inbox_unreadable: true }, 'pages.membersPage.bot_channels_status_inbox_unreadable', true],
    ])('says why a connection is not running: %o', async (over, key, restartable) => {
      setPreviewFlag(PREVIEW_WECOM_V2, true)
      vi.mocked(api.botChannels).mockResolvedValue({
        preview: true, channel_types: ['wecom'], live: true, connections: [{ ...WECOM, ...over }],
      })
      renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      const row = await screen.findByTestId('bot-channel-wecom')
      // The other Bot is named, by the name the gateway gave.
      expect(row.textContent).toContain(i18nT(key, { name: 'Kiki' }))
      // A takeover ends at a restart of this connection; the built-in's bot does not.
      expect(!!screen.queryByTestId('bot-channel-restart-wecom')).toBe(restartable)
    })

    it('saves with nobody listed, and says on the row that it hears nobody', async () => {
      setPreviewFlag(PREVIEW_WECOM_V2, true)
      const hearsNobody = { ...WECOM, allow_senders: [] }
      vi.mocked(api.botChannels).mockResolvedValue({ preview: true, channel_types: ['wecom'], connections: [] })
      vi.mocked(api.saveBotChannel).mockResolvedValue({ preview: true, channel_types: ['wecom'], live: true, connections: [hearsNobody] })
      renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      fireEvent.click(await screen.findByTestId('bot-channel-connect-wecom'))
      const dialog = await screen.findByTestId('bot-channel-dialog')
      expect(dialog.textContent).toContain(i18nT('pages.membersPage.bot_channels_wecom_senders_hint'))
      fireEvent.change(within(dialog).getByTestId('bot-channel-bot_id'), { target: { value: 'aib-1' } })
      fireEvent.change(within(dialog).getByTestId('bot-channel-secret'), { target: { value: 's3cret' } })
      fireEvent.click(within(dialog).getByTestId('bot-channel-save'))
      await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalled())
      expect(vi.mocked(api.saveBotChannel).mock.calls[0][2].allow_senders).toEqual([])
      const row = await screen.findByTestId('bot-channel-wecom')
      expect(row.textContent).toContain(i18nT('pages.membersPage.bot_channels_wecom_hears_nobody'))
    })

    it('names the ids its server refused and adds one to the list with one press', async () => {
      setPreviewFlag(PREVIEW_WECOM_V2, true)
      // The clock is pinned, so "5 minutes ago" reads the same on every run.
      vi.useFakeTimers({ toFake: ['Date'] })
      vi.setSystemTime(new Date(PINNED_NOW * 1000))
      onTestFinished(() => { vi.useRealTimers() })
      const now = PINNED_NOW
      const refused = { ...WECOM, refused_senders: [{ id: 'lisi', at: now - 300 }, { id: 'wangwu', at: now - 7200 }] }
      vi.mocked(api.botChannels).mockResolvedValue({ preview: true, channel_types: ['wecom'], live: true, connections: [refused] })
      vi.mocked(api.saveBotChannel).mockResolvedValue({
        preview: true, channel_types: ['wecom'], live: true,
        connections: [{ ...WECOM, allow_senders: ['zhangsan', 'lisi'], refused_senders: [{ id: 'wangwu', at: now - 7200 }] }],
      })
      renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      const lines = await screen.findAllByTestId('bot-channel-wecom-refused')
      // Each with when it last wrote, so the owner can tell their own.
      expect(lines.map((l) => l.textContent)).toEqual(
        [['lisi', now - 300], ['wangwu', now - 7200]].map(([id, at]) =>
          i18nT('pages.membersPage.bot_channels_wecom_refused', { id, ago: timeAgo(Number(at) * 1000) }) + i18nT('pages.membersPage.bot_channels_wecom_add')),
      )
      fireEvent.click(screen.getByTestId('bot-channel-wecom-add-lisi'))
      await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalledWith('momo', 'wecom', {
        member: 'momo', create: false, entry: 'wecom-momo', tokens: {}, add_senders: ['lisi'],
      }))
      await waitFor(() => expect(screen.getAllByTestId('bot-channel-wecom-refused')).toHaveLength(1))
    })

    it('shows the restart words when Add was saved but not applied', async () => {
      setPreviewFlag(PREVIEW_WECOM_V2, true)
      const refused = { ...WECOM, refused_senders: [{ id: 'lisi', at: PINNED_NOW }] }
      vi.mocked(api.botChannels).mockResolvedValue({ preview: true, channel_types: ['wecom'], live: true, connections: [refused] })
      vi.mocked(api.saveBotChannel).mockRejectedValue(new ApiError(409, 'saved, not applied', JSON.stringify({ error: 'saved, not applied', code: 'not_applied' })))
      renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      fireEvent.click(await screen.findByTestId('bot-channel-wecom-add-lisi'))
      const error = await screen.findByTestId('bot-channel-wecom-add-error')
      expect(error.textContent).toContain(i18nT('pages.membersPage.bot_channels_restart_caption'))
    })

    it('offers the restart Kiro Crew button on a taken-over row while no host applies saves', async () => {
      setPreviewFlag(PREVIEW_WECOM_V2, true)
      vi.mocked(api.botChannels).mockResolvedValue({
        preview: true, channel_types: ['wecom'], live: false, connections: [{ ...WECOM, taken_over: true }],
      })
      renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      await screen.findByTestId('bot-channel-wecom')
      expect(screen.queryByTestId('bot-channels-restart')).toBeTruthy()
    })

    it('leads a row held for its preview to Feature Previews', async () => {
      setPreviewFlag(PREVIEW_SLACK_V2, true)
      vi.mocked(api.botChannels).mockResolvedValue({
        preview: true, channel_types: ['slack', 'wecom'], live: true, connections: [{ ...WECOM, held: 'preview_off' }],
      })
      renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      const link = await screen.findByTestId('bot-channel-wecom-preview-link')
      expect(link.textContent).toBe(i18nT('pages.settings.developerPanel.feature_previews'))
      // The line names the page with the link's own words.
      expect(screen.getByTestId('bot-channel-wecom').textContent).toContain(
        i18nT('pages.membersPage.bot_channels_status_preview_off', { place: i18nT('pages.settings.developerPanel.feature_previews') }))
    })

    it('asks for a restart for any other chat app once Slack v2 is on, as the host reads it', async () => {
      setPreviewFlag(PREVIEW_WECOM_V2, true)
      setPreviewFlag(PREVIEW_SLACK_V2, true)
      const other = { ...WECOM, entry: 'discord-momo', server: 'discord-momo', channel_type: 'discord', managed: false, held: 'preview_off' }
      vi.mocked(api.botChannels).mockResolvedValue({ preview: true, channel_types: ['wecom'], live: true, connections: [other] })
      renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      expect((await screen.findByTestId('bot-channel-discord-momo')).textContent).toContain(
        i18nT('pages.membersPage.bot_channels_status_restart'))
      expect(screen.queryByTestId('bot-channels-restart')).toBeTruthy()
    })

    it('says a Bot ID changed outside the page needs it entered again', async () => {
      setPreviewFlag(PREVIEW_WECOM_V2, true)
      vi.mocked(api.botChannels).mockResolvedValue({
        preview: true, channel_types: ['wecom'], live: true, connections: [{ ...WECOM, bot_id_changed: true, refused_senders: [{ id: 'lisi', at: PINNED_NOW }] }],
      })
      renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      expect((await screen.findByTestId('bot-channel-wecom')).textContent).toContain(
        i18nT('pages.membersPage.bot_channels_status_bot_id_changed'))
      // They wrote to the Bot ID it had before: nothing to add here.
      expect(screen.queryByTestId('bot-channel-wecom-refused')).toBeNull()
      // It never starts, so no restart is offered.
      expect(screen.queryByTestId('bot-channel-restart-wecom')).toBeNull()
    })

    it('asks for a restart, not the preview, once the preview a row was held for is on', async () => {
      setPreviewFlag(PREVIEW_WECOM_V2, true)
      vi.mocked(api.botChannels).mockResolvedValue({
        preview: true, channel_types: ['wecom'], live: true, connections: [{ ...WECOM, held: 'preview_off' }],
      })
      renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      const row = await screen.findByTestId('bot-channel-wecom')
      expect(row.textContent).toContain(i18nT('pages.membersPage.bot_channels_status_restart'))
      expect(screen.queryByTestId('bot-channel-wecom-preview-link')).toBeNull()
      expect(screen.queryByTestId('bot-channels-restart')).toBeTruthy()
    })
  })
  it('shows only the Feature Preview row and reads nothing while MCP events is off', () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    setPreviewFlag(PREVIEW_MCP_EVENTS, false)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    const row = screen.getByTestId('bot-channels-preview-off')
    // Each chat app's own preview is named, so a WeCom owner is not sent to Slack's.
    expect(row.textContent).toContain(i18nT('pages.developer.featurePreviewsTab.slack_v2'))
    expect(row.textContent).toContain(i18nT('pages.developer.featurePreviewsTab.wecom_v2'))
    expect(screen.queryByTestId('bot-channel-connect-slack')).toBeNull()
    expect(api.botChannels).not.toHaveBeenCalled()
  })

  it('wraps the setup label and preview names while the preview is off', () => {
    setPreviewFlag(PREVIEW_SLACK_V2, false)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    const row = within(screen.getByTestId('bot-channels-preview-off'))
    const label = i18nT('pages.membersPage.bot_channels_preview_off', { place: i18nT('pages.settings.developerPanel.feature_previews') })
    expect(row.getByText(label)).toHaveClass('break-words')
    expect(row.getByText((text) => text.startsWith(i18nT('pages.developer.featurePreviewsTab.mcp_events')))).toHaveClass('break-words')
    expect(api.botChannels).not.toHaveBeenCalled()
  })

  it('offers a restart while a connection waits for one', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue(SAVED)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    const button = await screen.findByTestId('bot-channels-restart')
    expect(button.textContent).toContain(i18nT('pages.developer.featurePreviewsTab.slack_v2_restart_button'))
    // The button says it, so the group caption does not repeat it.
    expect(screen.getByTestId('bot-channels-group').textContent).not.toContain(i18nT('pages.membersPage.bot_channels_restart_caption'))
    // What a restart does to open work shows beside the button, before the press.
    expect(screen.getByTestId('bot-channels-restart-note').textContent).toBe(i18nT('pages.membersPage.bot_channels_restart_note'))
  })

  it('enables the button again when the restart is refused before the POST answers', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue(SAVED)
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.restartGateway).mockReturnValue(new Promise(r => { answer = r }) as never)
    const { store } = renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    const button = await screen.findByTestId('bot-channels-restart')
    fireEvent.click(button)
    fireEvent.click(button)
    await waitFor(() => expect(api.restartGateway).toHaveBeenCalled())
    act(() => { store.dispatch(setUpdateProgress({ step: 'restarting', detail: '' })) })
    act(() => { store.dispatch(setUpdateProgress({ step: 'error', detail: 'Sessions would not drain' })) })
    await act(async () => { answer({ ok: true }) })
    expect((await screen.findByTestId('bot-channels-restart-error')).textContent).toContain('Sessions would not drain')
    await waitFor(() => expect((screen.getByTestId('bot-channels-restart') as HTMLButtonElement).disabled).toBe(false))
  })

  it('offers no restart for an invalid connection the host skips', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({
      ...SAVED, connections: [{ ...SAVED.connections[0], managed: false, valid: false, restart_needed: true }],
    })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    expect(await screen.findByTestId('bot-channel-slack-momo')).toBeTruthy()
    expect(screen.queryByTestId('bot-channels-restart')).toBeNull()
  })

  it('offers no restart for a token-less connection on socket mode, which no restart starts', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({
      ...SAVED, slack_transport: 'socket' as const, connections: [{
        ...SAVED.connections[0], restart_needed: true, has_bot_token: false, has_app_token: false, needs_tokens: true,
      }],
    })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    const row = await screen.findByTestId('bot-channel-slack')
    expect(row.textContent).toContain(i18nT('pages.membersPage.bot_channels_status_needs_tokens'))
    expect(screen.queryByTestId('bot-channels-restart')).toBeNull()
  })

  it('still offers a restart for a hand-written connection whose tokens come from a file', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({
      ...SAVED, slack_transport: 'socket' as const, connections: [{
        ...SAVED.connections[0], managed: false, restart_needed: true, has_bot_token: false, has_app_token: false,
      }],
    })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    expect(await screen.findByTestId('bot-channels-restart')).toBeTruthy()
  })

  it('over the relay a token-less connection waits for a restart as usual', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({
      ...SAVED, slack_transport: 'relay' as const, connections: [{
        ...SAVED.connections[0], restart_needed: true, has_bot_token: false, has_app_token: false, needs_tokens: true,
      }],
    })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    const row = await screen.findByTestId('bot-channel-slack')
    expect(row.textContent).toContain(i18nT('pages.membersPage.bot_channels_status_restart'))
    expect(await screen.findByTestId('bot-channels-restart')).toBeTruthy()
  })

  it('offers no restart once every connection runs', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({
      ...SAVED, connections: [{ ...SAVED.connections[0], restart_needed: false }],
    })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    expect(await screen.findByTestId('bot-channel-slack')).toBeTruthy()
    expect(screen.queryByTestId('bot-channels-restart')).toBeNull()
  })

  it('says a running Slack connection cannot reach Slack, naming Slack', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({
      ...SAVED, live: true, connections: [{ ...SAVED.connections[0], restart_needed: false, unreachable: true }],
    })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    const row = await screen.findByTestId('bot-channel-slack')
    expect(row.textContent).toContain(i18nT('pages.membersPage.bot_channels_status_unreachable_slack'))
    expect(row.textContent).not.toContain(i18nT('pages.membersPage.bot_channels_status_connected'))
    expect(row.textContent).not.toContain(i18nT('pages.membersPage.bot_channels_status_unreachable'))
  })

  it('shows a connected server waiting for restart when the next read finds it down', async () => {
    vi.useFakeTimers()
    try {
      setPreviewFlag(PREVIEW_SLACK_V2, true)
      const live = { ...SAVED, live: true }
      vi.mocked(api.botChannels)
        .mockResolvedValueOnce({ ...live, connections: [{ ...SAVED.connections[0], restart_needed: false }] })
        .mockResolvedValue(live)
      renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      await act(async () => { await vi.advanceTimersByTimeAsync(1) })
      expect(screen.getByText(i18nT('pages.membersPage.bot_channels_status_connected'))).toBeTruthy()
      await act(async () => { await vi.advanceTimersByTimeAsync(15_000) })
      expect(api.botChannels).toHaveBeenCalledTimes(2)
      expect(screen.getByText(i18nT('pages.membersPage.bot_channels_status_apply'))).toBeTruthy()
    } finally {
      vi.useRealTimers()
    }
  })

  it.each([
    { denied: true },
    { refused: 'shared_no_list', refused_bot: 'Nana' },
  ] as const)('does not poll when the only connection is blocked (%o)', async (blocked) => {
    vi.useFakeTimers()
    try {
      setPreviewFlag(PREVIEW_SLACK_V2, true)
      vi.mocked(api.botChannels).mockResolvedValue({
        ...SAVED, live: true,
        connections: [{ ...SAVED.connections[0], restart_needed: false, ...blocked }],
      })
      renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
      await act(async () => { await vi.advanceTimersByTimeAsync(1) })
      expect(api.botChannels).toHaveBeenCalledTimes(1)
      await act(async () => { await vi.advanceTimersByTimeAsync(15_000) })
      expect(api.botChannels).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('restarts only this connection while a host runs, not the product', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    const live: BotChannelsRead = { ...SAVED, live: true }
    const running: BotChannelsRead = { ...live, connections: [{ ...SAVED.connections[0], restart_needed: false }] }
    vi.mocked(api.botChannels).mockResolvedValue(live)
    vi.mocked(api.restartBotChannel).mockResolvedValue(running)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    const button = await screen.findByTestId('bot-channel-restart-slack')
    expect(button.textContent).toBe(i18nT('pages.membersPage.bot_channels_restart_connection', { channel: i18nT('pages.membersPage.bot_channels_slack') }))
    expect(screen.queryByTestId('bot-channels-restart')).toBeNull()
    expect(screen.getByTestId('bot-channel-slack').textContent).toContain(i18nT('pages.membersPage.bot_channels_status_apply'))
    expect(screen.getByTestId('bot-channels-group').textContent).toContain(i18nT('pages.membersPage.bot_channels_live_caption'))
    fireEvent.click(button)
    await waitFor(() => expect(api.restartBotChannel).toHaveBeenCalledWith('momo', 'momo', 'slack-momo'))
    await waitFor(() => expect(screen.getByTestId('bot-channel-slack').textContent).toContain(i18nT('pages.membersPage.bot_channels_status_connected')))
    expect(api.restartGateway).not.toHaveBeenCalled()
  })

  it('offers a restart for a valid hand-written connection while a host runs', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({
      ...SAVED,
      live: true,
      connections: [{ ...SAVED.connections[0], managed: false, restart_needed: true }],
    })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    expect(await screen.findByTestId('bot-channel-restart-slack')).toBeTruthy()
  })

  it('names the server on each restart button when two connections share a chat app', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    const second = { ...SAVED.connections[0], server: 'slack-momo-2', managed: false }
    vi.mocked(api.botChannels).mockResolvedValue({ ...SAVED, live: true, connections: [SAVED.connections[0], second] })
    vi.mocked(api.restartBotChannel).mockResolvedValue({ ...SAVED, live: true })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    const slack = i18nT('pages.membersPage.bot_channels_slack')
    const buttons = await screen.findAllByTestId('bot-channel-restart-slack')
    expect(buttons.map((b) => b.textContent)).toEqual(['slack-momo', 'slack-momo-2'].map((server) =>
      i18nT('pages.membersPage.bot_channels_restart_connection', { channel: `${slack} (${server})` })))
    fireEvent.click(buttons[1])
    await waitFor(() => expect(api.restartBotChannel).toHaveBeenCalledWith('momo', 'momo', 'slack-momo-2'))
  })

  it.each(['shared_conversation', 'shared_no_list'] as const)('offers no live restart for a refused row (%s), but keeps it for a working row', async (refused) => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({
      ...SAVED, live: true,
      connections: [{ ...SAVED.connections[0], restart_needed: false, refused }],
    })
    const first = renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    expect(await screen.findByTestId('bot-channel-slack')).toBeTruthy()
    expect(screen.queryByTestId('bot-channel-restart-slack')).toBeNull()
    first.unmount()
    vi.mocked(api.botChannels).mockResolvedValue({
      ...SAVED, live: true,
      connections: [{ ...SAVED.connections[0], restart_needed: false, refused: '' }],
    })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    expect(await screen.findByTestId('bot-channel-restart-slack')).toBeTruthy()
  })

  it.each(['shared_conversation', 'shared_no_list'] as const)('shows an unmanaged refusal (%s) without edit or Restart controls', async (refused) => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({
      ...SAVED, live: true,
      connections: [{
        ...SAVED.connections[0], managed: false, restart_needed: false,
        refused, refused_bot: 'Nana', refused_conversation: 'C0BOTH',
      }],
    })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    const row = await screen.findByTestId('bot-channel-slack-momo')
    const text = refused === 'shared_conversation'
      ? i18nT('pages.membersPage.bot_channels_status_refused_conversation', { bot: 'Nana', channel: 'C0BOTH' })
      : i18nT('pages.membersPage.bot_channels_status_refused_no_list', { bot: 'Nana' })
    expect(row.textContent).toContain(text)
    expect(row.textContent).not.toContain(i18nT('pages.membersPage.bot_channels_status_hand'))
    expect(within(row).queryByRole('button')).toBeNull()
    fireEvent.click(row)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.queryByTestId('bot-channel-restart-slack')).toBeNull()
    expect(screen.queryByTestId('bot-channels-restart')).toBeNull()
  })

  it.each([
    ['shared_conversation', 'Not connected: Nana and Pipi both listen in C0BOTH. Remove it from one of them.'],
    ['shared_no_list', 'Not connected: Nana and Pipi both have no channel list. Add a channel ID to one of them.'],
    ['shared_all', 'Not connected: the Slack connection this Bot shares with Nana and Pipi was not started. Both listen in all channels. Turn that off for one of them.'],
    ['shared_direct_messages', 'Not connected: the Slack connection this Bot shares with Nana and Pipi was not started. Both take direct messages. Turn that off for one of them.'],
  ] as const)('names the conflicting pair on an uninvolved Bot (%s)', async (refused, text) => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    const connection = {
      ...SAVED.connections[0], restart_needed: false,
      refused, refused_bot: 'Nana', refused_second: 'Pipi', refused_conversation: 'C0BOTH',
    }
    vi.mocked(api.botChannels).mockResolvedValue({ ...SAVED, connections: [connection] })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    const row = await screen.findByTestId('bot-channel-slack')
    expect(row.textContent).toContain(text)
    expect(screen.queryByTestId('bot-channels-restart')).toBeNull()
  })

  it('keeps the restart button on a row the host last read as denied', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({
      ...SAVED,
      live: true,
      connections: [{ ...SAVED.connections[0], denied: true }],
    })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    expect(await screen.findByTestId('bot-channel-restart-slack')).toBeTruthy()
  })

  it('names the Bots a Slack app is shared with, and says when no Bot takes direct messages', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    const shared = { ...SAVED.connections[0], restart_needed: false, shared_with: ['Nana'], refused: '' as const }
    vi.mocked(api.botChannels).mockResolvedValue({ ...SAVED, connections: [{ ...shared, direct_messages: 'Nana' }] })
    const first = renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    expect(await screen.findByText(i18nT('pages.membersPage.bot_channels_status_shared', { bots: 'Nana' }))).toBeTruthy()
    first.unmount()
    vi.mocked(api.botChannels).mockResolvedValue({ ...SAVED, connections: [{ ...shared, direct_messages: '' }] })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    expect(await screen.findByText(i18nT('pages.membersPage.bot_channels_status_shared_no_dm', { bots: 'Nana' }))).toBeTruthy()
  })

  it('says why a shared connection is not started, and offers no restart for it', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({
      ...SAVED,
      connections: [{
        ...SAVED.connections[0], restart_needed: false, shared_with: ['Nana'], direct_messages: '',
        refused: 'shared_conversation', refused_bot: 'Nana', refused_conversation: 'C0BOTH',
      }],
    })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    expect(await screen.findByText(
      i18nT('pages.membersPage.bot_channels_status_refused_conversation', { bot: 'Nana', channel: 'C0BOTH' }),
    )).toBeTruthy()
    expect(screen.queryByTestId('bot-channels-restart')).toBeNull()
  })

  it.each([
    [{ code: 'shared_conversation', refused_bot: 'Nana', refused_conversation: 'C0BOTH' }, 'Remove C0BOTH: Nana already listens there.'],
    [{ code: 'shared_no_list', refused_bot: 'Nana' }, 'Nana also has no channel list. Add a channel ID.'],
    [{ code: 'shared_conversation' }, i18nT('pages.membersPage.bot_channels_err_shared_conversation_unnamed')],
    [{ code: 'shared_no_list' }, i18nT('pages.membersPage.bot_channels_err_shared_no_list_unnamed')],
    [{ code: 'shared_all', refused_bot: 'Nana' }, 'Nana already listens in all channels on this Slack app. Only one Bot can.'],
    [{ code: 'shared_direct_messages', refused_bot: 'Nana' }, 'Nana already takes direct messages on this Slack app. Only one Bot can.'],
    [{ code: 'listen_rules_kept' }, 'This Bot uses listening rules. Change them in config.json, not here.'],
  ])('names the Bot and channel a refused save clashes with (%o)', async (refusal, text) => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue(SAVED)
    vi.mocked(api.saveBotChannel).mockRejectedValue(
      new ApiError(409, 'refused', JSON.stringify({ ...refusal, error: 'refused' })),
    )
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-slack'))
    fireEvent.click(screen.getByTestId('bot-channel-save'))
    const shown = (await screen.findByTestId('bot-channel-save-error')).textContent ?? ''
    expect(shown).toContain(text)
    expect(shown).not.toContain('undefined')
  })

  it('shows each saved sender by name with the role a Bot turn reads', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({
      ...SAVED,
      connections: [{
        ...SAVED.connections[0],
        allow_senders: ['W0177LYHHB9', 'U0ADA0001', 'U0BEN0002', 'U0CAT0003'],
        senders: [
          { id: 'W0177LYHHB9', name: '', role: 'owner', status: 'owner' },
          { id: 'U0ADA0001', name: 'Ada', role: 'member', status: 'applied' },
          { id: 'U0BEN0002', name: '', role: 'guest', status: 'not_shared' },
          { id: 'U0CAT0003', name: 'Cat', role: 'guest', status: 'sharing_off' },
        ],
      }],
    })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-slack'))
    // Folded by default: the header shows the count, no rows.
    const toggle = screen.getByTestId('bot-channel-senders-toggle')
    expect(toggle.getAttribute('aria-expanded')).toBe('false')
    expect(screen.getByTestId('bot-channel-senders-count').textContent).toBe('4')
    expect(screen.queryByTestId('bot-channel-sender-U0ADA0001')).toBeNull()
    fireEvent.click(toggle)
    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    // Every row has the same three parts in the same order: name, id, role or reason.
    for (const id of ['W0177LYHHB9', 'U0ADA0001', 'U0BEN0002', 'U0CAT0003']) {
      const row = screen.getByTestId(`bot-channel-sender-${id}`)
      expect(row.children).toHaveLength(3)
      expect(row.children[1].textContent).toBe(id)
    }
    expect(screen.getByTestId('bot-channel-sender-U0BEN0002').children[0].textContent).toBe(i18nT('pages.membersPage.bot_channels_sender_no_name'))
    expect(screen.getByTestId('bot-channel-sender-U0ADA0001').children[0].textContent).toBe('Ada')
    expect(screen.getByTestId('bot-channel-sender-W0177LYHHB9').textContent).toContain(i18nT('pages.membersPage.bot_channels_sender_owner'))
    const ada = screen.getByTestId('bot-channel-sender-U0ADA0001').textContent ?? ''
    expect(ada).toContain('Ada')
    expect(ada).toContain(i18nT('pages.settings.slackSharedAccess.role_member'))
    expect(screen.getByTestId('bot-channel-sender-U0BEN0002').textContent).toContain(i18nT('pages.membersPage.bot_channels_sender_not_shared'))
    expect(screen.getByTestId('bot-channel-sender-U0CAT0003').textContent).toContain(i18nT('pages.membersPage.bot_channels_sender_sharing_off'))
    const link = screen.getByTestId('bot-channel-share-access-link')
    expect(link.getAttribute('href')).toBe('/settings/channels/slack')
    // A new tab: leaving the page would drop the dialog's unsaved edits.
    expect(link.getAttribute('target')).toBe('_blank')
    // The link holds its words: a `<link>` tag would parse as an empty void element.
    expect(link.textContent).toBe(i18nT('pages.settings.slackSharedAccess.toggle_label'))
  })

  it('saves the member id from a pasted Slack profile link', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue(SAVED)
    vi.mocked(api.saveBotChannel).mockResolvedValue(SAVED)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-slack'))
    fireEvent.change(screen.getByTestId('bot-channel-allow_senders'), {
      target: { value: 'W0177LYHHB9, https://acme.slack.com/team/U0ADA0001' },
    })
    fireEvent.click(screen.getByTestId('bot-channel-save'))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalled())
    // An edit names what changed, never the whole list.
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).toMatchObject({ add_senders: ['U0ADA0001'], remove_senders: [] })
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).not.toHaveProperty('allow_senders')
  })

  it('sends a removed sender as removed, so an old dialog cannot put back one removed elsewhere', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    const two = { ...SAVED, connections: [{ ...SAVED.connections[0], allow_senders: ['W0177LYHHB9', 'U0ADA0001'] }] }
    vi.mocked(api.botChannels).mockResolvedValue(two)
    vi.mocked(api.saveBotChannel).mockResolvedValue(SAVED)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-slack'))
    fireEvent.change(screen.getByTestId('bot-channel-allow_senders'), { target: { value: 'W0177LYHHB9' } })
    fireEvent.click(screen.getByTestId('bot-channel-save'))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalled())
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).toMatchObject({ add_senders: [], remove_senders: ['U0ADA0001'] })
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).not.toHaveProperty('allow_senders')
  })

  it.each([true, false, undefined])('keeps the Slack Trust hint with proves_live=%s, and refuses * with no channel', async (proves_live) => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({ ...SAVED, ...(proves_live === undefined ? {} : { proves_live }) })
    vi.mocked(api.saveBotChannel).mockRejectedValue(
      new ApiError(400, 'raw text', JSON.stringify({ error: 'raw text', code: 'everyone_needs_channel' })),
    )
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-slack'))
    const trustHint = screen.getByText(i18nT('pages.membersPage.bot_channels_senders_trust_hint', {
      trust: i18nT('components.approvalModePicker.trust_label'),
    }))
    expect(trustHint.textContent).toContain('On Trust')
    expect(trustHint.textContent).toContain('every person and bot')
    // The one difference in treatment under *: a bot not listed by ID is bounded.
    expect(screen.getByText(i18nT('pages.membersPage.bot_channels_senders_bot_limit_hint')).id)
      .toBe('bot-channel-senders-bot-limit-hint')
    expect(screen.getByTestId('bot-channel-allow_senders').getAttribute('aria-describedby'))
      .toContain('bot-channel-senders-bot-limit-hint')
    fireEvent.change(screen.getByTestId('bot-channel-allow_senders'), { target: { value: 'W0177LYHHB9, *' } })
    fireEvent.click(screen.getByTestId('bot-channel-save'))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalled())
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).toMatchObject({ add_senders: ['*'], remove_senders: [] })
    expect(await screen.findByText(i18nT('pages.membersPage.bot_channels_err_everyone'))).toBeTruthy()
  })

  it('offers Connect Slack and says a restart is needed', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue(EMPTY)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    expect(await screen.findByTestId('bot-channel-connect-slack')).toBeTruthy()
    expect(screen.getByText(i18nT('pages.membersPage.bot_channels_restart_caption'))).toBeTruthy()
  })

  it('offers no Connect and says why when the Bot runs on a harness without the tools', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({ ...EMPTY, no_tools_harness: 'OpenCode' })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    const notice = await screen.findByTestId('bot-channels-no-tools')
    expect(notice.textContent).toBe(i18nT('pages.membersPage.bot_channels_no_tools', { name: 'Momo', harness: 'OpenCode' }))
    expect(screen.queryByTestId('bot-channel-connect-slack')).toBeNull()
  })

  it('still says the Bot cannot reply when Slack is already connected', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({ ...SAVED, no_tools_harness: 'OpenCode' })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    expect(await screen.findByTestId('bot-channels-no-tools')).toBeTruthy()
    // The connection itself stays editable.
    expect(screen.getByTestId('bot-channel-slack')).toBeTruthy()
  })

  it('opens the harness picker from the no-tools row', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({ ...EMPTY, no_tools_harness: 'OpenCode', reply_harnesses: ['Claude Code', 'Kiro Agent'] })
    const choose = vi.fn()
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" onChooseHarness={choose} />)
    const row = await screen.findByTestId('bot-channels-no-tools')
    // The second line names the harnesses that bring replies back.
    expect(row.textContent).toContain('Claude Code')
    expect(row.textContent).toContain('Kiro Agent')
    fireEvent.click(row)
    expect(choose).toHaveBeenCalledTimes(1)
  })

  it('shows a connection refused for the harness with the same reason', async () => {
    // The harness changed after the page read it: the server refuses the create.
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue(EMPTY)
    vi.mocked(api.saveBotChannel).mockRejectedValue(
      new ApiError(409, 'refused', JSON.stringify({ error: 'refused', code: 'harness_without_channel_tools', harness: 'Goose' })),
    )
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-connect-slack'))
    fireEvent.change(screen.getByTestId('bot-channel-bot_token'), { target: { value: 'xoxb-1' } })
    fireEvent.change(screen.getByTestId('bot-channel-app_token'), { target: { value: 'xapp-1' } })
    fireEvent.change(screen.getByTestId('bot-channel-allow_senders'), { target: { value: 'W0177LYHHB9' } })
    fireEvent.click(screen.getByTestId('bot-channel-save'))
    expect((await screen.findByTestId('bot-channel-save-error')).textContent).toContain(
      i18nT('pages.membersPage.bot_channels_no_tools', { name: 'Momo', harness: 'Goose' }),
    )
  })

  it('creates a connection with both tokens and the owner as the only sender', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue(EMPTY)
    vi.mocked(api.saveBotChannel).mockResolvedValue(SAVED)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-connect-slack'))
    const save = screen.getByTestId('bot-channel-save') as HTMLButtonElement
    expect(save.disabled).toBe(true)
    // The dialog first offers to create the Slack app, with this Bot's manifest.
    const create = screen.getByTestId('bot-channel-create-app') as HTMLAnchorElement
    const url = new URL(create.href)
    expect(url.origin + url.pathname).toBe('https://api.slack.com/apps')
    const manifest = JSON.parse(url.searchParams.get('manifest_json') ?? '{}')
    expect(manifest.display_information.name).toBe('Momo')
    expect(manifest.settings.socket_mode_enabled).toBe(true)
    expect(manifest.oauth_config.scopes.bot).not.toContain('assistant:write')
    // Each token field says where in Slack the token is found.
    expect(screen.getByText(i18nT('pages.settings.slackWizard.bot_token_body'))).toBeTruthy()
    fireEvent.change(screen.getByTestId('bot-channel-bot_token'), { target: { value: 'xoxb-1' } })
    fireEvent.change(screen.getByTestId('bot-channel-app_token'), { target: { value: 'xapp-1' } })
    fireEvent.change(screen.getByTestId('bot-channel-allow_senders'), { target: { value: 'W0177LYHHB9' } })
    fireEvent.click(screen.getByTestId('bot-channel-save'))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalledWith('momo', 'slack', {
      member: 'momo',
      create: true,
      tokens: { bot_token: 'xoxb-1', app_token: 'xapp-1' },
      allow_senders: ['W0177LYHHB9'],
      // The channels field left empty: the Bot listens in every channel.
      allow_conversations: [],
      // The owner field starts empty.
      owner_id: '',
    }))
    expect(await screen.findByText(i18nT('pages.membersPage.bot_channels_status_restart'))).toBeTruthy()
  })

  it('removes only after the second step in the same dialog', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue(SAVED)
    vi.mocked(api.removeBotChannel).mockResolvedValue(EMPTY)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-slack'))
    fireEvent.click(screen.getByTestId('bot-channel-remove'))
    expect(api.removeBotChannel).not.toHaveBeenCalled()
    fireEvent.click(screen.getByTestId('bot-channel-remove-confirm'))
    await waitFor(() => expect(api.removeBotChannel).toHaveBeenCalledWith('momo', 'slack', 'momo', 'slack-momo'))
    expect(await screen.findByTestId('bot-channel-connect-slack')).toBeTruthy()
  })

  it('says a restart applies a remove the running host did not take, not to try again', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    // A host runs, so the page's own caption is the live one: the restart text
    // below can only be the refusal's.
    vi.mocked(api.botChannels).mockResolvedValue({ ...SAVED, live: true })
    vi.mocked(api.removeBotChannel).mockRejectedValue(
      new ApiError(500, 'raw text', JSON.stringify({ error: 'raw text', code: 'not_applied' })),
    )
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-slack'))
    fireEvent.click(screen.getByTestId('bot-channel-remove'))
    fireEvent.click(screen.getByTestId('bot-channel-remove-confirm'))
    expect(await screen.findByText(i18nT('pages.membersPage.bot_channels_restart_caption'))).toBeTruthy()
    expect(screen.queryByText(i18nT('pages.membersPage.bot_channels_err_generic'))).toBeNull()
  })

  it('edits without resending a token the person left empty', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue(SAVED)
    vi.mocked(api.saveBotChannel).mockResolvedValue(SAVED)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-slack'))
    expect((screen.getByTestId('bot-channel-bot_token') as HTMLInputElement).value).toBe('')
    fireEvent.click(screen.getByTestId('bot-channel-save'))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalled())
    // The connection it was read from: a save after another tab replaced it is refused.
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).toMatchObject({ create: false, entry: 'slack-momo', tokens: {} })
    // The channels field was not touched, so no list is sent and the stored one is kept.
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).not.toHaveProperty('allow_conversations')
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).not.toHaveProperty('owner_id')
  })

  it('offers the saved owner id and never fills it in unasked', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    vi.mocked(api.botChannels).mockResolvedValue({ ...EMPTY, saved_owner_id: 'W0OWNER11' })
    vi.mocked(api.saveBotChannel).mockResolvedValue(SAVED)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-connect-slack'))
    // The saved id is the built-in Slack's, whose workspace may not be this app's.
    const field = screen.getByTestId('bot-channel-owner_id') as HTMLInputElement
    expect(field.value).toBe('')
    // Nor is it put in the sender list: it may be another workspace's id.
    expect((screen.getByTestId('bot-channel-allow_senders') as HTMLInputElement).value).toBe('')
    expect(screen.getByText(i18nT('pages.membersPage.bot_channels_owner_hint'))).toBeTruthy()
    // A click on the label text focuses the field and fills in nothing.
    fireEvent.click(screen.getByText(i18nT('pages.membersPage.bot_channels_owner')))
    expect(field.value).toBe('')
    expect(screen.getByLabelText(i18nT('pages.membersPage.bot_channels_owner'))).toBe(field)
    fireEvent.click(screen.getByTestId('bot-channel-owner-use-saved'))
    expect(field.value).toBe('W0OWNER11')
    expect(screen.queryByTestId('bot-channel-owner-use-saved')).toBeNull()
    fireEvent.change(screen.getByTestId('bot-channel-bot_token'), { target: { value: 'xoxb-1' } })
    fireEvent.change(screen.getByTestId('bot-channel-app_token'), { target: { value: 'xapp-1' } })
    fireEvent.change(screen.getByTestId('bot-channel-allow_senders'), { target: { value: 'W0OWNER11' } })
    fireEvent.click(screen.getByTestId('bot-channel-save'))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalled())
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).toMatchObject({ owner_id: 'W0OWNER11', allow_senders: ['W0OWNER11'] })
  })

  it('shows the stored owner id on an edit, not the saved one, and sends a change or a clear', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    const owned = { ...SAVED, saved_owner_id: 'W0BUILTIN', connections: [{ ...SAVED.connections[0], owner_id: 'U0BOTOWNER' }] }
    vi.mocked(api.botChannels).mockResolvedValue(owned)
    vi.mocked(api.saveBotChannel).mockResolvedValue(owned)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-slack'))
    const field = screen.getByTestId('bot-channel-owner_id') as HTMLInputElement
    expect(field.value).toBe('U0BOTOWNER')
    fireEvent.change(field, { target: { value: '' } })
    fireEvent.click(screen.getByTestId('bot-channel-save'))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalled())
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).toMatchObject({ owner_id: '' })
  })

  it('omits channel restrictions when only their order and spacing change', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    const listed = { ...SAVED, connections: [{ ...SAVED.connections[0], allow_conversations: ['C0LISTED', 'G0PRIVATE'] }] }
    vi.mocked(api.botChannels).mockResolvedValue(listed)
    vi.mocked(api.saveBotChannel).mockResolvedValue(listed)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-slack'))
    fireEvent.change(screen.getByTestId('bot-channel-allow_conversations'), { target: { value: 'G0PRIVATE,C0LISTED' } })
    fireEvent.click(screen.getByTestId('bot-channel-save'))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalled())
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).not.toHaveProperty('allow_conversations')
  })

  it.each([null, ''])('sends no list for a stored blank id when the field is left alone or emptied (%j)', async (typed) => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    // A blank id from a hand edit: the field parses it to nothing, as it does its own text.
    // The server then keeps it, and refuses the save: the host skips a Bot with a blank id.
    const blank = { ...SAVED, connections: [{ ...SAVED.connections[0], allow_conversations: [' '] }] }
    vi.mocked(api.botChannels).mockResolvedValue(blank)
    vi.mocked(api.saveBotChannel).mockResolvedValue(blank)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-slack'))
    if (typed !== null) fireEvent.change(screen.getByTestId('bot-channel-allow_conversations'), { target: { value: typed } })
    fireEvent.click(screen.getByTestId('bot-channel-save'))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalled())
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).not.toHaveProperty('allow_conversations')
  })

  it.each([' C0LISTED ,', 'C0LISTED'])('sends no list when a stored padded id becomes %j', async (typed) => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    // The host strips each stored id, so the padding is nothing to correct.
    const padded = { ...SAVED, connections: [{ ...SAVED.connections[0], allow_conversations: [' C0LISTED '] }] }
    vi.mocked(api.botChannels).mockResolvedValue(padded)
    vi.mocked(api.saveBotChannel).mockResolvedValue(padded)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-slack'))
    fireEvent.change(screen.getByTestId('bot-channel-allow_conversations'), { target: { value: typed } })
    fireEvent.click(screen.getByTestId('bot-channel-save'))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalled())
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).not.toHaveProperty('allow_conversations')
  })

  it('sends both ids when a stored entry that holds two of them is split', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    // A hand edit put two ids in one entry: the host reads it as one id that matches no channel.
    const combined = { ...SAVED, connections: [{ ...SAVED.connections[0], allow_conversations: ['C0AAA, C0BBB'] }] }
    vi.mocked(api.botChannels).mockResolvedValue(combined)
    vi.mocked(api.saveBotChannel).mockResolvedValue(combined)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-slack'))
    fireEvent.change(screen.getByTestId('bot-channel-allow_conversations'), { target: { value: 'C0AAA C0BBB' } })
    fireEvent.click(screen.getByTestId('bot-channel-save'))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalled())
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2].allow_conversations).toEqual(['C0AAA', 'C0BBB'])
  })

  it('shows the channels the Bot listens in and saves the ones typed', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    const listed = { ...SAVED, connections: [{ ...SAVED.connections[0], allow_conversations: ['C0LISTED'] }] }
    vi.mocked(api.botChannels).mockResolvedValue(listed)
    vi.mocked(api.saveBotChannel).mockResolvedValue(listed)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-slack'))
    const field = screen.getByTestId('bot-channel-allow_conversations') as HTMLInputElement
    expect(field.value).toBe('C0LISTED')
    // The hint says an empty field is every channel, and the dialog when a save applies.
    expect(screen.getByText(i18nT('pages.membersPage.bot_channels_conversations_hint'))).toBeTruthy()
    expect(screen.getAllByText(i18nT('pages.membersPage.bot_channels_restart_caption')).length).toBeGreaterThan(0)
    fireEvent.change(field, { target: { value: 'C0LISTED, G0PRIVATE' } })
    fireEvent.click(screen.getByTestId('bot-channel-save'))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalled())
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).toMatchObject({
      create: false,
      allow_conversations: ['C0LISTED', 'G0PRIVATE'],
    })
  })

  it('over the relay asks for no token and saves once a channel id is listed', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    const relay: BotChannelsRead = { ...EMPTY, slack_transport: 'relay' }
    vi.mocked(api.botChannels).mockResolvedValue(relay)
    vi.mocked(api.saveBotChannel).mockResolvedValue({ ...SAVED, slack_transport: 'relay' })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-connect-slack'))
    expect(screen.queryByTestId('bot-channel-bot_token')).toBeNull()
    expect(screen.queryByTestId('bot-channel-app_token')).toBeNull()
    expect(screen.queryByTestId('bot-channel-create-app')).toBeNull()
    // The hint names the rule: at least one channel id, no direct messages.
    expect(screen.getByTestId('bot-channel-conversations-hint').textContent).toBe(
      i18nT('pages.membersPage.bot_channels_relay_conversations_hint'),
    )
    const save = screen.getByTestId('bot-channel-save') as HTMLButtonElement
    fireEvent.change(screen.getByTestId('bot-channel-allow_senders'), { target: { value: 'W0177LYHHB9' } })
    expect(save.disabled).toBe(true)
    fireEvent.change(screen.getByTestId('bot-channel-allow_conversations'), { target: { value: 'D0DM' } })
    expect(save.disabled).toBe(true)
    fireEvent.change(screen.getByTestId('bot-channel-allow_conversations'), { target: { value: 'D0DM, C0MOMO' } })
    expect(save.disabled).toBe(false)
    fireEvent.click(save)
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalledWith('momo', 'slack', {
      member: 'momo',
      create: true,
      tokens: {},
      allow_senders: ['W0177LYHHB9'],
      allow_conversations: ['D0DM', 'C0MOMO'],
      owner_id: '',
    }))
  })

  it('shows the relay refusal as a channel id rule', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    const { ApiError } = await import('../../api/apiError')
    vi.mocked(api.botChannels).mockResolvedValue({ ...EMPTY, slack_transport: 'relay' })
    vi.mocked(api.saveBotChannel).mockRejectedValue(
      new ApiError(400, 'refused', JSON.stringify({ error: 'refused', code: 'relay_needs_channel' })),
    )
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-connect-slack'))
    fireEvent.change(screen.getByTestId('bot-channel-allow_senders'), { target: { value: 'W0177LYHHB9' } })
    fireEvent.change(screen.getByTestId('bot-channel-allow_conversations'), { target: { value: 'C0MOMO' } })
    fireEvent.click(screen.getByTestId('bot-channel-save'))
    expect((await screen.findByTestId('bot-channel-save-error')).textContent).toContain(
      i18nT('pages.membersPage.bot_channels_err_relay_channel'),
    )
  })

  it('on socket mode says a token-less connection needs tokens and asks for both', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    const bare = { ...SAVED, slack_transport: 'socket' as const, connections: [{
      ...SAVED.connections[0], restart_needed: false, has_bot_token: false, has_app_token: false, needs_tokens: true,
      allow_conversations: ['C0MOMO'],
    }] }
    vi.mocked(api.botChannels).mockResolvedValue(bare)
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    const row = await screen.findByTestId('bot-channel-slack')
    expect(row.textContent).toContain(i18nT('pages.membersPage.bot_channels_status_needs_tokens'))
    fireEvent.click(row)
    const save = screen.getByTestId('bot-channel-save') as HTMLButtonElement
    expect(save.disabled).toBe(true)
    fireEvent.change(screen.getByTestId('bot-channel-bot_token'), { target: { value: 'xoxb-1' } })
    expect(save.disabled).toBe(true)
    fireEvent.change(screen.getByTestId('bot-channel-app_token'), { target: { value: 'xapp-1' } })
    expect(save.disabled).toBe(false)
  })
})


describe('BotChannelsSection under listening rules', () => {
  it.each([
    ['shared_all', 'Not connected: Nana also listens in all channels. Turn that off for one of the two Bots.'],
    ['shared_direct_messages', 'Not connected: Nana also takes direct messages. Turn that off for one of the two Bots.'],
  ] as const)('names the other Bot on a refused row, never the shared line (%s)', async (refused, text) => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    const connection = { ...SAVED.connections[0], restart_needed: false, refused, refused_bot: 'Nana', shared_with: ['Nana'] }
    vi.mocked(api.botChannels).mockResolvedValue({ ...SAVED, connections: [connection] })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    const row = await screen.findByTestId('bot-channel-slack')
    expect(row.textContent).toContain(text)
  })

  it.each([false, true])('offers no sender or channel field on an entry that stores rules, and saves its token or owner id (relay %s)', async (relay) => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    const connection = { ...SAVED.connections[0], allow_senders: [], allow_conversations: [], listen_rules: true, listen_state: 'off' as const }
    vi.mocked(api.botChannels).mockResolvedValue({ ...SAVED, ...(relay ? { slack_transport: 'relay' as const } : {}), connections: [connection] })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-slack'))
    expect(screen.queryByTestId('bot-channel-allow_senders')).toBeNull()
    expect(screen.queryByTestId('bot-channel-allow_conversations')).toBeNull()
    expect(screen.getByTestId('bot-channel-listen-rules')).toBeTruthy()
    expect((screen.getByTestId('bot-channel-save') as HTMLButtonElement).disabled).toBe(false)
  })

  it('keeps asking for a sender on a legacy entry with none', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    const connection = { ...SAVED.connections[0], allow_senders: [] }
    vi.mocked(api.botChannels).mockResolvedValue({ ...SAVED, connections: [connection] })
    renderWithProviders(<BotChannelsSection slug="momo" member="momo" name="Momo" />)
    fireEvent.click(await screen.findByTestId('bot-channel-slack'))
    expect((screen.getByTestId('bot-channel-save') as HTMLButtonElement).disabled).toBe(true)
  })
})
