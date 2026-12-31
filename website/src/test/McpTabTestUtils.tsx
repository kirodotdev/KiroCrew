/**
 * Queries and gestures shared by the McpTab.*.test.tsx suites. The page is a list
 * of servers in three groups, with the open server's details beside it, so every
 * suite needs the same four steps: find a row, open its details, press a switch or
 * a tool rule, and read what is staged. The api module is mocked per test file.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { expect } from 'vitest'
import McpTab from '../pages/overview/McpTab'
import { waitForMenuFocusRestore } from './focusRestore'

/** The mocked list resolves, react-query settles, and the rows render. */
const ROW_WAIT = { timeout: 5000 }

/** The page in a router, because its rows link to the chat and to Connections. */
export function renderMcpTab({ entry = '/', staleTime, qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime } } }), beside, onSaved }: {
  /** The address the page opens at, for a link that names a server. */
  entry?: string
  staleTime?: number
  qc?: QueryClient
  /** Rendered in the same router, next to the page. */
  beside?: ReactNode
  /** Told of every change that is saved. */
  onSaved?: () => void
} = {}) {
  return Object.assign(render(
    <MemoryRouter initialEntries={[entry]}>
      <QueryClientProvider client={qc}><McpTab onSaved={onSaved} />{beside}</QueryClientProvider>
    </MemoryRouter>,
  ), { qc })
}

/** The names of the listed servers, in the order the page shows them. */
export const listedServers = () => screen.queryAllByTestId('mcp-server-row').map(row => row.dataset.server)

export const queryRow = (name: string): HTMLElement | null =>
  screen.queryAllByTestId('mcp-server-row').find(row => row.dataset.server === name) ?? null

export function rowOf(name: string): HTMLElement {
  const row = queryRow(name)
  if (!row) throw new Error(`no row for ${name}; listed: ${listedServers().join(', ') || 'none'}`)
  return row
}

export const findRow = (name: string): Promise<HTMLElement> => waitFor(() => rowOf(name), ROW_WAIT)

/** The one status word inside a row, or inside the details header. */
export const statusIn = (el: HTMLElement): HTMLElement => within(el).getByTestId('mcp-status')

/** The list group a server sits in: 'attention', 'ready' or 'off'. */
export const groupOf = (name: string) => rowOf(name).closest<HTMLElement>('[data-group]')?.dataset.group

/** The one line under a server's name, '' when the row has none. */
export const reasonOf = (name: string) => within(rowOf(name)).queryByTestId('mcp-row-reason')?.textContent ?? ''

/** The row's own switch: whether chats in Kiro Crew get the server. */
export const chatSwitch = (name: string) => within(rowOf(name)).getByRole('switch', { name: `Use ${name} in chats` })

/** Opens a server's details from its row (a no-op when they are open) and returns them. */
export async function openDetails(name: string): Promise<HTMLElement> {
  const opener = within(await findRow(name)).getByRole('button', { name: `Details of ${name}` })
  if (opener.getAttribute('aria-expanded') !== 'true') fireEvent.click(opener)
  return screen.findByRole('complementary', { name: `Details of ${name}` })
}

/** Closes the open details, which brings the toolbar and the full rows back. */
export async function closeDetails() {
  fireEvent.click(within(screen.getByRole('complementary')).getByRole('button', { name: 'Close' }))
  await waitFor(() => expect(screen.queryByRole('complementary')).toBeNull())
}

/** One "On in" switch of the open details: 'kirocrew', 'kiroGlobal' or a provider scope. */
export function scopeSwitch(scope: string): HTMLElement {
  const slot = screen.getByTestId('mcp-server-detail').querySelector<HTMLElement>(`[data-scope="${scope}"]`)
  if (!slot) throw new Error(`the open details have no "${scope}" switch`)
  return within(slot).getByRole('switch')
}

/** Opens a server's details and presses one of its "On in" switches. */
export async function pressScope(name: string, scope: string) {
  await openDetails(name)
  fireEvent.click(scopeSwitch(scope))
}

/** The rule select of one tool in the open details. */
export const toolRule = (tool: string) => screen.getByRole('combobox', { name: `Rule for ${tool}` })

export function chooseToolRule(tool: string, rule: 'always' | 'ask' | 'off') {
  fireEvent.change(toolRule(tool), { target: { value: rule } })
}

/** Opens a row's own menu. Radix opens it on a primary-button pointerdown. */
export async function openRowMenu(name: string): Promise<HTMLElement> {
  const trigger = within(await findRow(name)).getByRole('button', { name: `More for ${name}` })
  act(() => { fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false, pointerType: 'mouse' }) })
  return screen.findByRole('menu')
}

/** Closes the open menu, which hides the rest of the page from role queries. */
export async function closeMenu() {
  act(() => { fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' }) })
  await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())
  await waitForMenuFocusRestore()
}

/** The bar that says how many servers have changes waiting for Apply, or null. */
export const stagedBar = () => screen.queryByTestId('mcp-staged-bar')

export const applyButton = () => screen.getByRole('button', { name: /^Apply/ })
