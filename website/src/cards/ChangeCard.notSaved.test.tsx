/**
 * A chat Connect card whose sign-in was not saved ("Remember MCP sign-ins across
 * sessions" off): not saving is the owner's own setting, so the card's generic
 * error notice says nothing was connected, the card keeps Dismiss and offers no
 * Try again, which would end the same way, and no Ask the agent.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { http, HttpResponse } from 'msw'
import { server } from '../../integration/mocks/server'
import '../api/client'
import type { Card } from '../api/cards'
import { i18nT } from '../i18n/t'
import { store as reduxStore } from '../store'
import ChangeCard from './ChangeCard'
import { CREW_SIGN_IN_ROW_KEY } from './ConnectionNoSignInNotice'

const NOW = Date.UTC(2026, 0, 15, 12)
const NOT_SAVED = 'Nothing was connected: MCP sign-ins are not saved. Chats ask you to sign in when they need it.'

const notSavedCard: Card = {
  id: 'c1',
  slot_key: 'slot-A',
  kind: 'connection.connect',
  revision: 1,
  status: 'failed',
  risk: 'normal',
  title: 'Connect Notion',
  changes: [{ label: 'Account', before: 'not connected', after: 'connected' }],
  editable: [],
  params: { slug: 'notion' },
  error: { code: 'mint_sign_in_not_saved', message: 'signed in, but the sign-in was not saved', step: 1, op: 'apply' },
  plan: { apply: [{ method: 'POST', path: '/api/connections/mint', body: { slug: 'notion' } }], undo: null },
  created_at: 1_700_000_000,
  expires_at: NOW + 3_600_000,
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  // The card's body reads the provider's status row; a clean row keeps any other notice off the card.
  server.use(http.get('/api/connections/status', () => HttpResponse.json({
    schema_version: 1,
    connections: [{ slug: 'notion', status: 'not_connected', grantPresent: false }],
  })))
})

afterEach(() => {
  vi.useRealTimers()
})

describe('a Connect card whose sign-in was not saved', () => {
  it('says so in its error notice with Dismiss, no Try again and no Ask the agent', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <Provider store={reduxStore}>
        <QueryClientProvider client={qc}>
          <MemoryRouter>
            <ChangeCard card={notSavedCard} store={() => {}} refresh={() => {}} remove={() => {}} />
          </MemoryRouter>
        </QueryClientProvider>
      </Provider>,
    )

    const line = await screen.findByText(NOT_SAVED)
    // The body's status read has landed, so no notice of its own is still to come.
    await waitFor(() => expect(qc.getQueryState([...CREW_SIGN_IN_ROW_KEY, 'notion'])?.status).toBe('success'))
    expect(line.closest('[data-testid="change-card-error"]')).toBeTruthy()
    expect(screen.getAllByTestId('change-card-error')).toHaveLength(1)
    expect(screen.getByTestId('change-card-status').textContent).toBe('')
    expect(screen.getByTestId('change-card-dismiss')).toBeTruthy()
    expect(screen.queryByTestId('change-card-apply')).toBeNull()
    expect(screen.queryByRole('button', { name: i18nT('components.askAgent.ask_the_agent') })).toBeNull()
  })
})
