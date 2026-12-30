/**
 * A reloaded transcript draws the MCP App again, at its tool call.
 *
 * The live `mcp_app_render` event reaches only a browser that was attached when
 * the tool ran, and `chat.mcpApps` is memory-only. The backend therefore stamps the
 * lead tool row with `meta.mcp_app_ref` (`chat_turn/tool_results.py`, pinned by
 * `test/test_mcp_app_rebuild.py`), and the row asks `POST /api/mcp-apps/rebuild`
 * for the payload. These tests start from a store with NO payload, which is what a
 * reload, a reopened chat and an unattended turn all look like.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import ToolCallLine from '../pages/chat/ToolCallLine'
import { sseMcpAppRender } from '../store/chatSlice'
import { claimAppAutoOpen, __resetAppAutoOpen } from '../hooks/usePanelTabs'
import TurnBlock from '../pages/chat/TurnBlock'
import type { TurnItem, DisplayItem } from '../pages/chat/types'
import type { RootState } from '../store'
import type { ChatMessage } from '../types'

vi.mock('../hooks/useSandboxDoc', () => ({
  useSandboxDoc: (srcdoc: string | null) => ({
    url: srcdoc ? '/sandbox-doc/d1/t1' : null, failed: false, pending: false, stalled: false, retry: () => {},
  }),
}))

type ChatState = RootState['chat']

const SLOT = 'slot-1'
const TC = 'tc_app'
const SPOOL = 'a'.repeat(32)
const MID = 'm-lead'
const NOTICE = /not viewable here/i

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

/** The lead row of a claimed app, as a reloaded transcript holds it. */
function leadRow(meta: Record<string, unknown> = {}): ChatMessage {
  return {
    role: 'tool',
    content: '🔧 fs_view',
    cls: 'msg msg-tool',
    meta: {
      tool_call_id: TC, mid: MID, mcp_server: 'kiro-files',
      mcp_app: true, mcp_app_lead: true, mcp_app_ref: { spool_id: SPOOL }, ...meta,
    },
  }
}

function emptyStore(msg: ChatMessage) {
  return createTestStore({
    chat: { messages: [msg], toolLog: [], slotRunning: false, activeSlot: SLOT, mcpApps: {} } as unknown as ChatState,
  })
}

const appBody = {
  app: {
    server: 'kiro-files', tool: 'fs_view', html: '<h1>viewer</h1>', csp: null, permissions: null,
    spool_id: SPOOL, callback_secret: 's'.repeat(32), tool_input: { path: '/a.md' }, result_content: [],
  },
}

let fetchMock: ReturnType<typeof vi.fn>

