/** A Bot has one face: whatever a decision card draws for it is what the Bots page draws. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { ApiError } from '../api/apiError'

const answer = (body: unknown) => new Response(JSON.stringify(body))
const get = vi.fn((_url: string): Promise<Response> => Promise.resolve(answer({})))
vi.mock('../api/apiTransport', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/apiTransport')>()),
  apiTransport: { get: (url: string) => get(url), getWithSignal: (url: string) => get(url), post: () => Promise.resolve(answer({})), postWithSignal: () => Promise.resolve(answer({})), j: (r: Response) => r.json() },
}))
const members = vi.fn((): Promise<unknown> => Promise.resolve({ members: [] }))
vi.mock('../api/client', async (importOriginal) => {
  const real = await importOriginal<typeof import('../api/client')>()
  return { ...real, api: { ...real.api, members: () => members() } }
})
vi.mock('../hooks/usePreviewFlag',() => ({ usePreviewFlag: () => true }))
vi.mock('../hooks/useReducedMotion', () => ({ useReducedMotion: () => true }))
vi.mock('../components/appearancePacks/PackAvatar', () => ({ default: ({ id }: { id: string }) => <i data-pack={id} /> }))

import CrewAvatar, { seededTraits } from '../components/CrewAvatar'
import UserMessage from '../pages/chat/UserMessage'
import { MEMBERS_ROSTER_QUERY_KEY } from '../api/membersQuery'
import { agentPath } from '../api/agentPath'
import { POSE_IDS } from '../lib/avatarPoses'
import { memberProjectionStore } from '../state/memberProjectionStore'
import { store } from '../store'
import { useBots } from './BotFace'
import DecisionTray from './tray/DecisionTray'
import { DecisionBarSlot } from './tray/barSlot'

const NAME = 'headless-crew', SLUG = 'headless-crew', SHOWN = 'Headless Crew'
const CARD = {
  card_id: '1'.repeat(32), open_id: 'open-1', slot: `member-${SLUG}`, owner_kind: 'bot', owner_name: NAME, kind: 'choose',
  title: 'Which page?', subtitle: 'Both pass.', answers: [{ id: 'a', label: 'Use A', send: 'A' }, { id: 'b', label: 'Use B', send: 'B' }],
}
const ANSWERED = { title: 'Ship it?', subtitle: '', owner_name: NAME, chosen: 'a', answers: [{ id: 'a', label: 'Ship' }] }
const bot = (avatar?: unknown, display_name = SHOWN) => ({ name: NAME, slug: SLUG, slot_key: `member-${SLUG}`, running: false, display_name, avatar })

/** The drawing in *el*: its picture's address, or its pack. */
const drawn = (el: Element | null | undefined) => {
  const art = el?.querySelector('img, [data-pack]')
  return art ? art.getAttribute('src') ?? `pack:${art.getAttribute('data-pack')}` : null
}
const pill = () => screen.getByTestId('decision-bar-icon')
const trayCard = () => screen.getByRole('article', { name: CARD.title })
const answered = () => screen.getByRole('group', { name: ANSWERED.title })
const pageFace = () => drawn(screen.getByTestId('page-face'))

/** A page with the Bot's own avatar, an answered card in a chat, and the tray with one card open for an answer. */
async function mount(avatar: unknown, roster: () => Promise<unknown>) {
  get.mockImplementation(async () => answer({ epoch: 1, seq: 1, cards: [CARD] }))
  members.mockImplementation(roster)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <Provider store={store}><QueryClientProvider client={qc}><MemoryRouter>
      <header><DecisionBarSlot place="focus" /></header>
      <div data-testid="page-face"><CrewAvatar seed={NAME} avatar={avatar} size={40} /></div>
      <UserMessage content="[Decision card: Ship it?] Ship" meta={{ decisionCardId: 'c', decisionCardFace: ANSWERED }} slotKey={`member-${SLUG}`} renderContent={c => c} />
      <DecisionTray />
    </MemoryRouter></QueryClientProvider></Provider>,
  )
  await waitFor(() => expect(pill()).toBeInTheDocument())
  return qc
}

