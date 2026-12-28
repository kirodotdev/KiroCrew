/**
 * The crew editor's webhook pane answers one crew-shaped question — "can an
 * outside system wake THIS crew, and with what credential" — from the global
 * token store. The load-bearing cases are the honesty rules:
 *
 *  - a fetch failure must not render as "nothing can wake this crew";
 *  - an UNBOUND token can name any crew per request, so its existence belongs
 *    in this pane's answer even though it is not in this crew's list;
 *  - the kill switch silences bound tokens too, so a live-looking list without
 *    that line would overstate what can actually call in.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor, renderHook } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import CrewWebhookSection from '../components/CrewWebhookSection'
import { useCrewEditorSections, type CrewEditorFacts } from '../components/crew/crewEditorSections'

const mockApi = vi.hoisted(() => ({ webhooks: vi.fn() }))
vi.mock('../api/client', () => ({ api: mockApi }))

function token(over: Record<string, unknown> = {}) {
  return {
    id: 'wht_' + Math.random().toString(16).slice(2, 8),
    label: 'CI runner',
    display_prefix: 'kc_whk_4f2b',
    last4: '9c1d',
    created_at: 1_700_000_000,
    last_used_at: null,
    require_signature: false,
    legacy: false,
    agent: '',
    enabled: true,
    ...over,
  }
}

function view(tokens: unknown[], over: Record<string, unknown> = {}) {
  return { enabled: true, switch_on: true, has_tokens: tokens.length > 0, tokens, ...over }
}

// A crew with no memory of its own on the `oncall` template: the binding a
// token pinned to `oncall` runs as.
const ONCALL = { name: 'pager', slug: 'pager', kiro_agent: 'oncall', memory_store: 'default' }

function renderPane(
  crew: { name: string; slug?: string; kiro_agent: string; memory_store: string } = ONCALL,
  onNavigateAway?: (to: string) => void,
) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <CrewWebhookSection crew={{ slug: crew.name, ...crew }} onNavigateAway={onNavigateAway} />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  mockApi.webhooks.mockReset()
})

describe('crew webhook pane — lists only this crew\'s bindings', () => {
  it('shows bound tokens and omits ones bound elsewhere', async () => {
    mockApi.webhooks.mockResolvedValue(view([
      token({ label: 'CI runner', agent: 'oncall' }),
      token({ label: 'Deploy bot', agent: 'deploy' }),
    ]))
    renderPane()
    await waitFor(() => expect(screen.getByText('CI runner')).toBeInTheDocument())
    expect(screen.queryByText('Deploy bot')).not.toBeInTheDocument()
    expect(screen.getAllByTestId('crew-webhook-row')).toHaveLength(1)
  })

  it('shows the non-secret slice and the signing badge', async () => {
    mockApi.webhooks.mockResolvedValue(view([
      token({ agent: 'oncall', require_signature: true }),
    ]))
    renderPane()
    await waitFor(() => expect(screen.getByText(/kc_whk_4f2b…9c1d/)).toBeInTheDocument())
    expect(screen.getByText('Signed')).toBeInTheDocument()
    expect(screen.getByText(/never used/)).toBeInTheDocument()
  })

  it('lists a token pinned to the template the default crew runs', async () => {
    // A token can pin only an agent template, and its call runs that template on
    // the shared memory: the built-in `default` crew on `kirocrew` is that run.
    mockApi.webhooks.mockResolvedValue(view([token({ label: 'Poller', agent: 'kirocrew' })]))
    renderPane({ name: 'default', kiro_agent: 'kirocrew', memory_store: 'default' })
    await waitFor(() => expect(screen.getByText('Poller')).toBeInTheDocument())
  })

  it('still lists a token on its template for a crew with its own memory', async () => {
    // A hook this crew registers keeps its own memory, and a token on its template
    // can deliver to that hook: hiding the token would hide real access.
    mockApi.webhooks.mockResolvedValue(view([token({ label: 'Poller', agent: 'kirocrew' })]))
    renderPane({ name: 'radar', kiro_agent: 'kirocrew', memory_store: 'radar' })
    await waitFor(() => expect(screen.getByText('Poller')).toBeInTheDocument())
  })

  it('lists a token pinned to another agent once a hook is registered on this crew\'s memory', async () => {
    // A token pinned to any agent can deliver to the hook, and that turn runs on
    // the store the registration recorded. A V1 store keeps the bare hook id.
    mockApi.webhooks.mockResolvedValue(view(
      [token({ label: 'Deploy bot', agent: 'deploy' })],
      { contexts: [{ hook_id: 'review-pr-123', store_id: 'radar' }] },
    ))
    renderPane({ name: 'radar', kiro_agent: 'kirocrew', memory_store: 'radar' })
    await waitFor(() => expect(screen.getByText('Deploy bot')).toBeInTheDocument())
  })

  it('does not list it for a hook registered on another crew\'s memory, whatever its id says', async () => {
    mockApi.webhooks.mockResolvedValue(view(
      [token({ label: 'Deploy bot', agent: 'deploy' })],
      { contexts: [{ hook_id: 'radar:review-pr-123', store_id: 'radarx' }] },
    ))
    renderPane({ name: 'radar', kiro_agent: 'kirocrew', memory_store: 'radar' })
    await waitFor(() => expect(screen.getByTestId('crew-webhook-empty')).toBeInTheDocument())
  })

  it('does not list it for a crew on the shared memory when a Global chat registered a hook', async () => {
    mockApi.webhooks.mockResolvedValue(view(
      [token({ label: 'Deploy bot', agent: 'deploy' })],
      { contexts: [{ hook_id: 'review-pr-123', store_id: 'default' }] },
    ))
    renderPane()
    await waitFor(() => expect(screen.getByTestId('crew-webhook-empty')).toBeInTheDocument())
  })

  it('lists a token pinned to the declared name a file-name binding runs', async () => {
    // An older row stores the template's file name; dispatch runs the name the
    // file declares, which is the crew's own name here and what the token pins.
    mockApi.webhooks.mockResolvedValue(view([token({ label: 'Pager', agent: 'captain' })]))
    renderPane({ name: 'captain', kiro_agent: 'KiroPkg-captain', memory_store: 'default' })
    await waitFor(() => expect(screen.getByText('Pager')).toBeInTheDocument())
  })

  it('lists a connection by the Bot\'s id, whatever name it carries', async () => {
    const target = (kind: string, id: string, label: string) => ({ target: { kind, id, label } })
    mockApi.webhooks.mockResolvedValue(view([
      token({ label: 'Nightly build', ...target('bot', 'crew-1a2b', 'Xiao Ming') }),
      token({ label: 'Same name', ...target('bot', 'other', 'crew-name') }),
      token({ label: 'A chat', ...target('chat', 'crew-1a2b', 'crew-name') }),
    ]))
    const leave = vi.fn()
    renderPane({ name: 'crew-name', slug: 'crew-1a2b', kiro_agent: 'kirocrew', memory_store: 'default' }, leave)
    await waitFor(() => expect(screen.getByText('Nightly build')).toBeInTheDocument())
    expect(screen.getAllByTestId('crew-webhook-row')).toHaveLength(1)
    // Settings > Webhooks lists connections; the Advanced page leaves them out.
    fireEvent.click(screen.getByRole('button', { name: 'Open Webhooks' }))
    expect(leave).toHaveBeenCalledWith('/settings/webhooks')
  })

  it('states the empty case in words when nothing is bound', async () => {
    mockApi.webhooks.mockResolvedValue(view([]))
    renderPane()
    await waitFor(() => expect(screen.getByTestId('crew-webhook-empty')).toBeInTheDocument())
  })
})

describe('crew webhook pane — honesty rules', () => {
  it('reports a failed fetch as unknown, never as "nothing wakes this crew"', async () => {
    mockApi.webhooks.mockRejectedValue(new Error('boom'))
    renderPane()
    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument())
    expect(screen.queryByTestId('crew-webhook-empty')).not.toBeInTheDocument()
  })

  it('discloses unbound tokens beside the empty state — they can wake this crew too', async () => {
    mockApi.webhooks.mockResolvedValue(view([token({ agent: '' })]))
    renderPane()
    await waitFor(() => expect(screen.getByTestId('crew-webhook-empty')).toBeInTheDocument())
    expect(screen.getByTestId('crew-webhook-unbound-note').textContent).toContain('1 token')
    // Not listed as a row: it is not bound to this crew, it merely can reach it.
    expect(screen.queryAllByTestId('crew-webhook-row')).toHaveLength(0)
  })

  it('says so when the kill switch silences everything, bound tokens included', async () => {
    mockApi.webhooks.mockResolvedValue(view(
      [token({ agent: 'oncall' })], { switch_on: false },
    ))
    renderPane()
    await waitFor(() => expect(screen.getByTestId('crew-webhook-switch-off')).toBeInTheDocument())
    // The list still renders — the tokens exist — the line qualifies them, and
    // the rows dim the same way a per-token Off does, so a user scanning for
    // why their webhook died does not leave reassured by live-looking rows.
    const row = screen.getByTestId('crew-webhook-row')
    expect(row.className).toContain('opacity-60')
    // But no per-row Off badge: the token's own switch is on, and the pane-level
    // notice already carries the global cause once instead of once per row.
    expect(screen.queryByTestId('crew-webhook-row-off')).not.toBeInTheDocument()
  })
})

describe('crew webhook pane — a disabled binding is visible but not live', () => {
  it('lists it dimmed with an Off badge instead of hiding it', async () => {
    // Hiding it would send a user wondering why their webhook stopped firing
    // off to mint a duplicate; showing it live would overstate the wake surface.
    mockApi.webhooks.mockResolvedValue(view([
      token({ label: 'CI runner', agent: 'oncall', enabled: false }),
    ]))
    renderPane()
    await waitFor(() => expect(screen.getByText('CI runner')).toBeInTheDocument())
    expect(screen.getByTestId('crew-webhook-row-off')).toBeInTheDocument()
  })

  it('marks a connection whose time has ended, which can no longer call in', async () => {
    mockApi.webhooks.mockResolvedValue(view([
      token({ label: 'Ended', agent: 'oncall', expires_at: 1_700_000_100 }),
      token({ label: 'Running', agent: 'oncall', expires_at: null }),
    ]))
    renderPane()
    await waitFor(() => expect(screen.getByText('Ended')).toBeInTheDocument())
    expect(screen.getAllByTestId('crew-webhook-row-expired')).toHaveLength(1)
  })

  it('excludes a disabled unbound token from the any-crew disclosure', async () => {
    mockApi.webhooks.mockResolvedValue(view([token({ agent: '', enabled: false })]))
    renderPane()
    await waitFor(() => expect(screen.getByTestId('crew-webhook-empty')).toBeInTheDocument())
    expect(screen.queryByTestId('crew-webhook-unbound-note')).not.toBeInTheDocument()
  })

  it('mutes the any-crew disclosure while the kill switch is off', async () => {
    // "Nothing can call in" and "this token can wake any crew" cannot both be
    // present-tense true on one screen; the disclosure yields to the switch.
    mockApi.webhooks.mockResolvedValue(view(
      [token({ agent: '' })], { switch_on: false },
    ))
    renderPane()
    await waitFor(() => expect(screen.getByTestId('crew-webhook-switch-off')).toBeInTheDocument())
    expect(screen.queryByTestId('crew-webhook-unbound-note')).not.toBeInTheDocument()
  })
})

describe('crew editor rail — the webhook row is a real pane row', () => {
  const facts = (over: Partial<CrewEditorFacts> = {}): CrewEditorFacts => ({
    templateLabel: 'Agent Template', activeSchedules: 1, totalSchedules: 2, routingWords: 0,
    sharesStorage: false, canDelete: true, webhookTokens: 0, webhookTokensActive: 0,
    dirtyPanes: new Set(),
    ...over,
  })
  const webhookRow = (f: CrewEditorFacts) => {
    const { result } = renderHook(() => useCrewEditorSections(f))
    return result.current.find(r => r.key === 'webhook')!
  }

  it('is enabled and counts live over total, the Schedules row\'s language', () => {
    const row = webhookRow(facts({ webhookTokens: 2, webhookTokensActive: 2 }))
    expect(row.disabled).toBeUndefined()
    expect(row.count).toBe('2/2')
  })

  it('shows a disabled binding as a shortfall, not as a live wake path', () => {
    expect(webhookRow(facts({ webhookTokens: 2, webhookTokensActive: 1 })).count).toBe('1/2')
  })

  it('carries no count at zero and none when the store is unreadable', () => {
    // Zero and unknown must both stay blank, but for different reasons: a "0"
    // badge beside Schedules' "2/3" implies a ratio, and an unreadable store is
    // not an answer at all.
    expect(webhookRow(facts()).count).toBeUndefined()
    expect(webhookRow(facts({ webhookTokens: 3, webhookTokensActive: 3, webhooksUnknown: true })).count).toBeUndefined()
  })

  it('recomputes when the token count lands after the first render', () => {
    // The registry memo lists its dependencies explicitly; a fact missing from
    // that list freezes the row at the value of the first render, which is
    // exactly what the async webhooks query would hit. `dirtyPanes` must be the
    // SAME Set across both renders — a fresh identity would recompute the memo
    // for the wrong reason and hide a missing dependency.
    const dirtyPanes: CrewEditorFacts['dirtyPanes'] = new Set()
    const { result, rerender } = renderHook((f: CrewEditorFacts) => useCrewEditorSections(f), {
      initialProps: facts({ webhookTokens: 0, dirtyPanes }),
    })
    expect(result.current.find(r => r.key === 'webhook')!.count).toBeUndefined()
    rerender(facts({ webhookTokens: 2, webhookTokensActive: 2, dirtyPanes }))
    expect(result.current.find(r => r.key === 'webhook')!.count).toBe('2/2')
  })
})
