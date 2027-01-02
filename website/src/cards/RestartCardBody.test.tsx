/**
 * The restart card (`restart.gateway`): what its press would cut, read live; no
 * Apply where the gateway cannot restart in place; Restarting after the press until
 * the next boot reports; then Restarted, or which joined setting did not take. Apply
 * waits for the first read of what it would cut, and a failed read says so. The
 * press notes the restart before its restart step goes out, so the dropped socket
 * reads as the restart this tab asked for. Each chat that asked draws the one live
 * card from its own row, and the dashboard words the title and the Restart row.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { http, HttpResponse } from 'msw'
import { server } from '../../integration/mocks/server'
import '../api/client'
import { applyCardUpdate, cardsApi, cardsQueryKey, type Card } from '../api/cards'
import { i18next } from '../i18n/all'
import zh from '../i18n/locales/zh-CN.json'
import { i18nT } from '../i18n/t'
import { clearGatewayRestart, gatewayRestartPendingMs } from '../lib/gatewayRestart'
import { sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'
import { store as reduxStore } from '../store'
import { sseSlots } from '../store/dashboardSlice'
import type { ChatMessage, ChatSlot } from '../types'
import ChangeCard from './ChangeCard'
import ConversationCard from './ConversationCard'
import { cardChanges, cardTitle } from './cardRegistry'
import { runCardPlan } from './runPlan'

const NOW = Date.UTC(2026, 0, 15, 12)

const RESTART_STEP = { method: 'POST', path: '/api/restart', body: { force: true } }

function restartCard(over: Partial<Card> = {}): Card {
  return {
    id: 'r1',
    slot_key: 'chat-1',
    kind: 'restart.gateway',
    revision: 2,
    status: 'pending',
    risk: 'normal',
    widen: false,
    title: 'Apply 2 changes and restart Kiro Crew',
    changes: [
      { label: 'Response verbosity', before: 'standard', after: 'brief' },
      { label: 'Reply style', before: 'fancy', after: 'plain' },
      { field: 'restart', label: 'Restart', after: 'Kiro Crew restarts once; each chat picks up where it left off' },
    ],
    editable: [],
    params: {
      changes: [{ path: 'chat.verbosity', value: 'brief' }, { path: 'chat.style', value: 'plain' }],
      asked_by: ['chat-1', 'chat-2'],
      asking: { 'chat-1': 'check it', 'chat-2': '' },
    },
    error: null,
    plan: {
      apply: [{ method: 'PATCH', path: '/api/config/kirocrew', body: { path: 'chat.verbosity', value: 'brief' } }, RESTART_STEP],
      undo: null,
    },
    created_at: NOW / 1000,
    expires_at: NOW + 3_600_000,
    ...over,
  }
}

function renderCard(card: Card, qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  qc.setQueryData([...sharedCrewKeys.viewer, 'owner-ok'], true)
  render(
    <Provider store={reduxStore}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ChangeCard card={card} store={() => {}} refresh={() => {}} remove={() => {}} />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
  return qc
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
})

afterEach(async () => {
  // Unmount first: a language switch with the card still mounted re-renders it outside act().
  cleanup()
  vi.useRealTimers()
  vi.restoreAllMocks()
  clearGatewayRestart()
  await i18next.changeLanguage('en')
})

describe('a pending restart card', () => {
  it('lists the work its press would cut, five by name and a count of the rest', async () => {
    const census = vi.spyOn(cardsApi, 'restartCensus').mockResolvedValue({
      busy: 7,
      quietRemainingSecs: 0,
      holders: ['a', 'b', 'c', 'd', 'e'].map(name => ({ kind: 'script', name, sinceSecs: 30, count: 1 })),
      holdersMore: 2,
    })
    renderCard(restartCard())
    const line = await screen.findByTestId('change-card-restart-running')
    for (const name of ['a', 'b', 'c', 'd', 'e']) expect(line.textContent).toContain(name)
    expect(line.textContent).toContain(i18nT('components.updateFoundModal.work_holders_more', { count: 2, n: '2' }))
    expect(census).toHaveBeenCalled()
    expect(screen.getByTestId('change-card-apply').textContent).toContain(i18nT('components.changeCards.primary_restart_both'))
    expect((screen.getByTestId('change-card-apply') as HTMLButtonElement).disabled).toBe(false)
  })

  it('names a chat by its title and a holder with no chat in the list by its kind, never by a slot key', async () => {
    reduxStore.dispatch(sseSlots([{ key: 'chat-1', title: 'Tidy replies', messages: 1, running: true } as ChatSlot]))
    try {
      vi.spyOn(cardsApi, 'restartCensus').mockResolvedValue({
        busy: 2,
        quietRemainingSecs: 0,
        holders: [
          { kind: 'turn', name: 'chat-1', sinceSecs: 30, count: 1 },
          { kind: 'background_job', name: 'chat-3-1798655923', sinceSecs: 148, count: 1 },
        ],
        holdersMore: 0,
      })
      renderCard(restartCard())
      const line = await screen.findByTestId('change-card-restart-running')
      expect(line.textContent?.startsWith('Restarting stops: ')).toBe(true)
      expect(line.textContent).toContain('Tidy replies')
      expect(line.textContent).toContain(i18nT('components.updateFoundModal.work_kind_background_job'))
      expect(line.textContent).not.toContain('chat-3-1798655923')
      expect(line.textContent).not.toContain('chat-1 ')
    } finally {
      reduxStore.dispatch(sseSlots([]))
    }
  })

  it('holds Apply until its first read says what the press would cut', async () => {
    let answer: (w: null) => void = () => {}
    vi.spyOn(cardsApi, 'restartCensus').mockReturnValue(new Promise(resolve => { answer = resolve }))
    renderCard(restartCard())
    const apply = screen.getByTestId('change-card-apply') as HTMLButtonElement
    expect(apply.disabled).toBe(true)
    expect(screen.getByTestId('change-card-restart-checking').textContent).toBe(i18nT('components.changeCards.restart_census_checking'))
    answer(null)
    await waitFor(() => expect(apply.disabled).toBe(false))
    expect(screen.queryByTestId('change-card-restart-checking')).toBeNull()
  })

  it('reads the work in flight while the browser calls itself offline, so Apply is not held for good', async () => {
    onlineManager.setOnline(false)
    try {
      const census = vi.spyOn(cardsApi, 'restartCensus').mockResolvedValue(null)
      renderCard(restartCard())
      await waitFor(() => expect(census).toHaveBeenCalled())
      await waitFor(() => expect((screen.getByTestId('change-card-apply') as HTMLButtonElement).disabled).toBe(false))
    } finally {
      onlineManager.setOnline(true)
    }
  })

  it('says a read that failed is not "nothing running", with the gateway\'s reason, offers Retry, and leaves Apply to the person', async () => {
    const reason = 'The security policy file cannot be read.'
    const census = vi.spyOn(cardsApi, 'restartCensus').mockRejectedValueOnce(new Error(reason))
    renderCard(restartCard())
    const failed = await screen.findByTestId('change-card-restart-census-failed')
    expect(failed.textContent).toContain(i18nT('components.changeCards.restart_census_failed'))
    expect(failed.textContent).toContain(reason)
    expect(screen.queryByTestId('change-card-restart-running')).toBeNull()
    expect((screen.getByTestId('change-card-apply') as HTMLButtonElement).disabled).toBe(false)
    census.mockResolvedValueOnce({
      busy: 1, quietRemainingSecs: 0, holders: [{ kind: 'script', name: 'nightly-sync', sinceSecs: 21, count: 1 }], holdersMore: 0,
    })
    screen.getByTestId('change-card-restart-census-retry').click()
    expect((await screen.findByTestId('change-card-restart-running')).textContent).toContain('nightly-sync')
    expect(screen.queryByTestId('change-card-restart-census-failed')).toBeNull()
  })

  it('shows no line when nothing is running', async () => {
    const census = vi.spyOn(cardsApi, 'restartCensus').mockResolvedValue(null)
    renderCard(restartCard())
    await waitFor(() => expect(census).toHaveBeenCalled())
    expect(screen.queryByTestId('change-card-restart-running')).toBeNull()
  })
})

describe('a restart card where the gateway cannot restart in place', () => {
  it('names why and offers no Apply', () => {
    const census = vi.spyOn(cardsApi, 'restartCensus').mockResolvedValue(null)
    const reason = 'this gateway runs under a launcher that cannot be found'
    renderCard(restartCard({
      changes: [
        { label: 'Response verbosity', before: 'standard', after: 'brief' },
        { field: 'restart', label: 'Restart', after: `Can't restart here: ${reason}`, refusal: reason },
      ],
      plan: { apply: [], undo: null },
    }))
    expect(screen.getByText(i18nT('components.changeCards.restart_row_cannot', { reason }))).toBeTruthy()
    expect((screen.getByTestId('change-card-apply') as HTMLButtonElement).disabled).toBe(true)
    expect(census).not.toHaveBeenCalled()
  })
})

describe('a pressed restart card', () => {
  it('reads Restarting until the next boot reports', () => {
    renderCard(restartCard({ status: 'applied' }))
    expect(screen.getByTestId('change-card-result').textContent).toContain(i18nT('components.changeCards.result_restarting'))
  })

  it('reads Restarted once the boot wrote its outcome', () => {
    renderCard(restartCard({
      status: 'applied',
      result: { restart: { restarted: true, checks: [{ label: 'Response verbosity', ok: true }] } },
    }))
    expect(screen.getByTestId('change-card-result').textContent).toContain(i18nT('components.changeCards.result_restarted'))
  })

  it('reads Didn\'t restart, with the reason, when no restart followed the press', () => {
    const reason = 'Restart postponed: incoming messages did not settle in time.'
    renderCard(restartCard({ status: 'applied', result: { restart: { restarted: false, reason } } }))
    const line = screen.getByTestId('change-card-result')
    expect(line.textContent).toContain(i18nT('components.changeCards.result_not_restarted', { reason }))
    expect(line.textContent).not.toContain(i18nT('components.changeCards.result_restarting'))
    // A warning, not the spinner a restart under way shows.
    expect(line.querySelector('svg')?.getAttribute('class')).toContain('text-warn')
    expect(line.querySelector('svg')?.getAttribute('class')).not.toContain('animate-spin')
  })

  it('says, after a later start read the settings back, which changed and how to apply the rest', () => {
    const later = (checks: { label: string; ok: boolean }[]) => renderCard(restartCard({
      status: 'applied', result: { restart: { restarted: true, code: 'restarted_later', checks } },
    }))
    later([{ label: 'Response verbosity', ok: true }, { label: 'Reply style', ok: false }])
    const line = screen.getByTestId('change-card-result').textContent
    expect(line).toContain(i18nT('components.changeCards.result_restarted_later_unset', { set: 'Response verbosity', unset: 'Reply style' }))
    expect(line).not.toContain(i18nT('components.changeCards.result_not_restarted', { reason: '' }).trim())
  })

  it('words the later start’s line in the dashboard language, with no English around the labels', async () => {
    await i18next.changeLanguage('zh-CN')
    renderCard(restartCard({
      status: 'applied', result: { restart: { restarted: true, code: 'restarted_later', checks: [{ label: 'Reply style', ok: false }] } },
    }))
    const want = zh.components.changeCards.result_restarted_later_none.replace('{{productName}}', 'Kiro Crew').replace('{{labels}}', 'Reply style')
    expect(screen.getByTestId('change-card-result').textContent).toContain(want)
    expect(want.replace('Kiro Crew', '').replace('Reply style', '')).not.toMatch(/[A-Za-z]/)
  })

  it('names a joined setting that did not take', () => {
    renderCard(restartCard({
      status: 'applied',
      result: { restart: { restarted: true, checks: [{ label: 'Response verbosity', ok: false }] } },
    }))
    expect(screen.getByTestId('change-card-result').textContent).toContain(
      i18nT('components.changeCards.result_restarted_unset', { labels: 'Response verbosity' }),
    )
  })
})

/** The row the gateway wrote into *slot*'s conversation for the card. */
const row = (card: Card, slot: string): ChatMessage => ({
  role: 'card',
  content: card.title,
  cls: 'msg msg-card',
  ts: '2026-10-03T10:00:00Z',
  meta: { mid: `m-${slot}`, card: { surface: 'change', id: card.id, slot, kind: card.kind, title: card.title, status: card.status } },
})

