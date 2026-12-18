/** `theme.install`: every successful press refreshes the theme catalog. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { type ReactNode } from 'react'
import { store as reduxStore } from '../store'
import type { Card } from '../api/cards'

const themeApi = vi.hoisted(() => ({
  loadCustomThemes: vi.fn(() => Promise.resolve(true)),
}))
const plan = vi.hoisted(() => ({ run: vi.fn() }))

vi.mock('../hooks/useTheme', () => ({
  useOptionalTheme: () => themeApi,
}))
vi.mock('./runPlan', () => ({
  runCardPlan: (...args: unknown[]) => plan.run(...args),
  userFields: () => [],
}))

import ChangeCard from './ChangeCard'

const card = (): Card => ({
  id: 'c-theme',
  slot_key: 'slot-A',
  kind: 'theme.install',
  revision: 1,
  status: 'pending',
  risk: 'normal',
  title: 'Install theme “LCARS”',
  changes: [{ field: 'theme', label: 'Theme', after: 'LCARS (lcars)' }],
  editable: [],
  params: { source: { type: 'local', path: '/packs/lcars' } },
  plan: {
    apply: [
      {
        method: 'POST',
        path: '/api/themes/install',
        body: { source: { type: 'local', path: '/packs/lcars' } },
      },
    ],
    undo: [],
  },
  created_at: 1_700_000_000,
  expires_at: 4_000_000_000_000,
})

function mount(c: Card) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const ui: ReactNode = (
    <Provider store={reduxStore}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ChangeCard card={c} store={() => {}} refresh={() => {}} remove={() => {}} />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>
  )
  return render(ui)
}

beforeEach(() => {
  themeApi.loadCustomThemes.mockReset().mockResolvedValue(true)
  plan.run.mockReset()
})

describe('theme.install card', () => {
  it('refreshes the catalog after every successful install', async () => {
    plan.run.mockResolvedValue({ ok: true })
    mount(card())
    fireEvent.click(screen.getByTestId('change-card-apply'))
    await waitFor(() => expect(themeApi.loadCustomThemes).toHaveBeenCalledTimes(1))
  })
})
