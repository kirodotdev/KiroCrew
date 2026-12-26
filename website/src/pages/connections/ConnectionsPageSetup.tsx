/**
 * The one dialog for every connection that needs something from the provider
 * first. Always the same moves: create it there, paste it here, sign in. GitHub
 * also takes an access token, Slack's form comes filled in, and Google's six
 * products share one set of keys.
 *
 * Custody: a token and a client secret live in the field until they are sent, go
 * in the body of one request, and are never shown, logged or handed on again.
 */
import { useId, useState, type ReactNode, type RefObject } from 'react'
import { Link } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { Trans, useTranslation } from 'react-i18next'
import { ExternalLink } from 'lucide-react'
import AgentSpecNotRewrittenNotice from '../../components/AgentSpecNotRewrittenNotice'
import { useConfirm } from '../../components/ConfirmDialog'
import { CrewSignInSettingLink } from '../../components/CrewSignInSettingLink'
import ErrorNotice from '../../components/ErrorNotice'
import Modal from '../../components/Modal'
import SegmentedControl from '../../components/SegmentedControl'
import { OwnerOnlyNotice } from '../../components/OwnerOnly'
import { settingsPath } from '../../components/settingsPath'
import { Btn, Checkbox, ContentSkeleton, Input } from '../../components/ui'
import { ApiError } from '../../api/client'
import type { ConnectionAppManifest } from '../../api/client/connections'
import { fmtList, fmtNumber } from '../../i18n/format'
import { getProductName } from '../../i18n'
import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
import { parseErrorCode, reportForError } from '../../utils/errorReport'
import { LINE_BTN } from './ConnectionsPageCard'
import { CopyButton, CopyRows } from './ConnectionsPageCopy'
import type { ConnectionClientRow, ConnectionStatusRow } from './connectionsPageApi'
import { usesBuiltInApp } from './connectionsPageApi'
import { isGoogleEntry, leadView, productShortName, type ConnectionEntry, type ConnectionView } from './connectionsPageView'
import { GOOGLE_ENTRY_SLUG } from './connectionsLinks'
import { envName, GOOGLE_PRIVATE_APP_GUIDE, oauthClientSettingId, RUNBOOK_BASE } from './OAuthAppPanel'
import providerForms from './providerForms.json'
import { CONNECTION_PROVIDERS } from './registry'
import { useOAuthClientForm, useOAuthClientGroup } from './useOAuthClientForm'

export interface SetupRequest {
  entry: ConnectionEntry
  /** `connect`: what is missing before the first sign-in. `keys`: replace what is saved. */
  mode: 'connect' | 'keys'
  /** The way to sign in to open on, where the provider has two. */
  way?: SignInWay
  /** The one Google product whose keys differ from the ones the others share. */
  product?: string
}
type SignInWay = 'token' | 'app'

export interface SetupActions {
  /** Start the sign-in for the first slug, inside the press, and queue the rest.
   *  `before` saves what was typed; false keeps the dialog, which says why. */
  onSignIn: (slugs: string[], before: () => Promise<boolean>) => void
  onToken: (slug: string, token: string) => Promise<void>
  onClose: () => void
}

interface SetupProps {
  request: SetupRequest
  open: boolean
  views: ConnectionView[]
  /** What the dialog is called; the same while its keys are still loading. */
  title: string
  manifest?: ConnectionAppManifest
  /** The filled-in Slack form could not be read, for a reason worth saying. */
  manifestFailed: boolean
  returnFocusTo: RefObject<HTMLElement | null>
  actions: SetupActions
}

/** Where each provider lets a user create what the sign-in needs, and the words its
 *  own form uses. Data: they read the same in every language. */
interface ProviderForm { createPage: string; tokenPage?: string; tokenPick?: string; tokenExample?: string; homepage?: string; appType?: string }
const FORMS: Record<string, ProviderForm | undefined> = providerForms
/** What most people connect first; the others are one press away. */
const GOOGLE_FIRST = ['gmail', 'google-drive', 'google-calendar']

