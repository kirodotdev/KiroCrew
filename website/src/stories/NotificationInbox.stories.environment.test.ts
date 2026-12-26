/**
 * The bell inbox story installs its server and turns Smart notification on
 * before each story, and puts both back after it: a later story in the same
 * browser must not render the inbox, or reach a wrapped `fetch`.
 */
import { afterEach, describe, expect, it } from 'vitest'
import meta from './NotificationInbox.stories'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'

type BeforeEach = (context: { parameters: { inboxRead?: 'waiting' } }) => (() => void) | void

const runBeforeEach = (parameters: { inboxRead?: 'waiting' }) => (meta as unknown as { beforeEach?: BeforeEach }).beforeEach?.({ parameters })

afterEach(() => localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY))

describe('NotificationInbox stories: their environment', () => {
  it('restores fetch and the kept setting after a story', async () => {
    const original = window.fetch
    localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '0')
    const cleanup = runBeforeEach({ inboxRead: 'waiting' })
    expect(localStorage.getItem(SMART_NOTIFICATION_CACHE_KEY)).toBe('1')
    expect(window.fetch).not.toBe(original)
    const read = await (await window.fetch('/api/notifications/inbox')).json() as { items: unknown[] }
    expect(read.items.length).toBeGreaterThan(0)
    expect(typeof cleanup).toBe('function')
    ;(cleanup as () => void)()
    expect(window.fetch).toBe(original)
    expect(localStorage.getItem(SMART_NOTIFICATION_CACHE_KEY)).toBe('0')
  })

  it('removes the kept setting when there was none before, and nests no stub across stories', () => {
    const original = window.fetch
    const first = runBeforeEach({}) as () => void
    first()
    const second = runBeforeEach({}) as () => void
    second()
    expect(window.fetch).toBe(original)
    expect(localStorage.getItem(SMART_NOTIFICATION_CACHE_KEY)).toBeNull()
  })
})
