/**
 * The memory-mode switch: replace the current session with one in a new
 * memory mode, carrying the unsent draft and any running uploads across.
 *
 * Loaded on demand (ChatPage, or a Split View pane, imports it when the user
 * picks a mode), because it runs only on that one rare click and the page's
 * main chunk is at its size budget. The caller holds the composer lock for the
 * whole call, so nothing in either session can change while this runs.
 */
import { captureForkOrigin, createSlot, deleteSlot, forkMayOpen, switchSlot } from '../../store/chatSlice'
import type { AppDispatch, AppStore } from '../../store'
import { handOverComposerUploads, landComposerAttachments, takeComposerArrivals } from '../../utils/composerSendHolds'
import { errMessage } from '../../utils/thunkError'
import { i18nT } from '../../i18n/t'
import type { MemoryMode } from '../../components/MemoryModeChip'
import { memoryModeAllowsCrewMode, runsCrewMode } from '../../lib/crewMode'
import { commitSlotSuccession, forgetSlotSuccession, recordSlotSuccession } from '../../utils/slotSuccession'
import { holdSlotUploadFailure, takeSlotUploadFailure } from '../../utils/slotUploadFailures'
import { holdSlotUploadHint, takeSlotUploadHint } from '../../utils/slotUploadHints'
import { writePaneDraft, type PaneDraft } from '../../utils/chatPaneDrafts'
import { carryComposerDraft, type DraftCarryStores } from './composerDraftCarry'

type Ref<T> = { current: T }

/** The session being replaced, as listed. */
type ReplacedSlot = {
  agent?: string | null
  agent_kind?: 'member' | 'template' | ''
  /** The agent Crew Mode turned on with, when it did. */
  crew_mode_agent?: string
  model?: string | null
  folder_id?: string | null
  color_index?: number | null
  color_hex?: string | null
  project?: string | null
}

/** The create of the session that replaces `old` (slot `from`) in `newMode`.
 *  Carry agent/project/folder/color so the recreated slot keeps its identity and
 *  placement. Crew Mode needs a Persistent chat (an Incognito or Temporary session
 *  may not open sessions), so leaving Persistent also leaves the conductor: the
 *  replacement is created agent-less, on the default template. */
function replacementOpts(old: ReplacedSlot | undefined, from: string, newMode: MemoryMode, mode: string | undefined) {
  const leavesCrewMode = runsCrewMode(old?.agent, old?.agent_kind, old?.crew_mode_agent) && !memoryModeAllowsCrewMode(newMode)
  const agent = leavesCrewMode ? undefined : old?.agent || undefined
  return {
    agent,
    agent_kind: agent ? old?.agent_kind || undefined : undefined,
    model: old?.model || undefined,
    mode,
    memory_mode: newMode,
    folder_id: old?.folder_id ?? null,
    color_index: old?.color_index ?? null,
    color_hex: old?.color_hex ?? null,
    project: old?.project ?? null,
    projectFromSlot: from,
    activate: false,
  }
}

export interface MemorySwitchContext extends DraftCarryStores {
  dispatch: AppDispatch
  store: AppStore
  /** The session being replaced, as listed. */
  slot: ReplacedSlot | undefined
  mode: string | undefined
  composerMountedRef: Ref<boolean>
  showActionError: (message: string) => void
  setActionError: (error: { message: string; preserveOnSwitch: true }) => void
}

/**
 * Create the replacement, carry the draft into it and switch to it. Returns
 * whether the old slot handed everything over and may be deleted.
 */
