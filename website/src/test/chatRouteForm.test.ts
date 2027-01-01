import { afterEach, describe, expect, it, vi } from 'vitest'
import { isChatRoute } from '../lib/chatRoute'
import { touchFirstForm } from '../lib/touchLayoutForm'

afterEach(() => { vi.unstubAllGlobals() })

describe('isChatRoute', () => {
  it('matches the chat route in any case, as the router does', () => {
    expect(isChatRoute('/Chat')).toBe(true)
    expect(isChatRoute('/CHAT/some-slug')).toBe(true)
    expect(isChatRoute('/chat')).toBe(true)
    expect(isChatRoute('/')).toBe(true)
    expect(isChatRoute('/chats')).toBe(false)
    expect(isChatRoute('/settings')).toBe(false)
  })
})

describe('touchFirstForm without a browser', () => {
  it('returns null instead of reading window.location first', () => {
    vi.stubGlobal('window', undefined)
    expect(touchFirstForm()).toBeNull()
  })
})
