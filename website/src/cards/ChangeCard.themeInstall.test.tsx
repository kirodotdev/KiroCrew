/**
 * `theme.install`: the card's one option, and the press that may select the
 * installed pack. Installing leaves the selected theme alone by default; only
 * a ticked "select it after install" switches, and only after the install
 * route returned the slug.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { useState, type ReactNode } from 'react'
import { store as reduxStore } from '../store'
import type { Card } from '../api/cards'

const themeApi = vi.hoisted(() => ({
  loadCustomThemes: vi.fn(() => Promise.resolve(true)),
  setColorTheme: vi.fn(),
}))
const plan = vi.hoisted(() => ({ run: vi.fn() }))
const preview = vi.hoisted(() => ({ fn: vi.fn(() => Promise.resolve(null)) }))

vi.mock('../hooks/useTheme', () => ({
  useOptionalTheme: () => themeApi,
}))
vi.mock('./runPlan', () => ({
  runCardPlan: (...args: unknown[]) => plan.run(...args),
  userFields: () => [],
}))
vi.mock('../api/cards', async importOriginal => {
  const actual = await importOriginal<typeof import('../api/cards')>()
  return {
    ...actual,
    cardsApi: { ...actual.cardsApi, preview: (...args: unknown[]) => preview.fn(...args) },
  }
})

import ChangeCard from './ChangeCard'

const card = (over: Partial<Card> = {}): Card => ({
  id: 'c-theme',
  slot_key: 'slot-A',
  kind: 'theme.install',
  revision: 1,
  status: 'pending',
  risk: 'normal',
  title: 'Install theme “LCARS”',
  changes: [{ field: 'theme', label: 'Theme', after: 'LCARS (lcars)' }],
  editable: ['select'],
  params: { source: { type: 'local', path: '/packs/lcars' }, select: false },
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
  ...over,
})

function CardHarness({ initial }: { initial: Card }) {
  const [current, setCurrent] = useState(initial)
  return (
    <ChangeCard
      card={current}
      store={next => { if (next) setCurrent(next) }}
      refresh={() => {}}
      remove={() => {}}
    />
  )
}

function mount(c: Card) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const ui: ReactNode = (
    <Provider store={reduxStore}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <CardHarness initial={c} />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>
  )
  return render(ui)
}

beforeEach(() => {
  themeApi.loadCustomThemes.mockReset().mockResolvedValue(true)
  themeApi.setColorTheme.mockClear()
  plan.run.mockReset()
  preview.fn.mockClear()
})

describe('theme.install card', () => {
  it('refreshes the catalog without changing the selected theme when the option is off', async () => {
    plan.run.mockResolvedValue({ ok: true, response: { ok: true, slug: 'lcars' } })
    mount(card())
    fireEvent.click(screen.getByTestId('change-card-apply'))
    await waitFor(() => expect(themeApi.loadCustomThemes).toHaveBeenCalledTimes(1))
    await act(async () => {
      await themeApi.loadCustomThemes.mock.results[0]?.value
    })
    expect(themeApi.setColorTheme).not.toHaveBeenCalled()
  })

  it('selects the installed pack when the option is ticked', async () => {
    plan.run.mockResolvedValue({ ok: true, response: { ok: true, slug: 'lcars' } })
    mount(card({ params: { source: { type: 'local', path: '/packs/lcars' }, select: true } }))
    fireEvent.click(screen.getByTestId('change-card-apply'))
    await waitFor(() => expect(themeApi.setColorTheme).toHaveBeenCalledWith('custom-lcars'))
    expect(themeApi.loadCustomThemes).toHaveBeenCalled()
  })

  it('shows a retry that refreshes and selects without reinstalling', async () => {
    const pending = card({ params: { source: { type: 'local', path: '/packs/lcars' }, select: true } })
    themeApi.loadCustomThemes.mockResolvedValueOnce(false).mockResolvedValueOnce(true)
    plan.run.mockResolvedValue({
      ok: true,
      card: { ...pending, status: 'applied' },
      response: { ok: true, slug: 'lcars' },
    })
    mount(pending)

    fireEvent.click(screen.getByTestId('change-card-apply'))

    expect(await screen.findByTestId('change-card-error')).toHaveTextContent(
      'Press Refresh and select to finish choosing the installed theme.',
    )
    fireEvent.click(screen.getByTestId('change-card-theme-select-retry'))

    await waitFor(() => expect(themeApi.loadCustomThemes).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(themeApi.setColorTheme).toHaveBeenCalledWith('custom-lcars'))
    expect(plan.run).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('change-card-error')).not.toBeInTheDocument()
  })

  it('re-previews with select when the checkbox is ticked', async () => {
    mount(card())
    const box = screen.getByTestId('change-card-theme-install-select')
    expect(box).not.toBeChecked()
    await act(async () => {
      fireEvent.click(box)
    })
    await waitFor(() =>
      expect(preview.fn).toHaveBeenCalledWith(
        expect.objectContaining({ id: 'c-theme' }),
        expect.objectContaining({ select: true }),
      ),
    )
  })
})
