import { configureStore } from '@reduxjs/toolkit'

/* A chat created in a colored folder arrives from the server in the folder's
 * color, and the default color for new sessions does not replace it. */

const api = vi.hoisted(() => ({
  createChatSlot: vi.fn(),
  chatSlotProject: vi.fn(() => Promise.resolve({ ok: true })),
  deleteChatSlot: vi.fn(() => Promise.resolve({ ok: true })),
  setSlotColor: vi.fn(() => Promise.resolve({ ok: true })),
  dashboardConfig: vi.fn(() => Promise.resolve({ default_memory_mode: 'persistent' })),
}))

vi.mock('../lib/scrollQuiet', () => ({ whenScrollQuiet: () => Promise.resolve() }))
vi.mock('../api/client', () => ({ api }))

import dashboardReducer, { setSessionDefaultColor } from './dashboardSlice'
import chatReducer, { createSlot } from './chatSlice'

const FOLDER_HEX = '#22c55e'

const makeStore = () => {
  const store = configureStore({
    reducer: { chat: chatReducer, dashboard: dashboardReducer },
    middleware: g => g({ serializableCheck: false, immutableCheck: false }),
  })
  store.dispatch(setSessionDefaultColor(2))
  return store
}

describe('createSlot in a colored folder', () => {
  beforeEach(() => {
    api.createChatSlot.mockReset()
    api.setSlotColor.mockClear()
  })

  it('keeps the folder color over the default color for new sessions', async () => {
    api.createChatSlot.mockResolvedValue({ key: 'NEW', title: 'New', color_hex: FOLDER_HEX, color_index: null })

    const action = await makeStore().dispatch(createSlot({ folder_id: 'work' }))

    expect(api.setSlotColor).not.toHaveBeenCalled()
    expect(createSlot.fulfilled.match(action) && [action.payload.color_hex, action.payload.color_index])
      .toEqual([FOLDER_HEX, null])
  })

  it('applies the default color when the folder has none', async () => {
    api.createChatSlot.mockResolvedValue({ key: 'NEW', title: 'New', color_hex: null, color_index: null })

    await makeStore().dispatch(createSlot({ folder_id: 'work' }))

    expect(api.setSlotColor).toHaveBeenCalledWith('NEW', 2)
  })
})
