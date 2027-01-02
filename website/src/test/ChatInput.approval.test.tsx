import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'

vi.mock("@radix-ui/react-dropdown-menu", async () => await import("./__mocks__/@radix-ui/react-dropdown-menu"))
vi.mock("@radix-ui/react-popover", async () => await import("./__mocks__/@radix-ui/react-popover"))
// The card draws the command through a lazily loaded code view. Its chunk
// would finish loading in whichever test runs next, so the plain text view
// that the real one shows while it loads stands in for it.
vi.mock('../pierre', async () => {
  const actual = await vi.importActual<typeof import('../pierre')>('../pierre')
  const { PlainCodeFallback } = await vi.importActual<typeof import('../pierre/PlainCodeFallback')>('../pierre/PlainCodeFallback')
  return { ...actual, PierreCode: ({ file }: { file: { contents: string } }) => <PlainCodeFallback text={file.contents} /> }
})

import { act, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import ChatInput from '../components/ChatInput'
import { api, ApiError } from '../api/client'
import { i18nT } from '../i18n/t'
import backendPhrases from '../lib/backendPhrases.json'
import { queryPendingApprovalAction } from '../pages/chat/composerFocus'
import { sseSubagentPending, sseSubagentSpawn, sseSubagentTool } from '../store/chatSlice'
import type { RootState } from '../store'
import { reconcileGoneSubagent, sseChatMessage } from '../store/chatSlice'
import { registerToolPill } from '../store/toolPillRegistry'
import { NATIVE, spawnTarget, defaultProps, rejectVia, barControls, expectTrustHeldDisabled, openTrust, rowLabel, chooseDuration, clickTrustRow, trustAllTools, stateWithApproval } from './approvalCardFixtures'

vi.mock('../api/client', () => {
  // Declared INSIDE the factory: vi.mock is hoisted above module-level
  // declarations, so a top-level class here would be a TDZ error.
  //
  // Must be a real class: ChatInput narrows the rejection with
  // `err instanceof ApiError` to tell an orphaned approval (404) from a
  // genuine transport failure. A bare object stub makes that check false.
  class MockApiError extends Error {
    readonly status: number
    readonly body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  }
  return {
    api: {
      resolveApproval: vi.fn(() => Promise.resolve({})),
      decideApproval: vi.fn(() => Promise.resolve({})),
      approveChatSlot: vi.fn(() => Promise.resolve({})),
      spawnList: vi.fn(() => Promise.resolve({ agents: [] })),
      // The soft-confirm card's Always allow writes Settings first.
      setSoftConfirmRow: vi.fn(() => Promise.resolve({ rows: [] })),
      addSoftConfirmAllow: vi.fn(() => Promise.resolve({ rows: [] })),
      // A personal Crew by default: no Shared Crew capability is reported.
      sharedCrewCapabilities: vi.fn(() => Promise.resolve(null)),
      sharedCrewMode: vi.fn(() => Promise.resolve(null)),
      sharedCrewPeople: vi.fn(() => Promise.resolve(null)),
      sharedCrewViewer: vi.fn(() => Promise.resolve(null)),
    },
    ApiError: MockApiError,
  }
})

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.sharedCrewCapabilities).mockResolvedValue(null as never)
  vi.mocked(api.sharedCrewMode).mockResolvedValue(null as never)
  vi.mocked(api.sharedCrewPeople).mockResolvedValue(null as never)
})

