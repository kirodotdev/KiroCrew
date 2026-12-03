import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import chatReducer, { setActiveSlot, sseSubagentSpawn } from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'

// The 30 s inventory read that clears phantom sub-agent cards runs only while
// the document is on screen; a tab shown again reads once at once.

vi.mock('../api/client', () => ({
  api: {
    spawnDelete: vi.fn().mockResolvedValue({}),
    spawnStopAll: vi.fn().mockResolvedValue({}),
    spawnList: vi.fn(),
  },
}))

import { api } from '../api/client'
import SubagentProgressBar from '../pages/chat/SubagentProgressBar'

const SLOT = 'test-slot'
const LIVE = { agents: [{ id: 'a1', task: 'task a1', done: false, parent: SLOT }] }

function setHidden(hidden: boolean) {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => (hidden ? 'hidden' : 'visible') })
  document.dispatchEvent(new Event('visibilitychange', { bubbles: true }))
}

const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

function mount() {
  const store = configureStore({
    reducer: { chat: chatReducer, dashboard: dashboardReducer, notifications: notificationsReducer },
  })
  store.dispatch(setActiveSlot(SLOT))
  store.dispatch(sseSubagentSpawn({ slot: SLOT, id: 'a1', task: 'task a1', agent: 'agent-a1' }))
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <Provider store={store}>
        <SubagentProgressBar slot={SLOT} />
      </Provider>
    </QueryClientProvider>,
  )
}

describe('SubagentProgressBar inventory read in a hidden tab', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    vi.mocked(api.spawnList).mockResolvedValue(LIVE)
    setHidden(false)
  })
  afterEach(() => {
    vi.useRealTimers()
    setHidden(false)
  })

  it('reads no inventory while the document is hidden', async () => {
    const view = mount()
    setHidden(true)
    await advance(10 * 60_000)
    expect(api.spawnList).not.toHaveBeenCalled()
    view.unmount()
  })

  it('reads once at once when the hidden document is shown, then every 30 s', async () => {
    const view = mount()
    setHidden(true)
    await advance(10 * 60_000)
    setHidden(false)
    await advance(0)
    expect(api.spawnList).toHaveBeenCalledTimes(1)
    await advance(60_000)
    expect(api.spawnList).toHaveBeenCalledTimes(3)
    view.unmount()
  })

  it('still reads every 30 s while the document is shown', async () => {
    const view = mount()
    await advance(2 * 60_000)
    expect(api.spawnList).toHaveBeenCalledTimes(4)
    view.unmount()
  })

  it('reads nothing after the card unmounts', async () => {
    const view = mount()
    view.unmount()
    await advance(2 * 60_000)
    expect(api.spawnList).not.toHaveBeenCalled()
  })
})
