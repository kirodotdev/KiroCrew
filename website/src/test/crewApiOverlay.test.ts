/**
 * The line-up of Crew API chat items with the `/api` rows (`store/chat/crewApiOverlay`).
 *
 * The `/api` rows are always the rows drawn. An item only confirms the row it lines
 * up with; a text that differs leaves that row as `/api` drew it and is counted, and
 * a kind, role or tool name that does not line up keeps the whole page on `/api`.
 */
import { describe, it, expect } from 'vitest'
import type { ChatMessage } from '../types'
import type { CrewChatItem } from '../api/client/chatCrewApi'
import {
  crewApiOverlayCounters, expectedItems, lineUp, overlayRows,
} from '../store/chat/crewApiOverlay'

const row = (role: string, content: string, meta: Record<string, unknown> = {}): ChatMessage =>
  ({ role, content, cls: '', ts: '2026-12-17T00:00:00Z', meta: { mid: `m-${role}-${content}`, ...meta } }) as ChatMessage

const user = (text: string) => row('user', text)
const reply = (text: string) => row('assistant', text)
const tool = (title: string, id: string | null, meta: Record<string, unknown> = {}) =>
  row('tool', `Tool: ${title}`, { ...(id ? { tool_call_id: id } : {}), ...meta })

const msgItem = (role: string, text: string): CrewChatItem =>
  ({ type: 'message', role, content: [{ text }] })
const callItem = (name: string, rest: Partial<CrewChatItem> = {}): CrewChatItem =>
  ({ type: 'mcp_call', server_label: 'builtin', name, arguments: '', output: null, error: null, ...rest })

const page = (items: CrewChatItem[], hasMore = false) => ({ items, hasMore })

describe('expectedItems: the client twin of the server items', () => {
  it('one item for a call over three rows and its Approved: sibling', () => {
    const rows = [
      user('run it'),
      tool('shell', 'c1', { tool_name: 'shell', input: 'ls' }),
      row('tool', 'Approved: shell', { tool_call_id: 'c1' }),
      tool('shell', 'c1', { tool_name: 'shell', input: 'ls -la' }),
      tool('shell', 'c1', { tool_name: 'shell', output: 'a\nb' }),
      reply('done'),
    ]
    expect(expectedItems(rows)).toEqual([
      { kind: 'message', role: 'user', text: 'run it' },
      { kind: 'tool', server: 'builtin', name: 'shell', args: 'ls -la', output: 'a\nb', error: null },
      { kind: 'message', role: 'assistant', text: 'done' },
    ])
  })

  it('a Refused: row with the call id joins the call; one without is its own item', () => {
    const rows = [
      user('go'),
      tool('write', 'c1', { tool_name: 'write' }),
      row('tool', 'Refused: write — not allowed', { tool_call_id: 'c1' }),
      row('tool', 'Refused: delete — not allowed'),
    ]
    expect(expectedItems(rows)).toEqual([
      { kind: 'message', role: 'user', text: 'go' },
      { kind: 'tool', server: 'builtin', name: 'write', args: '', output: null, error: 'write — not allowed' },
      { kind: 'tool', server: 'builtin', name: 'delete — not allowed', args: '', output: null, error: 'delete — not allowed' },
    ])
  })

  it('a call id reused in a later turn is another call', () => {
    const rows = [
      user('one'), tool('read', 'c1', { tool_name: 'read' }),
      user('two'), tool('read', 'c1', { tool_name: 'read' }),
    ]
    expect(expectedItems(rows).filter(x => x.kind === 'tool')).toHaveLength(2)
  })

  it('a nudge row opens a turn: a call id it reuses is another call', () => {
    const rows = [
      user('one'), tool('read', 'c1', { tool_name: 'read', output: 'old' }),
      row('nudge', 'wake: check the build'), tool('read', 'c1', { tool_name: 'read', output: 'new' }),
    ]
    expect(expectedItems(rows).filter(x => x.kind === 'tool')).toEqual([
      { kind: 'tool', server: 'builtin', name: 'read', args: '', output: 'old', error: null },
      { kind: 'tool', server: 'builtin', name: 'read', args: '', output: 'new', error: null },
    ])
  })

  it('the MCP server names the call; the agent\'s own tools are builtin', () => {
    const [entry] = expectedItems([tool('search', 'c1', { tool_name: 'search', mcp_server: 'docs' })])
    expect(entry).toMatchObject({ kind: 'tool', server: 'docs', name: 'search' })
  })
})

