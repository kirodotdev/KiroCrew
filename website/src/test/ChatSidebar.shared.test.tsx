/** Shared chats and folders are listed with the rest of the sidebar, and wear the shared mark. */
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { server } from '../../integration/mocks/server'
import type { ConnectedServerFolder, ConnectedServerFolderSession, SlotEnvironment } from '../api/client'
import SessionEnvironmentChip from '../components/SessionEnvironmentChip'
import ChatSidebar from '../pages/ChatSidebar'
import { useAppSelector } from '../store'
import type { ChatSlot } from '../types'
import { createConnectedTestStore, renderWithProviders } from './helpers'

const SID = 'ps-aaaaaaaaaaaa'
const SITE = 'f-aaaaaaaaaaaaaaaa'
const LAUNCH = 'f-bbbbbbbbbbbbbbbb'
const MINE = 'f-cccccccccccccccc'
const ada = { id: 'm-ada', name: 'Ada', email: 'ada@corp.example' }
const bea = { id: 'm-bea', name: 'Bea', email: 'bea@corp.example' }
const now = Date.UTC(2026, 11, 1, 12) / 1000

const session = (id: string, folder_id: string, title: string, created_by = ada): ConnectedServerFolderSession =>
  ({ id, folder_id, title, created_by, last_sender: null, last_active_at: now, turns: 1 })
const folder = (over: Partial<ConnectedServerFolder>): ConnectedServerFolder => ({
  id: SITE, name: 'Website', owner: ada, mine: false, can_manage: false, can_open: true, pool_id: 'p-x', pool_name: 'Build',
  lease_id: null, lease_state: null, runner_name: null, ...over,
})
const header = session('fs-header', SITE, 'Fix the header')
const launch = session('fs-launch', LAUNCH, 'Plan the launch')
const standalone = folder({ id: LAUNCH, name: 'Plan the launch', kind: 'session', session: launch })

interface World {
  slots?: ChatSlot[]
  shared?: ConnectedServerFolder[]
  sessions?: ConnectedServerFolderSession[] | 'fails'
  shares?: { enabled?: boolean; folders?: string[]; sessions?: string[]; joined?: Record<string, unknown> }
  teammates?: Record<string, unknown>
}

/** The open chat's composer chip, which reads the new chat's place as soon as the create shows it. */
function OpenChatChip() {
  const slot = useAppSelector(s => s.chat.activeSlot)
  return slot ? <SessionEnvironmentChip slot={slot} /> : null
}

function renderSidebar({ slots = [], shared = [], sessions = [header], shares = {}, teammates = {} }: World) {
  server.use(
    http.get('*/api/chat/folders', () => HttpResponse.json([
      { id: 'local-1', name: 'Site', order: 0 }, { id: 'local-2', name: 'Other', order: 1 }, { id: 'local-3', name: 'Deep', order: 0, parent_id: 'local-1' },
    ])),
    http.get('*/api/connected-servers', () => HttpResponse.json({ servers: [{ id: SID, url: 'https://a.example.com', name: 'A', signedIn: true, member: bea }] })),
    http.get('*/api/connected-servers/shares', () => HttpResponse.json({ enabled: true, folders: [], sessions: [], joined: {}, ...shares })),
    http.get('*/api/connected-servers/shares/chats', () => HttpResponse.json({ folders: teammates })),
    http.get(`*/api/connected-servers/${SID}/folders`, () => HttpResponse.json({ folders: shared, pools: [] })),
    http.get(`*/api/connected-servers/${SID}/folders/${SITE}/sessions`, () => (sessions === 'fails'
      ? HttpResponse.json({ error: 'no', code: 'UNREACHABLE' }, { status: 502 }) : HttpResponse.json({ sessions }))),
  )
  return renderWithProviders(
    <>
      <ChatSidebar slots={slots} activeSlot={null} unreadSlots={[]} history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]} />
      <OpenChatChip />
    </>,
    // The shipped client's freshness: under it nothing re-reads a chat's place on its own.
    { store: createConnectedTestStore(), queryDefaults: { staleTime: 30_000 } },
  )
}

/** Answers a new chat and refuses to bind it, recording both requests. */
function recordOpen() {
  const seen: { created?: unknown; bound?: unknown } = {}
  server.use(
    http.post('*/api/chat/slots', async ({ request }) => {
      seen.created = await request.json()
      return HttpResponse.json({ ok: true, key: 'n-1', slot: { key: 'n-1' } })
    }),
    http.put('*/api/chat/slots/:slot/environment', async ({ request }) => {
      seen.bound = await request.json()
      return HttpResponse.json({ error: 'stop here' }, { status: 500 })
    }),
  )
  return seen
}

