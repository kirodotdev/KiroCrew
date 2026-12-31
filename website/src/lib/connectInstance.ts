/**
 * connectInstanceInto — THE single "bring one tunnel up and record it" step,
 * shared by every path that connects an instance: the manual select/reconnect
 * (useSelectInstance, driven by tab clicks and the ⌘/Ctrl+digit chord) and the
 * proactive auto-connect (useAutoConnectInstances). Keeping both on one unit is
 * the same "single owner" discipline useSelectInstance already documents — a
 * future change to how a connect result maps onto the warm store lands in both
 * automatically instead of drifting.
 *
 * Contract:
 *  - Fires POST /api/instances/{id}/connect (idempotent server-side: tunnel-up
 *    → validate-over-tunnel → re-mint token → 502 on genuine failure).
 *  - On a `connected` result carrying a live port + token, writes the `warm`
 *    entry so the pane can render its iframe with no further round-trip. The
 *    one exception is a page served on another port than the gateway's own,
 *    which first gets a token naming its port (lib/paneCredential.ts).
 *  - NEVER touches `activeId`. Selection is a separate concern owned by the
 *    caller (useSelectInstance activates the pane; auto-connect must not yank
 *    the user to a background tunnel it just raised).
 *  - Returns the tunnel status so callers can branch (e.g. surface the error).
 *    Rejections propagate — react-query's mutation and the auto-connect fan-out
 *    each handle failure their own way (in-pane error panel / silent backoff).
 *    Each rejection's message is also stored per crew (`setConnectError`) for
 *    the in-pane panel, which cannot see a tab click's or auto-connect's own
 *    mutation.
 *  - Journals the outcome through `paneLog` under `via`. Every warm-writer —
 *    the manual select, the auto-connect fan-out, the viewport's auto-warm and
 *    its Retry — funnels through here, so the journal block exists once. Before
 *    this unit journaled, it was the one silent warm path: a
 *    connect that came back `connected` but with no port or no token left the
 *    PREVIOUS warm entry (a dead port) standing, so the pane kept its stale src,
 *    the tab still rendered an iframe, and the user saw only "loading" — with
 *    nothing in the journal, because the viewport's own warm paths log and this
 *    one did not. A rejection is journaled here too, then re-thrown unchanged.
 */
import { api } from '../api/client'
import { paneLog } from './paneLog'
import { paneCredentialFor } from './paneCredential'
import { clearConnectBackoff } from './connectBackoff'
import { setConnectError, setWarm, type WarmConn } from '../store/instancesSlice'
import type { AppDispatch } from '../store'
import { errMessage } from '../utils/thunkError'

/**
 * Which caller asked. One checked vocabulary for the journal's `via` field, so
 * a log reader learns five names once: `select` (tab click / ⌘-digit chord),
 * `auto-connect` (the web-app-load fan-out), `auto-warm` (the viewport
 * pre-mounting already-connected panes after a poll), `retry` (the in-pane
 * error panel's Retry button), `link` (a `kirocrew://chat?crew=` link asking,
 * with auto-connect off, whether the crew's tunnel is up).
 */
export type ConnectVia = 'select' | 'auto-connect' | 'auto-warm' | 'retry' | 'link'

// Connects whose credential has not landed yet, per crew, on every path that
// connects (the card's Reconnect, a select, an auto-connect). A kept pane's
// hold does not lapse while one is outstanding (KeptOfflinePane), since the
// same-port credential can land after the grace.
const inFlight: Record<string, number> = {}

/** Whether a connect for `id` is still waiting on its result. */
export function connectInFlight(id: string): boolean {
  return (inFlight[id] ?? 0) > 0
}

/**
 * `rebuild` asks the gateway to tear the existing tunnel down and spawn a fresh
 * forwarder on a different local port (the freed one is excluded from the
 * allocation) before answering, instead of the idempotent
 * "already connected, here is its status". Only Retry sets it, and only after a
 * load watchdog fired on a document that DID navigate — the case where every
 * probe says the tunnel is healthy yet the pane never finishes loading its
 * module graph (one stalled stream). The journal carries the flag so a later
 * `warm` line can be read as "new tunnel" rather than "same tunnel again".
 *
 * `onlyIfConnected` is the mirror image, for auto-warm: answer an already-up
 * tunnel exactly like a plain connect, but never bring one up and never touch
 * the connect intent. The gateway decides under its own manager lock, so an
 * auto-warm racing an explicit disconnect cannot re-open the tunnel the user
 * just closed; a tunnel that is not up comes back as a non-connected status,
 * which this step journals as `warm-declined` and leaves the pane alone.
 *
 * `beforeWarm` runs once the connect is admitted, just before the warm entry is
 * written (a crew link records the crew as opened there, lib/crewWarmSet.ts).
 */
