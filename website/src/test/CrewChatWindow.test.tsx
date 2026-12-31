/**
 * The crew chat window drives the PEER's own slot through the hub proxy.
 *
 * Each case pins one exit criterion of the remote-crew sidebar RFC's wave 3:
 * approve resolves the peer's own pending approval (with the row id its strict
 * check needs), a reload mid-turn shows the peer's turn running, and continue /
 * regenerate / rewind go to the peer's routes and render the peer's answer.
 * Redaction of peer text happens in the hub proxy and is pinned there
 * (test/test_instances_proxy_handler.py, TestProxyRedactsPeerReplies).
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { defaultScheduler, notifyManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { installInitialResizeObserver } from './initialResizeObserver'
import type { RootState } from '../store'

// jsdom has no MediaRecorder, so the real flag reads false and hides the mic:
// pin it. The engine stays real; its endpoint callback is kept so a test can
// fire the verdict that auto-submits a dictation.
const voiceHooks = vi.hoisted(() => ({ onEndpoint: null as (() => void) | null }))
vi.mock('../hooks/useVoiceInput', async () => {
  const actual = await vi.importActual<typeof import('../hooks/useVoiceInput')>('../hooks/useVoiceInput')
  return {
    ...actual,
    voiceInputSupported: true,
    useVoiceInput: (...args: Parameters<typeof actual.useVoiceInput>) => {
      voiceHooks.onEndpoint = args[1]?.onEndpoint ?? null
      return actual.useVoiceInput(...args)
    },
  }
})
// Seam on the composer's Voice atom: counts the window's `disarmForSend` over
// the real hook, so a send that stops ending live dictation fails a test.
const voiceSeam = vi.hoisted(() => ({ disarmForSend: vi.fn() }))
vi.mock('../chat-core/composer/useComposerVoice', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../chat-core/composer/useComposerVoice')>()
  return {
    ...actual,
    useComposerVoice: (host: Parameters<typeof actual.useComposerVoice>[0]) => {
      const cv = actual.useComposerVoice(host)
      return { ...cv, disarmForSend: () => { voiceSeam.disarmForSend(); cv.disarmForSend() } }
    },
  }
})
const mocks = vi.hoisted(() => ({
  crewPeerGet: vi.fn(), crewPeerPost: vi.fn(), listInstances: vi.fn(), instancesCapabilities: vi.fn(),
  // The LOCAL slot routes. A crew window must never reach them: on a remote
  // slot they are what answered 409.
  continueSlot: vi.fn(), regenerateSlot: vi.fn(), rewind: vi.fn(), approveChatSlot: vi.fn(),
  chatSlotModel: vi.fn(), chatSlotAgent: vi.fn(), chatMode: vi.fn(), instancesApprovalState: vi.fn(),
}))
// Every other client call (the shared composer's own reads) answers empty.
vi.mock('../api/client', async () => ({
  ApiError: (await vi.importActual<typeof import('../api/client')>('../api/client')).ApiError,
  api: new Proxy(mocks as Record<string | symbol, unknown>, {
    get: (t, prop) => {
      if (!(prop in t)) t[prop] = vi.fn().mockResolvedValue(prop === 'slashCommands' ? [] : {})
      return t[prop]
    },
  }),
  SEARCH_MIN_CHARS: 2,
}))

import CrewChatWindow from '../pages/chat/crew-window/CrewChatWindow'
import { createCrewWindowRenderers, PEER_SAFE_ROWS } from '../pages/chat/crew-window/crewWindowRenderers'
import { mergeRenderers, resolveRenderer } from '../app-sdk/messageRenderers'
import type { ChatMessage } from '../types'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'
import {
  openCrewWindow, closeCrewWindow, useCrewWindow, reloadCrewWindowForTest, writeCrewDraft,
  capsRetryInterval,
} from '../pages/chat/crew-window/crewWindowStore'
import { crewWindowSlot } from '../pages/chat/crew-window/crewWindowRenderers'
import { DICTATION_NOTE, _resetDictationProvenance, isDictated, markDictated } from '../chat-core/composer/dictationProvenance'
import { queryClient as globalQueryClient } from '../api/queryClient'

class FakeEventSource {
  static all: FakeEventSource[] = []
  static CLOSED = 2
  readyState = 0
  onopen?: () => void
  onerror?: () => void
  listeners: Record<string, ((e: MessageEvent) => void)[]> = {}
  close = vi.fn()
  constructor(public url: string) { FakeEventSource.all.push(this) }
  addEventListener(type: string, fn: (e: MessageEvent) => void) { (this.listeners[type] ||= []).push(fn) }
  emit(type: string, data: unknown) {
    for (const fn of this.listeners[type] || []) fn({ data: JSON.stringify(data) } as MessageEvent)
  }
}

function Host() {
  const target = useCrewWindow()
  return target ? <CrewChatWindow target={target} /> : <div data-testid="no-window" />
}

let slotRow: Record<string, unknown>
let detail: Record<string, unknown>

function renderWindow() {
  const store = createTestStore({
    instances: { warm: { 'cd-1': { local_port: 1, token: 't' } } } as unknown as RootState['instances'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}><Provider store={store}><MemoryRouter><Host /></MemoryRouter></Provider></QueryClientProvider>,
  )
}

const posted = () => mocks.crewPeerPost.mock.calls.map(c => [c[1], c[2]])

/** Edit & Resend follows Copy on the user row while the row can be edited. */
const editButtons = () => screen.queryAllByRole('button', { name: 'Edit & Resend' })
async function openEdit(row = 0) {
  await waitFor(() => expect(editButtons().length).toBeGreaterThan(row), PEER_ROW_WAIT)
  fireEvent.click(editButtons()[row])
}
/** Whether the first user row offers Edit & Resend. */
async function editOffered() {
  await waitFor(() => expect(screen.getAllByLabelText('Copy').length).toBeGreaterThan(0), PEER_ROW_WAIT)
  return editButtons().length > 0
}

/** Edit & Resend on the user bubble, the way the local chat rewinds: the
 *  bubble's own editor, submitted with Enter. */
async function editAndResend(text: string, row = 0) {
  await openEdit(row)
  const editor = screen.getByRole('textbox', { name: 'Edit message' })
  fireEvent.change(editor, { target: { value: text } })
  fireEvent.keyDown(editor, { key: 'Enter' })
}

/** A peer row lands only after two chained queries (capabilities, then the
 *  slot detail), so its waits get an explicit deadline, not the default. */
const PEER_ROW_WAIT = { timeout: 5000 }

/** A pending native approval row as the peer's slot detail sends it: the
 *  runner's request data in `cls` (parsed into `meta` by the peer's
 *  `_prepare_messages`), plus the row's own `mid`, which that serializer
 *  carries over from the stored row because the approval is bound to it. */
const permissionRow = (id: string, mid = 'm-' + id) => {
  const cls = JSON.stringify({ request_id: id, approval_id: id, tool_call_id: 'tc', tool_input: 'ls' })
  return { role: 'permission', content: 'shell', cls, ts: 'tp', meta: { ...JSON.parse(cls), mid } }
}

beforeEach(() => {
  FakeEventSource.all = []
  vi.stubGlobal('EventSource', FakeEventSource)
  sessionStorage.clear()
  writeCrewDraft({ instanceId: 'cd-1', key: 'k1' }, '')
  slotRow = { key: 'k1', title: 'Build fix', running: false, interrupted: false }
  detail = { running: false, messages: [{ role: 'user', content: 'hi', ts: 't1' }, { role: 'assistant', content: 'hello', ts: 't2' }] }
  mocks.listInstances.mockResolvedValue({ instances: [{ id: 'cd-1', name: 'devbox' }] })
  // The slot read asks the peer for `?crew=all`, so a Crew Mode root's crew
  // members are in the list the window picks its row from.
  mocks.crewPeerGet.mockImplementation((_id: string, path: string) =>
    Promise.resolve(path === 'api/chat/slots?crew=all' ? [{ key: 'other' }, slotRow] : detail))
  mocks.crewPeerPost.mockResolvedValue({ ok: true })
  mocks.instancesCapabilities.mockResolvedValue({ version_match: true, version: '0.9.0', local_version: '0.9.0' })
  mocks.instancesApprovalState.mockResolvedValue({ yolo: false })
  openCrewWindow({ instanceId: 'cd-1', key: 'k1' })
})

