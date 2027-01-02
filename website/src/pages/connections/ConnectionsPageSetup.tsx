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
import { useTranslation } from 'react-i18next'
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
import { isGoogleEntry, leadView, productShortName, PROVIDER_FORMS, type ConnectionEntry, type ConnectionView } from './connectionsPageView'
import { GOOGLE_ENTRY_SLUG } from './connectionsLinks'
import { envName, GOOGLE_PRIVATE_APP_GUIDE, oauthClientSettingId, RUNBOOK_BASE } from './OAuthAppPanel'
import { CONNECTION_PROVIDERS } from './registry'
import type { SetupSaved } from './useConnectionsPageActions'
import { useOAuthClientForm, useOAuthClientGroup } from './useOAuthClientForm'

export interface SetupRequest {
  entry: ConnectionEntry
  /** `connect`: what is missing before the first sign-in. `keys`: replace what is saved. */
  mode: 'connect' | 'keys'
  /** The way to sign in to open on, where the provider has two. */
  way?: SignInWay
  /** The one Google product whose keys differ from the ones the others share. */
  product?: string
  /** The one Google product to sign in to: nothing to pick. The keys asked for are the
   *  shared ones, or its own where it has any. */
  only?: string
}
type SignInWay = 'token' | 'app'

export interface SetupActions {
  /** Start the sign-in for the first slug, inside the press, and queue the rest.
   *  `before` saves what was typed; `failed` keeps the dialog, which says why. */
  onSignIn: (slugs: string[], before: () => Promise<SetupSaved>) => void
  onToken: (slug: string, token: string) => Promise<void>
  /** Open the keys of one Google product that has its own. */
  onProductKeys: (slug: string) => void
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
  const { entry, mode, way, product, only } = last.request
  const views = viewsOf(entry)
  const provider = views.find(view => view.model.provider.slug === (product ?? only))?.model.provider.name ?? entry.name
  const title = mode === 'connect' ? t('pages.connectionsPage.connect_provider', { provider })
    : way === 'token' ? t('pages.connectionsPage.change_token_for', { provider })
      : t('pages.connectionsPage.change_keys_for', { provider })
  return (
    <SetupLoader key={last.opened} {...rest} request={last.request} open={!!request} views={views} title={title} manifest={manifestOf(entry)} />
  )
}

/** The keys live in the client list, so the form waits for it. Google's waits for the
 *  list as it is at this opening: an older one can count a product that has its own keys
 *  by now among those that share, and Remove would delete them. It is used once, because
 *  saving one pair for all must not swap the form in the middle of it. */
