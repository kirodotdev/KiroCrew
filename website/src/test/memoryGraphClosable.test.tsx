import { fireEvent, render, screen } from '@testing-library/react'
import { useLayoutEffect, useRef } from 'react'
import { describe, expect, it } from 'vitest'
import { useClosable } from '../pages/overview/memoryGraph/useClosable'

/** Shows the failure, and closes it once in a layout effect: right after the
 *  commit that first shows it, before any passive effect of that commit runs. */
function Notice({ failure, retrying }: { failure: Error | null; retrying: boolean }) {
  const [shown, close] = useClosable(failure, retrying)
  const closedOnce = useRef(false)
  useLayoutEffect(() => { if (shown && !closedOnce.current) { closedOnce.current = true; close() } })
  return shown ? <p role="alert">{shown.message}</p> : null
}

describe('useClosable', () => {
  it('keeps a failure closed when the close lands right after the commit that ends the read', () => {
    const view = render(<Notice failure={null} retrying />)
    view.rerender(<Notice failure={new Error('refresh refused')} retrying={false} />)
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('shows the same failure again once a later read ends', () => {
    const failure = new Error('refresh refused')
    function Closable({ retrying }: { retrying: boolean }) {
      const [shown, close] = useClosable(failure, retrying)
      return shown ? <button type="button" onClick={close}>{shown.message}</button> : null
    }
    const view = render(<Closable retrying={false} />)
    fireEvent.click(screen.getByRole('button'))
    expect(screen.queryByRole('button')).toBeNull()
    view.rerender(<Closable retrying />)
    expect(screen.queryByRole('button')).toBeNull()
    view.rerender(<Closable retrying={false} />)
    expect(screen.getByRole('button').textContent).toBe('refresh refused')
  })
})
