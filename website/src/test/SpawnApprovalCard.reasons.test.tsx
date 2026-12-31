import { describe, it, expect, vi, beforeEach } from 'vitest'

vi.mock('@radix-ui/react-dropdown-menu', async () => await import('./__mocks__/@radix-ui/react-dropdown-menu'))
vi.mock('@radix-ui/react-popover', async () => await import('./__mocks__/@radix-ui/react-popover'))

import { act, screen, fireEvent, within } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import ChatInput from '../components/ChatInput'
import { api } from '../api/client'
import type { RootState } from '../store'

vi.mock('../api/client', () => ({
  api: {
    resolveApproval: vi.fn(() => Promise.resolve({})),
    decideApproval: vi.fn(() => Promise.resolve({})),
    approveChatSlot: vi.fn(() => Promise.resolve({})),
    spawnList: vi.fn(() => Promise.resolve({ agents: [] })),
    sharedCrewCapabilities: vi.fn(() => Promise.resolve(null)),
    sharedCrewMode: vi.fn(() => Promise.resolve(null)),
    sharedCrewPeople: vi.fn(() => Promise.resolve(null)),
    sharedCrewViewer: vi.fn(() => Promise.resolve(null)),
  },
  ApiError: class extends Error {},
}))

const REASON = 'OpenAI Codex runs guard-hooked without its preToolUse hook.'
const target = (id: string) => ({ origin: 'coordinator' as const, id: `spawn:${id}`, slot: 'slot-1', instance: `inst-${id}` })

/** Pending spawns in slot-1; each id in *reasoned* carries the sentence. With *row*,
 *  the first spawn's permission row also raises the tool approval bar. */
