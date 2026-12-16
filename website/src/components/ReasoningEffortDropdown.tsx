import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { motion, AnimatePresence } from 'framer-motion'
import { effortLabel } from './ChatInput'
import { EFFORT_LEVELS } from '../lib/effort'
import { api } from '../api/client'
import { pendingSlotSwitchTarget, performSlotSwitch, stagedSlotSwitchTarget, stageSlotSwitchTarget } from '../lib/slotSwitch'
import { useAppDispatch } from '../store'
import { updateSlot } from '../store/dashboardSlice'
import { setAgentSwitchNotice } from '../store/chatSlice'
import { agentSwitchErrorNotice } from '../utils/agentSwitchFeedback'
import { Slider, Toggle } from './ui'
import InfoTip from './InfoTip'

import { i18nT } from '../i18n/t'

// Cold-start fallback before /api/effort-levels resolves (or on fetch failure).
// Concrete levels only — "default" is a separate toggle, not a slider notch.
const FALLBACK_LEVELS: string[] = EFFORT_LEVELS.filter(Boolean)

function normalizeLevels(data: string[]): string[] {
  return data.filter(l => l !== '' && l !== 'default')
}

interface Props {
  slot: string
  currentEffort: string
  /** Configured default effort for new sessions ('' = none). The slot's own
   *  value stays the source of truth for the toggle — this only labels what the
   *  no-override state actually inherits. */
  defaultEffort?: string
  /** Kept for call-site compatibility; the slider stays open while adjusting
   *  and the popover dismisses on outside-click, so this is no longer invoked. */
  onClose: () => void
  embedded?: boolean
  /** Effort levels to offer instead of this machine's.
   *
   *  Set for a session bound to a peer crew for execution: the levels come from
   *  the model running the turn, which is the PEER's model, and
   *  `/api/effort-levels` only knows about this gateway. An empty array is
   *  meaningful — "the peer's levels could not be read" — and falls back to the
   *  shared fallback set rather than to this machine's live values, because those
   *  would describe a model that is not answering. */
  levelsOverride?: string[]
  /** Where a pick is written instead of this gateway's slot route. A crew
   *  window passes the PEER's route (through the hub proxy): its slot key
   *  names no session here. */
  writeEffort?: (level: string) => Promise<{ reasoning_effort?: string; model?: string } | undefined>
  /** Reports a pick that did not persist (a refusal or a confirmation
   *  timeout) to the host instead of the dashboard's switch notice, which an
   *  embedded surface does not draw. The slider still snaps back. */
  onWriteError?: (message: string) => void
}

/** Reasoning-effort picker: a stepped macOS-style slider over the model's
 *  ordered effort levels (Default → low → … → max). Each notch is a level;
 *  the value snaps to the grid and persists to the slot. Reads the slot's
 *  live levels from /api/effort-levels (keyed by slot so a model switch is
 *  reflected on remount). */
