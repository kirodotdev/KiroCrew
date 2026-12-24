/**
 * What the runner pool screens share: a runner's facts as a person reads them
 * (the server's `facts_label`), a lease's name and its state as a badge, and a
 * wait in seconds as a short duration.
 */
import { Badge } from '../Badge'
import { fmtBytes, fmtElapsed } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import type { LeaseState, RunnerFacts, RunnerLease } from '../types'

function osName(os: string): string {
  switch (os) {
    case 'macos': return i18nT('kiroCrewServer.home.platform_macos')
    case 'linux': return i18nT('kiroCrewServer.home.platform_linux')
    case 'windows': return i18nT('kiroCrewServer.home.platform_windows')
    default: return os
  }
}

/** `arm64 · macOS 15 · 2 GPU`, the same label the server gives a pool's targets. */
export function factsLabel(facts: RunnerFacts | null | undefined): string {
  if (!facts) return ''
  const parts: string[] = []
  if (facts.arch) parts.push(String(facts.arch))
  if (facts.os) {
    const shown = osName(String(facts.os))
    parts.push(facts.os_version ? `${shown} ${String(facts.os_version)}` : shown)
  }
  if (facts.gpu) parts.push(i18nT('kiroCrewServer.pools.gpu', { n: String(facts.gpu) }))
  return parts.join(' · ')
}

/** A wait or an age in seconds, or an em dash when there is none. Under a second reads `0s`, not `0.0s`. */
export function seconds(value: number | null | undefined): string {
  return value === null || value === undefined ? '—' : fmtElapsed(value * 1000, { wholeSeconds: value < 1 || value >= 10 })
}

/**
 * A size with a space between number and unit (`0 B`, `5.3 MB`): CLDR's narrow
 * bytes glue them in English (`0B`), which an admin reads as one token on a
 * stat tile. A no-break space keeps the unit on the number's line.
 */
export function spacedBytes(bytes: number): string {
  return fmtBytes(bytes).replace(/(\d)(\p{L})/u, '$1\u00A0$2')
}

/** The label a gateway ties a borrowed runner to its chat with (`runner_run.label_for`): two hashes, not a name. */
const BORROW_KEY = /^Borrowed by a chat [0-9a-f]{10}\.[0-9a-f]{8}$/

/** A lease's own name, else what kind of work it is. A chat's lease has no name: its title stays on its owner's computer. */
export function leaseTitle(lease: Pick<RunnerLease, 'label' | 'kind'>): string {
  if (lease.label && !BORROW_KEY.test(lease.label)) return lease.label
  switch (lease.kind) {
    case 'aux': return i18nT('kiroCrewServer.machines.kind_aux')
    default: return i18nT('kiroCrewServer.machines.kind_workspace')
  }
}

const STATE_VARIANT: Record<LeaseState, 'ok' | 'err' | 'warn' | 'aim' | 'muted'> = {
  waiting: 'warn',
  starting: 'aim',
  active: 'ok',
  held: 'aim',
  saving: 'aim',
  parked: 'muted',
  ended: 'muted',
  failed: 'err',
}

export function leaseStateLabel(state: LeaseState): string {
  switch (state) {
    case 'waiting': return i18nT('kiroCrewServer.leaseState.waiting')
    case 'starting': return i18nT('kiroCrewServer.leaseState.starting')
    case 'active': return i18nT('kiroCrewServer.leaseState.active')
    case 'held': return i18nT('kiroCrewServer.leaseState.held')
    case 'saving': return i18nT('kiroCrewServer.leaseState.saving')
    case 'parked': return i18nT('kiroCrewServer.leaseState.parked')
    case 'failed': return i18nT('kiroCrewServer.leaseState.failed')
    default: return i18nT('kiroCrewServer.leaseState.ended')
  }
}

export function LeaseStateBadge({ state }: { state: LeaseState }) {
  return <Badge variant={STATE_VARIANT[state] ?? 'muted'} data-testid="lease-state">{leaseStateLabel(state)}</Badge>
}

/**
 * Why a waiting lease has not started, in words: the server keeps it as
 * `<pool id>: <outcome>` per pool it tried, joined by ", " (the placement steps,
 * `pools/placement.py`). Anything else, such as a runner's own failure text, is
 * shown as it came.
 */
export function waitingReason(detail: string, poolNames: ReadonlyMap<string, string>): string {
  const parts = detail.split(', ').map(part => /^([\w-]+): ([a-z_]+)$/.exec(part))
  if (!detail || parts.some(m => m === null)) return detail
  return parts.map(m => {
    const pool = poolNames.get(m![1]) ?? m![1]
    switch (m![2]) {
      case 'full': return i18nT('kiroCrewServer.machines.wait_full', { pool })
      case 'spill': return i18nT('kiroCrewServer.machines.wait_spill', { pool })
      case 'person_cap': return i18nT('kiroCrewServer.machines.wait_person_cap', { pool })
      case 'not_member': return i18nT('kiroCrewServer.machines.wait_not_member', { pool })
      case 'conflict':
      case 'unsatisfiable': return i18nT('kiroCrewServer.machines.wait_no_match', { pool })
      default: return `${pool}: ${m![2]}`
    }
  }).join(' ')
}
