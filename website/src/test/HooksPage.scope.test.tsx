/**
 * A hook can be limited to one bot or one folder: the row says where it runs, and
 * the form sends the scope it shows.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { i18nT } from '../i18n/t'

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

vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop: string) => {
      if (prop === 'hooks') return vi.fn(async () => hooksResponse)
      if (prop === 'members') {
        return vi.fn(async () => {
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
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <HooksPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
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
    // On a phone that line, which says what to do, wraps under the name and is never cut.
    const orphanRow = screen.getByText('orphan').closest('tr')!
    const own = orphanRow.querySelector('[data-testid="hook-scope-narrow"]')!
    expect(own.textContent).toBe(i18nT('pages.hooksPage.scope_bot_deleted'))
    expect(own.className).not.toContain('truncate')
    // It is stored on but runs nowhere: dimmed like an off hook, not counted as enabled,
    // and its switch is described by the row's sentence.
    const toggle = within(orphanRow).getByRole('button', { name: i18nT('pages.hooksPage.disable_hook') })
    expect(toggle.getAttribute('aria-describedby')).toBe('hook-scope-h2')
    expect(document.getElementById('hook-scope-h2')!.textContent).toBe(i18nT('pages.hooksPage.scope_bot_deleted'))
    expect(orphanRow.querySelector('td')!.className).toContain('opacity-50')
    // The Actions column is pinned only from `sm` up: on a phone it scrolls with the rest.
    const actions = orphanRow.lastElementChild!
    expect(actions.className).toContain('sm:sticky')
    expect(actions.className.split(' ')).not.toContain('sticky')
    expect(cell('everywhere')).toBe(i18nT('pages.hooksPage.scope_all_chats'))
    // On a phone the same value sits under the name, whole: it wraps, never cut.
    const narrow = screen.getByText('guard').closest('tr')!.querySelector('[data-testid="hook-scope-narrow"]')!
    expect(narrow.textContent).toBe(cell('guard'))
    expect(narrow.className).not.toContain('truncate')
    expect(narrow.className).toContain('[overflow-wrap:anywhere]')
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
