/**
 * On a phone the Hooks page is a stacked list, not a table: nothing scrolls sideways,
 * every column is a line, and every row action is in one menu per hook. On a wider
 * screen the table stays.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { i18nT } from '../i18n/t'

let phone = true
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => phone }))

const deleteHook = vi.fn(async () => ({}))
const testHook = vi.fn(async () => ({ result: { exit_code: 0, duration_ms: 1 } }))
const LONG = 'python3 -c "import json, sys; call = json.load(sys.stdin); print(call)" --with-a-very-long-flag-name-that-has-no-spaces-at-all'
const hooksResponse = {
  hooks: [
    { id: 'h1', name: 'Guard the app repo', event: 'PreToolUse', matcher: 'execute_bash', matcher_mode: 'glob', command: LONG, skills: [], timeout: 30, enabled: true, last_run: 1_700_000_000, last_status: 'ok', last_error: '', run_count: 3 },
    { id: 'h2', name: 'Log every prompt', event: 'UserPromptSubmit', matcher: '', matcher_mode: 'glob', command: 'true', skills: [], timeout: 30, enabled: false, last_run: 0, last_status: '', last_error: '', run_count: 0 },
    { id: 'h3', name: 'Ping on done', event: 'SessionLaneChanged', matcher: '*added:done;*', matcher_mode: 'glob', command: 'true', skills: [], timeout: 30, enabled: true, last_run: 0, last_status: '', last_error: '', run_count: 0 },
    { id: 'h4', name: 'Release guard', event: 'PreToolUse', matcher: '', matcher_mode: 'glob', command: 'true', skills: [], timeout: 30, enabled: true, last_run: 1_700_000_000, last_status: 'error', last_error: 'exited with code 2', run_count: 1 },
  ],
}

vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop: string) => {
      if (prop === 'hooks') return vi.fn(async () => hooksResponse)
      if (prop === 'deleteHook') return deleteHook
      if (prop === 'testHook') return testHook
      return vi.fn().mockResolvedValue({})
    },
  }),
}))

vi.mock('../providers', () => ({
  useProvider: () => ({ id: 'acp', capabilities: { hooks: false }, labels: { hooksSection: 'Provider hooks' }, fetchProviderHooks: () => Promise.resolve({}) }),
}))

import HooksPage from '../pages/HooksPage'

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(<QueryClientProvider client={qc}><MemoryRouter><HooksPage /></MemoryRouter></QueryClientProvider>)
}

const item = (name: string) => screen.getByText(name).closest('[data-testid="hooks-phone-item"]') as HTMLElement

beforeEach(() => { phone = true; deleteHook.mockClear(); testHook.mockClear(); localStorage.clear() })

describe('hooks page on a phone', () => {
  it('is a compact list with no table: the facts share one line and empty ones are left out', async () => {
    renderPage()
    await screen.findByText('Guard the app repo')
    expect(document.querySelector('table')).toBeNull()
    const meta = (name: string) => within(item(name)).getByTestId('hooks-phone-meta').textContent
    expect(meta('Guard the app repo')).toContain('execute_bash')
    expect(meta('Guard the app repo')).toContain(`${i18nT('pages.hooksPage.runs')} 3`)
    // No matcher and no last run: nothing stands in for them.
    expect(meta('Log every prompt')).toBe(`${i18nT('pages.hooksPage.runs')} 0`)
    expect(within(item('Guard the app repo')).getByRole('button', { name: i18nT('pages.hooksPage.disable_hook') })).toBeTruthy()
    // The four counters are one row.
    expect(screen.getByTestId('hooks-phone-stats').querySelectorAll('dt')).toHaveLength(4)
  })

  it('puts the lane gloss on the meta line, and the error chip is the one button that opens the error', async () => {
    renderPage()
    await screen.findByText('Ping on done')
    const lane = item('Ping on done')
    expect(within(lane).queryByTestId('lane-pill-gloss')).toBeNull()
    expect(within(lane).getByTestId('hooks-phone-meta').textContent).toContain(i18nT('pages.hooksPage.matcher_lane_pill_gloss'))
    const guard = item('Release guard')
    const chips = within(guard).getByTestId('hooks-phone-chips')
    const open = within(chips).getByRole('button', { name: i18nT('pages.hooksPage.show_last_error', { name: 'Release guard' }) })
    expect(open.textContent).toBe(i18nT('pages.hooksPage.error'))
    expect(within(chips).getAllByRole('button')).toHaveLength(1)
    fireEvent.click(open)
    expect(open.getAttribute('aria-expanded')).toBe('true')
    expect(await within(guard).findByText(/exited with code 2/)).toBeTruthy()
  })

  it('shows a long command in two lines that open on a tap, with the whole text kept', async () => {
    renderPage()
    await screen.findByText('Guard the app repo')
    const cmd = within(item('Guard the app repo')).getByTestId('hooks-phone-command')
    expect(cmd.textContent).toBe(LONG)
    expect(cmd.getAttribute('aria-expanded')).toBe('false')
    expect(cmd.className).toContain('line-clamp-2')
    fireEvent.click(cmd)
    expect(cmd.getAttribute('aria-expanded')).toBe('true')
    expect(cmd.className).not.toContain('line-clamp-2')
    // A short command is plain text, not a control.
    expect(within(item('Log every prompt')).getByTestId('hooks-phone-command').tagName).toBe('DIV')
  })

  it('puts Test, Edit and Delete in one menu per hook, and Delete still asks to confirm', async () => {
    renderPage()
    await screen.findByText('Guard the app repo')
    const guard = item('Guard the app repo')
    // The switch and the menu; the command is a button only because it is long.
    const buttons = within(guard).getAllByRole('button').filter(b => b.dataset.testid !== 'hooks-phone-command')
    expect(buttons.map(b => b.getAttribute('aria-label'))).toEqual([i18nT('pages.hooksPage.disable_hook'), i18nT('pages.hooksPage.more_actions')])
    const open = () => fireEvent.keyDown(within(item('Guard the app repo')).getByRole('button', { name: i18nT('pages.hooksPage.more_actions') }), { key: 'Enter' })
    open()
    const items = (await screen.findAllByRole('menuitem')).map(m => m.textContent)
    expect(items).toEqual([i18nT('pages.hooksPage.test'), i18nT('pages.hooksPage.edit'), i18nT('pages.hooksPage.delete')])
    fireEvent.click(screen.getByRole('menuitem', { name: i18nT('pages.hooksPage.delete') }))
    expect(deleteHook).not.toHaveBeenCalled()
    const confirm = await within(item('Guard the app repo')).findByRole('button', { name: i18nT('pages.hooksPage.confirm_delete_hook') })
    await waitFor(() => expect(document.activeElement).toBe(confirm))
    fireEvent.click(confirm)
    await waitFor(() => expect(deleteHook).toHaveBeenCalledWith('h1'))
  })

  it('runs Test from the menu', async () => {
    renderPage()
    await screen.findByText('Guard the app repo')
    fireEvent.keyDown(within(item('Guard the app repo')).getByRole('button', { name: i18nT('pages.hooksPage.more_actions') }), { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.test') }))
    await waitFor(() => expect(testHook).toHaveBeenCalledWith('h1'))
  })

  it('sorts with a picker and a reverse button', async () => {
    renderPage()
    await screen.findByText('Guard the app repo')
    const names = () => screen.getAllByTestId('hooks-phone-name').map(el => el.textContent)
    expect(names()).toEqual(['Guard the app repo', 'Log every prompt', 'Ping on done', 'Release guard'])
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.reverse_order') }))
    expect(names()).toEqual(['Release guard', 'Ping on done', 'Log every prompt', 'Guard the app repo'])
  })

  it('keeps the table on a wider screen', async () => {
    phone = false
    renderPage()
    await screen.findByText('Guard the app repo')
    expect(document.querySelector('table')).not.toBeNull()
    expect(screen.queryByTestId('hooks-phone-list')).toBeNull()
  })
})