beforeEach(() => {
  localStorage.clear()
  __resetAppAutoOpen()
  fetchMock = vi.fn()
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => { vi.unstubAllGlobals() })

const rebuildCalls = () => fetchMock.mock.calls.filter((c) => String(c[0]).includes('/api/mcp-apps/rebuild'))

describe('ToolCallLine rebuilds a claimed app after a reload', () => {
  it('asks for the frame and draws it at the tool call', async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify(appBody), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    const msg = leadRow()
    const { container } = renderWithProviders(<ToolCallLine message={msg} />, { store: emptyStore(msg) })

    await waitFor(() => expect(container.querySelector('iframe')).toBeTruthy())
    expect(screen.queryByText(NOTICE)).toBeNull()
    const [url, init] = rebuildCalls()[0]
    expect(String(url)).toContain('/api/mcp-apps/rebuild')
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({ spool_id: SPOOL, mid: MID })
    expect(new Headers((init as RequestInit).headers).get('X-Session-Key')).toBe(SLOT)
  })

  it('takes the auto-open claim, so the side panel does not open a tab for an app that already ran', async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify(appBody), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    const msg = leadRow()
    const s = emptyStore(msg)
    renderWithProviders(<ToolCallLine message={msg} />, { store: s })

    await waitFor(() => expect(s.getState().chat.mcpApps[`${SLOT}\u001F${TC}`]).toBeTruthy())
    expect(claimAppAutoOpen(SLOT, TC)).toBe(false)
  })

  const failures: Array<[string, () => Promise<Response>]> = [
    ['a transport error', () => Promise.reject(new TypeError('Failed to fetch'))],
    ['an HTTP 500', () => Promise.resolve(new Response('boom', { status: 500 }))],
    ['an invalid response', () => Promise.resolve(new Response('not json', { status: 200 }))],
  ]
  it.each(failures)('%s shows an error with a retry, not the absence notice', async (_name, fail) => {
    fetchMock.mockImplementationOnce(fail)
    // A fresh Response per call: a body can be read once.
    fetchMock.mockImplementation(() => Promise.resolve(new Response(JSON.stringify(appBody), { status: 200, headers: { 'Content-Type': 'application/json' } })))
    const msg = leadRow()
    const { container } = renderWithProviders(<ToolCallLine message={msg} />, { store: emptyStore(msg) })

    await waitFor(() => expect(screen.getByTestId('mcp-app-rebuild-error')).toBeTruthy())
    expect(screen.queryByText(NOTICE)).toBeNull()
    expect(rebuildCalls()).toHaveLength(1)

    fireEvent.click(screen.getByRole('button', { name: /retry/i }))
    await waitFor(() => expect(rebuildCalls()).toHaveLength(2))
    await waitFor(() => expect(container.querySelector('iframe')).toBeTruthy())
    expect(screen.queryByTestId('mcp-app-rebuild-error')).toBeNull()
    expect(rebuildCalls()).toHaveLength(2)
  })

  it('shows the notice when the record is gone', async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ code: 'unknown_app' }), { status: 404, headers: { 'Content-Type': 'application/json' } }))
    const msg = leadRow()
    renderWithProviders(<ToolCallLine message={msg} />, { store: emptyStore(msg) })

    await waitFor(() => expect(screen.getByText(NOTICE)).toBeTruthy())
    expect(rebuildCalls()).toHaveLength(1)
  })

  it('shows the notice again when a rebuilt payload is later evicted', async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify(appBody), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    const msg = leadRow()
    const s = emptyStore(msg)
    const { container } = renderWithProviders(<ToolCallLine message={msg} />, { store: s })
    await waitFor(() => expect(container.querySelector('iframe')).toBeTruthy())

    // 24 newer apps in the same slot push this row's payload out of the bounded cache.
    act(() => {
      for (let i = 0; i < 24; i++) {
        s.dispatch(sseMcpAppRender({ ...appBody.app, session_key: SLOT, tool_call_id: `tc-other-${i}` } as never))
      }
    })

    await waitFor(() => expect(screen.getByText(NOTICE)).toBeTruthy())
    expect(rebuildCalls()).toHaveLength(1)
  })

  it('a row whose live payload is evicted shows the notice and does not ask', async () => {
    const msg = leadRow()
    const s = createTestStore({
      chat: {
        messages: [msg], toolLog: [], slotRunning: false, activeSlot: SLOT,
        mcpApps: { [`${SLOT}\u001F${TC}`]: { ...appBody.app, session_key: SLOT, tool_call_id: TC } },
      } as unknown as ChatState,
    })
    const { container } = renderWithProviders(<ToolCallLine message={msg} />, { store: s })
    expect(container.querySelector('iframe')).toBeTruthy()

    act(() => {
      for (let i = 0; i < 24; i++) {
        s.dispatch(sseMcpAppRender({ ...appBody.app, session_key: SLOT, tool_call_id: `tc-other-${i}` } as never))
      }
    })

    await waitFor(() => expect(screen.getByText(NOTICE)).toBeTruthy())
    expect(rebuildCalls()).toHaveLength(0)
  })

  it('names the sub-agent from the row, as the live frame does', async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify(appBody), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    const msg = leadRow({ sub_agent: 'helper' })
    const s = emptyStore(msg)
    renderWithProviders(<ToolCallLine message={msg} />, { store: s })

    await waitFor(() => expect(s.getState().chat.mcpApps[`${SLOT}\u001F${TC}`]).toBeTruthy())
    expect(s.getState().chat.mcpApps[`${SLOT}\u001F${TC}`].sub_agent).toBe('helper')
  })

  it('does not ask for a row with no reference, which keeps the notice', () => {
    const msg = leadRow({ mcp_app_ref: undefined })
    renderWithProviders(<ToolCallLine message={msg} />, { store: emptyStore(msg) })

    expect(screen.getByText(NOTICE)).toBeTruthy()
    expect(rebuildCalls()).toHaveLength(0)
  })

  it('does not ask for a sibling row of the same call', () => {
    const msg = leadRow({ mcp_app_lead: undefined })
    renderWithProviders(<ToolCallLine message={msg} />, { store: emptyStore(msg) })

    expect(rebuildCalls()).toHaveLength(0)
  })
})

function makeTurn(items: TurnItem[]): Extract<DisplayItem, { kind: 'turn' }> {
  return { kind: 'turn', items, complete: true }
}

describe('TurnBlock keeps a rebuildable app row out of the fold', () => {
  const items = (appMeta: Record<string, unknown>): TurnItem[] => [
    { kind: 'single', msg: { role: 'tool', content: '🔧 Running: fs_search', ts: '1', meta: { tool_call_id: 'tc-plain' } }, idx: 0 },
    { kind: 'single', msg: { role: 'tool', content: '🔧 Running: fs_view', ts: '2', meta: { tool_call_id: TC, ...appMeta } }, idx: 1 },
    { kind: 'single', msg: { role: 'assistant', content: 'Both files are open in the viewer below, with enough text to count.', ts: '3' }, idx: 2 },
  ]
  const renderTurn = (appMeta: Record<string, unknown>, collapseAll: boolean) =>
    render(
      <TurnBlock
        turn={makeTurn(items(appMeta))}
        collapseAll={collapseAll}
        renderItem={(it) => (
          <div data-testid={`item-${it.kind === 'single' ? `${it.msg.role}-${(it.msg.meta?.tool_call_id as string) ?? 'x'}` : 'group'}`} />
        )}
      />,
    )
  const ref = { mcp_app: true, mcp_app_lead: true, mcp_app_ref: { spool_id: SPOOL } }
  /** Whether the app row is folded. A flagged row stays MOUNTED inside a closed
   *  fold (TurnBlock keeps `hadMcpApp` rows' content), so presence alone cannot
   *  tell; the row wrapper's `data-collapsed` can. */
  const appRowFolded = () =>
    screen.getByTestId(`item-tool-${TC}`).closest('[data-fold-row]')?.getAttribute('data-collapsed') === 'true'

  it('with no live payload, the row is outside the fold', () => {
    renderTurn(ref, false)
    expect(appRowFolded()).toBe(false)
    expect(screen.queryByTestId('item-tool-tc-plain')).not.toBeInTheDocument()
  })

  it('collapseAll mode too', () => {
    renderTurn(ref, true)
    expect(appRowFolded()).toBe(false)
  })

  it('a flagged row with no reference folds as before', () => {
    renderTurn({ mcp_app: true, mcp_app_lead: true }, false)
    expect(appRowFolded()).toBe(true)
  })
})
