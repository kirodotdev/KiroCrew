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
 * An open crew room re-reads every `CREW_ROOM_REFRESH_MS` while it is on screen,
 * the page is visible and no crew's dashboard covers it, and once after each
 * post: at once while it is on screen and no crew's dashboard covers it, the
 * browser tab hidden or not, else when it is next shown. Each crew's room list
 * re-reads every `CREW_ROOMS_REFRESH_MS` the same way, and after a post in one
 * of its rooms. A crew's dashboard in front hides this page without
 * unmounting it (`localCovered`). A failed read stops that poll, since most
 * failures journal a dashboard-wide error report that would otherwise be filed
 * once per interval.
 * The poll goes on through exactly the answers `crewPeerRooms` does not journal:
 * the hub's `503 proxy_peer_not_connected` while its tunnel to the crew is down or
 * being rebuilt, its `503 proxy_peer_restarting` while it restarts the crew, and
 * the crew's own `503 channels_unavailable` while it boots. All end on their own,
 * so a room comes back after each. A stopped poll is asked again when the window
 * regains focus (a person coming back), and a room read also when the person
 * opens another room and comes back.
 * The dashboard socket's channel events are this gateway's own rooms, so they
 * never touch a crew room.
 */
import { useCallback, useEffect, useRef, useSyncExternalStore } from 'react'
import { useMutation, useMutationState, useQueries, useQuery, useQueryClient } from '@tanstack/react-query'
import { MessageSquare, Server } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { api, isCrewRoomPollRoutine, type InstanceView } from '../../api/client'
import { isCrewUnreachable } from '../../api/apiError'
import { fmtNumber } from '../../i18n/format'
import { mergeRecoveredDraft } from '../../utils/chatDrafts'
import { isEmbeddedPane } from '../../lib/embedded'
import { registerModuleStateReset } from '../../lib/moduleStateReset'
import { useAppSelector } from '../../store'
import { localCovered, type WarmConn } from '../../store/instancesSlice'
import { useRemoteCrewChat } from '../../hooks/usePreviewFlag'
import { useSelectInstance } from '../../hooks/useSelectInstance'
import { visibleInstanceTabs } from '../../components/InstanceTabBar'
import { crewBadge } from '../../hooks/useInstanceSessions'
import ErrorNotice from '../../components/ErrorNotice'
import ListDetailBack from '../../components/ListDetailBack'
import { Btn, EmptyState } from '../../components/ui'
import { PeerContentCtx } from '../../components/markdown/contexts'
import { ChannelListItem, MentionInput, MessageBubble, mapChannel, type Channel } from '../ChannelPage'
import { resolveMentions } from './mentions'

/** How often an open crew room re-reads while the page is visible and no crew's dashboard covers it. */
export const CREW_ROOM_REFRESH_MS = 5_000

/** How often each crew's room list re-reads while the page is visible and no crew's dashboard covers it. */
export const CREW_ROOMS_REFRESH_MS = 30_000

/** The crew's own cut: `api_channel_post` keeps this many characters and answers success. */
export const CREW_ROOM_POST_MAX = 10_000

/** How far above the bottom a reader can be and still count as at the bottom: the crew chat window's slack. */
const FOLLOW_BOTTOM_SLACK_PX = 48

/** A poll every `ms` that stops once a read has failed with an answer that journaled (see the header). */
const pollUntilFailed = (ms: number) => (query: { state: { status: string; error: unknown } }): number | false =>
  query.state.status === 'error' && !isCrewRoomPollRoutine(query.state.error) ? false : ms

/** One crew room the person opened: the crew it lives on and the room's id. */
export interface CrewRoomRef {
  crewId: string
  roomId: string
}

/** Stable empty fallback for partial (test) stores. */
const EMPTY_WARM: Record<string, WarmConn> = {}

const errorText = (err: unknown) => (err instanceof Error ? err.message : '')

const roomPath = (roomId: string) => 'api/channels/' + encodeURIComponent(roomId)

const isText = (v: unknown) => typeof v === 'string'

/**
 * Each crew room's unsent text, by crew and room. Here and not in the page:
 * leaving Channels unmounts the page, while a post's answer (and its failure
 * notice) outlives it in the query client, so a failed post's text must outlive
 * it too. In memory until the dashboard reloads, never written to storage.
 */
const crewDrafts = new Map<string, string>()
const draftListeners = new Set<() => void>()
registerModuleStateReset(() => crewDrafts.clear())

function subscribeDrafts(cb: () => void): () => void {
  draftListeners.add(cb)
  return () => { draftListeners.delete(cb) }
}

