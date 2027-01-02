// The Bot card's Channels tab (BotChannelsTab, `bot_channels_tab` preview). Off, the
// card is as before: four tabs and the Channels group on the Profile tab. On, the
// group is gone from the Profile tab and the Channels tab lists what the API
// returns; a row opens the connection's page over the card, by mouse or keyboard,
// and each edit on it sends only the ids it adds or removes.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { MemberRosterRow } from '../../api/client'
import { api } from '../../api/client'
import type { BotChannelsRead } from '../../api/client/agents'
import { renderWithProviders } from '../../test/helpers'
import { ApiError } from '../../api/apiError'
import { i18nT } from '../../i18n/t'
import { PREVIEW_BOT_CHANNELS_TAB, PREVIEW_MCP_EVENTS, PREVIEW_SLACK_V2, PREVIEW_WECOM_V2, setPreviewFlag } from '../../utils/previewFlags'
import CrewProfilePanel from './CrewProfilePanel'
import BotChannelsTab from './BotChannelsTab'

vi.mock('../../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../../api/client')>()
  return {
    ...mod,
    api: { ...mod.api, botChannels: vi.fn(), saveBotChannel: vi.fn(), removeBotChannel: vi.fn(), restartBotChannel: vi.fn(), restartGateway: vi.fn() },
  }
})
vi.mock('../../components/crew/CrewMonitoredAvatar', () => ({ default: () => <span data-testid="avatar-stub" /> }))
vi.mock('./CrewHeldLimits', () => ({ default: () => null }))

const SLACK = {
  entry: 'slack-momo', server: 'slack-momo', channel_type: 'slack', managed: true, valid: true,
  allow_senders: ['U0ANA0001', 'U0RAJ0001'], allow_conversations: ['C0REL0001', 'C0OPS0001'],
  restart_needed: false, has_bot_token: true, has_app_token: true,
  senders: [
    { id: 'U0ANA0001', name: 'Ana', role: 'member', status: 'applied' as const },
    { id: 'U0RAJ0001', name: '', role: 'guest', status: 'not_shared' as const },
  ],
}
const WECOM = {
  entry: 'wecom-momo', server: 'wecom-momo', channel_type: 'wecom', managed: true, valid: true,
  allow_senders: ['zhangsan'], restart_needed: false, has_bot_id: true, has_secret: true,
}
const READ: BotChannelsRead = { preview: true, live: true, channel_types: ['slack', 'wecom'], connections: [SLACK, WECOM] }

const member = { name: 'momo', slug: 'momo', bound: true, slot_key: 'member-momo', running: false, kiro_agent: 'kirocrew', workspace: '', memory_store: 'default', model: '' } as MemberRosterRow

function card() {
  return renderWithProviders(
    <CrewProfilePanel
      member={member}
      running={false}
      automation={null}
      description=""
      memoryLabel=""
      schedules={[]}
      schedulesLoading={false}
      nowTs={0}
      newScheduleBody={null}
      sessionsBody={null}
      notesBody={null}
      channelsBody={<div data-testid="old-channels-group">old group</div>}
      channelsTabBody={<BotChannelsTab slug="momo" member="momo" name="Momo" />}
      initialTab="profile"
      onClose={vi.fn()}
      onEdit={vi.fn()}
      onOpenFiles={vi.fn()}
      onOpenSchedule={vi.fn()}
      onRequestBack={(proceed: () => void) => proceed()}
    />,
  )
}

const tabNames = () => within(screen.getByRole('tablist', { name: 'Profile' })).getAllByRole('tab').map((t) => t.getAttribute('title'))

beforeEach(() => {
  localStorage.clear()
  vi.mocked(api.botChannels).mockReset().mockResolvedValue(READ)
  vi.mocked(api.saveBotChannel).mockReset().mockResolvedValue(READ)
  vi.mocked(api.removeBotChannel).mockReset()
  setPreviewFlag(PREVIEW_MCP_EVENTS, true)
  setPreviewFlag(PREVIEW_SLACK_V2, true)
  setPreviewFlag(PREVIEW_WECOM_V2, true)
})
afterEach(() => {
  for (const flag of [PREVIEW_BOT_CHANNELS_TAB, PREVIEW_MCP_EVENTS, PREVIEW_SLACK_V2, PREVIEW_WECOM_V2]) setPreviewFlag(flag, false)
})

