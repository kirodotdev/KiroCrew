/**
 * A card that widens what an agent may do is the machine owner's to apply
 * (`change_card.widen_press`, read through `useOwnerOnlyAction`): a teammate's tab
 * shows the card with Apply off and says who can confirm it. Any other card, the
 * restart card included, a teammate applies.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import '../api/client'
import type { Card } from '../api/cards'
import { i18nT } from '../i18n/t'
import { sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'
import { store as reduxStore } from '../store'
import ChangeCard from './ChangeCard'

const NOW = Date.UTC(2026, 0, 15, 12)

const held = vi.hoisted(() => ({ actions: new Set<string>() }))
vi.mock('../hooks/sharedCrew/useOwnerOnlyAction', () => ({
  useOwnerOnlyAction: (action: string) => held.actions.has(action),
}))

function settingCard(over: Partial<Card>): Card {
  return {
    id: 'c1',
    slot_key: 'slot-A',
    kind: 'setting.change',
    revision: 1,
    status: 'pending',
    risk: 'normal',
    title: 'Change a setting',
    changes: [{ label: 'Setting', before: 'off', after: 'on' }],
    editable: [],
    params: { path: 'knowledge.auto_add_documents', value: true },
    error: null,
    plan: { apply: [{ method: 'PATCH', path: '/api/config/kirocrew', body: {} }], undo: null },
    created_at: NOW / 1000,
    expires_at: NOW + 3_600_000,
    ...over,
  }
}

function renderCard(card: Card) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  // Who is looking, as `/api/auth/me` said: a teammate whenever an action is held.
  qc.setQueryData([...sharedCrewKeys.viewer, 'owner-ok'], held.actions.size === 0)
  render(
    <Provider store={reduxStore}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ChangeCard card={card} store={() => {}} refresh={() => {}} remove={() => {}} />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
})

afterEach(() => {
  vi.useRealTimers()
})

const OWNER_LINE = () => i18nT('components.changeCards.refusal_owner_only')

describe('the press of a widen card', () => {
  it('is held on a teammate tab, which says who can confirm it', () => {
    held.actions = new Set(['change_card.widen_press'])
    renderCard(settingCard({ risk: 'widen', widen: true }))
    expect((screen.getByTestId('change-card-apply') as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByTestId('change-card-owner-only').textContent).toContain(OWNER_LINE())
  })

  it('is held for a capabilities card whose flag says widen', () => {
    held.actions = new Set(['change_card.widen_press'])
    renderCard(settingCard({ risk: 'code_exec', widen: true }))
    expect(screen.getByTestId('change-card-owner-only')).toBeTruthy()
  })

  it('is open to the owner, and an ordinary card to anyone', () => {
    held.actions = new Set()
    renderCard(settingCard({ risk: 'widen', widen: true }))
    expect(screen.queryByTestId('change-card-owner-only')).toBeNull()
  })

  it('leaves an ordinary card a teammate presses alone', () => {
    held.actions = new Set(['change_card.widen_press'])
    renderCard(settingCard({ params: { path: 'chat.verbosity', value: 'brief' } }))
    expect(screen.queryByTestId('change-card-owner-only')).toBeNull()
    expect((screen.getByTestId('change-card-apply') as HTMLButtonElement).disabled).toBe(false)
  })
})
