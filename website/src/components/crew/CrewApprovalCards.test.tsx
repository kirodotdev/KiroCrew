import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createTestStore } from '../../test/helpers'
import { updateSlot } from '../../store/dashboardSlice'

const api = vi.hoisted(() => ({ crewWorkers: vi.fn(), crewWorkerApprove: vi.fn() }))
vi.mock('../../api/client', () => ({ api }))

import { ApiError } from '../../api/apiError'
import CrewApprovalCards, { crewApprovalRequests, inputIsTheTool } from './CrewApprovalCards'

/** A worker slot row waiting on a tool approval, as the live slot frame carries it. */
const waiting = (key: string, extra: Record<string, unknown> = {}) => ({
  key,
  title: `Worker ${key}`,
  crew_root: 'root',
  pending_approval: true,
  pending_approval_info: {
    origin: 'native', request_id: `rid-${key}`, request_mid: `mid-${key}`,
    tool: 'Shell', tool_input: `ls ${key}`, tool_kind: 'execute', tool_purpose: 'list files',
    trust_grantable: '1',
  },
  ...extra,
})

/** Mount the stack and let its worker-list read settle inside act, so no state
 *  update lands after a test has ended (edge review R2 F8: no act() warnings). */
async function renderCards(slots: unknown[], compact = false) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = createTestStore({ dashboard: { slots } } as never)
  await act(async () => {
    render(<QueryClientProvider client={qc}><Provider store={store}><CrewApprovalCards root="root" compact={compact} /></Provider></QueryClientProvider>)
  })
  return store
}

/** Let a decision's mutation and its list re-read settle inside act. */
const settle = () => act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })

