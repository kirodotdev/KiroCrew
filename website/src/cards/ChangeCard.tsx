/**
 * One change card, from proposal to its one-line result.
 *
 * The card is one element through its whole life, drawn in the conversation
 * where the agent proposed it (`ConversationCard`): pending and applying render
 * the full card, a finished card collapses (animated, in place) into the result
 * line. What changes and its risk are the gateway's; the agent's reason is a
 * separate, plain-text block. Apply and undo replay the card's own plan against
 * the existing routes; the status shown afterwards is the gateway's record.
 */
import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { motion, useReducedMotion } from 'framer-motion'
import { useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, LoaderCircle } from 'lucide-react'
import { Btn } from '../components/ui'
import ErrorNotice from '../components/ErrorNotice'
import { OwnerOnlyNotice } from '../components/OwnerOnly'
import { fmtNextRunIn } from '../components/NextRunIn'
import { i18nT } from '../i18n/t'
import { fmtUnit, toDate, type FormatUnit } from '../i18n/format'
import { cardsApi, CARD_FINISHED_STATUSES, HOOKS_QUERY_KEY, WORKFLOW_DEFINITIONS_QUERY_KEY, type Card, type CardChange } from '../api/cards'
import { CardChanges, reachNames } from './CardChanges'
import { cardChanges, cardTitle, FALLBACK_ICON, scopeRepeatsTitle, selfChangeName, specFor } from './cardRegistry'
import { knownUndoUnavailableText } from './undoUnavailable'
import { oneShotRunAt } from './oneShot'
import { CardRow, UserInputs } from './kindBodies'
import CardResultLine from './CardResultLine'
import { runCardPlan, userFields } from './runPlan'
import { isTerminalProblem, problemFrom, problemText, recordedProblem, wantsRefresh, type CardProblem } from './refusals'
import ConnectionNoSignInNotice, { noSignInOutcome, useCrewSignInRead } from './ConnectionNoSignInNotice'
import { ConnectionDraftHoldContext, useConnectionAppNeed } from './ConnectionAppSetup'
import { useCardCorners } from './cardCorners'
import { useCardAuthor } from './cardAuthor'
import { ImportNameField, isImportNameEditable } from './ImportNameField'
import { declinesOwnLines } from './RestartCardRows'
import { useRestartCensus } from './RestartCardBody'
import { MEMBER_GOALS_QUERY_PREFIX, MEMBERS_ROSTER_QUERY_KEY } from '../api/membersQuery'
import { useMeasuredHeight } from '../hooks/useMeasuredHeight'
import { useOwnerOnlyAction } from '../hooks/sharedCrew/useOwnerOnlyAction'
import { useAppDispatch } from '../store'
import { stageToMainComposer } from '../store/chatSlice'
import { useOptionalTheme } from '../hooks/useTheme'

// The card can mount inside a dialog's zoom-in; a layout height ignores that scale.
const layoutHeight = (node: HTMLElement) => node.offsetHeight

const GOALS_CARD_KINDS = new Set(['crewmate.goal', 'crewmate.key_results', 'crewmate.check_ins'])

/** How often a waiting card re-reads the clock for its countdown and expiry. */
export const CLOCK_TICK_MS = 15_000

/** How long an apply this view is not running must sit between two steps before
 *  it reads as stopped (its line, and its Continue): another view's apply passes
 *  through that state between a step's result and its next step's admission. */
export const STOPPED_LINE_GRACE_MS = 1_500

export function isCardExpired(card: Card, now = Date.now()): boolean {
  if (card.status === 'expired') return true
  if (card.status !== 'pending') return false
  const at = toDate(card.expires_at)
  return !!at && at.getTime() <= now
}

const ANSWER_WINDOW_UNITS: Array<[number, FormatUnit]> = [[86_400_000, 'day'], [3_600_000, 'hour'], [60_000, 'minute']]

/** How long the person has left to answer, as one narrow unit ("22h", "45m",
 *  "2d"), truncated like the relative times elsewhere so it never promises more
 *  time than is left. Under a minute it reads "1m": the card is still live. */
export function answerWindow(ms: number): string {
  for (const [size, unit] of ANSWER_WINDOW_UNITS) {
    if (ms >= size) return fmtUnit(Math.trunc(ms / size), unit)
  }
  return fmtUnit(1, 'minute')
}

