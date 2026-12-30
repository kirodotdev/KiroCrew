import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within, cleanup } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider, useQuery, useQueryClient } from '@tanstack/react-query'
import type { MemberRosterRow } from '../../api/client'
import { createTestStore } from '../../test/helpers'

/* The crewmate's own settings, behind ONE Settings row on its profile card's
 * Profile tab. The row reads the current picks; tapping it pushes the Settings
 * page (an iOS-style group of rows) over the card through the card's
 * `ProfilePagePushContext`, and each picker row there pushes a single-choice
 * page one level deeper. What is pinned here:
 *   - the card shows the row alone: no group, no form control, until it is tapped;
 *   - the row reads the stored values (an unset permission reads as Trust, the
 *     default the thread opens in) and the picker page checks the same one;
 *   - each pick writes the crew record AND the live DM slot, so the open thread
 *     follows at once; the picker page stays open, check mark moved;
 *   - "Inherited" goes over the wire as '' (the record's inherit spelling);
 *   - the group has no dashboard lock switch.
 * The card is stood in for by a fake push with two hosts (depth 0: the group,
 * depth 1: the picker); the pages are portalled into them, so the test reads
 * them like the card would show them. */

const mockApi = vi.hoisted(() => ({
  updateKirocrewAgent: vi.fn(),
  chatMode: vi.fn(),
  chatSlotModel: vi.fn(),
  chatSlotReasoningEffort: vi.fn(),
  chatSlotAutocompact: vi.fn(),
  setChatSlotAutocompact: vi.fn(),
  agentResolvedModel: vi.fn(),
  harnessModels: vi.fn(),
  memberDashboard: vi.fn(),
  kirocrewConfig: vi.fn(),
  botChannels: vi.fn(),
}))
vi.mock('../../api/client', () => ({ api: mockApi }))
const modelsState = vi.hoisted(() => ({ isDegraded: false }))
vi.mock('../../hooks/useAvailableModels', () => ({
  useAvailableModelsQuery: () => {
    const data = [{ name: 'auto' }, { name: 'claude-opus-5' }, { name: 'claude-haiku-4' }]
    return { data, isDegraded: modelsState.isDegraded, error: null }
  },
}))

import CrewProfileSettings from './CrewProfileSettings'
import { ProfilePagePushContext, type ProfilePagePush } from './CrewProfilePanel'
import { isTrustRootTarget } from '../../guide/findTargetPolicy'
import { ApiError } from '../../api/apiError'
import { MEMBERS_ROSTER_QUERY_KEY } from '../../api/membersQuery'
import { PREVIEW_MCP_EVENTS, PREVIEW_SLACK_V2, PREVIEW_WECOM_V2, setPreviewFlag } from '../../utils/previewFlags'
import { i18next } from '../../i18n/all'

let lastQc: QueryClient
let hosts: [HTMLDivElement, HTMLDivElement]
let push: ProfilePagePush & { open: ReturnType<typeof vi.fn>; close: ReturnType<typeof vi.fn> }

const member = (overrides: Partial<MemberRosterRow> = {}): MemberRosterRow => ({
  name: 'oncall', slug: 'oncall', slot_key: 'member-oncall', running: false, model: '',
  ...overrides,
} as MemberRosterRow)

function setup(m: MemberRosterRow, slotKey: string | null = 'member-oncall', waiting = false, { openGroup = true, openSetting, onSettingOpened }: { openGroup?: boolean; openSetting?: 'acp_backend'; onSettingOpened?: () => void } = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  qc.setQueryData(MEMBERS_ROSTER_QUERY_KEY, [m])
  lastQc = qc
  hosts = [document.createElement('div'), document.createElement('div')]
  hosts[0].setAttribute('data-testid', 'page-host-0')
  hosts[1].setAttribute('data-testid', 'page-host-1')
  document.body.append(...hosts)
  push = { open: vi.fn(), close: vi.fn(), host: hosts[0], hosts }
  const store = createTestStore()
  const tree = (row: MemberRosterRow, p: ProfilePagePush = push) => (
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ProfilePagePushContext.Provider value={p}>
          <CrewProfileSettings member={row} slotKey={slotKey} waiting={waiting} openSetting={openSetting} onSettingOpened={onSettingOpened} />
        </ProfilePagePushContext.Provider>
      </Provider>
    </QueryClientProvider>
  )
  const r = render(tree(m))
  // Most cases read the Settings page: open it the way the person does.
  if (openGroup) fireEvent.click(settingsRow())
  return {
    /** The roster re-read the host would hand down after a save elsewhere. */
    rerender: (next: MemberRosterRow) => r.rerender(tree(next)),
    /** A new context value from the card (a host mounted), same callbacks. */
    rerenderPush: (p: ProfilePagePush) => r.rerender(tree(m, p)),
  }
}
const settingsRow = () => screen.getByTestId('crew-profile-settings-row')
const group = () => within(hosts[0]).getByTestId('crew-profile-settings')
const row = (key: string) => within(group()).getByTestId(`crew-profile-setting-${key}`)
const rowValue = (key: string) => within(group()).getByTestId(`crew-profile-setting-${key}-value`)
const page = (key: string) => within(hosts[1]).getByTestId(`crew-profile-setting-page-${key}`)
const open = (key: string) => { fireEvent.click(row(key)); return page(key) }
/** Open the setting's page and pick one option by its label. */
const pick = (key: string, option: string | RegExp) => fireEvent.click(within(open(key)).getByRole('radio', { name: option }))
const checked = (key: string) => within(page(key)).getByRole('radio', { checked: true })

beforeEach(() => {
  vi.clearAllMocks()
  mockApi.botChannels.mockReset()
  modelsState.isDegraded = false
  mockApi.memberDashboard.mockResolvedValue({})
  mockApi.updateKirocrewAgent.mockResolvedValue({ ok: true })
  mockApi.chatMode.mockResolvedValue({ ok: true })
  mockApi.chatSlotModel.mockResolvedValue({ ok: true })
  mockApi.chatSlotReasoningEffort.mockResolvedValue({ ok: true })
  mockApi.chatSlotAutocompact.mockResolvedValue({ pct: null, global_pct: 70, min: 5, max: 90 })
  mockApi.agentResolvedModel.mockResolvedValue({ model: 'claude-opus-5' })
  mockApi.kirocrewConfig.mockResolvedValue({ dashboard: {} })
  mockApi.harnessModels.mockResolvedValue([{ model_name: 'auto' }, { model_name: 'sonnet-cc' }])
})
afterEach(() => { cleanup(); hosts?.forEach((h) => h.remove()) })

describe('CrewProfileSettings row and group', () => {
  it('shows one Settings row on the card, reading the ceiling and the model', () => {
    setup(member({ model: 'claude-opus-5', reasoning_effort: 'high' }), 'member-oncall', false, { openGroup: false })
    expect(settingsRow()).toHaveTextContent('Settings')
    expect(settingsRow()).toHaveTextContent('Trust · claude-opus-5')
    // Not the worker pick: "Same as oncall" beside oncall's own card read as a riddle.
    expect(settingsRow()).not.toHaveTextContent('Same as')
    expect(settingsRow()).toHaveAccessibleName('Settings')
    // The reading on screen is what a screen reader hears too.
    expect(settingsRow()).toHaveAccessibleDescription('Trust · claude-opus-5')
    // Nothing is pushed until the row is tapped. (The group paints into the
    // depth-0 host whenever the card provides one; the real card mounts that
    // host only while a page is pushed, which CrewProfilePanel.test.tsx pins.)
    expect(push.open).not.toHaveBeenCalled()
    expect(within(hosts[0]).queryByTestId('crew-profile-setting-approval_mode')).not.toBeNull()
    expect(hosts[1]).toBeEmptyDOMElement()
  })

  it('pushes the Settings page over the card, and renders the group into its host', () => {
    setup(member())
    expect(push.open).toHaveBeenCalledWith('Settings', expect.any(Function), 0)
    expect(within(hosts[0]).getByTestId('crew-profile-settings')).toBeInTheDocument()
    expect(hosts[1]).toBeEmptyDOMElement()
  })

  it('is one group of rows, each reading its value, with no form control', () => {
    setup(member({ model: 'claude-opus-5', reasoning_effort: 'high' }))
    expect(rowValue('approval_mode')).toHaveTextContent('Trust')
    expect(rowValue('model')).toHaveTextContent('claude-opus-5')
    expect(rowValue('reasoning_effort')).toHaveTextContent('High')
    expect(rowValue('worker_model')).toHaveTextContent('Same as oncall')
    expect(rowValue('worker_reasoning_effort')).toHaveTextContent('Same level as oncall')
    // The pickers are doors (buttons that push a page), never selects.
    expect(group().querySelector('select, [role="combobox"], [role="listbox"]')).toBeNull()
  })

  it('pushes the picker one level deeper, titled with the row', () => {
    setup(member())
    open('approval_mode')
    expect(push.open).toHaveBeenLastCalledWith('Permissions', expect.any(Function), 1)
    expect(within(hosts[1]).getByRole('radiogroup', { name: 'Permissions' })).toBeInTheDocument()
  })

  it('hands the picker back when the card pops it, so the next open starts clean', () => {
    setup(member())
    open('model')
    const onPop = push.open.mock.calls[1][1] as () => void
    expect(push.open).toHaveBeenCalledTimes(2)
    act(() => onPop())
    open('approval_mode')
    expect(push.open).toHaveBeenLastCalledWith('Permissions', expect.any(Function), 1)
  })

  it('drops an open picker with the group when the card pops the Settings page', () => {
    setup(member())
    open('model')
    const popGroup = push.open.mock.calls[0][1] as () => void
    act(() => popGroup())
    // The row is back on the card; reopening starts at the group, no picker over it.
    push.open.mockClear()
    fireEvent.click(settingsRow())
    expect(push.open).toHaveBeenCalledTimes(1)
    expect(push.open).toHaveBeenCalledWith('Settings', expect.any(Function), 0)
  })

  it('does not re-push when the card hands down a new push object with the same callbacks', () => {
    // The card's context value changes whenever a host mounts; only `open` /
    // `close` are stable. An effect keyed on the object would re-run `open`
    // and rebuild the level with the wrong opener.
    const { rerenderPush } = setup(member())
    open('model')
    expect(push.open).toHaveBeenCalledTimes(2)
    rerenderPush({ ...push, hosts: [hosts[0], hosts[1]] })
    expect(push.open).toHaveBeenCalledTimes(2)
  })

  it('moves between options with the arrow keys, one Tab stop on the checked one, and never picks by moving', () => {
    setup(member({ approval_mode: 'trust_reads' }))
    const p = open('approval_mode')
    const [normal, reads, trust] = within(p).getAllByRole('radio')
    expect(reads).toHaveAttribute('tabindex', '0')
    expect(normal).toHaveAttribute('tabindex', '-1')
    reads.focus()
    fireEvent.keyDown(reads, { key: 'ArrowDown' })
    expect(document.activeElement).toBe(trust)
    fireEvent.keyDown(trust, { key: 'ArrowDown' })
    expect(document.activeElement).toBe(normal)
    fireEvent.keyDown(normal, { key: 'End' })
    expect(document.activeElement).toBe(trust)
    fireEvent.keyDown(trust, { key: 'Home' })
    expect(document.activeElement).toBe(normal)
    expect(mockApi.updateKirocrewAgent).not.toHaveBeenCalled()
  })

  it('keeps the notices under the group while no picker is open', () => {
    modelsState.isDegraded = true
    setup(member())
    expect(within(group()).getByTestId('crew-profile-settings-models-error')).not.toBeEmptyDOMElement()
  })
})

