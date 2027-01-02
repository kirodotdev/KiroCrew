/** `theme.install`: manifest-only rows and catalog refresh after a press. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { type ReactNode } from 'react'
import { store as reduxStore } from '../store'
import type { Card } from '../api/cards'
import { i18next } from '../i18n/all'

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
  risk: 'code_exec',
  title: 'Update theme “LCARS”',
  changes: [
    { field: 'theme', label: 'Theme', after: 'LCARS (lcars)', name: 'LCARS' },
    { field: 'action', label: 'Action', after: 'Update installed theme', action: 'update' },
    { field: 'source', label: 'Source', after: 'local folder: /packs/lcars', path: '/packs/lcars' },
    { field: 'level', label: 'Level', after: 'L2' },
  ],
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
    undo: null,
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
  it('renders update and declared-Level-2 rows without tree statistics', () => {
    mount(card())
    expect(screen.getByText('Update theme “LCARS”')).toBeInTheDocument()
    expect(screen.getByTestId('change-card-apply')).toHaveTextContent('Update theme')
    // The title and button say install or update; no row says it a third time.
    expect(screen.queryByText('Action')).not.toBeInTheDocument()
    expect(screen.queryByText('Update installed theme')).not.toBeInTheDocument()
    // Level 2 is said once, by the risk note.
    expect(screen.getByText('Level 2 themes may run script inside the dashboard.')).toBeInTheDocument()
    expect(screen.queryByText('May run script')).not.toBeInTheDocument()
    expect(screen.queryByText('Level 2 contents')).not.toBeInTheDocument()
    expect(screen.queryByText('Size')).not.toBeInTheDocument()
  })

  it('says install or update in the reader\'s language: title and button', async () => {
    await i18next.changeLanguage('de')
    try {
      const update = mount(card())
      expect(screen.getByText('Theme „LCARS“ aktualisieren')).toBeInTheDocument()
      expect(screen.getByTestId('change-card-apply')).toHaveTextContent('Theme aktualisieren')
      update.unmount()
      const install = card()
      install.title = 'Install theme “LCARS”'
      install.changes = install.changes.map(c => c.field === 'action'
        ? { ...c, after: 'Install new theme', action: 'install' }
        : c)
      mount(install)
      expect(screen.getByText('Theme „LCARS“ installieren')).toBeInTheDocument()
      expect(screen.getByTestId('change-card-apply')).toHaveTextContent('Theme installieren')
    } finally {
      await i18next.changeLanguage('en')
    }
  })

  it('words every row in the reader\'s language, keeping the pack name and path', async () => {
    await i18next.changeLanguage('fr')
    try {
      mount(card())
      for (const text of ['Thème', 'Source', 'Niveau', 'LCARS (lcars)', 'L2',
        'Les thèmes de niveau 2 peuvent exécuter des scripts dans le tableau de bord.']) {
        expect(screen.getByText(text)).toBeInTheDocument()
      }
      // Exact text: the matcher's whitespace folding would blur the narrow no-break space.
      expect(screen.getAllByTestId('change-card-value').map(el => el.textContent))
        .toContain('dossier local\u202f: /packs/lcars')
      for (const english of ['Theme', 'Level', 'local folder: /packs/lcars']) {
        expect(screen.queryByText(english)).not.toBeInTheDocument()
      }
    } finally {
      await i18next.changeLanguage('en')
    }
  })

  it('keeps the gateway wording for a card without the structured rows', () => {
    const old = card()
    old.changes = old.changes.map(({ name: _n, action: _a, path: _p, ...row }) => row)
    mount(old)
    expect(screen.getByText('Update theme “LCARS”')).toBeInTheDocument()
    expect(screen.getByText('Update installed theme')).toBeInTheDocument()
    expect(screen.getByText('local folder: /packs/lcars')).toBeInTheDocument()
  })

  it('words a refused press as the step to take, with no raw code', async () => {
    const failed = card()
    failed.status = 'failed'
    failed.error = {
      code: 'http_400',
      message: "Settings did not install this theme (field 'dark'). Install it from Settings → Display → Install Theme to see what to fix.",
      step: 0,
      op: 'apply',
    }
    const view = mount(failed)
    expect(screen.getByTestId('change-card-error')).toHaveTextContent(
      'Settings did not install this theme. Install /packs/lcars from Settings → Display → Install Theme to see what to fix.',
    )
    expect(screen.getByTestId('change-card-error')).not.toHaveTextContent('http_400')
    view.unmount()
    await i18next.changeLanguage('de')
    try {
      mount(failed)
      expect(screen.getByTestId('change-card-error')).toHaveTextContent('/packs/lcars')
      expect(screen.getByTestId('change-card-error')).toHaveTextContent('Einstellungen → Anzeige → Theme installieren')
    } finally {
      await i18next.changeLanguage('en')
    }
  })

  it('keeps a known refusal\'s own line on a theme card', () => {
    const failed = card()
    failed.status = 'failed'
    failed.error = { code: 'changed_since_preview', message: 'x', step: 0, op: 'apply' }
    mount(failed)
    expect(screen.getByTestId('change-card-error')).not.toHaveTextContent('Install /packs/lcars')
  })

  it('refreshes the catalog after every successful press', async () => {
    plan.run.mockResolvedValue({ ok: true })
    mount(card())
    fireEvent.click(screen.getByTestId('change-card-apply'))
    await waitFor(() => expect(themeApi.loadCustomThemes).toHaveBeenCalledTimes(1))
  })
})
