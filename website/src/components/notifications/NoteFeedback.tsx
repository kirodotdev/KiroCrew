/**
 * The bell's side of "Learn when to ping from my answers" (`dashboard.note_feedback`).
 *
 * A Bot's note the gateway stamped `learn_bot` offers Sooner, Later and Not
 * needed, as one radio group, on its feed row and in its detail panel; never on
 * the in-app banner. Two matching answers on two notes from one Bot and one
 * channel make that pair's rule, and the note that made it shows a line naming
 * the rule, with Undo. A note a rule shaped carries a tag in its detail panel.
 *
 * The answer control and every Undo show to the machine owner or an admitted
 * Shared Crew teammate, never in a relayed pane, which the gateway refuses
 * these writes from. The control also needs the switch on.
 *
 * Mount these only for a note `noteLearnBot` or `noteLearnedRule` names: a
 * surface without one reads nothing.
 */
import { useEffect, useId, useRef } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { RotateCw } from 'lucide-react'

import { api } from '../../api/client'
import { refreshDashboardReads } from '../../api/dashboardRefresh'
import {
  NOTE_ANSWERS, NOTIFICATION_BOT_RULES_KEY, isNoteAnswer, noteFeedback, noteLearnBot, noteLearnedRule,
  notificationBotRulesQuery, ruleMadeBy, ruleThatShaped,
} from '../../api/noteFeedback'
import { useViewerIsAdmittedTeammate, useViewerIsNotOwner } from '../../hooks/sharedCrew/useSharedCrew'
import { isRelayedPane } from '../../lib/basePath'
import { useAppDispatch } from '../../store'
import { setNotificationFeedback } from '../../store/notificationsSlice'
import type { Notification, NoteAnswer, NoteLearnedRule, NotificationBotRule } from '../../types'
import { queryReadFailed } from '../../utils/queryReadFailed'
import ErrorNotice, { HiddenWhileWaiting } from '../ErrorNotice'
import SegmentedControl from '../SegmentedControl'
import { Badge, Btn } from '../ui'
import { channelIdLabel } from './notificationChannels'

const ANSWER_LABEL_KEY: Record<NoteAnswer, string> = {
  sooner: 'components.notifications.noteFeedback.sooner',
  later: 'components.notifications.noteFeedback.later',
  not_needed: 'components.notifications.noteFeedback.not_needed',
}

const RULE_LINE_KEY: Record<NoteLearnedRule, string> = {
  now: 'components.notifications.noteFeedback.rule_line_now',
  digest: 'components.notifications.noteFeedback.rule_line_digest',
  silent: 'components.notifications.noteFeedback.rule_line_silent',
}

const TAG_KEY: Record<NoteLearnedRule, string> = {
  now: 'components.notifications.noteFeedback.tag_now',
  digest: 'components.notifications.noteFeedback.tag_digest',
  silent: 'components.notifications.noteFeedback.tag_silent',
}

const SMALL_BTN = 'px-2 py-0.5 text-[12px]'

/** Who may answer and undo here, and whether the switch is on. `on` reads
 *  closed until the config says `true`; the viewer may write once the gateway
 *  says it is the owner or an admitted teammate. `viewer.failed`: that check
 *  failed with no answer yet, and `viewer.retry` reads the failed step again. */
export function useNoteFeedbackGate() {
  const switchQuery = useQuery({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
    select: (cfg: { dashboard?: { note_feedback?: unknown } } | null) => cfg?.dashboard?.note_feedback === true,
  })
  const ownerCheck = useViewerIsNotOwner()
  const teammateNeeded = ownerCheck.notOwner
  const teammateCheck = useViewerIsAdmittedTeammate(undefined, teammateNeeded)
  const viewer = {
    failed: ownerCheck.failed || (teammateNeeded && teammateCheck.failed),
    retry: ownerCheck.failed ? ownerCheck.retry : teammateCheck.retry,
  }
  const on = switchQuery.data === true
  const canWrite = ownerCheck.owner || (teammateNeeded && teammateCheck.admitted)
  const canUndo = canWrite && !isRelayedPane()
  return { on, canAnswer: on && canUndo, canUndo, switchQuery, viewer }
}

/** Removes one pair's rule, then drops it from the rules cache so every line,
 *  tag and Settings row naming it goes at once. `onUndone` runs first, while
 *  the control that pressed Undo is still mounted. */