describe('ChatInput approval flow', () => {
  it('shows approval bar when pending approval exists', async () => {
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    await waitFor(() => expect(screen.getByText(/Waiting for approval/)).toBeInTheDocument())
  })

  it('shows Allow once button', () => {
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(screen.getByText('Allow once')).toBeInTheDocument()
  })

  it('shows Trust dropdown button', () => {
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(screen.getByRole('button', { name: 'Trust' })).toBeEnabled()
    // A card that can take Trust needs no line explaining its absence.
  })

  it.each([
    ['wake_shared_crew', 'while the Shared Crew preview is on, and someone else may have written in this chat'],
    ['wake_outside_turn', 'the job may have come from outside your own messages'],
    ['a_rule_this_build_does_not_know', ''],
  ])('says why the chat mode did not answer a job wake: %s', (reason, text) => {
    const state = stateWithApproval()
    Object.assign(state.chat!.messages[1].meta!, { mode_set_aside: reason })
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
    if (text) expect(screen.getByTestId('mode-set-aside')).toHaveTextContent(text)
    else expect(screen.queryByTestId('mode-set-aside')).toBeNull()
  })

  it('keeps the tool label readable on a narrow row, so the buttons wrap below it (#47111)', () => {
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    const row = screen.getByTestId('approval-actions-row')
    expect(row).toHaveClass('flex-wrap')
    // The label is the card's heading, on its own row above the buttons, so
    // they never squeeze it; with no floor it would shrink beside the status
    // pill on a phone, so it wraps under the pill instead.
    const title = screen.getByTestId('approval-title')
    expect(row.contains(title)).toBe(false)
    expect(title.parentElement).toHaveClass('min-w-[9rem]')
  })

  // Ported from main's ApprovalActions (#51756, #51850): a cloud command that
  // cannot be undone is held with Allow once, Always allow and Reject, and no
  // Trust; a deny-rule override keeps its own actions.
  const softConfirmCard = (extra: Record<string, unknown> = {}) => {
    const state = stateWithApproval()
    Object.assign(state.chat!.messages[1].meta!, { soft_confirm: 'aws-s3-rm-rb', soft_confirm_why: 'Deletes the bucket.', soft_confirm_always: '1', ...extra })
    return createTestStore(state)
  }

  it('a soft-confirm card offers Allow once, Always allow and Reject, with its warning and no Trust', async () => {
    renderWithProviders(<ChatInput {...defaultProps} />, { store: softConfirmCard() })
    const row = screen.getByTestId('approval-actions-row')
    expect(within(row).getByTestId('soft-confirm-allow-once')).toHaveTextContent('Allow once')
    expect(within(row).getByTestId('soft-confirm-always')).toBeInTheDocument()
    expect(within(row).getByRole('button', { name: 'Reject' })).toBeInTheDocument()
    expect(within(row).queryByRole('button', { name: 'Trust' })).toBeNull()
    // Not the filled control the focus chord lands on: never one keystroke from running.
    expect(row.querySelector('[data-approval-primary]')).toBeNull()
    expect(screen.getByTestId('soft-confirm-why')).toHaveTextContent('Deletes the bucket.')
    // The A1 hint points at the mode picker, which does not cover this card.
    expect(screen.queryByText('Tired of confirming every step?')).toBeNull()
    fireEvent.click(within(row).getByTestId('soft-confirm-allow-once'))
    expect(api.decideApproval).toHaveBeenCalledWith(expect.objectContaining({ id: 'ap-123' }), 'approve', expect.stringMatching(/^r_/))
    // The answer lands: the one-shot receipt shows at once, and the card fades out on its own clock.
    expect(await screen.findByTestId('approval-receipt')).toHaveTextContent('Allowed once')
    await waitFor(() => expect(screen.queryByTestId('approval-actions-row')).toBeNull())
  })

  it.each([
    ['aws ec2', 'Allow for this session: all aws ec2 commands'],
    ['aws ec2\nlimit:git push', 'Allow for this session: all aws ec2 commands and git push'],
  ])('names every scope a yes covers for the session (%j), and leaves no "Allowed once" receipt', async (covers, name) => {
    renderWithProviders(<ChatInput {...defaultProps} />, { store: softConfirmCard({ session_allow: covers }) })
    const allow = screen.getByTestId('soft-confirm-allow-once')
    expect(allow.textContent).toBe(name)
    expect(screen.getByTestId('soft-confirm-warning')).not.toHaveTextContent('Allow once')
    fireEvent.click(allow)
    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledWith(expect.objectContaining({ id: 'ap-123', scope: 'session' }), 'approve', expect.stringMatching(/^r_/)))
    await waitFor(() => expect(screen.queryByTestId('approval-actions-row')).toBeNull())
    expect(document.body.textContent).not.toContain('Allowed once')
  })

  it.each([
    ['1', 'Allow for this session'],
    ['1\nlimit:its rule to ask before a build', 'Allow for this session: its rule to ask before a build'],
  ])('an ordinary card whose yes covers its kind says so on its primary button (%j), beside a Trust it does not need', (covers, name) => {
    const state = stateWithApproval()
    // The server offers no standing grant on such a card (`_note_session_scope`).
    for (const field of ['trust_grantable', 'trust_command_grantable', 'trust_base_grantable', 'is_read_only']) delete state.chat!.messages[1].meta![field]
    Object.assign(state.chat!.messages[1].meta!, { session_allow: covers })
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
    expect(screen.getByRole('button', { name })).toHaveAttribute('data-approval-primary')
    expect(screen.queryByRole('button', { name: 'Allow once' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Trust' })).toHaveAccessibleDescription('Not needed: allowing this already covers the session.')
  })

  it('an Always allow tier on a soft-confirm card approves the call with no "Allowed once" receipt', async () => {
    // The tier saved a standing allow (or turned the rule off) before the call
    // was approved, so a line saying it asks again next time would be false.
    renderWithProviders(<ChatInput {...defaultProps} />, { store: softConfirmCard({ soft_confirm_rule: 'aws s3 rb', session_allow: 'aws s3' }) })
    fireEvent.click(screen.getByTestId('soft-confirm-always'))
    fireEvent.click(await screen.findByTestId('soft-confirm-always-rule'))
    // What was saved is the standing answer, so the approve itself covers this one call.
    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledWith(expect.not.objectContaining({ scope: 'session' }), 'approve', expect.stringMatching(/^r_/)))
    await act(async () => { await Promise.resolve() })
    expect(screen.queryByTestId('approval-receipt')).not.toBeInTheDocument()
    expect(document.body.textContent).not.toContain('Allowed once')
  })

  it('a soft-confirm card that is also a deny-rule override keeps the override actions', () => {
    renderWithProviders(<ChatInput {...defaultProps} />, { store: softConfirmCard({ deny_override_rule: 'aws-destructive-s3-rb', deny_override_command: 'ls /tmp' }) })
    expect(screen.queryByTestId('soft-confirm-always')).toBeNull()
    expect(screen.queryByTestId('soft-confirm-allow-once')).toBeNull()
    expect(screen.queryByTestId('soft-confirm-warning')).toBeNull()
    expect(screen.getByTestId('deny-override-trigger')).toBeInTheDocument()
  })

  it('draws hidden characters in the approval card\'s heading and command as their code', () => {
    // Built with fromCodePoint so this file holds no live control itself.
    const rlo = String.fromCodePoint(0x202e)
    const command = `echo hi #${rlo} x`
    const state = stateWithApproval()
    const row = (state.chat as unknown as { messages: { content: string; meta: Record<string, unknown> }[] }).messages[1]
    row.content = `Running: ${command}`
    Object.assign(row.meta, { tool_input: JSON.stringify({ command }), tool_title: row.content, full_command: command, base_command: 'echo' })
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
    const card = screen.getByTestId('approval-card')
    expect(screen.getByTestId('approval-title').textContent).toContain('echo hi #[U+202E] x')
    expect(screen.getByTestId('approval-command').textContent).toBe('echo hi #[U+202E] x')
    expect(card.textContent).not.toContain(rlo)
  })

  it('offers both rejection tiers behind ONE Reject trigger', () => {
    // The row is already at the count AUTOSDE's max-two-buttons-per-row exempts
    // as pre-existing, so a second rejection BUTTON would breach the cap.
    // Both tiers therefore live in the dropdown, and the row does not grow.
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(screen.queryByRole('button', { name: 'Reject once' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Reject all' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Reject' }))
    const items = screen.getAllByRole('menuitem').map(b => b.textContent || '')
    expect(items.some(x => x.startsWith('Reject once'))).toBe(true)
    expect(items.some(x => x.startsWith('Reject all'))).toBe(true)
  })

  it('a coordinator card is decided by its own target and offers no slot-scoped Trust', async () => {
    // The same id under the coordinator: the card names the record's instance,
    // so the decide reaches that request and never the runner's under the id.
    const state = stateWithApproval()
    const row = (state.chat!.messages as unknown as { meta: Record<string, unknown> }[])[1]
    const target = { origin: 'coordinator', id: 'ap-123', slot: 'slot-1', instance: 'inst-123' }
    row.meta = { ...row.meta, mid: undefined, registry: 'coordinator', approval_target: target }
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
    expectTrustHeldDisabled()
    // Withheld as for any unattended source on the base: no extra line.
    expect(screen.queryByTestId('approval-trust-unavailable')).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('Allow once'))
    await waitFor(() => {
      expect(api.decideApproval).toHaveBeenCalledWith(target, 'approve', expect.stringMatching(/^r_/))
    })
    expect(api.approveChatSlot).not.toHaveBeenCalled()
  })

  it('keeps Reject, Trust and Allow once in one order on a sub-agent request (#34971)', () => {
    // A sub-agent's request is a coordinator card, which takes no standing
    // grant. Without the held slot Reject would sit where Trust sits on every
    // other bar, one reflex click from Allow once.
    const { unmount } = renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(stateWithApproval()) })
    const mainBar = barControls()
    unmount()
    const state = stateWithApproval()
    const row = (state.chat!.messages as unknown as { meta: Record<string, unknown> }[])[1]
    row.meta = { ...row.meta, mid: undefined, registry: 'coordinator', approval_target: { origin: 'coordinator', id: 'ap-123', slot: 'slot-1', instance: 'inst-123' } }
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
    expect(barControls()).toEqual(mainBar)
    const trust = screen.getByRole('button', { name: 'Trust' })
    expect(trust).toBeDisabled()
    expect(trust).toHaveAccessibleDescription('Trust is not available for this request. Allow it once or reject it.')
    // The approve chord's probe still lands on Allow once.
    expect(queryPendingApprovalAction()).toBe(screen.getByRole('button', { name: 'Allow once' }))
  })

  it('after a takeover, Allow once settles the replacement and leaves the replaced row stale', async () => {
    // Request A's row was retired as stale when B took its id over; the bar
    // shows B. The decision names B, so A's row must not read as approved.
    const state = stateWithApproval()
    const messages = state.chat!.messages as unknown as { role: string; content: string; meta: Record<string, unknown> }[]
    const target = (instance: string) => ({ origin: 'coordinator', id: 'ap-123', slot: 'slot-1', instance })
    const rowA = messages[1]
    rowA.meta = { ...rowA.meta, mid: undefined, registry: 'coordinator', approval_target: target('inst-a'), resolved: 'stale' }
    messages.push({ ...rowA, meta: { ...rowA.meta, approval_target: target('inst-b'), resolved: undefined, tool_call_id: 'tc-2' } })
    const store = createTestStore(state)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByText('Allow once'))
    await waitFor(() => {
      expect(api.decideApproval).toHaveBeenCalledWith(target('inst-b'), 'approve', expect.stringMatching(/^r_/))
    })
    await waitFor(() => expect(store.getState().chat.messages[2].meta!.resolved).toBe('approved'))
    expect(store.getState().chat.messages[1].meta!.resolved).toBe('stale')
  })

  it('a card that names no request sends nothing and says it is no longer pending', async () => {
    const state = stateWithApproval()
    const row = (state.chat!.messages as unknown as { meta: Record<string, unknown> }[])[1]
    row.meta = { ...row.meta, mid: undefined }
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
    fireEvent.click(screen.getByText('Allow once'))
    await waitFor(() => {
      expect(screen.getByRole('status')).toHaveTextContent(i18nT('components.approvalCard.approval_no_longer_pending'))
    })
    expect(screen.queryByTestId('approval-decision-error')).toBeNull()
    expect(api.decideApproval).not.toHaveBeenCalled()
    expect(api.approveChatSlot).not.toHaveBeenCalled()
  })

  it('Allow once calls decideApproval with approve', async () => {
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByText('Allow once'))
    await waitFor(() => {
      expect(api.decideApproval).toHaveBeenCalledWith(NATIVE, 'approve', expect.stringMatching(/^r_/))
    })
    expect(api.approveChatSlot).not.toHaveBeenCalled()
  })

  it('Allow once on a card row decides on the slot route with that row', async () => {
    // Request ids recur across sessions: the decide must not reach another
    // session's request that holds the same id.
    const state = stateWithApproval()
    const card = (state.chat!.messages as { meta?: Record<string, unknown> }[])[1]
    card.meta = { ...card.meta, mid: 'mid-7' }
    const store = createTestStore(state)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByText('Allow once'))
    await waitFor(() => {
      expect(api.decideApproval).toHaveBeenCalledWith({ ...NATIVE, mid: 'mid-7' }, 'approve', expect.stringMatching(/^r_/))
    })
    expect(api.resolveApproval).not.toHaveBeenCalled()
  })

  it('a reason typed in the reject menu travels with the rejection only where the server takes one', async () => {
    const state = stateWithApproval()
    const card = (state.chat!.messages as { meta?: Record<string, unknown> }[])[1]
    card.meta = { ...card.meta, mid: 'mid-7', rejection_reason_accepted: '1' }
    const store = createTestStore(state)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: 'Reject' }))
    const box = screen.getByRole('textbox', { name: i18nT('components.rejectDropdown.reason_placeholder') })
    fireEvent.change(box, { target: { value: '  edit b.py instead ' } })
    fireEvent.click(screen.getAllByRole('menuitem').find(b => b.textContent?.startsWith('Reject once'))!)
    await waitFor(() => {
      expect(api.approveChatSlot).toHaveBeenCalledWith('slot-1', 'rejected_once', {
        request_id: 'ap-123', response_id: expect.stringMatching(/^r_/), origin: 'native', request_mid: 'mid-7',
        reason: 'edit b.py instead',
      })
    })
  })

  it('a reason typed for one card row does not reach a replacement row reusing its id', async () => {
    const state = stateWithApproval()
    const card = (state.chat!.messages as { meta?: Record<string, unknown> }[])[1]
    card.meta = { ...card.meta, mid: 'mid-1', rejection_reason_accepted: '1' }
    const store = createTestStore(state)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: 'Reject' }))
    const name = i18nT('components.rejectDropdown.reason_placeholder')
    fireEvent.change(screen.getByRole('textbox', { name }), { target: { value: 'for the first row' } })
    // A replacement request reuses the id with a new card row while the menu is open.
    const first = store.getState().chat.messages.find(m => m.meta?.mid === 'mid-1')!
    act(() => {
      store.dispatch(sseChatMessage({ slot: 'slot-1', role: 'permission', content: first.content, meta: { ...first.meta, mid: 'mid-2' } }))
    })
    fireEvent.click(screen.getByRole('button', { name: 'Reject' }))
    expect(await screen.findByRole('textbox', { name })).toHaveValue('')
  })

  it('the reject menu asks for no reason when the server takes none', () => {
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: 'Reject' }))
    expect(screen.queryByRole('textbox', { name: i18nT('components.rejectDropdown.reason_placeholder') })).not.toBeInTheDocument()
  })

  it('a coordinator card that names no target sends no bare-id decide', async () => {
    const state = stateWithApproval()
    const card = (state.chat!.messages as { meta?: Record<string, unknown> }[])[1]
    card.meta = { ...card.meta, mid: 'mid-7', registry: 'coordinator' }
    const store = createTestStore(state)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    rejectVia('Reject once')
    await waitFor(() => expect(store.getState().chat.messages.find(m => m.meta?.mid === 'mid-7')?.meta?.resolved).toBe('stale'))
    expect(api.resolveApproval).not.toHaveBeenCalled()
    expect(api.decideApproval).not.toHaveBeenCalled()
    expect(api.approveChatSlot).not.toHaveBeenCalled()
  })

  it.each([
    ['Reject all', 'reject'],
    ['Reject once', 'reject_once'],
  ])('%s calls decideApproval with %s', async (label, decision) => {
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    rejectVia(label as 'Reject once' | 'Reject all')
    await waitFor(() => {
      expect(api.decideApproval).toHaveBeenCalledWith(NATIVE, decision, expect.stringMatching(/^r_/))
    })
    expect(api.approveChatSlot).not.toHaveBeenCalled()
  })

  it('heads the card with the request\'s own description, and falls back to the label without one', () => {
    // The permission row carries the agent's one-line purpose only sometimes.
    const state = stateWithApproval()
    state.chat!.messages[1].meta!.tool_purpose = 'List the temp directory'
    const first = renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
    expect(screen.getByTestId('approval-title')).toHaveTextContent('List the temp directory')
    // Prose in the body face; the command is the only thing set in mono.
    expect(screen.getByTestId('approval-title').className).toContain('font-body')
    expect(screen.getByTestId('approval-title').className).not.toContain('font-mono')
    first.unmount()
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(stateWithApproval()) })
    const title = screen.getByTestId('approval-title').textContent ?? ''
    expect(title).not.toBe('')
    expect(title).not.toContain('List the temp directory')
  })

  it('names the kind of request, and marks a read-only one', () => {
    const first = renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(stateWithApproval()) })
    expect(screen.getByTestId('approval-kind')).toHaveTextContent('Shell command')
    expect(screen.getByTestId('approval-read-only')).toHaveTextContent('Read-only')
    first.unmount()
    const state = stateWithApproval()
    const msg = state.chat!.messages[1]
    msg.content = 'post_message'
    msg.meta = { ...msg.meta, is_shell: '', is_read_only: '', tool_name: 'post_message', mcp_server: 'slack-mcp', tool_input: '{"channel":"#team"}', full_command: undefined, base_command: undefined, trust_command_grantable: undefined, trust_base_grantable: undefined }
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
    expect(screen.getByTestId('approval-kind')).toHaveTextContent('MCP tool · slack-mcp')
    expect(screen.queryByTestId('approval-read-only')).not.toBeInTheDocument()
    // No grantable command, so no command box: the tool's arguments show instead.
    expect(screen.queryByTestId('approval-command')).not.toBeInTheDocument()
    expect(screen.getByTestId('approval-input')).toHaveTextContent('#team')
  })

  it.each([
    ['simplified', '', true], ['raw', '', false], ['raw, of a request the gateway could not verify', backendPhrases.unverifiedChildPrefix, false],
  ] as const)('titles a Computer Use call by what it does and where, with the tool named under it: %s names', (_how, warning, simplified) => {
    if (!simplified) {
      localStorage.setItem('mc-chat-config', JSON.stringify({ simplifiedToolNames: false }))
      onTestFinished(() => localStorage.removeItem('mc-chat-config'))
    }
    const state = stateWithApproval()
    const msg = state.chat!.messages[1]
    msg.content = `Tool: ${warning}@kirocrew-computer/computer_set_value`
    msg.meta = { ...msg.meta, is_shell: '', is_read_only: '', tool_name: 'computer_set_value', mcp_server: 'kirocrew-computer', computer_control: 'Date', tool_input: '{"app":"TextEdit","element_index":4,"value":"3"}', full_command: undefined, base_command: undefined, trust_command_grantable: undefined, trust_base_grantable: undefined }
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
    expect(screen.getByText(`${warning}Fill in "Date" in TextEdit`)).toBeInTheDocument()
    expect(screen.queryByText('Computer set value')).not.toBeInTheDocument()
    expect(screen.getByText('computer_set_value')).toBeInTheDocument()
    expect(screen.getByTestId('approval-input')).toHaveTextContent('value')
  })

  it.each([['', 'Update the date', 'Fill in a field in TextEdit, button or field not named: Tidy up'], [backendPhrases.unverifiedChildPrefix, `${backendPhrases.unverifiedChildPrefix}Fill in a field in TextEdit, button or field not named: Tidy up`, 'Update the date']])(
    'keeps a Computer Use call and the gateway\'s warning (%s) beside the agent\'s own words, the warning first', (warning, heading, under) => {
      const state = stateWithApproval()
      const msg = state.chat!.messages[1]
      msg.content = `Tool: ${warning}Tidy up`
      msg.meta = { ...msg.meta, is_shell: '', tool_name: 'computer_set_value', mcp_server: 'kirocrew-computer', tool_purpose: 'Update the date', tool_input: '{"app":"TextEdit","element_index":4,"value":"3"}', full_command: undefined, base_command: undefined }
      renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
      expect(screen.getByText(heading)).toBeInTheDocument()
      expect(screen.getByTestId('approval-purpose')).toHaveTextContent(under)
    })

  it.each([['a command that is called like one', { is_shell: '1' }], ['a tool name that is no text', { is_shell: '', tool_name: 7 }]])('a card stands, with its own title, for %s', (_what, meta) => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ simplifiedToolNames: false }))
    onTestFinished(() => localStorage.removeItem('mc-chat-config'))
    const state = stateWithApproval()
    const msg = state.chat!.messages[1]
    msg.content = meta.is_shell ? 'mcp__kirocrew-computer__computer_list_apps' : 'Tidy up'
    msg.meta = { ...msg.meta, tool_input: '', full_command: undefined, base_command: undefined, ...meta }
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
    expect(screen.getByTestId('approval-card')).toHaveTextContent(msg.content!)
    expect(screen.queryByText('Look at open apps')).not.toBeInTheDocument()
  })

  it('opens with a status pill where the lock was', async () => {
    const { container } = renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(stateWithApproval()) })
    const pill = screen.getByText('Waiting for approval')
    expect(container.querySelector('svg.lucide-lock')).toBeNull()
    // Its dot holds still. A motion element carries an inline style, but only from
    // its first frame on.
    const dot = pill.querySelector('.bg-current')!
    await act(async () => { for (let i = 0; i < 3; i++) await new Promise(requestAnimationFrame) })
    expect(dot.getAttribute('style')).toBeNull()
    expect(dot.className).not.toContain('animate-')
  })

  it('Allow once is the primary control and the chord\'s landing spot, and grants nothing standing', async () => {
    // A trust grant stays two deliberate clicks away inside its own menu: the
    // control Enter lands on after the focus-approval chord only allows once.
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(stateWithApproval()) })
    const allow = screen.getByRole('button', { name: 'Allow once' })
    expect(queryPendingApprovalAction()).toBe(allow)
    expect(allow).toHaveAttribute('data-approval-primary')
    expect(barControls().at(-1)).toBe('Allow once')
    fireEvent.click(allow)
    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledWith(NATIVE, 'approve', expect.stringMatching(/^r_/)))
    expect(api.approveChatSlot).not.toHaveBeenCalled()
  })

  it('Trust reads calls approveChatSlot for read-only commands', async () => {
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    // Trust-reads is a tier inside the one Trust dropdown, not a fourth button
    // on the row: `max-two-buttons-per-row` grandfathers three controls there
    // and forbids a fourth.
    openTrust()
    clickTrustRow('Read-only commands')
    await waitFor(() => {
      expect(api.approveChatSlot).toHaveBeenCalledWith(
        'slot-1', 'trust_reads', { response_id: expect.stringMatching(/^r_/), request_id: 'ap-123', origin: 'native', request_mid: 'mid-123' }
      )
    })
  })

  it('keeps the card open and says why when chats are still loading', async () => {
    vi.mocked(api.approveChatSlot).mockRejectedValueOnce(
      new ApiError(409, 'refused', JSON.stringify({ code: 'session_loading' })),
    )
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    openTrust()
    clickTrustRow('Read-only commands')
    await waitFor(() => {
      expect(api.approveChatSlot).toHaveBeenCalled()
    })
    await waitFor(() => {
      expect(screen.getByText(i18nT('components.approvalModePicker.chats_loading'))).toBeInTheDocument()
    })
    expect(screen.getByRole('button', { name: 'Allow once' })).toBeEnabled()
  })

  it.each([
    ['Allow once', () => fireEvent.click(screen.getByRole('button', { name: 'Allow once' }))],
    ['Reject', () => rejectVia('Reject once')],
  ])('tells %s on a loading chat to try again, not to pick a mode', async (_name, press) => {
    vi.mocked(api.decideApproval).mockRejectedValueOnce(
      new ApiError(409, 'refused', JSON.stringify({ code: 'session_loading' })),
    )
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    press()
    expect(await screen.findByText('Chats are still loading. Try again in a moment.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Allow once' })).toBeEnabled()
  })

  it('keeps the approval row at three controls for a read-only command', () => {
    // The row that would have grown to four: Reject, Trust reads, Trust,
    // Allow once. Every standing grant lives in the dropdown instead.
    const store = createTestStore(stateWithApproval())
    const { container } = renderWithProviders(<ChatInput {...defaultProps} />, { store })
    const row = screen.getByRole('button', { name: 'Allow once' }).parentElement!
    expect(row.querySelectorAll('button')).toHaveLength(3)
    expect(container).toBeTruthy()
  })

  it('does not show approval bar without pending approval', () => {
    const store = createTestStore({
      chat: { activeSlot: 'slot-1', messages: [{ role: 'user', content: 'hi' }], toolLog: [], slotStatusDetail: {} } as unknown as RootState['chat'],
      dashboard: { slots: [{ key: 'slot-1', messages: 1, running: true, pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }], approvalMode: 'normal', connected: true, channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null } as unknown as RootState['dashboard'],
    })
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(screen.queryByText(/Waiting for approval/)).not.toBeInTheDocument()
  })

  it('shows Trust reads only for read-only commands', () => {
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(openTrust().map(b => b.textContent)).toContain('Read-only commands')
  })

  it('hides Trust reads for non-read-only commands', () => {
    const state = stateWithApproval()
    state.chat!.messages[1].meta!.is_read_only = ''
    const store = createTestStore(state)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(openTrust().map(b => b.textContent)).not.toContain('Read-only commands')
  })

  // #5486: with no slot to grant on, the Trust affordances are WITHHELD rather
  // than quietly resolved through the one-shot endpoint. `api.approveChatSlot`
  // is slot-scoped, so a Trust click used to fall through to
  // `api.resolveApproval` — which has no trust verb — running the tool once
  // while the composer reported a standing grant. Same fail-closed rule as
  // #5400 on the spawn card and #5434 on the collapsed tool row: offer only
  // trust verbs the resolve path honors. The mapping that performed the
  // downgrade is pinned separately in ChatInput.trustOneShot.test.tsx.
  //
  // `activeSlot: null` reaches this through `useSlotId`'s global fallback; a
  // `<SlotProvider slotId={null}>` cell (an intentionally empty pane) reaches
  // the same predicate through the provider branch.
  it('withholds the Trust dropdown when there is no slot to grant on (#5486)', () => {
    const state = stateWithApproval()
    state.chat!.activeSlot = null
    const store = createTestStore(state)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expectTrustHeldDisabled()
    // Withholding the trust tier must not take the approval bar with it: the
    // decisions the one-shot endpoint CAN honor are still offered.
    expect(screen.getByText('Allow once')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Reject' })).toBeInTheDocument()
  })

  it('withholds Trust reads when there is no slot to grant on (#5486)', () => {
    const state = stateWithApproval()
    state.chat!.activeSlot = null
    const store = createTestStore(state)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    // is_read_only is '1' in this fixture, so the button renders whenever the
    // gate allows it — its absence here is the gate, not a missing precondition.
    expect(screen.queryByText('Trust read-only commands')).not.toBeInTheDocument()
  })

  it('handles API error gracefully without crashing', async () => {
    vi.mocked(api.decideApproval).mockRejectedValueOnce(new Error('network'))
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByText('Allow once'))
    // Should not throw — error is caught internally
    await waitFor(() => {
      expect(api.decideApproval).toHaveBeenCalled()
    })
  })

  it('handles approveChatSlot error gracefully', async () => {
    vi.mocked(api.approveChatSlot).mockRejectedValueOnce(new Error('network'))
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    trustAllTools()
    // Should not throw
    await waitFor(() => {
      expect(api.approveChatSlot).toHaveBeenCalled()
    })
  })

  it('shows the whole command on the card, once, from the first frame', () => {
    // No ghost and no settle guard between the request and its command: the
    // card states the command itself, whether or not the transcript's row for
    // the call is in view.
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(screen.getByTestId('approval-command')).toHaveTextContent('ls /tmp')
    // A shell call's input is its command, so it is not printed a second time.
    expect(screen.queryByTestId('approval-input')).not.toBeInTheDocument()
  })

  it('a first-use AWS card keeps its text beside the choices, with its tool row in view or with none', () => {
    const text = 'First use of this AWS account and role\nAccount: 000000000000\nRole: MadeUpVerifyRole'
    const withMeta = (extra: Record<string, unknown>) => {
      const state = stateWithApproval()
      const row = (state.chat!.messages as unknown as { meta: Record<string, unknown> }[])[1]
      row.meta = { ...row.meta, tool_input: text, ...extra }
      return createTestStore(state)
    }
    // The call's own row is on screen. This card states its request whether
    // or not that row is in view, so the text shows with or without the flag.
    const pill = document.createElement('button')
    pill.getBoundingClientRect = () => ({ top: 100, bottom: 120 }) as DOMRect
    const unregister = registerToolPill('tc-1', pill)
    try {
      const plain = renderWithProviders(<ChatInput {...defaultProps} />, { store: withMeta({}) })
      expect(screen.getByRole('button', { name: 'Allow once' })).toBeInTheDocument()
      expect(screen.getByTestId('approval-input')).toHaveTextContent(/Account: 000000000000\s+Role: MadeUpVerifyRole/)
      plain.unmount()
      const own = renderWithProviders(<ChatInput {...defaultProps} />, { store: withMeta({ aws_first_use: '1' }) })
      expect(screen.getByRole('button', { name: 'Allow once' })).toBeInTheDocument()
      expect(screen.getByTestId('approval-input')).toHaveTextContent(/Account: 000000000000\s+Role: MadeUpVerifyRole/)
      own.unmount()
    } finally {
      unregister()
    }
    // A sub-agent's card: a coordinator row, which names no tool row at all.
    const target = { origin: 'coordinator', id: 'ap-123', slot: 'slot-1', instance: 'inst-123' }
    renderWithProviders(<ChatInput {...defaultProps} />, {
      store: withMeta({ aws_first_use: '1', mid: undefined, tool_call_id: undefined, registry: 'coordinator', approval_target: target }),
    })
    expect(screen.getByRole('button', { name: 'Allow once' })).toBeInTheDocument()
    expect(screen.getByTestId('approval-input')).toHaveTextContent(/Account: 000000000000\s+Role: MadeUpVerifyRole/)
  })

  it('still shows what else a shell call carries beside its command', () => {
    // A working directory changes what the command does, so it stays on the
    // card; the command itself is not repeated there.
    const state = stateWithApproval()
    state.chat!.messages[1].meta!.tool_input = JSON.stringify({ command: 'ls /tmp', working_dir: '/srv/app' })
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
    const extra = screen.getByTestId('approval-input')
    expect(extra).toHaveTextContent('working_dir')
    expect(extra).toHaveTextContent('/srv/app')
    expect(extra).not.toHaveTextContent('ls /tmp')
  })

  it('keeps a field whose value happens to equal the command', () => {
    // `make` in a `make` directory: the directory is not the command, and it
    // picks which Makefile runs, so it must stay on the card.
    const state = stateWithApproval()
    Object.assign(state.chat!.messages[1].meta!, { tool_input: JSON.stringify({ command: 'make', cwd: 'make' }), full_command: 'make', base_command: 'make' })
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
    expect(screen.getByTestId('approval-command')).toHaveTextContent('make')
    const extra = screen.getByTestId('approval-input')
    expect(extra).toHaveTextContent('cwd')
    expect(extra).not.toHaveTextContent('command')
  })

  it('shows shell input it cannot split, unless it is only the command', () => {
    const state = stateWithApproval()
    state.chat!.messages[1].meta!.tool_input = 'ls /tmp; then something else'
    const first = renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
    expect(screen.getByTestId('approval-input')).toHaveTextContent('then something else')
    first.unmount()
    const only = stateWithApproval()
    only.chat!.messages[1].meta!.tool_input = 'ls /tmp'
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(only) })
    expect(screen.queryByTestId('approval-input')).not.toBeInTheDocument()
  })

  it('shows the exact command whole on the card and in the exact-command row', () => {
    // The exact-command grant is a string match: the string Allow once runs and
    // the one the row grants are each readable where they are chosen, whole,
    // with runs of spaces intact.
    const cmd = 'grep "a  b" /tmp/' + 'x'.repeat(300) + '/end'
    const state = stateWithApproval()
    const msg = state.chat!.messages[1]
    msg.meta = { ...msg.meta, tool_input: JSON.stringify({ command: cmd }), full_command: cmd, base_command: 'grep' }
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
    const shown = screen.getByTestId('approval-command')
    expect(shown.textContent).toBe(cmd)
    expect(shown.className).toContain('whitespace-pre-wrap')
    expect(shown.className).not.toContain('truncate')
    const rows = openTrust()
    const exact = rows.find(b => rowLabel(b) === 'This exact command')!
    const inRow = exact.querySelector('[data-testid="trust-command-full"]')!
    expect(inRow.textContent).toBe(cmd)
    expect(inRow.className).toContain('whitespace-pre-wrap')
  })

  it('uses approvalBaseCommand for TrustDropdown base option', () => {
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(openTrust().some(b => b.textContent === 'Any ls command')).toBe(true)
  })

  it('chat surface offers every trust tier for a read-only shell command (regression guard)', () => {
    // The channels surface deliberately drops the command-scoped tiers
    // (hasCommand={false}); the chat surface must keep every tier — a future
    // change must not silently strip trust_command / trust_base here (#4421).
    // One row per scope, because this fixture is also read-only, under the
    // three lifetimes the two command-scoped rows take.
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(openTrust().map(rowLabel)).toEqual([
      'This exact command',   // trust_command
      'Any ls command',       // trust_base
      'Read-only commands',   // trust_reads
      'All tools',            // trust
    ])
    expect(screen.getAllByRole('menuitemradio').map(b => b.getAttribute('aria-checked'))).toEqual(['false', 'false', 'true'])
  })

  it('uses the server shell flag instead of the display title', () => {
    const state = stateWithApproval()
    state.chat!.messages[1].meta!.tool_title = 'harmless display title'
    const store = createTestStore(state)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    // Should show base command option (only for shell)
    expect(openTrust().some(b => /^Any .+ command/.test(b.textContent ?? ''))).toBe(true)
  })

  it('non-shell tool hides base command option', () => {
    const state = stateWithApproval()
    const msg = state.chat!.messages[1]
    msg.meta!.tool_title = 'TaskeiGetTask'
    msg.meta!.is_shell = ''
    msg.meta!.full_command = 'TaskeiGetTask'
    msg.meta!.base_command = 'TaskeiGetTask'
    msg.content = 'TaskeiGetTask'
    const store = createTestStore(state)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    const rows = openTrust()
    // Match the base tier's whole shape, not the bare word "commands": the
    // read-only tier also says "commands", so a substring test would pass
    // whatever the base tier does.
    expect(rows.some(b => /^Any .+ command/.test(b.textContent || ''))).toBe(false)
    // Any tool but a shell command is trusted by the scope the server names.
    expect(rows.some(b => b.textContent === 'TaskeiGetTask')).toBe(true)
  })

  it('names a file write\'s grant by its tool and file, never as this exact call', async () => {
    // The row sends the seconds left to the end chosen a moment ago: a frozen
    // clock keeps that the whole hour, however slowly the test runs.
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(2026, 0, 15, 10, 0, 0))
    onTestFinished(() => { vi.useRealTimers() })
    // The server keys this grant on the tool and the one file, whatever the
    // content written, so the row must not promise only this call's content.
    const state = stateWithApproval()
    const msg = state.chat!.messages[1]
    msg.content = 'fs_write'
    msg.meta = { ...msg.meta, is_shell: '', is_read_only: '', tool_name: 'fs_write', tool_input: '{"path":"/work/config.json","text":"a=1"}', full_command: 'fs_write /work/config.json', base_command: undefined, trust_base_grantable: undefined }
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
    const texts = openTrust().map(b => b.textContent)
    expect(texts).toContain('fs_write /work/config.json')
    expect(texts.some(t => t?.includes('exact'))).toBe(false)
    chooseDuration('1 hour')
    clickTrustRow('fs_write /work/config.json')
    await waitFor(() => {
      expect(api.approveChatSlot).toHaveBeenCalledWith(
        'slot-1', 'trust_command', { response_id: expect.stringMatching(/^r_/), request_id: 'ap-123', origin: 'native', request_mid: 'mid-123', pattern: 'fs_write /work/config.json', ttl_seconds: 3600 }
      )
    })
  })

  /** A browser call's card whose command grant is a site grant of *cls*. */
  function browserCard(cls: 'read' | 'act') {
    const state = stateWithApproval()
    const meta = state.chat!.messages[1].meta!
    Object.assign(meta, {
      tool_input: '{"op":"click","args":{"ref":"e3"}}',
      tool_title: 'Drive browser',
      is_shell: '',
      is_read_only: '',
      full_command: 'www.example.com',
      browser_trust_class: cls,
    })
    delete meta.base_command
    delete meta.trust_base_grantable
    return state
  }

  it('words a browser site grant by site and class, beside Trust all tools', () => {
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(browserCard('act')) })
    fireEvent.click(screen.getByText('Trust'))
    // The grant rows; the pending call the menu prints first grants nothing.
    const rows = screen.getAllByRole('menuitem').filter(b => b.dataset.testid !== 'trust-pending-call').map(b => b.textContent || '')
    expect(rows[0]).toBe('Trust reading, clicking, typing and uploading on www.example.com until this chat ends')
    // A site grant has one lifetime: no hour or midnight row for it.
    expect(rows.filter(r => r.endsWith(' on www.example.com until this chat ends'))).toHaveLength(1)
    expect(rows).toContain('Trust all tools until this chat ends')
    // Still one Trust control on the bar: no fourth button.
    expect(barControls()).toEqual(['Reject', 'Trust', 'Allow once'])
  })

  it('sends a read site grant as the command tier, for the session', async () => {
    renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(browserCard('read')) })
    fireEvent.click(screen.getByText('Trust'))
    const row = screen.getAllByRole('menuitem').find(b => b.textContent === 'Trust reading pages on www.example.com until this chat ends')!
    fireEvent.click(row)
    await waitFor(() => {
      expect(api.approveChatSlot).toHaveBeenCalledWith(
        'slot-1', 'trust_command', { response_id: expect.stringMatching(/^r_/), request_id: 'ap-123', origin: 'native', request_mid: 'mid-123', pattern: 'www.example.com' }
      )
    })
  })

  it('keeps the session tier when the server cannot prove a command scope', () => {
    // A redacted or uncanonicalizable command withholds the tiers that NAME
    // that command. The session grant names none, so it stays: the whole menu
    // used to vanish here and a plain `cd` card offered allow-once only.
    const state = stateWithApproval()
    const meta = state.chat!.messages[1].meta!
    delete meta.trust_command_grantable
    delete meta.trust_base_grantable
    delete meta.full_command
    delete meta.base_command
    // The reported card was a `cd`, which is not read-only; a read-only one
    // would also carry the reads tier and blur what this test pins.
    meta.is_read_only = ''
    const store = createTestStore(state)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    // One tier means no menu: the control carries the tier's own label, so the
    // scope is on the thing the user clicks.
    expect(screen.queryByRole('button', { name: 'Trust' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Trust all tools until this chat ends' })).toBeInTheDocument()
    expect(screen.queryByRole('menuitem')).not.toBeInTheDocument()
  })

  it('offers only the reads tier when a read-only card carries no grant proof', () => {
    // trust_reads needs no server-side scope proof, so it survives. The
    // session tier does need one and is withheld: offering it would name a
    // decision the endpoint refuses.
    const state = stateWithApproval()
    const meta = state.chat!.messages[1].meta!
    delete meta.trust_command_grantable
    delete meta.trust_base_grantable
    delete meta.trust_grantable
    const store = createTestStore(state)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(screen.queryByRole('button', { name: 'Trust' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Trust read-only commands' })).toBeInTheDocument()
    expect(screen.queryByRole('menuitem')).not.toBeInTheDocument()
  })

  it('offers no Trust grant when the card carries no grant proof at all', () => {
    const state = stateWithApproval()
    const meta = state.chat!.messages[1].meta!
    delete meta.trust_command_grantable
    delete meta.trust_base_grantable
    delete meta.trust_grantable
    meta.is_read_only = ''
    const store = createTestStore(state)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expectTrustHeldDisabled()
    expect(screen.getByRole('button', { name: 'Allow once' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Reject' })).toBeInTheDocument()
  })
})

/**
 * Orphaned approval cards: the backend no longer holds a future for the id
 * (turn stopped / timed out / process replaced), so it answers 404. The card
 * must clear instead of lingering on screen with every button dead.
 */
describe('ChatInput with several open approvals', () => {
  it('leaves the first card in place when a second request arrives, and counts them', async () => {
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(screen.queryByTestId('approval-position')).not.toBeInTheDocument()
    const button = screen.getByText('Allow once')
    act(() => {
      store.dispatch(sseChatMessage({ slot: 'slot-1', role: 'permission', content: 'Running: rm -r dir_two', meta: { approval_id: 'ap-two', mid: 'mid-two', tool_input: '{"command":"rm -r dir_two"}', full_command: 'rm -r dir_two', base_command: 'rm', tool_call_id: 'tc-two' } }))
    })
    expect(screen.getByTestId('approval-position')).toHaveTextContent('1 of 2')
    expect(screen.getByText('Allow once')).toBe(button)
    expect(screen.getByTestId('approval-card')).not.toHaveTextContent('dir_two')
    fireEvent.click(button)
    await waitFor(() => expect(screen.getByTestId('approval-card')).toHaveTextContent('dir_two'))
    expect(screen.queryByTestId('approval-position')).not.toBeInTheDocument()
  })
})

describe('ChatInput orphaned approval (404)', () => {
  const notFound = () => new ApiError(404, 'no pending approval')

  it('clears the approval bar when Trust 404s', async () => {
    vi.mocked(api.approveChatSlot).mockRejectedValueOnce(notFound())
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    trustAllTools()
    await waitFor(() => {
      expect(screen.queryByText('Allow once')).not.toBeInTheDocument()
    })
    expect(store.getState().chat.messages[1].meta!.resolved).toBe('stale')
  })

  it('a lost race adopts the winner and names who answered in a shared Crew', async () => {
    // The Shared Crew preview on and a teammate joined: names show only then.
    vi.mocked(api.sharedCrewCapabilities).mockResolvedValue({ attribution: 'available', shared_crew_preview: true } as never)
    vi.mocked(api.sharedCrewMode).mockResolvedValue({ schema_version: 1, mode: 'network', crew_id: 'c1' } as never)
    vi.mocked(api.sharedCrewPeople).mockResolvedValue({ schema_version: 1, directory: { state: 'unavailable' }, people: [{ principal: { id: 'p_b', kind: 'human', display: { name: 'Bob', login: '', captured_at: null } }, sources: ['observed'], is_viewer: false }] } as never)
    const winner = {
      decision_id: 'approval-state:ap-123', kind: 'approval', session_key: 's1', state: 'resolved', revision: 2,
      initiator: { id: 'p_a', kind: 'human', display: { name: 'Alice', login: '', captured_at: null } },
      responder: { id: 'p_b', kind: 'human', display: { name: 'Bob', login: '', captured_at: null } },
      outcome: 'rejected', resolved_at: 10,
    }
    vi.mocked(api.decideApproval).mockRejectedValueOnce(
      new ApiError(409, 'already answered', JSON.stringify({ code: 'already_resolved', decision: winner })),
    )
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    // The approval bar reads capabilities, then the Crew mode, before it can
    // name anyone: wait for the mode read before clicking.
    await waitFor(() => expect(api.sharedCrewMode).toHaveBeenCalled(), { timeout: 5000 })
    await act(async () => {})
    fireEvent.click(screen.getByText('Allow once'))
    await waitFor(() => {
      expect(screen.getByRole('status')).toHaveTextContent('Bob rejected')
    })
    expect(store.getState().chat.messages[1].meta!.resolved).toBe('rejected')
  })

  it('a lost race in a personal Crew says it was settled, naming no one', async () => {
    const winner = {
      decision_id: 'approval-state:ap-123', kind: 'approval', session_key: 's1', state: 'resolved', revision: 2,
      initiator: { id: 'p_l', kind: 'human', display: { name: 'local-app', login: '', captured_at: null } },
      responder: { id: 'p_l', kind: 'human', display: { name: 'local-app', login: '', captured_at: null } },
      outcome: 'rejected', resolved_at: 10,
    }
    vi.mocked(api.decideApproval).mockRejectedValueOnce(
      new ApiError(409, 'already answered', JSON.stringify({ code: 'already_resolved', decision: winner })),
    )
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByText('Allow once'))
    await waitFor(() => {
      expect(screen.getByRole('status')).toHaveTextContent('Already rejected elsewhere')
    })
    expect(screen.getByRole('status').className).toMatch(/\bglass-thick\b.*\bglass-warn\b/)
    expect(screen.queryByText(/local-app/)).toBeNull()
    expect(store.getState().chat.messages[1].meta!.resolved).toBe('rejected')
  })

  it('a late lost-race reply settles only the clicked row, not a newer request with the same id', async () => {
    const winner = {
      decision_id: 'approval-state:ap-123', kind: 'approval', session_key: 's1', state: 'resolved', revision: 2,
      initiator: { id: 'p_a', kind: 'human', display: { name: 'Alice', login: '', captured_at: null } },
      responder: { id: 'p_b', kind: 'human', display: { name: 'Bob', login: '', captured_at: null } },
      outcome: 'approved', resolved_at: 10,
    }
    let reject: (e: unknown) => void = () => {}
    vi.mocked(api.decideApproval).mockImplementationOnce(() => new Promise((_, r) => { reject = r }))
    const base = stateWithApproval()
    const first = base.chat!.messages[1]
    const store = createTestStore({ ...base, chat: { ...base.chat!, messages: [base.chat!.messages[0], { ...first, meta: { ...first.meta, mid: 'm-old' } }] } })
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByText('Allow once'))
    // A replacement process asks again under the same approval id.
    act(() => { store.dispatch({ type: 'chat/appendMessage', payload: { role: 'permission', content: 'Running: ls /tmp', meta: { ...first.meta, mid: 'm-new' } } }) })
    expect(store.getState().chat.messages.filter(m => m.meta?.approval_id === 'ap-123')).toHaveLength(2)
    reject(new ApiError(409, 'already answered', JSON.stringify({ code: 'already_resolved', decision: winner })))
    await waitFor(() => expect(store.getState().chat.messages.find(m => m.meta?.mid === 'm-old')?.meta?.resolved).toBe('approved'))
    expect(store.getState().chat.messages.find(m => m.meta?.mid === 'm-new')?.meta?.resolved).toBeUndefined()
  })

  it('clears the approval bar when Allow once 404s', async () => {
    vi.mocked(api.decideApproval).mockRejectedValueOnce(notFound())
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByText('Allow once'))
    await waitFor(() => {
      expect(screen.queryByText('Allow once')).not.toBeInTheDocument()
    })
  })

  it('explains why the click did nothing instead of failing silently', async () => {
    vi.mocked(api.decideApproval).mockRejectedValueOnce(notFound())
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    rejectVia('Reject all')
    await waitFor(() => {
      expect(screen.getByRole('status')).toHaveTextContent(/expired/i)
    })
  })

  it('a 404 on a row-scoped Allow once retires only the clicked row, not a newer one reusing its id', async () => {
    let rejectCall: (e: unknown) => void = () => {}
    vi.mocked(api.decideApproval).mockImplementationOnce(() => new Promise((_res, rej) => { rejectCall = rej }))
    const state = stateWithApproval()
    const card = (state.chat!.messages as { meta?: Record<string, unknown> }[])[1]
    card.meta = { ...card.meta, mid: 'mid-1' }
    const store = createTestStore(state)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByText('Allow once'))
    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledTimes(1))
    // A replacement request reuses the id with a new card row before the reply.
    const first = store.getState().chat.messages.find(m => m.meta?.mid === 'mid-1')!
    act(() => { store.dispatch(sseChatMessage({ slot: 'slot-1', role: 'permission', content: first.content, meta: { ...first.meta, mid: 'mid-2' } })) })
    rejectCall(notFound())
    await waitFor(() => {
      const rows = store.getState().chat.messages.filter(m => m.meta?.approval_id === 'ap-123')
      expect(rows.find(m => m.meta?.mid === 'mid-1')?.meta?.resolved).toBe('stale')
    })
    const replacement = store.getState().chat.messages.find(m => m.meta?.mid === 'mid-2')
    expect(replacement).toBeTruthy()
    expect(replacement?.meta?.resolved).toBeUndefined()
  })

  it('keeps the bar up on a non-404 failure so the user can retry', async () => {
    vi.mocked(api.decideApproval).mockRejectedValueOnce(new ApiError(503, 'busy'))
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByText('Allow once'))
    await waitFor(() => {
      // A rejected decision submit is an error surface (ErrorNotice, role=alert),
      // distinct from the role=status copy an EXPIRED approval gets above.
      expect(screen.getByTestId('approval-decision-error')).toBeInTheDocument()
    })
    expect(screen.getByTestId('approval-decision-error')).toHaveAttribute('role', 'alert')
    // On its own thick danger pane, so the transcript under the dock does not
    // show through; nested, so the notice draws no second box on it.
    const pane = screen.getByTestId('approval-decision-error').parentElement!
    expect(pane.className).toMatch(/\bglass-thick\b.*\bglass-danger\b/)
    expect(screen.getByTestId('approval-decision-error').className).not.toContain('rounded-lg')
    // A transient server error is not evidence the approval is gone — the
    // buttons must remain live rather than dismissing a still-valid request.
    expect(screen.getByText('Allow once')).toBeInTheDocument()
    expect(store.getState().chat.messages[1].meta!.resolved).toBeUndefined()
  })
})

function stateWithPendingSpawn(count = 1): Partial<RootState> {
  const subagents: Record<string, unknown> = {}
  for (let i = 1; i <= count; i++) {
    subagents[`a${i}`] = {
      id: `a${i}`, task: `task ${i}`, agent: '', status: 'pending',
      streaming: '', lastTool: '', startedAt: Date.now(), elapsed: 0,
      approval_id: `spawn:a${i}`,
      approval_target: spawnTarget(`a${i}`),
    }
  }
  return {
    chat: {
      activeSlot: 'slot-1',
      messages: [{ role: 'user', content: 'go' }],
      toolLog: [],
      subagents,
      slotActivity: {},
      slotStatusDetail: {},
    } as unknown as RootState['chat'],
    dashboard: {
      slots: [{ key: 'slot-1', messages: 1, running: false, pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
      approvalMode: 'normal', connected: true, channelTrusted: false,
      refreshTrigger: 0, unreadSlots: [], updateProgress: null,
    } as unknown as RootState['dashboard'],
  }
}

describe('ChatInput sub-agent spawn-approval banner', () => {
  it('surfaces a top-level banner with inline Approve/Reject when a sub-agent awaits approval', () => {
    const store = createTestStore(stateWithPendingSpawn(1))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(screen.getByText(/1 sub-agent is awaiting your approval to run/)).toBeInTheDocument()
    expect(screen.getByText('Review in panel')).toBeInTheDocument()
    // Inline controls let the user resolve without opening the side panel.
    expect(screen.getByRole('button', { name: /^Approve$/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^Reject$/ })).toBeInTheDocument()
    // A single pending spawn stays a compact one-liner — no per-agent rows.
    expect(screen.queryByRole('button', { name: /^Approve sub-agent:/ })).not.toBeInTheDocument()
  })

  it('pluralizes the count and uses Approve all / Reject all for multiple pending spawns', () => {
    const store = createTestStore(stateWithPendingSpawn(3))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(screen.getByText(/3 sub-agents are awaiting your approval to run/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Approve all/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Reject all/ })).toBeInTheDocument()
  })

  it('renders a per-agent Approve/Reject row for each pending spawn when multiple', () => {
    const store = createTestStore(stateWithPendingSpawn(3))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(screen.getAllByRole('button', { name: /^Approve sub-agent:/ })).toHaveLength(3)
    expect(screen.getAllByRole('button', { name: /^Reject sub-agent:/ })).toHaveLength(3)
    // Each row is labelled with its own task.
    expect(screen.getByRole('button', { name: 'Approve sub-agent: task 2' })).toBeInTheDocument()
  })

  it('clicking a per-agent Approve resolves only that sub-agent', () => {
    const store = createTestStore(stateWithPendingSpawn(3))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: 'Approve sub-agent: task 2' }))
    expect(api.decideApproval).toHaveBeenCalledWith(spawnTarget('a2'), 'approve')
    expect(api.decideApproval).toHaveBeenCalledTimes(1)
    expect(store.getState().chat.subagents.a2.approving).toBe(true)
    expect(store.getState().chat.subagents.a1.approving).toBeFalsy()
  })

  it('clicking a per-agent Reject rejects only that sub-agent', async () => {
    const store = createTestStore(stateWithPendingSpawn(3))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: 'Reject sub-agent: task 3' }))
    expect(api.decideApproval).toHaveBeenCalledWith(spawnTarget('a3'), 'reject')
    expect(api.decideApproval).toHaveBeenCalledTimes(1)
    // The accepted rejection ends that sub-agent's card.
    await waitFor(() => expect(store.getState().chat.subagents.a3.status).toBe('stopped'))
  })

  /**
   * A rejected spawn never runs, so it emits no further spawn/chunk/done
   * stream, and the backend's `approval_resolved` frame carries no slot — so
   * the WS handler that would terminate the card never fires. Without an
   * explicit terminal dispatch the card stays pending+approving and the banner
   * sticks on "Resolving…" forever.
   */
  it('terminates the card after a successful rejection so the banner clears', async () => {
    const store = createTestStore(stateWithPendingSpawn(1))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /^Reject$/ }))
    await waitFor(() => {
      expect(store.getState().chat.subagents.a1.status).toBe('stopped')
    })
    // The person's own no: a stop that says who made it, never an error.
    expect(store.getState().chat.subagents.a1.startRejected).toBe(true)
    expect(store.getState().chat.subagents.a1.error).toBeUndefined()
    // The row shows this catalog sentence, never the raw `rejected` token.
    expect(i18nT('hooks.useWebSocket.approval_rejected')).toBe('The approval was rejected. The request was denied.')
    // No longer pending -> the banner unmounts.
    await waitFor(() => {
      expect(screen.queryByText(/awaiting your approval to run/)).not.toBeInTheDocument()
    })
  })

  it('leaves an approved spawn pending for its own spawn/done stream to resolve', async () => {
    const store = createTestStore(stateWithPendingSpawn(1))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /^Approve$/ }))
    await waitFor(() => {
      expect(api.decideApproval).toHaveBeenCalledWith(spawnTarget('a1'), 'approve')
    })
    // Approval must NOT synthesize a terminal state — the real run reports it.
    expect(store.getState().chat.subagents.a1.status).toBe('pending')
  })

  it('a late 404 from the losing tab leaves a spawn the winning tab already started running', async () => {
    let refuse: (e: unknown) => void = () => {}
    vi.mocked(api.decideApproval).mockReturnValueOnce(new Promise((_res, rej) => { refuse = rej }))
    const store = createTestStore(stateWithPendingSpawn(1))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /^Approve$/ }))
    // The other tab won: its spawn frame marks the card running and the
    // stream starts, before this tab's POST answers.
    act(() => {
      store.dispatch(sseSubagentSpawn({ slot: 'slot-1', id: 'a1', task: 'task 1', agent: 'kirocrew' }))
      store.dispatch(sseSubagentTool({ slot: 'slot-1', id: 'a1', tool: 'shell' }))
    })
    const before = store.getState().chat.subagents.a1
    await act(async () => { refuse(new ApiError(404, 'no pending approval')) })
    const after = store.getState().chat.subagents.a1
    expect(after.status).toBe(before.status)
    expect(after.status).not.toBe('error')
    expect(after.error).toBeUndefined()
    expect(after.streaming).toBe(before.streaming)
  })

  it('a 404 for a request the card no longer names leaves the newer pending card alone', async () => {
    let refuse: (e: unknown) => void = () => {}
    vi.mocked(api.decideApproval).mockReturnValueOnce(new Promise((_res, rej) => { refuse = rej }))
    const store = createTestStore(stateWithPendingSpawn(1))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /^Approve$/ }))
    // A new request under the same spawn id replaces the card before the
    // old request's refusal answers.
    act(() => {
      store.dispatch(sseSubagentPending({ slot: 'slot-1', id: 'a1', task: 'task 1', approval_id: 'spawn:a1', approval_target: { ...spawnTarget('a1'), instance: 'inst-a1-new' } }))
    })
    await act(async () => { refuse(new ApiError(404, 'no pending approval')) })
    expect(store.getState().chat.subagents.a1.status).toBe('pending')
    expect(store.getState().chat.subagents.a1.error).toBeUndefined()
  })

  it('per-agent rejection terminates only the rejected sub-agent', async () => {
    const store = createTestStore(stateWithPendingSpawn(3))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: 'Reject sub-agent: task 2' }))
    await waitFor(() => {
      expect(store.getState().chat.subagents.a2.status).toBe('stopped')
    })
    expect(store.getState().chat.subagents.a1.status).toBe('pending')
    expect(store.getState().chat.subagents.a3.status).toBe('pending')
    // Banner stays up for the two still-pending spawns.
    expect(screen.getByText(/2 sub-agents are awaiting your approval to run/)).toBeInTheDocument()
  })

  it('a per-agent row shows Resolving and hides its buttons while that sub-agent is approving', () => {
    const base = stateWithPendingSpawn(3) as { chat: { subagents: Record<string, { approving?: boolean }> } }
    base.chat.subagents.a2.approving = true
    const store = createTestStore(base as Partial<RootState>)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    // a2's row is resolving; its per-agent buttons are gone, the others remain.
    expect(screen.queryByRole('button', { name: 'Approve sub-agent: task 2' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve sub-agent: task 1' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve sub-agent: task 3' })).toBeInTheDocument()
    expect(screen.getByText(/Resolving/)).toBeInTheDocument()
    // Header bulk controls stay available (not every spawn is resolving).
    expect(screen.getByRole('button', { name: /Approve all/ })).toBeInTheDocument()
  })

  it('clicking Approve resolves the pending spawn via the approvals API', () => {
    const store = createTestStore(stateWithPendingSpawn(1))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /^Approve$/ }))
    expect(api.decideApproval).toHaveBeenCalledWith(spawnTarget('a1'), 'approve')
    // Card is marked resolving so the buttons can't be double-submitted.
    expect(store.getState().chat.subagents.a1.approving).toBe(true)
  })

  it('clicking Reject rejects the pending spawn via the approvals API', async () => {
    const store = createTestStore(stateWithPendingSpawn(1))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /^Reject$/ }))
    expect(api.decideApproval).toHaveBeenCalledWith(spawnTarget('a1'), 'reject')
    // The accepted rejection ends the card.
    await waitFor(() => expect(store.getState().chat.subagents.a1.status).toBe('stopped'))
  })

  it('a press on a spawn that names no request sends nothing and withdraws it as gone', async () => {
    // Nothing live can be decided without a target, so the press takes the
    // same gone verdict a refused one does: the banner withdraws the spawn and
    // says why, and the spawn inventory settles whether it started.
    const base = stateWithPendingSpawn(1) as { chat: { subagents: Record<string, { approval_target?: unknown }> } }
    delete base.chat.subagents.a1.approval_target
    const store = createTestStore(base as Partial<RootState>)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /^Approve$/ }))
    expect(api.decideApproval).not.toHaveBeenCalled()
    expect(store.getState().chat.subagents.a1.approvalGone).toBe('spawn:a1')
    await waitFor(() => expect(screen.queryByText(/awaiting your approval to run/)).not.toBeInTheDocument())
    // Gone is status, not an error (#18203): the composer's status strip.
    const gone = i18nT('components.approvalCard.approval_no_longer_pending')
    expect(screen.queryByTestId('approval-decision-error')).not.toBeInTheDocument()
    expect(screen.queryAllByRole('status').filter(el => el.textContent?.includes(gone))).toHaveLength(1)
  })

  it('a refusal on request A does not hold back a replacement B under the same approval id', async () => {
    vi.mocked(api.decideApproval).mockRejectedValueOnce(new ApiError(404, 'no pending approval'))
    const store = createTestStore(stateWithPendingSpawn(1))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /^Approve$/ }))
    await waitFor(() => expect(screen.queryByTestId('spawn-approval-card')).not.toBeInTheDocument())
    // B replaces A: same approval id, a new instance.
    act(() => {
      store.dispatch(sseSubagentPending({
        slot: 'slot-1', id: 'a1', task: 'task 1', approval_id: 'spawn:a1',
        approval_target: { ...spawnTarget('a1'), instance: 'inst-b' },
      }))
    })
    expect(await screen.findByRole('button', { name: /^Approve$/ })).toBeInTheDocument()
  })

  it('Approve all resolves every pending spawn', () => {
    const store = createTestStore(stateWithPendingSpawn(3))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /Approve all/ }))
    expect(api.decideApproval).toHaveBeenCalledWith(spawnTarget('a1'), 'approve')
    expect(api.decideApproval).toHaveBeenCalledWith(spawnTarget('a2'), 'approve')
    expect(api.decideApproval).toHaveBeenCalledWith(spawnTarget('a3'), 'approve')
    expect(api.decideApproval).toHaveBeenCalledTimes(3)
  })

  it('clicking Review in panel opens the Subagents panel and resolves nothing', () => {
    const store = createTestStore(stateWithPendingSpawn(1))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /Review in panel/ }))
    expect(store.getState().chat.activityTab).toBe('subagents')
    expect(store.getState().chat.activityOpen).toBe(true)
    expect(api.decideApproval).not.toHaveBeenCalled()
  })

  it('shows a Resolving state instead of buttons once all pending spawns are approving', () => {
    const base = stateWithPendingSpawn(1) as { chat: { subagents: Record<string, { approving?: boolean }> } }
    base.chat.subagents.a1.approving = true
    const store = createTestStore(base as Partial<RootState>)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(screen.getByText(/Resolving/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Approve$/ })).not.toBeInTheDocument()
  })

  /** One set of decision buttons on screen at a time: while a tool approval is
   *  also pending, the spawn card keeps its count and the panel link but
   *  withholds its own Approve/Reject and glow, and its line stops pointing at
   *  itself as the thing to approve, so the two panes cannot be taken for one
   *  request (UX review of 21b8e79b and 5932abb3). */
  it('withholds the spawn Approve/Reject and glow while a tool approval is also pending', () => {
    const spawn = stateWithPendingSpawn(2) as { chat: Record<string, unknown> }
    const tool = stateWithApproval() as { chat: { messages: unknown[] }; dashboard: unknown }
    const store = createTestStore({
      chat: { ...spawn.chat, messages: tool.chat.messages },
      dashboard: tool.dashboard,
    } as unknown as Partial<RootState>)
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(screen.getByText('2 sub-agents pending — answer the request below first')).toBeInTheDocument()
    expect(screen.queryByText(/awaiting your approval/)).not.toBeInTheDocument()
    expect(screen.getByText('Review in panel')).toBeInTheDocument()
    // The tool bar's own buttons are the only decision on screen.
    expect(screen.getByText('Allow once')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Approve all$/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Approve sub-agent:/ })).not.toBeInTheDocument()
    expect(screen.getByTestId('spawn-approval-card').className).not.toContain('approval-glow')
    expect(screen.getByTestId('composer-dock').className).toContain('approval-glow')
  })

  it('does not render the banner when there are no pending spawns', () => {
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(screen.queryByText(/awaiting your approval to run/)).not.toBeInTheDocument()
  })

  /**
   * A 404 means the backend holds no future for this approval: it was decided
   * or expired where this client could not see it (a missed frame across a
   * reconnect, a gateway restart). The activity panel already classifies that
   * through `isTerminalApprovalRefusal` (#11180); this banner resolves the SAME
   * id and must not keep offering a retry that can never succeed, silently.
   */
  it('withdraws the banner and says why when the spawn approval is already gone', async () => {
    vi.mocked(api.decideApproval).mockRejectedValueOnce(new ApiError(404, 'not found or expired'))
    const store = createTestStore(stateWithPendingSpawn(1))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /^Approve$/ }))

    await waitFor(() => {
      expect(screen.queryByText(/awaiting your approval to run/)).not.toBeInTheDocument()
    })
    // A gone approval is status, not an error (#18203): the status strip, as the
    // tool path's 404. This banner sent it, so it is the one surface that
    // reports it; the panel shows only neutral liveness.
    const gone = i18nT('components.approvalCard.approval_no_longer_pending')
    expect(screen.queryByTestId('approval-decision-error')).not.toBeInTheDocument()
    expect(screen.queryAllByRole('status').filter(el => el.textContent?.includes(gone))).toHaveLength(1)
    expect(api.decideApproval).toHaveBeenCalledTimes(1)
    // The empty authoritative process inventory retires the card after the
    // controls disappear; it does not survive reconnect as pending.
    await waitFor(() => expect(store.getState().chat.subagents.a1.status).toBe('stopped'))
    expect(store.getState().chat.subagents.a1.approving).toBe(false)
  })

  it('reports a failed liveness read after a gone verdict and leaves the card unresolved', async () => {
    vi.mocked(api.decideApproval).mockRejectedValueOnce(new ApiError(404, 'not found or expired'))
    vi.mocked(api.spawnList).mockRejectedValueOnce(new ApiError(503, 'unavailable'))
    const store = createTestStore(stateWithPendingSpawn(1))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /^Approve$/ }))

    // The rejected reconciliation is observable, as an error notice of its own.
    await waitFor(() => {
      expect(screen.getByTestId('spawn-liveness-error')).toHaveTextContent(
        i18nT('pages.chat.subagentProgressBar.liveness_check_failed'),
      )
    })
    expect(screen.getByTestId('spawn-liveness-error')).toHaveAttribute('role', 'alert')
    expect(screen.getByTestId('spawn-liveness-error').parentElement!.className).toMatch(/\bglass-thick\b.*\bglass-danger\b/)
    // Beside the refusal, not over it: the failed read lands a microtask after
    // the refusal is shown, and one shared notice would leave no surface
    // reporting the refusal this banner sent.
    const gone = i18nT('components.approvalCard.approval_no_longer_pending')
    const goneRows = screen.getAllByRole('status').filter(el => el.textContent?.includes(gone))
    expect(goneRows).toHaveLength(1)
    expect(goneRows[0]).not.toHaveTextContent(
      i18nT('pages.chat.subagentProgressBar.liveness_check_failed'),
    )
    expect(api.spawnList).toHaveBeenCalledTimes(1)
    // A failed read settles nothing: still gone-and-unresolved, never retired,
    // and the stale approval controls do not come back.
    const card = store.getState().chat.subagents.a1
    expect(card.status).toBe('pending')
    expect(card.approvalGone).toBe('spawn:a1')
    expect(screen.queryByRole('button', { name: /^Approve$/ })).not.toBeInTheDocument()
  })

  it('drops the liveness notice once another reader settles the card, keeping the refusal', async () => {
    vi.mocked(api.decideApproval).mockRejectedValueOnce(new ApiError(404, 'not found or expired'))
    vi.mocked(api.spawnList).mockRejectedValueOnce(new ApiError(503, 'unavailable'))
    const store = createTestStore(stateWithPendingSpawn(1))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /^Approve$/ }))
    await waitFor(() => expect(screen.getByTestId('spawn-liveness-error')).toBeInTheDocument())

    // The chip's poll (or the card's re-read) answers: the inventory holds no
    // row, so the card retires and "couldn't check" is no longer true.
    await act(async () => { await store.dispatch(reconcileGoneSubagent({ slot: 'slot-1', id: 'a1', approval_id: 'spawn:a1' })) })
    await waitFor(() => expect(screen.queryByTestId('spawn-liveness-error')).not.toBeInTheDocument())
    expect(store.getState().chat.subagents.a1.status).toBe('stopped')
    const gone = i18nT('components.approvalCard.approval_no_longer_pending')
    expect(screen.getAllByRole('status').filter(el => el.textContent?.includes(gone))).toHaveLength(1)
  })

  it('dismisses the liveness notice on its own, leaving the refusal and the unresolved card', async () => {
    vi.mocked(api.decideApproval).mockRejectedValueOnce(new ApiError(404, 'not found or expired'))
    vi.mocked(api.spawnList).mockRejectedValueOnce(new ApiError(503, 'unavailable'))
    const store = createTestStore(stateWithPendingSpawn(1))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /^Approve$/ }))
    const notice = await screen.findByTestId('spawn-liveness-error')

    fireEvent.click(within(notice).getByRole('button'))
    expect(screen.queryByTestId('spawn-liveness-error')).not.toBeInTheDocument()
    const gone = i18nT('components.approvalCard.approval_no_longer_pending')
    expect(screen.getAllByRole('status').filter(el => el.textContent?.includes(gone))).toHaveLength(1)
    // Dismissing the notice settles nothing: the chip's poll still owns that.
    expect(store.getState().chat.subagents.a1.approvalGone).toBe('spawn:a1')
  })

  it('keeps the buttons and reports the failure after a refusal that is not terminal', async () => {
    vi.mocked(api.decideApproval).mockRejectedValueOnce(new ApiError(500, 'boom'))
    const store = createTestStore(stateWithPendingSpawn(1))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /^Approve$/ }))

    // The decision was not recorded, so the failure is an error surface
    // (AUTOSDE errors-use-error-notice) carrying the panel's sentence.
    await waitFor(() => {
      expect(screen.getByTestId('approval-decision-error')).toHaveAttribute('role', 'alert')
    })
    expect(screen.getByTestId('approval-decision-error')).toHaveTextContent(
      i18nT('components.approvalCard.decision_not_recorded_error', { error: 'boom' }),
    )
    expect(store.getState().chat.subagents.a1.approving).toBe(false)
    // Not evidence the approval is gone: no gone verdict, and a retry goes out.
    expect(store.getState().chat.subagents.a1.approvalGone).toBeUndefined()
    expect(screen.queryByText(i18nT('components.approvalCard.approval_no_longer_pending'))).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /^Approve$/ }))
    expect(api.decideApproval).toHaveBeenCalledTimes(2)
    expect(store.getState().chat.subagents.a1.approving).toBe(true)
  })

  it('withdraws only the gone sub-agent from a multi-agent banner', async () => {
    vi.mocked(api.decideApproval).mockRejectedValueOnce(new ApiError(404, 'not found or expired'))
    const store = createTestStore(stateWithPendingSpawn(3))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByRole('button', { name: 'Approve sub-agent: task 2' }))

    await waitFor(() => {
      expect(screen.queryByRole('button', { name: 'Approve sub-agent: task 2' })).not.toBeInTheDocument()
    })
    expect(screen.getByText(/2 sub-agents are awaiting your approval to run/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve sub-agent: task 1' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve sub-agent: task 3' })).toBeInTheDocument()
  })
})