/** A gateway whose new chat runs here until its PUT, which answers once `save(ok)` is called. */
function gatewayWithNewChat() {
  let env: SlotEnvironment = { profile: null, profiles: [{ id: `${SID}_p-x`, name: 'Build', provider: 'connected_server_pool', workdir: '', server: 'A', free: 1 }] }
  let save!: (ok: boolean) => void
  const saved = new Promise<boolean>(resolve => { save = resolve })
  server.use(
    http.post('*/api/chat/slots', () => HttpResponse.json({ ok: true, key: 'n', slot: { key: 'n' } })),
    http.get('*/api/chat/slots/:slot/environment', () => HttpResponse.json(env)),
    http.put('*/api/chat/slots/:slot/environment', async ({ request }) => {
      const { profile } = await request.json() as { profile: string }
      if (!await saved) return HttpResponse.json({ error: 'refused' }, { status: 500 })
      env = { ...env, profile, provider: 'connected_server_folder', runs_on: { pool: 'Build', runner: 'docker-runner', server: 'A' } }
      return HttpResponse.json({ profile, applies: 'next_start' })
    }),
    http.post('*/catch-up', () => HttpResponse.json({ added: 0 })),
  )
  return save
}
const LEASED = { lease_state: 'active', runner_name: 'docker-runner' }

const chat = (key: string, title: string, over: Partial<ChatSlot> = {}): ChatSlot =>
  ({ key, title, messages: 3, running: false, last_turn_ts: new Date(now * 1000 - 60_000).toISOString(), ...over })
const rowOf = async (title: string) => (await screen.findByText(title)).closest<HTMLElement>('[data-row-identity], [data-session-row], [role="button"]')!
const mark = (el: HTMLElement) => within(el).queryByRole('img', { name: 'Shared' })
const block = (container: HTMLElement, id: string) => container.querySelector<HTMLElement>(`[data-folder-drop="${id}"]`)!

