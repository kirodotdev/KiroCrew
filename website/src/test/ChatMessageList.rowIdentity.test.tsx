/**
 * ChatMessageList's virtualized rows keep their identity across streaming flushes:
 * a flush that only grows the streaming row must not re-render the settled rows above
 * it, and a row appended below a settled row must still update that row (its footer
 * depends on what follows it).
 */
import { fireEvent, render } from '@testing-library/react'
import React from 'react'
import type { ChatMessage } from '../types'

const seen: { content: string; showFooter: boolean }[] = []
vi.mock('../pages/chat/AssistantMessage', () => ({
  default: (props: { content: string; showFooter: boolean }) => {
    seen.push({ content: props.content, showFooter: props.showFooter })
    return <div data-testid="assistant-message">{props.content}</div>
  },
}))
vi.mock('../pages/chat/UserMessage', () => ({
  default: (props: { content: string }) => <div data-testid="user-message">{props.content}</div>,
}))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <span>{content}</span>,
}))

import ChatMessageList from '../app-sdk/ChatMessageList'

function msg(role: string, content: string, ts: string): ChatMessage {
  return { role, content, cls: '', ts }
}

const q1 = msg('user', 'q1', '2026-01-01T00:00:01Z')
const a1 = msg('assistant', 'a1', '2026-01-01T00:00:02Z')
const q2 = msg('user', 'q2', '2026-01-01T00:00:03Z')
const rendersOf = (content: string) => seen.filter((s) => s.content === content).length
// Finished tool steps of one turn whose opener is above the loaded rows.
const toolSteps = (count: number) => Array.from({ length: count }, (_, n): ChatMessage => ({
  role: 'tool',
  content: `Tool: step${n}`,
  cls: '',
  ts: `2026-01-01T00:01:0${n}Z`,
  meta: { mid: `m${n}`, purpose: `step ${n}`, output: 'ok' },
}))
const transcript = { sessionId: 'test:row-identity' }

