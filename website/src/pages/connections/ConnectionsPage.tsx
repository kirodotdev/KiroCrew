import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { Trans, useTranslation } from 'react-i18next'
import { api, ApiError } from '../../api/client'
import { frontUntilRead } from '../../api/readGate'
import { useConfirm } from '../../components/ConfirmDialog'
import ErrorNotice from '../../components/ErrorNotice'
import { ContentSkeleton, SearchInput } from '../../components/ui'
import { useDetailsInPlace } from '../../hooks/useDetailsInPlace'
import { useGroupMoves } from '../../hooks/useGroupMoves'
import { fmtList, fmtNumber, joinSentences } from '../../i18n/format'
import { safeGetSessionItem, safeSetSessionItem } from '../../utils/safeStorage'
import { aboutText, ConnectionCard, type Opener } from './ConnectionsPageCard'
import { ConnectionPanel } from './ConnectionsPagePanel'
import { ConnectionSetupDialog, type SetupRequest } from './ConnectionsPageSetup'
import { usesBuiltInApp, type ConnectionClientRow } from './connectionsPageApi'
import { TokenPages } from './ConnectionsPageFeedback'
import type { Feedback } from './connectionsPageCardState'
import {
  CONNECTION_ENTRIES, entrySlugOf, isGoogleEntry, leadView, needsSetup, productShortName, tokenListPagesOf, usesOwnKeys,
  type ConnectionEntry, type ConnectionView,
} from './connectionsPageView'
import { CONNECTION_PROVIDER_PARAM, GOOGLE_ENTRY_SLUG, isGoogleSlug, OAUTH_CLIENTS_QUERY_KEY } from './connectionsLinks'
import {
  OAuthAppPanel, OAuthClientWrittenContext, OAuthDraftsContext, OAuthDraftValuesContext, type OAuthDraftValues,
  type OAuthDraftValueStore,
} from './OAuthAppPanel'
import { CONNECTION_PROVIDERS, isPreregisteredProvider, type ConnectionProvider } from './registry'
import { useConnectionsPageActions, type SetupSaved } from './useConnectionsPageActions'
import { useConnectionsPageState } from './useConnectionsPageState'
import { useConnectionsPageTabs } from './useConnectionsPageTabs'
import { useOAuthClientGroup } from './useOAuthClientForm'

// What a card shows is decided in `connectionsPageCardState.ts` and
// `connectionsPageView.ts`, and drawn by the `ConnectionsPage*` files beside this
// one; none of them imports this module. Callers keep importing every name
// exported below from here.
export {
  confirmedGrantPresent, connectionStateFor, disconnectFeedback, effectiveOAuth, errorIndicatesProviderRejection,
  latestOAuthByServer, mintOutcome, probeIndicatesConnected, uninstallOnCancel, withMintedUrl,
} from './connectionsPageCardState'
export type { ConnectionCardState, Feedback, MintOutcome, OAuthState, PendingConnect } from './connectionsPageCardState'

/** How a settings search hit or an old OAuth Apps link names one set of keys. */
const OAUTH_HIGHLIGHT_PREFIX = 'connections.oauth-client-'

/** Every Google product the one Google OAuth app part saves and removes. */
const GOOGLE_SLUGS = CONNECTION_PROVIDERS.filter(provider => isGoogleSlug(provider.slug)).map(provider => provider.slug)
/** The other pre-registered providers, each with its own OAuth app part. */
const OAUTH_ONLY_SLUGS = CONNECTION_PROVIDERS
  .filter(provider => isPreregisteredProvider(provider) && !isGoogleSlug(provider.slug))
  .map(provider => provider.slug)

/** The search text, kept in `sessionStorage` for the browser tab. */
const SEARCH_KEY = 'kirocrew:connections-services-search'
const PANEL_ID = 'connections-panel'

const providerOf = (slug: string) => CONNECTION_PROVIDERS.find(provider => provider.slug === slug)

/**
 * Settings → Connections & MCP → Connections: the services a user signs in to.
 *
 * Two groups in one grid, Your connections and Available. Connect is one press,
 * or a dialog where the provider needs something first; Manage opens a panel
 * beside the cards, or in their place on a phone or in a narrow column.
 *
 * `servicesEnabled` gates the gallery. It ships ON, so the dashboard normally
 * passes `true`; the PARAMETER default stays closed so a caller that forgets to
 * pass it cannot open a gallery by omission. False means the instance pulled the
 * `connections_ui` escape hatch: no card, Connect button or sign-in is reachable,
 * and the page holds the OAuth app forms only.
 */