function SetupLoader(props: SetupProps) {
  const { t } = useTranslation()
  const { open, title, returnFocusTo, actions } = props
  const [request, setRequest] = useState(props.request)
  const [chosen, setChosen] = useState(!isGoogleEntry(props.request.entry))
  const slugs = request.product ? [request.product] : request.entry.providers.map(provider => provider.slug)
  const group = useOAuthClientGroup(slugs, true)
  if (!chosen && group.loaded && !group.isFetching && !group.error) {
    setChosen(true)
    if (request.only && group.own.some(client => client.slug === request.only)) setRequest({ ...request, product: request.only })
  }
  if (chosen && group.primary) return <SetupForm {...props} request={request} group={{ ...group, primary: group.primary }} />
  return (
    <Modal open={open} onClose={actions.onClose} returnFocusTo={returnFocusTo} maxWidth={560} title={title}
      footer={<Btn onClick={actions.onClose}>{t('pages.connectionsPage.cancel')}</Btn>}>
      {group.isFetching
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
  const named = request.product ?? request.only
  const lead = views.find(view => view.model.provider.slug === named) ?? (named ? views[0] : leadView(views))
  const { provider, status } = lead.model
  const name = request.product ? provider.name : entry.name
  const client = group.primary
  const settingSlug = google ? GOOGLE_ENTRY_SLUG : client.slug
  const forms = PROVIDER_FORMS[provider.slug]

  // Access token or keys. Kiro Crew's own app needs no keys, so a dialog opened
  // for it is always about the token, like one opened by a press on the token.
  const takesToken = status?.accessTokenSupported === true || status?.authKind === 'token'
  const onlyToken = usesBuiltInApp(client) || request.way === 'token'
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
  const picks = google && !request.only && (mode === 'connect' || had.length === 0)
  const targets = !google || request.only ? [provider.slug]
    : !picks ? had
      : entry.providers.map(item => item.slug).filter(slug => picked.includes(slug) && !had.includes(slug)
        && !group.own.some(client => client.slug === slug && !client.configured))

  // Saving a token or keys is the owner's; signing in with saved ones is not.
  const held = useOwnerOnlyAction('saved_credentials.write') && (byToken || asksKeys)
  // The shared keys are saved product by product, so the first one's saved secret
  // says nothing about a product that has none yet: that one gets the pair typed
  // here, and a saved secret is never read back.
  const lacksPair = google && asksKeys && !form.secret
    && group.shareWith.some(peer => !peer.configured && targets.includes(peer.slug))
  const idReady = form.envId || !!form.clientId.trim()
  const secretReady = form.envSecret || !!form.secret || (client.client_secret_set && !form.secretClear) || !client.confidential
  const ready = !held && (byToken ? !!token.trim()
    : (!asksKeys || (idReady && secretReady && !lacksPair && !form.needsSecret && (mode === 'connect' || form.dirty || form.notApplied)))
      && targets.length > 0)
  const busy = checking || working || form.saving || form.removing

  /** Everything the sign-in needs, in order. `failed` leaves the dialog open. */
  const prepare = async (): Promise<SetupSaved> => {
    setWorking(true)
    setStillOff(false)
    try {
      const typed = form.dirty
      const saved = asksKeys ? await form.save() : 'applied'
      // Saved but not applied is said here once. The next press has nothing left to
      // save, so it signs in and hands the line to the card.
      if (saved === 'failed' || (saved === 'notApplied' && typed)) return 'failed'
      if (asksCrew) {
        await queryClient.invalidateQueries({ queryKey: ['connections-status'] })
        const row = queryClient.getQueryData<Record<string, ConnectionStatusRow>>(['connections-status'])?.[provider.slug]
        if (row?.needsCrewSignIn === true || row?.crewMintRefused === 'sign_in_off') {
          setStillOff(true)
          return 'failed'
        }
      }
      actions.onClose()
      return saved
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
    // The gateway says that one of the two is missing, not which.
    const how = `mb-2 mt-0 text-[13px] ${stillOff ? 'text-warn-text' : 'text-text'}`
    const harness = t('settings.tabs.agent.label')
    // First: they leave the page, so nothing is typed yet when one is pressed.
    if (asksCrew) steps.push({
      title: t('pages.connectionsPage.step_keep_sign_in', { provider: name }),
      body: (
        <>
          <p role={stillOff ? 'alert' : undefined} className={how}>{t('pages.connectionsPage.keep_sign_in_how')}</p>
          <CrewSignInSettingLink className={LINK_BTN} />
        </>
      ),
    }, {
      title: t('pages.connectionsPage.step_run_on_kiro_agent'),
      body: (
        <>
          <p role={stillOff ? 'alert' : undefined} className={how}>{t('pages.connectionsPage.run_on_kiro_agent_how', { tab: harness })}</p>
          <Link to={settingsPath({ tab: 'agent' })} className={LINK_BTN}>{t('pages.connectionsPage.open_provider', { provider: harness })}</Link>
        </>
      ),
    })
    if (picks) steps.push({
      title: t('pages.connectionsPage.step_pick'),
      body: (
        <div className="grid gap-2 sm:grid-cols-3">
          {entry.providers.map(item => {
            const taken = had.includes(item.slug)
            // Its own keys are not complete, and the shared ones never reach it.
            const unready = group.own.some(client => client.slug === item.slug && !client.configured)
            return (
              <label key={item.slug} className={`flex items-center gap-2 text-[13px] text-text ${taken || unready ? 'opacity-60' : 'cursor-pointer'}`}>
                <Checkbox checked={taken || (picked.includes(item.slug) && !unready)} disabled={taken || unready}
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
            {(form.needsSecret || (lacksPair && client.client_secret_set)) && <p className="mb-0 mt-2 text-[12.5px] text-muted">{t('pages.settings.connectionsPanel.share_google_needs_secret')}</p>}
            {form.removable && (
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
      // Every product the shared Save writes, picked or not: each signs in with
      // these keys later, and Google refuses an address that was not registered.
      const rows = [client, ...group.shareWith.filter(peer => peer.client_id_source !== 'env' && peer.client_secret_source !== 'env')]
      const shared = PROVIDER_FORMS[GOOGLE_ENTRY_SLUG]
      return {
        title: t('pages.connectionsPage.step_create_google'),
        body: (
          <>
            {shared && <p className="mb-2 mt-0 text-[13px] text-text">{t('pages.connectionsPage.google_client_how', { type: shared.appType, field: shared.redirectField, option: shared.agentOption })}</p>}
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
              <div className="flex flex-wrap gap-2">
                {shared && <OpenPage href={shared.createPage} label={t('pages.connectionsPage.open_provider', { provider: entry.name })} />}
                <CopyButton label={t('pages.connectionsPage.copy_addresses', { count: rows.length })}
                  value={rows.map(row => row.redirect_uri).join('\n')} disabled={rows.length === 0} />
              </div>
              <GuideLink href={GOOGLE_PRIVATE_APP_GUIDE} />
            </div>
          </>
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
            <OpenPage href={manifest.create_url.startsWith('https://') ? manifest.create_url : PROVIDER_FORMS.slack?.createPage ?? ''} label={open} />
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
            {client.registration_guide && <GuideLink href={`${RUNBOOK_BASE}${client.registration_guide}`} />}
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
      {google && group.own.length > 0 && (
        <div className="mt-3 flex flex-col items-start gap-1.5">
          {group.own.map(own => (
            <Btn key={own.slug} className={LINE_BTN} disabled={busy} onClick={() => actions.onProductKeys(own.slug)}>
              {t('pages.connectionsPage.change_keys_for', { provider: CONNECTION_PROVIDERS.find(item => item.slug === own.slug)?.name ?? own.slug })}
            </Btn>
          ))}
        </div>
      )}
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

function GuideLink({ href }: { href: string }) {
  const { t } = useTranslation()
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-[13px] text-accent hover:underline">
      {t('pages.connectionsPage.open_guide')} <ExternalLink className="lucide-inline" aria-hidden="true" />
    </a>
  )
}

function OpenPage({ href, label }: { href: string; label: string }) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" className={LINK_BTN}>
      <ExternalLink size={13} aria-hidden="true" /> {label}
    </a>
  )
}
