import { configureStore } from '@reduxjs/toolkit'

/* `dashboard.new_chat_previous_project`: a create sends `previous_slot` (the chat open
 * when it started) only at an entry point that asks (`previousProject: true`), only
 * when the config it read says on (a create naming persistent reads it for this) or
 * it passed its own non-persistent memory mode, only with a chat open and no project
 * of its own. A persistent plain New with the setting off sends what it sent before. */

const api = vi.hoisted(() => ({
  createChatSlot: vi.fn(),
  chatSlotProject: vi.fn(() => Promise.resolve({ ok: true })),
  deleteChatSlot: vi.fn(() => Promise.resolve({ ok: true })),
  setSlotColor: vi.fn(() => Promise.resolve({ ok: true })),
  dashboardConfig: vi.fn(),
}))

vi.mock('../lib/scrollQuiet', () => ({ whenScrollQuiet: () => Promise.resolve() }))
vi.mock('../api/client', () => ({ api }))

import dashboardReducer from './dashboardSlice'
import chatReducer, { createSlot, setActiveSlot } from './chatSlice'
import { setSplitPaneFocus } from '../lib/splitPaneFocus'

type CreateArg = Parameters<typeof createSlot>[0]

const makeStore = (active: string | null) => {
  const store = configureStore({
    reducer: { chat: chatReducer, dashboard: dashboardReducer },
    middleware: g => g({ serializableCheck: false, immutableCheck: false }),
  })
  if (active) store.dispatch(setActiveSlot(active))
  return store
}

/** The `previous_slot` argument the create sent, or undefined. */
const sentPrevious = () => api.createChatSlot.mock.calls[0][15] as string | undefined

describe('createSlot previous chat working directory', () => {
  beforeEach(() => {
    api.createChatSlot.mockReset()
    api.createChatSlot.mockResolvedValue({ key: 'NEW', title: 'New' })
    api.dashboardConfig.mockReset()
  })
  afterEach(() => setSplitPaneFocus(undefined))

  const IN: CreateArg = { defaultFolder: true, crewModeDefault: true, previousProject: true }
  it.each<[string, boolean, string | null, CreateArg, string | undefined]>([
    ['setting on, an in entry point, a chat open', true, 'OLD', IN, 'OLD'],
    ['setting off, a persistent New', false, 'OLD', IN, undefined],
    ['setting on, no chat open', true, null, IN, undefined],
    ['setting on, an out entry point (milestone, Agent Templates)', true, 'OLD', { startModeDefault: true }, undefined],
    ['setting on, the first-message create', true, 'OLD', { mode: '', startModeDefault: true }, undefined],
    ['setting on, a named project (a linked folder "+")', true, 'OLD', { ...IN, folder_id: 'f1', project: '/repo' }, undefined],
    ['setting on, a recreate', true, 'OLD', { ...IN, projectFromSlot: 'OLD' }, undefined],
    ['setting on, an explicit persistent memory mode (a favorite saved on it)', true, 'OLD', { ...IN, memory_mode: 'persistent' }, 'OLD'],
    ['setting off, an explicit persistent memory mode', false, 'OLD', { ...IN, memory_mode: 'persistent' }, undefined],
    ['setting off, New incognito with a chat open', false, 'OLD', { memory_mode: 'incognito', defaultFolder: true, startModeDefault: true, previousProject: true }, 'OLD'],
    ['setting off, a folder "+" New temporary, unlinked folder', false, 'OLD', { ...IN, folder_id: 'f1', memory_mode: 'temporary' }, 'OLD'],
    ['setting off, New incognito with no chat open', false, null, { memory_mode: 'incognito', previousProject: true }, undefined],
  ])('%s', async (_name, on, active, arg, expected) => {
    api.dashboardConfig.mockResolvedValue({ default_memory_mode: 'persistent', new_chat_crew_mode: false, new_chat_previous_project: on })
    const store = makeStore(active)
    await store.dispatch(createSlot(arg))
    expect(api.createChatSlot).toHaveBeenCalledTimes(1)
    expect(sentPrevious()).toBe(expected)
  })

  it('sends a persistent plain New with the setting off exactly as before', async () => {
    api.dashboardConfig.mockResolvedValue({ default_memory_mode: 'persistent', new_chat_crew_mode: false, new_chat_previous_project: false })
    const store = makeStore('OLD')
    await store.dispatch(createSlot(IN))
    expect(api.createChatSlot.mock.calls[0]).toEqual([
      undefined, undefined, undefined, undefined, 'persistent', undefined, undefined, undefined,
      undefined, false, undefined, true, undefined, true,
    ])
  })

  it('sends the previous chat after an empty project argument', async () => {
    api.dashboardConfig.mockResolvedValue({ default_memory_mode: 'persistent', new_chat_previous_project: true })
    const store = makeStore('OLD')
    await store.dispatch(createSlot({ ...IN, memory_mode: 'incognito' }))
    expect(api.createChatSlot.mock.calls[0].slice(14)).toEqual([undefined, 'OLD'])
  })

  it('lends the focused Split View pane, not activeSlot, and nothing for an empty pane', async () => {
    api.dashboardConfig.mockResolvedValue({ default_memory_mode: 'persistent', new_chat_previous_project: true })
    const store = makeStore('A')
    setSplitPaneFocus('B')
    await store.dispatch(createSlot(IN))
    expect(sentPrevious()).toBe('B')
    setSplitPaneFocus(null)
    api.createChatSlot.mockClear()
    await store.dispatch(createSlot(IN))
    expect(api.createChatSlot).toHaveBeenCalledTimes(1)
    expect(sentPrevious()).toBeUndefined()
  })
})
