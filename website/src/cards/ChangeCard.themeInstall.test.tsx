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
    { field: 'variables', label: 'Variables', after: 'Checked by Settings during install' },
    { field: 'code', label: 'May run script', after: 'Level 2' },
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
    expect(screen.getByText('Update installed theme')).toBeInTheDocument()
    expect(screen.getByText('Checked by Settings during install')).toBeInTheDocument()
    expect(screen.getByText('May run script')).toBeInTheDocument()
    expect(screen.queryByText('Level 2 contents')).not.toBeInTheDocument()
    expect(screen.queryByText('Size')).not.toBeInTheDocument()
  })

  it('says install or update in the reader\'s language: title, action row and button', async () => {
    await i18next.changeLanguage('de')
    try {
      const update = mount(card())
      expect(screen.getByText('Theme „LCARS“ aktualisieren')).toBeInTheDocument()
      expect(screen.getByText('Installiertes Theme aktualisieren')).toBeInTheDocument()
      expect(screen.getByTestId('change-card-apply')).toHaveTextContent('Theme aktualisieren')
      update.unmount()
      const install = card()
      install.title = 'Install theme “LCARS”'
      install.changes = install.changes.map(c => c.field === 'action'
        ? { ...c, after: 'Install new theme', action: 'install' }
        : c)
      mount(install)
      expect(screen.getByText('Theme „LCARS“ installieren')).toBeInTheDocument()
      expect(screen.getByText('Neues Theme installieren')).toBeInTheDocument()
      expect(screen.getByTestId('change-card-apply')).toHaveTextContent('Theme installieren')
    } finally {
      await i18next.changeLanguage('en')
    }
  })

  it('words every row in the reader\'s language, keeping the pack name and path', async () => {
    await i18next.changeLanguage('fr')
    try {
      mount(card())
      for (const text of ['Thème', 'Source', 'Niveau', 'Variables', 'Peut exécuter un script',
        'Vérifié par les Paramètres pendant l’installation', 'Niveau 2',
        'LCARS (lcars)', 'L2']) {
        expect(screen.getByText(text)).toBeInTheDocument()
      }
      // Exact text: the matcher's whitespace folding would blur the narrow no-break space.
      expect(screen.getAllByTestId('change-card-value').map(el => el.textContent))
        .toContain('dossier local\u202f: /packs/lcars')
      for (const english of ['May run script', 'Checked by Settings during install', 'Level 2',
        'local folder: /packs/lcars']) {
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

  it('refreshes the catalog after every successful press', async () => {
    plan.run.mockResolvedValue({ ok: true })
    mount(card())
    fireEvent.click(screen.getByTestId('change-card-apply'))
    await waitFor(() => expect(themeApi.loadCustomThemes).toHaveBeenCalledTimes(1))
  })
})
