/**
 * What an app's `permissions.hostData` asks of the person's own records, as the trust
 * prompt shows it before the user says yes.
 *
 * The gateway reads or edits each record for the app itself (the registered AWS
 * profiles, the artifact library), so the box lists each declared entry in plain words.
 * A manifest that declares none shows nothing.
 */
import { Database } from 'lucide-react'

import { i18nT } from '../../i18n/t'
import { hostDataLine, knownHostData } from './hostData'

export default function TrustAppHostDataBox({ declared }: { declared?: unknown }) {
  const entries = knownHostData(declared)
  if (entries.length === 0) return null
  return (
    <div
      data-testid="trust-host-data"
      className="flex flex-col gap-1.5 rounded-lg border border-border bg-[color-mix(in_srgb,var(--card)_88%,transparent)] px-3.5 py-3"
    >
      <div className="flex items-center gap-2 font-semibold text-text">
        <Database size={14} className="shrink-0" />
        <span>{i18nT('components.appstore.trustAppModal.host_data_heading')}</span>
      </div>
      <p className="text-text leading-relaxed">{i18nT('components.appstore.trustAppModal.host_data_desc')}</p>
      <ul className="list-disc pl-5 text-text leading-relaxed">
        {entries.map(entry => <li key={entry}>{hostDataLine(entry)}</li>)}
      </ul>
    </div>
  )
}
