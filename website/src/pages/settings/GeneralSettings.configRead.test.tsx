import { expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'
import { renderWithProviders } from '../../test/helpers'
import { GeneralSettings } from './GeneralSettings'

it('explains a failed config read and enables Command Bar after an in-place retry', async () => {
  const read = vi.spyOn(api, 'kirocrewConfig').mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValue({ dashboard: { command_bar_enabled: true } })
  try {
    renderWithProviders(<GeneralSettings />, { route: '/settings/general' })
    const alert = await screen.findByRole('alert')
    expect(within(alert).getByText(i18nT('settings.advanced.load_error'))).toBeInTheDocument()
    const toggle = screen.getByRole('switch', { name: i18nT('pages.settings.displayPanel.command_bar') })
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(within(alert).getByRole('button', { name: i18nT('pages.settings.aboutPanel.retry') }))
    await waitFor(() => expect(toggle).not.toHaveAttribute('aria-disabled'))
    expect(alert).not.toBeInTheDocument()
  } finally {
    read.mockRestore()
  }
})
