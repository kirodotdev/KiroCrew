/**
 * A shared chat draws another person's message apart from the viewer's own:
 * an outlined bubble (`user-bubble-other`) under a byline, and the byline once
 * per run of that person's messages. The author is the server's `meta.author`
 * stamp, which a teammate on the Crew's own network and a relay teammate both
 * carry, so every case here goes through the one registry `user` entry the
 * transcript surfaces share.
 *
 * happy-dom resolves no CSS, so the pin is the class contract; the fill the
 * theme tints would paint is cleared by the `user-bubble-other` rule, pinned
 * against index.css at the bottom.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { api } from '../../../api/client'
import { mayEdit } from '../../../api/editRule'
import { ALL_UNAVAILABLE } from '../../../api/sharedCrewUi'
import type { CrewModeResponse } from '../../../api/sharedCrewMode'
import { mergeRenderers, resolveRenderer, type MessageRenderContext } from '../../../app-sdk/messageRenderers'
import type { ChatMessage } from '../../../types'
import { readIndexCss } from '../../../test/indexCssSource'

vi.mock('../../../api/client', () => ({ api: { sharedCrewViewer: vi.fn(), sharedCrewCapabilities: vi.fn(), sharedCrewMode: vi.fn(), sharedCrewPeople: vi.fn() } }))
const viewer = vi.mocked(api.sharedCrewViewer)

const person = (id: string, name: string) => ({ id, kind: 'human' as const, display: { name, login: '', captured_at: null } })
const OWNER = person('p_own', 'owner@example.com')
const ANA = person('p_ana', 'ana@example.com')
const BO = person('p_bo', 'bo@example.com')

const said = (who: ReturnType<typeof person>, content: string): ChatMessage => ({ role: 'user', content, ts: content, meta: { author: who } } as unknown as ChatMessage)
const reply = (content: string): ChatMessage => ({ role: 'assistant', content, ts: content } as unknown as ChatMessage)

const ctxFor = (messages: ChatMessage[], index: number): MessageRenderContext => ({
  index, messages, running: false, key: `k${index}`, hideCardOwnedOAuth: false, autoDeniedIds: new Set<string>(),
  wrapper: children => children, row: children => children,
})

/** The transcript as the shared registry draws it; each user row is tagged
 *  with its content so a case reads byline and bubble per message. */
function mount(messages: ChatMessage[]) {
  const registry = mergeRenderers([])
  const slots = [{ key: 's1', attribution: { creator: OWNER, availability: 'recorded', created_at: 1 } }]
  const state = { dashboard: { slots } }
  const store = { getState: () => state, subscribe: () => () => {}, dispatch: (a: unknown) => a }
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    <Provider store={store as any}>
      <QueryClientProvider client={qc}>
        {messages.map((m, i) => m.role === 'user'
          ? <div key={i} data-row={m.content}>{resolveRenderer(m, registry)!.render(m, ctxFor(messages, i))}</div>
          : <div key={i} data-row={m.content}>{m.content}</div>)}
      </QueryClientProvider>
    </Provider>,
  )
}

/** Per user message: its byline (or '') and whether its bubble is outlined. */
function read(container: HTMLElement, messages: ChatMessage[]) {
  return messages.filter(m => m.role === 'user').map(m => {
    const row = container.querySelector(`[data-row="${m.content}"]`)!
    const byline = row.querySelector('[data-testid="message-byline"]')?.textContent ?? ''
    const bubble = row.querySelector('.message-bubble.msg-content')!
    return [m.content, byline, bubble.classList.contains('user-bubble-other') ? 'outlined' : 'filled']
  })
}

/** The byline reads capabilities first; only then are the mode and People
 *  queries enabled. Waits that span that chain get this ceiling. */
const CHAIN_TIMEOUT_MS = 5000

/** Waits for the transcript to read as `expected`. A byline can show before
 *  the mode and viewer are known (every stamped message is named until then),
 *  so the first byline is not a settled state; the expected reading is. */
async function settled(container: HTMLElement, messages: ChatMessage[], expected: string[][]) {
  await waitFor(() => expect(read(container, messages)).toEqual(expected), { timeout: CHAIN_TIMEOUT_MS })
}

