/**
 * A dialog that defers its initial focus (`deferFocus`) opens with the caret in
 * the field it marked `autoFocus`; without a deferral the trap moves focus to the
 * first control (usually the header's Close).
 */
import { describe, expect, it } from 'vitest'
import { useRef } from 'react'
import { render, screen, waitFor } from '@testing-library/react'
import { useDialogFocusTrap } from './useDialogFocusTrap'

function Dialog({ autoFocusField }: { autoFocusField: boolean }) {
  const ref = useRef<HTMLDivElement>(null)
  useDialogFocusTrap(ref, () => {}, { deferFocus: true })
  return (
    <div ref={ref} role="dialog">
      <button type="button">Close</button>
      <input aria-label="Name" autoFocus={autoFocusField} />
    </div>
  )
}

describe('useDialogFocusTrap — initial focus', () => {
  it('keeps the focus on a field the dialog marked autoFocus', async () => {
    render(<Dialog autoFocusField />)
    await new Promise(requestAnimationFrame)
    expect(document.activeElement).toBe(screen.getByLabelText('Name'))
  })

  it('still focuses the first control when nothing inside holds focus', async () => {
    render(<Dialog autoFocusField={false} />)
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Close' })))
  })
})
