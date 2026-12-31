// The Channels page's rooms on connected crews (#52817), behind the "Chat on a
// crew" preview: one section per crew under its name, below the local rooms; a
// crew that could not be read says so; an open crew room reads and posts
// through the hub's proxy and re-reads on a fixed interval only while it is
// open, the page is visible, no crew's dashboard covers it and its last read
// did not fail (an answer the room parser does not journal, such as a tunnel
// being rebuilt, a restart or a boot, does not count), and offers no other
// room action.
import { onTestFinished } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import ChannelPage from '../ChannelPage'
import { CREW_ROOM_POST_MAX, CREW_ROOM_REFRESH_MS, CREW_ROOMS_REFRESH_MS, CrewRoomPane } from './CrewRooms'
import { api, type InstanceView } from '../../api/client'
import { ApiError } from '../../api/apiError'
import { setActiveId } from '../../store/instancesSlice'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { PREVIEW_REMOTE_CREW_CHAT } from '../../utils/previewFlags'
import { namedCeiling } from '../../test/namedCeiling'
import { recentErrors } from '../../utils/errorReport'
import { confirmAction } from '../../test/confirmAction'
import { setTerminalEnabledFlag } from '../../utils/terminalRegistry'
import { setInternalNavHandler } from '../../utils/internalNav'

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
      channelClose: vi.fn(),
      channelsList: vi.fn(),
      channelGet: vi.fn(),
      channelPresets: vi.fn(),
      channelClearContext: vi.fn(),
    },
  }
})

const crewPeerRooms = vi.mocked(api.crewPeerRooms)
const crewPeerPost = vi.mocked(api.crewPeerPost)