describe('the Channels tab preview', () => {
  it('off: four tabs, and the Channels group stays on the Profile tab', () => {
    card()
    expect(tabNames()).toEqual(['Sessions', 'Schedules', 'Goals', 'Profile'])
    expect(screen.getByTestId('old-channels-group')).toBeInTheDocument()
  })

  it('on: a Channels tab before Profile, and the Profile tab has no Channels group', () => {
    setPreviewFlag(PREVIEW_BOT_CHANNELS_TAB, true)
    card()
    expect(tabNames()).toEqual(['Sessions', 'Schedules', 'Goals', 'Channels', 'Profile'])
    expect(screen.queryByTestId('old-channels-group')).toBeNull()
  })

  it('on: the tab lists the connections the API returns, then the add rows', async () => {
    setPreviewFlag(PREVIEW_BOT_CHANNELS_TAB, true)
    vi.mocked(api.botChannels).mockResolvedValue({ ...READ, connections: [SLACK] })
    card()
    fireEvent.click(screen.getByRole('tab', { name: 'Channels' }))
    const list = await screen.findByTestId('bot-channels-tab-list')
    const rows = within(list).getAllByRole('button')
    expect(rows.map((r) => r.getAttribute('data-testid'))).toEqual(['bot-channel-slack', 'bot-channel-connect-wecom'])
    expect(api.botChannels).toHaveBeenCalledWith('momo', 'momo')
  })

  it('on: with nothing connected the add rows are the whole list', async () => {
    setPreviewFlag(PREVIEW_BOT_CHANNELS_TAB, true)
    vi.mocked(api.botChannels).mockResolvedValue({ ...READ, connections: [] })
    card()
    fireEvent.click(screen.getByRole('tab', { name: 'Channels' }))
    const list = await screen.findByTestId('bot-channels-tab-list')
    expect(within(list).getAllByRole('button').map((r) => r.getAttribute('data-testid')))
      .toEqual(['bot-channel-connect-slack', 'bot-channel-connect-wecom'])
  })
})

