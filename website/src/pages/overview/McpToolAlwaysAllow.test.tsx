/**
 * The MCP tool list's one rule per tool (Always allow, Ask, Off), the list of the
 * other always-allowed tools, and the approval card's "Always allow this tool" row.
 * All read only server facts: the grant list and refusal code from
 * `/api/security/tool-grants`, and the card's `always_allow_tool_ref`. `i18nT` is
 * mocked to the key so assertions pin keys.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useEffect, useState, type ReactElement } from 'react'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import { useAppDispatch } from '../../store'
import { useToolApproval } from '../../components/chat-input/approval'
import { McpStagedEditsProvider, useSetMcpStagedEdits } from '../connections/mcpStagedEditsContext'
import { setGatewayConnected, __resetGatewayConnectedForTests } from '../../utils/errorReport'
import type { McpServer } from '../../types'
import { ApiError } from '../../api/apiError'

const { grants, setGrant, setLater, approveSlot, held } = vi.hoisted(() => ({ grants: vi.fn(), setGrant: vi.fn(), setLater: vi.fn(), approveSlot: vi.fn(), held: { on: false } }))
vi.mock('../../hooks/sharedCrew/useOwnerOnlyAction', () => ({ useOwnerOnlyAction: () => held.on }))

vi.mock('../../api/client', () => ({
  api: {
    mcpToolGrants: (...a: unknown[]) => grants(...a),
    mcpToolGrantSet: (...a: unknown[]) => setGrant(...a),
    mcpToolGrantsLater: (...a: unknown[]) => setLater(...a),
    approveChatSlot: (...a: unknown[]) => approveSlot(...a),
    sharedCrewCapabilities: vi.fn().mockResolvedValue(null),
    sharedCrewMode: vi.fn().mockResolvedValue(null),
    sharedCrewPeople: vi.fn().mockResolvedValue(null),
    sharedCrewViewer: vi.fn().mockResolvedValue(null),
  },
}))

vi.mock('../../i18n/t', async importOriginal => {
  const orig = await importOriginal<typeof import('../../i18n/t')>()
  // A rule is named after its tool and one reason after its source, one after its server, so those keys keep the names.
  const named = ['pages.mcpServers.tool_rule_for', 'pages.overview.mcpTab.ask_refused_by_source', 'pages.overview.mcpTab.ask_refused_no_tool_list', 'pages.overview.mcpTab.ask_later_name_not_kept', 'pages.overview.mcpTab.ask_later_except']
  return { ...orig, i18nT: (key: string, opts?: { tool?: string; source?: string; server?: string; tools?: string; patterns?: string; pattern?: string; but?: string }) =>
    key === 'pages.overview.mcpTab.ask_later_pattern_but' ? `${opts?.pattern} but ${opts?.but}`
      : named.includes(key) ? `${key} ${opts?.tool ?? opts?.source ?? opts?.server ?? opts?.tools ?? opts?.patterns}` : key }
})

import { McpOtherToolGrants, toolGrantRef } from './McpToolAlwaysAllow'
import TrustDropdown from '../../components/TrustDropdown'
import McpToolsPanel from './McpToolsPanel'

const wrap = (node: ReactElement) => renderWithProviders(node, { queryDefaults: { staleTime: Infinity } })

type PanelProps = Parameters<typeof McpToolsPanel>[0]

/** The tool list as the open details hold it: a choice of Off, or away from it, is
 *  staged and comes back as `pendingTools`. */
function ToolList({ pendingTools, onToggleTool, ...props }: Partial<PanelProps>) {
  const [pending, setPending] = useState(pendingTools)
  return (
    <McpToolsPanel
      server="notes" tools={['lookup']} disabledTools={[]} offInFile={[]} locked={false} notice={null}
      {...props}
      pendingTools={pending}
      onToggleTool={(tool, on) => { onToggleTool?.(tool, on); setPending(prev => ({ ...prev, [tool]: on })) }}
    />
  )
}

const ruleOf = (tool: string) => screen.getByRole<HTMLSelectElement>('combobox', { name: `pages.mcpServers.tool_rule_for ${tool}` })
const optionOf = (tool: string, rule: 'always' | 'ask' | 'off') =>
  within(ruleOf(tool)).getByRole('option', { name: `pages.mcpServers.tool_${rule}` })
const choose = (tool: string, rule: 'always' | 'ask' | 'off') => { fireEvent.change(ruleOf(tool), { target: { value: rule } }) }

function StagedEdits() {
  const setStaged = useSetMcpStagedEdits()
  useEffect(() => { setStaged(true) }, [setStaged])
  return null
}

function ApprovalProbe() {
  const dispatch = useAppDispatch()
  const approval = useToolApproval({ slotId: 'slot-1', slotApprovalChrome: true, dispatch })
  return <TrustDropdown fullCommand="" baseCommand="" isShell={false} hasCommand={false} showTrustAll={false} alwaysAllowTool={approval.approvalAlwaysAllowRef} onAction={approval.handleApprovalAction} />
}

afterEach(() => { __resetGatewayConnectedForTests() })

/** A fake server: `setGrant` edits the list `grants` reads back, and replies with
 *  the list as that write left it. `hold(ref)` keeps that ref's reply until released. */
