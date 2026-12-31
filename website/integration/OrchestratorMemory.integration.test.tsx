import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import { renderWithProviders } from './helpers'
import { server } from './mocks/server'
import { AgentBackendTab } from '../src/pages/developer/AgentBackendTab'

vi.mock('../src/pages/developer/KiroSignInCard', () => ({ KiroSignInCard: () => null }))

let agent: { acp_backend: string; orchestrator_memory?: boolean }
let writes: unknown[]

beforeEach(() => {
  agent = { acp_backend: 'kas' }
  writes = []
  server.use(
    http.get('/api/config/kirocrew', () => HttpResponse.json({ agent })),
    http.get('/api/config/schema', () => HttpResponse.json({ entries: [
      { path: 'agent.acp_backend', type: 'enum', enumValues: ['kas', 'kiro', 'claude'] },
      { path: 'agent.orchestrator_memory', type: 'boolean', defaultValue: false },
    ] })),
    http.get('/api/acp-backends', () => HttpResponse.json({ backends: [] })),
    http.patch('/api/config/kirocrew', async ({ request }) => {
      const body = await request.json() as { path: string; value: boolean }
      writes.push(body)
      if (body.path !== 'agent.orchestrator_memory') return new HttpResponse(null, { status: 400 })
      agent = { ...agent, orchestrator_memory: body.value }
      return HttpResponse.json({ ok: true })
    }),
  )
})

const toggle = () => screen.getByRole('switch', { name: 'Kiro Memory' })
const open = (route = '/settings/agent') => renderWithProviders(<AgentBackendTab />, { route })

async function ready() {
  await screen.findByRole('switch', { name: 'Kiro Memory' })
  await waitFor(() => expect(toggle()).toBeEnabled())
}

/** Every setup row starts closed. A deep link opens this one by itself. */
async function openRow() {
  fireEvent.click(await screen.findByRole('button', { name: 'Kiro Agent', expanded: false }))
  await ready()
}

describe('Kiro Memory setting', () => {
  it('labels the preview and explains read-only memory without opting in when the info tip opens', async () => {
    const user = userEvent.setup()
    open()
    await openRow()
    const row = toggle().closest('[data-setting-key]') as HTMLElement
    const label = within(row).getByText('Kiro Memory')
    const badge = within(row).getByText('Preview')
    const info = within(row).getByRole('button')
    expect(badge).toBeVisible()
    expect(label.parentElement).toContainElement(badge)
    expect(label.parentElement).toContainElement(info)
    expect(label.compareDocumentPosition(badge) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(badge.compareDocumentPosition(info) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(toggle()).toHaveAccessibleName('Kiro Memory')
    // The explanation lives in the info tip only; the row carries no line under it.
    expect(within(row).queryByText(/Use existing Kiro memories/)).toBeNull()

    await user.click(info)
    const tip = await screen.findByRole('tooltip')
    expect(tip).toHaveTextContent('Personal chats can read memories saved by other Kiro clients, read-only.')
    expect(tip).toHaveTextContent('Off, Kiro Agent chats here read none of them')
    expect(tip).toHaveTextContent('Applies from the next new chat.')
    expect(toggle()).toHaveAttribute('aria-checked', 'false')
    expect(writes).toEqual([])
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(toggle()).toHaveAttribute('aria-checked', 'false')
  })

  it('defaults off, saves both values, and reads the saved value after reopening', async () => {
    const user = userEvent.setup()
    const view = open()
    await openRow()
    expect(toggle()).toHaveAttribute('aria-checked', 'false')
    await user.click(toggle())
    await waitFor(() => expect(toggle()).toHaveAttribute('aria-checked', 'true'))
    expect(writes).toEqual([{ path: 'agent.orchestrator_memory', value: true }])
    expect(agent.acp_backend).toBe('kas')

    view.unmount()
    open()
    await openRow()
    expect(toggle()).toHaveAttribute('aria-checked', 'true')
    await user.click(toggle())
    await waitFor(() => expect(toggle()).toHaveAttribute('aria-checked', 'false'))
    expect(writes).toEqual([
      { path: 'agent.orchestrator_memory', value: true },
      { path: 'agent.orchestrator_memory', value: false },
    ])
  })

  it('keeps the saved value and offers a retry after a rejected save', async () => {
    const user = userEvent.setup()
    server.use(http.patch('/api/config/kirocrew', () => HttpResponse.json({ error: 'refused' }, { status: 403 }), { once: true }))
    open()
    await openRow()
    await user.click(toggle())
    expect(await screen.findByText('Could not save the Kiro Memory setting. Try again.')).toBeInTheDocument()
    expect(toggle()).toHaveAttribute('aria-checked', 'false')
    await user.click(toggle())
    await waitFor(() => expect(toggle()).toHaveAttribute('aria-checked', 'true'))
    expect(screen.queryByText('Could not save the Kiro Memory setting. Try again.')).toBeNull()
  })

  it('shows only in KAS detail and opens it from the setting deep link without switching harness', async () => {
    agent = { acp_backend: 'claude', orchestrator_memory: true }
    const user = userEvent.setup()
    open('/settings/agent?highlight=key%3Aagent.orchestrator_memory')
    await ready()
    expect(screen.getByRole('button', { name: 'Kiro Agent', expanded: true })).toBeInTheDocument()
    expect(toggle()).toHaveAttribute('aria-checked', 'true')
    await user.click(screen.getByRole('button', { name: 'Claude Code' }))
    expect(screen.queryByRole('switch', { name: 'Kiro Memory' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Kiro CLI' })).toBeNull()
    expect(writes).toEqual([])
    expect(agent.acp_backend).toBe('claude')
  })

  it.each(['agent.kiro-memory', 'agent.orchestrator-memory'])('opens KAS detail from the %s highlight id', async id => {
    agent = { acp_backend: 'claude' }
    open(`/settings/agent?highlight=${id}`)
    await ready()
    expect(screen.getByRole('button', { name: 'Kiro Agent', expanded: true })).toBeInTheDocument()
    expect(writes).toEqual([])
  })
})
