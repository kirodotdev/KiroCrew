import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  NOTIFICATION_CLICK_MESSAGE,
  bannerClickIntent,
  emitNotificationClick,
  installSwNotificationClick,
  parseNotificationClickMessage,
  setNotificationClickHandler,
} from './notificationClick'
import { safeInternalUrl } from '../components/notifications/notifMeta'

describe('parseNotificationClickMessage', () => {
  it('reads the worker message', () => {
    expect(parseNotificationClickMessage({ type: NOTIFICATION_CLICK_MESSAGE, slot: 'chat-1-2', url: '/chat' })).toEqual({
      slot: 'chat-1-2',
      url: '/chat',
    })
  })

  it('rejects another message, a non-object, and a message that names nothing', () => {
    expect(parseNotificationClickMessage({ type: 'kc-push-probe', slot: 'chat-1-2' })).toBeNull()
    expect(parseNotificationClickMessage(null)).toBeNull()
    expect(parseNotificationClickMessage('chat-1-2')).toBeNull()
    expect(parseNotificationClickMessage({ type: NOTIFICATION_CLICK_MESSAGE })).toBeNull()
    expect(parseNotificationClickMessage({ type: NOTIFICATION_CLICK_MESSAGE, slot: 7, url: {} })).toBeNull()
  })

  it('drops a value over the length bound', () => {
    const long = 'a'.repeat(513)
    expect(parseNotificationClickMessage({ type: NOTIFICATION_CLICK_MESSAGE, slot: long })).toBeNull()
    expect(parseNotificationClickMessage({ type: NOTIFICATION_CLICK_MESSAGE, slot: 'x', url: long })).toEqual({
      slot: 'x',
      url: undefined,
    })
  })
})

describe('emitNotificationClick', () => {
  it('reaches the registered handler, and stops after it is unset', () => {
    const seen = vi.fn()
    const unset = setNotificationClickHandler(seen)
    emitNotificationClick({ slot: 'cron-ab12cd34' })
    expect(seen).toHaveBeenCalledWith({ slot: 'cron-ab12cd34', url: undefined })
    unset()
    emitNotificationClick({ slot: 'cron-ab12cd34' })
    expect(seen).toHaveBeenCalledTimes(1)
  })

  it('does not clear a newer handler when an older registration is unset', () => {
    const first = vi.fn()
    const second = vi.fn()
    const unsetFirst = setNotificationClickHandler(first)
    const unsetSecond = setNotificationClickHandler(second)
    unsetFirst()
    emitNotificationClick({ slot: 'chat-1-2' })
    expect(second).toHaveBeenCalledTimes(1)
    expect(first).not.toHaveBeenCalled()
    unsetSecond()
  })

  it('survives a throwing handler and a missing one', () => {
    expect(() => emitNotificationClick({ slot: 'chat-1-2' })).not.toThrow()
    const unset = setNotificationClickHandler(() => {
      throw new Error('boom')
    })
    expect(() => emitNotificationClick({ slot: 'chat-1-2' })).not.toThrow()
    unset()
  })

  it('drops a click that names neither a slot nor a url', () => {
    const seen = vi.fn()
    const unset = setNotificationClickHandler(seen)
    emitNotificationClick({})
    emitNotificationClick({ slot: '', url: '' })
    unset()
    expect(seen).not.toHaveBeenCalled()
  })
})

describe('bannerClickIntent', () => {
  it('opens a session on the chat page', () => {
    expect(bannerClickIntent({ slot: 'cron-ab12cd34', url: '/' }, safeInternalUrl)).toEqual({
      path: '/chat',
      slotKey: 'cron-ab12cd34',
    })
  })

  it("keeps a note's own deep link when it also names a session", () => {
    expect(bannerClickIntent({ slot: 'chat-1-2', url: '/members?member=m1' }, safeInternalUrl)).toEqual({
      path: '/members',
      search: '?member=m1',
    })
  })

  it('follows a dashboard deep link, with its query split off', () => {
    expect(bannerClickIntent({ url: '/notifications' }, safeInternalUrl)).toEqual({ path: '/notifications' })
    expect(bannerClickIntent({ url: '/chat?sid=chat-1-2' }, safeInternalUrl)).toEqual({
      path: '/chat',
      search: '?sid=chat-1-2',
    })
  })

  it('leaves the page alone for a note with no link, as the worker does for "/"', () => {
    expect(bannerClickIntent({ url: '/' }, safeInternalUrl)).toBeNull()
    expect(bannerClickIntent({}, safeInternalUrl)).toBeNull()
  })

  it('ignores a link that leaves the dashboard', () => {
    expect(bannerClickIntent({ url: '//evil.example/x' }, safeInternalUrl)).toBeNull()
    expect(bannerClickIntent({ url: 'https://evil.example/x' }, safeInternalUrl)).toBeNull()
  })
})

describe('installSwNotificationClick', () => {
  const original = Object.getOwnPropertyDescriptor(navigator, 'serviceWorker')
  afterEach(() => {
    if (original) Object.defineProperty(navigator, 'serviceWorker', original)
    else Reflect.deleteProperty(navigator, 'serviceWorker')
  })

  it('forwards the worker message to the handler and uninstalls cleanly', () => {
    const listeners = new Set<(e: MessageEvent) => void>()
    const container = {
      addEventListener: (_: string, fn: (e: MessageEvent) => void) => listeners.add(fn),
      removeEventListener: (_: string, fn: (e: MessageEvent) => void) => listeners.delete(fn),
    }
    Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: container })
    const seen = vi.fn()
    const unset = setNotificationClickHandler(seen)
    const uninstall = installSwNotificationClick()
    expect(listeners.size).toBe(1)
    const [listener] = Array.from(listeners)
    listener({ data: { type: NOTIFICATION_CLICK_MESSAGE, slot: 'chat-3-4' } } as MessageEvent)
    listener({ data: { type: 'kc-push-probe' } } as MessageEvent)
    expect(seen).toHaveBeenCalledTimes(1)
    expect(seen).toHaveBeenCalledWith({ slot: 'chat-3-4', url: undefined })
    uninstall()
    expect(listeners.size).toBe(0)
    unset()
  })
})