/**
 * Unattended sources (cron / heartbeat / taskrunner) run with no human bound to
 * the conversation the card renders in. Session-scoped Trust is incoherent for
 * them: `api.approveChatSlot` grants on THIS slot, widening its auto-approval
 * surface for a job that is not this session — and doing nothing for the job.
 * So the Trust controls are withheld, and the expiry copy names the source
 * because these approvals deny-fast on a short window.
 */
describe('ChatInput unattended-source approvals', () => {
  const withSource = (source: string, opts: { viaLabel?: boolean } = {}) => {
    const state = stateWithApproval()
    if (opts.viaLabel) {
      // Rehydrated-from-content path: chatSlice's reconstruct carries no
      // `source`, so the `[source]` label prefix is the only signal.
      state.chat!.messages[1].content = `[${source}] Running: ls /tmp`
    } else {
      state.chat!.messages[1].meta!.source = source
    }
    return state
  }

  it.each(['cron', 'heartbeat', 'taskrunner'])('withholds Trust for %s', (source) => {
    const store = createTestStore(withSource(source))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expectTrustHeldDisabled()
    expect(screen.queryByText('Trust read-only commands')).not.toBeInTheDocument()
    // The actionable controls remain — the card is still answerable.
    expect(screen.getByText('Allow once')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Reject' })).toBeInTheDocument()
  })

  it('keeps Trust for autonudge, which does run in this session', () => {
    const store = createTestStore(withSource('autonudge'))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(screen.getByRole('button', { name: 'Trust' })).toBeEnabled()
  })

  it('keeps Trust for an ordinary in-session approval', () => {
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expect(screen.getByRole('button', { name: 'Trust' })).toBeEnabled()
  })

  it('withholds Trust when the source survives only in the card label', () => {
    const store = createTestStore(withSource('cron', { viaLabel: true }))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    expectTrustHeldDisabled()
  })

  it.each([
    ['Allow once', 'approve'],
    ['Reject all', 'reject'],
    ['Reject once', 'reject_once'],
  ])('answers an unattended card via %s without the slot-scoped grant', async (label, decision) => {
    // No control on an unattended card may route through approveChatSlot,
    // which grants on THIS slot. (handleApprovalAction also downgrades a trust
    // decision to a one-shot allow as defence in depth, but the UI withholds
    // those controls entirely, so that branch is not reachable from here.)
    const store = createTestStore(withSource('cron'))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    if (label === 'Allow once') fireEvent.click(screen.getByText(label))
    else rejectVia(label as 'Reject once' | 'Reject all')
    await waitFor(() => {
      expect(api.decideApproval).toHaveBeenCalledWith(NATIVE, decision, expect.stringMatching(/^r_/))
    })
    expect(api.approveChatSlot).not.toHaveBeenCalled()
  })

  it('names the source when an unattended request already timed out', async () => {
    vi.mocked(api.decideApproval).mockRejectedValueOnce(new ApiError(404, 'gone'))
    const store = createTestStore(withSource('cron'))
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByText('Allow once'))
    await waitFor(() => {
      expect(screen.getByRole('status')).toHaveTextContent(/cron request already timed out/i)
    })
  })

  it('reads the shared refused-press sentence for an ordinary gone approval', async () => {
    vi.mocked(api.decideApproval).mockRejectedValueOnce(new ApiError(404, 'gone'))
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    fireEvent.click(screen.getByText('Allow once'))
    await waitFor(() => {
      expect(screen.getByRole('status')).toHaveTextContent(i18nT('components.approvalCard.approval_no_longer_pending'))
    })
  })
})


