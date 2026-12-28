// The OAuth app part of a Connections card: the operator's OAuth client for a
// provider whose remote MCP server refuses dynamic client registration (GitHub,
// Asana, ...). It opens in place on that provider's card in Settings →
// Connections; the Google entry has one for all six Google products.
//
// It is the single place a registration runbook points to ("enter the
// credentials under Settings → Connections → <Provider>"), so it carries everything that runbook's last step
// needs: the exact redirect URI to copy into the vendor console, the Client ID
// field, the Client secret field, where the stored halves came from (dashboard
// vs environment) and a link back to the runbook itself.
//
// Custody, for the reviewer: the client id is public and lives in config.json;
// the secret goes to the encrypted vault through PUT /api/connections/oauth-clients
// and is only ever reported back as a boolean. Neither half is a user's OAuth
// grant -- that stays with kiro-cli, unchanged.
import { OwnerOnlyNotice } from '../../components/OwnerOnly'
import { useEffect, useRef, useState } from 'react'
import { BookOpen, Check, Copy, Lock, Terminal, Trash2 } from 'lucide-react'
import { SettingsInput, SettingsToggle } from '../../components/settings'
import { SecretField } from '../../components/SecretField'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import AgentSpecNotRewrittenNotice from '../../components/AgentSpecNotRewrittenNotice'
import type { ConnectionOAuthClient } from '../../api/client'
import { copyToClipboard } from '../../utils/clipboard'
import { i18nT } from '../../i18n/t'
import { fmtList } from '../../i18n/format'
import { CONNECTION_PROVIDERS } from './registry'
import { OAUTH_CLIENTS_QUERY_KEY } from './connectionsLinks'
import { useOAuthClientForm, useOAuthClientGroup, type UnreachedProducts } from './useOAuthClientForm'
import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'

export { OAUTH_CLIENTS_QUERY_KEY }
export {
  OAuthClientWrittenContext, OAuthDraftsContext, OAuthDraftValuesContext, OAuthNotAppliedContext,
} from './useOAuthClientForm'
export type { OAuthDraftValues, OAuthDraftValueStore } from './useOAuthClientForm'

/** Repository docs are the runbook's home; the link resolves against main. */
export const RUNBOOK_BASE = 'https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/'

/** The Google entry's setup scripts and private-app guide, on main. */
const GOOGLE_SETUP_SCRIPT = 'https://github.com/kirodotdev/KiroCrew/blob/main/scripts/google-oauth-setup'
export const GOOGLE_PRIVATE_APP_GUIDE = `${RUNBOOK_BASE}oauth-app-registration/google.md`

/** `[data-setting-id]` the settings search entry for one card waits for. */
export function oauthClientSettingId(slug: string): string {
  return `connections-oauth-client-${slug}`
}

export function envName(slug: string, half: 'CLIENT_ID' | 'CLIENT_SECRET'): string {
  return `KIROCREW_CONNECTIONS_${slug.toUpperCase().replace(/-/g, '_')}_${half}`
}

function CopyRedirectUri({ value }: { value: string }) {
  const [copied, setCopied] = useState(false)
  const [copyFailed, setCopyFailed] = useState(false)
  useEffect(() => {
    if (!copied) return
    const timer = window.setTimeout(() => setCopied(false), 1500)
    return () => window.clearTimeout(timer)
  }, [copied])
  const copy = async () => {
    // `copyToClipboard` answers false when both the async API and the
    // execCommand fallback refuse (a non-secure context, a denied permission);
    // a rejection is the same outcome. Neither may read as "Copied".
    let ok = false
    try {
      ok = await copyToClipboard(value)
    } catch {
      ok = false
    }
    setCopyFailed(!ok)
    setCopied(ok)
  }
  return (
    <div className="space-y-1.5">
      <div className="flex items-center gap-2">
        <code className="min-w-0 flex-1 truncate rounded border border-border bg-bg px-2 py-1 text-[12px] text-text" title={value}>
          {value}
        </code>
        <Btn
          onClick={() => { void copy() }}
          aria-label={i18nT('pages.settings.connectionsPanel.copy_redirect_uri')}
        >
          {copied ? <Check className="w-3.5 h-3.5" aria-hidden="true" /> : <Copy className="w-3.5 h-3.5" aria-hidden="true" />}
          {copied ? i18nT('pages.settings.connectionsPanel.copied') : i18nT('pages.settings.connectionsPanel.copy')}
        </Btn>
      </div>
      {/* No hand-off: this sits inside the card whose Client ID and Client
          secret drafts may be typed but unsaved; the hand-off would unmount
          them. The URI is right there to select by hand. */}
      {copyFailed && (
        <ErrorNotice
          variant="inline"
          message={i18nT('pages.settings.connectionsPanel.copy_failed')}
          onDismiss={() => setCopyFailed(false)}
        />
      )}
    </div>
  )
}

