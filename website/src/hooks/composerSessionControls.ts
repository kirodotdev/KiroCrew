import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, type QueryClient } from '@tanstack/react-query'

import { api } from '../api/client'
import { useAnchoredTriggerRect } from './useAnchoredTriggerRect'
import { useFolderSortMode } from './useFolderSortMode'
import { dashboardSessionKey, SESSION_CONTROL_STATUS_KEY, useSessionControls, useSessionControlStatuses } from './useSessionControls'
import { memberThreadTitle } from '../lib/memberThreadTitle'
import type { SessionControlContext } from '../components/SessionControlHost'
import type { ChatFolder, ChatSlot } from '../types'

/** One shared empty list, so an absent folder cache keeps a stable identity. */
const NO_CHAT_FOLDERS: ChatFolder[] = []

interface ComposerSessionControlsOptions {
  activeSlot: string | null
  currentSlot: ChatSlot | undefined
  queryClient: QueryClient
}

/**
 * App-contributed session controls for the composer bar: which exist, which one
 * is open (bound to the chat it was opened in), their status chips, and the
 * folder context each is handed -- the folder list and sort order the
 * folder-suggestion card also reads.
 */
export function useComposerSessionControls({ activeSlot, currentSlot, queryClient }: ComposerSessionControlsOptions) {
  // App-contributed session controls (contributes.sessionControls). Discovered once;
  // openSessionControl holds the composite `${app}:${id}` key of the open one
  // plus the slot it was opened in, so at most one control popover is mounted
  // at a time, and only against the chat it was opened for.
  const { controls: sessionControls, error: sessionControlsError } = useSessionControls()
  const [openSessionControl, setOpenSessionControl] =
    useState<{ key: string; slot: string } | null>(null)
  const { rect: sessionControlRect, anchorTo: anchorSessionControl } = useAnchoredTriggerRect(
    !!openSessionControl && openSessionControl.slot === activeSlot,
  )
  // Re-poll a control's status when its popover closes: that is when the user
  // has most likely just changed the thing the chip reports. A finished turn
  // re-polls too, from the socket layer (refreshSessionControlStatusesAfterTurn).
  // React Query owns the cache, so this is an invalidation rather than a token
  // the hook watches.
  const refreshSessionControlStatuses = useCallback(() => {
    queryClient.invalidateQueries({ queryKey: [SESSION_CONTROL_STATUS_KEY] })
  }, [queryClient])
  // Drop the open-control state when the chat changes. Correctness does not
  // depend on this effect: the host render is gated on the captured opening
  // slot matching activeSlot, so the committed render after a chat switch
  // mounts nothing against the new session. This only resets the state so the
  // control does not reappear if the user switches back to the original chat.
  useEffect(() => {
    setOpenSessionControl(null)
  }, [activeSlot])
  // Folder names for the session-control context. Shares the sidebar's own
  // ['chat-folders'] cache, so this costs no extra request.
  const { data: chatFoldersRaw, error: chatFoldersError } = useQuery<ChatFolder[]>({
    queryKey: ['chat-folders'],
    // Guard the call, not just its rejection: a partially-mocked `api` (tests,
    // or any future trimmed surface) would throw synchronously here and take
    // the whole chat page down. A folder name is a label — never worth that.
    queryFn: () =>
      typeof api?.chatFolders === 'function' ? api.chatFolders() : Promise.resolve([]),
  })
  // Normalize the shape, not just the absence: a generic fetch mock (or a
  // future payload change) can resolve to a non-array, and `= []` only covers
  // undefined — which crashed the whole chat page on `.find`.
  const chatFolders: ChatFolder[] = Array.isArray(chatFoldersRaw) ? chatFoldersRaw : NO_CHAT_FOLDERS
  // Folder data is usable whenever the cache holds it: a failed background
  // refetch sets `error` but keeps the last good `data`, and the mobile
  // new-chat button must keep resolving against that data.
  const chatFoldersLoaded = chatFoldersRaw !== undefined
  // One create at a time from the mobile new-chat button: the ref blocks a
  // second tap synchronously, the state disables the button until it settles.
  const mobileNewSessionInFlightRef = useRef(false)
  const [mobileNewSessionBusy, setMobileNewSessionBusy] = useState(false)
  // The sidebar's folder sort mode, for the folder-suggestion card's option list:
  // the card draws the same tree the sidebar draws and must list it in the same
  // order. Read here (shared kirocrewConfig query) so the card stays pure. The
  // read's failure travels too, for the one case the sidebar's banner cannot
  // cover: this screen with no sidebar on it (see `sidebarOnScreen` below).
  const { mode: folderSortMode, error: folderSortError } = useFolderSortMode()
  const activeFolderName =
    chatFolders.find(f => f.id === currentSlot?.folder_id)?.name || ''
  // The session IDENTITY, not the display slot. `activeSlot` is the slot id
  // (`chat-2`); the key the rest of the system stores session-scoped state under
  // is `dashboard:<slot>` — the same derivation MobileConnectModal, ChatInput's
  // skill slot and workflows/runModel use. Handing an app the bare slot would
  // key its per-session state on a string nothing else uses, which is precisely
  // the mis-binding this feature exists to remove.
  const sessionControlKey = dashboardSessionKey(activeSlot)
  const { statuses: sessionControlStatuses, error: sessionControlStatusError } =
    useSessionControlStatuses(
      sessionControls,
      sessionControlKey,
      currentSlot?.folder_id || '',
      activeFolderName,
    )
  return {
    sessionControls, sessionControlsError,
    openSessionControl, setOpenSessionControl, sessionControlRect, anchorSessionControl,
    refreshSessionControlStatuses,
    chatFolders, chatFoldersError, chatFoldersLoaded, folderSortMode, folderSortError, activeFolderName,
    mobileNewSessionInFlightRef, mobileNewSessionBusy, setMobileNewSessionBusy,
    sessionControlKey, sessionControlStatuses, sessionControlStatusError,
  }
}

