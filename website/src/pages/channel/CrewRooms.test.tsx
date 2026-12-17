// The Channels page's rooms on connected crews (#52817), behind the "Chat on a
// crew" preview: one section per crew under its name, below the local rooms; a
// crew that could not be read says so; an open crew room reads and posts
// through the hub's proxy and re-reads on a fixed interval only while it is
// open and the page is visible and its last read did not fail (the hub
// restarting the crew does not count), and offers no other room action.
import { onTestFinished } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import ChannelPage from '../ChannelPage'
import { CREW_ROOM_POST_MAX, CREW_ROOM_REFRESH_MS, CrewRoomPane } from './CrewRooms'
import { api, type InstanceView } from '../../api/client'
import { ApiError } from '../../api/apiError'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { PREVIEW_REMOTE_CREW_CHAT } from '../../utils/previewFlags'
import { namedCeiling } from '../../test/namedCeiling'
import { recentErrors } from '../../utils/errorReport'

vi.mock('../../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      listInstances: vi.fn(),
      crewPeerRooms: vi.fn(),
      crewPeerPost: vi.fn(),
      connectInstance: vi.fn(),
      channelCreate: vi.fn(),
      channelsList: vi.fn(),
      channelGet: vi.fn(),
      channelPresets: vi.fn(),
    },
  }
})

const crewPeerRooms = vi.mocked(api.crewPeerRooms)
const crewPeerPost = vi.mocked(api.crewPeerPost)

// The sections sit behind a chain: the local list, the ['instances'] read, then
// one proxied room list per crew.
const CREW_ROOMS_CHAIN = () => namedCeiling('CREW_ROOMS_READY', 5000)

function crew(id: string, name: string): InstanceView {
  return {
    id, name, ssh_host: id, remote_port: 0, local_port: 0, ttl: '', remote_bin: '',
    connection_method: 'ssh', ssm_target: '', aws_profile: '', aws_region: '', ssm_run_as: '',
    was_connected: true, status: { instance_id: id, state: 'connected' },
  }
}

// The crew room shares its id with the local room on purpose: a local socket
// event for that id must still leave the crew room alone.
const ROOM_ID = 'r1'
const roomMessages = (extra: object[] = []) => [
  { id: 'm1', from_id: 'human', from_role: 'You', content: 'seeded on the crew', msg_type: 'progress', timestamp: 1_700_000_000, reply_count: 1 },
  { id: 'm2', from_id: 'a1', from_role: 'Writer', content: 'a reply in the thread', msg_type: 'progress', timestamp: 1_700_000_001, thread_id: 'm1' },
  {
    id: 'm3', from_id: 'a1', from_role: 'Writer', msg_type: 'approval', timestamp: 1_700_000_002,
    content: 'Approval needed: **Running: ls**\n```\nls\n```',
    meta: { tool_title: 'Running: ls', tool_input: 'ls', command_grantable: '1' },
  },
  ...extra,
]
let crewRoom = { id: ROOM_ID, topic: 'release notes', members: { a1: { id: 'a1', role: 'Writer', state: 'listening' } }, messages: roomMessages() }
const CREATED_ROOM = { id: 'r2', topic: 'fresh local room', members: {}, messages: [] }

// `roomDown`: the crew lists its rooms, then fails every read of the room.
// `localRooms: false`: this computer has no room of its own.
function setup({ preview = true, roomDown = false, localRooms = true } = {}) {
  if (preview) localStorage.setItem(PREVIEW_REMOTE_CREW_CHAT, '1')
  const local = { id: ROOM_ID, topic: 'local room', members: {}, messages: [] }
  vi.mocked(api.channelsList).mockResolvedValue({ channels: localRooms ? [local] : [] })
  vi.mocked(api.channelGet).mockResolvedValue(local)
  vi.mocked(api.channelPresets).mockResolvedValue({ presets: undefined })
  vi.mocked(api.channelCreate).mockResolvedValue({ channel: CREATED_ROOM })
  vi.mocked(api.listInstances).mockResolvedValue({
    active: true,
    instances: [crew('a', 'Lab box'), crew('b', 'Cloud box'), crew('c', 'Spare box')],
    warm_set_cap: 0,
    sso: {} as Awaited<ReturnType<typeof api.listInstances>>['sso'],
  })
  crewPeerRooms.mockImplementation(async (id: string, path: string) => {
    if (id === 'b') throw new Error('crew tunnel closed')
    if (path === 'api/channels') return { channels: id === 'a' ? [{ ...crewRoom, messages: [] }] : [] }
    if (id === 'a' && path === 'api/channels/' + ROOM_ID) {
      if (roomDown) throw new Error('crew went away')
      return crewRoom
    }
    throw new Error('unexpected read ' + path)
  })
  crewPeerPost.mockResolvedValue({ ok: true })
  return renderWithProviders(<ChannelPage />)
}

