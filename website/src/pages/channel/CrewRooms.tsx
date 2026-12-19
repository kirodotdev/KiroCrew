/**
 * The Channels page's rooms on the user's connected crews (#52817), behind the
 * "Chat on a crew" preview: below the local room list and never mixed into it,
 * one section per crew the switcher has a tab for, under that crew's name — the
 * crews the Bots page groups its other-crew bots by (`OtherCrewsBots`).
 *
 * A crew's rooms are read through the hub's owner-only proxy, which forwards
 * exactly three room routes: the list (`GET api/channels`), one room's read
 * (`GET api/channels/<id>`) and a post (`POST api/channels/<id>/messages`).
 * Nothing else a room offers locally is offered here — closing it, member
 * changes, listen modes, wake, clearing context, answering an approval, threads
 * — since the proxy refuses those and they stay on the crew's own tab.
 *
 * An open crew room re-reads every `CREW_ROOM_REFRESH_MS` while it is on screen
 * and the page is visible, and once right after each post; each crew's room list
 * re-reads every `CREW_ROOMS_REFRESH_MS` the same way, and after a post in one
 * of its rooms. A failed read stops that poll, since most failures journal a
 * dashboard-wide error report that would otherwise be filed once per interval.
 * The exception is the hub's `503 proxy_peer_restarting` while it restarts the
 * crew, which `crewPeerRooms` does not journal and the restart ends: the poll
 * goes on, so a room comes back after it. A stopped poll is asked again when the
 * window regains focus (a person coming back), and a room read also when the
 * person opens another room and comes back.
 * The dashboard socket's channel events are this gateway's own rooms, so they
 * never touch a crew room.
 */
