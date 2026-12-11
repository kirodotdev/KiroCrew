import { i18nT } from '../../i18n/t'

/**
 * `permissions.hostData`: the gateway's own records an app reads or edits through the
 * gateway, and the redacted copies of the person's data it makes for the app. Mirrors `DECLARABLE` in `apps/host_data_grants.py`; an entry not listed here
 * grants nothing, so it is never shown as if it did.
 */
export const HOST_DATA_ENTRIES = [
  'awsProfiles.read', 'awsProfiles.edit', 'artifacts.read', 'export.snapshot', 'export.sessions',
  'export.sessions.attachments', 'export.conversations',
] as const

export type HostDataEntry = (typeof HOST_DATA_ENTRIES)[number]

/** Whether *entry* is one of the gateway-made copies (`ctx.host_exports`), shown in their own group. */
export function isExportEntry(entry: HostDataEntry): boolean {
  return entry.startsWith('export.')
}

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
    case 'export.snapshot': return i18nT('components.appstore.trustAppModal.host_data_export_snapshot')
    case 'export.sessions': return i18nT('components.appstore.trustAppModal.host_data_export_sessions')
    case 'export.sessions.attachments': return i18nT('components.appstore.trustAppModal.host_data_export_sessions_attachments')
    case 'export.conversations': return i18nT('components.appstore.trustAppModal.host_data_export_conversations')
  }
}
