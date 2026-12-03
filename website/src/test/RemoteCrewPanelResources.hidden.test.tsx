import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createTestStore } from './helpers'

// The usage row's poll of the desktop shell runs only while the document is on
// screen; a tab shown again reads once at once, then the same cadence resumes.

vi.mock('../api/client', () => ({
  api: { patchConfig: vi.fn(), kirocrewConfig: vi.fn() },
}))

import { RemoteCrewUsageRow, USAGE_POLL_MS } from '../pages/settings/RemoteCrewPanelResources'

const USAGE = { panes: 2, sharedPanes: 1, memoryMb: 412, cpuPercent: 3.5 }

function setHidden(hidden: boolean) {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => (hidden ? 'hidden' : 'visible') })
  document.dispatchEvent(new Event('visibilitychange', { bubbles: true }))
}

const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

describe('RemoteCrewUsageRow poll in a hidden tab', () => {
  let remoteCrewUsage: ReturnType<typeof vi.fn>

  function mount() {
    return render(
      <Provider store={createTestStore()}>
        <QueryClientProvider client={new QueryClient()}>
          <RemoteCrewUsageRow />
        </QueryClientProvider>
      </Provider>,
    )
  }

  beforeEach(() => {
    vi.useFakeTimers()
    remoteCrewUsage = vi.fn().mockResolvedValue(USAGE)
    ;(window as { electronAPI?: unknown }).electronAPI = { remoteCrewUsage }
    setHidden(false)
  })
  afterEach(() => {
    delete (window as { electronAPI?: unknown }).electronAPI
    vi.useRealTimers()
    setHidden(false)
  })

  it('reads no usage while the document is hidden', async () => {
    const view = mount()
    expect(remoteCrewUsage).toHaveBeenCalledTimes(1)
    setHidden(true)
    await advance(3 * USAGE_POLL_MS)
    expect(remoteCrewUsage).toHaveBeenCalledTimes(1)
    view.unmount()
  })

  it('reads once at once when the hidden document is shown, then every poll period', async () => {
    const view = mount()
    setHidden(true)
    await advance(3 * USAGE_POLL_MS)
    setHidden(false)
    await advance(0)
    expect(remoteCrewUsage).toHaveBeenCalledTimes(2)
    await advance(USAGE_POLL_MS)
    expect(remoteCrewUsage).toHaveBeenCalledTimes(3)
    view.unmount()
  })

  it('still reads every poll period while the document is shown', async () => {
    const view = mount()
    expect(remoteCrewUsage).toHaveBeenCalledTimes(1)
    await advance(3 * USAGE_POLL_MS)
    expect(remoteCrewUsage).toHaveBeenCalledTimes(4)
    view.unmount()
  })

  it('reads nothing after unmount, shown or hidden', async () => {
    const view = mount()
    view.unmount()
    await advance(3 * USAGE_POLL_MS)
    setHidden(true)
    setHidden(false)
    await advance(3 * USAGE_POLL_MS)
    expect(remoteCrewUsage).toHaveBeenCalledTimes(1)
  })
})
