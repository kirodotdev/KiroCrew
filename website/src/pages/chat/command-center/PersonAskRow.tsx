/** One conductor ask that waits on the person, as a row: the Board's Needs your
 *  input (`ConductorModeCrewPanel`) and the conductor chat's own message box band
 *  (`ConductorAskDeck`) draw the same row from the same board read. */
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ChevronLeft, MessageSquare, PencilLine, X } from 'lucide-react'
import { api } from '../../../api/client'
import { crewBoardQueryKey, type WorkBoardItem } from '../../../api/crewBoard'
import ErrorNotice from '../../../components/ErrorNotice'
import type { CrewBack } from '../../../components/crew/useCrewBack'
import { i18nT } from '../../../i18n/t'
import { sliceCodePoints } from '../../../utils/codePoints'
import { errMessage } from '../../../utils/thunkError'

/** The open ledger items that wait on the PERSON: the board read's own
 *  `awaits_person`, which already needs the conductor's current ask record (a
 *  worker question the conductor has not relayed is the conductor's), the same test
 *  as the sidebar's count. Less an item whose tool approval already has its own
 *  card (`covered`). An item with no `ask` (an older gateway) is not listed: there
 *  is no question to show. Exported for tests. */
export function personAsks(items: readonly WorkBoardItem[], covered: ReadonlySet<string> = new Set()): WorkBoardItem[] {
  return items.filter(item => !!item.awaits_person && hasAsk(item) && !covered.has(item.item_id))
}

/** The conductor recorded a current ask for the person (the board sends `ask` only then). */
export function hasAsk(item: WorkBoardItem): boolean {
  return !!item.ask?.what
}

/** *text* cut to *n* characters, an ellipsis last when cut, never inside a surrogate pair. */
export function clipText(text: string, n: number): string {
  return text.length > n ? `${sliceCodePoints(text, 0, n - 1)}…` : text
}

/** One item that waits on the person, from the conductor's current ask record
 *  (`item.ask`, sent only while no newer report superseded it): what it needs, why
 *  only the person can decide, one button per answer with what it leads to, the
 *  conductor's pick marked, and Write a reply as the secondary way. A record with no
 *  options borrows goal-board's `asks` labels. Every button only FILLS the chat box
 *  (`onAct`); the person still presses send, and the line above the buttons says so.
 *  The worker's own prose is never shown here: it is a status line, not a question.
 *  With a crew member on screen (`onAct` absent) the answers are listed and the row offers
 *  the way back to the main chat (`back`), the same as the panel's Back row. */
