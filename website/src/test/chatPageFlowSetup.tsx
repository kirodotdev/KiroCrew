/**
 * The chat page on a small browser, for the tests that drive it as a reader does.
 *
 * The page, its rows, the virtualizer and the store are the real ones. The message
 * bubbles and the panels around the transcript are stand-ins, the server is that of
 * `fakeTranscriptServer.ts`, and the layout and the frames are those of `flowFrames.ts`.
 * Every bubble has a height of its own, and none in a closed fold, so a row that is
 * drawn twice, left out, out of order or moved under the reader shows.
 *
 * A test imports this module first, ahead of every page module: vitest hoists the
 * `vi.mock` factories below, so they are registered before any module they stub loads.
 */
import { act, render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { vi } from 'vitest'

const h = vi.hoisted(() => ({
  store: undefined as unknown,
  read: undefined as unknown as (query: Record<string, string | number | undefined>, slot?: string) => Promise<unknown>,
  composer: undefined as unknown as { onFollowUpSend: (text: string) => void; onContinue: () => void },
}))

vi.mock('../store', async (importOriginal) => {
  const real = await importOriginal<typeof import('../store')>()
  const store = () => h.store as typeof real.store
  return { ...real, store: { getState: () => store().getState(), dispatch: (a: never) => store().dispatch(a), subscribe: (l: () => void) => store().subscribe(l) } }
})
vi.mock('../api/client', () => {
  const made: Record<string, unknown> = {
    chatSlots: () => h.read({ list: 1 }),
    chatSlotDetail: (slot: string, limit?: number, before?: number) => h.read({ limit, before }, slot),
    chatSlotAround: (_slot: string, row: { mid?: string; ts?: string }, limit?: number) => h.read({ around: row.mid ?? '', around_ts: row.ts, limit }),
  }
  return {
    api: new Proxy({}, { get: (_t, prop: string) => (made[prop] ??= vi.fn().mockResolvedValue(prop === 'pendingQuestions' || prop === 'approvals' ? [] : {})) }),
    fileReadUrl: (p: string) => p,
  }
})
vi.mock('../pages/chat', async () => {
  const React = await import('react')
  // `row <n>` is the text of a saved row. A reply in flight goes on after it.
  const bubble = ({ content }: { content?: string }) => {
    const [, row, more] = /^row (\d+)(.*)$/.exec(String(content)) ?? []
    return React.createElement('div', { 'data-row': row, 'data-more': more?.length })
  }
  return { ChatFooter: () => null, McpInfoButton: () => null, PinnedPrompt: () => null, UserMessage: bubble, AssistantMessage: bubble }
})
vi.mock('../pages/ChatSidebar', () => ({ default: () => null, SIDEBAR_MIN: 200, SIDEBAR_MAX: 500 }))
vi.mock('../components/ChatInput', () => ({ default: (props: typeof h.composer) => { h.composer = props; return null } }))
vi.mock('../pages/chat/CollapsibleToolGroup', () => ({ default: () => null }))

import ChatPage from '../pages/ChatPage'
import { ThemeProvider } from '../hooks/useTheme'
import { clearScrollAnchor } from '../hooks/virtualizer/ScrollAnchorCache'
import { historyWindowOf, sseChatMessage } from '../store/chatSlice'
import type { RootState } from '../store'
import type { ChatMessage } from '../types'
import { fakeTranscriptServer, type FakeTranscript } from './fakeTranscriptServer'
import { installFlowFrames, type FlowFrames } from './flowFrames'
import { createTestStore } from './helpers'

/** The chat the page opens. */
export const SLOT = 'long-chat'
/** Another chat, of a few rows. */
export const SHORT = 'short-chat'
const SCREEN = 600
/** The room around the bubbles of one block. */
const BLOCK_PADDING = 12

let browser: FlowFrames
let scrollIntoView: PropertyDescriptor | undefined

interface Bubble { el: HTMLElement; row: number; height: number }

/** The bubbles of `el` that show, by the number of their row. */
const bubblesIn = (el: Element): Bubble[] => Array.from(el.querySelectorAll<HTMLElement>('[data-row]'))
  .filter(b => !b.closest('[data-collapsed="true"]'))
  .map(b => ({ el: b, row: Number(b.dataset.row), height: 40 + (Number(b.dataset.row) * 37) % 90 + 2 * Number(b.dataset.more) }))

/** The bubbles of a block that show, and where each one is on screen. */
function placedIn(block: Element): (Bubble & { top: number; bottom: number })[] {
  let y = block.getBoundingClientRect().top + BLOCK_PADDING
  return bubblesIn(block).map(b => ({ ...b, top: y, bottom: y += b.height }))
}

/** The line below old rows is as tall as its bar, and without the bar as what else it holds. */
const lineHeight = (line: Element | null) => (line?.querySelector('[data-testid="load-newer-messages"]') ? 46 : line?.firstChild ? 20 : 0)

function heightOf(block: HTMLElement): number {
  if (block.hasAttribute('data-display-index') || block.hasAttribute('data-farm-index')) {
    const bubbles = bubblesIn(block)
    if (bubbles.length === 0 && !block.textContent) return 0
    return bubbles.reduce((sum, b) => sum + b.height, BLOCK_PADDING)
  }
  if (block.hasAttribute('data-vc-trailing')) return block.querySelector('.contents') ? 80 : 30 + lineHeight(block.querySelector('[data-testid="below-old-rows"]'))
  if (block.matches('.h-16')) return 64
  if (block.querySelector('[data-testid="load-earlier-messages"]') || block.matches('[data-testid="load-earlier-messages"]')) return 36
  return Number.parseFloat(block.style.height) || 0
}

/** Before each test. The browser's clock is the fake one. */
export function startFlowPage(): void {
  localStorage.clear()
  // A place in old rows lives as long as the page, and every test here is a new page.
  for (const slot of [SLOT, SHORT]) clearScrollAnchor(slot)
  const toFake = ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date', 'performance'] as const
  vi.useFakeTimers({ toFake: [...toFake] }) // flake-ok: endFlowPage puts the real timers back after each test
  vi.setSystemTime(new Date('2026-12-10T12:00:00Z'))
  browser = installFlowFrames({ height: SCREEN, width: 960, heightOf })
  // A jump into a turn taller than the screen asks for its row this way, centred.
  scrollIntoView = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollIntoView')
  Object.defineProperty(Element.prototype, 'scrollIntoView', {
    configurable: true,
    value(this: Element) {
      const block = this.closest('[data-display-index]')
      const at = block && placedIn(block).find(b => this.contains(b.el))
      if (at) block.closest('.chat-container')!.scrollTop += (at.top + at.bottom - SCREEN) / 2
    },
  })
}

/** After each test. */
export function endFlowPage(): void {
  browser.undo()
  if (scrollIntoView) Object.defineProperty(Element.prototype, 'scrollIntoView', scrollIntoView)
  else delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView
  vi.useRealTimers()
}

interface OpenChatOptions {
  /** Open the chat at a link to this row, and not at its live end. */
  link?: ChatMessage
  /** A turn is under way. */
  running?: boolean
  /** The reads that are answered only on `answer()`. */
  hold?: (asked: URLSearchParams) => boolean
}

/** Opens the chat that holds `rows`. */
export async function openChat(rows: ChatMessage[], { link, running = false, hold: held }: OpenChatOptions = {}) {
  const server: FakeTranscript = fakeTranscriptServer(SLOT, rows)
  const listed = (key: string, count: number, runs = false) => ({ key, title: key, messages: count, running: runs, mode: '', created: '', last_ts: '' })
  const slots = [listed(SLOT, rows.length, running), listed(SHORT, 3)]
  let gate: { opened: Promise<void>; open: () => void; holds: (asked: URLSearchParams) => boolean } | null = null
  const hold = (holds = (_asked: URLSearchParams) => true) => {
    let open = () => {}
    const opened = new Promise<void>(resolve => { open = resolve })
    gate = { opened, open, holds }
  }
  if (held) hold(held)
  h.read = async (query, slot = SLOT) => {
    if (query.list) return slots
    if (slot !== SLOT) return { ...fakeTranscriptServer(slot, rows.slice(0, 3)).answer(new URLSearchParams()).body }
    const asked = new URLSearchParams(Object.entries(query).filter(([, v]) => v !== undefined).map(([k, v]) => [k, String(v)]))
    server.reads.push(asked)
    if (gate?.holds(asked)) await gate.opened
    const { status, body } = server.answer(asked)
    if (status !== 200) throw new Error('down')
    return { ...body, running }
  }
  const fresh = createTestStore().getState()
  const store = createTestStore({
    dashboard: { ...fresh.dashboard, connected: true, slots } as RootState['dashboard'],
    chat: { ...fresh.chat, activeSlot: SLOT },
  })
  h.store = store
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const at = link ? `?msg=${encodeURIComponent(String(link.ts))}&mid=${encodeURIComponent(String(link.meta?.mid))}` : ''
  let view!: ReturnType<typeof render>
  const openPage = (query: string) => act(async () => {
    view = render(
      <QueryClientProvider client={client}>
        <Provider store={store}>
          <ThemeProvider>
            <MemoryRouter initialEntries={[`/chat/${SLOT}${query}`]}>
              <Routes><Route path="/chat/:slug?" element={<ChatPage mode="" />} /></Routes>
            </MemoryRouter>
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
  })
  await openPage(at)

  const scroller = () => view.container.querySelector<HTMLElement>('.chat-container')!
  const blocks = () => Array.from(scroller().querySelectorAll<HTMLElement>('[data-display-index]'))
  return {
    get view() { return view },
    store, server, scroller,
    inHistory: () => historyWindowOf(store.getState().chat) !== null,
    /** The bubbles in the page, top to bottom. */
    drawn: () => blocks().flatMap(bubblesIn).map(b => b.row),
    /** The bubbles on screen, top to bottom, and where each one starts. */
    screen: () => blocks().flatMap(placedIn).filter(b => b.bottom > 0 && b.top < SCREEN).map(({ row, top }) => ({ row, top })),
    /** How far the rows go on below the screen. */
    below: () => scroller().scrollHeight - scroller().clientHeight - scroller().scrollTop,
    /** Lets what is under way finish: a read, its landing, the measurements. */
    async settle(ms = 600) {
      for (let waited = 0; waited < ms; waited += 40) {
        await act(async () => {})
        browser.frame(40)
      }
    },
    /** One turn of the reader's wheel. Against an end of the list it scrolls nothing. */
    scrollBy(px: number) {
      act(() => {
        scroller().dispatchEvent(new WheelEvent('wheel', { deltaY: px, bubbles: true }))
        scroller().scrollTop += px
      })
      browser.frame()
      browser.frame()
    },
    /** A new row of the chat is saved and reaches this page. */
    arrive(next: ChatMessage) {
      server.append(next)
      act(() => { store.dispatch(sseChatMessage({ slot: SLOT, ...next } as never)) })
    },
    /** The reader uses a control of the composer. */
    press: (use: (composer: typeof h.composer) => void) => act(async () => use(h.composer)),
    /** More text of the reply in flight reaches this page. */
    write(text: string) {
      act(() => { store.dispatch(sseChatMessage({ slot: SLOT, role: 'chunk', content: text } as never)) })
    },
    /** Goes to another page of the app, and back to the chat. */
    async visitAnotherPage() {
      view.unmount()
      await openPage('')
      await this.settle()
    },
    /** Keeps every answer back until `answer()`. */
    hold: () => hold(),
    /** Gives the answers that were kept back. */
    answer() {
      const held = gate
      gate = null
      held?.open()
    },
    /** As `answer()`, while React draws by itself, as in the browser: what an effect sets
     *  is drawn in a later task, and the promises that settled by then go first. `act`
     *  draws it at once. */
    async answerAsBrowser() {
      const env = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
      env.IS_REACT_ACT_ENVIRONMENT = false
      this.answer()
      for (let task = 0; task < 30; task++) await new Promise<void>(resolve => { setImmediate(resolve) })
      env.IS_REACT_ACT_ENVIRONMENT = true
    },
  }
}
