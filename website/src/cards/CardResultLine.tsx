/**
 * A finished change card, collapsed to one line in the conversation: icon,
 * summary, actions.
 *
 * Details expands what changed (a memory card's rows, which its body draws, and
 * for a send what its copy did); a card with nothing to show has no Details.
 * Undo replays the gateway's undo plan and is
 * named for what it actually does (Disconnect, Delete secret). An undone or
 * cancelled card reads muted and says so. The line takes focus when the card
 * collapses into it, and its summary is announced. It has no close control:
 * it is the conversation's record of the change, where the agent proposed it.
 */
import { forwardRef, useId, useState } from 'react'
import { Link } from 'react-router-dom'
import { CheckCircle2, AlertTriangle, RotateCcw, X, ChevronDown, LoaderCircle } from 'lucide-react'
import { Btn } from '../components/ui'
import ErrorNotice from '../components/ErrorNotice'
import { i18nT } from '../i18n/t'
import type { Card } from '../api/cards'
import { cardChanges, cardTitle, resultLinkTo, selfChangeName, undoLabelFor, type CardKindSpec } from './cardRegistry'
import { problemText, wantsRefresh, type CardProblem } from './refusals'
import { CardChanges, changeLabel } from './CardChanges'
import { undoUnavailableText } from './undoUnavailable'
import { MemoryChangesBody, memoryRows } from './MemoryChangesBody'
import { MemorySendOutcome } from './MemorySendOutcome'
import { isOneShot, oneShotWhen } from './oneShot'
import { fmtCardCron } from './scheduleText'
import { isRestarting, restartedShort, restartSummary } from './RestartCardBody'
import { RESTART_CARD_KIND } from '../api/cards'

interface CardResultLineProps {
  card: Card
  spec: CardKindSpec | null
  headingId: string
  undoing: boolean
  statusText: string
  problem: CardProblem | null
  onUndo: () => void
  onRecover: () => void
  onClearError: () => void
}

export function resultSummary(card: Card): string {
  const title = cardTitle(card)
  switch (card.status) {
    case 'undone': return undoneSummary(card) ?? i18nT('components.changeCards.result_undone', { title })
    case 'cancelled': return i18nT('components.changeCards.result_cancelled', { title })
    // A partial send whose undo stopped says so; a short copy is "Partly done".
    case 'partial': return card.result?.summary || i18nT(card.result?.copy_outcome?.undo_left
      ? 'components.changeCards.result_undo_incomplete' : 'components.changeCards.result_partial', { title })
    // The gateway's summary is a fixed English "Done: <title>", and its title is
    // an imperative ("Create schedule …"), so "Done: Create …" read as an order.
    // The dashboard words the outcome per kind from the card's own data.
    default: return appliedSummary(card, title)
  }
}

/** What an applied card now IS, by kind: "Reminder set: …", "Schedule created: …". */
function appliedSummary(card: Card, title: string): string {
  if (card.kind === RESTART_CARD_KIND) return restartSummary(card)
  const name = typeof card.params.name === 'string' && card.params.name.trim() ? card.params.name.trim() : null
  if (card.kind === 'schedule.create' && name) {
    if (isOneShot(card)) {
      const when = oneShotWhen(card, { capitalize: false })
      if (when) return i18nT('components.changeCards.result_reminder_set', { name, when })
    } else if (typeof card.params.cron_expr === 'string') {
      return i18nT('components.changeCards.result_schedule_created', { name, schedule: fmtCardCron(card.params.cron_expr) })
    }
  }
  if ((card.kind === 'crewmate.create' || card.kind === 'crewmate.import') && name) return i18nT('components.changeCards.result_crewmate_created', { name })
  if (card.kind === 'setting.change') {
    const row = cardChanges(card)[0]
    const label = row ? changeLabel(row) : ''
    if (label) return i18nT('components.changeCards.result_setting_changed', { label })
  }
  return selfChangeSummary(card) ?? i18nT('components.changeCards.result_applied', { title })
}

/** An undone install or import uninstalled the app again, so its line says that. */
function undoneSummary(card: Card): string | null {
  const name = card.kind === 'app.install' || card.kind === 'plugin.import' ? selfChangeName(card) : ''
  return name ? i18nT('components.changeCards.result_app_uninstalled', { name }) : null
}

/** What an app, skill or plugin card did, said as the change it is: never "Applied: Install app …". */
function selfChangeSummary(card: Card): string | null {
  const name = selfChangeName(card)
  if (!name) return null
  switch (card.kind) {
    case 'app.install': return i18nT('components.changeCards.result_app_installed', { name })
    case 'app.update': return i18nT('components.changeCards.result_app_updated', { name })
    case 'app.uninstall': return i18nT('components.changeCards.result_app_uninstalled', { name })
    case 'app.enable': return i18nT('components.changeCards.result_app_on', { name })
    case 'app.disable': return i18nT('components.changeCards.result_app_off', { name })
    case 'skill.install': return i18nT('components.changeCards.result_skill_installed', { name })
    case 'skill.remove': return i18nT('components.changeCards.result_skill_removed', { name })
    case 'plugin.import': return i18nT('components.changeCards.result_plugin_imported', { name })
    default: return null
  }
}

/** The thing changed since the Apply: the Undo was refused for good, and stays gone. */
function changedSinceApply(card: Card, problem: CardProblem | null): boolean {
  return card.error?.code === 'changed_since_apply' || problem?.code === 'changed_since_apply'
}

