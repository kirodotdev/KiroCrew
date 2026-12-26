/**
 * Surface registry — single source of truth for top-level navigation
 * destinations in the dashboard.
 *
 * The left rail contains a mix of static built-in nav items (Chat,
 * Notifications, Settings, ...) and dynamic app nav items (loaded from
 * installed apps). Both kinds register here through one shape: a `Surface`
 * describes a nav destination plus how its badge count is derived.
 * `shell/nav/navItems.ts` iterates the registry exactly once (`NAV_ITEMS`), and
 * `App.tsx` renders the nav items and their badges from it;
 * `ChatPage` resolves the slot filter via `surface.slotMode` instead of a
 * hardcoded comparison; new surfaces (built-in or third-party) register one
 * entry and everything else (route, badge, slot routing) just works.
 *
 * Slot-bearing vs non-slot surfaces:
 * - **Slot-bearing** surfaces (`slotMode` set) — Chat (`''`) and any future
 *   modes — pull their badge count from
 *   `selectUnreadByMode(slotMode)`. These are also the surfaces ChatPage
 *   filters slots into.
 * - **Non-slot** surfaces (no `slotMode`) — Notifications and third-party
 *   apps — supply their own `unreadSelector` that reads from wherever their
 *   truth lives (notifications slice, app's own state, etc.).
 *
 * Adding a new chat-mode surface (e.g. a future "Code Review" mode):
 *   registerBuiltinSurface({
 *     navId: 'reviews',
 *     route: '/reviews',
 *     label: 'Reviews',
 *     icon: <GitPullRequest size={16} />,
 *     group: 'Apps',
 *     slotMode: 'reviews',
 *     badgeLabel: 'unread reviews',
 *   })
 * — the badge, the route filter, and the unread routing fall out for free.
 */
import { useMemo, type ReactElement } from 'react'
import { selectUnreadByMode, slotSurfaceKey } from '../store/dashboardSlice'
import { smartNotificationOn, useSmartNotificationKept } from '../utils/smartNotification'
import type { ChatSlot } from '../types'
import type { RootState } from '../store'
import { readPreviewFlag } from '../utils/previewFlags'

import { i18nT } from '../i18n/t'
import type { SurfaceGroup } from './surfaceData'
// Defined beside the pure surface data so the find_ui generator can read that
// data without importing the store; re-exported so call sites keep one import.
export { surfaceMachineValue } from './surfaceData'
export type { SurfaceGroup } from './surfaceData'

/**
 * Values from outside the Redux store that a surface's count depends on. A
 * selector reading one of them directly would not follow a change: nothing
 * dispatches when it changes, and a memoized selector called with the same root
 * state returns its last answer. So the host that shows a count subscribes to
 * each value (`useSurfaceCountInputs`) and passes the current one in.
 */
export interface SurfaceCountInputs {
  /** Whether Smart notification is on. */
  smartNotification: boolean
}

/** The inputs as they are right now, for a caller that shows no count. */
export function surfaceCountInputsNow(): SurfaceCountInputs {
  return { smartNotification: smartNotificationOn() }
}

/** The inputs, subscribed: a component showing a count re-renders, and passes a
 *  new object, as soon as one of them changes. */
export function useSurfaceCountInputs(): SurfaceCountInputs {
  const smartNotification = useSmartNotificationKept()
  return useMemo(() => ({ smartNotification }), [smartNotification])
}