describe('CrewApprovalCards (owner decision B)', () => {
  afterEach(() => vi.clearAllMocks())

  it('shows one card per waiting worker request: worker, task, exact tool, three choices', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [{ key: 'w1', task: 'Fix the build', group: 'approval' }] })
    await renderCards([{ key: 'root', crew_mode_root: true }, waiting('w1'), { key: 'plain', pending_approval: true }])
    const card = screen.getByTestId('crew-approval-card')
    expect(within(card).getByRole('heading')).toHaveTextContent('Worker w1 needs approval')
    expect(card).toHaveTextContent('Shell')
    expect(within(card).getByRole('region', { name: 'The exact tool input' })).toHaveTextContent('ls w1')
    expect(await within(card).findByText('Fix the build')).toBeInTheDocument()
    for (const name of ['Approve', 'Reject', 'Trust this crew member']) {
      expect(within(card).getByRole('button', { name })).toBeInTheDocument()
    }
    // Trust reaches past this request: its scope is written beside it, not only
    // in a tooltip, and the button is described by that line.
    const trust = within(card).getByRole('button', { name: 'Trust this crew member' })
    const scope = within(card).getByText('Approves this and lets this crew member run tools without asking until Kiro Crew restarts.')
    expect(trust).toHaveAttribute('aria-describedby', scope.id)
    expect(within(screen.getByTestId('crew-approval-trust-row')).getAllByRole('button')).toHaveLength(1)
    // Another root's worker, and a plain session, get no card here.
    expect(screen.getAllByTestId('crew-approval-card')).toHaveLength(1)
  })

  it.each([false, true])('links the card to the chat that asks (compact=%s)', async compact => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    const store = await renderCards([{ key: 'root', crew_mode_root: true }, waiting('w1')], compact)
    fireEvent.click(within(screen.getByTestId('crew-approval-card')).getByRole('button', { name: /Worker w1/ }))
    await settle()
    expect((store.getState() as { chat: { activeSlot: string | null } }).chat.activeSlot).toBe('w1')
  })

  it.each([false, true])('names what a yes covers for the rest of the session (compact=%s)', async compact => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    const row = waiting('w1')
    Object.assign(row.pending_approval_info, { session_allow: 'aws ec2' })
    await renderCards([{ key: 'root', crew_mode_root: true }, row], compact)
    expect(screen.getByRole('button', { name: 'Allow for this session: all aws ec2 commands' })).toBeInTheDocument()
    expect(screen.getByTestId('high-risk-line')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull()
  })

  it.each([false, true])("warns on a worker's cloud command that cannot be undone, outside Trust too (compact=%s)", async compact => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    api.crewWorkerApprove.mockResolvedValue({ ok: true })
    const row = waiting('w1')
    Object.assign(row.pending_approval_info, { tool_input: 'aws s3 rb s3://old-logs', soft_confirm: 'aws-s3-rb', soft_confirm_why: 'Deletes the bucket.' })
    await renderCards([row, waiting('w2')], compact)
    const [card, plain] = screen.getAllByTestId('crew-approval-card')
    expect(within(card).getByTestId('high-risk-line')).toHaveTextContent('High risk: this cloud command cannot be undone. Allow once lets only this call run.')
    expect(within(card).getByTestId('soft-confirm-why')).toHaveTextContent('Deletes the bucket.')
    const filled = (el: HTMLElement) => /(^|\s)bg-accent(\s|$)/.test(el.className)
    const allow = within(card).getByRole('button', { name: 'Allow once' })
    expect(filled(allow)).toBe(false)
    // An ordinary request keeps its filled Approve and no warning.
    expect(filled(within(plain).getByRole('button', { name: 'Approve' }))).toBe(true)
    expect(within(plain).queryByTestId('high-risk-line')).toBeNull()
    fireEvent.click(allow)
    await waitFor(() => expect(api.crewWorkerApprove).toHaveBeenCalledWith('root', 'w1', 'approve', 'rid-w1', 'mid-w1', ''))
    await settle()
  })

  it('says the yes is for the session on a card whose button names what it covers', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    api.crewWorkerApprove.mockResolvedValue({ ok: true })
    const row = waiting('w1')
    Object.assign(row.pending_approval_info, { session_allow: 'aws ec2' })
    await renderCards([row])
    fireEvent.click(screen.getByRole('button', { name: 'Allow for this session: all aws ec2 commands' }))
    await waitFor(() => expect(api.crewWorkerApprove).toHaveBeenCalledWith('root', 'w1', 'approve', 'rid-w1', 'mid-w1', '', 'session'))
    await settle()
  })

  /** The same row, waiting on a deny-rule override card. */
  const overrides = (fields: Record<string, unknown>) => {
    const row = waiting('w1')
    return { ...row, pending_approval_info: {
      ...row.pending_approval_info, trust_grantable: undefined,
      deny_override: '1', deny_override_rule: 'aws-destructive-ec2-terminate', deny_override_family: 'cloud', ...fields,
    } }
  }

  it.each([
    // Under Trust a yes covers the kind for the session; a rule held for a person, one call.
    [false, { deny_override_session_only: '1' }, 'Allow for this session: cloud resource changes', 'deny_override_session'],
    [true, { deny_override_session_only: '1' }, 'Allow for this session: cloud resource changes', 'deny_override_session'],
    [false, { deny_override_once_only: '1' }, 'Allow once', 'deny_override_once'],
  ] as const)('answers a deny-rule override with its own allow, never Approve (compact=%s, %o)', async (compact, fields, label, action) => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    api.crewWorkerApprove.mockResolvedValue({ ok: true })
    await renderCards([overrides(fields)], compact)
    // The person reads what an allow runs and what the rule protects.
    expect(screen.getByRole('region', { name: 'The exact tool input' })).toHaveTextContent('ls w1')
    expect(screen.getByTestId('deny-override-protects')).toHaveTextContent('delete or change your cloud resources')
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Reject' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: label }))
    await waitFor(() => expect(api.crewWorkerApprove).toHaveBeenCalledWith('root', 'w1', action, 'rid-w1', 'mid-w1', ''))
    await settle()
  })

  it("offers both allows when no mode decides, and pins a sub-agent's override to its record", async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    api.crewWorkerApprove.mockResolvedValue({ ok: true })
    await renderCards([overrides({ origin: 'coordinator', request_id: 'req-1', request_mid: undefined, request_instance: 'a1b2c3' })])
    fireEvent.pointerDown(screen.getByRole('button', { name: 'Choose how to allow' }), { button: 0, pointerType: 'mouse' })
    const menu = await screen.findByTestId('deny-override-menu')
    // The open menu covers the input, so it prints the call.
    expect(within(menu).getByTestId('deny-override-pending-call')).toHaveTextContent('ls w1')
    fireEvent.click(within(menu).getByRole('menuitem', { name: /^Allow once/ }))
    await waitFor(() => expect(api.crewWorkerApprove).toHaveBeenCalledWith('root', 'w1', 'deny_override_once', 'req-1', '', 'a1b2c3'))
    await settle()
  })

  it("keeps each card's task line from the last read when a re-read fails, and says the read failed", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createTestStore({ dashboard: { slots: [{ key: 'root', crew_mode_root: true }, waiting('w1')] } } as never)
    api.crewWorkers.mockResolvedValueOnce({ root: 'root', workers: [{ key: 'w1', task: 'Fix the build', group: 'approval' }] })
    await act(async () => {
      render(<QueryClientProvider client={qc}><Provider store={store}><CrewApprovalCards root="root" /></Provider></QueryClientProvider>)
    })
    const card = screen.getByTestId('crew-approval-card')
    expect(await within(card).findByText('Fix the build')).toBeInTheDocument()
    api.crewWorkers.mockRejectedValueOnce(new Error('down'))
    await act(async () => { await qc.refetchQueries({ queryKey: ['crew-workers', 'root'] }) })
    expect(await screen.findByTestId('crew-approval-workers-error')).toBeInTheDocument()
    expect(within(screen.getByTestId('crew-approval-card')).getByText('Fix the build')).toBeInTheDocument()
    qc.clear()
  })

  it.each([
    ['Approve', 'approve'],
    ['Reject', 'reject'],
    ['Trust this crew member', 'trust'],
  ] as const)('%s decides on the worker slot through the crew route', async (label, action) => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    api.crewWorkerApprove.mockResolvedValue({ ok: true })
    await renderCards([waiting('w1')])
    fireEvent.click(screen.getByRole('button', { name: label }))
    await waitFor(() => expect(api.crewWorkerApprove).toHaveBeenCalledWith('root', 'w1', action, 'rid-w1', 'mid-w1', ''))
    await waitFor(() => expect(screen.queryByTestId('crew-approval-card')).toBeNull())
    await settle()
  })

  it('pins a coordinator request to its record instance (edge review R2 F7)', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    api.crewWorkerApprove.mockResolvedValue({ ok: true })
    const row = waiting('w1')
    await renderCards([{ ...row, pending_approval_info: { origin: 'coordinator', request_id: 'spawn:abc', request_instance: 'a1b2c3', tool: 'spawn_run', tool_input: '', tool_kind: 'spawn' } }])
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(api.crewWorkerApprove).toHaveBeenCalledWith('root', 'w1', 'approve', 'spawn:abc', '', 'a1b2c3'))
    await settle()
  })

  it('offers Trust only when the request is trust-grantable', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    const row = waiting('w1')
    await renderCards([{ ...row, pending_approval_info: { ...row.pending_approval_info, trust_grantable: undefined } }])
    expect(screen.queryByRole('button', { name: 'Trust this crew member' })).toBeNull()
  })

  it.each([false, true])('says why a job wake asked on Trust, and Trust promises no more than it does (compact %s)', async (compact) => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    const row = waiting('w1')
    await renderCards([{ ...row, pending_approval_info: { ...row.pending_approval_info, mode_set_aside: 'wake_shared_crew' } }, waiting('w2')], compact)
    const [held, plain] = screen.getAllByTestId('crew-approval-card')
    expect(within(held).getByTestId('mode-set-aside')).toHaveTextContent('while the Shared Crew preview is on, and someone else may have written in this chat')
    expect(within(plain).queryByTestId('mode-set-aside')).toBeNull()
    const hint = (card: HTMLElement) => compact
      ? within(card).getByRole('button', { name: 'Trust' }).getAttribute('title')
      : within(card).getByTestId('crew-approval-trust-row').textContent
    expect(hint(held)).toContain('Steps a finished background job starts can still ask')
    expect(hint(held)).not.toContain('without asking')
    expect(hint(plain)).toContain('without asking')
  })

  it('names nothing for a hold this build does not know', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    const row = waiting('w1')
    await renderCards([{ ...row, pending_approval_info: { ...row.pending_approval_info, mode_set_aside: 'a_rule_this_build_does_not_know' } }])
    expect(screen.queryByTestId('mode-set-aside')).toBeNull()
    expect(screen.getByTestId('crew-approval-trust-row')).toHaveTextContent('without asking')
  })

  it('leaves the stack live when the request is decided elsewhere', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    const store = await renderCards([waiting('w1'), waiting('w2')])
    expect(screen.getAllByTestId('crew-approval-card')).toHaveLength(2)
    act(() => { store.dispatch(updateSlot({ key: 'w1', pending_approval: false, pending_approval_info: null } as never)) })
    expect(screen.getAllByTestId('crew-approval-card')).toHaveLength(1)
  })

  it('says the decision may not have landed on a transport failure, and keeps the buttons', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    api.crewWorkerApprove.mockRejectedValue(new TypeError('Failed to fetch'))
    await renderCards([waiting('w1')])
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    expect(await screen.findByTestId('crew-approval-failure')).toHaveTextContent('This decision may not have been recorded — the request failed.')
    expect(screen.getByRole('button', { name: 'Approve' })).toBeEnabled()
    await settle()
  })

  it("quotes the server's own refusal, and keeps the buttons", async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    api.crewWorkerApprove.mockRejectedValue(new ApiError(409, "that worker's tab is closed"))
    await renderCards([waiting('w1')])
    fireEvent.click(screen.getByRole('button', { name: 'Reject' }))
    expect(await screen.findByTestId('crew-approval-failure')).toHaveTextContent("This decision wasn't recorded: that worker's tab is closed")
    expect(screen.getByRole('button', { name: 'Reject' })).toBeEnabled()
    await settle()
  })

  it('says the request is already decided on a 404, and takes the buttons away', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    api.crewWorkerApprove.mockRejectedValue(new ApiError(404, 'no pending approval'))
    await renderCards([waiting('w1')])
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    const gone = await screen.findByTestId('crew-approval-gone')
    expect(gone).toHaveTextContent('This approval expired, was already decided, or was replaced by a newer request')
    expect(gone).toHaveAttribute('role', 'status')
    expect(screen.queryByTestId('crew-approval-failure')).toBeNull()
    // Nothing waits on it any more, so the heading stops asking for approval.
    expect(screen.getByRole('heading')).toHaveTextContent('Worker w1')
    expect(screen.getByRole('heading')).not.toHaveTextContent('needs approval')
    for (const name of ['Approve', 'Reject', 'Trust this crew member']) {
      expect(screen.getByRole('button', { name })).toBeDisabled()
    }
    await settle()
  })

  it('gives a replacement request under the same id a fresh card after a decision', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    api.crewWorkerApprove.mockResolvedValue({ ok: true })
    const row = waiting('w1')
    const store = await renderCards([row])
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(screen.queryByTestId('crew-approval-card')).toBeNull())
    await settle()
    // The same request id comes back on a new delivery, with no non-pending frame between.
    act(() => { store.dispatch(updateSlot({ key: 'w1', pending_approval: true, pending_approval_info: { ...row.pending_approval_info, request_mid: 'mid-w1-next' } } as never)) })
    expect(screen.getByRole('button', { name: 'Approve' })).toBeEnabled()
  })

  it('gives a replacement request under the same id usable buttons after a terminal refusal', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    api.crewWorkerApprove.mockRejectedValue(new ApiError(404, 'no pending approval'))
    const row = waiting('w1')
    const store = await renderCards([{ ...row, pending_approval_info: { origin: 'coordinator', request_id: 'spawn:abc', request_instance: 'i1', tool: 'spawn_run', tool_input: '', tool_kind: 'spawn' } }])
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled())
    await settle()
    act(() => { store.dispatch(updateSlot({ key: 'w1', pending_approval: true, pending_approval_info: { origin: 'coordinator', request_id: 'spawn:abc', request_instance: 'i2', tool: 'spawn_run', tool_input: '', tool_kind: 'spawn' } } as never)) })
    expect(screen.getByRole('button', { name: 'Approve' })).toBeEnabled()
    expect(screen.queryByTestId('crew-approval-failure')).toBeNull()
    expect(screen.queryByTestId('crew-approval-gone')).toBeNull()
  })

  it('stacks several requests oldest first and shows a long input whole', async () => {
    // Approve authorizes the whole input, so no part of it is hidden from the card.
    const long = 'x'.repeat(2050)
    const first = crewApprovalRequests([waiting('a')] as never, 'root', new Map(), 1000)
    expect(first.map(r => r.worker)).toEqual(['a'])
    const both = crewApprovalRequests([waiting('b'), waiting('a')] as never, 'root', new Map(), 2000)
    expect(both.map(r => r.worker)).toEqual(['a', 'b'])
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    const row = waiting('c')
    await renderCards([{ ...row, pending_approval_info: { ...row.pending_approval_info, tool_input: long } }])
    const pre = screen.getByRole('region', { name: 'The exact tool input' })
    expect(pre.textContent).toBe(long)
  })

  it.each([false, true])('gives each request of one worker its own card, and a new one leaves the first in place (compact=%s)', async compact => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    const row = waiting('w1')
    const store = await renderCards([row], compact)
    const [first] = screen.getAllByTestId('crew-approval-card')
    const info = row.pending_approval_info
    const second = { ...info, request_id: 'rid-2', request_mid: 'mid-2', tool_input: 'aws s3 rb s3://logs' }
    act(() => { store.dispatch(updateSlot({ key: 'w1', pending_approval: true, pending_approval_info: { ...info, more: [second] } } as never)) })
    const cards = screen.getAllByTestId('crew-approval-card')
    expect(cards).toHaveLength(2)
    expect(cards[0]).toBe(first)
    expect(within(cards[1]).getByRole('region', { name: 'The exact tool input', hidden: true })).toHaveTextContent('aws s3 rb s3://logs')
    api.crewWorkerApprove.mockResolvedValue({ ok: true })
    fireEvent.click(within(cards[1]).getByRole('button', { name: 'Reject' }))
    await settle()
    expect(api.crewWorkerApprove).toHaveBeenCalledWith('root', 'w1', 'reject', 'rid-2', 'mid-2', '')
  })

  it('prints a command once, and no report or repeated title above it', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [{ key: 'w1', task: 'Worker w1', summary: 'The describe call waits on a card', group: 'approval' }] })
    const row = waiting('w1')
    const input = JSON.stringify({ command: 'aws ec2 terminate-instances' }, null, 2)
    await renderCards([{ ...row, pending_approval_info: { ...row.pending_approval_info, tool: 'aws ec2 terminate-instances', tool_input: input } }])
    await settle()
    const text = screen.getByTestId('crew-approval-card').textContent ?? ''
    expect(text.split('aws ec2 terminate-instances')).toHaveLength(2)
    expect(text.split('Worker w1')).toHaveLength(2)
    expect(text).toContain('list files')
    expect(text).not.toContain('describe call')
  })

  it.each([
    ['rm -rf build', '{"command": "rm -rf build"}', true],
    ['rm -rf build', 'rm -rf build', true],
    ['rm -rf build', '{"command": "rm -rf build", "cwd": "/srv"}', false],
    ['Delete the build', '{"command": "rm -rf build"}', false],
    ['', '', false],
  ])('inputIsTheTool(%j, %j) is %s', (tool, input, same) => {
    expect(inputIsTheTool(tool, input)).toBe(same)
  })

  it('keeps a first-use AWS card on the full form in the compact stack, its text beside Approve', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    const aws = waiting('aws')
    const text = 'Account: 000000000000\nRole: MadeUpVerifyRole'
    await renderCards([
      waiting('plain'),
      { ...aws, pending_approval_info: { ...aws.pending_approval_info, tool: '@kirocrew-core/aws_access', tool_input: text, trust_grantable: undefined, aws_first_use: '1' } },
    ], true)
    const [plain, card] = screen.getAllByTestId('crew-approval-card')
    // The compact row folds its input behind Details.
    expect(within(plain).getByTestId('crew-approval-details')).not.toHaveAttribute('open')
    expect(within(card).queryByTestId('crew-approval-details')).not.toBeInTheDocument()
    expect(within(card).getByRole('region', { name: 'The exact tool input' }).textContent).toBe(text)
    expect(within(card).getByRole('button', { name: 'Approve' })).toBeInTheDocument()
  })

  it('styles an edit diff line by line and still shows every character of it', async () => {
    const diff = [
      '--- /home/u/project/src/app.ts',
      '+++ /home/u/project/src/app.ts',
      '@@ -1,3 +1,3 @@',
      ' keep',
      '-old line',
      '+new line',
      '',
    ].join('\n')
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    const row = waiting('d')
    await renderCards([{ ...row, pending_approval_info: { ...row.pending_approval_info, tool: 'Replace in File', tool_kind: 'edit', tool_input: diff } }])
    const pre = screen.getByRole('region', { name: 'The exact tool input' })
    expect(pre.textContent).toBe(diff)
    const kinds = Array.from(pre.querySelectorAll('[data-diff-line]')).map(el => [el.getAttribute('data-diff-line'), el.textContent])
    expect(kinds).toEqual([
      ['old-header', '--- /home/u/project/src/app.ts'],
      ['new-header', '+++ /home/u/project/src/app.ts'],
      ['hunk', '@@ -1,3 +1,3 @@'],
      ['ctx', ' keep'],
      ['del', '-old line'],
      ['add', '+new line'],
      ['ctx', ''],
    ])
    // Nothing in the approved text becomes a control.
    expect(within(pre).queryAllByRole('link')).toHaveLength(0)
    expect(within(pre).queryAllByRole('button')).toHaveLength(0)
  })

  it('says so when the worker list cannot be read, and keeps the cards decidable', async () => {
    api.crewWorkers.mockRejectedValue(new Error('500'))
    await renderCards([waiting('w1')])
    expect(await screen.findByTestId('crew-approval-workers-error')).toHaveTextContent('Could not load the crew.')
    // The exact tool input and the decisions do not depend on the list.
    expect(screen.getByRole('region', { name: 'The exact tool input' })).toHaveTextContent('ls w1')
    expect(screen.getByRole('button', { name: 'Approve' })).toBeEnabled()
  })

  it('renders nothing when no worker waits', async () => {
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [] })
    await renderCards([{ key: 'root', crew_mode_root: true }])
    expect(screen.queryByTestId('crew-approval-cards')).toBeNull()
  })

  it.each([false, true])('draws hidden characters in the tool name, purpose, task and input as their code (compact %s)', async compact => {
    const rlo = String.fromCodePoint(0x202e)
    api.crewWorkers.mockResolvedValue({ root: 'root', workers: [{ key: 'w1', task: `Fix${rlo} the build`, group: 'approval' }] })
    const slot = waiting('w1')
    const info = { ...slot.pending_approval_info, tool: `Shell${rlo}`, tool_input: `echo hi #${rlo} x`, tool_purpose: `list${rlo} files` }
    await renderCards([{ key: 'root', crew_mode_root: true }, { ...slot, pending_approval_info: info }], compact)
    const card = screen.getByTestId('crew-approval-card')
    expect(await within(card).findByText('Fix[U+202E] the build')).toBeInTheDocument()
    const shown = [card.textContent ?? '', ...Array.from(card.querySelectorAll('[title]'), el => el.getAttribute('title') ?? '')].join('\n')
    expect(shown).toContain('Shell[U+202E]')
    expect(shown).toContain('list[U+202E] files')
    expect(shown).not.toContain(rlo)
  })
})
