/**
 * The App page in every state of the owner's approval for the App's own Bots.
 *
 * Reads `test/fixtures/app_own_bots_states.json`, the App rows that
 * `test/test_app_own_bots_states.py` pins on the gateway's side, and crosses each with a
 * roster of the App's Bots that could or could not be read and with a last press that
 * failed. For each cell: which tools the page lists where, which button works, and
 * exactly what it sends.
 */
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const getApp = vi.fn()
const enableApp = vi.fn()

vi.mock('../api/client', () => ({
  api: {
    getApp: (...a: unknown[]) => getApp(...a),
    enableApp: (...a: unknown[]) => enableApp(...a),
    listApps: async () => [],
    listRegistry: async () => ({ apps: [], serverPlatform: { os: 'linux', arch: 'arm64' } }),
    system: async () => ({ hostname: '' }),
    getAppBotGrants: async () => ({ declared: [], grants: [] }),
    members: async () => [],
    getAppBrowserSites: async () => ({ sites: [], active: [] }),
    kirocrewConfig: async () => ({}),
    patchConfig: vi.fn(),
  },
}))
vi.mock('../hooks/useTheme', () => ({ useTheme: () => ({ theme: 'light' }) }))
vi.mock('../components/AppIcon', () => ({ default: () => <div data-testid="app-icon" /> }))

import { ApiError } from '../api/apiError'
import AppDetailPage from '../pages/AppDetailPage'
import { stubAppConfirm } from './appConfirmStub'

interface Row { approved: string[]; staged: string[]; unknown?: boolean }
interface Case { read: string; bots_part: string; new_tool: string; row: Row }
const table = JSON.parse(readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), '../../../test/fixtures/app_own_bots_states.json'), 'utf8')) as { declared: string[]; declared_after_update: string[]; cases: Case[] }

const NAME = 'ledger-lens'
const BOTS = 'turns.unattended.bots:'
const ALLOW = 'Let its Bots skip asking'
const HOW = 'To make its Bots ask again, press “Disable” under the app’s name on this page. That turns the whole App off.'
const UNREAD_ASKS = 'Until your approvals can be read, its Bots cannot use them to skip asking.'
const APPROVE_ALL = 'Approve new permissions'
const forBots = (entries: string[]) => entries.filter(e => e.startsWith(BOTS))
const tools = (entries: string[]) => entries.map(e => e.slice(e.indexOf(':') + 1))
const codes = (el: HTMLElement | null) => el ? [...el.querySelectorAll('code')].map(c => c.textContent) : []

const cells = table.cases.flatMap(c => ['readable', 'unreadable'].flatMap(roster => [false, true].map(failed => ({ ...c, roster, failed }))))

async function open({ row, roster, new_tool, api = [] }: { row: Row; roster: string; new_tool: string; api?: string[] }) {
  const named = forBots([...row.approved, ...row.staged]).length > 0
  getApp.mockImplementation(async () => ({
    name: NAME, displayName: 'Ledger Lens', version: '1.0.0', enabled: true, origin: 'registry', resources: 'gateway', lifecycle: 'gateway', installedAt: '2026-07-01T00:00:00Z',
    manifest: { displayName: 'Ledger Lens', description: 'd', author: 'a', permissions: { api, events: [], members: true, crewApi: new_tool === 'none' ? table.declared : table.declared_after_update } },
    approvedGrants: { api: [], events: [] },
    crewApiGrant: { ...row, ...(named ? { ownBots: roster === 'readable' ? ['Scout'] : null } : {}) },
  }))
  const view = render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[`/apps/detail/${NAME}`]}>
        <Routes><Route path="/apps/detail/:name" element={<AppDetailPage />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
  await screen.findByTestId('app-icon')
  return view
}

/** The page's parts, read again after each press. */
function page() {
  const card = screen.queryByTestId('app-unattended-tools')
  const banner = screen.queryByTestId('staged-crew-api')
  return {
    card,
    banner,
    approve: screen.queryAllByRole('button', { name: new RegExp(`^(${ALLOW}|${APPROVE_ALL})$`) }).find(b => !card?.contains(b)) ?? null,
    group: (name: string) => codes(card && within(card).queryByRole('region', { name })),
  }
}

