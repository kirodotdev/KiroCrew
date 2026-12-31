/**
 * The one-field page a channel's change card links to for a secret's value: it
 * finds the card by its id alone, draws that one `secret.save` card, and the
 * value typed there reaches only the card's own step, with the card headers.
 * Any other card, or an id the gateway does not hold, draws no field.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { Provider } from 'react-redux'
import { http, HttpResponse } from 'msw'
import { server } from '../../integration/mocks/server'
import '../api/client'
import type { Card } from '../api/cards'
import { CARD_AUTHOR_DEFAULT } from '../cards/cardAuthor'
import { i18nT } from '../i18n/t'
import { store as reduxStore } from '../store'
import CardSecretPage from './CardSecretPage'

const NOW = Date.UTC(2026, 0, 15, 12)
const SECRET = 'sk-live-THE-VALUE-123'
const CARD_ID = 'cc_secretpage01'

const secretCard: Card = {
  id: CARD_ID,
  slot_key: 'slot-A',
  kind: 'secret.save',
  revision: 2,
  status: 'pending',
  risk: 'normal',
  title: 'Save secret GITHUB_TOKEN',
  changes: [{ label: 'GITHUB_TOKEN', before: 'not stored', after: 'stored (value you type)' }],
  editable: [],
  params: { name: 'GITHUB_TOKEN' },
  plan: {
    apply: [{ method: 'POST', path: '/api/secrets', body: { name: 'GITHUB_TOKEN', value: '{{user:value}}' }, fill: [{ field: 'value', source: 'user' }] }],
    undo: [{ method: 'DELETE', path: '/api/secrets/GITHUB_TOKEN' }],
  },
  created_at: 1_700_000_000,
  expires_at: NOW + 3_600_000,
}

const settingCard: Card = {
  ...secretCard,
  id: 'cc_settingcard01',
  kind: 'setting.change',
  title: 'Shorter replies',
  params: { path: 'chat.verbosity', value: 'brief' },
  plan: { apply: [{ method: 'PATCH', path: '/api/config/kirocrew', body: { path: 'chat.verbosity', value: 'brief' } }], undo: null },
}

type Call = { method: string; url: string; body: string; headers: Record<string, string> }
let calls: Call[]
let pending: Card[]
let fetchSpy: ReturnType<typeof vi.spyOn>

function renderPage(cardId: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={reduxStore}>
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={[`/cards/${cardId}/secret`]}>
          <Routes>
            <Route path="/cards/:cardId/secret" element={<CardSecretPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  calls = []
  pending = [settingCard, secretCard]
  server.use(
    http.get('/api/cards/pending', ({ request }) => {
      const slot = new URL(request.url).searchParams.get('slot')
      return HttpResponse.json({ cards: slot ? pending.filter(c => c.slot_key === slot) : pending })
    }),
    http.post('/api/secrets', () => {
      pending = pending.map(c => (c.id === CARD_ID ? { ...c, status: 'applied' as const, revision: c.revision + 1 } : c))
      return HttpResponse.json({ ok: true })
    }),
  )
  const real = globalThis.fetch
  fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
    const headers: Record<string, string> = {}
    new Headers(init?.headers).forEach((v, k) => { headers[k.toLowerCase()] = v })
    calls.push({ method: (init?.method ?? 'GET').toUpperCase(), url, body: typeof init?.body === 'string' ? init.body : '', headers })
    return real(input, init)
  })
})

afterEach(() => {
  fetchSpy.mockRestore()
  vi.useRealTimers()
})

describe('CardSecretPage', () => {
  it('draws the one secret card by its id and sends the typed value only to its step', async () => {
    renderPage(CARD_ID)
    const input = await screen.findByTestId('change-card-input-value') as HTMLInputElement
    expect(screen.getAllByTestId('change-card')).toHaveLength(1)
    expect(screen.getByText('Save secret GITHUB_TOKEN')).toBeInTheDocument()
    // The page says the task; the card under it keeps its own kind label.
    expect(screen.getByTestId('page-title')).toHaveTextContent(i18nT('pages.cardSecret.title'))
    expect(i18nT('pages.cardSecret.title')).not.toBe(i18nT('components.changeCards.kind_secret_save'))

    fireEvent.change(input, { target: { value: SECRET } })
    fireEvent.click(screen.getByTestId('change-card-apply'))

    await waitFor(() => expect(calls.some(c => c.method === 'POST' && c.url.endsWith('/api/secrets'))).toBe(true))
    const step = calls.find(c => c.method === 'POST' && c.url.endsWith('/api/secrets')) as Call
    expect(JSON.parse(step.body)).toEqual({ name: 'GITHUB_TOKEN', value: SECRET })
    expect(step.headers['x-card-id']).toBe(CARD_ID)
    expect(step.headers['x-card-revision']).toBe('2')
    expect(step.headers['x-card-op']).toBe('apply')
    expect(step.headers['x-card-step']).toBe('0')
    // The value went to that one request and nowhere else.
    expect(calls.filter(c => c.body.includes(SECRET) || c.url.includes(SECRET))).toEqual([step])
  })

  it('draws no field for a card that does not ask for a secret', async () => {
    renderPage(settingCard.id)
    expect(await screen.findByTestId('card-secret-not-found')).toHaveTextContent(i18nT('pages.cardSecret.not_found', { name: CARD_AUTHOR_DEFAULT }))
    expect(screen.queryByTestId('change-card')).toBeNull()
    expect(screen.queryByTestId('change-card-input-value')).toBeNull()
  })

  it('draws nothing while the cards are still loading, then the answer', async () => {
    let release: () => void = () => {}
    const held = new Promise<void>(resolve => { release = resolve })
    server.use(
      http.get('/api/cards/pending', async () => {
        await held
        return HttpResponse.json({ cards: [] })
      }),
    )
    renderPage(CARD_ID)
    await waitFor(() => expect(calls.some(c => c.url.includes('/api/cards/pending'))).toBe(true))
    // Not yet "gone": the gateway has not answered.
    expect(screen.getByTestId('card-secret-page')).toBeEmptyDOMElement()
    expect(screen.queryByTestId('card-secret-not-found')).toBeNull()
    release()
    expect(await screen.findByTestId('card-secret-not-found')).toBeInTheDocument()
  })

  it('shows the read error, not "gone", when the cards cannot be read', async () => {
    server.use(http.get('/api/cards/pending', () => HttpResponse.json({ error: 'cards store is locked' }, { status: 500 })))
    renderPage(CARD_ID)
    expect(await screen.findByRole('alert')).toHaveTextContent('cards store is locked')
    expect(screen.queryByTestId('card-secret-not-found')).toBeNull()
    expect(screen.queryByTestId('change-card')).toBeNull()
  })

  it('says the proposal is gone for an id the gateway does not hold', async () => {
    renderPage('cc_notheldhere01')
    expect(await screen.findByTestId('card-secret-not-found')).toHaveTextContent(
      i18nT('pages.cardSecret.not_found', { name: CARD_AUTHOR_DEFAULT }),
    )
    expect(screen.queryByTestId('change-card')).toBeNull()
  })
})