const roomReads = () => crewPeerRooms.mock.calls.filter(([id, path]) => id === 'a' && path === 'api/channels/' + ROOM_ID).length

// The proxy's answer for a crew it could not reach.
const proxyUnreachable = () => new ApiError(502, 'peer did not answer (ServerDisconnectedError)',
  JSON.stringify({ error: 'peer did not answer (ServerDisconnectedError)', code: 'proxy_peer_unreachable' }))

async function openCrewRoom() {
  const section = await screen.findByRole('region', { name: 'Lab box' }, CREW_ROOMS_CHAIN())
  fireEvent.click(await within(section).findByText('release notes', undefined, CREW_ROOMS_CHAIN()))
  return within(await screen.findByTestId('crew-room-pane'))
}

let visibility: DocumentVisibilityState = 'visible'

beforeAll(() => {
  // jsdom implements neither scroll method the room lists call.
  Element.prototype.scrollIntoView = vi.fn()
  Element.prototype.scrollTo = vi.fn()
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visibility })
})

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.connectInstance).mockReset()
  visibility = 'visible'
  crewRoom = { ...crewRoom, messages: roomMessages() }
})

afterEach(() => {
  vi.useRealTimers()
})

describe('CrewRooms', () => {
  it('reads nothing from any crew and shows no section with the preview off', async () => {
    setup({ preview: false })
    await screen.findByRole('button', { name: /local room/ })
    expect(screen.queryByTestId('crew-rooms-section')).not.toBeInTheDocument()
    expect(api.listInstances).not.toHaveBeenCalled()
    expect(crewPeerRooms).not.toHaveBeenCalled()
  })

  it('lists each crew under its name below the local rooms, with an unreadable and an empty crew saying so', async () => {
    setup()
    const lab = await screen.findByRole('region', { name: 'Lab box' }, CREW_ROOMS_CHAIN())
    await within(lab).findByText('release notes', undefined, CREW_ROOMS_CHAIN())
    expect(crewPeerRooms).toHaveBeenCalledWith('a', 'api/channels')
    // The local room keeps its own row, outside every crew section.
    const localRow = screen.getByRole('button', { name: /local room/ })
    for (const section of screen.getAllByTestId('crew-rooms-section')) expect(section).not.toContainElement(localRow)
    const cloud = screen.getByRole('region', { name: 'Cloud box' })
    expect(await within(cloud).findByTestId('crew-rooms-error', undefined, CREW_ROOMS_CHAIN())).toHaveTextContent('crew tunnel closed')
    const spare = screen.getByRole('region', { name: 'Spare box' })
    expect(await within(spare).findByText(i18nT('pages.channelPage.crew_rooms_empty'), undefined, CREW_ROOMS_CHAIN())).toBeInTheDocument()
  })

  it('offers no agent hand-off on an unreadable crew, which would leave the open room and its draft', async () => {
    setup()
    const pane = await openCrewRoom()
    fireEvent.change(pane.getByRole('textbox'), { target: { value: 'an unsent draft' } })
    const cloud = screen.getByRole('region', { name: 'Cloud box' })
    const notice = await within(cloud).findByTestId('crew-rooms-error', undefined, CREW_ROOMS_CHAIN())
    expect(notice).toHaveTextContent('crew tunnel closed')
    expect(within(notice).queryByRole('button', { name: i18nT('components.askAgent.ask_the_agent') })).not.toBeInTheDocument()
    expect(pane.getByRole('textbox')).toHaveValue('an unsent draft')
  })

  it('opens a crew room from its read, posts through the proxy and reads the room again', async () => {
    setup()
    const pane = await openCrewRoom()
    expect(await pane.findByText('seeded on the crew')).toBeInTheDocument()
    // The read's thread reply is shown; no thread is offered to open or reply in.
    expect(pane.getByText('a reply in the thread')).toBeInTheDocument()
    // No other room action, and no thread to open or reply in: the approval's
    // way to its crew and the composer's Send are the pane's only controls.
    expect(pane.getAllByRole('button').map(b => b.textContent?.trim())).toEqual([
      i18nT('pages.chat.crewWindow.open_crew_dashboard', { name: 'Lab box' }), i18nT('pages.channelPage.send'),
    ])
    const before = roomReads()
    crewRoom = { ...crewRoom, messages: roomMessages([{ id: 'm4', from_id: 'human', from_role: 'You', content: 'posted from the hub', msg_type: 'progress', timestamp: 1_700_000_003 }]) }
    fireEvent.change(pane.getByRole('textbox'), { target: { value: 'posted from the hub @Writer' } })
    fireEvent.click(pane.getByRole('button', { name: i18nT('pages.channelPage.send') }))
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledWith('a', 'api/channels/' + ROOM_ID + '/messages', { content: 'posted from the hub @Writer', mention: ['a1'] }))
    expect(await pane.findByText('posted from the hub')).toBeInTheDocument()
    expect(roomReads()).toBeGreaterThan(before)
    expect(api.channelPresets).toHaveBeenCalledTimes(1)
  })

  it('renders an approval read-only, with a line naming the crew to answer it on', async () => {
    setup()
    const pane = await openCrewRoom()
    const hint = await pane.findByTestId('crew-room-approval-hint')
    expect(hint).toHaveTextContent(i18nT('pages.channelPage.crew_room_approval_hint', { crew: 'Lab box' }))
    expect(pane.queryByRole('button', { name: /approve|reject|trust/i })).not.toBeInTheDocument()
  })

  it('names the crew under an approval that is a thread reply, too', async () => {
    const [parent, , approval] = roomMessages()
    crewRoom = { ...crewRoom, messages: [parent, { ...approval, content: 'Approval needed in the thread', thread_id: 'm1' }] }
    setup()
    const pane = await openCrewRoom()
    const hint = await pane.findByTestId('crew-room-approval-hint')
    expect(hint).toHaveTextContent(i18nT('pages.channelPage.crew_room_approval_hint', { crew: 'Lab box' }))
    // In the reply's own row, under its parent.
    expect(hint.parentElement).toContainElement(pane.getByText('Approval needed in the thread'))
    expect(hint.parentElement?.parentElement).toContainElement(pane.getByText('seeded on the crew'))
  })

  it('switches to the crew from the button under an approval', async () => {
    const page = setup()
    vi.mocked(api.connectInstance).mockResolvedValue({ instance_id: 'a', state: 'connecting' })
    const pane = await openCrewRoom()
    const hint = await pane.findByTestId('crew-room-approval-hint')
    fireEvent.click(within(hint).getByRole('button', { name: i18nT('pages.chat.crewWindow.open_crew_dashboard', { name: 'Lab box' }) }))
    expect(page.store.getState().instances.activeId).toBe('a')
  })

  it('leaves the crew room alone on a local channel_message event for the same id', async () => {
    setup()
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    act(() => {
      window.dispatchEvent(new CustomEvent('kirocrew-channel', {
        detail: { type: 'channel_message', data: { channel_id: ROOM_ID, message: { id: 'local-1', from_id: 'human', from_role: 'You', content: 'a local message', msg_type: 'progress', timestamp: 1_700_000_010 } } },
      }))
      window.dispatchEvent(new CustomEvent('kirocrew-channel', {
        detail: { type: 'channel_agent_status', data: { channel_id: ROOM_ID, agent_id: 'a1', state: 'working' } },
      }))
    })
    expect(pane.queryByText('a local message')).not.toBeInTheDocument()
    expect(pane.queryByText(i18nT('pages.channelPage.is_working'), { exact: false })).not.toBeInTheDocument()
    expect(pane.getByText('seeded on the crew')).toBeInTheDocument()
  })

  it('re-reads the open room on the interval only while it is open and the page is visible', async () => {
    setup()
    const section = await screen.findByRole('region', { name: 'Lab box' }, CREW_ROOMS_CHAIN())
    const row = await within(section).findByText('release notes', undefined, CREW_ROOMS_CHAIN())
    expect(roomReads()).toBe(0)
    // Installed after the last real-timer wait, so the room's interval is armed on the fake clock.
    vi.useFakeTimers()
    fireEvent.click(row)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(roomReads()).toBe(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_ROOM_REFRESH_MS) })
    expect(roomReads()).toBe(2)
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_ROOM_REFRESH_MS) })
    expect(roomReads()).toBe(3)
    // Hidden page: the interval reads nothing.
    visibility = 'hidden'
    act(() => { window.dispatchEvent(new Event('visibilitychange')) })
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_ROOM_REFRESH_MS * 3) })
    expect(roomReads()).toBe(3)
    visibility = 'visible'
    act(() => { window.dispatchEvent(new Event('visibilitychange')) })
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_ROOM_REFRESH_MS) })
    const visibleAgain = roomReads()
    expect(visibleAgain).toBeGreaterThan(3)
    // Closed (the local room opened instead): no read at all after that.
    fireEvent.click(screen.getByRole('button', { name: /local room/ }))
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(screen.queryByTestId('crew-room-pane')).not.toBeInTheDocument()
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_ROOM_REFRESH_MS * 4) })
    expect(roomReads()).toBe(visibleAgain)
  })

  // Each failed read journals a dashboard-wide error report, so the interval
  // stops at the first one instead of filing one every interval.
  it('stops re-reading the open room once a read has failed', async () => {
    setup({ roomDown: true })
    const section = await screen.findByRole('region', { name: 'Lab box' }, CREW_ROOMS_CHAIN())
    const row = await within(section).findByText('release notes', undefined, CREW_ROOMS_CHAIN())
    // Installed after the last real-timer wait, so the room's interval is armed on the fake clock.
    vi.useFakeTimers()
    fireEvent.click(row)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(roomReads()).toBe(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_ROOM_REFRESH_MS * 4) })
    expect(roomReads()).toBe(1)
    expect(screen.getByTestId('crew-room-error')).toHaveTextContent('crew went away')
  })

  it('keeps re-reading the open room while the hub restarts its crew, and journals nothing for it', async () => {
    setup()
    // The room's reads go over the real wire, so the error journal sees what the poll sees.
    const { api: wire } = await vi.importActual<typeof import('../../api/client')>('../../api/client')
    const answer = crewPeerRooms.getMockImplementation()!
    crewPeerRooms.mockImplementation((id: string, path: string) => (path === 'api/channels/' + ROOM_ID ? wire.crewPeerRooms(id, path) : answer(id, path)))
    const roomUrl = '/api/instances/a/proxy/api/channels/' + ROOM_ID
    const reply = (status: number, body: object) => ({
      ok: status < 300, status, url: roomUrl, headers: { get: () => null },
      json: async () => body, text: async () => JSON.stringify(body),
    }) as unknown as Response
    // One restarting answer, then the room with a message posted meanwhile.
    const replies = [
      reply(503, { error: 'the crew is restarting', code: 'proxy_peer_restarting' }),
      reply(200, { ...crewRoom, messages: roomMessages([{ id: 'm4', from_id: 'a1', from_role: 'Writer', content: 'back after the restart', msg_type: 'progress', timestamp: 1_700_000_003 }]) }),
    ]
    const send = globalThis.fetch.bind(globalThis)
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => (
      String(input) === roomUrl ? Promise.resolve(replies.length > 1 ? replies.shift()! : replies[0]) : send(input, init)))
    onTestFinished(() => fetchSpy.mockRestore())
    const section = await screen.findByRole('region', { name: 'Lab box' }, CREW_ROOMS_CHAIN())
    const row = await within(section).findByText('release notes', undefined, CREW_ROOMS_CHAIN())
    // Installed after the last real-timer wait, so the room's interval is armed on the fake clock.
    vi.useFakeTimers()
    fireEvent.click(row)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(roomReads()).toBe(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_ROOM_REFRESH_MS) })
    expect(roomReads()).toBe(2)
    // React Query renders the read through a 0 ms timer, which the fake clock sets
    // 1 ms out when it is armed inside an advance, as that read's is.
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(screen.getByText('back after the restart')).toBeInTheDocument()
    expect(recentErrors().filter(e => e.code === 'proxy_peer_restarting')).toHaveLength(0)
  })

  it('shows a local room created while a crew room is open, in place of the crew room', async () => {
    setup()
    // By id, so opening the created room reads that room, not the first one.
    const readLocal = vi.mocked(api.channelGet).getMockImplementation()
    vi.mocked(api.channelGet).mockImplementation(async (id: string) => (id === CREATED_ROOM.id ? CREATED_ROOM : readLocal?.(id)))
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.channelPage.new') }))
    const dialog = await screen.findByRole('dialog', { name: i18nT('pages.channelPage.new_channel') })
    fireEvent.change(within(dialog).getByLabelText(i18nT('pages.channelPage.topic')), { target: { value: CREATED_ROOM.topic } })
    fireEvent.click(within(dialog).getByRole('button', { name: i18nT('pages.channelPage.create') }))
    expect(await screen.findByRole('heading', { name: CREATED_ROOM.topic })).toBeInTheDocument()
    expect(screen.queryByTestId('crew-room-pane')).not.toBeInTheDocument()
  })

  it('names the empty local list after this computer and points the empty pane at the list while a crew section shows', async () => {
    // Preview off: the page's own onboarding copy, as before.
    const off = setup({ preview: false, localRooms: false })
    expect(await screen.findByText(i18nT('pages.channelPage.no_channels_yet'))).toBeInTheDocument()
    expect(screen.getByText(i18nT('pages.channelPage.create_a_channel_to_get_started'))).toBeInTheDocument()
    off.unmount()
    setup({ localRooms: false })
    await screen.findByRole('region', { name: 'Lab box' }, CREW_ROOMS_CHAIN())
    expect(screen.getByText(i18nT('pages.channelPage.no_channels_on_this_computer'))).toBeInTheDocument()
    expect(screen.getByText(i18nT('pages.channelPage.open_a_channel_from_the_list_or_create_one'))).toBeInTheDocument()
    expect(screen.queryByText(i18nT('pages.channelPage.no_channels_yet'))).not.toBeInTheDocument()
    expect(screen.queryByText(i18nT('pages.channelPage.create_a_channel_to_get_started'))).not.toBeInTheDocument()
  })

  it('closes the open crew room when the preview turns off, and reads no room that is off screen', async () => {
    const page = setup()
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    // Turned off in another dashboard tab.
    act(() => {
      localStorage.removeItem(PREVIEW_REMOTE_CREW_CHAT)
      window.dispatchEvent(new StorageEvent('storage', { key: PREVIEW_REMOTE_CREW_CHAT, newValue: null }))
    })
    expect(await screen.findByRole('heading', { name: 'local room' })).toBeInTheDocument()
    expect(screen.queryByTestId('crew-room-pane')).not.toBeInTheDocument()
    expect(screen.queryByTestId('crew-rooms-section')).not.toBeInTheDocument()
    page.unmount()

    // A narrow layout's Back keeps the pane mounted but hidden (`shown` false).
    crewPeerRooms.mockResolvedValue(crewRoom)
    const room = { crewId: 'a', crewName: 'Lab box', roomId: ROOM_ID }
    const before = roomReads()
    // Installed before the pane mounts, so its interval is armed on the fake clock.
    vi.useFakeTimers()
    const { rerender } = renderWithProviders(<CrewRoomPane room={room} shown isMobile onBack={() => {}} draft="" onDraft={() => {}} />)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(roomReads()).toBe(before + 1)
    rerender(<CrewRoomPane room={room} shown={false} isMobile onBack={() => {}} draft="" onDraft={() => {}} />)
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_ROOM_REFRESH_MS * 3) })
    expect(roomReads()).toBe(before + 1)
  })

  it('goes back to the room list on a narrow layout when the open room\'s crew stops showing', async () => {
    const wide = window.matchMedia.bind(window)
    const media = vi.spyOn(window, 'matchMedia').mockImplementation(query => query === '(max-width: 767px)'
      ? { matches: true, media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() } as unknown as MediaQueryList
      : wide(query))
    onTestFinished(() => media.mockRestore())
    // The list column, which holds New: hidden while a room is open.
    const roomList = () => screen.getByText(i18nT('pages.channelPage.new')).parentElement!.parentElement!
    // No local room, so the list is the only way on: the preview turns off.
    const first = setup({ localRooms: false })
    await openCrewRoom()
    expect(roomList()).toHaveClass('hidden')
    act(() => {
      localStorage.removeItem(PREVIEW_REMOTE_CREW_CHAT)
      window.dispatchEvent(new StorageEvent('storage', { key: PREVIEW_REMOTE_CREW_CHAT, newValue: null }))
    })
    await waitFor(() => expect(roomList()).not.toHaveClass('hidden'))
    expect(screen.queryByTestId('crew-room-pane')).not.toBeInTheDocument()
    first.unmount()
    // The open room's crew leaves the switcher while another crew stays.
    const second = setup({ localRooms: false })
    await openCrewRoom()
    expect(roomList()).toHaveClass('hidden')
    const listed = second.queryClient.getQueryData<Awaited<ReturnType<typeof api.listInstances>>>(['instances'])!
    act(() => { second.queryClient.setQueryData(['instances'], { ...listed, instances: listed.instances.filter(i => i.id !== 'a') }) })
    await waitFor(() => expect(roomList()).not.toHaveClass('hidden'))
    expect(screen.queryByTestId('crew-room-pane')).not.toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Cloud box' })).toBeInTheDocument()
  })

  it('keeps a draft typed while a post was in flight once that post lands', async () => {
    setup()
    let land: (value: unknown) => void = () => {}
    crewPeerPost.mockImplementation(() => new Promise(resolve => { land = resolve }))
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    const box = pane.getByRole('textbox')
    const send = pane.getByRole('button', { name: i18nT('pages.channelPage.send') })
    fireEvent.change(box, { target: { value: 'first post' } })
    fireEvent.click(send)
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledTimes(1))
    fireEvent.change(box, { target: { value: 'the next draft' } })
    crewRoom = { ...crewRoom, messages: roomMessages([{ id: 'm4', from_id: 'human', from_role: 'You', content: 'first post', msg_type: 'progress', timestamp: 1_700_000_003 }]) }
    await act(async () => { land({ ok: true }) })
    // The re-read after the post renders after the post's own success handler ran.
    expect(await pane.findByText('first post')).toBeInTheDocument()
    expect(box).toHaveValue('the next draft')
    // A draft left as it was sent still clears.
    fireEvent.click(send)
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledTimes(2))
    await act(async () => { land({ ok: true }) })
    await waitFor(() => expect(box).toHaveValue(''))
  })

  it('posts a draft once while its post is in flight across a room switch, and clears it when that post lands', async () => {
    setup()
    let land: (value: unknown) => void = () => {}
    crewPeerPost.mockImplementation(() => new Promise(resolve => { land = resolve }))
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    fireEvent.change(pane.getByRole('textbox'), { target: { value: 'first post' } })
    fireEvent.click(pane.getByRole('button', { name: i18nT('pages.channelPage.send') }))
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledTimes(1))
    // Away and back: the pane remounts while that post is still in flight.
    fireEvent.click(screen.getByRole('button', { name: /local room/ }))
    expect(await screen.findByRole('heading', { name: 'local room' })).toBeInTheDocument()
    const back = await openCrewRoom()
    await back.findByText('seeded on the crew')
    const box = back.getByRole('textbox')
    const send = back.getByRole('button', { name: i18nT('pages.channelPage.send') })
    expect(box).toHaveValue('first post')
    expect(send).toBeDisabled()
    fireEvent.click(send)
    fireEvent.keyDown(box, { key: 'Enter' })
    await act(async () => { land({ ok: true }) })
    await waitFor(() => expect(box).toHaveValue(''))
    expect(crewPeerPost).toHaveBeenCalledTimes(1)
  })

  it('refuses a post longer than the crew keeps, counting code points, and keeps its text', async () => {
    setup()
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    const box = pane.getByRole('textbox')
    const send = pane.getByRole('button', { name: i18nT('pages.channelPage.send') })
    // One code point, two UTF-16 units.
    const astral = '\u{1D49C}'
    const over = astral + 'a'.repeat(CREW_ROOM_POST_MAX)
    fireEvent.change(box, { target: { value: over } })
    expect(send).toBeDisabled()
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(pane.getByTestId('crew-room-post-too-long')).toHaveTextContent(i18nT('pages.channelPage.crew_room_post_too_long', { max: fmtNumber(CREW_ROOM_POST_MAX) }))
    expect(box).toHaveValue(over)
    // At the limit in code points, past it in UTF-16 units: it posts.
    const atLimit = astral + 'a'.repeat(CREW_ROOM_POST_MAX - 1)
    expect(atLimit.length).toBeGreaterThan(CREW_ROOM_POST_MAX)
    fireEvent.change(box, { target: { value: atLimit } })
    expect(pane.queryByTestId('crew-room-post-too-long')).not.toBeInTheDocument()
    fireEvent.click(send)
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledWith('a', 'api/channels/' + ROOM_ID + '/messages', { content: atLimit, mention: undefined }))
    expect(crewPeerPost).toHaveBeenCalledTimes(1)
  })

  it('shows a peer room record whose rendered text is not text as a failed read, and keeps the page', async () => {
    // The list: a room whose topic is an object.
    const first = setup()
    const listed = crewPeerRooms.getMockImplementation()!
    crewPeerRooms.mockImplementation(async (id: string, path: string) => (id === 'a' && path === 'api/channels'
      ? { channels: [{ ...crewRoom, topic: { text: 'release notes' }, messages: [] }] }
      : listed(id, path)))
    const lab = await screen.findByRole('region', { name: 'Lab box' }, CREW_ROOMS_CHAIN())
    expect(await within(lab).findByTestId('crew-rooms-error', undefined, CREW_ROOMS_CHAIN())).toHaveTextContent(i18nT('pages.channelPage.crew_rooms_unreachable'))
    expect(await screen.findByRole('button', { name: /local room/ })).toBeInTheDocument()
    first.unmount()
    // The room read: an agent's message with no role to draw its avatar from.
    setup()
    const read = crewPeerRooms.getMockImplementation()!
    crewPeerRooms.mockImplementation(async (id: string, path: string) => (id === 'a' && path === 'api/channels/' + ROOM_ID
      ? { ...crewRoom, messages: [{ ...roomMessages()[1], from_role: undefined }] }
      : read(id, path)))
    const pane = await openCrewRoom()
    // Named once: the record has no words of its own to show under a title.
    expect((await pane.findByTestId('crew-room-error')).textContent).toBe(i18nT('pages.channelPage.failed_to_load_channel'))
  })

  it('says a crew the proxy cannot reach is unreachable, with a way to it, in place of the proxy\'s exception', async () => {
    const dashboard = i18nT('pages.chat.crewWindow.open_crew_dashboard', { name: 'Lab box' })
    // The room read, and another crew's list read.
    const first = setup()
    const answer = crewPeerRooms.getMockImplementation()!
    crewPeerRooms.mockImplementation(async (id: string, path: string) => {
      if ((id === 'a' && path === 'api/channels/' + ROOM_ID) || (id === 'c' && path === 'api/channels')) throw proxyUnreachable()
      return answer(id, path)
    })
    const pane = await openCrewRoom()
    const readError = await pane.findByTestId('crew-room-error')
    expect(readError).toHaveTextContent(i18nT('pages.chat.crewWindow.unreachable', { name: 'Lab box' }))
    expect(readError).not.toHaveTextContent('ServerDisconnectedError')
    expect(within(readError).getByRole('button', { name: dashboard })).toBeInTheDocument()
    const spare = screen.getByRole('region', { name: 'Spare box' })
    const listError = await within(spare).findByTestId('crew-rooms-error', undefined, CREW_ROOMS_CHAIN())
    expect(listError).toHaveTextContent(i18nT('pages.chat.crewWindow.unreachable', { name: 'Spare box' }))
    expect(listError).not.toHaveTextContent('ServerDisconnectedError')
    first.unmount()
    // A post.
    setup()
    crewPeerPost.mockRejectedValue(proxyUnreachable())
    const room = await openCrewRoom()
    await room.findByText('seeded on the crew')
    fireEvent.change(room.getByRole('textbox'), { target: { value: 'into the void' } })
    fireEvent.click(room.getByRole('button', { name: i18nT('pages.channelPage.send') }))
    const postError = await room.findByTestId('crew-room-post-error')
    expect(postError).toHaveTextContent(i18nT('pages.chat.crewWindow.unreachable', { name: 'Lab box' }))
    expect(postError).not.toHaveTextContent('ServerDisconnectedError')
    expect(within(postError).getByRole('button', { name: dashboard })).toBeInTheDocument()
    expect(room.getByRole('textbox')).toHaveValue('into the void')
  })

  it('keeps a crew room\'s unsent draft across a room switch, and hands it to no other room', async () => {
    setup()
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    fireEvent.change(pane.getByRole('textbox'), { target: { value: 'an unsent crew draft' } })
    fireEvent.click(screen.getByRole('button', { name: /local room/ }))
    expect(await screen.findByRole('heading', { name: 'local room' })).toBeInTheDocument()
    expect(screen.getByRole('textbox')).toHaveValue('')
    const back = await openCrewRoom()
    expect(back.getByRole('textbox')).toHaveValue('an unsent crew draft')
  })

  it('posts nothing until the first room read lands, so an @mention in the draft is kept', async () => {
    setup()
    let release: () => void = () => {}
    const held = new Promise<void>(resolve => { release = resolve })
    const answer = crewPeerRooms.getMockImplementation()
    crewPeerRooms.mockImplementation(async (id: string, path: string) => {
      if (id === 'a' && path === 'api/channels/' + ROOM_ID) await held
      return answer?.(id, path)
    })
    const pane = await openCrewRoom()
    await waitFor(() => expect(roomReads()).toBe(1))
    const box = pane.getByRole('textbox')
    const send = pane.getByRole('button', { name: i18nT('pages.channelPage.send') })
    expect(send).toBeDisabled()
    // Drafting stays open; Enter and Send both wait for the read.
    fireEvent.change(box, { target: { value: '@Writer, the release notes' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    fireEvent.click(send)
    expect(send).toBeDisabled()
    expect(crewPeerPost).not.toHaveBeenCalled()
    await act(async () => { release() })
    expect(await pane.findByText('seeded on the crew')).toBeInTheDocument()
    expect(send).toBeEnabled()
    expect(box).toHaveValue('@Writer, the release notes')
    fireEvent.click(send)
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledWith('a', 'api/channels/' + ROOM_ID + '/messages', { content: '@Writer, the release notes', mention: ['a1'] }))
    expect(crewPeerPost).toHaveBeenCalledTimes(1)
  })

  it('shows a reply whose parent is older than the read on its own', async () => {
    // The read window kept the reply (m2) and not its parent (m1).
    crewRoom = { ...crewRoom, messages: [roomMessages()[1]] }
    setup()
    const pane = await openCrewRoom()
    expect(await pane.findByText('a reply in the thread')).toBeInTheDocument()
    expect(pane.queryByText(i18nT('pages.chat.crewWindow.empty'))).not.toBeInTheDocument()
  })

  it('scrolls the list to a new last message even when the read keeps its count', async () => {
    setup()
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    // Same count, a new last message: a full read window after a post.
    crewRoom = { ...crewRoom, messages: [...roomMessages().slice(0, -1), { id: 'm4', from_id: 'human', from_role: 'You', content: 'the newest post', msg_type: 'progress', timestamp: 1_700_000_003 }] }
    expect(crewRoom.messages).toHaveLength(roomMessages().length)
    // Typing flushes the first read's own scroll, so the count below starts after it.
    fireEvent.change(pane.getByRole('textbox'), { target: { value: 'the newest post' } })
    const scrolls = vi.mocked(Element.prototype.scrollTo).mock.calls.length
    fireEvent.click(pane.getByRole('button', { name: i18nT('pages.channelPage.send') }))
    expect(await pane.findByText('the newest post')).toBeInTheDocument()
    await waitFor(() => expect(vi.mocked(Element.prototype.scrollTo).mock.calls.length).toBeGreaterThan(scrolls))
  })
})