describe('CrewProfileSettings auto-compact', () => {
  it('reads Inherited when the record holds 0, and says which threshold that is', async () => {
    setup(member({ autocompact_pct: 0 }))
    expect(rowValue('autocompact_pct')).toHaveTextContent('Inherited')
    const p = open('autocompact_pct')
    await waitFor(() => expect(p).toHaveTextContent('Follows the default in Settings → Chat, now 70%'))
  })

  it('writes the picked percent as a number to the record and leaves the thread alone', async () => {
    setup(member())
    pick('autocompact_pct', '30%')
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { autocompact_pct: 30 }))
    expect(rowValue('autocompact_pct')).toHaveTextContent('30%')
    expect(lastQc.getQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY)?.[0].autocompact_pct).toBe(30)
    expect(mockApi.chatSlotModel).not.toHaveBeenCalled()
  })

  it('sends Inherited as 0', async () => {
    setup(member({ autocompact_pct: 40 }))
    expect(rowValue('autocompact_pct')).toHaveTextContent('40%')
    // The option's name carries its hint, so match its label at the start.
    pick('autocompact_pct', /^Inherited/)
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { autocompact_pct: 0 }))
  })

  it('names the harness, not the global, when the thread runs on one that compacts on its own', async () => {
    mockApi.chatSlotAutocompact.mockResolvedValue({ pct: null, agent_pct: 40, global_pct: 70, harness_managed: 'kas', min: 5, max: 90 })
    setup(member({ autocompact_pct: 40 }))
    const p = open('autocompact_pct')
    await waitFor(() => expect(p).toHaveTextContent('Kiro Agent summarizes these chats on its own schedule'))
    expect(p).not.toHaveTextContent('Follows the default')
  })

  it('re-reads the global when the picker opens, so a changed chat setting shows', async () => {
    setup(member())
    await waitFor(() => expect(mockApi.chatSlotAutocompact).toHaveBeenCalledTimes(1))
    mockApi.chatSlotAutocompact.mockResolvedValue({ pct: null, global_pct: 90, min: 5, max: 90 })
    const p = open('autocompact_pct')
    await waitFor(() => expect(p).toHaveTextContent('Follows the default in Settings → Chat, now 90%'))
  })

  it('says so on the picker when the threshold cannot be read', async () => {
    mockApi.chatSlotAutocompact.mockRejectedValue(new Error('gateway down'))
    setup(member())
    open('autocompact_pct')
    const notice = await within(hosts[1]).findByTestId('crew-profile-settings-autocompact-error')
    // Plain words, not the transport's own message, and a way to try again.
    expect(notice).toHaveTextContent("Couldn't read the current default for this chat.")
    expect(notice).not.toHaveTextContent('gateway down')
    // Inherited still says where its value comes from, without a number.
    expect(hosts[1]).toHaveTextContent('Follows the default in Settings → Chat')
    mockApi.chatSlotAutocompact.mockResolvedValue({ pct: null, global_pct: 70, min: 5, max: 90 })
    const calls = mockApi.chatSlotAutocompact.mock.calls.length
    fireEvent.click(within(notice).getByTestId('crew-profile-settings-autocompact-retry'))
    await waitFor(() => expect(mockApi.chatSlotAutocompact.mock.calls.length).toBeGreaterThan(calls))
    await waitFor(() => expect(hosts[1]).toHaveTextContent('Follows the default in Settings → Chat, now 70%'))
  })

  it('says when the thread has its own threshold, which this record does not move', async () => {
    mockApi.chatSlotAutocompact.mockResolvedValue({ pct: 55, global_pct: 70, min: 5, max: 90 })
    setup(member())
    const p = open('autocompact_pct')
    await waitFor(() => expect(p).toHaveTextContent('This chat has its own threshold, 55%'))
  })

  it('clears the thread\'s own threshold from the page, since no pick here moves it', async () => {
    mockApi.chatSlotAutocompact.mockResolvedValue({ pct: 55, global_pct: 70, min: 5, max: 90 })
    mockApi.setChatSlotAutocompact.mockResolvedValue({ ok: true, pct: null, global_pct: 70 })
    setup(member())
    const p = open('autocompact_pct')
    const clear = await within(p).findByTestId('crew-profile-settings-autocompact-clear-thread')
    mockApi.chatSlotAutocompact.mockResolvedValue({ pct: null, global_pct: 70, min: 5, max: 90 })
    fireEvent.click(clear)
    await waitFor(() => expect(mockApi.setChatSlotAutocompact).toHaveBeenCalledWith('member-oncall', null))
    // The record is left alone: only the thread's override goes.
    expect(mockApi.updateKirocrewAgent).not.toHaveBeenCalled()
    await waitFor(() => expect(within(p).queryByTestId('crew-profile-settings-autocompact-clear-thread')).toBeNull())
    expect(p).not.toHaveTextContent('This chat has its own threshold')
  })

  it('says so when the thread\'s own threshold cannot be cleared', async () => {
    mockApi.chatSlotAutocompact.mockResolvedValue({ pct: 55, global_pct: 70, min: 5, max: 90 })
    mockApi.setChatSlotAutocompact.mockRejectedValue(new Error('down'))
    setup(member())
    const p = open('autocompact_pct')
    fireEvent.click(await within(p).findByTestId('crew-profile-settings-autocompact-clear-thread'))
    expect(await within(p).findByTestId('crew-profile-settings-autocompact-clear-error')).toHaveTextContent("Couldn't clear this chat's own threshold.")
  })

  it('offers no clear when the thread has no threshold of its own', async () => {
    setup(member())
    const p = open('autocompact_pct')
    await waitFor(() => expect(p).toHaveTextContent('Follows the default in Settings → Chat, now 70%'))
    expect(within(p).queryByTestId('crew-profile-settings-autocompact-clear-thread')).toBeNull()
  })
})

