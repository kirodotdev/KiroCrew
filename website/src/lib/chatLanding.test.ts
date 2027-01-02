import { afterEach, describe, expect, it } from 'vitest'
import { openChatAtRoot } from './chatLanding'

const at = (address: string): string => {
  window.history.replaceState({ kept: 1 }, '', address)
  const length = window.history.length
  openChatAtRoot()
  // The entry is rewritten, not added: Back leaves the page as it did.
  expect(window.history.length).toBe(length)
  expect(window.history.state).toEqual({ kept: 1 })
  return window.location.pathname + window.location.search + window.location.hash
}

afterEach(() => { window.history.replaceState(null, '', '/') })

describe('openChatAtRoot', () => {
  it.each([
    ['/', '/chat'],
    ['/?token=abc', '/chat?token=abc'],
    ['/?sid=chat-1&mid=m2#row-3', '/chat?sid=chat-1&mid=m2#row-3'],
  ])('puts the chat page in place of %s', (address, landed) => {
    expect(at(address)).toBe(landed)
  })

  it.each(['/chat', '/settings/display', '/popout/chat?sid=a'])('leaves %s alone', (address) => {
    expect(at(address)).toBe(address)
  })
})