function productName(slug: string): string {
  return CONNECTION_PROVIDERS.find(p => p.slug === slug)?.name ?? slug
}

interface RedirectRow { slug: string; name: string; uri: string }

function ClientCard({ client, readOnly, held, shareWith, settingSlug, redirects, onUnreached = () => {} }: {
  client: ConnectionOAuthClient
  readOnly: boolean
  /** Only the Crew's owner writes these; a teammate reads them. */
  held: boolean
  shareWith: ConnectionOAuthClient[]
  /** Slugs a shared Save or Remove has not reached yet; the panel keeps them in the group. */
  onUnreached?: (products: UnreachedProducts) => void
  /** The settings search id this part answers to (`google` for the Google entry). */
  settingSlug: string
  /** Every product's redirect URI for the Google entry; one row otherwise. */
  redirects: RedirectRow[]
}) {
  const provider = CONNECTION_PROVIDERS.find(p => p.slug === client.slug)
  const google = redirects.length > 1
  // The Google entry's one part speaks for every Google product, not the first.
  const name = google ? i18nT('pages.connectionsPage.google_entry_name') : provider?.name ?? client.slug
  const form = useOAuthClientForm({ client, shareWith, settingSlug, onUnreached })
  const { clientId, setClientId, secret, setSecret, secretClear, setSecretClear, formKey, envId, envSecret, configured } = form
  const [removeConfirm, setRemoveConfirm] = useState(false)
  const removeCancelRef = useRef<HTMLButtonElement>(null)
  // Focus lands on Cancel when the delete arms, so a stray second press backs out.
  useEffect(() => { if (removeConfirm) removeCancelRef.current?.focus() }, [removeConfirm])

  // Labels held in variables on purpose: the settings index skips them, so a
  // generic "Client ID" entry cannot highlight a field inside a closed card.
  // settingsManual.ts indexes each provider's OAuth app, and that highlight
  // opens the card first.
  const clientIdLabel = i18nT('pages.settings.connectionsPanel.client_id')
  const clientSecretLabel = i18nT('pages.settings.connectionsPanel.client_secret')
  const secretDescription = client.confidential
    ? i18nT('pages.settings.connectionsPanel.client_secret_required', { provider: name })
    : i18nT('pages.settings.connectionsPanel.client_secret_optional', { provider: name })

  return (
    <>
      {/* `data-setting-label` is the anchor the settings search registry's manual
          entry for this part (settingsManual.ts, labelKey oauth_app + the provider
          name as suffix) resolves to; `data-setting-id` is what a search hit or an
          old OAuth Apps link waits for once the card has opened this part. */}
      <div
        data-setting-id={oauthClientSettingId(settingSlug)}
        data-setting-label={i18nT('pages.settings.connectionsPanel.oauth_app')}
        className="space-y-3"
      >
        <div className="flex items-center justify-between gap-3">
          <h4 className="m-0 text-[13px] font-semibold text-text-strong">{i18nT('pages.settings.connectionsPanel.oauth_app')}</h4>
          <span className={`inline-flex items-center gap-1 text-[11px] font-medium ${configured ? 'text-ok' : 'text-muted'}`}>
            {configured ? <Check className="w-3.5 h-3.5" aria-hidden="true" /> : <Lock className="w-3.5 h-3.5" aria-hidden="true" />}
            {configured
              ? i18nT('pages.settings.connectionsPanel.configured')
              : i18nT('pages.settings.connectionsPanel.not_configured')}
          </span>
        </div>
        {/* The guide links are the next step; the heading already says what
            this part holds. */}
        <p className="m-0 flex flex-wrap gap-x-3 text-[12.5px] text-muted">
          {google ? (
            <>
              <a href={GOOGLE_PRIVATE_APP_GUIDE} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-accent hover:underline">
                <BookOpen className="w-3.5 h-3.5" aria-hidden="true" />
                {i18nT('pages.connectionsPage.google_private_app_guide')}
              </a>
              {/* The PowerShell twin on Windows, the shell script elsewhere. */}
              <a
                href={`${GOOGLE_SETUP_SCRIPT}${typeof navigator !== 'undefined' && /Win/.test(navigator.platform) ? '.ps1' : '.sh'}`}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-accent hover:underline"
              >
                <Terminal className="w-3.5 h-3.5" aria-hidden="true" />
                {i18nT('pages.connectionsPage.google_setup_script')}
              </a>
            </>
          ) : (
            <a
              href={`${RUNBOOK_BASE}${client.registration_guide}`}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 text-accent hover:underline"
            >
              <BookOpen className="w-3.5 h-3.5" aria-hidden="true" />
              {i18nT('pages.settings.connectionsPanel.open_runbook', { provider: name })}
            </a>
          )}
        </p>

        <div className="space-y-1">
          <div className="text-[12px] font-medium text-text">
            {google ? i18nT('pages.connectionsPage.google_redirect_uris') : i18nT('pages.settings.connectionsPanel.redirect_uri')}
          </div>
          {redirects.map(row => (
            <div key={row.slug} className="min-w-0">
              {google && <div className="text-[11.5px] text-muted">{row.name}</div>}
              <CopyRedirectUri value={row.uri} />
            </div>
          ))}
          <p className="m-0 text-[11.5px] text-muted">{i18nT('pages.settings.connectionsPanel.redirect_uri_help')}</p>
        </div>

        {/* Only the writes: a teammate still copies the redirect URI above. */}
        <fieldset role="presentation" disabled={held} className="m-0 min-w-0 space-y-3 border-0 p-0">
        <SettingsInput
          label={clientIdLabel}
          description={envId
            ? i18nT('pages.settings.connectionsPanel.set_by_environment', { name: envName(client.slug, 'CLIENT_ID') })
            : undefined}
          hint={envId ? undefined : i18nT('pages.settings.connectionsPanel.client_id_help')}
          value={clientId}
          onChange={setClientId}
          placeholder={i18nT('pages.settings.connectionsPanel.client_id_placeholder')}
          disabled={readOnly || envId}
        />

        {envSecret ? (
          // Not a SecretField: its read-only mode explains a REMOTE session, and
          // this half is read-only for a different reason -- the environment
          // owns it. A disabled masked input with the env-var note says that.
          <SettingsInput
            label={clientSecretLabel}
            description={i18nT('pages.settings.connectionsPanel.set_by_environment', { name: envName(client.slug, 'CLIENT_SECRET') })}
            value="••••••••"
            onChange={() => {}}
            disabled
          />
        ) : (
          <SecretField
            key={`secret-${formKey}`}
            label={clientSecretLabel}
            description={secretDescription}
            placeholder={i18nT('pages.settings.connectionsPanel.client_secret_placeholder')}
            isSet={client.client_secret_set}
            preview="••••••••"
            readOnly={readOnly}
            // A secret still pending (typed during a save) stays in the editor,
            // even once the refetch reports a stored secret.
            editing={secret ? true : undefined}
            value={secret}
            onChange={setSecret}
            cleared={secretClear}
            onClearedChange={setSecretClear}
          />
        )}

        {!readOnly && shareWith.length > 0 && (
          <SettingsToggle
            label={i18nT('pages.settings.connectionsPanel.share_google', { products: fmtList(shareWith.map(p => CONNECTION_PROVIDERS.find(c => c.slug === p.slug)?.name ?? p.slug), { style: 'narrow' }) })}
            hint={i18nT('pages.settings.connectionsPanel.share_google_help')}
            checked={form.shareAll}
            onChange={form.setShareAll}
          />
        )}

        {/* No hand-off: the hand-off navigates to chat and unmounts this card,
            destroying the client id and secret the operator has typed but not
            yet saved (a save failure is exactly when those drafts still exist). */}
        {form.error && (
          <ErrorNotice
            title={form.partialFailed
              ? i18nT('pages.settings.connectionsPanel.share_google_partial_title', { products: fmtList(form.partialFailed.map(productName), { style: 'narrow' }) })
              : i18nT('pages.settings.connectionsPanel.save_failed')}
            message={form.partialFailed
              // The product the save landed on, not the entry's "Google".
              ? i18nT('pages.settings.connectionsPanel.share_google_partial', { provider: provider?.name ?? client.slug })
              : form.error}
          />
        )}
        {/* Same reason, no hand-off: it would unmount the card's unsaved drafts. */}
        {form.notApplied && <AgentSpecNotRewrittenNotice askAgent={false} />}

        {!readOnly && (
          <div className="flex items-center justify-between gap-2">
            {removeConfirm ? (
              // Same arming pattern as the Secrets panel: the delete is armed by
              // the first press and fired by a danger-styled second one, with the
              // consequence spelled out in between -- the secret is unrecoverable
              // in-app and a working connection stops until re-entered.
              <div className="flex flex-wrap items-center gap-2" role="group" aria-label={i18nT('pages.settings.connectionsPanel.remove_client', { provider: name })}>
                <span className="text-[13px] text-warn">
                  {i18nT('pages.settings.connectionsPanel.remove_confirm', { provider: name })}
                </span>
                {/* Not while a shared Save is still writing: its later PUTs would
                    recreate the clients this Remove just deleted. */}
                <Btn danger onClick={() => { void form.remove().then(removed => { if (removed) setRemoveConfirm(false) }) }} disabled={form.removing || form.saving}>
                  {i18nT('pages.settings.connectionsPanel.remove_confirm_action')}
                </Btn>
                <Btn ref={removeCancelRef} onClick={() => setRemoveConfirm(false)} disabled={form.removing}>
                  {i18nT('pages.settings.connectionsPanel.cancel')}
                </Btn>
              </div>
            ) : (
              <Btn
                onClick={() => setRemoveConfirm(true)}
                disabled={form.removing || form.saving || !form.removable}
                aria-label={i18nT('pages.settings.connectionsPanel.remove_client', { provider: name })}
              >
                <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
                {i18nT('pages.settings.connectionsPanel.remove')}
              </Btn>
            )}
            {/* Hidden while the removal is armed: one destructive question, two
                answers -- a third action in the same row is the one a hurried
                reader presses by mistake. */}
            {!removeConfirm && (
              <div className="flex items-center gap-2">
                {form.needsSecret && <span className="text-[12px] text-muted">{i18nT('pages.settings.connectionsPanel.share_google_needs_secret')}</span>}
                <Btn primary onClick={() => { void form.save() }} disabled={!form.dirty || form.needsSecret || form.saving}>
                  {form.saving ? i18nT('pages.settings.connectionsPanel.saving') : i18nT('pages.settings.connectionsPanel.save')}
                </Btn>
              </div>
            )}
          </div>
        )}
        </fieldset>
      </div>
    </>
  )
}

