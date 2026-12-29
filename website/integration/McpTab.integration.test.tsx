import { describe, it, expect, beforeEach } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { renderWithProviders } from './helpers'
import { server } from './mocks/server'
import McpTab from '../src/pages/overview/McpTab'
import {
  chatSwitch, chooseToolRule, findRow, groupOf, listedServers, openDetails, openRowMenu, reasonOf, rowOf, stagedBar, statusIn,
} from '../src/test/McpTabTestUtils'

/** One server as `GET /api/mcp` answers it. */
const installed = (name: string, over: Record<string, unknown> = {}) => ({
  name,
  status: 'ok',
  enabled: true,
  tools: ['ToolAlpha'],
  disabledTools: [],
  command: `node ${name}`,
  presence: { kirocrew: true, kiroGlobal: false, ccGlobal: false },
  ...over,
})

const serve = (...servers: object[]) => server.use(http.get('/api/mcp', () => HttpResponse.json(servers)))

/** Answers Apply and keeps the body each press sent. */
function recordApply(answer: object = { ok: true, applied: 1, results: [] }) {
  const sent: { changes: Record<string, unknown>[] }[] = []
  server.use(http.post('/api/mcp/apply', async ({ request }) => {
    sent.push(await request.json() as { changes: Record<string, unknown>[] })
    return HttpResponse.json(answer)
  }))
  return sent
}

const pressApply = async (user: ReturnType<typeof userEvent.setup>) =>
  user.click(within(await screen.findByTestId('mcp-staged-bar')).getByRole('button', { name: /^Apply/ }))

describe('McpTab over the real API client', () => {
  beforeEach(() => {
    server.use(http.get('/api/mcp/probe', () => HttpResponse.json([])))
  })

  it('lists every server the gateway answers with', async () => {
    renderWithProviders(<McpTab />)
    await findRow('builder-mcp')
    expect(listedServers()).toContain('ai-community-slack-mcp')
  })

  it('gives each server one status word and its group', async () => {
    serve(
      installed('works'),
      installed('broken', { status: 'error', error: 'Connection failed', tools: [] }),
      installed('sleeping', { enabled: false, presence: { kirocrew: false, kiroGlobal: false, ccGlobal: false } }),
    )
    renderWithProviders(<McpTab />)
    expect(statusIn(await findRow('works'))).toHaveTextContent('Connected')
    expect(statusIn(rowOf('broken'))).toHaveTextContent("Can't start")
    expect(statusIn(rowOf('sleeping'))).toHaveTextContent('Off')
    expect([groupOf('works'), groupOf('broken'), groupOf('sleeping')]).toEqual(['ready', 'attention', 'off'])
  })

  it('keeps the server\'s own error text in its details', async () => {
    serve(installed('broken', { status: 'error', error: 'Failed to connect', tools: [] }))
    renderWithProviders(<McpTab />)
    await findRow('broken')
    expect(reasonOf('broken')).not.toBe('')
    expect(await openDetails('broken')).toHaveTextContent('Failed to connect')
  })

  it('shows a server\'s tools in its details', async () => {
    serve(installed('tools-server', { tools: ['ToolAlpha', 'ToolBeta', 'ToolGamma'] }))
    renderWithProviders(<McpTab />)
    const details = await openDetails('tools-server')
    for (const tool of ['ToolAlpha', 'ToolBeta', 'ToolGamma']) expect(within(details).getByText(tool)).toBeInTheDocument()
  })

  it('stages a tool switched off and sends it with Apply', async () => {
    const user = userEvent.setup()
    serve(installed('toggle-server'))
    const sent = recordApply()
    renderWithProviders(<McpTab />)
    await openDetails('toggle-server')
    chooseToolRule('ToolAlpha', 'off')
    expect(sent).toEqual([])
    await pressApply(user)
    await waitFor(() => expect(sent).toHaveLength(1))
    expect(sent[0].changes).toEqual([expect.objectContaining({ name: 'toggle-server', toolOverrides: { ToolAlpha: false } })])
    await waitFor(() => expect(stagedBar()).toBeNull())
  })

  it('stages the row switch and sends it with Apply', async () => {
    const user = userEvent.setup()
    serve(installed('switch-server'))
    const sent = recordApply()
    renderWithProviders(<McpTab />)
    await findRow('switch-server')
    await user.click(chatSwitch('switch-server'))
    expect(sent).toEqual([])
    await pressApply(user)
    await waitFor(() => expect(sent).toHaveLength(1))
    expect(sent[0].changes).toEqual([expect.objectContaining({ name: 'switch-server', kirocrew: false })])
  })

  it('says a saved change did not reach the agent spec', async () => {
    const user = userEvent.setup()
    serve(installed('toggle-server'))
    recordApply({ ok: true, applied: 1, results: [], rebuild: { ok: false, error: 'not rewritten' } })
    renderWithProviders(<McpTab />)
    await findRow('toggle-server')
    await user.click(chatSwitch('toggle-server'))
    await pressApply(user)
    expect(within(await screen.findByTestId('agent-spec-not-rewritten')).getByRole('button')).toBeInTheDocument()

    // Once a new change is staged, the hand-off would unmount the page and drop it.
    await user.click(chatSwitch('toggle-server'))
    await screen.findByTestId('mcp-staged-bar')
    expect(within(screen.getByTestId('agent-spec-not-rewritten')).queryByRole('button')).not.toBeInTheDocument()
  })

  it('removes a server at once, after asking', async () => {
    const user = userEvent.setup()
    serve(installed('old-server'), installed('kept-server'))
    const sent = recordApply()
    renderWithProviders(<McpTab />)
    await user.click(within(await openRowMenu('old-server')).getByRole('menuitem', { name: 'Remove' }))
    expect(sent).toEqual([])
    await user.click(within(await screen.findByRole('dialog', { name: /Remove old-server/ })).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(sent).toHaveLength(1))
    expect(sent[0].changes).toEqual([expect.objectContaining({ name: 'old-server', uninstall: true })])
  })

  it('filters the list by what is typed', async () => {
    const user = userEvent.setup()
    renderWithProviders(<McpTab />)
    await findRow('builder-mcp')
    await user.type(screen.getByRole('textbox', { name: /Filter servers/ }), 'builder')
    await waitFor(() => expect(listedServers()).toEqual(['builder-mcp']))
  })
})
