import { lossList } from './words'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { SoftConfirmActions } from '../chat-input/SoftConfirmCard'
import { ConfirmLabel } from './ConfirmLabel'

vi.mock('../../api/client', async importOriginal => {
  const actual = await importOriginal<typeof import('../../api/client')>()
  const reading = { ok: true, steps: [], losses: [{ noun: 'server', count: 1 }] }
  return { ...actual, api: { ...actual.api, approvalReading: () => Promise.resolve(reading) } }
})

const show = (node: React.ReactNode) => render(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>)

describe('the approve button words', () => {
  it('keeps the grant and adds what is lost after it', async () => {
    show(<ConfirmLabel id="a">Allow once</ConfirmLabel>)
    expect((await screen.findByTestId('approval-confirm-named')).textContent).toBe('Allow once · delete 1 server')
  })

  it('keeps Allow once beside the irreversible warning', async () => {
    const noop = () => {}
    const { container } = show(<SoftConfirmActions rule="r" readingId="a" onAllowOnce={noop} onAlwaysSaved={noop} onError={noop} />)
    await vi.waitFor(() => expect(container.querySelector('[data-loss]')).toBeTruthy())
    expect(screen.getByTestId('soft-confirm-allow-once').textContent).toBe('Allow once')
  })
})

describe('an overwrite', () => {
  it('is worded as one, not as a delete', () => {
    expect(lossList([{ noun: 'overwrite', count: 1 }])).toBe('Overwrite 1 file')
  })
})