/**
 * The OAuth app part for `slugs`: one provider, or the six Google products,
 * which share one form (a save fills every product unless the person opts out)
 * and list every product's redirect URI.
 */
export function OAuthAppPanel({ slugs, settingSlug, readOnly = false }: { slugs: string[]; settingSlug: string; readOnly?: boolean }) {
  const { loaded, isLoading, error, clients, primary, shareWith, own, setUnreached } = useOAuthClientGroup(slugs)
  const held = useOwnerOnlyAction('saved_credentials.write')
  if (error && !loaded) {
    // A first-load failure: nothing is typed yet, so the hand-off can destroy
    // nothing and the agent is the right next step.
    return (
      <ErrorNotice
        title={i18nT('pages.settings.connectionsPanel.load_failed')}
        message={error instanceof Error ? error.message : String(error)}
        askAgent
      />
    )
  }
  if (isLoading) return <p className="m-0 text-[12.5px] text-muted">{i18nT('pages.settings.connectionsPanel.loading')}</p>
  if (!primary) return <p className="m-0 text-[12.5px] text-muted">{i18nT('pages.settings.connectionsPanel.none')}</p>
  // A failed REFETCH keeps the cached list and the form, so drafts survive;
  // the notice has no hand-off, which would navigate away from them.
  const refetchError = error ? (
    <ErrorNotice
      title={i18nT('pages.settings.connectionsPanel.load_failed')}
      message={error instanceof Error ? error.message : String(error)}
      className="mb-3"
    />
  ) : null
  return (
    <>
    {held && <OwnerOnlyNotice />}
    {refetchError}
    <ClientCard
      key={primary.slug}
      client={primary}
      readOnly={readOnly}
      held={held}
      shareWith={shareWith}
      onUnreached={setUnreached}
      settingSlug={settingSlug}
      redirects={clients.map(c => ({
        slug: c.slug,
        name: CONNECTION_PROVIDERS.find(p => p.slug === c.slug)?.name ?? c.slug,
        uri: c.redirect_uri,
      }))}
    />
    {/* A Google product with one half set by the environment cannot take the
        shared save (it would pair a stored half with the environment's), and
        one holding a different stored client must not be overwritten by it.
        Each keeps its own form here; an environment's half is shown read-only
        and never written. */}
    {own.map(c => (
      <div key={c.slug} className="mt-4 border-t border-border pt-4">
        <div className="mb-2 text-[12px] font-medium text-text">{productName(c.slug)}</div>
        <ClientCard
          client={c}
          readOnly={readOnly}
          held={held}
          shareWith={[]}
          settingSlug={c.slug}
          redirects={[{ slug: c.slug, name: CONNECTION_PROVIDERS.find(p => p.slug === c.slug)?.name ?? c.slug, uri: c.redirect_uri }]}
        />
      </div>
    ))}
    </>
  )
}
