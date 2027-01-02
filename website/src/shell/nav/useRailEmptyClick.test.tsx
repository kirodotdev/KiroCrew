import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { useRailEmptyClick } from './useRailEmptyClick'

function Rail({ toggle }: { toggle: () => void }) {
  const rail = useRailEmptyClick({ collapsed: true, toggleNav: toggle })
  return (
    <>
      <nav data-testid="rail" {...rail.navProps} style={rail.navStyle}>
        <button type="button">icon</button>
        <div data-testid="empty" />
      </nav>
      {rail.tipNode}
    </>
  )
}

describe('useRailEmptyClick', () => {
  it('toggles the rail on a click in empty space', () => {
    const toggle = vi.fn()
    render(<Rail toggle={toggle} />)
    fireEvent.click(screen.getByTestId('empty'))
    expect(toggle).toHaveBeenCalledTimes(1)
  })

  it('leaves an icon, a drag and a right-click alone', () => {
    const toggle = vi.fn()
    render(<Rail toggle={toggle} />)
    fireEvent.click(screen.getByText('icon'))
    const empty = screen.getByTestId('empty')
    fireEvent.pointerDown(empty, { clientX: 0, clientY: 0 })
    fireEvent.click(empty, { clientX: 30, clientY: 0 })
    fireEvent.click(empty, { button: 2 })
    expect(toggle).not.toHaveBeenCalled()
  })

  it('shows a pointer cursor over empty space only', () => {
    render(<Rail toggle={() => {}} />)
    const rail = screen.getByTestId('rail')
    fireEvent.pointerMove(screen.getByText('icon'))
    expect(rail.style.cursor).toBe('')
    fireEvent.pointerMove(screen.getByTestId('empty'))
    expect(rail.style.cursor).toBe('pointer')
  })
})
