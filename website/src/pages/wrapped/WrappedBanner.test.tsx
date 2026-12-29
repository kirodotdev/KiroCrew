import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'
import '../../i18n/all'
import { renderWithProviders } from '../../test/helpers'
import { LAZY_ROUTE_CHUNK } from '../../test/lazyRouteChunk'
import { LazyWrappedHost, WrappedBanner } from './WrappedBanner'
import { wrappedQuery } from './wrappedData'

// The story's chunk fails to load: the host never mounts.
vi.mock('./WrappedHost', () => { throw new TypeError('Importing a module script failed.') })

vi.mock('../../api/client', async (orig) => {
  const real = await orig<typeof import('../../api/client')>()
  return {
    ...real,
    api: {
      ...real.api,
      usageWrapped: async () => ({
        year: 2026, turns: 120, hours: 48.4, credits: 900, on_their_own: 30, on_their_own_share: 0.25,
        models: [], busiest_day: '2026-03-03', busiest_sessions: 12, usual_sessions: 4, weekly_hours: [],
      }),
    },
  }
})

describe('the one-time banner and first run', () => {
  beforeEach(() => { localStorage.clear() })

  it('waits, unseen, while first run holds the page, then shows', async () => {
    const page = renderWithProviders(<WrappedBanner held />)
    expect(screen.queryByTestId('wrapped-open')).not.toBeInTheDocument()
    // Held, it does not even ask for the totals.
    expect(page.queryClient.getQueryState(wrappedQuery.queryKey)?.fetchStatus).toBe('idle')
    expect(localStorage.getItem('kirocrew.wrapped.seen')).toBeNull()
    page.rerender(<WrappedBanner />)
    expect(await screen.findByTestId('wrapped-open')).toBeInTheDocument()
  })
})

describe('Wrapped story that fails to load', () => {
  beforeEach(() => { localStorage.clear() })

  it('shows its notice and keeps the one-time banner for next time', async () => {
    renderWithProviders(<><LazyWrappedHost /><WrappedBanner /></>)
    fireEvent.click(await screen.findByTestId('wrapped-open'))

    expect(await screen.findByText("Kiro Crew Wrapped couldn't open.", {}, LAZY_ROUTE_CHUNK)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Try Again' })).toBeInTheDocument()
    expect(localStorage.getItem('kirocrew.wrapped.seen')).toBeNull()
  })
})
