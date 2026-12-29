/**
 * The bubble menu replaces the browser's own, so a right-click over a text
 * selection must still offer the web search that native menu had.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import MessageContextMenu, { type MessageMenuItem } from '../pages/chat/MessageContextMenu'
import { waitForMenuFocusRestore } from './focusRestore'

const items: MessageMenuItem[] = [
  { id: 'quote', label: 'Quote message', icon: null, onSelect: () => {} },
  { id: 'copy', label: 'Copy text', icon: null, onSelect: () => {} },
]

const labels = () => screen.getAllByRole('menuitem').map(i => i.textContent)

function select(node: Node) {
  const range = document.createRange()
  range.selectNodeContents(node)
  const selection = window.getSelection()!
  selection.removeAllRanges()
  selection.addRange(range)
}

afterEach(() => { window.getSelection()?.removeAllRanges() })

describe('MessageContextMenu over a text selection', () => {
  it('adds Search with Google above the host items', () => {
    render(<MessageContextMenu items={items}><div><p data-testid="prose">rust borrow checker</p></div></MessageContextMenu>)
    select(screen.getByTestId('prose'))
    fireEvent.contextMenu(screen.getByTestId('prose'))
    expect(labels()).toEqual(['Search with Google', 'Quote message', 'Copy text'])
  })

  it('opens a Google search for the encoded selection in a new tab with no opener', async () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    try {
      render(<MessageContextMenu items={items}><div><p data-testid="prose">{'  C++ & Rust?\n  traits  '}</p></div></MessageContextMenu>)
      select(screen.getByTestId('prose'))
      fireEvent.contextMenu(screen.getByTestId('prose'))
      fireEvent.click(screen.getByTestId('message-context-search-google'))
      expect(open).toHaveBeenCalledWith('https://www.google.com/search?q=C%2B%2B%20%26%20Rust%3F%20traits', '_blank', 'noopener,noreferrer')
    } finally {
      open.mockRestore()
    }
    await waitForMenuFocusRestore()
  })

  it('offers no search without a selection', () => {
    render(<MessageContextMenu items={items}><div><p data-testid="prose">rust borrow checker</p></div></MessageContextMenu>)
    fireEvent.contextMenu(screen.getByTestId('prose'))
    expect(labels()).toEqual(['Quote message', 'Copy text'])
  })

  it('offers no search for a selection outside the bubble', () => {
    render(
      <div>
        <p data-testid="outside">elsewhere</p>
        <MessageContextMenu items={items}><div><p data-testid="prose">rust borrow checker</p></div></MessageContextMenu>
      </div>,
    )
    select(screen.getByTestId('outside'))
    fireEvent.contextMenu(screen.getByTestId('prose'))
    expect(labels()).toEqual(['Quote message', 'Copy text'])
  })
})