// The sections sit behind a chain: the local list, the ['instances'] read, then
// one proxied room list per crew.
const CREW_ROOMS_CHAIN = () => namedCeiling('CREW_ROOMS_READY', 5000)
// A post's success handler starts the re-reads of its room (at once, or when the
// room is next shown) and of the crew's room list, which land after it.
const CREW_ROOM_REREAD = () => namedCeiling('CREW_ROOM_REREAD', 5000)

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
const listReads = () => crewPeerRooms.mock.calls.filter(([id, path]) => id === 'a' && path === 'api/channels').length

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
  vi.mocked(api.channelClose).mockReset()
  vi.mocked(api.channelClearContext).mockReset()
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
    // The re-read the post's success handler starts.
    expect(await pane.findByText('posted from the hub', undefined, CREW_ROOM_REREAD())).toBeInTheDocument()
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

  it('names the open room\'s crew by its new name after a rename, keeping the unsent draft', async () => {
    const page = setup()
    const pane = await openCrewRoom()
    // The room's own read through the proxy, at the end of the chain that listed it.
    await pane.findByText('seeded on the crew', undefined, CREW_ROOMS_CHAIN())
    fireEvent.change(pane.getByRole('textbox'), { target: { value: 'an unsent draft' } })
    expect(pane.getByText('Lab box')).toBeInTheDocument()
    // Renamed in Settings from another tab: the next ['instances'] read lands in the cache with the new name.
    const listed = page.queryClient.getQueryData<Awaited<ReturnType<typeof api.listInstances>>>(['instances'])!
    act(() => { page.queryClient.setQueryData(['instances'], { ...listed, instances: listed.instances.map(i => (i.id === 'a' ? { ...i, name: 'Renamed box' } : i)) }) })
    // The ['instances'] answer reaches the pane, the middle link of the CREW_ROOMS_READY chain.
    expect(await pane.findByText('Renamed box', undefined, CREW_ROOMS_CHAIN())).toBeInTheDocument()
    expect(pane.queryByText('Lab box')).not.toBeInTheDocument()
    expect(pane.getByTestId('crew-room-approval-hint')).toHaveTextContent(i18nT('pages.channelPage.crew_room_approval_hint', { crew: 'Renamed box' }))
    expect(pane.getByRole('textbox')).toHaveValue('an unsent draft')
  })

  it('draws a code block in a crew room message copy only, with no Run in terminal', async () => {
    // On, so a shell fence on this machine's own chat would offer Run in terminal.
    setTerminalEnabledFlag(true)
    onTestFinished(() => setTerminalEnabledFlag(false))
    crewRoom = { ...crewRoom, messages: roomMessages([{ id: 'm5', from_id: 'a1', from_role: 'Writer', content: '```bash\necho from the crew\n```', msg_type: 'progress', timestamp: 1_700_000_003 }]) }
    setup()
    const pane = await openCrewRoom()
    // The fence is in the room's first read, drawn in the commit that draws its messages.
    await waitFor(() => expect(screen.getByTestId('crew-room-pane')).toHaveTextContent('echo from the crew'))
    // The block's own header, from that commit: Copy, and no Run, which would act on THIS machine.
    expect(pane.getByRole('button', { name: i18nT('components.codeBlock.copy') })).toBeInTheDocument()
    expect(pane.queryByRole('button', { name: i18nT('components.runInTerminalBtn.run_in_terminal') })).not.toBeInTheDocument()
  })

  it('draws a crew message\'s pictures, file paths, local links and widget as text, and reads nothing from this computer', async () => {
    // Records every request and sends it on as usual.
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    onTestFinished(() => fetchSpy.mockRestore())
    const content = [
      '![shot](/home/u/x.png)',
      '',
      '![](/home/u/y.png)',
      '',
      '![tunnel shot](https://hub.example.net/api/file-raw?path=%2Fhome%2Fu%2Fw.png)',
      '',
      '![](https://cdn.example.com/demo.mp4)',
      '',
      '<video controls poster="https://cdn.example.com/p.png"><source src="/home/u/z.mp4" type="video/mp4"></video>',
      '',
      `See \`/etc/hosts\`, [notes](/home/u/n.md), [board](/artifacts/x), [hub page](${window.location.origin}/artifacts/y), [scheme page](${window.location.protocol}/artifacts/z), [tunnel page](https://hub.example.net/sessions) and [site](https://example.com).`,
      '',
      '<mcwidget title="Status widget">',
      '<div>live widget body</div>',
      '</mcwidget>',
    ].join('\n')
    crewRoom = { ...crewRoom, messages: roomMessages([{ id: 'm5', from_id: 'a1', from_role: 'Writer', content, msg_type: 'progress', timestamp: 1_700_000_003 }]) }
    // The dashboard's other configured origin, as the app shell installs it.
    onTestFinished(setInternalNavHandler({ origins: ['https://hub.example.net'], open: vi.fn() }))
    setup()
    const pane = await openCrewRoom()
    // The room's own read through the proxy, at the end of the chain that listed it.
    const pathSpan = await pane.findByText('/etc/hosts', undefined, CREW_ROOMS_CHAIN())
    const messages = screen.getByTestId('crew-room-messages')
    // Every picture, recording and widget shows as the text the crew wrote, with no image, player or frame.
    expect(messages.querySelector('img')).toBeNull()
    expect(messages.querySelector('video')).toBeNull()
    expect(messages.querySelector('iframe')).toBeNull()
    expect(messages).toHaveTextContent('![shot](/home/u/x.png)')
    expect(messages).toHaveTextContent('![](/home/u/y.png)')
    // A picture at an address this dashboard is served at too.
    expect(messages).toHaveTextContent('![tunnel shot](https://hub.example.net/api/file-raw?path=%2Fhome%2Fu%2Fw.png)')
    expect(messages).toHaveTextContent('![](https://cdn.example.com/demo.mp4)')
    expect(messages).toHaveTextContent('<video controls poster="https://cdn.example.com/p.png"><source src="/home/u/z.mp4" type="video/mp4"></video>')
    // Each of its lines ends in a <br> and a line break, which the matcher reads as one space.
    expect(messages).toHaveTextContent('<mcwidget title="Status widget"> <div>live widget body</div> </mcwidget>')
    // A link to a file or a dashboard page is its text, and so is a web link to this dashboard, at the page's
    // own origin, its scheme alone (which is this page's origin too) or another origin it is served at.
    expect(messages).toHaveTextContent(`[notes](/home/u/n.md), [board](/artifacts/x), [hub page](${window.location.origin}/artifacts/y), [scheme page](${window.location.protocol}/artifacts/z), [tunnel page](https://hub.example.net/sessions)`)
    for (const name of ['notes', 'board', 'hub page', 'scheme page', 'tunnel page']) {
      expect(pane.queryByRole('link', { name })).not.toBeInTheDocument()
    }
    expect(pane.getByRole('link', { name: 'site' })).toHaveAttribute('href', 'https://example.com')
    // No space is held for a file icon that a lookup would bring.
    expect(pathSpan.querySelector('svg')).toBeNull()
    fireEvent.pointerEnter(pathSpan)
    // Runs the commit's effects and the path probe's one-microtask batch.
    await act(async () => {})
    const pathReads = fetchSpy.mock.calls.map(([input]) => String(input instanceof Request ? input.url : input))
      .filter(url => /\/api\/(file-|reveal)/.test(url))
    expect(pathReads).toEqual([])
  })

  it('names the crew under an approval that is a thread reply, too', async () => {
    const [parent, , approval] = roomMessages()
    crewRoom = { ...crewRoom, messages: [parent, { ...approval, content: 'Approval needed in the thread', thread_id: 'm1' }] }
    setup()
    const pane = await openCrewRoom()
    const hint = await pane.findByTestId('crew-room-approval-hint')
    expect(hint).toHaveTextContent(i18nT('pages.channelPage.crew_room_approval_hint', { crew: 'Lab box' }))
    // With the approval reply's own text.
    expect(hint.parentElement).toContainElement(pane.getByText('Approval needed in the thread'))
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

  // Every answer the room parser does not journal: the tunnel down or rebuilt, a restart, the crew's boot.
  it.each([
    ['proxy_peer_not_connected', 'instance is not connected'],
    ['proxy_peer_restarting', 'the crew is restarting'],
    ['channels_unavailable', 'Channels are not ready yet; retry shortly'],
  ])('keeps re-reading the open room while the crew answers %s, and journals nothing for it', async (code, error) => {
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
    // One waiting answer, then the room with a message posted meanwhile.
    const replies = [
      reply(503, { error, code }),
      reply(200, { ...crewRoom, messages: roomMessages([{ id: 'm4', from_id: 'a1', from_role: 'Writer', content: 'back after the wait', msg_type: 'progress', timestamp: 1_700_000_003 }]) }),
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
    expect(screen.getByText('back after the wait')).toBeInTheDocument()
    expect(recentErrors().filter(e => e.code === code)).toHaveLength(0)
  })

  it('reads no crew room or room list while a crew\'s dashboard covers the hub, and reads both again on return', async () => {
    const page = setup()
    const section = await screen.findByRole('region', { name: 'Lab box' }, CREW_ROOMS_CHAIN())
    const row = await within(section).findByText('release notes', undefined, CREW_ROOMS_CHAIN())
    // Installed after the last real-timer wait, so the room's interval is armed on the fake clock.
    vi.useFakeTimers()
    fireEvent.click(row)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(roomReads()).toBe(1)
    const box = within(screen.getByTestId('crew-room-pane')).getByRole('textbox')
    fireEvent.change(box, { target: { value: 'kept' } })
    // A crew's dashboard in front: the app hides this page and keeps it mounted.
    act(() => { page.store.dispatch(setActiveId('a')) })
    const lists = listReads()
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_ROOMS_REFRESH_MS * 2) })
    expect(roomReads()).toBe(1)
    expect(listReads()).toBe(lists)
    // Back on this computer: both read again at once.
    act(() => { page.store.dispatch(setActiveId(null)) })
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(roomReads()).toBeGreaterThan(1)
    expect(listReads()).toBeGreaterThan(lists)
    expect(box).toHaveValue('kept')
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

  it('hides the empty pane on a phone, where the list is the whole page', async () => {
    const wide = window.matchMedia.bind(window)
    const media = vi.spyOn(window, 'matchMedia').mockImplementation(query => query === '(max-width: 767px)' || query === '(pointer: fine)'
      ? { matches: query === '(max-width: 767px)', media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() } as unknown as MediaQueryList
      : wide(query))
    onTestFinished(() => media.mockRestore())
    setup({ preview: false, localRooms: false })
    expect(await screen.findByText(i18nT('pages.channelPage.no_channels_yet'))).toBeInTheDocument()
    const pane = screen.getByText(i18nT('pages.channelPage.create_a_channel_to_get_started')).closest('.flex-1')
    expect(pane).toHaveClass('hidden')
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
    const room = { crewId: 'a', roomId: ROOM_ID }
    const before = roomReads()
    // Installed before the pane mounts, so its interval is armed on the fake clock.
    vi.useFakeTimers()
    const { rerender } = renderWithProviders(<CrewRoomPane room={room} shown isMobile onBack={() => {}} />)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(roomReads()).toBe(before + 1)
    rerender(<CrewRoomPane room={room} shown={false} isMobile onBack={() => {}} />)
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_ROOM_REFRESH_MS * 3) })
    expect(roomReads()).toBe(before + 1)
  })

  it('goes back to the room list on a narrow layout when the open room\'s crew stops showing', async () => {
    const wide = window.matchMedia.bind(window)
    const media = vi.spyOn(window, 'matchMedia').mockImplementation(query => query === '(max-width: 767px)' || query === '(pointer: fine)'
      ? { matches: query === '(max-width: 767px)', media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() } as unknown as MediaQueryList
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

  it('keeps a crew room opened on a narrow layout while a local room\'s close was pending', async () => {
    const wide = window.matchMedia.bind(window)
    const media = vi.spyOn(window, 'matchMedia').mockImplementation(query => query === '(max-width: 767px)' || query === '(pointer: fine)'
      ? { matches: query === '(max-width: 767px)', media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() } as unknown as MediaQueryList
      : wide(query))
    onTestFinished(() => media.mockRestore())
    // The list column, which holds New: hidden while a room is open.
    const roomList = () => screen.getByText(i18nT('pages.channelPage.new')).parentElement!.parentElement!
    let finishClose: (value: unknown) => void = () => {}
    vi.mocked(api.channelClose).mockImplementation(() => new Promise(resolve => { finishClose = resolve }))
    setup()
    fireEvent.click(await screen.findByRole('button', { name: /local room/ }))
    expect(await screen.findByRole('heading', { name: 'local room' })).toBeInTheDocument()
    fireEvent.click(screen.getByTitle(i18nT('pages.channelPage.close_channel')))
    await confirmAction(i18nT('pages.channelPage.close'))
    await waitFor(() => expect(api.channelClose).toHaveBeenCalledWith(ROOM_ID))
    // While the close is pending: Back to the list, then a crew room.
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.channelPage.channels') }))
    expect(roomList()).not.toHaveClass('hidden')
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    expect(roomList()).toHaveClass('hidden')
    await act(async () => { finishClose({ ok: true }) })
    // The close landed: the local room left the list.
    await waitFor(() => expect(screen.queryByRole('button', { name: /local room/ })).not.toBeInTheDocument())
    expect(screen.getByTestId('crew-room-pane')).not.toHaveClass('hidden')
    expect(roomList()).toHaveClass('hidden')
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
    expect(box).toHaveValue('')
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledTimes(1))
    fireEvent.change(box, { target: { value: 'the next draft' } })
    crewRoom = { ...crewRoom, messages: roomMessages([{ id: 'm4', from_id: 'human', from_role: 'You', content: 'first post', msg_type: 'progress', timestamp: 1_700_000_003 }]) }
    await act(async () => { land({ ok: true }) })
    // The re-read after the post renders after the post's own success handler ran.
    expect(await pane.findByText('first post', undefined, CREW_ROOM_REREAD())).toBeInTheDocument()
    expect(box).toHaveValue('the next draft')
    // The next Send clears the composer at dispatch too.
    fireEvent.click(send)
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledTimes(2))
    await act(async () => { land({ ok: true }) })
    await waitFor(() => expect(box).toHaveValue(''))
  })

  it('clears the composer at Send, so a new line typed while the post is in flight stays once it lands', async () => {
    setup()
    let land: (value: unknown) => void = () => {}
    crewPeerPost.mockImplementation(() => new Promise(resolve => { land = resolve }))
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    const box = pane.getByRole('textbox')
    fireEvent.change(box, { target: { value: 'Release checklist:' } })
    fireEvent.click(pane.getByRole('button', { name: i18nT('pages.channelPage.send') }))
    // Cleared at dispatch, before the post lands.
    expect(box).toHaveValue('')
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledTimes(1))
    expect(crewPeerPost).toHaveBeenCalledWith('a', 'api/channels/' + ROOM_ID + '/messages', { content: 'Release checklist:', mention: undefined })
    // Shift+Enter while the post is in flight, then more.
    fireEvent.change(box, { target: { value: '\nfirst item' } })
    crewRoom = { ...crewRoom, messages: roomMessages([{ id: 'm4', from_id: 'human', from_role: 'You', content: 'Release checklist:', msg_type: 'progress', timestamp: 1_700_000_003 }]) }
    await act(async () => { land({ ok: true }) })
    // The re-read after the post renders after the post's own success handler
    // ran; not the composer.
    expect(await pane.findByText('Release checklist:', { selector: ':not(textarea)' }, CREW_ROOM_REREAD())).toBeInTheDocument()
    expect(box).toHaveValue('\nfirst item')
  })

  it('leaves the composer as it is when a post lands, even when it holds the text that was sent', async () => {
    setup()
    let land: (value: unknown) => void = () => {}
    crewPeerPost.mockImplementation(() => new Promise(resolve => { land = resolve }))
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    const box = pane.getByRole('textbox')
    fireEvent.change(box, { target: { value: 'ship it' } })
    fireEvent.click(pane.getByRole('button', { name: i18nT('pages.channelPage.send') }))
    expect(box).toHaveValue('')
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledTimes(1))
    // The same text typed again while the post is in flight.
    fireEvent.change(box, { target: { value: 'ship it' } })
    crewRoom = { ...crewRoom, messages: roomMessages([{ id: 'm4', from_id: 'human', from_role: 'You', content: 'ship it', msg_type: 'progress', timestamp: 1_700_000_003 }]) }
    await act(async () => { land({ ok: true }) })
    expect(await pane.findByText('ship it', { selector: ':not(textarea)' }, CREW_ROOM_REREAD())).toBeInTheDocument()
    expect(box).toHaveValue('ship it')
  })

  it('puts a failed post\'s draft back as it was typed, beside what was typed while it was in flight', async () => {
    setup()
    let fail: (reason: unknown) => void = () => {}
    crewPeerPost.mockImplementation(() => new Promise((_resolve, reject) => { fail = reject }))
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    const box = pane.getByRole('textbox')
    const send = pane.getByRole('button', { name: i18nT('pages.channelPage.send') })
    fireEvent.change(box, { target: { value: '  Release checklist:\n' } })
    fireEvent.click(send)
    expect(box).toHaveValue('')
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledTimes(1))
    expect(crewPeerPost).toHaveBeenCalledWith('a', 'api/channels/' + ROOM_ID + '/messages', { content: 'Release checklist:', mention: undefined })
    fireEvent.change(box, { target: { value: 'a second thought' } })
    await act(async () => {
      fail(new ApiError(404, 'channel was closed', JSON.stringify({ error: 'channel was closed', code: 'channel_closed' })))
    })
    // The post's error handler puts the text back before the error the notice reads is set.
    expect(await pane.findByTestId('crew-room-post-error')).toHaveTextContent('channel was closed')
    expect(box).toHaveValue('a second thought\n\n  Release checklist:\n')
    expect(send).toBeEnabled()
  })

  it('re-reads a room whose post landed while a narrow layout\'s Back hid it only once it is open again', async () => {
    const wide = window.matchMedia.bind(window)
    const media = vi.spyOn(window, 'matchMedia').mockImplementation(query => query === '(max-width: 767px)' || query === '(pointer: fine)'
      ? { matches: query === '(max-width: 767px)', media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() } as unknown as MediaQueryList
      : wide(query))
    onTestFinished(() => media.mockRestore())
    // The list column, which holds New: hidden while a room is open.
    const roomList = () => screen.getByText(i18nT('pages.channelPage.new')).parentElement!.parentElement!
    setup()
    let land: (value: unknown) => void = () => {}
    crewPeerPost.mockImplementation(() => new Promise(resolve => { land = resolve }))
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    fireEvent.change(pane.getByRole('textbox'), { target: { value: 'posted while hidden' } })
    fireEvent.click(pane.getByRole('button', { name: i18nT('pages.channelPage.send') }))
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledTimes(1))
    // Back to the list while the post is in flight: the pane stays mounted, hidden.
    fireEvent.click(pane.getByRole('button', { name: i18nT('pages.channelPage.channels') }))
    await waitFor(() => expect(roomList()).not.toHaveClass('hidden'))
    expect(screen.getByTestId('crew-room-pane')).toHaveClass('hidden')
    crewRoom = { ...crewRoom, messages: roomMessages([{ id: 'm4', from_id: 'human', from_role: 'You', content: 'posted while hidden', msg_type: 'progress', timestamp: 1_700_000_003 }]) }
    const reads = roomReads()
    const lists = listReads()
    await act(async () => { land({ ok: true }) })
    // The post's success handler ran: it re-reads the crew's room list.
    await waitFor(() => expect(listReads()).toBeGreaterThan(lists), CREW_ROOM_REREAD())
    // It read nothing of the hidden room.
    expect(roomReads()).toBe(reads)
    // Open again: the room reads at once, and shows the post.
    fireEvent.click(within(screen.getByRole('region', { name: 'Lab box' })).getByText('release notes'))
    await waitFor(() => expect(roomReads()).toBeGreaterThan(reads), CREW_ROOM_REREAD())
    expect(await pane.findByText('posted while hidden', undefined, CREW_ROOM_REREAD())).toBeInTheDocument()
  })

  it('clears a draft at Send and posts nothing more while that post is in flight across a room switch', async () => {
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
    expect(box).toHaveValue('')
    expect(send).toBeDisabled()
    // A new draft while that post is in flight: neither Send nor Enter posts it.
    fireEvent.change(box, { target: { value: 'second post' } })
    fireEvent.click(send)
    fireEvent.keyDown(box, { key: 'Enter' })
    await act(async () => { land({ ok: true }) })
    // The post landed: its success state is what ends `posting`.
    await waitFor(() => expect(send).toBeEnabled())
    expect(crewPeerPost).toHaveBeenCalledTimes(1)
    expect(box).toHaveValue('second post')
  })

  it('shows a send that failed after a room switch once its room is open again, and dismissing it clears it', async () => {
    setup()
    let fail: (reason: unknown) => void = () => {}
    crewPeerPost.mockImplementation(() => new Promise((_resolve, reject) => { fail = reject }))
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    fireEvent.change(pane.getByRole('textbox'), { target: { value: 'lost post' } })
    fireEvent.click(pane.getByRole('button', { name: i18nT('pages.channelPage.send') }))
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledTimes(1))
    // Away: the pane unmounts, and the post fails while another room is open.
    fireEvent.click(screen.getByRole('button', { name: /local room/ }))
    expect(await screen.findByRole('heading', { name: 'local room' })).toBeInTheDocument()
    await act(async () => {
      fail(new ApiError(404, 'channel was closed', JSON.stringify({ error: 'channel was closed', code: 'channel_closed' })))
    })
    const back = await openCrewRoom()
    await back.findByText('seeded on the crew')
    const notice = await back.findByTestId('crew-room-post-error')
    expect(notice).toHaveTextContent('channel was closed')
    expect(back.getByRole('textbox')).toHaveValue('lost post')
    expect(back.getByRole('button', { name: i18nT('pages.channelPage.send') })).toBeEnabled()
    fireEvent.click(within(notice).getByRole('button', { name: i18nT('components.errorNotice.dismiss') }))
    await waitFor(() => expect(back.queryByTestId('crew-room-post-error')).not.toBeInTheDocument())
  })

  it('keeps a failed post\'s text when Channels was left while it was in flight, for the next visit', async () => {
    const page = setup()
    let fail: (reason: unknown) => void = () => {}
    crewPeerPost.mockImplementation(() => new Promise((_resolve, reject) => { fail = reject }))
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    fireEvent.change(pane.getByRole('textbox'), { target: { value: 'lost post' } })
    fireEvent.click(pane.getByRole('button', { name: i18nT('pages.channelPage.send') }))
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledTimes(1))
    // Another dashboard page: Channels unmounts, while the wrapper keeps its query client and store.
    page.rerender(<div />)
    expect(screen.queryByTestId('crew-room-pane')).not.toBeInTheDocument()
    await act(async () => {
      fail(new ApiError(404, 'channel was closed', JSON.stringify({ error: 'channel was closed', code: 'channel_closed' })))
    })
    page.rerender(<ChannelPage />)
    const back = await openCrewRoom()
    await back.findByText('seeded on the crew')
    expect(await back.findByTestId('crew-room-post-error')).toHaveTextContent('channel was closed')
    // Put back by the post's error handler before this pane mounted.
    expect(back.getByRole('textbox')).toHaveValue('lost post')
  })

  it('puts a failed post\'s text back into its room after Channels was left and opened again while it was in flight', async () => {
    const page = setup()
    let fail: (reason: unknown) => void = () => {}
    crewPeerPost.mockImplementation(() => new Promise((_resolve, reject) => { fail = reject }))
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    fireEvent.change(pane.getByRole('textbox'), { target: { value: 'lost post' } })
    fireEvent.click(pane.getByRole('button', { name: i18nT('pages.channelPage.send') }))
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledTimes(1))
    // Another dashboard page and back, while the post is still in flight.
    page.rerender(<div />)
    expect(screen.queryByTestId('crew-room-pane')).not.toBeInTheDocument()
    page.rerender(<ChannelPage />)
    const back = await openCrewRoom()
    await back.findByText('seeded on the crew')
    const box = back.getByRole('textbox')
    expect(box).toHaveValue('')
    expect(back.getByRole('button', { name: i18nT('pages.channelPage.send') })).toBeDisabled()
    await act(async () => {
      fail(new ApiError(404, 'channel was closed', JSON.stringify({ error: 'channel was closed', code: 'channel_closed' })))
    })
    // The post's error handler puts the text back before the error the notice reads is set.
    expect(await back.findByTestId('crew-room-post-error')).toHaveTextContent('channel was closed')
    expect(box).toHaveValue('lost post')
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
    // Above the list, which sits at its newest message, so the notice stays in view.
    expect(pane.getByTestId('crew-room-messages')).not.toContainElement(readError)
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

  it('names no departed seat in a crew post\'s mentions', async () => {
    setup()
    // The room read with a dismissed seat, in the record `mapDeparted` reads.
    const read = crewPeerRooms.getMockImplementation()!
    crewPeerRooms.mockImplementation(async (id: string, path: string) => (id === 'a' && path === 'api/channels/' + ROOM_ID
      ? { ...crewRoom, departed: [{ id: 'a2', role: 'Reviewer', agent: 'reviewer' }] }
      : read(id, path)))
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    const box = pane.getByRole('textbox')
    const send = pane.getByRole('button', { name: i18nT('pages.channelPage.send') })
    fireEvent.change(box, { target: { value: '@Reviewer, a look please @Writer' } })
    fireEvent.click(send)
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledWith('a', 'api/channels/' + ROOM_ID + '/messages', { content: '@Reviewer, a look please @Writer', mention: ['a1'] }))
    // Naming only the departed seat names no one.
    fireEvent.change(box, { target: { value: '@Reviewer, still there?' } })
    await waitFor(() => expect(send).toBeEnabled())
    fireEvent.click(send)
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledTimes(2))
    expect(crewPeerPost).toHaveBeenLastCalledWith('a', 'api/channels/' + ROOM_ID + '/messages', { content: '@Reviewer, still there?', mention: undefined })
  })

  it('names only the longest role an @ names: @developer is not @dev', async () => {
    setup()
    // The room read with two live seats, one role a prefix of the other.
    const read = crewPeerRooms.getMockImplementation()!
    crewPeerRooms.mockImplementation(async (id: string, path: string) => (id === 'a' && path === 'api/channels/' + ROOM_ID
      ? { ...crewRoom, members: { a1: { id: 'a1', role: 'dev', state: 'listening' }, a2: { id: 'a2', role: 'developer', state: 'listening' } } }
      : read(id, path)))
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    fireEvent.change(pane.getByRole('textbox'), { target: { value: '@developer hi' } })
    fireEvent.click(pane.getByRole('button', { name: i18nT('pages.channelPage.send') }))
    await waitFor(() => expect(crewPeerPost).toHaveBeenCalledWith('a', 'api/channels/' + ROOM_ID + '/messages', { content: '@developer hi', mention: ['a2'] }))
  })

  it('shows every message the read returns once, a reply to a reply and a reply whose parent is older than the read included', async () => {
    const [parent, reply] = roomMessages()
    crewRoom = {
      ...crewRoom,
      messages: [
        parent,
        reply,
        { ...reply, id: 'm5', content: 'a reply to the reply', timestamp: 1_700_000_004, thread_id: 'm2' },
        // Its parent (m0) is older than the read window.
        { ...reply, id: 'm6', content: 'a reply to an older message', timestamp: 1_700_000_005, thread_id: 'm0' },
      ],
    }
    setup()
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    for (const text of ['seeded on the crew', 'a reply in the thread', 'a reply to the reply', 'a reply to an older message']) {
      expect(pane.getAllByText(text)).toHaveLength(1)
    }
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
    // The re-read the post's success handler starts; not the composer, which
    // Send cleared.
    expect(await pane.findByText('the newest post', { selector: ':not(textarea)' }, CREW_ROOM_REREAD())).toBeInTheDocument()
    // The post's answer scrolls once, and the re-read's new last id once more.
    await waitFor(() => expect(vi.mocked(Element.prototype.scrollTo).mock.calls.length).toBeGreaterThan(scrolls + 1), CREW_ROOM_REREAD())
  })

  it('leaves a reader scrolled up where they are when a poll brings a new message, and follows again at the bottom', async () => {
    setup()
    const section = await screen.findByRole('region', { name: 'Lab box' }, CREW_ROOMS_CHAIN())
    const row = await within(section).findByText('release notes', undefined, CREW_ROOMS_CHAIN())
    // Installed after the last real-timer wait, so the room's interval is armed on the fake clock.
    vi.useFakeTimers()
    fireEvent.click(row)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const pane = within(screen.getByTestId('crew-room-pane'))
    expect(pane.getByText('seeded on the crew')).toBeInTheDocument()
    // The test DOM has no layout: a 1000 px list in a 200 px window.
    const list = screen.getByTestId('crew-room-messages')
    Object.defineProperty(list, 'scrollHeight', { configurable: true, value: 1000 })
    Object.defineProperty(list, 'clientHeight', { configurable: true, value: 200 })
    const scrollTo = vi.fn()
    list.scrollTo = scrollTo
    const newer = { id: 'm4', from_id: 'human', from_role: 'You', content: 'a newer crew message', msg_type: 'progress', timestamp: 1_700_000_003 }
    // Scrolled up to older messages, 500 px above the bottom.
    list.scrollTop = 300
    fireEvent.scroll(list)
    crewRoom = { ...crewRoom, messages: roomMessages([newer]) }
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_ROOM_REFRESH_MS) })
    // The read renders through a 0 ms timer the fake clock sets 1 ms out inside an advance.
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(pane.getByText('a newer crew message')).toBeInTheDocument()
    expect(scrollTo).not.toHaveBeenCalled()
    // Back at the bottom: the next message is followed.
    list.scrollTop = 800
    fireEvent.scroll(list)
    crewRoom = { ...crewRoom, messages: roomMessages([newer, { ...newer, id: 'm5', content: 'the newest crew message', timestamp: 1_700_000_004 }]) }
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_ROOM_REFRESH_MS) })
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(pane.getByText('the newest crew message')).toBeInTheDocument()
    expect(scrollTo).toHaveBeenCalledWith({ top: 1000 })
  })

  it('opens a room on its newest message when it is shown again: a crew room whose first read landed behind a narrow layout\'s Back, and the local room after a crew room', async () => {
    const wide = window.matchMedia.bind(window)
    const media = vi.spyOn(window, 'matchMedia').mockImplementation(query => query === '(max-width: 767px)' || query === '(pointer: fine)'
      ? { matches: query === '(max-width: 767px)', media: query, addEventListener: vi.fn(), removeEventListener: vi.fn() } as unknown as MediaQueryList
      : wide(query))
    onTestFinished(() => media.mockRestore())
    // The list column, which holds New: hidden while a room is open.
    const roomList = () => screen.getByText(i18nT('pages.channelPage.new')).parentElement!.parentElement!
    setup()
    // The crew room's first read waits for `land`.
    const read = crewPeerRooms.getMockImplementation()!
    let held = true
    let land: () => void = () => {}
    crewPeerRooms.mockImplementation((id: string, path: string) => (held && path === 'api/channels/' + ROOM_ID
      ? new Promise(resolve => { land = () => { held = false; resolve(read(id, path)) } })
      : read(id, path)))
    const pane = await openCrewRoom()
    await waitFor(() => expect(roomReads()).toBe(1))
    // The test DOM has no layout: a 1000 px list in a 200 px window.
    const list = screen.getByTestId('crew-room-messages')
    Object.defineProperty(list, 'scrollHeight', { configurable: true, value: 1000 })
    Object.defineProperty(list, 'clientHeight', { configurable: true, value: 200 })
    const scrollTo = vi.fn()
    list.scrollTo = scrollTo
    // Back to the list before the read lands: the pane stays mounted, hidden.
    fireEvent.click(pane.getByRole('button', { name: i18nT('pages.channelPage.channels') }))
    await waitFor(() => expect(roomList()).not.toHaveClass('hidden'))
    expect(screen.getByTestId('crew-room-pane')).toHaveClass('hidden')
    await act(async () => { land() })
    expect(await pane.findByText('seeded on the crew')).toBeInTheDocument()
    // The same room open again: its list lands on the newest message.
    scrollTo.mockClear()
    fireEvent.click(within(screen.getByRole('region', { name: 'Lab box' })).getByText('release notes'))
    await waitFor(() => expect(scrollTo).toHaveBeenCalledWith({ top: 1000 }))
    // Back, then the local room: its list mounts in place of the crew room's and scrolls.
    fireEvent.click(pane.getByRole('button', { name: i18nT('pages.channelPage.channels') }))
    await waitFor(() => expect(roomList()).not.toHaveClass('hidden'))
    // Only the local room's list scrolls smoothly.
    const smooth = () => vi.mocked(Element.prototype.scrollTo).mock.calls.filter(([o]) => (o as ScrollToOptions | undefined)?.behavior === 'smooth').length
    const before = smooth()
    fireEvent.click(screen.getByRole('button', { name: /local room/ }))
    expect(await screen.findByRole('heading', { name: 'local room' })).toBeInTheDocument()
    await waitFor(() => expect(smooth()).toBeGreaterThan(before))
  })

  it('keeps the newest message in view when a read or a post notice shows at the bottom of a room', async () => {
    setup()
    const section = await screen.findByRole('region', { name: 'Lab box' }, CREW_ROOMS_CHAIN())
    const row = await within(section).findByText('release notes', undefined, CREW_ROOMS_CHAIN())
    // Installed after the last real-timer wait, so the room's interval is armed on the fake clock.
    vi.useFakeTimers()
    fireEvent.click(row)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const pane = within(screen.getByTestId('crew-room-pane'))
    expect(pane.getByText('seeded on the crew')).toBeInTheDocument()
    // The test DOM has no layout: a 1000 px list in a 200 px window, at its bottom.
    const list = screen.getByTestId('crew-room-messages')
    Object.defineProperty(list, 'scrollHeight', { configurable: true, value: 1000 })
    Object.defineProperty(list, 'clientHeight', { configurable: true, value: 200 })
    const scrollTo = vi.fn()
    list.scrollTo = scrollTo
    list.scrollTop = 800
    fireEvent.scroll(list)
    // The next poll fails with the same messages on screen.
    const answer = crewPeerRooms.getMockImplementation()!
    crewPeerRooms.mockImplementation(async (id: string, path: string) => {
      if (id === 'a' && path === 'api/channels/' + ROOM_ID) throw proxyUnreachable()
      return answer(id, path)
    })
    await act(async () => { await vi.advanceTimersByTimeAsync(CREW_ROOM_REFRESH_MS) })
    // The read renders through a 0 ms timer the fake clock sets 1 ms out inside an advance.
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(pane.getByTestId('crew-room-error')).toBeInTheDocument()
    expect(scrollTo).toHaveBeenCalledWith({ top: 1000 })
    // A failed post's notice, above the composer.
    scrollTo.mockClear()
    crewPeerPost.mockRejectedValue(proxyUnreachable())
    fireEvent.change(pane.getByRole('textbox'), { target: { value: 'into the void' } })
    fireEvent.click(pane.getByRole('button', { name: i18nT('pages.channelPage.send') }))
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(pane.getByTestId('crew-room-post-error')).toBeInTheDocument()
    expect(scrollTo).toHaveBeenCalledWith({ top: 1000 })
  })

  // A local room's clear-context result while a crew room holds the pane lands as for a local
  // room the user moved off: no local room is on screen. Each test calls `setup()` itself first.
  const clearLocalRoom = async (answer: () => Promise<unknown>) => {
    vi.mocked(api.channelClearContext).mockImplementation(answer)
    fireEvent.click(await screen.findByRole('button', { name: /local room/ }))
    expect(await screen.findByRole('heading', { name: 'local room' })).toBeInTheDocument()
    fireEvent.click(screen.getByTitle(i18nT('pages.channelPage.clear_all_context')))
    await confirmAction(i18nT('pages.channelPage.clear_context_and_delete_messages'))
    await waitFor(() => expect(api.channelClearContext).toHaveBeenCalledWith(ROOM_ID, 'all'))
  }
  const roomGone = () => new ApiError(404, 'not found', JSON.stringify({ error: 'not found' }))

  it('drops a local room\'s clear-context notice when a crew room opens, as a room switch does', async () => {
    setup()
    await clearLocalRoom(() => Promise.reject(roomGone()))
    expect((await screen.findByTestId('clear-context-error')).textContent)
      .toContain(i18nT('pages.channelPage.clear_context_channel_gone'))
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    expect(screen.queryByTestId('clear-context-error')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /local room/ }))
    expect(await screen.findByRole('heading', { name: 'local room' })).toBeInTheDocument()
    expect(screen.queryByTestId('clear-context-error')).not.toBeInTheDocument()
  })

  it('reports a local clear that fails while a crew room is open on the page notice, not the room\'s', async () => {
    let breakIt: (e: unknown) => void = () => {}
    setup()
    await clearLocalRoom(() => new Promise((_resolve, reject) => { breakIt = reject }))
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    await act(async () => { breakIt(roomGone()) })
    expect((await screen.findByTestId('channel-error')).textContent)
      .toContain(i18nT('pages.channelPage.failed_to_clear_context'))
    expect(screen.queryByTestId('clear-context-error')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /local room/ }))
    expect(await screen.findByRole('heading', { name: 'local room' })).toBeInTheDocument()
    expect(screen.queryByTestId('clear-context-error')).not.toBeInTheDocument()
  })

  it('shows nothing for a local clear that succeeds while a crew room is open', async () => {
    let finish: (value: unknown) => void = () => {}
    setup()
    await clearLocalRoom(() => new Promise(resolve => { finish = resolve }))
    const pane = await openCrewRoom()
    await pane.findByText('seeded on the crew')
    const reads = vi.mocked(api.channelGet).mock.calls.length
    await act(async () => { finish({ ok: true, cleared: [] }) })
    // The success re-reads the room it cleared; once that read is made, the result has landed.
    await waitFor(() => expect(vi.mocked(api.channelGet).mock.calls.length).toBeGreaterThan(reads))
    fireEvent.click(screen.getByRole('button', { name: /local room/ }))
    expect(await screen.findByRole('heading', { name: 'local room' })).toBeInTheDocument()
    expect(screen.queryByTestId('clear-context-done')).not.toBeInTheDocument()
    expect(screen.queryByTestId('channel-error')).not.toBeInTheDocument()
  })
})