/** Anything that can appear as a top-level destination in the left rail. */
export interface Surface {
  /** Stable identifier matching the prior NAV_ITEMS `id` for back-compat. */
  navId: string
  /** Route path (must be unique across surfaces). */
  route: string
  /**
   * Display label used in the nav item — the English fallback.
   *
   * Surfaces are registered at MODULE LOAD, before any language is resolved, so
   * this string cannot be translated in place: whatever language was active at
   * import time would be frozen in forever. Set `labelKey` instead and let the
   * consumer resolve it per render.
   */
  label: string
  /**
   * i18n catalog key for `label`, resolved at RENDER time via `surfaceLabel()`.
   *
   * Optional so a downstream edition (or an app-contributed surface) can keep
   * registering a plain `label` and stay correct — it simply renders untranslated.
   */
  labelKey?: string
  /** Lucide icon (or per-app `<img>`) — built-ins import from lucide-react. */
  icon: ReactElement
  /** Sidebar group bucket. */
  group: SurfaceGroup
  /**
   * Slot-bearing surface: any chat slot whose effective surface key
   * (`slot.surface ?? slot.mode`) equals this string belongs here. Used by
   * `ChatPage` to filter slots and by the badge selector. Omit for non-slot
   * surfaces (Notifications, Settings, third-party apps that own their own
   * counts).
   */
  slotMode?: string
  /**
   * Custom selector for the unread/attention badge count. Used by surfaces
   * whose badge isn't derived from chat slots (notifications, apps).
   * Slot-bearing surfaces should omit this — the count is derived from
   * `slotMode` automatically.
   *
   * MUST be referentially stable and computationally cheap. Both
   * `selectSurfaceBadgeCount(navId)` and `selectAllSurfacesAttention` invoke
   * every registered surface's `unreadSelector` on every Redux dispatch
   * (they aren't wrapped in `createSelector` because the inputs span
   * multiple slices and arbitrary derivations). If a custom selector does
   * non-trivial work (filter/sort/etc.), wrap it in `createSelector` at the
   * source slice (see `selectUnreadByMode` for the memoized pattern). The
   * slot-bearing path is already memoized via `selectUnreadByMode`.
   *
   * A count that depends on something outside the store reads it from
   * `inputs`, never directly: see {@link SurfaceCountInputs}.
   */
  unreadSelector?: (state: RootState, inputs: SurfaceCountInputs) => number
  /** The badge's tooltip ("unread conversations"), and its accessible name
   *  after the count when no `badgeCountKey` is set. */
  badgeLabel?: string
  /**
   * Catalog key for the badge label, resolved when the badge renders so it
   * follows the active language. Wins over `badgeLabel` when both are set.
   */
  badgeLabelKey?: string
  /** Plural catalog key (in `pluralKeys.json`, strings carry `{{count}}`) for
   *  the badge's accessible name, resolved with the count when it renders. */
  badgeCountKey?: string
  /**
   * Optional live-activity count, rendered as a small pulsing dot on the rail
   * item rather than folded into the unread badge. Use for "something is
   * happening on this surface right now" signals whose semantics differ from
   * unread counts — e.g. subagents running in a background chat, which must be
   * visible from any other page but is not an unread conversation.
   *
   * Same performance contract as `unreadSelector`: invoked on every dispatch,
   * so memoize non-trivial derivations at the source slice with
   * `createSelector`.
   */
  activitySelector?: (state: RootState) => number
  /** The activity readout's tooltip ("subagents in flight"), and its
   *  accessible name after the count. */
  activityLabel?: string
  /**
   * Mark a surface as registered for badge wiring only — its nav item is
   * rendered elsewhere (typically by `appNavItems` from `api.listApps()`).
   * `getBuiltinSurfaces()` excludes these so they don't show up twice in
   * NAV_ITEMS, but `selectSurfaceBadgeCount`/`selectAllSurfacesAttention`
   * still resolve their counts. Use this for built-in apps that publish a
   * manifest UI page but need a Redux-backed badge.
   */
  appOnly?: boolean
  /**
   * Hide this surface from the left nav rail while keeping its route, badge
   * selector, and attention-count contribution intact. Unlike `appOnly`
   * (which gates the attention sum on `enabledAppIds` membership), a
   * `hiddenFromNav` surface still contributes to `selectAllSurfacesAttention`
   * (browser-tab count) and `selectSurfaceBadgeCount` — only its rail item is
   * suppressed because it's surfaced elsewhere (the topbar Notifications
   * bell). The route stays registered in `App.tsx`'s `<Routes>`.
   */
  hiddenFromNav?: boolean
  /**
   * Gate this surface behind a preview flag (a key from
   * `utils/previewFlags.ts`). While the flag is off, the surface is not
   * advertised anywhere in the UI — no rail row, no Search Everywhere result,
   * and no contribution to the browser-tab attention count
   * (`selectAllSurfacesAttention` skips it) — so an unpolished page can sit on
   * `main` without being released.
   *
   * Unlike `hiddenFromNav` (a permanent "rendered elsewhere" marker, which DOES
   * still contribute to the attention count because it is advertised, just not
   * on the rail), this is temporary and conditional: the surface stays in
   * `getBuiltinSurfaces()` so its label/badge wiring is still covered by tests,
   * and consumers read `getAdvertisedSurfaces()` instead. Its route stays
   * registered in `App.tsx`, which is what makes the surface reachable once the
   * flag is on.
   */
  previewFlag?: string
  /**
   * Mark this surface as a PROMOTABLE SUB-ITEM: a destination that normally
   * lives inside another surface's secondary panel (Agent Capabilities'
   * Steering files, Skills, Hooks), which the user may promote onto the rail.
   *
   * It is registered exactly like any other surface — so it stays in
   * `getBuiltinSurfaces()` and every registry-wide invariant, `labelKey`
   * coverage included, keeps covering it — but it occupies a rail row only
   * while its navId is in the user's pinned set (`lib/navPinned.ts`). That
   * read is per render and comes from localStorage, so it cannot be expressed
   * here: `shell/nav/appRail.tsx` applies it in the ONE derivation that feeds every rail
   * list, for the same reason `previewFlag` is filtered there.
   *
   * Unlike `hiddenFromNav` (a permanent "rendered elsewhere" marker) this is
   * conditional and user-controlled, and unlike `previewFlag` the surface is
   * fully released — an unpinned sub-item is still advertised everywhere a
   * destination can be found, because it IS reachable inside its host panel.
   * Only the rail row is opt-in.
   */
  pinnable?: boolean
  /**
   * A dotted `config.json` path that turns this surface on and off. While it
   * holds a literal `false` the surface has no rail row and no Search Everywhere
   * result; its route stays registered, so a bookmark still opens the page.
   * Consumers read it through `surfaceSwitchedOn` with the shared
   * `['kirocrewConfig']` read, for the reason `previewFlag` is filtered where the
   * rail lists are built: the value is server state, not something this module
   * holds.
   */
  configSwitch?: string
  /**
   * What `configSwitch` reads as while the config holds no boolean for it (not
   * read yet, or an older gateway): the setting's own default. Omitted means on;
   * `false` is a surface its user turns on, which shows nothing until the
   * gateway's value says it is on.
   */
  configSwitchDefault?: boolean
  /**
   * The built-in app this surface was before it moved into core. The rail's Apps
   * group lists installed apps in `GET /api/apps` order (by name), so until the
   * user drags the group into an order of their own, the row stands where that
   * app's row stood rather than moving to the top of the group.
   */
  formerApp?: string
}

