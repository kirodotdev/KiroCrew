/**
 * A runner's lease isolations as a person reads them (`pools/runner_settings.py`
 * on the server): the name of each, what it means, and how a nested one gets
 * its own container engine.
 */
import { i18nT } from '../../i18n/t'
import type { RunnerIsolation, RunnerIsolations } from '../types'

/** Every isolation, tightest first: the order the runner page lists them in. */
export const ISOLATIONS: readonly RunnerIsolation[] = ['container', 'container_nested', 'process']

export function isolationLabel(isolation: RunnerIsolation): string {
  switch (isolation) {
    case 'container': return i18nT('kiroCrewServer.sandboxes.isolation_container')
    case 'container_nested': return i18nT('kiroCrewServer.runners.isolation_nested')
    default: return i18nT('kiroCrewServer.sandboxes.isolation_process')
  }
}

export function isolationHint(isolation: RunnerIsolation): string {
  switch (isolation) {
    case 'container': return i18nT('kiroCrewServer.runners.isolation_container_lease_hint')
    case 'container_nested': return i18nT('kiroCrewServer.runners.isolation_nested_hint')
    default: return i18nT('kiroCrewServer.runners.isolation_process_lease_hint')
  }
}

export function nestedLabel(nested: RunnerIsolations['nested']): string | null {
  switch (nested) {
    case 'sysbox': return i18nT('kiroCrewServer.runners.nested_sysbox')
    case 'podman': return i18nT('kiroCrewServer.runners.nested_podman')
    case 'privileged': return i18nT('kiroCrewServer.runners.nested_privileged')
    default: return null
  }
}
