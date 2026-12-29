import { beforeEach, describe, expect, it, vi } from 'vitest'

// The notification sheet warms its feed and detail chunks at idle. A failed
// warm-up must not reload the page (main.tsx asks
// isSpeculativeNotificationSheetChunkError); the sheet's own load must.
vi.mock('../components/notifications/NotificationFeed', () => ({ default: () => null }))
vi.mock('../components/notifications/NotificationDetailPanel', () => ({ default: () => null }))
// The real loader, with the options each chunk is registered with kept for a test below.
const registered = vi.hoisted(() => [] as { chunk: RegExp; loadError: () => Error }[])
vi.mock('../lib/speculativeChunkLoad', async importOriginal => {
  const real = await importOriginal<typeof import('../lib/speculativeChunkLoad')>()
  return {
    speculativeChunkLoad: (load: () => Promise<unknown>, opts: { chunk: RegExp; loadError: () => Error }) => {
      registered.push(opts)
      return real.speculativeChunkLoad(load, opts)
    },
  }
})

type Load = typeof import('../components/notifications/notificationSheetLoad')
let load: Load

// The load promises live once per module graph; each test starts with nothing in flight.
beforeEach(async () => {
  vi.resetModules()
  registered.length = 0
  load = await import('../components/notifications/notificationSheetLoad')
})

const feedError = new Error('Failed to fetch dynamically imported module: http://x/assets/NotificationFeed-AbC123.js')
const detailError = new Error('Failed to fetch dynamically imported module: http://x/assets/NotificationDetailPanel-Zz9.js')
const otherError = new Error('Failed to fetch dynamically imported module: http://x/assets/AppPage-Zz9.js')

describe('notification sheet load', () => {
  it('treats the idle warm-up as speculative until the sheet asks for it', async () => {
    expect(load.isSpeculativeNotificationSheetChunkError(feedError)).toBe(false) // nothing in flight
    const warmFeed = load.loadNotificationFeed({ demanded: false })
    const warmDetail = load.loadNotificationDetail({ demanded: false })
    expect(load.isSpeculativeNotificationSheetChunkError(feedError)).toBe(true)
    expect(load.isSpeculativeNotificationSheetChunkError(detailError)).toBe(true)
    expect(load.isSpeculativeNotificationSheetChunkError(otherError)).toBe(false)
    const opened = load.loadNotificationFeed()
    expect(load.isSpeculativeNotificationSheetChunkError(feedError)).toBe(false)
    await expect(warmFeed).resolves.toHaveProperty('default')
    await expect(opened).resolves.toHaveProperty('default')
    await expect(warmDetail).resolves.toHaveProperty('default')
    expect(load.isSpeculativeNotificationSheetChunkError(detailError)).toBe(false) // settled
  })

  it('registers each chunk by its own file name, with an error that names it', () => {
    const [feed, detail] = registered
    expect(feed.chunk.test(feedError.message)).toBe(true)
    expect(feed.chunk.test(detailError.message)).toBe(false)
    expect(detail.chunk.test(detailError.message)).toBe(true)
    expect(feed.loadError().message).toMatch(/notification feed/)
    expect(detail.loadError().message).toMatch(/notification detail/)
  })
})
