/**
 * Settings > Users: local accounts (sign-in with a username and password).
 * Creating or resetting one hands back a one-time set-password link for the
 * administrator to pass on.
 */
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { KeyRound, Plus } from 'lucide-react'
import { CopyCommand } from '../../components/agentHarness/CopyCommand'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import Modal from '../../components/Modal'
import SegmentedControl from '../../components/SegmentedControl'
import { useConfirm } from '../../components/ConfirmDialog'
import { SettingsCard, SettingsField } from '../../components/settings'
import { Btn, IconButton, Input } from '../../components/ui'
import { Badge } from '../Badge'
import { ART, CardSkeletons, PortalEmpty } from '../art'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { QK, errorText } from '../queries'
import { MemberInitials } from '../shell/AccountMenu'
import { ago, when } from '../time'
import type { LocalAccount, MemberRole, PasswordLink } from '../types'
import { PortalSettingsSection, requiredLabel } from './fields'

const USERNAME = /^[a-z0-9][a-z0-9._-]{0,63}$/

function NewAccountDialog({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (link: PasswordLink & { username: string }) => void }) {
  const [form, setForm] = useState({ username: '', name: '', email: '' })
  const [role, setRole] = useState<MemberRole>('member')
  const create = useMutation({
    mutationFn: () => portalApi.createAccount({ username: form.username.trim().toLowerCase(), name: form.name.trim() || undefined, email: form.email.trim() || undefined, role }),
    onSuccess: answer => {
      setForm({ username: '', name: '', email: '' })
      setRole('member')
      onCreated({ link: answer.link, expires_at: answer.expires_at, username: answer.account.username })
    },
  })
  const valid = USERNAME.test(form.username.trim().toLowerCase())
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm(f => ({ ...f, [k]: e.target.value }))
  return (
    <Modal
      deferInitialFocus
      open={open}
      onClose={onClose}
      title={i18nT('kiroCrewServer.users.new_title')}
      maxWidth={480}
      guardAccidentalDismiss={form.username !== ''}
      footer={(
        <>
          <Btn onClick={onClose}>{i18nT('kiroCrewServer.common.cancel')}</Btn>
          <Btn primary busy={create.isPending} disabled={!valid || create.isPending} onClick={() => create.mutate()} data-testid="create-account">{i18nT('kiroCrewServer.users.create')}</Btn>
        </>
      )}
    >
      <div className="flex flex-col gap-1">
        <p className="mb-2 text-[13px] text-muted">{i18nT('kiroCrewServer.users.new_body')}</p>
        {/* No hand-off: the dialog holds the account being typed. */}
        <ErrorNotice message={create.isError ? errorText(create.error, i18nT('kiroCrewServer.users.create_failed')) : null} noHandoffReason="unsaved account form" />
        <SettingsField /* no-config-key: a Kiro Crew Server setting, not a gateway config path */ label={requiredLabel(i18nT('kiroCrewServer.users.username'))} description={i18nT('kiroCrewServer.users.username_hint')} controlId="pcs-acct-username">
          <Input id="pcs-acct-username" value={form.username} onChange={set('username')} autoFocus autoComplete="off" />
        </SettingsField>
        <SettingsField /* no-config-key: a Kiro Crew Server setting, not a gateway config path */ label={i18nT('kiroCrewServer.users.name')} controlId="pcs-acct-name">
          <Input id="pcs-acct-name" value={form.name} onChange={set('name')} autoComplete="off" />
        </SettingsField>
        <SettingsField /* no-config-key: a Kiro Crew Server setting, not a gateway config path */ label={i18nT('kiroCrewServer.users.email')} description={i18nT('kiroCrewServer.users.email_hint')} controlId="pcs-acct-email">
          <Input id="pcs-acct-email" type="email" value={form.email} onChange={set('email')} autoComplete="off" />
        </SettingsField>
        <SettingsField /* no-config-key: a Kiro Crew Server setting, not a gateway config path */ label={i18nT('kiroCrewServer.users.role')}>
          <SegmentedControl<MemberRole>
            layoutId="pcs-acct-role"
            collapse={false}
            value={role}
            onChange={setRole}
            ariaLabel={i18nT('kiroCrewServer.users.role')}
            segments={[
              { key: 'member', label: i18nT('kiroCrewServer.members.role_member') },
              { key: 'admin', label: i18nT('kiroCrewServer.members.role_admin') },
            ]}
          />
        </SettingsField>
      </div>
    </Modal>
  )
}

