import { useSyncExternalStore } from 'react'
import { registerModuleStateReset } from './moduleStateReset'

/**
 * Where theme-pack decoration paints relative to the dashboard chrome (#7377).
 *
 * The dashboard shell (`data-testid="dashboard-shell"` in App.tsx) is
 * `relative z-[1]`, so it is its own stacking context: every z-index INSIDE it —
 * the top bar's included — is ordered only against its siblings in the shell,
 * and the shell as a whole sits at z=1 against the root. A `position: fixed`
 * overlay rendered as a sibling of `<App />` therefore competes with the shell's
 * z=1, never with the top bar's z=45, and wins with any z-index above 1 — even
 * an overlay clamped to 44 paints over the header. The only way an overlay can
 * sit above the chat surface but below the chrome is to be a child of the same
 * stacking context as the chrome: the shell.
 *
 * So the shell renders one slot, `ThemeExperienceLayer` portals its decorative
 * overlays into it, and the slot itself is a fixed, click-through stacking
 * context pinned at `OVERLAY_Z_MAX`. Being a stacking context is what makes the
 * ceiling structural: nothing rendered inside can rise above the slot's own
 * z-index however large a value the manifest asks for.
 */

/** DOM id of the in-shell slot theme overlays portal into. */
export const THEME_DECOR_SLOT_ID = 'theme-decor-slot'

/**
 * DOM id of the in-shell slot for `layer: "behind"` overlays. It sits at
 * z-index -1 inside the shell's stacking context, so it paints over the shell's
 * own background but under the nav, content and panels.
 */
export const THEME_DECOR_BEHIND_SLOT_ID = 'theme-decor-slot-behind'

/** The top bar's z-index while it is a grid row of the shell (App.tsx header). */
export const TOPBAR_Z = 45

/**
 * The top bar's z-index in focus mode, where it leaves the grid and becomes an
 * absolute overlay clearing the chat-pane stack (max 61) and the rail (50).
 */
export const TOPBAR_FOCUS_Z = 62

/**
 * Ceiling for a pack overlay's zIndex, and the slot's own z-index. Derived, not
 * chosen: strictly below the top bar in BOTH its layouts so the ordering cannot
 * drift back into a tie (the pre-#7377 state was 45 vs 45, decided by DOM order).
 */
export const OVERLAY_Z_MAX = Math.min(TOPBAR_Z, TOPBAR_FOCUS_Z) - 1

// `ThemeExperienceLayer` mounts ABOVE the router (main.tsx) and outlives every
// shell — onboarding, bootstrap and the multi-instance viewport all render
// without one — so the slot cannot be passed down as a prop. The shell registers
// it from a ref callback (null again on unmount) and the layer subscribes; a
// module-level store, same shape as `useFocusMode`, so there is exactly one
// slot per document and no DOM polling.
let slot: HTMLElement | null = null
let behindSlot: HTMLElement | null = null
const listeners = new Set<() => void>()

/** Ref callback for the shell's slot element. */
export function registerThemeDecorSlot(el: HTMLElement | null): void {
  if (slot === el) return
  slot = el
  listeners.forEach(l => l())
}

/** Ref callback for the shell's behind-content slot (overlays with `layer: "behind"`). */
export function registerThemeDecorBehindSlot(el: HTMLElement | null): void {
  if (behindSlot === el) return
  behindSlot = el
  listeners.forEach(l => l())
}

function subscribe(cb: () => void) {
  listeners.add(cb)
  return () => { listeners.delete(cb) }
}

const getSnapshot = () => slot
const getBehindSnapshot = () => behindSlot

/** The in-shell slot, or null while no shell is mounted (render inline then). */
export function useThemeDecorSlot(): HTMLElement | null {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot)
}

/** The in-shell behind-content slot, or null while no shell is mounted. */
export function useThemeDecorBehindSlot(): HTMLElement | null {
  return useSyncExternalStore(subscribe, getBehindSnapshot, getBehindSnapshot)
}

// The chat composer dock's slot for the theme-sounds mute toggle on a phone
// (#43431). There the dock fills the bottom edge, so a corner-pinned toggle
// lands on its send/stop button; anchored to the dock's top edge instead, the
// toggle rises with the dock however tall the draft or its cards grow.
let muteSlot: HTMLElement | null = null

/**
 * The dock slot's z-index: the fixed corner toggle's z-[50], so the toggle
 * stays tappable above a pointer-interactive overlay (OVERLAY_Z_MAX). The slot
 * and the decor slot share the shell's stacking context, so this only holds
 * while no ancestor of the slot between it and the shell creates a stacking
 * context of its own (z-index, transform, filter, isolation).
 */
export const THEME_MUTE_SLOT_Z = 50

/** Ref callback for the composer dock's mute-toggle slot. */
export function registerThemeMuteSlot(el: HTMLElement | null): void {
  if (muteSlot === el) return
  muteSlot = el
  listeners.forEach(l => l())
}

const getMuteSnapshot = () => muteSlot

/** The composer dock's mute-toggle slot, or null while no dock is mounted. */
export function useThemeMuteSlot(): HTMLElement | null {
  return useSyncExternalStore(subscribe, getMuteSnapshot, getMuteSnapshot)
}

/** Test seam: restore the module default between cases. */
export function __resetThemeDecorSlot(): void {
  slot = null
  behindSlot = null
  muteSlot = null
  listeners.clear()
}
registerModuleStateReset(__resetThemeDecorSlot)