describe("every state of the approval for an App's own Bots", () => {
  beforeEach(() => {
    vi.resetAllMocks()
    enableApp.mockResolvedValue({ ok: true })
  })

  it.each(cells)('$read, Bots\' part $bots_part, new tool $new_tool, roster $roster, last press failed: $failed', async cell => {
    const { row, roster, failed } = cell
    const ask = stubAppConfirm(true)
    await open(cell)
    const rosterRead = roster === 'readable'

    const check = () => {
      const p = page()
      // Listed: exactly what the row says, each under its own heading.
      expect(p.group('Runs without asking in the chats it starts')).toEqual(tools(row.approved.filter(e => e.startsWith('turns.unattended:'))))
      expect(p.group('Runs without asking in work it gives its own Bots')).toEqual(tools(forBots(row.approved)))
      // The banner says each waiting tool in words and leaves its id to the card.
      expect(p.banner ? within(p.banner).queryAllByRole('listitem').length : 0).toBe(row.staged.length)
      expect(codes(p.banner)).toEqual([])
      // The card has no button: it says how to make the Bots ask again beside their tools.
      expect(p.card ? within(p.card).queryAllByRole('button').filter(b => b.textContent !== 'Ask the agent').length : 0).toBe(0)
      expect(!!p.card && within(p.card).queryAllByText(HOW).length === 1).toBe(forBots(row.approved).length > 0)
      // With no list, a line says what the Bots do meanwhile.
      expect(!!p.card && within(p.card).queryAllByText(UNREAD_ASKS).length === 1).toBe(!!row.unknown)
      // Approving needs an answer to every read.
      expect(!!p.approve).toBe(row.staged.length > 0)
      if (p.approve) expect((p.approve as HTMLButtonElement).disabled).toBe(!rosterRead)
      // Each failed read is an error with a way to ask the agent.
      const alerts = screen.queryAllByRole('alert')
      const says = (text: RegExp) => alerts.filter(a => text.test(a.textContent ?? '')).length > 0
      expect(says(/Could not read what you approved for Ledger Lens/)).toBe(!!row.unknown)
      const named = forBots([...row.approved, ...row.staged]).length > 0
      expect(says(/Could not read which Bots|once the list of its Bots can be read/)).toBe(!rosterRead && named)
      for (const alert of alerts) expect(within(alert).getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()
      return p
    }

    let p = check()
    if (failed && p.approve && rosterRead) {
      // A press the gateway refuses changes nothing the page lists or offers.
      enableApp.mockRejectedValueOnce(new ApiError(500, 'the change was not saved; try again', JSON.stringify({ code: 'agent_tools_not_saved' })))
      await act(async () => { fireEvent.click(p.approve!) })
      await waitFor(() => expect(page().approve).toBeEnabled())
      p = check()
      enableApp.mockReset().mockResolvedValue({ ok: true })
      ask.mockClear()
    }

    // The working button sends what the page listed, and only that.
    if (p.approve) {
      await act(async () => { fireEvent.click(p.approve!) })
      if (rosterRead) await waitFor(() => expect(enableApp).toHaveBeenCalledTimes(1))
      expect(enableApp.mock.calls.map(c => (c[2] as { crewApi: string[] }).crewApi)).toEqual(rosterRead ? [row.staged] : [])
    }
  })

  it.each(table.cases.filter(c => c.row.unknown))('$read, Bots\' part $bots_part, new tool $new_tool: another permission that waits cannot be approved either', async cell => {
    await open({ ...cell, roster: 'readable', api: ['/api/sessions'] })
    const { approve } = page()
    expect(approve).toBeDisabled()
    expect(approve).toHaveAccessibleDescription(/Could not read what you approved for Ledger Lens/)
    await act(async () => { fireEvent.click(approve!) })
    expect(enableApp).not.toHaveBeenCalled()
  })
})
