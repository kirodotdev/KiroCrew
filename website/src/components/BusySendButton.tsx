import { useCallback, useEffect, useRef, useState } from 'react'
import { OverlayPortal } from './overlayRoot'
import { ArrowUpFromLine, Check, ChevronDown, Sparkles, Target } from 'lucide-react'
import { useMenuKeyboard } from '../hooks/useMenuKeyboard'
import { useAnchorRemeasure } from '../hooks/useAnchorRemeasure'
import { safeGetItem, safeSetItem } from '../utils/safeStorage'
import { platformShortcut } from '../utils/platform'
import { anchoredPopupBox } from '../lib/pickerMenu'

import { i18nT } from '../i18n/t'

/** Send behavior while the composer is BUSY — a running turn, or background sub-agents
 *  still running for the slot. 'steer' (default) acts on the text immediately (injecting
 *  into a live turn, or starting one); 'queue' defers it to the next turn; 'auto' asks
 *  the gateway to choose between those two for this message (`message.steer`), and is
 *  offered only while the host says the Decisions seam is available. */
export type BusySendMode = 'steer' | 'queue' | 'auto'

export const BUSY_SEND_MODE_LS_KEY = 'mc-busy-send-mode'

/**
 * Catalog KEYS for the two modes' menu copy.
 *
 * Keys, not strings: these are built at module load, so an `i18nT()` call here
 * would freeze whatever language was active at boot and never re-resolve on a
 * language switch. The lookups happen in the menu's render.
 *
 * Shaped as flat `Record`s of full literal keys, indexed inline at the `i18nT()`
 * call, because that is the only form `scripts/check-i18n-keys.mjs` can resolve
 * statically — nested in the array and read as `i18nT(m.labelKey)` the gate
 * cannot see the key at all.
 *
 * `steer` reuses the label the split button's `aria-label` already ships rather
 * than sending a duplicate English string to ten locales.
 */
const BUSY_SEND_MODE_LABEL_KEY: Record<BusySendMode, string> = {
  steer: 'components.chatInput.steer',
  queue: 'components.chatInput.queue',
  auto: 'components.chatInput.auto_jev',
}
const BUSY_SEND_MODE_DESC_KEY: Record<BusySendMode, string> = {
  steer: 'components.chatInput.steer_act_on_this_right_away_desc',
  queue: 'components.chatInput.queue_run_after_the_current_work_finishes_desc',
  auto: 'components.chatInput.auto_jev_desc',
}
/**
 * Catalog keys for the FIRE half's tooltip and accessible name, one per mode.
 *
 * Flat `Record`s indexed at the `i18nT()` call, for the reason the menu's maps
 * above are: that is the only form `scripts/check-i18n-keys.mjs` resolves
 * statically. Three modes now, so a nested ternary at the call site would carry
 * the key inside an expression the gate cannot read.
 */
const FIRE_TITLE_KEY: Record<BusySendMode, string> = {
  steer: 'components.chatInput.steer_act_on_this_as_soon_as_possible_enter',
  queue: 'components.chatInput.queue_run_after_the_current_work_finishes_enter',
  auto: 'components.chatInput.auto_jev_enter',
}
const FIRE_LABEL_KEY: Record<BusySendMode, string> = {
  steer: 'components.chatInput.steer',
  queue: 'components.chatInput.queue_message',
  auto: 'components.chatInput.auto_jev',
}
const BUSY_SEND_MODES: Array<{ mode: BusySendMode; icon: React.ReactNode }> = [
  { mode: 'steer', icon: <Target size={15} /> },
  { mode: 'queue', icon: <ArrowUpFromLine size={15} /> },
  { mode: 'auto', icon: <Sparkles size={15} /> },
]

/** Storage key for one slot's preference. A slot-less consumer gets a scoped
 *  sentinel key rather than the legacy unscoped one: the legacy key is a READ-ONLY
 *  migration source (see readBusySendMode), because a live write to it would
 *  change the inherited default of every slot that never chose a mode — the exact
 *  cross-session leak this scoping exists to prevent. */
function busySendModeKey(slotKey?: string | null): string {
  return `${BUSY_SEND_MODE_LS_KEY}:${slotKey || 'no-slot'}`
}

