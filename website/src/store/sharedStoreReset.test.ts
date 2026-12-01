import { describe, expect, it } from 'vitest'
import { store } from './index'
import { setActiveSlot } from './chatSlice'
import { runModuleStateResets } from '../lib/moduleStateReset'

describe('the shared store between tests', () => {
  it('a test opens a session', () => {
    store.dispatch(setActiveSlot('slot-left-open'))
    expect(store.getState().chat.activeSlot).toBe('slot-left-open')
  })

  it('the next test in the file starts from the initial state', () => {
    expect(store.getState().chat.activeSlot).not.toBe('slot-left-open')
  })

  // Deferred to #46162: the store cannot tell which test a dispatch came from, so a
  // thunk an earlier test left waiting still lands after the reset. This pins the gap
  // and turns red once #46162 fences it.
  it('KNOWN GAP (#46162): a thunk waiting across the reset still dispatches', async () => {
    let release!: () => void
    const waiting = new Promise<void>((resolve) => { release = resolve })
    void store.dispatch(async (dispatch) => {
      await waiting
      dispatch(setActiveSlot('from-an-earlier-test'))
    })
    runModuleStateResets()
    release()
    for (let turn = 0; turn < 5; turn++) await new Promise((resolve) => setTimeout(resolve, 0))
    expect(store.getState().chat.activeSlot).toBe('from-an-earlier-test')
  })
})
