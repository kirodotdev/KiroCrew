/** Every session on screen with the page: the short list `index.html` asks the gateway for
 *  before the bundle loads (`GET /api/chat/short-list`).
 *
 *  A row names a chat and where it goes, nothing about what it is doing. The socket's list
 *  replaces each one in place, so no row is drawn twice and none has to go. */
import type { QueryClient } from '@tanstack/react-query'
import type { AppDispatch } from './index'
import { store } from './index'
import { fetchSlots, sseSlots, sseSlotsPartial } from './dashboardSlice'
import { applyShortList, shortListComing, shortListSettled } from './dashboard/shortList'
import { api } from '../api/client'
import { pendingRefresh, waitForRefresh } from '../api/refreshOnce'
import { noteSessionExpiredResponse } from '../api/sessionExpirySignal'
import { isLookPreviewFrame } from '../utils/lookPreview'
import { lookPreviewSlots } from '../utils/lookPreviewFixtures'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { afterPaint, notePageDrawn } from '../lib/pageDrawn'
import type { ChatFolder, ChatSlot } from '../types'

/** A row as sent: every field at its default is left out. */
type ShortRow = Partial<ChatSlot> & { key: string }

interface ShortList {
  rows: ShortRow[]
  folders: ChatFolder[]
  /** The gateway may bring back chats this list does not name. */
  partial: boolean
  /** It is short of the older chats, which the next list has. */
  more?: boolean
  /** The gateway gave it while it was still loading itself. */
  early?: boolean
}

type EarlyWindow = Window & { __mcShortList?: Promise<Response> }

/** How long the page waits for the socket's first list before it reads one over HTTP. */
export const SLOT_LIST_FALLBACK_MS = 8_000

/** How long the few chats a restoring gateway has back wait for the short list, so that all
 *  of them show at once. The first start after an update makes that list from the chats
 *  themselves, which takes seconds with a thousand of them. */
export const PARTIAL_LIST_HOLD_MS = 4_000

/** What a request for the list came to. `unreached`: no gateway answered it. `renewed`: the
 *  sign-in had run out, and this is what the list comes to once it is renewed. */
type Answer = ShortList | null | 'unreached' | { renewed: Promise<Answer> }

let reply: Promise<Answer> | null = null
/** Asks for the list once more. Set while the last request for it found no gateway. */
let askAgain: (() => void) | null = null
/** Asks for the chats a list left out to be there sooner. */
let askForRest: (() => void) | null = null
let holdTimer: ReturnType<typeof setTimeout> | undefined
registerModuleStateReset(() => {
  reply = null
  askAgain = null
  askForRest = null
  clearTimeout(holdTimer)
  holdTimer = undefined
})

const isShortList = (body: unknown): body is ShortList => {
  const list = body as Partial<ShortList> | null
  return !!list && Array.isArray(list.rows) && Array.isArray(list.folders)
}

/** What *asked* came to. With *renew*, a request the gateway refused because the sign-in had
 *  run out is asked once more, as soon as the client has renewed it. */
const read = (asked: Promise<Response>, renew = false): Promise<Answer> => asked.then(async response => {
  try {
    if (noteSessionExpiredResponse(response) && renew) return { renewed: askOnceRenewed() }
    const body: unknown = response.ok ? await response.json() : null
    return isShortList(body) ? { ...body, early: response.headers.get('X-Crew-Start') === '1' } : null
  } catch { return null }
}, () => 'unreached' as const)

async function askOnceRenewed(): Promise<Answer> {
  const renewal = pendingRefresh()
  return renewal && (await waitForRefresh(renewal))?.ok ? read(api.chatShortList()) : null
}

/** The early answer, read once however often the shell mounts; null without one. */
function earlyShortList(): Promise<Answer> | null {
  const page = window as EarlyWindow
  if (page.__mcShortList) {
    reply = read(page.__mcShortList, true)
    page.__mcShortList = undefined
  }
  return reply
}

/** Read the list over HTTP unless the page's socket has sent one, or the short one is on its way. */
function readUnsentList(dispatch: AppDispatch): void {
  const { connected, shortList, slotsAwaitSocketList, slotsGeneration } = store.getState().dashboard
  if (shortList === 'coming') return
  if ((slotsGeneration ?? 0) === 0 && (!connected || slotsAwaitSocketList)) void dispatch(fetchSlots())
}

/** Put the list a restoring gateway's socket sent, kept back meanwhile, on screen too. */
function releaseHeldList(dispatch: AppDispatch): void {
  clearTimeout(holdTimer)
  holdTimer = undefined
  const { heldList } = store.getState().dashboard
  dispatch(shortListSettled())
  if (heldList) dispatch(sseSlots(heldList))
}

