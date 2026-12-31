import { normalizeRunSessionKey } from '../components/workflows/runModel'
import { isChatPageSurface } from './channelOrigin'
import { sessionDisplayTitle } from './sessionDisplayTitle'

/**
 * The roster a session chip may be offered against.
 *
 * `SessionActions.sessions` decides whether a `/chat?sid=…` link or a bare slot
 * key renders as a live affordance at all, so what goes in it is a claim that
 * clicking will land somewhere: the destination is the unified chat view, and a
 * slot that view cannot render (`isChatPageSurface`) would chip to a session the
 * switch immediately clears. ABSENT is not the same as empty — see
 * `markdown/contexts.ts` — so a host that does not know which sessions exist
 * must withhold the map rather than pass one built from an unloaded snapshot.
 *
 * Shared because two pages now build it. `ChatPage` has always derived it from
 * its own `filteredSlots`; the Members page needs the identical answer for a
 * crewmate DM, whose chips navigate to that same page. Two independent copies of
 * "which slots may chip" is how the affordance and the destination drift apart.
 *
 * The value is the display title ("Untitled session" for an untitled slot,
 * never its key: the chip's own text already shows the key), used for the
 * chip's tooltip only.
 */
export type RosterSlot = { key: string; title?: string; surface?: string; mode?: string }

export function sessionTitleRoster(slots: readonly RosterSlot[]): Map<string, string> {
  return new Map(
    slots
      .filter(s => isChatPageSurface(s.surface ?? s.mode))
      .map(s => [s.key, sessionDisplayTitle(s)] as const),
  )
}

/**
 * The keys whose entry differs between two rosters: added, removed or retitled.
 * Kept per pair of maps, because every visible message asks about the same pair
 * after one sidebar change.
 */
const changedKeysCache = new WeakMap<ReadonlyMap<string, string>, WeakMap<ReadonlyMap<string, string>, readonly string[]>>()
function changedKeys(prev: ReadonlyMap<string, string>, next: ReadonlyMap<string, string>): readonly string[] {
  let byNext = changedKeysCache.get(prev)
  const cached = byNext?.get(next)
  if (cached) return cached
  const out: string[] = []
  for (const [key, title] of next) if (!prev.has(key) || prev.get(key) !== title) out.push(key)
  for (const key of prev.keys()) if (!next.has(key)) out.push(key)
  if (!byNext) { byNext = new WeakMap(); changedKeysCache.set(prev, byNext) }
  byNext.set(next, out)
  return out
}

/**
 * The text a message must contain for a change to roster key `key` to reach it.
 * A minted key `chat-<n>-<ts>` is named in prose by its full key or its short
 * name `chat-<n>`, and both contain `chat-<n>`. Any other key resolves only as
 * an exact span (`rosterKeyFrom`), after the `dashboard` prefix is dropped.
 */
function rosterNeedle(key: string): string {
  const canonical = normalizeRunSessionKey(key)
  const minted = /^(chat-\d+)-\d+$/.exec(canonical)
  return minted ? minted[1] : canonical
}

/**
 * A `memo` comparator for a component that draws `texts` against the roster:
 * React's shallow compare for every prop but `sessions`, and
 * `rosterUnchangedFor` for that one.
 */
export function propsEqualExceptRoster<P extends { sessions?: ReadonlyMap<string, string> }>(
  prev: Readonly<P>,
  next: Readonly<P>,
  texts: readonly (string | undefined)[],
): boolean {
  const prevKeys = Object.keys(prev)
  if (prevKeys.length !== Object.keys(next).length) return false
  for (const key of prevKeys) {
    if (key === 'sessions') continue
    if (!Object.prototype.hasOwnProperty.call(next, key)) return false
    if (!Object.is(prev[key as keyof P], next[key as keyof P])) return false
  }
  return rosterUnchangedFor(prev.sessions, next.sessions, texts)
}

/**
 * Whether text rendered against roster `prev` renders the same against `next`.
 *
 * The roster is rebuilt on every sidebar change, so as a prop it re-renders
 * every visible message when any one session is retitled or created. A
 * message's session chips and links resolve only spans of its own text, so a
 * change reaches it only when that text names a changed key. The test is
 * conservative: text holding `%`, `&` or `\` can spell a key in escaped form,
 * so it always counts as changed, and so does a move between absent and present
 * (absent is not empty, see `markdown/contexts.ts`).
 */
export function rosterUnchangedFor(
  prev: ReadonlyMap<string, string> | undefined,
  next: ReadonlyMap<string, string> | undefined,
  texts: readonly (string | undefined)[],
): boolean {
  if (prev === next) return true
  if (!prev || !next) return false
  const changed = changedKeys(prev, next)
  if (changed.length === 0) return true
  for (const text of texts) {
    if (!text) continue
    if (/[%&\\]/.test(text)) return false
    for (const key of changed) if (text.includes(rosterNeedle(key))) return false
  }
  return true
}
