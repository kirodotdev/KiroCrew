import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { i18nT } from '../../i18n/t'
import { renderWithProviders } from '../../test/helpers'
import GlobalChatSearchHost from './GlobalChatSearchHost'
import { closeGlobalChatSearch, openGlobalChatSearch } from './globalChatSearchStore'

// The dialog's chunk fails to load: the dynamic import rejects.
vi.mock('./GlobalChatSearchDialog', () => { throw new Error('chunk failed') })

// The notice appears once the rejected React.lazy import settles and the boundary catches it.
const LAZY_IMPORT_MS = 15_000

afterEach(() => { act(() => closeGlobalChatSearch()) })

describe('GlobalChatSearchHost when the dialog cannot load', () => {
  it('shows a notice with Try Again instead of reaching the root boundary, only while open', async () => {
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      renderWithProviders(<GlobalChatSearchHost />, { route: '/settings' })
      act(() => openGlobalChatSearch())

      expect(await screen.findByText('Search failed. Try again.', {}, { timeout: LAZY_IMPORT_MS })).toBeVisible()
      expect(screen.getByRole('button', { name: i18nT('components.errorBoundary.try_again') })).toBeInTheDocument()

      // Escape closes it: the dialog's own Escape handler is in the chunk that failed.
      fireEvent.keyDown(document.body, { key: 'Escape' })
      await waitFor(() => expect(screen.getByText('Search failed. Try again.')).not.toBeVisible())

      // Opened again, the notice shows again, on an opaque card.
      act(() => openGlobalChatSearch())
      const notice = screen.getByText('Search failed. Try again.')
      await waitFor(() => expect(notice).toBeVisible())
      expect(notice.closest('.bg-card')).not.toBeNull()
    } finally {
      consoleError.mockRestore()
    }
  })
})
