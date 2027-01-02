/**
 * The first screen of a page load: the session list, or on the Bots page the Bots, and the
 * chat the load opens.
 *
 * `index.html` asks for both before the bundle loads. Until they are on screen the read
 * gate keeps every other read back (`api/readGate`) and the shell leaves out the layers
 * nobody can use yet (`components/AfterFirstScreen`), so nothing competes with the two for
 * the gateway, for the browser's six connections or for this page's own thread.
 *
 * The rule holds for a chat page and the Bots page (`/members`) alone; every other load is
 * past its first screen from the start. It has two stretches, and an event ends each:
 *
 * - `starting`: the list says the gateway is still loading itself (`X-Crew-Start: 1`). It
 *   answers the first screen's reads and lets any other request wait, so one sent now only
 *   holds a connection, which a chat the person opens then lacks. It answers the page's
 *   socket once it is whole, so this lasts until the first socket opens or closes.
 * - `chat`: until the chat is painted or its read fails, the load goes on to another page, the
 *   person presses something outside the composer, or `FIRST_CHAT_WAIT_MS` has passed. Only
 *   for a load that opens a chat it knows (`api/earlyChat`) or that opens a Bot, whose chat
 *   the page learns from the gateway, in a browser that needs to ask nothing more before it
 *   may show it. Any other load waits here for the list's word on the start and no longer.
 *
 * A 401 or 403 ends both, because the reads that put the sign-in on screen must go out.
 */
import { useEffect, useSyncExternalStore } from 'react'
import { earlyChat } from '../api/earlyChat'
import { appPathname } from './basePath'
import { registerModuleStateReset } from './moduleStateReset'
import { isSafeReload } from './safeReload'
import { featurePreviewLockKnown } from '../utils/editionLocks'
import { rememberedSetupComplete } from '../utils/setupComplete'

/** How long the other reads wait for a chat no event answers for. */
export const FIRST_CHAT_WAIT_MS = 2_500

type FirstPage = 'chat' | 'members'

/** The page *pathname* is, when that page has a first screen to wait for. */
const firstPageOf = (pathname: string): FirstPage | null =>
  pathname === '/members' || pathname === '/members/' ? 'members'
    : pathname === '/' || pathname === '/chat' || pathname.startsWith('/chat/') ? 'chat' : null

let stretch: 'starting' | 'chat' | 'over' = 'over'
/** The page this load began on. */
let began: FirstPage | null = null
/** The chat is painted, its read failed, or this load knows none: nothing is left to wait
 *  for after the start. */
let chatSettled = false
let socketSettled = false
let timer: ReturnType<typeof setTimeout> | undefined
const listeners = new Set<() => void>()

export const firstScreenOver = (): boolean => stretch === 'over'

/** Whether the first screen is not over and is the Bots page's. */
export const botsFirstScreen = (): boolean => stretch !== 'over' && began === 'members'

/** Whether the list on screen came from a gateway that is still loading itself, and has not
 *  taken this page's socket since. */
export const gatewayStarting = (): boolean => stretch === 'starting'

/** Call *listener* once the first screen is over. Returns the way to stop. */
export function onFirstScreenOver(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

/** Call *task* in a task of its own, once the first screen is over. */
export function afterFirstScreen(task: () => void): void {
  if (firstScreenOver()) { setTimeout(task, 0); return }
  const stop = onFirstScreenOver(() => { stop(); setTimeout(task, 0) })
}

function detach(): void {
  clearTimeout(timer)
  window.removeEventListener('pointerdown', onPress, true)
  window.removeEventListener('keydown', onPress, true)
}

function end(): void {
  if (stretch === 'over') return
  stretch = 'over'
  detach()
  for (const listener of [...listeners]) listener()
}

function waitForChat(): void {
  if (chatSettled) end()
  else hold()
}

function hold(): void {
  stretch = 'chat'
  clearTimeout(timer)
  timer = setTimeout(end, FIRST_CHAT_WAIT_MS)
}

function onPress(event: Event): void {
  // Typing the first message is not a wish for anything else on the page.
  const inComposer = event.target instanceof Element && !!event.target.closest('[data-composer-input]')
  if (stretch === 'chat' && !inComposer) end()
}

/** A read of this page load was answered with *status*. */
export function noteFirstScreenStatus(status: number): void {
  if (status === 401 || status === 403) end()
}

/** The page's socket opened or closed. Only the first time says anything. */
export function noteSocketSettled(): void {
  socketSettled = true
  if (stretch === 'starting') waitForChat()
}

/** The chat is on screen, or it is not coming. */
export function noteFirstChatSettled(): void {
  chatSettled = true
  if (stretch === 'chat') end()
}

/** The page shows *pathname*. A load that has left the page it began on, by a link the app
 *  opened or a press, has no chat to wait for: what the page on screen reads goes out. */
export function noteFirstScreenPath(pathname: string): void {
  if (firstPageOf(pathname) !== began) noteFirstChatSettled()
}

/** Begin the first screen of this load, or not (see above). `main.tsx` runs it once, when
 *  the address is the one the router will read. */
export function beginFirstScreen(): void {
  const early = window as Window & { __mcShortList?: Promise<Response>; __mcEarlyBots?: Promise<Response> }
  const pathname = appPathname()
  // An installed app can go on from `/` to the page it showed last (`standaloneLastRoute`),
  // and then the list that was asked for is not that page's.
  const page = firstPageOf(pathname)
  const list = page === 'members' ? early.__mcEarlyBots
    : pathname.startsWith('/chat') ? early.__mcShortList : undefined
  if (!list) return
  began = page
  const mayShow = featurePreviewLockKnown() && rememberedSetupComplete()
  const chat = mayShow ? earlyChat() : undefined
  const asked = new URLSearchParams(window.location.search)
  const opensBot = mayShow && page === 'members' && !isSafeReload() && !asked.get('team')
  chatSettled = !chat && !opensBot
  hold()
  window.addEventListener('pointerdown', onPress, true)
  window.addEventListener('keydown', onPress, true)
  void list.then(answer => {
    noteFirstScreenStatus(answer.status)
    if (stretch !== 'chat') return
    if (!socketSettled && answer.headers.get('X-Crew-Start') === '1') {
      stretch = 'starting'
      clearTimeout(timer)
    } else if (chatSettled) end()
  }, () => { if (chatSettled) end() })
  // A chat the gateway is still rebuilding (409) is asked for again and does come.
  void chat?.answer.then(answer => {
    noteFirstScreenStatus(answer.status)
    if (!answer.ok && answer.status !== 409) noteFirstChatSettled()
  }, noteFirstChatSettled)
}

/** Every chat pane says whether its chat is on screen: read, whether or not it holds a row. */
export function useFirstChatShown(shown: boolean): void {
  useEffect(() => {
    if (!shown || chatSettled) return
    let task: ReturnType<typeof setTimeout> | undefined
    // The frame callback runs before the paint, a task queued from it after the paint.
    const frame = requestAnimationFrame(() => { task = setTimeout(noteFirstChatSettled, 0) })
    return () => { cancelAnimationFrame(frame); clearTimeout(task) }
  }, [shown])
}

export const useFirstScreenOver = (): boolean => useSyncExternalStore(onFirstScreenOver, firstScreenOver, () => true)

registerModuleStateReset(() => {
  detach()
  stretch = 'over'
  began = null
  chatSettled = false
  socketSettled = false
})
