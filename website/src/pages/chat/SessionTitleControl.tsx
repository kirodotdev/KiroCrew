import { useEffect, useId, useRef, useState } from 'react'
import { usePaneOnline } from '../../lib/offlineReading'
import { EyeOff, Loader, Pen, Pin, Sparkles, Undo2, VenetianMask } from 'lucide-react'
import { useImeGuard } from '../../hooks/useImeGuard'
import { useConnected, useGatewayConnecting } from '../../hooks/useConnected'
import { offlineProps } from '../../utils/offline'
import { OfflineReasonRow } from '../../components/OfflineMenuReason'
import useHeldWindow from '../../hooks/useHeldWindow'
import { claimSlotTitleGeneration, useSlotTitleGenerating } from '../../hooks/slotTitleGeneration'
import { Btn, Input } from '../../components/ui'
import Clickable from '../../components/Clickable'
import { MOVE_UNDO_MS } from '../../components/MoveUndoBar'
import TypewriterText from '../../components/TypewriterText'
import { useQueryClient } from '@tanstack/react-query'
import { useAppDispatch, useAppSelector, useAppStore } from '../../store'
import { sseSlotTitle } from '../../store/dashboardSlice'
import { api } from '../../api/client'
import { errMessage } from '../../utils/thunkError'
import { i18nT } from '../../i18n/t'
import { uiLocation } from '../../uiLocations/uiLocation'
import { isUntitledSession, sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { slotRowByKey } from '../../store/slotIndex'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

/**
 * SessionTitleControl — the session title as ONE editable control: the
 * memory-mode glyph, the title (click / Enter to rename inline), the Pen that
 * reveals on `group/header` hover, and the Sparkles button that asks the LLM
 * for a new title (spinner while it runs).
 *
 * Shared by the single-session header (ChatTitleOverlay) and every split-view pane
 * header (ChatPane) so the two cannot drift again — the pane header used to
 * render a bare title span with neither affordance (#9727). The HOST supplies
 * the `group/header` hover target; this control only renders the row.
 *
 * `editing` / `onEditingChange` are optional controlled state: ChatPage pins
 * its editor to the slot it opened on (`editingTitleSlot`) and opens it from
 * the header menu too, so it owns the flag; a pane leaves both unset and the
 * control keeps the flag itself.
 *
 * Failures are reported through `onError(message, title)`, never rendered
 * here: each host owns its own error surface (ChatPage's action banner, the
 * pane's inline ErrorNotice).
 */

/**
 * Per-slot recovery state for a refused rename (#10203, ported from the main
 * header so every host shares one failure semantics). `gen` is a monotonic
 * attempt generation: a recovery may apply ONLY while its own attempt is still
 * the slot's latest, so a delayed recovery can never overwrite anything a newer
 * attempt (failed or successful) did — title equality alone cannot tell a stale
 * optimistic value from a newer confirmed rename to the identical string.
 * `baseline` is the last CONFIRMED title, advanced only by a resolved rename
 * or a value the server re-read returned, and only when that confirmation is
 * newer (`confirmedGen`) than the last one applied, so a late-arriving older
 * success can never replace a newer confirmed write; `inflight` counts this slot's own
 * un-settled optimistic titles (a count, not a set: two overlapping attempts
 * at the identical string must both stay marked until each settles, or the
 * first to settle would unmark the second and a later commit could take that
 * still-optimistic value as a confirmed baseline), so a store title outside
 * that set refreshes the baseline at commit time (a success here, or another
 * client's rename delivered over SSE). The entry is dropped when the last
 * pending attempt settles.
 *
 * Module-level and keyed by slot, not per control instance: the main header
 * re-targets one instance across slots and split view mounts one per pane, and
 * the guard is about the SLOT, so every mount must see the same record.
 */
type RenameRecovery = { baseline: string; inflight: Map<string, number>; gen: number; confirmedGen: number }

/**
 * How long the Undo offer stays after a generated title lands: the same
 * horizon as the session-move undo bar, so the product has one undo window.
 */
const UNDO_WINDOW_MS = MOVE_UNDO_MS
// The rename route keeps `title.strip()[:200]` (chat_title.py). Without a cap
// the editor accepts a longer name, the optimistic write shows all of it, and
// the server's trailing cut only surfaces on a later re-read -- the typed tail
// is lost silently. Same figure as the task-run rename field (ProjectsPage).
// JS `maxLength` counts UTF-16 units and the server counts code points, so
// the client cap is never looser than the server's.
const TITLE_MAX_LENGTH = 200
const renameRecovery = new Map<string, RenameRecovery>()
/** Test seam: no rename in flight, as at load. */
function __resetRenameRecoveryForTests(): void {
  renameRecovery.clear()
}
registerModuleStateReset(__resetRenameRecoveryForTests)

export default function SessionTitleControl({
  slotKey,
  title,
  compact,
  editing: editingProp,
  onEditingChange,
  onError,
  onAttempt,
}: {
  slotKey: string
  title: string
  /** Pane typography (13px, strong text, smaller glyphs) instead of the main header's. */
  compact?: boolean
  editing?: boolean
  onEditingChange?: (editing: boolean) => void
  /** Rename / regenerate failure: `message` is the error text, `title` the i18n lead. */
  onError?: (message: string, title: string) => void
  /**
   * A new rename or regenerate is starting. A host that shows `onError` as a
   * persistent notice clears it here, so a stale "Couldn't rename" never sits
   * beside the spinner of the attempt that supersedes it.
   */
  onAttempt?: () => void
}) {
  const paneOnline = usePaneOnline()
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const queryClient = useQueryClient()
  const memoryMode = useAppSelector((s) => slotRowByKey(s.dashboard.slots, slotKey)?.memory_mode)
  // Pinning from the header menu moves the row to the sidebar's pinned group,
  // often out of view, so the header itself has to show the state: without
  // it a pin or unpin from the chevron gave no visible sign it took.
  const pinned = useAppSelector((s) => !!slotRowByKey(s.dashboard.slots, slotKey)?.pinned)
  const [localEditing, setLocalEditing] = useState(false)
  const editing = editingProp ?? localEditing
  // Read here rather than taken as a prop: three hosts render this control
  // (ChatPane, ChatTitleOverlay, MobileTopBar) and an optional prop would let
  // any of them mount it ungated.
  const connected = useConnected()
  const connecting = useGatewayConnecting()
  // An offline refusal is not a failure: nothing was sent, so it is neutral and
  // sits where `onError`'s danger notice would, not in it.
  const [offlineRefused, setOfflineRefused] = useState(false)
  // Set by a commit the gate refused, and read by `closeEditor`: TitleEditor
  // calls onCommit then onClose unconditionally, so without this the editor
  // would close on the same keystroke and take the typed name with it.
  const offlineKeepOpen = useRef(false)
  const wasConnected = useRef(connected)
  useEffect(() => {
    if (connected && !wasConnected.current) setOfflineRefused(false)
    wasConnected.current = connected
  }, [connected])
  // Enter commits by BLURRING, so a refused commit leaves the editor on screen
  // with focus on `document.body`, which the focus contract below forbids.
  // Restored from an effect rather than from `closeEditor`, so both hosts use
  // one mechanism: the sidebar's row remounts its textarea on this render and
  // only an effect sees the live node. Focus goes to the editor, not the
  // trigger: the editor is what stayed.
  //
  // Keyed on a COUNTER, not on `offlineRefused`: a second refused Enter leaves
  // that flag already true, so a flag-keyed effect would never re-run and the
  // repeat refusal would strand focus. Armed from `closeEditor` on an ENTER
  // close only: a click on non-focusable content also leaves focus on body, so
  // body alone cannot tell Enter from a pointer blur, and pulling focus back
  // after a click is the context change the contract below forbids.
  const [refocusTick, setRefocusTick] = useState(0)
  useEffect(() => {
    if (!refocusTick) return
    const raf = requestAnimationFrame(() => {
      if (document.activeElement !== document.body) return
      editorInputRef.current?.focus({ preventScroll: true })
    })
    return () => cancelAnimationFrame(raf)
  }, [refocusTick])
  const setEditing = (next: boolean) => { setLocalEditing(next); onEditingChange?.(next) }
  // Leaving the slot abandons the draft (the editor below is mounted per edit,
  // so closing it drops the text). Mirrors ChatPage's `activeSlot` effect for
  // the uncontrolled case; a controlled host resets its own flag.
  useEffect(() => { setLocalEditing(false) }, [slotKey])
  // Keyed by slot, not a bare boolean: the main header re-targets this same
  // instance when the user switches sessions mid-generation, and the spinner
  // must follow the slot that is generating, not the one in front. Read from
  // the per-slot set every title control shares, so each pane and menu showing
  // the slot shows the spinner and none of them starts a second generation.
  const generating = useSlotTitleGenerating(slotKey)
  // One-shot undo for a generated title. Auto-title replaces a name the user
  // may have typed with no confirm, and cold readers refused to press it for
  // exactly that reason (UX rounds); the previous name is kept here and
  // offered back inline until the user does something else with the title
  // (edit, another generate, a switch of slot) or the generated title is no
  // longer what the header shows. Keyed by slot like the spinner, so the main
  // header re-targeting to another session does not offer the wrong name back.
  const [undoable, setUndoable] = useState<{ slot: string; previous: string; next: string } | null>(null)
  const undo = undoable && undoable.slot === slotKey && undoable.next === title ? undoable : null
  // The title moving on ENDS the offer, it does not merely hide it: a title
  // that bounces away and back to the generated string (two remote renames
  // inside the window) must not bring a stale Undo back, because pressing it
  // would then write the pre-generation name over a rename this client never
  // offered to undo (GPT lane on `ee8eb9ab0`).
  useEffect(() => {
    if (undoable && undoable.slot === slotKey && undoable.next !== title) setUndoable(null)
  }, [undoable, slotKey, title])
  // Retargeting the control (the main header switching sessions) ends the
  // offer outright, and a generation that completes for a slot this instance
  // no longer shows must not create one: the offer is for the title the user
  // is looking at when it lands.
  // Polite confirmation of a CONFIRMED rename. Focus returns to the renamed
  // trigger, whose accessible name is the new title, but focus does not move
  // (the trigger was focused before the editor opened), so no engine
  // re-announces it; nothing else would say the rename took. One always-mounted
  // region whose text changes (mounting a region pre-filled is not announced),
  // written only when the server accepted the write and this control still
  // shows that slot -- never from the optimistic dispatch or the failure path,
  // whose existing notice is the host's.
  const [renameAnnouncement, setRenameAnnouncement] = useState('')
  const slotRef = useRef(slotKey)
  useEffect(() => { slotRef.current = slotKey; setUndoable(null); setRenameAnnouncement('') }, [slotKey])
  // Where focus goes when the editor closes. Closing unmounts the focused
  // input, and a browser then drops focus to `document.body`: the next Tab
  // restarts the header's tab sequence and a screen reader hears nothing
  // (ARIA APG: focus must not fall to body when the focused element goes).
  // Enter and Escape both return focus to the title trigger, the element the
  // editor was opened from (the APG edit-in-place pattern). It is NOT the
  // composer: the composer sends on Enter keydown and a posted turn has no
  // undo, so any design that hands the caret to it right after the Enter that
  // committed the rename gives a held key, a double tap or an IME commit a
  // path to post an unfinished draft (three review rounds found one each;
  // #13533). The trigger is inert, so nothing that reaches it can send.
  // A pointer blur (the user clicked somewhere) moves nothing: redirecting
  // focus off the element they chose would be the unexpected context change
  // WCAG 3.2.2 forbids.
  //
  // The commit runs on Enter's KEYDOWN and the trigger activates on Enter
  // keydown too, so the key still held from the commit must not reopen the
  // editor on auto-repeat. The trigger's onClick ignores a repeat keydown
  // (e.repeat is set on every auto-repeat event and never on a fresh press),
  // which covers the whole hold without a clock: a timed latch let a hold
  // longer than its grace period reopen the editor once per period.
  const titleTriggerRef = useRef<HTMLDivElement | null>(null)
  const editorInputRef = useRef<HTMLInputElement>(null)
  const closeEditor = (reason: 'enter' | 'escape' | 'blur') => {
    // A commit the offline gate refused keeps the editor AND its draft: nothing
    // was sent, so closing here would discard the typed name. Escape still
    // closes, because that is an explicit discard and never runs a commit.
    if (offlineKeepOpen.current && reason !== 'escape') {
      offlineKeepOpen.current = false
      if (reason === 'enter') setRefocusTick(t => t + 1)
      return
    }
    offlineKeepOpen.current = false
    setEditing(false)
    if (reason === 'blur') return
    requestAnimationFrame(() => titleTriggerRef.current?.focus({ preventScroll: true }))
  }
  // The offer is a WINDOW, not a permanent state: while it stands it occupies
  // the Auto-title button's place (two-action row), so a user who wants to
  // re-roll a disliked name must otherwise Undo first. It closes on its own
  // after UNDO_WINDOW_MS (the session-move undo bar's horizon, so the product
  // has one undo window) and when the user opens the editor -- both are
  // "I have moved on" signals. (Re-rolling under a parked pointer, where the
  // window below is held open, is Undo then Auto-title: two clicks.)
  // Suspended while the pointer is over the row or focus is inside it -- the
  // session-move undo bar's rule, and its clock: `useHeldWindow` is the one
  // deadline/hold/remainder implementation both undo offers run on. The
  // tooltip that persuaded the user to press Auto-title promises the way back,
  // so the window must not run out under a hand that is still weighing the new
  // name (UX round on `05b6a996e`). The hold here is not keyed to the offer:
  // the pointer is on the button that was just pressed when the offer lands,
  // and the hook holds a FULL window for a fresh offer under a standing hold.
  // Pointer and focus are tracked apart and EITHER holds: one flag for both
  // would let a pointer leaving the row release a hold that keyboard focus
  // inside it still owns (GPT lane on `dc1ae57ac`).
  const [hovered, setHovered] = useState(false)
  const [focused, setFocused] = useState(false)
  useHeldWindow(undoable, UNDO_WINDOW_MS, hovered || focused, () => setUndoable(null))

  const report = (e: unknown, leadKey: string, vars?: Record<string, string>) =>
    onError?.(errMessage(e) || i18nT('pages.chatPage.unknown_error'), i18nT(leadKey, vars))

  const commit = (draft: string) => {
    const refused = draft.trim()
    if (!refused || refused === title) return
    // Re-checked here, not only where the editor opens: the gateway can drop
    // while the editor is open. Mirrors the sidebar folder rename's commit.
    if (!connected) {
      // Only while an editor is open, because only `closeEditor` consumes this.
      // Undo also commits, from the read-only branch where no editor exists, so
      // arming it there would leave a latch for the next successful rename's
      // close to swallow.
      if (editing) offlineKeepOpen.current = true
      setOfflineRefused(true)
      return
    }
    setOfflineRefused(false)
    onAttempt?.()
    setUndoable(null)
    // Cleared at the START of every attempt: a live region announces text
    // CHANGES, so a confirmed rename back to a name it already holds (rename,
    // Auto-title, Undo) would otherwise write the identical string and say nothing.
    setRenameAnnouncement('')
    const key = slotKey
    const slotTitle = () => store.getState().dashboard.slots.find((s) => s.key === key)?.title
    const rec = renameRecovery.get(key) ?? { baseline: title, inflight: new Map<string, number>(), gen: 0, confirmedGen: 0 }
    const current = slotTitle() ?? title
    if (!rec.inflight.has(current)) rec.baseline = current
    rec.inflight.set(refused, (rec.inflight.get(refused) ?? 0) + 1)
    rec.gen++
    const myGen = rec.gen
    renameRecovery.set(key, rec)
    const settle = () => {
      const left = (rec.inflight.get(refused) ?? 1) - 1
      if (left > 0) rec.inflight.set(refused, left)
      else rec.inflight.delete(refused)
      if (rec.inflight.size === 0 && rec.gen === myGen) renameRecovery.delete(key)
    }
    // A recovery applies only while THIS attempt is the slot's latest AND the
    // store still shows its refused value — anything else means a newer write
    // (a later rename here, another client, a generated title) already landed.
    const mayRecover = () => rec.gen === myGen && slotTitle() === refused
    // Optimistic: the bar shows the new title at once.
    dispatch(sseSlotTitle({ key, title: refused }))
    api.renameSlot(key, refused).then(() => {
      // A confirmed write becomes the fallback baseline unless a NEWER attempt
      // was already confirmed (its response overtook this one): the server
      // holds the later write, so this one must not replace it. Gating on the
      // latest generation instead would drop a success that overlapped a later
      // attempt, and a failure of that later attempt would then fall back past
      // it to a title the server no longer holds.
      if (myGen > rec.confirmedGen) {
        rec.confirmedGen = myGen
        rec.baseline = refused
        if (slotRef.current === key) setRenameAnnouncement(i18nT('pages.chatPage.session_renamed_to', { title: refused }))
      }
      settle()
    }, async (e) => {
      // Report only while this attempt is still the slot's latest: a
      // superseded rename's late refusal is not news the user can act on
      // (they already renamed again), and surfacing it would re-raise the
      // notice a newer attempt's start just cleared. The recovery below still
      // runs, gated the same way, so the store is never left on a refused value.
      // Names the refused title as the header showed it ("Untitled session", never a key).
      if (rec.gen === myGen) report(e, 'pages.chatPage.could_not_rename_session_to', { title: sessionDisplayTitle({ key, title: refused }) })
      // A refused rename must also revert the optimistic title. Re-read the
      // server truth (deduped through queryClient.fetchQuery so overlapping
      // failures share one request) and apply ONLY this slot's title — never
      // the whole snapshot, whose late fulfillment could clobber a newer
      // concurrent write of another slot. When the re-read fails too (a
      // transport or auth failure takes renameSlot and chatSlots down
      // together) fall back to a local revert to the recovery baseline.
      try {
        const server = (await queryClient.fetchQuery({
          queryKey: ['chat-slots'],
          queryFn: () => api.chatSlots(),
          staleTime: 0,
          gcTime: 0,
        })).find((s: { key: string; title?: string }) => s.key === key)
        if (server?.title !== undefined && myGen > rec.confirmedGen) {
          rec.confirmedGen = myGen
          rec.baseline = server.title
        }
        if (mayRecover()) dispatch(sseSlotTitle({ key, title: server?.title ?? rec.baseline }))
      } catch {
        if (mayRecover()) dispatch(sseSlotTitle({ key, title: rec.baseline }))
      } finally {
        settle()
      }
    })
  }

  const regenerate = () => {
    // The shared claim, not this render's `generating`: a press in another
    // pane or menu this same tick has already taken the slot.
    const slot = slotKey
    const slotTitleNow = () => store.getState().dashboard.slots.find((s) => s.key === slot)?.title ?? title
    const atClick = slotTitleNow()
    const call = claimSlotTitleGeneration(slot)
    if (!call) return
    onAttempt?.()
    setUndoable(null)
    // Same region, same rule as `commit`: emptied when the attempt starts,
    // written when the server answers. A typed rename and Auto-title are the
    // one control's two rename paths, so a screen reader hears both confirmed.
    setRenameAnnouncement('')
    call.then((r) => {
      /* title is redacted server-side via redact_exfiltration_urls + redact_credentials */
      if (r.title) {
        // The Undo baseline is the title on screen at the moment the generated
        // one replaces it, so a rename that landed during the generation
        // (another pane, another client via SSE) is what Undo brings back.
        // The server also pushes the generated title over the slots stream,
        // and that push can arrive BEFORE this response: the store then
        // already shows r.title, which is not a baseline -- fall back to the
        // title at click time. What the server itself replaced is only
        // knowable server-side (#10149); this is the closest client truth.
        const landing = slotTitleNow()
        const previous = landing !== r.title ? landing : atClick
        dispatch(sseSlotTitle({ key: slot, title: r.title }))
        // Same gate as the Undo offer: a generated name identical to the one
        // on screen renamed nothing, so it announces nothing.
        if (r.title !== previous && slotRef.current === slot) {
          setRenameAnnouncement(i18nT('pages.chatPage.session_renamed_to', { title: r.title }))
          setUndoable({ slot, previous, next: r.title })
        }
      }
    }).catch((e) => {
      report(e, 'pages.chatPage.could_not_generate_title')
    })
  }

  // The memory-mode glyph's tooltip text. Beside the editor the glyph names
  // itself (`role="img"`). In the display render it stays INSIDE the trigger,
  // so a click on it still opens the editor as it always did, and its text is
  // folded into the trigger's `aria-label`, since that label replaces
  // name-from-content and would otherwise prune the glyph's name.
  const modeText = memoryMode === 'incognito'
    ? i18nT('pages.chatPage.incognito_memory_writes_disabled')
    : memoryMode === 'temporary'
      ? i18nT('pages.chatPage.temporary_no_memory_reads_or_writes')
      : ''
  const glyphIcon = memoryMode === 'incognito'
    ? <EyeOff size={13} className="shrink-0 text-warn" />
    : memoryMode === 'temporary'
      ? <VenetianMask size={13} className="shrink-0 text-aim" />
      : null
  // The pin marker: the sidebar row's glyph and tooltip, so the two surfaces
  // name the state the same way. It leads the row, right after the header
  // menu chevron that toggles it, and like the memory glyph it is folded into
  // the trigger's accessible name in the display render.
  const pinnedText = pinned ? i18nT('pages.chatSidebar.pinned') : ''
  const pinIcon = pinned ? <Pin size={compact ? 11 : 12} className={glyphIcon ? 'mr-1 shrink-0 text-accent' : 'shrink-0 text-accent'} /> : null
  const glyphs = (pinIcon || glyphIcon) && (
    <>
      {pinIcon && <span role="img" aria-label={pinnedText} title={pinnedText} data-testid="session-pinned-glyph">{pinIcon}</span>}
      {glyphIcon && <span role="img" aria-label={modeText} title={modeText}>{glyphIcon}</span>}
    </>
  )
  // What the header SHOWS: "Untitled session" for an untitled slot, never its
  // key (#20871). `title` itself stays the raw value every rename, rollback and
  // Undo comparison above works on.
  const untitled = isUntitledSession({ key: slotKey, title })
  const shownTitle = sessionDisplayTitle({ key: slotKey, title })
  const renameLabel = i18nT('pages.chatPage.rename_session_title', { title: shownTitle })
  const triggerLabel = [renameLabel, pinnedText, modeText].filter(Boolean).join(', ')
  // The SAME element in both renders (last child of a fragment in each), so
  // React keeps it mounted across the editor opening and closing: a live
  // region announces text CHANGES, and a region that remounts with its text
  // already in place says nothing.
  const renameStatus = (
    <span className="sr-only" role="status" aria-live="polite" aria-atomic="true" data-testid="rename-status">{renameAnnouncement}</span>
  )
  // Visible, because the live region above is sr-only and a tooltip is OS
  // chrome: a sighted reader whose rename was refused would otherwise see
  // nothing happen. The shared neutral reason row, not the `onError` danger
  // notice, since no request was sent. Rendered in BOTH branches, so a
  // refusal on open shows beside the title and a refusal on commit shows
  // under the editor it kept open. `basis-full` while editing, because
  // the editing cluster is `flex-1 min-w-0`, which flex line-breaking
  // sizes at zero: without it the notice shares the line and squeezes
  // the kept draft down to its padding. Kept apart from `renameStatus`, which
  // must stay outside the editing wrapper to keep its slot in the fragment.
  const offlineNotice = offlineRefused && (
    <OfflineReasonRow
      testId="session-title-offline"
      className={editing ? 'basis-full min-w-0 whitespace-normal' : 'min-w-0 whitespace-normal'}
      message={connecting ? i18nT('app.gateway_connecting') : i18nT('utils.offline.gateway_offline_reconnect', { action: i18nT('utils.offline.rename_sessions') })}
    />
  )

  if (editing) {
    // While editing, the title is UNMISTAKABLY a text input (#13050, #12772,
    // #13325): three nightly GUI testers read the previous editor -- the Input
    // with every piece of its chrome stripped, sitting inside the same hover
    // pill the read-only title shows, the whole name selected -- as
    // "highlighted, not editable". So the editor now keeps the Input's own
    // border, background and focus ring (its tokens, no colours of its own)
    // and IS the box: no pill is painted behind it.
    //
    // The box is the read-only pill's box, so the header does not move when
    // editing starts or ends: the pill's `py-0.5 px-1.5` (2px / 6px) becomes
    // the editor's 1px border plus `py-px px-[5px]`, the editing wrapper adds
    // no padding of its own, and the type classes (size, weight, colour) are
    // the read-only title's. `rounded-l-[2px] rounded-r-md` mirrors the pill
    // too: its flat left corners meet the header menu's pill across the row
    // gap. Both hosts share this render, so the split-view pane header gets
    // the same editing look (#10140).
    return (
      <>
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-1 gap-y-0.5">
          <div className={compact ? "@container flex min-w-0 flex-1 items-center gap-1" : "flex min-w-0 flex-1 items-center gap-1"}>
            {glyphs}
            <TitleEditor
              // An untitled session opens the editor empty, as the sidebar's
              // rename does, so neither the key nor the label is saved as a name.
              initial={untitled ? '' : title}
              inputRef={editorInputRef}
              className={compact
                ? 'text-[13px] font-semibold text-text-strong font-body rounded-l-[2px] rounded-r-md border-accent px-[5px] py-px m-0 min-w-0 flex-1'
                : 'session-header-title text-sm font-semibold text-muted font-body rounded-l-[2px] rounded-r-md border-accent px-[5px] py-px m-0 min-w-0 flex-1 md:max-w-[50vw]'}
              onCommit={commit}
              onClose={closeEditor}
            />
          </div>
          {offlineNotice}
        </div>
        {renameStatus}
      </>
    )
  }

  return (
    <>
    {/* eslint-disable-next-line jsx-a11y/no-static-element-interactions -- the handlers hold the Undo window open and perform no action a role could announce; the pointer pair is the hover hold, the focus pair its keyboard parity (any focus inside the row holds the same clock), as on the session-move undo bar */}
    <div
      className="cursor-text flex min-w-0 items-center gap-1 px-1.5 py-0.5 rounded-l-[2px] rounded-r-md group-hover/header:bg-bg-hover focus-within:bg-bg-hover transition-colors"
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      onFocusCapture={() => setFocused(true)}
      onBlurCapture={() => setFocused(false)}
    >
      {/* Keyboard parity with hover: the Pen reveals when the title has
          focus-visible, the Auto-title button when it does -- a keyboard user
          tabbing through the header otherwise gets a focus ring around
          nothing. Same one-line rule for both hosts (UX round). */}
      {/* The name says what pressing it DOES, not just what it shows: the
          content-derived name was the bare title, so a screen reader listed a
          button called "Alpha session" with no hint that it renames. The
          visible title comes FIRST (WCAG 2.5.3, label in name), so a buttons
          list of split-view panes reads as titles, not as N identical verbs.
          The memory-mode text follows, so the glyph's meaning survives the
          label and a click on the glyph still opens the editor. */}
      <Clickable className="group/title flex min-w-0 items-center gap-1" data-offline-readable="" aria-label={triggerLabel} {...uiLocation('chat.session-title', titleTriggerRef)} {...offlineProps(connected, i18nT('utils.offline.rename_sessions'), triggerLabel, connecting)} onClick={(e) => {
        // An auto-repeat keydown from the Enter still held since the commit is
        // not a request to rename again (Clickable passes the keyboard event
        // through; a pointer click has no `repeat`).
        if (generating || (e && 'repeat' in e && (e as { repeat?: boolean }).repeat)) return
        // Opening an editor whose commit cannot reach the gateway is the
        // draft-loss path this gate closes: the name gets typed, then thrown
        // away. Say so instead of opening.
        if (!connected) { setOfflineRefused(true); return }
        setUndoable(null); setEditing(true)
      }}>
        {pinIcon && <span aria-hidden="true" title={pinnedText} data-testid="session-pinned-glyph">{pinIcon}</span>}
        {glyphIcon && <span aria-hidden="true" title={modeText} data-testid="memory-mode-glyph">{glyphIcon}</span>}
        <bdi dir="auto" className={compact ? 'min-w-0 truncate' : 'min-w-0 truncate md:max-w-[50vw]'}>
          <TypewriterText
            text={shownTitle}
            placeholder={untitled}
            className={compact
              ? 'text-[13px] font-semibold text-text-strong font-body truncate min-w-0'
              : 'session-header-title text-sm font-semibold text-muted font-body truncate min-w-0 md:max-w-[50vw]'}
          />
        </bdi>
        <Pen size={compact ? 12 : 13} className={`shrink-0 text-muted opacity-0 group-hover/header:opacity-60 group-focus-visible/title:opacity-60 transition-opacity${compact ? ' @max-[20rem]/panehead:hidden' : ''}`} />
      </Clickable>
      {undo
        ? (
          /* While the offer stands it takes the Auto-title button's place, so
             the row never holds more than two actions (rename + one of
             Auto-title / Undo). Always visible (not hover-gated) while the
             generated title is the one on screen: the way back must be seen
             without knowing to hover. */
          <Btn
            // Named by the label the header showed, "Untitled session" when the
            // previous name was empty or the key (#20871); the commit below still
            // restores the raw previous value.
            aria-label={i18nT('pages.chatPage.undo_auto_title_named', { title: sessionDisplayTitle({ key: slotKey, title: undo.previous }) })}
            title={sessionDisplayTitle({ key: slotKey, title: undo.previous })}
            className={`shrink-0 flex items-center gap-1 text-accent hover:underline cursor-pointer bg-transparent border-none p-0 ${compact ? 'text-[11px]' : 'text-xs'} leading-none whitespace-nowrap`}
            onClick={(e) => { e.stopPropagation(); commit(undo.previous) }}
          >
            <Undo2 size={compact ? 12 : 13} />
            {i18nT('pages.chatPage.undo_auto_title')}
          </Btn>
        )
        : generating
        ? (
          /* Busy-naming is NAMED: the spinner carries a progress label beside
             it (with an ellipsis), so the swap from the regenerate button to a
             bare glyph does not read as "something unknown is happening" --
             and the status is announced, not just drawn. The label is its own
             progressive phrase, not the button's verb: an imperative with an
             ellipsis reads as one more button to press. */
          <span role="status" aria-live="polite" className="shrink-0 flex items-center gap-1 text-accent">
            <Loader size={compact ? 14 : 16} className="shrink-0 animate-spin" />
            <span className={compact ? 'text-[11px] leading-none whitespace-nowrap' : 'text-xs leading-none whitespace-nowrap'}>{i18nT('pages.chatPage.regenerating_title')}…</span>
          </span>
        )
        : (
          <Btn
            aria-label={i18nT('pages.chatPage.regenerate_title_with_llm')}
            title={i18nT('pages.chatPage.regenerate_title_with_llm')}
            {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.rename_sessions')))}
            // In a narrow split pane (below 20rem of the pane's title row,
            // `@container/panehead` in ChatPane) the button would squeeze the
            // title to a letter and run into the pane's own buttons, so it
            // hides there with the Pen; the title stays readable and tapping
            // it still renames. Auto-title is offered in a wider pane.
            className={`shrink-0 flex items-center gap-1 text-muted opacity-0 group-hover/header:opacity-70 [@media(hover:none)]:opacity-70 focus-visible:opacity-100 focus-visible:text-accent hover:!opacity-100 hover:text-accent transition-all cursor-pointer bg-transparent border-none p-0${compact ? ' @max-[20rem]/panehead:hidden' : ''}`}
            onClick={(e) => { e.stopPropagation(); regenerate() }}
          >
            <Sparkles size={compact ? 14 : 16} />
            {/* The glyph alone reads as an unexplained sparkle next to the
                composer's; the hover-revealed state names the action. Revealed
                at 70%, not the Pen's 60%/40%: with a TEXT label beside it, the
                dimmer value read as "disabled" to every cold reader (UX rounds);
                muted colour still marks it secondary, full opacity on hover. */}
            <span className={compact ? 'text-[11px] leading-none whitespace-nowrap' : 'text-xs leading-none whitespace-nowrap'}>{i18nT('pages.chatPage.auto_title')}</span>
          </Btn>
        )}
    </div>
    {renameStatus}
    {offlineNotice}
    </>
  )
}

/**
 * The inline editor, mounted per edit so mounting IS seeding: the draft starts
 * from the title the editor opened on and dies with it, so no stale draft can
 * survive a close and commit against a title that changed in the meantime.
 */
function TitleEditor({ initial, className, inputRef, onCommit, onClose }: {
  initial: string
  className: string
  /** The host needs the live input to put focus back on a refused commit. */
  inputRef?: React.RefObject<HTMLInputElement>
  onCommit: (draft: string) => void
  /** How the editor closed; the host decides where focus goes from each. */
  onClose: (reason: 'enter' | 'escape' | 'blur') => void
}) {
  // Both seeded ONCE at mount: `initial` is the live title prop and moves when
  // a remote / generated rename lands while the editor is open, but the seed
  // this draft started from must not.
  const [seed] = useState(initial)
  const [draft, setDraft] = useState(initial)
  // Escape closes without committing. The flag (not just the close) is needed
  // because the browser may still fire blur on the unmounting input.
  const cancelRef = useRef(false)
  // Enter commits by blurring, so the blur handler is the one place the close
  // runs; this flag is what tells it that blur apart from a pointer blur, and
  // it is set BEFORE the blur() call so the handler already sees it.
  const enterRef = useRef(false)
  // Enter-to-commit input: the guard owns both the composition latch and the
  // keypress, so the rename cannot fire on the Enter that commits an IME candidate.
  const ime = useImeGuard()
  // The field's name and the keys that end the edit (#15808). Nothing on
  // screen labels the box, so a screen reader needs the name, and the
  // Enter/Escape instruction is its description, read on open. The
  // instruction is visually hidden: the caret and the title already say
  // "type here", and a sighted user who presses Escape loses nothing.
  const hintId = useId()
  return (
    <>
    <Input
      dir="auto" style={{ unicodeBidi: 'isolate' }}
      ref={inputRef}
      className={className}
      aria-label={i18nT('pages.chatPage.rename_session_title', { title: seed })}
      aria-describedby={hintId}
      size={Math.min(Math.max(draft.length + 2, 6), 80)}
      autoFocus
      maxLength={TITLE_MAX_LENGTH}
      value={draft}
      onChange={(e) => setDraft(e.target.value)}
      {...ime.bindComposition<HTMLInputElement>({
        // A caret at the END on open, nothing selected, field scrolled to its
        // START. The editor used to select the whole title, anchored backward
        // so a long name showed its start: typing replaced the name in one
        // keystroke, but a range selection paints no caret in any engine --
        // Chromium, Gecko and WebKit draw it only for a collapsed selection --
        // so with the Input chrome stripped as well, the highlight was the
        // only cue, and three nightly testers read it as "highlighted, not
        // editable" (#13050, #12772, #13325). The caret is the one cue that
        // says "type here", and it sits at the end, where a focused text
        // field puts it; replacing the whole name is Ctrl/Cmd+A. `scrollLeft
        // = 0` keeps the old rule that a name wider than its box opens
        // showing its beginning, not its tail (which read as "part of the
        // name is already gone" in a narrow pane): for such a name the caret
        // sits past the right edge until the first keystroke or End scrolls
        // to it, and the box's border and ring carry the affordance
        // meanwhile. Set explicitly: engines disagree on where a programmatic
        // focus leaves the caret. Routed through the IME guard, whose spread
        // owns the input's focus handler.
        onFocus: (e) => {
          const el = e.currentTarget
          el.setSelectionRange(el.value.length, el.value.length)
          el.scrollLeft = 0
        },
        onBlur: () => {
          const cancelled = cancelRef.current
          const viaEnter = enterRef.current
          cancelRef.current = false
          enterRef.current = false
          // An untouched editor writes nothing: it was seeded from the title
          // at open, and the live title may have moved on since (a generated
          // or remote rename), so committing the seed would overwrite that.
          if (!cancelled && draft.trim() !== seed.trim()) onCommit(draft)
          onClose(cancelled ? 'escape' : viaEnter ? 'enter' : 'blur')
        },
      })}
      onKeyDown={(e) => {
        if (e.key === 'Enter' && ime.claimEnter(e)) { enterRef.current = true; (e.target as HTMLInputElement).blur() }
        if (e.key === 'Escape') { ime.reset(); cancelRef.current = true; onClose('escape') }
      }}
    />
    <span id={hintId} className="sr-only">{i18nT('pages.chatPage.rename_title_hint')}</span>
    </>
  )
}
