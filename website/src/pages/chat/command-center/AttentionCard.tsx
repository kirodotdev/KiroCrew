import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { ArrowUpRight, Check, ShieldCheck } from 'lucide-react'
import { Link, useNavigate } from 'react-router-dom'
import { api } from '../../../api/client'
import { useAppDispatch, useAppSelector, useAppStore } from '../../../store'
import { appendSlotMessage, clearQuestionCard, isAnsweredQuestionEnding, markQuestionSettled, resolveQuestionCard, selectComposerBusy, setQuestionRequestInFlight } from '../../../store/chatSlice'
import { dismissInboxItems } from '../../../store/notificationsSlice'
import { restoreToComposer } from '../../../utils/composerRestore'
import { sessionDisplayTitle } from '../../../utils/sessionDisplayTitle'
import { memberThreadTitle } from '../../../lib/memberThreadTitle'
import type { OpenMateSessionsState } from '../../../lib/crewMode'
import { answerFailureKey, answerRejectionReason, answerRestoredCommandCenterNotice, answersAsText, questionName, type DraftAnswers } from '../../../utils/questionAnswers'
import { sendTurn } from '../../../chat-core/transport/sendTurn'
import { announceSentIn } from '../../../hooks/useTranscriptAnnouncement'
import { slotBusySteer } from '../../../components/chat-input/busySend'
import { useJevAutoSend } from '../useJevAutoSend'
import { Btn } from '../../../components/ui'
import { LEAVE_BTN_CLASS } from '../../../components/notifications/leaveButton'
import QuestionCard from '../../../components/QuestionCard'
import { ApprovalInputText } from '../../../components/ApprovalInputText'
import { showInvisible } from '../../../utils/invisibleText'
import ErrorNotice from '../../../components/ErrorNotice'
import StatusNotice from '../../../components/StatusNotice'
import { APPROVAL_MODE_KEYS, approvalTitle, askWaitIds, questionText, type AttentionItem } from './model'
import { toApiDecision } from '../../../utils/approvalDecision'
import { coordinatorTarget, nativeTarget } from '../../../types/approvalTarget'
import { ApiError, apiErrorCode, isTerminalApprovalRefusal, noPendingApprovalError } from '../../../api/apiError'
import { useCrewRoot } from '../../../components/crew/useCrewRoot'
import { reopenCrewSession } from './CrewWorkerList'
import { spawnHoldReason } from '../../../utils/spawnApprovalText'
import { approveLabel, asNamed, isIrreversible, sessionAllowLabel } from '../../../components/chat-input/sessionAllow'
import { SessionRiskLine } from '../../../components/HighRiskLine'
import { CONFIRM_DANGER_CLASS, ConfirmLabel } from '../../../components/approval-reading/ConfirmLabel'
import { ReadingView } from '../../../components/approval-reading/ReadingView'
import { SafetyFlagLine } from '../../../components/SafetyFlagLine'

export function RestoredQuestionNotice({ slot, question, title, onDismiss, onOpenSession }: {
  slot: string
  /** The retired ask's question text; empty falls back to the unnamed wording. */
  question?: string
  /** The session title the host's row shows for this slot, when it still has one. */
  title?: string
  onDismiss: () => void
  /** The host's guarded way to a session (the bell's inbox, which also closes
   *  its sheet). Without one, a plain link, which reaches no leave guard. */
  onOpenSession?: (slot: string) => void
}) {
  const { t } = useTranslation()
  return <section className="rounded-lg border border-border bg-card p-3 space-y-3">
    {/* Not an error: the answer is already saved in that session's composer, nothing was lost. */}
    <StatusNotice
      message={answerRestoredCommandCenterNotice(question ?? '', title)}
      onDismiss={onDismiss}
    />
    {onOpenSession
      ? <Btn className="border-none bg-transparent px-0 py-0 text-accent text-[12px] inline-flex items-center gap-1 hover:bg-transparent" onClick={() => { onDismiss(); onOpenSession(slot) }}>
        {t('components.notifications.notificationInbox.open_chat')}<ArrowUpRight size={13} aria-hidden="true" />
      </Btn>
      : <Link
        to={`/chat?sid=${encodeURIComponent(slot)}`}
        onClick={onDismiss}
        className="text-accent text-[12px] inline-flex items-center gap-1"
      >
        {t('commandCenter.open_session')}<ArrowUpRight size={13} />
      </Link>}
  </section>
}