describe('CrewProfileSettings permission', () => {
  it('reads Trust when the mate never chose a permission', () => {
    setup(member())
    expect(rowValue('approval_mode')).toHaveTextContent('Trust')
    open('approval_mode')
    expect(checked('approval_mode')).toHaveTextContent('Trust')
  })

  it.each([['normal', 'Normal'], ['trust_reads', 'Reads']])('shows a stored %s as stored, not the default', (mode, label) => {
    setup(member({ approval_mode: mode }))
    expect(rowValue('approval_mode')).toHaveTextContent(label)
  })

  it('keeps the permission row and its page out of reach of a name-only guide', () => {
    setup(member())
    // `members.permissions` is denied by id; a guide that asks for "Permissions"
    // by name must be refused too, so the row and the page sit in trust-root regions.
    expect(isTrustRootTarget(row('approval_mode'), 'Permissions')).toBe(true)
    expect(isTrustRootTarget(within(open('approval_mode')).getByRole('radio', { name: /Trust/ }), 'Trust')).toBe(true)
  })

  it('names the row Permissions for find_ui and describes it with the value', () => {
    setup(member())
    expect(row('approval_mode')).toHaveAccessibleName('Permissions')
    expect(row('approval_mode')).toHaveAccessibleDescription('Trust')
  })

  it('says under each option what that mode lets the mate do', () => {
    setup(member())
    const p = open('approval_mode')
    expect(p).toHaveTextContent('oncall looks things up on its own, like reading files, searching the web or running read-only commands, and asks for the rest, in every chat with it.')
    expect(p).toHaveTextContent('oncall also searches its memory, past chats, skills and knowledge library on its own and asks for the rest, in every chat with it.')
    expect(p).toHaveTextContent('oncall runs tools without asking you first, in every chat with it.')
    // Normal is the row above, so no description tells the person to go pick it.
    expect(p).not.toHaveTextContent('Pick Normal')
  })

  const SLACK_HINT = "On Trust, a live Slack message from anyone listed under Who it listens to for oncall, a Bot included, can run tools without asking you. With *, so can anyone in its channels. Other Slack messages do not."
  const WECOM_HINT = 'On Trust, a live WeCom message from anyone listed under Who it listens to for oncall can run tools without asking you.'
  const connected = { preview: true, channel_types: ['slack'], connections: [{ server: 'slack-oncall', channel_type: 'slack', managed: true, valid: true, allow_senders: ['U0OTHER22'], restart_needed: false }] }

  it('says on the permission page that the listed Slack senders get it too, only for a Bot with a channel connection', async () => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    setPreviewFlag(PREVIEW_MCP_EVENTS, true)
    onTestFinished(() => { setPreviewFlag(PREVIEW_SLACK_V2, false); setPreviewFlag(PREVIEW_MCP_EVENTS, false) })
    mockApi.botChannels.mockResolvedValue(connected)
    setup(member())
    const p = open('approval_mode')
    await waitFor(() => expect(p).toHaveTextContent(SLACK_HINT))
    expect(mockApi.botChannels).toHaveBeenCalledWith('oncall', 'oncall')
  })

  it.each([
    ['alone', false, WECOM_HINT],
    ['after the Slack note when the Bot has both', true, `${SLACK_HINT} ${WECOM_HINT}`],
  ])('says the same of the listed WeCom senders, %s', async (_case, slackToo, note) => {
    setPreviewFlag(PREVIEW_WECOM_V2, true)
    setPreviewFlag(PREVIEW_MCP_EVENTS, true)
    onTestFinished(() => { setPreviewFlag(PREVIEW_WECOM_V2, false); setPreviewFlag(PREVIEW_MCP_EVENTS, false) })
    const [slack] = connected.connections
    const wecom = { ...slack, server: 'wecom-oncall', channel_type: 'wecom', allow_senders: ['zhangsan'] }
    mockApi.botChannels.mockResolvedValue({ ...connected, proves_live: true, connections: slackToo ? [slack, wecom] : [wecom] })
    setup(member())
    const p = open('approval_mode')
    await waitFor(() => expect(p).toHaveTextContent(note))
    if (!slackToo) expect(p).not.toHaveTextContent('Slack')
  })

  it.each([
    { proves_live: false, held: '', shown: false },
    { proves_live: undefined, held: '', shown: false },
    { proves_live: true, held: 'preview_off', shown: true },
    { proves_live: true, held: 'builtin_same_bot', shown: false },
    { proves_live: true, held: 'same_bot_twice', shown: false },
    { proves_live: true, held: '', denied: true, shown: false },
    { proves_live: true, held: '', refused: 'shared_conversation', shown: false },
    { proves_live: true, held: '', refused: 'shared_no_list', shown: false },
    { proves_live: true, held: '', valid: false, shown: false },
    { proves_live: true, held: '', bot_id_changed: true, shown: false },
    { proves_live: true, held: '', credentials_rejected: true, shown: false },
    { proves_live: true, held: '', real: false, shown: false },
    { proves_live: true, held: '', real: true, shown: true },
    { proves_live: true, held: '', restart_needed: true, shown: true },
    { proves_live: true, held: '', taken_over: true, shown: true },
    { proves_live: true, held: '', unreachable: true, shown: true },
    { proves_live: true, held: '', connecting: true, shown: true },
    { proves_live: true, held: '', inbox_unreadable: true, shown: true },
  ])('gates the WeCom note but keeps Slack: %o', async ({ proves_live, shown, ...state }) => {
    setPreviewFlag(PREVIEW_WECOM_V2, true)
    setPreviewFlag(PREVIEW_MCP_EVENTS, true)
    onTestFinished(() => { setPreviewFlag(PREVIEW_WECOM_V2, false); setPreviewFlag(PREVIEW_MCP_EVENTS, false) })
    const [slack] = connected.connections
    mockApi.botChannels.mockResolvedValue({
      ...connected,
      ...(proves_live === undefined ? {} : { proves_live }),
      connections: [slack, { ...slack, channel_type: 'wecom', server: 'wecom-oncall', ...state }],
    })
    setup(member())
    const p = open('approval_mode')
    await waitFor(() => expect(p).toHaveTextContent(SLACK_HINT))
    expect(p.textContent?.includes(WECOM_HINT)).toBe(shown)
  })

  it.each([
    { held: '', shown: true },
    { held: 'preview_off', shown: false },
  ])('keeps the Permissions note for a running connection after WeCom preview is off: %o', async ({ held, shown }) => {
    setPreviewFlag(PREVIEW_SLACK_V2, true)
    setPreviewFlag(PREVIEW_WECOM_V2, false)
    setPreviewFlag(PREVIEW_MCP_EVENTS, true)
    onTestFinished(() => { setPreviewFlag(PREVIEW_SLACK_V2, false); setPreviewFlag(PREVIEW_MCP_EVENTS, false) })
    const [slack] = connected.connections
    mockApi.botChannels.mockResolvedValue({
      ...connected, proves_live: true, live: true,
      connections: [slack, { ...slack, channel_type: 'wecom', server: 'wecom-oncall', held }],
    })
    setup(member())
    const p = open('approval_mode')
    await waitFor(() => expect(p).toHaveTextContent(SLACK_HINT))
    expect(p.textContent?.includes(WECOM_HINT)).toBe(shown)
  })

  it.each([
    ['held', { held: 'preview_off' }],
    ['denied', { denied: true }],
    ['refused', { refused: 'shared_no_list' }],
    ['invalid', { valid: false }],
  ])('keeps a %s Slack connection on the permission page', async (_case, state) => {
    setPreviewFlag(PREVIEW_WECOM_V2, true)
    setPreviewFlag(PREVIEW_MCP_EVENTS, true)
    onTestFinished(() => { setPreviewFlag(PREVIEW_WECOM_V2, false); setPreviewFlag(PREVIEW_MCP_EVENTS, false) })
    const [slack] = connected.connections
    mockApi.botChannels.mockResolvedValue({
      ...connected, proves_live: true,
      connections: [{ ...slack, ...state }, { ...slack, channel_type: 'wecom', server: 'wecom-oncall' }],
    })
    setup(member())
    const p = open('approval_mode')
    await waitFor(() => expect(p).toHaveTextContent(WECOM_HINT))
    expect(p).toHaveTextContent(SLACK_HINT)
  })

  it.each([
    ['has no channel connection', true, { ...connected, connections: [] }],
    ['is connected but the preview is off', false, connected],
  ])('says nothing about Slack senders when the Bot %s', async (_case, previews, read) => {
    setPreviewFlag(PREVIEW_SLACK_V2, previews)
    setPreviewFlag(PREVIEW_MCP_EVENTS, previews)
    onTestFinished(() => { setPreviewFlag(PREVIEW_SLACK_V2, false); setPreviewFlag(PREVIEW_MCP_EVENTS, false) })
    mockApi.botChannels.mockResolvedValue(read)
    setup(member())
    const p = open('approval_mode')
    if (previews) await waitFor(() => expect(mockApi.botChannels).toHaveBeenCalled())
    else expect(mockApi.botChannels).not.toHaveBeenCalled()
    expect(p).not.toHaveTextContent('Slack senders')
  })

  it('sends one compare-and-set write; the server moves the live thread', async () => {
    setup(member())
    pick('approval_mode', /Normal/)
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { approval_mode: 'normal', expected_approval_mode: '' }))
    // The browser never writes the thread's permission itself.
    expect(mockApi.chatMode).not.toHaveBeenCalled()
    // The page stays open with the check moved; the row behind it reads the new value.
    expect(checked('approval_mode')).toHaveTextContent('Normal')
    expect(rowValue('approval_mode')).toHaveTextContent('Normal')
    expect(push.close).not.toHaveBeenCalled()
  })

  it('does nothing when the checked option is tapped again', () => {
    setup(member())
    pick('approval_mode', /Trust/)
    expect(mockApi.updateKirocrewAgent).not.toHaveBeenCalled()
  })

  it('writes only the record when the mate has no thread yet', async () => {
    setup(member(), null)
    pick('approval_mode', /Reads/)
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { approval_mode: 'trust_reads', expected_approval_mode: '' }))
    expect(mockApi.chatMode).not.toHaveBeenCalled()
  })

  it('takes one save at a time, so a slow Trust cannot land after a later Normal', async () => {
    let finish!: () => void
    mockApi.updateKirocrewAgent.mockReturnValueOnce(new Promise((r) => { finish = () => r({ ok: true }) }))
    setup(member({ approval_mode: 'normal' }))
    pick('approval_mode', /Trust/)
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledTimes(1))
    // The page's options are held while the save runs.
    expect(page('approval_mode')).toHaveAttribute('aria-busy', 'true')
    const normal = within(page('approval_mode')).getByRole('radio', { name: /Normal/ })
    expect(normal).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(normal)
    expect(mockApi.updateKirocrewAgent).toHaveBeenCalledTimes(1)
    finish()
    await waitFor(() => expect(page('approval_mode')).not.toHaveAttribute('aria-busy', 'true'))
    expect(normal).not.toHaveAttribute('aria-disabled')
    expect(checked('approval_mode')).toHaveTextContent('Trust')
    expect(mockApi.updateKirocrewAgent).toHaveBeenCalledTimes(1)
  })

  it('keeps the picked option focusable through the save, so Escape still reaches the card', async () => {
    // The `disabled` attribute on a focused button drops focus onto the body,
    // outside the card, where its Escape handler returns early. The hold is
    // aria-disabled instead, and focus stays where the pick was made.
    let finish!: () => void
    mockApi.updateKirocrewAgent.mockReturnValueOnce(new Promise((r) => { finish = () => r({ ok: true }) }))
    setup(member())
    const normal = within(open('approval_mode')).getByRole('radio', { name: /Normal/ })
    normal.focus()
    fireEvent.click(normal)
    await waitFor(() => expect(page('approval_mode')).toHaveAttribute('aria-busy', 'true'))
    expect(normal).not.toBeDisabled()
    expect(document.activeElement).toBe(normal)
    finish()
    await waitFor(() => expect(page('approval_mode')).not.toHaveAttribute('aria-busy', 'true'))
    expect(document.activeElement).toBe(normal)
  })

  it('writes a saved choice into the cached roster, so a reopen never shows the old one', async () => {
    setup(member())
    pick('approval_mode', /Normal/)
    await waitFor(() => expect(lastQc.getQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY)?.[0].approval_mode).toBe('normal'))
  })

  it('saves nothing while the thread is still being confirmed', async () => {
    setup(member(), null, true)
    expect(within(group()).getByTestId('crew-profile-settings-waiting')).toHaveTextContent('These unlock once the chat with this bot is open.')
    const p = open('approval_mode')
    expect(p).toHaveAttribute('aria-busy', 'true')
    expect(within(p).getByRole('radio', { name: /Normal/ })).toHaveAttribute('aria-disabled', 'true')
    expect(within(p).getByTestId('crew-profile-settings-waiting')).toBeInTheDocument()
    fireEvent.click(within(p).getByRole('radio', { name: /Normal/ }))
    expect(mockApi.updateKirocrewAgent).not.toHaveBeenCalled()
    expect(rowValue('approval_mode')).toHaveTextContent('Trust')
  })

  it('shows the current value when the server refuses a stale pick', async () => {
    mockApi.updateKirocrewAgent.mockRejectedValueOnce(
      new ApiError(409, 'conflict', JSON.stringify({ code: 'approval_mode_conflict', approval_mode: 'trust_reads' })),
    )
    setup(member({ approval_mode: 'normal' }))
    pick('approval_mode', /Trust/)
    // The notice lands on the open page, where the person is.
    await waitFor(() => expect(within(page('approval_mode')).getByTestId('crew-profile-settings-notice')).toHaveTextContent('The permission changed elsewhere'))
    expect(checked('approval_mode')).toHaveTextContent('Reads')
    expect(rowValue('approval_mode')).toHaveTextContent('Reads')
    expect(lastQc.getQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY)?.[0].approval_mode).toBe('trust_reads')
  })

  it('puts the stored value back and says why when the save fails', async () => {
    mockApi.updateKirocrewAgent.mockRejectedValueOnce(new Error('disk full'))
    setup(member({ approval_mode: 'normal' }))
    pick('approval_mode', /Trust/)
    await waitFor(() => expect(within(page('approval_mode')).getByTestId('crew-profile-settings-error')).toHaveTextContent('disk full'))
    expect(checked('approval_mode')).toHaveTextContent('Normal')
    expect(mockApi.chatMode).not.toHaveBeenCalled()
  })
})