export async function runMemorySwitch(
  c: MemorySwitchContext,
  from: string,
  newMode: MemoryMode,
  attempt: { timedOut: boolean },
): Promise<boolean> {
  const unknownError = () => i18nT('pages.chatPage.unknown_error')
  // Create-first-then-delete: deleting the active slot first
  // would make deleteSlot jump focus to a sibling. Creating and
  // switching first makes the new slot active, so the delete skips the
  // sibling navigation.
  // Created in the background so the unsent draft can move to the new slot
  // BEFORE it activates: the slot-change effect restores the incoming slot's
  // draft, which for a fresh slot is empty, and the old slot (where the
  // draft lives) is deleted afterwards.
  let created: { key?: string } | undefined
  // The pending action numbers this create (`requestSeq`) synchronously, so
  // the origin read right after it carries the create's own number.
  const creating = c.dispatch(createSlot(replacementOpts(c.slot, from, newMode, c.mode)))
  const origin = captureForkOrigin(c.store.getState())
  try { created = await creating.unwrap() } catch (error) {
    c.showActionError(errMessage(error) || unknownError())
    return false
  }
  const next = created?.key
  if (!next) return false
  // The lock timed out, or the page unmounted while the create ran (its
  // composer refs are detached and may not match what the user now has):
  // the composer may have changed since, so keep both sessions untouched.
  if (attempt.timedOut || !c.composerMountedRef.current) return false
  const activeNow = () => c.store.getState().chat.activeSlot
  // An aborted switch keeps the old session, so the replacement would be a
  // stray empty one. Drop it -- unless the user is now looking at it, where
  // deleting it would yank them to a sibling.
  const dropReplacement = (report: boolean) => {
    if (activeNow() === next) return
    void c.dispatch(deleteSlot(next)).unwrap().catch(error => {
      if (report) c.showActionError(errMessage(error) || unknownError())
    })
  }
  // The user moved to another session while the create was in flight, or
  // went to one and came back: the switch is abandoned, by the rule every
  // create follows (`forkMayOpen`). Switching to `next` would undo where
  // they went, and deleting the old slot would destroy the draft it still
  // holds. Drop the unused replacement instead. The switch also requires
  // that the active slot and the composer still show `from`, because it
  // carries the composer of `from` and deletes `from`: an automatic move off
  // `from`, which `forkMayOpen` allows, leaves no composer of `from` to carry.
  if (!forkMayOpen(c.store.getState(), origin) || activeNow() !== from || c.composerSlotRef.current !== from) {
    dropReplacement(true)
    return false
  }
  // Read the live composer, not the stored draft: the debounced draft save
  // may not have caught the last keystrokes yet.
  const carriedFiles = carryComposerDraft(c, from, next)
  // Watch for the user going back to the old session while the switch loads:
  // once they have used it again it is no longer ours to delete, even if they
  // moved on again before the switch resolved.
  let left = false
  let revisited = false
  const unsubscribe = c.store.subscribe(() => {
    const now = activeNow()
    if (now !== from) left = true
    else if (left) revisited = true
  })
  // Recorded before the switch: `switchSlot.pending` makes `next` active at
  // once, and a host embedding `from` (an app's ChatPanel) must
  // already know it is the hand-over, not an unrelated change of session.
  // Pending until the hand-over below: an attachment failure that lands
  // meanwhile stays with `from`, which keeps it if the switch fails.
  recordSlotSuccession(from, next, { pending: true })
  try {
    await c.dispatch(switchSlot({ key: next, requestSeq: origin.seq })).unwrap()
  } catch (error) {
    forgetSlotSuccession(from, next)
    // The rejected switch moves the view back to the old slot, and the
    // slot-change effect clears any error not marked to survive a switch --
    // which would erase the only report that the switch failed.
    c.setActionError({ message: errMessage(error) || unknownError(), preserveOnSwitch: true })
    // Silent: a cleanup failure must not replace the switch failure, and a
    // replacement that 404ed has nothing left to delete. After a timeout or
    // an unmount the replacement may hold the user's work, so it is kept,
    // as on the success path below.
    if (!attempt.timedOut && c.composerMountedRef.current) dropReplacement(false)
    return false
  } finally {
    unsubscribe()
  }
  // Timed out or unmounted while the switch loaded: the old slot's draft
  // and uploads may have moved on since. Keep both sessions.
  if (attempt.timedOut || !c.composerMountedRef.current) {
    forgetSlotSuccession(from, next)
    return false
  }
  if (revisited || activeNow() === from) {
    forgetSlotSuccession(from, next)
    dropReplacement(true)
    return false
  }
  // Each upload still running from the old slot moves to the replacement
  // with its hold (see uploadFiles). One that already finished while the
  // switch loaded landed in the old slot's draft after the carry above -- or
  // waits undrained in its arrivals -- so move it across too, otherwise it
  // is deleted with the old slot. A failure held for the old slot moves too;
  // the hold shows it at once on the page showing `next`.
  commitSlotSuccession(from)
  const heldFailure = takeSlotUploadFailure(from)
  if (heldFailure) holdSlotUploadFailure(next, heldFailure)
  // A refusal held for `from` moves too, and its Upload anyway now sends there.
  const heldHint = takeSlotUploadHint(from)
  if (heldHint) holdSlotUploadHint(next, { message: heldHint.message, offer: heldHint.offer && { ...heldHint.offer, target: next } })
  handOverComposerUploads(from, next)
  const late = [...(c.fileDrafts.current[from] ?? []), ...takeComposerArrivals(from)]
    .filter((p, i, all) => !carriedFiles.includes(p) && all.indexOf(p) === i)
  // Through the arrival registry, which persists until a composer showing
  // `next` drains it.
  landComposerAttachments(next, late)
  return true
}

