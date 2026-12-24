/**
 * Add or edit one sign-in provider (OpenID Connect or SAML), with a test that
 * reads the provider's discovery document or metadata without saving.
 */
import { useEffect, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { CheckCircle2, RefreshCw } from 'lucide-react'
import Modal from '../../components/Modal'
import ErrorNotice from '../../components/ErrorNotice'
import { useConfirm } from '../../components/ConfirmDialog'
import SegmentedControl from '../../components/SegmentedControl'
import { SettingsGroupHeader, SettingsToggle } from '../../components/settings'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { errorText } from '../queries'
import type { StoredSecret } from '../types'
import { Advanced, CopyUrl, ListField, NumberField, SecretDocField, TextField } from './fields'
import { type Doc, ID_PATTERN, clone, fillProviderId, str } from './useSectionEditor'

type Source = 'url' | 'file' | 'inline'

function samlSource(p: Doc): Source {
  if (str(p.metadata_file)) return 'file'
  if (str(p.sso_url) || str(p.idp_certificate)) return 'inline'
  return 'url'
}

const DETAIL_KEYS: Record<string, string> = {
  issuer: 'kiroCrewServer.signInSettings.detail_issuer',
  authorization_endpoint: 'kiroCrewServer.signInSettings.detail_authorization_endpoint',
  token_endpoint: 'kiroCrewServer.signInSettings.detail_token_endpoint',
  entity_id: 'kiroCrewServer.signInSettings.detail_entity_id',
  sso_url: 'kiroCrewServer.signInSettings.detail_sso_url',
  certificates: 'kiroCrewServer.signInSettings.detail_certificates',
}

export function ProviderDialog({ open, initial, editingId, takenIds, urls, secrets, defaults, onClose, onApply }: {
  open: boolean
  /** The provider being edited, or a new one's starting document. */
  initial: Doc | null
  /** The id of the provider being edited; null adds one. */
  editingId: string | null
  /** Ids the other providers use. */
  takenIds: string[]
  urls: { oidc_redirect_uri?: string; saml_acs_url?: string; saml_metadata_url?: string }
  secrets: Record<string, StoredSecret>
  /** What an unset number reads as, by the setting's name. */
  defaults?: Record<string, number>
  onClose: () => void
  onApply: (provider: Doc) => void
}) {
  const existing = editingId !== null
  const [draft, setDraft] = useState<Doc>({})
  const [source, setSource] = useState<Source>('url')
  const [errors, setErrors] = useState<Record<string, string>>({})
  const { confirm, confirmDialog } = useConfirm()
  const test = useMutation({ mutationFn: (p: Doc) => portalApi.testProvider(p) })
  useEffect(() => {
    if (!open || !initial) return
    setDraft(clone(initial))
    setSource(samlSource(initial))
    setErrors({})
    test.reset()
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reset once per opening
  }, [open, initial])
  const edit = (fn: (d: Doc) => void) => setDraft(d => { const n = clone(d); fn(n); return n })
  const saml = str(draft.type) === 'saml'
  const id = str(draft.id)
  const fill = (t?: string) => fillProviderId(t, id || '…')

  const pickSource = (next: Source) => {
    setSource(next)
    edit(d => {
      if (next !== 'url') delete d.metadata_url
      if (next !== 'file') delete d.metadata_file
      if (next !== 'inline') { delete d.sso_url; delete d.idp_certificate }
    })
  }
  const required = saml
    ? (source === 'url' ? ['metadata_url'] : source === 'file' ? ['metadata_file'] : ['sso_url', 'idp_certificate'])
    : ['issuer', 'client_id']
  const apply = async () => {
    const found: Record<string, string> = {}
    if (!id) found.id = i18nT('kiroCrewServer.settings.field_required')
    else if (!ID_PATTERN.test(id)) found.id = i18nT('kiroCrewServer.settings.id_invalid')
    else if (takenIds.includes(id)) found.id = i18nT('kiroCrewServer.settings.id_taken')
    for (const field of required) if (!str(draft[field]).trim()) found[field] = i18nT('kiroCrewServer.settings.field_required')
    setErrors(found)
    if (Object.keys(found).length) return
    // A provider whose last test failed would lock people out at sign-in:
    // keeping it anyway is a choice made on purpose.
    if (test.isError) {
      const ok = await confirm({
        title: i18nT('kiroCrewServer.signInSettings.test_failed_title'),
        body: i18nT('kiroCrewServer.signInSettings.test_failed_body'),
        confirmLabel: existing ? i18nT('kiroCrewServer.settings.apply') : i18nT('kiroCrewServer.signInSettings.add'),
        danger: false,
        primary: true,
      })
      if (!ok) return
    }
    onApply(draft)
  }
  const req = (field: string) => ({ required: required.includes(field), error: errors[field] })

  return (
    <Modal
      open={open}
      onClose={onClose}
      guardAccidentalDismiss
      maxWidth={640}
      title={existing ? i18nT('kiroCrewServer.signInSettings.edit_title', { name: str(draft.name) || id }) : i18nT('kiroCrewServer.signInSettings.add_title')}
      footer={(
        <>
          <Btn onClick={() => test.mutate(draft)} busy={test.isPending} className="mr-auto" data-testid="provider-test">
            <RefreshCw className="lucide-inline" aria-hidden="true" />
            {i18nT('kiroCrewServer.signInSettings.test')}
          </Btn>
          <Btn onClick={onClose}>{i18nT('kiroCrewServer.common.cancel')}</Btn>
          <Btn primary onClick={() => { void apply() }} data-testid="provider-apply">{existing ? i18nT('kiroCrewServer.settings.apply') : i18nT('kiroCrewServer.signInSettings.add')}</Btn>
        </>
      )}
    >
      <div className="flex flex-col gap-1" data-testid="provider-dialog">
        <p className="mb-2 text-[13px] text-muted">{i18nT('kiroCrewServer.settings.dialog_hint')}</p>
        {!existing && (
          <SegmentedControl<'oidc' | 'saml'>
            layoutId="pcs-provider-type"
            collapse={false}
            value={saml ? 'saml' : 'oidc'}
            onChange={v => edit(d => { if (v === 'saml') d.type = 'saml'; else delete d.type })}
            ariaLabel={i18nT('kiroCrewServer.signInSettings.type')}
            segments={[
              { key: 'oidc', label: i18nT('kiroCrewServer.signInSettings.type_oidc') },
              { key: 'saml', label: i18nT('kiroCrewServer.signInSettings.type_saml') },
            ]}
          />
        )}
        <div className="grid items-start gap-x-4 sm:grid-cols-2">
          <TextField doc={draft} field="id" onEdit={edit} required error={errors.id} label={i18nT('kiroCrewServer.settings.field_id')} description={existing ? i18nT('kiroCrewServer.settings.id_fixed') : i18nT('kiroCrewServer.signInSettings.id_hint')} disabled={existing} />
          <TextField doc={draft} field="name" onEdit={edit} label={i18nT('kiroCrewServer.settings.field_name')} description={i18nT('kiroCrewServer.signInSettings.name_hint')} />
        </div>
        {saml ? (
          <>
            <SegmentedControl<Source>
              layoutId="pcs-saml-source"
              collapse={false}
              value={source}
              onChange={pickSource}
              ariaLabel={i18nT('kiroCrewServer.signInSettings.saml_source')}
              segments={[
                { key: 'url', label: i18nT('kiroCrewServer.signInSettings.source_url') },
                { key: 'file', label: i18nT('kiroCrewServer.signInSettings.source_file') },
                { key: 'inline', label: i18nT('kiroCrewServer.signInSettings.source_inline') },
              ]}
            />
            {source === 'url' && <TextField doc={draft} field="metadata_url" onEdit={edit} {...req('metadata_url')} label={i18nT('kiroCrewServer.signInSettings.metadata_url')} description={i18nT('kiroCrewServer.signInSettings.metadata_url_hint')} />}
            {source === 'file' && <TextField doc={draft} field="metadata_file" onEdit={edit} {...req('metadata_file')} label={i18nT('kiroCrewServer.signInSettings.metadata_file')} description={i18nT('kiroCrewServer.signInSettings.metadata_file_hint')} />}
            {source === 'inline' && (
              <>
                <TextField doc={draft} field="sso_url" onEdit={edit} {...req('sso_url')} label={i18nT('kiroCrewServer.signInSettings.sso_url')} />
                <TextField doc={draft} field="idp_certificate" onEdit={edit} {...req('idp_certificate')} multiline label={i18nT('kiroCrewServer.signInSettings.idp_certificate')} description={i18nT('kiroCrewServer.signInSettings.idp_certificate_hint')} />
              </>
            )}
            <TextField doc={draft} field="idp_entity_id" onEdit={edit} label={i18nT('kiroCrewServer.signInSettings.idp_entity_id')} description={i18nT('kiroCrewServer.signInSettings.idp_entity_id_hint')} />
            <SettingsGroupHeader size="sm" title={i18nT('kiroCrewServer.signInSettings.register_title')} description={i18nT('kiroCrewServer.signInSettings.register_saml')} />
            <CopyUrl label={i18nT('kiroCrewServer.signInSettings.acs_url')} url={fill(urls.saml_acs_url)} />
            <CopyUrl label={i18nT('kiroCrewServer.signInSettings.sp_metadata_url')} url={fill(urls.saml_metadata_url)} />
            <Advanced>
              <TextField doc={draft} field="email_attribute" onEdit={edit} label={i18nT('kiroCrewServer.signInSettings.email_attribute')} />
              <TextField doc={draft} field="name_attribute" onEdit={edit} label={i18nT('kiroCrewServer.signInSettings.name_attribute')} />
              <TextField doc={draft} field="groups_attribute" onEdit={edit} label={i18nT('kiroCrewServer.signInSettings.groups_attribute')} />
              <TextField doc={draft} field="sp_entity_id" onEdit={edit} label={i18nT('kiroCrewServer.signInSettings.sp_entity_id')} description={i18nT('kiroCrewServer.signInSettings.sp_entity_default')} />
              <NumberField doc={draft} field="clock_skew_seconds" onEdit={edit} fallback={defaults?.clock_skew_seconds} label={i18nT('kiroCrewServer.signInSettings.clock_skew')} min={0} max={600} />
              <SettingsToggle /* no-config-key: a Kiro Crew Server setting, not a gateway config path */
                label={i18nT('kiroCrewServer.signInSettings.want_signed')}
                description={i18nT('kiroCrewServer.signInSettings.want_signed_hint')}
                checked={draft.want_assertions_signed !== false}
                onChange={v => edit(d => { if (v) delete d.want_assertions_signed; else d.want_assertions_signed = false })}
              />
            </Advanced>
          </>
        ) : (
          <>
            <TextField doc={draft} field="issuer" onEdit={edit} {...req('issuer')} label={i18nT('kiroCrewServer.signInSettings.issuer')} description={i18nT('kiroCrewServer.signInSettings.issuer_hint')} />
            <div className="grid items-start gap-x-4 sm:grid-cols-2">
              <TextField doc={draft} field="client_id" onEdit={edit} {...req('client_id')} label={i18nT('kiroCrewServer.signInSettings.client_id')} />
              <SecretDocField doc={draft} field="client_secret" onEdit={edit} label={i18nT('kiroCrewServer.signInSettings.client_secret')} secrets={secrets} />
            </div>
            <SettingsGroupHeader size="sm" title={i18nT('kiroCrewServer.signInSettings.register_title')} description={i18nT('kiroCrewServer.signInSettings.register_oidc')} />
            <CopyUrl label={i18nT('kiroCrewServer.signInSettings.redirect_uri')} url={urls.oidc_redirect_uri ?? ''} />
            <Advanced>
              <ListField doc={draft} field="scopes" onEdit={edit} label={i18nT('kiroCrewServer.signInSettings.scopes')} />
              <TextField doc={draft} field="groups_claim" onEdit={edit} label={i18nT('kiroCrewServer.signInSettings.groups_claim')} />
            </Advanced>
          </>
        )}
        <SettingsGroupHeader size="sm" title={i18nT('kiroCrewServer.signInSettings.admission')} />
        <ListField doc={draft} field="allowed_domains" onEdit={edit} lower label={i18nT('kiroCrewServer.signInSettings.allowed_domains')} description={i18nT('kiroCrewServer.signInSettings.allowed_domains_hint')} />
        <ListField doc={draft} field="allowed_groups" onEdit={edit} label={i18nT('kiroCrewServer.signInSettings.allowed_groups')} description={i18nT('kiroCrewServer.signInSettings.allowed_groups_hint')} />
        <ListField doc={draft} field="admin_groups" onEdit={edit} label={i18nT('kiroCrewServer.signInSettings.admin_groups')} description={i18nT('kiroCrewServer.signInSettings.admin_groups_hint')} />
        {test.isError && <ErrorNotice title={i18nT('kiroCrewServer.signInSettings.test_failed')} message={errorText(test.error, i18nT('kiroCrewServer.signInSettings.test_failed'))} noHandoffReason="unsaved provider draft" />}
        {test.data && (
          <div className="mt-2 rounded-lg border border-ok/40 bg-ok/10 px-3 py-2" role="status" data-testid="provider-test-ok">
            <div className="flex items-center gap-2 text-[13px] font-semibold text-text-strong">
              <CheckCircle2 size={14} className="text-ok" aria-hidden="true" />
              {i18nT('kiroCrewServer.signInSettings.test_ok')}
            </div>
            <dl className="mt-2 grid grid-cols-[max-content_minmax(0,1fr)] gap-x-4 gap-y-1 text-[12px]">
              {Object.entries(test.data.detail).map(([key, value]) => (
                <div key={key} className="contents">
                  <dt className="text-muted">{DETAIL_KEYS[key] ? i18nT(DETAIL_KEYS[key]) : key}</dt>
                  <dd className="truncate font-mono text-text-strong" title={String(value)}>{String(value)}</dd>
                </div>
              ))}
            </dl>
          </div>
        )}
      </div>
      {confirmDialog}
    </Modal>
  )
}
