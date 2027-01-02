/** The short session list: drawn after the shell's first paint, replaced row by row by the
 *  socket's own list, and read over HTTP only when no socket list comes. */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { QueryClient } from '@tanstack/react-query'
import reducer, {
  addSlotOptimistic, fetchSlots, removeSlotOptimistic, selectSlotListComplete, selectSlotListLoading, selectSlotListWaiting,
  sseConnected, sseSlotListHolds, sseSlotPatch, sseSlots, sseSlotsPartial, sseSlotsRestoring,
} from '../store/dashboardSlice'
import { applyShortList, shortListComing, shortListSettled } from '../store/dashboard/shortList'
import { PARTIAL_LIST_HOLD_MS, SLOT_LIST_FALLBACK_MS, armSlotListFallback, askShortListAgain, boundHeldList, showShortList } from '../store/shortList'
import type { AppStore } from '../store'
import { createTestStore } from './helpers'
// The socket hook gives the short list its badges.
import '../hooks/useWebSocket'
import { api } from '../api/client'
import { refreshOnce } from '../api/refreshOnce'
import { installSessionExpiryHandler } from '../api/sessionExpirySignal'
import type { ChatFolder, ChatSlot } from '../types'

/** The page's store: a new one for each test, as each is a page of its own. */
const page = vi.hoisted(() => ({ store: null as unknown as AppStore }))
vi.mock('../store', async (importOriginal) => ({ ...await importOriginal<typeof import('../store')>(), get store() { return page.store } }))
vi.mock('../api/client', () => ({ api: { chatSlots: vi.fn(), chatShortList: vi.fn(), chatMode: vi.fn() } }))

const row = (key: string, over: Partial<ChatSlot> = {}): ChatSlot => ({ key, title: key, messages: 1, running: false, ...over })
const [a, b, c] = ['chat-1', 'chat-2', 'chat-3'].map(key => row(key))
const saved = (...rows: ChatSlot[]) => rows.map(r => ({ ...r, restoring: true as const }))
const initial = reducer(undefined, { type: '@@INIT' })
type State = typeof initial
const run = (state: State, ...actions: Parameters<typeof reducer>[1][]): State => actions.reduce(reducer, state)
const keys = (state: State) => state.slots.map(s => s.key)
const short = (rows: ChatSlot[], partial = false) => applyShortList({ rows, partial })
/** What a list from a gateway that still restores sessions sets first. */
const restoring = [sseSlotListHolds({ heldKeys: [], holdChannels: true }), sseSlotsPartial(true), sseSlotsRestoring([0, 3])]
const complete = [sseSlotListHolds({ heldKeys: [], holdChannels: false }), sseSlotsPartial(false), sseSlotsRestoring(null)]

describe('a short list', () => {
  it('puts every row on screen and still counts as no list', () => {
    const state = run(initial, short(saved(a, b, c)))
    expect(keys(state)).toEqual(['chat-1', 'chat-2', 'chat-3'])
    expect(state.slotsLoaded).toBe(false)
    expect(state.slotsGeneration).toBe(0)
    expect(selectSlotListComplete({ dashboard: state })).toBe(false)
    expect(selectSlotListWaiting({ dashboard: state })).toBe(true)
  })

  it('gives each row up to the live one through a restore, and loses none on the way', () => {
    let state = run(initial, short(saved(a, b, c)), sseConnected(), ...restoring, sseSlots([]))
    expect(keys(state)).toEqual(['chat-1', 'chat-2', 'chat-3'])
    state = run(state, sseSlots([row('chat-2', { running: true })]))
    expect(keys(state).sort()).toEqual(['chat-1', 'chat-2', 'chat-3'])
    expect(state.slots.find(s => s.key === 'chat-2')).toEqual(row('chat-2', { running: true }))
    state = run(state, ...complete, sseSlots([b, a, c]))
    expect(state.slots).toEqual([b, a, c])
  })

  it('drops what the first complete list leaves out', () => {
    const state = run(initial, short(saved(a, b, c)), sseConnected(), ...complete, sseSlots([a]))
    expect(keys(state)).toEqual(['chat-1'])
  })

  it('fills gaps only: a row that is there, or being closed, or gone stays as it is', () => {
    const live = row('chat-1', { title: 'live', running: true })
    let state = run(initial, sseConnected(), ...restoring, sseSlots([live]), addSlotOptimistic(b),
      { type: 'chat/deleteSlot/pending', meta: { arg: 'chat-2', requestId: 'close' } }, removeSlotOptimistic('chat-2'),
      sseSlotPatch({ slots: [], removed: ['chat-3'] }))
    state = run(state, short(saved(a, b, c, row('chat-4'))))
    expect(state.slots.map(s => [s.key, s.title])).toEqual([['chat-1', 'live'], ['chat-4', 'chat-4']])
  })

  it('is ignored once a complete list has landed, also after the socket drops', () => {
    let state = run(initial, sseConnected(), ...complete, sseSlots([a]), short(saved(a, b)))
    expect(keys(state)).toEqual(['chat-1'])
    state = run(state, sseConnected(), short(saved(a, b)))
    expect(keys(state)).toEqual(['chat-1'])
  })

  it('outlasts a list read over HTTP, which says nothing about whether it is whole', () => {
    const state = run(initial, short(saved(a, b)), fetchSlots.fulfilled([a], 'r1'))
    expect(keys(state).sort()).toEqual(['chat-1', 'chat-2'])
  })

  it('ends the loading look only when it names every chat', () => {
    const loading = (state: State) => selectSlotListLoading({ dashboard: state })
    expect(loading(run(initial, short(saved(a)), sseConnected(), ...restoring))).toBe(false)
    expect(loading(run(initial, short(saved(a), true), sseConnected(), ...restoring))).toBe(true)
    expect(loading(run(initial, short([]), sseConnected(), ...restoring))).toBe(true)
    // A later restart loads as one always did.
    const lived = run(initial, short(saved(a)), sseConnected(), ...complete, sseSlots([a]))
    expect(loading(run(lived, sseConnected(), ...restoring, sseSlots([])))).toBe(true)
  })
})

