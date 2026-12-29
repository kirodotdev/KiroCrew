/**
 * The pure half of the Permissions card: this app's own readings of Computer
 * Use's two macOS grants, read from the desktop app's main process
 * (`computer-use:grant-state` in `electron/computer-use-grant.js`), and what
 * each row shows for them. No React here, so every rule is asserted directly.
 *
 * These are the holder's own readings, never the gateway probe child's: the
 * card is offered only where the desktop app runs the gateway it spawned, so
 * the app's process is the one macOS holds responsible.
 *
 * The card reads them when something may have changed them, never on a timer:
 * when it mounts, when its window takes focus, on each summon of the panel
 * (which never takes focus the way a window does), after an Allow, and on each
 * change the desktop app reports while a permission guide this window's Allow
 * showed is open (`computer-use:grant-changed`).
 */

import type { AskableGrant } from '../settings/computerUseSetup'

/** The card's rows, in order. */
export const GRANT_ROWS: readonly AskableGrant[] = ['accessibility', 'screen_recording']

/** One reading, as main answers it. A Screen Recording grant turned on after a
 *  reading in this run said otherwise reads `restart`: macOS applies it to a new
 *  process only. */
export const GRANT_READINGS = ['granted', 'missing', 'restart', 'unknown'] as const
export type GrantReading = (typeof GRANT_READINGS)[number]

export type GrantState = Record<AskableGrant, GrantReading>

/** What a row shows: `on` (the grant reads granted), `restart` (it waits for a
 *  restart), or `allow` (its Allow button). */
export type GrantRowView = 'on' | 'restart' | 'allow'

/** Catalog key of each row's label. Literal keys so the i18n key checker resolves them. */
export const GRANT_ROW_LABEL: Record<AskableGrant, string> = {
  accessibility: 'desktopAgent.permissions.accessibility',
  screen_recording: 'desktopAgent.permissions.screen_recording',
}

/** Catalog key of each row's InfoTip: what the grant lets the app do, under the
 *  name macOS gives it. Literal keys so the i18n key checker resolves them. */
export const GRANT_ROW_HINT: Record<AskableGrant, string> = {
  accessibility: 'desktopAgent.permissions.accessibility_hint',
  screen_recording: 'desktopAgent.permissions.screen_recording_hint',
}

/** Whether this window has the desktop app's grant readings and its ask: the
 *  macOS desktop app, on a gateway on this machine. */
export function canReadGrantState(): boolean {
  const api = window.computerUseGrantAPI
  return typeof api?.state === 'function' && typeof api.ask === 'function'
}

function readingOf(value: unknown): GrantReading {
  return (GRANT_READINGS as readonly unknown[]).includes(value) ? (value as GrantReading) : 'unknown'
}

/** The desktop app's readings. Rejects when there is no bridge, when the call
 *  was refused, and when the answer holds no readings, so the card can say the
 *  read failed rather than show nothing. A word outside the set reads as
 *  `unknown`, and only Screen Recording can read `restart`. */
export async function readGrantState(): Promise<GrantState> {
  const api = window.computerUseGrantAPI
  if (typeof api?.state !== 'function') throw new Error('computer-use:grant-state is not offered here')
  const answer: unknown = await api.state()
  if (!answer || typeof answer !== 'object') throw new Error('computer-use:grant-state answered no readings')
  const words = answer as Record<string, unknown>
  const accessibility = readingOf(words.accessibility)
  return {
    accessibility: accessibility === 'restart' ? 'unknown' : accessibility,
    screen_recording: readingOf(words.screen_recording),
  }
}

/** What `grant`'s row shows for `reading`. `restartSeen` is a Screen Recording
 *  turn-on the host saw some other way (the gateway's probe in Settings), which
 *  also waits for a restart. An unreadable grant keeps its Allow: the ask then
 *  answers what the app can do. */
export function grantRowView(grant: AskableGrant, reading: GrantReading, restartSeen = false): GrantRowView {
  if (reading === 'restart') return 'restart'
  if (grant === 'screen_recording' && restartSeen) return 'restart'
  return reading === 'granted' ? 'on' : 'allow'
}

/** Whether a row needs the person: any grant that does not read granted, so one
 *  that reads missing, one that could not be read (its row keeps Allow), or one
 *  that waits for a restart. The panel hides the card only when both read granted. */
export function grantNeedsPerson(state: GrantState | null | undefined, restartSeen = false): boolean {
  if (!state) return false
  return GRANT_ROWS.some(grant => grantRowView(grant, state[grant], restartSeen) !== 'on')
}
