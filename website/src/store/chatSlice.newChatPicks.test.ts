import { configureStore } from '@reduxjs/toolkit'

/* A create sets more on the chat once the server has made it: its colour, a carried project, the
 * conductor. The list that announces the chat can be older than that, and it can land before or
 * after the create's own answer (`holdNewChat`, dashboard/slotPicks.ts). */

const api = vi.hoisted(() => ({
  createChatSlot: vi.fn(),
  chatSlotAgent: vi.fn(),
  chatSlots: vi.fn(),
  dashboardConfig: vi.fn(),
  chatSlotProject: vi.fn(async () => ({ ok: true })),
  setSlotColor: vi.fn(async () => ({ ok: true })),
  setSlotColorHex: vi.fn(async () => ({ ok: true })),
}))

vi.mock('../lib/scrollQuiet', () => ({ whenScrollQuiet: () => Promise.resolve() }))
vi.mock('../api/client', () => ({ api }))

import dashboardReducer, { fetchSlots, pickSlot, setSessionDefaultColor, slotPickAnswered, sseSlots } from './dashboardSlice'
import chatReducer, { createSlot } from './chatSlice'
import { resetCrewModeCatalog, setCrewModeCatalog } from '../lib/crewMode'
import type { ChatSlot } from '../types'

const CONDUCTOR = 'kirocrew-conductor'
/** The chat as the server makes it, and as the list that announces it has it. */
const PLAIN = {
  key: 'NEW', title: 'New', messages: 0, running: false, memory_mode: 'persistent',
  agent: 'kirocrew', agent_kind: 'template', project: '/home', color_index: null, color_hex: null,
} as ChatSlot

const makeStore = () => configureStore({
  reducer: { chat: chatReducer, dashboard: dashboardReducer },
  middleware: g => g({ serializableCheck: false, immutableCheck: false }),
})
type Store = ReturnType<typeof makeStore>
const shown = (store: Store) => store.getState().dashboard.slots.find(slot => slot.key === 'NEW')
const announce = (store: Store, fields: Partial<ChatSlot> = {}) => store.dispatch(sseSlots([{ ...PLAIN, ...fields }]))
/** The person picks a colour for the listed chat, and the server takes it. */
const pickColour = (store: Store, color_index: number | null) => {
  const value = { color_index, color_hex: null }
  store.dispatch(pickSlot({ key: 'NEW', id: 1, patch: value }))
  store.dispatch(slotPickAnswered({ key: 'NEW', id: 1, value }))
}
/** A read of the whole list on its way. The result answers it. */
const reading = (store: Store) => {
  let answer = (_rows: ChatSlot[]) => {}
  api.chatSlots.mockReturnValue(new Promise(resolve => { answer = resolve }))
  const read = store.dispatch(fetchSlots())
  return (rows: ChatSlot[]) => { answer(rows); return read }
}

/** What a create can set: how it is asked for, and what the row shows then. */
const SETS: [name: string, opts: Parameters<typeof createSlot>[0], set: Partial<ChatSlot>][] = [
  ['the default colour', {}, { color_index: 3 }],
  ['a carried colour of the palette', { color_index: 5 }, { color_index: 5 }],
  ['a carried custom colour', { color_hex: '#336699' }, { color_hex: '#336699' }],
  ['a carried project', { color_index: null, project: '/work' }, { project: '/work' }],
  ['the conductor', { crewModeDefault: true }, { agent: CONDUCTOR, agent_kind: 'template' }],
]

beforeEach(() => {
  vi.resetAllMocks()
  api.createChatSlot.mockImplementation(async () => ({ ...PLAIN }))
  api.chatSlotAgent.mockResolvedValue({ ok: true, agent: CONDUCTOR, agent_kind: 'template' })
  api.dashboardConfig.mockResolvedValue({ default_memory_mode: 'persistent', new_chat_crew_mode: true })
  setCrewModeCatalog(CONDUCTOR, [CONDUCTOR], 'kirocrew')
})
afterEach(() => { resetCrewModeCatalog() })

describe.each(SETS)('%s of a new chat', (name, opts, set) => {
  const start = () => {
    const store = makeStore()
    store.dispatch(setSessionDefaultColor(name === 'the default colour' ? 3 : null))
    return store
  }

  it('stays when the list that announces the chat lands after the create', async () => {
    const store = start()
    await store.dispatch(createSlot(opts)).unwrap()
    expect(shown(store)).toMatchObject(set)
    announce(store)
    expect(shown(store)).toMatchObject(set)
    announce(store, set)
    expect(store.getState().dashboard.slotPicks).toEqual([])
  })

  it('shows at once when that list came first', async () => {
    const store = start()
    api.createChatSlot.mockImplementation(async () => { announce(store); return { ...PLAIN } })
    await store.dispatch(createSlot(opts)).unwrap()
    expect(shown(store)).toMatchObject(set)
    announce(store)
    expect(shown(store)).toMatchObject(set)
  })
})

