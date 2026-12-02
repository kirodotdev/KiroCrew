import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { SettingsSelect, SettingsToggle } from '../components/settings'
import { HOVER_LEAVE_GRACE_MS, HOVER_OPEN_DELAY_MS } from '../components/InfoTip'
import { pressMouse } from './mousePress'

describe('InfoTip in a settings row', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('keeps tooltip clicks separate from row activation', () => {
    const onChange = vi.fn()
    render(
      <SettingsToggle label="Example setting" hint="Help text" checked={false} onChange={onChange} />
    )

    fireEvent.click(screen.getByRole('button', { name: 'More information' }))
    expect(onChange).not.toHaveBeenCalled()
    const tip = screen.getByRole('tooltip')
    expect(tip).toHaveTextContent('Help text')
    expect(tip.parentElement).toBe(document.body)
    // A press inside the bubble (which pins the tip) and the click that follows
    // reach neither the row's handler nor anything that would close the tip.
    fireEvent.pointerDown(tip, { pointerType: 'mouse', button: 0 })
    pressMouse(tip)
    fireEvent.click(tip)
    expect(onChange).not.toHaveBeenCalled()
    expect(screen.getByRole('tooltip')).toBe(tip)

    // The row's own press path: its label, which passes the press to the switch.
    fireEvent.click(screen.getByText('Example setting'))
    expect(onChange).toHaveBeenCalledTimes(1)
    expect(onChange).toHaveBeenCalledWith(true)
  })

  it('a press inside a hover-opened bubble pins the tip without flipping the row', () => {
    const onChange = vi.fn()
    render(
      <SettingsToggle label="Example setting" hint="Help text" checked={false} onChange={onChange} />
    )
    const glyph = screen.getByRole('button', { name: 'More information' })
    fireEvent.pointerEnter(glyph, { pointerType: 'mouse' })
    // Hover opens only once the mouse has rested on the glyph for the delay.
    act(() => { vi.advanceTimersByTime(HOVER_OPEN_DELAY_MS + 1) })
    const tip = screen.getByRole('tooltip')
    fireEvent.pointerDown(tip, { pointerType: 'mouse', button: 0 })
    fireEvent.mouseDown(tip)
    fireEvent.click(tip)
    expect(onChange).not.toHaveBeenCalled()
    expect(screen.getByRole('tooltip')).toBe(tip)
    // Pinned by the press: once the pointer has left glyph and bubble, leaving
    // does not close it and an outside press does -- with the row still
    // untouched by anything that happened inside the bubble.
    fireEvent.pointerLeave(glyph, { pointerType: 'mouse' })
    fireEvent.pointerLeave(tip, { pointerType: 'mouse' })
    act(() => { vi.advanceTimersByTime(HOVER_LEAVE_GRACE_MS + 1) })
    expect(screen.getByRole('tooltip')).toBe(tip)
    pressMouse(document.body)
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
    expect(onChange).not.toHaveBeenCalled()
  })

  it('a settings row places its tip above the glyph, never over the control beneath the label', () => {
    // Beside-the-glyph placement top-aligns a tall bubble with the label, so on
    // a field row (control under the label) the bubble sat over the control and
    // its click swallowing left the reader unable to press it. Rows ask for
    // 'top' so the bubble opens over the row above instead.
    Object.defineProperty(window, 'innerHeight', { value: 900, configurable: true })
    render(<SettingsToggle label="Placed" hint="Help text" checked={false} onChange={() => {}} />)
    const btn = screen.getByRole('button', { name: /more information/i })
    btn.getBoundingClientRect = () => ({ left: 100, top: 400, right: 116, bottom: 416, width: 16, height: 16, x: 100, y: 400, toJSON: () => ({}) }) as DOMRect
    fireEvent.click(btn)
    const tip = screen.getByRole('tooltip')
    expect(tip.style.top).toBe('')
    expect(parseFloat(tip.style.bottom)).toBe(900 - 400 + 10)
  })

  it('a select row tip points at its own glyph, so the row it explains stays clear', () => {
    // The bubble lies over the row above; its pointer is what ties it to the
    // glyph that opened it. It sits on the bubble's lower edge, centred on the
    // glyph, and stays out of the accessibility tree and the pointer's way.
    Object.defineProperty(window, 'innerHeight', { value: 900, configurable: true })
    Object.defineProperty(window, 'innerWidth', { value: 1280, configurable: true })
    render(<SettingsSelect label="Conversation handoffs" hint="Help text" value="a" options={['a', 'b']} onChange={() => {}} />)
    const btn = screen.getByRole('button', { name: /more information/i })
    btn.getBoundingClientRect = () => ({ left: 200, top: 400, right: 216, bottom: 416, width: 16, height: 16, x: 200, y: 400, toJSON: () => ({}) }) as DOMRect
    fireEvent.focus(btn)
    const tip = screen.getByRole('tooltip')
    expect(btn).toHaveAttribute('aria-describedby', tip.id)
    expect(tip.style.maxWidth).toBe('300px')
    // The bubble starts just left of the glyph, not centred over it, so
    // the row above keeps its label in view.
    expect(parseFloat(tip.style.left)).toBe(208 - 20)
    const pointer = document.querySelector<HTMLElement>('[data-infotip-pointer]')!
    expect(pointer).not.toBeNull()
    expect(pointer).toHaveAttribute('aria-hidden', 'true')
    expect(pointer.className).toContain('pointer-events-none')
    expect(parseFloat(pointer.style.left) + parseFloat(pointer.style.width) / 2).toBe(208)
    expect(parseFloat(pointer.style.bottom) + parseFloat(pointer.style.height) / 2).toBe(parseFloat(tip.style.bottom))
    fireEvent.keyDown(btn, { key: 'Escape' })
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
    expect(document.querySelector('[data-infotip-pointer]')).toBeNull()
  })

  it('a clamped tip keeps its pointer on the glyph at a phone width', () => {
    Object.defineProperty(window, 'innerHeight', { value: 800, configurable: true })
    Object.defineProperty(window, 'innerWidth', { value: 390, configurable: true })
    render(<SettingsSelect label="Conversation handoffs" hint="Help text" value="a" options={['a', 'b']} onChange={() => {}} />)
    const btn = screen.getByRole('button', { name: /more information/i })
    btn.getBoundingClientRect = () => ({ left: 300, top: 400, right: 316, bottom: 416, width: 16, height: 16, x: 300, y: 400, toJSON: () => ({}) }) as DOMRect
    fireEvent.focus(btn)
    const tip = screen.getByRole('tooltip')
    // Too little room right of the glyph even for the narrowest bubble: it
    // narrows to 200px, moves left to the 8px margin, and the pointer still
    // marks the glyph.
    expect(tip.style.maxWidth).toBe('200px')
    expect(parseFloat(tip.style.left)).toBe(390 - 200 - 8)
    const pointer = document.querySelector<HTMLElement>('[data-infotip-pointer]')!
    expect(parseFloat(pointer.style.left) + parseFloat(pointer.style.width) / 2).toBe(308)
  })

  it('a phone-width tip narrows to the room right of its glyph instead of sliding over the row above', () => {
    Object.defineProperty(window, 'innerHeight', { value: 800, configurable: true })
    Object.defineProperty(window, 'innerWidth', { value: 390, configurable: true })
    render(<SettingsSelect label="Conversation handoffs" hint="Help text" value="a" options={['a', 'b']} onChange={() => {}} />)
    const btn = screen.getByRole('button', { name: /more information/i })
    btn.getBoundingClientRect = () => ({ left: 160, top: 400, right: 176, bottom: 416, width: 16, height: 16, x: 160, y: 400, toJSON: () => ({}) }) as DOMRect
    fireEvent.focus(btn)
    const tip = screen.getByRole('tooltip')
    expect(parseFloat(tip.style.left)).toBe(168 - 20)
    expect(tip.style.maxWidth).toBe(`${390 - 8 - 148}px`)
    const pointer = document.querySelector<HTMLElement>('[data-infotip-pointer]')!
    expect(parseFloat(pointer.style.left) + parseFloat(pointer.style.width) / 2).toBe(168)
  })
})
