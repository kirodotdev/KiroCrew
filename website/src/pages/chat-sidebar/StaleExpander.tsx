/** The "Show N sleeping sessions" expander a lane draws above a container's
 *  dormant rows, with the "Close all" button hover reveals at its right end.
 *  Its own component because the explanation is an instant tip, and
 *  `useInstantTip` is a hook that the lane's render helpers cannot call. */
import { useId, useRef, useState } from 'react'
import { shallowEqual } from 'react-redux'
import { X } from 'lucide-react'
import { InstantTip, useInstantTip } from '../../components/InstantTip'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { readsOffline, useOfflineNow } from '../../lib/offlineReading'
import { useAppSelector } from '../../store'
import { offlineProps } from '../../utils/offline'
import { formatRecentWindow } from '../recentWindow'
import { DisclosureChevron, STALE_TOGGLE_CLS } from './chrome'
import { CloseSleepingDialog, closesWithoutWorkers } from './CloseSleepingDialog'
import type { Slot } from './types'

export function StaleExpander({ containerId, containerName, count, open, collapseMs, regionId, closable, onToggle }: {
  containerId: string
  containerName?: string
  count: number
  open: boolean
  collapseMs: number
  regionId: string
  /** The sleeping sessions "Close all" may close (`sleepingCloseTargets`). It
   *  leaves the ones with open workers open, and hides when no other is left. */
  closable: readonly Slot[]
  onToggle: () => void
}) {
  const lblId = `stale-lbl-${containerId}`
  const ctxId = `stale-ctx-${containerId}`
  const closeLblId = `stale-close-lbl-${containerId}`
  const [confirmOpen, setConfirmOpen] = useState(false)
  const toggleRef = useRef<HTMLButtonElement>(null)
  // A session with open workers stays open, and the dialog says how many do.
  const closingKeys = useAppSelector(state => closable.filter(s => closesWithoutWorkers(state, s.key)).map(s => s.key), shallowEqual)
  const closing = closable.filter(s => closingKeys.includes(s.key))
  // An embedded pane whose link is down refuses the press, as it refuses the row ✕.
  const offlineNow = useOfflineNow()
  const offline = readsOffline() && offlineNow
  // The dialog lists the live set, so it leaves with its last session. Drop the
  // open flag then too: left set, it would pop the dialog up again the next time
  // a session falls asleep here.
  if (confirmOpen && closing.length === 0) setConfirmOpen(false)
  // One pluralised sentence carries the count AND says where the rows went,
  // so a folder badge of "2" over one visible row plus "1 dormant session
  // hidden" visibly adds up. A bare noun + count pill read as a category,
  // not as "the rest are in here" (gui-user-test friction on this row).
  const label = open
    ? i18nT('pages.chatSidebar.stale_collapse_row_shown', { count })
    : i18nT('pages.chatSidebar.stale_collapse_row_hidden', { count })
  // "Sleeping" is the row's word for dormant, and a first-time user has no
  // other place to learn it: the tip says what it means (not closed, history
  // kept, only unused past the threshold) and which menu row, behind the
  // filter button, changes it. The threshold uses that menu's compact label ("7d").
  const vars = {
    window: formatRecentWindow(collapseMs),
    setting: i18nT('pages.chatSidebar.stale_collapse_menu'),
  }
  const hint = open
    ? i18nT('pages.chatSidebar.stale_collapse_row_hint_open', vars)
    : i18nT('pages.chatSidebar.stale_collapse_row_hint', vars)
  // Below: above, the bubble would cover the folder header this row explains.
  // A row low in the sidebar, with no room under it, still opens above.
  const { tip, tipHandlers, tipId } = useInstantTip({ placement: 'below' })
  // The bubble mounts only while open, so the button is described by a copy
  // that is always in the DOM (`HoverTip` does the same). `hidden`, not
  // `sr-only`: an sr-only span would also be read inline as button text.
  const descId = useId()
  const { 'aria-describedby': _bubbleId, ...handlers } = tipHandlers
  void _bubbleId
  return (
    <div className="group/stale flex items-center">
      {/* aria-labelledby composes the visible sentence + a visually-hidden
          container name, so AT announces "Show 1 sleeping session <folder>"
          — an aria-label would override the button contents and re-composing
          it per locale is exactly the concatenation trap the i18n rules ban. */}
      <button type="button" ref={toggleRef}
        aria-expanded={open}
        aria-controls={regionId}
        aria-labelledby={`${lblId} ${ctxId}`}
        aria-describedby={descId}
        data-testid={`stale-expander-${containerId}`}
        onClick={onToggle}
        {...handlers}
        data-stale-toggle="" className={`${STALE_TOGGLE_CLS} min-w-0 flex-1`}>
        <DisclosureChevron open={open} size={12} />
        <span id={lblId} className="tabular-nums min-w-0 truncate">{label}</span>
        <span id={ctxId} className="sr-only">{containerName
          ? i18nT('pages.chatSidebar.stale_collapse_ctx_in_name', { name: containerName })
          : i18nT('pages.chatSidebar.stale_collapse_row_ungrouped')}</span>
      </button>
      <span id={descId} hidden data-testid={`stale-expander-hint-${containerId}`}>{hint}</span>
      <InstantTip tip={tip} tipId={tipId} className="w-max max-w-[min(20rem,calc(100vw-1rem))] whitespace-normal break-words">
        {hint}
      </InstantTip>
      {closing.length > 0 && (
        // Named like the expander: the visible words, then the same hidden
        // container name, so AT hears "Close all <folder>". Not drawn until the
        // row is hovered or holds keyboard focus, like a session row's actions;
        // always drawn where nothing can hover. In the row's flow, not laid over
        // it, so the label ends in an ellipsis before the button at any locale's
        // width instead of running under it. A named group, because a folder
        // block around the row is a `group` of its own. Sized to the 20px row.
        <Btn className="shrink-0 mr-1 h-5 gap-1 px-1.5 py-0 text-[12px] leading-4 text-muted border-transparent bg-transparent hover:text-danger-text hover:bg-danger-subtle hidden group-hover/stale:inline-flex group-has-[:focus-visible]/stale:inline-flex [@media(hover:none)]:inline-flex"
          aria-labelledby={`${closeLblId} ${ctxId}`}
          {...(offline ? offlineProps(false, i18nT('utils.offline.close_sessions')) : {})}
          data-testid={`stale-close-all-${containerId}`} onClick={() => { if (!offline) setConfirmOpen(true) }}>
          <X size={12} aria-hidden="true" />
          <span id={closeLblId}>{i18nT('pages.chatSidebar.stale_close_all')}</span>
        </Btn>
      )}
      {/* Focus goes back to the expander: the Close all button hides once focus leaves the row. */}
      {confirmOpen && <CloseSleepingDialog sessions={closing} kept={closable.length - closing.length} returnFocusTo={toggleRef} onClose={() => setConfirmOpen(false)} />}
    </div>
  )
}