/** The card's own frame, or none when a host row already draws one (`bare`). */
const cardFrame = (bare: boolean | undefined, gap: string) => bare ? gap : `rounded-lg border border-border bg-card p-3 ${gap}`

/** A Crew Mode worker's tool approval, outside the conductor's approval card:
 *  information with a link to that card, never a decision (`crewApprovalDecidableHere`). */
function CrewCardNotice({ item, title, onOpenSession, bare }: {
  item: AttentionItem
  title: string
  onOpenSession?: (slot: string) => void
  bare?: boolean
}) {
  const { t } = useTranslation()
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const navigate = useNavigate()
  const root = item.crewCard!
  const rootRow = useAppSelector(state => state.dashboard.slots.find(slot => slot.key === root))
  // A closed conductor's saved title, from the same worker-list read its crew
  // members' views use; the generic Crew Mode name until that read answers.
  const { rootTitle: savedRootTitle } = useCrewRoot(rootRow ? '' : root)
  const rootTitle = rootRow ? sessionDisplayTitle(rootRow) : savedRootTitle
  const [reopening, setReopening] = useState(false)
  const [reopenFailed, setReopenFailed] = useState(false)
  // False once this notice is gone (the person went elsewhere): a reopen that
  // lands after that must not pull them back.
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  // A closed conductor is not a live slot, so a link to its key finds no session:
  // reopen it from its saved transcript first, then go to its card. The
  // reopen needs no leave guard (it changes no route); the hand-off after it
  // takes the host's guarded exit when there is one. It moves the person only
  // when the reopened conductor took the view: a session they picked while the
  // reopen was pending wins, and so does a page they left for.
  const openClosedRoot = () => {
    if (reopening) return
    setReopening(true)
    setReopenFailed(false)
    void reopenCrewSession(dispatch, store.getState, root, rootTitle, true).then(result => {
      if (!mounted.current) return
      setReopening(false)
      if (!result.ok) { setReopenFailed(true); return }
      if (!result.activated) return
      if (onOpenSession) onOpenSession(result.key)
      else navigate(`/chat?sid=${encodeURIComponent(result.key)}`)
    })
  }
  const rollup = item.crewCount !== undefined
  const heading = rollup
    ? t('commandCenter.crew_approval_waiting', { count: item.crewCount })
    : item.approval ? approvalTitle(item.approval) || t('commandCenter.approval_needed') : t('commandCenter.approval_needed')
  const linkClass = 'text-accent text-[12px] inline-flex items-center gap-1 shrink-0'
  const linkLabel = <>{t('commandCenter.open_approval_card')}<ArrowUpRight size={13} /></>
  // Nothing is lost: the request waits on the server, and a retry is one click.
  const reopenNotice = reopenFailed && <ErrorNotice variant="inline" message={t('commandCenter.worker_reopen_failed')} askAgent />
  const onCard = <p className="text-[12px] text-warn break-words min-w-0 flex-1">{t('commandCenter.crew_approval_on_card', { name: rootTitle })}</p>
  const flag = <SafetyFlagLine flagged={item.safety_flagged || item.approval?.safety_flagged} />
  // In the bell the host row already shows the heading and its session, and the way out
  // is drawn as on every other card that leaves the bell.
  if (bare && (!rootRow || onOpenSession)) return <section className={cardFrame(bare, 'space-y-2')} data-testid="crew-approval-notice">
    {onCard}
    {flag}
    <div className="flex" data-answer-actions>
      <Btn className={LEAVE_BTN_CLASS} onClick={rootRow ? () => onOpenSession?.(root) : openClosedRoot} disabled={reopening} data-testid={rootRow ? undefined : 'crew-approval-reopen-root'}>{linkLabel}</Btn>
    </div>
    {reopenNotice}
  </section>
  return <section className={cardFrame(bare, 'space-y-2')} data-testid="crew-approval-notice">
    <div className="flex items-center gap-2 min-w-0">
      {!bare && <h3 className="text-sm font-semibold break-words min-w-0 flex-1"><ShieldCheck size={15} className="lucide-inline" />{heading}</h3>}
      {bare && onCard}
      {!rootRow
        ? <button type="button" onClick={openClosedRoot} disabled={reopening} className={`${linkClass} disabled:opacity-50 disabled:cursor-not-allowed`} data-testid="crew-approval-reopen-root">{linkLabel}</button>
        : onOpenSession
          ? <button type="button" onClick={() => onOpenSession(root)} className={linkClass}>{linkLabel}</button>
          : <Link to={`/chat?sid=${encodeURIComponent(root)}`} className={linkClass}>{linkLabel}</Link>}
    </div>
    {!bare && !rollup && <p className="text-[12px] text-muted break-words">{t('commandCenter.from_session', { name: title })}</p>}
    {!bare && onCard}
    {flag}
    {reopenNotice}
  </section>
}

