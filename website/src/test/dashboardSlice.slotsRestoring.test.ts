/** A list the gateway labels partial while it restores chats after a start. */
import { describe, it, expect, vi } from 'vitest'
import reducer, {
  addSlotOptimistic, fetchSlots, removeSlotOptimistic, selectSlotListComplete, selectSlotListLoading, selectSlotListRestoring, selectSlotListWaiting,
  sseConnected, sseDisconnected, sseSlotListHolds, sseSlotPatch, sseSlots, sseSlotsPartial, sseSlotsRestoring,
} from '../store/dashboardSlice'
import type { ChatSlot } from '../types'

vi.mock('../api/client', () => ({ api: { chatSlots: vi.fn(), chatMode: vi.fn() } }))

const row = (key: string): ChatSlot => ({ key, title: key, messages: 1, running: false })
const [a, b, c] = ['chat-1', 'chat-2', 'chat-3'].map(row)
const initial = reducer(undefined, { type: '@@INIT' })
type State = typeof initial
const run = (state: State, ...actions: Parameters<typeof reducer>[1][]): State => actions.reduce(reducer, state)
const keys = (state: State) => state.slots.map(s => s.key)
/** What a list from a gateway that still restores sessions sets first (no count yet). */
const restoring = [sseSlotListHolds({ heldKeys: [], holdChannels: true }), sseSlotsPartial(true), sseSlotsRestoring([0, 0])]
/** A page that showed three chats before its gateway restarted. */
const reconnected = () => run(initial, sseSlotsPartial(false), sseSlots([a, b, c]), sseConnected())

describe('a partial slot list', () => {
  it('keeps the rows on screen that are not restored yet, until a complete list', () => {
    let state = run(reconnected(), ...restoring, sseSlots([b]))
    expect(keys(state).sort()).toEqual(['chat-1', 'chat-2', 'chat-3'])
    state = run(state, sseSlotsPartial(false), sseSlots([a, b]))
    expect(keys(state)).toEqual(['chat-1', 'chat-2'])
  })

  it('keeps them for a GET reply too', () => {
    const state = run(reconnected(), ...restoring, fetchSlots.fulfilled([b], 'r1'))
    expect(keys(state).sort()).toEqual(['chat-1', 'chat-2', 'chat-3'])
  })

  it('keeps them for a GET reply that lands before this socket sent its first list', () => {
    let state = run(reconnected(), fetchSlots.fulfilled([b], 'r1'))
    expect(keys(state).sort()).toEqual(['chat-1', 'chat-2', 'chat-3'])
    state = run(state, ...restoring, sseSlots([b]))
    expect(keys(state).sort()).toEqual(['chat-1', 'chat-2', 'chat-3'])
    state = run(state, sseSlotsPartial(false), sseSlotsRestoring(null), sseSlots([a, b]))
    expect(keys(state)).toEqual(['chat-1', 'chat-2'])
  })

  it('does not keep or bring back a chat closed here before this socket sent its first list', () => {
    const close = { arg: 'chat-3', requestId: 'close' }
    let state = run(reconnected(), fetchSlots.pending('r1'),
      { type: 'chat/deleteSlot/pending', meta: close }, removeSlotOptimistic('chat-3'))
    state = run(state, { type: 'chat/deleteSlot/fulfilled', payload: 'chat-3', meta: close })
    // One reply from before the close still lists it; the next one does not.
    state = run(state, fetchSlots.fulfilled([b, c], 'r1'))
    expect(keys(state).sort()).toEqual(['chat-1', 'chat-2'])
    state = run(state, fetchSlots.pending('r2'), fetchSlots.fulfilled([b], 'r2'))
    expect(keys(state).sort()).toEqual(['chat-1', 'chat-2'])
  })

  it('drops a chat the gateway says is removed before this socket sent its first list', () => {
    const state = run(reconnected(), fetchSlots.fulfilled([a, b, c], 'r1'),
      sseSlotPatch({ slots: [], removed: ['chat-3'] }), fetchSlots.fulfilled([b], 'r2'))
    expect(keys(state).sort()).toEqual(['chat-1', 'chat-2'])
  })

  it('keeps the rows of a complete list that arrived while an older GET was in flight', () => {
    let state = run(reconnected(), fetchSlots.pending('r1'), ...restoring, sseSlots([b]),
      sseSlotsPartial(false), sseSlotsRestoring(null), sseSlots([a, b, c]))
    // Removed after that list, so the late reply must not bring it back.
    state = run(state, sseSlotPatch({ slots: [], removed: ['chat-3'] }), fetchSlots.fulfilled([b], 'r1'))
    expect(keys(state).sort()).toEqual(['chat-1', 'chat-2'])
  })

  it('does not bring back a chat closed meanwhile', () => {
    const state = run(reconnected(), ...restoring, sseSlots([b]),
      sseSlotPatch({ slots: [], removed: ['chat-3'] }), sseSlots([b]))
    expect(keys(state).sort()).toEqual(['chat-1', 'chat-2'])
  })

  it('takes the restored row over the kept one', () => {
    const state = run(reconnected(), ...restoring, sseSlots([{ ...a, title: 'renamed' }]))
    expect(state.slots.find(s => s.key === 'chat-1')?.title).toBe('renamed')
    expect(keys(state)).toHaveLength(3)
  })

  it('keeps a chat made while the restore runs', () => {
    const state = run(initial, sseConnected(), ...restoring, sseSlots([a]), addSlotOptimistic(b), sseSlots([a]))
    expect(keys(state).sort()).toEqual(['chat-1', 'chat-2'])
  })
})