describe('CrewProfileSettings model and effort', () => {
  it.each([
    ['model', 'claude-opus-5'],
    ['reasoning_effort', 'High'],
  ])('touches no thread when saving %s fails', async (key, label) => {
    mockApi.updateKirocrewAgent.mockRejectedValueOnce(new Error('record save failed'))
    setup(member({ model: 'claude-haiku-4', reasoning_effort: 'low' }))
    pick(key, label)
    await waitFor(() => expect(within(page(key)).getByTestId('crew-profile-settings-error')).toHaveTextContent('record save failed'))
    expect(mockApi.chatSlotModel).not.toHaveBeenCalled()
    expect(mockApi.chatSlotReasoningEffort).not.toHaveBeenCalled()
  })

  it('pins a model on the record and the thread', async () => {
    setup(member())
    pick('model', 'claude-opus-5')
    await waitFor(() => expect(mockApi.chatSlotModel).toHaveBeenCalledWith('member-oncall', 'claude-opus-5'))
    expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { model: 'claude-opus-5' })
    expect(rowValue('model')).toHaveTextContent('claude-opus-5')
  })

  it('sends Inherited as the empty pin', async () => {
    setup(member({ model: 'claude-opus-5' }))
    pick('model', 'Inherited')
    await waitFor(() => expect(mockApi.chatSlotModel).toHaveBeenCalledWith('member-oncall', ''))
    expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { model: '' })
  })

  it('offers a stored model the list no longer carries, checked', () => {
    setup(member({ model: 'claude-sonnet-5' }))
    expect(rowValue('model')).toHaveTextContent('claude-sonnet-5')
    open('model')
    expect(checked('model')).toHaveTextContent('claude-sonnet-5')
  })

  it('offers effort on a model that reasons and writes both sides', async () => {
    setup(member({ model: 'claude-opus-5' }))
    pick('reasoning_effort', 'High')
    await waitFor(() => expect(mockApi.chatSlotReasoningEffort).toHaveBeenCalledWith('member-oncall', 'high'))
    expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { reasoning_effort: 'high' })
    expect(rowValue('reasoning_effort')).toHaveTextContent('High')
  })

  it('asks every session for its effort answer again after an effort save', async () => {
    setup(member({ model: 'claude-opus-5' }))
    lastQc.setQueryData(['slot-selection-capabilities', 'member-oncall'], { known: true, effort_supported: true })
    lastQc.setQueryData(['slot-selection-capabilities', 'other-thread'], { known: true, effort_supported: true })
    pick('reasoning_effort', 'High')
    await waitFor(() => expect(lastQc.getQueryState(['slot-selection-capabilities', 'member-oncall'])?.isInvalidated).toBe(true))
    expect(lastQc.getQueryState(['slot-selection-capabilities', 'other-thread'])?.isInvalidated).toBe(true)
  })

  it('names the model an inherited pin resolves to, on the Inherited option itself', async () => {
    setup(member())
    const p = open('model')
    const inherit = within(p).getByRole('radio', { name: /Inherited/ })
    await waitFor(() => expect(inherit).toHaveTextContent('Using claude-opus-5, the crew default'))
  })

  it('names the level an inherited effort resolves to, on the Inherited option itself', async () => {
    mockApi.agentResolvedModel.mockResolvedValue({ model: 'claude-opus-5', reasoning_effort: 'medium' })
    setup(member({ model: 'claude-opus-5' }))
    const p = open('reasoning_effort')
    await waitFor(() => expect(within(p).getByRole('radio', { name: /Inherited/ })).toHaveTextContent('Medium'))
  })

  it.each(['claude', 'goose', 'pi'])('names and judges an Inherited model by what the %s route resolves (#25821)', async (harness) => {
    // `model` is the configured backend's answer; the crewmate's sessions run `harness_model`.
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'claude-haiku-4', harness_model: 'claude-opus-5', harness, acp_backend: '',
    })
    setup(member())
    await waitFor(() => expect(within(group()).getByTestId('crew-profile-setting-reasoning_effort')).toBeInTheDocument())
    const inherit = within(open('model')).getByRole('radio', { name: /Inherited/ })
    expect(inherit).toHaveTextContent('Using claude-opus-5')
    expect(inherit).not.toHaveTextContent('claude-haiku-4')
  })

  it('shows a failed resolve instead of silently hiding effort', async () => {
    mockApi.agentResolvedModel.mockRejectedValue(new Error('resolver down'))
    setup(member())
    await waitFor(() => expect(screen.getByTestId('crew-profile-settings-resolve-error')).toHaveTextContent('resolver down'))
  })

  it('says so when the model list failed to load', () => {
    modelsState.isDegraded = true
    setup(member())
    expect(screen.getByTestId('crew-profile-settings-models-error')).not.toBeEmptyDOMElement()
  })

  it('always says what an effort level trades, under the page', () => {
    setup(member({ model: 'claude-opus-5' }))
    expect(open('reasoning_effort')).toHaveTextContent('Higher levels think longer, answer slower, and cost more.')
  })

  it('hides effort on a model that does not reason', () => {
    setup(member({ model: 'claude-haiku-4' }))
    expect(screen.queryByTestId('crew-profile-setting-reasoning_effort')).toBeNull()
  })

  it('pops the effort page when the row it was open for folds away', async () => {
    // Effort is open for Opus; the roster then hands down Haiku (a pick made
    // elsewhere), which folds the row, and the page cannot stay without it.
    const { rerender } = setup(member({ model: 'claude-opus-5' }))
    open('reasoning_effort')
    expect(push.close).not.toHaveBeenCalled()
    rerender(member({ model: 'claude-haiku-4' }))
    await waitFor(() => expect(push.close).toHaveBeenCalledWith(1))
    expect(screen.queryByTestId('crew-profile-setting-reasoning_effort')).toBeNull()
  })

  it('keeps painting a folded page, held, while the card slides it away', async () => {
    // A stale level on a model that does not reason keeps its row "so it can be
    // cleared"; clearing it from the page folds the row at once. The page must
    // not go blank mid-slide, and its options must not take another pick.
    setup(member({ model: 'claude-haiku-4', reasoning_effort: 'high' }))
    const inherit = within(open('reasoning_effort')).getByRole('radio', { name: 'Inherited' })
    fireEvent.click(inherit)
    await waitFor(() => expect(push.close).toHaveBeenCalledWith(1))
    expect(screen.queryByTestId('crew-profile-setting-reasoning_effort')).toBeNull()
    // The host still holds the page (the card unmounts it when the slide ends).
    const p = page('reasoning_effort')
    expect(p).toHaveAttribute('aria-busy', 'true')
    expect(within(p).getByRole('radio', { name: 'High' })).toHaveAttribute('aria-disabled', 'true')
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { reasoning_effort: '' }))
  })
})

/* The worker pair: what the sessions this mate opens through session_create
 * run on. '' = same as the mate; 'auto' is a REAL pin here (cheap workers
 * under a costly conductor). It writes the record only -- no thread follows. */
