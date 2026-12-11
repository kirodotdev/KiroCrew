import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  NOTIFICATION_CLICK_MESSAGE,
  emitNotificationClick,
  installSwNotificationClick,
  onNotificationClick,
  parseNotificationClickMessage,
} from './notificationClick'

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
  it('reaches every handler, survives a throwing one, and stops after unsubscribe', () => {
    const seen = vi.fn()
    const offThrowing = onNotificationClick(() => {
      throw new Error('boom')
    })
    const off = onNotificationClick(seen)
    emitNotificationClick({ slot: 'cron-ab12cd34' })
    expect(seen).toHaveBeenCalledWith({ slot: 'cron-ab12cd34', url: undefined })
    off()
    offThrowing()
    emitNotificationClick({ slot: 'cron-ab12cd34' })
    expect(seen).toHaveBeenCalledTimes(1)
  })

  it('drops a click that names neither a slot nor a url', () => {
    const seen = vi.fn()
    const off = onNotificationClick(seen)
    emitNotificationClick({})
    emitNotificationClick({ slot: '', url: '' })
    off()
    expect(seen).not.toHaveBeenCalled()
  })
})

describe('installSwNotificationClick', () => {
  const original = Object.getOwnPropertyDescriptor(navigator, 'serviceWorker')
  afterEach(() => {
    if (original) Object.defineProperty(navigator, 'serviceWorker', original)
    else Reflect.deleteProperty(navigator, 'serviceWorker')
  })

  it('forwards the worker message to the handlers and uninstalls cleanly', () => {
    const listeners = new Set<(e: MessageEvent) => void>()
    const container = {
      addEventListener: (_: string, fn: (e: MessageEvent) => void) => listeners.add(fn),
      removeEventListener: (_: string, fn: (e: MessageEvent) => void) => listeners.delete(fn),
    }
    Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: container })
    const seen = vi.fn()
    const off = onNotificationClick(seen)
    const uninstall = installSwNotificationClick()
    expect(listeners.size).toBe(1)
    const [listener] = Array.from(listeners)
    listener({ data: { type: NOTIFICATION_CLICK_MESSAGE, slot: 'chat-3-4' } } as MessageEvent)
    listener({ data: { type: 'kc-push-probe' } } as MessageEvent)
    expect(seen).toHaveBeenCalledTimes(1)
    expect(seen).toHaveBeenCalledWith({ slot: 'chat-3-4', url: undefined })
    uninstall()
    expect(listeners.size).toBe(0)
    off()
  })
})
