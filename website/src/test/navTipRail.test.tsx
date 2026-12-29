/**
 * Rail labels after an Unpin. Unpinning a row slides the rows below it up and
 * hands focus to the next row; neither may leave a label behind.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { useNavTip } from '../shell/nav/navTip'

function Row({ name }: { name: string }) {
  const { tip, rowRef, showTip, hideTip } = useNavTip<HTMLButtonElement>(true)
  return (
    <>
      <button ref={rowRef} type="button" onMouseEnter={showTip} onMouseLeave={hideTip} onFocus={showTip} onBlur={hideTip}>
        {name}
      </button>
      {tip && <div data-testid={`tip-${name}`} data-top={tip.top}>{name}</div>}
    </>
  )
}

function rectAt(el: HTMLElement, top: number) {
  vi.spyOn(el, 'getBoundingClientRect').mockReturnValue({ top, left: 0, height: 40, width: 40, right: 40, bottom: top + 40, x: 0, y: top, toJSON: () => ({}) } as DOMRect)
}

beforeEach(() => { vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'requestAnimationFrame', 'cancelAnimationFrame', 'Date'] }) })
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })

describe('rail labels', () => {
  it('shows one label at a time', () => {
    render(<><Row name="Chorus" /><Row name="Notes" /></>)
    fireEvent.mouseEnter(screen.getByRole('button', { name: 'Chorus' }))
    fireEvent.mouseEnter(screen.getByRole('button', { name: 'Notes' }))
    expect(screen.queryByTestId('tip-Chorus')).toBeNull()
    expect(screen.getByTestId('tip-Notes')).toBeInTheDocument()
  })

  it('follows its row when the row slides up', () => {
    render(<Row name="Notes" />)
    const row = screen.getByRole('button', { name: 'Notes' })
    rectAt(row, 200)
    fireEvent.mouseEnter(row)
    expect(screen.getByTestId('tip-Notes').dataset.top).toBe('200')
    rectAt(row, 160)
    act(() => { vi.advanceTimersByTime(32) })
    expect(screen.getByTestId('tip-Notes').dataset.top).toBe('160')
  })

  it('a follow frame after the hide timer does not bring the label back', () => {
    render(<Row name="Notes" />)
    const row = screen.getByRole('button', { name: 'Notes' })
    fireEvent.mouseEnter(row)
    fireEvent.mouseLeave(row)
    // One act batches the hide timer's setTip(null) with the next follow frame.
    act(() => { vi.advanceTimersByTime(170) })
    expect(screen.queryByTestId('tip-Notes')).toBeNull()
    expect(vi.getTimerCount()).toBe(0)
  })

  it('a focus that script moved after a click opens no label', () => {
    render(<Row name="Notes" />)
    const row = screen.getByRole('button', { name: 'Notes' })
    vi.spyOn(row, 'matches').mockImplementation(sel => sel === ':focus')
    fireEvent.focus(row)
    expect(screen.queryByTestId('tip-Notes')).toBeNull()
  })

  it('a keyboard focus still opens the label', () => {
    render(<Row name="Notes" />)
    const row = screen.getByRole('button', { name: 'Notes' })
    vi.spyOn(row, 'matches').mockImplementation(sel => sel === ':focus' || sel === ':focus-visible')
    fireEvent.focus(row)
    expect(screen.getByTestId('tip-Notes')).toBeInTheDocument()
  })
})