describe('a connection page', () => {
  beforeEach(() => setPreviewFlag(PREVIEW_BOT_CHANNELS_TAB, true))

  async function openSlack() {
    const user = userEvent.setup()
    card()
    await user.click(screen.getByRole('tab', { name: 'Channels' }))
    const row = await screen.findByTestId('bot-channel-slack')
    // By keyboard: the row is a button, Enter opens its page.
    row.focus()
    await user.keyboard('{Enter}')
    return { user, page: await screen.findByTestId('bot-channel-page') }
  }

  it('opens by keyboard and shows one list of people and the channels, as saved', async () => {
    const { page } = await openSlack()
    const people = within(page).getByTestId('bot-channel-people')
    expect(within(people).getByText('Ana')).toBeInTheDocument()
    // The role alone, never why the built-in Slack could or could not set it.
    expect(people.textContent).toContain('U0ANA0001 · Member')
    expect(people.textContent).not.toContain(i18nT('pages.membersPage.bot_channels_sender_not_shared'))
    expect(within(people).getByText('U0RAJ0001')).toBeInTheDocument()
    // No separate direct message rule: one list covers both.
    expect(page.textContent).not.toMatch(/direct message/i)
    const channels = within(page).getByTestId('bot-channel-channels')
    expect(within(channels).getByText('C0REL0001')).toBeInTheDocument()
    expect(within(channels).getByRole('radio', { name: 'Chosen channels' })).toHaveAttribute('aria-checked', 'true')
  })

  it('adding a person sends only that id', async () => {
    const { user, page } = await openSlack()
    await user.click(within(page).getByTestId('bot-channel-add-person'))
    const dialog = await screen.findByTestId('bot-channel-person-dialog')
    await user.type(within(dialog).getByTestId('bot-channel-person-dialog-input'), 'U0KIM0001')
    await user.click(within(dialog).getByTestId('bot-channel-person-dialog-save'))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalledTimes(1))
    expect(api.saveBotChannel).toHaveBeenCalledWith('momo', 'slack', {
      member: 'momo', create: false, entry: 'slack-momo', tokens: {}, add_senders: ['U0KIM0001'],
    })
  })

  it('removing a person or a channel sends only that id', async () => {
    const { user, page } = await openSlack()
    await user.click(within(page).getByRole('button', { name: i18nT('pages.membersPage.bot_channels_remove_item', { name: 'Ana' }) }))
    await user.click(within(page).getByRole('button', { name: i18nT('pages.membersPage.bot_channels_remove_item', { name: 'C0OPS0001' }) }))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalledTimes(2))
    const bodies = vi.mocked(api.saveBotChannel).mock.calls.map(([, , body]) => body)
    expect(bodies).toEqual([
      { member: 'momo', create: false, entry: 'slack-momo', tokens: {}, remove_senders: ['U0ANA0001'] },
      { member: 'momo', create: false, entry: 'slack-momo', tokens: {}, remove_conversations: ['C0OPS0001'] },
    ])
  })

  it('the last channel has no remove button, and All channels asks first', async () => {
    vi.mocked(api.botChannels).mockResolvedValue({ ...READ, connections: [{ ...SLACK, allow_conversations: ['C0REL0001'] }] })
    const { user, page } = await openSlack()
    expect(within(page).queryByRole('button', { name: i18nT('pages.membersPage.bot_channels_remove_item', { name: 'C0REL0001' }) })).toBeNull()
    await user.click(within(page).getByRole('radio', { name: 'All channels' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toContain(i18nT('pages.membersPage.bot_channels_all_title'))
    expect(api.saveBotChannel).not.toHaveBeenCalled()
    await user.click(within(dialog).getByRole('button', { name: 'All channels' }))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).toEqual({
      member: 'momo', create: false, entry: 'slack-momo', tokens: {}, allow_conversations: [],
    })
  })

  it.each(['active', 'off', 'waiting', 'relay', 'unreadable'] as const)('a Slack connection that stores listening rules (%s) offers no list edit and says what it hears', async (state) => {
    const connection = { ...SLACK, allow_senders: [], senders: [], restart_needed: true, listen_rules: true, listen_state: state }
    vi.mocked(api.botChannels).mockResolvedValue({ ...READ, live: true, connections: [connection] })
    card()
    fireEvent.click(screen.getByRole('tab', { name: 'Channels' }))
    const row = await screen.findByTestId('bot-channel-slack')
    fireEvent.click(row)
    const page = await screen.findByTestId('bot-channel-page')
    const note = i18nT(`pages.membersPage.bot_channels_listen_rules_${state}`).replace(/<\/?(?:docs|dev|about)>/g, '')
    expect(within(page).getByTestId('bot-channel-listen-rules')).toHaveTextContent(note)
    // A person or a channel added here would replace the stored rules: no editor, no way in.
    for (const id of ['bot-channel-people', 'bot-channel-channels', 'bot-channel-add-person', 'bot-channel-add-channel']) {
      expect(within(page).queryByTestId(id)).toBeNull()
    }
    // Only the gateway restart the note names helps rules that are not running.
    expect(within(page).queryByRole('button', { name: /Restart Slack connection/ }) !== null).toBe(state === 'active')
  })

  it('a Slack connection listing nobody says it hears nobody', async () => {
    vi.mocked(api.botChannels).mockResolvedValue({ ...READ, connections: [{ ...SLACK, allow_senders: [], senders: [] }] })
    card()
    fireEvent.click(screen.getByRole('tab', { name: 'Channels' }))
    const row = await screen.findByTestId('bot-channel-slack')
    expect(row.textContent).toContain(i18nT('pages.membersPage.bot_channels_hears_nobody'))
    fireEvent.click(row)
    const page = await screen.findByTestId('bot-channel-page')
    expect(within(page).getByTestId('bot-channel-people-none')).toHaveTextContent(i18nT('pages.membersPage.bot_channels_people_none'))
  })

  it('a WeCom row opens a page with its people and no channels', async () => {
    const user = userEvent.setup()
    card()
    await user.click(screen.getByRole('tab', { name: 'Channels' }))
    await user.click(await screen.findByTestId('bot-channel-wecom'))
    const page = await screen.findByTestId('bot-channel-page')
    expect(within(page).getByText('zhangsan')).toBeInTheDocument()
    expect(within(page).queryByTestId('bot-channel-channels')).toBeNull()
  })

  it('the status row opens Connection settings: tokens, restart and remove', async () => {
    const { user, page } = await openSlack()
    await user.click(within(page).getByTestId('bot-channel-page-status'))
    const settings = await screen.findByTestId('bot-channel-settings-page')
    expect(within(settings).getByTestId('bot-channel-token-bot_token')).toHaveTextContent(i18nT('pages.membersPage.bot_channels_saved'))
    expect(within(settings).getByTestId('bot-channel-restart-slack')).toBeInTheDocument()
    expect(within(settings).getByTestId('bot-channel-remove')).toBeInTheDocument()
  })
})