export function ConnectionSetupDialog({ request, viewsOf, manifestOf, ...rest }: Pick<SetupProps, 'manifestFailed' | 'returnFocusTo' | 'actions'> & {
  request: SetupRequest | null
  viewsOf: (entry: ConnectionEntry) => ConnectionView[]
  manifestOf: (entry: ConnectionEntry) => ConnectionAppManifest | undefined
}) {
  const { t } = useTranslation()
  // Kept through the closing animation, which still needs a title and a body.
  const [last, setLast] = useState<{ request: SetupRequest; opened: number } | null>(null)
  if (request && request !== last?.request) setLast({ request, opened: (last?.opened ?? 0) + 1 })
  if (!last) return null
  const { entry, mode, way, product } = last.request
  const views = viewsOf(entry)
  const provider = views.find(view => view.model.provider.slug === product)?.model.provider.name ?? entry.name
  const title = mode === 'connect' ? t('pages.connectionsPage.connect_provider', { provider })
    : way === 'token' ? t('pages.connectionsPage.change_token_for', { provider })
      : t('pages.connectionsPage.change_keys_for', { provider })
  return (
    <SetupLoader key={last.opened} {...rest} request={last.request} open={!!request} views={views} title={title} manifest={manifestOf(entry)} />
  )
}

/** The keys live in the client list, so the form waits for it. */
function SetupLoader(props: SetupProps) {
  const { t } = useTranslation()
  const { request, open, title, returnFocusTo, actions } = props
  const slugs = request.product ? [request.product] : request.entry.providers.map(provider => provider.slug)
  const group = useOAuthClientGroup(slugs)
  if (group.primary) return <SetupForm {...props} group={{ ...group, primary: group.primary }} />
  return (
    <Modal open={open} onClose={actions.onClose} returnFocusTo={returnFocusTo} maxWidth={560} title={title}
      footer={<Btn onClick={actions.onClose}>{t('pages.connectionsPage.cancel')}</Btn>}>
      {group.isLoading
        ? <ContentSkeleton rows={3} />
        // Nothing is typed yet, so the hand-off can lose nothing here.
        : <ErrorNotice askAgent title={t('pages.settings.connectionsPanel.load_failed')}
            message={group.error instanceof Error ? group.error.message : t('pages.connectionsPage.unknown_error')} />}
    </Modal>
  )
}

type LoadedGroup = Omit<ReturnType<typeof useOAuthClientGroup>, 'primary'> & { primary: ConnectionClientRow }