/** The socket sent a list. One kept back shows alone if the short list takes too long. */
export function boundHeldList(dispatch: AppDispatch): void {
  if (holdTimer === undefined && store.getState().dashboard.heldList) {
    holdTimer = setTimeout(() => releaseHeldList(dispatch), PARTIAL_LIST_HOLD_MS)
  }
}

type BadgeUnread = (rows: ChatSlot[], page: { dispatch: AppDispatch; queryClient: QueryClient }) => void
let badgeUnread: BadgeUnread = () => {}

/** Badge a short list's unread rows with *badge*, which the socket hook's own module gives. */
export function badgeShortListWith(badge: BadgeUnread): void {
  badgeUnread = badge
}

/** Draw *answer*, or read the full list where the gateway has no short one for this page. */
function draw(answer: Answer, dispatch: AppDispatch, queryClient: QueryClient): void {
  if (answer && typeof answer === 'object' && 'renewed' in answer) {
    // The page goes on waiting for the list, and keeps the few chats of a socket back for it.
    void answer.renewed.then(next => draw(next, dispatch, queryClient))
    return
  }
  const ask = () => { void read(api.chatShortList()).then(next => draw(next, dispatch, queryClient)) }
  askAgain = answer === 'unreached' ? () => {
    askAgain = null
    dispatch(shortListComing())
    ask()
  } : null
  askForRest = answer && answer !== 'unreached' && answer.partial && (answer.early || answer.more) ? () => {
    askForRest = null
    ask()
  } : null
  if (!answer || answer === 'unreached') {
    releaseHeldList(dispatch)
    if (!answer) readUnsentList(dispatch)
    return
  }
  // The tree the rows are filed in goes first, so they never show unfiled. It has no
  // session counts, which only the folders' own read brings: it is stale from the start.
  if (queryClient.getQueryData(['chat-folders']) === undefined) {
    queryClient.setQueryData<ChatFolder[]>(['chat-folders'], answer.folders)
    void queryClient.invalidateQueries({ queryKey: ['chat-folders'], refetchType: 'none' })
  }
  const rows = answer.rows.map(row => ({ messages: 0, running: false, ...row }))
  dispatch(applyShortList({ rows, partial: answer.partial !== false }))
  releaseHeldList(dispatch)
  badgeUnread(rows, { dispatch, queryClient })
}

/** Draw the early list once the shell has painted: a list in the shell's own first render
 *  would hold that paint back, one that is already here included. Returns the disposer. */
export function showShortList(dispatch: AppDispatch, queryClient: QueryClient): () => void {
  if (isLookPreviewFrame()) { showPreviewList(dispatch); return () => {} }
  const early = earlyShortList()
  if (!early) { void afterPaint().then(notePageDrawn); return () => {} }
  let mounted = true
  dispatch(shortListComing())
  void Promise.all([early, afterPaint()]).then(([answer]) => {
    if (!mounted) return
    reply = null
    draw(answer, dispatch, queryClient)
    // The gateway came up while the page was painting.
    if (store.getState().dashboard.connected) askShortListAgain()
    void afterPaint().then(notePageDrawn)
  })
  return () => { mounted = false }
}

/** The page's first socket is open. A page that loaded before its gateway listened, at
 *  sign-in or over a restart, asks now for the list its early request found nobody to give,
 *  and one that loaded while the gateway was loading itself, for the chats that list lacks. */
export function askShortListAgain(): void {
  const ask = askAgain ?? askForRest
  ask?.()
}

/** In the look preview the demo session is the whole list, on the page and on its socket:
 *  the frame reads nothing the gateway sends. */
export function showPreviewList(dispatch: AppDispatch): void {
  const { slotsLoaded, slotsAwaitSocketList } = store.getState().dashboard
  if (slotsLoaded && !slotsAwaitSocketList) return
  dispatch(sseSlotsPartial(false))
  dispatch(sseSlots(lookPreviewSlots() as ChatSlot[]))
}

/** Read a list over HTTP if the page's socket has not sent one in time: the short one if no
 *  gateway was there for it yet, since a gateway that just came up has few chats back. */
export function armSlotListFallback(dispatch: AppDispatch): () => void {
  const timer = setTimeout(() => { if (askAgain) askAgain(); else readUnsentList(dispatch) }, SLOT_LIST_FALLBACK_MS)
  return () => clearTimeout(timer)
}