const _builtins: Surface[] = []

/**
 * Register a built-in surface. Call from `surfaces/builtins.tsx` at module
 * load time (side-effect import in `main.tsx`).
 *
 * Replacement semantics: if `s.navId` already exists, the entry is
 * overwritten in place. This makes Vite HMR re-evaluations idempotent (a
 * hot-reloaded `builtins.tsx` doesn't accumulate duplicates).
 *
 * Route conflicts: a *different* navId trying to claim a route already
 * taken by another surface throws synchronously. Two destinations sharing a
 * route is always a programming error (the router would resolve one
 * ambiguously). Same-navId replacement is allowed (HMR), so the check only
 * fires on a true cross-navId collision.
 */
export function registerBuiltinSurface(s: Surface): void {
  const routeOwner = _builtins.find(b => b.route === s.route && b.navId !== s.navId)
  if (routeOwner) {
    throw new Error(
      `Surface route conflict: '${s.route}' is already registered by navId='${routeOwner.navId}', cannot register it for navId='${s.navId}'`,
    )
  }
  const idx = _builtins.findIndex(b => b.navId === s.navId)
  if (idx >= 0) _builtins[idx] = s
  else _builtins.push(s)
}

/**
 * Built-in surfaces that should be rendered as primary nav items in
 * insertion order. `appOnly` surfaces are intentionally excluded — they
 * exist purely to wire a badge selector for an app rendered via
 * `appNavItems` (api.listApps()), and including them here would duplicate
 * the rail entry. Their badge counts are still resolvable via
 * `selectSurfaceBadgeCount(navId)` / `selectAllSurfacesAttention`, both of
 * which iterate `_builtins` directly.
 */
export function getBuiltinSurfaces(): readonly Surface[] {
  return _builtins.filter(s => !s.appOnly && !s.hiddenFromNav)
}

/** Look up a built-in surface by navId. Returns `undefined` for app-only ids. */
export function getBuiltinSurface(navId: string): Surface | undefined {
  return _builtins.find(s => s.navId === navId)
}

/**
 * Whether a surface may be advertised in the UI right now.
 *
 * A surface with no `previewFlag` is always advertised; a preview-gated one only
 * while its flag is on. Prefer `getAdvertisedSurfaces()` at a call site that
 * renders a LIST — it applies this predicate for you, so a consumer cannot
 * forget. Use this predicate directly only for a single surface.
 *
 * Deliberately NOT folded into `getBuiltinSurfaces()`: that list is also the
 * source for registry-wide invariants (every surface carries a translatable
 * `labelKey`), and dropping preview surfaces from it would silently retire that
 * coverage for exactly the surfaces still under construction. It is also read on
 * every render, so it stays a cheap synchronous storage read with no allocation.
 */
export function surfacePreviewEnabled(s: { previewFlag?: string }): boolean {
  return !s.previewFlag || readPreviewFlag(s.previewFlag)
}

