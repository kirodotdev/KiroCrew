import { useEffect, useState, useSyncExternalStore } from 'react'

import { registerModuleStateReset } from '../lib/moduleStateReset'
import { dashboardAutomationSlotKey } from '../monitoring/automation'

/**
 * Shape of the `kirocrew-computer-use-frame` CustomEvent detail. Mirrors the WS
 * `computer_use_frame` payload the gateway builds in
 * `computer_use/screencast.py::build_frame_payload`, where every field is bounded
 * to an explicit charset / range before it reaches the wire.
 */
export interface ComputerUseFrameDetail {
  /** Base64 JPEG — always the already-downscaled frame the model itself saw. */
  data: string
  /** Always `'jpeg'`; the gateway refuses any other encoding on this path. */
  format?: string
  width?: number | null
  height?: number | null
  /** Opaque session id: the chat whose dispatch took the screenshot. */
  session_key?: string
  /** Display name of the mirrored application (never the window title). */
  app?: string
  /** When the gateway relayed it, epoch seconds on the gateway's clock. */
  ts?: number
}

/** The newest relayed screenshot of one chat. */
export interface RelayedPicture {
  /** The frame as a `data:` URI, or null before the first frame arrives. */
  frame: string | null
  /** Wall-clock ms the frame arrived, or null. */
  lastTs: number | null
  /** Gateway-clock ms the gateway relayed it, or null when it named none. Only for the
   *  comparison with a transcript row's `ts`, which the same clock stamps. */
  gatewayTs: number | null
  /** Mirrored application's display name, if the frame named one. */
  appName: string | null
}

/** Window event the WS layer dispatches for each `computer_use_frame` message. */
export const COMPUTER_USE_FRAME_EVENT = 'kirocrew-computer-use-frame'

/** Chats whose newest screenshot is kept; the one that sent least recently goes first. */
const MAX_SESSIONS = 16

const NONE: RelayedPicture = { frame: null, lastTs: null, gatewayTs: null, appName: null }

/** A gateway session key and a chat's slot key, folded to the one key both name: the
 *  slot fold the gateway's live registry also uses (`_normalize_slot_key`), so a chat a
 *  channel started (`slack:<ts>`, slot `slack_<ts>`) meets its own screenshots. */
export function relaySessionKey(key: string): string {
  return dashboardAutomationSlotKey(key)
}

/**
 * The relayed screenshots: each is a screenshot the agent's own `computer_get_state`
 * call already captured and already received. The gateway relays those exact bytes
 * rather than capturing anything extra, and it drops the frame entirely when the
 * window held a password field or when the governance ceiling denies the `screenshot`
 * observation channel, so a chat with no picture is a valid, expected state.
 *
 * The store keeps the newest one of each chat, so a live card that mounts after its
 * chat's frame came (the transcript mounts rows as they scroll in) shows it at once.
 * `useTurnRelayedPicture` then binds those frames to the turn whose card shows them.
 */
export class ComputerUseRelayStore {
  private pictures = new Map<string, RelayedPicture>()
  private listeners = new Set<() => void>()

  /** One `computer_use_frame` payload. A frame with no image or no session is dropped. */
  apply(detail: unknown): void {
    if (!detail || typeof detail !== 'object') return
    const d = detail as Partial<ComputerUseFrameDetail>
    if (typeof d.data !== 'string' || !d.data) return
    const key = typeof d.session_key === 'string' ? relaySessionKey(d.session_key) : ''
    if (!key) return
    // The media type is a LITERAL, not read from the payload: the gateway refuses
    // any encoding but JPEG on this path, so trusting `format` here would add a way
    // to influence the data-URI type for no benefit.
    const picture = {
      frame: `data:image/jpeg;base64,${d.data}`,
      lastTs: Date.now(),
      gatewayTs: typeof d.ts === 'number' && Number.isFinite(d.ts) ? d.ts * 1000 : null,
      appName: typeof d.app === 'string' && d.app ? d.app : null,
    }
    this.pictures.delete(key)
    this.pictures.set(key, picture)
    for (const old of this.pictures.keys()) {
      if (this.pictures.size <= MAX_SESSIONS) break
      this.pictures.delete(old)
    }
    for (const l of this.listeners) l()
  }

  picture = (sessionKey: string | null): RelayedPicture =>
    (sessionKey ? this.pictures.get(relaySessionKey(sessionKey)) : undefined) ?? NONE

  subscribe = (cb: () => void): (() => void) => {
    this.listeners.add(cb)
    return () => { this.listeners.delete(cb) }
  }

  __resetForTests(): void {
    this.pictures.clear()
  }
}

export const computerUseRelayStore = new ComputerUseRelayStore()
registerModuleStateReset(() => computerUseRelayStore.__resetForTests())

if (typeof window !== 'undefined') {
  window.addEventListener(COMPUTER_USE_FRAME_EVENT, (e: Event) => {
    computerUseRelayStore.apply((e as CustomEvent<unknown>).detail)
  })
}

/** The newest relayed screenshot of the chat `sessionKey` names. */
export function useComputerUseFrame(sessionKey: string | null): RelayedPicture {
  return useSyncExternalStore(computerUseRelayStore.subscribe, () => computerUseRelayStore.picture(sessionKey))
}

/** Turns whose card has seen them run: when it first did, and the newest screenshot
 *  since. Kept across a remount (the transcript drops rows that scroll away); the turn
 *  whose card saw it run least recently goes first. */
const turns = new Map<string, { since: number; picture: RelayedPicture }>()
const MAX_TURNS = 2 * MAX_SESSIONS
registerModuleStateReset(() => turns.clear())

/**
 * The relayed screenshot of one turn's card (`turnKey`, its anchor). While the turn
 * runs it is the chat's newest screenshot relayed since the anchor row was written
 * (`anchorTs`), also one that came before the card mounted, so a new turn's card never
 * shows an earlier turn's picture and a person who comes back to the chat mid-turn sees
 * this turn's. Both times are the gateway's clock, so a browser whose clock differs from
 * the gateway's drops nothing and lets nothing earlier in. When either is missing (a row
 * with no time, or a gateway that stamps no relay) the bound is this browser's clock
 * when the card first saw the turn run. Once the turn is over it
 * is the last one it showed, so an earlier card never shows a later turn's picture; a
 * card no page ever saw running shows none.
 */
export function useTurnRelayedPicture(sessionKey: string, turnKey: string, anchorTs: number | null, running: boolean): RelayedPicture {
  const [firstSeen] = useState(Date.now)
  const now = useComputerUseFrame(running ? sessionKey : null)
  const key = `${relaySessionKey(sessionKey)}\n${turnKey}`
  const kept = turns.get(key)
  const since = kept?.since ?? firstSeen
  // An ended card subscribes to nothing, so it never takes a later turn's screenshot.
  const own = anchorTs !== null && now.gatewayTs !== null
    ? now.gatewayTs >= anchorTs
    : now.lastTs !== null && now.lastTs >= since
  const fresh = now.frame !== null && own ? now : null
  useEffect(() => {
    if (!running) return
    const rec = turns.get(key) ?? { since: firstSeen, picture: NONE }
    if (fresh) rec.picture = fresh
    turns.delete(key)
    turns.set(key, rec)
    for (const old of turns.keys()) {
      if (turns.size <= MAX_TURNS) break
      turns.delete(old)
    }
  }, [key, running, fresh, firstSeen])
  return fresh ?? kept?.picture ?? NONE
}