export default function ConnectionsPage({ servicesEnabled = false }: { servicesEnabled?: boolean } = {}) {
  const { t } = useTranslation()
  /** Setup forms holding unsaved input, by setting slug. */
  const [draftSlugs, setDraftSlugs] = useState<ReadonlySet<string>>(() => new Set())
  const reportDraft = useCallback((settingSlug: string, dirty: boolean) => {
    setDraftSlugs(prev => {
      if (prev.has(settingSlug) === dirty) return prev
      const next = new Set(prev)
      if (dirty) next.add(settingSlug)
      else next.delete(settingSlug)
      return next
    })
  }, [])
  // The values behind those drafts, kept by the page because it outlives the
  // forms: closing the dialog, or the gallery flag changing, unmounts a form, and
  // the next one reads its draft back from here. Dropped with the page.
  const draftValues = useRef(new Map<string, OAuthDraftValues>())
  const draftValueStore = useMemo<OAuthDraftValueStore>(() => ({
    get: key => draftValues.current.get(key),
    set: (key, values) => { if (values) draftValues.current.set(key, values); else draftValues.current.delete(key) },
  }), [])
  const page = useConnectionsPageState(servicesEnabled)

  return (
    <OAuthDraftsContext.Provider value={reportDraft}>
      <OAuthClientWrittenContext.Provider value={page.clientWritten}>
        <OAuthDraftValuesContext.Provider value={draftValueStore}>
          <section className="min-w-0" aria-label={t('pages.connectionsPage.connections')}>
            <div id="connections-services-panel">
              {servicesEnabled
                ? <Connections page={page} handOffAllowed={draftSlugs.size === 0} />
                : <OAuthAppsOnly />}
            </div>
          </section>
        </OAuthDraftValuesContext.Provider>
      </OAuthClientWrittenContext.Provider>
    </OAuthDraftsContext.Provider>
  )
}

/** The gallery turned off (`connections_ui: false`) hides the cards, not the
 *  OAuth apps: a stored client must stay viewable, rotatable and removable, and
 *  this page is the only place that can. */
function OAuthAppsOnly() {
  return (
    <div className="space-y-3" data-testid="connections-oauth-apps-only">
      {OAUTH_ONLY_SLUGS.map(slug => (
        <div key={slug} className="rounded-lg border border-border bg-card p-3.5">
          <OAuthAppPanel slugs={[slug]} settingSlug={slug} />
        </div>
      ))}
      <div className="rounded-lg border border-border bg-card p-3.5">
        <OAuthAppPanel slugs={GOOGLE_SLUGS} settingSlug={GOOGLE_ENTRY_SLUG} />
      </div>
    </div>
  )
}