export function useUndoRule(onUndone?: () => void) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ bot, source, id }: Pick<NotificationBotRule, 'bot' | 'source' | 'id'>) =>
      api.removeNotificationBotRule({ bot, source, id }),
    onSuccess: (_answer, rule) => {
      onUndone?.()
      qc.setQueryData<NotificationBotRule[]>(NOTIFICATION_BOT_RULES_KEY, rows => rows?.filter(r => r.id !== rule.id))
      void qc.invalidateQueries({ queryKey: NOTIFICATION_BOT_RULES_KEY })
    },
  })
}

/** The rule this note's answer made, with Undo for the owner or an admitted
 *  teammate. */
function RuleLine({ rule, canUndo, onUndone }: { rule: NotificationBotRule; canUndo: boolean; onUndone: () => void }) {
  const { t } = useTranslation()
  const lineId = useId()
  const undo = useUndoRule(onUndone)
  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1" data-testid="note-rule-line">
      <span id={lineId} className="text-[12px] text-muted min-w-0">
        {t(RULE_LINE_KEY[rule.rule], { source: channelIdLabel(rule.source), bot: rule.name || rule.bot })}
      </span>
      {canUndo && (
        <Btn
          className={SMALL_BTN}
          aria-describedby={lineId}
          busy={undo.isPending}
          onClick={() => undo.mutate(rule)}
        >{t('components.notifications.noteFeedback.undo')}</Btn>
      )}
      {/* No hand-off: the bell feed and the detail panel are overlays over
          whatever page the reader was on, including one holding an unsaved
          draft, and the hand-off navigates to the chat without passing
          `useGuardedLeave`. */}
      <ErrorNotice
        variant="inline"
        className="basis-full"
        testId="note-rule-undo-error"
        message={undo.isError ? t('components.notifications.noteFeedback.undo_failed') : null}
      />
    </div>
  )
}

/**
 * The answer control and the rule line under one note that can teach. The
 * pressed answer is the note's stored `feedback`, or the answer on its way.
 */
export function NoteFeedbackRow({ n, className = '' }: { n: Notification; className?: string }) {
  const { t } = useTranslation()
  const dispatch = useAppDispatch()
  const qc = useQueryClient()
  const gate = useNoteFeedbackGate()
  const rules = useQuery({ ...notificationBotRulesQuery, enabled: gate.on })
  const rule = gate.on ? ruleMadeBy(rules.data ?? [], n) : null
  const groupId = useId()
  const rowRef = useRef<HTMLDivElement>(null)
  const answer = useMutation({
    mutationFn: (choice: NoteAnswer) => api.answerNotification(n.ts, choice),
    onSuccess: (res, choice) => {
      dispatch(setNotificationFeedback({ ts: n.ts, feedback: isNoteAnswer(res?.feedback) ? res.feedback : choice }))
      // The first rules read may still be out, begun before this answer made its rule.
      if (res?.rule) refreshDashboardReads(qc, NOTIFICATION_BOT_RULES_KEY)
    },
  })
  // Undo takes its own button away; focus goes back to the answer group
  // rather than to the page, unless the reader has moved on.
  const refocus = useRef(false)
  useEffect(() => {
    if (!refocus.current || rule) return
    refocus.current = false
    const active = document.activeElement
    if (active && active !== document.body) return
    rowRef.current?.querySelector<HTMLElement>('[role="radio"][tabindex="0"]')?.focus()
  }, [rule])

  if (!noteLearnBot(n) || (!gate.canAnswer && !rule)) return null
  const pressed = answer.isPending ? answer.variables : noteFeedback(n)
  return (
    <div ref={rowRef} className={`flex flex-col gap-1 ${className}`} data-testid="note-feedback">
      {gate.canAnswer && (
        <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
          {/* A sighted reader's caption: "Later" is about the notes to come,
              not a snooze of this one. The group's own name says it for a
              screen reader. */}
          <span aria-hidden className="text-[11px] text-muted shrink-0">{t('components.notifications.noteFeedback.next_time')}</span>
          <SegmentedControl<NoteAnswer | ''>
            segments={NOTE_ANSWERS.map(key => ({ key, label: t(ANSWER_LABEL_KEY[key]), disabled: answer.isPending }))}
            value={pressed ?? ''}
            onChange={choice => { if (choice) answer.mutate(choice) }}
            layoutId={`note-feedback-${groupId}`}
            ariaLabel={t('components.notifications.noteFeedback.answer_group')}
            collapse={false}
            wrap="hug"
          />
        </div>
      )}
      {rule && <RuleLine rule={rule} canUndo={gate.canUndo} onUndone={() => { refocus.current = true }} />}
      {/* No hand-off: an overlay over a page that may hold an unsaved draft
          (see RuleLine). */}
      <ErrorNotice
        variant="inline"
        testId="note-feedback-answer-error"
        message={answer.isError ? t('components.notifications.noteFeedback.answer_failed') : null}
      />
    </div>
  )
}

