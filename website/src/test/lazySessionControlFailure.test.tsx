/**
 * LazySessionControlHost when SessionControlHost's chunk fails to load: the
 * notice and its Try Again sit in the popover above the trigger, not in the
 * composer row, where the transcript took their clicks.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'

vi.mock('../components/SessionControlHost', () => {
  throw new Error('chunk failed to load')
})

import LazySessionControlHost from '../components/LazySessionControlHost'
import type { SessionControlHostProps } from '../components/SessionControlHost'
import { i18nT } from '../i18n/t'

afterEach(cleanup)

describe('LazySessionControlHost load failure', () => {
  it('shows the notice with Try Again inside the popover frame', async () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      const onClose = vi.fn()
      const props = { control: { key: 'k', label: 'Timer' }, session: { sessionKey: 's' }, anchorRect: new DOMRect(40, 500, 20, 20), onClose } as unknown as SessionControlHostProps
      const { container } = render(<LazySessionControlHost {...props} />)
      // Waits across LazySessionControlHost's lazyRetry import of SessionControlHost, which rejects.
      const retry = await screen.findByRole('button', { name: i18nT('components.errorBoundary.try_again') }, { timeout: 5000 })
      const frame = screen.getByTestId('session-control-frame')
      expect(within(frame).getByRole('button', { name: i18nT('components.errorBoundary.try_again') })).toBe(retry)
      expect(container.contains(frame)).toBe(false)
      expect(frame.className).toContain('fixed')
      // Focus goes to Try Again; Escape and a press outside close it, a press inside does not.
      // FrameDismiss focuses it in a passive effect, which React runs in a Scheduler task after
      // the commit that put the button in the page, so the test waits for that effect.
      await waitFor(() => expect(document.activeElement).toBe(retry))
      fireEvent.mouseDown(retry); fireEvent.mouseUp(retry)
      expect(onClose).not.toHaveBeenCalled()
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(onClose).toHaveBeenCalledTimes(1)
      fireEvent.mouseDown(document.body); fireEvent.mouseUp(document.body)
      expect(onClose).toHaveBeenCalledTimes(2)
    } finally {
      error.mockRestore()
    }
  })

  // The top-down layout opens the host below its chip, so the frame that stands in
  // for it must open there too, or the popover jumps when the chunk arrives.
  it.each([
    { openBelow: false, expected: { bottom: `${window.innerHeight - 100 + 6}px`, top: '' } },
    { openBelow: true, expected: { bottom: '', top: `${120 + 6}px` } },
  ])('places the frame where the host opens (openBelow=$openBelow)', async ({ openBelow, expected }) => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      const props = { control: { key: 'k', label: 'Timer' }, session: { sessionKey: 's' }, anchorRect: new DOMRect(40, 100, 20, 20), openBelow, onClose: vi.fn() } as unknown as SessionControlHostProps
      render(<LazySessionControlHost {...props} />)
      await screen.findByRole('button', { name: i18nT('components.errorBoundary.try_again') }, { timeout: 5000 })
      const frame = screen.getByTestId('session-control-frame')
      expect(frame.style.bottom).toBe(expected.bottom)
      expect(frame.style.top).toBe(expected.top)
    } finally {
      error.mockRestore()
    }
  })
})