function pending(ids: string[], reasoned: string[], row = false): Partial<RootState> {
  const subagents: Record<string, unknown> = {}
  for (const id of ids) {
    subagents[id] = {
      id, task: `task ${id}`, agent: '', status: 'pending',
      streaming: '', lastTool: '', startedAt: 0, elapsed: 0,
      approval_id: `spawn:${id}`, approval_target: target(id),
      ...(reasoned.includes(id) ? { approvalReason: REASON } : {}),
    }
  }
  return {
    chat: {
      activeSlot: 'slot-1',
      messages: [{ role: 'user', content: 'go' }, ...(row ? [{
        role: 'permission',
        content: `[subagent] ${reasoned.includes(ids[0]) ? `${REASON} ` : ''}spawn_run(task ${ids[0]})`,
        meta: { tool_input: '', approval_id: `spawn:${ids[0]}`, source: 'subagent', registry: 'coordinator', approval_target: target(ids[0]) },
      }] : [])],
      toolLog: [], subagents, slotActivity: {}, slotStatusDetail: {},
    } as unknown as RootState['chat'],
    dashboard: {
      slots: [{ key: 'slot-1', messages: 1, running: false, pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
      approvalMode: 'normal', connected: true, channelTrusted: false,
      refreshTrigger: 0, unreadSlots: [], updateProgress: null,
    } as unknown as RootState['dashboard'],
  }
}

const props = { value: '', onChange: vi.fn(), onSend: vi.fn() }

/** Click, then let the decision's settled promise land before the next assertion. */
async function press(el: HTMLElement) {
  await act(async () => { fireEvent.click(el) })
}

describe('SpawnApprovalCard reasons', () => {
  beforeEach(() => vi.mocked(api.decideApproval).mockClear())

  it('draws the reason under the one-line form and approves that prompt from its card', async () => {
    renderWithProviders(<ChatInput {...props} />, { store: createTestStore(pending(['a1'], ['a1'])) })
    expect(screen.getByTestId('spawn-approval-reason').textContent).toBe(REASON)
    await press(screen.getByRole('button', { name: /^Approve$/ }))
    expect(api.decideApproval).toHaveBeenCalledWith(target('a1'), 'approve')
  })

  it('draws each reason in its own row, offers no Approve all, and approves each row on its own', async () => {
    renderWithProviders(<ChatInput {...props} />, { store: createTestStore(pending(['a1', 'a2'], ['a2'])) })
    const reasons = screen.getAllByTestId('spawn-approval-reason')
    expect(reasons).toHaveLength(1)
    const row = reasons[0].closest('.rounded-lg') as HTMLElement
    expect(within(row).getByText('task a2')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Approve all/ })).not.toBeInTheDocument()

    await press(within(row).getByRole('button', { name: /^Approve sub-agent:/ }))
    expect(api.decideApproval).toHaveBeenCalledTimes(1)
    expect(api.decideApproval).toHaveBeenCalledWith(target('a2'), 'approve')

    const other = screen.getByText('task a1').closest('.rounded-lg') as HTMLElement
    await press(within(other).getByRole('button', { name: /^Approve sub-agent:/ }))
    expect(api.decideApproval).toHaveBeenCalledTimes(2)
    expect(api.decideApproval).toHaveBeenCalledWith(target('a1'), 'approve')
  })

  it('offers Approve all when no pending prompt carries a reason, and it approves them all', async () => {
    renderWithProviders(<ChatInput {...props} />, { store: createTestStore(pending(['a1', 'a2'], [])) })
    await press(screen.getByRole('button', { name: /Approve all/ }))
    expect(api.decideApproval).toHaveBeenCalledTimes(2)
    expect(api.decideApproval).toHaveBeenCalledWith(target('a1'), 'approve')
    expect(api.decideApproval).toHaveBeenCalledWith(target('a2'), 'approve')
  })

  it.each([true, false])('the tool approval bar draws the whole reason beside Allow once (reason=%s)', reasoned => {
    renderWithProviders(<ChatInput {...props} />, { store: createTestStore(pending(['a1', 'a2'], reasoned ? ['a1'] : [], true)) })
    const bar = document.querySelector('[data-approval-actions]')
    expect(bar).not.toBeNull()
    const drawn = screen.queryByTestId('approval-spawn-reason')
    if (reasoned) expect(drawn?.textContent).toBe(REASON)
    else expect(drawn).toBeNull()
  })

  it('says the reason once while the bar is up: on the bar, whose label keeps the task', () => {
    renderWithProviders(<ChatInput {...props} />, { store: createTestStore(pending(['a1'], ['a1'], true)) })
    expect(screen.getAllByText(REASON)).toHaveLength(1)
    expect(screen.getByTestId('approval-spawn-reason').textContent).toBe(REASON)
    expect(screen.queryByTestId('spawn-approval-reason')).toBeNull()
    expect(screen.getByText(/spawn_run\(task a1\)/)).toBeInTheDocument()
  })

  it.each([true, false])('the bar offers the approval-mode hint only on a prompt with no reason (reason=%s)', reasoned => {
    renderWithProviders(<ChatInput {...props} approvalMode="normal" />, { store: createTestStore(pending(['a1'], reasoned ? ['a1'] : [], true)) })
    expect(document.querySelector('[data-approval-actions]')).not.toBeNull()
    const hint = screen.queryByTestId('approval-mode-hint')
    if (reasoned) expect(hint).toBeNull()
    else expect(hint).not.toBeNull()
  })

  it.each([[['a2']], [['a1', 'a2']]])('offers no Approve all while a prompt carries a reason, and Reject all covers them all (reasoned=%j)', async reasoned => {
    renderWithProviders(<ChatInput {...props} />, { store: createTestStore(pending(['a1', 'a2'], reasoned)) })
    expect(screen.queryByRole('button', { name: /Approve all/ })).not.toBeInTheDocument()
    await press(screen.getByRole('button', { name: /Reject all/ }))
    expect(api.decideApproval).toHaveBeenCalledWith(target('a1'), 'reject')
    expect(api.decideApproval).toHaveBeenCalledWith(target('a2'), 'reject')
  })
})
