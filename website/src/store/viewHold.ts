/**
 * What the chat page shows while a chat the person clicked is being read.
 *
 * The store moves to the clicked chat at the click (`switchSlot.pending`), and everything
 * beside the page follows it there: the sidebar marks the row, the tab title changes. The
 * page itself keeps the chat it shows until the rows of the clicked one are in the store,
 * and then changes once. So a switch costs the page one change instead of a loading round
 * and the changes after it, and the click is marked in the frame it happens in. A chat whose
 * rows the store has already is not waited for: the page changes with the click.
 *
 * The page reads the store through `ViewHold.store`, a store with the same contents that,
 * while held, answers with the state from before the click and reports no change. Nothing
 * else about a switch differs: one read, one `activeSlot`, the same reducers, the same
 * order of actions. Ending a hold at any moment shows exactly the page there would be
 * without one, which is why every doubt ends it: an answer that takes longer than
 * `HOLD_LIMIT_MS`, input (`watchInput`), and a store that has gone to another chat.
 *
 * The held state is valid because it is the state the page's last paint was made from: it is
 * taken at the click, before the switch is dispatched, and dropped when the hold ends. It is
 * one reference, kept for at most the limit, so there is nothing to evict.
 */
import type { AppStore, RootState } from '.'

/** How long the page may keep the old chat. Past it, the loading state says that the click
 *  was heard. */
export const HOLD_LIMIT_MS = 150

/** A page that waits for a chat's rows. `null` in its place means the page shows the store as
 *  it is. */
interface Hold {
  /** The chat being opened. */
  readonly key: string
  /** The state the page shows. */
  readonly shown: RootState
}

type HoldEvent =
  /** A person picked a chat; sent before its `switchSlot` is dispatched. */
  | { type: 'pick'; key: string }
  | { type: 'store' }
  | { type: 'limit' }
  | { type: 'input' }

/** Every move of a hold. Returns *hold* itself when *event* changes nothing. */
function nextHold(hold: Hold | null, event: HoldEvent, live: RootState): Hold | null {
  if (event.type === 'pick') {
    if (hold) return hold.key === event.key ? hold : { key: event.key, shown: hold.shown }
    const { activeSlot, slotLoading } = live.chat
    // Only a chat that is on screen can stay on screen.
    if (!activeSlot || slotLoading || activeSlot === event.key) return null
    return { key: event.key, shown: live }
  }
  if (!hold || event.type !== 'store') return null
  // Its rows are here, its open failed, or the store has gone to another chat: nothing to wait for.
  return live.chat.activeSlot === hold.key && live.chat.slotLoading ? hold : null
}

export interface ViewHoldEnv {
  /** Run *run* after *ms*. Returns the cancel. */
  later(run: () => void, ms: number): () => void
  /** The page is about to change. */
  changing(): void
  /** Call *apply* and commit what it changes before returning. */
  commit(apply: () => void): void
  /** Whether the tab is on screen: nobody sees the page of a hidden one, and its timers run late. */
  visible(): boolean
  /** Call *end* before any input meets the page. Returns the stop. */
  watchInput(end: () => void): () => void
}

export interface ViewHold {
  /** The store the page reads. */
  readonly store: AppStore
  /** The person picked *key*: keep the page as it is until that chat's rows are here.
   *  Called right before the `switchSlot` it announces. */
  begin(key: string): void
  /** The chat being opened while the page still shows another, or null. */
  held(): string | null
  /** Whether the page draws one chat, which is the only thing that can be held. */
  setAllowed(allowed: boolean): void
  /** The page is gone: stop everything, tell nobody. */
  dispose(): void
}

const liveStores = new WeakMap<object, AppStore>()

/** The store behind *store*: itself, or for a held page's store the one it stands in front of. */
export function liveStoreOf(store: AppStore): AppStore {
  return liveStores.get(store) ?? store
}

const nothing = () => {}

export function createViewHold(live: AppStore, env: ViewHoldEnv): ViewHold {
  const listeners = new Set<() => void>()
  let hold: Hold | null = null
  let allowed = true
  let leaveLive = nothing
  let cancelLimit = nothing
  let stopWatching = nothing

  // A copy: a listener may leave while it is called.
  const publish = () => { for (const listener of [...listeners]) listener() }

  const move = (event: HoldEvent) => {
    const before = hold
    hold = nextHold(before, event, live.getState())
    if (hold === before) return
    if (hold?.key !== before?.key) {
      cancelLimit()
      cancelLimit = hold ? env.later(() => move({ type: 'limit' }), HOLD_LIMIT_MS) : nothing
    }
    if (!before) stopWatching = env.watchInput(() => move({ type: 'input' }))
    if (hold) return
    stopWatching()
    stopWatching = nothing
    env.changing()
    // Inside a dispatch the commit belongs to whoever dispatched, as for any other change: what
    // the answer changes beside the page is in the same one.
    if (event.type === 'store') publish()
    else env.commit(publish)
  }

  const store: AppStore = {
    ...live,
    getState: () => hold ? hold.shown : live.getState(),
    subscribe(listener) {
      if (listeners.size === 0) leaveLive = live.subscribe(() => { if (hold) move({ type: 'store' }); else publish() })
      listeners.add(listener)
      return () => {
        if (listeners.delete(listener) && listeners.size === 0) leaveLive()
      }
    },
  }
  liveStores.set(store, live)

  return {
    store,
    begin(key) {
      if (hold || (allowed && listeners.size > 0 && env.visible())) move({ type: 'pick', key })
    },
    held: () => hold?.key ?? null,
    setAllowed(next) { allowed = next },
    dispose() {
      hold = null
      cancelLimit()
      stopWatching()
      cancelLimit = stopWatching = nothing
    },
  }
}
