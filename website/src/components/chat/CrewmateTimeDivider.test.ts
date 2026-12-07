import { isValidElement, type ReactElement } from 'react'
import { describe, expect, it, vi } from 'vitest'
import type { ChatMessage } from '../../types'
import type { MessageRenderContext } from '../../app-sdk/messageRenderers'
import { opensTimeGroup, TIME_BREAK_MS, withTimeBreak } from './CrewmateTimeDivider'

const at = (iso: string | undefined, role: ChatMessage['role'] = 'assistant'): ChatMessage =>
  ({ role, content: 'x', ts: iso } as ChatMessage)

const plus = (iso: string, ms: number) => new Date(new Date(iso).getTime() + ms).toISOString()

describe('opensTimeGroup', () => {
  const t0 = '2026-12-05T16:20:00.000Z'

  it('opens a group on the first timed message', () => {
    expect(opensTimeGroup([at(t0)], 0)).toBe(true)
  })

  it('shares the line with a message less than the break after the one above', () => {
    const rows = [at(t0, 'user'), at(plus(t0, TIME_BREAK_MS - 1))]
    expect(opensTimeGroup(rows, 1)).toBe(false)
  })

  it('opens a new group at exactly the break', () => {
    const rows = [at(t0, 'user'), at(plus(t0, TIME_BREAK_MS))]
    expect(opensTimeGroup(rows, 1)).toBe(true)
  })

  it('opens a new group on another day, even when close in time', () => {
    const late = new Date(2026, 11, 5, 23, 59, 0).toISOString()
    const early = new Date(2026, 11, 6, 0, 1, 0).toISOString()
    expect(opensTimeGroup([at(late), at(early)], 1)).toBe(true)
  })

  it('skips rows with no time when looking back', () => {
    const rows = [at(t0), at(undefined), at(plus(t0, 60_000))]
    expect(opensTimeGroup(rows, 2)).toBe(false)
  })

  it.each([
    ['an error row', { role: 'error', content: 'boom' }],
    ['the stop card', { role: 'system', content: '', kind: 'stop_event' }],
    ['the browser card', { role: 'crewmate_browser_live', content: '' }],
    ['a say-nothing reply', { role: 'assistant', content: '\u200b' }],
  ])('looks back past %s, which draws no time line', (_name, row) => {
    const between = { ...row, ts: plus(t0, 29 * 60_000) } as unknown as ChatMessage
    const rows = [at(t0, 'user'), between, at(plus(t0, 30 * 60_000))]
    expect(opensTimeGroup(rows, 2)).toBe(true)
  })

  it('never opens a group on a row with no time', () => {
    expect(opensTimeGroup([at(t0), at(undefined)], 1)).toBe(false)
  })
})

describe('withTimeBreak', () => {
  const t0 = '2026-12-05T16:20:00.000Z'

  it('draws the line in its own plain row, not the message row', () => {
    // The message row (`ctx.row`) carries the jump ring, `data-jump-target`
    // and the quote-mark ref; the line must carry none of them, or a jump
    // would highlight and scroll to the line instead of the message.
    const row = vi.fn()
    const m = at(t0)
    const ctx = { messages: [m], index: 0, key: 'k', row } as unknown as MessageRenderContext
    const out = withTimeBreak(m, ctx, 'message')
    expect(row).not.toHaveBeenCalled()
    expect(isValidElement(out)).toBe(true)
    const [line, node] = (out as ReactElement<{ children: unknown[] }>).props.children as [ReactElement<Record<string, unknown>>, unknown]
    expect(node).toBe('message')
    expect(line.key).toBe('k:time')
    expect(line.props['data-jump-target']).toBeUndefined()
    expect(line.props.className).toBe('px-4 w-full')
    expect((line as unknown as { ref: unknown }).ref).toBeNull()
  })

  it('returns the node unchanged when the row does not open a group', () => {
    const rows = [at(t0, 'user'), at(plus(t0, 60_000))]
    const ctx = { messages: rows, index: 1, key: 'k', row: vi.fn() } as unknown as MessageRenderContext
    expect(withTimeBreak(rows[1], ctx, 'message')).toBe('message')
  })
})