/**
 * The `session` prop a mounted control is handed. `member` names the Bot when
 * the chat is that Bot's own thread -- its display name, read the same way the
 * thread's sidebar row reads it -- so a control can say who the user is talking
 * to rather than guess from the slot slug. Absent in every other chat.
 */
export function sessionControlContext({ sessionKey, currentSlot, folderName, agents }: {
  sessionKey: string
  currentSlot: ChatSlot | undefined
  folderName: string
  agents: readonly { name: string; display_name?: string; selection_kind?: string }[]
}): SessionControlContext {
  const memberName = currentSlot ? memberThreadTitle(currentSlot, agents) : null
  return {
    sessionKey,
    folderId: currentSlot?.folder_id || '',
    folderName,
    cwd: currentSlot?.project || '',
    ...(memberName ? { member: { name: memberName } } : {}),
  }
}

type OpenSessionControl = { key: string; slot: string } | null

/**
 * The composer's chip click: toggles that control's popover, and captures the
 * slot it is opened in so the host mount (`openedSessionControl`) can refuse a
 * slot that has since moved. Shared by the chat page's dock and a pane.
 */
export function sessionControlClickHandler({
  activeSlot, openSessionControl, setOpenSessionControl, anchorSessionControl, refreshSessionControlStatuses,
}: {
  activeSlot: string
  openSessionControl: OpenSessionControl
  setOpenSessionControl: (next: OpenSessionControl) => void
  anchorSessionControl: (rect: DOMRect, trigger?: HTMLElement | null) => void
  refreshSessionControlStatuses: () => void
}) {
  return (key: string, rect: DOMRect, trigger?: HTMLElement) => {
    anchorSessionControl(rect, trigger)
    // Two independent setState calls, not one updater with a side
    // effect: React may run an updater twice (StrictMode does in
    // dev), which would bump the refresh token twice per toggle and
    // fire a redundant status poll.
    if (openSessionControl?.key === key) {
      setOpenSessionControl(null)
      refreshSessionControlStatuses()
    } else {
      setOpenSessionControl({ key, slot: activeSlot })
    }
  }
}

/**
 * The control to mount, or undefined. Gated on the slot the control was opened
 * in: on a chat switch the committed render where activeSlot has already moved
 * would otherwise mount a fresh control (the host keys on session) bound to the
 * NEW chat, and a control that writes per-session state on mount would write to
 * the wrong chat. The clearing effect in `useComposerSessionControls` runs too
 * late to prevent that render -- this gate is the correctness guard.
 */
export function openedSessionControl<C extends { key: string }>(
  sessionControls: readonly C[], openSessionControl: OpenSessionControl, activeSlot: string | null,
): C | undefined {
  return openSessionControl && openSessionControl.slot === activeSlot
    ? sessionControls.find(c => c.key === openSessionControl.key)
    : undefined
}

/**
 * The error behind the "controls unavailable" notice, or null. A folder-list
 * failure counts only when a control exists: it feeds the folder name handed to
 * each control, and with no chips on screen it is not a session-control problem.
 */
export function sessionControlsFailure({ sessionControls, sessionControlsError, sessionControlStatusError, chatFoldersError }: {
  sessionControls: readonly unknown[]
  sessionControlsError: Error | null | undefined
  sessionControlStatusError: Error | null | undefined
  chatFoldersError: Error | null | undefined
}): Error | null {
  return sessionControlsError || sessionControlStatusError
    || (sessionControls.length > 0 ? chatFoldersError : null) || null
}

/** The composer bar's chip model for each control. */
export function useSessionControlChips({ sessionControls, openSessionControl, activeSlot, sessionControlStatuses }: {
  sessionControls: ReturnType<typeof useSessionControls>['controls']
  openSessionControl: { key: string; slot: string } | null
  activeSlot: string | null
  sessionControlStatuses: ReturnType<typeof useSessionControlStatuses>['statuses']
}) {
  return useMemo(() => sessionControls.map(sc => ({
    key: sc.key,
    label: sc.label,
    icon: sc.icon,
    active: openSessionControl?.key === sc.key && openSessionControl.slot === activeSlot,
    state: sessionControlStatuses[sc.key]?.state,
    statusTooltip: sessionControlStatuses[sc.key]?.tooltip,
    detail: sessionControlStatuses[sc.key]?.detail,
  })), [sessionControls, openSessionControl, activeSlot, sessionControlStatuses])
}