function safeHttpUrl(value: string): string {
  try {
    const url = new URL(value)
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.toString() : ''
  } catch {
    return ''
  }
}


/** The widen warning of a kind with no words of its own (`widenNote`, `widenAck`); an
 *  import card names the servers it would run unasked. */
function widenText(card: Card): string {
  const row = card.kind === 'crewmate.import' ? card.changes.find(c => c.field === 'template_auto_approve') : undefined
  const servers = row ? reachNames(row.after) : ''
  if (servers) return i18nT('components.changeCards.risk_widen_import', { servers })
  return i18nT('components.changeCards.risk_widen')
}

export interface ChangeCardProps {
  card: Card
  store: (c: Card | null) => void
  refresh: () => void
  remove: (id: string) => void
  /** The chat the card is drawn in: a restart card several chats asked for is
   *  declined there only (`declinesOwnLines`). */
  slot?: string
}

export default function ChangeCard({ card, store, refresh, remove, slot }: ChangeCardProps) {
  const spec = specFor(card.kind)
  const declineIn = declinesOwnLines(card, slot) ? slot : undefined
  const reduce = useReducedMotion()
  const corners = useCardCorners()
  const author = useCardAuthor()
  const queryClient = useQueryClient()
  const headingId = useId()
  const rootRef = useRef<HTMLElement>(null)
  const lineRef = useRef<HTMLDivElement>(null)
  const [contentRef, contentHeight] = useMeasuredHeight<HTMLDivElement>(layoutHeight)
  const [running, setRunning] = useState<null | 'apply' | 'undo'>(null)
  const [problem, setProblem] = useState<CardProblem | null>(null)
  // The failure the person closed, for this page view only: every failure reported
  // after it shows again, even one that reads the same.
  const [closedProblem, setClosedProblem] = useState<string | null>(null)
  const report = useCallback((p: CardProblem) => {
    setClosedProblem(null)
    setProblem(p)
  }, [])
  // The stored error the user closed (by content, since a refetch rebuilds it).
  const [dismissedError, setDismissedError] = useState('')
  const errorKey = card.error ? JSON.stringify(card.error) : ''
  const [ackRevision, setAckRevision] = useState<number | null>(null)
  const [previewing, setPreviewing] = useState(false)
  const [inputs, setInputs] = useState<Record<string, string>>({})
  const [signinUrl, setSigninUrl] = useState<string | null>(null)
  // The import card's name field holds the press until its name is previewed.
  const [nameHeld, setNameHeld] = useState(false)
  const nameEditable = isImportNameEditable(card)
  const acted = useRef(false)

  // The card re-reads the clock while it is waiting on the person, so a
  // proposal that expires, or a reminder whose time comes, says so in place
  // instead of only failing when the button is pressed.
  const [now, setNow] = useState(() => Date.now())
  const runAt = oneShotRunAt(card)
  const waiting = card.status === 'pending' || card.status === 'failed'
  useEffect(() => {
    if (!waiting || (runAt === null && !card.expires_at)) return
    const tick = () => setNow(Date.now())
    tick()
    // The countdown ticks; the moment the time comes is scheduled exactly, so
    // the button never outlives it by a tick. A hidden tab's timers are
    // throttled, so coming back re-reads the clock at once.
    const id = window.setInterval(tick, CLOCK_TICK_MS)
    const at = runAt ?? toDate(card.expires_at)?.getTime() ?? null
    const delay = at === null ? -1 : at - Date.now()
    const edge = delay >= 0 && delay < 2 ** 31 - 1 ? window.setTimeout(tick, delay + 50) : undefined
    document.addEventListener('visibilitychange', tick)
    return () => {
      window.clearInterval(id)
      if (edge !== undefined) window.clearTimeout(edge)
      document.removeEventListener('visibilitychange', tick)
    }
  }, [waiting, runAt, card.expires_at])
  const timePassed = waiting && runAt !== null && runAt <= now
  // A theme card's failure line names the folder to install from Settings.
  const themeSource = card.kind === 'theme.install' ? (card.params.source as { path?: unknown } | undefined) : undefined
  const themePath = typeof themeSource?.path === 'string' ? themeSource.path : undefined
  // A Connect the provider never asked to sign in for: the provider's status
  // row decides the line, the link and whether Try again can lead anywhere.
  const noSignInSlug = card.status === 'failed' && card.error?.code === 'mint_no_sign_in_request' && typeof card.params.slug === 'string' ? card.params.slug : null
  const noSignInRead = useCrewSignInRead(noSignInSlug)
  // A sign-in not saved is the owner's setting: no press saves it, so Try again is not offered.
  const retryUseless = (card.status === 'failed' && card.error?.code === 'mint_sign_in_not_saved')
    || (noSignInSlug !== null && !noSignInOutcome(noSignInRead).retry)
  // A Connect whose provider has no OAuth app yet: the card shows the app's form,
  // and the press waits for the app, since the sign-in is refused without one.
  const appNeed = useConnectionAppNeed(card)
  // A form on the card that holds unsaved input also holds the press: the
  // finished card shows no body, so the input would be dropped.
  const [appDrafted, setAppDrafted] = useState(false)
  // When the time passes, or Try again stops leading anywhere, under the
  // person's focus on the button, focus moves to the control that is still
  // there instead of falling to the page.
  const footerRef = useRef<HTMLDivElement>(null)
  const applyFocused = useRef(false)
  const applyGone = timePassed || retryUseless
  useEffect(() => {
    if (!applyGone || !applyFocused.current) return
    applyFocused.current = false
    const active = document.activeElement
    if (active === null || active === document.body) {
      footerRef.current?.querySelector<HTMLButtonElement>('button')?.focus()
    }
  }, [applyGone])

  const fields = userFields(card)
  const finished = CARD_FINISHED_STATUSES.has(card.status) && card.status !== 'failed' && card.status !== 'expired'
  const expired = isCardExpired(card, now)
  // A step the gateway is still running, for this view or another (a reload, a
  // remount, a second tab): the card shows it running and offers no press. A
  // sign-in poll runs only for its request between waits, so a card waiting on
  // one keeps its Continue steady; a press that meets another view's poll waits
  // its turn (`runCardPlan`).
  const stepRunning = card.step_running === true && !card.progress?.waiting
  // An apply this tab is not running that stopped between two writes (a reload,
  // a dropped connection) or while waiting on an approval poll: it continues
  // from the step the gateway expects.
  const stranded = card.status === 'applying' && running === null && !stepRunning && !!card.resume
    && (card.resume.step > 0 || !!card.progress?.waiting)
  // Only a stranded apply that stays so reads as stopped, its line and its Continue
  // together; until then it reads as applying. A card waiting on a poll reads steady.
  const [stoppedAt, setStoppedAt] = useState<number | null>(null)
  const strandedAt = stranded ? card.progress?.done ?? -1 : null
  useEffect(() => {
    if (strandedAt === null) return
    const id = window.setTimeout(() => setStoppedAt(strandedAt), STOPPED_LINE_GRACE_MS)
    return () => {
      window.clearTimeout(id)
      setStoppedAt(null)
    }
  }, [strandedAt])
  const stopped = stranded && (!!card.progress?.waiting || stoppedAt === strandedAt)
  const busy = running !== null || (card.status === 'applying' && !stopped) || previewing
  // The acknowledgement is required whenever the change grants something the
  // member runs without asking. The gateway carries that as the `widen` flag
  // SEPARATELY from `risk`, because a capabilities card that also launches code
  // reads `risk: 'code_exec'` while still expanding auto-approval. `risk ===
  // 'widen'` always implies the flag for every other kind.
  const widen = card.widen === true || card.risk === 'widen'
  // The consent box in the kind's own words, which then stands for the warning,
  // unless the kind also has a warning that says what the box does not.
  const ackText = card.risk === 'widen' ? spec?.widenAck?.(card) ?? null : null
  const widenNote = card.risk === 'widen' ? spec?.widenNote?.(card) : undefined
  // Applying a widen card is the machine owner's (`OWNER_RULES` change_card.widen_press).
  const widenHeld = useOwnerOnlyAction('change_card.widen_press') && widen
  const acknowledged = !widen || ackRevision === card.revision
  // A restart card's Apply waits until it can say what the restart would cut.
  const censusHeld = useRestartCensus(card).holdsApply
  const canApply = !!spec && (spec.applies?.(card) ?? true) && !expired && !timePassed && !busy && acknowledged && !widenHeld
    && !censusHeld
    && (card.status === 'pending' || card.status === 'failed' || stranded)
    && fields.every(f => (inputs[f] ?? '').trim().length > 0)
    && !(nameEditable && nameHeld)
    && !appNeed.needsApp && !appNeed.checking && !appDrafted

  const preview = useCallback((params: Record<string, unknown>) => {
    setPreviewing(true)
    setProblem(null)
    return cardsApi.preview(card, params)
      .then(store)
      .catch(e => report(problemFrom(e)))
      .finally(() => setPreviewing(false))
  }, [card, store, report])
  // The name field's re-preview: its refusal goes back to the field, which words it.
  const previewName = useCallback((params: Record<string, unknown>) => {
    setPreviewing(true)
    setProblem(null)
    return cardsApi.preview(card, params)
      .then(store)
      .finally(() => setPreviewing(false))
  }, [card, store])

  // The collapse to a result line moves focus to it, when the user was here.
  const wasFinished = useRef(finished)
  useEffect(() => {
    if (finished && !wasFinished.current) {
      const inside = !!rootRef.current && rootRef.current.contains(document.activeElement)
      if (acted.current || inside) lineRef.current?.focus()
    }
    wasFinished.current = finished
  }, [finished])

  /** The gateway's current record of this card, folded into the cache. */
  const reload = useCallback(async () => {
    const list = await cardsApi.pending(card.slot_key)
    list.forEach(store)
    return list.find(c => c.id === card.id) ?? null
  }, [card.slot_key, card.id, store])

  const themeApi = useOptionalTheme()

  const run = useCallback(async (op: 'apply' | 'undo') => {
    if (running) return
    // The clock is re-read at the press itself: a reminder whose time has just
    // passed would only be refused by the gateway.
    if (op === 'apply' && runAt !== null && runAt <= Date.now()) {
      setNow(Date.now())
      return
    }
    acted.current = true
    setRunning(op)
    setProblem(null)
    // A failure the server records on the card, not in this press's outcome, shows too.
    setClosedProblem(null)
    // The typed values leave the card's state as the plan starts; only this
    // run's closure holds them until its steps are sent.
    const typed = op === 'apply' ? inputs : {}
    if (op === 'apply') setInputs({})
    try {
      const outcome = await runCardPlan(card, op, {
        inputs: typed,
        resume: op === 'apply' ? (stranded ? card.resume : undefined) : card.undo_resume,
        reload,
        onRepeat: r => {
          const url = (r as { oauth_url?: unknown } | null)?.oauth_url
          setSigninUrl(typeof url === 'string' ? safeHttpUrl(url) || null : null)
        },
      })
      if (!outcome.ok) report(problemFrom(outcome.error, op))
      else {
        // Every `theme.install` refreshes the catalog so the picker and a
        // reinstalled active pack see the new files.
        if (op === 'apply' && card.kind === 'theme.install' && themeApi) {
          void themeApi.loadCustomThemes()
        }
        if (outcome.card) store(outcome.card)
      }
    } catch (error) {
      // A step's own refusal comes back as a PlanOutcome; anything else the plan
      // throws (a failed re-read of the card between polls) lands here, so the
      // press still ends on an ErrorNotice rather than silently.
      report(problemFrom(error))
    } finally {
      setSigninUrl(null)
      setRunning(null)
      refresh()
      // A crewmate card adds or changes a roster row: the sidebar's count and
      // the Crewmates list read the roster, so it is re-read now rather than
      // whenever the next chat event happens to refetch it.
      if (card.kind.startsWith('crewmate.')) void queryClient.invalidateQueries({ queryKey: MEMBERS_ROSTER_QUERY_KEY })
      // A goal, milestone or check-in card rewrites the Goals record an open
      // Goals tab is showing, so that tab re-reads it without a page reload.
      if (GOALS_CARD_KINDS.has(card.kind)) void queryClient.invalidateQueries({ queryKey: MEMBER_GOALS_QUERY_PREFIX })
      // A workflow card saves into the library an open Workflows tab is listing.
      if (card.kind.startsWith('workflow.')) void queryClient.invalidateQueries({ queryKey: WORKFLOW_DEFINITIONS_QUERY_KEY })
      // A hook card creates or deletes a hook an open Hooks tab is listing.
      if (card.kind === 'hook.create') void queryClient.invalidateQueries({ queryKey: HOOKS_QUERY_KEY })
    }
  }, [running, runAt, stranded, card, inputs, reload, store, refresh, queryClient, report, themeApi])

  const cancel = useCallback(() => {
    acted.current = true
    setProblem(null)
    setInputs({})
    cardsApi.cancel(card, declineIn).then(store).catch(e => report(problemFrom(e)))
  }, [card, declineIn, store, report])

  const dismiss = useCallback(() => {
    cardsApi.dismiss(card).then(() => remove(card.id)).catch(e => report(problemFrom(e)))
  }, [card, remove, report])

  // After a terminal refusal the card's one control: a refused press leaves the
  // card failed, a refused re-preview leaves it pending, which is declined first.
  const dismissCard = useCallback(() => {
    // Declined in one asking chat, a joined restart card goes on in the others.
    const done = card.status === 'pending' && declineIn ? cardsApi.cancel(card, declineIn).then(store)
      : card.status === 'pending' ? cardsApi.cancel(card).then(c => cardsApi.dismiss(c ?? card))
      : cardsApi.dismiss(card)
    done.then(() => remove(card.id)).catch(e => report(problemFrom(e)))
  }, [card, declineIn, store, remove, report])

  const dispatch = useAppDispatch()
  const stageAsk = useCallback((text: string) => {
    dispatch(stageToMainComposer({ slot: card.slot_key, text }))
  }, [dispatch, card.slot_key])

  // A refusal a fresh read resolves: a pending card is previewed again at its
  // current revision; a finished one is simply re-read.
  const recover = useCallback(() => {
    setProblem(null)
    if (card.status === 'pending' || card.status === 'failed') void preview(card.params)
    else void reload().catch(e => report(problemFrom(e)))
  }, [card, preview, reload, report])

  const failure: CardProblem | null = problem
    ?? (card.status === 'failed' || card.status === 'partial' || card.status === 'applied' ? recordedProblem(card.error) : null)
  const failureKey = failure ? JSON.stringify([failure.code, failure.message]) : null
  // The kind's lead row (what the change does) reads above the warning; the rest below it.
  const rows = cardChanges(card)
  const leadFields = spec?.leadFields ?? []
  const lead = leadFields.flatMap(f => rows.filter(c => c.field === f))
  // A trust row naming only the app says what the widen warning, or the consent box
  // standing for it, says above it (see `widenNote`, `widenAck`), so that carries it
  // alone; one naming a repository stays.
  const trusted = card.risk === 'widen' ? selfChangeName(card) : ''
  const saidByWarning = (c: CardChange) => !!trusted && c.field === 'app_trust' && c.after === trusted
  const rest = rows.filter(c => (!c.field || !leadFields.includes(c.field)) && !saidByWarning(c))
  const shownProblem: CardProblem | null = failure && failureKey !== closedProblem ? failure : null
  // A terminal refusal (the bot or folder is gone) leaves no press to make, even
  // once its line is closed; the line asks for a new card.
  const terminal = isTerminalProblem(failure)
  const offeredBot = (card.changes ?? []).find(c => c.field === 'hook_scope_offer') as (CardChange & { bot_name?: string; folder?: string }) | undefined
  const askBot = offeredBot?.bot_name || ''

  const progress = card.progress
  const statusText = progress?.waiting ? i18nT('components.changeCards.status_waiting_signin')
    : running === 'undo' || progress?.op === 'undo' ? i18nT('components.changeCards.status_undoing')
    // A stranded apply is not running: its line says where it stopped, beside Continue.
    : stopped && progress ? i18nT('components.changeCards.status_stopped_step', { step: Math.min(progress.done + 1, progress.total), total: progress.total })
    : running === 'apply' || card.status === 'applying'
      ? (progress && progress.total > 1
        ? i18nT('components.changeCards.status_applying_step', { done: Math.min(progress.done + 1, progress.total), total: progress.total })
        : i18nT('components.changeCards.status_applying'))
    : previewing ? i18nT('components.changeCards.status_previewing')
    : timePassed && !expired ? i18nT('components.changeCards.time_passed', { name: author }) : ''

  const Icon = spec?.icon ?? FALLBACK_ICON
  const expiresAt = toDate(card.expires_at)
  const title = cardTitle(card)

  return (
    <section
      ref={rootRef}
      aria-labelledby={headingId}
      data-testid="change-card"
      data-card-status={card.status}
      className={`@container ${corners} border border-border bg-card text-card-fg`}
    >
      {/* The collapse animates the real height to the measured content, never
          a layout scale: a scale stretched the text and let the rows below
          jump over the still-tall card (#24534). */}
      <motion.div
        data-testid="change-card-sizer"
        initial={false}
        animate={{ height: contentHeight || 'auto' }}
        transition={reduce ? { duration: 0 } : { duration: 0.2 }}
        className="overflow-hidden"
      >
      <div ref={contentRef}>
      {finished ? (
        <CardResultLine
          ref={lineRef}
          card={card}
          spec={spec}
          headingId={headingId}
          undoing={running === 'undo' || stepRunning}
          statusText={running === 'undo' || stepRunning ? statusText : ''}
          problem={problem ?? (errorKey !== dismissedError ? recordedProblem(card.error) : null)}
          onUndo={() => void run('undo')}
          onRecover={recover}
          onClearError={() => {
            setProblem(null)
            setDismissedError(errorKey)
          }}
        />
      ) : (
        // One left edge: the body and the footer share the same 16px inset, and
        // nothing inside adds horizontal padding of its own. The footer's
        // divider runs the card's full width.
        <div className="flex flex-col">
          <div className="px-4 pt-4 pb-3" data-testid="change-card-body">
            {/* The header row: the kind on the left, the card's clock (when it
                is due, or when it expires) on the right in the same muted size.
                A narrow card wraps the clock under the kind, still left-aligned,
                so it never floats alone under the title. */}
            <div className="flex flex-wrap items-center gap-x-4 gap-y-0.5 text-[12px] leading-4 text-muted" data-testid="change-card-header">
              <div className="flex min-w-0 items-center gap-2 font-medium" data-testid="change-card-kind">
                <Icon size={16} className="shrink-0" aria-hidden="true" />
                <span className="min-w-0 break-words">{spec?.label() ?? card.kind}</span>
              </div>
              {runAt !== null && !timePassed && !expired && card.status === 'pending' ? (
                <span className="min-w-0 break-words @min-[480px]:ml-auto @min-[480px]:text-right" data-testid="change-card-due">
                  {i18nT('components.changeCards.due', { when: fmtNextRunIn(runAt / 1000, now, 'long') })}
                </span>
              ) : expiresAt && !expired && !timePassed && card.status === 'pending' && (
                <span className="min-w-0 break-words @min-[480px]:ml-auto @min-[480px]:text-right" data-testid="change-card-expires">
                  {i18nT('components.changeCards.answer_within', { when: answerWindow(expiresAt.getTime() - now) })}
                </span>
              )}
            </div>
            <h3 id={headingId} className="m-0 mt-1 min-w-0 text-[14px] font-semibold leading-5 text-text break-words">
              {title}
            </h3>

            {lead.length > 0 && (
              <div className="mt-2" data-testid="change-card-lead">
                <CardChanges changes={lead} />
              </div>
            )}

            {(card.risk === 'widen' || card.risk === 'code_exec') && (
              <div className="mt-3 rounded-md border border-warn/30 bg-warn-subtle px-3 py-2 text-[13px] leading-5 text-text" data-testid="change-card-risk">
                {/* A consent box in the kind's own words says the warning itself. */}
                {(!ackText || widenNote) && (
                  <div className="flex items-start gap-2">
                    <AlertTriangle size={14} className="mt-[3px] shrink-0 text-warn" aria-hidden="true" />
                    <span className="min-w-0 [overflow-wrap:anywhere]">{card.risk === 'widen' ? widenNote ?? widenText(card) : (spec?.riskNote?.(card) ?? i18nT('components.changeCards.risk_code_exec'))}</span>
                  </div>
                )}
                {/* What the press does, read beside the warning, before any code. */}
                {spec?.pressNote && card.status === 'pending' && !expired && (
                  <p className="m-0 mt-1 pl-[22px]" data-testid="change-card-press-note">{spec.pressNote(card)}</p>
                )}
                {widen && (
                  <label className={`${ackText && !widenNote ? '' : 'mt-1 '}flex min-h-11 items-center gap-2 cursor-pointer`}>
                    <input
                      type="checkbox"
                      aria-label={ackText ?? i18nT('components.changeCards.risk_widen_ack')}
                      data-testid="change-card-widen-ack"
                      checked={ackRevision === card.revision}
                      disabled={expired || busy}
                      onChange={e => setAckRevision(e.target.checked ? card.revision : null)}
                      className="h-5 w-5 shrink-0 accent-[var(--accent)]"
                    />
                    <span className="min-w-0 [overflow-wrap:anywhere]">{ackText ?? i18nT('components.changeCards.risk_widen_ack')}</span>
                  </label>
                )}
              </div>
            )}

            {spec?.pressNote && card.risk !== 'widen' && card.risk !== 'code_exec' && card.status === 'pending' && !expired && (
              <p className="m-0 mt-3 text-[13px] leading-5 text-text" data-testid="change-card-press-note">{spec.pressNote(card)}</p>
            )}

            <div className="mt-2 [&>[data-card-row]+[data-card-row]]:border-t [&>[data-card-row]+[data-card-row]]:border-border" data-testid="change-card-rows">
              {nameEditable && (
                <ImportNameField
                  key={card.id}
                  card={card}
                  disabled={running !== null || card.status === 'applying' || expired}
                  preview={previewName}
                  onProblem={report}
                  onHeldChange={setNameHeld}
                />
              )}
              {spec?.Rows
                ? <spec.Rows card={card} changes={rest} slot={slot} />
                : <CardChanges changes={rest.filter(c => !nameEditable || c.field !== 'name')} />}
              {/* Affects only when it says more than the title already does. */}
              {card.scope && !scopeRepeatsTitle(title, card.scope) && (
                <CardRow label={i18nT('components.changeCards.scope_label')}>
                  {/* A complete name list already says how many; the count is
                      shown only when some affected members go unnamed. */}
                  {card.scope.members.length === card.scope.count && card.scope.count > 0
                    ? <span className="break-words">{card.scope.members.join(', ')}</span>
                    : <>
                        <span>{i18nT('components.changeCards.scope_count', { count: card.scope.count })}</span>
                        {card.scope.members.length > 0 && <span className="block text-muted break-words">{card.scope.members.join(', ')}</span>}
                      </>}
                </CardRow>
              )}
              {spec && (
                <ConnectionDraftHoldContext.Provider value={setAppDrafted}>
                  <spec.Body card={card} disabled={busy || expired} preview={preview} />
                </ConnectionDraftHoldContext.Provider>
              )}
              <UserInputs fields={fields} values={inputs} disabled={busy || expired} onChange={(f, v) => setInputs(prev => ({ ...prev, [f]: v }))} />
              {/* The reason is one more row of the same grid: same label
                  column, same divider, so it reads like Goal or Affects. */}
              {card.reason && (
                <CardRow label={spec?.reasonLabel?.() ?? i18nT('components.changeCards.reason_label', { name: author })} testId="change-card-reason">
                  <p className="m-0 whitespace-pre-wrap">{card.reason}</p>
                </CardRow>
              )}
            </div>

            {/* After a terminal refusal no tick can lead to a press. */}
            {spec?.Option && <spec.Option card={card} disabled={busy || expired || terminal} preview={preview} />}

            {terminal ? (
              // The hand-off stages a request in this chat's own box and navigates
              // nowhere, so nothing typed on the card is lost. The ✕ is the card's
              // one control: it dismisses the card.
              <ErrorNotice
                className="mt-3"
                variant="inline"
                testId="change-card-error"
                message={shownProblem ? problemText(shownProblem, { botName: askBot || undefined, folder: offeredBot?.folder || undefined }) : ''}
                onDismiss={dismissCard}
                // It removes the whole card, so its name is shown, not only its tooltip.
                dismissLabel={i18nT('components.changeCards.dismiss_card')}
                dismissLabelVisible
                askAgent
                // A deleted bot is never the one to ask: the request goes to this chat.
                askAgentLabel={askBot && failure?.code !== 'bot_deleted' ? i18nT('components.changeCards.ask_bot_new_card', { name: askBot }) : i18nT('components.changeCards.ask_new_card')}
                askAgentPrompt={i18nT('components.changeCards.ask_new_card_prompt')}
                onStage={stageAsk}
                actionPlacement="below-on-phone"
              />
            ) : noSignInSlug !== null && shownProblem?.code === 'mint_no_sign_in_request' ? (
              <ConnectionNoSignInNotice
                slug={noSignInSlug}
                read={noSignInRead}
                recorded={problemText(shownProblem, { botName: askBot || undefined })}
                onDismiss={() => setClosedProblem(failureKey)}
                onStage={stageAsk}
              />
            ) : (
              // No hand-off: a typed secret may be unsaved here.
              <ErrorNotice
                className="mt-3"
                variant="inline"
                testId="change-card-error"
                message={shownProblem ? problemText(shownProblem, { botName: askBot || undefined, themePath }) : ''}
                onDismiss={() => setClosedProblem(failureKey)}
              />
            )}
            {shownProblem && wantsRefresh(shownProblem.code) && (
              <Btn className="mt-2 min-h-11" onClick={recover} disabled={busy} data-testid="change-card-refresh">
                {i18nT('components.changeCards.refresh_preview')}
              </Btn>
            )}

            {widenHeld && !expired && (card.status === 'pending' || card.status === 'failed') && (
              <div className="mt-3" data-testid="change-card-owner-only">
                <OwnerOnlyNotice message={i18nT('components.changeCards.refusal_owner_only')} />
              </div>
            )}
            {/* Read before the press: what this card's change cannot take back, styled as
                the warning it is, so a quiet line does not read like a reversible press. */}
            {card.status === 'pending' && !expired && knownUndoUnavailableText(card.undo_unavailable_reason) && (
              <p className="mt-3 mb-0 flex items-start gap-2 rounded-md border border-warn/30 bg-warn-subtle px-3 py-2 text-[13px] leading-5 text-text" data-testid="change-card-no-undo">
                <AlertTriangle size={14} className="mt-[3px] shrink-0 text-warn" aria-hidden="true" />
                <span>{knownUndoUnavailableText(card.undo_unavailable_reason)}</span>
              </p>
            )}
            {expired && <p className="mt-3 mb-0 text-[12px] text-muted" data-testid="change-card-expired">{i18nT('components.changeCards.expired', { name: author })}</p>}

            <p role="status" aria-live="polite" className="m-0 mt-2 text-[12px] text-muted empty:hidden" data-testid="change-card-status" data-time-passed={timePassed && !expired ? 'true' : undefined}>
              {statusText}
            </p>
            {signinUrl && (
              <a href={signinUrl} target="_blank" rel="noopener noreferrer" className="inline-flex min-h-11 items-center text-[13px] text-accent">
                {i18nT('components.changeCards.open_signin')}
              </a>
            )}
          </div>

          {/* A terminal refusal leaves nothing to press: its line's ✕ dismisses the card. */}
          {!terminal && <div ref={footerRef} className="flex flex-wrap items-center justify-end gap-2 border-t border-border px-4 py-3" data-testid="change-card-footer">
            {card.status === 'pending' && !expired && (
              <Btn
                className="min-h-11"
                onClick={cancel}
                disabled={busy}
                data-testid="change-card-cancel"
              >
                {spec?.decline?.(card, slot) ?? i18nT('components.changeCards.cancel')}
              </Btn>
            )}
            {(card.status === 'failed' || expired) && (
              <Btn
                className="min-h-11"
                onClick={dismiss}
                disabled={running !== null}
                data-testid="change-card-dismiss"
              >
                {i18nT('components.changeCards.dismiss')}
              </Btn>
            )}
            {!timePassed && !retryUseless && <Btn
              onFocus={() => { applyFocused.current = true }}
              onBlur={e => { if (e.relatedTarget) applyFocused.current = false }}
              // A label naming a long server wraps inside the card, like the value chips.
              primary className="min-h-11 max-w-full px-4 [overflow-wrap:anywhere]" onClick={() => void run('apply')} disabled={!canApply} data-testid="change-card-apply">
              {(running === 'apply' || stepRunning) && <LoaderCircle size={14} className="animate-spin" aria-hidden="true" />}
              {stopped ? i18nT('components.changeCards.continue_apply')
                : card.status === 'failed' ? i18nT('components.changeCards.retry')
                : spec?.primary(card) ?? i18nT('components.changeCards.apply_fallback')}
            </Btn>}
          </div>}
        </div>
      )}
      </div>
      </motion.div>
    </section>
  )
}
