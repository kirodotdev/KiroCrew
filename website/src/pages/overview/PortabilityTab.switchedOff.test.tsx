import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'

import PortabilityTab, { IMPORT_RESULT_KEY } from './PortabilityTab'
import { __resetUiPrefsSyncForTests } from '../../lib/uiPrefs'

/** The import card names what an import switched off; a Merge names no cron job, whose lists are exact only on a Replace. */
describe('PortabilityTab switched-off lines', () => {
  const originalLocation = window.location
  let reload: ReturnType<typeof vi.fn>

  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    __resetUiPrefsSyncForTests()
    reload = vi.fn()
    Object.defineProperty(window, 'location', { configurable: true, value: { ...originalLocation, reload } })
  })

  afterEach(() => {
    Object.defineProperty(window, 'location', { configurable: true, value: originalLocation })
    cleanup()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    sessionStorage.clear()
    __resetUiPrefsSyncForTests()
  })

  const mount = () => render(<MemoryRouter><PortabilityTab /></MemoryRouter>)

  async function importWith(summary: Record<string, unknown>) {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => new Response(JSON.stringify(
      url.includes('preview')
        ? { ok: true, manifest: { version: 1, created_at: 't', hostname: 'h', user: 'u', contents: {} } }
        : { ok: true, summary },
    ), { status: 200 })))
    const view = mount()
    const input = screen.getByLabelText(/choose import file/i) as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['PK'], 'e.zip')] } })
    const importButton = screen.getByRole('button', { name: /^import$/i })
    await waitFor(() => expect((importButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(importButton)
    await screen.findByText(/Import complete/)
    return view
  }

  const warningLines = () => screen.queryAllByTestId('portability-import-warning').map(n => n.textContent ?? '')

  const PAUSED = 'Cron jobs imported paused because they run a command or script: nightly and sync. Check each one, then resume it on the Schedule page.'
  const UNRUNNABLE = 'Cron jobs imported paused that cannot run on Windows because they run a shell command: nightly and sync. Recreate each one as a script cron or a message cron.'
  const HOOKS = 'Hooks imported disabled because they run a shell command: nightly and sync. Check each one, then enable it on the Hooks page.'
  const SERVERS = 'MCP servers imported disabled because they can run a command or connect to a URL: nightly and sync. Review each server on the MCP Servers page.'
  const LEFT_ON = 'MCP servers still on, with the same settings as before: nightly and sync. The archive may have replaced a file that one of them runs. Review each server on the MCP Servers page.'
  const PAGE_SCRIPTS = 'Dashboard page scripts from the archive, by Bot: nightly and sync. A new or changed one is off until you turn it on in Schedule.'
  const MERGE_RULE = 'Cron jobs from the archive that run a command or script arrive paused. A job already here by the same name was left as it is. Check each one on the Schedule page before you resume it.'
  const MERGE_UNRUNNABLE = 'Of these, jobs that run a shell command cannot run on Windows. Recreate each new one as a script or message cron instead of resuming it.'

  it.each([
    ['paused_crons', PAUSED, 'Schedule', '/schedule'],
    ['unrunnable_crons', UNRUNNABLE, null, null],
    ['disabled_hooks', HOOKS, 'Hooks', '/hooks'],
    ['disabled_mcp_servers', SERVERS, 'MCP Servers', '/capabilities?tab=mcp-servers'],
    ['mcp_servers_left_on', LEFT_ON, 'MCP Servers', '/capabilities?tab=mcp-servers'],
    ['bot_page_scripts_off', PAGE_SCRIPTS, 'Schedule', '/schedule'],
  ])('a Replace names the items of %s and links the page that turns them on', async (key, line, page, href) => {
    await importWith({ mode: 'replace', items: ['full replace'], [key]: ['nightly', 'sync'] })

    expect(warningLines()).toEqual([line])
    const link = screen.getByTestId('portability-import-warning').querySelector('a')
    expect(link?.textContent ?? null).toBe(page)
    expect(link?.getAttribute('href') ?? null).toBe(href)
  })

  it('a Merge names the Bots whose page scripts arrived, and links Schedule', async () => {
    // Unlike the cron lists, this one is exact in a Merge: it holds only what the import put in force.
    await importWith({ mode: 'merge', items: ['config (merged)'], bot_page_scripts_off: ['Atlas (2)', 'Nova (1)'] })

    expect(warningLines()).toEqual([PAGE_SCRIPTS.replace('nightly and sync', 'Atlas (2) and Nova (1)')])
    const link = screen.getByTestId('portability-import-warning').querySelector('a')
    expect(link?.textContent ?? null).toBe('Schedule')
    expect(link?.getAttribute('href') ?? null).toBe('/schedule')
  })

  it.each([{ mode: 'merge', paused_crons: ['mine', 'new-job'] }, {}])('a Merge (%o) names its hooks but no cron job: its lists also hold skipped jobs', async (lists) => {
    // `mine` is already here by that name, so the merge skipped it and it still runs.
    // The server sends `disabled_hooks` only when it installed the archive's hooks file.
    await importWith({ ...lists, items: ['crons (merged)', 'hooks (copied)'], unrunnable_crons: ['mine-cmd'], disabled_hooks: ['nightly', 'sync'] })
    // The second line is the exception to the first, so the first shows with either list (and with no mode).
    expect(warningLines()).toEqual([MERGE_RULE, MERGE_UNRUNNABLE, HOOKS])
    const card = document.body.textContent ?? ''
    for (const name of ['mine', 'new-job', 'mine-cmd']) expect(card).not.toContain(name)
  })

  it('says nothing about paused jobs when the cron merge was refused', async () => {
    await importWith({
      mode: 'merge',
      items: ['crons (skipped: unreadable or invalid cron store)'],
      refused_merges: ['crons'],
      paused_crons: ['mine'],
      unrunnable_crons: ['mine-cmd'],
    })

    expect(warningLines()).toEqual([])
    expect(screen.getByTestId('portability-import-refused').textContent).toContain('crons')
  })

  it.each([
    ['no list at all, as an older server answers', {}],
    ['empty lists', { paused_crons: [], unrunnable_crons: [], disabled_hooks: [], disabled_mcp_servers: [], mcp_servers_left_on: [], bot_page_scripts_off: [] }],
    ['lists that are not lists or hold no name', { paused_crons: 'nightly', unrunnable_crons: null, disabled_hooks: [3, '', null], disabled_mcp_servers: { a: 1 } }],
  ])('adds no line for %s', async (_case, lists) => {
    for (const mode of ['merge', 'replace']) {
      await importWith({ mode, items: ['config (merged)'], home_paths_unmoved: 2, ...lists })
      // The one line this import shows without the lists, and nothing beside it.
      expect(warningLines()).toEqual([
        "Saved project folders this computer doesn't have: 2. Set the project again if a chat opens in the wrong folder.",
      ])
      cleanup()
    }
  })

  it('names one item alone, and the first six of many with the rest counted', async () => {
    await importWith({
      mode: 'replace',
      items: ['full replace'],
      disabled_hooks: ['only'],
      // A repeated name is named once and still counted; anything that is not a name is dropped.
      disabled_mcp_servers: ['a', 'b', 'a', 7, 'c', 'd', 'e', 'f', 'g', 'h'],
    })

    expect(warningLines()).toEqual([
      'Hooks imported disabled because they run a shell command: only. Check each one, then enable it on the Hooks page.',
      'MCP servers imported disabled because they can run a command or connect to a URL: a, b, c, d, e, f, and 3 more. Review each server on the MCP Servers page.',
    ])
  })

  it('shows a name with markup or placeholder characters as plain text', async () => {
    const hostile = '<img src=x onerror=alert(1)> {{link}} {{names}} $t(app.n_more)'
    await importWith({ mode: 'replace', items: ['full replace'], disabled_hooks: [hostile, '<unnamed>'] })

    const [line] = screen.getAllByTestId('portability-import-warning')
    expect(line.textContent).toBe(
      `Hooks imported disabled because they run a shell command: ${hostile} and <unnamed>. Check each one, then enable it on the Hooks page.`,
    )
    expect(line.querySelector('img')).toBeNull()
    // The name's own "{{link}}" stays text: the one link is the page's.
    expect([...line.querySelectorAll('a')].map(a => a.textContent)).toEqual(['Hooks'])
  })

  it('carries every line across the settings reload, in the order the restore prints them', async () => {
    localStorage.setItem('mc-ui-prefs-synced', '{}')
    const view = await importWith({
      mode: 'replace',
      items: ['full replace'],
      ui_prefs_restored: true,
      paused_crons: ['nightly', 'sync'],
      unrunnable_crons: ['nightly', 'sync'],
      disabled_hooks: ['nightly', 'sync'],
      disabled_mcp_servers: ['nightly', 'sync'],
    })

    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    const stored = JSON.parse(sessionStorage.getItem(IMPORT_RESULT_KEY) ?? 'null')
    expect(stored?.warnings.map((w: { page?: string }) => w.page ?? w)).toEqual(['schedule', UNRUNNABLE, 'hooks', 'mcp'])
    // A carried line whose page is not a known one is dropped, not linked.
    stored.warnings.push({ before: 'x ', after: '', page: 'https://example.com' })
    sessionStorage.setItem(IMPORT_RESULT_KEY, JSON.stringify(stored))

    // What the reloaded page shows: a fresh mount, with no import run on it.
    view.unmount()
    vi.unstubAllGlobals()
    mount()
    expect(warningLines()).toEqual([PAUSED, UNRUNNABLE, HOOKS, SERVERS])
    expect([...document.querySelectorAll('[data-testid="portability-import-warning"] a')].map(a => a.getAttribute('href')))
      .toEqual(['/schedule', '/hooks', '/capabilities?tab=mcp-servers'])
    expect(sessionStorage.getItem(IMPORT_RESULT_KEY)).toBeNull()
  })
})
