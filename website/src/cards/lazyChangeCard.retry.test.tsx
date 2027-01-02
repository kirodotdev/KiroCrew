import { fireEvent, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import type { Card } from '../api/cards'
import { renderWithProviders } from '../test/helpers'
import ChangeCard from './lazyChangeCard'

const load = vi.hoisted(() => vi.fn())
vi.mock('../components/unpromptedChunkLoads', () => ({ loadChangeCard: load }))

it('holds the card a Try Again brings back past the chat follow hold', async () => {
  load
    .mockRejectedValueOnce(new Error('chunk unavailable'))
    .mockResolvedValue({ default: ({ card }: { card: Card }) => <div data-testid="loaded-card">{card.title}</div> })
  const card = { id: 'c1', kind: 'setting.change', title: 'Turn on voice' } as unknown as Card
  renderWithProviders(<ChangeCard card={card} store={() => {}} refresh={() => {}} remove={() => {}} />)

  // Waits for the rejected import and the error boundary's notice.
  const retry = await screen.findByRole('button', { name: /try again/i }, { timeout: 5000 })
  const pressed = performance.now()
  fireEvent.click(retry)
  // Waits for the second import and the loaded card's mount.
  expect(await screen.findByTestId('loaded-card', undefined, { timeout: 5000 })).toHaveTextContent('Turn on voice')
  expect(performance.now() - pressed).toBeGreaterThanOrEqual(150)
  expect(load).toHaveBeenCalledTimes(2)
})
