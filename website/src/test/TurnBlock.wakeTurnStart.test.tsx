/**
 * A turn the agent started for a background task writes no prompt row. The
 * display grouping splits it from the turn above at its first row and marks
 * the turn object; TurnBlock draws its divider above every row, outside any
 * fold, so a tool-first or reasoning-first wake turn keeps it once it ends.
 * With the preview off nothing is drawn, and an agent-started turn that names
 * no background-task reason (a Claude Code task notification) is left as on main.
 */
import { afterEach, describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import TurnBlock from '../pages/chat/TurnBlock'
import { groupDisplayItems } from '../pages/chat/groupDisplayItems'
import type { DisplayItem, TurnItem } from '../pages/chat/types'
import type { ChatMessage } from '../types'
import { BACKGROUND_TASKS_PREVIEW_KEY } from '../pages/chat/backgroundTasks/preview'

const renderItem = (it: TurnItem, i: number) => (
  <div data-testid={`item-${i}`}>{it.kind === 'single' ? it.msg.content : 'group'}</div>
)

const row = (role: string, content: string, meta?: Record<string, unknown>): ChatMessage => ({ role, content, cls: '', ts: content, meta })
const wake = { origin: { kind: 'agent', reason: 'job_end', task_id: 't1' } }

/** The person's turn, then a wake turn that thinks, calls a tool and replies. */
const transcript = (originMeta: Record<string, unknown> = wake): ChatMessage[] => [
  row('user', 'run the tests in the background'),
  row('tool', 'Tool: pytest', { tool_call_id: 'a' }),
  row('assistant', 'Running in the background.', { turn_stats: { credits: 0.5 } }),
  row('thinking', 'The tests ended; look at the failures.'),
  row('tool', 'Tool: pytest -k resume', { tool_call_id: 'b' }),
  row('assistant', 'Three tests failed.', { ...originMeta, turn_stats: { credits: 0.26 } }),
]

const turns = (msgs: ChatMessage[], backgroundTasks = true) => groupDisplayItems(msgs, { backgroundTasks }).turns.filter((t): t is Extract<DisplayItem, { kind: 'turn' }> => t.kind === 'turn')

describe('a turn the agent started for a background task', () => {
  afterEach(() => { localStorage.clear() })

  it('is split from the turn above at its first row, reasoning included', () => {
    const [mine, theirs, ...rest] = turns(transcript())
    expect(rest).toHaveLength(0)
    expect(mine.wake).toBeUndefined()
    expect(mine.items.map(it => (it.kind === 'single' ? it.msg.content : 'group'))).not.toContain('The tests ended; look at the failures.')
    expect(theirs.wake).toMatchObject({ reason: 'job_end', taskId: 't1', credits: 0.26 })
    expect(theirs.items[0].kind === 'single' ? theirs.items[0].msg.role : theirs.items[0].msgs[0].role).toBe('thinking')
  })

  it('marks a wake turn the loaded history window opens inside', () => {
    const msgs = [row('tool', 'pytest'), row('assistant', 'Tests failed.', { ...wake, turn_stats: { credits: 0.26 } })]
    const [only] = turns(msgs)
    expect(only.wake).toMatchObject({ reason: 'job_end', credits: 0.26 })
    expect(only.items).toHaveLength(2)
  })

  it('is its own turn even when it is only a reply', () => {
    const msgs = [row('user', 'hi'), row('assistant', 'hello', { turn_stats: {} }), row('assistant', 'The build finished.', { ...wake, turn_stats: { credits: 0.1 } })]
    const wakeTurn = turns(msgs).find(t => t.wake)
    expect(wakeTurn?.items).toHaveLength(1)
  })

  it('splits the agent turn off once its reply names the origin', () => {
    // Before the reply, nothing says the rows are the agent's: they stay above.
    expect(turns(transcript().slice(0, 5))).toHaveLength(1)
    const after = turns(transcript())
    expect(after).toHaveLength(2)
    expect(after[1].wake).toMatchObject({ reason: 'job_end' })
  })

  it('draws one divider when a system notice sits between the previous reply and the announcement', () => {
    const live = { origin: { reason: 'job_end' as const, taskId: 't1', credits: null }, afterTs: 'Context compacted' }
    const msgs = [
      ...transcript().slice(0, 3),
      row('assistant', 'Context compacted', { kind: 'compaction' }),
      row('thinking', 'Looking.'), row('tool', 'Tool: cat log', { tool_call_id: 'c' }),
      row('assistant', 'Reading the log.', wake),
    ]
    const theirs = groupDisplayItems(msgs, { backgroundTasks: true, liveWake: live }).turns.filter(t => (t as { wake?: unknown }).wake)
    expect(theirs).toHaveLength(1)
  })

  it('draws the divider below a steer sent before the wake turn\'s first row', () => {
    const live = { origin: { reason: 'job_end' as const, taskId: 't1', credits: null }, afterTs: 'Running in the background.' }
    const msgs = [...transcript().slice(0, 3), { ...row('user', 'also check the logs'), meta: { steer: true } }, row('thinking', 'Looking.'), row('tool', 'Tool: cat log', { tool_call_id: 'c' })]
    const theirs = groupDisplayItems(msgs, { backgroundTasks: true, liveWake: live }).turns.filter((t): t is Extract<DisplayItem, { kind: 'turn' }> => t.kind === 'turn' && !!t.wake)
    expect(theirs).toHaveLength(1)
    expect(theirs[0].items[0].kind === 'single' ? theirs[0].items[0].msg.role : 'group').toBe('thinking')
  })

  it('draws one divider for a running wake turn announced before the history loaded, after its first reply', () => {
    const cold = { origin: { reason: 'job_end' as const, taskId: 't1', credits: null }, afterTs: null }
    const msgs = [...transcript().slice(0, 5), row('assistant', 'Looking.', wake), row('tool', 'Tool: cat log', { tool_call_id: 'c' })]
    const dividers = groupDisplayItems(msgs, { backgroundTasks: true, liveWake: cold }).turns.filter(t => (t as { wake?: unknown }).wake)
    expect(dividers).toHaveLength(1)
  })

  it('splits a running wake turn off before its reply, once background_wake_turn announced it', () => {
    // Announced after the person's three rows; `row` uses the content as `ts`.
    const live = { origin: { reason: 'job_end' as const, taskId: 't1', credits: null }, afterTs: 'Running in the background.' }
    const running = transcript().slice(0, 5)
    expect(groupDisplayItems(running, { backgroundTasks: true }).turns.filter(t => t.kind === 'turn').some(t => (t as { wake?: unknown }).wake)).toBe(false)
    const split = groupDisplayItems(running, { backgroundTasks: true, liveWake: live }).turns.filter((t): t is Extract<DisplayItem, { kind: 'turn' }> => t.kind === 'turn')
    const theirs = split.find(t => t.wake)
    expect(theirs?.wake).toMatchObject({ reason: 'job_end', taskId: 't1' })
    expect(theirs?.items[0].kind === 'single' ? theirs.items[0].msg.role : 'group').toBe('thinking')
    // Once the reply lands, the same row still starts it, once, with its credits.
    const done = groupDisplayItems(transcript(), { backgroundTasks: true, liveWake: live }).turns.filter((t): t is Extract<DisplayItem, { kind: 'turn' }> => t.kind === 'turn' && !!t.wake)
    expect(done).toHaveLength(1)
    expect(done[0].wake).toMatchObject({ credits: 0.26 })
    // A prompt after the announcement opened that turn: it is not claimed.
    const prompt = [...transcript().slice(0, 3), row('user', 'another question'), row('tool', 'Tool: ls', { tool_call_id: 'c' })]
    expect(groupDisplayItems(prompt, { backgroundTasks: true, liveWake: live }).turns.some(t => (t as { wake?: unknown }).wake)).toBe(false)
  })

  it('keeps a stopped turn\'s tool rows after its last reply in that turn', () => {
    // The stats land on the last reply; the tool call after it is the same turn's.
    const msgs = [row('user', 'run it'), row('assistant', 'Starting.', { turn_stats: { credits: 0.1 } }), row('tool', 'Tool: pytest', { tool_call_id: 'a' })]
    expect(turns(msgs)).toHaveLength(1)
  })

  it('does not split an agent turn that names no background-task reason', () => {
    const t = turns(transcript({ origin: { kind: 'agent' } }))
    expect(t).toHaveLength(1)
    expect(t.some(x => x.wake)).toBe(false)
  })

  it('groups as on main while the preview is off', () => {
    const t = turns(transcript(), false)
    expect(t).toHaveLength(1)
    expect(t[0].wake).toBeUndefined()
  })

  it('draws its divider above every row, outside the fold, while the preview is on', () => {
    localStorage.setItem(BACKGROUND_TASKS_PREVIEW_KEY, '1')
    const theirs = turns(transcript())[1]
    const { container } = render(<TurnBlock turn={theirs} renderItem={renderItem} collapseAll={true} />)
    const divider = screen.getByTestId('wake-turn-divider')
    expect(divider.closest('[data-collapsed="true"]')).toBeNull()
    expect(divider.textContent).toContain('Background task finished, Kiro continued')
    // The divider comes before the turn's first row in the document.
    const first = container.querySelector('[data-testid^="item-"]')
    expect(first && divider.compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('draws no divider while the preview is off', () => {
    const theirs = turns(transcript())[1]
    render(<TurnBlock turn={theirs} renderItem={renderItem} collapseAll={true} />)
    expect(screen.queryByTestId('wake-turn-divider')).toBeNull()
  })
})
