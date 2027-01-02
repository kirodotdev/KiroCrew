/**
 * The Preview tab's import path loads the tab itself on first render and hands
 * it the host's props.
 */
import { render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import WebPreviewPanel from './WebPreviewPanel'

vi.mock('./WebPreviewPanelView', () => ({
  default: ({ sessionKey, active }: { sessionKey?: string | null; active?: boolean }) => (
    <div data-testid="preview-view" data-slot={sessionKey ?? ''} data-active={String(active)} />
  ),
}))

it('loads the tab on first render with the host props', async () => {
  render(<WebPreviewPanel sessionKey="chat-1" active={false} />)
  // Waits across the lazy import of the tab.
  const view = await screen.findByTestId('preview-view', {}, { timeout: 5000 })
  expect(view).toHaveAttribute('data-slot', 'chat-1')
  expect(view).toHaveAttribute('data-active', 'false')
})