describe('round-one review cases', () => {
  beforeEach(() => setPreviewFlag(PREVIEW_BOT_CHANNELS_TAB, true))

  async function openSlack(read: BotChannelsRead) {
    vi.mocked(api.botChannels).mockResolvedValue(read)
    const user = userEvent.setup()
    card()
    await user.click(screen.getByRole('tab', { name: 'Channels' }))
    await user.click(await screen.findByTestId('bot-channel-slack'))
    return { user, page: await screen.findByTestId('bot-channel-page') }
  }

  it('nobody listed while the saved settings wait says it takes effect later', async () => {
    const { page } = await openSlack({ ...READ, connections: [{ ...SLACK, allow_senders: [], senders: [], restart_needed: true }] })
    expect(within(page).getByTestId('bot-channel-people-none')).toHaveTextContent(i18nT('pages.membersPage.bot_channels_people_none_pending'))
  })

  it('over the relay a connection with no channel can add one', async () => {
    const { page } = await openSlack({ ...READ, slack_transport: 'relay', connections: [{ ...SLACK, allow_conversations: [] }] })
    expect(within(page).getByTestId('bot-channel-add-channel')).toBeInTheDocument()
    expect(within(page).queryByRole('radio', { name: 'All channels' })).toBeNull()
  })

  it('Add person says what a listed sender and * may do, as the Profile dialog does', async () => {
    const { user, page } = await openSlack(READ)
    await user.click(within(page).getByTestId('bot-channel-add-person'))
    const dialog = await screen.findByTestId('bot-channel-person-dialog')
    expect(dialog.textContent).toContain(i18nT('pages.membersPage.bot_channels_senders_trust_hint', { trust: i18nT('components.approvalModePicker.trust_label') }))
    expect(dialog.textContent).toContain(i18nT('pages.membersPage.bot_channels_senders_bot_limit_hint'))
  })

  it.each([
    { proves_live: true, state: {}, shown: true },
    { proves_live: true, state: { held: 'preview_off' as const }, shown: true },
    { proves_live: false, state: {}, shown: false },
    { proves_live: true, state: { denied: true }, shown: false },
  ])('the WeCom Trust note follows the Profile dialog, on the tab, the page and Add person: %o', async ({ proves_live, state, shown }) => {
    const hint = i18nT('pages.membersPage.bot_channels_wecom_senders_trust_hint', { trust: i18nT('components.approvalModePicker.trust_label') })
    vi.mocked(api.botChannels).mockResolvedValue({
      ...READ, proves_live, connections: [{ ...WECOM, ...state, refused_senders: [{ id: 'lisi', at: 1_798_200_000 }] }],
    })
    const user = userEvent.setup()
    card()
    await user.click(screen.getByRole('tab', { name: 'Channels' }))
    const list = await screen.findByTestId('bot-channels-tab-list')
    expect(list.textContent?.includes(hint)).toBe(shown)
    await user.click(within(list).getByTestId('bot-channel-wecom'))
    const page = await screen.findByTestId('bot-channel-page')
    expect(page.textContent?.includes(hint)).toBe(shown)
    await user.click(within(page).getByTestId('bot-channel-add-person'))
    const dialog = await screen.findByTestId('bot-channel-person-dialog')
    expect(dialog.textContent?.includes(hint)).toBe(shown)
    // Turned off now, the save is refused: no note before it.
    act(() => setPreviewFlag(PREVIEW_WECOM_V2, false))
    expect(document.body.textContent).not.toContain(hint)
  })

  it('All channels asks with a line saying what it clears', async () => {
    const { user, page } = await openSlack(READ)
    await user.click(within(page).getByRole('radio', { name: 'All channels' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toContain(i18nT('pages.membersPage.bot_channels_all_body'))
  })

  it('both tokens go in one save', async () => {
    const { user, page } = await openSlack({ ...READ, connections: [{ ...SLACK, has_bot_token: false, has_app_token: false, needs_tokens: true }] })
    await user.click(within(page).getByTestId('bot-channel-page-status'))
    const settings = await screen.findByTestId('bot-channel-settings-page')
    await user.click(within(settings).getByTestId('bot-channel-token-bot_token'))
    const dialog = await screen.findByTestId('bot-channel-token-dialog')
    await user.type(within(dialog).getByTestId('bot-channel-token-dialog-bot_token'), 'xoxb-2')
    expect(within(dialog).getByTestId('bot-channel-token-dialog-save')).toBeDisabled()
    await user.type(within(dialog).getByTestId('bot-channel-token-dialog-app_token'), 'xapp-2')
    await user.click(within(dialog).getByTestId('bot-channel-token-dialog-save'))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).toEqual({
      member: 'momo', create: false, entry: 'slack-momo', tokens: { bot_token: 'xoxb-2', app_token: 'xapp-2' },
    })
  })

  it('Enter in the token dialog saves', async () => {
    const { user, page } = await openSlack(READ)
    await user.click(within(page).getByTestId('bot-channel-page-status'))
    await user.click(within(await screen.findByTestId('bot-channel-settings-page')).getByTestId('bot-channel-token-app_token'))
    const dialog = await screen.findByTestId('bot-channel-token-dialog')
    await user.type(within(dialog).getByTestId('bot-channel-token-dialog-app_token'), 'xapp-3{Enter}')
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.saveBotChannel).mock.calls[0][2]).toMatchObject({ tokens: { app_token: 'xapp-3' } })
  })

  it('a removal written but not applied stays said on the tab', async () => {
    vi.mocked(api.removeBotChannel).mockRejectedValueOnce(new ApiError(409, 'not applied', JSON.stringify({ code: 'not_applied' })))
    const { user, page } = await openSlack(READ)
    vi.mocked(api.botChannels).mockResolvedValue({ ...READ, connections: [WECOM] })
    await user.click(within(page).getByTestId('bot-channel-page-status'))
    await user.click(within(await screen.findByTestId('bot-channel-settings-page')).getByTestId('bot-channel-remove'))
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Remove connection' }))
    expect(await screen.findByTestId('bot-channels-tab-notice')).toHaveTextContent(i18nT('pages.membersPage.bot_channels_restart_caption'))
  })

  it('a save written but not running reads the connections again', async () => {
    const { user, page } = await openSlack(READ)
    vi.mocked(api.saveBotChannel).mockRejectedValueOnce(new ApiError(409, 'not applied', JSON.stringify({ code: 'not_applied' })))
    const reads = vi.mocked(api.botChannels).mock.calls.length
    await user.click(within(page).getByRole('button', { name: i18nT('pages.membersPage.bot_channels_remove_item', { name: 'Ana' }) }))
    await waitFor(() => expect(vi.mocked(api.botChannels).mock.calls.length).toBeGreaterThan(reads))
  })
})

