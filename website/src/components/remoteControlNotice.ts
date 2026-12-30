/**
 * Notice slot on the Remote Control card, for an edition with its own tunnel.
 *
 * The Remote Control card in Settings > Remote Crew is about the Kiro relay. An
 * edition that composes its own tunnel never runs the relay, and the route says
 * so with `edition_tunnel: true`. With no notice registered, the card then reads
 * as on a locked build: managed by this build, no restart. An edition that has
 * its own way to reach this Crew from another device registers a notice here,
 * and the card draws it in place of the relay lines.
 *
 * One owner, like `overviewPanel`: a second registration is a collision, and
 * `reportSeamCollision` fails loud in dev/test. The card hands the component
 * nothing; it reads what it needs itself, so the route returns no more than the
 * flag. The card draws it inside its own `ErrorBoundary`, whose fallback is the
 * locked line, so a throwing notice leaves the card as with no notice.
 *
 * Registration is expected at module-load time (edition composition), before the
 * page renders. This registry is not reactive. The core registers nothing, so the
 * card is unchanged in the stock build.
 */
import type { ComponentType } from 'react'
import { reportSeamCollision } from '../apps/seamCollision'
import { registerModuleStateReset } from '../lib/moduleStateReset'

export interface RemoteControlNotice {
  /** Stable key, used for the ErrorBoundary scope and the collision message. */
  id: string
  component: ComponentType
}

let NOTICE: RemoteControlNotice | null = null

/**
 * Claim the notice slot. First registration wins; a second one is a collision
 * (throws in dev/test, warns and is ignored in production).
 */
export function registerRemoteControlNotice(notice: RemoteControlNotice): void {
  if (NOTICE) {
    reportSeamCollision(
      'remoteControlNotice',
      `notice ${NOTICE.id} already owns the Remote Control notice; ignoring ${notice.id}`,
    )
    return
  }
  NOTICE = notice
}

/** The registered notice, or `null` in the stock build. */
export function getRemoteControlNotice(): RemoteControlNotice | null {
  return NOTICE
}

/** Test-only: forget the registration. */
export function __resetRemoteControlNoticeForTests(): void {
  NOTICE = null
}
registerModuleStateReset(__resetRemoteControlNoticeForTests)
