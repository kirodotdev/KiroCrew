/**
 * InstanceTabBar — a thin, full-width strip at the very top of the dashboard
 * that switches between the local dashboard and connected remote crews.
 *
 * The switcher is a single dropdown by default: the number of crews a user
 * configures is unbounded, and a horizontal strip forced them to shrink the
 * window or scroll sideways to reach the last one, so the collapsed trigger
 * costs constant width no matter how many crews exist. A many-crew user can
 * PIN it open (see the Switcher pin) to trade that constant width for an
 * always-visible chip row, so switching costs no dropdown click.
 *
 * Unread counts survive that collapse in two places, because a count hidden
 * behind a closed menu would be invisible: the trigger carries an AGGREGATE
 * badge for every crew that is not on screen, and each menu row carries its
 * own. The bar appears ONLY when at least one remote crew is connected or
 * remembered, so the common single-crew experience is unchanged. Everything
 * *below* the bar is the switchable "window" — the Local dashboard, or a remote
 * crew's embedded dashboard (see InstancesViewport). The bar intentionally
 * carries no product brand of its own; each pane shows its own brand, so
 * switching never doubles the icon/title.
 *
 * A right-aligned cluster reflects the ACTIVE remote pane's tunnel connection
 * state + token auto-refresh countdown (host SSH expiry lives in the title bar,
 * not duplicated here).
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, Fragment, type CSSProperties, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Home, Loader2, ChevronDown, Pin, Check, Lock, X } from 'lucide-react'
import { api, type InstanceView } from '../api/client'
import { isPermissionRefusal } from '../api/apiError'
import { isInstancesDisabledError } from '../utils/instancesDisabled'
import { useAppSelector } from '../store'
import { type WarmConn } from '../store/instancesSlice'
import { isEmbeddedPane } from '../lib/embedded'
import { useRelayTabs } from '../lib/relayCrewPanes'
import { embeddedTeamCrewsGroups } from './embeddedTeamCrewsGroups'
import { tokenTtlTotalSeconds } from '../lib/tokenTtl'
import { crewTransportLabel, hasDashboardPane } from '../utils/remoteCrew'
import { useSelectInstance } from '../hooks/useSelectInstance'
import { useBranding } from '../hooks/useBranding'
import { CrewLetterBadge, crewBadgeLetters, stateLabel, stateTextCls } from './crewStateMark'
import { isRelayHostOffline } from '../utils/relayHostOffline'
import { useOutageFailure } from '../hooks/useOutageFailure'
import ErrorNotice from './ErrorNotice'
import { useLabelTip } from './InstantTip'
import { errMessage } from '../utils/thunkError'
import { reportForError } from '../utils/errorReport'
import { safeSetItem } from '../utils/safeStorage'
import { CrewGlyph, CrewIconInBadge, crewIconOf, ensureCrewIcons, useCrewIcons, type CrewIconKey } from './crewIcons'
import { useCrewChipRowFit } from './crewChipRowFit'
import {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuItem,
  DropdownMenuLabel,
} from './ui/dropdown-menu'

import { i18nT } from '../i18n/t'
import { postToHost } from '../lib/hostRelay'
import { CrewAddButton, CrewMenuActions, type CrewAction } from './crewSwitcherActions'
import { fmtDuration as fmtDurationParts, fmtUnit, fmtNumber } from '../i18n/format'
import { registerModuleStateReset } from '../lib/moduleStateReset'
/**
 * Crews that get a switcher entry: sticky connect intent (`was_connected`,
 * cleared only on an explicit disconnect) OR currently connected OR warm --
 * and only crews with a dashboard to switch to (`hasDashboardPane`): a
 * fargate crew's card carries its turn URL instead of a pane.
 * Exported as the single source of truth so the viewport and the Cmd/Ctrl+digit
 * chords list the same crews as the bar. The macOS traffic-light clearance does
 * not follow the bar: the lights sit over the header the inline bar lives in.
 */
export function visibleInstanceTabs(
  instances: InstanceView[],
  warm: Record<string, WarmConn>,
): InstanceView[] {
  const byId = new Map(instances.map(i => [i.id, i]))
  return instances.filter(
    i =>
      hasDashboardPane(i) &&
      !isTurnedOff(i, byId) &&
      (i.was_connected || i.status?.state === 'connected' || !!warm[i.id]),
  )
}

/**
 * Whether the owner turned this crew Off in Settings -> Remote Crew, or turned off
 * a crew it is reached through. Off keeps `was_connected`, so the tab rule alone
 * would keep the row and show the refused connect as a tunnel error. The gateway
 * refuses to connect such a crew (`instance_disabled`), so it has no pane to
 * switch to; the Remote Crew panel is where it reads Off and is turned back on.
 * Visit-guarded, so a registry holding a loop terminates.
 */
function isTurnedOff(inst: InstanceView, byId: Map<string, InstanceView>): boolean {
  const seen = new Set<string>()
  let cur: InstanceView | undefined = inst
  while (cur && !seen.has(cur.id)) {
    if (cur.disabled) return true
    seen.add(cur.id)
    cur = cur.via_instance_id ? byId.get(cur.via_instance_id) : undefined
  }
  return false
}

/** One switcher row's place in the chain: how deep, under whom, and whether the
 *  hop it rides is up. */
export interface ChainRow {
  inst: InstanceView
  /** 0 for a crew this dashboard reaches directly, 1 for one reached through a
   *  crew, 2 for one reached through that crew in turn. */
  depth: number
  /** Display name of the crew this one is reached through, or '' at depth 0. */
  parentName: string
  /** False when an ancestor's hop is down, so this row cannot be reached even if
   *  its own last known state was 'connected' — they share the ancestor's tunnel. */
  reachable: boolean
  /** The nearest ANCESTOR that is actually down, empty when none is. Not the
   *  immediate parent: at depth 2 that parent is usually connected and merely
   *  unreachable itself, so naming it states something false and sends the reader
   *  to a row that is not the one to fix. */
  brokenAt: string
}

/** Whether a crew's own tunnel is up right now. */
function instConnected(inst: InstanceView | undefined): boolean {
  return inst?.status?.state === 'connected'
}

/**
 * Order the visible tabs as a tree: each crew followed by the crews reached
 * through it, depth-first, with the existing order preserved among siblings.
 *
 * A child whose parent is NOT in *rows* (never connected, so it has no tab) is
 * treated as a root. Dropping it instead would hide a crew that is genuinely
 * connected, and re-rooting it costs only the indent — the row still names the
 * crew it goes through in its subtitle. That name is looked up in *all* (the
 * full instance list, not just the tab-visible rows), falling back to the
 * parent's id, and the row reads unreachable through it: a parent with no tab
 * is not connected, so nothing here can reach the child through its hop.
 * A loop member appended as a root names its parent the same way.
 *
 * Visit-guarded, so a registry holding a loop terminates and every row is
 * emitted exactly once. The tab bar itself is flat; only this ordering and the
 * switcher's indent express the tree.
 */
/** What a switcher row says about its own state.
 *
 * An unreachable row says SO, instead of reporting a state the caller has already
 * contradicted. Its own tunnel may well still be up, but nothing here can reach it
 * while an ancestor's hop is down, so "connected" would be false for the whole
 * outage -- and with dimming as the only other cue the two read as opposite
 * claims. The hop is named, because the row the reader has to go fix is a
 * different one.
 */
export function rowStateLabel(entry: {
  state?: string
  reachable?: boolean
  brokenAt?: string
}): string {
  if (entry.reachable !== false) return stateLabel(entry.state)
  // `brokenAt`, never the immediate parent: at depth 2 that parent is itself only
  // unreachable, so naming it would say it is down when it is not -- the same false
  // claim this label exists to remove -- and would send the reader one row short of
  // the one to fix.
  return entry.brokenAt
    ? i18nT('components.instanceTabBar.unreachable_via', { via: entry.brokenAt })
    : i18nT('components.instanceTabBar.unreachable')
}

export function chainRows(rows: InstanceView[], all: InstanceView[] = rows): ChainRow[] {
  const present = new Set(rows.map(i => i.id))
  const parentOf = (i: InstanceView): string =>
    i.via_instance_id && present.has(i.via_instance_id) ? i.via_instance_id : ''
  // The hop a re-rooted or loop-recovered row rides, named from the full list.
  const viaName = (i: InstanceView): string => {
    const via = i.via_instance_id
    if (!via) return ''
    return all.find(p => p.id === via)?.name || rows.find(p => p.id === via)?.name || via
  }
  const children = new Map<string, InstanceView[]>()
  for (const inst of rows) {
    const key = parentOf(inst)
    const list = children.get(key)
    if (list) list.push(inst)
    else children.set(key, [inst])
  }
  const out: ChainRow[] = []
  const seen = new Set<string>()
  const walk = (
    parentId: string,
    depth: number,
    parentName: string,
    reachable: boolean,
    brokenAt: string,
  ) => {
    for (const inst of children.get(parentId) ?? []) {
      if (seen.has(inst.id)) continue
      seen.add(inst.id)
      // A chained crew re-rooted here because its parent has no tab: name the
      // hop, and say it is down -- the parent is not connected.
      const absentVia = parentId === '' ? viaName(inst) : ''
      if (absentVia) {
        out.push({ inst, depth, parentName: absentVia, reachable: false, brokenAt: absentVia })
        walk(inst.id, depth + 1, inst.name, false, absentVia)
        continue
      }
      out.push({ inst, depth, parentName, reachable, brokenAt })
      // The FIRST break on the path wins and is carried the rest of the way down:
      // everything below it is unreachable for that one reason.
      walk(
        inst.id,
        depth + 1,
        inst.name,
        reachable && instConnected(inst),
        brokenAt || (instConnected(inst) ? '' : inst.name),
      )
    }
  }
  walk('', 0, '', true, '')
  // A loop leaves its members unreachable from any root, so they never got
  // emitted above. Append them as roots rather than losing them: a row the user
  // can see and disconnect is what lets them fix the registry.
  for (const inst of rows) {
    if (!seen.has(inst.id))
      out.push({ inst, depth: 0, parentName: viaName(inst), reachable: true, brokenAt: '' })
  }
  return out
}

