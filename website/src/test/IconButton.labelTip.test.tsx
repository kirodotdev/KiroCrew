import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { IconButton } from '../components/ui'
import { OPEN_DELAY_MS } from '../components/InstantTip'

// An icon-only IconButton shows its own aria-label as an InstantTip on hover
// and on keyboard focus, so a user can read what the icon does before clicking.
describe('IconButton label tip', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('shows the aria-label on hover after the intent delay, and hides on leave', () => {
    render(<IconButton aria-label="Set a goal">*</IconButton>)
    const btn = screen.getByRole('button', { name: 'Set a goal' })
    fireEvent.mouseEnter(btn)
    expect(screen.queryByRole('tooltip')).toBeNull()
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    expect(screen.getByRole('tooltip')).toHaveTextContent('Set a goal')
    fireEvent.mouseLeave(btn)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('shows the aria-label at once on keyboard focus, and hides on Escape', () => {
    render(<IconButton aria-label="Open activity panel">*</IconButton>)
    act(() => { screen.getByRole('button', { name: 'Open activity panel' }).focus() })
    expect(screen.getByRole('tooltip')).toHaveTextContent('Open activity panel')
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('paints nothing on a focus the browser would not ring, such as a menu handing focus back after a mouse pick', () => {
    render(<IconButton aria-label="More actions">*</IconButton>)
    const btn = screen.getByRole('button', { name: 'More actions' })
    const matches = btn.matches.bind(btn)
    vi.spyOn(btn, 'matches').mockImplementation(sel => sel === ':focus-visible' ? false : matches(sel))
    fireEvent.focus(btn)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('does not add the hint as a description, which would repeat the name', () => {
    render(<IconButton aria-label="Set a goal">*</IconButton>)
    expect(screen.getByRole('button')).not.toHaveAttribute('aria-describedby')
  })

  it('keeps a caller title as the native tooltip and adds no bubble', () => {
    render(<IconButton aria-label="Full screen" title="Exit full screen (Esc)">*</IconButton>)
    const btn = screen.getByRole('button', { name: 'Full screen' })
    expect(btn).toHaveAttribute('title', 'Exit full screen (Esc)')
    fireEvent.focus(btn)
    fireEvent.mouseEnter(btn)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('fits the open hint to the viewport again when a press changes the name', () => {
    // The hint is fitted when it opens. A toggle near the right edge whose
    // press swaps a short name for a long one keeps the hint open, so the
    // long name must be fitted afresh or it runs off-screen.
    const saved = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetWidth')
    Object.defineProperty(HTMLElement.prototype, 'offsetWidth', {
      configurable: true,
      get() { return (this as HTMLElement).textContent?.startsWith('Long') ? 300 : 100 },
    })
    const savedInner = window.innerWidth
    Object.defineProperty(window, 'innerWidth', { value: 1024, configurable: true })
    try {
      const { rerender } = render(<IconButton aria-label="Short">*</IconButton>)
      const btn = screen.getByRole('button')
      // Anchor at 900: the 100px name fits (900 + 100 <= 1016), the 300px one does not.
      btn.getBoundingClientRect = () => ({ top: 200, left: 900, right: 924, bottom: 224, width: 24, height: 24, x: 900, y: 200, toJSON: () => ({}) }) as DOMRect
      act(() => { btn.focus() })
      expect(parseFloat(screen.getByRole('tooltip').style.left)).toBe(900)
      rerender(<IconButton aria-label="Long name">*</IconButton>)
      const long = screen.getByRole('tooltip')
      expect(long).toHaveTextContent('Long name')
      expect(parseFloat(long.style.left)).toBe(1024 - 8 - 300)
      // ...and back: the long name's fit must not strand the short one.
      rerender(<IconButton aria-label="Short">*</IconButton>)
      expect(parseFloat(screen.getByRole('tooltip').style.left)).toBe(900)
    } finally {
      Object.defineProperty(window, 'innerWidth', { value: savedInner, configurable: true })
      if (saved) Object.defineProperty(HTMLElement.prototype, 'offsetWidth', saved)
      else delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetWidth
    }
  })

  it.each([
    ['disabled', { disabled: true }],
    ['aria-disabled', { 'aria-disabled': true }],
    ['aria-disabled="true"', { 'aria-disabled': 'true' as const }],
  ])('shows no hint while %s, on hover or on keyboard focus', (_, off) => {
    render(<IconButton aria-label="Zoom out" {...off}>*</IconButton>)
    const btn = screen.getByRole('button', { name: 'Zoom out' })
    fireEvent.mouseEnter(btn)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    expect(screen.queryByRole('tooltip')).toBeNull()
    act(() => { btn.focus() })
    fireEvent.focus(btn)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it.each([
    ['disabled', { disabled: true }],
    ['aria-disabled', { 'aria-disabled': true }],
  ])('closes an open hint when the button turns %s, and shows it again on the next hover once enabled', (_, off) => {
    const { rerender } = render(<IconButton aria-label="Zoom out">*</IconButton>)
    const btn = screen.getByRole('button', { name: 'Zoom out' })
    fireEvent.mouseEnter(btn)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    expect(screen.getByRole('tooltip')).toHaveTextContent('Zoom out')
    rerender(<IconButton aria-label="Zoom out" {...off}>*</IconButton>)
    expect(screen.queryByRole('tooltip')).toBeNull()
    // Enabled again: the old bubble does not come back by itself.
    rerender(<IconButton aria-label="Zoom out">*</IconButton>)
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.mouseLeave(btn)
    fireEvent.mouseEnter(btn)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    expect(screen.getByRole('tooltip')).toHaveTextContent('Zoom out')
  })

  it('drops a pending open when the button turns disabled inside the intent delay', () => {
    const { rerender } = render(<IconButton aria-label="Zoom out">*</IconButton>)
    fireEvent.mouseEnter(screen.getByRole('button', { name: 'Zoom out' }))
    rerender(<IconButton aria-label="Zoom out" aria-disabled>*</IconButton>)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    rerender(<IconButton aria-label="Zoom out">*</IconButton>)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('leaves no stale hint behind a caller title that comes and goes', () => {
    const { rerender } = render(<IconButton aria-label="Copy">*</IconButton>)
    fireEvent.mouseEnter(screen.getByRole('button', { name: 'Copy' }))
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS) })
    expect(screen.getByRole('tooltip')).toHaveTextContent('Copy')
    rerender(<IconButton aria-label="Copy" title="">*</IconButton>)
    rerender(<IconButton aria-label="Copy">*</IconButton>)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('still runs the caller handlers for the same events', () => {
    const onFocus = vi.fn()
    const onMouseEnter = vi.fn()
    const onBlur = vi.fn()
    render(<IconButton aria-label="More" onFocus={onFocus} onMouseEnter={onMouseEnter} onBlur={onBlur}>*</IconButton>)
    const btn = screen.getByRole('button', { name: 'More' })
    fireEvent.mouseEnter(btn)
    fireEvent.focus(btn)
    fireEvent.blur(btn)
    expect(onMouseEnter).toHaveBeenCalledTimes(1)
    expect(onFocus).toHaveBeenCalledTimes(1)
    expect(onBlur).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })
})
