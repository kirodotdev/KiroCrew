/**
 * Brings a chat up to date whose page `index.html` asked for (`api/earlyChat`).
 *
 * That page is older than this page's socket, and a row written in between reached nobody
 * here. So the chat is asked for once more, after its first paint, and put on screen again
 * only when it has moved: an answer that says the same would take away a row the socket
 * brought meanwhile. A check that fails, or has not ended within `OLDER_PAGE_DEADLINE_MS`, is
 * tried again while the chat stays open and connected, after a pause that doubles each time.
 */
import { useEffect } from 'react'
import { api } from '../api/client'
import { showsEarlyChat, spendEarlyChat } from '../api/earlyChat'
import { asFrontRead } from '../api/readGate'
import { useFirstScreenOver } from '../lib/firstScreen'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { withDeadline } from '../lib/withDeadline'
import { OLDER_PAGE_DEADLINE_MS } from '../store/chatSlice'

export const EARLY_REREAD_FIRST_PAUSE_MS = 2_000
export const EARLY_REREAD_MAX_PAUSE_MS = 30_000

/** The check running for each chat, so one chat has one at a time. */
const running = new Map<string, Promise<boolean>>()
/** The chats a check found moved whose newer page is not up yet. They are not checked again:
 *  a check keeps the page it read to compare with, so the next one would say "not moved". */
const behind = new Set<string>()
registerModuleStateReset(() => { running.clear(); behind.clear() })

/** One check of *slot*: true when it is done, because the chat has not moved or
 *  *reRead* put the newer page on screen. */
function checkOnce(slot: string, reRead: (slot: string) => Promise<boolean>): Promise<boolean> {
  const moved = behind.has(slot) ? Promise.resolve(true) : asFrontRead(() => withDeadline(OLDER_PAGE_DEADLINE_MS, undefined, signal => api.chatSlotMoved(slot, signal)))
  const check = moved
    .then(isBehind => {
      if (!isBehind) return true
      behind.add(slot)
      return reRead(slot)
    })
    .catch(() => false)
    .then(done => {
      if (running.get(slot) === check) running.delete(slot)
      if (done) {
        behind.delete(slot)
        spendEarlyChat(slot)
      }
      return done
    })
  running.set(slot, check)
  return check
}

/** *reRead* resolves true when it put *slot*'s newer page on screen, or when a newer read
 *  of the same chat will; false when it applied nothing. It must keep its identity. */
export function useEarlyChatReread(slot: string | null | undefined, ready: boolean, reRead: (slot: string) => Promise<boolean>): void {
  const firstScreenOver = useFirstScreenOver()
  useEffect(() => {
    if (!slot || !ready || !firstScreenOver || !showsEarlyChat(slot)) return
    let live = true
    let timer: ReturnType<typeof setTimeout> | undefined
    let pause = EARLY_REREAD_FIRST_PAUSE_MS
    const attempt = (): void => {
      if (!live || !showsEarlyChat(slot)) return
      // A check of this chat from before this run: wait for it, then decide.
      const earlier = running.get(slot)
      if (earlier) { void earlier.then(attempt); return }
      void checkOnce(slot, reRead).then(done => {
        if (done || !live) return
        timer = setTimeout(attempt, pause)
        pause = Math.min(pause * 2, EARLY_REREAD_MAX_PAUSE_MS)
      })
    }
    attempt()
    return () => { live = false; clearTimeout(timer) }
  }, [slot, ready, firstScreenOver, reRead])
}
