/**
 * API tokens: what the person's scripts and the desktop and mobile apps sign
 * in to this server with.
 */
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { KeyRound, Plus, Trash2 } from 'lucide-react'
import { CopyCommand } from '../../components/agentHarness/CopyCommand'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import Modal from '../../components/Modal'
import { SettingsCard, SettingsField, SettingsSection } from '../../components/settings'
import { useConfirm } from '../../components/ConfirmDialog'
import { Btn, CardFrameContext, ContentSkeleton, IconButton, Input } from '../../components/ui'
import { ART, PortalPageHeader } from '../art'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import { ago, when } from '../time'
import type { ApiToken } from '../types'

function TokenRow({ token, onRevoke }: { token: ApiToken; onRevoke: () => void }) {
  const lastUsed = token.last_used_at ? i18nT('kiroCrewServer.keys.token_used', { when: ago(token.last_used_at) }) : i18nT('kiroCrewServer.keys.token_never_used')
  return (
    <div className="flex items-center gap-3" data-testid="token-row">
      <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-bg-elevated text-muted"><KeyRound size={15} aria-hidden="true" /></span>
      <div className="min-w-0 flex-1">
        <div className="truncate text-[13px] font-semibold text-text-strong">{token.name}</div>
        <div className="truncate text-[12px] text-muted" title={when(token.created_at)}>
          {i18nT('kiroCrewServer.keys.token_meta', { created: ago(token.created_at), used: lastUsed })}
        </div>
      </div>
      <IconButton aria-label={i18nT('kiroCrewServer.keys.revoke_named', { name: token.name })} onClick={onRevoke} className="mc-touch-hit">
        <Trash2 size={14} />
      </IconButton>
    </div>
  )
}

export function KeysPage() {
  const client = useQueryClient()
  const tokens = useQuery({ queryKey: QK.tokens, queryFn: portalApi.listTokens })
  const { confirm, confirmDialog } = useConfirm()
  const [creating, setCreating] = useState(false)
  const [name, setName] = useState('')
  const [secret, setSecret] = useState<{ name: string; secret: string } | null>(null)
  const create = useMutation({
    mutationFn: () => portalApi.createToken(name.trim()),
    onSuccess: answer => {
      setCreating(false)
      setName('')
      setSecret({ name: answer.token.name, secret: answer.secret })
      void client.invalidateQueries({ queryKey: QK.tokens })
    },
  })
  const revoke = useMutation({
    mutationFn: (token: ApiToken) => portalApi.revokeToken(token.id),
    onSuccess: (_void, token) => {
      void client.invalidateQueries({ queryKey: QK.tokens })
      notify(i18nT('kiroCrewServer.keys.revoked', { name: token.name }))
    },
  })
  const askRevoke = async (token: ApiToken) => {
    const ok = await confirm({
      title: i18nT('kiroCrewServer.keys.revoke_title', { name: token.name }),
      body: i18nT('kiroCrewServer.keys.revoke_body'),
      confirmLabel: i18nT('kiroCrewServer.keys.revoke'),
    })
    if (ok) revoke.mutate(token)
  }

  const newToken = (
    <Btn primary onClick={() => setCreating(true)} data-testid="new-token">
      <Plus className="lucide-inline" aria-hidden="true" />
      {i18nT('kiroCrewServer.keys.new_token')}
    </Btn>
  )

  return (
    <div className="min-h-0 flex-1 overflow-y-auto pb-8" data-testid="keys-page">
      <PortalPageHeader art={ART.keys} title={i18nT('kiroCrewServer.keys.title')} subtitle={i18nT('kiroCrewServer.keys.subtitle')} />
      <div className="px-4 md:px-2">
        <CardFrameContext.Provider value="grouped">
          <SettingsSection
            title={i18nT('kiroCrewServer.keys.tokens_section')}
            description={i18nT('kiroCrewServer.keys.explain_tokens')}
            action={(tokens.data?.length ?? 0) > 0 ? newToken : undefined}
          >
            <ErrorNotice message={revoke.isError ? errorText(revoke.error, i18nT('kiroCrewServer.keys.revoke_failed')) : null} className="mb-2" noHandoffReason="the portal runs no agent" />
            {tokens.isPending ? <ContentSkeleton rows={2} /> : tokens.isError ? (
              <ErrorNotice message={errorText(tokens.error, i18nT('kiroCrewServer.keys.tokens_load_failed'))} noHandoffReason="the portal runs no agent" />
            ) : (tokens.data?.length ?? 0) === 0 ? (
              // The empty list carries its own way out, so the button is not left
              // floating above a card that says there is nothing here.
              <SettingsCard>
                <div className="flex flex-wrap items-center justify-between gap-3" data-testid="tokens-empty">
                  <div className="text-[13px] text-muted">{i18nT('kiroCrewServer.keys.no_tokens')}</div>
                  {newToken}
                </div>
              </SettingsCard>
            ) : (
              <SettingsCard>
                {tokens.data!.map(t => <TokenRow key={t.id} token={t} onRevoke={() => { void askRevoke(t) }} />)}
              </SettingsCard>
            )}
          </SettingsSection>
        </CardFrameContext.Provider>
      </div>
      <Modal
        deferInitialFocus
        open={creating}
        onClose={() => setCreating(false)}
        title={i18nT('kiroCrewServer.keys.new_token')}
        maxWidth={460}
        footer={(
          <>
            <Btn onClick={() => setCreating(false)}>{i18nT('kiroCrewServer.common.cancel')}</Btn>
            <Btn primary busy={create.isPending} disabled={!name.trim() || create.isPending} onClick={() => create.mutate()} data-testid="create-token">{i18nT('kiroCrewServer.keys.create_token')}</Btn>
          </>
        )}
      >
        <form className="flex flex-col gap-3" onSubmit={e => { e.preventDefault(); if (name.trim()) create.mutate() }}>
          {/* No hand-off: the dialog holds the name being typed. */}
          <ErrorNotice message={create.isError ? errorText(create.error, i18nT('kiroCrewServer.keys.create_failed')) : null} noHandoffReason="unsaved token name" />
          <SettingsField /* no-config-key: a Kiro Crew Server setting, not a gateway config path */ label={i18nT('kiroCrewServer.keys.token_name')} description={i18nT('kiroCrewServer.keys.token_name_hint')} controlId="pcs-token-name">
            <Input id="pcs-token-name" value={name} onChange={e => setName(e.target.value)} autoFocus maxLength={80} />
          </SettingsField>
        </form>
      </Modal>
      <Modal
        open={!!secret}
        onClose={() => setSecret(null)}
        title={i18nT('kiroCrewServer.keys.token_created', { name: secret?.name ?? '' })}
        maxWidth={520}
        footer={<Btn primary onClick={() => setSecret(null)}>{i18nT('kiroCrewServer.common.done')}</Btn>}
      >
        <div className="flex flex-col gap-3" data-testid="token-secret">
          <StatusNotice message={i18nT('kiroCrewServer.keys.token_once')} />
          <CopyCommand><code>{secret?.secret}</code></CopyCommand>
        </div>
      </Modal>
      {confirmDialog}
    </div>
  )
}
