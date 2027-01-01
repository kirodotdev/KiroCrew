/**
 * The profile card's Recommendations tab: the next steps a Bot's Heartbeat offered
 * that Kiro Crew kept, for the owner to review (the `bot_recommendations` preview).
 *
 * The gateway keeps only the ones that pass its checks, so everything here is
 * already high confidence. Open shows what waits on the owner; All shows every
 * stored one with its outcome. Accept records the answer, then sends the prompt
 * into the Bot's own chat through the ordinary send path, as the owner's message,
 * so the work runs under that chat's approval settings. A send that is refused
 * puts the record back to open. Only the Bot's Heartbeat makes recommendations,
 * so with it off the tab says so and points at Schedules.
 */
import { useContext, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, Clock, Lightbulb, MoreHorizontal, X } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import type { SendReceiptStatus } from '../../chat-core/transport/sendTurn'
import { api, type MemberRecommendation, type RecommendationAnswer, type RecommendationDismissReason } from '../../api/client'
import { Btn } from '../../components/ui'
import { NativeSelect, NativeSelectOption } from '../../components/ui/native-select'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../../components/ui/dropdown-menu'
import ErrorNotice from '../../components/ErrorNotice'
import { cn } from '../../lib/utils'
import { fmtRelative } from '../../i18n/format'
import { ProfileTabSwitchContext } from './CrewProfilePanel'
import { useMemberGoals } from './CrewGoals'

export const memberRecommendationsKey = (slug: string, member: string) => ['member-recommendations', slug, member] as const

const DISMISS_REASONS: RecommendationDismissReason[] = ['not_useful', 'already_done', 'wrong', 'not_this_kind']
const SECTION = 'rounded-2xl border border-border bg-bg px-3.5 py-3'

type View = 'open' | 'all'

const STATUS_KEY: Record<MemberRecommendation['status'], string> = {
  open: 'pages.membersPage.reco_status_open',
  later: 'pages.membersPage.reco_status_later',
  dismissed: 'pages.membersPage.reco_status_dismissed',
  expired: 'pages.membersPage.reco_status_expired',
  accepted: 'pages.membersPage.reco_status_accepted',
  helped: 'pages.membersPage.reco_status_helped',
  not_helped: 'pages.membersPage.reco_status_not_helped',
}
const KIND_KEY: Record<MemberRecommendation['kind'], string> = {
  task: 'pages.membersPage.reco_kind_task',
  automate: 'pages.membersPage.reco_kind_automate',
  tidy: 'pages.membersPage.reco_kind_tidy',
}
const EFFORT_KEY: Record<MemberRecommendation['effort'], string> = {
  small: 'pages.membersPage.reco_effort_small',
  medium: 'pages.membersPage.reco_effort_medium',
  large: 'pages.membersPage.reco_effort_large',
}
const EVIDENCE_KEY: Record<MemberRecommendation['evidence'][number]['kind'], string> = {
  goal: 'pages.membersPage.reco_evidence_goal',
  key_result: 'pages.membersPage.reco_evidence_key_result',
  work_item: 'pages.membersPage.reco_evidence_work_item',
}
const REASON_KEY: Record<RecommendationDismissReason, string> = {
  not_useful: 'pages.membersPage.reco_reason_not_useful',
  already_done: 'pages.membersPage.reco_reason_already_done',
  wrong: 'pages.membersPage.reco_reason_wrong',
  not_this_kind: 'pages.membersPage.reco_reason_not_this_kind',
}

function StatusLine({ rec }: { rec: MemberRecommendation }) {
  const { t } = useTranslation()
  const when = fmtRelative(rec.status_at * 1000)
  const label = t(STATUS_KEY[rec.status])
  return <p className="m-0 text-[12px] text-muted" data-testid="crew-reco-status">{t('pages.membersPage.reco_status_line', { status: label, when })}</p>
}

/** A pointer's name for the owner: a goal's or milestone's own text, cut short,
 *  else its id (a work item, or one the goal record no longer holds). */
function pointerName(names: Map<string, string>, id: string): string {
  const text = names.get(id)
  if (!text) return id
  return text.length > 48 ? `${text.slice(0, 47)}…` : text
}

