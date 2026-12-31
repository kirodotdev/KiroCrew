import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, renderHook, screen, waitFor, within } from '@testing-library/react'
import { createTestStore, renderWithProviders } from './helpers'
import AttentionCard, { RestoredQuestionNotice } from '../pages/chat/command-center/AttentionCard'
import { api, ApiError } from '../api/client'
import * as transport from '../chat-core/transport/sendTurn'
import { buildCommandCenter, type AttentionItem } from '../pages/chat/command-center/model'
import { __resetPaneDraftsForTests } from '../utils/chatPaneDrafts'
import { __resetForTests, loadDrafts } from '../utils/chatDrafts'
import { registerMainComposer } from '../utils/composerRestore'
import { i18nT } from '../i18n/t'
import { useTranscriptAnnouncement } from '../hooks/useTranscriptAnnouncement'
// At module scope: the first load of every catalog takes seconds, and more under
// host load, which is too long to spend inside one test's timeout.
import { i18next } from '../i18n/all'

/** Jev's consent for `Auto` mode, set per test rather than fetched. */
const jev = vi.hoisted(() => ({ consented: false }))
vi.mock('../pages/chat/useJevAutoSend', () => ({ useJevAutoSend: () => jev.consented }))

const approval: AttentionItem = { id: 'approval:child:r1', kind: 'approval', slot: 'child', native: true, approvalMode: 'normal', approval: { id: 'r1', instance: 'inst-r1', request_mid: 'row-r1', slot: 'dashboard:child', tool: 'shell', tool_input: 'git status' } }
/** The two requests the fixture can name: the runner's own row, or the coordinator record. */
const NATIVE_R1 = { origin: 'native', id: 'r1', slot: 'child', mid: 'row-r1' }
const COORDINATOR_R1 = { origin: 'coordinator', id: 'r1', slot: 'dashboard:child', instance: 'inst-r1' }
const question: AttentionItem = { id: 'question:q1', kind: 'question', slot: 'child', question: { slot: 'child', ask_id: 'q1', questions: [{ question: 'Which scope?', options: [{ label: 'Backend' }, { label: 'Frontend' }] }] } }

const storeWithChatDraft = () => {
  const initial = createTestStore().getState()
  return createTestStore({ ...initial, chat: { ...initial.chat, pendingQuestions: {
    child: { slot: 'child', ask_id: 'q1', questions: question.question!.questions, draftActive: true, draftAnswers: { 'Which scope?': 'Frontend' } },
  } } })
}

