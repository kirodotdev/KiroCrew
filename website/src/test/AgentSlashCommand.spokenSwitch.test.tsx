/**
 * A typed `/agent <name>` is confirmed aloud by the switch line the route
 * appends and marks `announced`, spoken alone as a status. The line is a
 * `session_switch` notice, so the transcript never speaks it as a reply, and a
 * switch nobody typed (the picker's boundary row) stays silent.
 */
import { describe, it, expect } from 'vitest'
import { renderHook } from '@testing-library/react'

import { useTranscriptAnnouncement, type PriorRow } from '../hooks/useTranscriptAnnouncement'

const SLOT = 'chat-1'
const YOU = { speaker: 'You', own: true }

type Row = { role: string; content: string; meta?: Record<string, unknown> }
const reply: Row = { role: 'assistant', content: 'The task is complete.', meta: { mid: 'a1' } }
const typedSwitch = (mid: string, agent = 'fable'): Row =>
  ({ role: 'assistant', content: `Switched to agent: ${agent}`, meta: { mid, kind: 'session_switch', announced: true } })
const pickerSwitch = (mid: string, agent = 'fable'): Row =>
  ({ role: 'assistant', content: `Switched to agent: ${agent}`, meta: { mid, kind: 'session_switch' } })

function transcript(rows: Row[] = [reply], running = false) {
  return renderHook(
    ({ rows, running }: { rows: Row[]; running: boolean }) =>
      useTranscriptAnnouncement(rows[rows.length - 1], running, undefined, SLOT, [], rows.length, YOU, true).announcement,
    { initialProps: { rows, running } },
  )
}

describe('a typed /agent switch is spoken as a status', () => {
  it('speaks the announced switch line alone, never as a reply', () => {
    const { result, rerender } = transcript()
    rerender({ rows: [reply, typedSwitch('s1')], running: false })
    expect(result.current).toBe('Switched to agent: fable')
  })

  it('keeps the picker switch line silent', () => {
    const { result, rerender } = transcript()
    rerender({ rows: [reply, pickerSwitch('s1')], running: false })
    expect(result.current).toBe('')
  })

  it('speaks the typed line after a picker line, and each of two typed lines', () => {
    const { result, rerender } = transcript()
    rerender({ rows: [reply, pickerSwitch('s1', 'ada')], running: false })
    expect(result.current).toBe('')
    rerender({ rows: [reply, pickerSwitch('s1', 'ada'), typedSwitch('s2', 'bo')], running: false })
    expect(result.current).toBe('Switched to agent: bo')
    rerender({ rows: [reply, pickerSwitch('s1', 'ada'), typedSwitch('s2', 'bo'), typedSwitch('s3', 'cy')], running: false })
    expect(result.current).toBe('Switched to agent: cy')
  })

  it('speaks a user row carrying the mark as that user\'s message, not as a status', () => {
    const ann = { speaker: 'Ann', own: false }
    const marked: Row = { role: 'user', content: 'Switched to agent: fable', meta: { mid: 'u2', kind: 'session_switch', announced: true } }
    const { result, rerender } = renderHook(
      ({ rows }: { rows: Row[] }) => useTranscriptAnnouncement(rows[rows.length - 1], false, undefined, SLOT, [], rows.length, ann, true).announcement,
      { initialProps: { rows: [reply] } },
    )
    rerender({ rows: [reply, marked] })
    expect(result.current).toBe('Ann: Switched to agent: fable')
  })

  it('speaks an announced line that a poll brings above the tail', () => {
    const next: Row = { role: 'user', content: 'thanks', meta: { mid: 'u3' } }
    const prior = (rows: Row[]): PriorRow[] => rows.slice(0, -1).map(row => ({ row, speaker: YOU }))
    const { result, rerender } = renderHook(
      ({ rows }: { rows: Row[] }) =>
        useTranscriptAnnouncement(rows[rows.length - 1], false, undefined, SLOT, undefined, rows.length, YOU, true, prior(rows)).announcement,
      { initialProps: { rows: [reply] } },
    )
    rerender({ rows: [reply, typedSwitch('s1'), next] })
    expect(result.current).toBe('Switched to agent: fable')
  })

  it('does not speak an announced line in the loaded transcript', () => {
    const { result } = transcript([reply, typedSwitch('s1')])
    expect(result.current).toBe('')
  })

  it('does not speak an announced line loaded while a turn runs, once a poll brings a row below it', () => {
    const prior = (rows: Row[]): PriorRow[] => rows.slice(0, -1).map(row => ({ row, speaker: YOU }))
    const afterPoll = (below: Row, running: boolean) => {
      const { result, rerender } = renderHook(
        ({ rows, running }: { rows: Row[]; running: boolean }) =>
          useTranscriptAnnouncement(rows[rows.length - 1], running, undefined, SLOT, undefined, rows.length, YOU, true, prior(rows)).announcement,
        { initialProps: { rows: [reply, typedSwitch('s1')], running: true } },
      )
      rerender({ rows: [reply, typedSwitch('s1'), below], running })
      return result.current
    }
    expect(afterPoll({ role: 'streaming', content: 'Working on it', meta: { mid: 'a2' } }, true)).toBe('')
    expect(afterPoll({ role: 'assistant', content: 'A new answer.', meta: { mid: 'a2' } }, false)).not.toContain('Switched to agent')
  })
})