describe('shared chats and folders in the sessions list', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.useFakeTimers({ toFake: ['Date'], now: now * 1000 })
  })
  afterEach(() => { vi.useRealTimers() })

  it('lists a chat someone shared as a row among your own, with no section for it', async () => {
    renderSidebar({ slots: [chat('a', 'Newer mine', { last_turn_ts: new Date(now * 1000 + 60_000).toISOString() }), chat('b', 'Older mine')], shared: [standalone] })
    const row = await rowOf('Plan the launch')
    expect(row).toHaveTextContent('Ada')
    expect(mark(row)).toBeInTheDocument()
    expect(row).not.toHaveTextContent(/not open here/i)
    expect(mark(await rowOf('Older mine'))).toBeNull()
    expect(screen.queryByText('Shared with you')).toBeNull()
    // Sorted by when it was last active, between the two.
    const at = (t: string) => screen.getByText(t)
    expect(at('Newer mine').compareDocumentPosition(at('Plan the launch')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(at('Plan the launch').compareDocumentPosition(at('Older mine')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('opens a shared chat in its session, and says so when it cannot', async () => {
    const seen = recordOpen()
    renderSidebar({ shared: [standalone] })
    fireEvent.click(await rowOf('Plan the launch'))
    await waitFor(() => expect(seen.bound).toEqual({ profile: `${SID}_${LAUNCH}`, folderSession: launch.id }))
    expect(await screen.findByTestId('shared-open-error')).toBeInTheDocument()
  })

  it('opens a chat that has no name yet without naming it after who started it', async () => {
    const renamed: unknown[] = []
    let caughtUp = false
    gatewayWithNewChat()(true)
    server.use(
      http.patch('*/api/chat/slots/:slot/title', async ({ request }) => { renamed.push(await request.json()); return HttpResponse.json({ ok: true }) }),
      http.post('*/catch-up', () => { caughtUp = true; return HttpResponse.json({ added: 0 }) }),
    )
    renderSidebar({ shared: [folder({})], sessions: [session('fs-new', SITE, '')] })
    // The folder names its owner too, and is drawn before its chats are read.
    fireEvent.click(await waitFor(() => {
      const row = screen.getAllByText('Ada').map(el => el.closest<HTMLElement>('[data-row-identity], [data-session-row]')).find(Boolean)
      expect(row).toBeTruthy()
      return row!
    }))
    await waitFor(() => expect(caughtUp).toBe(true))
    expect(renamed).toEqual([])
  })

  it('draws a folder someone shared as a folder, with its chats and the ones opened from it', async () => {
    const { container } = renderSidebar({
      slots: [chat('a', 'Opened from it')],
      shared: [folder({}), folder({ id: MINE, name: 'Shared by me', mine: true })],
      sessions: [header, session('fs-open', SITE, 'Already open')],
      shares: { joined: { a: { server: SID, folder: SITE, session: 'fs-open' } } },
    })
    const block = await screen.findByTestId('shared-folder')
    expect(await within(block).findByText('Fix the header')).toBeInTheDocument()
    expect(block).toHaveTextContent('WebsiteAda')
    expect(within(block).getByTestId('folder-shared')).toBeInTheDocument()
    expect(within(block).getByText('Opened from it')).toBeInTheDocument()
    expect(mark((await rowOf('Opened from it')))).toBeInTheDocument()
    expect(screen.queryByText('Already open')).toBeNull()
    expect(screen.queryByText('Shared by me')).toBeNull()
    expect(container.querySelectorAll('[data-testid="shared-folder"]')).toHaveLength(1)
  })

  it('starts a chat in a shared folder, and offers none in one that cannot be opened', async () => {
    const seen = recordOpen()
    const { unmount } = renderSidebar({ shared: [folder({})] })
    fireEvent.click(await screen.findByTestId('shared-folder-new-chat'))
    await waitFor(() => expect(seen.bound).toMatchObject({ profile: `${SID}_${SITE}` }))
    unmount()
    renderSidebar({ shared: [folder({ can_open: false })] })
    await screen.findByTestId('shared-folder')
    expect(screen.queryByTestId('shared-folder-new-chat')).toBeNull()
  })

  it.each([
    { what: 'a new folder chat', shared: folder(LEASED), first: 'Runs on Build · docker-runner' },
    { what: 'a folder chat with no runner yet', shared: folder({}), first: 'Runs on Build' },
    { what: 'a shared session', shared: { ...standalone, ...LEASED }, first: 'Runs on Build · docker-runner' },
  ])('names the pool of $what from the moment it opens, with no message sent', async ({ shared, first }) => {
    const save = gatewayWithNewChat()
    renderSidebar({ shared: [shared] })
    fireEvent.click(shared.kind === 'session' ? await rowOf('Plan the launch') : await screen.findByTestId('shared-folder-new-chat'))
    expect(await screen.findByRole('button', { name: first })).toBeInTheDocument()
    await act(async () => { save(true) })
    expect(await screen.findByRole('button', { name: 'Runs on Build · docker-runner · A' })).toBeInTheDocument()
  })

  it('says this machine again when the chat could not be bound to the folder', async () => {
    const save = gatewayWithNewChat()
    renderSidebar({ shared: [folder(LEASED)] })
    fireEvent.click(await screen.findByTestId('shared-folder-new-chat'))
    await screen.findByRole('button', { name: 'Runs on Build · docker-runner' })
    await act(async () => { save(false) })
    expect(await screen.findByRole('button', { name: 'Runs on This machine' })).toBeInTheDocument()
    expect(await screen.findByTestId('shared-open-error')).toBeInTheDocument()
  })

  it('remembers a collapsed shared folder, and says when its chats cannot be read', async () => {
    const { unmount } = renderSidebar({ shared: [folder({})], sessions: 'fails' })
    expect(await screen.findByTestId('shared-folder-failed')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Collapse folder Website' }))
    unmount()
    renderSidebar({ shared: [folder({})] })
    expect(await screen.findByRole('button', { name: 'Expand folder Website' })).toHaveAttribute('aria-expanded', 'false')
  })

  it('marks what you share: the folder, the chats in it and under it, and a chat on its own', async () => {
    renderSidebar({
      slots: [
        chat('in', 'In it', { folder_id: 'local-1' }), chat('under', 'Under it', { folder_id: 'local-3' }),
        chat('secret', 'Off the record', { folder_id: 'local-1', memory_mode: 'incognito' }),
        chat('alone', 'On its own'), chat('private', 'Private one'),
      ],
      shares: { folders: ['local-1'], sessions: ['alone'] },
    })
    await waitFor(() => expect(screen.getByTestId('folder-shared-local-1')).toBeInTheDocument())
    for (const title of ['In it', 'Under it', 'On its own']) expect(mark(await rowOf(title)), title).toBeInTheDocument()
    for (const title of ['Off the record', 'Private one']) expect(mark(await rowOf(title)), title).toBeNull()
    expect(screen.queryByTestId('folder-shared-local-2')).toBeNull()
  })

  it("lists a teammate's chat in the folder you share, counts it, and opens it there", async () => {
    const seen = recordOpen()
    const { container } = renderSidebar({
      slots: [chat('a', 'Header', { folder_id: 'local-1' })],
      shares: { folders: ['local-1'] },
      teammates: { 'local-1': { serverId: SID, folderId: MINE, sessions: [session('fs-mate', MINE, 'Chat 070bdb', bea)] } },
    })
    const row = await rowOf('Chat 070bdb')
    expect(row).toHaveTextContent('Bea')
    expect(block(container, 'local-1')).toContainElement(row)
    // Its two chats and its subfolder.
    expect(container.querySelector('[data-folder-row="local-1"]')).toHaveTextContent('Site3')
    fireEvent.click(row)
    await waitFor(() => expect(seen.bound).toEqual({ profile: `${SID}_${MINE}`, folderSession: 'fs-mate' }))
    expect(seen.created).toMatchObject({ folder_id: 'local-1' })
  })

  it('finds shared chats by title, and hides a shared folder with no match', async () => {
    renderSidebar({ slots: [chat('a', 'Mine')], shared: [folder({}), standalone] })
    await screen.findByText('Fix the header')
    fireEvent.change(screen.getAllByRole('textbox')[0], { target: { value: 'launch' } })
    await waitFor(() => expect(screen.queryByTestId('shared-folder')).toBeNull())
    expect(screen.getAllByText((_, el) => el?.textContent === 'Plan the launch').length).toBeGreaterThan(0)
  })
})