function grantServer(initial: string[], refusal = '') {
  let refs = [...initial]
  const held = new Map<string, Promise<void>>()
  const snapshot = (server: string) => ({ grants: refs.map(ref => ({ ref })), ...(server ? { server, refusal } : {}) })
  grants.mockImplementation(async (server: string) => snapshot(server))
  setGrant.mockImplementation(async (ref: string, on: boolean) => {
    refs = refs.filter(r => r.toLowerCase() !== ref.toLowerCase()).concat(on ? [ref] : [])
    const reply = snapshot(ref.slice(1, ref.indexOf('/')))
    await held.get(ref)
    return reply
  })
  const hold = (ref: string) => {
    let release = () => {}
    held.set(ref, new Promise<void>(resolve => { release = resolve }))
    return () => release()
  }
  return { refs: () => refs, hold }
}

beforeEach(() => { setLater.mockReset() })

describe('grant cache refreshes', () => {
  // A config refresh frame and a reconnect invalidate the ['mcp-tool-grants'] prefix,
  // so every server's cached grants: pinned in test/useWebSocket.frameTrace.test.ts,
  // since only the useWebSocket facade may import its owner modules.
  it('refreshes a cached tool list after the approval card saves its grant', async () => {
    grants.mockResolvedValue({ grants: [], server: 'notes', refusal: '' })
    approveSlot.mockImplementation(async () => {
      grants.mockResolvedValue({ grants: [{ ref: '@notes/lookup' }], server: 'notes', refusal: '' })
      return {}
    })
    const initial = createTestStore().getState()
    const store = createTestStore({ ...initial, chat: { ...initial.chat, activeSlot: 'slot-1', messages: [{
      role: 'permission', content: '@notes/lookup', meta: {
        approval_id: 'r1', mid: 'mid-1', request_id: 'r1',
        always_allow_tool_grantable: '1', always_allow_tool_ref: '@notes/lookup',
      },
    }] } })
    const view = renderWithProviders(<><ApprovalProbe /><ToolList /></>, {
      store, queryDefaults: { staleTime: Infinity },
    })
    view.queryClient.setQueryData(['mcp-tool-grants', 'calendar'], { grants: [] })
    await waitFor(() => expect(optionOf('lookup', 'always')).toBeEnabled())
    expect(ruleOf('lookup')).toHaveValue('ask')
    fireEvent.click(screen.getByRole('button', { name: /always_allow_this_tool/ }))
    await waitFor(() => expect(approveSlot).toHaveBeenCalledWith('slot-1', 'always_allow_tool', expect.objectContaining({ pattern: '@notes/lookup' })))
    await waitFor(() => expect(ruleOf('lookup')).toHaveValue('always'))
    expect(view.queryClient.getQueryState(['mcp-tool-grants', 'calendar'])?.isInvalidated).toBe(true)
  })
})