describe('the first chats a restoring gateway lists', () => {
  const waiting = run(initial, shortListComing(), sseConnected(), ...restoring, sseSlots([a]))

  it('wait for the short list, so all of them show at once', () => {
    expect([keys(waiting), waiting.heldList, waiting.slotsLoaded]).toEqual([[], [a], false])
    // The newest one is what waits.
    const newer = run(waiting, sseSlots([a, b]))
    const shown = run(newer, short(saved(a, b, c)), shortListSettled())
    expect([newer.heldList, keys(shown), shown.heldList]).toEqual([[a, b], ['chat-1', 'chat-2', 'chat-3'], undefined])
  })

  it('take a one-row change while they wait', () => {
    const changed = run(run(waiting, sseSlots([a, b])), sseSlotPatch({ slots: [{ key: 'chat-1', title: 'renamed' }, { key: 'chat-9', title: 'not back' }], removed: ['chat-2'] }))
    expect([keys(changed), changed.heldList]).toEqual([[], [{ ...a, title: 'renamed' }]])
  })

  it('give way to a newer list that shows at once, which nothing replays them over', () => {
    const whole = run(waiting, ...complete, sseSlots([a, b, c]))
    expect([keys(whole), whole.heldList]).toEqual([['chat-1', 'chat-2', 'chat-3'], undefined])
    // Also while the restore goes on: a row of the page's own ended the wait.
    const beside = run(waiting, addSlotOptimistic(b), sseSlots([row('chat-1', { title: 'newer' })]))
    expect(beside.heldList).toBeUndefined()
    // The chat they named was closed meanwhile, and it was the last one.
    expect(run(waiting, ...complete, sseSlots([])).heldList).toBeUndefined()
  })

  it('show at once with no short list on its way, beside rows, and when they are all there are', () => {
    expect(keys(run(initial, sseConnected(), ...restoring, sseSlots([a])))).toEqual(['chat-1'])
    expect(keys(run(waiting, shortListSettled(), sseSlots([a])))).toEqual(['chat-1'])
    expect(keys(run(initial, addSlotOptimistic(b), shortListComing(), sseConnected(), ...restoring, sseSlots([a])))).toContain('chat-1')
    const whole = run(initial, shortListComing(), sseConnected(), ...complete, sseSlots([a]))
    expect([keys(whole), whole.shortList]).toEqual([['chat-1'], 'over'])
  })
})

