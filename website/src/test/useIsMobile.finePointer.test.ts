import { afterEach, describe, expect, it, vi } from 'vitest'
import { widthIsPhone } from '../hooks/useIsMobile'

/** A matchMedia where only the width query and the pointer query answer. */
function mockViewport(width: number, finePointer: boolean) {
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: width })
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    writable: true,
    value: vi.fn((q: string) => ({
      matches: q.includes('max-width') ? width <= 767 : q.includes('pointer: fine') ? finePointer : false,
      media: q, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    })),
  })
}

describe('widthIsPhone: the desktop layout reaches 480px for a fine pointer', () => {
  afterEach(() => vi.restoreAllMocks())

  it('a mouse keeps the desktop form from 480px up', () => {
    for (const w of [760, 700, 600, 500, 480]) { mockViewport(w, true); expect(widthIsPhone()).toBe(false) }
  })
  it('a mouse gets the phone form under 480px', () => {
    mockViewport(470, true)
    expect(widthIsPhone()).toBe(true)
  })
  it('a device without a fine pointer keeps the phone form under 768px', () => {
    mockViewport(700, false)
    expect(widthIsPhone()).toBe(true)
  })
  it('anything 768px and up is the desktop form', () => {
    mockViewport(768, false)
    expect(widthIsPhone()).toBe(false)
  })
})