describe('CrewProfileSettings worker model and effort', () => {
  it('reads Same as the mate when nothing is set, and names what that runs', async () => {
    setup(member({ model: 'claude-opus-5' }))
    expect(rowValue('worker_model')).toHaveTextContent('Same as oncall')
    expect(open('worker_model')).toHaveTextContent('Workers are the extra chats oncall opens to split up a task. They run on claude-opus-5, the same as oncall.')
  })

  it('names the resolved model when the mate itself inherits', async () => {
    setup(member())
    open('worker_model')
    await waitFor(() => expect(page('worker_model')).toHaveTextContent('They run on claude-opus-5, the same as oncall.'))
  })

  it('offers Auto as a pin and writes only the record', async () => {
    setup(member({ model: 'claude-opus-5' }))
    pick('worker_model', 'Auto (cheaper model)')
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { worker_model: 'auto' }))
    expect(mockApi.chatSlotModel).not.toHaveBeenCalled()
    // Worded apart from "Same as oncall": one says cheaper, the other says same.
    expect(rowValue('worker_model')).toHaveTextContent('Auto (cheaper model)')
    // The caption names the choice against the mate's own model AND says why the
    // effort row folded (the model has no such setting), so it never just vanishes
    // and never reads as a downgrade.
    expect(page('worker_model')).toHaveTextContent("Workers run on an automatically chosen model, usually cheaper than claude-opus-5. Reasoning effort doesn't apply to this model.")
  })

  it('shows a stored pin as stored and sends Same as back as the empty string', async () => {
    setup(member({ model: 'claude-opus-5', worker_model: 'claude-haiku-4' }))
    expect(rowValue('worker_model')).toHaveTextContent('claude-haiku-4')
    expect(open('worker_model')).toHaveTextContent("Workers run on claude-haiku-4 instead of claude-opus-5. Reasoning effort doesn't apply to this model.")
    fireEvent.click(within(page('worker_model')).getByRole('radio', { name: 'Same as oncall' }))
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { worker_model: '' }))
    expect(mockApi.chatSlotModel).not.toHaveBeenCalled()
  })

  it('offers the worker effort when the workers run a model that reasons, record only', async () => {
    setup(member({ model: 'claude-opus-5', reasoning_effort: 'high' }))
    // A LEVEL, worded apart from the model row's "Same as oncall".
    expect(rowValue('worker_reasoning_effort')).toHaveTextContent('Same level as oncall')
    pick('worker_reasoning_effort', 'Low')
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { worker_reasoning_effort: 'low' }))
    expect(mockApi.chatSlotReasoningEffort).not.toHaveBeenCalled()
    expect(rowValue('worker_reasoning_effort')).toHaveTextContent('Low')
  })

  it('hides the worker effort when the workers run Auto and none is stored', () => {
    setup(member({ model: 'claude-opus-5', worker_model: 'auto' }))
    expect(screen.queryByTestId('crew-profile-setting-worker_reasoning_effort')).toBeNull()
  })

  it('keeps a stored worker effort visible even on a model that does not reason', () => {
    setup(member({ model: 'claude-opus-5', worker_model: 'claude-haiku-4', worker_reasoning_effort: 'low' }))
    expect(rowValue('worker_reasoning_effort')).toHaveTextContent('Low')
    // The row is on screen, so the model caption does not say the setting does not apply.
    expect(open('worker_model')).not.toHaveTextContent("doesn't apply to this model")
  })

  it('labels the empty effort as the model default once the workers run another model', () => {
    // Under a different model the mate's own level no longer carries over
    // (worker_session_defaults draws the same line), so '' is not "Same as".
    setup(member({ model: 'claude-opus-5', reasoning_effort: 'high', worker_model: 'claude-sonnet-5' }))
    expect(rowValue('worker_reasoning_effort')).toHaveTextContent('No level set')
    // And the page gets its own note naming the level that is NOT copied.
    const p = open('worker_reasoning_effort')
    expect(p).toHaveTextContent("Workers use their own default, not oncall's (High).")
    expect(p).not.toHaveTextContent('the same as oncall.')
  })

  it('names the mate\'s own level the empty effort resolves to while the workers run its model', () => {
    setup(member({ model: 'claude-opus-5', reasoning_effort: 'high' }))
    expect(open('worker_reasoning_effort')).toHaveTextContent('Reasoning effort High, the same as oncall.')
  })

  it('writes a saved worker pick into the cached roster', async () => {
    setup(member({ model: 'claude-opus-5' }))
    pick('worker_model', 'Auto (cheaper model)')
    await waitFor(() => expect(lastQc.getQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY)?.[0].worker_model).toBe('auto'))
  })
})

/* The card has no dashboard lock switch and does not read the dashboard: a crewmate
 * changes its page only through its own tools, and rollback undoes a change. */
describe('CrewProfileSettings without a dashboard lock', () => {
  it('offers no lock switch and does not read the dashboard', async () => {
    setup(member())
    await screen.findByTestId('crew-profile-worker-conducts')
    expect(screen.queryByTestId('crew-profile-dynamic-capabilities')).toBeNull()
    expect(screen.queryByRole('switch', { name: 'Lock dashboard layout' })).toBeNull()
    expect(screen.queryByTestId('crew-profile-dashboard-lock')).toBeNull()
    expect(group()).not.toHaveTextContent("can't replace its dashboard")
    expect(mockApi.memberDashboard).not.toHaveBeenCalled()
  })
})

/** Renders the card from the cached roster row, as the profile page does. */
function RosterBacked({ initial }: { initial: MemberRosterRow }) {
  const qc = useQueryClient()
  const rows = useQuery({
    queryKey: MEMBERS_ROSTER_QUERY_KEY,
    // A refetch answers what the server holds: the last value written to the row.
    queryFn: () => qc.getQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY) ?? [initial],
    initialData: [initial],
    staleTime: Infinity,
  })
  const m = rows.data?.find((r) => r.name === initial.name) ?? initial
  return <CrewProfileSettings member={m} slotKey="member-oncall" />
}

function setupRosterBacked(m: MemberRosterRow) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  lastQc = qc
  render(
    <QueryClientProvider client={qc}>
      <Provider store={createTestStore()}>
        <RosterBacked initial={m} />
      </Provider>
    </QueryClientProvider>,
  )
}

/* The owner's Workers can conduct switch (`agents.<name>.worker_conducts`), off by
 * default: an older gateway sends no field, and a Bot never switched on has false.
 * Only this card writes it; the server reloads the Bot's workers after a change. */
describe('CrewProfileSettings Workers can conduct', () => {
  const SWITCH = "Let oncall's workers hand parts of a task to further workers"
  const sw = () => within(screen.getByTestId('crew-profile-worker-conducts')).getByRole('switch', { name: SWITCH })

  it.each([
    ['says nothing', {}],
    ['says false', { worker_conducts: false }],
  ])('is off when the roster row %s', async (_label, over) => {
    setup(member(over))
    const row = await screen.findByTestId('crew-profile-worker-conducts')
    expect(row).toHaveTextContent('Workers can conduct')
    expect(sw()).toHaveAttribute('aria-checked', 'false')
    // The line under the label says what the switch does: it wraps, never cut off.
    expect(within(row).getByText(SWITCH)).not.toHaveClass('truncate')
  })

  it('names no fixed limit of its own', async () => {
    setup(member())
    await screen.findByTestId('crew-profile-worker-conducts')
    expect(screen.getByText(
      "On: each worker oncall opens can split its task into tracked items, open further workers of oncall for them, follow them and check their results. " +
      "Those workers keep oncall's identity, memory, permissions and limits and count toward Workers at once. " +
      'Off (the default): a worker does its task itself.',
    )).toBeInTheDocument()
  })

  it('turns it on for this Bot alone, and keeps it on once saved', async () => {
    setupRosterBacked(member())
    await screen.findByTestId('crew-profile-worker-conducts')
    // A second Bot on the roster, whose row the save must leave alone.
    act(() => {
      lastQc.setQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY, (rows) =>
        [...(rows ?? []), member({ name: 'scout', slug: 'scout', slot_key: 'member-scout' })])
    })
    fireEvent.click(sw())
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { worker_conducts: true }))
    expect(mockApi.updateKirocrewAgent).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(sw()).toHaveAttribute('aria-checked', 'true'))
    const rows = lastQc.getQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY)
    expect(rows?.find((r) => r.name === 'oncall')?.worker_conducts).toBe(true)
    expect(rows?.find((r) => r.name === 'scout')?.worker_conducts).toBeUndefined()
  })

  it('turns an on Bot back off', async () => {
    setupRosterBacked(member({ worker_conducts: true }))
    await screen.findByTestId('crew-profile-worker-conducts')
    expect(sw()).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(sw())
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { worker_conducts: false }))
    await waitFor(() => expect(sw()).toHaveAttribute('aria-checked', 'false'))
  })

  it('follows a later change to the stored flag after its own save', async () => {
    setupRosterBacked(member())
    await screen.findByTestId('crew-profile-worker-conducts')
    fireEvent.click(sw())
    await waitFor(() => expect(sw()).toHaveAttribute('aria-checked', 'true'))
    // A save from another tab writes the roster row back to off.
    act(() => {
      lastQc.setQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY, (rows) =>
        rows?.map((r) => ({ ...r, worker_conducts: false })))
    })
    await waitFor(() => expect(sw()).toHaveAttribute('aria-checked', 'false'))
  })

  it('holds the switch in the tab order while its write runs, so a second press sends nothing', async () => {
    let finish: (v: unknown) => void = () => {}
    setup(member())
    await screen.findByTestId('crew-profile-worker-conducts')
    // Queued only once the row is there: `vi.clearAllMocks` keeps a once-answer
    // nobody took, and the next test's first write would get it.
    mockApi.updateKirocrewAgent.mockReturnValueOnce(new Promise((r) => { finish = r }))
    fireEvent.click(sw())
    // The requested state shows while the write runs, and the switch takes no
    // press but keeps its tab stop, so a keyboard user stays on it.
    await waitFor(() => expect(sw()).toHaveAttribute('aria-disabled', 'true'))
    expect(sw()).toHaveAttribute('aria-busy', 'true')
    expect(sw()).toHaveAttribute('tabindex', '0')
    expect(sw()).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(sw())
    expect(mockApi.updateKirocrewAgent).toHaveBeenCalledTimes(1)
    act(() => finish({ ok: true }))
    await waitFor(() => expect(sw()).not.toHaveAttribute('aria-disabled'))
  })

  it('says the save failed and shows the stored value when the server refuses', async () => {
    // A refusal the server sends to anyone who may not change the record.
    mockApi.updateKirocrewAgent.mockRejectedValue(
      new ApiError(403, 'owner only', JSON.stringify({ error: 'owner only', code: 'owner_only' })),
    )
    setup(member())
    await screen.findByTestId('crew-profile-worker-conducts')
    fireEvent.click(sw())
    expect(await screen.findByTestId('crew-profile-worker-conducts-error')).toHaveTextContent('Could not save this setting. Try again.')
    expect(sw()).toHaveAttribute('aria-checked', 'false')
    expect(lastQc.getQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY)?.[0].worker_conducts).toBeUndefined()
  })
})

/* The crewmate's own harness (`agents.<name>.acp_backend`), graduated out of preview.
 * Its stored value and the harnesses on offer come from the owner-only readout
 * (the server's `crewmate_harnesses` list), never the roster row and never a list
 * of the dashboard's own; the model list follows the picked harness. */
