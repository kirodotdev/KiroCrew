// Fixtures that ConnectionsPage.coverage.test.tsx and
// ConnectionsPage.coverage.connect.test.tsx both read. The api mock they drive
// stays in each test file: its vi.mock factory reads that file's own vi.fn spies.
import { StrictMode } from 'react'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import type { ChatMessage, McpServer, RootState } from '../types'
import ConnectionsPage from '../pages/connections/ConnectionsPage'
import { GOOGLE_ENTRY_SLUG, isGoogleSlug } from '../pages/connections/connectionsLinks'
import { createTestStore, renderWithProviders } from './helpers'

const entrySlugOf = (slug: string) => isGoogleSlug(slug) ? GOOGLE_ENTRY_SLUG : slug

export const NOTION_URL = 'https://mcp.notion.com/mcp'

export function server(over: Partial<McpServer> = {}): McpServer {
  return {
    name: 'notion',
    command: '',
    url: NOTION_URL,
    status: 'ok',
    source: 'mcp.json',
    enabled: true,
    ...over,
  }
}

/** A gateway `mcp_oauth` banner for `serverName`, exactly as chatSlice holds it. */
export function banner(serverName: string, meta: Record<string, unknown>, ts = '2026-03-04T10:00:00.000Z'): ChatMessage {
  return { role: 'mcp_oauth', content: '', cls: '', ts, meta: { server_name: serverName, ...meta } }
}

export interface ChatSeed {
  messages?: ChatMessage[]
  slotMessages?: Record<string, ChatMessage[]>
}

export function mount(
  { servicesEnabled = true, chat = {}, strict = false, route = '/' }: { servicesEnabled?: boolean; chat?: ChatSeed; strict?: boolean; route?: string } = {},
) {
  const store = createTestStore({
    chat: {
      messages: chat.messages ?? [],
      slotMessages: chat.slotMessages ?? {},
    } as unknown as RootState['chat'],
  })
  const tree = <ConnectionsPage servicesEnabled={servicesEnabled} />
  return renderWithProviders(strict ? <StrictMode>{tree}</StrictMode> : tree, { store, route })
}

/** The card a provider lives on, addressed the way the DOM exposes it: the six
 *  Google products share one. */
export function card(slug: string): HTMLElement {
  const el = document.getElementById(`connection-${entrySlugOf(slug)}`)
  if (!el) throw new Error(`no card rendered for ${slug}`)
  return el
}

/** The one button on a card that starts a sign-in, under any of its names. */
export const SIGN_IN = /^(Connect|Sign in to|Reconnect) |^Try again$/

/** Press the card's sign-in button once the list has loaded. */
export async function pressConnect(slug: string): Promise<void> {
  fireEvent.click(await waitFor(() => within(card(slug)).getByRole('button', { name: SIGN_IN })))
}

/** Open the panel of one connection from its card's Manage button. */
export async function openPanel(slug: string): Promise<HTMLElement> {
  const manage = await waitFor(() => within(card(slug)).getByRole('button', { name: /^Manage / }))
  if (manage.getAttribute('aria-expanded') !== 'true') fireEvent.click(manage)
  return panel()
}

export function panel(): HTMLElement {
  const el = document.getElementById('connections-panel')
  if (!el) throw new Error('no open panel')
  return el
}

/** Open a card's ⋯ menu and return it. */
export async function openMenu(slug: string): Promise<HTMLElement> {
  const trigger = await waitFor(() => within(card(slug)).getByRole('button', { name: /^More for / }))
  fireEvent.keyDown(trigger, { key: 'Enter' })
  return screen.findByRole('menu')
}

/** Sign in again from the menu, which offers it whatever the status word says. */
export async function reconnect(slug: string): Promise<void> {
  fireEvent.click(within(await openMenu(slug)).getByRole('menuitem', { name: 'Reconnect' }))
}

/** The open confirm (or setup) dialog, once it has read what it shows. */
export async function dialog(): Promise<HTMLElement> {
  await waitFor(() => expect(screen.getByRole('dialog').querySelector('[data-slot="skeleton"]')).toBeNull())
  return screen.getByRole('dialog')
}

/** Disconnect from the panel, answering its confirm. */
export async function disconnect(slug: string): Promise<void> {
  fireEvent.click(within(await openPanel(slug)).getByRole('button', { name: /^Disconnect/ }))
  fireEvent.click(within(await dialog()).getByRole('button', { name: 'Disconnect' }))
}

/** The paste field for the last page's address, opened the way a user does. */
export async function openRelay(slug: string): Promise<HTMLInputElement> {
  const ask = await waitFor(() => within(card(slug)).getByRole('button', { name: "Last page didn't load?" }))
  if (ask.getAttribute('aria-expanded') !== 'true') fireEvent.click(ask)
  return within(card(slug)).getByLabelText<HTMLInputElement>('Address of that page')
}

/** A promise whose settlement this test controls. */
export function deferred<T>(): { promise: Promise<T>; resolve: (v: T) => void } {
  let resolve!: (v: T) => void
  const promise = new Promise<T>(r => { resolve = r })
  return { promise, resolve }
}
