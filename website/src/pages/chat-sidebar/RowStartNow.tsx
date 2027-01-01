import { useCallback, useSyncExternalStore, type RefObject } from 'react'
import ErrorNotice from '../../components/ErrorNotice'
import { useSharedCrewCapacity } from '../../hooks/sharedCrew/useSharedCrew'
import { i18nT } from '../../i18n/t'
import { reportForError } from '../../utils/errorReport'
import { isRelayHostOffline } from '../../utils/relayHostOffline'
import { StartNowButton, useStartNowAllowed } from '../chat/shared-crew/StartNowButton'

export function SidebarCapacityNotice({ listRef }: { listRef: RefObject<HTMLElement> }) {
  // Rows own the fetch. Mounting the notice must not retry a failed read.
  const capacity = useSharedCrewCapacity(false)
  const failed = capacity.isError && !isRelayHostOffline(capacity.error)
  // A closed folder keeps its buttons mounted under an inert ancestor.
  const subscribe = useCallback((changed: () => void) => {
    const list = listRef.current
    if (!failed || !list) return () => {}
    const observer = new MutationObserver(changed)
    observer.observe(list, { subtree: true, childList: true, attributes: true, attributeFilter: ['inert'] })
    return () => observer.disconnect()
  }, [failed, listRef])
  const shown = useSyncExternalStore(subscribe,
    () => failed && Array.from(listRef.current?.querySelectorAll('[data-testid="start-now"]') ?? [])
      .some(button => !button.closest('[inert]')),
    () => false)
  if (!shown) return null
  return (
    <ErrorNotice message={i18nT('sharedCrew.start_now_capacity_failed')} report={reportForError(capacity.error)}
      variant="inline" impact="partial" read askAgent className="mx-2 mb-1 flex-wrap" messageClassName="grow basis-[calc(100%-2rem)]" testId="sidebar-capacity-error" />
  )
}

export function RowStartNow({ slotKey, workId }: { slotKey: string; workId: string | undefined }) {
  const capacity = useSharedCrewCapacity(useStartNowAllowed() && !!workId)
  return <StartNowButton slotKey={slotKey} workId={workId} feedbackOverlay countUnknown={capacity.isError} />
}
