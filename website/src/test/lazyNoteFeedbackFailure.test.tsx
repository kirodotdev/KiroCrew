/**
 * LazyNoteFeedback when NoteFeedback's chunk fails to load: the part's place
 * in the note shows the inline load-failure notice with Try Again and no agent
 * hand-off, and the rest of the note stays.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, screen } from '@testing-library/react'

vi.mock('../components/notifications/NoteFeedback', () => {
  throw new Error('chunk failed to load')
})

import { NoteFeedbackRow } from '../components/notifications/LazyNoteFeedback'
import { renderWithProviders } from './helpers'
import { setGatewayConnected } from '../utils/errorReport'
import type { Notification } from '../types'
import { i18nT } from '../i18n/t'

afterEach(cleanup)

describe('LazyNoteFeedback load failure', () => {
  it('shows the inline notice with Try Again and no hand-off in the part\'s place', async () => {
    // Connected, so a layout that offers the agent hand-off would show it.
    setGatewayConnected(true)
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      const n = { ts: '2026-12-17T00:00:00+00:00' } as unknown as Notification
      // The providers let the real row render, so only a failed load shows the notice.
      renderWithProviders(<div data-testid="note-row"><span>Nightly build finished</span><NoteFeedbackRow n={n} /></div>)
      // Waits across LazyNoteFeedback's lazyRetry import of NoteFeedback, which rejects.
      const title = await screen.findByText(i18nT('components.appHost.failed_to_load'), {}, { timeout: 5000 })
      const row = screen.getByTestId('note-row')
      expect(row).toContainElement(title)
      expect(screen.getByRole('button', { name: i18nT('components.errorBoundary.try_again') })).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: i18nT('components.askAgent.ask_the_agent') })).toBeNull()
      expect(row).toHaveTextContent('Nightly build finished')
    } finally {
      error.mockRestore()
    }
  })
})
