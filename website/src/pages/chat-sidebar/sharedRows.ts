/** What people share through a Kiro Crew Server, as this sidebar lists it.
 *
 *  A chat someone else shared, and a teammate's chat in a folder you share, is an
 *  ordinary session row: it is filtered, sorted, dated and searched with the rest.
 *  It has no slot here until it is opened, so it is built as a foreign row
 *  (`peer_id`), which withholds every local-only affordance, and carries `shared`,
 *  which says where it lives. Opening one makes a chat of yours in that session,
 *  copies in what was said so far, and from then on that chat's own row stands for it.
 *
 *  A folder someone else shared is drawn as a folder (`sharedFolderBlocks`), holding
 *  its chats and the ones you opened from it. */
import { useCallback, useMemo, useRef, useState } from 'react'
import { useMutation, useQueries, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { api, type ConnectedServerFolder, type ConnectedServerFolderSession } from '../../api/client'
import type { JoinedSession, TeammateChats } from '../../api/client/instances'
import { SHARES_KEY, useSharing } from '../../components/ShareDialog'
import { connectedServerErrorCode, connectedServerRefusalText, useConnectedServers } from '../../hooks/useConnectedServers'
import { createChatForView, showCreatedChat } from '../../lib/createdChatView'
import { useAppDispatch, useAppStore } from '../../store'
import { refreshSlot } from '../../store/chatSlice'
import type { ChatFolder } from '../../types'
import { useCollapsedCrews } from './CrewGroups'
import { SHARED_FOLDER_COLLAPSED_LS_KEY } from './persistence'
import { foldersKey, placeSharedChat } from './placeSharedChat'
import type { Slot } from './types'

/** As often as the gateway reads teammates' turns (`incoming.POLL_SECONDS`). */
const TEAMMATES_REFRESH_MS = 15_000
const REFRESH_MS = 30_000

const TEAMMATE_CHATS_KEY = [...SHARES_KEY, 'chats'] as const

const SHARED_PREFIX = 'shared:'
/** The sidebar's id for a folder someone else shared; no local folder id has this shape. */
export const sharedFolderRowId = (serverId: string, folderId: string) => `${SHARED_PREFIX}${serverId}:${folderId}`
export const isSharedFolderRowId = (id: string | undefined) => !!id && id.startsWith(SHARED_PREFIX)

/** A folder someone else shared with you. */
export interface SharedFolderRow {
  id: string
  serverId: string
  folder: ConnectedServerFolder
  /** Its chats could not be read: why. */
  failure: string | null
}

const personName = (p: { name: string; email: string }) => p.name || p.email

function sharedRow(serverId: string, folderId: string, session: ConnectedServerFolderSession, title: string, container?: string): Slot {
  const key = `${SHARED_PREFIX}${serverId}:${session.id}`
  const by = personName(session.created_by)
  return {
    key,
    row_identity: key,
    peer_id: `${SHARED_PREFIX}${serverId}`,
    peer_name: by,
    title: title || by,
    running: false,
    messages: session.turns,
    ...(session.last_active_at > 0 ? { last_turn_ts: new Date(session.last_active_at * 1000).toISOString() } : {}),
    shared: { serverId, folderId, sessionId: session.id, title, by, container },
  }
}

const NO_SERVERS: string[] = []
const NO_SHARES: ReadonlySet<string> = new Set()
const NO_TEAMMATES: Record<string, TeammateChats> = {}

/** Module-level, so react-query keeps one combined answer while nothing in it changed. */
const listsOf = (results: UseQueryResult<{ folders: ConnectedServerFolder[] }>[]) => results.map(r => r.data?.folders ?? null)
const sessionsOf = (results: UseQueryResult<{ sessions: ConnectedServerFolderSession[] }>[]) =>
  results.map(r => ({ sessions: r.data?.sessions ?? null, failed: r.isError && !r.data ? connectedServerErrorCode(r.error) : null }))

/** Every shared chat and folder the sidebar draws. `slots` is every chat open here. */
export function useSharedRows({ slots, folders, onSelectSlot }: {
  slots: readonly Slot[]
  folders: readonly ChatFolder[]
  onSelectSlot?: (key: string) => void
}) {
  const queryClient = useQueryClient()
  const sharing = useSharing(REFRESH_MS)
  const { servers } = useConnectedServers(sharing.available)
  const signedIn = useMemo(
    () => (sharing.available ? servers.filter(s => s.signedIn).map(s => s.id) : NO_SERVERS),
    [sharing.available, servers])
  const lists = useQueries({
    queries: signedIn.map(id => ({
      queryKey: foldersKey(id), queryFn: () => api.connectedServerFolders(id), staleTime: REFRESH_MS, refetchInterval: REFRESH_MS,
    })),
    combine: listsOf,
  })
  const others = useMemo(
    () => signedIn.flatMap((serverId, i) => (lists[i] ?? []).filter(f => !f.mine).map(folder => ({ serverId, folder }))),
    [signedIn, lists])
  const otherFolders = useMemo(() => others.filter(o => !o.folder.session), [others])
  const sessions = useQueries({
    queries: otherFolders.map(({ serverId, folder }) => ({
      queryKey: [...foldersKey(serverId), folder.id, 'sessions'],
      queryFn: () => api.connectedServerFolderSessions(serverId, folder.id),
      staleTime: REFRESH_MS,
      refetchInterval: REFRESH_MS,
    })),
    combine: sessionsOf,
  })
  const sharesFolders = sharing.available && sharing.folders.size > 0
  const teammates = useQuery({
    queryKey: TEAMMATE_CHATS_KEY,
    queryFn: () => api.connectedServerTeammateChats(),
    enabled: sharesFolders,
    retry: false,
    refetchInterval: TEAMMATES_REFRESH_MS,
  })
  const teammateFolders = (sharesFolders && teammates.data?.folders) || NO_TEAMMATES

  // A chat just opened from here, until the gateway's own links name it: a new
  // chat in a shared folder joins a session only on its first turn.
  const [placed, setPlaced] = useState<Readonly<Record<string, JoinedSession>>>({})
  const joined = useMemo(() => {
    const open = new Map<string, JoinedSession>()
    if (!sharing.available) return open
    for (const s of slots) {
      const link = sharing.joined[s.key] ?? placed[s.key]
      if (link) open.set(s.key, link)
    }
    return open
  }, [slots, sharing.available, sharing.joined, placed])

  // By value: `joined` is new on every slot frame, and new rows would redraw the list.
  const openedIds = [...joined.values()].map(link => link.session).sort().join('\n')
  const rows = useMemo(() => {
    const opened = new Set(openedIds.split('\n'))
    const out: Slot[] = []
    const add = (serverId: string, folderId: string, session: ConnectedServerFolderSession, title: string, container?: string) => {
      if (!opened.has(session.id)) out.push(sharedRow(serverId, folderId, session, title, container))
    }
    for (const { serverId, folder } of others) if (folder.session) add(serverId, folder.id, folder.session, folder.name)
    otherFolders.forEach(({ serverId, folder }, i) => {
      for (const s of sessions[i]?.sessions ?? []) add(serverId, folder.id, s, s.title, sharedFolderRowId(serverId, folder.id))
    })
    for (const [localId, chats] of Object.entries(teammateFolders)) {
      for (const s of chats.sessions) add(chats.serverId, chats.folderId, s, s.title, localId)
    }
    return out
  }, [openedIds, others, otherFolders, sessions, teammateFolders])

  const sharedFolders = useMemo<SharedFolderRow[]>(() => otherFolders.map(({ serverId, folder }, i) => ({
    id: sharedFolderRowId(serverId, folder.id), serverId, folder,
    failure: sessions[i]?.failed != null ? connectedServerRefusalText(sessions[i].failed) : null,
  })), [otherFolders, sessions])

  /** Open chat -> the shared folder it was opened from, for the ones filed in no folder of yours. */
  const sharedFolderOf = useMemo(() => {
    const drawn = new Set(sharedFolders.map(f => f.id))
    const out = new Map<string, string>()
    for (const [key, link] of joined) {
      const id = sharedFolderRowId(link.server, link.folder)
      if (drawn.has(id)) out.set(key, id)
    }
    return out
  }, [joined, sharedFolders])

  /** The open chats other people can read: shared on their own, in a folder you
   *  share (or under one), or opened from what someone shared with you. */
  const sharedChats = useMemo<ReadonlySet<string>>(() => {
    if (!sharing.available) return NO_SHARES
    const parents = new Map(folders.map(f => [f.id, f.parent_id]))
    const inSharedFolder = (id: string | undefined) => {
      const seen = new Set<string>()
      for (let at = id; at && !seen.has(at); at = parents.get(at) || undefined) {
        if (sharing.folders.has(at)) return true
        seen.add(at)
      }
      return false
    }
    return new Set(slots
      .filter(s => s.memory_mode !== 'incognito' && s.memory_mode !== 'temporary')
      .filter(s => sharing.sessions.has(s.key) || joined.has(s.key) || inSharedFolder(s.folder_id))
      .map(s => s.key))
  }, [sharing.available, sharing.sessions, sharing.folders, slots, joined, folders])

  const dispatch = useAppDispatch()
  const store = useAppStore()
  const navigate = useNavigate()
  const open = useMutation({
    mutationFn: async ({ serverId, folderId, session, title, localFolderId }: { serverId: string; folderId: string; session?: string; title?: string; localFolderId?: string }) => {
      const view = await createChatForView(dispatch, store.getState, { defaultFolder: false, folder_id: localFolderId })
      const { key } = view.slot
      setPlaced(prev => ({ ...prev, [key]: { server: serverId, folder: folderId, session: session ?? '' } }))
      try {
        await placeSharedChat(queryClient, key, serverId, folderId, session)
        if (session) {
          // The chat carries the shared session's name; one not named yet gets it later.
          if (title) await api.renameSlot(key, title)
          const { added } = await api.connectedServerCatchUp(serverId, folderId, session, key)
          if (added || title) void dispatch(refreshSlot(key))
        }
      } catch (err) {
        setPlaced(({ [key]: _failed, ...rest }) => rest)
        throw err
      }
      if (showCreatedChat(view, route => { navigate(route); return true }) && store.getState().chat.activeSlot === key) onSelectSlot?.(key)
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: SHARES_KEY }),
  })
  const { mutate, isPending, reset } = open
  // Read when a row is clicked, so `openRow` keeps one identity for every row's actions.
  const latest = useRef({ rows, isPending })
  latest.current = { rows, isPending }
  /** Open a shared row's chat; false when `key` names no shared row. */
  const openRow = useCallback((key: string): boolean => {
    const row = latest.current.rows.find(r => r.key === key)
    if (!row?.shared) return false
    const { serverId, folderId, sessionId, title, container } = row.shared
    if (!latest.current.isPending) {
      mutate({ serverId, folderId, session: sessionId, title, localFolderId: isSharedFolderRowId(container) ? undefined : container })
    }
    return true
  }, [mutate])
  const newChatIn = useCallback((row: SharedFolderRow) => {
    if (!isPending) mutate({ serverId: row.serverId, folderId: row.folder.id })
  }, [isPending, mutate])

  const [collapsed, toggleCollapsed, expand] = useCollapsedCrews(SHARED_FOLDER_COLLAPSED_LS_KEY)
  return {
    rows, sharedFolders, sharedFolderOf, sharedChats,
    /** Your folders that people can read. */
    sharedLocalFolders: sharing.available ? sharing.folders : NO_SHARES,
    /** Your folders that hold a teammate's chat. */
    teammateFolders,
    openRow, newChatIn, opening: isPending,
    openError: open.error ? connectedServerRefusalText(connectedServerErrorCode(open.error)) : null, clearOpenError: reset,
    collapsed, toggleCollapsed, expand,
  }
}
