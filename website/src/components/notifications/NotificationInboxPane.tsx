import { useCallback, useRef, useState, type HTMLAttributes, type ReactNode } from 'react'
import { ArrowLeft } from 'lucide-react'
import { useContainerWidth } from '../../hooks/useContainerWidth'
import { i18nT } from '../../i18n/t'
import { Card, EmptyState } from '../ui'
import NotificationInbox, { NotificationInboxCard } from './NotificationInbox'
import { inboxRowToggle } from './inboxRow'
import { useRepeatPressGuard } from './repeatPressGuard'
import { useInboxLeaves } from './useInboxLeaves'
import type { NotificationInboxData } from './useNotificationInbox'

/** The narrowest pane that holds the 320px list, its 16px gap and a card worth reading beside it. */
export const PANE_CARD_BESIDE_MIN_PX = 320 + 16 + 360

const stay = () => {}

/**
 * The Notifications page's list while Smart notification is on: the bell's own inbox,
 * so the two never differ, with the open item's card beside it where both fit and over
 * it, with a way back, where they do not (a phone, a folded screen, a split pane).
 */
export default function NotificationInboxPane({ inbox, revealTs, headerAction }: {
  inbox: NotificationInboxData
  /** The note a link opened the page on. */
  revealTs: string | null
  /** Drawn in the list's header. */
  headerAction?: ReactNode
}) {
  const [openId, setOpenId] = useState<string | null>(null)
  const leaves = useInboxLeaves(stay)
  const listRef = useRef<HTMLDivElement>(null)
  const [paneRef, width] = useContainerWidth<HTMLDivElement>()
  const beside = width === null || width >= PANE_CARD_BESIDE_MIN_PX
  const item = openId ? inbox.items.find(i => i.id === openId) ?? null : null
  const guardRepeatPress = useRepeatPressGuard(item?.id ?? null)
  const close = useCallback(() => {
    setOpenId(null)
    // The list under a card takes no focus until the card is gone.
    if (openId) requestAnimationFrame(() => inboxRowToggle(listRef.current, openId)?.focus())
  }, [openId])
  const covered = item && !beside ? { inert: '', 'aria-hidden': true } as HTMLAttributes<HTMLDivElement> : {}
  return (
    <div ref={paneRef} className="relative flex flex-1 min-h-0 gap-4" data-testid="notification-inbox-pane">
      {/* A covered list is transparent, or its rows would show over the card. Not hidden: a hidden row cannot take the focus Back gives it. */}
      <div ref={listRef} {...covered} className={`flex flex-col min-h-0 ${beside ? 'shrink-0 w-[40%] min-w-[320px] max-w-[420px]' : item ? 'w-full opacity-0' : 'w-full'}`}>
        <Card className="flex flex-col flex-1 min-h-0 mb-0">
          <NotificationInbox inbox={inbox} revealTs={revealTs} openId={openId} onOpen={setOpenId} autoOpen={beside && width !== null} openInbox={headerAction} {...leaves} />
        </Card>
      </div>
      {item ? (
        <div
          onClickCapture={guardRepeatPress}
          data-testid="notification-inbox-pane-card"
          className={`${beside ? 'flex-1 min-w-0' : 'absolute inset-0'} bg-card border border-border rounded-xl overflow-hidden`}
        >
          <NotificationInboxCard key={inbox.keys.get(item.id) ?? item.id} item={item} inbox={inbox} onBack={beside ? undefined : close} onClose={beside ? close : undefined} {...leaves} />
        </div>
      ) : beside && (
        <Card className="mb-0 flex-1 min-w-0 flex items-center justify-center">
          <EmptyState icon={<ArrowLeft className="lucide-inline" />} title={i18nT('pages.notificationsPage.select_a_notification')} />
        </Card>
      )}
    </div>
  )
}