/**
 * The surfaces a consumer may ADVERTISE right now — the rail, the command
 * palette, or anything else that shows a user where they can go.
 *
 * Prefer this over `getBuiltinSurfaces().filter(...)` at a call site. The
 * distinction between the two lists is the whole point: `getBuiltinSurfaces()`
 * answers "what is registered" (and so backs registry-wide invariants like
 * every surface carrying a translatable `labelKey`, which must keep covering
 * surfaces still under construction), while this answers "what may a user see".
 * A call site that reaches for the former and forgets the filter leaks an
 * unreleased surface silently, so the safe list is the one with a name.
 */
export function getAdvertisedSurfaces(): readonly Surface[] {
  return getBuiltinSurfaces().filter(surfacePreviewEnabled)
}

/**
 * The promotable sub-items a user may pin to the rail — advertised surfaces
 * carrying `pinnable`.
 *
 * Named rather than left as an inline `.filter(s => s.pinnable)` at each call
 * site for the reason `getAdvertisedSurfaces()` gives just above: a call site
 * that reaches for the unfiltered list and forgets the predicate renders a row
 * the user never asked for, and the failure is silent. Preview gating is
 * applied first, so a sub-item of an unreleased surface is not offered.
 */
export function getPinnableSurfaces(): readonly Surface[] {
  return getAdvertisedSurfaces().filter(s => s.pinnable)
}

/**
 * Find the slot-bearing surface whose `slotMode` matches the given mode.
 * Useful for tools that want to resolve a `mode` string to its surface
 * descriptor (icon, label, route). Returns `undefined` if no surface
 * advertises that slotMode. Iterates the full registry — including
 * `appOnly` surfaces — because slot-bearing app-only surfaces are still
 * legitimate routing targets for slots.
 */
export function findSurfaceBySlotMode(mode: string | undefined): Surface | undefined {
  const m = mode || ''
  return _builtins.find(s => s.slotMode === m)
}

/**
 * Filter a list of slots down to those that belong to a given slot-bearing
 * surface (by slotMode). Falls back to `slot.surface ?? slot.mode ?? ''` so
 * older payloads (no `surface` field) still route correctly.
 */
export function filterSlotsBySurface(slots: readonly ChatSlot[], slotMode: string): ChatSlot[] {
  return slots.filter(s => slotSurfaceKey(s) === slotMode)
}

/**
 * Intersect a list of unread slot keys with the slots that belong to a given
 * surface — returns only the unread keys whose slot is on this surface.
 *
 * Used by `ChatPage` to scope the sidebar's "show only unread" toggle: its
 * tooltip count and auto-drain effect read this list, so without scoping a
 * cross-mode unread (e.g. a dashboard slot becoming unread while you're on
 * /chat) would inflate the toggle's count even though the sidebar's visible
 * session list — built from `filterSlotsBySurface` — wouldn't show it.
 *
 * Orphan unread keys (slot key in `unreadKeys` but not in `slots`, e.g.
 * deleted before reconciliation) are excluded; they're not visible in the
 * sidebar regardless, and `fetchSlots.fulfilled` drains them from
 * `unreadSlots` shortly after.
 *
 * Note — intentional asymmetry with the nav badge: `countUnreadByMode` in
 * `dashboardSlice.ts` treats orphans as the default chat surface (`''`) so
 * the Chat nav badge doesn't transiently drop while reconciliation is in
 * flight. Orphans the next reconcile will not drain (a partial list, or keys
 * the gateway holds) are left out there too. This helper drops them instead because they can't be displayed
 * in the sidebar regardless, and showing a higher count than visible
 * sessions would be a worse UX than hiding the (about-to-be-drained) item.
 */
export function filterUnreadKeysBySurface(
  unreadKeys: readonly string[],
  slots: readonly ChatSlot[],
  slotMode: string,
): string[] {
  if (unreadKeys.length === 0) return []
  const surfaceKeys = new Set(
    slots.filter(s => slotSurfaceKey(s) === slotMode).map(s => s.key),
  )
  return unreadKeys.filter(k => surfaceKeys.has(k))
}

/**
 * Resolve the badge count for a registered surface. Slot-bearing surfaces
 * derive the count from `selectUnreadByMode`; non-slot surfaces use their
 * `unreadSelector`. Returns 0 for unknown navIds.
 *
 * Selectors are cached per `navId` so that consumers (typically inside a
 * `<NavBadge navId={...}>` rendered in a list of nav items) get stable
 * function references, which keeps `useAppSelector`'s referential-equality
 * fast-path effective. The cached function captures the navId by closure
 * and re-resolves the surface from the registry on each call so that HMR
 * replacements (same navId, new entry object) are picked up.
 *
 * A host that shows the count passes `useSurfaceCountInputs()`: the selector is
 * then cached per navId and input value, so a changed input hands
 * `useAppSelector` a new selector and the count is taken again. Without
 * `inputs` the values are read at each call.
 */
