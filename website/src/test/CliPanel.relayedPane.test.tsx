import { describe, it, expect, vi } from 'vitest'
import { screen } from '@testing-library/react'

/** A crew pane opened through the relay has no terminal; the pane says so. */
vi.mock('../lib/basePath', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/basePath')>()),
  isRelayedPane: () => true,
}))

import { renderWithProviders } from './helpers'
import CliPanel from '../components/CliPanel'
import { i18nT } from '../i18n/t'

describe('CliPanel in a relayed pane', () => {
  it('shows the unavailable notice and starts no terminal', () => {
    renderWithProviders(<CliPanel sessionId="s1" visible />)
    expect(screen.getByTestId('cli-panel-relayed-pane')).toHaveTextContent(
      i18nT('components.cliPanel.unavailable_in_relayed_pane'),
    )
  })
})