export async function connectInstanceInto(
  dispatch: AppDispatch,
  id: string,
  via: ConnectVia = 'select',
  opts: { rebuild?: boolean; onlyIfConnected?: boolean; beforeWarm?: () => void } = {},
) {
  inFlight[id] = (inFlight[id] ?? 0) + 1
  try {
    return await connectAndWarm(dispatch, id, via, opts)
  } finally {
    if (--inFlight[id] <= 0) delete inFlight[id]
  }
}

async function connectAndWarm(
  dispatch: AppDispatch,
  id: string,
  via: ConnectVia,
  opts: { rebuild?: boolean; onlyIfConnected?: boolean; beforeWarm?: () => void },
) {
  const rebuild = !!opts.rebuild
  const onlyIfConnected = !!opts.onlyIfConnected
  // A person asked for this crew, so auto-connect's backoff starts over: they may
  // have just fixed what kept it failing (lib/connectBackoff.ts).
  if (via === 'select' || via === 'retry') clearConnectBackoff(id)
  let st
  try {
    // The options object is passed only when set, so the plain call keeps the
    // signature every existing caller and test spies on.
    st = await (rebuild
      ? api.connectInstance(id, { rebuild: true })
      : onlyIfConnected
        ? api.connectInstance(id, { onlyIfConnected: true })
        : api.connectInstance(id))
  } catch (err) {
    paneLog('warm-failed', { id, via, rebuild: rebuild || undefined, error: (err as Error)?.message || 'unknown' })
    dispatch(setConnectError({ id, error: errMessage(err) }))
    throw err
  }
  if (st.state === 'connected' && st.local_port && st.token) {
    // The gateway's token names the gateway's own port. A page served through a
    // forward on another port gets one naming its own here, before the warm entry
    // exists, so a frame never mounts with a credential the crew's CSP refuses
    // (lib/paneCredential.ts). Failing that is a failed connect, not a warm entry.
    let conn: WarmConn
    try {
      conn = await paneCredentialFor(id, { port: st.local_port, token: st.token })
    } catch (err) {
      paneLog('warm-failed', { id, via, rebuild: rebuild || undefined, stage: 'pane-credential', error: (err as Error)?.message || 'unknown' })
      dispatch(setConnectError({ id, error: errMessage(err) }))
      throw err
    }
    // A connect re-mints a token every time, but the mint does not revoke its
    // predecessor, so a token minted seconds ago for this same port is still
    // valid. Keeping the mounted token on an unchanged port is only safe when
    // this write lands against a tunnel that was ALREADY live — that is exactly
    // the `onlyIfConnected` (auto-warm) path, which the gateway answers only for
    // an up tunnel. There the pane is already loading on a working credential,
    // so the redundant re-mint must not churn the iframe src and reload it.
    // Every other path can be bringing a tunnel back UP: `auto-connect` fires on
    // focus/visibility to revive a dropped forwarder (warm-but-not-connected is
    // its target) and the gateway re-prefers the same local port, so the mounted
    // token is the dead one and the fresh mint is the live credential — keeping
    // it would leave the failed pane unreloaded until Retry. `select`/`retry`
    // reconnect the same way, and a rebuild answers on a new port. All of those
    // leave the flag off and take the fresh token.
    const keepTokenIfPortUnchanged = onlyIfConnected
    opts.beforeWarm?.()
    clearConnectBackoff(id)
    dispatch(setWarm({ id, conn, keepTokenIfPortUnchanged }))
    paneLog('warm', { id, port: conn.port, via, rebuild: rebuild || undefined })
  } else {
    // Same shape as the viewport's own `warm-declined`: the response says
    // something other than "connected with a port and a token", and whatever
    // warm entry existed before is left exactly as it was.
    paneLog('warm-declined', {
      id,
      via,
      state: st.state,
      hasPort: !!st.local_port,
      hasToken: !!st.token,
      error: st.error || undefined,
      reason: st.diagnosis?.reason || undefined,
    })
  }
  return st
}