const CardResultLine = forwardRef<HTMLDivElement, CardResultLineProps>(function CardResultLine(
  { card, spec, headingId, undoing, statusText, problem, onUndo, onRecover, onClearError },
  ref,
) {
  const [open, setOpen] = useState(false)
  const detailsId = useId()
  const settled = card.status === 'undone' || card.status === 'cancelled'
  const done = card.status === 'applied' || card.status === 'partial'
  const changed = changedSinceApply(card, problem)
  const undoable = done && !!card.plan.undo?.length && !changed
  const pageLink = done ? resultLinkTo(spec, card) : null
  // A restart card reads Restarting until the next boot reports, and warns when it did not restart or a joined setting did not take.
  const restarting = card.kind === RESTART_CARD_KIND && isRestarting(card)
  const short = card.status === 'partial' || (card.kind === RESTART_CARD_KIND && restartedShort(card))
  const Icon = restarting ? LoaderCircle : short ? AlertTriangle : settled ? (card.status === 'undone' ? RotateCcw : X) : CheckCircle2
  const tone = restarting ? 'text-muted animate-spin' : short ? 'text-warn' : settled ? 'text-muted' : 'text-ok'
  const changes = cardChanges(card)
  // A memory card's rows are left out of `cardChanges`: its body draws them.
  const bodyRows = memoryRows(card).length > 0
  const hasDetails = changes.length > 0 || bodyRows || !!card.result?.details

  return (
    <div className="px-4 py-1.5" data-testid="change-card-result-body">
      <div
        ref={ref}
        tabIndex={-1}
        data-testid="change-card-result"
        className="flex min-h-11 flex-wrap items-center gap-x-2 gap-y-1 rounded-md focus:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <Icon size={16} className={`shrink-0 ${tone}`} aria-hidden="true" />
        <span id={headingId} role="status" aria-live="polite" className={`min-w-0 flex-1 basis-48 break-words text-[13px] ${settled ? 'text-muted' : 'text-text'}`}>
          {resultSummary(card)}
        </span>
        <span className="ml-auto inline-flex flex-wrap items-center gap-1">
          {/* Where the change is managed from now on (a hook is turned off in Hooks). */}
          {pageLink && spec?.resultLink && (
            <Link to={pageLink} className="inline-flex min-h-11 items-center px-2 text-[13px] text-accent hover:underline" data-testid="change-card-result-link">
              {spec.resultLink.label()}
            </Link>
          )}
          {hasDetails && (
            <Btn
              className="min-h-11 border-transparent hover:border-transparent"
              aria-expanded={open}
              aria-controls={detailsId}
              onClick={() => setOpen(o => !o)}
              data-testid="change-card-details"
            >
              {i18nT('components.changeCards.details')}
              <ChevronDown size={14} aria-hidden="true" className={`transition-transform ${open ? 'rotate-180' : ''}`} />
            </Btn>
          )}
          {undoable && spec && (
            <Btn className="min-h-11 border-transparent hover:border-transparent" onClick={onUndo} disabled={undoing} data-testid="change-card-undo">
              {undoing && <LoaderCircle size={14} className="animate-spin" aria-hidden="true" />}
              {undoLabelFor(card)}
            </Btn>
          )}
        </span>
      </div>
      <p role="status" aria-live="polite" className="m-0 text-[12px] text-muted empty:hidden">
        {statusText}
      </p>
      {!undoable && !changed && done && card.undo_unavailable_reason && (
        <p className="m-0 mb-1 text-[12px] text-muted" data-testid="change-card-undo-unavailable">
          {undoUnavailableText(card.undo_unavailable_reason)}
        </p>
      )}
      {(card.status === 'applied' || card.status === 'partial') && card.gateway_restart_required === true && (
        <p className="m-0 mb-1 text-[12px] text-text" data-testid="change-card-restart-required">
          {i18nT('components.changeCards.gateway_restart_required')}
        </p>
      )}
      {/* No hand-off: nothing unsaved here, but the line sits beside a chat draft. */}
      {/* A kind with a page has its link above, so the line does not send the reader to "its own page". */}
      <ErrorNotice variant="inline" className="mb-1" testId="change-card-undo-error" message={problem ? (problem.code === 'changed_since_apply' && pageLink ? i18nT('components.changeCards.refusal_changed_since_apply_linked') : problemText(problem)) : ''} onDismiss={onClearError} />
      {problem && wantsRefresh(problem.code) && (
        <Btn className="mb-1 min-h-11" onClick={onRecover} data-testid="change-card-refresh">
          {i18nT('components.changeCards.refresh_preview')}
        </Btn>
      )}
      <div id={detailsId} hidden={!open} className="pb-2 [&>[data-card-row]+[data-card-row]]:border-t [&>[data-card-row]+[data-card-row]]:border-border">
        {open && <CardChanges changes={changes} restored={card.status === 'undone'} />}
        {/* Above the rows, so it shows on every page. The copy's outcome belongs to the Send; an undone card's job is the Undo's. */}
        {open && card.kind === 'memory.send' && (card.status === 'applied' || card.status === 'partial') && <MemorySendOutcome card={card} />}
        {open && bodyRows && <MemoryChangesBody card={card} disabled />}
        {open && card.result?.details && <p className="m-0 pt-2 text-[12px] text-muted whitespace-pre-wrap break-words">{card.result.details}</p>}
      </div>
    </div>
  )
})

export default CardResultLine