describe('CrewProfileSettings harness', () => {
  const readout = (over: Record<string, unknown> = {}) => mockApi.agentResolvedModel.mockResolvedValue({
    model: 'claude-opus-5', acp_backend: '', harness: 'kas', inherited_harness: 'kas',
    harnesses: ['claude', 'codex', 'kas'], worker_harnesses: ['claude', 'kas'],
    ...over,
  })

  /** Claude Code may run tools unasked, so its pick waits for Accept. */
  const pickClaude = async () => {
    pick('acp_backend', /Claude Code/)
    fireEvent.click(await screen.findByRole('button', { name: 'Accept' }))
  }

  it('asks before Claude Code, names the bot, and Cancel keeps the old harness', async () => {
    readout({ acp_backend: 'kas' })
    setup(member())
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent('Kiro Agent'))
    pick('acp_backend', /Claude Code/)
    const dialog = await screen.findByRole('dialog', { name: 'Confirm Claude Code tool use' })
    expect(dialog).toHaveTextContent('This applies to oncall.')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(mockApi.updateKirocrewAgent).not.toHaveBeenCalled()
    expect(checked('acp_backend')).toHaveTextContent('Kiro Agent')
  })

  it('asks before a Claude Code profile, by its own name', async () => {
    // A profile runs Claude Code, so it may run the same tools unasked.
    mockApi.kirocrewConfig.mockResolvedValue({
      dashboard: {}, agent: { harness_profiles: { 'claude-work': { base: 'claude', env: { CLAUDE_CONFIG_DIR: '/x' } } } },
    })
    readout({ acp_backend: 'kas', harnesses: ['claude', 'claude-work', 'kas'] })
    setup(member())
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent('Kiro Agent'))
    await within(open('acp_backend')).findByRole('radio', { name: /Claude Code · claude-work/ })
    pick('acp_backend', /Claude Code · claude-work/)
    const dialog = await screen.findByRole('dialog', { name: 'Confirm Claude Code · claude-work tool use' })
    expect(dialog).toHaveTextContent('This applies to oncall.')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept' }))
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { acp_backend: 'claude-work' }))
  })

  it('holds a harness pick while the profile table has not loaded', async () => {
    // Without the table a profile's base is unknown, so it could skip the question.
    mockApi.kirocrewConfig.mockReturnValue(new Promise(() => {}))
    readout({ acp_backend: 'kas', harnesses: ['claude', 'claude-work', 'kas'] })
    setup(member())
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent('Kiro Agent'))
    await within(open('acp_backend')).findByRole('radio', { name: /claude-work/ })
    pick('acp_backend', /claude-work/)
    // choose() is async: let its microtasks run, so a save it made would be visible.
    await act(async () => {})
    expect(mockApi.updateKirocrewAgent).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('does not ask before Inherited or a harness that asks for its tools', async () => {
    readout({ acp_backend: 'kas', inherited_harness: 'claude' })
    setup(member())
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent('Kiro Agent'))
    pick('acp_backend', /Inherited/)
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { acp_backend: '' }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('opens straight on the Agent harness page when a link names it', async () => {
    readout()
    const onSettingOpened = vi.fn()
    setup(member(), 'member-oncall', false, { openGroup: false, openSetting: 'acp_backend', onSettingOpened })
    await waitFor(() => expect(within(hosts[1]).getByRole('radio', { name: /Claude Code/ })).toBeInTheDocument())
    // The host is told once, so it can drop the ask before a remount repeats it.
    expect(onSettingOpened).toHaveBeenCalledTimes(1)
  })

  it('names a harness profile option by its base and id, and a plain harness as before', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({
      dashboard: {}, agent: { harness_profiles: { 'claude-work': { base: 'claude', env: { CLAUDE_CONFIG_DIR: '/x' } } } },
    })
    readout({ harnesses: ['claude', 'claude-work', 'kas'] })
    setup(member())
    const options = open('acp_backend')
    expect(await within(options).findByRole('radio', { name: /Claude Code · claude-work/ })).toBeInTheDocument()
    expect(within(options).queryByRole('radio', { name: /^claude-work/ })).toBeNull()
    expect(within(options).getByRole('radio', { name: /^Claude Code(?! ·)/ })).toBeInTheDocument()
  })

  it('names the sign-in directory under a harness profile option only', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({
      dashboard: {},
      agent: {
        harness_profiles: { 'claude-work': { base: 'claude', env: { CLAUDE_CONFIG_DIR: '/x' } } },
        harness_profile_dir: { 'claude-work': '~/.claude-work' },
      },
    })
    readout({ harnesses: ['claude', 'claude-work', 'kas'] })
    setup(member())
    const options = open('acp_backend')
    const profileOption = await within(options).findByTestId('crew-profile-option-acp_backend-claude-work')
    expect(profileOption).toHaveTextContent('Its own Claude sign-in, stored in ~/.claude-work.')
    expect(within(options).getByTestId('crew-profile-option-acp_backend-claude')).not.toHaveTextContent('sign-in, stored in')
  })

  it('reads Inherited and names what that runs on, with no preview switch', async () => {
    readout()
    setup(member())
    // The row itself says what it controls, and Inherited names what runs.
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent(/^Inherited \(Kiro Agent\)$/))
    expect(within(group()).getByTestId('crew-profile-setting-acp_backend')).toHaveTextContent('The AI coding tool oncall runs on')
    const options = open('acp_backend')
    // Inherited follows the crew default, so it never reads as the same choice
    // as the harness it resolves to today.
    expect(within(options).getByRole('radio', { name: /Inherited/ })).toHaveTextContent('Follows the crew default (now Kiro Agent).')
    // A harness the worker cannot start on says so before it is picked.
    expect(within(options).getByRole('radio', { name: /OpenAI Codex/ })).toHaveTextContent('workers cannot start')
    // No conditional caption: each option says its own result instead.
    expect(options).not.toHaveTextContent('else sets them back to Inherited')
  })

  it.each([
    ['a live thread', 'member-oncall'],
    ['no thread', null],
  ])('saves a harness pick on the record alone, with %s', async (_label, slotKey) => {
    // The server reloads the live thread onto the new harness and clears its
    // own model and effort picks, so the card posts nothing to the thread.
    readout({ acp_backend: 'kas' })
    setup(member({ model: 'claude-opus-5', reasoning_effort: 'high', worker_model: 'claude-haiku-4' }), slotKey)
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent('Kiro Agent'))
    await pickClaude()
    const saved = await screen.findByTestId('crew-profile-settings-saved')
    expect(saved).toHaveTextContent("Saved. oncall's next message starts on this harness.")
    // A success is a status line, not an alert.
    expect(saved).toHaveAttribute('role', 'status')
    expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { acp_backend: 'claude', model: '', worker_model: '' })
    expect(mockApi.chatSlotModel).not.toHaveBeenCalled()
    expect(mockApi.chatSlotReasoningEffort).not.toHaveBeenCalled()
    expect(screen.queryByTestId('crew-profile-settings-error')).toBeNull()
    expect(rowValue('model')).toHaveTextContent('Inherited')
    expect(rowValue('worker_model')).toHaveTextContent('Same as oncall')
    expect(lastQc.getQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY)?.[0]).toMatchObject({ model: '', reasoning_effort: 'high', worker_model: '' })
  })

  it('shows a refused harness change and puts the stored harness back', async () => {
    readout({ acp_backend: 'kas' })
    const message = 'oncall is in the middle of a reply. Wait for it to finish, or stop it, then change the agent harness.'
    mockApi.updateKirocrewAgent.mockRejectedValueOnce(
      new ApiError(409, message, JSON.stringify({ error: message, code: 'crewmate_harness_busy' })),
    )
    setup(member({ model: 'claude-opus-5' }))
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent('Kiro Agent'))
    await pickClaude()
    await waitFor(() => expect(within(page('acp_backend')).getByTestId('crew-profile-settings-error')).toHaveTextContent(message))
    expect(checked('acp_backend')).toHaveTextContent('Kiro Agent')
    expect(rowValue('acp_backend')).toHaveTextContent('Kiro Agent')
    expect(rowValue('model')).toHaveTextContent('claude-opus-5')
    expect(screen.queryByTestId('crew-profile-settings-saved')).toBeNull()
    expect(mockApi.chatSlotModel).not.toHaveBeenCalled()
    expect(mockApi.chatSlotReasoningEffort).not.toHaveBeenCalled()
  })

  it('names what Inherited runs on while a harness is pinned', async () => {
    readout({ acp_backend: 'claude', harness: 'claude', inherited_harness: 'kas' })
    setup(member())
    // A pinned harness reads by its own name alone, never as Inherited.
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent(/^Claude Code$/))
    const options = open('acp_backend')
    expect(within(options).getByRole('radio', { name: /Inherited/ })).toHaveTextContent('Follows the crew default (now Kiro Agent).')
  })

  it.each([
    ['settings', 'Set in Settings → Agent Harness.'],
    ['legacy', 'Set by agent.member_acp_backend in config.json.'],
    ['fallback', "Settings → Agent Harness is Claude Code, which bots can't run on. This is Kiro Agent instead."],
    ['worker_spec', "This bot's workers use settings Claude Code can't carry, and this is Kiro Agent instead."],
  ])('says where Inherited comes from (%s)', async (source, text) => {
    readout({ inherited_source: source, settings_harness: 'claude' })
    setup(member())
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent(/^Inherited \(Kiro Agent\)$/))
    const options = open('acp_backend')
    expect(within(options).getByRole('radio', { name: /Inherited/ })).toHaveTextContent(
      `Follows the crew default (now Kiro Agent). ${text}`,
    )
  })

  it('lists KAS models for a pin that runs on KAS', async () => {
    readout({ acp_backend: 'deepseek', harness: 'kas', kas_pin_harnesses: ['deepseek', 'goose'] })
    setup(member())
    await waitFor(() => expect(mockApi.harnessModels).toHaveBeenCalledWith('kas'))
    expect(mockApi.harnessModels).not.toHaveBeenCalledWith('deepseek')
  })

  it('lists the floor models when policy sends the pin to the floor', async () => {
    readout({ acp_backend: 'deepseek', harness: 'kiro', kas_pin_harnesses: ['deepseek'], kas_pin_landing: 'kiro' })
    setup(member())
    await waitFor(() => expect(mockApi.harnessModels).toHaveBeenCalledWith('kiro'))
    expect(mockApi.harnessModels).not.toHaveBeenCalledWith('kas')
  })

  it('lists the pinned harness models, not the install list', async () => {
    readout({ acp_backend: 'claude', harness: 'claude' })
    setup(member())
    await waitFor(() => expect(mockApi.harnessModels).toHaveBeenCalledWith('claude'))
    const options = open('model')
    await within(options).findByRole('radio', { name: 'sonnet-cc' })
    expect(within(options).queryByRole('radio', { name: 'claude-haiku-4' })).toBeNull()
  })

  it.each([
    // Its workers need settings the Settings harness cannot carry, so it runs on KAS.
    ['worker_spec', 'codex'],
    // Bots cannot run on the Settings harness, so it falls back.
    ['fallback', 'claude'],
    // The legacy member setting picks the member harness.
    ['legacy', 'kiro'],
  ])('lists the models of the harness an Inherited bot runs on (%s), not the install list', async (source, settings) => {
    readout({ acp_backend: '', inherited_harness: 'kas', inherited_source: source, settings_harness: settings })
    setup(member())
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent(/^Inherited \(Kiro Agent\)$/))
    await waitFor(() => expect(mockApi.harnessModels).toHaveBeenCalledWith('kas'))
    expect(mockApi.harnessModels).not.toHaveBeenCalledWith(settings)
    const options = open('model')
    await within(options).findByRole('radio', { name: 'sonnet-cc' })
    expect(within(options).queryByRole('radio', { name: 'claude-haiku-4' })).toBeNull()
  })

  it("says the list failed when the Inherited bot's own harness list cannot be read", async () => {
    readout({ acp_backend: '', inherited_harness: 'kas', inherited_source: 'worker_spec', settings_harness: 'codex' })
    mockApi.harnessModels.mockRejectedValue(new Error('down'))
    setup(member())
    expect(await screen.findByTestId('crew-profile-settings-models-error')).toBeInTheDocument()
  })

  it("lists an Inherited bot's own harness as is, never mapped like a pin", async () => {
    // The legacy member setting runs the bot on deepseek itself; only a pin to it lands on KAS.
    readout({ acp_backend: '', inherited_harness: 'deepseek', inherited_source: 'legacy', settings_harness: 'kiro', kas_pin_harnesses: ['deepseek'] })
    setup(member())
    await waitFor(() => expect(mockApi.harnessModels).toHaveBeenCalledWith('deepseek'))
    expect(mockApi.harnessModels).not.toHaveBeenCalledWith('kas')
  })

  it('keeps the install list for an Inherited bot that follows Settings', async () => {
    readout({ acp_backend: '', inherited_harness: 'kas', inherited_source: 'settings', settings_harness: 'kas' })
    setup(member())
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent(/^Inherited \(Kiro Agent\)$/))
    const options = open('model')
    expect(within(options).getByRole('radio', { name: 'claude-haiku-4' })).toBeInTheDocument()
    expect(mockApi.harnessModels).not.toHaveBeenCalled()
  })

  it('says so when the pinned harness cannot start, naming it', async () => {
    readout({ acp_backend: 'codex', harness: '', harness_error: 'crewmate_harness_unavailable: oncall cannot start' })
    setup(member())
    const notice = await screen.findByTestId('crew-profile-settings-harness-error')
    // The harness is named, never its raw id.
    expect(notice).toHaveTextContent('oncall is set to run on OpenAI Codex')
    expect(notice).not.toHaveTextContent('codex,')
    expect(rowValue('acp_backend')).toHaveTextContent('OpenAI Codex')
    // The way out sits beside the notice: it opens the harness picker.
    fireEvent.click(screen.getByTestId('crew-profile-settings-harness-fix'))
    expect(page('acp_backend')).toBeInTheDocument()
    // The pinned option agrees with the notice: it can't start here, and never
    // says it can chat (codex is not a worker harness either).
    const pinned = within(page('acp_backend')).getByRole('radio', { name: /OpenAI Codex/ })
    expect(pinned).toHaveTextContent("Can't start here.")
    expect(pinned).not.toHaveTextContent('can chat')
  })

  it('offers exactly the server list, plus Inherited', async () => {
    readout()
    setup(member())
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent('Inherited'))
    const names = within(open('acp_backend')).getAllByRole('radio').map((r) => r.getAttribute('aria-label') || r.textContent || '')
    expect(names).toHaveLength(4)
    expect(names.join('|')).toMatch(/Inherited/)
    // Kiro CLI is not on the server's list, so it is not offered.
    expect(within(page('acp_backend')).queryByRole('radio', { name: /Kiro CLI/ })).toBeNull()
  })

  it('clears the pin with Inherited', async () => {
    readout({ acp_backend: 'claude', harness: 'claude' })
    setup(member())
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent(/^Claude Code$/))
    pick('acp_backend', /Inherited/)
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { acp_backend: '' }))
  })

  it('names the known worker limits beside each harness', async () => {
    readout()
    setup(member())
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent('Inherited'))
    const options = open('acp_backend')
    // Workers run on Claude Code: no line, only real limits are named.
    expect(within(options).getByRole('radio', { name: /Claude Code/ })).not.toHaveTextContent('workers cannot start')
    expect(within(options).getByRole('radio', { name: /OpenAI Codex/ })).toHaveTextContent('workers cannot start')
    const kas = within(options).getByRole('radio', { name: /^Kiro Agent/ })
    expect(kas).not.toHaveTextContent('workers cannot start')
  })

  it('lists only harnesses a Bot can run on, and names a stored one outside them', async () => {
    // A hand-edited Kiro CLI pin: crewmates are not offered it.
    readout({ acp_backend: 'kiro', harness: 'kiro' })
    setup(member())
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent('Kiro CLI (unavailable)'))
    expect(screen.getByTestId('crew-profile-settings-harness-error')).toHaveTextContent("oncall is set to Kiro CLI, which bots can't run on here.")
    const options = open('acp_backend')
    expect(within(options).queryByRole('radio', { name: /Kiro CLI/ })).toBeNull()
    expect(within(options).getAllByRole('radio').map((r) => r.getAttribute('aria-checked'))).not.toContain('true')
  })

  it('keeps a model pin the new harness serves, and resets one it does not', async () => {
    readout({ acp_backend: 'kas', harness: 'kas' })
    // Each harness serves its own list: the pick reads the TARGET's.
    mockApi.harnessModels.mockImplementation(async (h: string) => (h === 'claude'
      ? [{ model_name: 'auto' }, { model_name: 'sonnet-cc' }]
      : [{ model_name: 'auto' }, { model_name: 'sonnet-cc' }, { model_name: 'claude-opus-5' }]))
    setup(member({ model: 'sonnet-cc', worker_model: 'claude-opus-5' }))
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent('Kiro Agent'))
    await pickClaude()
    // sonnet-cc is served on Claude Code, so it stays; claude-opus-5 is not, so it goes to the default.
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { acp_backend: 'claude', worker_model: '' }))
    expect(mockApi.harnessModels).toHaveBeenCalledWith('claude')
  })

  it('resets both model pins when the harness goes back to Inherited', async () => {
    // The server judges an unpinned Bot's models on its own route; Inherited is
    // the one value it always takes, so the card does not guess.
    readout({ acp_backend: 'claude', harness: 'claude', inherited_harness: 'kas' })
    setup(member({ model: 'sonnet-cc', worker_model: 'claude-haiku-4' }))
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent(/^Claude Code$/))
    pick('acp_backend', /Inherited/)
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { acp_backend: '', model: '', worker_model: '' }))
    expect(mockApi.harnessModels).not.toHaveBeenCalledWith('')
  })

  it('keeps both model pins when the new harness list is still cold', async () => {
    // A cold catalog answers `auto` alone: unknown, not proof the pins are gone.
    readout({ acp_backend: '', harness: 'kas' })
    mockApi.harnessModels.mockResolvedValue([{ model_name: 'auto' }])
    setup(member({ model: 'claude-opus-5', worker_model: 'claude-haiku-4' }))
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent('Inherited'))
    await pickClaude()
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { acp_backend: 'claude' }))
  })

  it('says under each harness what a pick does to the model pins', async () => {
    readout({ acp_backend: 'kas', harness: 'kas' })
    mockApi.harnessModels.mockImplementation(async (h: string) => (h === 'claude'
      ? [{ model_name: 'auto' }, { model_name: 'sonnet-cc' }]
      : h === 'codex' ? [{ model_name: 'auto' }]
        : [{ model_name: 'auto' }, { model_name: 'sonnet-cc' }, { model_name: 'claude-opus-5' }]))
    setup(member({ model: 'sonnet-cc', worker_model: 'claude-opus-5' }))
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent('Kiro Agent'))
    const options = open('acp_backend')
    const claude = within(options).getByRole('radio', { name: /Claude Code/ })
    await waitFor(() => expect(claude).toHaveTextContent('Keeps sonnet-cc.'))
    expect(claude).toHaveTextContent('Worker model goes back to Same as oncall.')
    // Inherited always resets both pins.
    expect(within(options).getByRole('radio', { name: /Inherited/ })).toHaveTextContent('Model goes back to Inherited.')
    // A cold list (auto only) says nothing about the pins; the current harness neither.
    expect(within(options).getByRole('radio', { name: /OpenAI Codex/ })).not.toHaveTextContent('Keeps')
    expect(within(options).getByRole('radio', { name: /^Kiro Agent/ })).not.toHaveTextContent('Keeps')
  })

  it('names a harness whose own model list failed on the picker page', async () => {
    readout({ acp_backend: 'kas', harness: 'kas' })
    mockApi.harnessModels.mockImplementation(async (h: string) => {
      if (h === 'codex') throw new Error('models down')
      return [{ model_name: 'auto' }, { model_name: 'sonnet-cc' }]
    })
    setup(member({ model: 'sonnet-cc' }))
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent('Kiro Agent'))
    open('acp_backend')
    expect(await screen.findByTestId('crew-profile-settings-option-models-error')).toHaveTextContent('The model list for OpenAI Codex did not load.')
  })

  it('keeps a model pin whose case differs from the served id, as the server does', async () => {
    readout({ acp_backend: 'kas', harness: 'kas' })
    mockApi.harnessModels.mockImplementation(async (h: string) => (h === 'claude'
      ? [{ model_name: 'auto' }, { model_name: 'claude-opus-5' }, { model_name: 'claude-haiku-4' }]
      : [{ model_name: 'auto' }, { model_name: 'claude-opus-5' }]))
    setup(member({ model: 'CLAUDE-OPUS-5', worker_model: ' Claude-Haiku-4 ' }))
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent('Kiro Agent'))
    const options = open('acp_backend')
    await waitFor(() => expect(within(options).getByRole('radio', { name: /Claude Code/ })).toHaveTextContent('Keeps CLAUDE-OPUS-5.'))
    fireEvent.click(within(options).getByRole('radio', { name: /Claude Code/ }))
    fireEvent.click(await screen.findByRole('button', { name: 'Accept' }))
    // Both pins are served on Claude Code up to case: nothing is reset.
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { acp_backend: 'claude' }))
  })

  it('changes nothing when the new harness model list cannot be read', async () => {
    readout({ acp_backend: 'kas', harness: 'kas' })
    mockApi.harnessModels.mockImplementation(async (h: string) => {
      if (h === 'claude') throw new Error('models down')
      return [{ model_name: 'auto' }, { model_name: 'sonnet-cc' }]
    })
    setup(member({ model: 'sonnet-cc' }))
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent('Kiro Agent'))
    await pickClaude()
    await screen.findByTestId('crew-profile-settings-error')
    expect(mockApi.updateKirocrewAgent).not.toHaveBeenCalled()
  })

  it('lets a keyboard reach the choices when the stored pin is not one of them', async () => {
    readout({ acp_backend: 'kiro', harness: 'kiro' })
    setup(member())
    await waitFor(() => expect(rowValue('acp_backend')).toHaveTextContent('Kiro CLI (unavailable)'))
    const radios = within(open('acp_backend')).getAllByRole('radio')
    expect(radios.filter((r) => r.getAttribute('tabindex') === '0')).toHaveLength(1)
    expect(radios[0]).toHaveAttribute('tabindex', '0')
  })
})