/** The stored spelling of a mode, or `'steer'` for anything this build does not
 *  know. Unrecognised reads as the shipped default rather than as the last value
 *  written: storage outlives a build, so a mode a future version adds must not
 *  leave an older one sending with a flag its gateway never learned. */
function asMode(stored: string | null): BusySendMode {
  return stored === 'queue' || stored === 'auto' ? stored : 'steer'
}

export function readBusySendMode(slotKey?: string | null): BusySendMode {
  const scoped = safeGetItem(busySendModeKey(slotKey))
  if (scoped !== null) return asMode(scoped)
  // Migration fallback: before per-slot scoping the preference lived under the
  // unscoped key. A slot that has never chosen a mode inherits that value, so
  // an existing "queue" user keeps their default instead of being reset.
  return asMode(safeGetItem(BUSY_SEND_MODE_LS_KEY))
}

/**
 * The GLOBAL default — what Enter does while busy in a session whose split
 * button was never touched. Settings → Chat writes it; `readBusySendMode` falls
 * back to it for every slot without a scoped choice. Stored under the legacy
 * unscoped key, which is exactly the inheritance the migration comment above
 * describes: sessions that made their own choice keep it, everyone else follows.
 */
export function readBusySendDefault(): BusySendMode {
  return asMode(safeGetItem(BUSY_SEND_MODE_LS_KEY))
}

export function setBusySendDefault(mode: BusySendMode): boolean {
  const ok = safeSetItem(BUSY_SEND_MODE_LS_KEY, mode)
  // Mounted composers whose slot has NO scoped choice inherit the default, so
  // they must move now, not on their next mount; scoped slots are untouched.
  for (const [storageKey, subs] of modeListeners) {
    if (safeGetItem(storageKey) !== null) continue
    for (const fn of subs) fn(mode)
  }
  return ok
}

/** Live subscribers to the persisted mode, grouped by storage key. "What does
 *  Enter do while busy" is a PER-SLOT preference: the composers sharing one slot
 *  (main chat and its side panel) must move together the moment it changes —
 *  localStorage alone only syncs across tabs, never within one — while composers
 *  bound to OTHER slots must not move at all. */
const modeListeners = new Map<string, Set<(m: BusySendMode) => void>>()

/** Read + write one slot's busy-send preference. Every mounted consumer of the
 *  SAME slot updates on a change from any other; other slots are untouched. */
export function useBusySendMode(slotKey?: string | null): [BusySendMode, (m: BusySendMode) => void] {
  const storageKey = busySendModeKey(slotKey)
  const [mode, setMode] = useState<BusySendMode>(() => readBusySendMode(slotKey))
  // Rebind (a mounted composer switching slots when activeSlot changes) is
  // resolved DURING render — React's adjust-state-on-prop-change pattern — so
  // the previous slot's mode is never painted, not even for the one frame an
  // effect-based re-read would leave it visible (and clickable).
  const [boundKey, setBoundKey] = useState(storageKey)
  if (boundKey !== storageKey) {
    setBoundKey(storageKey)
    setMode(readBusySendMode(slotKey))
  }
  useEffect(() => {
    let subs = modeListeners.get(storageKey)
    if (!subs) {
      subs = new Set()
      modeListeners.set(storageKey, subs)
    }
    subs.add(setMode)
    return () => {
      subs.delete(setMode)
      if (subs.size === 0) modeListeners.delete(storageKey)
    }
  }, [storageKey])
  const publish = useCallback((m: BusySendMode) => {
    safeSetItem(storageKey, m)
    const subs = modeListeners.get(storageKey)
    if (subs) for (const fn of subs) fn(m)
  }, [storageKey])
  return [mode, publish]
}

/**
 * The split send button shown while a turn is running: `[ action | ▾ ]`. The
 * main area fires the selected mode (the same action Enter takes); the chevron
 * opens a mode picker.
 *
 * Shared by the main composer and the side panel so the two surfaces cannot
 * drift on the icon, colour, copy, or keyboard semantics of "send while busy".
 */