describe('the tool rules', () => {
  beforeEach(() => { grants.mockReset(); setGrant.mockReset() })

  it('Always allow gives the grant at once, with the exact @server/tool ref', async () => {
    grantServer([])
    const onToggleTool = vi.fn()
    wrap(<ToolList onToggleTool={onToggleTool} />)
    await waitFor(() => expect(optionOf('lookup', 'always')).toBeEnabled())
    expect(ruleOf('lookup')).toHaveValue('ask')
    choose('lookup', 'always')
    await waitFor(() => expect(setGrant).toHaveBeenCalledWith('@notes/lookup', true))
    await waitFor(() => expect(ruleOf('lookup')).toHaveValue('always'))
    // Nothing is left for Apply: the tool was on and stays on.
    expect(onToggleTool).not.toHaveBeenCalled()
  })

  it('says on the rule itself that its choice is being saved', async () => {
    const release = grantServer([]).hold('@notes/lookup')
    wrap(<ToolList />)
    await waitFor(() => expect(optionOf('lookup', 'always')).toBeEnabled())
    choose('lookup', 'always')
    await waitFor(() => expect(ruleOf('lookup')).toHaveAttribute('aria-busy', 'true'))
    release()
    await waitFor(() => expect(ruleOf('lookup')).not.toHaveAttribute('aria-busy', 'true'))
  })

  it('Off is staged, so it writes no grant', async () => {
    grantServer(['@notes/lookup'])
    const onToggleTool = vi.fn()
    wrap(<ToolList onToggleTool={onToggleTool} />)
    await waitFor(() => expect(ruleOf('lookup')).toHaveValue('always'))
    choose('lookup', 'off')
    expect(onToggleTool).toHaveBeenCalledExactlyOnceWith('lookup', false)
    expect(ruleOf('lookup')).toHaveValue('off')
    expect(setGrant).not.toHaveBeenCalled()
  })

  it('a server that reaches no chat offers no change to its tools', async () => {
    grants.mockResolvedValue({ grants: [{ ref: '@notes/lookup' }], server: 'notes', refusal: '' })
    wrap(<ToolList tools={['lookup', 'search']} locked />)
    await waitFor(() => expect(ruleOf('lookup')).toHaveValue('always'))
    expect(ruleOf('lookup')).toBeDisabled()
    expect(ruleOf('search')).toBeDisabled()
  })

  it('an off tool keeps its grant in its own tool list, not in the list below (#53711)', async () => {
    grantServer(['@notes/lookup', '@notes/gone', '@notes/staged'])
    const tools = ['lookup', 'search', 'gone', 'staged']
    const notes = { name: 'notes', enabled: true, tools, disabledTools: ['gone'] } as unknown as McpServer
    const onToggleTool = vi.fn()
    // `search` is staged off with no grant: nothing comes back with it.
    const view = wrap(<>
      <ToolList tools={tools} disabledTools={['gone']} pendingTools={{ staged: false, search: false }} onToggleTool={onToggleTool} />
      <McpOtherToolGrants servers={[notes]} listsTools={() => true} />
    </>)
    const lineOf = (tool: string) => within(ruleOf(tool).closest<HTMLElement>('[data-tool]')!)
    const keepsGrant = (tool: string) => lineOf(tool).queryByText('pages.mcpServers.tool_off_keeps_always')
    await waitFor(() => expect(view.queryClient.getQueryState(['mcp-tool-grants', ''])?.status).toBe('success'))
    await waitFor(() => expect(ruleOf('lookup')).toHaveValue('always'))
    // An off tool reads Off, and says in words that its grant is still there.
    for (const tool of ['gone', 'staged', 'search']) expect(ruleOf(tool)).toHaveValue('off')
    expect(keepsGrant('gone')).toBeInTheDocument()
    expect(keepsGrant('staged')).toBeInTheDocument()
    expect(keepsGrant('search')).toBeNull()
    expect(keepsGrant('lookup')).toBeNull()
    expect(screen.queryByTestId('mcp-other-tool-grants')).toBeNull()
    // Ask takes the grant back and turns the tool on; the select keeps the focus.
    const staged = ruleOf('staged')
    staged.focus()
    choose('staged', 'ask')
    await waitFor(() => expect(setGrant).toHaveBeenCalledExactlyOnceWith('@notes/staged', false))
    expect(onToggleTool).toHaveBeenCalledExactlyOnceWith('staged', true)
    await waitFor(() => expect(ruleOf('staged')).toHaveValue('ask'))
    expect(ruleOf('staged')).toBe(staged)
    expect(staged).toHaveFocus()
    expect(screen.queryByTestId('mcp-other-tool-grants')).toBeNull()
    // Always allow only turns a tool on when its grant is already there.
    choose('gone', 'always')
    expect(onToggleTool).toHaveBeenLastCalledWith('gone', true)
    expect(ruleOf('gone')).toHaveValue('always')
    expect(setGrant).toHaveBeenCalledTimes(1)
  })

  it.each(['@notes/lookup', '@notes/LOOKUP', '@NOTES/Lookup'])('Ask takes an existing grant %s back', async ref => {
    grantServer([ref])
    wrap(<ToolList />)
    await waitFor(() => expect(ruleOf('lookup')).toHaveValue('always'))
    choose('lookup', 'ask')
    await waitFor(() => expect(setGrant).toHaveBeenCalledWith('@notes/lookup', false))
    await waitFor(() => expect(ruleOf('lookup')).toHaveValue('ask'))
  })

  it('Ask takes the grant back before it turns an off tool on', async () => {
    const server = grantServer(['@notes/lookup'])
    const release = server.hold('@notes/lookup')
    const onToggleTool = vi.fn()
    wrap(<ToolList disabledTools={['lookup']} onToggleTool={onToggleTool} />)
    await waitFor(() => expect(optionOf('lookup', 'ask')).toBeEnabled())
    choose('lookup', 'ask')
    await waitFor(() => expect(setGrant).toHaveBeenCalledWith('@notes/lookup', false))
    expect(onToggleTool).not.toHaveBeenCalled()
    release()
    await waitFor(() => expect(onToggleTool).toHaveBeenCalledWith('lookup', true))
  })

  it('leaves a tool off when another setting would still let it run without asking', async () => {
    const answer = (refs: string[]) => ({ grants: refs.map(ref => ({ ref })), server: 'notes', refusal: '', agentAllows: ['*'], askRefusal: 'allowed_elsewhere' })
    grants.mockResolvedValue(answer(['@notes/lookup']))
    setGrant.mockImplementation(async () => { grants.mockResolvedValue(answer([])); return answer([]) })
    const onToggleTool = vi.fn()
    wrap(<ToolList disabledTools={['lookup']} onToggleTool={onToggleTool} />)
    await waitFor(() => expect(optionOf('lookup', 'ask')).toBeEnabled())
    choose('lookup', 'ask')
    await waitFor(() => expect(optionOf('lookup', 'ask')).toBeDisabled())
    expect(within(screen.getByRole('alert')).getByText(/ask_refused_allowed_elsewhere/)).toBeInTheDocument()
    expect(setGrant.mock.calls).toEqual([['@notes/lookup', false]])
    expect(onToggleTool).not.toHaveBeenCalled()
  })

  it('Ask takes away a grant that was given after the page read them', async () => {
    grantServer([])
    const onToggleTool = vi.fn()
    wrap(<ToolList disabledTools={['lookup']} onToggleTool={onToggleTool} />)
    await waitFor(() => expect(optionOf('lookup', 'ask')).toBeEnabled())
    grantServer(['@notes/lookup'])
    choose('lookup', 'ask')
    await waitFor(() => expect(onToggleTool).toHaveBeenCalledWith('lookup', true))
    expect(setGrant.mock.calls).toEqual([['@notes/lookup', false]])
  })

  it('Ask does not go by a read of the grants that started before the press', async () => {
    grantServer([])
    const onToggleTool = vi.fn()
    const { queryClient } = wrap(<ToolList disabledTools={['lookup']} onToggleTool={onToggleTool} />)
    await waitFor(() => expect(optionOf('lookup', 'ask')).toBeEnabled())
    // This read left before another tab gave the grant, and is still on its way.
    let answer: (list: unknown) => void = () => {}
    grants.mockReturnValueOnce(new Promise(resolve => { answer = resolve }))
    void queryClient.refetchQueries({ queryKey: ['mcp-tool-grants', 'notes'] })
    grantServer(['@notes/lookup'])
    choose('lookup', 'ask')
    answer({ grants: [], server: 'notes', refusal: '' })
    await waitFor(() => expect(onToggleTool).toHaveBeenCalledWith('lookup', true))
    expect(setGrant.mock.calls).toEqual([['@notes/lookup', false]])
  })

  it('a grant of a tool that the Kiro CLI file switches off can be taken away in the list below', async () => {
    grantServer(['@notes/lookup'])
    const notes = { name: 'notes', enabled: true, tools: ['lookup'], disabledTools: ['lookup'], disabledToolsShared: ['lookup'] } as unknown as McpServer
    wrap(<McpOtherToolGrants servers={[notes]} listsTools={() => true} />)
    const other = await screen.findByTestId('mcp-other-tool-grants')
    expect(other).toHaveTextContent('@notes/lookup')
    fireEvent.click(within(other).getByRole('switch'))
    await waitFor(() => expect(setGrant).toHaveBeenCalledWith('@notes/lookup', false))
  })

  it('offers no choice for a tool that the Kiro CLI file switches off, and names the file', async () => {
    grantServer([])
    wrap(<ToolList tools={['lookup', 'search']} disabledTools={['lookup', 'search']} offInFile={['lookup']} />)
    await waitFor(() => expect(optionOf('search', 'ask')).toBeEnabled())
    expect(ruleOf('lookup')).toHaveValue('off')
    for (const rule of ['always', 'ask'] as const) expect(optionOf('lookup', rule)).toBeDisabled()
    const lines = screen.getAllByTestId('mcp-tool-off-in-file')
    expect(lines).toHaveLength(1)
    expect(lines[0].closest('[data-tool]')).toHaveAttribute('data-tool', 'lookup')
  })

  it('turns the tool on all the same when its details were closed before the answer', async () => {
    const server = grantServer(['@notes/lookup'])
    const release = server.hold('@notes/lookup')
    const onToggleTool = vi.fn()
    const { unmount } = wrap(<ToolList disabledTools={['lookup']} onToggleTool={onToggleTool} />)
    await waitFor(() => expect(optionOf('lookup', 'ask')).toBeEnabled())
    choose('lookup', 'ask')
    await waitFor(() => expect(setGrant).toHaveBeenCalledWith('@notes/lookup', false))
    unmount()
    release()
    await waitFor(() => expect(onToggleTool).toHaveBeenCalledWith('lookup', true))
  })

  it('a grant that could not be taken back leaves the off tool off', async () => {
    grantServer(['@notes/lookup'])
    setGrant.mockRejectedValue(new Error('locked'))
    const onToggleTool = vi.fn()
    wrap(<ToolList disabledTools={['lookup']} onToggleTool={onToggleTool} />)
    await waitFor(() => expect(optionOf('lookup', 'ask')).toBeEnabled())
    choose('lookup', 'ask')
    expect(await screen.findByText('pages.overview.mcpTab.always_allow_failed')).toBeVisible()
    expect(onToggleTool).not.toHaveBeenCalled()
    expect(ruleOf('lookup').value).toBe('off')
  })

  it('offers an off tool no Ask while its grant is not known', async () => {
    grants.mockReturnValue(new Promise(() => {}))
    wrap(<ToolList disabledTools={['lookup']} />)
    await waitFor(() => expect(grants).toHaveBeenCalled())
    expect(optionOf('lookup', 'ask')).toBeDisabled()
    expect(optionOf('lookup', 'off')).toBeEnabled()
  })

  it('names no rule for a tool that is on until its grants are read, and still turns it off', async () => {
    let answer = (_: unknown) => {}
    grants.mockReturnValue(new Promise(resolve => { answer = resolve }))
    const onToggleTool = vi.fn()
    wrap(<ToolList tools={['lookup', 'find']} onToggleTool={onToggleTool} />)
    expect(ruleOf('lookup')).toHaveDisplayValue('pages.mcpServers.status_checking')
    for (const rule of ['always', 'ask'] as const) expect(optionOf('lookup', rule)).toBeDisabled()
    choose('find', 'off')
    expect(onToggleTool).toHaveBeenCalledWith('find', false)
    answer({ grants: [{ ref: '@notes/lookup' }], server: 'notes', refusal: '' })
    await waitFor(() => expect(ruleOf('lookup')).toHaveValue('always'))
  })

  it('says that the rule is not known when the grants could not be read', async () => {
    grants.mockRejectedValue(new Error('down'))
    wrap(<ToolList />)
    await waitFor(() => expect(ruleOf('lookup')).toHaveDisplayValue('pages.mcpServers.tool_unread'))
    expect(setGrant).not.toHaveBeenCalled()
  })

  it('says Always allow for a tool the default agent runs unasked, and Ask takes that away', async () => {
    let agentAllows = ['*']
    const answer = () => ({ grants: [], server: 'notes', refusal: '', agentAllows, askRefusal: '' })
    grants.mockImplementation(async () => answer())
    setGrant.mockImplementation(async () => { agentAllows = ['write_*']; return answer() })
    wrap(<ToolList tools={['lookup', 'write_note']} />)
    await waitFor(() => expect(ruleOf('lookup')).toHaveValue('always'))
    choose('lookup', 'ask')
    await waitFor(() => expect(ruleOf('lookup')).toHaveValue('ask'))
    expect(setGrant.mock.calls).toEqual([['@notes/lookup', false]])
    expect(ruleOf('write_note')).toHaveValue('always')
  })

  it('takes the saved grant of a tool another setting allows too, and says that it still runs', async () => {
    let saved = [{ ref: '@notes/lookup' }]
    grants.mockImplementation(async () => ({ grants: saved, server: 'notes', refusal: '', agentAllows: ['*'], askLocked: ['*'], askLockedBy: ['other.json'], askRefusal: 'allowed_elsewhere' }))
    setGrant.mockImplementationOnce(async () => { throw new ApiError(409, 'no', JSON.stringify({ code: 'allowed_elsewhere' })) })
    setGrant.mockImplementation(async () => { saved = []; return grants() })
    wrap(<ToolList />)
    await waitFor(() => expect(optionOf('lookup', 'ask')).toBeEnabled())
    choose('lookup', 'ask')
    // The server refused, and its grant is still there to take.
    expect(await screen.findByText(/ask_refused_allowed_elsewhere/)).toBeInTheDocument()
    choose('lookup', 'ask')
    await waitFor(() => expect(optionOf('lookup', 'ask')).toBeDisabled())
    expect(within(screen.getByRole('alert')).getByText(/ask_refused_by_source other\.json/)).toBeInTheDocument()
    expect(ruleOf('lookup')).toHaveValue('always')
  })

  it('offers no Ask, with the reason, where the default agent\'s grant is not the page\'s to take', async () => {
    grants.mockResolvedValue({ grants: [], server: 'notes', refusal: 'crew_owned', agentAllows: ['*'], askRefusal: 'allowed_elsewhere' })
    wrap(<ToolList />)
    await waitFor(() => expect(ruleOf('lookup')).toHaveValue('always'))
    expect(optionOf('lookup', 'ask')).toBeDisabled()
    expect(screen.getByTestId('mcp-always-allow-refusal')).toHaveTextContent(/^pages\.overview\.mcpTab\.ask_refused_allowed_elsewhere$/)
  })

  it('offers no Ask for the tools another setting allows alone, marks them, and names that setting', async () => {
    grants.mockResolvedValue({ grants: [], server: 'notes', refusal: '', agentAllows: ['*'], askLocked: ['lookup'], askLockedBy: ['other.json'], askRefusal: '' })
    wrap(<ToolList tools={['lookup', 'write_note']} />)
    await waitFor(() => expect(ruleOf('write_note')).toHaveValue('always'))
    expect(ruleOf('lookup')).toHaveValue('always')
    expect(optionOf('lookup', 'ask')).toBeDisabled()
    expect(optionOf('write_note', 'ask')).toBeEnabled()
    expect(screen.getByTestId('mcp-always-allow-refusal')).toHaveTextContent(/ask_refused_by_source other\.json$/)
    // The mark is outside the choice, so it shows before the choice is opened.
    const marks = screen.getAllByTestId('mcp-tool-ask-locked')
    expect(marks).toHaveLength(1)
    expect(marks[0].closest('[data-tool]')).toHaveAttribute('data-tool', 'lookup')
    expect(marks[0]).toHaveTextContent(/ask_locked$/)
    expect(marks[0]).toHaveAttribute('title', expect.stringMatching(/other\.json$/))
  })

  it('says why neither Ask nor Always allow is on offer where different tools lack each', async () => {
    grants.mockResolvedValue({ grants: [], server: 'notes', refusal: 'asks_every_time', agentAllows: ['lookup'], askLocked: ['lookup'], askLockedBy: ['other.json'], askRefusal: '' })
    wrap(<ToolList tools={['lookup', 'write_note']} />)
    expect(await screen.findByTestId('mcp-always-allow-refusal')).toHaveTextContent(
      /ask_refused_by_source other\.json pages\.overview\.mcpTab\.always_allow_refused_asks_every_time$/)
    expect(screen.getByTestId('mcp-tool-ask-locked')).toHaveAttribute('title', expect.stringMatching(/other\.json$/))
    expect(optionOf('write_note', 'always')).toBeDisabled()
  })

  it('says to reconnect when Ask was refused because no check has listed the tools', async () => {
    grants.mockResolvedValue({ grants: [], server: 'notes', refusal: '', agentAllows: ['*'], askLocked: [], askRefusal: '' })
    setGrant.mockRejectedValue(new ApiError(409, 'no', JSON.stringify({ code: 'no_tool_list' })))
    wrap(<ToolList />)
    await waitFor(() => expect(optionOf('lookup', 'ask')).toBeEnabled())
    choose('lookup', 'ask')
    expect(await screen.findByText(/ask_refused_no_tool_list notes$/)).toBeInTheDocument()
    expect(ruleOf('lookup')).toHaveValue('always')
  })

  it('offers no Always allow, with the readable reason, when the server refuses', async () => {
    grants.mockResolvedValue({ grants: [], server: 'notes', refusal: 'asks_every_time' })
    wrap(<ToolList />)
    expect(await screen.findByTestId('mcp-always-allow-refusal')).toHaveTextContent(
      'pages.overview.mcpTab.always_allow_refused_asks_every_time')
    expect(optionOf('lookup', 'always')).toBeDisabled()
    await userEvent.selectOptions(ruleOf('lookup'), 'always')
    expect(ruleOf('lookup')).toHaveValue('ask')
    expect(setGrant).not.toHaveBeenCalled()
  })

  it('lets a teammate give and take back Always allow, as the owner does', async () => {
    // The teammate's owner-only list still holds the Settings security writes; a tool
    // grant is not among them (a maintainer's ruling), so no switch asks it.
    held.on = true
    try {
      grants.mockResolvedValue({ grants: [{ ref: '@notes/lookup' }], refusal: '' })
      wrap(<ToolList tools={['lookup', 'save']} />)
      await waitFor(() => expect(ruleOf('lookup')).toHaveValue('always'))
      expect(screen.queryByTestId('mcp-always-allow-refusal')).toBeNull()
      expect(optionOf('lookup', 'ask')).toBeEnabled()
      expect(optionOf('save', 'always')).toBeEnabled()
      expect(optionOf('save', 'off')).toBeEnabled()
    } finally { held.on = false }
  })

  it('lets a teammate turn off a grant in the other always-allowed tools', async () => {
    held.on = true
    try {
      grantServer(['@calendar/create_event'])
      wrap(<McpOtherToolGrants servers={[]} listsTools={() => false} />)
      const sw = await screen.findByRole('switch')
      expect(sw).not.toHaveAttribute('aria-disabled', 'true')
      fireEvent.click(sw)
      await waitFor(() => expect(setGrant).toHaveBeenCalledWith('@calendar/create_event', false))
    } finally { held.on = false }
  })

  it('does not offer revocation of a grant controlled by the overlay', async () => {
    grants.mockResolvedValue({ grants: [{ ref: '@notes/lookup' }], server: 'notes', refusal: 'set_elsewhere' })
    wrap(<ToolList />)
    await waitFor(() => expect(ruleOf('lookup')).toHaveValue('always'))
    expect(screen.getByTestId('mcp-always-allow-refusal')).toHaveTextContent('pages.overview.mcpTab.always_allow_refused_set_elsewhere')
    expect(optionOf('lookup', 'ask')).toBeDisabled()
    await userEvent.selectOptions(ruleOf('lookup'), 'ask')
    expect(ruleOf('lookup')).toHaveValue('always')
    expect(setGrant).not.toHaveBeenCalled()
  })

  it('still lets an operator revoke a base grant when new grants require confirmation', async () => {
    grantServer(['@notes/lookup'], 'asks_every_time')
    wrap(<ToolList />)
    await waitFor(() => expect(ruleOf('lookup')).toHaveValue('always'))
    expect(optionOf('lookup', 'ask')).toBeEnabled()
    choose('lookup', 'ask')
    await waitFor(() => expect(ruleOf('lookup')).toHaveValue('ask'))
    // Gone for good: a new grant is refused.
    expect(optionOf('lookup', 'always')).toBeDisabled()
  })

  it.each([false, true])('shows a query error and protects staged MCP edits=%s', async staged => {
    setGatewayConnected(true)
    grants.mockRejectedValue(new Error('grant list unavailable'))
    wrap(<McpStagedEditsProvider>
      {staged && <StagedEdits />}
      <ToolList />
    </McpStagedEditsProvider>)
    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent('grant list unavailable')
    expect(optionOf('lookup', 'always')).toBeDisabled()
    const handoff = within(notice).queryByRole('button', { name: 'components.askAgent.ask_the_agent' })
    if (staged) {
      expect(handoff).not.toBeInTheDocument()
      expect(notice).toHaveTextContent('pages.mcpManagement.handoff_hint_staged_edits')
    } else expect(handoff).toBeInTheDocument()
  })

  it.each([false, true])('shows a mutation error and protects staged MCP edits=%s', async staged => {
    setGatewayConnected(true)
    grants.mockResolvedValue({ grants: [], server: 'notes', refusal: '' })
    setGrant.mockRejectedValue(new Error('grant write refused'))
    wrap(<McpStagedEditsProvider>
      {staged && <StagedEdits />}
      <ToolList />
    </McpStagedEditsProvider>)
    await waitFor(() => expect(optionOf('lookup', 'always')).toBeEnabled())
    choose('lookup', 'always')
    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent('pages.overview.mcpTab.always_allow_failed')
    // The rule shows what is saved, not what was asked for.
    expect(ruleOf('lookup')).toHaveValue('ask')
    const handoff = within(notice).queryByRole('button', { name: 'components.askAgent.ask_the_agent' })
    if (staged) {
      expect(handoff).not.toBeInTheDocument()
      expect(notice).toHaveTextContent('pages.mcpManagement.handoff_hint_staged_edits')
    } else expect(handoff).toBeInTheDocument()
  })

  it('shows the first 8 tools and every tool with a staged change, then all on request', async () => {
    grantServer([])
    const tools = Array.from({ length: 12 }, (_, i) => `tool-${i + 1}`)
    const view = wrap(<ToolList tools={tools} pendingTools={{ 'tool-11': false }} />)
    await waitFor(() => expect(view.queryClient.getQueryState(['mcp-tool-grants', 'notes'])?.status).toBe('success'))
    expect(screen.getAllByRole('combobox')).toHaveLength(9)
    expect(ruleOf('tool-8')).toBeInTheDocument()
    expect(ruleOf('tool-11')).toHaveValue('off')
    fireEvent.click(screen.getByRole('button', { name: 'pages.mcpServers.show_all_tools' }))
    expect(screen.getAllByRole('combobox')).toHaveLength(12)
    expect(screen.queryByRole('button', { name: 'pages.mcpServers.show_all_tools' })).toBeNull()
  })

  const alpha = { name: 'alpha', enabled: true, tools: ['t1'], disabledTools: [] } as unknown as McpServer

  it('the other grants list shows a failed grant read instead of nothing', async () => {
    setGatewayConnected(true)
    grants.mockRejectedValue(new Error('grant list unavailable'))
    wrap(<McpOtherToolGrants servers={[alpha]} listsTools={() => true} />)
    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent('grant list unavailable')
    expect(within(notice).getByRole('button', { name: 'components.askAgent.ask_the_agent' })).toBeInTheDocument()
    expect(screen.queryByTestId('mcp-other-tool-grants')).toBeNull()
  })

  it('a grant write from either list updates the other one once the write settles', async () => {
    grantServer([])
    // The page's list has alpha off, so once granted the other list offers its switch.
    const view = wrap(<>
      <ToolList server="alpha" tools={['t1']} />
      <McpOtherToolGrants servers={[{ ...alpha, enabled: false }]} listsTools={() => true} />
    </>)
    await waitFor(() => expect(optionOf('t1', 'always')).toBeEnabled())
    await waitFor(() => expect(view.queryClient.getQueryState(['mcp-tool-grants', ''])?.status).toBe('success'))
    expect(screen.queryByTestId('mcp-other-tool-grants')).toBeNull()
    const reads = grants.mock.calls.length
    choose('t1', 'always')
    const other = await screen.findByTestId('mcp-other-tool-grants')
    expect(other).toHaveTextContent('@alpha/t1')
    fireEvent.click(within(other).getByRole('switch'))
    await waitFor(() => expect(setGrant).toHaveBeenCalledWith('@alpha/t1', false))
    await waitFor(() => expect(ruleOf('t1')).toHaveValue('ask'))
    expect(grants.mock.calls.length).toBeGreaterThan(reads)
  })

  it('a reply that lands after a later write does not undo that write', async () => {
    const server = grantServer([])
    const releaseLookup = server.hold('@notes/lookup')
    const view = wrap(<ToolList tools={['lookup', 'search']} />)
    await waitFor(() => expect(optionOf('lookup', 'always')).toBeEnabled())
    choose('lookup', 'always')
    await waitFor(() => expect(setGrant).toHaveBeenCalledWith('@notes/lookup', true))
    // The later write is answered first; the held one then replies with its older list.
    choose('search', 'always')
    await waitFor(() => expect(ruleOf('search')).toHaveValue('always'))
    await waitFor(() => expect(view.queryClient.isMutating()).toBe(1))
    releaseLookup()
    await waitFor(() => expect(view.queryClient.isMutating()).toBe(0))
    expect(server.refs()).toEqual(['@notes/lookup', '@notes/search'])
    await waitFor(() => expect(ruleOf('search')).toHaveValue('always'))
    expect(ruleOf('lookup')).toHaveValue('always')
  })

  it('offers no Always allow for a name that is not one exact tool', async () => {
    expect(toolGrantRef('notes', 'look*')).toBe('')
    expect(toolGrantRef('a/b', 'x')).toBe('')
    expect(toolGrantRef('notes', 'lookup')).toBe('@notes/lookup')
    grantServer([])
    wrap(<ToolList tools={['a*b', 'lookup']} />)
    await waitFor(() => expect(optionOf('lookup', 'always')).toBeEnabled())
    expect(optionOf('a*b', 'always')).toBeDisabled()
    expect(optionOf('a*b', 'off')).toBeEnabled()
  })
})

