/**
 * An open inbox row explains itself: Background, then Why you, above the
 * answer; an approval's consequences under its buttons and never a
 * recommendation; an [OPTIONS:] reply rendered through the sanitizing markdown
 * renderer.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { AttentionItem } from '../../pages/chat/command-center/model'
import type { ChatSlot } from '../../types'
import { createTestStore } from '../../test/helpers'
import { InboxWithCard } from './InboxWithCard.testHarness'
import { buildInboxItems } from './notificationInboxModel'
import type { InboxItemExtra } from './inboxBriefModel'
import type { NotificationInboxData } from './useNotificationInbox'

vi.mock('../../pages/chat/useJevAutoSend', () => ({ useJevAutoSend: () => false }))

const SLOTS: ChatSlot[] = [{ key: 's1', title: 'Runtime Fabric', messages: 1, running: false },
  { key: 's2', title: 'PR fix', messages: 1, running: false, has_options: true, options: ['Rerun', 'Leave it'], options_ts: 't1', last_message: 'short' }]
const approval: AttentionItem = { id: 'approval:s1:a1:i1', slot: 's1', kind: 'approval', native: false, approvalMode: 'normal',
  approval: { id: 'a1', instance: 'i1', slot: 's1', tool: 'shell', tool_input: 'git push origin HEAD', tool_purpose: 'Push the merged round so CI reruns.' } }
const question: AttentionItem = { id: 'question:s1:q1', slot: 's1', kind: 'question', question: { slot: 's1', ask_id: 'q1',
  brief: { background: 'Round 31 is merged.', why_you: 'Only you decide what the inbox keeps.' },
  questions: [{ question: 'Where do quiet notes go?', recommended: 'Keep', recommended_reason: 'Nothing is lost.',
    options: [{ label: 'Keep', consequence: 'Readable later.' }, { label: 'Drop', consequence: 'Gone for good.' }] }] } }
const followUp: AttentionItem = { id: 'options:s2:t1:Rerun', slot: 's2', kind: 'question',
  question: { slot: 's2', followUp: true, questions: [{ question: '', options: [{ label: 'Rerun' }, { label: 'Leave it' }] }] } }

function renderInbox(attention: AttentionItem[], extras: Record<string, InboxItemExtra> = {}) {
  const items = buildInboxItems({ attention, notes: [], marks: { retiredApprovals: {}, dismissFailed: {} }, slots: SLOTS })
  const inbox: NotificationInboxData = {
    items, extras: new Map(Object.entries(extras)), loading: false, stale: false,
    onQuestionDraftChange: () => {}, onQuestionSend: () => {}, questionDraft: () => undefined, crewGaps: [], restoredQuestionNotices: [], dismissRestoredQuestionNotice: () => {}, extrasFailed: false, settleNote: () => {}, settleFailed: {},
  }
  const store = createTestStore({ dashboard: { slots: SLOTS } } as never)
  return render(<QueryClientProvider client={new QueryClient()}><Provider store={store}><MemoryRouter>
    <InboxWithCard inbox={inbox} />
  </MemoryRouter></Provider></QueryClientProvider>)
}
const partsOf = (root: ParentNode) => Array.from(root.querySelectorAll('[data-brief-part]')).map(n => n.getAttribute('data-brief-part'))

afterEach(() => vi.restoreAllMocks())

describe('inbox row brief', () => {
  it('a question: Background then Why you above the card, which carries the recommendation and consequences', () => {
    const { container } = renderInbox([question])
    const brief = screen.getByTestId('notification-inbox-brief')
    expect(partsOf(brief)).toEqual(['background', 'why_you'])
    expect(within(brief).getByText('Background')).toBeInTheDocument()
    expect(within(brief).getByText('Round 31 is merged.')).toBeInTheDocument()
    expect(within(brief).getByText('Only you decide what the inbox keeps.')).toBeInTheDocument()
    expect(brief.querySelector('[data-brief-part="why_you"]')).toHaveTextContent(/^Why you/)
    // The brief sits above the answer control.
    const card = screen.getByRole('button', { name: /Keep Recommended/ })
    expect(brief.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.getByTestId('question-option-reason')).toHaveTextContent('Nothing is lost.')
    expect(screen.getAllByTestId('question-option-consequence').map(n => n.textContent)).toEqual(['Readable later.', 'Gone for good.'])
    expect(partsOf(container)).not.toContain('consequences')
  })

  it('draws only the parts that have content', () => {
    const bare = { ...question, question: { ...question.question!, brief: { why_you: 'Only you decide.' } } }
    renderInbox([bare])
    expect(partsOf(screen.getByTestId('notification-inbox-brief'))).toEqual(['why_you'])
  })

  it('an approval: the chat context, its purpose as why you, consequences above the buttons, and never a recommendation', () => {
    const { container } = renderInbox([approval], { [approval.id]: {
      context: { request: { text: 'Merge round 31', truncated: true }, last_reply: { text: 'Ready to push.', truncated: false } },
      brief: { background: 'The agent says approve this.', why_you: 'Approve is recommended.' },
      ...({ recommended: 'approve' } as object),
    } })
    expect(partsOf(container)).toEqual(['background', 'why_you', 'consequences', 'consequences-body'])
    // Only the cut text says so.
    expect(screen.getAllByTestId('notification-inbox-brief-truncated')).toHaveLength(1)
    expect(within(screen.getByTestId('notification-inbox-card')).getByText('Push the merged round so CI reruns.')).toBeInTheDocument()
    // The agent's reason for the action, labelled as that: it does not say why this person.
    expect(screen.getByText('Reason given')).toBeInTheDocument()
    expect(screen.queryByText('Why you')).toBeNull()
    expect(screen.getByText('Merge round 31')).toBeInTheDocument()
    expect(screen.queryByText('The agent says approve this.')).toBeNull()
    expect(screen.queryByText('Approve is recommended.')).toBeNull()
    expect(screen.queryByText('Recommended')).toBeNull()
    const approve = screen.getByRole('button', { name: 'Approve once' })
    const consequences = container.querySelector('[data-brief-part="consequences"]')!
    // What each choice leads to is read before the footer that makes it.
    expect(approve.compareDocumentPosition(consequences) & Node.DOCUMENT_POSITION_PRECEDING).toBeTruthy()
    expect(consequences).toHaveTextContent(/Approve once: .*Reject once: /)
  })

  it('an approval with no stated reason says so where the reason would be', () => {
    renderInbox([{ ...approval, approval: { ...approval.approval!, tool_purpose: '' } }])
    const why = screen.getByTestId('notification-inbox-brief').querySelector('[data-brief-part="why_you"]')!
    expect(why).toHaveTextContent('Reason givenThe agent did not provide a reason for this request.')
  })

  it('an approval whose yes covers the session says so on its button and promises no one-call yes', () => {
    const kept: AttentionItem = { ...approval, approval: { ...approval.approval!, session_allow: 'limit:Daily spend' } }
    const { container } = renderInbox([kept])
    expect(screen.getByRole('button', { name: 'Allow for this session: Daily spend' })).toBeInTheDocument()
    const consequences = container.querySelector('[data-brief-part="consequences"]')!
    expect(consequences).toHaveTextContent('Reject once: ')
    expect(consequences).not.toHaveTextContent('Approve once')
    expect(consequences).not.toHaveTextContent('asks again')
  })

  it('an [OPTIONS:] reply renders whole, as sanitized markdown, without its tag line', async () => {
    const { container } = renderInbox([followUp], { [followUp.id]: {
      context: { request: { text: 'Fix the CI', truncated: false } },
      brief: { reply: { text: 'The **Windows** test timed out.\n\n<script>window.__pwned = 1</script><img src=x onerror="window.__pwned=2">\n\nRerun or leave it?\n[OPTIONS: Rerun | Leave it]', truncated: false } },
    } })
    const brief = screen.getByTestId('notification-inbox-brief')
    expect(await within(brief).findByText('Windows')).toBeInTheDocument()
    expect(brief.querySelector('strong')).toHaveTextContent('Windows')
    expect(brief.textContent).toContain('Rerun or leave it?')
    expect(brief.textContent).not.toContain('[OPTIONS:')
    expect(container.querySelector('script')).toBeNull()
    expect(container.querySelector('[onerror]')).toBeNull()
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined()
    expect(within(brief).getByText('Fix the CI')).toBeInTheDocument()
  })
})
