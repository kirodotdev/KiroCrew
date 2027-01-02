/**
 * The computer use live card's one choice of picture, and every caption that names it.
 *
 * The card's JSX reads the picture and every caption (the app it names, the footer's
 * line and which picture it is) from `cardCaption`, a pure function over which picture
 * is shown and the live frame painted, so no caption can name a picture the card does
 * not show. The words, by the live view's state and the picture that shows:
 *
 * | live view            | its last live frame      | a relayed screenshot | no picture  |
 * |----------------------|--------------------------|----------------------|-------------|
 * | live                 | Live view, read-only     | -                    | -           |
 * | paused, waits, ended | the reason, Last live    | the reason, Agent's  | the reason  |
 * |                      | picture <time>           | screenshot <time>    |             |
 * | turned away as off   | Live view stopped:       | Live view is off,    | Live view   |
 * |                      | turned off in Settings,  | Agent's screenshot   | is off      |
 * |                      | Last live picture <time> | <time>               |             |
 * | turned away with     | Live view stopped:       | the reason, Agent's  | the reason  |
 * | Computer Use off or  | Computer Use off (or not | screenshot <time>    |             |
 * | not allowed          | allowed here), Last live |                      |             |
 * |                      | picture <time>           |                      |             |
 * | on again, no stream  | Live view is on, from    | Live view is on,     | Live view   |
 * |                      | earlier, Last live       | from earlier,        | is on       |
 * |                      | picture <time>           | Agent's screenshot   |             |
 * |                      |                          | <time>               |             |
 * | no Screen Recording, | the reason, Last picture | the reason, Last     | the reason  |
 * | or no Run check yet  | <time>                   | picture <time>       |             |
 * | nothing to say       | Last live picture <time> | Agent's screenshot   | Read-only   |
 * |                      |                          | <time>               |             |
 *
 * A reason names the live view, never the work, and its verb says what comes next:
 * "paused", "waits" and "starts" end by themselves, "stopped" and "off" need the
 * person (what ends each is tabled in the computer use spec), and say the step or stand
 * beside it. A line whose cure is a switch carries that switch, for the link beside it; the
 * one for Screen Recording and the one for Run check are the step itself, and the link. A relayed screenshot is the
 * agent's newest look, not a live frame that stopped.
 */
import { COMPUTER_USE_STATUS_HIGHLIGHT_ANCHOR, DESKTOP_AGENT_SCREENSHOTS_HIGHLIGHT_ANCHOR } from '../../hooks/settingHighlightIds'
import { fmtTimeNumeric } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import type { RelayedPicture } from '../../hooks/useComputerUseFrame'
import type { ComputerUseLiveStatus, ComputerUseLiveView } from '../../hooks/useComputerUseLive'

/**
 * Catalog KEY for each live stream reason. Keys, not strings: this table is evaluated
 * at module load, so an `i18nT()` call here would freeze the boot language. A flat
 * `Record` of full literal keys, indexed inline at the `i18nT()` call, because that is
 * the form `scripts/check-i18n-keys.mjs` can resolve statically. `not_watched` has
 * none: the card itself ended that stream, and the footer names what it shows instead.
 * A reason outside the closed set reads `other`.
 */
const LIVE_REASON_KEY: Record<Exclude<NonNullable<ComputerUseLiveStatus['reason']>, 'not_watched'>, string> = {
  secure_field: 'components.computerUseLive.reason_secure_field',
  walk_incomplete: 'components.computerUseLive.reason_walk_incomplete',
  window_unavailable: 'components.computerUseLive.reason_window_unavailable',
  minimized: 'components.computerUseLive.reason_minimized',
  blank: 'components.computerUseLive.reason_blank',
  denied_app: 'components.computerUseLive.reason_denied_app',
  observation_withheld: 'components.computerUseLive.reason_observation_withheld',
  no_screen_recording: 'components.computerUseLive.reason_no_screen_recording',
  check_pending: 'components.computerUseLive.reason_check_pending',
  no_desktop_session: 'components.computerUseLive.reason_no_desktop_session',
  screen_locked: 'components.computerUseLive.reason_screen_locked',
  lock_unreadable: 'components.computerUseLive.reason_lock_unreadable',
  not_responding: 'components.computerUseLive.reason_not_responding',
  not_driving: 'components.computerUseLive.reason_not_driving',
  consent_pending: 'components.computerUseLive.reason_consent_pending',
  stalled: 'components.computerUseLive.reason_stalled',
  busy: 'components.computerUseLive.reason_busy',
  disabled: 'components.computerUseLive.reason_disabled',
  not_allowed: 'components.computerUseLive.reason_not_allowed',
  live_off: 'components.computerUseLive.reason_live_off',
  unsupported: 'components.computerUseLive.reason_unsupported',
  another_window: 'components.computerUseLive.reason_another_window',
  other: 'components.computerUseLive.reason_other',
}

/** The Settings rows a search for these switches lands on (`settingsRegistry.gen.ts`). */
export const LIVE_VIEW_SETTING_ID = 'computer-use.live-view-of-the-agent-s-window'
export const COMPUTER_USE_SETTING_ID = 'computer-use.enable-computer-use'

/** The screenshots switch of the desktop agent's setup, which only its Mac app shows. */
export const SCREENSHOTS_SETTING_ID = `key:${DESKTOP_AGENT_SCREENSHOTS_HIGHLIGHT_ANCHOR}`