describe('task dashboard input routing', () => {
  beforeEach(() => vi.restoreAllMocks())

  it('leads with each requested action when two requests belong to the same session', () => {
    renderWithProviders(<>
      <AttentionCard item={approval} title="Release session" />
      <AttentionCard item={{ ...approval, id: 'second', approval: { ...approval.approval!, id: 'r2', tool_input: 'npm test' } }} title="Release session" />
    </>)
    const headings = screen.getAllByRole('heading', { level: 3 })
    expect(headings).toHaveLength(2)
    expect(headings[0]).not.toHaveTextContent('Release session')
    expect(headings[0].textContent).not.toBe(headings[1].textContent)
    expect(screen.getAllByText('From session: Release session')).toHaveLength(2)
    expect(screen.queryByText('Release session')).not.toBeInTheDocument()
    expect(screen.getAllByRole('region', { name: 'Approval required' }).map(node => node.textContent)).toEqual(['git status', 'npm test'])
  })

  it.each([true, false])('shows only the stated purpose and truthful rejection semantics (native=%s)', native => {
    renderWithProviders(<AttentionCard item={{ ...approval, native, approval: { ...approval.approval!, tool_purpose: 'Inspect the isolated release workspace' } }} title="Worker" />)
    expect(screen.getByText('Inspect the isolated release workspace')).toBeVisible()
    expect(screen.getByText('Normal asks before tools that require approval.')).toBeVisible()
    expect(screen.getByText('Responding here resolves this request. Other views show the result when refreshed.')).toBeVisible()
    expect(screen.getByText('Reject once refuses this request. Permission mode stays the same.')).toBeVisible()
  })

  it('explicitly reports missing purpose instead of substituting session context', () => {
    renderWithProviders(<AttentionCard item={approval} title="Worker" context="Release the product" />)
    expect(screen.getByText('The agent did not provide a reason for this request.')).toBeVisible()
  })

  it('does not auto-approve in Normal mode and routes one explicit click to the exact slot/request', async () => {
    const decide = vi.spyOn(api, 'decideApproval').mockResolvedValue({ ok: true })
    renderWithProviders(<AttentionCard item={approval} title="Backend worker" />)
    expect(decide).not.toHaveBeenCalled()
    expect(screen.getByText(/Approval required/)).toHaveTextContent('Normal')
    fireEvent.click(screen.getByRole('button', { name: 'Approve once' }))
    await waitFor(() => expect(decide).toHaveBeenCalledWith(NATIVE_R1, 'approve'))
    expect(decide).toHaveBeenCalledTimes(1)
    expect(await screen.findByText('Your response was recorded.')).toBeInTheDocument()
  })

  it('does not say Approve once when a yes covers the session', async () => {
    const decide = vi.spyOn(api, 'decideApproval').mockResolvedValue({ ok: true })
    renderWithProviders(<AttentionCard item={{ ...approval, approval: { ...approval.approval!, session_allow: 'aws ec2' } }} title="Worker" />)
    const allow = screen.getByRole('button', { name: 'Allow for this session: all aws ec2 commands' })
    // The command cannot be undone, so the yes to all of them says so.
    expect(screen.getByTestId('high-risk-line')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Approve once' })).toBeNull()
    fireEvent.click(allow)
    await waitFor(() => expect(decide).toHaveBeenCalledWith(expect.objectContaining({ scope: 'session' }), 'approve'))
  })

  it('warns on a cloud command that cannot be undone outside Trust too', () => {
    renderWithProviders(<AttentionCard item={{ ...approval, approval: { ...approval.approval!, soft_confirm: 'aws-s3-rb' } }} title="Worker" />)
    expect(screen.getByRole('button', { name: 'Allow once' })).not.toHaveClass('bg-accent')
    expect(screen.getByTestId('high-risk-line')).toBeInTheDocument()
  })

  it.each([true, false])('rejects only this request without changing permission mode (native=%s)', async (native) => {
    const decide = vi.spyOn(api, 'decideApproval').mockResolvedValue({ ok: true })
    renderWithProviders(<AttentionCard item={{ ...approval, native }} title="Worker" />)
    fireEvent.click(screen.getByRole('button', { name: 'Reject once' }))
    await waitFor(() => expect(decide).toHaveBeenCalledWith(native ? NATIVE_R1 : COORDINATOR_R1, 'reject_once'))
    expect(decide).toHaveBeenCalledTimes(1)
  })

  it('approves only the coordinator origin and recorded slot, not a normalized native identity', async () => {
    const decide = vi.spyOn(api, 'decideApproval').mockResolvedValue({ ok: true })
    renderWithProviders(<AttentionCard item={{ ...approval, native: false }} title="Worker" />)
    fireEvent.click(screen.getByRole('button', { name: 'Approve once' }))
    await waitFor(() => expect(decide).toHaveBeenCalledWith(COORDINATOR_R1, 'approve'))
    expect(decide).toHaveBeenCalledTimes(1)
  })

  it.each([true, false])('retires stale origin-bound approvals without falling back (native=%s)', async native => {
    const decide = vi.spyOn(api, 'decideApproval').mockRejectedValue(new ApiError(404, 'expired'))
    renderWithProviders(<AttentionCard item={{ ...approval, native }} title="Worker" />)
    fireEvent.click(screen.getByRole('button', { name: 'Approve once' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Approve once' })).not.toBeInTheDocument())
    // One decide, on the card's own origin: a refusal never retries the other.
    expect(decide).toHaveBeenCalledTimes(1)
    expect(decide).toHaveBeenCalledWith(native ? NATIVE_R1 : COORDINATOR_R1, 'approve')
    expect(screen.queryByText('Your response was recorded.')).not.toBeInTheDocument()
  })

  it('refuses a card whose request cannot be named, sending nothing', async () => {
    const decide = vi.spyOn(api, 'decideApproval')
    renderWithProviders(<AttentionCard item={{ ...approval, native: false, approval: { ...approval.approval!, instance: undefined } }} title="Worker" />)
    fireEvent.click(screen.getByRole('button', { name: 'Approve once' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Approve once' })).not.toBeInTheDocument())
    expect(decide).not.toHaveBeenCalled()
  })

  it('serializes each target onto its own route', async () => {
    const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response(JSON.stringify({ ok: true }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
    await api.decideApproval({ origin: 'coordinator', id: 'request/id', slot: 'slack:thread/id', instance: 'inst-1' }, 'approve')
    let [url, init] = fetch.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/approvals/request%2Fid/approve?origin=coordinator&slot=slack%3Athread%2Fid&instance=inst-1')
    expect(init.method).toBe('POST')
    await api.decideApproval({ origin: 'native', id: 'request/id', slot: 'slot/id', mid: 'row-wire' }, 'reject_once')
    ;[url, init] = fetch.mock.calls[1] as [string, RequestInit]
    expect(url).toBe('/api/chat/slots/slot%2Fid/approve')
    expect(JSON.parse(init.body as string)).toEqual({ action: 'rejected_once', request_id: 'request/id', request_mid: 'row-wire', origin: 'native', response_id: expect.stringMatching(/^r_/) })
  })

  it('keeps a generic conflict retryable without switching origin or claiming success', async () => {
    const decide = vi.spyOn(api, 'decideApproval').mockRejectedValue(new ApiError(409, 'Conflict'))
    renderWithProviders(<AttentionCard item={{ ...approval, native: false }} title="Worker" />)
    fireEvent.click(screen.getByRole('button', { name: 'Approve once' }))
    await screen.findByText('Conflict')
    expect(screen.getByRole('button', { name: 'Approve once' })).toBeEnabled()
    expect(decide).toHaveBeenCalledTimes(1)
    expect(decide).toHaveBeenCalledWith(COORDINATOR_R1, 'approve')
    expect(screen.queryByText('Your response was recorded.')).not.toBeInTheDocument()
  })

  it.each(['recorded', 'expired'])('keeps a colliding native command actionable after the coordinator is %s', async outcome => {
    const decide = vi.spyOn(api, 'decideApproval').mockImplementation(async target => {
      if (target.origin === 'coordinator' && outcome === 'expired') throw new ApiError(404, 'expired')
      return { ok: true }
    })
    const card = (coordinator: boolean) => {
      const item = buildCommandCenter({ root: 'child',
        slots: [{ key: 'child', messages: 0, running: true, pending_approval: true, pending_approval_info: { origin: coordinator ? 'coordinator' : 'native', request_mid: 'row-same', request_id: 'same', tool: 'shell', tool_input: 'native command', tool_kind: 'execute' } }],
        subagents: {}, workflows: [], questions: [],
        approvals: coordinator ? [{ id: 'same', instance: 'inst-same', slot: 'dashboard:child', tool: 'shell', tool_input: 'coordinator command' }] : [],
      }).attention[0]
      return <AttentionCard key={item.id} item={item} title="Worker" />
    }
    const { rerender } = renderWithProviders(card(true))
    expect(screen.getByRole('region', { name: 'Approval required' })).toHaveTextContent('coordinator command')
    fireEvent.click(screen.getByRole('button', { name: 'Approve once' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Approve once' })).not.toBeInTheDocument())
    rerender(card(true))
    expect(screen.queryByRole('button', { name: 'Approve once' })).not.toBeInTheDocument()
    rerender(card(false))
    expect(screen.getByRole('region', { name: 'Approval required' })).toHaveTextContent('native command')
    fireEvent.click(screen.getByRole('button', { name: 'Approve once' }))
    await waitFor(() => expect(decide).toHaveBeenLastCalledWith({ origin: 'native', id: 'same', slot: 'child', mid: 'row-same' }, 'approve'))
    expect(decide).toHaveBeenCalledTimes(2)
    expect(decide.mock.calls[0][0]).toEqual({ origin: 'coordinator', id: 'same', slot: 'dashboard:child', instance: 'inst-same' })
  })

  it('does not carry a delivered state into a reused native request ID', async () => {
    const decide = vi.spyOn(api, 'decideApproval').mockResolvedValue({ ok: true })
    const card = (request_mid: string) => {
      const [item] = buildCommandCenter({ root: 'child', slots: [{ key: 'child', messages: 0, running: true, pending_approval: true,
        pending_approval_info: { origin: 'native', request_id: 'same', request_mid, tool: 'shell', tool_input: 'pwd', tool_kind: 'execute' } }],
      subagents: {}, workflows: [], questions: [], approvals: [] }).attention
      return <AttentionCard key={item.id} item={item} title="Worker" />
    }
    const { rerender } = renderWithProviders(card('old-row'))
    fireEvent.click(screen.getByRole('button', { name: 'Approve once' }))
    await screen.findByText('Your response was recorded.')
    rerender(card('replacement-row'))
    fireEvent.click(screen.getByRole('button', { name: 'Reject once' }))
    await waitFor(() => expect(decide).toHaveBeenLastCalledWith({ origin: 'native', id: 'same', slot: 'child', mid: 'replacement-row' }, 'reject_once'))
    expect(decide).toHaveBeenCalledTimes(2)
  })

  it('renders simultaneous colliding origins and routes each button to its own registry', async () => {
    const decide = vi.spyOn(api, 'decideApproval').mockResolvedValue({ ok: true })
    const items = buildCommandCenter({ root: 'child',
      slots: [{ key: 'child', messages: 0, running: true, pending_approval: true, pending_approval_info: { origin: 'native', request_mid: 'row-same', request_id: 'same', tool: 'native tool', tool_input: 'native command', tool_kind: 'execute' } }],
      subagents: {}, workflows: [], questions: [],
      approvals: [{ id: 'same', instance: 'inst-same', slot: 'dashboard:child', tool: 'coordinator tool', tool_input: 'coordinator command' }],
    }).attention
    renderWithProviders(<>{items.map(item => <AttentionCard key={item.id} item={item} title="Worker" />)}</>)
    expect(screen.getAllByRole('button', { name: 'Approve once' })).toHaveLength(2)
    const nativeCard = screen.getByText('native command').closest('section')!
    const coordinatorCard = screen.getByText('coordinator command').closest('section')!
    fireEvent.click(within(nativeCard).getByRole('button', { name: 'Approve once' }))
    await waitFor(() => expect(decide).toHaveBeenCalledWith({ origin: 'native', id: 'same', slot: 'child', mid: 'row-same' }, 'approve'))
    expect(decide).toHaveBeenCalledTimes(1)
    expect(within(coordinatorCard).getByRole('button', { name: 'Reject once' })).toBeEnabled()
    fireEvent.click(within(coordinatorCard).getByRole('button', { name: 'Reject once' }))
    await waitFor(() => expect(decide).toHaveBeenCalledWith({ origin: 'coordinator', id: 'same', slot: 'dashboard:child', instance: 'inst-same' }, 'reject_once'))
    expect(decide).toHaveBeenCalledTimes(2)
  })

  it.each([[undefined, false], ['coordinator', false], [undefined, true], ['native', false]] as const)('offers Open session without guessed permission buttons for origin=%s, inventory=%s', (origin, inventory) => {
    const decide = vi.spyOn(api, 'decideApproval')
    const [item] = buildCommandCenter({ root: 'child',
      slots: [{ key: 'child', messages: 0, running: true, pending_approval: true, pending_approval_info: { origin, request_id: 'same', tool: 'shell', tool_input: 'command', tool_kind: 'execute' } }],
      subagents: {}, workflows: [], questions: [], approvals: inventory ? [{ id: 'same', slot: 'dashboard:child' }] : [],
    }).attention
    renderWithProviders(<AttentionCard item={item} title="Worker" />)
    expect(screen.getByRole('link', { name: 'Open session' })).toHaveAttribute('href', '/chat?sid=child')
    expect(screen.queryByRole('button', { name: 'Approve once' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Reject once' })).not.toBeInTheDocument()
    expect(screen.getByText('This view cannot verify the request. Open the session to review and respond.')).toBeVisible()
    expect(screen.queryByText(/Approval required|Permission mode:|Normal asks before tools|Only your explicit submission/)).not.toBeInTheDocument()
    expect(decide).not.toHaveBeenCalled()
  })

  it.each([['1', 1], [undefined, 0]] as const)('says of a request that only its session answers whether the safety check flagged it (%s)', (safety_flagged, shown) => {
    const [item] = buildCommandCenter({ root: 'child',
      slots: [{ key: 'child', messages: 0, running: true, pending_approval: true, pending_approval_info: { origin: 'native', request_id: 'same', request_mid: 'row', deny_override: '1', safety_flagged, tool: 'shell', tool_input: 'command', tool_kind: 'execute' } }],
      subagents: {}, workflows: [], questions: [], approvals: [],
    }).attention
    renderWithProviders(<AttentionCard item={item} title="Worker" />)
    expect(screen.queryByRole('button', { name: 'Approve once' })).toBeNull()
    expect(screen.queryAllByText("Kiro's safety check flagged this step.")).toHaveLength(shown)
  })

  it('keeps the complete approval command verbatim in a focusable scrolling preview', () => {
    const command = JSON.stringify({ command: `git show --format=%H ${'very-long-ref-'.repeat(30)}\\n` })
    const { container } = renderWithProviders(<AttentionCard item={{ ...approval, approval: { ...approval.approval!, tool_input: command } }} title="Worker" />)
    const preview = container.querySelector('pre')!
    expect(preview.textContent).toBe(command)
    expect(preview).toHaveAttribute('tabindex', '0')
    expect(preview).toHaveClass('overflow-auto', 'whitespace-pre', 'break-normal')
    expect(screen.getByText(/Approval required/)).toHaveTextContent('Permission mode: Normal')
  })

  it('styles an edit diff line by line without changing a character of it', () => {
    const diff = '--- /p/a.ts\n+++ /p/a.ts\n@@ -1 +1 @@\n-old\n+new'
    const { container } = renderWithProviders(<AttentionCard item={{ ...approval, approval: { ...approval.approval!, tool: 'Replace in File', tool_input: diff } }} title="Worker" />)
    const preview = container.querySelector('pre')!
    expect(preview.textContent).toBe(diff)
    expect(Array.from(preview.querySelectorAll('[data-diff-line]')).map(el => el.getAttribute('data-diff-line')))
      .toEqual(['old-header', 'new-header', 'hunk', 'del', 'add'])
  })

  it('locks a double click and keeps a failed approval retryable', async () => {
    let reject!: (error: Error) => void
    const approve = vi.spyOn(api, 'decideApproval').mockReturnValue(new Promise((_resolve, no) => { reject = no }))
    renderWithProviders(<AttentionCard item={approval} title="Worker" />)
    const button = screen.getByRole('button', { name: 'Approve once' })
    fireEvent.click(button)
    fireEvent.click(button)
    await waitFor(() => expect(approve).toHaveBeenCalledTimes(1))
    await act(async () => reject(new Error('Offline')))
    expect(await screen.findByText('Offline')).toBeInTheDocument()
    await waitFor(() => expect(button).toBeEnabled())
    expect(screen.queryByText('Your response was recorded.')).not.toBeInTheDocument()
  })

  it('answers a blocking question by ID, never by sending to the active chat', async () => {
    const answer = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true })
    const send = vi.spyOn(transport, 'sendTurn')
    const store = createTestStore()
    renderWithProviders(<AttentionCard item={question} title="Worker" />, { store })
    expect(screen.getByRole('heading', { name: 'Worker' })).toBeVisible()
    expect(screen.queryByText('From session: Worker')).not.toBeInTheDocument()
    fireEvent.click(screen.getByText('Backend'))
    fireEvent.click(screen.getByRole('button', { name: 'Send answer' }))
    await waitFor(() => expect(answer).toHaveBeenCalledWith('q1', { 'Which scope?': 'Backend' }))
    await waitFor(() => expect(store.getState().chat.questionsSettled.q1).toBe(true))
    expect(send).not.toHaveBeenCalled()
  })

  it.each([
    { reason: 'expired', body: JSON.stringify({ code: 'question_not_found', reason: 'expired' }) },
    { reason: 'a legacy response', body: '' },
  ])('restores both surface drafts when the ask ended $reason', async ({ body }) => {
    __resetPaneDraftsForTests(); localStorage.clear(); __resetForTests()
    vi.spyOn(api, 'answerQuestion').mockRejectedValue(new ApiError(404, 'gone', body))
    const send = vi.spyOn(transport, 'sendTurn')
    const store = storeWithChatDraft()
    renderWithProviders(<AttentionCard item={question} title="Worker" />, { store })
    fireEvent.click(screen.getByText('Backend'))
    fireEvent.click(screen.getByRole('button', { name: 'Send answer' }))
    await waitFor(() => expect(loadDrafts().child).toBe('Backend\n\nFrontend'))
    expect(store.getState().chat.questionsSettled.q1).toBeUndefined()
    expect(store.getState().chat.pendingQuestions.child).toBeUndefined()
    // The submission was rejected, so it surfaces as an error (ErrorNotice), with
    // no agent hand-off: the restored answer now sits in that session's composer.
    // Names the session (the card's title) and the question, so it reads as its own ask.
    expect(screen.getByRole('alert')).toHaveTextContent('The agent in "Worker" stopped waiting for "Which scope?". Your answers are in that session\'s composer')
    expect(screen.queryByRole('button', { name: /Ask the agent/i })).toBeNull()
    expect(store.getState().chat.slotMessages?.child?.some(m => m.role === 'notice')).not.toBe(true)
    expect(store.getState().chat.slotMessages?.child?.some(m => m.role === 'error' && /^The agent in "Worker" stopped waiting for "Which scope\?"/.test(m.content))).toBe(true)
    expect(screen.queryByRole('button', { name: 'Send answer' })).not.toBeInTheDocument()
    expect(send).not.toHaveBeenCalled()
  })

  it.each(['answered', 'composer', 'queued'])(
    'discards both surface drafts when another window reports the ask as %s',
    async (reason) => {
      __resetPaneDraftsForTests(); localStorage.clear(); __resetForTests()
      const body = JSON.stringify({ code: 'question_not_found', reason })
      vi.spyOn(api, 'answerQuestion').mockRejectedValue(new ApiError(404, 'gone', body))
      const send = vi.spyOn(transport, 'sendTurn')
      const store = storeWithChatDraft()
      renderWithProviders(<AttentionCard item={question} title="Worker" />, { store })
      fireEvent.click(screen.getByText('Backend'))
      fireEvent.click(screen.getByRole('button', { name: 'Send answer' }))
      await waitFor(() => expect(store.getState().chat.questionsSettled.q1).toBe(true))
      expect(store.getState().chat.pendingQuestions.child).toBeUndefined()
      expect(loadDrafts().child).toBeUndefined()
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Send answer' })).not.toBeInTheDocument()
      expect(send).not.toHaveBeenCalled()
    },
  )

  it('names the fix when the server refuses the answers as too long', async () => {
    __resetPaneDraftsForTests(); localStorage.clear(); __resetForTests()
    const body = JSON.stringify({ error: 'answers together exceed 8000 characters', code: 'answers_too_long' })
    vi.spyOn(api, 'answerQuestion').mockRejectedValue(new ApiError(400, 'answers together exceed 8000 characters', body))
    const send = vi.spyOn(transport, 'sendTurn')
    renderWithProviders(<AttentionCard item={question} title="Worker" />)
    fireEvent.click(screen.getByText('Backend'))
    fireEvent.click(screen.getByRole('button', { name: 'Send answer' }))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Your answers are too long to send. Shorten them and submit again.')
    expect(alert).not.toHaveTextContent('exceed 8000')
    // Retryable: the card stays, the draft is kept, nothing was sent.
    expect(screen.getByRole('button', { name: 'Send answer' })).toBeInTheDocument()
    expect(send).not.toHaveBeenCalled()
  })

  it('restores an expired answer into the main chat composer showing that session', async () => {
    __resetPaneDraftsForTests(); localStorage.clear(); __resetForTests()
    vi.spyOn(api, 'answerQuestion').mockRejectedValue(new ApiError(404, 'gone'))
    const got: string[] = []
    const unregister = registerMainComposer((slot, text) => { if (slot !== 'child') return false; got.push(text); return true })
    renderWithProviders(<AttentionCard item={question} title="Worker" />)
    fireEvent.click(screen.getByText('Backend'))
    fireEvent.click(screen.getByRole('button', { name: 'Send answer' }))
    await waitFor(() => expect(got).toEqual(['Backend']))
    expect(loadDrafts().child).toBeUndefined()
    unregister()
  })

  it('retires an expired approval without claiming it was approved or offering another submission', async () => {
    vi.spyOn(api, 'decideApproval').mockRejectedValue(new ApiError(404, 'expired'))
    renderWithProviders(<AttentionCard item={approval} title="Worker" />)
    fireEvent.click(screen.getByRole('button', { name: 'Approve once' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Approve once' })).not.toBeInTheDocument())
    expect(screen.queryByText('Your response was recorded.')).not.toBeInTheDocument()
    // The gone approval is status, not an error (#18203), in the sentence every
    // approval surface uses.
    expect(screen.getByText(i18nT('components.approvalCard.approval_no_longer_pending')).closest('[role]')).toHaveAttribute('role', 'status')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    // Nothing waits on it any more, so the card stops saying it needs approval.
    expect(screen.queryByText(i18nT('commandCenter.approval_needed'), { exact: false })).not.toBeInTheDocument()
    expect(screen.queryByText(i18nT('commandCenter.reject_help'))).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open session' })).toHaveAttribute('href', '/chat?sid=child')
  })

  it.each([false, true])('preserves the selected answer after an uncertain direct delivery (snapshot running=%s)', async running => {
    const initial = createTestStore().getState()
    const store = createTestStore({ ...initial, dashboard: { ...initial.dashboard, slots: [{ key: 'child', messages: 0, running }] } })
    const send = vi.spyOn(transport, 'sendTurn').mockResolvedValue({ status: 'unknown', body: {} })
    const dismiss = vi.spyOn(api, 'dismissQuestionCard')
    renderWithProviders(<AttentionCard item={{ ...question, question: { ...question.question!, ask_id: undefined, card_id: 'card', native: true } }} title="Worker" />, { store })
    fireEvent.click(screen.getByText('Backend'))
    fireEvent.click(screen.getByRole('button', { name: 'Send answer' }))
    await screen.findByText(/Delivery is uncertain/)
    expect(send).toHaveBeenCalledWith({ slot: 'child', message: 'Which scope?: Backend', ...(running ? { steer: true } : {}) })
    expect(dismiss).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Send answer' })).toBeEnabled()
    expect(send).toHaveBeenCalledTimes(1)
  })

  it.each([true, false])('names the card it answers only in the bell: Command Center sends a draft it kept past its card (bell=%s)', async (bare) => {
    const send = vi.spyOn(transport, 'sendTurn').mockResolvedValue({ status: 'dispatched', body: {} })
    vi.spyOn(api, 'dismissQuestionCard').mockResolvedValue({ ok: true })
    renderWithProviders(<AttentionCard bare={bare} item={{ ...question, question: { ...question.question!, ask_id: undefined, card_id: 'card' } }} title="Worker" />)
    fireEvent.click(screen.getByText('Backend'))
    fireEvent.click(screen.getByRole('button', { name: 'Send answer' }))
    await waitFor(() => expect(send).toHaveBeenCalledWith({ slot: 'child', message: 'Which scope?: Backend', ...(bare ? { race: { answers: 'card' } } : {}) }))
  })

  it.each([true, false])('steers only a native answer while its own slot is busy (native=%s)', async (native) => {
    const initial = createTestStore().getState()
    const store = createTestStore({ ...initial, chat: { ...initial.chat, activeSlot: 'child', slotRunning: true } })
    const send = vi.spyOn(transport, 'sendTurn').mockResolvedValue({ status: 'queued', body: {} })
    vi.spyOn(api, 'dismissQuestionCard').mockResolvedValue({ ok: true })
    renderWithProviders(<AttentionCard item={{ ...question, question: { ...question.question!, ask_id: undefined, card_id: 'card', native } }} title="Worker" />, { store })
    fireEvent.click(screen.getByText('Backend'))
    fireEvent.click(screen.getByRole('button', { name: 'Send answer' }))
    await screen.findByText('Your response was recorded.')
    expect(send).toHaveBeenCalledWith({ slot: 'child', message: 'Which scope?: Backend', ...(native ? { steer: true } : {}) })
  })

  it.each([
    { native: true, running: true, siblingRunning: false, steer: true },
    { native: true, running: true, siblingRunning: true, steer: true },
    { native: true, running: false, siblingRunning: true, steer: false },
    { native: false, running: true, siblingRunning: true, steer: false },
  ])('uses only its owning reloaded slot snapshot: %j', async ({ native, running, siblingRunning, steer }) => {
    const initial = createTestStore().getState()
    const store = createTestStore({ ...initial,
      chat: { ...initial.chat, activeSlot: 'sibling', slotRunning: siblingRunning },
      dashboard: { ...initial.dashboard, slots: [
        { key: 'child', messages: 0, running }, { key: 'sibling', messages: 0, running: siblingRunning },
      ] },
    })
    const send = vi.spyOn(transport, 'sendTurn').mockResolvedValue({ status: 'dispatched', body: {} })
    renderWithProviders(<AttentionCard item={{ ...question, question: { ...question.question!, ask_id: undefined, native } }} title="Worker" />, { store })
    fireEvent.click(screen.getByText('Backend'))
    fireEvent.click(screen.getByRole('button', { name: 'Send answer' }))
    await screen.findByText('Your response was recorded.')
    expect(send).toHaveBeenCalledWith({ slot: 'child', message: 'Which scope?: Backend', ...(steer ? { steer: true } : {}) })
  })

  it('sends only the latest trailing [OPTIONS:] choice as a bare label when the user changes their mind', async () => {
    const send = vi.spyOn(transport, 'sendTurn').mockResolvedValue({ status: 'dispatched', body: {} })
    const dismiss = vi.spyOn(api, 'dismissQuestionCard')
    const [item] = buildCommandCenter({ root: 'child', slots: [{ key: 'child', messages: 2, running: false, has_options: true, options: ['Fix all 3', 'Keep it'] }],
      subagents: {}, workflows: [], questions: [], approvals: [] }).attention
    renderWithProviders(<AttentionCard item={item} title="Worker" />)
    expect(screen.getByText('The session is waiting for your choice.')).toBeVisible()
    fireEvent.click(screen.getByText('Fix all 3'))
    fireEvent.click(screen.getByText('Keep it'))
    fireEvent.click(screen.getByRole('button', { name: 'Send answer' }))
    await screen.findByText('Your response was recorded.')
    expect(send).toHaveBeenCalledWith({ slot: 'child', message: 'Keep it' })
    expect(dismiss).not.toHaveBeenCalled()
  })

  it('names the reply its choice answers, and says so when that wait is already over', async () => {
    const send = vi.spyOn(transport, 'sendTurn').mockResolvedValue({ status: 'refused', body: { code: 'wait_over' }, reason: 'gateway text' } as never)
    const [item] = buildCommandCenter({ root: 'child', slots: [{ key: 'child', messages: 2, running: false, has_options: true, options: ['Fix all 3', 'Keep it'], options_ts: '2026-12-24T10:00:00+00:00' }],
      subagents: {}, workflows: [], questions: [], approvals: [] }).attention
    const onAnswer = vi.fn()
    const onAnswerFailed = vi.fn()
    renderWithProviders(<AttentionCard bare item={item} title="Worker" onAnswer={onAnswer} onAnswerFailed={onAnswerFailed} />)
    fireEvent.click(screen.getByText('Keep it'))
    fireEvent.click(screen.getByRole('button', { name: 'Send answer' }))
    expect(await screen.findByText(i18nT('pages.chat.elicitationCard.no_longer_pending'))).toBeInTheDocument()
    expect(send).toHaveBeenCalledWith({ slot: 'child', message: 'Keep it', race: { answers: '2026-12-24T10:00:00+00:00' } })
    // The host no longer counts this item as answered here.
    expect(onAnswer).toHaveBeenCalledOnce()
    expect(onAnswerFailed).toHaveBeenCalledOnce()
    expect(screen.queryByText('Your response was recorded.')).toBeNull()
  })

  it('speaks the answer it sends in the transcript showing that session, as a composer send is', async () => {
    vi.spyOn(transport, 'sendTurn').mockResolvedValue({ status: 'dispatched', body: {} })
    const thread = renderHook(() => useTranscriptAnnouncement(undefined, false, undefined, 'child', undefined, 0, { speaker: 'You', own: true }, true))
    const [item] = buildCommandCenter({ root: 'child', slots: [{ key: 'child', messages: 2, running: false, has_options: true, options: ['Fix all 3', 'Keep it'] }],
      subagents: {}, workflows: [], questions: [], approvals: [] }).attention
    renderWithProviders(<AttentionCard item={item} title="Worker" />)
    fireEvent.click(screen.getByText('Keep it'))
    fireEvent.click(screen.getByRole('button', { name: 'Send answer' }))
    await screen.findByText('Your response was recorded.')
    expect(thread.result.current.announcement).toBe('You: Keep it')
  })

  it('says when options are left for the session, and keeps a card whose every option was withheld', () => {
    const card = (options: string[]) => {
      const [item] = buildCommandCenter({ root: 'child', slots: [{ key: 'child', messages: 2, running: false, has_options: true, options }],
        subagents: {}, workflows: [], questions: [], approvals: [] }).attention
      return renderWithProviders(<AttentionCard item={item} title="Worker" />)
    }
    const note = 'Some options can only be answered in the session.'
    const mixed = card(['/clear', 'Keep it'])
    expect(screen.getByText(note)).toBeVisible()
    expect(screen.getByText('Keep it')).toBeVisible()
    expect(screen.queryByText('/clear')).not.toBeInTheDocument()
    mixed.unmount()
    const allWithheld = card(['/clear', '@deploy'])
    expect(screen.getByText(note)).toBeVisible()
    expect(screen.getByText('The session is waiting for your choice.')).toBeVisible()
    allWithheld.unmount()
    card(['Keep it'])
    expect(screen.queryByText(note)).not.toBeInTheDocument()
  })

  it('keeps an in-progress options pick through a language switch', async () => {
    const [item] = buildCommandCenter({ root: 'child', slots: [{ key: 'child', messages: 2, running: false, has_options: true, options: ['Fix all 3', 'Keep it'] }],
      subagents: {}, workflows: [], questions: [], approvals: [] }).attention
    const view = renderWithProviders(<AttentionCard item={item} title="Worker" />)
    fireEvent.click(screen.getByText('Fix all 3'))
    expect(screen.getByRole('button', { name: 'Send answer' })).toBeEnabled()
    try {
      await act(async () => { await i18next.changeLanguage('ja') })
      view.rerender(<AttentionCard item={{ ...item, question: { ...item.question!, questions: item.question!.questions.map(q => ({ ...q })) } }} title="Worker" />)
      expect(screen.getByText('Fix all 3').closest('[aria-pressed="true"], [aria-checked="true"]')).not.toBeNull()
    } finally {
      await act(async () => { await i18next.changeLanguage('en') })
    }
  })

  it('treats a card the answer already retired as done, not as an error', async () => {
    vi.spyOn(transport, 'sendTurn').mockResolvedValue({ status: 'dispatched', body: { ok: true } })
    const dismiss = vi.spyOn(api, 'dismissQuestionCard').mockRejectedValue(new ApiError(404, 'no pending question card for that slot and card_id'))
    renderWithProviders(<AttentionCard item={{ ...question, question: { ...question.question!, ask_id: undefined, card_id: 'card' } }} title="Worker" />)
    fireEvent.click(screen.getByText('Backend'))
    fireEvent.click(screen.getByRole('button', { name: 'Send answer' }))
    await screen.findByText('Your response was recorded.')
    await waitFor(() => expect(dismiss).toHaveBeenCalledTimes(1))
    expect(screen.queryByText(/no pending question card/)).not.toBeInTheDocument()
  })

  it('never sends the answer twice when retiring its already-delivered card fails', async () => {
    const send = vi.spyOn(transport, 'sendTurn').mockResolvedValue({ status: 'dispatched', body: { ok: true } })
    vi.spyOn(api, 'dismissQuestionCard').mockRejectedValue(new Error('Retirement failed'))
    renderWithProviders(<AttentionCard item={{ ...question, question: { ...question.question!, ask_id: undefined, card_id: 'card' } }} title="Worker" />)
    fireEvent.click(screen.getByText('Backend'))
    fireEvent.click(screen.getByRole('button', { name: 'Send answer' }))
    await screen.findByText('Retirement failed')
    expect(screen.queryByRole('button', { name: 'Send answer' })).not.toBeInTheDocument()
    expect(send).toHaveBeenCalledTimes(1)
  })
})

/** A follow-up choice is a chip send, so it takes the composer's busy decision
 *  for its slot: steer, queue or auto per the slot's busy-send mode. It used to
 *  send with no steer flag, queueing (or parking behind sub-agents) in Steer
 *  mode. */
describe('task dashboard follow-up answers follow the busy-send mode', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
    jev.consented = false
  })

  async function answer(row: Record<string, unknown>, { consent = false } = {}) {
    jev.consented = consent
    const slotRow = { key: 'child', messages: 2, has_options: true, options: ['Fix all 3', 'Keep it'], ...row }
    // The card is built while the session waits idle on its choice; what it
    // answers into is the slot as the store sees it at the press (a turn can
    // start, or sub-agents finish, while the card stays mounted).
    const [item] = buildCommandCenter({ root: 'child', slots: [{ ...slotRow, running: false } as never], subagents: {}, workflows: [], questions: [], approvals: [] }).attention
    const initial = createTestStore().getState()
    const store = createTestStore({ ...initial, chat: { ...initial.chat, activeSlot: 'front' }, dashboard: { ...initial.dashboard, slots: [slotRow as never] } })
    const send = vi.spyOn(transport, 'sendTurn').mockResolvedValue({ status: 'dispatched', body: { ok: true } })
    renderWithProviders(<AttentionCard item={item} title="Worker" />, { store })
    fireEvent.click(screen.getByText('Keep it'))
    fireEvent.click(screen.getByRole('button', { name: 'Send answer' }))
    await screen.findByText('Your response was recorded.')
    return send
  }
  const setMode = (mode: string) => localStorage.setItem('mc-busy-send-mode:child', mode)

  it('sends plainly while the session is idle', async () => {
    const send = await answer({ running: false })
    expect(send).toHaveBeenCalledWith({ slot: 'child', message: 'Keep it' })
  })

  it('steers past the sub-agent hold in Steer mode', async () => {
    const send = await answer({ running: false, subagents_running: true })
    expect(send).toHaveBeenCalledWith({ slot: 'child', message: 'Keep it', steer: true })
  })

  it('steers a running turn in Steer mode', async () => {
    const send = await answer({ running: true })
    expect(send).toHaveBeenCalledWith({ slot: 'child', message: 'Keep it', steer: true })
  })

  it('queues in Queue mode', async () => {
    setMode('queue')
    const send = await answer({ running: true })
    expect(send).toHaveBeenCalledWith({ slot: 'child', message: 'Keep it' })
  })

  it('carries steer=auto in Auto mode while a turn runs and Jev is consented', async () => {
    setMode('auto')
    const send = await answer({ running: true }, { consent: true })
    expect(send).toHaveBeenCalledWith({ slot: 'child', message: 'Keep it', steer: 'auto' })
  })
})

describe('RestoredQuestionNotice', () => {
  it('names the session and the question when both are known', () => {
    renderWithProviders(<RestoredQuestionNotice slot="child" question="Which scope?" title="Worker" onDismiss={() => {}} />)
    expect(screen.getByRole('status')).toHaveTextContent('The agent in "Worker" stopped waiting for "Which scope?"')
    expect(screen.getByRole('link', { name: /Open session/ })).toHaveAttribute('href', '/chat?sid=child')
  })

  it('names only the question when the host has no title for the slot', () => {
    renderWithProviders(<RestoredQuestionNotice slot="child" question="Which scope?" onDismiss={() => {}} />)
    const text = screen.getByRole('status').textContent ?? ''
    expect(text).toContain('stopped waiting for "Which scope?"')
    expect(text).not.toContain('The agent in')
  })

  it('keeps the unnamed wording rather than empty quotes when no question is known', () => {
    renderWithProviders(<RestoredQuestionNotice slot="child" title="Worker" onDismiss={() => {}} />)
    const text = screen.getByRole('status').textContent ?? ''
    expect(text).toContain('stopped waiting for this question')
    expect(text).not.toContain('""')
  })
})
