/**
 * Which remote crews the Crew switcher lists, and in what tree: the bar's
 * entries (`visibleInstanceTabs`), a chained crew's place under the crew it is
 * reached through (`chainRows`) and the state a row reads (`rowStateLabel`).
 * Re-exported from `InstanceTabBar`, the path callers import.
 */
import type { InstanceView } from '../api/client'
import type { WarmConn } from '../store/instancesSlice'
import { hasDashboardPane } from '../utils/remoteCrew'
import { stateLabel } from './crewStateMark'
import { i18nT } from '../i18n/t'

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