describe('showShortList', () => {
  type EarlyWindow = Window & { __mcShortList?: Promise<Response> }
  const folder = { id: 'f1', name: 'Work', order: 0 } as ChatFolder
  const body = { v: 1, rows: [{ key: 'saved-1', title: 'one', folder_id: 'f1', restoring: true }], folders: [folder], foldersGeneration: 3, partial: false }
  /** The head script's answer: null for a refused request. */
  const early = (answer: unknown) => {
    ;(window as EarlyWindow).__mcShortList = Promise.resolve(new Response(JSON.stringify(answer), { status: answer === null ? 404 : 200 }))
  }
  const listed = () => store.getState().dashboard.slots.map(s => s.key)
  let queryClient: QueryClient
  let paint: FrameRequestCallback[]
  const settle = async () => { for (let i = 0; i < 10; i++) await Promise.resolve() }

  let store: AppStore
  beforeEach(() => {
    vi.useFakeTimers()
    store = page.store = createTestStore() as AppStore
    paint = []
    vi.stubGlobal('requestAnimationFrame', (run: FrameRequestCallback) => paint.push(run))
    queryClient = new QueryClient()
    vi.mocked(api.chatSlots).mockReset().mockReturnValue(new Promise(() => {}))
  })
  afterEach(() => {
    vi.mocked(api.chatShortList).mockReset()
    vi.useRealTimers()
    vi.unstubAllGlobals()
    delete (window as EarlyWindow).__mcShortList
  })
  const painted = async () => {
    paint.splice(0).forEach(run => run(0))
    await vi.advanceTimersByTimeAsync(0)
    await settle()
  }

  it('waits for the paint, then draws the rows with the folders they are filed in', async () => {
    early(body)
    const stop = showShortList(store.dispatch, queryClient)
    await settle()
    expect(listed()).toEqual([])
    await painted()
    expect(store.getState().dashboard.slots).toEqual([{ ...body.rows[0], messages: 0, running: false }])
    expect(queryClient.getQueryData(['chat-folders'])).toEqual([folder])
    // Its session counts are not in the list, so a reader still asks for them.
    expect(queryClient.getQueryState(['chat-folders'])?.isInvalidated).toBe(true)
    expect(api.chatSlots).not.toHaveBeenCalled()
    stop()
  })

  it.each([
    ['its sessions are drawn', body],
    ['it has none to draw', null],
  ])('tells the desktop shell once %s and painted', async (_name, answer) => {
    const pageDrawn = vi.fn()
    vi.stubGlobal('electronAPI', { pageDrawn })
    early(answer)
    showShortList(store.dispatch, queryClient)
    await painted()
    expect(pageDrawn).not.toHaveBeenCalled()
    await painted()
    expect(pageDrawn).toHaveBeenCalledTimes(1)
  })

  it('lets what waited for the first moment of the page go on, also where no list was asked for', async () => {
    vi.resetModules()
    const [{ pageDrawn }, own] = [await import('../lib/pageDrawn'), await import('../store/shortList')]
    const waited = vi.fn()
    void pageDrawn.then(waited)
    own.showShortList(store.dispatch, queryClient)
    await settle()
    expect(waited).not.toHaveBeenCalled()
    await painted()
    expect(waited).toHaveBeenCalledTimes(1)
  })

  it('never overwrites a folder tree that is already there', async () => {
    const read = [{ ...folder, name: 'Read' }]
    queryClient.setQueryData(['chat-folders'], read)
    early(body)
    showShortList(store.dispatch, queryClient)
    await painted()
    expect(queryClient.getQueryData(['chat-folders'])).toBe(read)
  })

  it('draws them once when the shell mounts twice', async () => {
    early(body)
    showShortList(store.dispatch, queryClient)()
    showShortList(store.dispatch, queryClient)
    await painted()
    expect(listed()).toEqual(['saved-1'])
  })

  it.each([
    ['refused', null],
    ['of another shape', { rows: 'x' }],
  ])('reads the full list instead of an answer that was %s', async (_name, answer) => {
    early(answer)
    showShortList(store.dispatch, queryClient)
    await painted()
    expect(listed()).toEqual([])
    expect(queryClient.getQueryData(['chat-folders'])).toBeUndefined()
    expect(api.chatSlots).toHaveBeenCalledTimes(1)
  })

  describe('refused because the sign-in ran out', () => {
    const signInAgain = () => new Response('expired', { status: 403, headers: { 'X-Auth-Required': 'true' } })
    let renewed!: (ok: boolean) => void
    beforeEach(() => {
      vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(resolve => {
        renewed = ok => resolve(new Response('{}', { status: ok ? 200 : 401 }))
      })))
      // What the client does with such a refusal, one renewal at a time.
      onTestFinished(installSessionExpiryHandler(() => { void refreshOnce() }))
      ;(window as EarlyWindow).__mcShortList = Promise.resolve(signInAgain())
    })

    it('is asked for again once the sign-in is renewed, and the chats that are back wait for it', async () => {
      const pageDrawn = vi.fn()
      vi.stubGlobal('electronAPI', { pageDrawn })
      vi.mocked(api.chatShortList).mockResolvedValue(new Response(JSON.stringify({ ...body, partial: true })))
      showShortList(store.dispatch, queryClient)
      await painted()
      await painted()
      expect(pageDrawn).toHaveBeenCalledTimes(1) // the page itself is there
      store.dispatch(sseConnected())
      restoring.forEach(action => store.dispatch(action))
      store.dispatch(sseSlots([row('live-1')]))
      boundHeldList(store.dispatch)
      expect([listed(), vi.mocked(api.chatShortList).mock.calls.length]).toEqual([[], 0])
      renewed(true)
      await vi.advanceTimersByTimeAsync(0)
      await settle()
      expect(listed().sort()).toEqual(['live-1', 'saved-1'])
      expect(api.chatShortList).toHaveBeenCalledTimes(1)
      expect(api.chatSlots).not.toHaveBeenCalled()
    })

    it.each([
      ['the renewal fails', false],
      ['it is refused after a renewal too', true],
    ])('gives way to the full list when %s', async (_why, ok) => {
      vi.mocked(api.chatShortList).mockResolvedValue(signInAgain())
      showShortList(store.dispatch, queryClient)
      await painted()
      renewed(ok)
      await vi.advanceTimersByTimeAsync(0)
      await settle()
      expect(api.chatShortList).toHaveBeenCalledTimes(ok ? 1 : 0)
      expect(api.chatSlots).toHaveBeenCalledTimes(1)
      expect(store.getState().dashboard.shortList).toBeUndefined()
    })
  })

  /** The page loaded before its gateway listened, and its socket is open now. */
  const loadedTooEarly = async () => {
    ;(window as EarlyWindow).__mcShortList = Promise.reject(new TypeError('Failed to fetch'))
    showShortList(store.dispatch, queryClient)
    await painted()
    store.dispatch(sseConnected())
    askShortListAgain()
  }

  it('asks once more on the first socket when no gateway was there at first', async () => {
    let answer!: (r: Response) => void
    vi.mocked(api.chatShortList).mockReturnValue(new Promise(resolve => { answer = resolve }))
    await loadedTooEarly()
    // Only the chat that is back so far: it waits for the others.
    restoring.forEach(action => store.dispatch(action))
    store.dispatch(sseSlots([row('live-1')]))
    boundHeldList(store.dispatch)
    expect(listed()).toEqual([])
    answer(new Response(JSON.stringify({ ...body, rows: [...body.rows, { key: 'live-1' }] })))
    await vi.advanceTimersByTimeAsync(0)
    await settle()
    expect(listed().sort()).toEqual(['live-1', 'saved-1'])
    expect(store.getState().dashboard.slots.find(s => s.key === 'live-1')).toEqual(row('live-1'))
    askShortListAgain()
    expect(api.chatShortList).toHaveBeenCalledTimes(1)
  })

  it('shows what is back by itself when the short list takes too long', async () => {
    vi.mocked(api.chatShortList).mockReturnValue(new Promise(() => {}))
    await loadedTooEarly()
    restoring.forEach(action => store.dispatch(action))
    store.dispatch(sseSlots([row('live-1')]))
    boundHeldList(store.dispatch)
    await vi.advanceTimersByTimeAsync(PARTIAL_LIST_HOLD_MS - 1)
    expect(listed()).toEqual([])
    await vi.advanceTimersByTimeAsync(1)
    expect(listed()).toEqual(['live-1'])
  })

  it('keeps the complete list that came while a few chats were kept back for the short one', async () => {
    let answer!: (r: Response) => void
    vi.mocked(api.chatShortList).mockReturnValue(new Promise(resolve => { answer = resolve }))
    await loadedTooEarly()
    const sends = (rows: ChatSlot[]) => { store.dispatch(sseSlots(rows)); boundHeldList(store.dispatch) }
    restoring.forEach(action => store.dispatch(action))
    sends([row('live-1')])
    complete.forEach(action => store.dispatch(action))
    sends([row('live-1'), row('live-2'), row('live-3')])
    // The time those few had to wait is over, then the short list is there too.
    await vi.advanceTimersByTimeAsync(PARTIAL_LIST_HOLD_MS)
    expect(listed()).toEqual(['live-1', 'live-2', 'live-3'])
    answer(new Response(JSON.stringify(body)))
    await vi.advanceTimersByTimeAsync(0)
    await settle()
    expect(listed()).toEqual(['live-1', 'live-2', 'live-3'])
  })

  it.each([
    ['was starting', { 'X-Crew-Start': '1' }, {}],
    ['had many chats to read', {}, { more: true }],
  ])('asks a gateway that %s for the chats it left out, once its socket is open', async (_why, headers, said) => {
    const short = { ...body, partial: true, ...said }
    ;(window as EarlyWindow).__mcShortList = Promise.resolve(new Response(JSON.stringify(short), { headers: headers as HeadersInit }))
    vi.mocked(api.chatShortList).mockResolvedValue(new Response(JSON.stringify({ ...body, partial: true, rows: [...body.rows, { key: 'older-1', pinned: true }] })))
    showShortList(store.dispatch, queryClient)
    await painted()
    expect([listed(), vi.mocked(api.chatShortList).mock.calls.length]).toEqual([['saved-1'], 0])
    store.dispatch(sseConnected())
    askShortListAgain()
    await settle()
    expect(listed().sort()).toEqual(['older-1', 'saved-1'])
    // Whatever that one lacks comes with the socket's own list.
    askShortListAgain()
    expect(api.chatShortList).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['names every chat', { 'X-Crew-Start': '1' }, false],
    ['comes from a gateway that is up', {}, true],
  ])('does not ask again for a list that %s', async (_which, headers, partial) => {
    ;(window as EarlyWindow).__mcShortList = Promise.resolve(new Response(JSON.stringify({ ...body, partial }), { headers }))
    showShortList(store.dispatch, queryClient)
    await painted()
    store.dispatch(sseConnected())
    askShortListAgain()
    expect(api.chatShortList).not.toHaveBeenCalled()
  })

  it('does not ask again where a gateway answered', async () => {
    early(null)
    showShortList(store.dispatch, queryClient)
    await painted()
    store.dispatch(sseConnected())
    askShortListAgain()
    expect(api.chatShortList).not.toHaveBeenCalled()
  })

  it('badges a chat with a reply nobody has read', async () => {
    const at = { read_epoch: '2026-01-01T00:00:00Z', unread_ts: '2026-01-02T00:00:00Z' }
    early({ ...body, rows: [{ key: 'saved-1', ...at }, { key: 'live-1', ...at, last_read_ts: '2026-01-03T00:00:00Z' }] })
    showShortList(store.dispatch, queryClient)
    await painted()
    expect(store.getState().dashboard.unreadSlots.filter(key => key === 'saved-1' || key === 'live-1')).toEqual(['saved-1'])
  })

  it('reads the full list when no socket list came in time', async () => {
    const disarm = armSlotListFallback(store.dispatch)
    await vi.advanceTimersByTimeAsync(SLOT_LIST_FALLBACK_MS - 1)
    expect(api.chatSlots).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(api.chatSlots).toHaveBeenCalledTimes(1)
    disarm()
  })

  it('asks for the short one first where a gateway comes up only then, and again after one more miss', async () => {
    vi.mocked(api.chatShortList).mockRejectedValueOnce(new TypeError('Failed to fetch')).mockReturnValueOnce(new Promise(() => {}))
    ;(window as EarlyWindow).__mcShortList = Promise.reject(new TypeError('Failed to fetch'))
    showShortList(store.dispatch, queryClient)
    armSlotListFallback(store.dispatch)
    await painted()
    await vi.advanceTimersByTimeAsync(SLOT_LIST_FALLBACK_MS)
    expect(api.chatShortList).toHaveBeenCalledTimes(1)
    store.dispatch(sseConnected())
    askShortListAgain()
    expect(api.chatShortList).toHaveBeenCalledTimes(2)
    // The full list of a gateway that just came up would name a few chats alone.
    expect(api.chatSlots).not.toHaveBeenCalled()
  })

  it('reads no full list while the short one is on its way', async () => {
    early(body)
    showShortList(store.dispatch, queryClient)
    armSlotListFallback(store.dispatch)
    await vi.advanceTimersByTimeAsync(SLOT_LIST_FALLBACK_MS)
    expect(api.chatSlots).not.toHaveBeenCalled()
    await painted()
    expect(listed()).toEqual(['saved-1'])
  })

  it('reads none when the socket sent its list, or the page went away', async () => {
    armSlotListFallback(store.dispatch)()
    await vi.advanceTimersByTimeAsync(SLOT_LIST_FALLBACK_MS)
    armSlotListFallback(store.dispatch)
    store.dispatch(sseConnected())
    store.dispatch(sseSlotsPartial(true))
    store.dispatch(sseSlots([]))
    await vi.advanceTimersByTimeAsync(SLOT_LIST_FALLBACK_MS)
    expect(api.chatSlots).not.toHaveBeenCalled()
  })
})
