import { describe, expect, it } from 'vitest'
import { speakRepliesOf, speaksRepliesOf, speaksRepliesWithFallback } from './autoSpeakSlots'

describe('speakRepliesOf', () => {
  it('speaks a chat until its registration ends', () => {
    const end = speakRepliesOf('chat-a')
    expect(speaksRepliesOf('chat-a')).toBe(true)
    expect(speaksRepliesOf('chat-b')).toBe(false)
    end()
    expect(speaksRepliesOf('chat-a')).toBe(false)
  })

  it('keeps a chat registered twice spoken until both end, and ending twice counts once', () => {
    const first = speakRepliesOf('chat-a')
    const second = speakRepliesOf('chat-a')
    first()
    first()
    expect(speaksRepliesOf('chat-a')).toBe(true)
    second()
    expect(speaksRepliesOf('chat-a')).toBe(false)
  })

  it('falls back to the webview\'s speech only while a registration that asked for it lasts', () => {
    const plain = speakRepliesOf('chat-a')
    expect(speaksRepliesWithFallback('chat-a')).toBe(false)
    const withFallback = speakRepliesOf('chat-a', { clientFallback: true })
    expect(speaksRepliesWithFallback('chat-a')).toBe(true)
    withFallback()
    expect(speaksRepliesWithFallback('chat-a')).toBe(false)
    expect(speaksRepliesOf('chat-a')).toBe(true)
    plain()
  })
})
