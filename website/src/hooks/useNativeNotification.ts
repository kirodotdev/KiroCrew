/**
 * Fires a browser `Notification` whenever a new unacked notification lands in
 * the Redux store while the user is away from the window. Used by `shell/appShell.tsx`
 * to surface macOS notification-center toasts.
 *
 * This is the ONLY place a feed note becomes an OS toast. The socket layer's
 * `approval` frame dispatches `addNotification`, which grows the count read
 * here, so the approval reaches the OS through this hook with the note's own
 * title/body and its `approval_id` as the collapse tag. A second constructor
 * on the approval path (with its own tag) meant two banners for one event,
 * because the OS collapses only equal tags.
 *
 * The toast is gated on `isWindowAway()`: while the window is visible AND
 * focused the in-app banner (`NotificationBanner`, gated by `shouldBannerNote`,
 * fed by the socket layer's live relay for both `notification` and `approval`
 * frames) and the bell badge already show the note, and an OS toast on top of
 * them says the same thing a third time. A note that arrives while the user is
 * watching advances the count without a toast and is NOT re-announced when
 * the window later loses focus: it was seen.
 *
 * A muted channel's notes arrive with `silenced: true` and `priority:
 * "passive"` (`ChannelSettings.apply()`, `kiro_crew/notifications/settings.py`)
 * -- the backend's stated contract is that every attention surface (badge
 * count, sound, native banner, feed styling) skips them. The in-app feed
 * (`NotificationFeed.tsx`) already reads `silenced` for its styling; this hook
 * must exclude the same notes from BOTH its unread count and its
 * newest-unseen-note pick, or a muted note still increments the count and fires the
 * native banner even though the in-app row correctly shows "muted".
 *
 * A shared hook so the regression tests in
 * `integration/AppNotification.integration.test.tsx` exercise *this* code —
 * if the effect regresses, tests and production break together.
 */
import { useEffect, useRef } from 'react'
import { createSelector } from '@reduxjs/toolkit'
import { shallowEqual } from 'react-redux'
import { useAppSelector, useAppStore, type RootState } from '../store'
// Shared with the tab-title attention count rather than kept file-local: two
// attention surfaces that spell this rule separately can drift apart, and the
// backend states it once for all of them.
import { isSilencedNote, noteShown, smartNotificationOn } from '../store/notificationsSlice'
import type { Notification } from '../types'
// A note's `body` is MARKDOWN by contract -- the detail panel renders it as
// markdown and producers write `**name** -- description`, `_italics_`,
// `**Triggers:**` (see `_pending_skill_notification`, dashboard/server.py).
// An OS notification body is plain text: macOS Notification Center paints the
// asterisks and underscores literally. Reuse the same flattener the in-app feed
// row uses so both previews read identically.
import { stripMd } from '../components/notifications/notifMeta'
// The same "away" predicate the in-app banner and the chat-complete toast
// read, so the three surfaces agree on when the user can see the app.
import { isWindowAway } from './windowAway'
// Posts the toast, or relays it to the parent frame when this dashboard is an
// embedded instance pane (where Notification.permission is denied by design).
import { nativeNotificationPermitted, postNativeNotification } from '../lib/nativeNotify'
import { approvalBannerKey, coordinatorTarget } from '../types/approvalTarget'
import { i18nT } from '../i18n/t'
import { quietsWorkerNote } from './quietWorkerChats'
import { hostDndQuietsNote } from './hostDnd'
import { crewApiAppOf } from '../components/notifications/crewApiNote'

/** An unread note this hook may toast. A quiet replacement is left out: it is
 *  a keyed note moving along its lifecycle, which lands in the bell unannounced.
 *  So is a note the gateway held while Smart notification was on: listed again once
 *  the setting is off, it is history, not news. */
/** The banner key of an approval note's request, or undefined for any other note. */
function approvalCloseKey(note: Notification | undefined): string | undefined {
  const target = note?.kind === 'approval' ? coordinatorTarget(note.approval_id, '', note.approval_instance) : null
  return target ? approvalBannerKey(target) : undefined
}

const announcesToOs = (n: Notification): boolean => !n.acked && !isSilencedNote(n) && !n.quiet && n.inbox !== 'held'

// Memoized on the items array rather than filtered in the selector body: the
// root calls this hook, so the selector runs on every store notification and
// an inline body walks every note each time, stream traffic included. The
// filter now re-runs only when the slice itself changes reference.
export const selectAnnouncingNotes = createSelector(
  (s: RootState) => s.notifications.items,
  items => items.filter(announcesToOs),
)

