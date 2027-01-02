/**
 * Which notes in the notifications slice wait on the person while Smart
 * notification is on, and how many. Its own module, beside the slice
 * and nothing else, because the tab title's selector reads it at app start
 * (`surfaces/builtins.tsx`); the inbox list itself is `notificationInboxModel.ts`.
 */
import type { Notification } from '../../types'
import { isLocalApprovalRow, isSilencedNote, noteShown, noteWaits, rowPhase, type ListedNote } from '../../store/notificationsSlice'

type Marks = Parameters<typeof rowPhase>[0]

/** Whether a stored note counts as unread: not read, not silenced, and with Smart
 *  notification on waiting (`noteWaits`), off not passive. The gateway's
 *  `inbox.counts_unread` is the same rule; both read `test/fixtures/inbox_unread_cases.json`. */
export const noteCountsUnread = (n: ListedNote & Pick<Notification, 'acked' | 'priority' | 'silenced'>, smartOn: boolean): boolean =>
  !n.acked && !n.silenced && (smartOn ? noteWaits(n) : !isSilencedNote(n))

/** A stored note the dashboard lists while Smart notification is on (`noteShown`), not
 *  read yet. One Do Not Disturb or a mute silenced is listed too, under Show muted, so it
 *  is never lost, and counted nowhere (`noteCountsUnread`). */
export const isWaitingNote = (n: Notification): boolean => !isLocalApprovalRow(n) && noteShown(n, true) && !n.acked

/** A local approval row that can still be decided, read or not: opening the
 *  sheet must not make a decision that still waits drop out of the list. */
export const isLiveApprovalRow = (n: Notification, marks: Marks): boolean =>
  isLocalApprovalRow(n) && rowPhase(marks, n.ts).phase === 'live'

/** The id the gateway's inbox gives the request a local approval row shows. */
export const approvalWaitId = (n: Notification): string => `approval:${n.approval_id ?? ''}:${n.approval_instance ?? ''}`

/** What the tab title and rail count while Smart notification is on: only what waits,
 *  as far as the notifications slice can see it. A pile of unread notes from
 *  before the setting was turned on carries no `inbox` field and holds no count. */
export function waitingNoteCount(notes: readonly Notification[], marks: Marks, dismissed: readonly string[] = []): number {
  let count = 0
  for (const n of notes) if ((!isLocalApprovalRow(n) && noteCountsUnread(n, true)) || (isLiveApprovalRow(n, marks) && !dismissed.includes(approvalWaitId(n)))) count++
  return count
}
