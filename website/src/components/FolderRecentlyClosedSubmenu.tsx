import { useId, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronRight, History } from 'lucide-react'
import { api } from '../api/client'
import { useAppDispatch } from '../store'
import { resumeFromHistory } from '../store/chatSlice'
import { useConnected, useGatewayConnecting } from '../hooks/useConnected'
import { offlineMenuRow, offlineProps } from '../utils/offline'
import { OfflineReasonRow, REASON_ROW_WIDTH } from './OfflineMenuReason'
import ErrorNotice, { ErrorNoticeMenuItem } from './ErrorNotice'
import { fmtRelativeTime } from '../pages/chat/sessionOrder'
import { sessionDisplayTitle } from '../utils/sessionDisplayTitle'
import type { SessionInfo } from '../types'
import { i18nT } from '../i18n/t'
import {
  DropdownMenuSub, DropdownMenuSubTrigger, DropdownMenuSubContent, DropdownMenuItem,
} from './ui/dropdown-menu'
import {
  ContextMenuSub, ContextMenuSubTrigger, ContextMenuSubContent, ContextMenuItem,
} from './ui/context-menu'

/** A History row as the folder query returns it: `closed_at` only while closed. */
type ClosedRow = SessionInfo & { closed_at?: number }

/** How many sessions the submenu lists. */
const RECENTLY_CLOSED_LIMIT = 5

/**
 * A folder menu's "Recently closed" submenu: the sessions filed in exactly this
 * folder that no tab holds, newest close first, read from the History listing
 * when the submenu opens (`GET /api/sessions?folder_id=`), so it survives a
 * reload and reaches sessions older than the loaded History page. A row reopens
 * its session through History's own resume.
 *
 * `variant` picks the Radix family of the hosting menu, as in FolderMoveSubmenu.
 * The item is never disabled by the folder's cached `history_count`: no close
 * refreshes that count, so it can read 0 for a folder that has just gained a
 * closed session. The read on open decides, and an empty list shows a disabled
 * "No recently closed sessions" row.
 */
export default function FolderRecentlyClosedSubmenu({ folderId, variant, testId }: {
  readonly folderId: string
  readonly variant: 'dropdown' | 'context'
  readonly testId: string
}) {
  const connected = useConnected()
  const connecting = useGatewayConnecting()
  const dispatch = useAppDispatch()
  const errorId = useId()
  const [open, setOpen] = useState(false)
  const query = useQuery({
    queryKey: ['folder-recently-closed', folderId],
    queryFn: () => api.sessions(RECENTLY_CLOSED_LIMIT, 0, false, true, true, folderId) as Promise<{ sessions: ClosedRow[] }>,
    enabled: open && connected,
    // A close or a resume elsewhere changes the list, so each opening reads it
    // afresh rather than showing a list from an earlier opening.
    staleTime: 0,
    gcTime: 0,
  })
  const Sub = variant === 'context' ? ContextMenuSub : DropdownMenuSub
  const SubTrigger = variant === 'context' ? ContextMenuSubTrigger : DropdownMenuSubTrigger
  const SubContent = variant === 'context' ? ContextMenuSubContent : DropdownMenuSubContent
  const Item = variant === 'context' ? ContextMenuItem : DropdownMenuItem
  const label = i18nT('pages.chatSidebar.recently_closed')
  const noneLabel = i18nT('pages.chatSidebar.no_recently_closed')
  const verb = i18nT('utils.offline.resume_sessions')

  const rows = query.data?.sessions ?? []
  const loadFailed = query.isError ? i18nT('components.jobLogsView.failed_to_load_history') : null
  return (
    <Sub open={open} onOpenChange={setOpen}>
      <SubTrigger data-testid={testId} className={connected ? undefined : 'text-muted opacity-40'} {...offlineProps(connected, verb, label, connecting)}>
        <History size={13} className="shrink-0 text-muted" />
        <span className="flex-1">{label}</span>
        <ChevronRight size={12} className="text-muted" />
      </SubTrigger>
      <SubContent className="min-w-[200px] max-w-[320px]" data-testid={`${testId}-list`}>
        {!connected && <OfflineReasonRow testId={`${testId}-offline`} className={`${REASON_ROW_WIDTH} px-2 py-1`} message={connecting ? i18nT('app.gateway_connecting') : i18nT('utils.offline.gateway_offline_reconnect', { action: verb })} />}
        {connected && query.isPending && <Item disabled>{i18nT('components.chatHistorySearch.loading')}</Item>}
        {connected && loadFailed && (
          <>
            <div className="max-w-[300px] px-2 py-1.5"><ErrorNotice id={errorId} variant="inline" message={loadFailed} /></div>
            <ErrorNoticeMenuItem Item={Item} message={loadFailed} describedBy={errorId} />
          </>
        )}
        {connected && query.isSuccess && rows.length === 0 && <Item disabled data-testid={`${testId}-none`}>{noneLabel}</Item>}
        {connected && rows.map(s => {
          const title = sessionDisplayTitle(s)
          return (
            <Item key={s.key} title={title} data-testid={`${testId}-row`}
              {...offlineMenuRow(connected, verb, title, () => { dispatch(resumeFromHistory({ key: s.key, title: s.title || s.key })) })}>
              <span className="truncate flex-1">{title}</span>
              <span className="ml-3 shrink-0 text-[11px] text-muted tabular-nums">{fmtRelativeTime(s.closed_at ?? s.modified)}</span>
            </Item>
          )
        })}
      </SubContent>
    </Sub>
  )
}
