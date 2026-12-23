/**
 * The pool dialog's form: what a pool is made of as an admin types it, read from
 * the pool and its sandbox service, and the requests a save sends.
 */
import { i18nT } from '../../i18n/t'
import type { Pool, PoolCloud, PoolCloudChange, PoolSettings } from '../types'

/** Where a pool's runners come from. */
export type PoolSource = 'own' | 'e2b' | 'scaler'
export const POOL_SOURCES: readonly PoolSource[] = ['own', 'e2b', 'scaler']

/** A sandbox service by the host it answers on: hosted E2B and a SPACE are told apart by it. */
export function serviceName(apiUrl: string): string {
  return URL.canParse(apiUrl) ? new URL(apiUrl).host : apiUrl
}

export function sourceLabel(source: PoolSource): string {
  switch (source) {
    case 'own': return i18nT('kiroCrewServer.pools.source_own')
    case 'scaler': return i18nT('kiroCrewServer.pools.source_scaler')
    case 'e2b': return i18nT('kiroCrewServer.pools.source_e2b')
  }
}

export function sourceHint(source: PoolSource): string {
  switch (source) {
    case 'own': return i18nT('kiroCrewServer.pools.source_own_hint')
    case 'e2b': return i18nT('kiroCrewServer.pools.source_e2b_hint')
    case 'scaler': return i18nT('kiroCrewServer.pools.source_scaler_hint')
  }
}

export const DEFAULT_E2B_API = 'https://api.e2b.app'

/** Whether the address typed is a service of one's own, such as a SPACE, not hosted E2B. */
export function selfHosted(form: CloudForm): boolean {
  const url = form.apiUrl.trim()
  return url !== '' && url !== DEFAULT_E2B_API
}
/** The most sandboxes a new sandbox pool runs at once, until the admin says otherwise. */
const NEW_SCALE_MAX = 4

export interface CloudForm {
  template: string
  apiKey: string
  apiUrl: string
  domain: string
  connectTo: string
  lifetime: string
  suspendDays: string
  suspendPerPerson: string
  snapshotDays: string
  cpu: string
  memory: string
}

export function cloudFormOf(cloud: PoolCloud | null): CloudForm {
  return {
    template: cloud?.template ?? '',
    apiKey: '',
    apiUrl: cloud?.api_url ?? '',
    domain: cloud?.sandbox_domain ?? '',
    connectTo: cloud?.connect_to ?? '',
    lifetime: String(cloud?.max_lifetime_minutes ?? 60),
    suspendDays: String(cloud?.suspend_days ?? 3),
    suspendPerPerson: String(cloud?.suspend_per_person ?? 3),
    snapshotDays: String(cloud?.snapshot_days ?? 14),
    cpu: String(cloud?.cpu_count ?? 0),
    memory: String(cloud?.memory_mb ?? 0),
  }
}

export interface PoolForm {
  name: string
  source: PoolSource
  everyone: boolean
  holdMinutes: string
  holdMax: string
  holdsPerPerson: string
  scaleMin: string
  scaleMax: string
  spare: string
  labels: string[]
  cloud: CloudForm
  /** List it for everyone in a chat's runner picker; null follows the source. */
  offer: boolean | null
}

function sourceOf(pool: Pool | null, cloud: PoolCloud | null): PoolSource {
  if (cloud) return 'e2b'
  return (pool?.settings?.autoscale.max ?? 0) > 0 ? 'scaler' : 'own'
}

export function poolFormOf(pool: Pool | null, cloud: PoolCloud | null): PoolForm {
  const s = pool?.settings
  return {
    name: pool?.name ?? '',
    source: sourceOf(pool, cloud),
    everyone: s?.everyone ?? true,
    holdMinutes: String(s?.hold.minutes ?? 60),
    holdMax: String(s?.hold.max_minutes ?? 480),
    holdsPerPerson: String(s?.hold.per_person ?? 3),
    scaleMin: String(s?.autoscale.min ?? 0),
    scaleMax: String(s?.autoscale.max || NEW_SCALE_MAX),
    spare: String(s?.autoscale.spare ?? 0),
    labels: [...(s?.labels ?? [])],
    cloud: cloudFormOf(cloud),
    offer: null,
  }
}

export const whole = (v: string) => Math.max(0, Math.floor(Number(v) || 0))

/** The settings document to send: the pool's own, with this form's fields over it. */
export function settingsOf(form: PoolForm, current: PoolSettings | undefined): Partial<PoolSettings> {
  const base: Partial<PoolSettings> = current ? { ...current } : {}
  const grows = form.source !== 'own'
  return {
    ...base,
    everyone: form.everyone,
    labels: form.labels,
    hold: { minutes: whole(form.holdMinutes), max_minutes: whole(form.holdMax), per_person: whole(form.holdsPerPerson) },
    autoscale: {
      min: grows ? whole(form.scaleMin) : 0,
      max: grows ? whole(form.scaleMax) : 0,
      spare: grows ? whole(form.spare) : 0,
      slots_per_runner: current?.autoscale.slots_per_runner ?? 1,
    },
  }
}

export function cloudChangeOf(form: CloudForm, enabled: boolean): PoolCloudChange {
  const change: PoolCloudChange = {
    provider: 'e2b',
    template: form.template.trim(),
    api_url: form.apiUrl.trim() || DEFAULT_E2B_API,
    sandbox_domain: form.domain.trim(),
    connect_to: form.connectTo.trim(),
    max_lifetime_minutes: whole(form.lifetime),
    suspend_days: whole(form.suspendDays),
    suspend_per_person: whole(form.suspendPerPerson),
    snapshot_days: whole(form.snapshotDays),
    cpu_count: whole(form.cpu),
    memory_mb: whole(form.memory),
    enabled,
  }
  if (form.apiKey.trim()) change.api_key = form.apiKey.trim()
  return change
}

/** Whether the form offers the pool to everyone: a sandbox pool unless told not to. */
export function offers(form: PoolForm): boolean {
  return form.offer ?? form.source === 'e2b'
}

/** Whether a save has all it needs. `keySaved` is whether the server holds an API key already. */
export function ready(form: PoolForm, keySaved: boolean): boolean {
  if (!form.name.trim()) return false
  if (form.source !== 'own' && whole(form.scaleMax) < 1) return false
  if (form.source !== 'e2b') return true
  return form.cloud.template.trim() !== '' && (keySaved || form.cloud.apiKey.trim() !== '')
}

/** Whether an address only answers on its own machine, so no sandbox elsewhere reaches it. */
export function isLoopback(url: string): boolean {
  try {
    const host = new URL(url).hostname.replace(/^\[|\]$/g, '')
    return host === 'localhost' || host === '::1' || host.startsWith('127.')
  } catch {
    return false
  }
}