/** The one writer: the next text from the stored one; an empty one drops the entry. */
function setCrewDraft(key: string, update: (current: string) => string): void {
  const next = update(crewDrafts.get(key) ?? '')
  if (next === '') crewDrafts.delete(key)
  else crewDrafts.set(key, next)
  for (const cb of draftListeners) cb()
}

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
  // No list read under a crew's dashboard. Not in `useRoomCrews`, whose empty
  // list would close the open room.
  const covered = useAppSelector(localCovered)
  const reads = useQueries({
    queries: crews.map(crew => ({
      queryKey: ['instances', 'crew-rooms', crew.id],
      queryFn: async () => ((await api.crewPeerRooms(crew.id, 'api/channels')) as { channels?: unknown[] }).channels?.map(peerRoom) ?? [],
      enabled: !covered && crew.status?.state === 'connected',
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
                  onClick={() => onOpen({ crewId: crew.id, roomId: room.id })} />
              </div>
            ))}
          </section>
        )
      })}
    </>
  )
}

/**
 * One open crew room: its messages and a composer, and nothing else. The room's
 * unsent text is kept in `crewDrafts` by crew and room, so switching rooms or
 * leaving Channels neither drops it nor hands it to another room.
 */
export function CrewRoomPane({ room, shown, isMobile, onBack }: {
  room: CrewRoomRef; shown: boolean; isMobile: boolean; onBack: () => void
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const messagesRef = useRef<HTMLDivElement>(null)
  // Whether the reader is at the list's bottom; a room opens on its newest message.
  const followRef = useRef(true)
  // Mounted only while the room is open, and read only while it is on screen (a
  // narrow layout's Back hides it) and no crew's dashboard covers the page (the
  // app hides it then, never unmounts it); React Query pauses the interval while
  // the page is hidden (`refetchIntervalInBackground` stays off). A failed read
  // stops the interval (an answer the parser does not journal excepted), so a
  // crew that went down files one error report, not one per interval; the finite
  // staleTime lets a window focus ask once more.
  const covered = useAppSelector(localCovered)
  // On screen: not behind a narrow layout's Back, with no crew's dashboard in front.
  const visible = shown && !covered
  const roomKey = ['instances', 'crew-room', room.crewId, room.roomId]
  const postKey = ['instances', 'crew-room-post', room.crewId, room.roomId]
  // This room's entry in `crewDrafts`, redrawn on every write to it.
  const draftKey = JSON.stringify([room.crewId, room.roomId])
  const readDraft = useCallback(() => crewDrafts.get(draftKey) ?? '', [draftKey])
  const draft = useSyncExternalStore(subscribeDrafts, readDraft, readDraft)
  const onDraft = (update: (current: string) => string) => setCrewDraft(draftKey, update)
  const roomQuery = useQuery({
    queryKey: roomKey,
    queryFn: async (): Promise<Channel> => peerRoom(await api.crewPeerRooms(room.crewId, roomPath(room.roomId))),
    enabled: visible,
    staleTime: CREW_ROOM_REFRESH_MS,
    refetchInterval: pollUntilFailed(CREW_ROOM_REFRESH_MS),
    refetchIntervalInBackground: false,
    retry: false,
  })
  const channel = roomQuery.data
  const post = useMutation({
    mutationKey: postKey,
    // The local composer's body: the text, and the members it names with `@role`.
    mutationFn: (sent: string) => {
      const text = sent.trim()
      const mention = resolveMentions(text, channel?.agents ?? [])
      return api.crewPeerPost(room.crewId, roomPath(room.roomId) + '/messages', { content: text, mention: mention.length ? mention : undefined })
    },
    onSuccess: () => {
      // The person's own post comes into view wherever they were reading: at
      // once, if a poll already brought it, and when its re-read lands.
      followRef.current = true
      const el = messagesRef.current
      el?.scrollTo({ top: el.scrollHeight })
      // Not `refetch()`, which ignores `enabled`: a room hidden or covered by now
      // re-reads when it is next shown.
      void queryClient.invalidateQueries({ queryKey: roomKey, exact: true })
      // Re-read the crew's room list so its row reflects the post.
      void queryClient.invalidateQueries({ queryKey: ['instances', 'crew-rooms', room.crewId] })
    },
    // The failed post's draft, as it was typed, goes back into this room's entry
    // in `crewDrafts` beside anything typed since: `onDraft` writes this room's
    // entry even if another room is open by now or Channels was left, and a pane
    // showing this room redraws at once.
    onError: (_err, sent) => onDraft(current => mergeRecoveredDraft(current, sent)),
  })
  // The latest post, read from the cache and not from this mount's `post`: a room
  // switch remounts the pane while its post is in flight, and that post's answer
  // lands in the cache, so a send that failed meanwhile still shows here.
  const lastPost = useMutationState({ filters: { mutationKey: postKey }, select: m => m.state }).at(-1)
  const posting = lastPost?.status === 'pending'
  const postError = lastPost?.status === 'error' ? lastPost.error : null
  // In code points, as the crew's Python cut counts.
  const tooLong = [...draft.trim()].length > CREW_ROOM_POST_MAX
  // Not before the first read: its roster is what `@role` mentions resolve against.
  const send = () => {
    const text = draft.trim()
    if (!text || tooLong || posting || !channel) return
    // Cleared at dispatch so text typed while the post is in flight is never
    // wiped by its success; a failure puts the draft back as it was typed. The
    // post itself is the draft trimmed.
    onDraft(() => '')
    post.mutate(draft)
  }
  const crews = useRoomCrews()
  const { selectInstance } = useSelectInstance(crews)
  // Read by id on every render, so a crew renamed while its room is open shows its new name.
  const crewName = crews.find(c => c.id === room.crewId)?.name ?? ''
  // An unreachable crew gets one plain line and a way to its dashboard, as its chat window does.
  const unreachableLine = t('pages.chat.crewWindow.unreachable', { name: crewName })
  const openCrew = (
    <Btn onClick={() => selectInstance(room.crewId)} className="max-w-full text-left [overflow-wrap:anywhere]">
      {t('pages.chat.crewWindow.open_crew_dashboard', { name: crewName })}
    </Btn>
  )
  const readDown = roomQuery.isError && isCrewUnreachable(roomQuery.error)
  const postDown = isCrewUnreachable(postError)

  const messages = channel?.messages ?? []
  // A full read window keeps its count when a post lands, so follow the last id.
  const lastId = messages[messages.length - 1]?.id
  // The list follows new messages only while the reader is at its bottom (within
  // the slack); a reader scrolled up to older messages stays put. Instant, so its
  // own scroll event measures the bottom. It catches up when the pane is shown
  // again (a narrow layout's Back, a crew's dashboard in front), since a hidden
  // list has no height to scroll. A read or post notice takes height from the
  // list, so it follows when one shows too.
  const noteScroll = () => {
    const el = messagesRef.current
    if (el) followRef.current = el.scrollHeight - el.scrollTop - el.clientHeight <= FOLLOW_BOTTOM_SLACK_PX
  }
  const readFailed = roomQuery.isError
  const postFailed = postError !== null
  useEffect(() => {
    const el = messagesRef.current
    if (el && visible && followRef.current) el.scrollTo({ top: el.scrollHeight })
  }, [lastId, room.roomId, visible, readFailed, postFailed])

  // An approval, top level or a thread reply, is answered on its crew.
  const approvalHint = (msg: Channel['messages'][number]) => msg.msgType === 'approval' && (
    <div className="pl-14 pr-3 pb-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px] text-muted" data-testid="crew-room-approval-hint">
      <span>{t('pages.channelPage.crew_room_approval_hint', { crew: crewName })}</span>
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
          <span className="truncate">{crewName}</span>
        </span>
      </div>
      {/* No hand-off: the unsent message text (`crewDrafts`) */}
      <ErrorNotice
        // A failure with no words of its own is named once, as the message.
        title={!readDown && errorText(roomQuery.error) ? t('pages.channelPage.failed_to_load_channel') : undefined}
        message={!roomQuery.isError ? null : readDown ? unreachableLine : errorText(roomQuery.error) || t('pages.channelPage.failed_to_load_channel')}
        footer={readDown ? openCrew : undefined}
        // Only the block variant shows a footer.
        variant={readDown ? 'block' : 'inline'}
        // Above the list, which sits at its newest message, so it stays in view.
        className="mx-4 mt-3"
        testId="crew-room-error"
      />
      <div ref={messagesRef} data-testid="crew-room-messages" onScroll={noteScroll} className={`flex-1 overflow-y-auto py-3 space-y-1 ${isMobile ? 'px-0' : 'px-2'}`}>
        {roomQuery.isSuccess && messages.length === 0 && <EmptyState icon={<MessageSquare className="lucide-inline" />} title={t('pages.chat.crewWindow.empty')} />}
        {/* Every message here is the crew's text: nothing in it reads from or
            acts on THIS machine (code, files, links, widgets). */}
        <PeerContentCtx.Provider value={true}>
          {messages.map(msg => (
            <div key={msg.id}>
              <MessageBubble msg={msg} agents={channel?.agents ?? []} />
              {approvalHint(msg)}
            </div>
          ))}
        </PeerContentCtx.Provider>
      </div>
      <div className="border-t border-border px-4 py-3">
        {/* No hand-off: the unsent message text (`crewDrafts`) */}
        <ErrorNotice
          title={!postDown && errorText(postError) ? t('pages.channelPage.failed_to_send_message') : undefined}
          message={!postError ? null : postDown ? unreachableLine : errorText(postError) || t('pages.channelPage.failed_to_send_message')}
          footer={postDown ? openCrew : undefined}
          // Off the cache, where `lastPost` reads the error.
          onDismiss={() => {
            const cache = queryClient.getMutationCache()
            for (const m of cache.findAll({ mutationKey: postKey, status: 'error' })) cache.remove(m)
          }}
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
