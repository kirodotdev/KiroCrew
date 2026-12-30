/**
 * A control turned off by its `<fieldset>` carries no `disabled` attribute, and
 * `focus()` on it does nothing. The trap must not pick one as its first or last
 * stop, or Tab is swallowed and no button in the dialog is reachable.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useRef } from 'react'
import { fireEvent, render, screen } from '@testing-library/react'
import { useDialogFocusTrap } from './useDialogFocusTrap'

const noop = () => {}

function Dialog({ last = false }: { last?: boolean }) {
  const ref = useRef<HTMLDivElement>(null)
  useDialogFocusTrap(ref, noop)
  const held = <fieldset disabled><input type="checkbox" aria-label="Held" /><button tabIndex={0}>Held too</button></fieldset>
  return (
    <div ref={ref} role="dialog" tabIndex={-1}>
      {!last && held}
      <button>Cancel</button>
      <button>Go</button>
      {last && held}
    </div>
  )
}

describe('useDialogFocusTrap — controls a fieldset turned off', () => {
  // A browser's `:disabled` covers a control inside a disabled fieldset; the test DOM's
  // covers only the control's own attribute.
  beforeEach(() => {
    const own = Element.prototype.matches
    vi.spyOn(Element.prototype, 'matches').mockImplementation(function (this: Element, selector: string) {
      return own.call(this, selector) || (selector === ':disabled' && this.closest('fieldset[disabled]') !== null)
    })
  })
  afterEach(() => { vi.restoreAllMocks() })

  it('moves focus in to the first control that takes it', () => {
    render(<Dialog />)
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus()
  })

  it('Tab from the last control wraps to the first that takes focus', () => {
    render(<Dialog />)
    const go = screen.getByRole('button', { name: 'Go' })
    go.focus()
    fireEvent.keyDown(go, { key: 'Tab' })
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus()
  })

  it('Shift+Tab from the first control wraps to the last that takes focus', () => {
    render(<Dialog last />)
    const cancel = screen.getByRole('button', { name: 'Cancel' })
    cancel.focus()
    fireEvent.keyDown(cancel, { key: 'Tab', shiftKey: true })
    expect(screen.getByRole('button', { name: 'Go' })).toHaveFocus()
  })
})
