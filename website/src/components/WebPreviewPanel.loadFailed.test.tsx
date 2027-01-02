/**
 * A Preview tab whose chunk fails to load shows its own notice in the tab, with
 * Try Again and no agent hand-off.
 */
import '../i18n/all'
import { render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { i18nT } from '../i18n/t'
import WebPreviewPanel from './WebPreviewPanel'

// The import rejects, as a browser rejects a chunk it could not fetch.
vi.mock('./WebPreviewPanelView', () => {
  throw new TypeError('Importing a module script failed.')
})

beforeEach(() => {
  // React logs the caught render error; the boundary handling it is the point.
  vi.spyOn(console, 'error').mockImplementation(() => {})
})
afterEach(() => { vi.restoreAllMocks() })

it('shows the Preview tab notice with Try Again when the tab fails to load', async () => {
  render(<WebPreviewPanel sessionKey="chat-1" />)
  // Waits across the rejected lazy import and the boundary's commit.
  expect(await screen.findByText(i18nT('components.webPreviewPanel.panel_load_failed'), {}, { timeout: 5000 })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: i18nT('components.errorBoundary.try_again') })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: i18nT('components.askAgent.ask_the_agent') })).toBeNull()
})
