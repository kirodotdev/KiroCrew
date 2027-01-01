import { screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { renderWithProviders } from '../../test/helpers'
import { BrowserLiveCard, ComputerUseLiveCard } from './lazyLiveCards'

vi.mock('../../components/unpromptedChunkLoads', () => ({
  loadBrowserLiveCard: () => Promise.reject(new TypeError('Failed to fetch dynamically imported module: /assets/BrowserLiveCard-AbC1.js')),
  loadComputerUseLiveCard: () => Promise.reject(new TypeError('Failed to fetch dynamically imported module: /assets/ComputerUseLiveCard-AbC1.js')),
}))

it("names each live card in its own failure notice, with Try Again", async () => {
  renderWithProviders(<>
    <BrowserLiveCard sessionKey="dashboard:chat-1" anchorKey="call:b1" anchorTs={null} running />
    <ComputerUseLiveCard sessionKey="dashboard:chat-1" anchorKey="call:c1" anchorTs={null} running />
  </>)
  expect(await screen.findByText(/The live browser card couldn't load/, undefined, { timeout: 5_000 })).toBeInTheDocument()
  expect(await screen.findByText(/The live desktop card couldn't load/, undefined, { timeout: 5_000 })).toBeInTheDocument()
  expect(screen.getAllByRole('button', { name: /try again/i })).toHaveLength(2)
})
