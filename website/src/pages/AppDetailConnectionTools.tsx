import { useEffect, useId, useRef, useState, type RefObject } from 'react'
import { i18nT } from '../i18n/t'
import { Checkbox } from '../components/ui'
import { connectionCallLabel, connectionSlugOf, type ConnectionCallsGrant } from '../components/appstore/connectionCallLabel'
import { StagedCodeList } from './AppDetailGrantBoxes'

/**
 * The owner's choice among the Connection tools waiting in the approval banner.
 *
 * Every tool starts unticked: nothing Crew trusts says which tools only read. The
 * Connection registry has no such field, and `readOnlyHint` is the vendor's own claim,
 * which Crew never uses to authorize. A single tool waiting alone needs no choice: the
 * button names it, but only while the app holds no approval of any kind. Once it holds
 * one (a Kiro operation, an api entry, a tool under any sign-in), a tool still waiting
 * keeps its checkbox, so one the owner left out is never the banner's main button, after
 * a reload too.
 * A tick belongs to the sign-in it was made under, so a changed
 * sign-in starts unticked again.
 */
export type ConnectionToolPicks = {
  /** Whether each tool shows a checkbox. */
  choose: boolean
  /** The entries the approve button sends. */
  picked: string[]
  /** Nothing else waits and nothing is ticked: the button has nothing to approve. */
  nothingPicked: boolean
  /** The button's label when only Connection tools wait; `''` otherwise. */
  approveLabel: string
  toggle: (entry: string) => void
  /** Call once an approval ended: the ticks of one that landed are cleared, and the
   *  keyboard returns to the tools still waiting. */
  approvalEnded: (landed: boolean) => void
  listRef: RefObject<HTMLDivElement>
}

export function useConnectionToolPicks(app: string, grant: ConnectionCallsGrant | undefined, staged: string[], onlyTools: boolean, holdsApproval: boolean): ConnectionToolPicks {
  const [ticked, setTicked] = useState<ReadonlySet<string>>(new Set())
  const listRef = useRef<HTMLDivElement>(null)
  const [refocus, setRefocus] = useState(false)
  // The button went away or was disabled under the keyboard, which leaves the focus on
  // the page body. A focus the person moved elsewhere stays there.
  useEffect(() => {
    if (!refocus) return
    setRefocus(false)
    if (!document.activeElement || document.activeElement === document.body) listRef.current?.focus()
  }, [refocus])
  const keyOf = (entry: string) => JSON.stringify([app, grant?.grants?.[connectionSlugOf(entry)], entry])
  const choose = staged.length > 1 || (staged.length === 1 && (!onlyTools || holdsApproval))
  const picked = choose ? staged.filter(e => ticked.has(keyOf(e))) : staged
  return {
    choose,
    picked,
    nothingPicked: onlyTools && picked.length === 0,
    approveLabel: !onlyTools ? ''
      : choose ? i18nT('pages.appDetailPage.approve_selected_tools')
      : i18nT('pages.appDetailPage.approve_connection_tool', { tool: connectionCallLabel(staged[0]) }),
    toggle: entry => setTicked(prev => {
      const next = new Set(prev)
      if (!next.delete(keyOf(entry))) next.add(keyOf(entry))
      return next
    }),
    approvalEnded: landed => {
      if (landed) setTicked(new Set())
      setRefocus(true)
    },
    listRef,
  }
}

/** The banner's row for Connection tools. Without *canApprove* (the app is off) it only lists them. */
export function StagedConnectionTools({ staged, picks, canApprove, busy }: { staged: string[]; picks: ConnectionToolPicks; canApprove: boolean; busy: boolean }) {
  const id = useId()
  if (staged.length === 0) return null
  const label = i18nT('pages.appDetailPage.grants_reconsent_connection_calls')
  if (!canApprove || !picks.choose) {
    return (
      <div ref={picks.listRef} tabIndex={-1} className="outline-hidden">
        <StagedCodeList label={label} entries={staged.map(connectionCallLabel)} testId="staged-connection-calls" />
      </div>
    )
  }
  return (
    <div ref={picks.listRef} tabIndex={-1} role="group" aria-labelledby={`${id}-label`} aria-describedby={`${id}-hint`} className="outline-hidden" data-testid="staged-connection-calls">
      <div id={`${id}-label`} className="text-[13px]">{label}</div>
      <div id={`${id}-hint`} className="mt-1 text-[12px] text-muted">{i18nT('pages.appDetailPage.connection_tools_pick_hint')}</div>
      <div className="mt-2 grid gap-1">
        {staged.map(entry => {
          const name = connectionCallLabel(entry)
          return (
            <label key={entry} htmlFor={`${id}-${entry}`} className="flex items-start gap-2 text-[13px] text-text cursor-pointer select-none">
              <Checkbox id={`${id}-${entry}`} aria-label={name} checked={picks.picked.includes(entry)} onChange={() => picks.toggle(entry)} disabled={busy} style={{ marginTop: 3, flexShrink: 0 }} />
              <span className="min-w-0 break-words">{name}</span>
            </label>
          )
        })}
      </div>
    </div>
  )
}
