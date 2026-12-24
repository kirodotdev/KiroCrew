/**
 * A sandbox pool's own settings in the pool dialog: where E2B or a SPACE answers,
 * the template its runners start from with the files that build one, and (under
 * *More settings*) a sandbox's size and how long an idle chat's is kept.
 */
import { useQuery } from '@tanstack/react-query'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { SettingsField } from '../../components/settings'
import { Input } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { QK, errorText, useServerInfo } from '../queries'
import { TemplateView } from './DeployTemplates'
import { DEFAULT_E2B_API, isLoopback, selfHosted, type CloudForm } from './poolForm'

const DOMAIN_EXAMPLE = 'space.example.com'
const LOOPBACK_EXAMPLE = '127.0.0.1'

export function NumberField({ id, label, hint, value, onChange, min = 0 }: {
  id: string; label: string; hint?: string; value: string; onChange: (v: string) => void; min?: number
}) {
  return (
    <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={label} hint={hint} controlId={id}>
      <Input id={id} type="number" inputMode="numeric" min={min} value={value} onChange={e => onChange(e.target.value)} />
    </SettingsField>
  )
}

function TextField({ id, label, hint, value, onChange, placeholder, maxLength, type }: {
  id: string; label: string; hint?: string; value: string; onChange: (v: string) => void; placeholder?: string; maxLength: number; type?: string
}) {
  return (
    <SettingsField /* no-config-key: a Kiro Crew Server record, not a gateway config path */ label={label} hint={hint} controlId={id}>
      <Input id={id} type={type} autoComplete="off" value={value} onChange={e => onChange(e.target.value)} placeholder={placeholder} maxLength={maxLength} />
    </SettingsField>
  )
}

interface FieldsProps {
  form: CloudForm
  set: <K extends keyof CloudForm>(key: K) => (value: CloudForm[K]) => void
}

/** The build files, with the address typed in place of hosted E2B's. */
function BuildTemplate({ form }: { form: CloudForm }) {
  const templates = useQuery({ queryKey: QK.deployTemplates(''), queryFn: () => portalApi.deployTemplates(), staleTime: 60_000 })
  const found = templates.data?.targets.find(t => t.kind === 'sandbox')
  const apiUrl = form.apiUrl.trim()
  const domain = form.domain.trim() || (URL.canParse(apiUrl) ? new URL(apiUrl).hostname.replace(/^api\./, '') : '')
  const command = found && selfHosted(form)
    ? found.command.replace(DEFAULT_E2B_API, () => apiUrl).replace(/(?<==)e2b\.app/, () => domain)
    : found?.command
  return (
    <details className="text-[12px]" data-testid="pool-cloud-template-help">
      <summary className="cursor-pointer text-[13px] text-text-strong">{i18nT('kiroCrewServer.pools.cloud.build_template')}</summary>
      <div className="mt-2">
        {templates.isError ? (
          <ErrorNotice message={errorText(templates.error, i18nT('kiroCrewServer.deploy.load_failed'))} noHandoffReason="the portal runs no agent" />
        ) : found && templates.data ? (
          <TemplateView key={found.id} target={{ ...found, command: command ?? '' }} placeholders={templates.data.placeholders} tokens={{}} />
        ) : null}
      </div>
    </details>
  )
}

export function CloudFields({ form, set, keyHint }: FieldsProps & { keyHint: string | null }) {
  const info = useServerInfo()
  const publicUrl = info.data?.public_url ?? ''
  return (
    <div className="flex flex-col gap-3" data-testid="pool-cloud-form">
      {isLoopback(publicUrl) && <StatusNotice message={i18nT('kiroCrewServer.pools.cloud.unreachable', { url: publicUrl })} testId="pool-cloud-unreachable" />}
      <TextField
        id="pcs-cloud-url"
        type="url"
        label={i18nT('kiroCrewServer.pools.cloud.api_url')}
        hint={i18nT('kiroCrewServer.pools.cloud.api_url_hint')}
        value={form.apiUrl}
        onChange={set('apiUrl')}
        placeholder={DEFAULT_E2B_API}
        maxLength={256}
      />
      {/* Hosted E2B needs neither: they say where a service of one's own puts its sandboxes. */}
      {selfHosted(form) && (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2" data-testid="pool-cloud-own-service">
          <TextField
            id="pcs-cloud-domain"
            label={i18nT('kiroCrewServer.pools.cloud.sandbox_domain')}
            hint={i18nT('kiroCrewServer.pools.cloud.sandbox_domain_hint')}
            value={form.domain}
            onChange={set('domain')}
            placeholder={DOMAIN_EXAMPLE}
            maxLength={259}
          />
          <TextField
            id="pcs-cloud-pin"
            label={i18nT('kiroCrewServer.pools.cloud.connect_to')}
            hint={i18nT('kiroCrewServer.pools.cloud.connect_to_hint')}
            value={form.connectTo}
            onChange={set('connectTo')}
            placeholder={LOOPBACK_EXAMPLE}
            maxLength={64}
          />
        </div>
      )}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <TextField
          id="pcs-cloud-key"
          type="password"
          label={i18nT('kiroCrewServer.pools.cloud.api_key')}
          hint={keyHint ? i18nT('kiroCrewServer.pools.cloud.api_key_keep', { hint: keyHint }) : i18nT('kiroCrewServer.pools.cloud.api_key_hint')}
          value={form.apiKey}
          onChange={set('apiKey')}
          placeholder={keyHint ?? undefined}
          maxLength={512}
        />
        <TextField
          id="pcs-cloud-template"
          label={i18nT('kiroCrewServer.pools.cloud.template')}
          hint={i18nT('kiroCrewServer.pools.cloud.template_hint')}
          value={form.template}
          onChange={set('template')}
          placeholder="kirocrew-runner"
          maxLength={128}
        />
      </div>
      <BuildTemplate form={form} />
    </div>
  )
}

/** A sandbox's size and how long an idle chat's sandbox and files are kept. */
export function CloudMoreFields({ form, set }: FieldsProps) {
  return (
    <>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <NumberField id="pcs-cloud-cpu" label={i18nT('kiroCrewServer.pools.cloud.cpu')} hint={i18nT('kiroCrewServer.pools.cloud.size_hint')} value={form.cpu} onChange={set('cpu')} />
        <NumberField id="pcs-cloud-mem" label={i18nT('kiroCrewServer.pools.cloud.memory')} hint={i18nT('kiroCrewServer.pools.cloud.size_hint')} value={form.memory} onChange={set('memory')} />
      </div>
      <div className="grid grid-cols-1 items-end gap-3 sm:grid-cols-3">
        <NumberField id="pcs-cloud-suspend" label={i18nT('kiroCrewServer.pools.cloud.suspend_days')} hint={i18nT('kiroCrewServer.pools.cloud.suspend_days_hint')} value={form.suspendDays} onChange={set('suspendDays')} />
        <NumberField id="pcs-cloud-suspend-each" label={i18nT('kiroCrewServer.pools.cloud.suspend_per_person')} hint={i18nT('kiroCrewServer.pools.cloud.suspend_per_person_hint')} value={form.suspendPerPerson} onChange={set('suspendPerPerson')} />
        <NumberField id="pcs-cloud-snapshot" label={i18nT('kiroCrewServer.pools.cloud.snapshot_days')} hint={i18nT('kiroCrewServer.pools.cloud.snapshot_days_hint')} value={form.snapshotDays} onChange={set('snapshotDays')} />
      </div>
    </>
  )
}