describe('a new chat', () => {
  it('keeps both its conductor and its colour over a list written between the two', async () => {
    const store = makeStore()
    await store.dispatch(createSlot({ crewModeDefault: true, color_index: 5 })).unwrap()
    announce(store, { agent: CONDUCTOR })
    expect(shown(store)).toMatchObject({ agent: CONDUCTOR, color_index: 5 })
  })

  describe('with a default colour that the server refuses after a while', () => {
    const coloured = async () => {
      const store = makeStore()
      store.dispatch(setSessionDefaultColor(3))
      let refuse = (_err: Error) => {}
      const write = new Promise<{ ok: boolean }>((_resolve, reject) => { refuse = reject })
      api.setSlotColor.mockReturnValue(write)
      await store.dispatch(createSlot({})).unwrap()
      expect(shown(store)?.color_index).toBe(3)
      return { store, refused: () => { refuse(new Error('403')); return write.catch(() => {}) } }
    }

    it('loses that colour', async () => {
      const { store, refused } = await coloured()
      await refused()
      expect(shown(store)?.color_index).toBeNull()
    })

    it('keeps the one the person has picked by then', async () => {
      const { store, refused } = await coloured()
      pickColour(store, 0)
      await refused()
      expect(shown(store)?.color_index).toBe(0)
    })
  })

  describe('whose project is still being set', () => {
    /** The default colour is sent by then. `ends` lets the create go on to its end. */
    const waiting = async () => {
      const store = makeStore()
      store.dispatch(setSessionDefaultColor(3))
      let set = (_answer: { ok: boolean }) => {}
      api.chatSlotProject.mockReturnValue(new Promise(resolve => { set = resolve }))
      const created = store.dispatch(createSlot({ project: '/work' })).unwrap()
      await vi.waitFor(() => expect(api.chatSlotProject).toHaveBeenCalled())
      return { store, ends: () => { set({ ok: true }); return created } }
    }

    it('never shows a default colour that is refused by then', async () => {
      api.setSlotColor.mockRejectedValue(new Error('403'))
      const { store, ends } = await waiting()
      await ends()
      expect(shown(store)).toMatchObject({ project: '/work', color_index: null })
    })

    it.each(['before', 'after'])('keeps the colour the person picks meanwhile, when the list with it lands %s the end', async lands => {
      const { store, ends } = await waiting()
      announce(store)
      pickColour(store, 0)
      if (lands === 'before') announce(store, { color_index: 0 })
      await ends()
      expect(shown(store)).toMatchObject({ project: '/work', color_index: 0 })
      announce(store, { color_index: 0 })
      expect(shown(store)).toMatchObject({ project: '/work', color_index: 0 })
    })

    it('keeps no colour when the person takes the default one off meanwhile', async () => {
      const { store, ends } = await waiting()
      announce(store, { color_index: 3 })
      pickColour(store, null)
      await ends()
      expect(shown(store)).toMatchObject({ project: '/work', color_index: null })
    })
  })

  it('takes its row from a read of the list on its way when the create set nothing on it', async () => {
    const store = makeStore()
    const answer = reading(store)
    await store.dispatch(createSlot({})).unwrap()
    await answer([{ ...PLAIN, messages: 2 }])
    expect(shown(store)?.messages).toBe(2)
  })

  it('takes its row from a read that began after a list had its conductor already', async () => {
    const store = makeStore()
    let answer: ReturnType<typeof reading> | undefined
    api.chatSlotAgent.mockImplementation(async () => {
      announce(store, { agent: CONDUCTOR })
      answer = reading(store)
      return { ok: true, agent: CONDUCTOR, agent_kind: 'template' }
    })
    await store.dispatch(createSlot({ crewModeDefault: true })).unwrap()
    await answer?.([{ ...PLAIN, agent: CONDUCTOR, messages: 2 }])
    expect(shown(store)?.messages).toBe(2)
  })

  it('keeps its colour when a read from before the create lands after the list that has it', async () => {
    const store = makeStore()
    const answer = reading(store)
    await store.dispatch(createSlot({ color_index: 5 })).unwrap()
    announce(store, { color_index: 5 })
    await answer([PLAIN])
    expect(shown(store)?.color_index).toBe(5)
  })

  it('takes the next change at once when a list had its conductor already, but not an older read of the list', async () => {
    const store = makeStore()
    const answer = reading(store)
    api.chatSlotAgent.mockImplementation(async () => {
      announce(store, { agent: CONDUCTOR })
      return { ok: true, agent: CONDUCTOR, agent_kind: 'template' }
    })
    await store.dispatch(createSlot({ crewModeDefault: true })).unwrap()
    expect(shown(store)?.agent).toBe(CONDUCTOR)
    await answer([PLAIN])
    expect(shown(store)?.agent).toBe(CONDUCTOR)
    announce(store)
    expect(shown(store)?.agent).toBe('kirocrew')
  })

  it('keeps a value of its row that the create did not set', async () => {
    const store = makeStore()
    api.createChatSlot.mockImplementation(async () => { announce(store, { color_index: 2 }); return { ...PLAIN } })
    await store.dispatch(createSlot({ project: '/work' })).unwrap()
    expect(shown(store)).toMatchObject({ project: '/work', color_index: 2 })
    announce(store, { project: '/work', color_index: 4 })
    expect(shown(store)?.color_index).toBe(4)
  })
})