beforeEach(() => {
  vi.clearAllMocks()
  viewer.mockResolvedValue(OWNER)
  vi.mocked(api.sharedCrewCapabilities).mockResolvedValue({ ...ALL_UNAVAILABLE, attribution: 'available', shared_crew_preview: true })
  vi.mocked(api.sharedCrewPeople).mockResolvedValue({ schema_version: 1, directory: { state: 'unavailable' }, people: [{ principal: ANA, sources: ['observed' as const], is_viewer: false }] })
  vi.mocked(api.sharedCrewMode).mockResolvedValue({
    schema_version: 1, mode: 'network', crew_id: 'crew-a', viewer: OWNER,
    team_config: { state: 'not_configured', reason: '', capability: '', cause: '' },
    console: { state: 'not_offered', url: '' }, adapters: {}, workload_identity_ref: 'unavailable',
  } satisfies CrewModeResponse)
})

describe('a shared chat draws other people apart from the viewer', () => {
  it('own messages stay filled and unlabelled; a teammate is outlined and named once per run', async () => {
    const msgs = [said(OWNER, 'mine'), said(ANA, 'a1'), said(ANA, 'a2')]
    const { container } = mount(msgs)
    await settled(container, msgs, [
      ['mine', '', 'filled'],
      ['a1', 'ana@example.com', 'outlined'],
      ['a2', '', 'outlined'],
    ])
  })

  it('two teammates alternating each start a run of their own', async () => {
    const msgs = [said(ANA, 'a1'), said(BO, 'b1'), said(ANA, 'a2'), said(BO, 'b2'), said(BO, 'b3')]
    const { container } = mount(msgs)
    await settled(container, msgs, [
      ['a1', 'ana@example.com', 'outlined'],
      ['b1', 'bo@example.com', 'outlined'],
      ['a2', 'ana@example.com', 'outlined'],
      ['b2', 'bo@example.com', 'outlined'],
      ['b3', '', 'outlined'],
    ])
  })

  it('an agent reply between two of the same teammate\'s messages starts a new run', async () => {
    const msgs = [said(ANA, 'a1'), reply('agent'), said(ANA, 'a2')]
    const { container } = mount(msgs)
    await settled(container, msgs, [
      ['a1', 'ana@example.com', 'outlined'],
      ['a2', 'ana@example.com', 'outlined'],
    ])
  })

  it('a teammate viewing the owner\'s session sees the owner outlined and named, their own filled', async () => {
    viewer.mockResolvedValue(ANA)
    const msgs = [said(OWNER, 'o1'), said(OWNER, 'o2'), said(ANA, 'mine')]
    const { container } = mount(msgs)
    await settled(container, msgs, [
      ['o1', 'owner@example.com', 'outlined'],
      ['o2', '', 'outlined'],
      ['mine', '', 'filled'],
    ])
  })
})

describe('a chat shared through a Kiro Crew server', () => {
  const copied = (by: string, content: string): ChatMessage => ({ role: 'user', content, ts: content, meta: { sharedEntry: 3, sharedBy: by } } as unknown as ChatMessage)
  const mine = (content: string): ChatMessage => ({ role: 'user', content, ts: content } as unknown as ChatMessage)

  it('names the teammate on their copied messages in a personal Crew', async () => {
    vi.mocked(api.sharedCrewCapabilities).mockResolvedValue(ALL_UNAVAILABLE)
    const msgs = [mine('mine'), copied('Bea', 'b1'), copied('Bea', 'b2'), copied('Cy', 'c1'), mine('mine again')]
    const { container } = mount(msgs)
    await settled(container, msgs, [
      ['mine', '', 'filled'],
      ['b1', 'Bea', 'outlined'],
      ['b2', '', 'outlined'],
      ['c1', 'Cy', 'outlined'],
      ['mine again', '', 'filled'],
    ])
  })

  it('never offers to edit one', () => {
    expect(mayEdit(null, { sharedEntry: 3, sharedBy: 'Bea' })).toBe(false)
    expect(mayEdit(null, {})).toBe(true)
  })
})

/** Per user message: the side its row sits on. `end` is the viewer's own
 *  column; `start` is the agent's, which the row wrappers follow through
 *  `data-user-side` (ChatMessageList.userSide.test.tsx pins that half). */
