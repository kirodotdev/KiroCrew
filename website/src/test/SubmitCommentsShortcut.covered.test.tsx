import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act } from '@testing-library/react'
import { CommentList, type InlineComment } from '../components/CommentOverlay'
import { IS_MAC } from '../hooks/useKeyboardShortcuts'
import '../i18n'

// The submit chord hit-tests its submit button when the key arrives
// (`elementOnScreen`, the real one here), so a surface drawn over the button,
// such as the maximized dock terminal or a sheet, keeps the key from pressing
// a button no pointer could. happy-dom has no layout: the box and the hit
// test are stubbed.

const COMMENTS: InlineComment[] = [{ id: 'c1', anchor: 'first paragraph', text: 'tighten this' }]
const mod = IS_MAC ? { metaKey: true } : { ctrlKey: true }

/** True when a listener claimed the keystroke. */
function press(target: EventTarget = document.body): boolean {
  let claimed = false
  act(() => {
    claimed = !target.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', cancelable: true, bubbles: true, composed: true, ...mod }))
  })
  return claimed
}

const realFromPoint = Object.getOwnPropertyDescriptor(document, 'elementFromPoint')
let onTop: Element | null = null

beforeEach(() => {
  onTop = null
  localStorage.clear()
  document.body.replaceChildren()
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(700, 600, 300, 80))
  Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: () => onTop })
})
afterEach(() => {
  vi.restoreAllMocks()
  if (realFromPoint) Object.defineProperty(document, 'elementFromPoint', realFromPoint)
  else delete (document as unknown as { elementFromPoint?: unknown }).elementFromPoint
})

describe('Submit All chord under a covering surface', () => {
  it('sends nothing while a surface is drawn over Submit All, and sends once it is gone', () => {
    const onSubmitAll = vi.fn()
    render(<CommentList comments={COMMENTS} onEdit={vi.fn()} onRemove={vi.fn()} onSubmitAll={onSubmitAll} shortcut />)
    const button = screen.getByText(/Submit All/).closest('button')!
    const terminal = document.createElement('div')
    document.body.appendChild(terminal)

    onTop = terminal
    expect(press()).toBe(false)
    expect(onSubmitAll).not.toHaveBeenCalled()
    // A key on the covered button itself is claimed, and sends nothing either.
    expect(press(button)).toBe(true)
    expect(onSubmitAll).not.toHaveBeenCalled()

    // Part of the list still shows, but the button does not: still nothing.
    onTop = button.parentElement
    expect(press()).toBe(false)
    expect(onSubmitAll).not.toHaveBeenCalled()

    onTop = button
    expect(press()).toBe(true)
    expect(onSubmitAll).toHaveBeenCalledTimes(1)
  })

  it('sends nothing for a Submit All squeezed to no size', () => {
    const onSubmitAll = vi.fn()
    render(<CommentList comments={COMMENTS} onEdit={vi.fn()} onRemove={vi.fn()} onSubmitAll={onSubmitAll} shortcut />)
    onTop = screen.getByText(/Submit All/).closest('button')
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(700, 600, 0, 0))
    expect(press()).toBe(false)
    expect(onSubmitAll).not.toHaveBeenCalled()
  })
})