export function useNativeNotification(botName: string, avatar: string) {
  // The notes that may toast, kept whole so the effect can read the unseen
  // note it announces. shallowEqual returns the previous array while every
  // note is the same object, so the effect runs only when one of them changes
  // — the memo above leaves identity alone only while the slice is untouched,
  // and an unrelated write to it (an ack elsewhere) still yields an equal list.
  const announcingNotes = useAppSelector(selectAnnouncingNotes, shallowEqual)
  // Read off the store when a note arrives, not subscribed: the root calls
  // this hook, and the slot list changes on every websocket frame.
  const store = useAppStore()

  // A note toasts the first time it is seen, not when the count rises: a keyed
  // replacement swaps one unread note for another, so the count holds steady
  // while the user still has something new to hear about. The set is reset to
  // the current notes each run, so it stays bounded and a note marked unread
  // again is announced again, as a rising count announced it before.
  const seen = useRef<Set<string>>(new Set())
  useEffect(() => {
    // With "Silence chats opened by Bots and scheduled jobs" on, a note a
    // worker chat published stays in the bell and raises no OS toast. Decided once, when the note is first
    // seen: the worker's row can leave the slot list later, and a note judged
    // again then would toast as new.
    const slots = store.getState().dashboard.slots
    // A note the bell does not list while Smart notification is on is seen here all the
    // same, so turning the setting off never announces it as new.
    const smart = smartNotificationOn()
    const unseen = announcingNotes.filter((note) => !seen.current.has(note.ts) && noteShown(note, smart))
      .filter((note) => !quietsWorkerNote(slots, note))
      // In a crew pane the hub's Do Not Disturb holds a routine toast, judged at the same moment.
      .filter((note) => !hostDndQuietsNote(note))
    seen.current = new Set(announcingNotes.map((note) => note.ts))
    if (unseen.length > 0) {
      // Store order runs oldest to newest, so the last unseen note is the
      // newest one this hook has not seen before.
      const latestNotif = unseen[unseen.length - 1]
      // The visibility gate sits inside the permission branch on purpose:
      // the best-effort permission prompt below is about capability, not
      // attention, and must not depend on where the window is.
      if (nativeNotificationPermitted() && isWindowAway()) {
        const delta = unseen.length
        // A Crew API app's note is titled with the app's name, so its own title
        // cannot pose as Kiro Crew under the bot's avatar; its title leads the body.
        const fromApp = latestNotif ? crewApiAppOf(latestNotif) : ''
        const title = fromApp
          ? i18nT('components.notifications.notificationCard.from_app', { name: fromApp })
          : latestNotif?.title || botName
        // stripMd only on the note's own markdown body; the generic fallback
        // and the title are plain text already (the feed renders the title
        // verbatim, never as markdown).
        const noteBody = latestNotif?.body ? stripMd(latestNotif.body) : ''
        const text = fromApp ? [latestNotif?.title, noteBody].filter(Boolean).join('\n') : noteBody
        const body =
          text || i18nT('hooks.useNativeNotification.new_notifications', { count: delta })
        // Best-effort: Android Chrome throws "Illegal constructor" for a
        // page-context Notification even with permission granted; the helper
        // swallows it and the in-app notification center still shows the event.
        // Service-worker delivery (needed for an installed iOS PWA) lives in
        // `postNativeNotification` itself, so every call site gets it.
        postNativeNotification(title, {
          body,
          icon: avatar,
          // Always silent: WebAudio (useNotificationSound) is the single
          // source of notification sound. Without this the OS toast plays
          // its own system chime on top of the WebAudio tone — a double
          // sound. Browsers that ignore `silent` are no worse than before.
          silent: true,
          // The gateway-stamped tag first: the service worker's Web Push
          // banner for the same note carries exactly this value, so when the
          // tab is open but hidden the second banner replaces the first
          // instead of showing twice. A keyed note's stamp is its source and
          // key, so a replacement takes over its earlier note's banner.
          // Client-made notes (an approval frame) carry no stamp and never
          // reach Web Push, so they keep the id chain.
          tag:
            latestNotif?.tag ||
            latestNotif?.approval_id ||
            latestNotif?.job_id ||
            latestNotif?.task_id ||
            'kirocrew-notif',
          // The same click target the push banner carries in `data.url`, so
          // whichever of the two same-tag banners is on screen opens the note.
          data: { url: latestNotif?.url || '/' },
          // An approval's banner is closed once the request is decided (`approvals.ts`).
          closeKey: approvalCloseKey(latestNotif),
        })
      } else if (typeof Notification !== 'undefined' && Notification.permission === 'default') {
        // Best-effort only: browsers refuse a prompt with no user gesture
        // behind it, and this fires from an effect. The two places that ask
        // FROM a gesture are Settings › Notifications ("Allow system
        // notifications", `SystemNotificationsRow`) and the bell popover's
        // hint row (`NotificationPermissionHint`), both through
        // `useNotificationPermission().request`.
        Notification.requestPermission()
      }
    }
  }, [announcingNotes, store, botName, avatar])
}