// Proactive token refresh fires once elapsed reaches this fraction of the TTL
// (must match InstancesViewport.REFRESH_AT_ELAPSED_FRAC). Drives the countdown
// to the next auto-refresh shown in the tunnel-status cluster.
const REFRESH_AT_ELAPSED_FRAC = 0.8

// Badges stop counting up at this point and render as "99+", so a runaway
// unread count cannot widen the trigger and push the header around.
const BADGE_MAX = 99

// The radio group needs a non-empty value for the Local destination, whose id is
// null; no crew id can collide with it (ids match ^[a-z0-9][a-z0-9-]{0,62}$).
const LOCAL_VALUE = '__local__'
/** A relay Crew tab's id: this, then the Crew's endpoint ID. */
const RELAY_PREFIX = 'relay:'

/** A relay Crew's id in the pin set and the switcher: the same id its open tab has,
 *  so a pinned Crew's chip is the one entry whether or not its tab is open. */
export function relayCrewPinId(endpointId: string): string {
  return `${RELAY_PREFIX}${endpointId}`
}

// Persisted preference: when set, the switcher renders every crew as an
// always-visible chip row instead of collapsing behind the dropdown. Power
// users with many crews opt in so switching costs no extra click and each
// crew's live state is visible at a glance. Off by default — the compact
// dropdown stays the norm.
//
// Backed by a module-level store (not usePersistedBool) because several bars in
// THIS realm can be mounted at once and must flip together the instant the pin
// is toggled: the header's inline bar and the InstancesViewport loading/error
// overlay strips coexist and are hidden (display:none), not unmounted, so a
// per-instance hook would leave a hidden bar on its stale value until a remount.
// This module store cannot cross into a remote pane's embedded bar — that runs
// in a separate cross-origin iframe realm with its own localStorage — so the
// embedded bar does NOT read this store. Instead the parent relays the pin into
// each pane via the `pinnedCrews` field of `mc-host-model`, and an embedded
// pin toggle posts `mc-set-crew-pin` back up; the pin set is thus one shared
// value across every pane (local header + all remote panes), not per-pane.
const PINNED_PREF_KEY = 'mc-crew-switcher-pinned'

/** The expand-everything switch this preference replaces. */
const LEGACY_EXPANDED_PREF_KEY = 'mc-crew-switcher-expanded'

/**
 * Resolve the pin set from raw stored values, migrating the legacy
 * expand-everything switch.
 *
 * A user who had pinned the switcher open wanted chips, so migrating them to an
 * EMPTY set would silently collapse the header back to a bare dropdown and read
 * as the feature having been removed. Local is the one destination guaranteed to
 * exist (no crew has to be configured for it), so it is the honest floor: they
 * keep a chip row, and pin the crews they want beside it.
 *
 * Pure, and exported, because the module store below reads storage exactly once
 * at import — a test cannot re-trigger that, so the decision has to be reachable
 * without it.
 */
export function resolvePinnedPref(stored: string | null, legacyExpanded: string | null): string[] {
  if (stored !== null) {
    try {
      const parsed: unknown = JSON.parse(stored)
      if (!Array.isArray(parsed)) return []
      return parsed.filter((id): id is string => typeof id === 'string')
    } catch {
      // A hand-corrupted value reads as "nothing pinned", never a crash.
      return []
    }
  }
  if (legacyExpanded !== null) return legacyExpanded === '1' ? [LOCAL_VALUE] : []
  return []
}

function readPinned(): Set<string> {
  try {
    const stored = localStorage.getItem(PINNED_PREF_KEY)
    const legacy = localStorage.getItem(LEGACY_EXPANDED_PREF_KEY)
    const ids = resolvePinnedPref(stored, legacy)
    // Land the migration so it runs once — but only DROP the legacy key after the
    // replacement is durable. Under a full quota the write fails, and removing
    // first would lose the preference outright with nothing to migrate from on
    // the next load; leaving the legacy key means the migration simply retries.
    if (stored === null && legacy !== null) {
      if (safeSetItem(PINNED_PREF_KEY, JSON.stringify(ids))) {
        localStorage.removeItem(LEGACY_EXPANDED_PREF_KEY)
      }
    }
    return new Set(ids)
  } catch {
    // Private mode or disabled storage: an unpinned switcher is the safe
    // fallback, never a throw during module init.
    return new Set()
  }
}

let pinnedState: Set<string> = readPinned()

const pinnedListeners = new Set<() => void>()

/**
 * Replace the pin set and broadcast to every bar in this realm. A fresh Set
 * identity per write is load-bearing: `useSyncExternalStore` compares snapshots
 * by reference, so mutating in place would not re-render.
 */
export function setCrewPins(ids: Iterable<string>) {
  pinnedState = new Set(ids)
  safeSetItem(PINNED_PREF_KEY, JSON.stringify([...pinnedState]))
  pinnedListeners.forEach(l => l())
}

/** Pin or unpin one crew (`LOCAL_VALUE` for the local dashboard). */
export function toggleCrewPin(id: string) {
  const next = new Set(pinnedState)
  if (!next.delete(id)) next.add(id)
  setCrewPins(next)
}

function subscribePinned(cb: () => void) {
  pinnedListeners.add(cb)
  return () => {
    pinnedListeners.delete(cb)
  }
}

/** Reactive read of the pin set + a toggler that broadcasts to every bar. */
export function useCrewPins(): [Set<string>, (id: string) => void] {
  const pinned = useSyncExternalStore(subscribePinned, () => pinnedState, () => pinnedState)
  return [pinned, toggleCrewPin]
}

// Persisted preference: keep the switcher's chip row in a FIXED order instead of
// pulling the crew on screen to the leading slot. Off by default — the active
// crew leads, which reads well for an occasional switcher but reshuffles the row
// on every switch, which a frequent switcher finds disorienting. When on, pinned
// crews hold their configured order and the active one is only highlighted in
// place, so the row never moves under the user.
//
// A module-level store (not usePersistedBool) for the SAME reason the pin set is
// one: several bars in this realm are mounted at once (the header's inline bar
// and the InstancesViewport loading/error overlay strips, hidden via
// display:none rather than unmounted) and must all flip the instant the
// preference toggles. Like the pin store it cannot cross into a remote pane's
// embedded bar — that runs in a separate cross-origin iframe realm with its own
// localStorage — so the embedded bar reads its own value there; the top-level
// dashboard header is the surface this preference governs.
const STABLE_ORDER_PREF_KEY = 'mc-crew-switcher-stable-order'

function readStableOrder(): boolean {
  try {
    return localStorage.getItem(STABLE_ORDER_PREF_KEY) === '1'
  } catch {
    // Private mode or disabled storage: default (active leads) is the safe
    // fallback, never a throw during module init.
    return false
  }
}

let stableOrderState: boolean = readStableOrder()

const stableOrderListeners = new Set<() => void>()

/** Test seam: read both preferences from storage again, as at load. */
function __resetCrewSwitcherPrefsForTests(): void {
  pinnedState = readPinned()
  stableOrderState = readStableOrder()
}
registerModuleStateReset(__resetCrewSwitcherPrefsForTests)

/** Set the stable-order preference and broadcast to every bar in this realm. */
export function setStableOrder(on: boolean) {
  stableOrderState = on
  safeSetItem(STABLE_ORDER_PREF_KEY, on ? '1' : '0')
  stableOrderListeners.forEach(l => l())
}

function subscribeStableOrder(cb: () => void) {
  stableOrderListeners.add(cb)
  return () => {
    stableOrderListeners.delete(cb)
  }
}

/** Reactive read of the stable-order preference + a toggler that broadcasts. */
export function useCrewSwitcherStableOrder(): [boolean, () => void] {
  const on = useSyncExternalStore(
    subscribeStableOrder,
    () => stableOrderState,
    () => stableOrderState,
  )
  return [on, () => setStableOrder(!stableOrderState)]
}

/** Compact human duration: "4h 12m", "12m", or "<1m". */
function fmtDuration(secs: number): string {
  // `<1m` keeps its literal shape: it is a threshold statement, not a duration,
  // and the sub-minute case has no unit value to format.
  if (secs < 60) return `<${fmtUnit(1, 'minute', { maximumFractionDigits: 0 })}`
  const h = Math.floor(secs / 3600)
  const m = Math.floor((secs % 3600) / 60)
  // `dropZero` drops a leading `0h` and a trailing `0m`.
  return fmtDurationParts([[h, 'hour'], [m, 'minute']], { dropZero: true })
}

/** Clamped badge text, so an unbounded count cannot stretch the trigger. */
function badgeText(count: number): string {
  return count > BADGE_MAX ? `${fmtNumber(BADGE_MAX)}+` : fmtNumber(count)
}

/** Shared unread pill. `aria-hidden` when an ancestor already names the count. */
function UnreadBadge({
  count,
  label,
  aggregate = false,
}: {
  count: number
  label?: string
  /** The trigger's roll-up of OTHER crews, styled apart from a per-row count so
   *  it does not read as the pane named beside it. */
  aggregate?: boolean
}) {
  return (
    <span
      className={
        'ml-0.5 min-w-[16px] h-4 px-1 rounded-full text-[10px] leading-4 text-center font-bold shrink-0 ' +
        (aggregate
          ? 'border border-accent text-accent bg-transparent'
          : 'bg-accent text-accent-fg')
      }
      aria-label={label}
      aria-hidden={label ? undefined : true}
    >
      {badgeText(count)}
    </span>
  )
}

/**
 * One row of the switcher menu. `entry.id === null` is the Local dashboard,
 * which has no tunnel state and no unread count of its own.
 */
