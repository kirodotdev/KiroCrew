import { useCallback, useEffect, useState, type MutableRefObject } from 'react'
import type { NavigateFunction } from 'react-router-dom'

import { api } from '../../../api/client'
import { readsOfflineNow } from '../../../lib/offlineReading'
import { apiErrorCode } from '../../../api/apiError'
import { OTHER_CONVERSATION_BOX } from '../../../components/otherConversationBox'
import { settingsPath } from '../../../components/settingsPath'
import { useContinuePress } from '../../../hooks/useContinuePress'
import { SETTINGS_DEFAULT_MODEL_ID, SETTINGS_TURN_TIME_LIMIT_HIGHLIGHT } from '../../../hooks/settingHighlightIds'
import { store, useAppSelector } from '../../../store'
import { i18nT } from '../../../i18n/t'
import { selectContinuable, selectResumeInterrupted, selectTrailingSendUnconfirmed } from '../../../store/chatSlice'
import type { ChatMessage } from '../../../types'
import { KIRO_SIGN_IN_PATH } from '../../developer/kiroSignInLink'
import { memberCapabilitiesLink, type CapabilityFix, type FreshSessionState, type RepairImagesState } from '../errorCardKinds'
import { authRequiredIsNewest, newestErrorOwnsRecovery } from '../transcriptRenderers'

/** A slot's repair-images state and the error row it was pressed for. */
interface RepairImagesEntry { state: RepairImagesState; row: string }

/** Identity of the transcript's newest error row ('' when there is none):
 *  its timestamp and text, which survive older history being prepended. */
function newestErrorRowKey(messages: readonly ChatMessage[]): string {
  for (let j = messages.length - 1; j >= 0; j--) {
    const m = messages[j]
    if (m.role === 'error') return JSON.stringify([m.ts ?? null, m.content])
  }
  return ''
}

/** A chip of the chat's own composer. A workflow step's box in the side panel draws the
 *  same chips, and the panel stands before the chat in the document. */
function composerChip(testId: string): HTMLElement | null {
  const chips = document.querySelectorAll<HTMLElement>(`[data-testid="${testId}"]`)
  return Array.from(chips).find(chip => !chip.closest(OTHER_CONVERSATION_BOX)) ?? null
}

interface TurnRecoveryOptions {
  activeSlot: string | null
  slotRunning: boolean
  messages: ChatMessage[]
  navigate: NavigateFunction
  /** The model picker's anchor and open state, for the entitlement-error fix. */
  anchorModelBtn: (rect: DOMRect, trigger?: HTMLElement | null) => void
  setModelDropdown: (open: boolean) => void
  modelPickerReturnsFocusRef: MutableRefObject<boolean>
  /** The project picker's anchor and open state, for the project-changed fix. */
  anchorProjectBtn: (rect: DOMRect, trigger?: HTMLElement | null) => void
  setProjectPickerOpen: (open: boolean) => void
  showRefusedPress: (action: 'continue' | 'fresh_session' | 'repair_images', e: unknown) => void
}

/**
 * Recovering a turn that ended without handing the floor back: whether Continue
 * is offered and how it describes itself, the press and its spinner, and the
 * fixes an error row can offer (pick a model, open the default-model setting,
 * sign in to Kiro, review a crewmate's capabilities).
 */