function AccountRow({ account, onReset }: { account: LocalAccount; onReset: () => void }) {
  const disabled = account.member?.status === 'disabled'
  return (
    <div className={`flex items-center gap-3 ${disabled ? 'opacity-60' : ''}`} data-testid="account-row">
      <MemberInitials member={{ email: account.email || account.username, name: account.member?.name ?? account.username }} size={32} />
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate text-[13px] font-semibold text-text-strong">{account.member?.name || account.username}</span>
          {account.member?.role === 'admin' && <Badge variant="aim">{i18nT('kiroCrewServer.members.role_admin')}</Badge>}
          {disabled && <Badge variant="err">{i18nT('kiroCrewServer.members.disabled')}</Badge>}
        </div>
        <div className="truncate text-[12px] text-muted">
          <span className="font-mono">{account.username}</span>
          {account.email ? ` · ${account.email}` : ''}
          {' · '}
          <span title={when(account.member?.last_seen_at)} data-testid="account-last-seen">
            {account.member?.last_seen_at ? i18nT('kiroCrewServer.members.seen', { when: ago(account.member.last_seen_at) }) : i18nT('kiroCrewServer.members.never_seen')}
          </span>
        </div>
      </div>
      <div className="hidden shrink-0 sm:block" title={when(account.password_set_at)}>
        {account.has_password
          ? <Badge variant="ok">{i18nT('kiroCrewServer.users.password_set')}</Badge>
          : <Badge variant="warn">{i18nT('kiroCrewServer.users.password_pending')}</Badge>}
      </div>
      <IconButton aria-label={i18nT('kiroCrewServer.users.reset_named', { name: account.username })} onClick={onReset} data-testid="reset-account" className="mc-touch-hit">
        <KeyRound size={14} />
      </IconButton>
    </div>
  )
}

export function UsersSection() {
  const client = useQueryClient()
  const accounts = useQuery({ queryKey: QK.accounts, queryFn: portalApi.listAccounts })
  const { confirm, confirmDialog } = useConfirm()
  const [creating, setCreating] = useState(false)
  const [link, setLink] = useState<{ title: string; body: string; link: string; expires_at: number } | null>(null)
  const reset = useMutation({
    mutationFn: (account: LocalAccount) => portalApi.resetAccount(account.member_id),
    onSuccess: (answer, account) => {
      void client.invalidateQueries({ queryKey: QK.accounts })
      setLink({ ...answer, title: i18nT('kiroCrewServer.users.reset_done_title', { name: account.username }), body: i18nT('kiroCrewServer.users.reset_done_body') })
    },
  })
  const askReset = async (account: LocalAccount) => {
    const ok = await confirm({
      title: i18nT('kiroCrewServer.users.reset_title', { name: account.username }),
      body: i18nT('kiroCrewServer.users.reset_body'),
      confirmLabel: i18nT('kiroCrewServer.users.reset'),
    })
    if (ok) reset.mutate(account)
  }
  const rows = accounts.data?.accounts ?? []
  return (
    <div className="pb-8" data-testid="settings-section">
      <PortalSettingsSection title={i18nT('kiroCrewServer.settingsNav.users')} description={i18nT('kiroCrewServer.users.body')}>
        <div className="mb-3 flex justify-end">
          <Btn primary onClick={() => setCreating(true)} data-testid="new-account"><Plus className="lucide-inline" aria-hidden="true" />{i18nT('kiroCrewServer.users.new')}</Btn>
        </div>
        {accounts.data && !accounts.data.local_login && <StatusNotice className="mb-3" message={i18nT('kiroCrewServer.users.local_off')} />}
        <ErrorNotice message={reset.isError ? errorText(reset.error, i18nT('kiroCrewServer.users.reset_failed')) : null} className="mb-3" noHandoffReason="the portal runs no agent" />
        {accounts.isPending ? <CardSkeletons count={3} /> : accounts.isError ? (
          <ErrorNotice message={errorText(accounts.error, i18nT('kiroCrewServer.users.load_failed'))} noHandoffReason="the portal runs no agent" />
        ) : rows.length === 0 ? (
          <PortalEmpty art={ART.users} title={i18nT('kiroCrewServer.users.empty_title')} body={i18nT('kiroCrewServer.users.empty_body')} />
        ) : (
          <SettingsCard>
            {rows.map(a => <AccountRow key={a.member_id} account={a} onReset={() => { void askReset(a) }} />)}
          </SettingsCard>
        )}
      </PortalSettingsSection>
      <NewAccountDialog
        open={creating}
        onClose={() => setCreating(false)}
        onCreated={answer => {
          setCreating(false)
          void client.invalidateQueries({ queryKey: QK.accounts })
          setLink({ link: answer.link, expires_at: answer.expires_at, title: i18nT('kiroCrewServer.users.created_title', { name: answer.username }), body: i18nT('kiroCrewServer.users.created_body') })
        }}
      />
      <Modal open={!!link} onClose={() => setLink(null)} title={link?.title ?? ''} maxWidth={560} footer={<Btn primary onClick={() => setLink(null)}>{i18nT('kiroCrewServer.common.done')}</Btn>}>
        <div className="flex flex-col gap-3" data-testid="password-link">
          <p className="text-[13px] text-text">{link?.body}</p>
          <CopyCommand><code>{link?.link}</code></CopyCommand>
          <p className="text-[12px] text-muted">{i18nT('kiroCrewServer.users.link_expires_at', { when: when(link?.expires_at), ago: ago(link?.expires_at) })}</p>
        </div>
      </Modal>
      {confirmDialog}
    </div>
  )
}
