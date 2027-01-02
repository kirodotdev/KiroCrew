import { readFileSync } from 'node:fs'
import { cleanup, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import KeyboardChatViewport, { KeyboardGround, KeyboardSlide } from './KeyboardChatViewport'

const phone = vi.hoisted(() => ({ touch: true }))
vi.mock('../../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => phone.touch }))

const chat = () => render(
  <KeyboardChatViewport>
    <KeyboardSlide>
      <div data-keyboard-messages="" />
      <div data-keyboard-dock=""><KeyboardGround /><textarea aria-label="Message" /></div>
    </KeyboardSlide>
  </KeyboardChatViewport>,
).container

describe('the page colour between the composer and a phone\'s keyboard', () => {
  beforeEach(() => vi.stubGlobal('visualViewport', Object.assign(new EventTarget(), { width: 390, height: 659, offsetTop: 0, scale: 1 })))
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); phone.touch = true })

  it('is a box of the dock, there from the first render on', () => {
    const el = chat(), ground = el.querySelector('[data-keyboard-dock] > [data-keyboard-ground]')
    expect(ground).not.toBeNull()
    expect(el.querySelector('[data-keyboard-slot]')!.contains(ground)).toBe(true)
    // It moves with the dock, in the one box that is moved.
    expect(ground!.closest('[data-keyboard-slide]')).not.toBeNull()
  })

  it('hangs on no state, is a box as tall as the page, and is cut off where the chat ends', () => {
    const css = readFileSync('src/styles/liquid-glass.css', 'utf8'), rules = css.split('\n').filter(l => l.includes('data-keyboard-ground') && l.includes('{'))
    expect(rules).toHaveLength(1)
    expect(rules[0]).toMatch(/^\[data-keyboard-ground\] \{.*top: calc\(100% - 1px\); height: 100vh; background: var\(--bg\);/)
    expect(css).toMatch(/^\[data-keyboard-slot\] \{ overflow-y: clip; \}/m)
    expect(css).not.toContain('border-image: linear-gradient(var(--bg)')
  })

  it('is not there without a touch screen', () => {
    phone.touch = false
    const el = chat()
    expect(el.querySelector('[data-keyboard-ground], [data-keyboard-slot]')).toBeNull()
  })
})
