import { fireEvent, screen } from '@testing-library/react'
import { createPortal } from 'react-dom'
import { describe, expect, it, vi } from 'vitest'

import { i18nT } from '../i18n/t'
import { renderWithProviders } from '../test/helpers'
import LazyModalFrame from './LazyModalFrame'
import { lazyRetry } from './lazyRetry'

// A modal whose chunk fails to load: the import rejects.
const Failing = lazyRetry<{ open: boolean }>(() => Promise.reject(new Error('chunk failed')), {
  layout: 'block',
  title: () => 'The test modal could not load.',
  scope: 'lazy-modal-frame-test',
})

// The notice appears once the rejected React.lazy import settles and the boundary catches it.
const LAZY_IMPORT_MS = 15_000

describe('LazyModalFrame', () => {
  it('shows a failed load as a visible notice with Try Again, and Escape closes it', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      const onClose = vi.fn()
      renderWithProviders(<LazyModalFrame open onClose={onClose}><Failing open /></LazyModalFrame>)

      const notice = await screen.findByText('The test modal could not load.', {}, { timeout: LAZY_IMPORT_MS })
      expect(notice).toBeVisible()
      expect(notice.closest('.fixed')).not.toBeNull()
      expect(screen.getByRole('button', { name: i18nT('components.errorBoundary.try_again') })).toBeInTheDocument()

      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(onClose).toHaveBeenCalledTimes(1)
    } finally {
      consoleError.mockRestore()
    }
  })

  it('leaves Escape to a loaded modal, which draws in its own portal', () => {
    const onClose = vi.fn()
    renderWithProviders(
      <LazyModalFrame open onClose={onClose}>{createPortal(<div>loaded modal</div>, document.body)}</LazyModalFrame>,
    )
    expect(screen.getByText('loaded modal')).toBeInTheDocument()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(onClose).not.toHaveBeenCalled()
  })

  it('portals out of its host, so an ancestor clip-path cannot cut it off', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      const { container } = renderWithProviders(
        <div style={{ clipPath: 'inset(0)' }}><LazyModalFrame open onClose={vi.fn()}><Failing open /></LazyModalFrame></div>,
      )
      const notice = await screen.findByText('The test modal could not load.', {}, { timeout: LAZY_IMPORT_MS })
      expect(container.contains(notice)).toBe(false)
    } finally {
      consoleError.mockRestore()
    }
  })

  it('is hidden while closed', () => {
    renderWithProviders(<LazyModalFrame open={false} onClose={vi.fn()}><span>notice</span></LazyModalFrame>)
    expect(screen.getByText('notice').closest('[hidden]')).not.toBeNull()
  })
})
