/**
 * "Silence chats opened by Bots and scheduled jobs": an opt-in that keeps the chats another session opened
 * from playing a sound or raising a desktop alert, so only the person's own
 * chats and the Bots' own threads do.
 *
 * A worker chat is any session with a creator: a Bot's worker (`mate_root`), a
 * Crew Mode crew member (`crew_root`), or a session an agent opened with
 * `session_create` or a script cron opened (`created_by`, `cron:<job id>` for
 * the cron). A person's own tab, a fork, a restore and a
 * Bot's own thread carry none of the three, so they keep every signal.
 *
 * The opt-in covers routine noise only. A worker that stops for the person (a
 * question, a failed turn) still sounds through the turn-end gate's exemptions,
 * and a tool approval or a critical note always does. Its unread mark and its
 * bell entry are unchanged: they make no sound and stay where the person reads.
 *
 * Per-device localStorage, like the sound settings beside it in
 * Settings > Notifications: one machine may want the workers quiet and another
 * not. shortcut: Web Push banners are sent by the gateway, which cannot read
 * this; a gateway setting is the upgrade if a closed-tab push must go quiet too.
 */
import { useSyncExternalStore } from 'react'
import { safeGetItem, safeSetItem } from '../utils/safeStorage'
import { slotRowByKey } from '../store/slotIndex'
import type { ChatSlot, Notification } from '../types'
import { STOPPED_CHAT_CHANNEL } from './notificationBanner'

/** localStorage key holding the opt-in. Anything but `'1'` means off. */
export const QUIET_WORKER_CHATS_KEY = 'mc-notify-quiet-worker-chats'

/** Whether the person opted in. Default OFF: turning it on changes which chats
 *  are heard, and that is the person's call. */
export function loadQuietWorkerChats(): boolean {
  return safeGetItem(QUIET_WORKER_CHATS_KEY) === '1'
}

const listeners = new Set<() => void>()

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

/** The opt-in as React state, so the Settings switch and the OS-toast hook
 *  follow a change at once. */
export function useQuietWorkerChats(): boolean {
  return useSyncExternalStore(subscribe, loadQuietWorkerChats)
}

export function saveQuietWorkerChats(on: boolean): void {
  safeSetItem(QUIET_WORKER_CHATS_KEY, on ? '1' : '0')
  listeners.forEach(listener => listener())
}

type WorkerFields = Pick<ChatSlot, 'created_by' | 'mate_root' | 'crew_root'>

/** Whether `row` is a chat another session opened. */
export function isWorkerChat(row: WorkerFields | null | undefined): boolean {
  return !!(row && (row.created_by || row.mate_root || row.crew_root))
}

/** Whether a routine signal from `slotKey` stays quiet: the opt-in is on and
 *  the slot is a worker chat. A slot missing from `slots` is unknown, so it
 *  keeps its signals. */
export function quietsWorkerChat(
  slots: readonly ChatSlot[],
  slotKey: string | null | undefined,
  enabled: boolean = loadQuietWorkerChats(),
): boolean {
  if (!enabled || !slotKey) return false
  // The shared index over `slots`, the row `slots.find` returned; this runs per
  // notification frame, and the scan was over every session each time.
  return isWorkerChat(slotRowByKey(slots, slotKey))
}

/** Whether a feed note plays no sound and raises no OS toast: one a worker chat
 *  published (`slot`), while the opt-in is on. A tool approval, a critical
 *  note, a message that offers the person choices (`asks_user`) and a stopped
 *  chat's alert (`system.turn`, its failed turn) are never quieted, because
 *  they wait on the person. */
export function quietsWorkerNote(
  slots: readonly ChatSlot[],
  note: Pick<Notification, 'kind' | 'channel' | 'priority' | 'slot' | 'asks_user'>,
  enabled: boolean = loadQuietWorkerChats(),
): boolean {
  if (note.kind === 'approval' || note.channel === 'system.approval' || note.priority === 'critical' || note.asks_user
    || note.channel === STOPPED_CHAT_CHANNEL) return false
  return quietsWorkerChat(slots, note.slot, enabled)
}
