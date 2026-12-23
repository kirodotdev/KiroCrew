/**
 * Settings > Sign-in: the identity providers people sign in with, local
 * accounts and how long a session lasts, and who is an administrator.
 */
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Pencil, Plus, Trash2 } from 'lucide-react'
import { useConfirm } from '../../components/ConfirmDialog'
import { SettingsCard, SettingsGroupHeader, SettingsToggle } from '../../components/settings'
import { Btn, IconButton } from '../../components/ui'
import { Badge } from '../Badge'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger,
} from '../../components/ui/dropdown-menu'
import { i18nT } from '../../i18n/t'
import { ART, PortalEmpty } from '../art'
import { portalApi } from '../api'
import { QK } from '../queries'
import { CardHead, CARD_TITLE_ROW, CopyUrl, GroupHeaderRow, ListField, NumberField, SectionFrame } from './fields'
import { ProviderDialog } from './ProviderDialog'
import { type Doc, fillProviderId, obj, str, useSectionEditor } from './useSectionEditor'

/** The length a sign-in gets when an admin turns off "until they sign out". */
const SESSION_HOURS_WHEN_LIMITED = 12

export function SignInSection() {
  const editor = useSectionEditor('sign_in')
  const { doc, update, view } = editor
  const members = useQuery({ queryKey: QK.members, queryFn: portalApi.listMembers })
  const { confirm, confirmDialog } = useConfirm()
  const [dialog, setDialog] = useState<{ initial: Doc; index: number | null } | null>(null)
  const providers = (Array.isArray(doc.providers) ? doc.providers : []).map(obj)
  const urls = view?.urls ?? {}
  const admins = (members.data ?? []).filter(m => m.role === 'admin')
  // Unset or 0: a sign-in lasts until its person signs out.
  const sessionHours = typeof doc.session_hours === 'number' ? doc.session_hours : 0
  // Kept while the hours field is cleared to type a new number, so it does not vanish.
  const [limited, setLimited] = useState(false)
  const showHours = sessionHours > 0 || limited

  const applyProvider = (provider: Doc) => {
    const index = dialog?.index ?? null
    update(d => {
      const next = (Array.isArray(d.providers) ? d.providers : []).map(obj)
      if (index === null) next.push(provider)
      else next[index] = provider
      d.providers = next
    })
    setDialog(null)
  }
  const removeProvider = async (index: number) => {
    const p = providers[index]
    const ok = await confirm({
      title: i18nT('kiroCrewServer.signInSettings.remove_title', { name: str(p.name) || str(p.id) }),
      body: i18nT('kiroCrewServer.signInSettings.remove_body'),
      confirmLabel: i18nT('kiroCrewServer.settings.remove'),
    })
    if (ok) update(d => { d.providers = providers.filter((_, i) => i !== index) })
  }

  const addMenu = (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Btn primary className="shrink-0 whitespace-nowrap" data-testid="add-provider"><Plus className="lucide-inline" aria-hidden="true" />{i18nT('kiroCrewServer.signInSettings.add')}</Btn>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuItem onSelect={() => setDialog({ initial: { id: '', name: '' }, index: null })}>{i18nT('kiroCrewServer.signInSettings.type_oidc')}</DropdownMenuItem>
        <DropdownMenuItem onSelect={() => setDialog({ initial: { type: 'saml', id: '', name: '' }, index: null })}>{i18nT('kiroCrewServer.signInSettings.type_saml')}</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )

  return (
    <SectionFrame editor={editor} title={i18nT('kiroCrewServer.settingsNav.sign_in')} description={i18nT('kiroCrewServer.signInSettings.body')}>
      <GroupHeaderRow title={i18nT('kiroCrewServer.signInSettings.providers')} description={i18nT('kiroCrewServer.signInSettings.providers_hint')} action={addMenu} />
      {providers.length === 0 ? (
        <PortalEmpty art={ART.signIn} title={i18nT('kiroCrewServer.signInSettings.empty_title')} body={i18nT('kiroCrewServer.signInSettings.empty_body')} />
      ) : providers.map((p, i) => {
        const saml = str(p.type) === 'saml'
        const id = str(p.id)
        return (
          <SettingsCard key={id || i} index={i}>
            <CardHead
              title={<span className={CARD_TITLE_ROW}>{str(p.name) || id}<Badge variant={saml ? 'aim' : 'muted'}>{saml ? i18nT('kiroCrewServer.signInSettings.type_saml') : i18nT('kiroCrewServer.signInSettings.type_oidc')}</Badge></span>}
              subtitle={saml ? (str(p.metadata_url) || str(p.metadata_file) || str(p.sso_url)) : str(p.issuer)}
            >
              <IconButton aria-label={i18nT('kiroCrewServer.settings.edit_named', { name: str(p.name) || id })} onClick={() => setDialog({ initial: p, index: i })}><Pencil size={14} /></IconButton>
              <IconButton aria-label={i18nT('kiroCrewServer.settings.remove_named', { name: str(p.name) || id })} onClick={() => { void removeProvider(i) }}><Trash2 size={14} /></IconButton>
            </CardHead>
            {saml ? (
              <div>
                <CopyUrl label={i18nT('kiroCrewServer.signInSettings.acs_url')} url={fillProviderId(urls.saml_acs_url, id)} />
                <CopyUrl label={i18nT('kiroCrewServer.signInSettings.sp_metadata_url')} url={fillProviderId(urls.saml_metadata_url, id)} />
              </div>
            ) : (
              <div><CopyUrl label={i18nT('kiroCrewServer.signInSettings.redirect_uri')} url={urls.oidc_redirect_uri ?? ''} /></div>
            )}
          </SettingsCard>
        )
      })}
      <SettingsGroupHeader title={i18nT('kiroCrewServer.signInSettings.local_title')} />
      <SettingsCard>
        <SettingsToggle /* no-config-key: a Kiro Crew Server setting, not a gateway config path */
          label={i18nT('kiroCrewServer.signInSettings.local_login')}
          description={i18nT('kiroCrewServer.signInSettings.local_login_hint')}
          checked={doc.local_login !== false}
          onChange={v => update(d => { if (v) delete d.local_login; else d.local_login = false })}
        />
        <SettingsToggle /* no-config-key: a Kiro Crew Server setting, not a gateway config path */
          label={i18nT('kiroCrewServer.signInSettings.session_never')}
          description={i18nT('kiroCrewServer.signInSettings.session_never_hint')}
          checked={!showHours}
          onChange={v => {
            setLimited(!v)
            update(d => { if (v) delete d.session_hours; else d.session_hours = SESSION_HOURS_WHEN_LIMITED })
          }}
        />
        {showHours && (
          <NumberField doc={doc} field="session_hours" onEdit={update} min={1} max={168} label={i18nT('kiroCrewServer.signInSettings.session_hours')} description={i18nT('kiroCrewServer.signInSettings.session_hours_hint')} />
        )}
      </SettingsCard>
      <SettingsGroupHeader title={i18nT('kiroCrewServer.signInSettings.admins_title')} />
      <SettingsCard>
        <ListField doc={doc} field="admins" onEdit={update} lower label={i18nT('kiroCrewServer.signInSettings.admin_emails')} description={i18nT('kiroCrewServer.signInSettings.admin_emails_hint')} />
        <div className="flex flex-wrap items-center gap-1.5" data-testid="current-admins">
          <span className="mr-1 text-[12px] text-muted">{i18nT('kiroCrewServer.signInSettings.current_admins')}</span>
          {admins.map(m => <Badge key={m.id} variant="muted" title={m.provider}>{m.name || m.email}</Badge>)}
        </div>
        <p className="m-0 text-[12px] text-muted" data-testid="current-admins-hint">{i18nT('kiroCrewServer.signInSettings.current_admins_hint')}</p>
      </SettingsCard>
      <ProviderDialog
        open={!!dialog}
        initial={dialog?.initial ?? null}
        editingId={dialog && dialog.index !== null ? str(dialog.initial.id) : null}
        takenIds={providers.filter((_, i) => i !== dialog?.index).map(p => str(p.id))}
        urls={urls}
        secrets={view?.secrets ?? {}}
        defaults={view?.defaults}
        onClose={() => setDialog(null)}
        onApply={applyProvider}
      />
      {confirmDialog}
    </SectionFrame>
  )
}
