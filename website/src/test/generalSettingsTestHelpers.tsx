/**
 * Shared render for tests of Settings → General (GeneralSettings.tsx), where
 * Language and the app-wide controls (touch layout, top bar search, reopen last
 * page, trackpad swipe, Command Bar, Explore) and the desktop-app rows live.
 *
 * The page reads ['kirocrewConfig'] on mount for the Command Bar and Explore
 * rows. Tests that do not mock '../api/client' get that read stubbed to an
 * empty config, so a failed network call cannot add a load-error alert beside
 * what they assert on. The spy is undone by the caller's vi.restoreAllMocks().
 *
 * GeneralSettings renders a SettingsSelect (Language, Touch layout), so a test
 * file using this still needs the file-scoped Radix Select mock:
 *   vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))
 */
import type { ReactNode } from 'react'
import { vi } from 'vitest'
import { api } from '../api/client'
import { GeneralSettings } from '../pages/settings/GeneralSettings'
import { renderWithProviders } from './helpers'

export const GENERAL_SETTINGS_ROUTE = '/settings/general'

/** Render Settings → General, with `extra` mounted beside it (e.g. a second
 *  reader of a key the page writes). */
export function renderGeneralSettings(extra?: ReactNode) {
  vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({})
  return renderWithProviders(<><GeneralSettings />{extra}</>, { route: GENERAL_SETTINGS_ROUTE })
}