export function useTurnRecovery({
  activeSlot,
  slotRunning,
  messages,
  navigate,
  anchorModelBtn,
  setModelDropdown,
  modelPickerReturnsFocusRef,
  anchorProjectBtn,
  setProjectPickerOpen,
  showRefusedPress,
}: TurnRecoveryOptions) {
  // ---- Continue the thread ---------------------------------------------------
  // A turn can end without the assistant handing the floor back: the connection
  // dropped, the gateway restarted during an app update, the app was force-quit,
  // or the runner's own recovery ladder gave up. Some of those leave evidence (an
  // unanswered user row, a trailing error card) and some leave none at all — a
  // force-quit runs no cleanup, so its transcript is indistinguishable from a
  // clean finish. Continue is therefore offered on any idle slot with a
  // conversation, and `interrupted` only decides how the button describes itself.
  //
  // The two COMPOSE at the ErrorCard; neither alone is right. `continuable` is the
  // availability half (running, stopping, pending turn, subagents,
  // queue) and `interrupted` is the placement half — `i === lastErrorIdx` means
  // "newest error row", never "the transcript ends badly", so on
  // `[user, error, user, assistant]` availability alone would put a Continue
  // button on a superseded failure card that acts on a LATER request. Dropping
  // `continuable` instead is the mirror-image bug: `selectTurnInterrupted` carries
  // none of the busy checks, so a card would offer a Continue that `handleContinue`
  // early-returns on — a dead control in the one place recovery is promised.
  const continuable = useAppSelector(selectContinuable)
  // Held to the gateway's own reading (`selectResumeInterrupted`), so a tab that
  // missed the reply does not offer Resume for a turn that finished.
  const interrupted = useAppSelector(selectResumeInterrupted)
  // The footer's plain running indicator yields while the newest send is a
  // bubble whose receipt never came (see `selectTrailingSendUnconfirmed`).
  const sendUnconfirmed = useAppSelector(selectTrailingSendUnconfirmed)
  // The press and its spinner are `useContinuePress`, owned once with the panes.
  // Why the refusal is rendered rather than logged: the server re-checks under
  // the slot lock and can refuse a press the client believed was available
  // (`slot_running`, `slot_subagents_running`, an approval still pending). Left
  // in the console, that refusal reached the user as the button flicking to
  // disabled and straight back — a control that promises recovery and then says
  // nothing at all. `showRefusedPress` is the shared surface for exactly that.
  const { continuing, press: handleContinue } = useContinuePress({
    slot: activeSlot,
    turnRunning: slotRunning,
    continuable,
    onRefused: (e) => showRefusedPress('continue', e),
  })
  // Fix affordances on a model-entitlement error row. The picker is the same
  // portal the composer's model chip opens, anchored to that chip so it lands
  // where the user already knows to look; when the chip is not on screen (a
  // collapsed composer) the picker still opens, anchored to the composer edge.
  const openModelPickerFromError = useCallback(() => {
    const chip = composerChip('composer-model-chip')
    const rect = chip?.getBoundingClientRect()
      ?? new DOMRect(16, Math.max(0, window.innerHeight - 96), 160, 28)
    anchorModelBtn(rect, chip)
    // Opened from a transcript row, not from the composer: nothing to return to.
    modelPickerReturnsFocusRef.current = false
    setModelDropdown(true)
  }, [anchorModelBtn, setModelDropdown, modelPickerReturnsFocusRef])
  // Same anchoring for a `project_identity_changed` row that names no project.
  const openProjectPickerFromError = useCallback(() => {
    const chip = composerChip('composer-project-chip')
    const rect = chip?.getBoundingClientRect()
      ?? new DOMRect(16, Math.max(0, window.innerHeight - 96), 160, 28)
    anchorProjectBtn(rect, chip)
    setProjectPickerOpen(true)
  }, [anchorProjectBtn, setProjectPickerOpen])
  // The Default Model setting lives only on the full dashboard's Settings →
  // Chat tab. /embed/settings is a different page (Display), and a popout has
  // no settings route at all, so on both surfaces the affordance is omitted
  // rather than pointed at a page that does not carry the setting.
  const openDefaultModelSetting = useCallback(() => {
    navigate(settingsPath({ tab: 'chat', sub: 'models', highlight: SETTINGS_DEFAULT_MODEL_ID }))
  }, [navigate])
  // The Kiro sign-in card (an `auth_required` error row's fix) lives on the
  // full dashboard's Settings > Kiro account tab; same surface rule as the
  // Default Model link above.
  const openKiroSignIn = useCallback(() => {
    navigate(KIRO_SIGN_IN_PATH)
  }, [navigate])
  // A `turn_timeout` row's fix: the Turn Time Limit field on Settings → Chat →
  // Advanced. Same surface rule as the Default Model link above.
  const openTurnLimitSetting = useCallback(() => {
    navigate(settingsPath({ tab: 'chat', sub: 'advanced', highlight: SETTINGS_TURN_TIME_LIMIT_HIGHLIGHT }))
  }, [navigate])
  // A capability refusal row's fix: the member's Approvals section in the
  // crewmate editor, where a changed agent file is reviewed and saved
  // (`pane=capabilities` is the link's stable spelling), or the editor itself,
  // whose Built from field picks the agent (`foreign_private_copy`,
  // `parent_identity_changed`).
  const openMemberCapabilities = useCallback((member: string, fix: CapabilityFix = 'capabilities') => {
    const { to, state } = memberCapabilitiesLink(member, fix)
    if (state) navigate(to, { state })
    else navigate(to)
  }, [navigate])
  // The newest error row can be one whose card has withheld Resume and names a
  // remedy of its own: the issue form for the seeded feature-request turn the
  // plan could not afford (#13342), the restart hint for a session start that
  // failed twice, a fresh session for a conversation too big for the model, a
  // refused app-owned agent turn. A retry replays the same rejection, so a
  // composer beneath the card saying "press Resume" would argue with it; its
  // Resume and hint yield too. Typing still works. One predicate spells the
  // set (`newestErrorOwnsRecovery`), and the panes read the same one.
  const cardOwnsRecovery = newestErrorOwnsRecovery(messages)
  // A sign-in error keeps Resume (it works once the sign-in lands); only the
  // composer's hint names the sign-in first. The panes read the same predicate.
  const resumeAfterSignIn = authRequiredIsNewest(messages)

  // The fix on a `context_overflow` row: drop the native conversation so the
  // next message starts a fresh one from a text summary of this chat. One entry
  // per slot, so a request that settles after the user switched tabs (or
  // pressed in another tab) only ever writes its own slot's state. The server
  // refuses (409) while a turn or sub-agent runs; that refusal is rendered by
  // the shared refused-press surface, like Continue's.
  const [freshSessionBySlot, setFreshSessionBySlot] = useState<Readonly<Record<string, FreshSessionState>>>({})
  const setSlotFreshSession = useCallback((slot: string, state: FreshSessionState) => {
    setFreshSessionBySlot(prev => {
      if ((prev[slot] ?? 'idle') === state) return prev
      const next = { ...prev }
      if (state === 'idle') delete next[slot]
      else next[slot] = state
      return next
    })
  }, [])
  const freshSession: FreshSessionState = (activeSlot && freshSessionBySlot[activeSlot]) || 'idle'
  const handleFreshSession = useCallback(() => {
    if (!activeSlot || freshSession !== 'idle' || slotRunning || readsOfflineNow(store.getState().dashboard)) return
    const slot = activeSlot
    setSlotFreshSession(slot, 'pending')
    api.resetConversation(slot).then(
      () => setSlotFreshSession(slot, 'done'),
      (e: unknown) => {
        showRefusedPress('fresh_session', e)
        setSlotFreshSession(slot, 'idle')
      },
    )
  }, [activeSlot, freshSession, slotRunning, showRefusedPress, setSlotFreshSession])
  // A new turn on the active slot (the user sent again) starts its state over.
  useEffect(() => { if (slotRunning && activeSlot) setSlotFreshSession(activeSlot, 'idle') }, [slotRunning, activeSlot, setSlotFreshSession])

  // Repair-images recovery, per-slot like fresh-session above: the server
  // downscales the oversized images in the transcript and re-issues the
  // interrupted turn. It refuses (409) while a turn or sub-agent runs; that
  // refusal is rendered by the shared refused-press surface.
  //
  // Each slot's state belongs to the error row it was pressed for: a resumed
  // turn can hit another oversized image and append a NEWER image_repair row,
  // and that row must start at `idle` with its own Repair / fresh-session
  // actions instead of inheriting the previous repair's `done`.
  const newestErrorRow = newestErrorRowKey(messages)
  const [repairImagesBySlot, setRepairImagesBySlot] = useState<Readonly<Record<string, RepairImagesEntry>>>({})
  const setSlotRepairImages = useCallback((slot: string, state: RepairImagesState, row = '') => {
    setRepairImagesBySlot(prev => {
      const cur = prev[slot]
      if (state === 'idle') {
        if (!cur) return prev
        const next = { ...prev }
        delete next[slot]
        return next
      }
      if (cur && cur.state === state && cur.row === row) return prev
      return { ...prev, [slot]: { state, row } }
    })
  }, [])
  const repairEntry = activeSlot ? repairImagesBySlot[activeSlot] : undefined
  const repairImages: RepairImagesState = repairEntry && repairEntry.row === newestErrorRow ? repairEntry.state : 'idle'
  const handleRepairImages = useCallback(() => {
    if (!activeSlot || repairImages !== 'idle' || slotRunning || readsOfflineNow(store.getState().dashboard)) return
    const slot = activeSlot
    const row = newestErrorRow
    setSlotRepairImages(slot, 'pending', row)
    api.repairImages(slot).then(
      (res) => {
        // Only claim a repair when the server actually rewrote the transcript.
        // repaired=false means there was nothing over the cap (or no transcript
        // to repair): say nothing and fall back to idle so the re-issued turn's
        // own state shows, rather than a false "images repaired" line. When a
        // real repair happened but the turn did not re-issue (resumed=false: a
        // turn started racing), keep a Resume affordance instead of claiming
        // the reply is running.
        if (!res.repaired) setSlotRepairImages(slot, 'idle')
        else setSlotRepairImages(slot, res.resumed ? 'done' : 'done_not_resumed', row)
      },
      (e: unknown) => {
        // Only the backup-exists refusal is a permanent dead end: a prior
        // `.pre-image-repair.bak` sidecar blocks a second repair and only a
        // manual file move clears it, so the card drops into `failed` and
        // offers a fresh session. Every OTHER refusal — the generic
        // `image_repair_failed` (a moved transcript, an unverifiable scan, an
        // OSError) and the transient reload 409s (`turn_in_flight`,
        // `session_rebound`, `slot_subagents_running`) — can clear on a retry,
        // so the button stays pressable (`idle`) and the shared refused-press
        // notice carries the specific reason.
        const code = apiErrorCode(e)
        // An Incognito / Temporary chat is refused before any teardown, since
        // its reload erases the history the repair would rewrite: the same dead
        // end, with its own reason on the card.
        const notPersistent = code === 'image_repair_not_persistent'
        const deadEnd = code === 'image_repair_backup_exists' || notPersistent
        // The failed card carries its own plain-language reason, so a raw
        // refused-press notice on top would be a second message about the same
        // thing: suppress it for the dead end. For the genuine repair failure
        // (`image_repair_failed`: a moved transcript, an unverifiable scan, an
        // OSError) the raw backend text is not actionable, so show the friendly
        // localized line (the one repair is NOT used up — a failed attempt does
        // not count). But a transient reload 409 (`turn_in_flight`,
        // `slot_subagents_running`, `session_rebound`) names a specific, acted-on
        // state, so pass its own message through rather than hiding it behind the
        // generic "something went wrong".
        if (!deadEnd) {
          const transient = code && code !== 'image_repair_failed'
          const notice = transient
            ? (e instanceof Error && e.message ? e : new Error(String(e)))
            : new Error(i18nT('pages.chat.errorCard.repair_images_retry_hint'))
          showRefusedPress('repair_images', notice)
        }
        setSlotRepairImages(slot, notPersistent ? 'failed_not_persistent' : deadEnd ? 'failed' : 'idle', row)
      },
    )
  }, [activeSlot, repairImages, newestErrorRow, slotRunning, showRefusedPress, setSlotRepairImages])
  useEffect(() => { if (slotRunning && activeSlot) setSlotRepairImages(activeSlot, 'idle') }, [slotRunning, activeSlot, setSlotRepairImages])

  // (The newest-error index that gates the Continue button is derived inside
  // the shared row set from the transcript it is handed -- see
  // transcriptRenderers.tsx `lastErrorIndex`.)
  return {
    continuable, interrupted, sendUnconfirmed, continuing, handleContinue,
    openModelPickerFromError, openProjectPickerFromError, openDefaultModelSetting, openKiroSignIn, openMemberCapabilities, openTurnLimitSetting,
    cardOwnsRecovery, resumeAfterSignIn,
    freshSession, handleFreshSession,
    repairImages, handleRepairImages,
  }
}