export interface PaneMemorySwitchContext {
  dispatch: AppDispatch
  store: AppStore
  slot: ReplacedSlot | undefined
  /** False once the pane is gone (closed while the switch ran). */
  mountedRef: Ref<boolean>
  /** The pane's live composer, read the moment the replacement takes its place. */
  readDraft: () => PaneDraft
  /** Shows `next` where the pane is (SessionGridView's `fillLeaf`). */
  replace: (next: string) => void
  /** Moves the host page's own draft of `from` to `next` (ChatPage's `carryComposerDraft`). */
  carryHostDraft?: (from: string, next: string) => void
  showError: (message: string) => void
}

/**
 * The same switch for a Split View pane: the replacement takes the pane's place
 * in the split, with the pane's unsent draft and running uploads. When the pane
 * shows the main chat's own session, the main chat moves to the replacement
 * first, so the delete of `from` lands on no sibling. Returns whether the pane
 * handed over and `from` may be deleted; otherwise both sessions are kept.
 */
export async function runPaneMemorySwitch(
  c: PaneMemorySwitchContext,
  from: string,
  newMode: MemoryMode,
  attempt: { timedOut: boolean },
): Promise<boolean> {
  const unknownError = () => i18nT('pages.chatPage.unknown_error')
  // A pane's session is a dashboard chat (the grid only tiles those), created
  // with no surface mode, as the pane's own New session is.
  let next: string | undefined
  try { next = (await c.dispatch(createSlot(replacementOpts(c.slot, from, newMode, undefined))).unwrap()).key } catch (error) {
    c.showError(errMessage(error) || unknownError())
    return false
  }
  // Timed out, or the pane was closed while the create ran: keep both sessions.
  const keepBoth = () => attempt.timedOut || !c.mountedRef.current
  if (!next || keepBoth()) return false
  // Before the switch below, whose slot-change restore shows the draft of `next`.
  c.carryHostDraft?.(from, next)
  if (c.store.getState().chat.activeSlot === from) {
    // Recorded before the switch, as on the main chat, so the session tabs
    // hand a pinned tab of `from` to its replacement.
    recordSlotSuccession(from, next, { pending: true })
    try {
      await c.dispatch(switchSlot({ key: next })).unwrap()
    } catch (error) {
      forgetSlotSuccession(from, next)
      if (keepBoth()) return false
      c.showError(errMessage(error) || unknownError())
      // The rejected switch moves the main chat back to `from`: the
      // replacement is a stray empty session.
      if (c.store.getState().chat.activeSlot !== next) void c.dispatch(deleteSlot(next)).unwrap().catch(() => {})
      return false
    }
    if (keepBoth()) {
      forgetSlotSuccession(from, next)
      return false
    }
    commitSlotSuccession(from)
  } else {
    // Committed at once, as nothing below fails: a capture still running for `from` lands in `next`.
    recordSlotSuccession(from, next)
  }
  // One synchronous step, so no upload can finish between the hand-over of the
  // running uploads and the draft read: the replacement pane takes this draft
  // on mount, and each upload lands in the replacement when it finishes.
  writePaneDraft(next, c.readDraft())
  handOverComposerUploads(from, next)
  c.replace(next)
  return true
}
