/**
 * The cards on the desktop agent panel's page: a card is its own face, grown
 * out of the orb with the run's Stop in the slot and no steps, field or orb
 * control; one card shows at a time, the approval first; its request is said
 * once while the run's status line stays; after it the panel goes back to the
 * run's card. The question
 * card is the compact one, and the grants card under the typing face widens
 * its row to 312 pt. The cards' own rulings, the arm included, are
 * `DesktopAgentApproval.test.tsx`'s and `PendingQuestionCard.compact.test.tsx`'s;
 * the arm takes every press at once here (`desktopAgentPageSetup.tsx`).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { bridge, endDesktopAgentPageCase, fx, mount, panel, panelHidden, panelShown, ready, resetDesktopAgentPageCase, SLOT, state, viewIs } from '../../test/desktopAgentPageSetup'
import { api } from '../../api/client'
import { appendSlotMessage, resolveNativeApprovalRows, setQuestionCard, setQuestionDraft } from '../../store/chatSlice'
import { i18nT } from '../../i18n/t'
import { denyOverrideFamilyLine } from '../../components/DenyOverrideDropdown'
import { FIELD_FACE_GRANTS, FIELD_FACE_NARROW } from './DesktopAgentFieldRow'
import { AWAY_ATTR } from '../../components/pressArm'
import { INPUT_MODE_STORAGE_KEY } from './useDesktopAgentPanel'

const CARD = { role: 'permission', content: 'Click in Notes', cls: 'msg msg-p', meta: { approval_id: 'ap-1', tool_call_id: 'call-1' } }
const QUESTIONS = [{ question: 'Which note?', options: [{ label: 'Groceries' }, { label: 'Work' }] }]
const face = () => screen.getByTestId('desktop-agent-island')

beforeEach(() => {
  resetDesktopAgentPageCase()
  localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
})

afterEach(() => {
  vi.useRealTimers()
  delete window.computerUseGrantAPI
  endDesktopAgentPageCase()
})

describe('desktop agent panel: a card\'s face', () => {
  it('an approval is its own face: the Stop in the slot, the request, Deny and Allow, and nothing of the run', async () => {
    fx.approval = { pendingApproval: { role: 'permission', content: '' }, approvalLabel: 'Click in Notes' }
    mount(state('running'))
    const card = await screen.findByTestId('desktop-agent-approval')
    expect(panel()).toHaveAttribute('data-view', 'island')
    expect(face()).toHaveAttribute('data-card', 'approval')
    expect(within(card).getByTestId('desktop-agent-stop')).toHaveAccessibleName(i18nT('desktopAgent.panel.stop'))
    // Stop shows its word, and its box grows with it.
    expect(within(card).getByTestId('desktop-agent-stop-word')).toHaveTextContent(/^Stop$/)
    expect(within(card).getByTestId('desktop-agent-stop').parentElement).not.toHaveClass('size-7')
    expect(within(card).getByTestId('desktop-agent-approval-request')).toHaveTextContent('Click in Notes')
    expect(within(face()).getAllByRole('button').map(b => b.getAttribute('data-testid'))).toEqual(['desktop-agent-stop', 'desktop-agent-deny', 'desktop-agent-allow'])
    expect(screen.queryByTestId('desktop-agent-run-row')).toBeNull()
    expect(screen.queryByTestId('desktop-agent-field')).toBeNull()
    // Nothing in the card holds the keys when it comes.
    expect(face().contains(document.activeElement)).toBe(false)
  })

  it('a security rule\'s card is said by what the rule protects, never by its command', async () => {
    fx.approval = {
      pendingApproval: { role: 'permission', content: '' },
      approvalLabel: 'Running: rm -rf /',
      approvalDenyRule: 'rm -rf /.*',
      approvalDenyFamily: 'wipe',
      approvalDenyCommand: 'rm -rf /',
    }
    mount(state('running'))
    await screen.findByTestId('desktop-agent-approval')
    expect(screen.getByTestId('desktop-agent-card-said').textContent).toBe(denyOverrideFamilyLine('wipe'))
  })

  it('a security rule\'s card with no command is said by what the rule protects, then the call', async () => {
    fx.approval = {
      pendingApproval: { role: 'permission', content: '' },
      approvalLabel: 'Tool: Delete files in Finder',
      approvalDenyRule: 'delete .*',
      approvalDenyFamily: 'wipe',
      approvalDenyCommand: '',
    }
    mount(state('running'))
    await screen.findByTestId('desktop-agent-approval')
    expect(screen.getByTestId('desktop-agent-card-said').textContent).toBe(`${denyOverrideFamilyLine('wipe')} Tool: Delete files in Finder`)
  })

  it('a question the person began says the question its card opens at, and nothing more as they answer', async () => {
    const view = mount(state('running'))
    const two = [{ question: 'Which note?', options: [{ label: 'Groceries' }] }, { question: 'Which folder?', options: [{ label: 'Home' }] }]
    act(() => {
      view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: two }))
      view.store.dispatch(setQuestionDraft({ slot: SLOT, answers: { 'Which note?': 'Groceries' } }))
    })
    await screen.findByTestId('desktop-agent-question')
    const said = screen.getByTestId('desktop-agent-card-said')
    expect(said).toHaveTextContent(/^Which folder\?$/)
    expect(screen.getByTestId('compact-question-text')).toHaveTextContent('Which folder?')
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.questionCard.previous_question') }))
    act(() => { view.store.dispatch(setQuestionDraft({ slot: SLOT, answers: {} })) })
    expect(said).toHaveTextContent(/^Which folder\?$/)
  })

  it.each(['its answer still on the way', 'its answer failed'])('a question an approval covers comes back as it was: %s', async how => {
    let fail = (_: Error) => {}
    vi.spyOn(api, 'answerQuestion').mockImplementation(() => new Promise((_, reject) => { fail = reject }) as never)
    const view = mount(state('running'))
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: QUESTIONS })) })
    await screen.findByTestId('desktop-agent-question')
    fireEvent.click(screen.getByRole('button', { name: 'Groceries' }))
    fireEvent.click(screen.getByTestId('compact-question-submit'))
    expect(api.answerQuestion).toHaveBeenCalledTimes(1)
    fx.approval = { pendingApproval: { role: 'permission', content: '' }, approvalLabel: 'Click in Notes' }
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'assistant', content: 'One moment.' } as never })) })
    await screen.findByTestId('desktop-agent-approval')
    expect(screen.queryByTestId('desktop-agent-question')).toBeNull()
    if (how === 'its answer failed') await act(async () => { fail(new Error('offline')) })
    fx.approval = {}
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'assistant', content: 'Go on.' } as never })) })
    const card = await screen.findByTestId('desktop-agent-question')
    if (how === 'its answer failed') {
      expect(within(card).getByRole('alert')).toHaveTextContent(i18nT('components.pendingQuestionCard.answer_failed'))
      expect(screen.getByTestId('compact-question-submit')).not.toBeDisabled()
      return
    }
    expect(screen.getByTestId('compact-question-submit')).toBeDisabled()
    fireEvent.click(screen.getByTestId('compact-question-submit'))
    expect(api.answerQuestion).toHaveBeenCalledTimes(1)
  })

  it('a panel nobody can see holds its cards out of view, so their time starts again as it shows', async () => {
    fx.approval = { pendingApproval: { role: 'permission', content: '' }, approvalLabel: 'Click in Notes' }
    mount(state('running'))
    const card = await screen.findByTestId('desktop-agent-approval')
    const held = () => card.closest(`[${AWAY_ATTR}]`)
    expect(held()).toBeNull()
    act(() => panelHidden())
    expect(held()).toBe(panel())
    // Told at a show and as the panel is placed again: the cards read their place anew.
    const reads = vi.fn()
    window.addEventListener('resize', reads)
    act(() => panelShown())
    window.removeEventListener('resize', reads)
    expect(reads).toHaveBeenCalledTimes(1)
    expect(held()).toBeNull()
  })

  it.each([
    ['a press', () => { fireEvent.pointerDown(panel()) }],
    ['a key', () => { fireEvent.keyDown(panel(), { key: 'Shift' }) }],
    ['a move of the pointer', () => { fireEvent.pointerMove(panel(), { pointerType: 'mouse' }) }],
  ])('an app that says only that the panel went out of view holds them until %s, which counts as unseen itself', async (_what, input) => {
    delete (bridge as { onPanelShown?: unknown }).onPanelShown
    mount(state('running'))
    await ready()
    expect(panel()).not.toHaveAttribute(AWAY_ATTR)
    act(() => panelHidden())
    expect(panel()).toHaveAttribute(AWAY_ATTR)
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    act(input)
    expect(panel()).toHaveAttribute(AWAY_ATTR)
    act(() => { vi.advanceTimersByTime(0) })
    expect(panel()).not.toHaveAttribute(AWAY_ATTR)
    // A lock right after an input wins.
    act(input)
    act(() => panelHidden())
    act(() => { vi.advanceTimersByTime(1_000) })
    expect(panel()).toHaveAttribute(AWAY_ATTR)
  })

  it('an app that says neither never holds them', async () => {
    delete (bridge as { onPanelShown?: unknown }).onPanelShown
    delete (bridge as { onPanelHidden?: unknown }).onPanelHidden
    mount(state('running'))
    await ready()
    expect(panel()).not.toHaveAttribute(AWAY_ATTR)
  })

  it('before the window took the page\'s first size no key answers a card nobody sees', async () => {
    fx.approval = { pendingApproval: { role: 'permission', content: '' }, approvalLabel: 'Click in Notes' }
    fx.placed = false
    const view = mount(state('running'))
    const deny = await screen.findByTestId('desktop-agent-deny')
    fireEvent.click(deny)
    expect(fx.handleApprovalAction).not.toHaveBeenCalled()
    expect(fireEvent.keyDown(deny, { key: 'Tab' })).toBe(false)
    fx.placed = true
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: QUESTIONS })) })
    expect(fireEvent.keyDown(deny, { key: 'Tab' })).toBe(true)
    fireEvent.click(screen.getByTestId('desktop-agent-deny'))
    expect(fx.handleApprovalAction).toHaveBeenCalledExactlyOnceWith('rejected')
  })

  it('the request is said once as the card comes, and the run\'s status line stays', async () => {
    fx.approval = { pendingApproval: { role: 'permission', content: '' }, approvalLabel: 'Click in Notes' }
    mount(state('running'))
    await screen.findByTestId('desktop-agent-approval')
    const said = screen.getByTestId('desktop-agent-card-said')
    expect(said).toHaveAttribute('aria-live', 'polite')
    expect(said).toHaveClass('sr-only')
    expect(said).toHaveTextContent(/^Click in Notes$/)
    expect(screen.getByTestId('desktop-agent-status')).toHaveTextContent(i18nT('desktopAgent.panel.status_working'))
  })

  it('one card at a time, the approval first: the question comes once the approval is answered', async () => {
    const view = mount(state('running'))
    await viewIs('island')
    act(() => {
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: CARD }))
      view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: QUESTIONS }))
    })
    await screen.findByTestId('desktop-agent-approval')
    expect(screen.queryByTestId('compact-question-card')).toBeNull()
    act(() => { view.store.dispatch(resolveNativeApprovalRows({ id: 'ap-1', slot: SLOT, decision: 'approved' })) })
    const question = await screen.findByTestId('compact-question-card')
    expect(face()).toHaveAttribute('data-card', 'question')
    expect(screen.queryByTestId('desktop-agent-approval')).toBeNull()
    expect(within(question).getByText('Which note?')).toBeInTheDocument()
    expect(screen.getByTestId('desktop-agent-card-said')).toHaveTextContent(/^Which note\?$/)
  })

  it.each([['error', 1], ['granted', 0]] as const)('a notice of the kind %s is cleared %i times as the next card takes the place of its own', async (approvalNoticeKind, times) => {
    fx.approval = { approvalNotice: 'the notice', approvalNoticeKind }
    const view = mount(state('running'))
    await viewIs('island')
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: CARD })) })
    await screen.findByTestId('desktop-agent-approval')
    fx.setApprovalNotice.mockClear()
    // The card that got no answer waits on, beside whatever else the chat gets.
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: QUESTIONS })) })
    expect(fx.setApprovalNotice).not.toHaveBeenCalled()
    act(() => {
      view.store.dispatch(resolveNativeApprovalRows({ id: 'ap-1', slot: SLOT, decision: 'approved' }))
      view.store.dispatch(appendSlotMessage({ slot: SLOT, message: { ...CARD, meta: { approval_id: 'ap-2', tool_call_id: 'call-2' } } }))
    })
    expect(fx.setApprovalNotice.mock.calls).toEqual(Array(times).fill([null]))
  })

  it('the question card is the compact one, with the run\'s Stop and its word in its head row', async () => {
    const view = mount(state('running'))
    await viewIs('island')
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: QUESTIONS })) })
    const question = await screen.findByTestId('compact-question-card')
    expect(within(question).getByTestId('desktop-agent-stop')).toBeInTheDocument()
    expect(within(question).getByTestId('desktop-agent-stop-word')).toHaveTextContent(/^Stop$/)
    expect(within(question).getByTestId('desktop-agent-stop').parentElement).not.toHaveClass('size-7')
    expect(within(question).getByPlaceholderText(i18nT('components.questionCard.custom_answer'))).toBeInTheDocument()
    expect(screen.queryByPlaceholderText(i18nT('components.questionCard.or_type_a_custom_answer'))).toBeNull()
    expect(face().contains(document.activeElement)).toBe(false)
  })

  it('a 500-character question scrolls in its own 96 pt box in the body: the head row holds Stop and what the card is, and Submit and Dismiss stay in view under the body', async () => {
    const long = '買い物メモに牛乳を足す前に、どのリストを今のまま残すか教えてください。'.repeat(20).slice(0, 500)
    expect(long).toHaveLength(500)
    const view = mount(state('running'))
    await viewIs('island')
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: [{ header: '確認', question: long, options: [{ label: '残す' }, { label: '変える' }] }] })) })
    const card = await screen.findByTestId('compact-question-card')
    const head = within(card).getByTestId('compact-question-head')
    const body = within(card).getByTestId('compact-question-body')
    const question = within(card).getByText(long)
    expect(body).toContainElement(question)
    expect(head).not.toContainElement(question)
    expect(head).not.toContainElement(within(card).getByTestId('compact-question-header'))
    // A fixed row: Stop and two words that never wrap.
    expect(head).toHaveClass('h-(--da-row)', 'shrink-0')
    expect(within(head).getByTestId('desktop-agent-card-state')).toHaveTextContent(i18nT('desktopAgent.panel.card_has_question'))
    expect(within(head).getByTestId('desktop-agent-card-state')).toHaveClass('truncate')
    expect(within(card).getByTestId('compact-question-text')).toHaveClass('max-h-24', 'overflow-y-auto')
    const answers = within(card).getByTestId('compact-question-answers')
    for (const id of ['compact-question-submit', 'compact-question-dismiss']) {
      expect(body, id).not.toContainElement(within(card).getByTestId(id))
      expect(answers, id).toContainElement(within(card).getByTestId(id))
    }
    // The question still names the choices.
    expect(screen.getByRole('group', { name: long })).toBe(within(card).getByTestId('compact-question-choices'))
  })

  it('a long card scrolls only its body: Stop stays in the head row, outside the scroller, and the first control', async () => {
    // A question near the server's limits: 333 characters, a header and six long choices.
    const long = 'Before I change anything in the Groceries note, which of these lists should I keep as they are? '.repeat(4).slice(0, 333)
    const choices = Array.from({ length: 6 }, (_, i) => ({ label: `Choice ${i + 1}: keep the list as it is and add the new items at the end of it, under a heading with today's date` }))
    const view = mount(state('running'))
    await viewIs('island')
    act(() => { view.store.dispatch(setQuestionCard({ slot: SLOT, ask_id: 'ask-1', questions: [{ header: 'Groceries', question: long, options: choices }] })) })
    const card = await screen.findByTestId('compact-question-card')
    const head = within(card).getByTestId('compact-question-head')
    const body = within(card).getByTestId('compact-question-body')
    // The whole way down, to the last choice.
    act(() => {
      body.scrollTop = body.scrollHeight
      fireEvent.scroll(body)
    })
    const stop = screen.getByTestId('desktop-agent-stop')
    expect(head).toContainElement(stop)
    expect(body).not.toContainElement(stop)
    expect(body).not.toContainElement(head)
    expect(body).not.toContainElement(within(card).getByTestId('compact-question-submit'))
    expect(within(card).getByTestId('compact-question-answers')).toContainElement(within(card).getByTestId('compact-question-submit'))
    expect(body).toHaveClass('overflow-y-auto')
    // Nothing from Stop up to the face scrolls: only the body does.
    for (let el: HTMLElement | null = stop; el && el !== face().parentElement; el = el.parentElement) {
      expect(el.className, el.dataset.testid ?? el.tagName).not.toMatch(/(^|\s)overflow-(y-)?(auto|scroll)(\s|$)/)
    }
    expect(within(face()).getAllByRole('button')[0]).toBe(stop)
  })

  it('an approval keeps Stop in its head row, over the body that scrolls with the request and its answers', async () => {
    fx.approval = { pendingApproval: { role: 'permission', content: '' }, approvalLabel: 'Click in Notes', approvalDenyRule: 'rule-1', approvalDenyFamily: 'filesystem', approvalDenyCommand: 'rm -rf ~/Notes/archive\n'.repeat(12) }
    mount(state('running'))
    const card = await screen.findByTestId('desktop-agent-approval')
    const head = within(card).getByTestId('desktop-agent-approval-head')
    const body = within(card).getByTestId('desktop-agent-approval-body')
    const stop = screen.getByTestId('desktop-agent-stop')
    expect(head).toContainElement(stop)
    expect(body).toContainElement(screen.getByTestId('desktop-agent-approval-request'))
    expect(body).not.toContainElement(stop)
    expect(body).toContainElement(screen.getByTestId('desktop-agent-deny'))
    for (let el: HTMLElement | null = stop; el && el !== face().parentElement; el = el.parentElement) {
      expect(el.className, el.dataset.testid ?? el.tagName).not.toMatch(/(^|\s)overflow-(y-)?(auto|scroll)(\s|$)/)
    }
    expect(within(face()).getAllByRole('button')[0]).toBe(stop)
  })

  it('while a Stop is on its way, an approval\'s head row says Stopping after its Stop, as a question\'s does', async () => {
    vi.spyOn(api, 'stopDesktopAgent').mockImplementation(() => new Promise(() => {}))
    fx.approval = { pendingApproval: { role: 'permission', content: '' }, approvalLabel: 'Click in Notes' }
    mount(state('running'))
    const head = within(await screen.findByTestId('desktop-agent-approval-head'))
    expect(head.getByTestId('desktop-agent-card-state')).toHaveTextContent(i18nT('desktopAgent.panel.card_needs_ok'))
    fireEvent.click(head.getByTestId('desktop-agent-stop'))
    expect(head.getByTestId('desktop-agent-card-state')).toHaveTextContent(i18nT('desktopAgent.panel.status_stopping'))
  })

  it('after the card the panel goes back to the run', async () => {
    const view = mount(state('running'))
    await viewIs('island')
    expect(screen.getByTestId('desktop-agent-run-row')).toBeInTheDocument()
    act(() => { view.store.dispatch(appendSlotMessage({ slot: SLOT, message: CARD })) })
    await screen.findByTestId('desktop-agent-approval')
    expect(screen.queryByTestId('desktop-agent-run-row')).toBeNull()
    act(() => { view.store.dispatch(resolveNativeApprovalRows({ id: 'ap-1', slot: SLOT, decision: 'approved' })) })
    await waitFor(() => expect(screen.queryByTestId('desktop-agent-approval')).toBeNull())
    expect(panel()).toHaveAttribute('data-view', 'island')
    expect(screen.getByTestId('desktop-agent-run-row')).toBeInTheDocument()
    expect(screen.getByTestId('desktop-agent-field')).toBeInTheDocument()
    expect(screen.getByTestId('desktop-agent-card-said')).toBeEmptyDOMElement()
  })
})

describe('desktop agent panel: the grants card under the typing face', () => {
  it('widens the summoned row to 312 pt and shows the compact card', async () => {
    window.computerUseGrantAPI = { ask: vi.fn(async () => 'asked'), state: vi.fn(async () => ({ accessibility: 'missing', screen_recording: 'granted' })) } as never
    mount(state('idle'))
    await ready()
    const card = await screen.findByTestId('permissions-card')
    expect(card).toHaveAttribute('data-compact', 'true')
    await waitFor(() => expect(screen.getByTestId('desktop-agent-field-row')).toHaveAttribute('data-width', String(FIELD_FACE_GRANTS)))
    expect(FIELD_FACE_GRANTS).toBe(312)
  })

  it('keeps the narrow row while both grants are on', async () => {
    const read = vi.fn(async () => ({ accessibility: 'granted', screen_recording: 'granted' }))
    window.computerUseGrantAPI = { ask: vi.fn(async () => 'asked'), state: read } as never
    mount(state('idle'))
    await ready()
    await waitFor(() => expect(read).toHaveBeenCalled())
    expect(screen.queryByTestId('permissions-card')).toBeNull()
    expect(screen.getByTestId('desktop-agent-field-row')).toHaveAttribute('data-width', String(FIELD_FACE_NARROW))
  })
})