/** A Bot's session waits on the person and this page leaves it out: the Bot's
 *  name and its chat, opened on its Sessions tab, which lists that session. */
function MateChatNotice({ item, title, bare }: { item: AttentionItem; title: string; bare?: boolean }) {
  const { t } = useTranslation()
  const mate = useAppSelector(state => state.dashboard.slots.find(slot => slot.key === item.slot))
  const name = (mate && memberThreadTitle(mate, [])) || title
  const openSessions: OpenMateSessionsState = { openMateSessions: true }
  return <section className={cardFrame(bare, 'space-y-2')} data-testid="mate-chat-notice">
    <div className="flex items-center gap-2 min-w-0">
      <h3 className="text-sm font-semibold break-words min-w-0 flex-1">{name}</h3>
      <Link to={mate?.agent ? `/members?member=${encodeURIComponent(mate.agent)}` : '/members'} state={mate?.agent ? openSessions : undefined} className="text-accent text-[12px] inline-flex items-center gap-1 shrink-0">{t('pages.membersPage.team_open_chat')}<ArrowUpRight size={13} /></Link>
    </div>
    <p className="text-[12px] text-warn break-words">{t('pages.membersPage.team_waiting_in_chat')}</p>
    <SafetyFlagLine flagged={item.safety_flagged} />
  </section>
}

/** A one-question draft kept under *to* instead of *from*. */
const rekeyed = (answers: DraftAnswers, from: string, to: string): DraftAnswers =>
  Object.hasOwn(answers, from) ? { [to]: answers[from] } : {}

