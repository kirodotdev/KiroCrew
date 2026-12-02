import { i18nT } from '../../i18n/t'

/**
 * `permissions.hostData`: the gateway's own records an app reads or edits through the
 * gateway. Mirrors `DECLARABLE` in `apps/host_data_grants.py`; an entry not listed here
 * grants nothing, so it is never shown as if it did.
 */
export const HOST_DATA_ENTRIES = ['awsProfiles.read', 'awsProfiles.edit', 'artifacts.read'] as const

export type HostDataEntry = (typeof HOST_DATA_ENTRIES)[number]

/** The known entries in a declared, approved or held list, in the one fixed order. */
export function knownHostData(value: unknown): HostDataEntry[] {
  return Array.isArray(value) ? HOST_DATA_ENTRIES.filter(entry => value.includes(entry)) : []
}

/**
 * The one sentence for an entry, shared by the trust prompt and the app page, so an
 * owner reads the same words wherever they approve it.
 */
export function hostDataLine(entry: HostDataEntry): string {
  switch (entry) {
    case 'awsProfiles.read': return i18nT('components.appstore.trustAppModal.host_data_aws_profiles_read')
    case 'awsProfiles.edit': return i18nT('components.appstore.trustAppModal.host_data_aws_profiles_edit')
    case 'artifacts.read': return i18nT('components.appstore.trustAppModal.host_data_artifacts_read')
  }
}