function sides(container: HTMLElement, messages: ChatMessage[]) {
  return messages.filter(m => m.role === 'user').map(m => {
    const root = container.querySelector(`[data-row="${m.content}"] [data-role="user"]`) as HTMLElement
    const side = root.dataset.userSide === 'start' && root.classList.contains('items-start') && !root.classList.contains('items-end') ? 'start' : 'end'
    return [m.content, side]
  })
}

describe('only the viewer\'s own messages sit on the end side', () => {
  it('the viewer\'s own message stays on the end side; a teammate\'s moves to the start side with its name', async () => {
    const msgs = [said(OWNER, 'mine'), reply('agent'), said(ANA, 'a1')]
    const { container } = mount(msgs)
    await settled(container, msgs, [
      ['mine', '', 'filled'],
      ['a1', 'ana@example.com', 'outlined'],
    ])
    await waitFor(() => expect(sides(container, msgs)).toEqual([['mine', 'end'], ['a1', 'start']]), { timeout: CHAIN_TIMEOUT_MS })
  })

  it('a teammate\'s steer into the running turn is named and on the start side too', async () => {
    const steer = { ...said(ANA, 'a-steer'), meta: { ...said(ANA, 'a-steer').meta, steer: true, steerState: 'consumed' } }
    const msgs = [said(OWNER, 'mine'), reply('agent'), steer]
    const { container } = mount(msgs)
    await screen.findAllByTestId('message-byline', {}, { timeout: CHAIN_TIMEOUT_MS })
    const row = container.querySelector('[data-row="a-steer"]')!
    expect(row.querySelector('[data-testid="message-byline"]')?.textContent).toBe('ana@example.com')
    await waitFor(() => expect(sides(container, msgs)).toEqual([['mine', 'end'], ['a-steer', 'start']]), { timeout: CHAIN_TIMEOUT_MS })
  })

  it('the same message is on the end side for its author and the start side for everyone else', async () => {
    viewer.mockResolvedValue(ANA)
    const msgs = [said(OWNER, 'o1'), said(ANA, 'a1')]
    const { container } = mount(msgs)
    await waitFor(() => expect(sides(container, msgs)).toEqual([['o1', 'start'], ['a1', 'end']]), { timeout: CHAIN_TIMEOUT_MS })
  })

  it('a chat only the viewer writes to looks as it did: every row on the end side, no side mark', async () => {
    const msgs = [said(OWNER, 'm1'), reply('agent'), said(OWNER, 'm2')]
    const { container } = mount(msgs)
    // Mode, People and viewer are read once the capabilities land; a byline
    // never shows here, so wait for the queries the side rule reads.
    await waitFor(() => expect(api.sharedCrewPeople).toHaveBeenCalled(), { timeout: CHAIN_TIMEOUT_MS })
    await waitFor(() => expect(viewer).toHaveBeenCalled())
    await waitFor(() => expect(sides(container, msgs)).toEqual([['m1', 'end'], ['m2', 'end']]))
    expect(container.querySelector('[data-user-side]')).toBeNull()
  })
})

describe('a row nobody can place yet', () => {
  it('keeps the end side, outlined and unnamed, with a heading that names its stamp', () => {
    // Neither read answers: the page knows neither the Crew's mode nor the viewer.
    vi.mocked(api.sharedCrewCapabilities).mockReturnValue(new Promise(() => {}))
    viewer.mockReturnValue(new Promise(() => {}))
    const msgs = [said(OWNER, 'o1'), reply('agent'), said(ANA, 'a1')]
    const { container } = mount(msgs)
    expect(read(container, msgs)).toEqual([
      ['o1', '', 'outlined'],
      ['a1', '', 'outlined'],
    ])
    expect(sides(container, msgs)).toEqual([['o1', 'end'], ['a1', 'end']])
    expect(container.querySelector('[data-user-side]')).toBeNull()
    const headings = msgs.filter(m => m.role === 'user').map(m => container.querySelector(`[data-row="${m.content}"] h2`)?.textContent)
    expect(headings).toEqual(['owner@example.com', 'ana@example.com'])
  })
})

describe('the index.css hook', () => {
  it('clears the theme tint on an outlined bubble', () => {
    // kiro-light and the OLED / colour-blind light themes tint `.user-bubble` at (0,2,0).
    expect(readIndexCss()).toMatch(/\.message-bubble\.user-bubble\.user-bubble-other\{background-color:transparent\}/)
  })
})