afterEach(() => {
  // Host subscribes to the store while the tree is still mounted here (RTL unmounts after this hook).
  act(() => { closeCrewWindow() })
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('CrewChatWindow', () => {
  it('approves the PEER\'s pending approval with the row id its strict check needs', async () => {
    slotRow = { ...slotRow, running: true, pending_approval_info: { origin: 'native', request_id: '7', request_mid: 'm-7', tool: 'shell', tool_input: 'ls' } }
    detail = { running: true, messages: [{ role: 'user', content: 'hi', ts: 't1' }, permissionRow('7')] }
    renderWindow()
    fireEvent.click(await screen.findByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(posted()).toContainEqual([
      'api/chat/slots/k1/approve', { action: 'approved', request_id: '7', request_mid: 'm-7', origin: 'native' },
    ]))
    expect(mocks.crewPeerPost.mock.calls[0][0]).toBe('cd-1')
    expect(mocks.approveChatSlot).not.toHaveBeenCalled()
  })

  // The peer refuses Approve on a security-rule override card, so the window
  // offers Reject alone and says where the command can be allowed.
  it('offers only Reject on a peer\'s security-rule override card', async () => {
    slotRow = { ...slotRow, running: true, pending_approval_info: { origin: 'native', request_id: '7', request_mid: 'm-7', tool: 'shell', tool_input: 'ls' } }
    const row = permissionRow('7')
    detail = { running: true, messages: [{ role: 'user', content: 'hi', ts: 't1' }, { ...row, meta: { ...row.meta, deny_override_rule: 'wipe' } }] }
    renderWindow()
    await waitFor(() => expect(screen.getByTestId('crew-window-approval-hint')).toHaveTextContent("A security rule blocked this command. Reject it here, or allow it on devbox's own dashboard."), PEER_ROW_WAIT)
    const reject = await screen.findByRole('button', { name: 'Reject' }, PEER_ROW_WAIT)
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull()
    fireEvent.click(reject)
    await waitFor(() => expect(posted()).toContainEqual([
      'api/chat/slots/k1/approve', { action: 'rejected', request_id: '7', request_mid: 'm-7', origin: 'native' },
    ]))
  })

  // The window mounts the shared Composer root, so the mic shows as it does in
  // a local chat. Without the root ChatInput has no voice slice and no mic.
  it('offers voice input in the composer', async () => {
    detail = { running: false, messages: [{ role: 'user', content: 'hi', ts: 't1' }] }
    renderWindow()
    expect(await screen.findByRole('button', { name: /^Voice input/ })).toBeInTheDocument()
  })

  // The window does not own the push-to-talk key (the main composer does), so
  // its mic must not name the key: pressing it would dictate elsewhere.
  it('does not name the push-to-talk key on its mic', async () => {
    detail = { running: false, messages: [{ role: 'user', content: 'hi', ts: 't1' }] }
    renderWindow()
    const mic = await screen.findByRole('button', { name: 'Voice input' })
    expect(mic).toHaveAttribute('title', 'Voice input')
    expect(mic).not.toHaveAttribute('aria-keyshortcuts')
  })

  // The dock is the local page's bare box, not a band of its own: no box from
  // the composer's own root up to the dock root draws glass, a top border or
  // vertical padding, and the notices column takes no room while it is empty.
  it('floats the composer in the local dock shape, with an empty notices column that takes no room', async () => {
    renderWindow()
    // Connected: until the version read lands, the column carries the offline line.
    const box = await screen.findByRole('textbox', PEER_ROW_WAIT)
    await waitFor(() => expect(box).not.toBeDisabled())
    const dock = screen.getByTestId('crew-window-dock')
    expect(dock).toHaveClass('pointer-events-none')
    expect([...dock.children].map(c => c.classList.contains('dock-inert'))).toEqual([true, true])
    const chrome: Element[] = []
    for (let el: Element | null = box.closest('.input-area')?.parentElement ?? null; el && el !== dock.parentElement; el = el.parentElement) chrome.push(el)
    expect(chrome).toContain(dock.children[1])
    expect(chrome).toContain(dock)
    for (const el of chrome) expect(el.className).not.toMatch(/(^|\s)(liquid-glass|border-t|p[ytb]?-\S+)(?=\s|$)/)
    const notices = screen.getByTestId('crew-window-notices')
    expect(notices).toHaveClass('empty:hidden')
    expect(notices).toHaveAttribute('data-guide-keep-clear')
    await waitFor(() => expect(notices.childElementCount).toBe(0))
  })

  // The dock stops short of the transcript's scrollbar column, as the local
  // dock does: the composer's shelf fade spans the dock's own box, so a dock
  // over the gutter would paint over the thumb.
  it("stops the dock short of the transcript's scrollbar gutter", async () => {
    // happy-dom lays nothing out: give the scroller (the box the dock follows)
    // a 6px scrollbar column, the dock a width (it is on screen), and every other
    // box the zero width it reports anyway.
    const isScroller = (el: Element) => el.nextElementSibling?.getAttribute('data-testid') === 'crew-window-dock'
    const isDock = (el: Element) => el.getAttribute('data-testid') === 'crew-window-dock'
    const offsetWidth = vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(function (this: HTMLElement) { return isScroller(this) ? 806 : 0 })
    const clientWidth = vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockImplementation(function (this: HTMLElement) { return isScroller(this) || isDock(this) ? 800 : 0 })
    onTestFinished(() => { offsetWidth.mockRestore(); clientWidth.mockRestore() })
    // The dock's first measurement comes from its observer's first delivery.
    installInitialResizeObserver()
    renderWindow()
    await screen.findByRole('textbox', PEER_ROW_WAIT)
    expect(screen.getByTestId('crew-window-dock').style.right).toBe('6px')
  })

  // The local chat opens at the newest message and follows new rows unless the
  // reader scrolled up; the crew window reads the same way.
  describe('transcript scroll position', () => {
    // happy-dom lays nothing out: give the scroller a 400px viewport over
    // `contentHeight` of rows, and keep the scrollTop it is given.
    let contentHeight = 2000
    const scroller = () => screen.getByTestId('crew-window-dock').previousElementSibling as HTMLElement
    beforeEach(() => {
      contentHeight = 2000
      const isScroller = (el: Element) => el.nextElementSibling?.getAttribute('data-testid') === 'crew-window-dock'
      const scrollHeight = vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) { return isScroller(this) ? contentHeight : 0 })
      const clientHeight = vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) { return isScroller(this) ? 400 : 0 })
      onTestFinished(() => { scrollHeight.mockRestore(); clientHeight.mockRestore() })
    })
    const landReply = async (text: string) => {
      detail = { ...detail, messages: [...(detail.messages as object[]), { role: 'assistant', content: text, ts: text }] }
      FakeEventSource.all[FakeEventSource.all.length - 1].emit('chat_message', { slot: 'k1' })
      await screen.findByText(text, {}, PEER_ROW_WAIT)
    }

    it('opens at the newest message, not the first', async () => {
      renderWindow()
      await screen.findByText('hello', {}, PEER_ROW_WAIT)
      expect(scroller().scrollTop).toBe(2000)
    })

    it('follows asynchronous content growth without new messages unless the reader scrolled up', async () => {
      const observers = new Set<FakeResizeObserver>()
      class FakeResizeObserver implements ResizeObserver {
        targets = new Set<Element>()
        constructor(public cb: ResizeObserverCallback) { observers.add(this) }
        observe(el: Element) { this.targets.add(el) }
        unobserve(el: Element) { this.targets.delete(el) }
        disconnect() { observers.delete(this) }
      }
      vi.stubGlobal('ResizeObserver', FakeResizeObserver)
      const { unmount } = renderWindow()
      await screen.findByText('hello', {}, PEER_ROW_WAIT)
      expect(scroller().scrollTop).toBe(2000)
      const content = scroller().firstElementChild as HTMLElement
      const growContent = (height: number) => {
        contentHeight = height
        // Only notify observers of the transcript content, not the viewport
        // or composer. No peer frame or React render drives this growth.
        act(() => {
          for (const ro of observers) {
            if (ro.targets.has(content)) ro.cb([{ target: content } as ResizeObserverEntry], ro)
          }
        })
      }

      growContent(2600)
      expect(scroller().scrollTop).toBe(2600)
      expect([...observers].filter(ro => ro.targets.has(content))).toHaveLength(1)
      // A browser clamps the programmatic pin to the bottom, then emits scroll.
      scroller().scrollTop = contentHeight - scroller().clientHeight
      fireEvent.scroll(scroller())
      growContent(3200)
      expect(scroller().scrollTop).toBe(3200)

      scroller().scrollTop = 300
      fireEvent.scroll(scroller())
      growContent(3800)
      expect(scroller().scrollTop).toBe(300)

      // Returning to the bottom re-enables following later image/diagram growth.
      scroller().scrollTop = contentHeight - scroller().clientHeight
      fireEvent.scroll(scroller())
      growContent(4400)
      expect(scroller().scrollTop).toBe(4400)
      unmount()
      expect([...observers].filter(ro => ro.targets.has(content))).toHaveLength(0)
    })

    it('follows a new reply at the bottom, and keeps the place of a reader who scrolled up', async () => {
      renderWindow()
      await screen.findByText('hello', {}, PEER_ROW_WAIT)
      contentHeight = 2600
      await landReply('second reply')
      expect(scroller().scrollTop).toBe(2600)
      scroller().scrollTop = 300
      fireEvent.scroll(scroller())
      contentHeight = 3200
      await landReply('third reply')
      expect(scroller().scrollTop).toBe(300)
    })
  })

  // The scroller is not a live region: under one, every re-render of a row
  // re-reads it, offscreen speaker headings included. The window's one region
  // speaks a reply once it settles, an approval once, and the user's own
  // message when sent.
  describe('screen reader announcements', () => {
    const scroller = () => screen.getByTestId('crew-window-dock').previousElementSibling as HTMLElement
    /** The live regions outside the composer dock (the composer keeps its own)
     *  and outside each row's copy-image status, which speaks only that action. */
    const transcriptRegions = () => [...screen.getByTestId('crew-chat-window').querySelectorAll('[aria-live]')]
      .filter(el => !screen.getByTestId('crew-window-dock').contains(el))
      .filter(el => el.getAttribute('data-testid') !== 'message-context-image-copied-status')
    const feed = () => FakeEventSource.all[FakeEventSource.all.length - 1]
    const detailReads = () => mocks.crewPeerGet.mock.calls.filter(c => c[1] !== 'api/chat/slots?crew=all').length
    /** The answer the latest detail read was given. */
    const lastDetailAnswer = () => {
      const calls = mocks.crewPeerGet.mock.calls
      let at = calls.length - 1
      while (at >= 0 && calls[at][1] === 'api/chat/slots?crew=all') at--
      return mocks.crewPeerGet.mock.results[at]?.value
    }
    /** Each text the region takes, in order. */
    const spokenBy = (region: Element) => {
      const said: string[] = []
      const mo = new MutationObserver(() => { if (region.textContent) said.push(region.textContent) })
      mo.observe(region, { childList: true, characterData: true, subtree: true })
      onTestFinished(() => mo.disconnect())
      return said
    }
    const user = { role: 'user', content: 'hi', ts: 't1' }

    it('keeps aria-live off the scroller and speaks a finished reply once', async () => {
      slotRow = { ...slotRow, running: true }
      detail = { running: true, messages: [user] }
      renderWindow()
      await screen.findByText('hi', {}, PEER_ROW_WAIT)
      expect(scroller()).not.toHaveAttribute('aria-live')
      const regions = transcriptRegions()
      expect(regions).toHaveLength(1)
      expect(scroller().contains(regions[0])).toBe(false)
      const said = spokenBy(regions[0])

      // A row that lands mid-turn is not the reply yet.
      detail = { running: true, messages: [user, { role: 'assistant', content: 'Reading the file', ts: 't2' }] }
      feed().emit('chat_message', { slot: 'k1' })
      await screen.findByText('Reading the file', {}, PEER_ROW_WAIT)
      expect(said).toEqual([])

      // The slot frame that ends the turn lands before the re-read with the reply.
      detail = { running: false, messages: [...(detail.messages as object[]), { role: 'assistant', content: 'All done', ts: 't3' }] }
      act(() => feed().emit('slots', [{ ...slotRow, running: false }]))
      await screen.findByText('All done', {}, PEER_ROW_WAIT)
      await waitFor(() => expect(said).toEqual(['Kiro Crew: All done']))

      // Reading the same transcript again says nothing new. The read and its
      // answer run inside `act`, with the query's notifications on microtasks,
      // so the render, the hook's effect and any text it sets are all flushed
      // when it ends: the absence below is a real one.
      notifyManager.setScheduler(queueMicrotask)
      onTestFinished(() => notifyManager.setScheduler(defaultScheduler))
      const reads = detailReads()
      await act(async () => {
        feed().emit('chat_message', { slot: 'k1' })
        await vi.waitFor(() => expect(detailReads()).toBe(reads + 1), PEER_ROW_WAIT)
        await lastDetailAnswer()
      })
      expect(said).toEqual(['Kiro Crew: All done'])
    })

    // A coordinator approval (a sub-agent's) writes no row, and the line the
    // window shows for it sits in the scroller, which is no longer live.
    it('speaks an approval only the crew\'s own dashboard can answer', async () => {
      slotRow = { ...slotRow, running: true }
      detail = { running: true, messages: [user] }
      renderWindow()
      await screen.findByText('hi', {}, PEER_ROW_WAIT)
      const said = spokenBy(transcriptRegions()[0])
      const pending = { origin: 'coordinator', request_id: 'spawn:1', request_instance: 'r1', tool: 'spawn', tool_purpose: 'Start a helper' }
      act(() => feed().emit('slots', [{ ...slotRow, pending_approval_info: pending }]))
      await screen.findByTestId('crew-window-approval-elsewhere')
      await waitFor(() => expect(said).toEqual(['Kiro Crew is waiting for your approval: Start a helper']))
    })

    // A session that opened empty gives its first turn's request no earlier row
    // to arm on, and one re-read can bring the user row and the request together.
    it('speaks an approval that lands with the first row of a session that opened empty', async () => {
      detail = { running: false, messages: [] }
      renderWindow()
      // Both first reads have answered: the rows (none) and the slot record (its title).
      await screen.findByText('No messages yet.', {}, PEER_ROW_WAIT)
      await screen.findByText('Build fix', {}, PEER_ROW_WAIT)
      const said = spokenBy(transcriptRegions()[0])
      detail = { running: true, messages: [{ role: 'user', content: 'ship it', ts: 't1' }, permissionRow('7')] }
      feed().emit('chat_message', { slot: 'k1' })
      await screen.findByText('ship it', {}, PEER_ROW_WAIT)
      await waitFor(() => expect(said).toEqual(['Kiro Crew is waiting for your approval: shell']))
    })

    // The two first reads are independent: the slot record (with the approval)
    // can land after the rows, and the window still opens without speaking.
    it('opens silently on an approval that was already pending', async () => {
      let releaseSlot = () => {}
      const pendingSlot = { ...slotRow, running: true, pending_approval_info: { origin: 'coordinator', request_id: 'spawn:1', request_instance: 'r1', tool: 'spawn' } }
      detail = { running: true, messages: [user] }
      const slotAnswer = new Promise(resolve => { releaseSlot = () => resolve([pendingSlot]) })
      mocks.crewPeerGet.mockImplementation((_id: string, path: string) => path === 'api/chat/slots?crew=all'
        ? slotAnswer
        : Promise.resolve(detail))
      renderWindow()
      await screen.findByText('hi', {}, PEER_ROW_WAIT)
      const [region] = transcriptRegions()
      const said = spokenBy(region)
      // The slot record lands inside `act`, notifications on microtasks, so
      // everything it causes is flushed before the absence is asserted.
      notifyManager.setScheduler(queueMicrotask)
      onTestFinished(() => notifyManager.setScheduler(defaultScheduler))
      await act(async () => {
        releaseSlot()
        await slotAnswer
      })
      await screen.findByTestId('crew-window-approval-elsewhere')
      expect(said).toEqual([])
      expect(region.textContent).toBe('')
    })

    // The rows can also land after the slot record, and the reply the window
    // opens on is still history.
    it('opens without speaking the reply it loads when the rows land last', async () => {
      let releaseRows = () => {}
      const rowsAnswer = new Promise(resolve => { releaseRows = () => resolve(detail) })
      mocks.crewPeerGet.mockImplementation((_id: string, path: string) => path === 'api/chat/slots?crew=all'
        ? Promise.resolve([slotRow])
        : path.endsWith('?limit=200') ? rowsAnswer : Promise.resolve(detail))
      renderWindow()
      // The header names the crew once the slot record has landed.
      await screen.findByText('On devbox', {}, PEER_ROW_WAIT)
      const [region] = transcriptRegions()
      const said = spokenBy(region)
      notifyManager.setScheduler(queueMicrotask)
      onTestFinished(() => notifyManager.setScheduler(defaultScheduler))
      await act(async () => {
        releaseRows()
        await rowsAnswer
      })
      await screen.findByText('hello', {}, PEER_ROW_WAIT)
      expect(said).toEqual([])
      expect(region.textContent).toBe('')
    })

    it('speaks the user\'s own message when the window sends it', async () => {
      renderWindow()
      const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
      await waitFor(() => expect(box).not.toBeDisabled())
      const [region] = transcriptRegions()
      fireEvent.change(box, { target: { value: 'check the logs' } })
      fireEvent.keyDown(box, { key: 'Enter' })
      await waitFor(() => expect(region.textContent).toBe('You: check the logs'))
    })

    // A send before the slot record lands keeps the reply on screen as history.
    it('speaks a send made before the slot record lands, never the reply already shown', async () => {
      let releaseSlot = () => {}
      const slotAnswer = new Promise(resolve => { releaseSlot = () => resolve([slotRow]) })
      mocks.crewPeerGet.mockImplementation((_id: string, path: string) => path === 'api/chat/slots?crew=all'
        ? slotAnswer
        : Promise.resolve(detail))
      renderWindow()
      await screen.findByText('hello', {}, PEER_ROW_WAIT)
      const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
      await waitFor(() => expect(box).not.toBeDisabled())
      const said = spokenBy(transcriptRegions()[0])
      fireEvent.change(box, { target: { value: 'check the logs' } })
      fireEvent.keyDown(box, { key: 'Enter' })
      await waitFor(() => expect(posted()).toContainEqual(['api/chat?ws=1', { message: 'check the logs', slot: 'k1' }]))
      notifyManager.setScheduler(queueMicrotask)
      onTestFinished(() => notifyManager.setScheduler(defaultScheduler))
      await act(async () => {
        releaseSlot()
        await slotAnswer
      })
      await waitFor(() => expect(said).toEqual(['You: check the logs']))
    })
  })

  // A frameless line stands on the notices' glass chip, never bare over the
  // transcript. Until the version read lands, the window is not connected.
  it('shows the offline line on the notices chip while the crew is not connected', async () => {
    mocks.instancesCapabilities.mockReturnValue(new Promise(() => {}))
    renderWindow()
    const line = await screen.findByText('devbox is not connected. Reconnect it to send.')
    const chip = line.closest('.liquid-glass')
    expect(chip).not.toBeNull()
    expect(screen.getByTestId('crew-window-notices')).toContainElement(chip as HTMLElement)
    expect(screen.getByRole('textbox')).toBeDisabled()
  })

  it('shows a failed effort-options read on the notices chip', async () => {
    mocks.crewPeerGet.mockImplementation((_id: string, path: string) => (
      path === 'api/chat/slots?crew=all' ? Promise.resolve([slotRow])
        : path.endsWith('/selection-capabilities') ? Promise.reject(new Error('peer unreachable'))
          : Promise.resolve(detail)))
    renderWindow()
    // Behind the version read, then one retry of the failed capability read.
    const line = await screen.findByText(/Could not verify this session's reasoning effort options/, {}, PEER_ROW_WAIT)
    const chip = line.closest('.liquid-glass')
    expect(chip).not.toBeNull()
    expect(screen.getByTestId('crew-window-notices')).toContainElement(chip as HTMLElement)
  })

  // A card notice draws its own frame, so it stands in the column on no glass of
  // its own; the frameless lines beside it keep the chip.
  it('keeps a card notice off the glass chip that holds the frameless lines', async () => {
    mocks.crewPeerPost.mockRejectedValue(new Error('peer refused'))
    renderWindow()
    await editAndResend('hi again')
    const line = await screen.findByText('Rewinding: sending replaces the conversation from this message on.')
    const card = (await screen.findByText(/refused that action/)).closest('[role="alert"]')
    const notices = screen.getByTestId('crew-window-notices')
    expect(card).not.toBeNull()
    expect(notices).toContainElement(card as HTMLElement)
    expect(card?.closest('.liquid-glass')).toBeNull()
    expect(notices).toContainElement(line.closest('.liquid-glass') as HTMLElement)
  })

  it('keeps Stop reachable while an approval is pending', async () => {
    slotRow = { ...slotRow, running: true, pending_approval_info: { origin: 'native', request_id: '7', request_mid: 'm-7', tool: 'shell' } }
    detail = { running: true, messages: [{ role: 'user', content: 'hi', ts: 't1' }, permissionRow('7')] }
    renderWindow()
    await screen.findByRole('button', { name: 'Approve' })
    fireEvent.click(screen.getByRole('button', { name: 'Stop generation' }))
    await waitFor(() => expect(posted()).toContainEqual(['api/chat/slots/k1/stop', {}]))
  })

  // The header must never leak the internal slot key. An untitled session shows
  // a localized label; once a title arrives it replaces the label. Reverting the
  // `|| key` fallback fails the first assertion (the raw key would show instead).
  it('shows a localized label, not the slot key, for an untitled session, and swaps in a title once it arrives', async () => {
    slotRow = { key: 'k1', title: '', running: false, interrupted: false }
    detail = { running: false, messages: [{ role: 'user', content: 'hi', ts: 't1' }] }
    renderWindow()
    // The header reads the untitled label, and the routing key never appears there.
    expect(await screen.findByText('Untitled session', {}, PEER_ROW_WAIT)).toBeTruthy()
    expect(screen.queryByText('k1')).toBeNull()
    // Once resolved, the "On devbox" subtitle names the crew under the label.
    expect(screen.getByText('On devbox')).toBeTruthy()
    // A title arriving on the live slot feed replaces the label; routing is unchanged.
    await waitFor(() => expect(FakeEventSource.all.length).toBeGreaterThan(0))
    const es = FakeEventSource.all[0]
    act(() => es.emit('slots', [{ ...slotRow, title: 'Named now' }]))
    expect(await screen.findByText('Named now')).toBeTruthy()
    expect(screen.queryByText('Untitled session')).toBeNull()
  })

  // When the slot/detail reads are gated off (version mismatch) they never
  // resolve, so there is no title to trust. The header falls back to the crew's
  // own name — never the raw key, and never a false "Untitled session" for what
  // may be a titled session we simply could not read, and never a blank header.
  it('falls back to the crew name, not the slot key, while a session title could not be read', async () => {
    slotRow = { key: 'k1', title: '', running: false, interrupted: false }
    detail = { running: false, messages: [] }
    mocks.instancesCapabilities.mockResolvedValue({ version_match: false, version: '0.8.0', local_version: '0.9.0' })
    renderWindow()
    // The version-mismatch notice confirms the gated (unresolved) state is active.
    await screen.findByText(/runs .* but this machine runs/, {}, PEER_ROW_WAIT)
    // The header title span shows the crew name, not the label and not the key.
    const titleEl = document.querySelector('span.font-semibold.min-w-0')
    expect(titleEl?.textContent).toBe('devbox')
    // The "On devbox" subtitle is dropped here: it would only repeat the title.
    expect(screen.queryByText('On devbox')).toBeNull()
    expect(screen.queryByText('Untitled session')).toBeNull()
    expect(screen.queryByText('k1')).toBeNull()
  })


  it('makes the covered local pane inert, so an unseen local approval is unreachable', async () => {
    const store = createTestStore({
      instances: { warm: { 'cd-1': { local_port: 1, token: 't' } } } as unknown as RootState['instances'],
    })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const pane = (open: boolean, late: boolean) => (
      <QueryClientProvider client={qc}><Provider store={store}><MemoryRouter><div>
        {open && <div data-crew-cover><CrewChatWindow target={{ instanceId: 'cd-1', key: 'k1' }} /></div>}
        <div data-testid="local-composer"><button>Allow once</button></div>
        {late && <div data-testid="late-sibling" />}
      </div></MemoryRouter></Provider></QueryClientProvider>
    )
    const { rerender } = render(pane(true, false))
    await screen.findByTestId('crew-chat-window')
    expect(screen.getByTestId('local-composer')).toHaveAttribute('inert')
    expect(document.activeElement).toBe(screen.getByTestId('crew-chat-window'))
    rerender(pane(true, true))
    await waitFor(() => expect(screen.getByTestId('late-sibling')).toHaveAttribute('inert'))
    rerender(pane(false, true))
    expect(screen.getByTestId('local-composer')).not.toHaveAttribute('inert')
    expect(screen.getByTestId('late-sibling')).not.toHaveAttribute('inert')
  })

  it('re-reads the version after a tunnel-down answer, so a reconnect unlocks the window', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      mocks.instancesCapabilities
        .mockResolvedValueOnce({ version_match: false, version: '', local_version: '0.9.0', unavailable: { version: 'capability_peer_not_connected' } })
        .mockResolvedValue({ version_match: true, version: '0.9.0', local_version: '0.9.0' })
      renderWindow()
      // The tunnel-down answer reads as an unknown version; its notice is the first frame that answer renders.
      await screen.findByText(/This crew has not reported its .* version\. This machine runs 0\.9\.0\. Code: capability_peer_not_connected\./, {}, PEER_ROW_WAIT)
      await waitFor(() => expect(mocks.instancesCapabilities).toHaveBeenCalledTimes(1))
      expect(mocks.crewPeerGet).not.toHaveBeenCalled()
      await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
      await waitFor(() => expect(mocks.crewPeerGet).toHaveBeenCalled())
      expect(await screen.findByText('hello')).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('saves an unsent draft to session storage, so it survives a reload', async () => {
    renderWindow()
    const box = await screen.findByRole('textbox')
    fireEvent.change(box, { target: { value: 'half a thought' } })
    await waitFor(() => expect(sessionStorage.getItem('kirocrew.crewDrafts') ?? '').toContain('half a thought'))
  })

  // The peer's send reports no delivery receipt, so the prompt stash (which
  // keeps a restored draft until delivery is confirmed) is off here: Ctrl+S
  // leaves the draft in the composer and writes no stash entry.
  it('does not offer the prompt stash, whose restored drafts it could not consume', async () => {
    renderWindow()
    const box = await screen.findByRole('textbox')
    fireEvent.change(box, { target: { value: 'not for the stash' } })
    fireEvent.keyDown(box, { key: 's', ctrlKey: true })
    expect(box).toHaveValue('not for the stash')
    const stashKeys = Array.from({ length: localStorage.length }, (_, i) => localStorage.key(i) ?? '')
      .filter(key => key.startsWith('mc-prompt-stash'))
    expect(stashKeys).toEqual([])
    expect(screen.queryByTestId('prompt-stash-status-line')).toBeNull()
  })

  it('offers no card for an approval it cannot tie to one peer row', async () => {
    // A bare id can decide the wrong request (ids are per connection and get
    // reused), so a coordinator approval with no row id gets no buttons here.
    slotRow = { ...slotRow, running: true, pending_approval_info: { origin: 'coordinator', request_id: 'spawn:1', tool: 'spawn' } }
    renderWindow()
    await screen.findByTestId('crew-window-approval-elsewhere')
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull()
  })

  it('shows the peer turn still running after a reload, not "Turn interrupted"', async () => {
    slotRow = { ...slotRow, running: true }
    detail = { running: true, messages: [{ role: 'user', content: 'long job', ts: 't1' }] }
    // A reload re-reads the open window from sessionStorage.
    reloadCrewWindowForTest()
    renderWindow()
    expect(await screen.findByRole('status', { name: 'Thinking…' })).toBeInTheDocument()
    expect(screen.queryByText('Turn interrupted')).toBeNull()
  })

  it('continues an interrupted turn on the PEER from the composer\'s Resume, and shows the peer\'s answer', async () => {
    slotRow = { ...slotRow, interrupted: true }
    detail = { running: false, messages: [{ role: 'user', content: 'go', ts: 't1' }] }
    renderWindow()
    fireEvent.click(await screen.findByTestId('composer-continue', {}, PEER_ROW_WAIT))
    detail = { running: false, messages: [{ role: 'user', content: 'go', ts: 't1' }, { role: 'assistant', content: 'peer answer', ts: 't2' }] }
    slotRow = { ...slotRow, interrupted: false }
    await waitFor(() => expect(posted()).toContainEqual(['api/chat/slots/k1/continue', undefined]))
    expect(await screen.findByText('peer answer')).toBeTruthy()
    expect(mocks.continueSlot).not.toHaveBeenCalled()
  })

  it('offers no Resume on a turn the peer does not call interrupted', async () => {
    renderWindow()
    await screen.findByText('hello', {}, PEER_ROW_WAIT)
    expect(screen.queryByTestId('composer-continue')).toBeNull()
  })

  it('shows a refused Resume on the window and offers it again', async () => {
    slotRow = { ...slotRow, interrupted: true }
    mocks.crewPeerPost.mockRejectedValue(new Error('peer refused'))
    renderWindow()
    fireEvent.click(await screen.findByTestId('composer-continue', {}, PEER_ROW_WAIT))
    expect(await screen.findByText('devbox refused that action. Try again, or open the crew\'s own dashboard.')).toBeTruthy()
    expect(screen.getByTestId('composer-continue')).not.toBeDisabled()
    expect(mocks.continueSlot).not.toHaveBeenCalled()
  })

  it('offers no Resume while a refused rewind is held, so Send retries the rewind first', async () => {
    slotRow = { ...slotRow, interrupted: true }
    mocks.crewPeerPost.mockRejectedValue(new Error('peer refused'))
    renderWindow()
    await screen.findByTestId('composer-continue', {}, PEER_ROW_WAIT)
    await editAndResend('hi again')
    expect(await screen.findByText('Rewinding: sending replaces the conversation from this message on.')).toBeTruthy()
    // An emptied edit is still a held rewind: Resume would continue past it.
    fireEvent.change(screen.getByRole('textbox', { name: 'Message the agent on devbox…' }), { target: { value: '' } })
    expect(screen.queryByTestId('composer-continue')).toBeNull()
  })

  it('steers the PEER\'s running turn with text typed mid-turn', async () => {
    slotRow = { ...slotRow, running: true }
    renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    await screen.findByRole('button', { name: 'Stop generation' }, PEER_ROW_WAIT)
    fireEvent.change(box, { target: { value: 'use the other file' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(posted()).toContainEqual(['api/chat?ws=1', { message: 'use the other file', slot: 'k1', steer: true }]))
    expect(box).toHaveValue('')
  })

  // A dictation that auto-submits mid-turn must pick steer the way Enter does;
  // a bare send() would only queue it behind the running turn.
  it('steers the PEER\'s running turn when dictation auto-submits', async () => {
    slotRow = { ...slotRow, running: true }
    renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    await screen.findByRole('button', { name: 'Stop generation' }, PEER_ROW_WAIT)
    fireEvent.change(box, { target: { value: 'say it out loud' } })
    expect(voiceHooks.onEndpoint).toBeTypeOf('function')
    await act(async () => { voiceHooks.onEndpoint?.() })
    await waitFor(() => expect(posted()).toContainEqual(['api/chat?ws=1', { message: 'say it out loud', slot: 'k1', steer: true }]))
  })

  // A send ends live streaming dictation before the box is cleared; without
  // it the next partial rebuilds the sent text in the empty composer.
  it('ends live dictation when the window sends', async () => {
    renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    await waitFor(() => expect(box).not.toBeDisabled())
    voiceSeam.disarmForSend.mockClear()
    fireEvent.change(box, { target: { value: 'spoken words' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(posted()).toContainEqual(['api/chat?ws=1', { message: 'spoken words', slot: 'k1' }]))
    expect(voiceSeam.disarmForSend).toHaveBeenCalledTimes(1)
  })

  it('queues a mid-turn message on the PEER with the other-action chord', async () => {
    slotRow = { ...slotRow, running: true }
    renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    await screen.findByRole('button', { name: 'Stop generation' }, PEER_ROW_WAIT)
    fireEvent.change(box, { target: { value: 'after this' } })
    fireEvent.keyDown(box, { key: 'Enter', ctrlKey: true })
    // No steer flag: the peer queues a send that lands mid-turn.
    await waitFor(() => expect(posted()).toContainEqual(['api/chat?ws=1', { message: 'after this', slot: 'k1' }]))
  })

  it('shows a message the PEER queued behind its running turn as a queued card', async () => {
    slotRow = { ...slotRow, running: true }
    renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    await screen.findByRole('button', { name: 'Stop generation' }, PEER_ROW_WAIT)
    expect(screen.queryByTestId('queue-card')).toBeNull()
    // The peer accepts the send and holds it in the slot's queue; the
    // re-read after the send returns that entry.
    mocks.crewPeerPost.mockImplementation(async () => {
      detail = { ...detail, queue: [{ id: 'q-1', content: 'after this' }] }
      return { ok: true, queued: true, queue_id: 'q-1' }
    })
    fireEvent.change(box, { target: { value: 'after this' } })
    fireEvent.keyDown(box, { key: 'Enter', ctrlKey: true })
    const card = await screen.findByTestId('queue-card', {}, PEER_ROW_WAIT)
    expect(card).toHaveTextContent('after this')
    // Read-only: a cancel or edit here would act on no peer route.
    expect(screen.queryByRole('button', { name: /cancel/i })).toBeNull()
    // The drain lands the row in the transcript and the card retires.
    detail = { ...detail, queue: [], messages: [...(detail.messages as object[]), { role: 'user', content: 'after this', ts: 't3' }] }
    FakeEventSource.all[FakeEventSource.all.length - 1].emit('chat_message', { slot: 'k1' })
    await waitFor(() => expect(screen.queryByTestId('queue-card')).toBeNull(), PEER_ROW_WAIT)
  })

  it('shows a final reply that lands while an earlier re-read is still in flight (#25803)', async () => {
    renderWindow()
    await screen.findByText('hello', {}, PEER_ROW_WAIT)
    // A slow tunnel: the next detail read answers with the transcript AS OF
    // ITS START, and only when released.
    let release: (() => void) | null = null
    mocks.crewPeerGet.mockImplementation((_id: string, path: string) => {
      if (path === 'api/chat/slots?crew=all') return Promise.resolve([{ key: 'other' }, slotRow])
      const snapshot = detail
      if (release) return Promise.resolve(snapshot)
      return new Promise(resolve => { release = () => resolve(snapshot) })
    })
    const es = FakeEventSource.all[FakeEventSource.all.length - 1]
    // The window throttles its re-read; the clock is stepped past that
    // throttle, so no step waits on wall time.
    vi.useFakeTimers()
    try {
      // A tool row finishes: its re-read starts and is held on the tunnel.
      es.emit('chat_message', { slot: 'k1' })
      await act(() => vi.advanceTimersByTimeAsync(1000))
      expect(release).not.toBeNull()
      // The final reply lands on the peer while that read is still in flight,
      // and its own re-read fires before the first one answers.
      detail = { ...detail, messages: [...(detail.messages as object[]), { role: 'assistant', content: 'final reply', ts: 't3' }] }
      es.emit('chat_message', { slot: 'k1' })
      await act(() => vi.advanceTimersByTimeAsync(1000))
    } finally {
      vi.useRealTimers()
    }
    release!()
    expect(await screen.findByText('final reply', {}, PEER_ROW_WAIT)).toBeTruthy()
  })

  it('follows many frames during one held re-read with a single extra read', async () => {
    renderWindow()
    await screen.findByText('hello', {}, PEER_ROW_WAIT)
    const detailPath = 'api/chat/slots/k1?limit=200'
    let release: (() => void) | null = null
    mocks.crewPeerGet.mockImplementation((_id: string, path: string) => {
      if (path === 'api/chat/slots?crew=all') return Promise.resolve([{ key: 'other' }, slotRow])
      if (release) return Promise.resolve(detail)
      return new Promise(resolve => { release = () => resolve(detail) })
    })
    mocks.crewPeerGet.mockClear()
    const detailReads = () => mocks.crewPeerGet.mock.calls.filter(c => c[1] === detailPath).length
    const es = FakeEventSource.all[FakeEventSource.all.length - 1]
    vi.useFakeTimers()
    try {
      es.emit('chat_message', { slot: 'k1' })
      await act(() => vi.advanceTimersByTimeAsync(1000))
      expect(detailReads()).toBe(1)
      // Several frames land while that read is held, each past the throttle.
      for (let i = 0; i < 4; i++) {
        es.emit('chat_message', { slot: 'k1' })
        await act(() => vi.advanceTimersByTimeAsync(1000))
      }
      expect(detailReads()).toBe(1)
      await act(async () => { release!(); await vi.advanceTimersByTimeAsync(1000) })
      expect(detailReads()).toBe(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('puts a refused steer back into the composer', async () => {
    slotRow = { ...slotRow, running: true }
    mocks.crewPeerPost.mockRejectedValue(new Error('peer refused'))
    renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    await screen.findByRole('button', { name: 'Stop generation' }, PEER_ROW_WAIT)
    fireEvent.change(box, { target: { value: 'steer me' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(box).toHaveValue('steer me'))
  })

  // `stt.dictation_note` is this machine's setting, as the dictation is; the
  // note rides the text the peer receives. The Voice atom's own marking is
  // pinned in useComposerVoiceDictationNote.test; `markDictated` stands in.
  it('ends a dictated message with the dictation note, and hands a refused one back without it', async () => {
    _resetDictationProvenance()
    globalQueryClient.setQueryData(['sttConfig'], { enabled: true, dictation_note: true })
    try {
      mocks.crewPeerPost.mockRejectedValueOnce(new Error('peer refused'))
      renderWindow()
      const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
      await waitFor(() => expect(box).not.toBeDisabled())
      fireEvent.change(box, { target: { value: 'book the room' } })
      markDictated(crewWindowSlot('cd-1', 'k1'))
      fireEvent.keyDown(box, { key: 'Enter' })
      await waitFor(() => expect(posted()).toContainEqual(['api/chat?ws=1', { message: `book the room\n\n${DICTATION_NOTE}`, slot: 'k1' }]))
      await waitFor(() => expect(box).toHaveValue('book the room'))
      fireEvent.keyDown(box, { key: 'Enter' })
      await waitFor(() => expect(posted().filter(p => p[0] === 'api/chat?ws=1')).toHaveLength(2))
      expect(posted().filter(p => p[0] === 'api/chat?ws=1')[1]).toEqual(['api/chat?ws=1', { message: `book the room\n\n${DICTATION_NOTE}`, slot: 'k1' }])
      // The next message, typed by hand, carries nothing.
      fireEvent.change(box, { target: { value: 'typed after' } })
      fireEvent.keyDown(box, { key: 'Enter' })
      await waitFor(() => expect(posted()).toContainEqual(['api/chat?ws=1', { message: 'typed after', slot: 'k1' }]))
    } finally {
      globalQueryClient.removeQueries({ queryKey: ['sttConfig'] })
      _resetDictationProvenance()
    }
  })

  it('emptying the composer forgets the dictation, so a fresh typed message gets no note', async () => {
    _resetDictationProvenance()
    globalQueryClient.setQueryData(['sttConfig'], { enabled: true, dictation_note: true })
    try {
      renderWindow()
      const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
      await waitFor(() => expect(box).not.toBeDisabled())
      markDictated(crewWindowSlot('cd-1', 'k1'))
      fireEvent.change(box, { target: { value: 'spoken then deleted' } })
      fireEvent.change(box, { target: { value: '' } })
      expect(isDictated(crewWindowSlot('cd-1', 'k1'))).toBe(false)

      fireEvent.change(box, { target: { value: 'typed instead' } })
      fireEvent.keyDown(box, { key: 'Enter' })
      await waitFor(() => expect(posted()).toContainEqual(['api/chat?ws=1', { message: 'typed instead', slot: 'k1' }]))
    } finally {
      globalQueryClient.removeQueries({ queryKey: ['sttConfig'] })
      _resetDictationProvenance()
    }
  })

  it('shows the peer\'s stop in flight and its compaction, not a live Stop', async () => {
    slotRow = { ...slotRow, running: true, stopping: true }
    renderWindow()
    expect(await screen.findByRole('button', { name: 'Stopping' }, PEER_ROW_WAIT)).toBeTruthy()
    // The footer owns the Stopping line; the dock above the composer draws no second one.
    expect(screen.getAllByText('Stopping…')).toHaveLength(1)
    const es = FakeEventSource.all[0]
    act(() => es.emit('slots', [{ ...slotRow, running: false, stopping: false, compacting: true }]))
    expect(await screen.findByTestId('compacting-indicator')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Stop generation' })).toBeNull()
  })

  it('draws the peer\'s cooperative stop as the footer\'s red line, once', async () => {
    slotRow = { ...slotRow, running: true, stopping: true, stop_state: 'soft_pending' }
    detail = { ...detail, running: true }
    renderWindow()
    const footer = await screen.findByTestId('chat-footer', {}, PEER_ROW_WAIT)
    expect(within(footer).getByText('Stopping…').className).toContain('text-danger')
    expect(screen.getAllByText('Stopping…')).toHaveLength(1)
  })

  it('draws the peer\'s force stop as the footer\'s killing line', async () => {
    slotRow = { ...slotRow, running: true, stopping: true, stop_state: 'killing' }
    detail = { ...detail, running: true }
    renderWindow()
    const footer = await screen.findByTestId('chat-footer', {}, PEER_ROW_WAIT)
    expect(within(footer).getByText('Force stopping…').className).toContain('text-danger')
    expect(screen.queryByText('Stopping…')).toBeNull()
  })

  it('draws the running peer\'s compaction as the footer\'s one Compacting line', async () => {
    slotRow = { ...slotRow, running: true, stopping: false, compacting: true }
    detail = { ...detail, running: true }
    renderWindow()
    const footer = await screen.findByTestId('chat-footer', {}, PEER_ROW_WAIT)
    expect(within(footer).getByText('Compacting…')).toBeTruthy()
    expect(screen.getAllByText('Compacting…')).toHaveLength(1)
    expect(screen.queryByTestId('compacting-indicator')).toBeNull()
  })

  it('shows the peer\'s context reading, with no auto-compact control of this machine', async () => {
    slotRow = { ...slotRow, project: '/srv/peer/work/api' }
    detail = { ...detail, context_pct: 42, context_used_tokens: 84000, context_window_tokens: 200000 }
    renderWindow()
    const meter = await screen.findByRole('button', { name: 'Context usage' }, PEER_ROW_WAIT)
    fireEvent.click(meter)
    expect(await screen.findByText('84K')).toBeTruthy()
    expect(screen.queryByRole('slider')).toBeNull()
    // The threshold read would ask THIS machine about a session it does not have.
    expect((mocks as Record<string, { mock?: { calls: unknown[] } }>).chatSlotAutocompact?.mock?.calls ?? []).toHaveLength(0)
    // Nor would the cache hit rate's crew-log read, which only the peer holds.
    expect((mocks as Record<string, { mock?: { calls: unknown[] } }>).sessionCrewLogProjections?.mock?.calls ?? []).toHaveLength(0)
  })

  it('names the PEER\'s folder as a label, with no picker and nothing rooted here', async () => {
    slotRow = { ...slotRow, project: '/srv/peer/work/api' }
    renderWindow()
    const chip = await screen.findByTestId('composer-project-readonly', {}, PEER_ROW_WAIT)
    expect(chip).toHaveTextContent('api')
    expect(chip.closest('button')).toBeNull()
    expect(chip.getAttribute('title')).toContain('/srv/peer/work/api')
    // `./` completion would list THIS machine's files under the peer's path:
    // its menu opens on the keystroke itself, so none may open here.
    const box = screen.getByRole('textbox', { name: 'Message the agent on devbox…' })
    fireEvent.change(box, { target: { value: './' } })
    expect(box).toHaveValue('./')
    expect(screen.queryByRole('listbox')).toBeNull()
  })

  it('says the crew could not be reached, not that it refused, and offers its own dashboard', async () => {
    slotRow = { ...slotRow, running: true }
    const { ApiError } = await vi.importActual<typeof import('../api/client')>('../api/client')
    mocks.crewPeerPost.mockRejectedValue(new ApiError(502, 'peer did not answer (TimeoutError)', JSON.stringify({ error: 'peer did not answer (TimeoutError)', code: 'proxy_peer_unreachable' })))
    const store = createTestStore({
      instances: { warm: { 'cd-1': { local_port: 1, token: 't' } }, activeId: null, mru: [], unread: {} } as unknown as RootState['instances'],
    })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    render(<QueryClientProvider client={qc}><Provider store={store}><MemoryRouter><Host /></MemoryRouter></Provider></QueryClientProvider>)
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    await screen.findByRole('button', { name: 'Stop generation' }, PEER_ROW_WAIT)
    fireEvent.change(box, { target: { value: 'steer me' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    const notice = await screen.findByTestId('crew-window-unreachable')
    expect(notice).toHaveTextContent("Couldn't reach devbox. Try again once it is back online.")
    expect(notice).not.toHaveTextContent(/refused|TimeoutError/)
    expect(screen.queryByText(/refused that action/)).toBeNull()
    // The text is back in the box, as for any failed send.
    expect(box).toHaveValue('steer me')
    fireEvent.click(within(notice).getByRole('button', { name: "Open devbox's dashboard" }))
    expect(store.getState().instances.activeId).toBe('cd-1')
  })

  it('keeps the refused notice for a crew that answered no', async () => {
    const { ApiError } = await vi.importActual<typeof import('../api/client')>('../api/client')
    mocks.crewPeerPost.mockRejectedValue(new ApiError(409, 'slot is running', JSON.stringify({ error: 'slot is running' })))
    renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    fireEvent.change(box, { target: { value: 'next' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(await screen.findByText(/refused that action/)).toBeTruthy()
    expect(screen.queryByTestId('crew-window-unreachable')).toBeNull()
  })

  it('sends the pressed reply id with Regenerate', async () => {
    detail = { running: false, messages: [
      { role: 'user', content: 'hi', ts: 't1' },
      { role: 'assistant', content: 'hello', ts: 't2', meta: { mid: 'm-a' } },
    ] }
    renderWindow()
    fireEvent.click(await screen.findByRole('button', { name: 'Regenerate response' }, PEER_ROW_WAIT))
    await waitFor(() => expect(posted()).toContainEqual(['api/chat/slots/k1/regenerate', { mid: 'm-a', variant_idx: 0 }]))
  })

  it('shows a moved-reply refusal in the words of the page, not of the peer', async () => {
    const { toApiError } = await import('../api/apiError')
    const refusal = JSON.stringify({ error: 'server wording', code: 'reply_moved' })
    mocks.crewPeerPost.mockRejectedValueOnce(await toApiError(new Response(refusal, { status: 409 })))
    renderWindow()
    fireEvent.click(await screen.findByRole('button', { name: 'Regenerate response' }, PEER_ROW_WAIT))
    const notice = await screen.findByText(/server wording|disagree about which reply is the newest/)
    expect(notice.textContent).not.toContain('server wording')
  })

  it('regenerates on the PEER without a body when the row has no id', async () => {
    renderWindow()
    fireEvent.click(await screen.findByRole('button', { name: 'Regenerate response' }, PEER_ROW_WAIT))
    await waitFor(() => expect(posted()).toContainEqual(['api/chat/slots/k1/regenerate', undefined]))
    expect(mocks.regenerateSlot).not.toHaveBeenCalled()
  })

  it('rewinds on the PEER with the edited text', async () => {
    renderWindow()
    await editAndResend('hi again')
    await waitFor(() => expect(posted()).toContainEqual(['api/chat/slots/k1/rewind', { ts: 't1', content: 'hi again' }]))
    expect(mocks.rewind).not.toHaveBeenCalled()
  })

  it('sends the row id with a rewind, and again when a refused one is retried', async () => {
    detail = { running: false, messages: [
      { role: 'user', content: 'first', ts: 't1', meta: { mid: 'm1' } }, { role: 'assistant', content: 'a1', ts: 't2' },
    ] }
    renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    mocks.crewPeerPost.mockRejectedValueOnce(new Error('peer refused'))
    await editAndResend('first edit')
    await waitFor(() => expect(box).toHaveValue('first edit'))
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(posted().filter(c => c[0] === 'api/chat/slots/k1/rewind')).toHaveLength(2))
    for (const call of posted().filter(c => c[0] === 'api/chat/slots/k1/rewind')) {
      expect(call[1]).toEqual({ ts: 't1', content: 'first edit', at_message_id: 'm1' })
    }
  })

  it('sends to the PEER slot and stops the PEER turn', async () => {
    renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    fireEvent.change(box, { target: { value: 'next' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(posted()).toContainEqual(['api/chat?ws=1', { message: 'next', slot: 'k1' }]))
    const es = FakeEventSource.all[0]
    act(() => es.emit('slots', [{ ...slotRow, running: true }]))
    fireEvent.click(await screen.findByRole('button', { name: 'Stop generation' }))
    await waitFor(() => expect(posted()).toContainEqual(['api/chat/slots/k1/stop', {}]))
  })

  it('keeps text typed while a send is still in flight', async () => {
    let finish: (v: unknown) => void = () => {}
    mocks.crewPeerPost.mockReturnValue(new Promise(r => { finish = r }))
    renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    fireEvent.change(box, { target: { value: 'first' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(box).toHaveValue('')
    fireEvent.change(box, { target: { value: 'second, not sent yet' } })
    await act(async () => { finish({ ok: true }) })
    expect(box).toHaveValue('second, not sent yet')
  })

  it('restores a failed send into an empty composer', async () => {
    mocks.crewPeerPost.mockRejectedValue(new Error('peer refused'))
    renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    fireEvent.change(box, { target: { value: 'try this' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(box).toHaveValue('try this'))
  })

  it('says so when the peer feed is lost, and retries on demand', async () => {
    renderWindow()
    await screen.findByText('hello')
    const es = FakeEventSource.all[0]
    act(() => { es.readyState = 2; es.onerror?.() })
    expect(await screen.findByText('Lost live updates from devbox.')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(FakeEventSource.all).toHaveLength(2))
    expect(es.close).toHaveBeenCalled()
  })

  it('retries a second refused rewind from ITS row, not an earlier refused one', async () => {
    detail = { running: false, messages: [
      { role: 'user', content: 'first', ts: 't1' }, { role: 'assistant', content: 'a1', ts: 't2' },
      { role: 'user', content: 'second', ts: 't3' }, { role: 'assistant', content: 'a2', ts: 't4' },
    ] }
    renderWindow()
    const edit = (row: number, text: string) => editAndResend(text, row)
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    mocks.crewPeerPost.mockRejectedValueOnce(new Error('peer refused'))
    await edit(0, 'first edit')
    await waitFor(() => expect(box).toHaveValue('first edit'))
    mocks.crewPeerPost.mockRejectedValueOnce(new Error('peer refused'))
    await edit(1, 'second edit')
    await waitFor(() => expect(box).toHaveValue('second edit'))
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(posted().filter(c => c[0] === 'api/chat/slots/k1/rewind')).toHaveLength(3))
    expect(posted().filter(c => c[0] === 'api/chat/slots/k1/rewind').pop()).toEqual(['api/chat/slots/k1/rewind', { ts: 't3', content: 'second edit' }])
  })

  it('holds a rewind edit while the peer turn runs, and sends it once idle', async () => {
    renderWindow()
    mocks.crewPeerPost.mockRejectedValueOnce(new Error('peer refused'))
    await editAndResend('hi again')
    const box = screen.getByRole('textbox', { name: 'Message the agent on devbox…' })
    await waitFor(() => expect(box).toHaveValue('hi again'))
    const es = FakeEventSource.all[0]
    act(() => es.emit('slots', [{ ...slotRow, running: true }]))
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(posted().filter(c => c[0] === 'api/chat/slots/k1/rewind')).toHaveLength(1)
    act(() => es.emit('slots', [{ ...slotRow, running: false }]))
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(posted().filter(c => c[0] === 'api/chat/slots/k1/rewind')).toHaveLength(2))
  })

  it('sends no edit submitted while another action is in flight, and keeps it in the editor', async () => {
    renderWindow()
    await openEdit()
    mocks.crewPeerPost.mockReturnValueOnce(new Promise(() => {}))
    const box = screen.getByRole('textbox', { name: 'Message the agent on devbox…' })
    fireEvent.change(box, { target: { value: 'next' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(posted()).toContainEqual(['api/chat?ws=1', { message: 'next', slot: 'k1' }]))
    const editor = screen.getByRole('textbox', { name: 'Edit message' })
    fireEvent.change(editor, { target: { value: 'too soon' } })
    fireEvent.keyDown(editor, { key: 'Enter' })
    expect(posted().some(c => c[0] === 'api/chat/slots/k1/rewind')).toBe(false)
    expect(screen.queryByText(/Rewinding/)).toBeNull()
    // The editor stays open with the edit, so nothing typed is lost.
    expect(screen.getByRole('textbox', { name: 'Edit message' })).toHaveValue('too soon')
  })

  it('keeps a rewind refused after the window closed in the saved draft', async () => {
    let refuse: (e: Error) => void = () => {}
    mocks.crewPeerPost.mockReturnValueOnce(new Promise((_r, rej) => { refuse = rej }))
    const view = renderWindow()
    await editAndResend('hi again')
    await waitFor(() => expect(posted()).toContainEqual(['api/chat/slots/k1/rewind', { ts: 't1', content: 'hi again' }]))
    view.unmount()
    await act(async () => { refuse(new Error('peer refused')) })
    renderWindow()
    expect(await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })).toHaveValue('hi again')
  })

  it('keeps the rewind target after a failed rewind, so Send retries the rewind', async () => {
    renderWindow()
    mocks.crewPeerPost.mockRejectedValueOnce(new Error('peer refused'))
    await editAndResend('hi again')
    await waitFor(() => expect(screen.getByRole('textbox', { name: 'Message the agent on devbox…' })).toHaveValue('hi again'))
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(posted().filter(p => p[0] === 'api/chat/slots/k1/rewind')).toHaveLength(2))
    expect(posted().some(p => p[0] === 'api/chat?ws=1')).toBe(false)
  })

  it('shows the approval, not a second running label, while one is pending', async () => {
    slotRow = { ...slotRow, running: true, pending_approval_info: { origin: 'native', request_id: '7', request_mid: 'm-7', tool: 'shell' } }
    detail = { running: true, messages: [{ role: 'user', content: 'hi', ts: 't1' }, permissionRow('7')] }
    renderWindow()
    await screen.findByRole('button', { name: 'Approve' })
    expect(screen.queryByRole('status', { name: 'Thinking…' })).toBeNull()
  })

  it('offers no rewind on a message whose paste the hub redacted', async () => {
    detail = { running: false, messages: [{ role: 'user', content: 'see ⌜🗒 Pasted 1 line⌟', ts: 't1', meta: { pastes: [{ id: 1, text: 'key [REDACTED:aws-access-key]', lines: 1 }] } }, { role: 'assistant', content: 'ok', ts: 't2' }] }
    renderWindow()
    await screen.findByText('ok', {}, PEER_ROW_WAIT)
    expect(await editOffered()).toBe(false)
  })

  it('offers no rewind on a message the hub redacted', async () => {
    detail = { running: false, messages: [{ role: 'user', content: 'key [REDACTED:aws-access-key]', ts: 't1' }, { role: 'assistant', content: 'ok', ts: 't2' }] }
    renderWindow()
    await screen.findByText('ok')
    expect(await editOffered()).toBe(false)
  })

  // A decision card's answer is the gateway's words; a peer too old to mark one still offers Edit.
  it.each([
    ['offers no rewind on a decision card answer', { decisionCardId: 'card-1' }, false],
    ['offers rewind on the same row from a peer that does not mark card answers', {}, true],
  ])('%s', async (_name, meta, offered) => {
    detail = { running: false, messages: [{ role: 'user', content: '[Decision card: Ship it?] Yes', ts: 't1', meta }, { role: 'assistant', content: 'ok', ts: 't2' }] }
    renderWindow()
    await screen.findByText('ok', {}, PEER_ROW_WAIT)
    expect(await editOffered()).toBe(offered)
  })

  it('reads and drives nothing on a peer a release apart', async () => {
    mocks.instancesCapabilities.mockResolvedValue({ version_match: false, version: '0.6.0', local_version: '0.9.0' })
    renderWindow()
    expect(await screen.findByText(/0\.6\.0/)).toBeTruthy()
    expect(mocks.crewPeerGet).not.toHaveBeenCalled()
    expect(FakeEventSource.all).toHaveLength(0)
    expect(screen.getByRole('textbox', { name: 'Message the agent on devbox…' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled()
  })

  it.each([
    [{ version: '0.8.0', behind: true }, "This crew runs Kiro Crew 0.8.0, older than this machine's 0.9.0. Update the crew to match."],
    [{ version: '0.10.0', ahead: true }, "This crew runs Kiro Crew 0.10.0, newer than this machine's 0.9.0. Update this machine to match."],
  ])('names the older side of a version mismatch (%o)', async (caps, text) => {
    mocks.instancesCapabilities.mockResolvedValue({ version_match: false, local_version: '0.9.0', ...caps })
    renderWindow()
    expect(await screen.findByText(text, {}, PEER_ROW_WAIT)).toBeTruthy()
  })

  it('shows the Behind badge in the header for a compatible crew on an older build', async () => {
    mocks.instancesCapabilities.mockResolvedValue({ version_match: true, behind: true, version: '0.9.0', local_version: '0.9.1' })
    renderWindow()
    expect(await screen.findByText('Behind: remote 0.9.0, local 0.9.1')).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Update devbox in Remote Crew' }).getAttribute('href')).toBe('/settings/instances')
  })

  it('shows no Behind badge when the crew runs the same build', async () => {
    mocks.instancesCapabilities.mockResolvedValue({ version_match: true, behind: false, version: '0.9.0', local_version: '0.9.0' })
    renderWindow()
    await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    expect(screen.queryByTestId('remote-behind-badge')).toBeNull()
  })

  it('keeps an unsent draft across switching to another crew session and back', async () => {
    const view = renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    fireEvent.change(box, { target: { value: 'half written' } })
    view.unmount()
    renderWindow()
    expect(await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })).toHaveValue('half written')
  })

  it('merges a failed send back beside text typed meanwhile', async () => {
    let fail: (e: unknown) => void = () => {}
    mocks.crewPeerPost.mockReturnValue(new Promise((_r, rej) => { fail = rej }))
    renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    fireEvent.change(box, { target: { value: 'first' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    fireEvent.change(box, { target: { value: 'second' } })
    await act(async () => { fail(new Error('peer refused')) })
    await waitFor(() => expect((box as HTMLTextAreaElement).value).toContain('first'))
    expect((box as HTMLTextAreaElement).value).toContain('second')
  })

  it('keeps a failed send even when the window closed while it was in flight', async () => {
    let fail: (e: unknown) => void = () => {}
    mocks.crewPeerPost.mockReturnValue(new Promise((_r, rej) => { fail = rej }))
    const view = renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    fireEvent.change(box, { target: { value: 'do not lose me' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(mocks.crewPeerPost).toHaveBeenCalled())
    view.unmount()
    await act(async () => { fail(new Error('peer refused')) })
    renderWindow()
    expect(await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })).toHaveValue('do not lose me')
  })

  it('shows a failed send recovered after the window was reopened', async () => {
    let fail: (e: unknown) => void = () => {}
    mocks.crewPeerPost.mockReturnValue(new Promise((_r, rej) => { fail = rej }))
    const first = renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    fireEvent.change(box, { target: { value: 'late failure' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(mocks.crewPeerPost).toHaveBeenCalled())
    first.unmount()
    renderWindow()
    const reopened = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    expect(reopened).toHaveValue('')
    await act(async () => { fail(new Error('peer refused')) })
    await waitFor(() => expect(reopened).toHaveValue('late failure'))
  })

  it('keeps the unsent draft through a rewind that is cancelled or sent', async () => {
    renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    fireEvent.change(box, { target: { value: 'my own draft' } })
    await openEdit()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(box).toHaveValue('my own draft')
    await editAndResend('hi again')
    await waitFor(() => expect(posted().some(p => p[0] === 'api/chat/slots/k1/rewind')).toBe(true))
    expect(box).toHaveValue('my own draft')
  })

  it('restores the ordinary draft on Cancel after a rejected rewind', async () => {
    renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    fireEvent.change(box, { target: { value: 'my own draft' } })
    mocks.crewPeerPost.mockRejectedValueOnce(new Error('peer refused'))
    await editAndResend('hi again')
    await waitFor(() => expect(box).toHaveValue('hi again'))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(box).toHaveValue('my own draft')
  })

  it('keeps the persisted draft when the window closes mid-rewind', async () => {
    const view = renderWindow()
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    fireEvent.change(box, { target: { value: 'my own draft' } })
    mocks.crewPeerPost.mockRejectedValueOnce(new Error('peer refused'))
    await editAndResend('hi again')
    await waitFor(() => expect(box).toHaveValue('hi again'))
    view.unmount()
    renderWindow()
    expect(await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })).toHaveValue('my own draft')
  })

  it('stays usable for a connected crew whose pane was evicted from the warm set', async () => {
    mocks.listInstances.mockResolvedValue({ instances: [{ id: 'cd-1', name: 'devbox', status: { state: 'connected' } }] })
    const store = createTestStore({ instances: { warm: {} } as unknown as RootState['instances'] })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    render(<QueryClientProvider client={qc}><Provider store={store}><MemoryRouter><Host /></MemoryRouter></Provider></QueryClientProvider>)
    const box = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    await waitFor(() => expect(box).not.toBeDisabled())
  })

  it('offers no new rewind while one is still in flight', async () => {
    mocks.crewPeerPost.mockReturnValue(new Promise(() => {}))
    renderWindow()
    await editAndResend('hi again')
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Regenerate response' })).toBeNull())
    expect(await editOffered()).toBe(false)
  })

  // The rows below are the shared transcript's, not a copy kept here.
  it('draws a peer tool call as the shared tool line, not its raw text', async () => {
    slotRow = { ...slotRow, running: true }
    detail = { running: true, messages: [
      { role: 'user', content: 'list it', ts: 't1' },
      { role: 'tool', content: '🔧 Running: ls -la', cls: '', ts: 't2', meta: { tool_call_id: 'c1', tool_input: 'ls -la' } },
    ] }
    renderWindow()
    expect(await screen.findByTestId('tool-pill-label', undefined, PEER_ROW_WAIT)).toBeInTheDocument()
    expect(screen.queryByText('🔧 Running: ls -la')).toBeNull()
  })

  it('draws a peer file as its name, never as the hub outbox file of that name', async () => {
    detail = { running: false, messages: [
      { role: 'user', content: 'send it', ts: 't1' },
      { role: 'file', content: JSON.stringify({ filename: 'report.pdf', mime: 'application/pdf' }), cls: '', ts: 't2' },
    ] }
    const { container } = renderWindow()
    expect(await screen.findByTestId('crew-window-file', undefined, PEER_ROW_WAIT)).toHaveTextContent('The agent on devbox sent report.pdf. The file stays on devbox.')
    expect(container.querySelector('[href*="/api/outbox/"], [src*="/api/outbox/"]')).toBeNull()
  })

  it('answers only the approval the peer itself reports pending', async () => {
    // The transcript row names request 9; the peer's slot says 7 is the live one.
    slotRow = { ...slotRow, running: true, pending_approval_info: { origin: 'native', request_id: '7', request_mid: 'm-7', tool: 'shell' } }
    detail = { running: true, messages: [{ role: 'user', content: 'hi', ts: 't1' }, permissionRow('9')] }
    renderWindow()
    fireEvent.click(await screen.findByRole('button', { name: 'Approve' }, PEER_ROW_WAIT))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Approve' })).not.toBeDisabled(), PEER_ROW_WAIT)
    expect(mocks.crewPeerPost).not.toHaveBeenCalled()
  })

  it('answers the newest card while the peer reports several requests waiting', async () => {
    // The peer names its first open request, 7; the card on screen is a later one, 8.
    const first = { origin: 'native', request_id: '7', request_mid: 'm-7', tool: 'shell' }
    slotRow = { ...slotRow, running: true, pending_approval_info: { ...first, more: [{ ...first, request_id: '8', request_mid: 'm-8' }] } }
    detail = { running: true, messages: [{ role: 'user', content: 'hi', ts: 't1' }, permissionRow('7'), permissionRow('8')] }
    renderWindow()
    fireEvent.click(await screen.findByRole('button', { name: 'Approve' }, PEER_ROW_WAIT))
    await waitFor(() => expect(mocks.crewPeerPost).toHaveBeenCalled(), PEER_ROW_WAIT)
    expect(JSON.stringify(posted())).toContain('m-8')
    expect(JSON.stringify(posted())).not.toContain('m-7')
  })

  it('answers nothing for a row from an older peer that sends no mid', async () => {
    slotRow = { ...slotRow, running: true, pending_approval_info: { origin: 'native', request_id: '7', request_mid: 'm-7', tool: 'shell' } }
    const { mid: _dropped, ...meta } = permissionRow('7').meta
    const row = { ...permissionRow('7'), meta }
    detail = { running: true, messages: [{ role: 'user', content: 'hi', ts: 't1' }, row] }
    renderWindow()
    fireEvent.click(await screen.findByRole('button', { name: 'Approve' }, PEER_ROW_WAIT))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Approve' })).not.toBeDisabled(), PEER_ROW_WAIT)
    expect(mocks.crewPeerPost).not.toHaveBeenCalled()
  })

  it('answers no stale card whose request id the peer has reused', async () => {
    // The card on screen is the OLD request 7 (row m-old); the peer's live 7 is m-new.
    slotRow = { ...slotRow, running: true, pending_approval_info: { origin: 'native', request_id: '7', request_mid: 'm-new', tool: 'shell' } }
    detail = { running: true, messages: [{ role: 'user', content: 'hi', ts: 't1' }, permissionRow('7', 'm-old')] }
    renderWindow()
    fireEvent.click(await screen.findByRole('button', { name: 'Approve' }, PEER_ROW_WAIT))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Approve' })).not.toBeDisabled(), PEER_ROW_WAIT)
    expect(mocks.crewPeerPost).not.toHaveBeenCalled()
  })

  it('says what Approve and Reject do while an approval is pending', async () => {
    slotRow = { ...slotRow, running: true, pending_approval_info: { origin: 'native', request_id: '7', request_mid: 'm-7', tool: 'shell' } }
    detail = { running: true, messages: [{ role: 'user', content: 'hi', ts: 't1' }, permissionRow('7')] }
    renderWindow()
    expect(await screen.findByTestId('crew-window-approval-hint', undefined, PEER_ROW_WAIT)).toHaveTextContent('Approve runs this one command.')
  })

  it("draws a peer's run of identical failures as one card, its Resume note folded in (#38910)", () => {
    const failed = (ts: string) => ({ role: 'error', content: 'tools not ready', cls: '', ts, meta: { notice: 'tools_not_ready' } }) as ChatMessage
    const pressed = { role: 'inject', content: '[Continue — requested by the user]\ncarry on', cls: '', meta: { injectKind: 'recovery' } } as ChatMessage
    const rows = [failed('2026-11-18T20:50:00Z'), pressed, failed('2026-11-18T20:51:00Z')]
    const crew = mergeRenderers(createCrewWindowRenderers({ instanceId: 'cd-1', key: 'k1', name: 'devbox', canRewind: () => false, onRewind: () => {}, rewindDisabled: false }))
    const drawn = rows.map((m, i) => resolveRenderer(m, crew)!.render(m, {
      index: i, messages: rows, running: false, key: `k${i}`, hideCardOwnedOAuth: false, autoDeniedIds: new Set<string>(),
      wrapper: (children) => children, row: (children) => children,
    }))
    expect(drawn.map(o => o !== null)).toEqual([true, false, false])
  })

  it("draws a peer's project-hooks notice read-only, with no link that writes this hub's choice", () => {
    const row = {
      role: 'notice',
      content: 'ℹ Project hooks are off for this folder.',
      meta: { kind: 'spec_hooks', project_hooks: 'off', project_hooks_folder: '/work/repo' },
    } as unknown as ChatMessage
    const crew = createCrewWindowRenderers({ instanceId: 'cd-1', key: 'k1', name: 'devbox', canRewind: () => false, onRewind: () => {}, rewindDisabled: false })
    const picked = resolveRenderer(row, mergeRenderers(crew))
    expect(picked?.id).toBe('project_hooks')
    expect(crew).toContain(picked)
  })

  it('lets in only shared rows decided safe for a peer (a new row falls back)', () => {
    // A new shared row must be added to PEER_SAFE_ROWS on purpose, or it draws
    // through the store-free default instead of reading this hub's own state.
    const ids = createTranscriptRenderers({}).map(r => r.id)
    // A guide offer row reads the local guide store, which a peer's window has none of.
    // An elicitation card answers through THIS hub's slot route; the peer's ask lives
    // on the peer, so the window leaves it to the SDK default, which draws it read-only.
    // The outgoing session-message card names the recipient (and opens it) from
    // THIS hub's session roster, where a peer's session keys mean nothing: a
    // peer's window draws that row through the store-free default too.
    // A restart's Trust reset row picks a mode through THIS hub's route, never the peer's.
    // The sign-in notice links to THIS hub's MCP Servers page, where a peer's servers are not listed.
    const decided = new Set([...PEER_SAFE_ROWS, 'workflow_run_tool', 'subagent_run_tool', 'file', 'conversation_card', 'elicitation', 'session_send_tool', 'trust_reset_notice', 'mcp_sign_in_needed'])
    expect(ids.filter(id => !decided.has(id))).toEqual([])
    const crew = createCrewWindowRenderers({ instanceId: 'cd-1', key: 'k1', name: 'devbox', canRewind: () => false, onRewind: () => {}, rewindDisabled: false }).map(r => r.id)
    expect(crew).not.toContain('workflow_run_tool')
    expect(crew).not.toContain('subagent_run_tool')
    expect(crew).not.toContain('conversation_card')
    expect(crew).not.toContain('elicitation')
    expect(crew).not.toContain('trust_reset_notice')
  })

  it('draws a peer code fence copy-only, with no Run into this machine', async () => {
    detail = { running: false, messages: [
      { role: 'user', content: 'clean up', ts: 't1' },
      { role: 'assistant', content: '```bash\nrm -f report.txt\n```', cls: '', ts: 't2', meta: { decisions_strip: { turn_id: 'peer-turn', points: [] } } },
    ] }
    renderWindow()
    await waitFor(() => expect(screen.getByTestId('crew-window-assistant')).toHaveTextContent('rm -f report.txt'), PEER_ROW_WAIT)
    expect(screen.queryByLabelText(/Run in terminal/)).toBeNull()
  })

  it('draws no decision strip (no verdict thumbs) and no file chips on a peer reply', async () => {
    // A record the strip draws with no consent read: on the shared reply it
    // would carry the thumbs that write THIS gateway's decision records.
    const strip = { turn_id: 'peer-turn', ts: 't', point: 'skills.select', baseline: ['a'], jev: ['a'], agree: true, p: 0.9, tokens_saved: 0, candidates: 1, message_chars: 1, history_chars: 1, latency_ms: 5, dropped: [], error: null }
    detail = { running: false, messages: [
      { role: 'user', content: 'go', ts: 't1' },
      { role: 'assistant', content: 'done', cls: '', ts: 't2', decisions_strip: strip, meta: { decisions_strip: strip, file_changes: [{ path: '/srv/peer/report.txt', before: 'a', after: 'b' }] } },
    ] }
    renderWindow()
    await screen.findByText('done', {}, PEER_ROW_WAIT)
    expect(document.querySelector('[data-testid^="decision-strip"]')).toBeNull()
    // Nor the file-change chips, which would open THIS machine's file.
    expect(screen.queryByText('report.txt')).toBeNull()
  })

  it('draws the replies as the local chat\'s bubbles, actions on their own hover row', async () => {
    renderWindow()
    const reply = await screen.findByTestId('crew-window-assistant', {}, PEER_ROW_WAIT)
    // The shared reply's row: Copy and Regenerate sit in the bubble's footer.
    expect(within(reply).getByRole('button', { name: 'Regenerate response' })).toBeTruthy()
    // No loose window-level buttons under the transcript any more.
    expect(screen.queryByRole('button', { name: 'Regenerate' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Rewind to here' })).toBeNull()
  })

  it('wires the composer\'s model + effort picker to the PEER slot', async () => {
    slotRow = { ...slotRow, model: 'claude-opus', reasoning_effort: 'high' }
    mocks.instancesCapabilities.mockResolvedValue({
      version_match: true, version: '0.9.0', local_version: '0.9.0', unavailable: {}, effort_levels: ['low', 'high'],
      models: [{ model_name: 'claude-opus', display_name: '', description: '', context_window: 0 }, { model_name: 'claude-sonnet', display_name: '', description: '', context_window: 0 }],
    })
    renderWindow()
    await waitFor(() => expect(screen.getByTestId('composer-model-chip')).toHaveTextContent('claude-opus'), PEER_ROW_WAIT)
    fireEvent.click(screen.getByTestId('composer-model-chip'))
    fireEvent.click(await screen.findByRole('option', { name: /claude-sonnet/ }))
    await waitFor(() => expect(posted()).toContainEqual(['api/chat/slots/k1/model', { model: 'claude-sonnet' }]))
    expect(mocks.chatSlotModel).not.toHaveBeenCalled()
  })

  it('quotes a peer reply into the next send, as the local chat does', async () => {
    renderWindow()
    const reply = await screen.findByTestId('crew-window-assistant', {}, PEER_ROW_WAIT)
    fireEvent.pointerDown(within(reply).getByRole('button', { name: /more actions/i }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await screen.findByRole('menuitem', { name: /quote/i }))
    // Quote is staged once the menu has closed (useMenuOpensDialog).
    await screen.findByTestId('quote-card-composer')
    const box = screen.getByRole('textbox', { name: 'Message the agent on devbox…' })
    fireEvent.change(box, { target: { value: 'why?' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(posted().find(c => c[0] === 'api/chat?ws=1')).toBeTruthy())
    const body = posted().find(c => c[0] === 'api/chat?ws=1')![1] as { message: string; meta?: { quote?: { text: string } } }
    expect(body.message).toMatch(/^> hello[\s\S]*why\?$/)
    expect(body.meta?.quote?.text).toBe('hello')
  })

  it('puts the caret in the window\'s own composer after Quote, not the page composer behind it', async () => {
    const pageComposer = document.createElement('textarea')
    pageComposer.setAttribute('data-composer-input', '')
    document.body.prepend(pageComposer)
    onTestFinished(() => pageComposer.remove())
    renderWindow()
    const reply = await screen.findByTestId('crew-window-assistant', {}, PEER_ROW_WAIT)
    fireEvent.pointerDown(within(reply).getByRole('button', { name: /more actions/i }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await screen.findByRole('menuitem', { name: /quote/i }))
    // Quote is staged once the menu has closed (useMenuOpensDialog).
    await screen.findByTestId('quote-card-composer')
    const box = screen.getByRole('textbox', { name: 'Message the agent on devbox…' })
    await waitFor(() => expect(document.activeElement).toBe(box))
  })

  it('keeps a refused quoted send quote in the draft when the window closed meanwhile', async () => {
    const view = renderWindow()
    const reply = await screen.findByTestId('crew-window-assistant', {}, PEER_ROW_WAIT)
    fireEvent.pointerDown(within(reply).getByRole('button', { name: /more actions/i }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await screen.findByRole('menuitem', { name: /quote/i }))
    // Quote is staged once the menu has closed (useMenuOpensDialog).
    await screen.findByTestId('quote-card-composer')
    let refuse: (e: Error) => void = () => {}
    mocks.crewPeerPost.mockReturnValueOnce(new Promise((_r, rej) => { refuse = rej }))
    const box = screen.getByRole('textbox', { name: 'Message the agent on devbox…' })
    fireEvent.change(box, { target: { value: 'why?' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(posted().some(c => c[0] === 'api/chat?ws=1')).toBe(true))
    view.unmount()
    await act(async () => { refuse(new Error('peer refused')) })
    renderWindow()
    const reopened = await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    await waitFor(() => expect((reopened as HTMLTextAreaElement).value).toMatch(/^> hello[\s\S]*why\?$/))
  })

  it('puts the quote back on the stage when a quoted send is refused', async () => {
    renderWindow()
    const reply = await screen.findByTestId('crew-window-assistant', {}, PEER_ROW_WAIT)
    fireEvent.pointerDown(within(reply).getByRole('button', { name: /more actions/i }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await screen.findByRole('menuitem', { name: /quote/i }))
    // Quote is staged once the menu has closed (useMenuOpensDialog).
    await screen.findByTestId('quote-card-composer')
    const box = screen.getByRole('textbox', { name: 'Message the agent on devbox…' })
    mocks.crewPeerPost.mockRejectedValueOnce(new Error('peer refused'))
    fireEvent.change(box, { target: { value: 'why?' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(box).toHaveValue('why?'))
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(posted().filter(c => c[0] === 'api/chat?ws=1')).toHaveLength(2))
    const retry = posted().filter(c => c[0] === 'api/chat?ws=1')[1][1] as { meta?: { quote?: { text: string } } }
    expect(retry.meta?.quote?.text).toBe('hello')
  })

  it('asks the peer again after a failed capability read, and shows effort once it answers', async () => {
    slotRow = { ...slotRow, model: 'claude-opus', reasoning_effort: 'high' }
    let fail = true
    mocks.crewPeerGet.mockImplementation((_id: string, path: string) => (
      path === 'api/chat/slots?crew=all' ? Promise.resolve([slotRow])
        : path.endsWith('/selection-capabilities') ? (fail ? Promise.reject(new Error('peer unreachable')) : Promise.resolve({ known: true, effort_supported: true, effort_levels: ['low', 'high'] }))
          : Promise.resolve(detail)))
    renderWindow()
    await waitFor(() => expect(screen.getByTestId('composer-model-chip')).toHaveTextContent('claude-opus'), PEER_ROW_WAIT)
    expect(screen.getByTestId('composer-model-chip')).not.toHaveTextContent('High')
    fail = false
    await waitFor(() => expect(screen.getByTestId('composer-model-chip')).toHaveTextContent('High'), { timeout: 8000 })
  }, 15000)

  it('draws a peer reply carrying every hub record with only its own row actions', async () => {
    const strip = { turn_id: 'p', ts: 't', point: 'skills.select', baseline: ['a'], jev: ['a'], agree: true, p: 0.9, tokens_saved: 0, candidates: 1, message_chars: 1, history_chars: 1, latency_ms: 5, dropped: [], error: null }
    detail = { running: false, messages: [
      { role: 'user', content: 'hi', ts: 't1' },
      { role: 'assistant', content: 'a reply long enough to have a raw view', ts: 't2', decisions_strip: strip, meta: {
        mid: 'm2', decisions_strip: strip, file_changes: [{ path: '/srv/peer/a.txt', before: 'a', after: 'b' }], file_changes_omitted_files: ['/srv/peer/b.txt'],
        turn_stats: { elapsed_ms: 1000, model: 'claude-opus' }, blocked_links: [], redactions: [],
      } },
    ] }
    renderWindow()
    const reply = await screen.findByTestId('crew-window-assistant', {}, PEER_ROW_WAIT)
    const labels = within(reply).getAllByRole('button').map(b => b.getAttribute('aria-label') || b.textContent)
    // Every control on a peer reply is one of the local reply row's own.
    for (const label of labels) expect(['Regenerate response', 'Copy', 'More actions']).toContain(label)
    expect(document.querySelector('[data-testid^="decision-strip"]')).toBeNull()
    expect(screen.queryByText('a.txt')).toBeNull()
  })

  it('asks the peer again while its session does not know its effort levels yet', async () => {
    slotRow = { ...slotRow, model: 'claude-opus', reasoning_effort: 'high' }
    let known = false
    mocks.crewPeerGet.mockImplementation((_id: string, path: string) => Promise.resolve(
      path === 'api/chat/slots?crew=all' ? [slotRow]
        : path.endsWith('/selection-capabilities') ? (known ? { known: true, effort_supported: true, effort_levels: ['low', 'high'] } : { known: false })
          : detail))
    renderWindow()
    await waitFor(() => expect(screen.getByTestId('composer-model-chip')).toHaveTextContent('claude-opus'), PEER_ROW_WAIT)
    expect(screen.getByTestId('composer-model-chip')).not.toHaveTextContent('High')
    known = true
    await waitFor(() => expect(screen.getByTestId('composer-model-chip')).toHaveTextContent('High'), { timeout: 8000 })
  }, 15000)

  it('offers Regenerate on the newest reply when a taken-back steer follows it', async () => {
    detail = { running: false, messages: [
      { role: 'user', content: 'hi', ts: 't1' },
      { role: 'assistant', content: 'hello', ts: 't2' },
      { role: 'user', content: '', ts: 't3', meta: { steer: true, steerState: 'retracted' } },
    ] }
    renderWindow()
    const reply = await screen.findByTestId('crew-window-assistant', {}, PEER_ROW_WAIT)
    expect(within(reply).getByRole('button', { name: 'Regenerate response' })).toBeTruthy()
  })

  it('offers Regenerate on the newest reply even when a compaction notice follows it', async () => {
    detail = { running: false, messages: [
      { role: 'user', content: 'hi', ts: 't1' }, { role: 'assistant', content: 'hello', ts: 't2' },
      { role: 'assistant', content: 'SUMMARY', cls: '', ts: 't3', meta: { kind: 'compaction' } },
    ] }
    renderWindow()
    const reply = await screen.findByTestId('crew-window-assistant', {}, PEER_ROW_WAIT)
    expect(within(reply).getByRole('button', { name: 'Regenerate response' })).toBeTruthy()
  })

  it('offers no Regenerate on an older reply when an inject opened the newest turn and its reply is hidden', async () => {
    // The press re-runs the newest turn, so a button on "hello" would answer the workflow follow-up instead.
    detail = { running: false, messages: [
      { role: 'user', content: 'hi', ts: 't1' }, { role: 'assistant', content: 'hello', ts: 't2' },
      { role: 'inject', content: 'workflow done', ts: 't3', meta: { injectKind: 'workflow' } },
      { role: 'assistant', content: '\u200b', ts: 't4' },
    ] }
    renderWindow()
    const reply = await screen.findByTestId('crew-window-assistant', {}, PEER_ROW_WAIT)
    // The row's actions are drawn, so the missing button is the anchor, not a missing footer.
    expect(within(reply).getAllByRole('button', { name: 'Copy' }).length).toBeGreaterThan(0)
    expect(within(reply).queryByRole('button', { name: 'Regenerate response' })).toBeNull()
  })

  it('shows a refused effort pick on the window itself', async () => {
    slotRow = { ...slotRow, model: 'claude-opus', reasoning_effort: 'high' }
    mocks.crewPeerGet.mockImplementation((_id: string, path: string) => Promise.resolve(
      path === 'api/chat/slots?crew=all' ? [slotRow]
        : path.endsWith('/selection-capabilities') ? { known: true, effort_supported: true, effort_levels: ['low', 'high'] }
          : detail))
    mocks.instancesCapabilities.mockResolvedValue({
      version_match: true, version: '0.9.0', local_version: '0.9.0', unavailable: {}, effort_levels: ['low', 'high'],
      models: [{ model_name: 'claude-opus', display_name: '', description: '', context_window: 0 }],
    })
    mocks.crewPeerPost.mockRejectedValueOnce(new Error('effort_overlay_busy'))
    renderWindow()
    await waitFor(() => expect(screen.getByTestId('composer-model-chip')).toHaveTextContent('High'), PEER_ROW_WAIT)
    fireEvent.click(screen.getByTestId('composer-model-chip'))
    fireEvent.click(await screen.findByRole('switch', { name: 'Use default effort' }))
    await waitFor(() => expect(posted()).toContainEqual(['api/chat/slots/k1/reasoning-effort', { reasoning_effort: '' }]))
    expect(await screen.findByText(/effort_overlay_busy/)).toBeTruthy()
  })

  it('hides attach, which would upload to this machine', async () => {
    renderWindow()
    await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
    expect(screen.queryByRole('button', { name: /attach|add files/i })).toBeNull()
  })

  describe('agent and approval mode on the peer', () => {
    const peerCaps = {
      version_match: true, version: '0.9.0', local_version: '0.9.0', unavailable: {},
      default_agent: 'kirocrew',
      agents: [
        { name: 'kirocrew', description: '', scope: 'global', model: '' },
        { name: 'builder', description: 'Builds things', scope: 'local', model: '' },
      ],
    }
    beforeEach(() => { mocks.instancesCapabilities.mockResolvedValue(peerCaps) })

    it('shows the peer slot\'s agent and lists the PEER\'s roster', async () => {
      slotRow = { ...slotRow, agent: 'builder' }
      // This machine's own roster must never reach the list.
      mocks.listInstances.mockResolvedValue({ instances: [{ id: 'cd-1', name: 'devbox' }] })
      renderWindow()
      const chip = await screen.findByRole('button', { name: 'Agent: builder' }, PEER_ROW_WAIT)
      fireEvent.click(chip)
      const list = await screen.findByRole('listbox', { name: 'Agent list' })
      expect(within(list).getByText('kirocrew')).toBeTruthy()
      expect(within(list).getByText('builder')).toBeTruthy()
    })

    it('marks an agent-less peer slot as the PEER\'s default', async () => {
      renderWindow()
      expect(await screen.findByRole('button', { name: /kirocrew/ }, PEER_ROW_WAIT)).toHaveTextContent('kirocrew · default')
    })

    it('switches the agent on the PEER\'s slot, never this machine\'s', async () => {
      renderWindow()
      fireEvent.click(await screen.findByRole('button', { name: /kirocrew/ }, PEER_ROW_WAIT))
      fireEvent.click(within(await screen.findByRole('listbox', { name: 'Agent list' })).getByText('builder'))
      await waitFor(() => expect(posted()).toContainEqual(['api/chat/slots/k1/agent', { agent: 'builder' }]))
      expect(mocks.chatSlotAgent).not.toHaveBeenCalled()
    })

    it('shows the peer\'s refusal of an agent switch on the window', async () => {
      mocks.crewPeerPost.mockRejectedValueOnce(new Error('agent not found on peer'))
      renderWindow()
      fireEvent.click(await screen.findByRole('button', { name: /kirocrew/ }, PEER_ROW_WAIT))
      fireEvent.click(within(await screen.findByRole('listbox', { name: 'Agent list' })).getByText('builder'))
      expect(await screen.findByText('agent not found on peer')).toBeTruthy()
      expect(screen.getByText('devbox refused that action. Try again, or open the crew\'s own dashboard.')).toBeTruthy()
    })

    it('offers no agent list when the peer roster could not be read', async () => {
      mocks.instancesCapabilities.mockResolvedValue({ ...peerCaps, agents: [], default_agent: '', unavailable: { agents: 'timeout' } })
      renderWindow()
      await screen.findByRole('textbox', { name: 'Message the agent on devbox…' })
      expect(await screen.findByText('Couldn\'t load the agent list.')).toBeTruthy()
      expect(screen.queryByRole('button', { name: /^Agent:/ })).toBeNull()
    })

    it('asks the peer again until a failed roster read lands', async () => {
      mocks.instancesCapabilities
        .mockResolvedValueOnce({ ...peerCaps, agents: [], default_agent: '', unavailable: { agents: 'capability_unreachable' } })
        .mockResolvedValue(peerCaps)
      renderWindow()
      expect(await screen.findByText('Couldn\'t load the agent list.', undefined, PEER_ROW_WAIT)).toBeTruthy()
      expect(await screen.findByRole('button', { name: /kirocrew/ }, { timeout: 8000 })).toBeTruthy()
      expect(screen.queryByText('Couldn\'t load the agent list.')).toBeNull()
    }, 15000)

    it('asks the capabilities again only for a passing failure', () => {
      const matched = { version_match: true }
      expect(capsRetryInterval(undefined, 5)).toBe(5)
      expect(capsRetryInterval({ version_match: false }, 5)).toBe(5)
      expect(capsRetryInterval(matched, 5)).toBe(false)
      expect(capsRetryInterval({ ...matched, unavailable: { agents: 'capability_unreachable' } }, 5)).toBe(5)
      expect(capsRetryInterval({ ...matched, unavailable: { models: 'capability_peer_revalidating' } }, 5)).toBe(5)
      expect(capsRetryInterval({ ...matched, unavailable: { agents: 'capability_unauthorized' } }, 5)).toBe(false)
    })

    it('reads the approval mode from the PEER slot\'s own trust flags', async () => {
      slotRow = { ...slotRow, trust_reads: true }
      renderWindow()
      await waitFor(() => expect(screen.getByRole('button', { name: /approval mode/i })).toHaveTextContent('Reads'), PEER_ROW_WAIT)
    })

    it('sets the mode on the PEER\'s slot, never this machine\'s', async () => {
      renderWindow()
      const trigger = await screen.findByRole('button', { name: /approval mode/i }, PEER_ROW_WAIT)
      fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false, pointerType: 'mouse' })
      fireEvent.click(await screen.findByRole('menuitem', { name: /^Trust/ }))
      await waitFor(() => expect(posted()).toContainEqual(['api/chat/mode', { mode: 'trust', slot: 'k1' }]))
      expect(mocks.chatMode).not.toHaveBeenCalled()
    })

    it('never offers YOLO, the peer\'s machine-wide switch', async () => {
      renderWindow()
      fireEvent.pointerDown(await screen.findByRole('button', { name: /approval mode/i }, PEER_ROW_WAIT), { button: 0, ctrlKey: false, pointerType: 'mouse' })
      await screen.findByRole('menuitem', { name: /^Normal/ })
      expect(screen.queryByRole('menuitem', { name: /YOLO/ })).toBeNull()
      expect(screen.queryByTestId('approval-mode-remote-note')).toBeNull()
    })

    it('does not hide a mode because THIS machine\'s policy denies it', async () => {
      const store = createTestStore({
        instances: { warm: { 'cd-1': { local_port: 1, token: 't' } } } as unknown as RootState['instances'],
      })
      store.dispatch({ type: 'dashboard/sseStatus', payload: { disabled_approval_modes: ['trust'] } })
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
      render(<QueryClientProvider client={qc}><Provider store={store}><MemoryRouter><Host /></MemoryRouter></Provider></QueryClientProvider>)
      fireEvent.pointerDown(await screen.findByRole('button', { name: /approval mode/i }, PEER_ROW_WAIT), { button: 0, ctrlKey: false, pointerType: 'mouse' })
      expect(await screen.findByRole('menuitem', { name: /^Trust/ })).not.toHaveAttribute('data-disabled')
    })

    it('shows the peer\'s YOLO and offers no row that would end it', async () => {
      mocks.instancesApprovalState.mockResolvedValue({ yolo: true })
      slotRow = { ...slotRow, trust_reads: true }
      renderWindow()
      await waitFor(() => expect(screen.getByRole('button', { name: /approval mode/i })).toHaveTextContent('YOLO'), PEER_ROW_WAIT)
      fireEvent.pointerDown(screen.getByRole('button', { name: /approval mode/i }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
      expect(await screen.findByTestId('approval-mode-remote-note')).toHaveTextContent('YOLO covers every session on devbox.')
      expect(screen.queryAllByRole('menuitem')).toHaveLength(0)
    })

    it('re-reads the peer\'s YOLO before a mode write and skips the write when it is on', async () => {
      // The picker drew from an "off" read; YOLO turned on before the next poll.
      mocks.instancesApprovalState.mockResolvedValueOnce({ yolo: false }).mockResolvedValue({ yolo: true })
      renderWindow()
      await waitFor(() => expect(screen.getByRole('button', { name: /approval mode/i })).toHaveTextContent('Normal'), PEER_ROW_WAIT)
      fireEvent.pointerDown(screen.getByRole('button', { name: /approval mode/i }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
      fireEvent.click(await screen.findByRole('menuitem', { name: /^Trust/ }))
      // The fresh read redraws the picker as YOLO, and no mode write went out.
      await waitFor(() => expect(screen.getByRole('button', { name: /approval mode/i })).toHaveTextContent('YOLO'))
      expect(posted().filter(c => c[0] === 'api/chat/mode')).toEqual([])
    })

    it('draws no approval-mode picker while the peer\'s YOLO state is unknown', async () => {
      mocks.instancesApprovalState.mockResolvedValue({ yolo: null })
      renderWindow()
      // Wait for the approval-state answer itself, then for the slot row.
      expect(await screen.findByText('Couldn\'t read the approval mode on devbox. Trying again…', undefined, PEER_ROW_WAIT)).toBeTruthy()
      await screen.findByRole('button', { name: /kirocrew/ }, PEER_ROW_WAIT)
      expect(screen.queryByRole('button', { name: /approval mode/i })).toBeNull()
    })

    it('writes a pick made while an earlier one is still on its way', async () => {
      let land: (v: unknown) => void = () => {}
      mocks.crewPeerPost.mockImplementationOnce(() => new Promise(r => { land = r }))
      renderWindow()
      await waitFor(() => expect(screen.getByRole('button', { name: /approval mode/i })).toHaveTextContent('Normal'), PEER_ROW_WAIT)
      fireEvent.pointerDown(screen.getByRole('button', { name: /approval mode/i }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
      fireEvent.click(await screen.findByRole('menuitem', { name: /^Trust/ }))
      // The slot still reads Normal: the Trust write has not landed.
      fireEvent.pointerDown(screen.getByRole('button', { name: /approval mode/i }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
      fireEvent.click(await screen.findByRole('menuitem', { name: /^Normal/ }))
      // Serialized: Normal is not sent until the Trust write has landed.
      await act(async () => { for (let i = 0; i < 10; i++) await Promise.resolve() })
      expect(posted().filter(c => c[0] === 'api/chat/mode')).toEqual([['api/chat/mode', { mode: 'trust', slot: 'k1' }]])
      land({ ok: true })
      await waitFor(() => expect(posted().filter(c => c[0] === 'api/chat/mode')).toEqual([
        ['api/chat/mode', { mode: 'trust', slot: 'k1' }], ['api/chat/mode', { mode: 'normal', slot: 'k1' }],
      ]))
    })

    it('shows the peer\'s policy refusal of a mode on the window', async () => {
      const { ApiError } = await import('../api/client')
      mocks.crewPeerPost.mockRejectedValueOnce(new ApiError(403, 'forbidden', JSON.stringify({ code: 'mode_disabled_by_policy' })))
      renderWindow()
      fireEvent.pointerDown(await screen.findByRole('button', { name: /approval mode/i }, PEER_ROW_WAIT), { button: 0, ctrlKey: false, pointerType: 'mouse' })
      fireEvent.click(await screen.findByRole('menuitem', { name: /^Trust/ }))
      // As the local picker: the menu reopens with the reason, and no
      // "try again" banner offers a retry that policy will refuse again.
      expect(await screen.findByRole('menu')).toHaveTextContent(/Disabled by your organization's security policy/)
      expect(screen.queryByText('devbox refused that action. Try again, or open the crew\'s own dashboard.')).toBeNull()
    })
  })

  it('draws a code fence in a peer USER row copy-only too', async () => {
    detail = { running: false, messages: [
      { role: 'user', content: 'run this\n```bash\nrm -f report.txt\n```', ts: 't1' },
      { role: 'assistant', content: 'ok', cls: '', ts: 't2' },
    ] }
    renderWindow()
    await screen.findByText('ok')
    await waitFor(() => expect(document.body.textContent).toContain('rm -f report.txt'), PEER_ROW_WAIT)
    expect(screen.queryByLabelText(/Run in terminal/)).toBeNull()
  })

  it('still draws a peer system notice as its card, not as a reply', async () => {
    detail = { running: false, messages: [
      { role: 'user', content: 'hi', ts: 't1' },
      { role: 'assistant', content: 'LONG CONTEXT SUMMARY', cls: '', ts: 't2', meta: { kind: 'compaction' } },
    ] }
    renderWindow()
    await screen.findByText('hi')
    expect(screen.queryByTestId('crew-window-assistant')).toBeNull()
  })

  it('holds the peer event feed only while the window is open', async () => {
    renderWindow()
    await screen.findByTestId('crew-chat-window')
    await waitFor(() => expect(FakeEventSource.all.map(e => e.url)).toEqual(['/api/instances/cd-1/proxy/api/stream']))
    fireEvent.click(screen.getByRole('button', { name: 'Close crew chat' }))
    await screen.findByTestId('no-window')
    expect(FakeEventSource.all[0].close).toHaveBeenCalled()
  })
})