/**
 * Regression: a steered user message must NOT remove or deadlock the approval
 * bar. The user must be able to steer the agent AND still answer a pending
 * approval (#1667).
 */
describe('ChatInput approval bar survives a steered user message (#1667)', () => {
  it('approval bar remains visible after a steered message is appended via sseChatMessage', async () => {
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    // Verify the approval bar is shown initially
    await waitFor(() => expect(screen.getByText(/Waiting for approval/)).toBeInTheDocument())
    expect(screen.getByText('Allow once')).toBeInTheDocument()

    // Dispatch a steered user message (simulates the steer_push WS echo)
    const { sseChatMessage: sseCM } = await import('../store/chatSlice')
    store.dispatch(sseCM({ slot: 'slot-1', role: 'user', content: 'also check /var', meta: { steer: true } }))

    // The approval bar must still be visible and functional
    expect(screen.getByText(/Waiting for approval/)).toBeInTheDocument()
    expect(screen.getByText('Allow once')).toBeInTheDocument()
    expect(screen.getByText('Trust')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Reject' })).toBeInTheDocument()
  })

  it('approval buttons still resolve the same approval_id after a steer', async () => {
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    await waitFor(() => expect(screen.getByText('Allow once')).toBeInTheDocument())

    // Dispatch the steer
    const { sseChatMessage: sseCM } = await import('../store/chatSlice')
    store.dispatch(sseCM({ slot: 'slot-1', role: 'user', content: 'try another approach', meta: { steer: true } }))

    // Click Allow once — it must still call with the original approval_id
    fireEvent.click(screen.getByText('Allow once'))
    await waitFor(() => {
      expect(api.decideApproval).toHaveBeenCalledWith(NATIVE, 'approve', expect.stringMatching(/^r_/))
    })
  })

  it('approval bar remains after an optimistic steer bubble via appendSlotMessage', async () => {
    const store = createTestStore(stateWithApproval())
    renderWithProviders(<ChatInput {...defaultProps} />, { store })
    await waitFor(() => expect(screen.getByText('Allow once')).toBeInTheDocument())

    // Dispatch the optimistic steer bubble (client-side, before WS echo)
    const { appendSlotMessage: asm } = await import('../store/chatSlice')
    store.dispatch(asm({ slot: 'slot-1', message: { role: 'user', content: 'steer text', cls: 'msg msg-u', meta: { steer: true, optimistic: true } } }))

    // Bar must remain
    await waitFor(() => {
      expect(screen.getByText(/Waiting for approval/)).toBeInTheDocument()
      expect(screen.getByText('Allow once')).toBeInTheDocument()
    })
  })
})