function SetupForm({ request, open, views, title, manifest, manifestFailed, returnFocusTo, group, actions }: SetupProps & { group: LoadedGroup }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const { entry, mode } = request
  const google = isGoogleEntry(entry) && !request.product
  const lead = request.product ? views.find(view => view.model.provider.slug === request.product) ?? views[0] : leadView(views)
  const { provider, status } = lead.model
  const name = request.product ? provider.name : entry.name
  const client = group.primary
  const settingSlug = google ? GOOGLE_ENTRY_SLUG : client.slug
  const forms = FORMS[provider.slug]

  // Access token or keys. Kiro Crew's own app needs no keys, so a dialog opened
  // for it is always about the token.
  const takesToken = status?.accessTokenSupported === true || status?.authKind === 'token'
  const onlyToken = usesBuiltInApp(client) || (mode === 'keys' && request.way === 'token')
  const bothWays = takesToken && !onlyToken && mode === 'connect'
  const [way, setWay] = useState<SignInWay>(request.way ?? (takesToken && mode === 'connect' ? 'token' : 'app'))
  const byToken = takesToken && (onlyToken || way === 'token')
  const [token, setToken] = useState('')
  const [tokenError, setTokenError] = useState<unknown>(null)
  const [checking, setChecking] = useState(false)

  const form = useOAuthClientForm({ client, shareWith: group.shareWith, settingSlug, onUnreached: group.setUnreached })
  // Decided when the dialog opens: a save must not make its own step vanish.
  const [asksKeys] = useState(() => mode === 'keys' || !form.configured)
  const [asksCrew] = useState(() => status?.needsCrewSignIn === true || status?.crewMintRefused === 'sign_in_off')
  const [stillOff, setStillOff] = useState(false)
  const [working, setWorking] = useState(false)

  const had = views.filter(view => view.have).map(view => view.model.provider.slug)
  const [picked, setPicked] = useState<string[]>(() => had.length > 0 ? [] : GOOGLE_FIRST)
  const picks = google && (mode === 'connect' || had.length === 0)
  const targets = !google ? [provider.slug]
    : !picks ? had
      : entry.providers.map(item => item.slug).filter(slug => picked.includes(slug) && !had.includes(slug))

  // Saving a token or keys is the owner's; signing in with saved ones is not.
  const held = useOwnerOnlyAction('saved_credentials.write') && (byToken || asksKeys)
  const idReady = form.envId || !!form.clientId.trim()
  const secretReady = form.envSecret || !!form.secret || (client.client_secret_set && !form.secretClear) || !client.confidential
  const ready = !held && (byToken ? !!token.trim()
    : (!asksKeys || (idReady && secretReady && !form.needsSecret && (mode === 'connect' || form.dirty || form.notApplied)))
      && targets.length > 0)
  const busy = checking || working || form.saving || form.removing

  /** Everything the sign-in needs, in order. False leaves the dialog open. */
  const prepare = async (): Promise<boolean> => {
    setWorking(true)
    setStillOff(false)
    try {
      if (asksKeys && !(await form.save())) return false
      if (asksCrew) {
        await queryClient.invalidateQueries({ queryKey: ['connections-status'] })
        const row = queryClient.getQueryData<Record<string, ConnectionStatusRow>>(['connections-status'])?.[provider.slug]
        if (row?.needsCrewSignIn === true || row?.crewMintRefused === 'sign_in_off') {
          setStillOff(true)
          return false
        }
      }
      actions.onClose()
      return true
    } finally {
      setWorking(false)
    }
  }
  const submit = () => {
    if (!ready || busy) return
    if (!byToken) {
      actions.onSignIn(targets, prepare)
      return
    }
    setChecking(true)
    setTokenError(null)
    actions.onToken(provider.slug, token.trim())
      .then(() => { setToken(''); actions.onClose() }, setTokenError)
      .finally(() => setChecking(false))
  }

  const { confirm, confirmDialog, confirmOpen } = useConfirm()
  const removeKeys = async () => {
    if (await confirm({
      title: t('pages.connectionsPage.remove_keys_title', { provider: name }),
      body: t('pages.connectionsPage.remove_keys_body', { provider: name }),
      confirmLabel: t('pages.connectionsPage.remove_keys'),
    })) await form.remove()
  }

  const steps: { title: string; body: ReactNode }[] = []
  if (byToken) {
    steps.push({
      title: t('pages.connectionsPage.step_create_token', { provider: name }),
      body: forms?.tokenPage && (
        <>
          <OpenPage href={forms.tokenPage} label={t('pages.connectionsPage.open_provider', { provider: name })} />
          {forms.tokenPick && <p className="mb-0 mt-2 text-[12.5px] text-muted">{t('pages.connectionsPage.token_pick', { setting: forms.tokenPick })}</p>}
        </>
      ),
    }, {
      title: t('pages.connectionsPage.step_paste_token'),
      body: (
        <>
          <Input type="password" autoComplete="off" spellCheck={false} className="w-full" disabled={held} placeholder={forms?.tokenExample}
            aria-label={t('pages.connectionsPage.provider_token', { provider: name })}
            value={token} onChange={event => { setToken(event.target.value); setTokenError(null) }} />
          {/* No hand-off: it opens the chat and drops the pasted token. */}
          {tokenError !== null && <ErrorNotice variant="inline" className="mt-2" message={tokenErrorText(tokenError, name, t)} report={reportForError(tokenError)} />}
        </>
      ),
    })
  } else {
    // First: it leaves the page, so nothing is typed yet when it is pressed.
    if (asksCrew) steps.push({
      title: t('pages.connectionsPage.step_keep_sign_in', { provider: name }),
      body: (
        <>
          <p role={stillOff ? 'alert' : undefined} className={`mb-2 mt-0 text-[13px] ${stillOff ? 'text-warn-text' : 'text-text'}`}>
            <Trans
              i18nKey="pages.connectionsPage.needs_crew_sign_in_help"
              values={{ provider: name, tab: t('settings.tabs.agent.label') }}
              components={{ settingsLink: <Link to={settingsPath({ tab: 'agent' })} className="underline hover:text-accent" /> }}
            />
          </p>
          <CrewSignInSettingLink className={LINK_BTN} />
        </>
      ),
    })
    if (picks) steps.push({
      title: t('pages.connectionsPage.step_pick'),
      body: (
        <div className="grid gap-2 sm:grid-cols-3">
          {entry.providers.map(item => {
            const taken = had.includes(item.slug)
            return (
              <label key={item.slug} className={`flex items-center gap-2 text-[13px] text-text ${taken ? 'opacity-60' : 'cursor-pointer'}`}>
                <Checkbox checked={taken || picked.includes(item.slug)} disabled={taken}
                  onChange={() => setPicked(list => list.includes(item.slug) ? list.filter(slug => slug !== item.slug) : [...list, item.slug])} />
                <span data-i18n-opaque="">{productShortName(item)}</span>
              </label>
            )
          })}
        </div>
      ),
    })
    if (asksKeys) steps.push(
      createStep(),
      {
        title: t('pages.connectionsPage.step_paste_keys'),
        body: (
          <div data-setting-id={oauthClientSettingId(settingSlug)} data-setting-label={t('pages.settings.connectionsPanel.oauth_app')}>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label={t('pages.settings.connectionsPanel.client_id')}
                note={form.envId ? t('pages.settings.connectionsPanel.set_by_environment', { name: envName(client.slug, 'CLIENT_ID') }) : ''}>
                {id => <Input id={id} className="w-full" autoComplete="off" spellCheck={false} disabled={form.envId || held}
                  value={form.clientId} onChange={event => form.setClientId(event.target.value)} />}
              </Field>
              <Field label={t('pages.settings.connectionsPanel.client_secret')}
                note={form.envSecret ? t('pages.settings.connectionsPanel.set_by_environment', { name: envName(client.slug, 'CLIENT_SECRET') }) : ''}>
                {id => <Input id={id} key={form.formKey} className="w-full" type="password" autoComplete="new-password" disabled={form.envSecret || held}
                  placeholder={form.envSecret || client.client_secret_set ? t('pages.connectionsPage.secret_saved') : ''}
                  value={form.secret} onChange={event => form.setSecret(event.target.value)} />}
              </Field>
            </div>
            {form.needsSecret && <p className="mb-0 mt-2 text-[12.5px] text-muted">{t('pages.settings.connectionsPanel.share_google_needs_secret')}</p>}
            {mode === 'keys' && form.removable && (
              <Btn className={`${LINE_BTN} mt-3 text-danger-text`} disabled={busy || held} onClick={() => { void removeKeys() }}>
                {t('pages.connectionsPage.remove_keys')}
              </Btn>
            )}
          </div>
        ),
      },
    )
  }

  /** What the user creates at the provider, with every value its form asks for. */
  function createStep(): { title: string; body: ReactNode } {
    if (google || request.product) {
      const rows = group.clients.filter(row => mode === 'keys' || picked.includes(row.slug) || had.includes(row.slug))
      return {
        title: t('pages.connectionsPage.step_create_google'),
        body: (
          <div className="flex flex-wrap gap-2">
            <OpenPage href={GOOGLE_PRIVATE_APP_GUIDE} label={t('pages.connectionsPage.open_guide')} />
            <CopyButton label={t('pages.connectionsPage.copy_addresses', { count: rows.length })}
              value={rows.map(row => row.redirect_uri).join('\n')} disabled={rows.length === 0} />
          </div>
        ),
      }
    }
    const open = t('pages.connectionsPage.open_provider', { provider: name })
    if (provider.slug === 'slack' && manifest) return {
      title: t('pages.connectionsPage.step_create_app', { provider: name }),
      body: (
        <>
          <p className="mb-2 mt-0 text-[13px] text-text">{t('pages.connectionsPage.slack_filled_in')}</p>
          <div className="flex flex-wrap gap-2">
            {/* The gateway builds this link; only a web address may become one. */}
            <OpenPage href={manifest.create_url.startsWith('https://') ? manifest.create_url : providerForms.slack.createPage} label={open} />
            <CopyButton label={t('pages.connectionsPage.copy_app_manifest')} value={manifest.manifest} />
          </div>
        </>
      ),
    }
    const asana = provider.slug === 'asana'
    return {
      title: asana ? t('pages.connectionsPage.step_create_asana') : provider.slug === 'github'
        ? t('pages.connectionsPage.step_create_oauth_app', { provider: name })
        : t('pages.connectionsPage.step_create_app', { provider: name }),
      body: (
        <>
          {/* No hand-off: keys typed below may not be saved. */}
          {provider.slug === 'slack' && manifestFailed && <ErrorNotice variant="inline" className="mb-2" message={t('pages.connectionsPage.slack_form_failed')} />}
          <CopyRows rows={[
            { label: t('pages.connectionsPage.row_name'), value: getProductName() },
            ...(forms?.appType ? [{ label: t('pages.connectionsPage.row_app_type'), value: forms.appType }] : []),
            ...(forms?.homepage ? [{ label: t('pages.connectionsPage.row_homepage'), value: forms.homepage }] : []),
            { label: provider.slug === 'github' ? t('pages.connectionsPage.row_callback') : t('pages.connectionsPage.row_redirect'), value: client.redirect_uri },
          ]} />
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
            {forms && <OpenPage href={forms.createPage} label={open} />}
            {client.registration_guide && (
              <a href={`${RUNBOOK_BASE}${client.registration_guide}`} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-[13px] text-accent hover:underline">
                {t('pages.connectionsPage.open_guide')} <ExternalLink className="lucide-inline" aria-hidden="true" />
              </a>
            )}
          </div>
        </>
      ),
    }
  }

  return (
    <Modal
      open={open}
      onClose={actions.onClose}
      returnFocusTo={returnFocusTo}
      title={title}
      maxWidth={560}
      deferInitialFocus
      // A graze of the backdrop must not cost a pasted token or secret.
      guardAccidentalDismiss={!!token || form.dirty}
      dismissDisabled={busy}
      interactionDisabled={confirmOpen}
      footer={(
        <>
          <Btn onClick={actions.onClose} disabled={busy}>{t('pages.connectionsPage.cancel')}</Btn>
          <Btn primary onClick={submit} busy={busy} disabled={!ready && !busy}>
            {byToken ? t('pages.connectionsPage.connect')
              : asksKeys ? t('pages.connectionsPage.save_and_sign_in') : t('pages.connectionsPage.sign_in')}
          </Btn>
        </>
      )}
    >
      {held && <OwnerOnlyNotice />}
      {bothWays && (
        <div className="mb-5">
          <SegmentedControl<SignInWay> ariaLabel={t('pages.connectionsPage.how_to_connect')} value={way} onChange={setWay} layoutId="connection-sign-in-way" collapse={false} wrap="hug"
            segments={[
              { key: 'token', label: t('pages.connectionsPage.way_token') },
              { key: 'app', label: t('pages.settings.connectionsPanel.oauth_app') },
            ]} />
        </div>
      )}
      {steps.map((step, index) => <Step key={step.title} n={index + 1} title={step.title}>{step.body}</Step>)}
      {/* No hand-off: it opens the chat and drops the typed keys. */}
      {!byToken && form.error && (
        <ErrorNotice
          className="mt-3"
          title={form.partialFailed
            ? t('pages.settings.connectionsPanel.share_google_partial_title', {
                products: fmtList(form.partialFailed.map(slug => CONNECTION_PROVIDERS.find(item => item.slug === slug)?.name ?? slug), { style: 'narrow' }),
              })
            : t('pages.connectionsPage.keys_not_saved')}
          message={form.partialFailed ? t('pages.settings.connectionsPanel.share_google_partial', { provider: provider.name }) : form.error}
        />
      )}
      {!byToken && form.notApplied && <AgentSpecNotRewrittenNotice askAgent={false} className="mt-3" />}
      {confirmDialog}
    </Modal>
  )
}