/* The per-crewmate switch for one-click Dashboard card replies. A preview, OFF by
 * default: an older gateway sends no field, and a crewmate that never opted in has
 * none, both of which read as off. The gateway enforces it; this only writes the
 * crewmate's record. */
describe('CrewProfileSettings dashboard card send', () => {
  const SWITCH = 'Send replies in one click'

  it('is off when the roster row says nothing, and off when it says false', async () => {
    setup(member())
    expect(await screen.findByRole('switch', { name: SWITCH })).toHaveAttribute('aria-checked', 'false')
  })

  it('is on only when the record says true', async () => {
    setup(member({ dashboard_card_send: true }))
    expect(await screen.findByRole('switch', { name: SWITCH })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByTestId('crew-profile-settings')).toHaveTextContent("a reply button on oncall's Dashboard tab")
  })

  it('writes the crewmate record and updates the roster row', async () => {
    mockApi.updateKirocrewAgent.mockResolvedValue({ ok: true })
    setup(member())
    fireEvent.click(await screen.findByRole('switch', { name: SWITCH }))
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { dashboard_card_send: true }))
    await waitFor(() => {
      const rows = lastQc.getQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY)
      expect(rows?.[0].dashboard_card_send).toBe(true)
    })
  })

  it('says the setting did not change when the write fails, and leaves the row alone', async () => {
    mockApi.updateKirocrewAgent.mockRejectedValue(new Error('500'))
    setup(member())
    fireEvent.click(await screen.findByRole('switch', { name: SWITCH }))
    expect(await screen.findByTestId('crew-profile-dashboard-card-send-error')).toHaveTextContent(
      "Couldn't turn on one-click send. It's still off.",
    )
    expect(lastQc.getQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY)?.[0].dashboard_card_send).toBeUndefined()
  })
})