const _badgeCountSelectorCache = new Map<string, (state: RootState) => number>()
const _activityCountSelectorCache = new Map<string, (state: RootState) => number>()
export function selectSurfaceBadgeCount(navId: string, inputs?: SurfaceCountInputs): (state: RootState) => number {
  const cacheKey = inputs ? `${navId}|${inputs.smartNotification ? 1 : 0}` : navId
  let sel = _badgeCountSelectorCache.get(cacheKey)
  if (!sel) {
    sel = (state: RootState): number => {
      const surface = _builtins.find(s => s.navId === navId)
      if (!surface) return 0
      if (surface.unreadSelector) return surface.unreadSelector(state, inputs ?? surfaceCountInputsNow())
      if (surface.slotMode !== undefined) return selectUnreadByMode(surface.slotMode)(state)
      return 0
    }
    _badgeCountSelectorCache.set(cacheKey, sel)
  }
  return sel
}

/**
 * Live-activity count for a surface's rail item. Deliberately separate from
 * `selectSurfaceBadgeCount`: activity is a transient "in flight now" signal
 * rendered as a dot, and must not inflate the unread badge number (nor the
 * browser-tab attention sum, which `selectAllSurfacesAttention` owns).
 */
export function selectSurfaceActivityCount(navId: string): (state: RootState) => number {
  let sel = _activityCountSelectorCache.get(navId)
  if (!sel) {
    sel = (state: RootState): number => {
      const surface = _builtins.find(s => s.navId === navId)
      return surface?.activitySelector ? surface.activitySelector(state) : 0
    }
    _activityCountSelectorCache.set(navId, sel)
  }
  return sel
}

/**
 * Sum every built-in surface's badge count. Drives the browser tab title
 * attention number alongside dynamic app badges. Composes the per-surface
 * selectors directly (no `.find()` per call) so it's O(surfaces) on each
 * Redux state change rather than O(surfaces²); the per-surface inner
 * selectors are themselves memoized via `selectUnreadByMode`.
 *
 * A preview-gated surface is skipped while its flag is off, which is a
 * user-visible correctness point rather than tidiness: the tab title is an
 * ADVERTISEMENT too. A gated surface has no rail row and no Search Everywhere
 * entry, so a count it contributes shows the user a `(1)` they cannot trace to
 * anything or clear — and slots for a hidden surface really do exist, since
 * gating removes the ingress and deliberately leaves earlier work running.
 * `hiddenFromNav` is the deliberate opposite: it still contributes, because it
 * IS advertised, just somewhere other than the rail (the topbar bell).
 *
 * The cost is one synchronous `localStorage` read per gated surface per
 * dispatch, the same read `getAdvertisedSurfaces()` already performs on every
 * render, and it is paid only by surfaces that carry a flag at all.
 *
 * The tab title passes `useSurfaceCountInputs()`, so a changed input re-counts
 * at once; see {@link SurfaceCountInputs}.
 */
export function selectAllSurfacesAttention(state: RootState, inputs: SurfaceCountInputs = surfaceCountInputsNow()): number {
  let total = 0
  for (const s of _builtins) {
    if (s.appOnly && !state.dashboard.enabledAppIds.includes(s.navId)) continue
    if (!surfacePreviewEnabled(s)) continue
    if (s.unreadSelector) total += s.unreadSelector(state, inputs)
    else if (s.slotMode !== undefined) total += selectUnreadByMode(s.slotMode)(state)
  }
  return total
}


/**
 * Test-only: clear the registry. Production code should never call this —
 * builtins are registered once at module load via `surfaces/builtins.tsx`.
 */
export function _resetBuiltinsForTest(): void {
  _builtins.length = 0
  _badgeCountSelectorCache.clear()
}

/**
 * Resolve a surface's display label for the CURRENT language.
 *
 * Surfaces register at module load — before a language is known — so their
 * `label` is a frozen English fallback. Call this at render time instead of
 * reading `.label` directly, or the nav rail stays English while the rest of the
 * dashboard translates (which is exactly the bug this exists to fix).
 *
 * A surface with no `labelKey` (an app-contributed or edition-registered one)
 * falls through to its literal label rather than rendering a raw key.
 */
export function surfaceLabel(s: { label: string; labelKey?: string }): string {
  return s.labelKey ? i18nT(s.labelKey) : s.label
}
