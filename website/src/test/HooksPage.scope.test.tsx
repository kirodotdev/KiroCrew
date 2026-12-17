/**
 * A hook can be limited to one bot or one folder: the row says where it runs, and
 * the form sends the scope it shows.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { i18nT } from '../i18n/t'
import { MEMBERS_ROSTER_QUERY_KEY } from '../api/membersQuery'

const createHook = vi.fn(async (_body: object) => ({ ok: true }))
const hooksResponse = {
  hooks: [
    {
      id: 'h1', name: 'guard', event: 'PreToolUse', matcher: 'execute_bash', matcher_mode: 'glob',
      command: 'python3 guard.py', skills: [], timeout: 30, enabled: true,
      last_run: 0, last_status: '', last_error: '', run_count: 0,
      scope_bot: 'm-1', scope_folder: '/work/repo',
    },
    {
      id: 'h2', name: 'orphan', event: 'PreToolUse', matcher: '', matcher_mode: 'glob',
      command: 'true', skills: [], timeout: 30, enabled: true,
      last_run: 0, last_status: '', last_error: '', run_count: 0,
      scope_bot: 'm-gone', scope_folder: '',
    },
    {
      id: 'h3', name: 'everywhere', event: 'PreToolUse', matcher: '', matcher_mode: 'glob',
      command: 'true', skills: [], timeout: 30, enabled: true,
      last_run: 0, last_status: '', last_error: '', run_count: 0,
    },
  ],
}
// The Bots roster the page names bots from (`membersRosterQuery`).
const ROSTER = [
  { name: 'Ray Bot', slug: 'm-1', slot_key: '', running: false, has_member_id: true },
  // A legacy built-in binding: listed by the roster, but no saved member id to match.
  { name: 'Legacy', slug: 'legacy', slot_key: '', running: false, has_member_id: false },
]
let roster: unknown[] = ROSTER
let rosterGate: Promise<void> = Promise.resolve()
let rosterFails = false
let rosterReads = 0

let phone = false
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => phone }))

vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop: string) => {
      if (prop === 'hooks') return vi.fn(async () => hooksResponse)
      if (prop === 'members') {
        return vi.fn(async () => {
          rosterReads += 1
          await rosterGate
          if (rosterFails) throw new Error('roster read failed')
          return { members: roster }
        })
      }
      if (prop === 'createHook') return createHook
      return vi.fn().mockResolvedValue({})
    },
  }),
}))

vi.mock('../providers', () => ({
  useProvider: () => ({
    id: 'acp',
    capabilities: { hooks: false },
    labels: { hooksSection: 'Provider hooks' },
    fetchProviderHooks: () => Promise.resolve({}),
  }),
}))

import HooksPage from '../pages/HooksPage'

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return { qc, ...render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <HooksPage />
      </MemoryRouter>
    </QueryClientProvider>,
  ) }
}

beforeEach(() => {
  createHook.mockClear()
})

describe('hooks page — scope', () => {
  it('names where each row runs: the bot and folder, a removed bot, or all chats', async () => {
    renderPage()
    await screen.findByText('guard')
    const cell = (name: string) => screen.getByText(name).closest('tr')!.querySelector('[data-testid="hook-scope"]')!.textContent
    // Either scope fires the hook, so the cell joins them with the "either" form.
    expect(cell('guard')).toBe(i18nT('pages.hooksPage.scope_either', {
      bot: i18nT('pages.hooksPage.scope_bot_tasks', { name: 'Ray Bot' }), folder: '/work/repo',
    }))
    // A bot that was deleted is not shown as every chat.
    expect(cell('orphan')).toBe(i18nT('pages.hooksPage.scope_bot_deleted'))
    // It is stored on but runs nowhere: dimmed like an off hook, not counted as enabled,
    // and its switch is described by the row's sentence.
    const orphanRow = screen.getByText('orphan').closest('tr')!
    const toggle = within(orphanRow).getByRole('button', { name: i18nT('pages.hooksPage.disable_hook') })
    expect(toggle.getAttribute('aria-describedby')).toBe('hook-scope-h2')
    expect(document.getElementById('hook-scope-h2')!.textContent).toBe(i18nT('pages.hooksPage.scope_bot_deleted'))
    expect(orphanRow.querySelector('td')!.className).toContain('opacity-50')
    expect(cell('everywhere')).toBe(i18nT('pages.hooksPage.scope_all_chats'))
  })

  it('on a phone says where each hook runs under its name, whole, and describes a deleted bot\'s switch', async () => {
    phone = true
    try {
      renderPage()
      await screen.findByText('guard')
      const item = (name: string) => screen.getByText(name).closest('[data-testid="hooks-phone-item"]') as HTMLElement
      const scope = (name: string) => within(item(name)).getByTestId('hook-scope-narrow')
      expect(scope('guard').textContent).toBe(i18nT('pages.hooksPage.scope_either', {
        bot: i18nT('pages.hooksPage.scope_bot_tasks', { name: 'Ray Bot' }), folder: '/work/repo',
      }))
      // Wrapped, never cut: the folder at its end is the part a person checks.
      expect(scope('guard').className).toContain('[overflow-wrap:anywhere]')
      expect(scope('guard').className).not.toContain('truncate')
      expect(scope('everywhere').textContent).toBe(i18nT('pages.hooksPage.scope_all_chats'))
      // The deleted bot's line is the control that opens the editor, and its switch names it.
      expect(scope('orphan').textContent).toBe(i18nT('pages.hooksPage.scope_bot_deleted'))
      const toggle = within(item('orphan')).getByRole('button', { name: i18nT('pages.hooksPage.disable_hook') })
      expect(toggle.getAttribute('aria-describedby')).toBe(scope('orphan').id)
      expect(item('orphan').className).toContain('opacity-50')
      expect(document.querySelector('table')).toBeNull()
    } finally {
      phone = false
    }
  })

  it('names no bot deleted until the Bots roster has loaded', async () => {
    let release = () => {}
    rosterGate = new Promise<void>(r => { release = r })
    try {
      renderPage()
      await screen.findByText('orphan')
      const cell = (name: string) => screen.getByText(name).closest('tr')!.querySelector('[data-testid="hook-scope"]')!.textContent
      expect(cell('orphan')).toBe(i18nT('pages.hooksPage.scope_bot_tasks', { name: 'm-gone' }))
      release()
      await waitFor(() => expect(cell('orphan')).toBe(i18nT('pages.hooksPage.scope_bot_deleted')))
    } finally {
      release()
      rosterGate = Promise.resolve()
    }
  })

  it('offers only bots whose config saves a member id', async () => {
    renderPage()
    await screen.findByText('guard')
    fireEvent.click(screen.getByRole('button', { name: /New Hook/ }))
    const picker = await screen.findByLabelText(i18nT('pages.hooksPage.scope_bot'))
    fireEvent.click(picker)
    expect(await screen.findAllByText(i18nT('pages.hooksPage.scope_bot_tasks', { name: 'Ray Bot' }))).toBeTruthy()
    expect(screen.queryByText(i18nT('pages.hooksPage.scope_bot_tasks', { name: 'Legacy' }))).toBeNull()
  })

  it('says when the Bots roster could not be read, and the notice closes', async () => {
    rosterFails = true
    try {
      renderPage()
      const box = await screen.findByTestId('hooks-roster-error', {}, { timeout: 15000 })
      expect(within(box).getByText(i18nT('pages.hooksPage.failed_to_load', { section: i18nT('nav.crew_members') }))).toBeTruthy()
      expect(within(box).getByRole('button', { name: i18nT('pages.hooksPage.retry') })).toBeTruthy()
      fireEvent.click(within(box).getByRole('button', { name: i18nT('app.dismiss') }))
      await waitFor(() => expect(screen.queryByText(i18nT('pages.hooksPage.failed_to_load', { section: i18nT('nav.crew_members') }))).toBeNull())
    } finally {
      rosterFails = false
    }
  }, 30000)

  // A re-read of a roster that never loaded clears `error` while it runs (a
  // failed read re-reads every 30s): the notice and its message hold through
  // it, and go only once a read succeeds.
  it('keeps the Bots roster notice and its message up while the failed roster re-reads', async () => {
    rosterFails = true
    try {
      const { qc } = renderPage()
      expect(await screen.findByTestId('hooks-roster-error', {}, { timeout: 15000 })).toHaveTextContent('roster read failed')
      let release!: () => void
      rosterGate = new Promise<void>(done => { release = done })
      const reads = rosterReads
      await act(async () => {
        void qc.refetchQueries({ queryKey: MEMBERS_ROSTER_QUERY_KEY })
        await new Promise(done => setTimeout(done, 0))
      })
      expect(rosterReads).toBe(reads + 1)
      expect(qc.getQueryState(MEMBERS_ROSTER_QUERY_KEY)?.fetchStatus).toBe('fetching')
      expect(screen.getByTestId('hooks-roster-error')).toHaveTextContent('roster read failed')
      rosterFails = false
      await act(async () => { release() })
      await waitFor(() => expect(screen.queryByTestId('hooks-roster-error')).toBeNull())
    } finally {
      rosterFails = false
      rosterGate = Promise.resolve()
    }
  }, 30000)

  it('with a bot and a folder, the picker shows that either one fires the hook', async () => {
    renderPage()
    const row = (await screen.findByText('guard')).closest('tr')!
    fireEvent.keyDown(row.querySelector('button[aria-label="' + i18nT('pages.hooksPage.more_actions') + '"]')!, { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))
    const either = i18nT('pages.hooksPage.scope_either', {
      bot: i18nT('pages.hooksPage.scope_bot_tasks', { name: 'Ray Bot' }), folder: '/work/repo',
    })
    const picker = await screen.findByLabelText(i18nT('pages.hooksPage.scope_bot'))
    expect(picker.textContent).toBe(either)
    // Clearing the folder leaves the bot alone in the shown value.
    fireEvent.change(screen.getByLabelText(i18nT('pages.hooksPage.scope_folder')), { target: { value: '' } })
    expect(picker.textContent).toBe(i18nT('pages.hooksPage.scope_bot_tasks', { name: 'Ray Bot' }))
  })

  it("a deleted bot's line opens that hook's editor on its Runs in picker", async () => {
    renderPage()
    const row = (await screen.findByText('orphan')).closest('tr')!
    const fix = within(row.querySelector('[data-testid="hook-scope"]') as HTMLElement).getByRole('button', { name: i18nT('pages.hooksPage.scope_bot_deleted') })
    fireEvent.click(fix)
    const picker = await screen.findByLabelText(i18nT('pages.hooksPage.scope_bot'))
    await waitFor(() => expect(document.activeElement).toBe(picker))
    expect((screen.getByLabelText(i18nT('pages.hooksPage.hook_name')) as HTMLInputElement).value).toBe('orphan')
    // In the picker the deleted bot is a short entry; the row keeps the full sentence.
    expect(picker.textContent).toBe(i18nT('pages.hooksPage.scope_bot_deleted_option'))
  })

  it('sends the folder typed into the form', async () => {
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: '+ New Hook' }))
    fireEvent.change(await screen.findByLabelText(i18nT('pages.hooksPage.hook_name')), { target: { value: 'g' } })
    fireEvent.change(screen.getByLabelText(i18nT('pages.hooksPage.command')), { target: { value: 'true' } })
    fireEvent.change(screen.getByLabelText(i18nT('pages.hooksPage.scope_folder')), { target: { value: ' /work/repo ' } })
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.save') }))
    await waitFor(() => expect(createHook).toHaveBeenCalled())
    expect(createHook.mock.calls[0][0]).toMatchObject({ scope_bot: '', scope_folder: '/work/repo' })
  })
})
