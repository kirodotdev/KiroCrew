/**
 * Share from a reply's More menu: the share dialog opens once the menu has
 * closed, so closing the dialog leaves the page clickable and focus on More.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import AssistantMessage from '../pages/chat/AssistantMessage'

vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))
vi.mock('../hooks/useSmoothStream', () => ({ useSmoothStream: (content: string) => content }))

const renderReply = () => {
  render(<AssistantMessage content={'x'.repeat(80)} isStreaming={false} slotRunning={false} onFork={vi.fn()} shareEnabled />)
  return screen.getByTestId('assistant-more-actions')
}

/** More -> Share, wait for the dialog and for the menu to be gone, then Escape. */
const shareAndClose = async (more: HTMLElement) => {
  fireEvent.pointerDown(more, { button: 0, ctrlKey: false, pointerType: 'mouse' })
  const item = await screen.findByTestId('share-message')
  expect(document.body.style.pointerEvents).toBe('none')
  // With focus inside the menu, happy-dom lets the menu's and the dialog's focus
  // traps bounce focus between them until the stack overflows, which Chromium
  // does not do. Taking focus off the menu first keeps the run on the lock.
  const focused = document.activeElement
  if (focused instanceof HTMLElement) focused.blur()
  fireEvent.click(item)
  // The dialog is the lazy `ShareMessageModal` chunk, fetched on the first Share.
  await screen.findByRole('dialog', {}, { timeout: 5000 })
  await waitFor(() => expect(screen.queryByTestId('share-message')).toBeNull())
  fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
}

describe('AssistantMessage Share from More', () => {
  it('gives the page its clicks back each time the share dialog closes', async () => {
    // The open menu and the dialog each lock the page with `pointer-events: none`
    // on the body. The dialog is loaded on its first open, so from the second
    // Share on it is ready at once: one that opens while the menu still holds its
    // lock puts that lock back when it closes, and the page then takes no click.
    // happy-dom does not enforce `pointer-events`, so the lock is read off the body.
    const more = renderReply()
    for (const round of [1, 2]) {
      await shareAndClose(more)
      expect({ round, pointerEvents: document.body.style.pointerEvents }).toEqual({ round, pointerEvents: '' })
    }
  })

  it('hands focus back to More once the share dialog closes', async () => {
    // A Radix dialog hands focus back only to its own trigger, and this one has
    // none, so unaided it leaves focus on the body.
    const more = renderReply()
    await shareAndClose(more)
    await waitFor(() => expect(more).toHaveFocus())
  })
})