describe('the loading selectors', () => {
  const read = (state: State) => ({
    loading: selectSlotListLoading({ dashboard: state }),
    restoring: selectSlotListRestoring({ dashboard: state }),
    waiting: selectSlotListWaiting({ dashboard: state }),
    complete: selectSlotListComplete({ dashboard: state }),
  })

  it('load from the connect until the restore is through', () => {
    let state = run(initial, sseConnected())
    expect(read(state)).toEqual({ loading: true, restoring: false, waiting: true, complete: false })
    state = run(state, ...restoring, sseSlots([a]))
    expect(read(state)).toEqual({ loading: true, restoring: true, waiting: true, complete: false })
    state = run(state, sseSlotsRestoring([1, 3]), sseSlots([a, b]))
    expect(read(state)).toEqual({ loading: true, restoring: true, waiting: true, complete: false })
    state = run(state, sseSlotsRestoring([0, 0]), sseSlots([a, b, c]))
    expect(read(state)).toEqual({ loading: true, restoring: true, waiting: true, complete: false })
    state = run(state, sseSlotsPartial(false), sseSlotsRestoring(null), sseSlots([a, b, c]))
    expect(read(state)).toEqual({ loading: false, restoring: false, waiting: false, complete: true })
  })

  it('end with the restore when one chat could not be read or channels could not be listed', () => {
    const state = run(reconnected(), ...restoring, sseSlotsRestoring([2, 3]), sseSlots([a, b]),
      sseSlotListHolds({ heldKeys: ['chat-3'], holdChannels: true }), sseSlotsPartial(true), sseSlotsRestoring(null), sseSlots([a, b]))
    expect(state.slotsListPartial).toBe(true)
    expect(read(state)).toEqual({ loading: false, restoring: false, waiting: false, complete: true })
    expect(keys(state)).toEqual(['chat-1', 'chat-2'])
  })

  it('a list read over HTTP after a connect is not complete until the socket sends one', () => {
    let state = run(initial, sseConnected(), fetchSlots.fulfilled([a], 'r1'))
    expect(state.slotsLoaded).toBe(true)
    expect(read(state)).toEqual({ loading: true, restoring: true, waiting: true, complete: false })
    state = run(state, sseSlotsPartial(false), sseSlotsRestoring(null), sseSlots([a]))
    expect(read(state)).toEqual({ loading: false, restoring: false, waiting: false, complete: true })
  })

  it('a list read over HTTP before the first socket opens is not complete, unless that socket fails', () => {
    const state = run(initial, fetchSlots.fulfilled([a], 'r1'))
    expect(read(state)).toMatchObject({ restoring: true, waiting: true, complete: false })
    expect(read(run(state, sseDisconnected()))).toMatchObject({ restoring: false, waiting: false, complete: true })
  })

  it('a reconnect that keeps its rows does not read as loading', () => {
    expect(read(reconnected())).toEqual({ loading: false, restoring: false, waiting: true, complete: false })
  })

  it('a reconnect forgets the last count', () => {
    const state = run(initial, sseConnected(), ...restoring, sseSlotsRestoring([1, 3]), sseConnected())
    expect(state.slotsRestoring).toBeNull()
  })

  it('an unchanged count writes nothing', () => {
    const state = run(initial, sseSlotsRestoring([1, 3]))
    expect(reducer(state, sseSlotsRestoring([1, 3]))).toBe(state)
  })
})
