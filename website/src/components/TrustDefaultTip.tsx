import { useState, useSyncExternalStore, type RefObject } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Popover, PopoverAnchor, PopoverContent } from './ui/popover'
import { Btn } from './ui'
import ErrorNotice from './ErrorNotice'
import { useAppSelector } from '../store'
import { fetchDashboardConfig } from '../api/dashboardConfigQuery'
import { queryClient as dashboardQueryClient } from '../api/queryClient'
import { useViewerClearsOwnerGate, useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'
import { guideTrustRoot } from '../guide/trustRoot'
import { i18nT } from '../i18n/t'
import { activeElementIsEditable } from '../utils/editableTarget'
import { retireTrustDefaultTip, subscribeTrustDefaultTip, trustDefaultTipDue } from './trustDefaultTipRecord'

interface TrustDefaultTipProps {
  /** The picker's trigger, which the tip points at. Anchored by ref so the
   *  composer row gains no wrapper element. */
  anchorRef: RefObject<HTMLElement | null>
  /** The picker's chat. Only the focused chat's picker shows the tip, so split
   *  view's panes do not each open one. */
  slotKey: string
  /** The picker drives another machine's session: that machine's setting, not this one's. */
  remote: boolean
  /** The mode menu or the B2 callout is up: one thing at a time. */
  busy: boolean
  /** Opens the mode menu, where the Trust row's All chats pill sets the default. */
  onOpen: () => void
}

/**
 * A one-time tip anchored to the composer's mode picker, for the owner who
 * keeps switching chats to Trust by hand: Trust can be the new-chat default.
 * It only opens the mode menu, whose Trust row's All chats pill sets it; it
 * changes no setting. Shown only to a
 * viewer the gateway confirms is the owner, or a teammate outside a Bot's chat,
 * and only while the default is not Trust and the policy offers Trust.
 */
export default function TrustDefaultTip({ anchorRef, slotKey, remote, busy, onOpen }: TrustDefaultTipProps) {
  const due = useSyncExternalStore(subscribeTrustDefaultTip, trustDefaultTipDue, () => false)
  const ownerCheck = useViewerIsNotOwner(dashboardQueryClient)
  // The owner, or a teammate outside a Bot's chat: they hold the All chats pill too.
  const gateCheck = useViewerClearsOwnerGate(dashboardQueryClient)
  const clearsOwnerGate = gateCheck.clears
  // The server's own answer, per chat: a session, not a Bot's or a bound chat.
  const teammateSession = useAppSelector(s => s.dashboard.slots?.find(r => r.key === slotKey)?.teammate_session === true)
  const owner = ownerCheck.owner || (clearsOwnerGate && teammateSession)
  const focused = useAppSelector(s => s.chat.activeSlot) === slotKey
  const disabledModes = useAppSelector(s => s.dashboard.status?.disabled_approval_modes)
  const cfgQuery = useQuery<{ default_approval_mode?: string }>({
    queryKey: ['dashboardConfig'], queryFn: fetchDashboardConfig, staleTime: 30_000, enabled: due && owner && !remote,
  }, dashboardQueryClient)
  const cfg = cfgQuery.data
  // Escape or a click elsewhere hides it until the picker mounts again.
  const [hidden, setHidden] = useState(false)
  const show = due && owner && focused && !remote && !busy && !hidden && cfg !== undefined
    && cfg.default_approval_mode !== 'trust' && !(disabledModes ?? []).includes('trust')
  // A read the tip rests on failed while it is due: say so, with a retry,
  // rather than drop the tip without a word. The owner gate stays closed.
  // The teammate's access check counts only where it decides the tip, and Retry
  // reads again whichever of the three reads the notice is about.
  const gateFailed = gateCheck.failed && teammateSession && !ownerCheck.owner
  const readFailed = due && focused && !remote && !busy && !hidden && !show
    && (ownerCheck.failed || gateFailed || (owner && cfg === undefined && cfgQuery.isError))
  const retry = () => {
    if (ownerCheck.failed) void ownerCheck.retry()
    else if (gateFailed) void gateCheck.retry()
    else void cfgQuery.refetch()
  }
  const title = i18nT('components.approvalModePicker.trust_default_tip_title')
  return (
    <Popover open={show || readFailed}>
      <PopoverAnchor virtualRef={anchorRef as RefObject<HTMLElement>} />
      <PopoverContent
        side="top"
        align="start"
        sideOffset={10}
        collisionPadding={8}
        role="dialog"
        aria-label={title}
        data-testid="trust-default-tip"
        className="w-[300px] max-w-[80vw]"
        onOpenAutoFocus={e => { if (activeElementIsEditable()) e.preventDefault() }}
        onCloseAutoFocus={e => e.preventDefault()}
        onEscapeKeyDown={() => setHidden(true)}
        // A click elsewhere, not focus moving: the pick that makes it due hands
        // focus back to the composer as the tip opens.
        onPointerDownOutside={() => setHidden(true)}
        {...guideTrustRoot}
      >
        {readFailed ? (
          /* No hand-off: the composer's unsent draft sits right below this tip,
             and the hand-off's navigation would discard it. */
          <ErrorNotice
            impact="minor"
            message={i18nT('components.approvalModePicker.trust_default_tip_check_failed')}
            onDismiss={() => setHidden(true)}
            actions={<Btn onClick={retry}>{i18nT('pages.settings.chatPanel.retry')}</Btn>}
          />
        ) : <>
        <p className="text-[12.5px] font-medium text-text-strong">{title}</p>
        <p className="text-[11.5px] text-muted leading-snug mt-0.5">{i18nT('components.approvalModePicker.trust_default_tip_body')}</p>
        <div className="flex items-center gap-1.5 mt-2">
          <Btn primary onClick={() => { retireTrustDefaultTip(); onOpen() }}>
            {i18nT('components.approvalModePicker.trust_default_tip_open')}
          </Btn>
          <Btn onClick={retireTrustDefaultTip}>
            {i18nT('components.approvalModePicker.don_t_show_again')}
          </Btn>
        </div>
        </>}
      </PopoverContent>
    </Popover>
  )
}