/** *slot*'s row of the card, with the store serving the card to that chat's list. */
function renderRow(card: Card, slot: string) {
  server.use(http.get('/api/cards/pending', () => HttpResponse.json({ cards: [card] })))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  qc.setQueryData([...sharedCrewKeys.viewer, 'owner-ok'], true)
  render(
    <Provider store={reduxStore}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ConversationCard message={row(card, slot)} slot={slot} />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

describe('the one restart card in every chat that asked', () => {
  it('reaches each asking chat’s card list from one frame', () => {
    const qc = new QueryClient()
    applyCardUpdate(qc, restartCard())
    expect(qc.getQueryData<Card[]>(cardsQueryKey('chat-1'))?.map(c => c.id)).toEqual(['r1'])
    expect(qc.getQueryData<Card[]>(cardsQueryKey('chat-2'))?.map(c => c.id)).toEqual(['r1'])
    expect(qc.getQueryData<Card[]>(cardsQueryKey('chat-3'))).toBeUndefined()
  })

  it('draws the live card, with its buttons, from the row of a chat that joined it', async () => {
    vi.spyOn(cardsApi, 'restartCensus').mockResolvedValue(null)
    renderRow(restartCard(), 'chat-2')
    expect(await screen.findByTestId('change-card')).toBeTruthy()
    // Apply opens once the census has said what the press would cut.
    await waitFor(() => expect((screen.getByTestId('change-card-apply') as HTMLButtonElement).disabled).toBe(false))
    expect(screen.queryByTestId('change-card-record')).toBeNull()
  })

  it('draws only the record line from a row in a chat the card does not list', async () => {
    vi.spyOn(cardsApi, 'restartCensus').mockResolvedValue(null)
    renderRow(restartCard(), 'chat-3')
    expect(await screen.findByTestId('change-card-record')).toBeTruthy()
    expect(screen.queryByTestId('change-card')).toBeNull()
  })
})

describe('the press of a restart card', () => {
  it('notes the restart before its restart step is sent', async () => {
    const pendingAtSend: number[] = []
    server.use(
      http.patch('/api/config/kirocrew', () => {
        pendingAtSend.push(gatewayRestartPendingMs())
        return HttpResponse.json({ ok: true })
      }),
      http.post('/api/restart', () => {
        pendingAtSend.push(gatewayRestartPendingMs())
        return HttpResponse.json({ ok: true, status: 'restarting' })
      }),
    )
    expect(await runCardPlan(restartCard(), 'apply')).toEqual({ ok: true })
    expect(pendingAtSend[0]).toBe(0)
    expect(pendingAtSend[1]).toBeGreaterThan(0)
  })

  it('takes the note back when the gateway refuses the restart', async () => {
    server.use(http.post('/api/restart', () => HttpResponse.json({ error: 'no', code: 'restart_refused' }, { status: 409 })))
    const card = restartCard({ plan: { apply: [RESTART_STEP], undo: null } })
    const outcome = await runCardPlan(card, 'apply')
    expect(outcome.ok).toBe(false)
    expect(gatewayRestartPendingMs()).toBe(0)
  })
})

describe('the restart card in the reader\'s language', () => {
  const zhCards = zh.components.changeCards
  const product = (text: string) => text.replace('{{productName}}', 'Kiro Crew')

  it('words its title and its Restart row in English by default', () => {
    expect(cardTitle(restartCard())).toBe('Apply 2 changes and restart Kiro Crew')
    expect(cardTitle(restartCard({ params: { changes: [{ path: 'chat.verbosity', value: 'brief' }], asked_by: ['chat-1'], asking: { 'chat-1': '' } } })))
      .toBe('Change Response verbosity, then restart Kiro Crew')
    expect(cardChanges(restartCard()).at(-1)).toMatchObject({ label: 'Restart', after: 'Kiro Crew restarts once; each chat picks up where it left off' })
  })

  it('words its title and its Restart row in the dashboard language, the gateway\'s rows as they are', async () => {
    await i18next.changeLanguage('zh-CN')
    vi.spyOn(cardsApi, 'restartCensus').mockResolvedValue(null)
    renderCard(restartCard())
    const title = product(zhCards.title_restart_settings_other.replace('{{formatted}}', '2'))
    expect(cardTitle(restartCard())).toBe(title)
    expect(screen.getByText(title)).toBeTruthy()
    const rows = cardChanges(restartCard())
    expect(rows.at(-1)).toMatchObject({ label: zhCards.restart_row_label, after: product(zhCards.restart_row_after) })
    expect(rows.slice(0, 2).map(r => r.label)).toEqual(['Response verbosity', 'Reply style'])
  })

  it('keeps the gateway\'s reason inside the localized refusal', async () => {
    await i18next.changeLanguage('zh-CN')
    const reason = 'the launcher is missing'
    const card = restartCard({ changes: [{ label: 'Response verbosity', after: 'brief' }, { field: 'restart', label: 'Restart', after: `Can't restart here: ${reason}`, refusal: reason }] })
    expect(cardChanges(card).at(-1)?.after).toBe(zhCards.restart_row_cannot.replace('{{reason}}', reason))
  })

  it('leaves a one-item list edit to the gateway\'s own title', () => {
    const card = restartCard({
      title: 'Add “x” to Selectable Models, then restart Kiro Crew',
      params: { changes: [{ path: 'agent.models', op: 'add', item: 'x' }], asked_by: ['chat-1'], asking: { 'chat-1': '' } },
    })
    expect(cardTitle(card)).toBe('Add “x” to Selectable Models, then restart Kiro Crew')
  })
})
