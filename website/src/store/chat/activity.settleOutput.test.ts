import { expect, it, onTestFinished, vi } from 'vitest'
import type { ToolActivity } from '../../types'
import { settleToolLogFromRows } from './activity'

function settled(over: Partial<ToolActivity>, output: string, readAt = 10): ToolActivity {
  const e: ToolActivity = { type: 'tool', text: 'x', tool_call_id: 'tc', ts: 1, created_at: 1, output: 'a', output_at: 5, output_partial: true, ...over }
  settleToolLogFromRows([e], [{ role: 'tool', content: 'Tool: x', cls: '', meta: { tool_call_id: 'tc', output } }], readAt)
  return e
}

it('gives a running call the output it printed while its slot was not watched', () => {
  onTestFinished(() => { vi.useRealTimers() })
  vi.useFakeTimers({ now: 20 })
  expect(settled({}, 'a b')).toMatchObject({ output: 'a b', output_partial: true, output_at: 20 })
  expect(settled({}, 'a').output_at).toBe(5)
  // A frame newer than the read, or a call that is over, keeps its own output.
  expect(settled({}, 'old', 4).output).toBe('a')
  expect(settled({ output_partial: false }, 'old').output).toBe('a')
  expect(settled({ turn_ended: true }, 'old').output).toBe('a')
})