function RecommendationCard({ rec, busy, canSend, names, onAnswer }: {
  rec: MemberRecommendation
  /** Goal and milestone ids to their text, from the Bot's goal record. */
  names: Map<string, string>
  busy: boolean
  /** The Bot's chat is open, so an Accept can send its prompt. */
  canSend: boolean
  onAnswer: (rec: MemberRecommendation, body: RecommendationAnswer) => void
}) {
  const { t } = useTranslation()
  const [dismissing, setDismissing] = useState(false)
  const [reason, setReason] = useState<RecommendationDismissReason>('not_useful')
  const open = rec.status === 'open'
  const waiting = open || rec.status === 'later'
  return (
    <article className={SECTION} data-testid="crew-reco-card" data-status={rec.status}>
      <div className="flex items-start gap-2.5">
        <span className="mt-0.5 w-7 h-7 shrink-0 rounded-[9px] grid place-items-center bg-accent-subtle text-accent" aria-hidden="true">
          <Lightbulb size={15} />
        </span>
        <div className="min-w-0 flex-1">
          <h4 className="m-0 text-[13.5px] font-semibold text-text-strong break-words" data-testid="crew-reco-title">{rec.title}</h4>
          <p className="m-0 mt-0.5 text-[12px] text-muted">
            {t(KIND_KEY[rec.kind])} · {t(EFFORT_KEY[rec.effort])}
          </p>
        </div>
      </div>
      <p className="m-0 mt-2 text-[13px] leading-relaxed text-text whitespace-pre-wrap break-words">{rec.why}</p>
      <p className="m-0 mt-1.5 text-[12px] text-muted break-words">{t('pages.membersPage.reco_done_when', { text: rec.done_when })}</p>
      <p className="m-0 mt-1 text-[12px] text-muted break-words" data-testid="crew-reco-evidence">
        {t('pages.membersPage.reco_evidence', { list: rec.evidence.map(e => t(EVIDENCE_KEY[e.kind], { id: pointerName(names, e.id) })).join(', ') })}
      </p>
      {/* The exact text Accept sends, so the owner reads it before it runs. */}
      <p className="m-0 mt-2 text-[11px] font-semibold tracking-wide uppercase text-muted">{t('pages.membersPage.reco_prompt_label')}</p>
      <pre className="m-0 mt-1 max-h-40 overflow-y-auto rounded-lg border border-border bg-bg-elevated px-2.5 py-2 text-[12px] leading-relaxed text-text whitespace-pre-wrap break-words font-sans" data-testid="crew-reco-prompt">{rec.prompt}</pre>
      {!open && <div className="mt-2"><StatusLine rec={rec} /></div>}
      {waiting && !dismissing && (
        <>
          <div className="mt-3 flex items-center gap-2">
            <Btn primary small disabled={busy || !canSend} onClick={() => onAnswer(rec, { action: 'accept' })} data-testid="crew-reco-accept">
              <Check size={13} aria-hidden="true" />{t('pages.membersPage.reco_accept')}
            </Btn>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Btn small disabled={busy} aria-label={t('pages.membersPage.reco_more')} data-testid="crew-reco-more">
                  <MoreHorizontal size={13} aria-hidden="true" />
                </Btn>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="start">
                {open && (
                  <DropdownMenuItem onSelect={() => onAnswer(rec, { action: 'later' })} data-testid="crew-reco-later">
                    <Clock size={12} aria-hidden="true" /> {t('pages.membersPage.reco_later')}
                  </DropdownMenuItem>
                )}
                <DropdownMenuItem onSelect={() => setDismissing(true)} data-testid="crew-reco-dismiss">
                  <X size={12} aria-hidden="true" /> {t('pages.membersPage.reco_dismiss')}
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
          <p className="m-0 mt-2 text-[11.5px] text-muted">{t('pages.membersPage.reco_accept_hint')}</p>
        </>
      )}
      {waiting && dismissing && (
        <div className="mt-3 flex flex-col gap-2" data-testid="crew-reco-reasons">
          <label className="text-[12px] font-semibold text-text" htmlFor={`crew-reco-reason-${rec.id}`}>{t('pages.membersPage.reco_dismiss_why')}</label>
          <NativeSelect id={`crew-reco-reason-${rec.id}`} value={reason} onChange={e => setReason(e.target.value as RecommendationDismissReason)} data-testid="crew-reco-reason">
            {DISMISS_REASONS.map(r => <NativeSelectOption key={r} value={r}>{t(REASON_KEY[r])}</NativeSelectOption>)}
          </NativeSelect>
          <div className="flex items-center gap-2">
            <Btn small danger disabled={busy} onClick={() => onAnswer(rec, { action: 'dismiss', reason })} data-testid="crew-reco-dismiss-confirm">{t('pages.membersPage.reco_dismiss')}</Btn>
            <Btn small disabled={busy} onClick={() => setDismissing(false)}>{t('pages.membersPage.reco_cancel')}</Btn>
          </div>
        </div>
      )}
      {rec.status === 'accepted' && (
        <div className="mt-3 flex flex-col gap-1.5" data-testid="crew-reco-helped">
          <span className="text-[12px] text-text">{t('pages.membersPage.reco_did_it_help')}</span>
          <div className="flex items-center gap-2">
            <Btn small disabled={busy} onClick={() => onAnswer(rec, { action: 'helped' })}>{t('pages.membersPage.reco_helped')}</Btn>
            <Btn small disabled={busy} onClick={() => onAnswer(rec, { action: 'not_helped' })}>{t('pages.membersPage.reco_not_helped')}</Btn>
          </div>
        </div>
      )}
    </article>
  )
}