describe('ChatMessageList row identity across streaming flushes', () => {
  beforeEach(() => { seen.length = 0 })

  it('re-renders only the streaming row when a flush grows it', () => {
    const view = render(
      <ChatMessageList messages={[q1, a1, q2, msg('streaming', 'part', '')]} running transcript={transcript} />,
    )
    const settledBefore = rendersOf('a1')
    expect(settledBefore).toBeGreaterThan(0)
    // A flush: a NEW array, the settled messages are the same objects, only the
    // streaming row's content grew.
    view.rerender(
      <ChatMessageList messages={[q1, a1, q2, msg('streaming', 'part more', '')]} running transcript={transcript} />,
    )
    expect(rendersOf('part more')).toBeGreaterThan(0)
    expect(rendersOf('a1')).toBe(settledBefore)
  })

  it.each([
    ['indexed', { onDisplayItems: () => {} }],
    ['unindexed', {}],
  ])('keeps the %s unvirtualized streaming row mounted when a refetch rebuilds it', (_name, props) => {
    // A refetch hands back a new object for a server-built streaming row,
    // which carries no ts or clientTs to key it by.
    const view = render(<ChatMessageList messages={[q1, msg('streaming', 'part', '')]} running {...props} />)
    const node = view.getByText('part')
    view.rerender(<ChatMessageList messages={[q1, msg('streaming', 'part more', '')]} running {...props} />)
    expect(view.getByText('part more')).toBe(node)
  })

  it.each([
    ['indexed', { onDisplayItems: () => {} }],
    ['unindexed', {}],
  ])('keeps the %s unvirtualized rows mounted when earlier rows land above them', (_name, props) => {
    const a2 = msg('assistant', 'a2', '2026-01-01T00:00:04Z')
    const view = render(<ChatMessageList messages={[q2, a2]} {...props} />)
    const node = view.getByText('q2')
    view.rerender(<ChatMessageList messages={[q1, a1, q2, a2]} {...props} />)
    expect(view.getByText('q2')).toBe(node)
  })

  it.each([
    ['indexed', { onDisplayItems: () => {} }],
    ['unindexed', {}],
  ])('keeps a running turn mounted while its %s window slides forward', (_name, props) => {
    // The newest page of a long running turn: its opener is above the window,
    // and each refresh drops the oldest step as a new one arrives. Seven
    // finished tool steps, so the running fold holds the oldest two.
    const steps = toolSteps(8)
    const view = render(<ChatMessageList messages={steps.slice(0, 7)} running {...props} />)
    const node = view.getByText('step 3').closest('[data-fold-row]')
    expect(node).not.toBeNull()
    fireEvent.click(view.getByRole('button', { name: '2 earlier steps' }))
    expect(view.getByRole('button', { name: 'Hide earlier steps' })).toHaveAttribute('aria-expanded', 'true')
    view.rerender(<ChatMessageList messages={steps.slice(1, 8)} running {...props} />)
    expect(view.getByText('step 3').closest('[data-fold-row]')).toBe(node)
    expect(view.getByRole('button', { name: 'Hide earlier steps' })).toHaveAttribute('aria-expanded', 'true')
  })

  it.each([
    ['indexed', { onDisplayItems: () => {} }],
    ['unindexed', {}],
  ])("keeps a one-turn %s list's turn mounted when a row lands below it", (_name, props) => {
    // The newest page is all steps of one running turn; the person's follow-up
    // lands below it and closes it, with the step fold still open.
    const steps = toolSteps(7)
    const view = render(<ChatMessageList messages={steps} running {...props} />)
    const node = view.getByText('step 3').closest('[data-fold-row]')
    expect(node).not.toBeNull()
    fireEvent.click(view.getByRole('button', { name: '2 earlier steps' }))
    view.rerender(<ChatMessageList messages={[...steps, msg('user', 'next', '2026-01-01T00:02:00Z')]} running={false} {...props} />)
    expect(view.getByText('step 3').closest('[data-fold-row]')).toBe(node)
  })

  it.each([
    ['indexed', { onDisplayItems: () => {} }],
    ['unindexed', {}],
  ])("keeps an open %s top turn's fold with that turn when an earlier turn lands above it", (_name, props) => {
    // The newest page starts inside a turn; the older page lands the end of
    // the turn before it, then this turn's opener, above it.
    const steps = toolSteps(7)
    const earlier = Array.from({ length: 3 }, (_, n): ChatMessage => ({
      role: 'tool',
      content: `Tool: early${n}`,
      cls: '',
      ts: `2026-01-01T00:00:1${n}Z`,
      meta: { mid: `e${n}`, purpose: `early ${n}`, output: 'ok' },
    }))
    const opener: ChatMessage = { ...msg('user', 'go on', '2026-01-01T00:00:30Z'), meta: { mid: 'u1' } }
    const view = render(<ChatMessageList messages={steps} running {...props} />)
    const node = view.getByText('step 3').closest('[data-fold-row]')
    expect(node).not.toBeNull()
    fireEvent.click(view.getByRole('button', { name: '2 earlier steps' }))
    view.rerender(<ChatMessageList messages={[...earlier, opener, ...steps]} running {...props} />)
    expect(view.getByText('step 3').closest('[data-fold-row]')).toBe(node)
    expect(view.getByRole('button', { name: 'Hide earlier steps' })).toHaveAttribute('aria-expanded', 'true')
    expect(view.getByRole('button', { name: '3 tool calls' })).toHaveAttribute('aria-expanded', 'false')
  })

  it.each([
    ['indexed', { onDisplayItems: () => {} }],
    ['unindexed', {}],
  ])("keeps an open %s top turn's fold when its window slides as its streamed text settles", (_name, props) => {
    // One refresh drops the oldest step and replaces the server-built
    // streaming row, which carries no ts or clientTs, with the settled reply.
    const steps = toolSteps(7)
    const reply: ChatMessage = { ...msg('assistant', 'done', '2026-01-01T00:02:00Z'), meta: { mid: 'a1' } }
    const view = render(<ChatMessageList messages={[...steps, msg('streaming', 'done so far', '')]} running {...props} />)
    const node = view.getByText('step 3').closest('[data-fold-row]')
    expect(node).not.toBeNull()
    fireEvent.click(view.getByRole('button', { name: '2 earlier steps' }))
    view.rerender(<ChatMessageList messages={[...steps.slice(1), reply]} running {...props} />)
    expect(view.getByText('step 3').closest('[data-fold-row]')).toBe(node)
    expect(view.getByRole('button', { name: 'Hide earlier steps' })).toHaveAttribute('aria-expanded', 'true')
  })

  it('still updates a settled row when a row is appended below it', () => {
    const view = render(<ChatMessageList messages={[q1, a1]} running transcript={transcript} />)
    // Nothing follows a1 yet and the turn is running, so no footer.
    expect(seen.filter((s) => s.content === 'a1').pop()?.showFooter).toBe(false)
    view.rerender(<ChatMessageList messages={[q1, a1, q2]} running transcript={transcript} />)
    // A user row now follows a1: its reply is finished and the footer shows.
    expect(seen.filter((s) => s.content === 'a1').pop()?.showFooter).toBe(true)
  })
})