describe('lineUp', () => {
  const rows = [user('hi'), tool('shell', 'c1', { tool_name: 'shell', input: 'ls', output: 'x' }), reply('ok')]
  const items = [msgItem('user', 'hi'), callItem('shell', { arguments: 'ls', output: 'x' }), msgItem('assistant', 'ok')]

  it('items equal to the rows line up with nothing counted', () => {
    expect(lineUp(expectedItems(rows), false, page(items))).toEqual({ rows: 3, text: 0, tool: 0, structure: false })
  })

  it('a text that differs is counted and the other rows still line up', () => {
    const changed = [items[0], items[1], msgItem('assistant', 'ok, redacted')]
    expect(lineUp(expectedItems(rows), false, page(changed))).toEqual({ rows: 2, text: 1, tool: 0, structure: false })
  })

  it('a tool output that differs is counted as tool', () => {
    const changed = [items[0], callItem('shell', { arguments: 'ls', output: 'y' }), items[2]]
    expect(lineUp(expectedItems(rows), false, page(changed))).toMatchObject({ rows: 2, tool: 1, structure: false })
  })

  it('an extra item fails the line-up', () => {
    expect(lineUp(expectedItems(rows), false, page([msgItem('user', 'older'), ...items])).structure).toBe(true)
  })

  it('a missing tool item fails the line-up', () => {
    expect(lineUp(expectedItems(rows), false, page([items[0], items[2]])).structure).toBe(true)
  })

  it('a different tool name fails the line-up', () => {
    const changed = [items[0], callItem('python', { arguments: 'ls', output: 'x' }), items[2]]
    expect(lineUp(expectedItems(rows), false, page(changed)).structure).toBe(true)
  })

  it('a row the server lists no item for (a notice) is skipped', () => {
    const withNotice = [rows[0], rows[1], reply('Context compacted.'), rows[2]]
    expect(lineUp(expectedItems(withNotice), false, page(items))).toEqual({ rows: 3, text: 0, tool: 0, structure: false })
  })

  it('older items past the rows page are outside the overlay when the rows have older pages', () => {
    const older = [msgItem('user', 'older'), msgItem('assistant', 'older reply'), ...items]
    expect(lineUp(expectedItems(rows), true, page(older))).toEqual({ rows: 3, text: 0, tool: 0, structure: false })
  })

  it('older rows past the items page are outside the overlay when the items have older pages', () => {
    const more = [user('older'), tool('read', 'c0', { tool_name: 'read' }), ...rows]
    expect(lineUp(expectedItems(more), false, page(items, true))).toEqual({ rows: 3, text: 0, tool: 0, structure: false })
  })
})

describe('overlayRows', () => {
  const rows = [user('hi'), reply('ok')]

  it('counts a lined-up page and leaves the /api rows as they are', () => {
    const before = rows.map(r => ({ ...r }))
    overlayRows('chat_1', rows, false, false, page([msgItem('user', 'hi'), msgItem('assistant', 'ok')]))
    expect(rows).toEqual(before)
    expect(crewApiOverlayCounters()).toEqual({ pages: 1, rows: 2, text: 0, tool: 0, structure: 0 })
  })

  it('a text that differs leaves the /api text and counts text', () => {
    overlayRows('chat_1', rows, false, false, page([msgItem('user', 'hi'), msgItem('assistant', 'OK')]))
    expect(rows[1].content).toBe('ok')
    expect(crewApiOverlayCounters()).toMatchObject({ pages: 1, rows: 1, text: 1, structure: 0 })
  })

  it('a line-up that fails counts structure', () => {
    overlayRows('chat_1', rows, false, false, page([callItem('shell'), msgItem('user', 'hi'), msgItem('assistant', 'ok')]))
    expect(crewApiOverlayCounters()).toMatchObject({ pages: 0, structure: 1 })
  })

  it('a running chat is not checked: every counter stays at zero', () => {
    const running = [user('hi'), reply('ok'), user('next'), reply('still writing')]
    overlayRows('chat_1', running, true, false, page([msgItem('user', 'hi'), msgItem('assistant', 'ok'), msgItem('user', 'next')]))
    overlayRows('chat_1', running, true, false, page([callItem('shell')]))
    expect(crewApiOverlayCounters()).toEqual({ pages: 0, rows: 0, text: 0, tool: 0, structure: 0 })
  })

  it('no items page: nothing is counted', () => {
    overlayRows('chat_1', rows, false, false, null)
    expect(crewApiOverlayCounters()).toEqual({ pages: 0, rows: 0, text: 0, tool: 0, structure: 0 })
  })
})
