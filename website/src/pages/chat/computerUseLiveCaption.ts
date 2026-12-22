/**
 * The computer use live card's one choice of picture, and every caption that names it.
 *
 * The card's JSX reads the picture and every caption (the app it names, the footer's
 * time and line) from `cardCaption`, a pure function over which picture is
 * shown and the live frame painted, so no caption can name a picture the card does not
 * show: "Not updating" over a picture the card no longer updates and names no reason
 * for, a relayed screenshot or a live frame alike, beside the time it was taken, and
 * "Read-only" while there is no picture yet. A view the gateway turned away because the
 * live view is off says "Live view is off": no stream ever ran, so nothing "stopped".
 * "Stopped: live view off" is kept for a stream that ran and then ended because the
 * setting went off.
 */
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
  no_desktop_session: 'components.computerUseLive.reason_no_desktop_session',
  screen_locked: 'components.computerUseLive.reason_screen_locked',
  not_responding: 'components.computerUseLive.reason_not_responding',
  not_driving: 'components.computerUseLive.reason_not_driving',
  consent_pending: 'components.computerUseLive.reason_consent_pending',
  stalled: 'components.computerUseLive.reason_stalled',
  busy: 'components.computerUseLive.reason_busy',
  disabled: 'components.computerUseLive.reason_disabled',
  live_off: 'components.computerUseLive.reason_live_off',
  unsupported: 'components.computerUseLive.reason_unsupported',
  another_window: 'components.computerUseLive.reason_another_window',
  other: 'components.computerUseLive.reason_other',
}

/** The picture the card shows and every caption that names it. */
export interface CardCaption {
  /** True when the canvas shows the painted live frame; else the relayed screenshot, or nothing yet. */
  canvas: boolean
  /** The app the card names, or null when the picture names none. */
  app: string | null
  /** When the picture shown was taken, for the footer; null while live and before any picture. */
  at: number | null
  /** The footer's line. */
  line: string
}

/** Why the stream paused or ended, as catalog text; null while live, with no reason, or
 *  for `not_watched`, which the card itself caused. */
function reasonLine(status: ComputerUseLiveStatus | null): string | null {
  if (!status || status.state === 'live' || !status.reason || status.reason === 'not_watched') return null
  return i18nT(LIVE_REASON_KEY[status.reason])
}

/**
 * The canvas keeps the painted live frame until a relayed screenshot newer than it
 * arrives, and while its stream is live it stays over any relayed one; the app and the
 * footer's time are then that frame's, else the relayed screenshot's. With the canvas
 * the line is "Live · read-only" while its stream is live, else the stream's reason,
 * else "Stopped: live view off" once the gateway turned the watch away as off, else
 * "Not updating" (the card stopped watching, the socket closed, or a new stream has
 * painted nothing yet). Without the canvas the line is, in order: "Live view is off"
 * for a view the gateway turned away as off with no stream (`live.status` null), the
 * stream's reason, "Not updating" over a relayed screenshot, and "Read-only" with no
 * picture at all. The line never names where a picture came from.
 */
export function cardCaption(live: ComputerUseLiveView, relay: RelayedPicture): CardCaption {
  const relayNewer = relay.lastTs !== null && live.paintedAt !== null && relay.lastTs > live.paintedAt
  const off = live.status === null && live.refusal === 'live_off'
  if (live.paintedAt !== null && (live.live || !relayNewer)) {
    // The line over a frame its stream no longer updates. A frame painted, so a stream
    // ran: once the gateway turns the watch away as off, that stream stopped.
    const still = off ? i18nT('components.computerUseLive.reason_live_off') : i18nT('components.computerUseLive.not_updating')
    return {
      canvas: true,
      app: live.app,
      at: live.live ? null : live.paintedAt,
      line: live.live ? i18nT('components.computerUseLive.live') : reasonLine(live.status) ?? still,
    }
  }
  return {
    canvas: false,
    app: relay.appName,
    at: relay.frame !== null ? relay.lastTs : null,
    line: (off ? i18nT('components.computerUseLive.live_view_off') : reasonLine(live.status)) ?? (relay.frame !== null
      ? i18nT('components.computerUseLive.not_updating')
      : i18nT('components.computerUseLiveView.read_only')),
  }
}