describe('the face of a Bot on its decision cards', () => {
  beforeEach(() => { get.mockReset(); localStorage.clear(); memberProjectionStore.clear() })
  afterEach(() => { localStorage.clear(); memberProjectionStore.clear() })

  it('calls an ordinary chat by its title, also when that is a Bot\'s slug', async () => {
    members.mockImplementation(async () => ({ members: [bot()] }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } }), cards = [{ owner_name: SLUG, owner_kind: 'bot', slot: `member-${SLUG}` }, { owner_name: SLUG, owner_kind: 'chat', slot: 'chat-1' }]
    const { result } = renderHook(() => useBots(cards), { wrapper: ({ children }) => <Provider store={store}><QueryClientProvider client={qc}>{children}</QueryClientProvider></Provider> })
    await waitFor(() => expect(result.current(cards[0]).name).toBe(SHOWN))
    expect(result.current(cards[1])).toEqual({ seed: SLUG, name: SLUG })
  })

  const traits = seededTraits('someone-else')
  it.each([
    ['nothing saved', undefined],
    ['an uploaded picture', { kind: 'image', v: 7 }],
    ['features they picked', { kind: 'ghost', traits }],
    ['an icon', { kind: 'icon', pose: POSE_IDS[0], bg: '#336699' }],
    ['an appearance pack', { kind: 'pack', id: 'aurora' }],
  ])('is the page\'s own with %s, on the pill, a small card, an open card and an answered one', async (_kind, avatar) => {
    await mount(avatar, () => Promise.resolve({ members: [bot(avatar)] }))
    const face = pageFace()
    expect(face).toBeTruthy()
    await waitFor(() => expect(drawn(pill())).toBe(face))
    expect(drawn(answered())).toBe(face)
    fireEvent.click(pill())
    expect(drawn(trayCard())).toBe(face)
    fireEvent.click(screen.getByRole('button', { name: CARD.title }))
    await waitFor(() => expect(trayCard().dataset.stage).toBe('open'))
    expect(drawn(trayCard())).toBe(face)
    expect(trayCard()).toHaveTextContent(SHOWN)
  })

  it('asks for an uploaded picture by the Bot\'s own name, not by what it is called', async () => {
    const avatar = { kind: 'image', v: 7 }
    await mount(avatar, () => Promise.resolve({ members: [bot(avatar)] }))
    await waitFor(() => expect(drawn(pill())).toBe(`${agentPath(NAME, '/avatar')}?v=7`))
    expect(drawn(answered())).toBe(`${agentPath(NAME, '/avatar')}?v=7`)
  })

  it('stays when the Bot is called something else, and the words follow', async () => {
    const qc = await mount(undefined, () => Promise.resolve({ members: [bot()] }))
    await waitFor(() => expect(answered()).toHaveTextContent(SHOWN))
    const face = drawn(answered())
    act(() => { qc.setQueryData(MEMBERS_ROSTER_QUERY_KEY, [bot(undefined, 'Night Crew')]) })
    await waitFor(() => expect(answered()).toHaveTextContent('Night Crew'))
    expect(drawn(answered())).toBe(face)
    expect(drawn(pill())).toBe(face)
  })

  it('is not drawn before the roster is read, so no ghost turns into a picture', async () => {
    let read: (v: unknown) => void = () => {}
    const avatar = { kind: 'image', v: 7 }
    await mount(avatar, () => new Promise(r => { read = r }))
    expect(drawn(pill())).toBeNull()
    expect(drawn(answered())).toBeNull()
    await act(async () => { read({ members: [bot(avatar)] }) })
    await waitFor(() => expect(drawn(pill())).toBe(pageFace()))
    expect(drawn(answered())).toBe(pageFace())
  })

  it('is the one its own name draws when the roster cannot be read', async () => {
    await mount(undefined, () => Promise.reject(new ApiError(403, 'no', '{}')))
    await waitFor(() => expect(drawn(pill())).toBe(pageFace()))
    expect(drawn(answered())).toBe(pageFace())
  })
})