export default function ReasoningEffortDropdown({ slot, currentEffort, defaultEffort = '', embedded, levelsOverride, writeEffort, onWriteError }: Props) {
  const queryClient = useQueryClient()
  const { data: liveLevels = FALLBACK_LEVELS } = useQuery({
    queryKey: ['effort-levels', slot],
    queryFn: () => api.effortLevels(slot).then(data =>
      Array.isArray(data) && data.length > 0
        ? normalizeLevels(data)
        : FALLBACK_LEVELS
    ),
    staleTime: 0,
    refetchOnMount: 'always',
    // A peer-bound session never consults this gateway's levels, so it must not
    // spawn the query either — the answer would describe the wrong model.
    enabled: levelsOverride === undefined,
  })
  const levels = levelsOverride === undefined
    ? liveLevels
    : (levelsOverride.length > 0 ? normalizeLevels(levelsOverride) : FALLBACK_LEVELS)

  // "Default" is a mode (let the model pick its own effort), not a level — it's a
  // toggle. The slider covers only the concrete levels (low→max).
  const propDefault = currentEffort === ''
  // Include the slot's current concrete level if the model didn't report it.
  // The "" default sentinel is never a notch (guarded by the truthy check).
  const concrete = currentEffort && !levels.includes(currentEffort) ? [...levels, currentEffort] : levels
  const maxIdx = Math.max(0, concrete.length - 1)
  const currentIdx = concrete.indexOf(currentEffort)
  const defaultIdx = defaultEffort ? concrete.indexOf(defaultEffort) : -1

  // Optimistic default state so the toggle flips instantly; the persisted value
  // catches up after the debounced write + slot refresh.
  const [isDefault, setIsDefault] = useState(propDefault)
  useEffect(() => { setIsDefault(propDefault) }, [propDefault])

  // idx = the concrete level the slider points at. With no override it is the
  // configured default: that is the level the turn runs at and the one the
  // header and the switch name, and turning the switch off pins it, so a thumb
  // anywhere else both misreads the state and changes the level on the flip.
  // Only without a configured default is there nothing to point at (the model's
  // own choice has no index): the locked slider then names no level (see
  // modelDecides), and the middle notch is only what turning the switch off
  // pins. A remembered explicit pick survives while Default is on until the
  // inheritance has persisted; from then on the thumb shows what is inherited.
  const [idx, setIdx] = useState(() => currentIdx >= 0 ? currentIdx : defaultIdx >= 0 ? defaultIdx : Math.min(2, maxIdx))
  useEffect(() => { if (currentIdx >= 0) setIdx(currentIdx) }, [currentIdx])
  // The default's index moves when the live level list replaces the cold-start
  // fallback, or when Settings changes the default while the popover is open.
  useEffect(() => { if (currentIdx < 0 && isDefault && defaultIdx >= 0) setIdx(defaultIdx) }, [currentIdx, isDefault, defaultIdx])
  useEffect(() => { setIdx(prev => Math.min(prev, maxIdx)) }, [maxIdx])
  // The two effects above land one render late: in the render the level list
  // changes in, idx still indexes the old list, where it can point past the
  // end or at another level. Every read of the thumb goes through the same
  // rules here, so a switch flip in that render pins the level it names.
  const thumbIdx = currentIdx < 0 && isDefault && defaultIdx >= 0 ? defaultIdx : Math.min(idx, maxIdx)
  // Async failures must restore the latest authoritative props, not the values
  // captured when a debounced pick started. While Default is authoritative the
  // concrete selection is the thumb's current level (the configured default once
  // inheritance has persisted, or a pick still remembered before that), so a
  // rollback never moves the thumb somewhere the header does not name.
  const authoritativeRef = useRef({ isDefault: propDefault, idx: currentIdx >= 0 ? currentIdx : idx })
  authoritativeRef.current = { isDefault: propDefault, idx: currentIdx >= 0 ? currentIdx : thumbIdx }

  // Persist one level pick through the shared switch protocol (#4523): the
  // local optimistic state above masks staleness in THIS popover, but the
  // STORE is the base the Alt+Shift effort cycle steps from — without the
  // write, a dropdown pick followed by a cycle press steps from the
  // pre-pick value. performSlotSwitch serializes per slot+field and writes
  // exactly the adjudicated survivor of a burst of picks.
  const dispatch = useAppDispatch()
  const persistEffort = useCallback((level: string) => {
    let normalizedModel: string | undefined
    return performSlotSwitch('reasoning_effort', slot, level,
      async () => {
        const r = await (writeEffort ? writeEffort(level) : api.chatSlotReasoningEffort(slot, level))
        void queryClient.invalidateQueries({ queryKey: ['slot-selection-capabilities', slot] })
        normalizedModel = r?.model
        return r?.reasoning_effort ?? level
      },
      (value) => dispatch(updateSlot({
        key: slot,
        reasoning_effort: value,
        ...(normalizedModel ? { model: normalizedModel } : {}),
      })))
  }, [slot, dispatch, writeEffort, queryClient])

  const announcePersistFailure = useCallback((error: unknown, failedLevel: string) => {
    // A superseded request may still reject after a newer pick was staged or
    // began. That older failure changed no current intent, so it must not flash
    // a misleading notice for the newer selection. A confirmation timeout,
    // however, leaves its own wire request pending; identity distinguishes that
    // unconfirmed current pick from a genuinely newer target.
    const pending = pendingSlotSwitchTarget('reasoning_effort', slot)
    if (pending !== null && pending !== failedLevel) return false
    const notice = agentSwitchErrorNotice(error)
    if (onWriteError) onWriteError(notice.message)
    else dispatch(setAgentSwitchNotice(notice))
    return true
  }, [dispatch, slot, onWriteError])

  const commitTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const pendingLevel = useRef<string | null>(null)
  useEffect(() => () => {
    if (commitTimer.current) {
      clearTimeout(commitTimer.current)
      // Flush a pending write so closing the dropdown within the 150ms debounce
      // window doesn't silently drop the user's last effort change — but only
      // while the pick is still staged (same gate as the timer below).
      const level = pendingLevel.current
      if (level !== null && stagedSlotSwitchTarget('reasoning_effort', slot) === level) {
        persistEffort(level).catch((err: unknown) => { announcePersistFailure(err, level) })
      }
    }
  }, [announcePersistFailure, persistEffort, slot])

  // Persist debounced so a drag across several notches doesn't spam the backend.
  // The pick is STAGED synchronously so the Alt+Shift effort-cycle shortcuts
  // see it as the newest intent inside the debounce window — without this, a
  // dropdown pick followed by a cycle press within 150ms steps from the
  // pre-pick base and re-selects the pick instead of advancing past it.
  const commit = (level: string) => {
    stageSlotSwitchTarget('reasoning_effort', slot, level)
    pendingLevel.current = level
    if (commitTimer.current) clearTimeout(commitTimer.current)
    commitTimer.current = setTimeout(async () => {
      pendingLevel.current = null
      // Persist only while this pick is still STAGED. Anything that began a
      // request for this slot's effort meanwhile cleared the stage: a cycle
      // shortcut superseded the pick (firing it now would make the stale pick
      // the NEWEST request and win the adjudication, reverting the newer
      // choice), or a model pick already carried this very level onto the
      // wire (see effortToCarry) and a second write would only repeat it.
      if (stagedSlotSwitchTarget('reasoning_effort', slot) !== level) return
      try { await persistEffort(level) }
      catch (err) {
        if (announcePersistFailure(err, level)) {
          const authoritative = authoritativeRef.current
          setIsDefault(authoritative.isDefault)
          setIdx(authoritative.idx)
        }
        // eslint-disable-next-line no-console -- visible notice above; retain diagnostic detail
        console.warn('Failed to set reasoning effort', err)
      }
    }, 150)
  }

  const handleSlide = (next: number) => { setIsDefault(false); setIdx(next); commit(concrete[next] ?? '') }
  const handleToggleDefault = (useDefault: boolean) => { setIsDefault(useDefault); commit(useDefault ? '' : (concrete[thumbIdx] ?? '')) }

  // In the no-override state, name what is actually inherited. A bare "Default"
  // implied the model picks its own effort, which is false once a default is
  // configured in Settings → Chat.
  const currentLabel = isDefault
    ? (defaultEffort
        ? i18nT('components.reasoningEffortDropdown.default_with_level', { level: effortLabel(defaultEffort) })
        : i18nT('lib.effort.default'))
    : effortLabel(concrete[thumbIdx] ?? '')
  const atMax = !isDefault && thumbIdx >= maxIdx
  // The same state the bare "Default" header names: the model picks its own
  // level, so no notch is in force and the thumb must not claim one.
  const modelDecides = isDefault && !defaultEffort
  // Turning the toggle on clears the per-slot override — which yields the
  // Settings default when one is configured, and only the model's own choice
  // when it is not. The row sits right under the model list, so the label
  // names EFFORT: a bare "model default" there reads as being about which
  // model runs. Both states share ONE stem ("Use default effort") and differ
  // only by the level suffix a configured default adds: the reader should not
  // have to open Settings to learn what "default" will run at, and two stems
  // for one switch read as two different controls.
  const defaultToggleLabel = defaultEffort
    ? i18nT('components.reasoningEffortDropdown.use_configured_default', { level: effortLabel(defaultEffort) })
    : i18nT('components.reasoningEffortDropdown.use_default_effort')

  // The configured-default marker earns its place only while the thumb can
  // sit somewhere else: with the switch on, the header ("Default · High") and
  // the switch ("Use default effort (High)") already say both that the default
  // runs and at which level, and a third "Default" label on the track made a
  // reader take one idea for three. It returns the moment the switch goes off,
  // when it is the only thing that still shows where the default sits.
  const showDefaultMarker = defaultIdx >= 0 && !isDefault
  const lockedHintId = useId()

  return (
    <div className={embedded ? 'px-3 py-2.5' : 'rounded-lg bg-bg-elevated border border-border px-4 py-3.5 w-[240px] max-w-[calc(100vw-16px)]'}>
      <div className={`flex items-center gap-1.5 ${showDefaultMarker ? 'mb-5' : 'mb-3'}`}>
        <span className="text-[14px] font-medium text-muted uppercase tracking-[.04em] leading-none">{i18nT('components.reasoningEffortDropdown.effort')}</span>
        <span className="relative inline-flex items-center overflow-hidden leading-none" style={{ height: '1.5em' }}>
          <AnimatePresence mode="popLayout" initial={false}>
            <motion.span
              key={currentLabel}
              initial={{ y: '100%' }}
              animate={{ y: 0 }}
              exit={{ y: '-100%' }}
              transition={{ type: 'spring', stiffness: 500, damping: 34 }}
              className={`inline-flex items-center h-full text-[14px] font-semibold whitespace-nowrap leading-none transition-colors ${atMax ? 'text-accent' : 'text-text'}`}
            >
              {currentLabel}
            </motion.span>
          </AnimatePresence>
        </span>
        {/* A Tab stop for the embedding model picker's routing (see
            routeModelPickerKeys; the router matches it by `closest()`, so the
            wrapper carries it): without the mark, routed Tab from the filter
            or the manage row skips straight to the slider. */}
        <span className="ml-auto flex" data-model-picker-stop><InfoTip text={i18nT('components.reasoningEffortDropdown.effort_help')} placement="top" /></span>
      </div>
      {/* While the switch is on the track is inert (Slider ignores input when
          disabled), and a dimmed slider alone left readers unsure whether a
          drag would silently flip the switch. The hint under the track names
          the switch as the way back. It is VISIBLE text, not a title or an
          sr-only span: a title reaches only a pointer that hovers, and touch
          readers -- the ones most likely to poke a dead track -- never hover.
          The same element is the slider's accessible description. It goes
          away with the lock. */}
      <div>
        <Slider
          aria-label={i18nT('components.reasoningEffortDropdown.reasoning_effort')}
          aria-describedby={isDefault ? lockedHintId : undefined}
          min={0}
          max={maxIdx}
          step={1}
          value={thumbIdx}
          onChange={handleSlide}
          disabled={isDefault}
          emphasizeMax={!isDefault}
          markerValue={showDefaultMarker ? defaultIdx : undefined}
          markerLabel={showDefaultMarker ? i18nT('components.reasoningEffortDropdown.configured_default_marker') : undefined}
          formatValue={v => effortLabel(concrete[v] ?? '')}
          unsetLabel={modelDecides ? i18nT('components.reasoningEffortDropdown.model_own_short') : undefined}
        />
      </div>
      <div className={`relative mt-1 h-[14px] select-none text-[10px] text-muted transition-opacity ${isDefault ? 'opacity-40' : ''}`}>
        <span className="absolute left-0">{i18nT('components.reasoningEffortDropdown.faster')}</span>
        <span className="absolute right-0">{i18nT('components.reasoningEffortDropdown.smarter')}</span>
      </div>
      {isDefault && (
        <p id={lockedHintId} className="mt-2 text-[11px] leading-snug text-muted">
          {i18nT('components.reasoningEffortDropdown.slider_locked_hint')}
        </p>
      )}
      <div className="mt-3.5 flex items-center justify-between gap-2">
        <span className="text-[12px] text-text">{defaultToggleLabel}</span>
        <Toggle checked={isDefault} onChange={handleToggleDefault} label={defaultToggleLabel} />
      </div>
    </div>
  )
}