function Connections({ page, handOffAllowed }: { page: ReturnType<typeof useConnectionsPageState>; handOffAllowed: boolean }) {
  const { t } = useTranslation()
  const [columnRef, phone] = useDetailsInPlace<HTMLDivElement>()
  const actions = useConnectionsPageActions(page)
  const { confirm, confirmDialog } = useConfirm()
  const { isLoading } = page

  // Who holds each provider's keys: the user, Kiro Crew's own app, or nobody yet.
  const { data: clientList } = useQuery({ queryKey: OAUTH_CLIENTS_QUERY_KEY, queryFn: ctx => frontUntilRead(ctx, api.connectionsOAuthClients) })
  const clientOf = (slug: string): ConnectionClientRow | undefined => clientList?.clients?.find(client => client.slug === slug)
  const googleKeys = useOAuthClientGroup(GOOGLE_SLUGS)
  // The Slack form the gateway can fill in. Kept under the Slack manifest's key, so
  // a Slack switch saved in Settings refreshes what the dialog opens. The route is
  // owner-only: its 403 leaves the plain steps, and any other failure says so there.
  const { data: manifests, error: manifestError } = useQuery({
    queryKey: ['slack-manifest', 'connections-app-manifests'],
    queryFn: async () => (await api.connectionsAppManifests()).apps,
    retry: false,
  })

  // Kept for the browser tab: opening a chat unmounts this page, and the search
  // must still be there on the way back (#25962).
  const [search, setSearch] = useState(() => safeGetSessionItem(SEARCH_KEY) ?? '')
  useEffect(() => { safeSetSessionItem(SEARCH_KEY, search) }, [search])
  const [panel, setPanel] = useState<{ slug: string; product?: string } | null>(null)
  const [setup, setSetup] = useState<SetupRequest | null>(null)
  /** Where focus returns when a menu item opened the dialog. */
  const openerRef = useRef<HTMLElement | null>(null)
  /** Google products picked in one go: the one whose sign-in was started last, then the
   *  ones still to come. */
  const [queue, setQueue] = useState<string[]>([])

  const views = new Map<string, ConnectionView>(CONNECTION_PROVIDERS.map(provider => [provider.slug, page.viewOf(provider)]))
  const viewsOf = (entry: ConnectionEntry) => entry.providers.map(provider => views.get(provider.slug) as ConnectionView)
  const hasAny = (entry: ConnectionEntry) => viewsOf(entry).some(view => view.have)
  const tabs = useConnectionsPageTabs([...views.values()].map(view => ({
    slug: view.model.provider.slug,
    approvalUrl: view.approvalUrl,
    waiting: view.phase !== 'idle',
    starting: view.model.busy === 'connect',
  })))

  // ---- Links that name a card or a set of keys ----
  const [params, setParams] = useSearchParams()
  const providerParam = params.get(CONNECTION_PROVIDER_PARAM)
  const highlightParam = params.get('highlight')
  const [linked, setLinked] = useState('')
  // `?provider=<slug>` (a managed row on the MCP Servers page links with it) rings
  // that card, clears a search that would hide it and opens its panel. The param is
  // then dropped with a replace, so a reload does not repeat it.
  useEffect(() => {
    if (!providerParam) return
    setSearch('')
    setLinked(providerParam)
    setParams(prev => {
      const next = new URLSearchParams(prev)
      next.delete(CONNECTION_PROVIDER_PARAM)
      return next
    }, { replace: true })
  }, [providerParam, setParams])
  // A settings search hit or an old OAuth Apps link (`?highlight=
  // connections.oauth-client-<slug>`) names a set of keys: open its dialog, so the
  // settings highlight finds the anchor. SettingsPage's highlight hook owns the ring
  // and strips the param. Once per link, and only when it is known whether keys are
  // saved: that decides between setting them up and changing them.
  const keysLoading = googleKeys.isLoading
  const googleSaved = googleKeys.primary?.configured === true
  const openedLink = useRef('')
  useEffect(() => {
    if (!highlightParam) openedLink.current = ''
    if (!highlightParam?.startsWith(OAUTH_HIGHLIGHT_PREFIX) || openedLink.current === highlightParam || keysLoading) return
    openedLink.current = highlightParam
    const slug = entrySlugOf(highlightParam.slice(OAUTH_HIGHLIGHT_PREFIX.length))
    const entry = CONNECTION_ENTRIES.find(item => item.slug === slug)
    if (!entry) return
    const saved = isGoogleEntry(entry) ? googleSaved : clientList?.clients?.find(client => client.slug === slug)?.configured
    setSearch('')
    openerRef.current = null
    setSetup({ entry, mode: saved ? 'keys' : 'connect', way: 'app' })
  }, [highlightParam, keysLoading, googleSaved, clientList])
  // Waits for the list: on a cold load the card is not there on the first frame.
  // Runs once per link.
  const linkedEntry = CONNECTION_ENTRIES.find(entry => entry.slug === entrySlugOf(linked))
  const linkedHere = !!linkedEntry && hasAny(linkedEntry)
  const followed = useRef('')
  useEffect(() => {
    if (!linkedEntry || followed.current === linked || isLoading) return
    if (linkedHere) setPanel({ slug: linkedEntry.slug, product: linked === linkedEntry.slug ? undefined : linked })
    const frame = requestAnimationFrame(() => {
      followed.current = linked
      document.getElementById(`connection-${linkedEntry.slug}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    })
    return () => cancelAnimationFrame(frame)
  }, [linked, linkedEntry, linkedHere, isLoading])

  // ---- What the buttons do ----
  const openSetup = (request: SetupRequest, opener: Opener = null) => {
    openerRef.current = opener
    setSetup(request)
  }
  /** Runs inside the press: the tab must open before anything asynchronous. */
  const signIn = (provider: ConnectionProvider, before?: () => Promise<SetupSaved>) => {
    tabs.open(provider.slug, provider.name)
    void actions.connect(provider, { existing: views.get(provider.slug)?.model.server, before })
  }
  /** The dialog for one connection: a Google product by name, so its sign-in is the
   *  one that starts. */
  const setupOf = (entry: ConnectionEntry, { model: { provider: { slug } } }: ConnectionView): SetupRequest =>
    ({ entry, mode: 'connect', only: isGoogleEntry(entry) ? slug : undefined })
  /** Connect asks for something before the sign-in. The client list answers for a status
   *  feed that failed: a sign-in without keys would only be refused after the entry is
   *  written. */
  const asksFirst = (view: ConnectionView) => {
    const client = clientOf(view.model.provider.slug)
    return (needsSetup(view) || client?.configured === false) && !usesBuiltInApp(client)
  }
  const connect = (entry: ConnectionEntry, view: ConnectionView, opener?: Opener) => {
    if (asksFirst(view)) openSetup(setupOf(entry, view), opener)
    else signIn(view.model.provider)
  }
  const fix = (entry: ConnectionEntry, view: ConnectionView) => {
    const { provider, server, status } = view.model
    if (view.fix === 'retry') { if (server) void actions.retry(provider, server) }
    else if (view.fix !== 'setup') signIn(provider)
    else if (status?.authKind === 'token') openSetup({ entry, mode: 'keys', way: 'token' })
    else openSetup(setupOf(entry, view))
  }
  /** Slack's sign-in is Kiro Crew's own: while that is off, the dialog turns it on first. */
  const reconnect = (entry: ConnectionEntry, view: ConnectionView) => {
    if (needsSetup(view)) openSetup(setupOf(entry, view))
    else signIn(view.model.provider)
  }
  /** Undefined where the user holds no keys: one-click sign-ins, Kiro Crew's own
   *  app, and a client the environment sets. */
  const keysOf = (entry: ConnectionEntry): ((opener?: Opener) => void) | undefined => {
    const lead = leadView(viewsOf(entry))
    if (lead.model.server && lead.model.status?.authKind === 'token') return opener => openSetup({ entry, mode: 'keys', way: 'token' }, opener)
    const client = isGoogleEntry(entry) ? googleKeys.primary : clientOf(entry.slug)
    if (!usesOwnKeys(entry.providers[0]) || !client?.configured || usesBuiltInApp(client)) return undefined
    if (client.client_id_source === 'env' && client.client_secret_source === 'env') return undefined
    return opener => openSetup({ entry, mode: 'keys' }, opener)
  }
  const disconnect = async (entry: ConnectionEntry, targets: ConnectionView[], opener: Opener = null) => {
    openerRef.current = opener
    const name = targets.length === 1 ? targets[0].model.provider.name : entry.name
    if (!(await confirm({
      title: t('pages.connectionsPage.disconnect_title', { provider: name }),
      body: <DisconnectBody targets={targets} name={name} />,
      confirmLabel: t('pages.connectionsPage.disconnect'),
      returnFocusTo: openerRef,
    }))) return
    if (isGoogleEntry(entry)) setQueue([])
    // One at a time: the page runs one action, and each result has its own line.
    let left = false
    for (const { model } of targets) {
      if (!(await actions.disconnect(model.provider, model.status?.authKind))) left = true
    }
    const others = viewsOf(entry).some(view => view.have && !targets.includes(view))
    if (!left && !others) setPanel(current => current?.slug === entry.slug ? null : current)
  }
  /** On a phone the panel covers the cards, and the card is where a sign-in is
   *  followed, so a sign-in started from the panel goes back to it. */
  const toCard = (start: () => void) => {
    start()
    if (phone) setPanel(null)
  }
  const closePanel = () => {
    const slug = panel?.slug
    setPanel(null)
    // Back to the button that opened it, once the cards are on screen again.
    requestAnimationFrame(() => document.getElementById(`connection-manage-${slug}`)?.focus())
  }

  // ---- What is on screen ----
  const needle = search.trim().toLowerCase()
  const matches = (entry: ConnectionEntry) => !needle || [
    entry.name, aboutText(entry, t), ...entry.providers.flatMap(provider => [provider.name, provider.slug, provider.mcp_url]),
  ].join(' ').toLowerCase().includes(needle)
  const groups = [
    { key: 'yours', label: t('pages.connectionsPage.your_connections'), entries: CONNECTION_ENTRIES.filter(hasAny) },
    { key: 'available', label: t('pages.connectionsPage.available_connections'), entries: CONNECTION_ENTRIES.filter(entry => !hasAny(entry)) },
  ]
  const cardMoves = useGroupMoves(new Map(CONNECTION_ENTRIES.map(entry => [entry.slug, hasAny(entry) ? 'yours' : 'available'])))
  const found = CONNECTION_ENTRIES.some(matches)
  const panelEntry = CONNECTION_ENTRIES.find(entry => entry.slug === panel?.slug && hasAny(entry))
  const panelKeys = panelEntry && keysOf(panelEntry)
  const testing = page.busy?.action === 'test' ? providerOf(page.busy.slug) : undefined

  const renderCard = (entry: ConnectionEntry) => {
    const cardViews = viewsOf(entry)
    const lead = leadView(cardViews)
    const { provider, status } = lead.model
    const [current, upcoming] = isGoogleEntry(entry) ? queue : []
    // What went wrong comes first: the next product would most likely stop there too.
    const next = page.feedback[current]?.kind === 'error' ? undefined : providerOf(upcoming)
    return (
      <ConnectionCard
        key={entry.slug}
        entry={entry}
        views={cardViews}
        feedback={page.feedback as Record<string, Feedback>}
        tab={tabs.tabOf(provider.slug)}
        hidden={!matches(entry)}
        highlighted={linkedEntry?.slug === entry.slug}
        panelOpen={panelEntry?.slug === entry.slug}
        panelId={PANEL_ID}
        layoutKey={cardMoves.layoutKey}
        moved={cardMoves.moved.has(entry.slug)}
        queue={next && {
          next: productShortName(next),
          onContinue: () => { setQueue(rest => rest.slice(1)); signIn(next) },
          onStop: () => setQueue([]),
        }}
        actions={{
          onConnect: opener => {
            if (isGoogleEntry(entry)) openSetup({ entry, mode: 'connect' }, opener)
            else connect(entry, lead, opener)
          },
          // A dialog that Connect opens offers the token itself.
          onUseToken: status?.accessTokenSupported && !asksFirst(lead)
            ? () => openSetup({ entry, mode: 'connect', way: 'token' }) : undefined,
          onCancel: view => { if (isGoogleEntry(entry)) setQueue([]); void actions.cancel(view.model.provider, view.model.server) },
          onFix: view => fix(entry, view),
          onReconnect: view => reconnect(entry, view),
          onChangeKeys: keysOf(entry),
          onDisconnect: opener => { void disconnect(entry, cardViews.filter(view => view.have), opener) },
          onManage: () => { if (panelEntry?.slug === entry.slug) closePanel(); else setPanel({ slug: entry.slug }) },
          onRelay: (view, address) => actions.relay(view.model.provider, address, view.model.oauth?.minted === true),
        }}
      />
    )
  }

  return (
    <>
      <div ref={columnRef} className="flex items-start gap-5">
        {/* Hidden, not unmounted, behind a phone's panel: a pasted address stays. */}
        <div className={`min-w-0 flex-1 ${phone && panelEntry ? 'hidden' : ''}`} hidden={phone && !!panelEntry}>
          <SearchInput
            value={search}
            onChange={event => setSearch(event.target.value)}
            placeholder={t('pages.connectionsPage.search_connections')}
            aria-label={t('pages.connectionsPage.search_connections')}
            className="mb-4 w-full sm:w-[340px] sm:max-w-full"
          />
          {/* No hand-off: a card waiting for its sign-in can hold a pasted address while this status re-polls. */}
          {page.loadFailed && <ErrorNotice read message={t('pages.connectionsPage.could_not_load_status')} className="mb-3" />}
          {isLoading ? <ContentSkeleton rows={6} /> : (
            <>
              {!found && <p className="m-0 px-1 text-[13px] text-muted">{t('pages.connectionsPage.no_match')}</p>}
              {/* One grid for both groups, so a card that moves between them keeps
                  its state (a pasted address, the focus). */}
              <div className={`mb-6 grid gap-3 grid-cols-[repeat(auto-fill,minmax(min(100%,300px),1fr))] ${found ? '' : 'hidden'}`}>
                {groups.flatMap(({ key, label, entries }) => {
                  const count = entries.filter(matches).length
                  return [
                    count > 0 && (
                      <h3 key={`group-${key}`} className="col-span-full mb-0 mt-3 px-1 text-[13px] font-semibold text-text-strong first:mt-0">
                        {label} <span className="ml-1 font-normal text-muted">{fmtNumber(count)}</span>
                      </h3>
                    ),
                    ...entries.map(renderCard),
                  ]
                })}
              </div>
            </>
          )}
        </div>
        {panelEntry && (
          <ConnectionPanel
            key={panelEntry.slug}
            id={PANEL_ID}
            entry={panelEntry}
            views={viewsOf(panelEntry)}
            product={panel?.product}
            phone={phone}
            feedback={page.feedback as Record<string, Feedback>}
            testing={testing}
            handOffAllowed={handOffAllowed}
            actions={{
              onClose: closePanel,
              onConnect: view => toCard(() => connect(panelEntry, view)),
              // A retry opens nothing, so there is nothing to follow on the card.
              onFix: view => { if (view.fix === 'retry') fix(panelEntry, view); else toCard(() => fix(panelEntry, view)) },
              onReconnect: view => toCard(() => reconnect(panelEntry, view)),
              onDisconnect: targets => { void disconnect(panelEntry, targets) },
              // A saved token is the gateway's own, so its own check answers, as for Retry.
              onTest: ({ model: { provider, server, status } }) => {
                void (server && status?.authKind === 'token' ? actions.retry(provider, server) : actions.test(provider))
              },
              onPresence: actions.setPresence,
              onChangeKeys: panelKeys && (() => panelKeys()),
              productKeysOf: view => googleKeys.own.some(client => client.slug === view.model.provider.slug)
                ? () => openSetup({ entry: panelEntry, mode: 'keys', product: view.model.provider.slug }) : undefined,
            }}
          />
        )}
      </div>
      <ConnectionSetupDialog
        request={setup}
        viewsOf={viewsOf}
        manifestOf={entry => manifestError === null ? manifests?.[entry.slug] : undefined}
        manifestFailed={!!manifestError && !(manifestError instanceof ApiError && manifestError.status === 403)}
        returnFocusTo={openerRef}
        actions={{
          onSignIn: (slugs, before) => {
            const [first] = slugs
            const provider = providerOf(first)
            if (!provider) return
            signIn(provider, async () => {
              const saved = await before()
              if (saved !== 'failed' && isGoogleSlug(first)) setQueue(slugs)
              return saved
            })
          },
          onToken: (slug, token) => {
            const provider = providerOf(slug)
            return provider ? actions.connectWithToken(provider, token) : Promise.resolve()
          },
          onProductKeys: product => setSetup(current => current && { entry: current.entry, mode: 'keys', product }),
          onClose: () => setSetup(null),
        }}
      />
      {confirmDialog}
    </>
  )
}

/** What Disconnect does here, and where to end the sign-in at the provider. */
function DisconnectBody({ targets, name }: { targets: ConnectionView[]; name: string }) {
  const { t } = useTranslation()
  const { provider, status } = targets[0].model
  const sharedWith = [...new Set(targets.flatMap(({ model }) => model.status?.grantSharedWith ?? []))]
  const unsure = targets.some(({ model }) => model.status?.grantSharedUnconfirmed)
  const kept = targets.some(({ model }) => usesOwnKeys(model.provider)) && status?.authKind !== 'token'
  const tokenPages = tokenListPagesOf(provider, status?.authKind)
  return (
    <div className="space-y-2">
      {targets.length > 1 && <p className="m-0" data-i18n-opaque="">{fmtList(targets.map(({ model }) => productShortName(model.provider)), { style: 'narrow' })}</p>}
      <p className="m-0">
        {joinSentences([
          sharedWith.length > 0
            ? t('pages.connectionsPage.disconnect_body_shared', { names: fmtList(sharedWith) })
            : unsure ? t('pages.connectionsPage.disconnect_body_unsure') : t('pages.connectionsPage.disconnect_body'),
          kept ? t('pages.connectionsPage.disconnect_keys_stay') : '',
        ])}
      </p>
      {tokenPages ? <TokenPages pages={tokenPages} provider={name} /> : <p className="m-0">
        <Trans
          i18nKey="pages.connectionsPage.disconnect_revoke"
          values={{ provider: name }}
          components={{
            // eslint-disable-next-line jsx-a11y/anchor-has-content, jsx-a11y/control-has-associated-label -- `Trans` renders the catalog's link text inside it
            revokeLink: <a href={provider.revoke_page_url} target="_blank" rel="noopener noreferrer" className="text-accent underline hover:text-accent-hover" />,
          }}
        />
      </p>}
    </div>
  )
}
