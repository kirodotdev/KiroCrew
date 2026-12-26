/**
 * The MCP tool list's per-tool "Always allow" toggle and the approval card's
 * "Always allow this tool" row. Both read only server facts: the grant list and
 * refusal code from `/api/security/tool-grants`, and the card's
 * `always_allow_tool_ref`. `i18nT` is mocked to the key so assertions pin keys.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { useEffect, type ReactElement } from 'react'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import { useAppDispatch } from '../../store'
import { useToolApproval } from '../../components/chat-input/approval'
import { McpStagedEditsProvider, useSetMcpStagedEdits } from '../connections/mcpStagedEditsContext'
import { setGatewayConnected, __resetGatewayConnectedForTests } from '../../utils/errorReport'
import type { McpServer } from '../../types'

const { grants, setGrant, approveSlot, ownerOk } = vi.hoisted(() => ({ grants: vi.fn(), setGrant: vi.fn(), approveSlot: vi.fn(), ownerOk: vi.fn() }))

vi.mock('../../api/client', () => ({
  api: {
    mcpToolGrants: (...a: unknown[]) => grants(...a),
    mcpToolGrantSet: (...a: unknown[]) => setGrant(...a),
    approveChatSlot: (...a: unknown[]) => approveSlot(...a),
    sharedCrewCapabilities: vi.fn().mockResolvedValue(null),
    sharedCrewMode: vi.fn().mockResolvedValue(null),
    sharedCrewPeople: vi.fn().mockResolvedValue(null),
    sharedCrewViewer: vi.fn().mockResolvedValue(null),
    viewerOwnerOk: () => ownerOk(),
    // A teammate's list: the Settings security writes stay the owner's, a tool grant does not.
    viewerOwnerOnlyActions: async () => ['security_policy.write'],
  },
}))

vi.mock('../../i18n/t', async importOriginal => {
  const orig = await importOriginal<typeof import('../../i18n/t')>()
  // The count line's numbers are the assertion, so that one key keeps them.
  return { ...orig, i18nT: (key: string, opts?: { on?: string; total?: string }) =>
    key === 'pages.overview.mcpTab.always_allow_on_count' ? `${key} ${opts?.on}/${opts?.total}` : key }
})

import McpToolAlwaysAllow, { McpOtherToolGrants, McpToolGrantsCount, McpToolGrantsNote, toolGrantRef } from './McpToolAlwaysAllow'
import TrustDropdown from '../../components/TrustDropdown'
import McpToolsPanel from './McpToolsPanel'

const wrap = (node: ReactElement) => renderWithProviders(node, { queryDefaults: { staleTime: Infinity } })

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

// Every test starts as the owner's tab; one test says otherwise for itself.
beforeEach(() => { ownerOk.mockReset(); ownerOk.mockResolvedValue(null) })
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
    const view = renderWithProviders(<><ApprovalProbe /><McpToolAlwaysAllow server="notes" tool="lookup" /></>, {
      store, queryDefaults: { staleTime: Infinity },
    })
    view.queryClient.setQueryData(['mcp-tool-grants', 'calendar'], { grants: [] })
    await waitFor(() => expect(screen.getByRole('switch')).not.toHaveAttribute('aria-disabled', 'true'))
    expect(screen.getByRole('switch')).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(screen.getByRole('button', { name: /always_allow_this_tool/ }))
    await waitFor(() => expect(approveSlot).toHaveBeenCalledWith('slot-1', 'always_allow_tool', expect.objectContaining({ pattern: '@notes/lookup' })))
    await waitFor(() => expect(screen.getByRole('switch')).toHaveAttribute('aria-checked', 'true'))
    expect(view.queryClient.getQueryState(['mcp-tool-grants', 'calendar'])?.isInvalidated).toBe(true)
  })
})

describe('McpToolAlwaysAllow', () => {
  beforeEach(() => { grants.mockReset(); setGrant.mockReset() })

  it('lets a Shared Crew teammate write a tool grant, as the owner does', async () => {
    ownerOk.mockResolvedValue(false)
    grantServer(['@notes/search'])
    wrap(<><McpToolAlwaysAllow server="notes" tool="lookup" /><McpOtherToolGrants servers={[]} listsTools={() => false} /></>)
    await waitFor(() => expect(screen.getAllByRole('switch')).toHaveLength(2))
    const [lookup, other] = screen.getAllByRole('switch')
    await waitFor(() => expect(lookup).not.toHaveAttribute('aria-disabled', 'true'))
    expect(other).not.toHaveAttribute('aria-disabled', 'true')
    expect(screen.queryByText('sharedCrew.owner_only')).toBeNull()
    fireEvent.click(lookup)
    await waitFor(() => expect(setGrant).toHaveBeenCalledWith('@notes/lookup', true))
  })

  it('turns the grant on with the exact @server/tool ref', async () => {
    grantServer([])
    wrap(<McpToolAlwaysAllow server="notes" tool="lookup" />)
    const sw = await screen.findByRole('switch')
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled', 'true'))
    expect(sw).toHaveAttribute('aria-checked', 'false')
    // Off: the switch keeps its name, its words keep their slot but are hidden,
    // and hover names it (#42050).
    expect(sw).toHaveAccessibleName('pages.overview.mcpTab.always_allow')
    expect(screen.getByText('pages.overview.mcpTab.always_allow')).toHaveClass('invisible')
    expect(sw.parentElement).toHaveAttribute('title', 'pages.overview.mcpTab.always_allow')
    fireEvent.click(sw)
    await waitFor(() => expect(setGrant).toHaveBeenCalledWith('@notes/lookup', true))
    await waitFor(() => expect(screen.getByRole('switch')).toHaveAttribute('aria-checked', 'true'))
    expect(screen.getByText('pages.overview.mcpTab.always_allow')).not.toHaveClass('invisible')
    expect(screen.getByRole('switch').parentElement).not.toHaveAttribute('title')
  })

  it('counts the listed tools that are always allowed (#42050)', async () => {
    grants.mockResolvedValue({ grants: [{ ref: '@notes/LOOKUP' }, { ref: '@notes/unlisted' }], server: 'notes', refusal: '' })
    // `a*b` can form no grant, so it shows no switch and is not counted.
    wrap(<McpToolGrantsCount server="notes" tools={['lookup', 'search', 'a*b']} />)
    expect(await screen.findByTestId('mcp-always-allow-count')).toHaveTextContent('pages.overview.mcpTab.always_allow_on_count 1/2')
  })

  it('shows no count when a refusal disables every switch and none is on, and keeps it when one is on (#42050)', async () => {
    grants.mockResolvedValue({ grants: [], server: 'notes', refusal: 'asks_every_time' })
    const first = wrap(<McpToolGrantsCount server="notes" tools={['lookup']} />)
    // Settled first, so the absence is the component's answer, not a pending read.
    await waitFor(() => expect(first.queryClient.getQueryState(['mcp-tool-grants', 'notes'])?.status).toBe('success'))
    expect(screen.queryByTestId('mcp-always-allow-count')).toBeNull()
    first.unmount()
    grants.mockResolvedValue({ grants: [{ ref: '@notes/lookup' }], server: 'notes', refusal: 'set_elsewhere' })
    wrap(<McpToolGrantsCount server="notes" tools={['lookup']} />)
    expect(await screen.findByTestId('mcp-always-allow-count')).toHaveTextContent('pages.overview.mcpTab.always_allow_on_count 1/1')
  })

  const panel = (props: Partial<Parameters<typeof McpToolsPanel>[0]> = {}) => (
    <McpToolsPanel
      id="p" labelledBy="" server="notes" tools={['lookup', 'search', 'gone', 'staged']}
      disabledTools={['gone']} pendingTools={{ staged: false }} serverOff={false} locked={false}
      notice={null} onToggleTool={() => {}} {...props}
    />
  )

  it('the panel counts only its enabled tools: a disabled or staged-off tool with a grant is left out (#42050)', async () => {
    grants.mockResolvedValue({ grants: [{ ref: '@notes/lookup' }, { ref: '@notes/gone' }, { ref: '@notes/staged' }], server: 'notes', refusal: '' })
    wrap(panel())
    expect(await screen.findByTestId('mcp-always-allow-count')).toHaveTextContent('pages.overview.mcpTab.always_allow_on_count 1/2')
  })

  it('the panel shows no count line on a server that is off (#42050)', async () => {
    grants.mockResolvedValue({ grants: [{ ref: '@notes/lookup' }], server: 'notes', refusal: '' })
    wrap(panel({ serverOff: true }))
    await waitFor(() => expect(grants).toHaveBeenCalledWith('notes'))
    expect(await screen.findByRole('button', { name: 'lookup' })).toBeInTheDocument()
    expect(screen.queryByTestId('mcp-always-allow-count')).toBeNull()
    expect(screen.queryByRole('switch')).toBeNull()
  })

  it('an off tool keeps its granted switch in its own tool list, not in the list below (#53711)', async () => {
    grantServer(['@notes/lookup', '@notes/gone', '@notes/staged'])
    const notes = { name: 'notes', enabled: true, tools: ['lookup', 'search', 'gone', 'staged'], disabledTools: ['gone'] } as unknown as McpServer
    // `search` is staged off with no grant: it shows no switch.
    const view = wrap(<>
      {panel({ pendingTools: { staged: false, search: false } })}
      <McpOtherToolGrants servers={[notes]} listsTools={() => true} />
    </>)
    const switchOf = (tool: string) => within(screen.getByRole('button', { name: tool }).parentElement!).queryByRole('switch')
    await waitFor(() => expect(view.queryClient.getQueryState(['mcp-tool-grants', ''])?.status).toBe('success'))
    await waitFor(() => expect(switchOf('staged')).toHaveAttribute('aria-checked', 'true'))
    expect(screen.getAllByRole('switch')).toHaveLength(3)
    expect(switchOf('lookup')).toHaveAttribute('aria-checked', 'true')
    expect(switchOf('gone')).toHaveAttribute('aria-checked', 'true')
    expect(switchOf('search')).toBeNull()
    // Every switch names only the grant; an off tool says it is off in its own words.
    const toolOffOf = (tool: string) => within(screen.getByRole('button', { name: tool }).parentElement!).queryByText('pages.overview.mcpTab.always_allow_tool_off')
    expect(switchOf('lookup')).toHaveAccessibleName('pages.overview.mcpTab.always_allow')
    expect(switchOf('gone')).toHaveAccessibleName('pages.overview.mcpTab.always_allow')
    expect(switchOf('staged')).toHaveAccessibleName('pages.overview.mcpTab.always_allow')
    expect(toolOffOf('gone')).toBeInTheDocument()
    expect(toolOffOf('staged')).toBeInTheDocument()
    expect(toolOffOf('lookup')).toBeNull()
    expect(screen.queryByTestId('mcp-other-tool-grants')).toBeNull()
    const staged = switchOf('staged')!
    staged.focus()
    fireEvent.click(staged)
    await waitFor(() => expect(setGrant).toHaveBeenCalledWith('@notes/staged', false))
    await waitFor(() => expect(staged).toHaveAttribute('aria-checked', 'false'))
    expect(staged).toBeInTheDocument()
    expect(switchOf('staged')).toBe(staged)
    expect(toolOffOf('staged')).toBeInTheDocument()
    expect(staged).toHaveFocus()
    expect(screen.queryByTestId('mcp-other-tool-grants')).toBeNull()
  })

  it.each(['@notes/lookup', '@notes/LOOKUP', '@NOTES/Lookup'])('turns an existing grant %s off', async ref => {
    grantServer([ref])
    wrap(<McpToolAlwaysAllow server="notes" tool="lookup" />)
    const sw = await screen.findByRole('switch')
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
    expect(sw).toHaveAccessibleDescription('pages.overview.mcpTab.always_allow_undo')
    expect(screen.getByText('pages.overview.mcpTab.always_allow_undo')).not.toHaveClass('sr-only')
    fireEvent.click(sw)
    await waitFor(() => expect(setGrant).toHaveBeenCalledWith('@notes/lookup', false))
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
  })

  it('is disabled with the readable reason when the server refuses', async () => {
    grants.mockResolvedValue({ grants: [], server: 'notes', refusal: 'asks_every_time' })
    wrap(<><McpToolGrantsNote server="notes" /><McpToolAlwaysAllow server="notes" tool="lookup" /></>)
    expect(await screen.findByTestId('mcp-always-allow-refusal')).toHaveTextContent(
      'pages.overview.mcpTab.always_allow_refused_asks_every_time')
    expect(screen.getByRole('switch')).toHaveAttribute('aria-disabled', 'true')
  })

  it('does not offer revocation of a grant controlled by the overlay', async () => {
    grants.mockResolvedValue({ grants: [{ ref: '@notes/lookup' }], server: 'notes', refusal: 'set_elsewhere' })
    wrap(<><McpToolGrantsNote server="notes" /><McpToolAlwaysAllow server="notes" tool="lookup" /></>)
    const sw = screen.getByRole('switch')
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
    expect(sw).toHaveAttribute('aria-disabled', 'true')
    expect(sw).toHaveAccessibleDescription('pages.overview.mcpTab.always_allow_refused_set_elsewhere')
    fireEvent.click(sw)
    expect(setGrant).not.toHaveBeenCalled()
  })

  it('still lets an operator revoke a base grant when new grants require confirmation', async () => {
    grantServer(['@notes/lookup'], 'asks_every_time')
    wrap(<McpToolAlwaysAllow server="notes" tool="lookup" />)
    const sw = screen.getByRole('switch')
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
    expect(sw).not.toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(sw)
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
  })

  it.each([false, true])('shows a query error and protects staged MCP edits=%s', async staged => {
    setGatewayConnected(true)
    grants.mockRejectedValue(new Error('grant list unavailable'))
    wrap(<McpStagedEditsProvider>
      {staged && <StagedEdits />}
      <McpToolGrantsNote server="notes" />
      <McpToolAlwaysAllow server="notes" tool="lookup" />
    </McpStagedEditsProvider>)
    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent('grant list unavailable')
    expect(screen.getByRole('switch')).toHaveAttribute('aria-disabled', 'true')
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
      <McpToolGrantsNote server="notes" />
      <McpToolAlwaysAllow server="notes" tool="lookup" />
    </McpStagedEditsProvider>)
    await waitFor(() => expect(screen.getByRole('switch')).not.toHaveAttribute('aria-disabled', 'true'))
    fireEvent.click(screen.getByRole('switch'))
    const notice = await screen.findByRole('alert')
    expect(notice).toHaveTextContent('pages.overview.mcpTab.always_allow_failed')
    const handoff = within(notice).queryByRole('button', { name: 'components.askAgent.ask_the_agent' })
    if (staged) {
      expect(handoff).not.toBeInTheDocument()
      expect(notice).toHaveTextContent('pages.mcpManagement.handoff_hint_staged_edits')
    } else expect(handoff).toBeInTheDocument()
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
    // alpha is off, so once granted only the other list offers its switch.
    const view = wrap(<>
      <McpToolAlwaysAllow server="alpha" tool="t1" />
      <McpOtherToolGrants servers={[{ ...alpha, enabled: false }]} listsTools={() => true} />
    </>)
    const alphaSwitch = screen.getByRole('switch')
    await waitFor(() => expect(alphaSwitch).not.toHaveAttribute('aria-disabled', 'true'))
    await waitFor(() => expect(view.queryClient.getQueryState(['mcp-tool-grants', ''])?.status).toBe('success'))
    expect(screen.queryByTestId('mcp-other-tool-grants')).toBeNull()
    const reads = grants.mock.calls.length
    fireEvent.click(alphaSwitch)
    const other = await screen.findByTestId('mcp-other-tool-grants')
    expect(other).toHaveTextContent('@alpha/t1')
    fireEvent.click(within(other).getByRole('switch'))
    await waitFor(() => expect(setGrant).toHaveBeenCalledWith('@alpha/t1', false))
    await waitFor(() => expect(alphaSwitch).toHaveAttribute('aria-checked', 'false'))
    expect(grants.mock.calls.length).toBeGreaterThan(reads)
  })

  it('a reply that lands after a later write does not undo that write', async () => {
    const server = grantServer([])
    const releaseLookup = server.hold('@notes/lookup')
    wrap(<><McpToolAlwaysAllow server="notes" tool="lookup" /><McpToolAlwaysAllow server="notes" tool="search" /></>)
    const [lookup, search] = screen.getAllByRole('switch')
    await waitFor(() => expect(lookup).not.toHaveAttribute('aria-disabled', 'true'))
    fireEvent.click(lookup)
    await waitFor(() => expect(lookup).toHaveAttribute('aria-busy', 'true'))
    // The later write is answered first; the held one then replies with its older list.
    fireEvent.click(search)
    await waitFor(() => expect(search).toHaveAttribute('aria-checked', 'true'))
    await waitFor(() => expect(search).not.toHaveAttribute('aria-busy'))
    releaseLookup()
    await waitFor(() => expect(lookup).not.toHaveAttribute('aria-busy'))
    expect(server.refs()).toEqual(['@notes/lookup', '@notes/search'])
    await waitFor(() => expect(search).toHaveAttribute('aria-checked', 'true'))
    expect(lookup).toHaveAttribute('aria-checked', 'true')
  })

  it('offers nothing for a name that is not one exact tool', () => {
    expect(toolGrantRef('notes', 'look*')).toBe('')
    expect(toolGrantRef('a/b', 'x')).toBe('')
    expect(toolGrantRef('notes', 'lookup')).toBe('@notes/lookup')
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
