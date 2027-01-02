import { screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import type { Card } from '../api/cards'
import { isUnpromptedChunkError } from '../components/unpromptedChunkLoads'
import { renderWithProviders } from '../test/helpers'
import ChangeCard from './lazyChangeCard'

vi.mock('./changeCardChunk', () => { throw new Error('chunk unavailable') })

it('shows the card title while it loads, then Try Again when the load fails', async () => {
  const card = { id: 'c1', kind: 'setting.change', title: 'Turn on voice' } as unknown as Card
  const error = new Error('Failed to fetch dynamically imported module: /assets/ChangeCard-AbC123.js')
  renderWithProviders(<ChangeCard card={card} store={() => {}} refresh={() => {}} remove={() => {}} />)
  expect(screen.getByTestId('change-card-loading')).toHaveTextContent('Turn on voice')
  expect(isUnpromptedChunkError(error)).toBe(true)

  // Waits for the mocked import to reject and the error boundary to render the notice.
  expect(await screen.findByRole('button', { name: /try again/i }, { timeout: 5000 })).toBeInTheDocument()
  expect(screen.getByText(/this card couldn't load/i)).toBeInTheDocument()
  expect(screen.queryByTestId('change-card-loading')).toBeNull()
})