export interface SwitcherEntry {
  id: string | null
  name: string
  /** Secondary line: the SSH host the crew is reached through. */
  detail: string
  /** Hover text naming the crew, its host, and its live tunnel state. */
  title: string
  state?: string
  connecting?: boolean
  /** The remote crew's icon (crewIcons). Absent for Local, a Relay Crew tab, and a
   *  pane whose host relays none: those show the bare state mark. */
  icon?: CrewIconKey
  unread: number
  /** How many crews this one is reached THROUGH: 0 for a direct crew, 1 or 2 for
   *  a chained one. Drives the switcher's indent; the tab chip stays flat. */
  depth?: number
  /** False when an ancestor's hop is down. The row greys out as a group with its
   *  parent, because it rides that parent's tunnel and cannot outlive it. */
  reachable?: boolean
  /** The nearest ancestor actually down, so an unreachable row names the true
   *  cause rather than its own immediate hop. */
  brokenAt?: string
  /** A chained crew's label for the flat surfaces — `parent \u203a child`. The tab
   *  chip is not indented, so without the path a child chip reads as just another
   *  top-level crew; the switcher's rows carry the indent instead and keep the
   *  plain `name`. Empty at depth 0. */
  pathName?: string
  /** The path's PARENT segment on its own, so the chip can render the two halves
   *  as separate boxes and squeeze only this one. A single joined string in a
   *  fixed-width box ellipsises from the right, which eats the crew's OWN name
   *  first and makes a child chip read as a duplicate of its parent. Empty at
   *  depth 0, and `pathName` stays the one-string form the title reads. */
  pathParent?: string
  /** A relay Crew tab's close, shown in place of the pin on a row the Remote Crews
   *  group does not list. A listed relay Crew is pinned from its own row there. */
  close?: () => void
  /** Named in the bar when it is in front, but no row of its own in the menu: an
   *  open relay Crew is reached through its row in the Remote Crews group. */
  menuHidden?: boolean
  /** How this dashboard reaches a crew of its own (SSH, SSM, Fargate). Set, the
   *  row reads Private with a lock and this tag, like a Private relay row. */
  source?: string
  /** On the local entry only: its name is the user's `dashboard.instance_label`,
   *  not the translated "Local". */
  labeled?: boolean
}

/**
 * The entry for this computer's own dashboard. `label` is the hub's
 * `dashboard.instance_label`: set, it names the chip and the row in place of the
 * translated "Local" (it is the user's own text, so it is never translated), and
 * the title still says it is the local dashboard, since the label alone may read
 * like any crew's name. The house icon, drawn for `id: null`, says the same.
 */
export function localSwitcherEntry(label: string): SwitcherEntry {
  const dashboard = i18nT('components.instanceTabBar.local_dashboard')
  const name = label.trim()
  return {
    id: null,
    name: name || i18nT('components.instanceTabBar.local'),
    detail: dashboard,
    title: name ? `${name} — ${dashboard}` : dashboard,
    unread: 0,
    labeled: !!name,
  }
}

/** More menu groups after the Crews (the Team Crews group). They are not
 *  destinations: no pins, no stable order, no unread. `close` closes the menu.
 *  `headed` is true when the menu already drew the "Remote Crews" heading over
 *  its own crews, so the group continues that one list without a second one. */
export type SwitcherExtraGroups = (close: () => void, headed?: boolean) => ReactNode

function SwitcherRow({
  entry,
  onSelect,
  pinned,
  noRoom,
  compact,
  onTogglePin,
}: {
  entry: SwitcherEntry
  onSelect: () => void
  /** Pinned out of this menu into a header chip. */
  pinned: boolean
  /** Pinned, but the header cut its chip off — see `useClippedChipIds`. */
  noRoom: boolean
  /** The Bots page phone bar's switcher: its cut is said on the row too. */
  compact: boolean
  onTogglePin: () => void
}) {
  const isLocal = entry.id === null
  const id = entry.id ?? LOCAL_VALUE
  // `noRoom` has to be sayable: a pinned crew with no visible chip otherwise
  // looks like the pin silently failed, and the glyph does not encode it.
  const pinTitle = pinned
    ? i18nT('components.instanceTabBar.unpin_crew', { name: entry.name })
    : i18nT('components.instanceTabBar.pin_crew', { name: entry.name })
  const pinLabel =
    pinned && noRoom
      ? `${pinTitle} — ${i18nT('components.instanceTabBar.pinned_no_room')}`
      : pinTitle
  const sideLabel = entry.close ? `${i18nT('app.close')} ${entry.name}` : pinLabel
  return (
    // The destination and its pin are SIBLING menu items sharing one visual row,
    // never a control nested inside the row: a menuitemradio may not contain
    // another interactive element (invalid ARIA, and the menu's arrow-key focus
    // cannot reach it). Two stops per row is the cost, and it keeps each pin
    // beside the crew it pins instead of in a second list of the same crews.
    <div className="flex items-center">
      <DropdownMenuRadioItem
        value={id}
        className="gap-2 text-[13px] flex-1 min-w-0 pr-2"
        onSelect={onSelect}
        title={entry.title}
      >
        {/* The dimming rides a plain wrapper, not the menu item: the item owns its
            own effects, and a second className branch on it restyles a ui/
            primitive twice over. The wrapper repeats the row's layout so the
            children space themselves exactly as they did when they were the
            item's own. */}
        <span
          className={
            'flex items-center gap-2 min-w-0 flex-1' +
            (entry.reachable === false ? ' opacity-50' : '')
          }
        >
        {/* One connector glyph per level of chain, drawn before the state dot so
            the dots of a parent and its children do not line up and read as
            siblings. Purely decorative: the row's own title and its subtitle
            ("via <crew>") are what a screen reader gets, since a box-drawing
            character announces as noise. */}
        {(entry.depth ?? 0) > 0 ? (
          <span className="shrink-0 text-muted font-mono select-none" aria-hidden>
            {'\u00a0'.repeat(((entry.depth ?? 1) - 1) * 2)}
            {'\u2514'}
          </span>
        ) : null}
        {isLocal ? (
          <Home className="lucide-inline shrink-0" />
        ) : (
          <CrewGlyph icon={entry.icon} state={entry.state} connecting={entry.connecting} />
        )}
        <span className="flex flex-col min-w-0 flex-1">
          {/* The user's own label wraps over as many lines as it needs (the menu
              scrolls): on a phone this row is the one place it can be read in
              full, since a touch screen shows no hover hint. */}
          <span data-testid="switcher-row-name" className={entry.labeled ? '[overflow-wrap:anywhere]' : 'truncate'}>{entry.name}</span>
          {/* A crew whose ssh alias IS its name would otherwise render the same
              word twice, which reads as a bug rather than as extra detail. */}
          {entry.source ? (
            // Read as a Private relay row reads: a lock, the type, then the tag.
            <span className="truncate text-[12px] text-muted" data-testid="crew-row-private">
              <Lock className="lucide-inline mr-1" aria-hidden />
              {i18nT('components.relayCrews.type_personal')} · {entry.source}
              {entry.detail && entry.detail !== entry.name ? ` · ${entry.detail}` : ''}
            </span>
          ) : entry.detail && entry.detail !== entry.name ? (
            <span className="truncate text-[12px] text-muted">{entry.detail}</span>
          ) : null}
          {/* The Bots page phone bar (`compact`) has no hover, so its cut is said
              on the row too. Hidden from assistive tech, which already hears it
              in the pin's name. */}
          {compact && pinned && noRoom ? (
            <span className="truncate text-[12px] text-muted" data-testid="crew-row-no-room" aria-hidden>
              {i18nT('components.instanceTabBar.pinned_no_room')}
            </span>
          ) : null}
        </span>
        {entry.unread > 0 ? (
          <UnreadBadge
            count={entry.unread}
            label={i18nT('components.instanceTabBar.n_unread', { n: entry.unread })}
          />
        ) : null}
        {/* Visible, not sr-only. The dot is the only other carrier of state, and
            colour alone cannot distinguish a connected crew from a failed one for
            a colourblind user — who would otherwise have to hover every row to
            find the one that errored. One label serves both audiences, so the
            word a screen reader announces is the word on screen. */}
        {entry.state ? (
          <span
            className={
              'shrink-0 text-[11px] ' +
              (entry.reachable === false ? 'text-muted' : stateTextCls(entry.state))
            }
          >
            {rowStateLabel(entry)}
          </span>
        ) : null}
        </span>
      </DropdownMenuRadioItem>
      {isLocal ? <span className="shrink-0 w-[26px]" aria-hidden /> : <DropdownMenuItem
        className="shrink-0 px-1.5 justify-center"
        role={entry.close ? undefined : 'menuitemcheckbox'}
        aria-checked={entry.close ? undefined : pinned}
        data-testid={`crew-${entry.close ? 'close' : 'pin'}-${id}`}
        title={sideLabel}
        aria-label={sideLabel}
        // Toggle from `onSelect`, the one activation handler Radix fires exactly
        // once for BOTH pointer and keyboard (Enter/Space) — the menuitemcheckbox
        // is unreachable by keyboard otherwise. Hanging the toggle on the raw DOM
        // `onClick` also dropped pointer clicks: the whole entries list re-renders
        // on every pin change (the glyph flips), so the item pressed could be
        // replaced between pointerdown and click and never receive the event.
        // preventDefault keeps the menu open so a second crew can be pinned
        // without reopening it, and stops the click from switching crews.
        onSelect={(e: Event) => {
          e.preventDefault()
          if (entry.close) entry.close()
          else onTogglePin()
        }}
      >
        {/* Two states, and FILL is the whole distinction: filled accent = pinned,
            unfilled muted outline = not pinned. The resting glyph carries no
            opacity, because it is the only affordance the feature has and
            `--muted` composited below full strength drops under the 3:1 contrast
            floor a UI control has to clear. A pinned crew whose header chip got
            clipped stays filled for the same reason inverted: fading accent to
            mark it would read as the unpinned outline and invite an accidental
            unpin, and `--accent` differs per theme so no single opacity is
            measurably safe. That state is said in the item's accessible name
            instead. */}
        {entry.close ? <X className="lucide-inline shrink-0 text-muted" aria-hidden /> : <Pin
          className={`lucide-inline shrink-0 ${pinned ? 'text-accent fill-current' : 'text-muted'}`}
          aria-hidden
        />}
      </DropdownMenuItem>}
    </div>
  )
}

