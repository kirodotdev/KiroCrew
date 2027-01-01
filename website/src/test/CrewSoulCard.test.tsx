/* The Bot editor's Soul section reads the Bots roster for the Bot's slug. When
 * that read fails with nothing cached, it re-reads every 30s
 * (`refetchWhileFailed`), and a re-read clears `error` while it runs: the
 * failure notice and its message hold through it, and go only when a read
 * succeeds. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const H = vi.hoisted(() => ({
  api: {
    members: vi.fn(),
    memberSoul: vi.fn(),
    saveMemberSoul: vi.fn(),
  },
}))

vi.mock('../api/client', () => ({ api: H.api, ApiError: class ApiError extends Error {} }))

import CrewSoulCard from '../components/crew/CrewSoulCard'
import { MEMBERS_ROSTER_QUERY_KEY } from '../api/membersQuery'

beforeEach(() => {
  H.api.members.mockReset()
  H.api.memberSoul.mockReset().mockResolvedValue({ soul: '', enabled: null, enabled_default: false, default_soul: '', max_chars: 4000 })
})

describe('CrewSoulCard after a failed roster read', () => {
  it('keeps the read failure notice and its message up while the failed roster re-reads', async () => {
    H.api.members.mockRejectedValue(new Error('Members request failed (HTTP 500)'))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <CrewSoulCard member="oncall" />
      </QueryClientProvider>,
    )
    expect(await screen.findByTestId('next-soul-load-error', {}, { timeout: 5000 })).toHaveTextContent('Members request failed (HTTP 500)')

    H.api.members.mockImplementation(() => new Promise<never>(() => {}))
    const calls = H.api.members.mock.calls.length
    void qc.refetchQueries({ queryKey: MEMBERS_ROSTER_QUERY_KEY })
    await waitFor(() => expect(H.api.members.mock.calls.length).toBe(calls + 1))
    expect(qc.getQueryState(MEMBERS_ROSTER_QUERY_KEY)?.fetchStatus).toBe('fetching')
    expect(screen.getByTestId('next-soul-load-error')).toHaveTextContent('Members request failed (HTTP 500)')
    qc.clear()
  })
})
