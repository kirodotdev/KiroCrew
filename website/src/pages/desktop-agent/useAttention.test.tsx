/**
 * When the person attends to the desktop agent's panel (`useAttention`), the
 * one ruling between its face and its icon: the pointer over it, after
 * REVEAL_IN_MS and until REVEAL_OUT_MS after it left; a summons for the field, a
 * press that opens it, a focus moved by a key, or a field they are in, until
 * the keys leave the window or a request is on its way. A touch, a press on a
 * button, a focus a program or the window gives, and anything out of view are
 * no attention.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { carryFocus } from '../../lib/quietFocusReturn'
import { KEYS_BACK_MS, KEYS_WAIT_MS, REVEAL_IN_MS, REVEAL_OUT_MS, useAttention, type Attention, type AttentionInputs } from './useAttention'

let now: Attention
function Panel(props: AttentionInputs) {
  now = useAttention(props)
  return <div data-testid="panel" {...now.handlers}><button type="button">Stop</button><button type="button">Send</button><input aria-label="field" /></div>
}
const IDLE: AttentionInputs = { inView: true, summons: 0, typing: true, live: false, hovers: true }
function mount(props: Partial<AttentionInputs> = {}) {
  let all = { ...IDLE, ...props }
  const view = render(<Panel {...all} />)
  return { set: (next: Partial<AttentionInputs>) => { all = { ...all, ...next }; view.rerender(<Panel {...all} />) } }
}
const panel = () => screen.getByTestId('panel')
const after = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })
const over = (pointerType = 'mouse') => fireEvent.pointerEnter(panel(), { pointerType })
const off = () => fireEvent.pointerLeave(panel(), { pointerType: 'mouse' })
let keys = true

beforeEach(() => {
  vi.useFakeTimers()
  keys = true
  vi.spyOn(document, 'hasFocus').mockImplementation(() => keys)
})
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('useAttention: the pointer', () => {
  it('attends REVEAL_IN_MS after it came, until REVEAL_OUT_MS after it left, and holds nothing', () => {
    mount()
    over()
    after(REVEAL_IN_MS - 1)
    expect(now.attended).toBe(false)
    after(1)
    expect([now.attended, now.held]).toEqual([true, false])
    off()
    after(REVEAL_OUT_MS - 1)
    expect(now.attended).toBe(true)
    after(1)
    expect(now.attended).toBe(false)
  })

  it('the browser only remembers as the panel comes back is not on it, until it is seen at another place', () => {
    const at = (x: number) => { fireEvent.pointerMove(panel(), { pointerType: 'mouse', clientX: x, clientY: 9 }); after(1_000) }
    const { set } = mount()
    at(40)
    expect(now.over).toBe(true)
    set({ inView: false })
    set({ inView: true, summons: 1 })
    // The pointer is far away by now: these come with none there, and no leave ever follows.
    fireEvent.pointerEnter(panel(), { pointerType: 'mouse', clientX: 40, clientY: 9 })
    at(40)
    expect([now.over, now.held]).toEqual([false, true])
    keys = false
    fireEvent.blur(window)
    after(KEYS_BACK_MS)
    expect(now.attended).toBe(false)
    at(41)
    expect(now.over).toBe(true)
  })

  it('that only crosses the panel, or comes back before it closed, changes nothing', () => {
    mount()
    over()
    after(REVEAL_IN_MS - 1)
    off()
    after(1_000)
    expect(now.attended).toBe(false)
    over()
    after(REVEAL_IN_MS)
    off()
    after(REVEAL_OUT_MS - 1)
    over()
    after(1_000)
    expect(now.attended).toBe(true)
  })

  it('shows no face under a press: a quick click on the icon stays a click on it, and the face comes after', () => {
    mount()
    over()
    after(REVEAL_IN_MS - 20)
    fireEvent.pointerDown(panel())
    after(500)
    expect(now.attended).toBe(false)
    fireEvent.pointerUp(panel())
    after(0)
    expect(now.attended).toBe(true)
  })

  it('a press that left and came back still shows no face until it is let go', () => {
    mount()
    over()
    fireEvent.pointerDown(panel())
    off()
    over()
    after(1_000)
    expect(now.attended).toBe(false)
    fireEvent.pointerUp(panel())
    after(0)
    expect(now.attended).toBe(true)
  })

  it('a press a lock took the end of keeps no face away once the panel is back', () => {
    const { set } = mount()
    over()
    fireEvent.pointerDown(panel())
    set({ inView: false })
    set({ inView: true })
    over()
    after(REVEAL_IN_MS)
    expect(now.attended).toBe(true)
  })

  it('shows no face by itself where that would move what is under the pointer; a press still does', () => {
    mount({ hovers: false })
    over()
    after(10_000)
    expect(now.attended).toBe(false)
    act(() => now.hold())
    expect(now.attended).toBe(true)
  })

  it('a press that left the panel before it was let go shows no face', () => {
    mount()
    over()
    fireEvent.pointerDown(panel())
    off()
    fireEvent.pointerUp(document.body)
    after(1_000)
    expect(now.attended).toBe(false)
  })

  it('counts on a panel that came under it by its next move; a touch never does', () => {
    mount()
    fireEvent.pointerMove(panel(), { pointerType: 'touch' })
    after(1_000)
    expect(now.attended).toBe(false)
    fireEvent.pointerMove(panel(), { pointerType: 'mouse' })
    after(REVEAL_IN_MS)
    expect(now.attended).toBe(true)
  })
})

describe('useAttention: the keys', () => {
  it('a summons for the field holds in the render it comes in, until the window loses the keys', () => {
    const { set } = mount()
    set({ summons: 1 })
    expect([now.attended, now.held]).toEqual([true, true])
    after(60_000)
    expect(now.attended).toBe(true)
    fireEvent.blur(window)
    after(KEYS_BACK_MS)
    expect(now.attended).toBe(false)
  })

  it('a Tab past the last stop, whose keys the shell brings back, lets nothing go', () => {
    const { set } = mount()
    set({ summons: 1 })
    fireEvent.blur(window)
    after(KEYS_BACK_MS - 1)
    fireEvent.focus(window)
    after(60_000)
    expect(now.held).toBe(true)
  })

  it('a summons that comes before the shell says the panel shows holds at once, and still once it does', () => {
    const { set } = mount({ inView: false })
    set({ summons: 1 })
    expect([now.attended, now.held]).toEqual([true, true])
    set({ inView: true })
    expect([now.attended, now.held]).toEqual([true, true])
    set({ inView: false })
    set({ inView: true })
    expect(now.held).toBe(false)
  })

  it('a summons for the microphone holds nothing', () => {
    const { set } = mount({ typing: false })
    set({ summons: 1 })
    expect(now.attended).toBe(false)
  })

  it('a summons whose keys never come is let go', () => {
    keys = false
    const { set } = mount()
    set({ summons: 1 })
    expect(now.attended).toBe(true)
    after(KEYS_WAIT_MS)
    expect(now.attended).toBe(false)
  })

  it('a request on its way lets go, and its end takes nothing back', () => {
    const { set } = mount()
    set({ summons: 1 })
    set({ live: true })
    expect(now.attended).toBe(false)
    set({ live: false })
    expect(now.attended).toBe(false)
  })

  it('a focus a Tab moved holds; so does a press in a field, or a key; a press on a button does not', () => {
    mount()
    const [stop, send] = screen.getAllByRole('button')
    fireEvent.pointerDown(stop)
    act(() => stop.focus())
    expect(now.held).toBe(false)
    fireEvent.keyDown(stop, { key: 'Tab' })
    act(() => send.focus())
    expect(now.held).toBe(true)
    fireEvent.blur(window)
    after(KEYS_BACK_MS)
    expect(now.held).toBe(false)
    fireEvent.pointerDown(screen.getByRole('textbox'))
    expect(now.held).toBe(true)
    fireEvent.blur(window)
    after(KEYS_BACK_MS)
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'a' })
    expect(now.held).toBe(true)
  })

  it('a field that takes the focus as it comes back under the pointer holds nothing', () => {
    const { set } = mount()
    set({ summons: 1 })
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' })
    set({ live: true })
    set({ live: false })
    over()
    after(REVEAL_IN_MS)
    act(() => screen.getByRole('textbox').focus())
    off()
    after(REVEAL_OUT_MS)
    expect(now.attended).toBe(false)
  })

  it('a focus the program moves, or the window gives back, holds nothing', () => {
    mount()
    const [stop, send] = screen.getAllByRole('button')
    fireEvent.keyDown(stop, { key: 'Tab' })
    act(() => carryFocus(stop))
    expect(now.held).toBe(false)
    act(() => { fireEvent.focus(window); fireEvent.focus(stop) })
    expect(now.held).toBe(false)
    act(() => send.focus())
    expect(now.held).toBe(true)
  })

  it('a press that opens the panel holds', () => {
    mount()
    act(() => now.hold())
    expect(now.attended).toBe(true)
  })
})

describe('useAttention: out of view', () => {
  it('nobody attends, and what was there before counts for nothing once it is back', () => {
    const { set } = mount()
    set({ summons: 1 })
    over()
    after(REVEAL_IN_MS)
    set({ inView: false })
    expect([now.attended, now.held]).toEqual([false, false])
    over()
    after(1_000)
    set({ inView: true })
    after(1_000)
    expect(now.attended).toBe(false)
    over()
    after(REVEAL_IN_MS)
    expect(now.attended).toBe(true)
  })
})