export default function CrewRecommendationsPane({ slug, member, onSendToChat, onSent }: {
  slug: string
  member: string
  /** Sends one message as the owner's own into this Bot's chat; absent while
   *  the chat is not open, and Accept then waits. */
  onSendToChat?: (message: string) => Promise<SendReceiptStatus>
  onSent?: () => void
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const switchTab = useContext(ProfileTabSwitchContext)
  const [view, setView] = useState<View>('open')
  const [sendNotice, setSendNotice] = useState<'refused' | 'unconfirmed' | null>(null)
  // Accepted, but its prompt never left: the answer's reply was lost before the send.
  const [unsent, setUnsent] = useState<MemberRecommendation | null>(null)
  const key = memberRecommendationsKey(slug, member)
  const goals = useMemberGoals(slug, member).data
  const names = new Map<string, string>([
    ...(goals?.goals ?? []).map(g => [g.id, g.text] as [string, string]),
    ...(goals?.key_results ?? []).map(k => [k.id, k.text] as [string, string]),
  ])
  const q = useQuery({
    queryKey: key,
    queryFn: () => api.memberRecommendations.get(slug, member),
    enabled: Boolean(slug && member),
    staleTime: 0,
    refetchOnMount: 'always',
  })
  const answer = useMutation({
    mutationFn: async ({ rec, body }: { rec: MemberRecommendation; body: RecommendationAnswer & { resend?: boolean } }) => {
      if (body.action !== 'accept') {
        await api.memberRecommendations.answer(slug, member, rec.id, body)
        return
      }
      if (!body.resend) {
        try {
          await api.memberRecommendations.answer(slug, member, rec.id, { action: 'accept' })
        } catch (e) {
          // A refusal with a status (another tab answered it first: 409) sent nothing
          // and owes nothing. Only a reply lost in transit may hide a saved Accept:
          // if the record now reads accepted, offer to send its prompt.
          if (typeof (e as { status?: unknown } | null)?.status === 'number') throw e
          const fresh = await api.memberRecommendations.get(slug, member).catch(() => null)
          if (fresh?.records.some(r => r.id === rec.id && r.status === 'accepted')) setUnsent(rec)
          throw e
        }
      }
      setUnsent(null)
      let status: SendReceiptStatus
      try {
        status = onSendToChat ? await onSendToChat(t('pages.membersPage.reco_message', { title: rec.title, id: rec.id, prompt: rec.prompt })) : 'refused'
      } catch {
        // A rejected callback cannot prove the request never reached the gateway.
        status = 'transport-error'
      }
      if (status === 'dispatched' || status === 'queued') {
        setSendNotice(null)
        onSent?.()
        return
      }
      if (status === 'refused') {
        // Nothing reached the chat: the recommendation waits again.
        await api.memberRecommendations.answer(slug, member, rec.id, { action: 'reopen' })
        setSendNotice('refused')
        return
      }
      // The message may be in the chat already; reopening could send it twice.
      setSendNotice('unconfirmed')
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: key }),
  })
  const onAnswer = (rec: MemberRecommendation, body: RecommendationAnswer & { resend?: boolean }) => {
    if (answer.isPending) return
    answer.mutate({ rec, body })
  }

  if (q.isPending) return <p className="text-[13px] text-muted px-0.5" data-testid="crew-reco-loading">{t('pages.membersPage.reco_loading')}</p>
  if (q.isError) return <ErrorNotice message={t('pages.membersPage.reco_load_failed')} askAgent testId="crew-reco-load-error" />
  const data = q.data
  // Open is what waits on the owner now; a Later one is in All until it returns.
  const waiting = data.records.filter(r => r.status === 'open')
  const shown = view === 'open' ? waiting : data.records
  return (
    <div className="flex flex-col gap-3" data-testid="crew-reco-pane">
      <p className="m-0 text-[12.5px] leading-relaxed text-muted px-0.5">{t('pages.membersPage.reco_intro')}</p>
      <p className="m-0 text-[12px] text-muted px-0.5" data-testid="crew-reco-today">
        {t('pages.membersPage.reco_today', { count: data.kept_today, cap: data.daily_cap })}
        {' · '}
        {data.last_ask ? t('pages.membersPage.reco_last_ask', { when: fmtRelative(data.last_ask.opened_at * 1000) }) : t('pages.membersPage.reco_no_ask_yet')}
      </p>
      {!data.heartbeat && (
        <div className={SECTION} data-testid="crew-reco-heartbeat-off">
          <p className="m-0 text-[13px] text-text">{t('pages.membersPage.reco_heartbeat_off')}</p>
          {switchTab && (
            <Btn small className="mt-2" onClick={() => switchTab('schedule')} data-testid="crew-reco-open-schedules">
              {t('pages.membersPage.reco_open_schedules')}
            </Btn>
          )}
        </div>
      )}
      <div className="flex gap-1.5" role="group" aria-label={t('pages.membersPage.profile_recommendations_tab')}>
        {([['open', t('pages.membersPage.reco_view_open'), waiting.length], ['all', t('pages.membersPage.reco_view_all'), data.records.length]] as const).map(([key, label, count]) => (
          <Btn
            key={key}
            small
            aria-pressed={view === key}
            onClick={() => setView(key)}
            className={cn('rounded-full', view === key && 'border-accent bg-accent-subtle text-accent')}
            data-testid={`crew-reco-view-${key}`}
          >
            {label} <span className="tabular-nums">{count}</span>
          </Btn>
        ))}
      </div>
      {sendNotice === 'refused' && <ErrorNotice message={t('pages.membersPage.reco_send_failed')} askAgent testId="crew-reco-send-failed" />}
      {sendNotice === 'unconfirmed' && <ErrorNotice message={t('pages.membersPage.reco_send_unconfirmed')} askAgent testId="crew-reco-send-unconfirmed" />}
      {unsent ? (
        <ErrorNotice
          message={t('pages.membersPage.reco_accepted_not_sent')}
          askAgent
          actions={onSendToChat ? <Btn small disabled={answer.isPending} onClick={() => onAnswer(unsent, { action: 'accept', resend: true })} data-testid="crew-reco-send-now">{t('pages.membersPage.reco_send_now')}</Btn> : undefined}
          testId="crew-reco-accepted-not-sent"
        />
      ) : answer.isError && <ErrorNotice message={t('pages.membersPage.reco_answer_failed')} askAgent testId="crew-reco-answer-failed" />}
      {shown.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-border-strong bg-bg px-4 py-6 text-center text-[13px] text-muted" data-testid="crew-reco-empty">
          {view === 'open' ? t('pages.membersPage.reco_empty_open') : t('pages.membersPage.reco_empty_all')}
        </div>
      ) : (
        shown.map(rec => <RecommendationCard key={rec.id} rec={rec} busy={answer.isPending} canSend={!!onSendToChat} names={names} onAnswer={onAnswer} />)
      )}
    </div>
  )
}