describe('CrewProfileSettings sessions list', () => {
  it('offers no Sessions list switch: those sit in the Bot\'s Sessions list and Settings > Chat', async () => {
    setup(member({ show_sessions_in_list: true } as Partial<MemberRosterRow>))
    await screen.findByTestId('crew-profile-settings')
    expect(within(group()).queryByTestId('bot-session-list-switches')).toBeNull()
  })
})

describe('CrewProfileSettings workers at once', () => {
  it('reads No limit when the record sets none, and says what it counts and that only the owner changes it', () => {
    setup(member())
    expect(rowValue('max_workers')).toHaveTextContent('No limit')
    expect(open('max_workers')).toHaveTextContent(
      'How many sessions oncall can keep open at once: its workers and every session opened under them. ' +
      'A session counts until it is closed, even when its work is done, and at the limit a new one is refused until one closes. ' +
      "Your own chats with oncall and sub-agent runs don't count. Only you can change this, not oncall.",
    )
    expect(checked('max_workers')).toHaveAccessibleName('No limit')
  })

  it('sends No limit back as 0', async () => {
    setup(member({ max_workers: 3 }))
    pick('max_workers', 'No limit')
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { max_workers: 0 }))
  })

  it('writes the pick to the record as a number, and touches no thread', async () => {
    setup(member({ max_workers: 8 }))
    pick('max_workers', '3')
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { max_workers: 3 }))
    expect(mockApi.chatSlotModel).not.toHaveBeenCalled()
    expect(mockApi.chatSlotReasoningEffort).not.toHaveBeenCalled()
    await waitFor(() => expect(lastQc.getQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY)?.[0].max_workers).toBe(3))
  })

  it('offers a stored limit the steps do not list, checked', () => {
    setup(member({ max_workers: 5 }))
    expect(rowValue('max_workers')).toHaveTextContent('5')
    open('max_workers')
    expect(checked('max_workers')).toHaveAccessibleName('5')
  })

  // Workers can conduct sets no limit of its own (an owner decision in
  // docs/decisions): the record's 0 is No limit with the switch on too.
  it('reads No limit when the record sets none, with Workers can conduct on', () => {
    setup(member({ worker_conducts: true }))
    expect(rowValue('max_workers')).toHaveTextContent(/^No limit$/)
    open('max_workers')
    expect(checked('max_workers')).toHaveAccessibleName('No limit')
  })

  it.each([[true], [false]])('reads a limit the owner set as set, and offers No limit for 0 (switch on: %s)', (on) => {
    setup(member({ max_workers: 3, worker_conducts: on }))
    expect(rowValue('max_workers')).toHaveTextContent(/^3$/)
    open('max_workers')
    expect(checked('max_workers')).toHaveAccessibleName('3')
    expect(within(page('max_workers')).getByRole('radio', { name: 'No limit' })).toBeInTheDocument()
  })

  it('sends No limit as 0 with the switch on', async () => {
    setup(member({ max_workers: 3, worker_conducts: true }))
    pick('max_workers', 'No limit')
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { max_workers: 0 }))
  })

  // So is every other number, on the row and on each choice; a pick still saves the plain number.
  it('writes a set number and every choice in the reader\'s numerals, and still saves the number', async () => {
    onTestFinished(() => i18next.changeLanguage('en'))
    await i18next.changeLanguage('bn')
    setup(member({ max_workers: 8 }))
    expect(rowValue('max_workers').textContent).toBe('৮')
    const options = within(open('max_workers')).getAllByRole('radio')
    expect(options.map((o) => o.textContent)).toEqual([
      i18next.t('pages.membersPage.profile_worker_cap_none'), '১', '২', '৩', '৪', '৬', '৮', '১২', '১৬', '২৪', '৩২',
    ])
    expect(checked('max_workers')).toHaveAttribute('data-testid', 'crew-profile-option-max_workers-8')
    fireEvent.click(within(page('max_workers')).getByRole('radio', { name: '৩' }))
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { max_workers: 3 }))
  })

  it('writes a stored number the steps do not list in the reader\'s numerals too', async () => {
    onTestFinished(() => i18next.changeLanguage('en'))
    await i18next.changeLanguage('bn')
    setup(member({ max_workers: 5 }))
    expect(rowValue('max_workers').textContent).toBe('৫')
    open('max_workers')
    expect(checked('max_workers')).toHaveAccessibleName('৫')
    expect(checked('max_workers')).toHaveAttribute('data-testid', 'crew-profile-option-max_workers-5')
  })

  // No pick writes such a value, so there is no count to format: it reads as stored, never as NaN.
  it.each([[2.5, '2.5'], [-1, '-1']])('reads a stored %s, not a whole number, as the record holds it', async (stored, shown) => {
    onTestFinished(() => i18next.changeLanguage('en'))
    await i18next.changeLanguage('bn')
    setup(member({ max_workers: stored }))
    expect(rowValue('max_workers').textContent).toBe(shown)
    open('max_workers')
    expect(checked('max_workers')).toHaveAccessibleName(shown)
  })

  it('keeps every English choice a plain number', () => {
    setup(member({ max_workers: 8 }))
    expect(rowValue('max_workers').textContent).toBe('8')
    expect(within(open('max_workers')).getAllByRole('radio').map((o) => o.textContent)).toEqual([
      'No limit', '1', '2', '3', '4', '6', '8', '12', '16', '24', '32',
    ])
  })

  it('keeps No limit as the switch is flipped', async () => {
    setupRosterBacked(member())
    const value = () => screen.getByTestId('crew-profile-setting-max_workers-value')
    expect(value()).toHaveTextContent(/^No limit$/)
    const flip = () => screen.getByRole('switch', { name: "Let oncall's workers hand parts of a task to further workers" })
    fireEvent.click(flip())
    // A busy switch takes no press: wait for the save.
    await waitFor(() => expect(flip()).not.toHaveAttribute('aria-busy', 'true'))
    expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { worker_conducts: true })
    expect(value()).toHaveTextContent(/^No limit$/)
    fireEvent.click(flip())
    await waitFor(() => expect(flip()).not.toHaveAttribute('aria-busy', 'true'))
    expect(value()).toHaveTextContent(/^No limit$/)
  })
})
