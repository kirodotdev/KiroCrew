/**
 * What an app's `permissions.hostData` asks of the person's own records, as the trust
 * prompt shows it before the user says yes.
 *
 * The gateway reads or edits each record for the app itself (the registered AWS
 * profiles, the artifact library), and makes each backup copy itself, redacted, into the
 * app's own folder (the snapshot, the sessions, kiro-cli's conversations), so the records
 * and the copies each get their own box listing every declared entry in plain words. The
 * chat pictures' image bytes go as they are, so with that entry declared the copies box
 * leads with the variant that says only text is cleaned. A manifest that declares none
 * shows nothing.
 */
import type { ReactNode } from 'react'
import { Archive, Database } from 'lucide-react'

import { i18nT } from '../../i18n/t'
import { hostDataLine, isExportEntry, knownHostData, type HostDataEntry } from './hostData'

function Box({ testId, icon, heading, desc, entries }: { testId: string; icon: ReactNode; heading: string; desc: string; entries: HostDataEntry[] }) {
  if (entries.length === 0) return null
  return (
    <div
      data-testid={testId}
      className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3"
    >
      <div className="flex items-center gap-2 font-semibold text-text">
        {icon}
        <span>{heading}</span>
      </div>
      <p className="text-text leading-relaxed">{desc}</p>
      <ul className="list-disc pl-5 text-text leading-relaxed">
        {entries.map(entry => <li key={entry}>{hostDataLine(entry)}</li>)}
      </ul>
    </div>
  )
}

export default function TrustAppHostDataBox({ declared }: { declared?: unknown }) {
  const entries = knownHostData(declared)
  const copies = entries.filter(isExportEntry)
  return (
    <>
      <Box
        testId="trust-host-data"
        icon={<Database size={14} className="shrink-0" />}
        heading={i18nT('components.appstore.trustAppModal.host_data_heading')}
        desc={i18nT('components.appstore.trustAppModal.host_data_desc')}
        entries={entries.filter(entry => !isExportEntry(entry))}
      />
      <Box
        testId="trust-host-exports"
        icon={<Archive size={14} className="shrink-0" />}
        heading={i18nT('components.appstore.trustAppModal.host_data_exports_heading')}
        desc={copies.includes('export.sessions.attachments')
          ? i18nT('components.appstore.trustAppModal.host_data_exports_desc_with_pictures')
          : i18nT('components.appstore.trustAppModal.host_data_exports_desc')}
        entries={copies}
      />
    </>
  )
}