/**
 * The detail panel's tag on a note a learned rule shaped, with Undo for the
 * owner or an admitted teammate while that rule is still the pair's rule.
 * `onFocusLost` runs when Undo took away the focused button, so the host can
 * place focus.
 */
export function NoteRuleTag({ n, onFocusLost }: { n: Notification; onFocusLost?: () => void }) {
  const { t } = useTranslation()
  const learned = noteLearnedRule(n)
  const gate = useNoteFeedbackGate()
  const rules = useQuery({ ...notificationBotRulesQuery, enabled: learned !== null && gate.canUndo })
  const shaped = gate.canUndo ? ruleThatShaped(rules.data ?? [], n) : null
  const refocus = useRef(false)
  const undo = useUndoRule(() => { refocus.current = true })
  const tagId = useId()
  useEffect(() => {
    if (!refocus.current || shaped) return
    refocus.current = false
    const active = document.activeElement
    if (!active || active === document.body) onFocusLost?.()
  }, [shaped, onFocusLost])

  if (!learned) return null
  return (
    <>
      <span className="inline-flex items-center gap-1.5" data-testid="note-rule-tag">
        <Badge variant="muted" id={tagId}>{t(TAG_KEY[learned])}</Badge>
        {shaped && (
          <Btn
            className={SMALL_BTN}
            aria-describedby={tagId}
            busy={undo.isPending}
            onClick={() => undo.mutate(shaped)}
          >{t('components.notifications.noteFeedback.undo')}</Btn>
        )}
      </span>
      {/* No hand-off: the detail panel is an overlay over a page that may
          hold an unsaved draft (see RuleLine). */}
      <ErrorNotice
        variant="inline"
        className="basis-full"
        testId="note-rule-tag-undo-error"
        message={undo.isError ? t('components.notifications.noteFeedback.undo_failed') : null}
      />
    </>
  )
}

/**
 * A failed read behind the answer control, the rule line or the tag (the
 * switch, the viewer check, the rules), once per surface that shows a note
 * that can teach or a tagged note (`tagged`: the tag's Undo reads the rules
 * with the switch off too). Without it a failed read would read as "this
 * note cannot teach".
 */
export function NoteFeedbackReadError({ tagged = false, className = '' }: { tagged?: boolean; className?: string }) {
  const { t } = useTranslation()
  const gate = useNoteFeedbackGate()
  const readsRules = gate.on || (tagged && gate.canUndo)
  const rules = useQuery({ ...notificationBotRulesQuery, enabled: readsRules })
  const switchFailed = queryReadFailed(gate.switchQuery)
  const rulesFailed = readsRules && queryReadFailed(rules)
  if (!switchFailed && !gate.viewer.failed && !rulesFailed) return null
  const retrying = gate.switchQuery.isFetching || rules.isFetching
  const retry = () => {
    if (retrying) return
    if (switchFailed) void gate.switchQuery.refetch()
    if (gate.viewer.failed) void gate.viewer.retry()
    if (rulesFailed) void rules.refetch()
  }
  const message = t('components.notifications.noteFeedback.read_failed')
  return (
    <div className={`flex items-center gap-2 flex-wrap ${className}`}>
      {/* No hand-off: an overlay over a page that may hold an unsaved draft
          (see RuleLine). */}
      <ErrorNotice variant="inline" impact="partial" className="flex-1 min-w-0" message={message} testId="note-feedback-read-error" />
      {/* `aria-disabled` plus the guard, not `disabled`: the notice stays up
          while its retry runs, and a disabled button drops a keyboard user's
          focus out of the overlay. */}
      <HiddenWhileWaiting message={message}>
        <Btn
          onClick={retry}
          aria-disabled={retrying || undefined}
          className="aria-disabled:opacity-30 aria-disabled:cursor-not-allowed"
        >
          <RotateCw className="lucide-inline" aria-hidden />
          {t('components.notifications.crewmateNoteFace.retry')}
        </Btn>
      </HiddenWhileWaiting>
    </div>
  )
}
