/**
 * An approval in the tray, answered: each kind of request keeps the choices it has in the chat, the
 * answer names that very request, and the card ends only with an answer the gateway took.
 */
import type { ReactElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { createTestStore, renderWithProviders } from '../test/helpers'
import { resolveApprovalRow } from '../store/chatSlice'
import { NavigationLeaveGuardProvider, useRegisterNavigationLeaveGuard } from '../components/NavigationLeaveGuard'
import { NATIVE, stateWithApproval } from '../test/approvalCardFixtures'
import type { PendingApproval } from '../types'
import { CommandCards, commandOf, useCommandCards, type TrayCommand } from './useCommandCards'
import { CommandCardBody } from './CommandCardBody'

const { decideApproval, approveChatSlot, chatSlot, setSoftConfirmRow, ApiError } = vi.hoisted(() => ({
  chatSlot: vi.fn(), setSoftConfirmRow: vi.fn(),
  decideApproval: vi.fn(), approveChatSlot: vi.fn(),
  ApiError: class extends Error { constructor(public status: number, message: string, public body = '') { super(message) } },
}))
vi.mock('../api/client', () => ({ api: { decideApproval, approveChatSlot, chatSlotDetail: chatSlot, setSoftConfirmRow }, ApiError }))
vi.mock('@radix-ui/react-dropdown-menu', async () => await import('../test/__mocks__/@radix-ui/react-dropdown-menu'))

const NO_HOST = { current: null }
const finish = vi.fn(), release = vi.fn(), putAway = vi.fn(), tell = vi.fn()
function Tray({ drawn, front = true }: { drawn?: Partial<TrayCommand>; front?: boolean }) {
  const seen = useCommandCards(true, null, NO_HOST)
  return (
    <CommandCards.Provider value={{ hold: seen.hold, release: c => { release(); seen.release(c) }, finish, putAway, tell, scope: seen.scope, runErrors: new Map(), clearRunError: () => {} }}>
      {seen.cards.map(c => <CommandCardBody key={c.card_id} card={c} command={{ ...commandOf(c)!, ...drawn } as TrayCommand} botName="Ada" titleId={c.card_id} front={front} />)}
    </CommandCards.Provider>
  )
}
function draw(meta: Record<string, unknown> = {}, over: Partial<PendingApproval> = {}, row: Record<string, unknown> = {}, drawn?: Partial<TrayCommand>, page = (tray: ReactElement) => tray) {
  const state = stateWithApproval()
  Object.assign(state.chat!.messages[1].meta!, meta)
  Object.assign(state.dashboard!.slots[0], row, {
    pending_approval_info: { origin: 'native', request_id: 'ap-123', request_mid: 'mid-123', tool: 'A harmless title', tool_input: '{"command":"ls /tmp"}', tool_kind: 'execute', is_shell: '1', ...over },
  })
  return renderWithProviders(page(<Tray drawn={drawn} />), { store: createTestStore(state) })
}
const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
const pick = (start: string) => fireEvent.click(screen.getAllByRole('menuitem').find(i => i.textContent?.startsWith(start))!)
const choices = () => [...document.querySelectorAll('[data-decision-actions] button')].map(b => b.textContent)
const bound = expect.objectContaining({ request_id: 'ap-123', request_mid: 'mid-123', origin: 'native' })

describe('an approval in the tray', () => {
  beforeEach(() => {
    chatSlot.mockReset(); setSoftConfirmRow.mockReset()
    for (const f of [decideApproval, approveChatSlot, finish, release, putAway, tell]) f.mockReset()
    decideApproval.mockResolvedValue({}); approveChatSlot.mockResolvedValue({})
  })
  afterEach(() => { vi.useRealTimers() })

  it('takes an answer after its turn went on without it', async () => {
    draw({ outlives_turn: '1' }, {}, { busy: false, status: 'idle' })
    press('Allow once')
    await waitFor(() => expect(finish).toHaveBeenCalledWith(expect.anything(), { label: 'Allowed', as: 'taken' }))
    expect(decideApproval).toHaveBeenCalledExactlyOnceWith(NATIVE, 'approve', expect.any(String))
  })

  it('shows the picture over the whole command, and reads the Bot\'s other words out with it', () => {
    const words = { titled: true, rest: 'I send the link after.' }
    const { unmount } = draw({}, {}, {}, { words })
    expect(screen.getByTestId('command-card-said')).toHaveTextContent('I send the link after.')
    unmount()
    draw({}, {}, {}, { words, picture: 'data:image/svg+xml;base64,AA==' })
    expect(screen.getByRole('img', { name: 'I send the link after.' })).toHaveAttribute('src', 'data:image/svg+xml;base64,AA==')
    expect(screen.queryByTestId('command-card-said')).toBeNull()
    expect(screen.getByTestId('command-card-text')).toHaveTextContent('ls /tmp')
    expect(choices()).toContain('Allow once')
  })

  it.each([
    ['an answer another device gave first: no', new ApiError(409, 'resolved', JSON.stringify({ code: 'already_resolved', decision: { decision_id: 'd1', outcome: 'rejected' } }))],
    ['an answer another device gave first: yes', new ApiError(409, 'resolved', JSON.stringify({ code: 'already_resolved', decision: { decision_id: 'd1', outcome: 'approved' } }))],
    ['a request that is gone', new ApiError(404, 'gone', '{}')],
  ])('ends with what the gateway says, and sends no second answer: %s', async (_name, said) => {
    decideApproval.mockRejectedValue(said)
    draw()
    press('Allow once')
    await waitFor(() => expect(finish).toHaveBeenCalledTimes(1))
    expect(finish.mock.calls[0][1]).toMatchObject({ as: 'over' })
    expect(finish.mock.calls[0][1].label).not.toBe('Allowed')
    expect(release).not.toHaveBeenCalled()
    expect(decideApproval).toHaveBeenCalledTimes(1)
  })

  it('says what a Trust covers, and puts Reject by itself', async () => {
    draw({ trust_grantable: '1', trust_command_grantable: '1', full_command: 'ls /tmp' })
    expect(choices()).toEqual(['Reject', 'Trust', 'Allow once'])
    expect(screen.getByRole('button', { name: 'Reject' })).toHaveClass('mr-auto')
    press('Trust')
    fireEvent.click(screen.getAllByRole('menuitem')[0])
    await waitFor(() => expect(finish).toHaveBeenCalledTimes(1))
    const end = finish.mock.calls[0][1]
    expect(end).toMatchObject({ label: 'Trusted', as: 'taken' })
    renderWithProviders(<p data-testid="receipt">{end.receipt}</p>)
    expect(screen.getByTestId('receipt')).toHaveTextContent(/^Trusted .*until/)
  })

  /** The menus and the line an answer leaves say "this chat", and the tray stands on every page. */
  const trusts = { trust_grantable: '1', trust_command_grantable: '1', full_command: 'ls /tmp' }
  it.each([
    ['a Bot\'s own chat', { title: 'Hello there' }, 'This chat: Ada', { chat: undefined }],
    ['a chat with no Bot', { title: 'Release notes' }, 'This chat: Release notes'],
    ['a worker\'s chat, which is not its Bot\'s', { title: 'Fix the login page', mate_root: 'member-ada.memory-x' }, 'This chat: Fix the login page'],
    ['a chat the gateway has only its placeholder for', { title: 'New Session…' }, 'This chat: Untitled session'],
    ['a chat with no title', { title: '' }, 'This chat: Untitled session'],
    ['a chat named by its whole first message', { title: 'Please read the last three deploys and say what broke' }, 'This chat: Please read the last three de…'],
  ])('says which chat a Trust is for, in the menu and after it: %s', async (_, row, said, drawn?: Partial<TrayCommand>) => {
    draw(trusts, {}, row, drawn)
    fireEvent.click(await screen.findByRole('button', { name: 'Trust' }))
    expect(screen.getByTestId('menu-chat-note')).toHaveTextContent(said)
    expect(screen.getByTestId('trust-menu')).toHaveAttribute('aria-describedby', screen.getByTestId('menu-chat-note').id)
    fireEvent.click(screen.getAllByRole('menuitem')[0])
    await waitFor(() => expect(finish).toHaveBeenCalledTimes(1))
    renderWithProviders(<p data-testid="receipt">{finish.mock.calls[0][1].receipt}</p>)
    expect(screen.getByTestId('receipt')).toHaveTextContent(/^Trusted .*until this chat ends/)
    expect(finish.mock.calls[0][1].chatNote).toBe(said)
  })

  it('says nothing of the chat where the menu\'s one grant is not for it', () => {
    const own = { is_shell: '', full_command: undefined, tool_kind: 'fetch', tool_name: 'get', mcp_server: 'ops' }
    draw({ ...own, trust_grantable: '0', trust_command_grantable: '0', is_read_only: '', always_allow_tool_grantable: '1', always_allow_tool_ref: '@ops/get' }, own)
    press('Trust')
    expect(screen.getAllByRole('menuitem').map(i => i.textContent)).toEqual([expect.stringContaining('Each option also runs this'), expect.stringContaining('Always allow')])
    expect(screen.queryByTestId('menu-chat-note')).toBeNull()
  })

  it('says which chat it is where a rule refused the command, in the menu or beside the one button', () => {
    const refused = { deny_override_rule: 'chmod', deny_override_command: 'chmod 777 /srv', full_command: undefined }
    const { unmount } = draw(refused, {}, { title: 'Release notes' })
    expect(screen.queryByTestId('command-card-chat')).toBeNull()
    fireEvent.click(screen.getByTestId('deny-override-trigger'))
    expect(screen.getByTestId('menu-chat-note')).toHaveTextContent('This chat: Release notes')
    unmount()
    draw({ ...refused, deny_override_session_only: 'family:cloud' }, {}, { title: 'Release notes' })
    expect(screen.getByTestId('command-card-chat')).toHaveTextContent('This chat: Release notes')
  })

  it('says which chat someone else may have written in', () => {
    const { unmount } = draw({ mode_set_aside: 'wake_shared_crew' }, {}, { title: 'Release notes' })
    expect(screen.getByTestId('command-card-chat')).toHaveTextContent('This chat: Release notes')
    unmount()
    draw({ mode_set_aside: 'wake_outside_turn' })
    expect(screen.queryByTestId('command-card-chat')).toBeNull()
  })

  it('draws Allow once in the dashboard\'s own green, whatever the Bot\'s colours are', () => {
    const colour = () => document.querySelector<HTMLElement>('[data-decision-actions]')!.style.getPropertyValue('--accent')
    for (const drawn of [{}, { picture: 'data:image/svg+xml;base64,AA==' }]) {
      const { unmount } = draw({}, {}, {}, drawn)
      expect(['#7ee2a2', '#157a45']).toContain(colour())
      unmount()
    }
  })

  it('opens its chat only when the page on screen agrees to be left, and then makes room', () => {
    const ask = vi.fn(() => false)
    const Page = () => { useRegisterNavigationLeaveGuard(ask); return null }
    draw({}, {}, {}, undefined, tray => <NavigationLeaveGuardProvider><Page />{tray}</NavigationLeaveGuardProvider>)
    press('Open chat')
    expect(ask).toHaveBeenCalledTimes(1)
    expect(putAway).not.toHaveBeenCalled()
    ask.mockReturnValue(true)
    press('Open chat')
    expect(putAway).toHaveBeenCalledTimes(1)
  })

  it('says a yes for the whole session as a yes, and which chat\'s session it is', async () => {
    draw({ session_allow: 'computer_use' }, {}, { title: 'Release notes' })
    expect(screen.getByTestId('command-card-chat')).toHaveTextContent('This chat: Release notes')
    fireEvent.click(document.querySelector('[data-decision-actions] [data-approval-primary]')!)
    await waitFor(() => expect(finish).toHaveBeenCalledExactlyOnceWith(expect.anything(), { label: 'Allowed', as: 'taken' }))
  })

  it('lets go of its card when it is closed before the answer is back', async () => {
    let answered = (_: unknown) => {}
    decideApproval.mockReturnValue(new Promise(done => { answered = done }))
    const { unmount } = draw()
    press('Allow once')
    await waitFor(() => expect(decideApproval).toHaveBeenCalledTimes(1))
    expect(release).not.toHaveBeenCalled()
    unmount()
    expect(release).toHaveBeenCalledTimes(1)
    answered({})
  })

  it('says what a sub-agent is to do before it may start', () => {
    const state = stateWithApproval()
    Object.assign(state.dashboard!.slots[0], { pending_approval_info: { origin: 'coordinator', request_id: 'spawn:a1', request_instance: 'i1', tool: 'A limit holds it. spawn_run(Read the last three deploys)', tool_input: '', tool_kind: 'spawn' } })
    renderWithProviders(<Tray />, { store: createTestStore(state) })
    expect(screen.getByTestId('command-card-approval')).toHaveTextContent('spawn_run(Read the last three deploys)')
    expect(screen.getByTestId('command-card-locked')).toHaveTextContent(/Request$/)
  })

  it('shows a long task of a sub-agent whole, and never as a command', () => {
    const state = stateWithApproval(), task = '{"command":"ls","then":"remove the old logs"}'
    Object.assign(state.dashboard!.slots[0], { pending_approval_info: { origin: 'coordinator', request_id: 'spawn:a1', request_instance: 'i1', tool: 'spawn_run({"command":"ls"…)', tool_input: task, tool_kind: 'spawn' } })
    renderWithProviders(<Tray />, { store: createTestStore(state) })
    expect(screen.getByTestId('command-card-approval')).toHaveTextContent('remove the old logs')
    expect(screen.getByTestId('command-card-approval')).not.toHaveTextContent('wants to run')
  })

  it('tells the tray when its answer was not taken after it was closed, and says it itself before', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    let refuse = (_: unknown) => {}
    decideApproval.mockImplementation(() => new Promise((_, no) => { refuse = no }))
    const { unmount } = draw()
    press('Allow once')
    await waitFor(() => expect(decideApproval).toHaveBeenCalledTimes(1))
    await act(async () => { refuse(new ApiError(500, 'no')) })
    expect(tell).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent('Could not submit')
    press('Allow once')
    await waitFor(() => expect(decideApproval).toHaveBeenCalledTimes(2))
    unmount()
    await act(async () => { refuse(new ApiError(500, 'no')) })
    expect(tell).toHaveBeenCalledExactlyOnceWith(expect.anything(), expect.stringContaining('ould not submit'))
  })

  it.each([[500, undefined], [404, 'over']])('tells the tray when its answer failed while another card was in front (%s)', async (status, as) => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    let refuse = (_: unknown) => {}
    decideApproval.mockImplementation(() => new Promise((_, no) => { refuse = no }))
    const { rerender } = draw()
    press('Allow once')
    await waitFor(() => expect(decideApproval).toHaveBeenCalledTimes(1))
    rerender(<Tray front={false} />)
    await act(async () => { refuse(new ApiError(status, 'no')) })
    expect(tell).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('alert')).toBeNull()
    if (as) expect(finish).toHaveBeenCalledExactlyOnceWith(expect.anything(), { label: tell.mock.calls[0][1], as })
    else expect(release).toHaveBeenCalled()
  })

  it('says that a long request starts a workflow, beside its whole text', () => {
    const state = stateWithApproval(), task = `write the nightly report ${'and check it '.repeat(12)}`
    Object.assign(state.dashboard!.slots[0], { pending_approval_info: { origin: 'coordinator', request_id: 'workflow:a1', request_instance: 'i1', tool: 'workflow_run(write the nightly report…)', tool_input: task, tool_kind: '' } })
    renderWithProviders(<Tray />, { store: createTestStore(state) })
    expect(screen.getByTestId('command-card-text')).toHaveTextContent(task.trim())
    expect(screen.getByTestId('command-card-locked')).toHaveTextContent('Request · workflow_run')
    expect(screen.getByTestId('command-card-locked')).not.toHaveTextContent('Exact')
  })

  it('says which workflow is to start', () => {
    const state = stateWithApproval()
    Object.assign(state.dashboard!.slots[0], { pending_approval_info: { origin: 'coordinator', request_id: 'workflow:a1', request_instance: 'i1', tool: 'workflow_run(nightly report)', tool_input: '', tool_kind: '' } })
    renderWithProviders(<Tray />, { store: createTestStore(state) })
    expect(screen.getByTestId('command-card-approval')).toHaveTextContent('workflow_run(nightly report)')
    expect(screen.getByTestId('command-card-locked')).toHaveTextContent(/Request$/)
  })

  it.each([
    ['hidden for its characters', 'spawn_run(task hidden: it holds characters that change how it reads)', ''],
    ['cut in the prompt', 'spawn_run(write the report… [+40 characters not shown])', ''],
    ['cut in its whole text', 'spawn_run(write…)', 'write the report… [+900 characters not shown]'],
    ['written as JSON', 'spawn_run({"a"…)', '{"a":1}'],
  ])('never calls a sub-agent\'s task exact: %s', (_, tool, tool_input) => {
    const state = stateWithApproval()
    Object.assign(state.dashboard!.slots[0], { pending_approval_info: { origin: 'coordinator', request_id: 'spawn:a1', request_instance: 'i1', tool, tool_input, tool_kind: 'spawn' } })
    renderWithProviders(<Tray />, { store: createTestStore(state) })
    expect(screen.getByTestId('command-card-locked')).toHaveTextContent('Request')
    expect(screen.getByTestId('command-card-locked')).not.toHaveTextContent('Exact')
  })

  it.each([
    ['whole', '{"id":1}', { input_whole: '1' }, 'Exact request · get'],
    ['not known to be whole', '{"id":1}', {}, 'Request · get'],
    ['without the reason the card says above', '{"id":1,"__toolUsePurpose":"Look it up."}', { input_whole: '1', tool_purpose: 'Look it up.' }, 'Request · get'],
    ['a change drawn as a diff', '--- a\n+++ b', { input_whole: '1' }, 'Request · get'],
    ['with a secret hidden', '{"key":"[REDACTED: credential]"}', {}, 'Request, secrets hidden · get'],
    ['missing', '', {}, 'Request'],
  ])('calls an input exact only when it is: %s', (_, tool_input, over, told) => {
    draw({ is_shell: '', full_command: undefined, tool_kind: 'fetch', tool_input }, { is_shell: '', tool_kind: 'fetch', tool_name: 'get', tool_input, ...over })
    expect(screen.getByTestId('command-card-locked').querySelector('pre + div > span')!.textContent).toMatch(new RegExp(`^${told}( · .*)?$`))
  })

  it('leaves out a kind that says nothing', () => {
    const own = { is_shell: '', tool_kind: 'other', tool_input: '{"id":1}' }
    draw({ ...own, full_command: undefined }, { ...own, input_whole: '1' })
    expect(screen.getByTestId('command-card-locked').querySelector('pre + div > span')!.textContent).toBe('Exact request')
  })

  it('holds its own request while an older one of a sub-agent waits in the same chat', async () => {
    const state = stateWithApproval(), other = { origin: 'coordinator', id: 'sub-1', slot: 'slot-1', instance: 'inst-1' }
    state.chat!.messages.splice(1, 0, { role: 'permission', content: 'Running: make', meta: { approval_id: 'sub-1', registry: 'coordinator', approval_target: other, is_shell: '1', full_command: 'make', tool_input: '{"command":"make"}' } } as never)
    Object.assign(state.dashboard!.slots[0], { pending_approval_info: { origin: 'native', request_id: 'ap-123', request_mid: 'mid-123', tool: '', tool_input: '{"command":"ls /tmp"}', tool_kind: 'execute', is_shell: '1' } })
    renderWithProviders(<Tray />, { store: createTestStore(state) })
    expect(screen.getByTestId('command-card-text')).toHaveTextContent('ls /tmp')
    press('Reject')
    pick('Reject once')
    await waitFor(() => expect(finish).toHaveBeenCalledExactlyOnceWith(expect.anything(), { label: 'Rejected', as: 'refused', receipt: expect.stringMatching(/^Rejected once/) }))
    expect(decideApproval).toHaveBeenCalledExactlyOnceWith(NATIVE, 'reject_once', expect.any(String))
  })

  it.each([[true], [false]])('reads its chat again, ever more slowly, when a read failed: only while it is in front (%s)', async front => {
    // This clock moves only when it is told to, so a slow machine changes nothing.
    vi.useFakeTimers()
    const state = stateWithApproval(), pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
    state.chat = { ...createTestStore().getState().chat, activeSlot: 'slot-2' }
    Object.assign(state.dashboard!.slots[0], { pending_approval_info: { origin: 'native', request_id: 'ap-123', request_mid: 'mid-123', tool: '', tool_input: '{"command":"ls /tmp"}', tool_kind: 'execute', is_shell: '1' } })
    chatSlot.mockRejectedValue(new ApiError(500, 'no'))
    renderWithProviders(<Tray front={front} />, { store: createTestStore(state) })
    await pass(0)
    expect(chatSlot).toHaveBeenCalledTimes(1)
    await pass(2999)
    expect(chatSlot).toHaveBeenCalledTimes(1)
    await pass(1)
    expect(chatSlot).toHaveBeenCalledTimes(front ? 2 : 1)
    await pass(5999)
    expect(chatSlot).toHaveBeenCalledTimes(front ? 2 : 1)
    await pass(1)
    expect(chatSlot).toHaveBeenCalledTimes(front ? 3 : 1)
  })

  it.each([
    ['not sent', new ApiError(500, 'no')],
    ['still loading', new ApiError(409, 'loading', JSON.stringify({ code: 'session_loading' }))],
  ])('stays when its no did not get through, though the page no longer holds the row: %s', async (_name, said) => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    let refuse = (_: unknown) => {}
    decideApproval.mockReturnValue(new Promise((_, no) => { refuse = no }))
    const { store } = draw()
    press('Reject')
    pick('Reject once')
    await waitFor(() => expect(decideApproval).toHaveBeenCalledTimes(1))
    act(() => { store.dispatch(resolveApprovalRow({ target: NATIVE, decision: 'stale' })) })
    await act(async () => { refuse(said) })
    await waitFor(() => expect(release).toHaveBeenCalled())
    expect(finish).not.toHaveBeenCalled()
  })

  /** Its request is older than the page, and a sub-agent's stands in the chat. */
  const older = () => {
    const state = stateWithApproval(), other = { origin: 'coordinator', id: 'sub-1', slot: 'slot-1', instance: 'inst-1' }
    const meta = state.chat!.messages[1].meta
    state.chat!.messages.splice(1, 1, { role: 'permission', content: 'Running: make', meta: { approval_id: 'sub-1', registry: 'coordinator', approval_target: other, is_shell: '1', full_command: 'make', tool_input: '{"command":"make"}' } } as never)
    Object.assign(state.dashboard!.slots[0], { pending_approval_info: { origin: 'native', request_id: 'ap-123', request_mid: 'mid-123', outlives_turn: '1', card: meta, tool: '', tool_input: '{"command":"ls /tmp"}', tool_kind: 'execute', is_shell: '1' } })
    renderWithProviders(<Tray />, { store: createTestStore(state) })
    press('Allow once')
  }

  it('is answered when its own request is older than the page and a sub-agent asks too', async () => {
    older()
    await waitFor(() => expect(finish).toHaveBeenCalledExactlyOnceWith(expect.anything(), { label: 'Allowed', as: 'taken' }))
    expect(decideApproval).toHaveBeenCalledExactlyOnceWith(NATIVE, 'approve', expect.any(String))
    expect(release).not.toHaveBeenCalled()
  })

  it.each([
    ['another device said no', new ApiError(409, 'resolved', JSON.stringify({ code: 'already_resolved', decision: { decision_id: 'd1', outcome: 'rejected' } }))],
    ['it is gone', new ApiError(404, 'gone', '{}')],
  ])('ends, older than the page too, when its request is over: %s', async (_name, said) => {
    decideApproval.mockRejectedValue(said)
    older()
    await waitFor(() => expect(finish).toHaveBeenCalledExactlyOnceWith(expect.anything(), { label: expect.any(String), as: 'over' }))
    expect(release).not.toHaveBeenCalled()
  })

  it('stays while a restart is still bringing its chat back', async () => {
    decideApproval.mockRejectedValue(new ApiError(409, 'loading', JSON.stringify({ code: 'session_loading' })))
    draw()
    press('Allow once')
    await waitFor(() => expect(release).toHaveBeenCalled())
    expect(finish).not.toHaveBeenCalled()
    expect(choices()).toContain('Allow once')
  })

  it('stays, with the reason on it, when the gateway did not take the answer', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    decideApproval.mockRejectedValue(new ApiError(500, 'no'))
    draw()
    press('Allow once')
    await waitFor(() => expect(release).toHaveBeenCalled())
    expect(finish).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toBeInTheDocument()
    expect(choices()).toContain('Allow once')
  })

  it('shows a file edit by its kind and its input, and its title nowhere', () => {
    const tool_input = '{"path":"/srv/a.html","content":"<b>new</b>"}'
    draw({ is_shell: '', full_command: undefined, tool_kind: 'edit', tool_input }, { tool_kind: 'edit', tool_input })
    expect(screen.getByTestId('command-card-locked')).toHaveTextContent('edit')
    expect(screen.getByTestId('command-card-text')).toHaveTextContent('/srv/a.html')
    expect(screen.getByTestId('command-card-approval')).not.toHaveTextContent('A harmless title')
  })

  it('does not call a tool a command because it takes one', () => {
    const tool_input = '{"command":"restart","target":"prod"}', own = { is_shell: '', tool_name: 'restart', mcp_server: 'ops', tool_kind: 'execute', tool_input }
    draw({ ...own, full_command: 'mcp__ops__restart' }, { ...own, input_whole: '1' })
    expect(screen.getByTestId('command-card-text')).toHaveTextContent(tool_input)
    expect(screen.getByTestId('command-card-locked')).toHaveTextContent('Exact request · MCP tool · ops · restart')
    expect(screen.getByTestId('command-card-approval')).not.toHaveTextContent('mcp__ops__restart')
    expect(choices()).toContain('Allow once')
  })

  it('keeps the choices and the warning of a command that cannot be undone', async () => {
    draw({ soft_confirm: 'aws:x', soft_confirm_why: 'Deletes the bucket.', full_command: undefined })
    expect(screen.getByText(/Deletes the bucket\./)).toBeInTheDocument()
    expect(choices()).not.toContain('Trust')
    expect(document.querySelector('[data-approval-primary]')).toBeNull()
    press('Allow once')
    await waitFor(() => expect(finish).toHaveBeenCalledWith(expect.anything(), { label: 'Allowed', as: 'taken' }))
    expect(decideApproval).toHaveBeenCalledExactlyOnceWith(NATIVE, 'approve', expect.any(String))
  })

  it('tells the tray when an Always allow was not saved after the card was closed', async () => {
    let refuse = (_: unknown) => {}
    setSoftConfirmRow.mockReturnValue(new Promise((_, no) => { refuse = no }))
    const { unmount } = draw({ soft_confirm: 'aws:x', soft_confirm_why: 'Deletes the bucket.', soft_confirm_always: '1', full_command: undefined })
    fireEvent.click(screen.getByTestId('soft-confirm-always'))
    fireEvent.click(screen.getAllByRole('menuitem').at(-1)!)
    expect(setSoftConfirmRow).toHaveBeenCalledTimes(1)
    unmount()
    await act(async () => { refuse(new ApiError(500, 'no')) })
    expect(tell).toHaveBeenCalledTimes(1)
    expect(decideApproval).not.toHaveBeenCalled()
  })

  it('answers a command a rule refused only through that rule\'s own menu', async () => {
    const refused = { deny_override_rule: 'chmod', deny_override_command: 'chmod 777 /srv', full_command: undefined }
    const { unmount } = draw(refused)
    expect(choices()).not.toContain('Trust')
    expect(choices()).not.toContain('Allow once')
    fireEvent.click(document.querySelector('[data-decision-actions] button')!)
    expect(approveChatSlot).not.toHaveBeenCalled()
    pick('Allow once')
    await waitFor(() => expect(finish).toHaveBeenCalledExactlyOnceWith(expect.anything(), { label: 'Allowed', as: 'taken' }))
    expect(approveChatSlot).toHaveBeenCalledExactlyOnceWith('slot-1', 'deny_override_once', bound)
    unmount()
    draw(refused)
    press('Reject')
    pick('Reject once')
    await waitFor(() => expect(finish).toHaveBeenLastCalledWith(expect.anything(), { label: 'Rejected', as: 'refused', receipt: expect.stringMatching(/^Rejected once/) }))
  })
})
