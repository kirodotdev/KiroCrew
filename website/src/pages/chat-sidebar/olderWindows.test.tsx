/**
 * The button the Older Sessions pane shows to search the next older window, at its interface.
 */
import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render } from '@testing-library/react'
import { SearchOlderButton } from './olderWindows'

const idle = { nextCount: 150 as number | null, loading: false, failed: false, exhausted: false, local: false, loadNext: () => {} }

describe('SearchOlderButton', () => {
  it('offers the next window', () => {
    const loadNext = vi.fn()
    const { getByTestId } = render(<SearchOlderButton older={{ ...idle, loadNext }} />)
    const button = getByTestId('search-older-button')
    expect(button).toHaveTextContent('Search the next 150 older sessions')
    fireEvent.click(button)
    expect(loadNext).toHaveBeenCalledOnce()
  })

  it('keeps the busy button focusable and ignores a press while a window is being searched', () => {
    const loadNext = vi.fn()
    const { getByTestId } = render(<SearchOlderButton older={{ ...idle, loading: true, loadNext }} />)
    const button = getByTestId('search-older-button')
    expect(button).not.toBeDisabled()
    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(button).toHaveAttribute('aria-busy', 'true')
    button.focus()
    fireEvent.click(button)
    expect(loadNext).not.toHaveBeenCalled()
    expect(document.activeElement).toBe(button)
  })

  it('names one session in the singular', () => {
    const { getByTestId } = render(<SearchOlderButton older={{ ...idle, nextCount: 1 }} />)
    expect(getByTestId('search-older-button')).toHaveTextContent('Search the next 1 older session')
    expect(getByTestId('search-older-button').textContent).not.toMatch(/sessions/)
  })

  it('moves focus to the all-searched line that replaces the pressed button', () => {
    const { getByTestId, rerender, queryByTestId } = render(<SearchOlderButton older={idle} />)
    fireEvent.click(getByTestId('search-older-button'))
    rerender(<SearchOlderButton older={{ ...idle, nextCount: null, exhausted: true }} />)
    expect(queryByTestId('search-older-button')).toBeNull()
    const line = getByTestId('search-older-all-searched')
    expect(line).toHaveTextContent('Every session was searched')
    expect(document.activeElement).toBe(line)
  })

  it('limits the all-searched line to this machine after a local scan', () => {
    const { getByTestId } = render(
      <SearchOlderButton older={{ ...idle, nextCount: null, exhausted: true, local: true }} />,
    )
    expect(getByTestId('search-older-all-searched')).toHaveTextContent(
      'Every session on this machine was searched',
    )
  })
})
