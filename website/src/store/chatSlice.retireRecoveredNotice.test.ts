import { describe, it, expect } from 'vitest'
import reducer, { appendMessage, retireRecoveredNotice } from '../store/chatSlice'

const SLOT = 'slot-r'
const TS = '2026-01-01T00:00:00.000Z'

function withNotices() {
  let state = reducer(undefined, { type: '@@INIT' })
  state = { ...state, activeSlot: SLOT }
  state = reducer(state, appendMessage({ role: 'notice', content: 'never confirmed', cls: '', ts: TS, meta: { recoveredNoticeFor: [['a', 'a2'], ['b']] } }))
  return reducer(state, appendMessage({ role: 'notice', content: 'unrelated', cls: '', ts: TS }))
}

describe('retireRecoveredNotice', () => {
  it('on the open chat, narrows the notice to the sends still owed and drops it with the last one', () => {
    let state = reducer(withNotices(), retireRecoveredNotice({ slot: SLOT, sendId: 'a2' }))
    expect(state.messages.map(m => [m.content, m.meta?.recoveredNoticeFor])).toEqual([['never confirmed', [['b']]], ['unrelated', undefined]])
    state = reducer(state, retireRecoveredNotice({ slot: SLOT, sendId: 'b' }))
    expect(state.messages.map(m => m.content)).toEqual(['unrelated'])
  })

  it('leaves every notice alone for a send none of them names', () => {
    const before = withNotices()
    expect(reducer(before, retireRecoveredNotice({ slot: SLOT, sendId: 'zz' })).messages).toEqual(before.messages)
  })
})