/** The setup status, which has the step for Screen Recording (allow it, or open the app again),
 *  and the one for Run check. */
export const SETUP_STATUS_ID = `key:${COMPUTER_USE_STATUS_HIGHLIGHT_ANCHOR}`

/** The refusals of a visibility post that say a switch is off, as the reason the stream
 *  gives for the same switch: the post is refused from the beat after that reason on, and
 *  from the first beat of a card that mounts later. The other refusals say nothing about
 *  the live view (`computerUseLive.test.tsx` lists them all). */
export const REFUSED_AS: Partial<Record<string, 'live_off' | 'disabled' | 'not_allowed'>> = {
  live_off: 'live_off', computer_use_disabled: 'disabled', computer_use_not_allowed: 'not_allowed',
}

/** The picture the card shows and every caption that names it. */
export interface CardCaption {
  /** True when the canvas shows the painted live frame; else the relayed screenshot, or nothing yet. */
  canvas: boolean
  /** The app the card names, or null when the picture names none. */
  app: string | null
  /** Which picture this is and when it was taken; null while live and before any picture. */
  taken: string | null
  /** What the live view does, or null when that picture says all there is. */
  line: string | null
  /** The row in Settings > Computer Use of the switch that brings the live view back, when
   *  one does. */
  link: string | null
}

/** The switch behind each reason that one brings back. `not_allowed` has none: a policy, or
 *  this edition, keeps Computer Use off whatever its switch says. */
const REASON_LINK: Partial<Record<NonNullable<ComputerUseLiveStatus['reason']>, string>> = {
  live_off: LIVE_VIEW_SETTING_ID,
  disabled: COMPUTER_USE_SETTING_ID,
  observation_withheld: SCREENSHOTS_SETTING_ID,
  no_screen_recording: SETUP_STATUS_ID,
  check_pending: SETUP_STATUS_ID,
}

/** Reasons an empty card says "No picture." without a password tip: a fact about
 *  what is shown, not a promise that no picture can come. */
export const NO_PICTURE_REASONS: readonly ComputerUseLiveStatus['reason'][] = [
  'observation_withheld', 'no_screen_recording', 'check_pending', 'no_desktop_session', 'unsupported',
]

/** Why the stream paused or ended, as catalog text; null while live, with no reason, or
 *  for `not_watched`, which the card itself caused. */
function reasonLine(reason: ComputerUseLiveStatus['reason']): string | null {
  return reason === null || reason === 'not_watched' ? null : i18nT(LIVE_REASON_KEY[reason])
}

/** A time that never breaks in two in a narrow card. */
const clock = (ts: number) => fmtTimeNumeric(ts).replaceAll(' ', '\u00a0')

/**
 * The canvas keeps the painted live frame until a relayed screenshot newer than it
 * arrives, and while its stream is live it stays over any relayed one; the app and the
 * time are then that frame's, else the relayed screenshot's. A stream that says nothing
 * (the card stopped watching, the socket closed, or a new stream has painted nothing
 * yet) leaves the picture to say what it is, and with no picture the line reads
 * "Read-only". A view that is on again after it was off says so and that it waits, since the
 * agent may be idle and the gateway then sends nothing. It does not say what it waits for: a
 * step may be using a window already, before the gateway says so. It calls a picture that
 * shows an earlier one. A frame that painted is a stream that ran, so once the gateway turns the
 * watch away as off that stream stopped; with none it never started, and is off.
 */
export function cardCaption(live: ComputerUseLiveView, relay: RelayedPicture): CardCaption {
  const relayNewer = relay.lastTs !== null && live.paintedAt !== null && relay.lastTs > live.paintedAt
  const refused = live.status === null && live.refusal !== null ? REFUSED_AS[live.refusal] ?? null : null
  const reason = live.status === null ? refused : live.status.state === 'live' ? null : live.status.reason
  const link = reason === null ? null : REASON_LINK[reason] ?? null
  const on = live.turnedOn && live.status === null && refused === null
  // Beside a link to what pictures wait for, one must not read as if it were taken now.
  const old = link === SETUP_STATUS_ID
  if (live.paintedAt !== null && (live.live || !relayNewer)) {
    if (live.live) {
      return { canvas: true, app: live.app, taken: null, line: i18nT('components.computerUseLiveView.live_read_only'), link: null }
    }
    return {
      canvas: true,
      app: live.app,
      taken: i18nT(old ? 'components.computerUseLive.old_picture' : 'components.computerUseLive.last_live_picture', { time: clock(live.paintedAt) }),
      line: reasonLine(reason) ?? (on ? i18nT('components.computerUseLive.live_view_on_earlier_picture') : null),
      link,
    }
  }
  const taken = relay.frame !== null && relay.lastTs !== null
    ? i18nT(old ? 'components.computerUseLive.old_picture' : 'components.computerUseLive.agent_screenshot', { time: clock(relay.lastTs) })
    : null
  return {
    canvas: false,
    app: relay.appName,
    taken,
    line: (refused === 'live_off' ? i18nT('components.computerUseLive.live_view_off') : reasonLine(reason))
      ?? (on ? taken === null ? i18nT('components.computerUseLive.live_view_on') : i18nT('components.computerUseLive.live_view_on_earlier_picture') : null)
      ?? (taken === null ? i18nT('components.computerUseLiveView.read_only') : null),
    link,
  }
}