export default function PersonAskRow({ root, item, options, onAct, back }: { root: string; item: WorkBoardItem; options: readonly string[]; onAct?: (text: string) => void; back?: CrewBack }) {
  const draft = (answer: string) => i18nT('components.crewMode.conductor_mode_reply_draft', { t: clipText(item.title, 70), id: item.item_id, answer })
  // Dismiss: the server writes a person steer on the item, so every surface drops
  // the ask until a newer report asks again. The board is re-read either way.
  // It names the report on screen, so a newer ask filed since the last poll is
  // refused rather than hidden unseen. No report in the tail: no button.
  const queryClient = useQueryClient()
  const reportId = [...(item.events || [])].reverse().find(e => e.kind === 'report')?.id || ''
  const dismiss = useMutation({
    mutationFn: () => api.crewBoardAction(root, item.item_id, 'dismiss', reportId),
    onSettled: () => { void queryClient.invalidateQueries({ queryKey: crewBoardQueryKey(root) }) },
  })
  const dismissHint = i18nT('components.crewMode.conductor_mode_dismiss_hint', { t: clipText(item.title, 70) })
  const ask = item.ask
  if (!ask?.what) return null
  const answers = ask.options.length ? ask.options : options.map(label => ({ label, outcome: '' }))
  const answerBody = (a: { label: string; outcome: string }) => (
    <>
      <span className="flex items-center gap-1.5 min-w-0">
        <span className="font-medium break-words">{a.label}</span>
        {a.label === ask?.pick && <span className="shrink-0 px-1 rounded bg-accent-subtle text-accent text-[11px]" data-testid="conductor-mode-person-ask-pick">{i18nT('components.crewMode.conductor_mode_ask_pick')}</span>}
      </span>
      {a.outcome && <span className="block text-[11px] text-muted break-words">{a.outcome}</span>}
    </>
  )
  return (
    <article className="rounded-lg border border-warn bg-card px-2.5 py-2 space-y-1 text-text" data-testid="conductor-mode-person-ask" data-item={item.item_id}>
      <div className="flex items-center gap-2 min-w-0">
        <MessageSquare size={14} aria-hidden="true" className="shrink-0 text-warn" />
        <h4 className="flex-1 min-w-0 text-[13px] font-semibold truncate" title={item.title}>{item.title}</h4>
        {reportId && (
          <button type="button" onClick={() => dismiss.mutate()} disabled={dismiss.isPending} aria-label={dismissHint} title={dismissHint} data-testid="conductor-mode-person-ask-dismiss"
            className="shrink-0 inline-flex items-center gap-1 h-6 px-1.5 rounded-md text-[12px] text-muted hover:text-text hover:bg-bg-hover disabled:opacity-50">
            <X size={12} aria-hidden="true" />{i18nT('components.crewMode.conductor_mode_dismiss')}
          </button>
        )}
      </div>
      {/* The row holds no unsaved input (every button only fills the chat box), so the hand-off loses nothing. */}
      {dismiss.isError && <ErrorNotice variant="inline" message={errMessage(dismiss.error)} askAgent />}
      <div className="pl-[22px] space-y-0.5">
        <p className="text-[12px] text-text break-words" data-testid="conductor-mode-person-ask-what">{ask.what}</p>
        {ask.why && <p className="text-[12px] text-text/80 break-words" data-testid="conductor-mode-person-ask-why">{i18nT('components.crewMode.conductor_mode_ask_why', { why: ask.why })}</p>}
      </div>
      <div className="pl-[22px] space-y-1">
          {/* Above the answers, so it reads as theirs: a click drafts, it never acts. */}
          {onAct && answers.length > 0 && <p className="text-[11px] text-muted" data-testid="conductor-mode-person-ask-hint">{i18nT('components.crewMode.conductor_mode_option_title')}</p>}
          {answers.length > 0 && (
            <ul className="space-y-1" data-testid="conductor-mode-person-ask-actions">
              {answers.map(a => (
                <li key={a.label}>
                  {onAct ? (
                    <button type="button" onClick={() => onAct(draft(clipText(a.label, 200)))} data-testid="conductor-mode-person-ask-option" data-pick={a.label === ask.pick ? 'yes' : undefined}
                      className="w-full flex items-start gap-1.5 text-left px-2 py-1 rounded-md text-[12px] border border-border hover:bg-bg-hover">
                      <PencilLine size={12} aria-hidden="true" className="shrink-0 mt-0.5 text-muted" />
                      <span className="min-w-0">{answerBody(a)}</span>
                    </button>
                  ) : (
                    <div className="px-2 py-1 text-[12px]" data-testid="conductor-mode-person-ask-option" data-pick={a.label === ask.pick ? 'yes' : undefined}>{answerBody(a)}</div>
                  )}
                </li>
              ))}
            </ul>
          )}
          {ask.pick && ask.pick_why && <p className="text-[11px] text-muted break-words" data-testid="conductor-mode-person-ask-pick-why">{i18nT('components.crewMode.conductor_mode_ask_pick_why', { why: ask.pick_why })}</p>}
          {onAct && <button type="button" className="text-[12px] text-muted underline underline-offset-2 hover:text-text" onClick={() => onAct(draft(''))} data-testid="conductor-mode-person-ask-reply">{i18nT('components.crewMode.conductor_mode_reply')}</button>}
      </div>
      {reportId && <p className="pl-[22px] text-[11px] text-muted" data-testid="conductor-mode-person-ask-dismiss-note">{i18nT('components.crewMode.conductor_mode_dismiss_note')}</p>}
      {!onAct && back && (
        <div className="pl-[22px] space-y-1">
          <button type="button" onClick={back.back} data-testid="conductor-mode-person-ask-open-main"
            className="inline-flex items-center gap-1 h-7 px-2 rounded-md text-[12px] font-medium conductor-mode-accent hover:bg-bg-hover">
            <ChevronLeft size={12} aria-hidden="true" />{back.label}
          </button>
          {back.reopenFailed && <ErrorNotice variant="inline" message={i18nT('commandCenter.worker_reopen_failed')} askAgent />}
        </div>
      )}
    </article>
  )
}