/** Kept mounted while other inbox items are selected, preserving each answer draft. */
export default function AttentionCard({ item, title, context, onDraftChange, draftAnswers, sending = false, onOpenSession, onAnswer, onAnswerFailed, bare, beforeActions }: {
  item: AttentionItem
  title: string
  context?: string
  onDraftChange?: (answers: DraftAnswers) => void
  /** Unsent answers a host kept for this question, shown again when the card remounts. */
  draftAnswers?: DraftAnswers
  /** An answer to this question is on its way, from this card or from one closed since. */
  sending?: boolean
  /** Drawn inside a host row that already shows what the item is, its session and
   *  the way there: no frame of its own, no header and no help lines, only the
   *  answer control and what it reports. A Crew Mode or Bot notice keeps the
   *  link that is its one action. */
  bare?: boolean
  /** Drawn just above an approval's Approve and Reject, after its command: a host
   *  card says there what each choice leads to. */
  beforeActions?: ReactNode
  /** How to leave for this item's session, when the HOST must be asked first.
   *  Open session sits in this card's own header, one line above the composer
   *  holding the unsent answer, so it is the likeliest way to lose one -- and a
   *  bare `<Link>` reaches no leave guard (`NavigationLeaveGuard`: coverage is
   *  opt-in per navigation surface). A host that can unmount this subtree passes
   *  its guarded exit here; with none the link is an ordinary one, which is
   *  right where the route change does not take the draft with it. */
  onOpenSession?: (slot: string) => void
  /** Called as an answer is sent, so the host knows this item left because it was answered here. */
  onAnswer?: () => void
  /** Told when that answer did not land: it was refused, lost, or the question had ended. */
  onAnswerFailed?: () => void
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const dispatch = useAppDispatch()
  const chatStore = useAppStore()
  // After reload an inactive session may have no live chat run state yet.
  const busy = useAppSelector(state => selectComposerBusy(state, item.slot)
    || state.dashboard.slots.some(slot => slot.key === item.slot && slot.running))
  const jevAutoConsented = useJevAutoSend()
  const hadChatCardAtSubmitRef = useRef(false)
  const chatDraftAtSubmitRef = useRef('')
  const locked = useRef(false)
  // QuestionCard drops a draft whenever its payload changes, so a follow-up's
  // heading is translated once per mount: a language switch must not erase a
  // pick in progress. New labels change the item id, which remounts the card.
  const [followUpQuestions] = useState(() => item.question?.followUp
    ? item.question.questions.map((q, i) => ({ ...q, question: questionText(item.question!, i) })) : null)
  // The host keeps a follow-up's draft under no question text, as the item carries it: the
  // heading is another one once the card is opened in another language.
  const heading = followUpQuestions?.[0]?.question
  const seed = heading && draftAnswers ? rekeyed(draftAnswers, '', heading) : draftAnswers
  const keepDraft = heading && onDraftChange ? (answers: DraftAnswers) => onDraftChange(rekeyed(answers, heading, '')) : onDraftChange
  const [delivered, setDelivered] = useState(false)
  const [restored, setRestored] = useState(false)
  const [settledElsewhere, setSettledElsewhere] = useState(false)
  const restoredNotice = answerRestoredCommandCenterNotice(questionName(item.question?.questions), title)
  const mutation = useMutation({
    retry: false,
    mutationFn: async (action: { answers: Record<string, string> } | { approval: 'approve' | 'reject_once' }) => {
      if ('approval' in action && item.approval) {
        // Bound to the one request the card shows (types/approvalTarget).
        const target = item.native
          ? nativeTarget(item.approval.id, item.slot, item.approval.request_mid)
          : coordinatorTarget(item.approval.id, item.approval.slot || '', item.approval.instance)
        if (!target) throw noPendingApprovalError()
        await api.decideApproval(asNamed(target, item.approval.session_allow), toApiDecision(action.approval === 'approve' ? 'approved' : 'rejected_once'))
      } else if ('answers' in action && item.question) {
        const q = item.question
        if (q.ask_id) {
          try {
            await api.answerQuestion(q.ask_id, action.answers)
          } catch (err) {
            if (!(err instanceof ApiError && err.status === 404)) throw err
            const answered = isAnsweredQuestionEnding(answerRejectionReason(err))
            if (!answered) {
              const text = answersAsText(action.answers)
              const chatText = chatDraftAtSubmitRef.current
              const retiredElsewhere = hadChatCardAtSubmitRef.current
                && !Object.values(chatStore.getState().chat.pendingQuestions ?? {})
                  .some((card) => card.ask_id === q.ask_id)
              if (text.trim() && (!retiredElsewhere || text.trim() !== chatText.trim())) {
                restoreToComposer(item.slot, text)
                if (!retiredElsewhere || !chatText.trim()) {
                  // The server rejected this submit, so the transcript row is an ErrorNotice.
                  dispatch(appendSlotMessage({ slot: item.slot, message: { role: 'error', content: restoredNotice, cls: '' } }))
                }
              }
              if (!retiredElsewhere && chatText.trim() && chatText.trim() !== text.trim()) {
                restoreToComposer(item.slot, chatText)
              }
            }
            if (answered) {
              dispatch(markQuestionSettled({ ask_id: q.ask_id }))
              dispatch(resolveQuestionCard({ ask_id: q.ask_id, settled: true }))
            } else {
              dispatch(resolveQuestionCard({ ask_id: q.ask_id }))
            }
            onAnswerFailed?.()
            onDraftChange?.({})
            if (answered) setSettledElsewhere(true)
            else setRestored(true)
            return
          }
          dispatch(markQuestionSettled({ ask_id: q.ask_id }))
          onDraftChange?.({})
          dispatch(resolveQuestionCard({ ask_id: q.ask_id, settled: true }))
        } else {
          // A follow-up choice is sent bare, as the composer chips send it: the
          // card's question text is ours, not the agent's, so prefixing it would
          // put words in the user's mouth.
          const picked = Object.values(action.answers).join('\n')
          // A recorded question's answer names its work item, as the conductor's panel drafts it.
          const message = q.followUp ? picked
            : q.ledger_ask ? t('components.crewMode.conductor_mode_reply_draft', { t: q.ledger_ask.title, id: q.ledger_ask.item_id, answer: picked })
            : Object.entries(action.answers).map(([question, answer]) => `${question}: ${answer}`).join('\n')
          // A follow-up choice is a chip send, so it takes the composer's busy
          // decision for its slot (steer, queue or auto per the busy-send mode).
          const steer = q.followUp || q.ledger_ask ? slotBusySteer(chatStore.getState(), item.slot, jevAutoConsented) : (q.native && busy ? true : undefined)
          // Spoken at the send, as the composer's own send is.
          announceSentIn(item.slot, message)
          // The bell names the wait its card shows: answered in another window first, the gateway
          // refuses the send rather than hand it to whatever the chat asks next. Command Center
          // keeps a draft past its card and sends it as an ordinary message.
          const answers = !bare ? undefined : q.followUp ? q.reply_ts : q.card_id
          // Read before the send, which ends the reply: a hold leaves the question recorded.
          const waits = q.ledger_ask ? askWaitIds({ ...q, ledger_ask: q.ledger_ask }, chatStore.getState().dashboard.slots.find(s => s.key === item.slot)) : []
          const receipt = await sendTurn({ slot: item.slot, message, ...(steer ? { steer } : {}), ...(answers ? { race: { answers } } : {}) })
          if (receipt.status !== 'dispatched' && receipt.status !== 'queued') {
            if (receipt.body.code === 'wait_over') throw new Error(t('pages.chat.elicitationCard.no_longer_pending'))
            throw new Error(receipt.status === 'refused' ? receipt.reason || t('commandCenter.send_refused') : t('commandCenter.send_unknown'))
          }
          onDraftChange?.({})
          // Never resend after a confirmed acceptance, even if retiring the
          // visual card fails. The next inventory read reconciles server state.
          setDelivered(true)
          // The ledger drops the question only once the conductor acts on the answer, so the
          // bell takes it off now, on every device.
          if (waits.length) await dispatch(dismissInboxItems(waits))
          if (q.card_id) {
            try {
              await api.dismissQuestionCard(item.slot, q.card_id)
            } catch (err) {
              // The answer's own user row retires a stateless card server-side,
              // often before this dismiss lands: a 404 means it is already gone.
              if (!(err instanceof ApiError && err.status === 404)) throw err
            }
            dispatch(clearQuestionCard({ slot: item.slot, card_id: q.card_id }))
          }
        }
      }
      setDelivered(true)
    },
    onError: () => { onAnswerFailed?.() },
    onSettled: () => {
      locked.current = false
      if (item.question?.ask_id) {
        dispatch(setQuestionRequestInFlight({ ask_id: item.question.ask_id, inFlight: false }))
      }
      // Only the inventories a decision changes; artifact bodies and the work
      // board are unaffected, and their own frames refresh them.
      void queryClient.invalidateQueries({ queryKey: ['global-approvals'] })
      void queryClient.invalidateQueries({ queryKey: ['command-center', 'questions'] })
    },
  })
  const expired = !!item.approval && isTerminalApprovalRefusal(mutation.error)
  // A refused answer body carries a code; its prose is the server's, not the catalog's.
  const answerRefused = !!item.question?.ask_id && apiErrorCode(mutation.error) === 'answers_too_long'
  // A lost request has only the browser's own words ("Failed to fetch"), so the bell says it
  // in ours, and that a second press is safe, as its other approval rows do.
  const lost = item.approval ? 'components.notifications.notificationFeed.decision_failed_retry' : 'pages.chat.elicitationCard.answer_failed'
  const failure = answerRefused ? t(answerFailureKey(mutation.error))
    : bare && mutation.error instanceof TypeError ? t(lost)
    : mutation.error?.message
  const approvalHeading = item.approval ? approvalTitle(item.approval) || (expired ? '' : t('commandCenter.approval_needed')) : ''
  const spawnReason = item.approval && !item.native ? spawnHoldReason(item.approval.id, item.approval.tool || '') : ''
  const submit = (action: Parameters<typeof mutation.mutate>[0]) => {
    if (locked.current || sending || delivered || restored || expired) return
    locked.current = true
    if ('answers' in action && item.question?.ask_id) {
      const chatCard = Object.values(chatStore.getState().chat.pendingQuestions ?? {})
        .find((card) => card.ask_id === item.question?.ask_id)
      hadChatCardAtSubmitRef.current = !!chatCard
      chatDraftAtSubmitRef.current = chatCard?.draftAnswers
        ? answersAsText(chatCard.draftAnswers)
        : ''
      dispatch(setQuestionRequestInFlight({ ask_id: item.question.ask_id, inFlight: true }))
    }
    onAnswer?.()
    mutation.mutate(action)
  }
  if (settledElsewhere) return null
  if (item.crewCard) return <CrewCardNotice item={item} title={title} onOpenSession={onOpenSession} bare={bare} />
  if (item.mateChat) return <MateChatNotice item={item} title={title} bare={bare} />
  return <section className={cardFrame(bare, 'space-y-3')}>
    {!bare && <div className="flex items-center gap-2 min-w-0">
      <h3 className="text-sm font-semibold break-words min-w-0 flex-1">{item.approval && <ShieldCheck size={15} className="lucide-inline" />}{approvalHeading || title}</h3>
      {onOpenSession
        ? <button type="button" onClick={() => onOpenSession(item.slot)} className="text-accent text-[12px] inline-flex items-center gap-1 shrink-0">{t('commandCenter.open_session')}<ArrowUpRight size={13} /></button>
        : <Link to={`/chat?sid=${encodeURIComponent(item.slot)}`} className="text-accent text-[12px] inline-flex items-center gap-1 shrink-0">{t('commandCenter.open_session')}<ArrowUpRight size={13} /></Link>}
    </div>}
    {!bare && item.approval && <p className="text-[12px] text-muted break-words">{t('commandCenter.from_session', { name: title })}</p>}
    {!bare && context && <p className="text-sm text-muted break-words">{context}</p>}
    {!bare && item.approval && !expired && <p className="text-[12px] text-warn">{t('commandCenter.approval_needed')}{item.approvalMode ? ` · ${t('commandCenter.permission_mode', { mode: t(APPROVAL_MODE_KEYS[item.approvalMode]) })}` : ''}</p>}
    {!bare && item.approval && !expired && item.approvalMode === 'normal' && <p className="text-[12px] text-muted">{t('commandCenter.normal_help')}</p>}
    {!bare && (item.approval || item.question) && <p className="text-[12px] text-muted">{t('commandCenter.explicit_input')}</p>}
    {!!item.sessionOnlyOptions && <p className="text-[12px] text-muted">{t(bare ? 'components.notifications.notificationInbox.chat_only_options' : 'commandCenter.session_only_options')}</p>}
    {/* No hand-off: retryable question failures retain the unsent answer draft,
        and a rejected submission's answer now sits in that session's composer,
        which the hand-off's prefill would overwrite. */}
    {/* A rejected submission is an error surface (errors-use-error-notice), even
        though its answer is safe in that session's composer. A retirement with no
        failed submission is RestoredQuestionNotice's warn-tone status instead,
        and an approval the decide found gone is status too. */}
    <StatusNotice tone="info" message={expired ? t('components.approvalCard.approval_no_longer_pending') : null} />
    <ErrorNotice message={restored ? restoredNotice : expired ? null : failure} />
    <SafetyFlagLine flagged={item.safety_flagged} />
    {restored ? null
      : delivered ? <p role="status" className="text-sm text-ok flex items-center gap-2"><Check size={15} />{t('commandCenter.recorded')}</p>
      : item.question ? <QuestionCard questions={followUpQuestions || item.question.questions} askId={item.question.ask_id} draftAnswers={seed} submitLabel={t('commandCenter.send_answer')} busy={mutation.isPending || sending} onDraftChange={keepDraft} onSubmit={answers => submit({ answers })} />
      : item.approval ? <>
        {/* A spawn held with a reason says it below: "no reason given" would contradict it. */}
        {/* A host row (`bare`) draws the purpose as its brief's "why you" part. */}
        {!bare && (item.approval.tool_purpose?.trim() || !spawnReason) && <p className="text-sm break-words">{showInvisible(item.approval.tool_purpose?.trim() || '') || t('commandCenter.purpose_missing')}</p>}
        <ReadingView id={item.approval.reading_id} title={item.approval.tool_purpose} args={typeof item.approval.tool_input === 'string' ? item.approval.tool_input : JSON.stringify(item.approval.tool_input ?? {})} fallback={
          // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- keyboard users must be able to scroll the exact command without splitting its tokens.
          <pre tabIndex={0} role="region" aria-label={t('commandCenter.approval_needed')} className="max-w-full max-h-[40vh] overflow-auto whitespace-pre break-normal bg-bg-hover rounded-md px-3 py-2 text-[13px] font-mono"><ApprovalInputText text={typeof item.approval.tool_input === 'string' ? item.approval.tool_input : JSON.stringify(item.approval.tool_input, null, 2) || ''} /></pre>
        } />
        {/* A gone approval has nothing left to answer: no buttons, no help on them. */}
        {!expired && <>
          {/* A spawn's reason, whole: the heading names the task only. */}
          {spawnReason && <p data-testid="attention-approval-reason" className="text-sm text-warn break-words">{spawnReason}</p>}
          {!bare && <p className="text-[12px] text-muted">{t('commandCenter.reject_help')}</p>}
          {!bare && <p className="text-[12px] text-muted">{t('commandCenter.shared_request_help')}</p>}
          <SessionRiskLine sessionAllow={item.approval.session_allow} softConfirm={item.approval.soft_confirm} />
          <SafetyFlagLine flagged={item.approval.safety_flagged} />
          {beforeActions}
          {/* No `data-answer-actions` (a host card's sticky foot): these buttons
              authorize the request above, so they never stay in view without it. */}
          <div className="flex gap-2">
            <Btn primary={!isIrreversible(item.approval.soft_confirm, item.approval.session_allow)} className={`min-h-11 ${CONFIRM_DANGER_CLASS}`} disabled={mutation.isPending} onClick={() => submit({ approval: 'approve' })}><ConfirmLabel clip id={item.approval.reading_id} scoped={isIrreversible(item.approval.soft_confirm, item.approval.session_allow) || !!sessionAllowLabel(item.approval.session_allow)}>{approveLabel(item.approval.soft_confirm, item.approval.session_allow, t('commandCenter.approve'))}</ConfirmLabel></Btn>
            <Btn className="min-h-11" disabled={mutation.isPending} onClick={() => submit({ approval: 'reject_once' })}>{t('commandCenter.reject')}</Btn>
          </div>
        </>}
      </> : bare && onOpenSession ? <>
        <p className="text-[12.5px] text-muted">{t('components.notifications.notificationInbox.chat_only')}</p>
        <div className="flex" data-answer-actions><Btn className={LEAVE_BTN_CLASS} onClick={() => onOpenSession(item.slot)}>{t('components.notifications.notificationInbox.open_chat')}<ArrowUpRight size={14} aria-hidden="true" /></Btn></div>
      </> : <p className="text-sm text-muted">{t('commandCenter.open_to_answer')}</p>}
  </section>
}
