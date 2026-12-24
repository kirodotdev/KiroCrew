/**
 * On a phone (and in a narrow embedded Channels frame) the channel list holds
 * the full width, so the "Create a channel to get started" placeholder, which
 * is the detail pane, is not drawn beside it. It used to sit in what was left
 * of the row: about 50px at 320 wide, one word per line.
 *
 * Mock conventions follow `ChannelPage.failedSave.test.tsx`: the api client is
 * the single seam, auto-mocked.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import ChannelPage from '../pages/ChannelPage'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'
import { useIsMobile } from '../hooks/useIsMobile'

vi.mock('../api/client')
vi.mock('../hooks/useIsMobile', async importOriginal => ({
  ...(await importOriginal<typeof import('../hooks/useIsMobile')>()),
  useIsMobile: vi.fn(() => false),
}))

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api).channelsList = vi.fn().mockResolvedValue({ channels: [] })
  vi.mocked(api).channelPresets = vi.fn().mockResolvedValue({})
})

async function placeholder() {
  renderWithProviders(<ChannelPage />)
  await waitFor(() => expect(screen.getByText('No channels yet')).toBeInTheDocument())
  return screen.getByText('Create a channel to get started').closest('div.flex-1') as HTMLElement
}

describe('Channels empty detail pane', () => {
  it('is drawn beside the list on a desktop', async () => {
    vi.mocked(useIsMobile).mockReturnValue(false)
    expect(await placeholder()).not.toHaveClass('hidden')
  })

  it('is not drawn while the list holds a phone’s width', async () => {
    vi.mocked(useIsMobile).mockReturnValue(true)
    expect(await placeholder()).toHaveClass('hidden')
  })
})