describe('TrustDropdown always-allow row', () => {
  it('fires always_allow_tool with the server-derived ref', () => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="" baseCommand="" isShell={false} hasCommand={false} showTrustAll={false} alwaysAllowTool="@notes/lookup" onAction={onAction} />)
    fireEvent.click(screen.getByRole('button', { name: /components.trustDropdown.always_allow_this_tool/ }))
    expect(onAction).toHaveBeenCalledWith('always_allow_tool', '@notes/lookup')
  })

  it('shows the refusal and does not fire when only a reason is given', () => {
    const onAction = vi.fn()
    render(<TrustDropdown fullCommand="" baseCommand="" isShell={false} hasCommand={false} showTrustAll={false} alwaysAllowRefusal="asks every time" onAction={onAction} />)
    const btn = screen.getByRole('button', { name: /always_allow_this_tool/ })
    expect(btn).toBeDisabled()
    expect(btn).toHaveTextContent('asks every time')
    fireEvent.click(btn)
    expect(onAction).not.toHaveBeenCalled()
  })
})

describe('tools the server gains later', () => {
  const answer = (over: object) => ({ grants: [], server: 'notes', refusal: '', agentAllows: ['*'], askLater: false, choicesUnreadable: false, ...over })
  const later = () => screen.findByRole('switch', { name: 'pages.overview.mcpTab.ask_later' })
  beforeEach(() => { grants.mockReset(); setGrant.mockReset() })

  it('saves the switch at once and shows the answer', async () => {
    grants.mockResolvedValue(answer({}))
    setLater.mockImplementation(async (_server: string, ask: boolean) => {
      const saved = answer({ askLater: ask, agentAllows: ['lookup'] })
      grants.mockResolvedValue(saved)
      return saved
    })
    wrap(<ToolList />)
    expect(await later()).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(await later())
    await waitFor(() => expect(setLater).toHaveBeenCalledWith('notes', true))
    await waitFor(async () => expect(await later()).toHaveAttribute('aria-checked', 'true'))
    expect(ruleOf('lookup')).toHaveValue('always')
  })

  it('says that the saved choices cannot be read, beside the switch that replaces them', async () => {
    grants.mockResolvedValue(answer({ choicesUnreadable: true, agentAllows: [] }))
    wrap(<ToolList />)
    await later()
    expect(screen.queryByTitle('pages.overview.mcpTab.ask_later_hint')).toBeNull()
    expect(screen.getByText('pages.overview.mcpTab.choices_unreadable pages.overview.mcpTab.choices_unreadable_fix')).toBeInTheDocument()
    expect(ruleOf('lookup')).toHaveValue('ask')
  })

  it('says so without the switch too, and then names no switch to turn on', async () => {
    grants.mockResolvedValue(answer({ askLater: null, choicesUnreadable: true }))
    wrap(<ToolList />)
    expect(await screen.findByText('pages.overview.mcpTab.choices_unreadable')).toBeInTheDocument()
    expect(screen.queryByRole('switch', { name: 'pages.overview.mcpTab.ask_later' })).toBeNull()
  })

  it('names the patterns of the owner that still approve later tools, only while it is on', async () => {
    grants.mockResolvedValue(answer({ askLater: true, laterAllowedBy: ['@notes/re*'] }))
    const view = wrap(<ToolList />)
    expect(await later()).toHaveAccessibleDescription('pages.overview.mcpTab.ask_later_except @notes/re*')
    view.unmount()
    grants.mockResolvedValue(answer({ laterAllowedBy: ['@notes/re*'] }))
    wrap(<ToolList />)
    expect(await later()).not.toHaveAccessibleDescription()
    expect(screen.getByTitle('pages.overview.mcpTab.ask_later_hint')).toBeInTheDocument()
  })

  it('names beside a pattern what holds some of its tools back', async () => {
    grants.mockResolvedValue(answer({ askLater: true, laterAllowedBy: ['@notes/*', 'notes/re*'], laterAllowedBut: { '@notes/*': ['@notes/del*'] } }))
    wrap(<ToolList />)
    expect(await later()).toHaveAccessibleDescription(/ask_later_except @notes\/\* but @notes\/del\*.*notes\/re\*$/)
  })

  it('is offered on a server that lists no tools yet, with no list and no rules to keep', async () => {
    grants.mockResolvedValue(answer({}))
    wrap(<ToolList tools={[]} notice="a notice about turning a tool off" />)
    expect(await later()).toBeEnabled()
    expect(screen.queryByTitle('pages.overview.mcpTab.ask_later_hint')).toBeNull()
    expect(screen.queryByText('a notice about turning a tool off')).toBeNull()
    expect(screen.queryByRole('combobox')).toBeNull()
  })

  it.each([['no_tools_now', 'ask_later_no_tools'], ['new_chat_first', 'ask_later_new_chat']])('says what to do after a refusal: %s', async (code, text) => {
    grants.mockResolvedValue(answer({ askLater: true }))
    setLater.mockRejectedValue(new ApiError(409, 'no', JSON.stringify({ error: 'no', code })))
    wrap(<ToolList tools={[]} />)
    fireEvent.click(await later())
    expect(await screen.findByText(`pages.overview.mcpTab.${text}`)).toBeInTheDocument()
    expect(await later()).toHaveAttribute('aria-checked', 'true')
  })

  it('names the tools whose Always allow cannot be kept', async () => {
    grants.mockResolvedValue(answer({}))
    setLater.mockRejectedValue(new ApiError(409, 'no', JSON.stringify({ error: 'no', code: 'tool_name_not_kept', tools: 'docs:search' })))
    wrap(<ToolList />)
    fireEvent.click(await later())
    expect(await screen.findByText('pages.overview.mcpTab.ask_later_name_not_kept docs:search')).toBeInTheDocument()
    expect(await later()).toHaveAttribute('aria-checked', 'false')
  })

  it('says when the choice was not saved', async () => {
    grants.mockResolvedValue(answer({}))
    setLater.mockRejectedValue(new Error('no'))
    wrap(<ToolList />)
    fireEvent.click(await later())
    expect(await screen.findByText('pages.overview.mcpTab.ask_later_failed')).toBeInTheDocument()
    expect(await later()).toHaveAttribute('aria-checked', 'false')
  })

  it('asks for no second try when the choice was saved and only its answer was lost', async () => {
    grants.mockResolvedValue(answer({}))
    setLater.mockImplementation(async () => {
      grants.mockResolvedValue(answer({ askLater: true, agentAllows: ['lookup'] }))
      throw new Error('lost')
    })
    wrap(<ToolList />)
    fireEvent.click(await later())
    // The rejected save stays busy until the list is read again; only then can its notice show.
    await waitFor(() => {
      const toggle = screen.getByRole('switch', { name: 'pages.overview.mcpTab.ask_later' })
      expect(toggle).toHaveAttribute('aria-checked', 'true')
      expect(toggle).not.toHaveAttribute('aria-busy', 'true')
    }, { timeout: 5000 })
    expect(screen.queryByText('pages.overview.mcpTab.ask_later_failed')).toBeNull()
  })

  it('is not offered where the page does not decide it, and is locked while the server is off', async () => {
    grants.mockResolvedValue(answer({ askLater: null }))
    const view = wrap(<ToolList />)
    await waitFor(() => expect(optionOf('lookup', 'always')).toBeEnabled())
    expect(screen.queryByTestId('mcp-later-tools')).toBeNull()
    view.unmount()
    grants.mockResolvedValue(answer({}))
    wrap(<ToolList locked />)
    expect(await later()).toHaveAttribute('aria-disabled', 'true')
  })
})
