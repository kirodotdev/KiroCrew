import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  NOTIFICATION_CLICK_MESSAGE,
  bannerClickPath,
  emitNotificationClick,
  installSwNotificationClick,
  parseNotificationClickMessage,
  setNotificationClickHandler,
} from './notificationClick'
import { safeInternalUrl } from '../components/notifications/notifMeta'
import { chatDeepLinkSlot } from '../utils/navIntent'
import { opensElsewhereOf } from '../pages/chat-sidebar/rows'
import type { Slot } from '../pages/chat-sidebar/types'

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


describe('bannerClickPath', () => {
  it('opens a session through its chat address, which names the session for the in-app opener', () => {
    const path = bannerClickPath({ slot: 'cron-ab12cd34', url: '/' }, safeInternalUrl)
    expect(path).toBe('/chat?sid=cron-ab12cd34')
    expect(chatDeepLinkSlot(path as string)).toBe('cron-ab12cd34')
  })

  it("opens a Bot's DM thread on its Members page, as its sidebar row does, not on the chat page", () => {
    const thread = { key: 'member-m1', mode: 'member', agent: 'm1' } as Slot
    const slotPage = (sid: string) => (sid === thread.key ? opensElsewhereOf(thread) : null)
    expect(bannerClickPath({ slot: 'member-m1', url: '/' }, safeInternalUrl, slotPage)).toBe('/members?member=m1')
    // A session the chat page renders keeps its chat address.
    expect(bannerClickPath({ slot: 'chat-1-2' }, safeInternalUrl, slotPage)).toBe('/chat?sid=chat-1-2')
  })

  it('escapes the slot in the address', () => {
    expect(bannerClickPath({ slot: 'a b&c' }, safeInternalUrl)).toBe('/chat?sid=a%20b%26c')
  })

  it("keeps a note's own deep link when it also names a session", () => {
    expect(bannerClickPath({ slot: 'chat-1-2', url: '/members?member=m1' }, safeInternalUrl)).toBe('/members?member=m1')
  })

  it("passes a chat deep link through whole, so the opener reads the session off it", () => {
    const path = bannerClickPath({ slot: 'chat-1-2', url: '/chat?sid=chat-1-2' }, safeInternalUrl)
    expect(path).toBe('/chat?sid=chat-1-2')
    expect(chatDeepLinkSlot(path as string)).toBe('chat-1-2')
  })

  it('leaves the page alone for a note with no link, as the worker does for "/"', () => {
    expect(bannerClickPath({ url: '/' }, safeInternalUrl)).toBeNull()
    expect(bannerClickPath({}, safeInternalUrl)).toBeNull()
  })

  it('ignores a link that leaves the dashboard', () => {
    expect(bannerClickPath({ url: '//evil.example/x' }, safeInternalUrl)).toBeNull()
    expect(bannerClickPath({ url: 'https://evil.example/x' }, safeInternalUrl)).toBeNull()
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
