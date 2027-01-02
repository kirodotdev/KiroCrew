/**
 * Fixtures and queries shared by AgentBackendTab.test.tsx and
 * AgentBackendTab.detailCard.test.tsx: builders for the schema map, a probe row and
 * its card payload, the render helper, and queries for the setup rows, the default
 * menu and the open detail.
 */
import { expect } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AgentBackendTab } from '../pages/developer/AgentBackendTab'

/** A schema map advertising exactly `values` for the backend field. */
export function schemaWith(values: string[] | undefined) {
  if (!values) return undefined
  return new Map([['agent.acp_backend', { path: 'agent.acp_backend', type: 'enum', enum: values }]])
}

/** A card payload shaped like the server's, defaulted to the dull answer. */
export function card(
  over: Partial<{
    capabilities: {
      id: string
      available: boolean
      measured?: boolean
      unmeasured_reason?: string
    }[]
    details: { id: string; available: boolean; measured?: boolean }[]
    security_notes: string[]
    operator_notes: string[]
    tool_approval: string
    offered_by_build: boolean
    mcp: {
      per_tool_deny: string
      costs_whole_server?: boolean
      ineffective: string[]
    }
  }> = {},
) {
  return {
    capabilities: [
      { id: 'crew_tools', available: true },
      { id: 'mid_turn_steer', available: false },
    ],
    security_notes: [],
    operator_notes: [],
    tool_approval: 'agent_spec',
    offered_by_build: true,
    ...over,
  }
}

/**
 * One `GET /api/acp-backends` row, defaulted to the uninteresting answer
 * (selectable and installed) so each test states only the field it is about.
 */
export function probeRow(
  id: string,
  over: Partial<{
    selectable: boolean
    installed: string
    missing_components: string[]
    install_command: string
    install_instructions: string
    found_version: string
    required_version: string
    present_components: string[]
    restart_required: boolean
    auth: { sign_in_remedy: string; signs_in_separately: boolean; sign_in_steps?: string[] }
    capabilities: {
      id: string
      available: boolean
      measured?: boolean
      unmeasured_reason?: string
    }[]
    security_notes: string[]
    operator_notes: string[]
    tool_approval: string
    offered_by_build: boolean
    mcp: {
      per_tool_deny: string
      costs_whole_server?: boolean
      ineffective: string[]
    }
  }> = {},
) {
  return {
    id,
    policy_id: id || 'kiro',
    selectable: true,
    installed: 'installed',
    missing_components: [],
    install_command: '',
    restart_required: false,
    // No `auth` by default: an older gateway sends none, so the uninteresting row
    // is the one that carries no auth object at all.
    ...over,
  }
}

export function wrapWithClient() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <AgentBackendTab />
    </QueryClientProvider>,
  )
  return { qc }
}

export function wrap() {
  wrapWithClient()
}

/** Every row of "Set up harnesses", in list order. */
export const setupRows = () =>
  [...document.querySelectorAll<HTMLButtonElement>('[data-testid^="harness-setup-"] > button[aria-expanded]')]
/** A harness's row, or null. Its accessible name is the harness name alone. */
export const queryRow = (name: string) => setupRows().find(b => b.getAttribute('aria-label') === name) ?? null
export const row = (name: string) => {
  const found = queryRow(name)
  if (!found) throw new Error(`no setup row named ${name}`)
  return found
}
/** Open a harness's detail without choosing it. */
export const highlight = (name: string) => {
  if (row(name).getAttribute('aria-expanded') !== 'true') fireEvent.click(row(name))
}

const defaultTrigger = () => within(screen.getByTestId('default-harness')).getByRole('button')
/** Open the Default harness menu by keyboard. */
export const openDefaultMenu = () => fireEvent.keyDown(defaultTrigger(), { key: 'Enter' })
const defaultOption = (name: string) =>
  screen.queryAllByRole('menuitemradio').find(o => o.textContent?.startsWith(name))
/**
 * Wait until the Default harness menu lists *name*, or no longer does. The menu opens
 * once: opening it inside the wait would change the page and start the wait again.
 */
export const expectOffered = async (name: string, offered: boolean) => {
  openDefaultMenu()
  await waitFor(() => expect(!!defaultOption(name)).toBe(offered))
  fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' })
}
/** Pick *name* as the default, accepting the tool-use confirmation when it shows. */
export const pickDefault = async (name: string) => {
  openDefaultMenu()
  fireEvent.click(defaultOption(name) as HTMLElement)
  if (name === 'Claude Code') fireEvent.click(await screen.findByRole('button', { name: 'Accept' }))
}
/** The one open detail: the panel under its row. No row is open at first, so this opens the default's. */
export const detail = () => {
  if (!screen.queryByTestId('agent-harness-detail'))
    fireEvent.click(setupRows().find(b => b.getAttribute('aria-current')) as HTMLElement)
  return screen.getByTestId('agent-harness-detail')
}
/**
 * Queries scoped to the open detail.
 *
 * Load-bearing, not tidiness. Each harness's status sentence is in the DOM TWICE by
 * design -- once as the row's `aria-describedby` text, so a reader arrowing down the
 * list is told each state, and once visibly in the detail. An unscoped `getByText`
 * cannot choose between them, and the assertion worth making is the scoped one: that
 * the DETAIL says it, rather than that the document contains it somewhere.
 */
export const panel = () => within(detail())

/** Wait for the list, then open the default harness's row: every row starts closed. */
export const openDefaultRow = async () => {
  await waitFor(() => expect(setupRows().some(b => b.getAttribute('aria-current'))).toBe(true))
  detail()
}