/** The gateway's reason, as the one thing to do next. */
function tokenErrorText(error: unknown, provider: string, t: ReturnType<typeof useTranslation>['t']): string {
  switch (error instanceof ApiError ? parseErrorCode(error.body) : undefined) {
    case 'invalid_token': return t('pages.connectionsPage.token_invalid', { provider })
    case 'unreachable': return t('pages.connectionsPage.token_unreachable', { provider })
    case 'not_supported': return t('pages.connectionsPage.token_not_supported', { provider })
    case 'blocked_by_policy': return t('pages.connectionsPage.token_blocked')
    default: return t('pages.connectionsPage.action_failed', { error: error instanceof Error ? error.message : t('pages.connectionsPage.unknown_error') })
  }
}

function Step({ n, title, children }: { n: number; title: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="flex gap-3 pb-5 last:pb-0">
      <span aria-hidden="true" className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-accent-subtle text-[12px] font-semibold text-accent">{fmtNumber(n)}</span>
      <div className="min-w-0 flex-1">
        <h3 className="mb-2 mt-0 text-[14px] font-semibold leading-6 text-text-strong">{title}</h3>
        {children}
      </div>
    </section>
  )
}

function Field({ label, note, children }: { label: string; note: string; children: (id: string) => ReactNode }) {
  const id = useId()
  return (
    <div className="min-w-0">
      <label htmlFor={id} className="mb-1 block text-[13px] font-medium text-text-strong">{label}</label>
      {children(id)}
      {note && <p className="mb-0 mt-1 text-[12px] text-muted">{note}</p>}
    </div>
  )
}

/** A link that looks like the button it stands in for: it leaves the page. */
const LINK_BTN = 'inline-flex items-center gap-1.5 rounded-md border border-border px-2.5 py-1 text-[13px] text-text transition-colors hover:border-border-strong hover:bg-bg-hover hover:text-text-strong focus-ring'

function OpenPage({ href, label }: { href: string; label: string }) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" className={LINK_BTN}>
      <ExternalLink size={13} aria-hidden="true" /> {label}
    </a>
  )
}