export default function BusySendButton({
  mode,
  onModeChange,
  onFire,
  disabled = false,
  disabledReason,
  altChordAvailable = false,
  autoAvailable = false,
  onPicked,
  openBelow = false,
}: {
  mode: BusySendMode
  onModeChange: (m: BusySendMode) => void
  /** Fire the currently selected mode with the composer's text. */
  onFire: () => void
  disabled?: boolean
  /** Why the fire half is disabled, shown as its tooltip in place of the mode's. */
  disabledReason?: string
  /**
   * Whether `Auto (decision model)` may be offered: the gateway reports the Decisions seam
   * as permitted by governance AND consented to. Only the host knows, and it
   * defaults to FALSE so a surface that never asks cannot offer a mode whose
   * answer the gateway would refuse to make.
   */
  autoAvailable?: boolean
  /**
   * Whether ⌘↩ / Ctrl+Enter currently performs the OTHER action for one send.
   * Only the host knows (it depends on the send-key mode), and the menu must not
   * promise a chord that in `ctrl-enter` mode sends with the CURRENT action and
   * in `enter-ctrl-newline` inserts a newline.
   */
  altChordAvailable?: boolean
  /** Where focus goes after a PICK closes the menu. Without it the caret
   *  trigger takes focus back, which is right for Escape (the user returns to
   *  where they were) but wrong after choosing steer/queue: the caret is a
   *  button, so the Enter meant as "send" re-opens the menu (#18313). The
   *  host owns the composer and returns `true` when it took focus; `false`
   *  (touch: focusing the box pops the keyboard) falls back to the caret. */
  onPicked?: () => boolean
  /** Open the mode menu below the split button, capped to the room below
   *  (`ChatInputProps.openBelow`): the top-down chat layout puts the composer
   *  at the top of the window, where there is no room above. */
  openBelow?: boolean
}) {
  const [menuOpen, setMenuOpen] = useState(false)
  const [menuRect, setMenuRect] = useState<DOMRect | null>(null)
  const splitRef = useRef<HTMLDivElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  const caretRef = useRef<HTMLButtonElement>(null)

  const closeToTrigger = useCallback(() => {
    setMenuOpen(false)
    caretRef.current?.focus()
  }, [])

  // The portaled picker advertises role="menu", so it uses the shared menu
  // contract: arrows wrap, Home/End jump, and Tab stays within the open rows.
  // Escape remains host-owned because closing must restore the caret trigger.
  useMenuKeyboard({ enabled: menuOpen, containerRef: menuRef })

  useEffect(() => {
    if (!menuOpen) return
    // Menu is portaled to the body-level overlay root (escapes the composer's overflow-hidden), so the
    // outside-click guard must exclude both the split button and the menu.
    const h = (e: MouseEvent) => {
      const t = e.target as Node
      if (!splitRef.current?.contains(t) && !menuRef.current?.contains(t)) setMenuOpen(false)
    }
    document.addEventListener('mousedown', h)
    return () => document.removeEventListener('mousedown', h)
  }, [menuOpen])

  const measureMenu = useCallback(() => {
    if (splitRef.current) setMenuRect(splitRef.current.getBoundingClientRect())
  }, [])

  // Keeps the portaled picker anchored while the trigger moves under it --
  // notably when the mobile keyboard closes (visualViewport-only signal).
  useAnchorRemeasure(menuOpen, measureMenu)

  const toggleMenu = () => {
    if (!menuOpen) measureMenu()
    setMenuOpen(o => !o)
  }
  const select = (m: BusySendMode) => {
    onModeChange(m)
    setMenuOpen(false)
    // A pick is a finished action whose next step is the composer; only a
    // cancel (Escape above) returns to the caret unconditionally.
    if (!onPicked?.()) caretRef.current?.focus()
  }

  return (
    <div className="relative flex items-center" ref={splitRef}>
      <div className={`flex items-stretch h-8 rounded-full overflow-hidden transition-colors ${mode === 'queue' ? 'bg-warn text-warn-fg' : 'bg-accent text-accent-fg'}`}>
        {/* Only the fire half dims when disabled: the caret (mode toggle) stays
            live because picking steer-vs-queue before typing is a real workflow,
            and a dimmed control that still works would read as broken. */}
        <button
          className="w-8 h-8 bg-transparent border-none flex items-center justify-center cursor-pointer disabled:cursor-not-allowed disabled:opacity-40 hover:bg-black/15 transition-all text-inherit"
          onClick={onFire}
          disabled={disabled}
          title={disabled && disabledReason ? disabledReason : FIRE_TITLE_KEY[mode] ? i18nT(FIRE_TITLE_KEY[mode]) : ''}
          aria-label={FIRE_LABEL_KEY[mode] ? i18nT(FIRE_LABEL_KEY[mode]) : ''}
          data-testid="busy-send-button"
          data-mode={mode}
        >
          {mode === 'queue' ? <ArrowUpFromLine size={16} /> : mode === 'auto' ? <Sparkles size={16} /> : <Target size={16} />}
        </button>
        <div className="w-px my-1.5 bg-current opacity-40" aria-hidden="true" />
        <button
          ref={caretRef}
          className="w-6 h-8 bg-transparent border-none flex items-center justify-center cursor-pointer hover:bg-black/15 transition-all text-inherit"
          onClick={toggleMenu}
          aria-haspopup="menu"
          aria-expanded={menuOpen}
          aria-label={i18nT('components.chatInput.send_options')}
          title={i18nT('components.chatInput.send_options')}
          data-testid="busy-send-caret"
        >
          <ChevronDown size={14} className={`transition-transform ${menuOpen ? 'rotate-180' : ''}`} />
        </button>
      </div>
      {menuOpen && menuRect && <OverlayPortal>
        <div
          ref={menuRef}
          role="menu"
          tabIndex={-1}
          onKeyDown={event => {
            if (event.key !== 'Escape') return
            event.preventDefault()
            event.stopPropagation()
            closeToTrigger()
          }}
          className={`fixed w-[min(250px,calc(100vw-16px))] rounded-xl bg-bg-elevated border border-border shadow-xl p-1.5 animate-slide-up z-[60]${openBelow ? ' overflow-y-auto' : ''}`}
          style={{ left: Math.max(8, Math.min(menuRect.right - Math.min(250, window.innerWidth - 16), window.innerWidth - Math.min(250, window.innerWidth - 16) - 8)), ...anchoredPopupBox(menuRect, openBelow, 8) }}
        >
          {BUSY_SEND_MODES.filter(({ mode: m }) => m !== 'auto' || autoAvailable).map(({ mode: m, icon }) => (
            <button
              key={m}
              role="menuitemradio"
              aria-checked={mode === m}
              data-option=""
              tabIndex={-1}
              onClick={() => select(m)}
              // `focus-visible` rather than `focus`: focus lands on this row as
              // the menu opens, and a plain `focus:` tint would paint it exactly
              // like the hover state for as long as the menu is open.
              className="w-full flex items-center gap-2.5 px-2 py-1.5 rounded-lg bg-transparent hover:bg-bg-hover focus-visible:bg-bg-hover focus:outline-hidden transition-colors cursor-pointer text-left border-none"
              data-testid={`busy-send-mode-${m}`}
            >
              <span className={`shrink-0 ${m === 'queue' ? 'text-warn' : 'text-accent'}`}>{icon}</span>
              <div className="min-w-0 flex-1">
                <div className="text-[12px] font-medium text-text">{i18nT(BUSY_SEND_MODE_LABEL_KEY[m])}</div>
                <div className="text-[11px] text-muted leading-snug">{i18nT(BUSY_SEND_MODE_DESC_KEY[m])}</div>
              </div>
              {mode === m && <Check size={14} className="text-accent shrink-0" />}
            </button>
          ))}
          {/* The keyboard gesture for a one-off flip, so the menu is not the only
              way to reach the other action — named concretely (queue vs steer)
              for the CURRENT mode, and only when the host says the chord is live.
              A div (block) so the hint is its own text run, not glued onto the
              last option's description. */}
          {altChordAvailable && (
            <div className="text-[11px] text-muted px-2 pt-1.5 pb-1 border-t border-border mt-1">
              {/* The chord takes the OTHER action for one send. From `queue` that
                  is a steer; from `steer` and from `auto` it is a queue, because
                  a one-off flip out of `auto` is the sender overriding the
                  decision rather than asking for one. */}
              {mode === 'queue'
                ? i18nT('components.chatInput.alt_action_hint_steers', { chord: platformShortcut('Cmd+Enter') })
                : i18nT('components.chatInput.alt_action_hint_queues', { chord: platformShortcut('Cmd+Enter') })}
            </div>
          )}
        </div>
      </OverlayPortal>}
    </div>
  )
}