import { useEffect, useRef } from 'react'
import { useIsMutating, useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query'
import { MessageSquare, Server } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { api, type InstanceView } from '../../api/client'
import { ApiError, apiErrorCode, isCrewUnreachable } from '../../api/apiError'
import { fmtNumber } from '../../i18n/format'
import { isEmbeddedPane } from '../../lib/embedded'
import { useAppSelector } from '../../store'
import type { WarmConn } from '../../store/instancesSlice'
import { useRemoteCrewChat } from '../../hooks/usePreviewFlag'
import { useSelectInstance } from '../../hooks/useSelectInstance'
import { visibleInstanceTabs } from '../../components/InstanceTabBar'
import { crewBadge } from '../../hooks/useInstanceSessions'
import ErrorNotice from '../../components/ErrorNotice'
import ListDetailBack from '../../components/ListDetailBack'
import { Btn, EmptyState } from '../../components/ui'
import { ChannelListItem, MentionInput, MessageBubble, mapChannel, type Channel } from '../ChannelPage'

/** How often an open crew room re-reads while the page is visible. */
export const CREW_ROOM_REFRESH_MS = 5_000

/** How often each crew's room list re-reads while the page is visible. */
export const CREW_ROOMS_REFRESH_MS = 30_000

/** The crew's own cut: `api_channel_post` keeps this many characters and answers success. */
export const CREW_ROOM_POST_MAX = 10_000

/** The hub's answer while it restarts the crew, which the restart ends (see the header). */
const isRestarting = (e: unknown) =>
  e instanceof ApiError && e.status === 503 && apiErrorCode(e) === 'proxy_peer_restarting'

/** A poll every `ms` that stops once a read has failed, a restart excepted (see the header). */
const pollUntilFailed = (ms: number) => (query: { state: { status: string; error: unknown } }): number | false =>
  query.state.status === 'error' && !isRestarting(query.state.error) ? false : ms

/** One crew room the person opened: the crew it lives on and the room's id. */
export interface CrewRoomRef {
  crewId: string
  crewName: string
  roomId: string
}

/** Stable empty fallback for partial (test) stores. */
const EMPTY_WARM: Record<string, WarmConn> = {}

const errorText = (err: unknown) => (err instanceof Error ? err.message : '')

const roomPath = (roomId: string) => 'api/channels/' + encodeURIComponent(roomId)

const isText = (v: unknown) => typeof v === 'string'

/** `mapChannel` for a peer's record, refused (an empty Error) when a field the
 *  room UI renders as text is not text, which would take the whole page down. */
function peerRoom(raw: unknown): Channel {
  const room = mapChannel(raw)
  const ok = isText(room.topic)
    && room.agents.every(a => isText(a.role) && isText(a.state))
    && room.messages.every(m => isText(m.fromRole) && isText(m.content))
  if (!ok) throw new Error('')
  return room
}

/**
 * The crews whose rooms the page shows: none with the preview off or in an
 * embedded pane. The sections and the page's own empty and open-room states all
 * read this one answer.
 */
export function useRoomCrews(): InstanceView[] {
  const on = useRemoteCrewChat()
  // An embedded crew pane's gateway is not this window's, so its crews are not either.
  const enabled = on && !isEmbeddedPane()
  // The shared ['instances'] cache the switcher already reads on every page.
  const instancesQuery = useQuery({ queryKey: ['instances'], queryFn: () => api.listInstances(), enabled })
  const warm = useAppSelector(s => s.instances?.warm ?? EMPTY_WARM)
  return enabled ? visibleInstanceTabs(instancesQuery.data?.instances ?? [], warm) : []
}

/** The connected crews' room sections, for the bottom of the room list. */
export function CrewRoomSections({ open, onOpen }: { open: CrewRoomRef | null; onOpen: (room: CrewRoomRef) => void }) {
  const { t } = useTranslation()
  const crews = useRoomCrews()
  const reads = useQueries({
    queries: crews.map(crew => ({
      queryKey: ['instances', 'crew-rooms', crew.id],
      queryFn: async () => ((await api.crewPeerRooms(crew.id, 'api/channels')) as { channels?: unknown[] }).channels?.map(peerRoom) ?? [],
      enabled: crew.status?.state === 'connected',
      // The app's default staleTime is Infinity, so the list polls; finite, a
      // remount or focus re-reads it too.
      staleTime: CREW_ROOMS_REFRESH_MS,
      refetchInterval: pollUntilFailed(CREW_ROOMS_REFRESH_MS),
      refetchIntervalInBackground: false,
      retry: false,
    })),
  })
  if (crews.length === 0) return null
  return (
    <>
      {crews.map((crew, i) => {
        const read = reads[i]
        const badge = crewBadge(crew.status?.state)
        // A crew the proxy could not reach gets one plain line, as its chat window does.
        const down = read.isError && isCrewUnreachable(read.error)
        const unreachable = down ? t('pages.chat.crewWindow.unreachable', { name: crew.name }) : t('pages.channelPage.crew_rooms_unreachable')
        // Any other failed read, or a tunnel in error: its cause is the message.
        const why = down ? '' : read.isError ? errorText(read.error) : badge === 'error' ? crew.status?.error || '' : ''
        const failed = read.isError || badge === 'error'
        const offline = !failed && badge !== 'online'
        return (
          <section key={crew.id} aria-label={crew.name} className="mt-3 space-y-1" data-testid="crew-rooms-section" data-crew={crew.id} data-crew-name={crew.name}>
            <div className="flex items-center gap-2 px-3 pt-2 border-t border-border min-w-0">
              <Server size={13} className="lucide-inline shrink-0 text-muted" aria-hidden="true" />
              <span className="text-[13px] font-semibold text-muted truncate min-w-0">{crew.name}</span>
            </div>
            {/* No hand-off: the open room's unsent message text, local (`input`, `threadDrafts`) or crew (`crewDrafts`) */}
            {failed && (
              <ErrorNotice
                variant="inline"
                impact="partial"
                title={why ? unreachable : undefined}
                message={why || unreachable}
                messagePlacement="below"
                testId="crew-rooms-error"
              />
            )}
            {offline && (
              <p className="px-3 text-[13px] text-muted" data-testid="crew-rooms-status">
                {badge === 'reconnecting' ? t('pages.chatSidebar.crew_status_reconnecting') : t('pages.chatSidebar.crew_status_offline')}
              </p>
            )}
            {read.isSuccess && read.data.length === 0 && (
              <p className="px-3 text-[13px] text-muted" data-testid="crew-rooms-empty">{t('pages.channelPage.crew_rooms_empty')}</p>
            )}
            {read.data?.map(room => (
              <div key={room.id} data-testid="crew-room-row">
                <ChannelListItem ch={room} active={open?.crewId === crew.id && open.roomId === room.id}
                  onClick={() => onOpen({ crewId: crew.id, crewName: crew.name, roomId: room.id })} />
              </div>
            ))}
          </section>
        )
      })}
    </>
  )
}

/**
 * One open crew room: its messages and a composer, and nothing else. The page
 * keeps the room's unsent text (`draft`), so switching rooms neither drops it
 * nor hands it to another room.
 */
export function CrewRoomPane({ room, shown, isMobile, onBack, draft, onDraft }: {
  room: CrewRoomRef; shown: boolean; isMobile: boolean; onBack: () => void
  draft: string; onDraft: (update: (current: string) => string) => void
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const messagesRef = useRef<HTMLDivElement>(null)
  // Mounted only while the room is open, and read only while it is on screen (a
  // narrow layout's Back hides it); React Query pauses the interval while
  // the page is hidden (`refetchIntervalInBackground` stays off). A failed read
  // stops the interval (a restart excepted), so a crew that went down files one
  // error report, not one per interval; the finite staleTime lets a window focus
  // ask once more.
  const roomQuery = useQuery({
    queryKey: ['instances', 'crew-room', room.crewId, room.roomId],
    queryFn: async (): Promise<Channel> => peerRoom(await api.crewPeerRooms(room.crewId, roomPath(room.roomId))),
    enabled: shown,
    staleTime: CREW_ROOM_REFRESH_MS,
    refetchInterval: pollUntilFailed(CREW_ROOM_REFRESH_MS),
    refetchIntervalInBackground: false,
    retry: false,
  })
  const channel = roomQuery.data
  const postKey = ['instances', 'crew-room-post', room.crewId, room.roomId]
  const post = useMutation({
    mutationKey: postKey,
    // The local composer's body: the text, and the members it names with `@role`.
    mutationFn: (text: string) => {
      const mention = (channel?.agents ?? []).filter(a => text.toLowerCase().includes('@' + a.role.toLowerCase())).map(a => a.id)
      return api.crewPeerPost(room.crewId, roomPath(room.roomId) + '/messages', { content: text, mention: mention.length ? mention : undefined })
    },
    onSuccess: (_res, sent) => {
      // A draft typed while the post was in flight is not the one that landed;
      // `onDraft` is this room's, even if another room is open by now.
      onDraft(current => (current.trim() === sent ? '' : current))
      void roomQuery.refetch()
      // Re-read the crew's room list so its row reflects the post.
      void queryClient.invalidateQueries({ queryKey: ['instances', 'crew-rooms', room.crewId] })
    },
  })
  // Read from the cache: a room switch remounts the pane while its post is in flight.
  const posting = useIsMutating({ mutationKey: postKey }) > 0
  // In code points, as the crew's Python cut counts.
  const tooLong = [...draft.trim()].length > CREW_ROOM_POST_MAX
  // Not before the first read: its roster is what `@role` mentions resolve against.
  const send = () => {
    const text = draft.trim()
    if (!text || tooLong || posting || !channel) return
    post.mutate(text)
  }
  const { selectInstance } = useSelectInstance(useRoomCrews())
  // An unreachable crew gets one plain line and a way to its dashboard, as its chat window does.
  const unreachableLine = t('pages.chat.crewWindow.unreachable', { name: room.crewName })
  const openCrew = (
    <Btn onClick={() => selectInstance(room.crewId)} className="max-w-full text-left [overflow-wrap:anywhere]">
      {t('pages.chat.crewWindow.open_crew_dashboard', { name: room.crewName })}
    </Btn>
  )
  const readDown = roomQuery.isError && isCrewUnreachable(roomQuery.error)
  const postDown = post.isError && isCrewUnreachable(post.error)

  const messages = channel?.messages ?? []
  // A full read window keeps its count when a post lands, so follow the last id.
  const lastId = messages[messages.length - 1]?.id
  // Scroll the list itself, as the local room does.
  useEffect(() => {
    const el = messagesRef.current
    el?.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })
  }, [lastId, room.roomId])

  // A reply whose parent is older than this read stands on its own.
  const ids = new Set(messages.map(m => m.id))
  const topLevel = messages.filter(m => !m.threadId || !ids.has(m.threadId))
  // An approval, top level or a thread reply, is answered on its crew's own tab.
  const approvalHint = (msg: Channel['messages'][number]) => msg.msgType === 'approval' && (
    <div className="pl-14 pr-3 pb-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px] text-muted" data-testid="crew-room-approval-hint">
      <span>{t('pages.channelPage.crew_room_approval_hint', { crew: room.crewName })}</span>
      {openCrew}
    </div>
  )
  return (
    <div className={`flex-1 flex-col min-w-0 ${shown ? 'flex' : 'hidden'}`} data-testid="crew-room-pane">
      <div className="border-b border-border px-4 py-2.5 flex items-center gap-2 min-w-0">
        {isMobile && <ListDetailBack label={t('pages.channelPage.channels')} onBack={onBack} />}
        <h2 className="text-base font-semibold text-text-strong truncate min-w-16">{channel?.topic ?? ''}</h2>
        <span className="ml-auto flex items-center gap-1.5 text-[13px] text-muted min-w-0 max-w-[50%]">
          <Server size={13} className="lucide-inline shrink-0" aria-hidden="true" />
          <span className="truncate">{room.crewName}</span>
        </span>
      </div>
      <div ref={messagesRef} className={`flex-1 overflow-y-auto py-3 space-y-1 ${isMobile ? 'px-0' : 'px-2'}`}>
        {/* No hand-off: the unsent message text (`crewDrafts`) */}
        <ErrorNotice
          // A failure with no words of its own is named once, as the message.
          title={!readDown && errorText(roomQuery.error) ? t('pages.channelPage.failed_to_load_channel') : undefined}
          message={!roomQuery.isError ? null : readDown ? unreachableLine : errorText(roomQuery.error) || t('pages.channelPage.failed_to_load_channel')}
          footer={readDown ? openCrew : undefined}
          // Only the block variant shows a footer.
          variant={readDown ? 'block' : 'inline'}
          testId="crew-room-error"
        />
        {roomQuery.isSuccess && topLevel.length === 0 && <EmptyState icon={<MessageSquare className="lucide-inline" />} title={t('pages.chat.crewWindow.empty')} />}
        {topLevel.map(msg => (
          <div key={msg.id}>
            <MessageBubble msg={msg} agents={channel?.agents ?? []} />
            {approvalHint(msg)}
            {/* The room read's thread replies, shown under their parent; a crew
                room offers no thread of its own to open or reply in. */}
            {messages.filter(m => m.threadId === msg.id).map(reply => (
              <div key={reply.id} className="ml-8">
                <MessageBubble msg={reply} agents={channel?.agents ?? []} />
                {approvalHint(reply)}
              </div>
            ))}
          </div>
        ))}
      </div>
      <div className="border-t border-border px-4 py-3">
        {/* No hand-off: the unsent message text (`crewDrafts`) */}
        <ErrorNotice
          title={!postDown && errorText(post.error) ? t('pages.channelPage.failed_to_send_message') : undefined}
          message={!post.isError ? null : postDown ? unreachableLine : errorText(post.error) || t('pages.channelPage.failed_to_send_message')}
          footer={postDown ? openCrew : undefined}
          onDismiss={() => post.reset()}
          className="mb-2"
          testId="crew-room-post-error"
        />
        {tooLong && (
          <p className="mb-2 text-[13px] text-muted" data-testid="crew-room-post-too-long">
            {t('pages.channelPage.crew_room_post_too_long', { max: fmtNumber(CREW_ROOM_POST_MAX) })}
          </p>
        )}
        <div className="flex gap-2">
          <MentionInput agents={channel?.agents ?? []} value={draft} onChange={v => onDraft(() => v)} onSend={send} />
          <Btn onClick={send} primary disabled={posting || tooLong || !channel}>{t('pages.channelPage.send')}</Btn>
        </div>
      </div>
    </div>
  )
}
