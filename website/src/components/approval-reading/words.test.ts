import { describe, expect, it } from 'vitest'
import { confirmText, lossList, whyText } from './words'
import type { ApprovalReading } from './types'

const reading = (losses: { noun: string; count: number }[]): ApprovalReading =>
  ({ v: 1, ok: true, raw: '', why: '', steps: [], losses, unchecked: false })

describe('words of a loss', () => {
  it('words history, local changes and overwrites apart from deletions', () => {
    const kinds = ['remote_history', 'local_changes', 'overwrite']
    const then = kinds.map(noun => lossList([{ noun, count: 0 }], true))
    then.push(lossList([{ noun: 'overwrite', count: 2 }], true))
    expect(new Set(then).size).toBe(4)
    expect(then[3]).toContain('2')
    expect(lossList([{ noun: 'server', count: 1 }, { noun: 'overwrite', count: 2 }])).toContain('2')
  })

  it('totals more than two kinds only when every count is known', () => {
    const three = [{ noun: 'server', count: 1 }, { noun: 'disk', count: 2 }, { noun: 'bucket', count: 4 }]
    expect(confirmText(reading(three))).toContain('7')
    expect(confirmText(reading([three[0], three[1], { noun: 'bucket', count: 0 }]))).not.toContain('3')
    expect(confirmText(reading([]))).toBeNull()
    expect(confirmText(undefined)).toBeNull()
  })

  it('says why only when a rule made the card', () => {
    const said = ['soft_confirm', 'deny_override', 'rule'].map(whyText)
    expect(said.every(Boolean)).toBe(true)
    expect(new Set(said).size).toBe(3)
    expect(whyText('other')).toBe('')
  })
})
