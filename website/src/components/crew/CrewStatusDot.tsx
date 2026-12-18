/**
 * The still alternative to `CrewLoopIndicator`, chosen in Settings > Display
 * (`useCrewStatusDot`): one dot on the avatar's bottom-right corner that never
 * moves, whose colour says what the Bot is doing.
 *
 * Four states, all ones the dashboard already reads per Bot, in the order one
 * outranks the next:
 *  - needs you (`warn`): a turn parked on an approval or a question, the same
 *    reading as the roster's needs-you dot (`mateNeedsYouByKey`);
 *  - working (`ok`): the slot is running, the face's own `working` state, and
 *    the colour the roster's presence dot has always used;
 *  - failed (`danger`): the face's short `error` flash after a turn ended badly;
 *  - on watch (`info`): a live monitor loop or the heartbeat, the same
 *    reading as the orbit's ring. Not the ring's `accent`: the default theme's
 *    accent is a green that reads as "working" beside `ok`.
 * Idle shows nothing, as the orbit does: a grey dot on every resting Bot read
 * as disabled (CrewmateRowBody.tsx).
 *
 * Colour is never the only signal: the dot is a named image with a tooltip,
 * so hovering or a screen reader gets the state as a word.
 */
import { createSelector } from '@reduxjs/toolkit'
import { useTranslation } from 'react-i18next'

import type { AvatarFaceState } from '../../lib/crewAvatarState'
import { mateNeedsYouByKey } from '../../lib/crewMode'
import { useAppSelector, type RootState } from '../../store'

export type CrewDotStatus = 'needs_you' | 'working' | 'failed' | 'on_watch'

/** Which state the dot shows, or null for none (idle, or a finished flash). */
export function crewDotStatus(face: AvatarFaceState, needsYou: boolean, onWatch: boolean): CrewDotStatus | null {
  if (needsYou) return 'needs_you'
  if (face === 'working') return 'working'
  if (face === 'error') return 'failed'
  if (onWatch) return 'on_watch'
  return null
}

const DOT_CLASS: Record<CrewDotStatus, string> = {
  needs_you: 'bg-warn',
  working: 'bg-ok',
  failed: 'bg-danger',
  on_watch: 'bg-info',
}

/** One needs-you map per slots frame, shared by every dot on screen, so a
 *  roster of N faces does not rescan the slots N times per dispatch. */
const selectNeedsYouByKey = createSelector(
  [(s: RootState) => s.dashboard.slots],
  (slots) => mateNeedsYouByKey(slots),
)

/** The dot's diameter for a face of `size` px: the roster's 10px presence dot
 *  on a 36px face, growing with the face so it still reads on the 84px Profile
 *  card, capped so it never crowds the 150px entrance face. */
function dotPx(size: number): number {
  return Math.min(22, Math.max(10, Math.round(size * 0.22)))
}

/** Mounted only while the colored dot is chosen, so the default orbit reads
 *  nothing from the store and a host rendered without one keeps working. */
export default function CrewStatusDot({ face, onWatch, slotKey, size, surface = 'page', testId = 'crew-status-dot' }: {
  /** The state the face is showing (`CrewStateAvatar`'s own observation). */
  face: AvatarFaceState
  onWatch: boolean
  /** The Bot's slot, for the needs-you reading. */
  slotKey?: string | null
  size: number
  /** The surface the face sits on, for the dot's cut-out border: the page
   *  (`bg`) or a popover (`bg-elevated`). */
  surface?: 'page' | 'elevated'
  testId?: string
}) {
  const { t } = useTranslation()
  const needsYou = useAppSelector((s) => !!slotKey && !!selectNeedsYouByKey(s)[slotKey])
  const status = crewDotStatus(face, needsYou, onWatch)
  if (!status) return null
  const label = {
    needs_you: t('pages.membersPage.filter_status_needs_you'),
    working: t('pages.membersPage.drawer_working'),
    failed: t('pages.membersPage.status_dot_failed'),
    on_watch: t('pages.membersPage.loop_on'),
  }[status]
  const px = dotPx(size)
  return (
    <span
      role="img"
      aria-label={label}
      title={label}
      className={`absolute -right-0.5 -bottom-0.5 rounded-full border-2 ${surface === 'elevated' ? 'border-bg-elevated' : 'border-bg'} ${DOT_CLASS[status]}`}
      style={{ width: px, height: px }}
      data-testid={testId}
      data-status={status}
    />
  )
}
