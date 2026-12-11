/**
 * LazySettingRef when SettingRef's chunk fails to load: the chip's place shows
 * the inline load-failure notice with Try Again, in the line of text it sits in.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'

vi.mock('../components/settingRef/SettingRef', () => {
  throw new Error('chunk failed to load')
})

import { SettingRef } from '../components/settingRef/LazySettingRef'
import { i18nT } from '../i18n/t'

afterEach(cleanup)

describe('LazySettingRef load failure', () => {
  it('shows the inline notice with Try Again', async () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      render(<SettingRef configKey="dashboard.browser_local_origins" />)
      // Waits across LazySettingRef's lazyRetry import of SettingRef, which rejects.
      expect(await screen.findByText(i18nT('components.errorBoundary.something_went_wrong'), {}, { timeout: 5000 })).toBeInTheDocument()
      expect(screen.getByRole('button', { name: i18nT('components.errorBoundary.try_again') })).toBeInTheDocument()
    } finally {
      error.mockRestore()
    }
  })
})