describe('connecting', () => {
  beforeEach(() => setPreviewFlag(PREVIEW_BOT_CHANNELS_TAB, true))

  it('a new Slack connection is saved with nobody listed', async () => {
    const user = userEvent.setup()
    vi.mocked(api.botChannels).mockResolvedValue({ ...READ, connections: [] })
    vi.mocked(api.saveBotChannel).mockResolvedValue({ ...READ, connections: [{ ...SLACK, allow_senders: [], senders: [], allow_conversations: [] }] })
    card()
    await user.click(screen.getByRole('tab', { name: 'Channels' }))
    await user.click(await screen.findByTestId('bot-channel-connect-slack'))
    const page = await screen.findByTestId('bot-channel-connect-page')
    await user.type(within(page).getByTestId('bot-channel-connect-bot_token'), 'xoxb-1')
    await user.type(within(page).getByTestId('bot-channel-connect-app_token'), 'xapp-1')
    await user.click(within(page).getByTestId('bot-channel-connect-save'))
    await waitFor(() => expect(api.saveBotChannel).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.saveBotChannel).mock.calls[0]).toEqual(['momo', 'slack', {
      member: 'momo', create: true, tokens: { bot_token: 'xoxb-1', app_token: 'xapp-1' }, allow_senders: [],
    }])
    // It lands on the new connection's own page.
    expect(await screen.findByTestId('bot-channel-page')).toBeInTheDocument()
  })
})
