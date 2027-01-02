import { useEffect, useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ArrowUpRight } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { ApiError, apiErrorCode, isTerminalApprovalRefusal } from '../../api/apiError'
import { answerFailureKey } from '../../utils/questionAnswers'
import { ApprovalInputText } from '../ApprovalInputText'
import { coversIrreversible } from '../chat-input/sessionAllow'
import ErrorNotice from '../ErrorNotice'
import { HighRiskLine } from '../HighRiskLine'
import QuestionCard from '../QuestionCard'
import { SafetyFlagLine } from '../SafetyFlagLine'
import StatusNotice from '../StatusNotice'
import { Btn } from '../ui'
import { ApprovalConsequences } from './InboxBrief'
import { LEAVE_BTN_CLASS } from './leaveButton'
import { MuteKindButton, type KindMuted } from './MuteKindButton'
import type { RemoteAnswer, RemoteCrew, RemoteInboxItem } from './remoteInboxModel'
import { inboxWire } from './remoteInboxWire'
import { remoteDrafts as drafts, remoteInboxKey, settleRemote } from './useRemoteInbox'

type Given = { approve: boolean } | { answers: Record<string, string> } | { settle: true }

const segment = encodeURIComponent
const CHAT_PATH = '/api/chat?ws=1'

/** Sends one answer to the item's crew, by routes built here from ids already checked. */
async function sendAnswer(crew: RemoteCrew, answer: RemoteAnswer, given: Given, draftText: (title: string, id: string, picked: string) => string): Promise<void> {
  const post = (path: string, body: object = {}) => inboxWire(crew).post(path.replace(/^\//, ''), body)
  if ('approve' in given) {
    if (answer.via === 'native') {
      await post(`api/chat/slots/${segment(answer.slot)}/approve`, {
        action: given.approve ? 'approved' : 'rejected_once', origin: 'native', request_id: answer.request_id, request_mid: answer.request_mid,
      })
    } else if (answer.via === 'coordinator') {
      const target = new URLSearchParams({ origin: 'coordinator', slot: answer.slot, instance: answer.instance })
      await post(`api/approvals/${segment(answer.approval)}/${given.approve ? 'approve' : 'reject_once'}?${target}`)
    }
    return
  }
  if ('answers' in given) {
    if (answer.via === 'ask') { await post(`api/ask-question/${segment(answer.ask)}/answer`, { answers: given.answers }); return }
    if (answer.via !== 'chat') return
    const picked = Object.values(given.answers).join('\n')
    const message = answer.workItem ? draftText(answer.workItem.title, answer.workItem.id, picked)
      : answer.form === 'bare' ? picked
      : Object.entries(given.answers).map(([question, text]) => `${question}: ${text}`).join('\n')
    const receipt = await post(CHAT_PATH, { message, slot: answer.slot, ...(answer.answers ? { answers: answer.answers } : {}) })
    // Stop, or Pause all, met the message before its turn began: the agent never reads it.
    if (receipt?.stopped === true) throw new Error('stopped')
    return
  }
  if (answer.via !== 'note') return
  if (answer.done) { await inboxWire(crew).del('api/notifications', { ts: answer.ts }); return }
  if (answer.job) {
    const acked = await post(`api/crons/${segment(answer.job)}/ack`, { summary: answer.summary, ts: answer.ts })
    if (acked?.ok === true) return
    // Refused with a 200. A job that is gone has no later run to tell; its note is still to be read.
    if (acked?.code !== 'job_not_found') throw new Error('not acknowledged')
  }
  await post('api/notifications/ack', { ts: answer.ts })
}

/**
 * What answers an item of another crew, in this bell: the controls this gateway's own
 * items have, each sent to that crew. An approval covers its one call and never more. A
 * wait its crew says only the chat decides, or one named by an id the hub would refuse,
 * offers the chat alone.
 */
export default function RemoteInboxAnswer({ item, onAnswer, onAnswerFailed, onOpenCrew, onKindMuted }: {
  item: RemoteInboxItem
  onAnswer: () => void
  onAnswerFailed: () => void
  onOpenCrew: () => void
  onKindMuted: (muted: KindMuted) => void
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const { remote, crew } = item
  const { answer, approval, note } = remote
  // QuestionCard drops a draft whenever its payload changes: the heading of a choice, which
  // carries none, is translated once per mount.
  const [questions] = useState(() => remote.questions.map(q => q.question ? q : { ...q, question: t('commandCenter.options_question') }))
  const sent = useRef(false)
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  const mutation = useMutation({
    retry: false,
    mutationFn: async (given: Given) => {
      await sendAnswer(crew, answer!, given, (title, id, picked) => t('components.crewMode.conductor_mode_reply_draft', { t: title, id, answer: picked }))
      // The ledger drops the question only once the conductor acts on the answer.
      if (answer?.via === 'chat' && answer.workItem && remote.dismissId) {
        await inboxWire(crew).post('api/notifications/inbox/dismiss', { ids: remote.dismissIds }).catch(() => {})
      }
    },
    onSuccess: () => { drafts.delete(item.id); settleRemote([item.id]) },
    onError: () => { sent.current = false; onAnswerFailed() },
    onSettled: () => { void queryClient.invalidateQueries({ queryKey: remoteInboxKey(crew.id) }) },
  })
  const submit = (given: Given) => {
    if (sent.current) return
    sent.current = true
    onAnswer()
    mutation.mutate(given)
  }
  const { error, isPending } = mutation
  // Answered or ended elsewhere first: status, for nothing the person did failed.
  const ended = !!error && (isTerminalApprovalRefusal(error) || apiErrorCode(error) === 'wait_over' || (answer?.via === 'ask' && error instanceof ApiError && error.status === 404))
  const failure = !error || ended ? null
    : apiErrorCode(error) === 'answers_too_long' ? t(answerFailureKey(error))
    : t('components.notifications.notificationInbox.remote_answer_failed', { crew: crew.name })
  // A relay Crew comes forward as it was left: nothing here can tell its page which chat.
  const openLabel = remote.open && !crew.relay ? t('components.notifications.notificationInbox.open_chat') : t('pages.membersPage.other_crews_open', { crew: crew.name })
  const open = <Btn className={LEAVE_BTN_CLASS} onClick={onOpenCrew}>{openLabel}<ArrowUpRight size={14} aria-hidden="true" /></Btn>
  const notices = <>
    <StatusNotice tone="info" message={ended ? t('pages.chat.elicitationCard.no_longer_pending') : null} />
    {/* No hand-off: a failed send keeps the unsent answer in this card. */}
    <ErrorNotice message={failure} />
  </>
  if (note) return <>
    {answer?.via === 'note' && <MuteKindButton n={note} crew={crew} onPress={onAnswer} onFailed={onAnswerFailed} onMuted={muted => { settleRemote([item.id]); onKindMuted(muted) }} />}
    <div data-answer-actions>
    {notices}
    <div className="flex gap-2">
      {answer?.via === 'note' && answer.done && <Btn primary className="min-h-9" busy={isPending} onClick={() => submit({ settle: true })}>{t('components.notifications.notificationInbox.done')}</Btn>}
      {open}
      {answer?.via === 'note' && !answer.done && <Btn className="min-h-9" busy={isPending} onClick={() => submit({ settle: true })}>
        {t(answer.job ? 'pages.chat.cronAckBar.acknowledge' : 'components.notifications.notificationDetailPanel.mark_read')}
      </Btn>}
    </div>
    </div>
  </>
  const command = approval && <>
    <pre
      // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- keyboard users must be able to scroll the exact command.
      tabIndex={0}
      role="region"
      aria-label={t('commandCenter.approval_needed')}
      className="max-w-full max-h-[40vh] overflow-auto whitespace-pre break-normal bg-bg-hover rounded-md px-3 py-2 text-[13px] font-mono"
    ><ApprovalInputText text={approval.tool_input} /></pre>
    <SafetyFlagLine flagged={approval.safety_flagged} />
  </>
  if (!answer || (!approval && !questions.some(q => q.options.length) && remote.what === 'choice')) return <div className="space-y-3">
    {command}
    <SafetyFlagLine flagged={remote.safetyFlagged} />
    <p className="text-[12.5px] text-muted">{t('components.notifications.notificationInbox.chat_only')}</p>
    <div className="flex" data-answer-actions>{open}</div>
  </div>
  if (approval) return <div className="space-y-3">
    {command}
    {notices}
    {!ended && <>
      {coversIrreversible(approval.session_allow) && <div className="text-[12px]"><HighRiskLine session={false} /></div>}
      <ApprovalConsequences />
      {/* Not `data-answer-actions`: the buttons never stay in view without the request they authorize. */}
      <div className="flex gap-2">
        <Btn primary={!coversIrreversible(approval.session_allow)} className="min-h-11" disabled={isPending} onClick={() => submit({ approve: true })}>{t('commandCenter.approve')}</Btn>
        <Btn className="min-h-11" disabled={isPending} onClick={() => submit({ approve: false })}>{t('commandCenter.reject')}</Btn>
      </div>
    </>}
  </div>
  return <div className="space-y-3">
    {remote.chatOnlyOptions > 0 && <p className="text-[12px] text-muted">{t('components.notifications.notificationInbox.chat_only_options')}</p>}
    {notices}
    {!ended && <QuestionCard
      questions={questions}
      askId={answer.via === 'ask' ? answer.ask : undefined}
      draftAnswers={drafts.get(item.id)}
      submitLabel={t('commandCenter.send_answer')}
      busy={isPending}
      onDraftChange={given => { if (mounted.current) drafts.set(item.id, given) }}
      onSubmit={answers => submit({ answers })}
    />}
  </div>
}