// Outer container classes per variant. Inline is h-full so its 24px trigger sits
// vertically centered in the 42px header.
function barCls(variant: 'strip' | 'inline'): string {
  return variant === 'inline'
    ? 'instance-tab-bar-inline flex items-center h-full gap-1 min-w-0'
    : 'topbar-glass instance-tab-bar flex items-center gap-2 h-8 px-2 border-b border-border shrink-0 z-[46]'
}

/**
 * The switcher itself: a trigger naming the pane on screen, plus a menu of
 * every destination. Presentational — both the local and the embedded bar feed
 * it the same entry model, so the two paths cannot drift apart.
 */
function SwitcherMenu({
  entries,
  activeId,
  onSelect,
  pinned,
  onTogglePin,
  clippedPinned,
  stableOrder,
  onToggleStableOrder,
  showStableOrderToggle,
  extraGroups,
  extraNew = false,
  onAction,
  open,
  onOpenChange,
  compact = false,
}: {
  entries: SwitcherEntry[]
  activeId: string | null
  onSelect: (id: string | null) => void
  pinned: Set<string>
  onTogglePin: (id: string) => void
  clippedPinned: Set<string>
  /** The Bots page phone bar's switcher (see `SwitcherChip`). */
  compact?: boolean
  stableOrder: boolean
  onToggleStableOrder: () => void
  showStableOrderToggle: boolean
  extraGroups?: SwitcherExtraGroups
  /** An extra group holds something new (a Team Crew not seen yet): a dot on the caret. */
  extraNew?: boolean
  /** Add remote crew / Settings; `null` leaves them out (a pane whose host cannot open them). */
  onAction?: CrewAction | null
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  // Unread the user cannot see: everything that is neither the active pane nor a
  // chip currently on screen. A pinned crew whose chip got cut off counts, since
  // its badge went with it.
  const elsewhere = entries.reduce((sum, e) => {
    const id = e.id ?? LOCAL_VALUE
    const onScreen = (e.id ?? null) === activeId || (pinned.has(id) && !clippedPinned.has(id))
    return onScreen ? sum : sum + e.unread
  }, 0)
  const shownEntries = entries.filter(entry => !entry.menuHidden)
  const label =
    elsewhere > 0
      ? i18nT('components.instanceTabBar.switch_crew_unread', { n: elsewhere })
      : extraNew
        ? i18nT('components.instanceTabBar.switch_crew_new_team_crew')
        : i18nT('components.instanceTabBar.switch_crew')
  // The caret and the chips sit in the desktop window's drag band, where a
  // native `title` never paints, so their hint is drawn in the page. It gives
  // way while the menu is open, which opens right under it.
  const tip = useLabelTip(label)
  return (
    <DropdownMenu open={open} onOpenChange={onOpenChange}>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          {...tip.handlers}
          aria-label={label}
          className="relative flex items-center justify-center h-6 w-6 shrink-0 rounded-md border border-border text-muted transition-colors hover:bg-bg-hover hover:text-text focus-ring"
        >
          <ChevronDown className="lucide-inline shrink-0" />
          {open ? null : tip.bubble}
          {elsewhere > 0 ? (
            // Absolutely positioned so appearing cannot change the trigger's
            // width: the chip row is sized from the space this button leaves, so a
            // badge taking layout space would feed its own measurement.
            <span
              aria-hidden
              className="absolute -top-1 -right-1 min-w-[14px] h-[14px] px-[3px] rounded-full bg-accent text-accent-fg text-[10px] font-semibold leading-[14px] text-center pointer-events-none"
            >
              {badgeText(elsewhere)}
            </span>
          ) : extraNew ? (
            // The unread badge, when up, already draws the eye to this menu.
            <span
              aria-hidden
              data-testid="crew-switcher-new-dot"
              className="absolute -top-0.5 -right-0.5 w-2 h-2 rounded-full bg-accent pointer-events-none"
            />
          ) : null}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="start"
        aria-label={i18nT('components.instanceTabBar.instances')}
        // With a labeled Local row, never wider than the viewport: on a phone-width
        // view a long label would otherwise push the menu to its 340px cap and clip
        // the pins off the edge.
        className={shownEntries.some(e => e.labeled)
          ? 'min-w-[min(240px,calc(100vw-16px))] max-w-[min(340px,calc(100vw-16px))]'
          : 'min-w-[240px] max-w-[340px]'}
      >
        <DropdownMenuRadioGroup value={activeId ?? LOCAL_VALUE}>
          {shownEntries.map((entry, i) => (
            <Fragment key={entry.id ?? LOCAL_VALUE}>
              {/* Local is the user's own machine, not a crew: a rule separates it
                  from the remote list so the two never read as one flat set. */}
              {i === 1 ? <DropdownMenuSeparator /> : null}
              {/* Group names only when another group follows; a menu of Local
                  and SSH Crews alone stays exactly as it was. The crews here
                  open the one "Remote Crews" list the extra group continues. */}
              {extraGroups && i < 2 ? (
                <DropdownMenuLabel>
                  {i18nT(i === 0 ? 'components.instanceTabBar.group_this_computer' : 'components.relayCrews.group_team_crews')}
                </DropdownMenuLabel>
              ) : null}
              <SwitcherRow
                entry={entry}
                onSelect={() => onSelect(entry.id)}
                pinned={pinned.has(entry.id ?? LOCAL_VALUE)}
                noRoom={clippedPinned.has(entry.id ?? LOCAL_VALUE)}
                compact={compact}
                onTogglePin={() => onTogglePin(entry.id ?? LOCAL_VALUE)}
              />
            </Fragment>
          ))}
        </DropdownMenuRadioGroup>
        {extraGroups ? extraGroups(() => onOpenChange(false), shownEntries.length > 1) : null}
        {onAction === null ? null : <CrewMenuActions onAction={onAction} />}
        {/* A row-order preference, not a destination: it sits below the crew list
            behind a separator so it never reads as one more crew to switch to.
            `onSelect`'s preventDefault keeps the menu open — the user sees the
            checkmark flip and can keep adjusting pins in the same session, the
            same discipline the per-crew pin toggle uses. In an embedded pane the
            toggle relays up to the parent (mc-set-stable-order), so it is shown
            there too. */}
        {showStableOrderToggle ? (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              role="menuitemcheckbox"
              aria-checked={stableOrder}
              data-testid="crew-stable-order-toggle"
              className="gap-2 text-[13px]"
              title={i18nT('components.instanceTabBar.keep_tab_order_fixed')}
              aria-label={i18nT('components.instanceTabBar.keep_tab_order_fixed')}
              onSelect={(e: Event) => {
                e.preventDefault()
                onToggleStableOrder()
              }}
            >
              <Check
                className={`lucide-inline shrink-0 ${stableOrder ? 'text-accent' : 'opacity-0'}`}
                aria-hidden
              />
              <span className="flex-1 min-w-0">
                {i18nT('components.instanceTabBar.keep_tab_order_fixed')}
              </span>
            </DropdownMenuItem>
          </>
        ) : null}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

/**
 * One crew as an always-visible chip, used by the expanded switcher. Same
 * icon/state/unread vocabulary as a menu row, but a plain button: the expanded
 * row is not a menu, so it carries no `menuitemradio` semantics — `aria-current`
 * names the pane on screen instead. State reaches non-sighted and colourblind
 * users the same way the menu rows carry it: `aria-label` folds the tunnel
 * state into the accessible name, and a non-ok state shows its word (not colour
 * alone), so the errored crew is findable without hovering every chip.
 */
function SwitcherChip({
  entry,
  active,
  onSelect,
  className = '',
  shrinkable = false,
  buttonRef,
  menuOpen,
  compact = false,
  badge = '',
}: {
  entry: SwitcherEntry
  active: boolean
  onSelect: () => void
  /** The Bots page phone bar's form: icon-only. A remote crew shows its icon in
   *  the badge's disc; one with no icon shows `badge` (see `crewStateMark.tsx`).
   *  The name stays in `aria-label` and the hint. */
  compact?: boolean
  /** The crew's initials from `crewBadgeLetters`, used only when it has no icon;
   *  `''` keeps the bare state mark. */
  badge?: string
  /** Extra classes for the caller's own layout hooks (see `tb-crew-active-chip`). */
  className?: string
  buttonRef?: React.Ref<HTMLButtonElement>
  /** Set only on a chip that opens the switcher menu: whether that menu is open. */
  menuOpen?: boolean
  /**
   * Let the chip give up NAME width when its row is short of room, instead of
   * holding its full width and letting the row cut whichever chip lands on the
   * boundary. Only the pinned row passes this: the crew ON SCREEN keeps its full
   * name, because it is the one label that says where you are.
   *
   * The shortage lands on the name because that is the only part of a chip with
   * slack — the state dot, the unread badge and the padding are all `shrink-0`,
   * and the name carries `truncate`, so it ellipsises rather than wrapping.
   *
   * The floor is on the CHIP, not on the name, and that placement is forced: a
   * flex item's `min-width:auto` resolves to its content-based minimum, which for
   * nowrap text is the FULL name — so leaving it `auto` means the chip never
   * shrinks, while `min-w-0` lets the row squeeze it past its own content and the
   * name paints outside its border. An explicit floor is the only third option.
   *
   * The floor's non-name half is read off this chip's own classes: `px-2` (16) +
   * `border` (2) + the 1em glyph at the chip's 12px text (12) + one `gap-1.5` (6)
   * = 36px, plus, when an unread badge is present, a second gap (6) + `ml-0.5` (2)
   * + the badge's `min-w-[16px]` (16) = 60px. Keep them in sync with the classes below;
   * `capture-crew-chip-shrink.mjs` asserts the declared floor against the measured
   * one, so a drift cannot pass silently. A chip carrying a state WORD is never
   * shrinkable (see `CrewChipRow`), because that word's width is not fixed and
   * would break the arithmetic.
   */
  shrinkable?: boolean
}) {
  const isLocal = entry.id === null
  const hasBadge = entry.unread > 0
  // On the button itself, not a wrapper: the pinned row measures and styles its
  // chips as its direct children.
  const tip = useLabelTip(entry.title)
  return (
    <button
      ref={buttonRef}
      type="button"
      onClick={onSelect}
      aria-haspopup={menuOpen === undefined ? undefined : 'menu'}
      aria-expanded={menuOpen}
      aria-current={active ? 'true' : undefined}
      aria-label={entry.title}
      {...tip.handlers}
      className={
        className +
        ' ' +
        'flex items-center gap-1.5 h-6 px-2 rounded-md text-[12px] whitespace-nowrap transition-colors border focus-ring ' +
        // The phone header's hook for the one chip whose name is the user's own
        // label (`dashboard.instance_label`), see shell-chrome.css. An unlabeled
        // Local chip does not carry it, so it is drawn as it always was.
        (isLocal && entry.labeled ? 'tb-chip-labeled ' : '') +
        // Both spellings are literal so Tailwind's content scan sees them.
        (shrinkable
          ? (hasBadge ? 'min-w-[calc(5ch+60px)] ' : 'min-w-[calc(5ch+36px)] ')
          : 'shrink-0 ') +
        (active
          ? 'bg-accent-subtle text-accent font-bold border-transparent'
          : 'border-border text-text hover:bg-bg-hover')
      }
    >
      {menuOpen ? null : tip.bubble}
      {isLocal ? (
        <Home className="lucide-inline shrink-0" />
      ) : entry.connecting ? (
        <Loader2 className="lucide-inline shrink-0 animate-spin" />
      ) : compact && entry.icon ? (
        // The icon-only form draws no state word, so the crew's icon goes in the
        // badge's disc and keeps its outline styles, which name the state.
        <CrewLetterBadge state={entry.state}>
          <CrewIconInBadge icon={entry.icon} />
        </CrewLetterBadge>
      ) : compact && badge ? (
        // A chip with no icon of its own (a Relay Crew tab) keeps its initials.
        <CrewLetterBadge letters={badge} state={entry.state} />
      ) : (
        <CrewGlyph icon={entry.icon} state={entry.state} connecting={entry.connecting} />
      )}
      {/* `tb-drop-crew-name` is the topbar identity group's collapse hook: inside
          `.tb-left` a container rung hides the name so the chip goes icon-only
          rather than pushing the trailing dropdown out of the clip box on a phone.
          The name stays in `aria-label` and the hint, so the chip keeps its
          accessible name either way.

          On a shrinkable chip the row squeezes the CHIP down to its declared floor
          and this span absorbs the difference: `truncate`'s `overflow:hidden` gives
          a flex item an automatic minimum size of zero, so the name is the part
          that gives way, ellipsised rather than clipped. The 5ch floor lives on the
          chip, not here, so there is one source of truth for it.

          A CHAINED crew's chip carries two boxes rather than one string. One box
          ellipsises from the right, which would eat this crew's own name and leave
          a chip reading as its parent's duplicate; giving the parent segment the
          `min-w-0` and the crew's name `shrink-0` spends the squeeze on the half
          that is context and keeps the half that identifies the tab.

          The crew's name is capped too, at the box minus the separator and its two
          gaps, so a name longer than the whole box ellipsises inside it. Uncapped,
          a `shrink-0` name overflows the 140px box and paints under the unread
          badge and past the chip's border; its full text is in the hint.

          The Bots page phone bar's form (`compact`) draws no name at all: that bar
          shares one row with the page's controls and the Bot's identity stack, and
          the badge stands in for the name. */}
      {compact ? null : entry.pathParent ? (
        <span className="tb-drop-crew-name flex items-center gap-1 max-w-[140px] min-w-0">
          <span className="truncate min-w-0">{entry.pathParent}</span>
          {/* Inline, not a catalog key: a letterless value is not prose, and the
              catalog's own integrity test rejects one (see `englishIdentity.test.ts`
              -- "such glyphs belong inline in the JSX"). Decorative, like the
              switcher's tree connector: the accessible name is `entry.title`, which
              carries the path in words. */}
          <span aria-hidden className="shrink-0 text-muted">
            {'\u203a'}
          </span>
          <span className="shrink-0 truncate max-w-[calc(100%-1em-8px)]">{entry.name}</span>
        </span>
      ) : (
        <span className="tb-drop-crew-name truncate max-w-[140px]">
          {entry.pathName || entry.name}
        </span>
      )}
      {entry.unread > 0 ? (
        <UnreadBadge
          count={entry.unread}
          label={i18nT('components.instanceTabBar.n_unread', { n: entry.unread })}
        />
      ) : null}
      {/* Only non-ok state gets a visible word, so a connected chip stays compact
          while an errored/connecting one is spottable without colour or hover.
          The phone form has no room for a word: its badge is filled only while
          the tunnel is live, and the menu row names the state in words. */}
      {!compact && entry.state && entry.state !== 'connected' ? (
        <span className={`shrink-0 text-[11px] ${stateTextCls(entry.state)}`}>
          {stateLabel(entry.state)}
        </span>
      ) : null}
    </button>
  )
}

/** Set equality by membership, so a re-measure that changed nothing is a no-op. */
function sameIds(a: Set<string>, b: Set<string>): boolean {
  if (a.size !== b.size) return false
  for (const id of a) if (!b.has(id)) return false
  return true
}

/**
 * Which chips the row cut off, given each chip's offset and the row's visible
 * width.
 *
 * Pure so it can be tested: jsdom performs no layout, so every offset there is 0
 * and a rendered-component test could never distinguish a fitted row from a
 * clipped one.
 *
 * A chip counts as cut off as soon as its trailing edge passes the visible width,
 * so the partially-visible one at the boundary is included — it is exactly the
 * chip a user cannot read, and the one the dropdown therefore has to account for.
 * The 1px tolerance absorbs sub-pixel layout.
 */
export function clippedChipIds(
  chips: readonly { id: string; left: number; width: number }[],
  visibleWidth: number,
): Set<string> {
  const clipped = new Set<string>()
  for (const chip of chips) {
    if (chip.left + chip.width > visibleWidth + 1) clipped.add(chip.id)
  }
  return clipped
}

/**
 * Which pinned chips the row had to cut off, by id.
 *
 * Measuring is what makes that state SAYABLE in the dropdown — without it, a
 * pinned crew with no visible chip reads as a pin that silently failed.
 *
 * `offsetLeft` is sound here only because the row carries `position: relative`,
 * which makes it the chips' offsetParent and puts both in the same coordinate
 * space as its `clientWidth`. Without that, offsetLeft is measured from some
 * arbitrary positioned ancestor and the comparison silently counts VISIBLE chips
 * as clipped.
 *
 * Reporting this upward cannot feed back into the layout, which is why it is
 * safe: the result is consumed only by the dropdown's rows, which are portalled
 * and contribute nothing to the header's width.
 */
function useClippedChipIds(
  rowRef: React.RefObject<HTMLDivElement | null>,
  ids: readonly string[],
): Set<string> {
  const [clipped, setClipped] = useState<Set<string>>(() => new Set())
  // Identity-stable dep: a fresh array on every render would re-arm the observer.
  const idsKey = ids.join('\u0000')
  useEffect(() => {
    const el = rowRef.current
    if (!el) return
    const idList = idsKey === '' ? [] : idsKey.split('\u0000')
    const measure = () => {
      const kids = Array.from(el.children) as HTMLElement[]
      const next = clippedChipIds(
        kids.flatMap((kid, i) =>
          idList[i] === undefined
            ? []
            : [{ id: idList[i], left: kid.offsetLeft, width: kid.offsetWidth }],
        ),
        el.clientWidth,
      )
      setClipped(prev => (sameIds(prev, next) ? prev : next))
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [rowRef, idsKey])
  return clipped
}

/**
 * The pinned crews, as always-visible chips between the active crew and the
 * dropdown.
 *
 * One nowrap line that ADAPTS TO ITS OWN TRACK rather than spending the shortage
 * on one chip. The chips are `shrinkable`, so a row short of room takes the
 * shortage out of every chip's name (each carries `truncate`) instead of holding
 * them at full width and letting whichever chip lands on the boundary be sliced
 * through its unread badge. Nothing outside this group moves: the topbar's grid
 * hands the identity group a width derived from the WINDOW (both side tracks are
 * `minmax(0,1fr)` and the group's `container-type:inline-size` keeps its content
 * out of that calculation), so widening the group would have to be paid for by
 * the centred search — which stays put.
 *
 * Wrapping into a hidden second row is the other way to keep chips whole, and it
 * is rejected: the row would hold its full ALLOCATED width with the wrapped
 * chips' space empty, pushing the trailing dropdown away from the last visible
 * chip by a gap that changes with the viewport.
 *
 * A chip's floor is its icon-only form — the state dot, unread badge and padding
 * are all `shrink-0` — so a cut is still reachable once even those do not fit.
 * That cut is marked on the EDGE, never over the chips: an alpha fade across the
 * last pixels reads as a rendering fault rather than as an affordance, because
 * the unread badge is a chip's trailing element and is therefore the first thing
 * any cut reaches — a fade there dissolves the one glyph the chip exists to show.
 * `data-cut` drives a 1px rule at the boundary (index.css), and the count itself
 * survives twice over: the cut crew's unread is already rolled into the dropdown
 * trigger's aggregate badge, and its dropdown pin announces the cut in its own
 * accessible name (`pinned_no_room`).
 *
 * The row needs no width cap of its own: it sits in the topbar's left grid track
 * (`minmax(0,1fr)`) inside `.tb-left`, which carries `min-width:0` and
 * `overflow:hidden`, so the track already prevents it from reaching the centered
 * search column. On desktop the group's collapse ladder measures its contents'
 * width, so there the row contributes no width of its own (`width:0`) and grows
 * into the group's spare room up to its natural width (index.css,
 * `.topbar.tb-measured`): the pinned crews still give way before anything else
 * in the group collapses. The phone Bots page is the exception: its centred
 * identity stack has a floor no track knows of, so the page publishes a budget
 * and the row keeps only the whole chips that fit it (`crewChipRowFit.ts`).
 */
function CrewChipRow({
  chips,
  activeId,
  onSelect,
  onClippedChange,
  compact,
  badges,
}: {
  chips: SwitcherEntry[]
  activeId: string | null
  onSelect: (id: string | null) => void
  onClippedChange: (clipped: Set<string>) => void
  compact: boolean
  badges: Map<string, string>
}) {
  const rowRef = useRef<HTMLDivElement>(null)
  const ids = useMemo(() => chips.map(c => c.id ?? LOCAL_VALUE), [chips])
  const clipped = useClippedChipIds(rowRef, ids)
  // On the phone Bots page the row stops short of the Bot's identity stack.
  const fitWidth = useCrewChipRowFit(rowRef, ids.join('\u0000'), compact)
  useEffect(() => {
    onClippedChange(clipped)
  }, [clipped, onClippedChange])
  return (
    <div
      ref={rowRef}
      data-testid="crew-chip-row"
      // Reflects the measurement, so the boundary rule paints only when a chip is
      // really cut. Safe to feed back: the rule is an absolutely-positioned
      // pseudo-element, so it takes no layout and cannot change what got clipped.
      data-cut={clipped.size > 0 ? 'true' : 'false'}
      // `relative` is load-bearing, not cosmetic: it makes this element the chips'
      // offsetParent so useClippedChipIds can compare their offsetLeft against
      // this row's own clientWidth.
      className="crew-chip-row relative flex flex-nowrap items-center gap-1 min-w-0 overflow-hidden"
      style={fitWidth === undefined ? undefined : { maxWidth: fitWidth }}
    >
      {chips.map(entry => (
        <SwitcherChip
          key={entry.id ?? LOCAL_VALUE}
          entry={entry}
          active={(entry.id ?? null) === activeId}
          onSelect={() => onSelect(entry.id)}
          compact={compact}
          badge={badges.get(entry.id ?? LOCAL_VALUE)}
          // A chip showing a state WORD ("error", "connecting") is not shrinkable:
          // that word is text of unknown width, so the chip's declared floor —
          // which is arithmetic over fixed parts — would not hold for it, and it is
          // the chip a user most needs to read whole anyway. A phone chip has no
          // name to give up, so it is not shrinkable either.
          shrinkable={!compact && (!entry.state || entry.state === 'connected')}
        />
      ))}
    </div>
  )
}

/**
 * The switcher surface both bars mount: the crew on screen, then a chip for each
 * crew the user pinned, then the dropdown holding everything else.
 *
 * The dropdown TRAILS the chips so it stays adjacent to the last one and reads as
 * "and the rest" — see `CrewChipRow` for why that placement forces a clipped row
 * rather than a wrapped one.
 */
function Switcher({
  entries,
  activeId,
  onSelect,
  pinned: pinnedProp,
  onTogglePin: onTogglePinProp,
  stableOrder: stableOrderProp,
  onToggleStableOrder: onToggleStableOrderProp,
  embedded = false,
  extraGroups,
  extraNew = false,
  onAction,
  onMenuOpen,
  compact = false,
}: {
  /** Icon-only chips, for the Bots page phone bar (see `SwitcherChip`). */
  compact?: boolean
  entries: SwitcherEntry[]
  activeId: string | null
  onSelect: (id: string | null) => void
  /** Passed to the menu: the relay for a pane, `null` to leave the actions out. */
  onAction?: CrewAction | null
  /** The Remote Crews group: the top bar's own, or in an SSH Crew's pane the rows its window relays. */
  extraGroups?: SwitcherExtraGroups
  /** Top-level bar only: an extra group holds something not seen yet. */
  extraNew?: boolean
  /** Called each time the menu opens. */
  onMenuOpen?: () => void
  /** When provided (embedded pane), the pin set is driven by the parent's relayed
   *  model instead of this realm's localStorage — a remote pane lives in a
   *  separate cross-origin iframe whose store the parent cannot reach, so without
   *  this override it would ignore the pins entirely. */
  pinned?: Set<string>
  /** Paired override: the embedded pane relays a toggle up to the parent (which
   *  owns the one shared preference) instead of writing its own store. */
  onTogglePin?: (id: string) => void
  /** Override for the stable-order preference. Defaults to this realm's own
   *  localStorage-backed store; callers that own the preference elsewhere pass
   *  it explicitly. An embedded pane passes the value the host relayed, or
   *  `null` when the host sent no opinion at all (an older parent predating the
   *  relay, which has no `mc-set-stable-order` handler). `null` orders by the
   *  pre-relay default and suppresses the toggle -- see `showStableOrderToggle`
   *  below -- rather than exposing a control that could never take effect. */
  stableOrder?: boolean | null
  /** Paired toggler for `stableOrder`. */
  onToggleStableOrder?: () => void
  /** True inside a remote pane's embedded switcher. The stable-order preference
   *  is parent-owned and relayed through `mc-host-model` (`stableOrder`), and an
   *  embedded toggle posts `mc-set-stable-order` back up, so the pane applies and
   *  offers the same preference as the local bar. The flag only feeds the older-
   *  host safety net in the resolution above; it no longer hides the toggle. */
  embedded?: boolean
}) {
  const [storePinned, storeTogglePin] = useCrewPins()
  // Local is always a tab (#41685): it is where every crew is reached from.
  const pinnedRaw = pinnedProp ?? storePinned
  const pinned = useMemo(() => new Set([LOCAL_VALUE, ...pinnedRaw]), [pinnedRaw])
  const togglePin = onTogglePinProp ?? storeTogglePin
  const [storeStableOrder, storeToggleStableOrder] = useCrewSwitcherStableOrder()
  // The stable-order preference is parent-owned. An embedded pane receives it as
  // a prop relayed through `mc-host-model` (and toggles it back up via
  // `mc-set-stable-order`), so it no longer reads its own cross-origin store; a
  // top-level bar falls back to this realm's localStorage-backed store.
  //
  // `null` from an embedded pane means the host predates the relay, so it has no
  // handler for the toggle's message. Offering the control there would let the
  // user click a checkbox that can never change state, so the pane both orders
  // by the pre-relay default and hides the toggle in that one case.
  const relayUnsupported = embedded && (stableOrderProp ?? null) === null
  const stableOrder = (stableOrderProp ?? (embedded ? false : storeStableOrder)) === true
  const toggleStableOrder = onToggleStableOrderProp ?? storeToggleStableOrder
  const [clippedPinned, setClippedPinned] = useState<Set<string>>(() => new Set())
  // Only the caret opens the menu; the crew tabs switch (#41685).
  const [menuOpen, setMenuOpen] = useState(false)
  const active = entries.find(e => (e.id ?? null) === activeId) ?? entries[0]
  // Two orderings for the always-visible chips:
  //  • Default: the crew on screen LEADS the row and is never also a pinned chip
  //    — two copies of one name would spend the track's width saying the same
  //    thing twice. Reads well for an occasional switcher, but reshuffles the row
  //    on every switch.
  //  • Stable order (opt-in): pinned crews hold their configured order and the
  //    active one is only highlighted in place, so a frequent switcher's row
  //    never moves under them. The active crew is still pulled out to lead when
  //    it is NOT itself a pinned chip, so it stays reachable without opening the
  //    dropdown — for a user who pins every crew that branch never fires and the
  //    row is fully fixed.
  const chips = useMemo(
    () =>
      stableOrder
        ? entries.filter(e => pinned.has(e.id ?? LOCAL_VALUE))
        : entries.filter(e => pinned.has(e.id ?? LOCAL_VALUE) && (e.id ?? null) !== activeId),
    [entries, pinned, activeId, stableOrder],
  )
  const activeIsChip = chips.some(e => (e.id ?? null) === activeId)
  // On the Bots page phone bar the fit can cut the crew on screen out of a
  // stable-order row. It then leads, as in the default order, so the bar always
  // says where you are, and its menu row is not marked as cut.
  const activeKey = activeId ?? LOCAL_VALUE
  const activeCut = compact && stableOrder && activeIsChip && clippedPinned.has(activeKey)
  const showLeadingActive = !stableOrder || !activeIsChip || activeCut
  const menuClipped = useMemo(
    () => (activeCut ? new Set([...clippedPinned].filter(id => id !== activeKey)) : clippedPinned),
    [activeCut, clippedPinned, activeKey],
  )
  // Every remote crew the switcher lists, so a badge holds still when another connects.
  const badges = useMemo(() => {
    const remote = entries.filter(e => e.id !== null)
    const letters = crewBadgeLetters(remote.map(e => e.name))
    return new Map(remote.map((e, i) => [e.id as string, letters[i]]))
  }, [entries])
  return (
    // `tb-crew-grow` is a top-bar layout hook, on every wrapper between the
    // identity group and the pinned row: the desktop top bar (index.css,
    // `.topbar.tb-measured`) grows them so the row can take the group's spare room.
    <div className="tb-crew-grow flex items-center gap-1 min-w-0">
      {showLeadingActive && active ? (
        <SwitcherChip
          entry={active}
          active
          onSelect={() => {}}
          className="tb-crew-active-chip"
          compact={compact}
          badge={badges.get(active.id ?? LOCAL_VALUE)}
        />
      ) : null}
      {chips.length > 0 ? (
        <CrewChipRow
          chips={chips}
          activeId={activeId}
          onSelect={onSelect}
          onClippedChange={setClippedPinned}
          compact={compact}
          badges={badges}
        />
      ) : null}
      <SwitcherMenu
        entries={entries}
        activeId={activeId}
        onSelect={onSelect}
        pinned={pinned}
        onTogglePin={togglePin}
        clippedPinned={menuClipped}
        stableOrder={stableOrder}
        onToggleStableOrder={toggleStableOrder}
        showStableOrderToggle={!relayUnsupported}
        extraGroups={extraGroups}
        extraNew={extraNew}
        onAction={onAction}
        compact={compact}
        open={menuOpen}
        onOpenChange={open => {
          setMenuOpen(open)
          if (open) onMenuOpen?.()
        }}
      />
    </div>
  )
}

/**
 * Embedded (remote pane) switcher: renders the SAME dropdown as the local tab,
 * driven by the model the parent relays into `instances.host`, and posts switch
 * requests back up so the parent flips `activeId`. This is what collapses the
 * remote pane's two stacked bars into one consolidated header.
 */
function EmbeddedInstanceTabBar({ variant }: { variant: 'strip' | 'inline' }) {
  const host = useAppSelector(s => s.instances.host)
  const onSelect = useCallback((id: string | null) => {
    postToHost({ type: 'mc-switch-instance', v: 1, id })
  }, [])
  // The pins live on the parent (one shared set across every pane); this pane
  // cannot write the parent's store from its own iframe realm, so it relays the
  // toggle up and lets the parent re-broadcast the model back down.
  const onTogglePin = useCallback((id: string) => {
    postToHost({ type: 'mc-set-crew-pin', v: 1, id })
  }, [])
  // The stable-order preference also lives on the parent (one shared value across
  // every pane). This pane cannot write the parent's store from its own iframe
  // realm, so it relays the flipped value up and lets the parent re-broadcast the
  // model back down. `null` = this host predates the relay, which the Switcher
  // reads as "order by the default and do not offer the toggle at all".
  const hostStableOrder = host?.stableOrder ?? null
  const onToggleStableOrder = useCallback(() => {
    postToHost({ type: 'mc-set-stable-order', v: 1, on: !hostStableOrder })
  }, [hostStableOrder])
  const entries = useMemo<SwitcherEntry[]>(() => {
    if (!host) return []
    return [
      // The HOST's label, relayed: this pane's own branding names the crew it
      // runs on, not the computer its Local entry switches back to.
      localSwitcherEntry(host.localLabel ?? ''),
      ...host.tabs.map(t => ({
        id: t.id,
        name: t.name,
        detail: t.sshHost,
        // Same reading as the row's visible word, for the same reason as the host-side
        // title below: the relayed tab already carries `reachable` and `brokenAt`, so a
        // title from the raw state would tell a screen reader "connected" about a row
        // that reads "unreachable" on screen. An older host relays no machine for an
        // SSM crew, and an empty "()" names nothing.
        title: `${t.name}${t.sshHost ? ` (${t.sshHost})` : ''} — ${rowStateLabel({ state: t.state, reachable: t.reachable, brokenAt: t.brokenAt })}`,
        state: t.state,
        connecting: t.state === 'connecting',
        icon: t.icon,
        unread: t.unread,
        // The host already ordered its tabs as a tree and worked out each one's
        // depth and reachability, so the pane renders the same shape rather than
        // re-deriving it from a registry it cannot see. Absent on an older host,
        // which then renders exactly the flat list it always did.
        depth: t.depth,
        reachable: t.reachable,
        brokenAt: t.brokenAt,
        pathName: t.pathName,
        // An older host relays only the joined string, so fall back to it: the
        // chip then squeezes as one box, which is what it did before.
        pathParent: t.pathParent,
        source: t.transport ? crewTransportLabel({ connection_method: t.transport }) : undefined,
      })),
    ]
  }, [host])
  // The relayed model carries a plain array (postMessage cannot carry a Set).
  const pinnedFromHost = useMemo(() => new Set(host?.pinnedCrews ?? []), [host?.pinnedCrews])
  if (!host || host.tabs.length === 0) return null
  return (
    <div
      className={barCls(variant)}
      role="group"
      aria-label={i18nT('components.instanceTabBar.instances')}
    >
      <Switcher
        entries={entries}
        activeId={host.activeId}
        onSelect={onSelect}
        pinned={pinnedFromHost}
        onTogglePin={onTogglePin}
        stableOrder={hostStableOrder}
        onToggleStableOrder={onToggleStableOrder}
        embedded
        extraGroups={embeddedTeamCrewsGroups(host.relayCrews, host.relayCrewsFailed)}
        onAction={host.crewActions ? (add => postToHost({ type: 'mc-open-remote-crews', v: 1, add })) : null}
        // The Remote Crews rows are the host's: it re-reads them, as its own switcher's open does.
        onMenuOpen={() => postToHost({ type: 'mc-relay-crews-watched', v: 1 })}
      />
    </div>
  )
}

export default function InstanceTabBar({
  variant = 'strip',
  style,
  extraGroups,
  extraNew = false,
  extraNotice,
  listedRelayCrews,
  pinnableRelayCrews,
  onOpenRelayCrew,
  onMenuOpen,
  compact = false,
}: {
  variant?: 'strip' | 'inline'
  /** Icon-only chips. Only the Bots page phone bar sets it: that bar shares its
   *  one row with the Bot's identity stack. Every other surface keeps the name. */
  compact?: boolean
  style?: CSSProperties
  /** Set only while those groups have something to show, which also keeps the bar up. */
  extraGroups?: SwitcherExtraGroups
  /** Those groups hold something the person has not seen yet: the caret shows a dot. */
  extraNew?: boolean
  /** A notice about those groups, shown where the bar shows its own list failure,
   *  so the top bar sizes it the same way. */
  extraNotice?: ReactNode
  /** Relay Crews those groups show a row for: an open one gets no second row here; any other keeps its row. */
  listedRelayCrews?: ReadonlySet<string>
  /** Relay Crews that can be pinned to the header. A pinned one whose tab is not
   *  open still gets its chip, and choosing that chip opens it (`onOpenRelayCrew`). */
  pinnableRelayCrews?: ReadonlyArray<{ endpointId: string; name: string }>
  /** Opens a relay Crew whose tab is not open, as choosing its row does. */
  onOpenRelayCrew?: (endpointId: string) => void
  /** Called each time the menu opens: the person is looking at the list. */
  onMenuOpen?: () => void
} = {}) {
  const { localName } = useBranding()
  const activeId = useAppSelector(s => s.instances.activeId)
  const warm = useAppSelector(s => s.instances.warm)
  const unread = useAppSelector(s => s.instances.unread)

  // Embedded instance panes are single-level: never run the instances poll or
  // render the local switcher. Instead they render the parent-relayed switcher
  // (EmbeddedInstanceTabBar) so the remote pane shows one consolidated header.
  const embedded = isEmbeddedPane()
  // Shared with InstancesViewport / InstancesPanel via the React Query cache.
  const instancesQuery = useQuery({ queryKey: ['instances'], queryFn: () => api.listInstances(), enabled: !embedded })
  const listOutage = useOutageFailure(instancesQuery.isError, instancesQuery.errorUpdatedAt, instancesQuery.refetch)
  // `instances_disabled` means "feature off" and `owner_only` that the list is not this
  // caller's (a Shared Crew teammate); any other 403 (Slack-origin) shows as a failure.
  const disabled = isInstancesDisabledError(instancesQuery.error)
  const refused = isPermissionRefusal(instancesQuery.error)
  // Memoize so the `[] ` fallback doesn't produce a fresh array identity on every
  // render, which would otherwise churn the `onSelectInstance` useCallback deps.
  const instances = useMemo(() => instancesQuery.data?.instances ?? [], [instancesQuery.data?.instances])
  // An entry exists for every crew the user *intends* to be connected — i.e.
  // `was_connected` (sticky intent, cleared only on an explicit disconnect) or
  // one that is currently warm/live. Live `status.state` only drives the
  // per-entry visual state, NOT whether the entry exists, so a crew survives a
  // gateway restart or a failed auto-reconnect (rendered with an error dot)
  // instead of vanishing and forcing the user back to Settings → Remote Crew.
  // A crew the owner turned Off there (or one reached through it) has no entry.
  const tabInstances = useMemo(() => visibleInstanceTabs(instances, warm), [instances, warm])
  // Every crew with a dashboard gets its icon the first time it is listed. Before
  // paint, so a new crew's chip never flashes the bare dot first. Only from a list
  // that loaded: an empty fallback must not count as "these are all the crews".
  const crewIcons = useCrewIcons()
  useLayoutEffect(() => {
    if (embedded || !instancesQuery.data) return
    ensureCrewIcons(instancesQuery.data.instances.filter(hasDashboardPane).map(i => i.id))
  }, [embedded, instancesQuery.data])

  // Select-and-maybe-reconnect semantics live in the shared useSelectInstance
  // hook — the SAME unit the ⌘/Ctrl+digit chord uses (useInstanceShortcuts) —
  // so the click path and the keyboard path cannot drift apart.
  const { selectInstance, connectMutation } = useSelectInstance(instances)

  const onSelect = useCallback((id: string | null) => selectInstance(id), [selectInstance])
  // Relay Crew tabs follow the SSH tabs, as `relay:<endpointId>`; on one, no instance is active.
  const relayActive = useAppSelector(s => s.instances.relayActive ?? null)
  const { tabs: relayTabs, select: selectRelay, close: closeRelay } = useRelayTabs()
  const onPick = useCallback((id: string | null) => {
    if (id?.startsWith(RELAY_PREFIX)) {
      const endpointId = id.slice(RELAY_PREFIX.length)
      // A pinned Crew's chip stays when its tab closes; choosing it then opens the Crew.
      if (relayTabs.some(t => t.id === endpointId)) selectRelay(endpointId)
      else onOpenRelayCrew?.(endpointId)
    } else onSelect(id)
  }, [relayTabs, selectRelay, onOpenRelayCrew, onSelect])
  // Relay Crew entries, pinned ones first in pin order whether or not their tab is
  // open, so opening or closing a tab never moves a chip (stable order). A pinned
  // Crew with no open tab has no row of its own in the menu: the Remote Crews
  // group already lists it. Open tabs nobody pinned follow, in tab order.
  const [crewPins] = useCrewPins()
  const relayEntries = useMemo<SwitcherEntry[]>(() => {
    const tabEntry = (t: { id: string; name: string }): SwitcherEntry => ({
      id: relayCrewPinId(t.id), name: t.name, detail: '', title: t.name, unread: 0, close: () => closeRelay(t.id), menuHidden: listedRelayCrews?.has(t.id) ?? false,
    })
    const out: SwitcherEntry[] = []
    const placed = new Set<string>()
    for (const pinId of crewPins) {
      if (!pinId.startsWith(RELAY_PREFIX)) continue
      const endpointId = pinId.slice(RELAY_PREFIX.length)
      const tab = relayTabs.find(t => t.id === endpointId)
      const listed = (pinnableRelayCrews ?? []).find(c => c.endpointId === endpointId)
      if (tab) out.push(tabEntry(tab))
      else if (listed) out.push({ id: pinId, name: listed.name, detail: '', title: listed.name, unread: 0, menuHidden: true })
      else continue
      placed.add(endpointId)
    }
    for (const t of relayTabs) if (!placed.has(t.id)) out.push(tabEntry(t))
    return out
  }, [crewPins, relayTabs, pinnableRelayCrews, closeRelay, listedRelayCrews])

  const entries = useMemo<SwitcherEntry[]>(
    () => [
      localSwitcherEntry(localName),
      ...chainRows(tabInstances, instances).map(({ inst, depth, parentName, reachable, brokenAt }) => {
        const st = inst.status?.state
        // An SSM crew has no ssh_host: it is reached through its managed-instance
        // target, so that is what names the machine on its row.
        const target = inst.connection_method === 'ssm' ? inst.ssm_target : inst.ssh_host
        // A chained crew's subtitle names the crew it goes through as well as the
        // machine, because the host alone does not say how this dashboard gets
        // there — and that is the one thing a chained row has to explain. Built
        // from the same catalog string as the chip label, so the relationship
        // reads the same on both surfaces and a locale changes it in one place.
        const detail = parentName
          ? i18nT('components.instanceTabBar.chain_via', { via: parentName, name: target })
          : target
        return {
          id: inst.id,
          name: inst.name,
          detail,
          // The SAME reading the row's visible word uses, not the raw state. A chained
          // crew can be `connected` in its own right while an ancestor hop is down, and
          // the row then reads "unreachable" on screen; a title built from the raw state
          // would say "connected" for that same row -- and since `title` is what a
          // screen reader falls back to, the two audiences would be told opposite things.
          title: `${inst.name} (${detail}) — ${rowStateLabel({ state: st, reachable, brokenAt })}`,
          state: st,
          connecting:
            (connectMutation.isPending && connectMutation.variables === inst.id) ||
            st === 'connecting',
          icon: crewIconOf(crewIcons, inst.id),
          unread: unread[inst.id] || 0,
          depth,
          reachable,
          brokenAt,
          pathName: parentName
            ? i18nT('components.instanceTabBar.chain_via', { via: parentName, name: inst.name })
            : '',
          pathParent: parentName,
          source: crewTransportLabel(inst),
        }
      }),
      ...relayEntries,
    ],
    // `tabInstances` is derived per render; depending on it directly is what
    // keeps the menu in step with a status poll.
    [localName, tabInstances, instances, crewIcons, unread, connectMutation.isPending, connectMutation.variables, relayEntries],
  )

  // Embedded panes render the parent-relayed switcher. Hooks above
  // still run unconditionally (rules-of-hooks); the instances poll is disabled
  // when embedded, so this is cheap.
  if (embedded) return <EmbeddedInstanceTabBar variant={variant} />

  // Single-crew experience is unchanged: no bar until a remote crew is
  // connected or remembered — unless the list itself could not be read, in
  // which case the bar exists to say so (an empty bar and a failed read used to
  // look identical).
  // The relay's host-offline answer is the offline cover's to say, not this bar's.
  // So is a lost gateway: the header's own offline status already says it, and
  // the failed read's text is the browser's raw "Failed to fetch".
  const listFailure = !disabled && !refused && !listOutage && instancesQuery.error && !isRelayHostOffline(instancesQuery.error)
    ? (errMessage(instancesQuery.error) || i18nT('components.instanceTabBar.instances_load_failed'))
    : null
  // Team Crews keep the bar up on their own, even with the instances feature off.
  if (!extraGroups && !extraNotice && relayTabs.length === 0 && (disabled || (tabInstances.length === 0 && !listFailure))) {
    // Only once the list loaded: a crew list on its way, or the feature turned off, shows no `+`.
    return disabled || !instancesQuery.isSuccess ? null : <div className={barCls(variant)} style={style}><CrewAddButton /></div>
  }

  // Right-aligned tunnel-status cluster: the ACTIVE remote pane's connection
  // state + countdown to the next token auto-refresh. On the Local tab there is
  // no active tunnel, so the cluster is hidden.
  const activeInst = activeId ? instances.find(i => i.id === activeId) : null
  let tunnelDotCls = ''
  let tunnelLabel = ''
  let tunnelTitle = ''
  if (activeInst) {
    const st = activeInst.status?.state
    if (st === 'connected') {
      tunnelDotCls = 'bg-[var(--ok)]'
      const rem = activeInst.status?.token_ttl_remaining
      const total = tokenTtlTotalSeconds(activeInst.status, activeInst.ttl)
      if (typeof rem === 'number' && total > 0) {
        const untilRefresh = rem - total * (1 - REFRESH_AT_ELAPSED_FRAC)
        tunnelLabel = untilRefresh > 0 ? i18nT('components.instanceTabBar.connected_refresh', { time: fmtDuration(untilRefresh) }) : i18nT('components.instanceTabBar.connected_refreshing')
        tunnelTitle = i18nT('components.instanceTabBar.tunnel_connected_token_valid_auto_refresh', {
          valid: fmtDuration(rem),
          refresh: untilRefresh > 0
            ? `in ${fmtDuration(untilRefresh)}`
            : i18nT('components.instanceTabBar.imminent'),
        })
      } else {
        tunnelLabel = i18nT('components.instanceTabBar.connected')
        tunnelTitle = i18nT('components.instanceTabBar.tunnel_connected')
      }
    } else if (st === 'connecting') {
      tunnelDotCls = 'bg-[var(--warn)]'
      tunnelLabel = i18nT('components.instanceTabBar.connecting')
      tunnelTitle = i18nT('components.instanceTabBar.tunnel_connecting')
    } else {
      tunnelDotCls = 'bg-[var(--danger)]'
      tunnelLabel = st === 'error' ? i18nT('components.instanceTabBar.tunnel_error') : (st || 'disconnected')
      tunnelTitle = activeInst.status?.error || i18nT('components.instanceTabBar.tunnel_state', { state: st || i18nT('components.instanceTabBar.disconnected') })
    }
  }

  return (
    <div
      className={barCls(variant)}
      style={style}
      role="group"
      aria-label={i18nT('components.instanceTabBar.instances')}
    >
      <div className={`tb-crew-grow flex items-center gap-1 min-w-0 ${variant === 'strip' ? 'flex-1' : ''}`}>
        <Switcher entries={entries} activeId={relayActive ? `${RELAY_PREFIX}${relayActive}` : activeId} onSelect={onPick} extraGroups={extraGroups} extraNew={extraNew} onMenuOpen={onMenuOpen} compact={compact} />
        {/* Only a 403 (feature gated) used to be interpreted; every other
            listInstances failure was dropped and the bar simply showed no
            crews. askAgent on: the bar holds no draft. */}
        {/* Clamped on the message, not `truncate` on the root: the notice root is
            a flex container, where text-overflow is inert and nowrap only blocks the break.
            `tb-crew-notice`: the desktop top bar lets it take only the room
            the identity group has spare (index.css, `.topbar.tb-measured`). Its floor
            is its own max-content, and `tb-crew-notice-msg` makes the message the
            only part of it that can shrink, so the warning icon and the unwrapped
            hand-off stay whole while the clamped line can go down to a few
            letters; the tooltip carries the whole message. */}
        {listFailure && (
          <ErrorNotice
            variant="inline"
            className="tb-crew-notice ml-2 min-w-0 max-w-[320px]"
            messageClassName="line-clamp-1 tb-crew-notice-msg"
            message={listFailure}
            messageTooltip={listFailure}
            // This read's own report: a proxy sends one body for every request it
            // gives up on, so a message match names whichever timed out last.
            report={reportForError(instancesQuery.error)}
            askAgent
            testId="instance-tab-bar-list-error"
          />
        )}
        {extraNotice}
      </div>
      {variant === 'strip' && activeInst && (
        <div className="flex items-center gap-1.5 shrink-0 pl-2 pr-1 min-w-0" title={tunnelTitle}>
          <span className={`w-2 h-2 rounded-full ${tunnelDotCls}`} aria-hidden />
          {/* Status indicator only, by design: the backend's tunnel error text
              is rendered as the ErrorNotice in InstancesViewport's error panel,
              which this strip sits on top of whenever the active tunnel is down.
              Repeating it here would show the same failure twice on one screen;
              the tooltip keeps it reachable when the panel is not up. */}
          <span className="text-[11px] text-[var(--muted)] hidden sm:inline">{tunnelLabel}</span>
        </div>
      )}
    </div>
  )
}
