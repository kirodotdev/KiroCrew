/**
 * What Manage opens: one connection's facts, its buttons and its tools, beside
 * the cards (or in their place on a phone). Google lists its six products here,
 * each with its own status, and one opens at a time.
 */
import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { useMutation } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { ChevronDown, ChevronLeft, ExternalLink, Lock, RefreshCw, Unplug, X } from 'lucide-react'
import AgentSpecNotRewrittenNotice from '../../components/AgentSpecNotRewrittenNotice'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import { OwnerOnlyNotice } from '../../components/OwnerOnly'
import RestartButton from '../../components/RestartButton'
import { Btn, IconButton, Toggle } from '../../components/ui'
import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
import { fmtDate, fmtRelative } from '../../i18n/format'
import { reportForError } from '../../utils/errorReport'
import { canReconnect, FixButton, LINE_BTN, replacesToken } from './ConnectionsPageCard'
import { ConnectionFeedback } from './ConnectionsPageFeedback'
import { ConnectionStatusWord, ConnectionTile } from './ConnectionsPageStatus'
import { ConnectionTools } from './ConnectionsPageTools'
import type { ConnectionServerRow } from './connectionsPageApi'
import { errorIndicatesProviderRejection, type Feedback } from './connectionsPageCardState'
import { accessOf, isGoogleEntry, leadView, productShortName, type ConnectionEntry, type ConnectionView } from './connectionsPageView'
import type { ConnectionProvider } from './registry'
import McpDisabledWhere from '../overview/McpDisabledWhere'
import { disabledInSharedConfig, lastCheckedAt } from '../overview/mcpServerModel'

export interface ConnectionPanelActions {
  onClose: () => void
  onConnect: (view: ConnectionView) => void
  onFix: (view: ConnectionView) => void
  onReconnect: (view: ConnectionView) => void
  onDisconnect: (views: ConnectionView[]) => void
  onTest: (view: ConnectionView) => void
  /** False when the change is saved but new chats do not follow it yet. */
  onPresence: (server: ConnectionServerRow, scope: 'kirocrew' | 'kiroGlobal', on: boolean) => Promise<boolean>
  /** Absent where the user holds no keys: nothing to change. */
  onChangeKeys?: () => void
  /** The same for one Google product whose keys differ from the shared ones. */
  productKeysOf: (view: ConnectionView) => (() => void) | undefined
}

interface PanelProps {
  entry: ConnectionEntry
  views: ConnectionView[]
  /** The panel stands in for the list, so it also says what an action did. */
  phone: boolean
  id: string
  /** The product a link named, opened first. */
  product?: string
  feedback: Record<string, Feedback>
  /** The connection whose check is running: the gateway runs one at a time. */
  testing?: ConnectionProvider
  /** An unsaved setup draft would be lost if an error opened the chat. */
  handOffAllowed: boolean
  actions: ConnectionPanelActions
}

export function ConnectionPanel(props: PanelProps) {
  const { t } = useTranslation()
  const { entry, views, phone, id, actions } = props
  const headingRef = useRef<HTMLHeadingElement>(null)
  // The press on Manage asked for this panel, so the reading position moves here;
  // the page hands it back to that button on close.
  useEffect(() => { headingRef.current?.focus({ preventScroll: !phone }) }, [entry.slug, phone])
  const lead = leadView(views)
  const body = isGoogleEntry(entry)
    ? <GoogleProducts {...props} />
    : <ConnectionDetails {...props} view={views[0]} name={entry.name} />
  const heading = (
    <>
      <ConnectionTile slug={entry.slug} name={entry.name} />
      <div className="min-w-0 flex-1">
        <h3 ref={headingRef} tabIndex={-1} className="m-0 truncate text-[15px] font-semibold text-text-strong outline-hidden" data-i18n-opaque="">{entry.name}</h3>
        {lead.word && <ConnectionStatusWord word={lead.word} />}
      </div>
    </>
  )
  if (phone) {
    return (
      <div id={id}>
        <Btn className="mb-3 border-transparent bg-transparent px-1" onClick={actions.onClose}>
          <ChevronLeft size={15} aria-hidden="true" /> {t('pages.connectionsPage.connections')}
        </Btn>
        <div className="mb-4 flex items-center gap-3">{heading}</div>
        {body}
      </div>
    )
  }
  return (
    <aside id={id} aria-label={entry.name} className="sticky top-2 w-[min(400px,55%)] shrink-0 rounded-xl border border-border bg-card">
      <div className="flex items-center gap-3 border-b border-border px-4 py-3">
        {heading}
        <IconButton aria-label={t('pages.connectionsPage.close')} onClick={actions.onClose}><X size={16} aria-hidden="true" /></IconButton>
      </div>
      <div className="px-4 py-4">{body}</div>
    </aside>
  )
}

/** The six products: status on the left, the one next step on the right. */
function GoogleProducts(props: PanelProps) {
  const { t } = useTranslation()
  const { views, product, actions } = props
  const mine = views.filter(view => view.have)
  const [open, setOpen] = useState(product ?? '')
  useEffect(() => { if (product) setOpen(product) }, [product])
  const listId = useId()
  return (
    <div className="flex flex-col gap-4">
      <div className="overflow-hidden rounded-lg border border-border">
        {views.map(view => {
          const { provider } = view.model
          const name = productShortName(provider)
          const expanded = view.have && open === provider.slug
          const detailsId = `${listId}-${provider.slug}`
          // Kept after a Disconnect, so they stay within reach without a connection.
          const ownKeys = actions.productKeysOf(view)
          return (
            <div key={provider.slug} className="border-t border-border first:border-t-0">
              <div className="flex min-h-11 items-center justify-between gap-3 px-3 py-1.5">
                <span className="min-w-0 truncate text-[13px] text-text-strong" data-i18n-opaque="">{name}</span>
                <span className="flex shrink-0 items-center gap-2">
                  {view.word && <ConnectionStatusWord word={view.word} />}
                  {view.have ? (
                    <IconButton
                      aria-label={t('pages.connectionsPage.manage_provider', { provider: provider.name })}
                      aria-expanded={expanded}
                      aria-controls={detailsId}
                      onClick={() => setOpen(expanded ? '' : provider.slug)}
                    >
                      <ChevronDown size={16} aria-hidden="true" className={`transition-transform motion-reduce:transition-none ${expanded ? 'rotate-180' : ''}`} />
                    </IconButton>
                  ) : view.phase === 'idle' && (
                    <>
                      {ownKeys && (
                        <Btn className={LINE_BTN} onClick={ownKeys} aria-label={t('pages.connectionsPage.change_keys_for', { provider: provider.name })}>
                          {t('pages.connectionsPage.change_keys')}
                        </Btn>
                      )}
                      <Btn onClick={() => actions.onConnect(view)} disabled={!!view.model.busy} aria-label={t('pages.connectionsPage.connect_provider', { provider: provider.name })}>
                        {t('pages.connectionsPage.connect')}
                      </Btn>
                    </>
                  )}
                </span>
              </div>
              {expanded && (
                <div id={detailsId} className="border-t border-border px-3 py-3">
                  <ConnectionDetails {...props} view={view} name={provider.name} nested />
                </div>
              )}
            </div>
          )
        })}
      </div>
      {(actions.onChangeKeys || mine.length > 0) && (
        <div className="flex flex-wrap gap-2">
          {actions.onChangeKeys && <Btn onClick={actions.onChangeKeys}>{t('pages.connectionsPage.change_keys')}</Btn>}
          {mine.length > 0 && (
            <Btn danger onClick={() => actions.onDisconnect(mine)}>
              <Unplug size={13} aria-hidden="true" /> {t('pages.connectionsPage.disconnect_all')}
            </Btn>
          )}
        </div>
      )}
      <PanelFoot docsUrl={views[0].model.provider.docs_url} />
    </div>
  )
}

function ConnectionDetails({ view, name, nested, phone, feedback, testing, handOffAllowed, actions }: PanelProps & {
  view: ConnectionView
  name: string
  /** Inside the Google list, which has its own foot. */
  nested?: boolean
}) {
  const { t } = useTranslation()
  const { model, word, error } = view
  const { provider, server, status, oauth, busy, grantPresent, unproven } = model
  const token = status?.authKind === 'token'
  // Disconnecting deletes the saved token, which is the owner's to do.
  const disconnectHeld = useOwnerOnlyAction('saved_credentials.write') && token
  const changeKeys = nested ? actions.productKeysOf(view) : actions.onChangeKeys
  const line = feedback[provider.slug]
  const testingProvider = testing && testing.slug !== provider.slug ? testing.name : undefined
  const blocked = word === 'blocked' ? server?.policyBlocked ?? '' : ''
  // Said only where the status word alone leaves a question: what is known about
  // the saved sign-in, or why this page cannot check it.
  const note = error || line ? ''
    : word === 'signin' ? (unproven ? t('pages.connectionsPage.sign_in_stopped') : '')
      : word === 'unchecked' && !token && !status?.crewSignInNotOwned && grantPresent === undefined
        ? t('pages.connectionsPage.not_verified_help', { provider: name }) : ''
  return (
    <div className="flex flex-col gap-4">
      {error && (
        <ErrorNotice
          title={errorIndicatesProviderRejection(oauth?.error || server?.error)
            ? t('pages.connectionsPage.connection_invalid', { provider: name })
            : t('pages.connectionsPage.connection_unreachable', { provider: name })}
          message={error}
          messagePlacement="below"
          messageClassName="whitespace-pre-wrap break-words font-mono text-[12px]"
          askAgent={handOffAllowed}
        />
      )}
      {note && <p className={`m-0 rounded-lg px-3 py-2 text-[13px] ${word === 'signin' ? 'bg-warn-subtle text-warn-text' : 'bg-bg-elevated text-text'}`}>{note}</p>}
      {word === 'blocked' && (
        <p className="m-0 flex gap-2 rounded-lg border border-border bg-bg-elevated px-3 py-2 text-[13px] text-text">
          <Lock size={14} className="mt-0.5 shrink-0 text-muted" aria-hidden="true" />
          <span>{blocked ? <span data-i18n-opaque="">{blocked} </span> : null}{t('pages.connectionsPage.blocked_ask_admin')}</span>
        </p>
      )}
      {phone && line && <ConnectionFeedback value={line} crewSignInOffered={status?.crewSignInOffered === true} />}
      {disconnectHeld && <OwnerOnlyNotice />}
      <div className="flex flex-wrap gap-2">
        {view.fix
          ? <FixButton view={view} name={name} primary onFix={actions.onFix} />
          : !token && canReconnect(view) && (
            <Btn onClick={() => actions.onReconnect(view)}>
              <RefreshCw size={13} aria-hidden="true" /> {t('pages.connectionsPage.reconnect')}
            </Btn>
          )}
        <Btn danger busy={busy === 'disconnect'} disabled={disconnectHeld || (!!busy && busy !== 'disconnect')} onClick={() => actions.onDisconnect([view])}>
          <Unplug size={13} aria-hidden="true" /> {t('pages.connectionsPage.disconnect')}
        </Btn>
      </div>
      <ConnectionFacts view={view} testingProvider={testingProvider} changeKeys={changeKeys} token={token} actions={actions} />
      {server && word !== 'blocked' && word !== 'off' && <ConnectionTools key={server.name} server={server} />}
      {!nested && <PanelFoot docsUrl={provider.docs_url} />}
    </div>
  )
}

function Fact({ label, tip, children }: { label: string; tip?: string; children: ReactNode }) {
  return (
    <div className="flex gap-3 py-1.5 text-[13px]">
      <dt className="w-20 shrink-0 text-muted">{label}{tip && <span className="ml-1 inline-flex align-middle"><InfoTip text={tip} placement="top" /></span>}</dt>
      <dd className="m-0 min-w-0 flex-1 break-words text-text">{children}</dd>
    </div>
  )
}

function ConnectionFacts({ view, testingProvider, changeKeys, token, actions }: {
  view: ConnectionView
  testingProvider?: string
  changeKeys?: () => void
  token: boolean
  actions: ConnectionPanelActions
}) {
  const { t } = useTranslation()
  const { provider, server, status, state, busy } = view.model
  // What a pasted token may do was chosen at the provider, and no check here reads it.
  const may = accessOf(provider)
  const access = token ? t('pages.connectionsPage.access_set_by_token')
    : may === 'write' ? t('pages.connectionsPage.access_read_write') : may === 'read' ? t('pages.connectionsPage.access_read_only') : ''
  const since = status?.connectedSince || server?.connectedSince
  // The check signs in as Kiro CLI does. A sign-in Kiro Crew holds itself has no
  // such copy, and the gateway refuses the check for it.
  const checkedAt = lastCheckedAt(server)
  const canCheck = state === 'connected' && status?.crewHeld !== true && view.word !== 'blocked'
  const inChats = status?.backendLacksOauth
    ? t('pages.connectionsPage.chat_use_lacks_oauth')
    : status?.signInInChat ? t('pages.connectionsPage.chat_use_kas_sign_in', { word: provider.slug }) : ''
  const checkBlocked = testingProvider ? t('pages.connectionsPage.test_blocked_by_sibling', { provider: testingProvider }) : undefined
  return (
    <dl className="m-0">
      <Fact label={t('pages.connectionsPage.address')}><code className="break-all font-mono text-[12px]">{server?.url ?? provider.mcp_url}</code></Fact>
      {access && <Fact label={t('pages.connectionsPage.access')}>{access}</Fact>}
      {since && view.word !== 'signin' && <Fact label={t('pages.connectionsPage.signed_in')}>{t('pages.connectionsPage.since', { date: fmtDate(since) })}</Fact>}
      {changeKeys && !replacesToken(view) && (
        <Fact label={token ? t('pages.connectionsPage.token') : t('pages.connectionsPage.keys')}>
          <Btn className={`${LINE_BTN} text-[13px]`} onClick={changeKeys}>
            {token ? t('pages.connectionsPage.change_token') : t('pages.connectionsPage.change_keys')}
          </Btn>
        </Fact>
      )}
      <Fact label={t('pages.connectionsPage.checked')}>
        <span className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <span>{checkedAt > 0 ? fmtRelative(checkedAt * 1000) : t('pages.connectionsPage.not_yet')}</span>
          {canCheck && (
            <Btn
              className={`${LINE_BTN} text-[13px]`}
              busy={busy === 'test'}
              disabled={(!!busy && busy !== 'test') || !!testingProvider}
              title={checkBlocked}
              aria-label={checkBlocked}
              onClick={() => actions.onTest(view)}
            >
              {t('pages.connectionsPage.check_now')}
            </Btn>
          )}
        </span>
      </Fact>
      {inChats && <Fact label={t('pages.connectionsPage.chat_use_label')}>{inChats}</Fact>}
      {server && <OnIn server={server} token={token} locked={view.word === 'blocked'} onPresence={actions.onPresence} />}
      <Fact label={t('pages.connectionsPage.bots')}>{t('pages.connectionsPage.bots_value')}</Fact>
    </dl>
  )
}

/** Where the connection's tools can be used. Off keeps the sign-in. A pasted token
 *  is Kiro Crew's alone, so there is no other place to turn it on in. */
function OnIn({ server, token, locked, onPresence }: { server: ConnectionServerRow; token: boolean; locked: boolean; onPresence: ConnectionPanelActions['onPresence'] }) {
  const { t } = useTranslation()
  const set = useMutation({
    mutationFn: ({ scope, on }: { scope: 'kirocrew' | 'kiroGlobal'; on: boolean }) => onPresence(server, scope, on),
  })
  // Switched off in a file that Kiro Crew only reads: its own switch cannot lift that.
  const offInFile = disabledInSharedConfig(server)
  const place = (scope: 'kirocrew' | 'kiroGlobal', label: string) => {
    const pending = set.isPending && set.variables.scope === scope
    // A row that is off does not load, whatever scopes it is listed in.
    // `disabledInFile` names Kiro CLI's own file: listed there, but switched off.
    const stored = scope === 'kirocrew' ? server.enabled && server.presence?.kirocrew !== false : !!server.presence?.kiroGlobal && !server.disabledInFile
    return (
      <span className="inline-flex items-center gap-2">
        <Toggle
          checked={pending ? set.variables.on : stored}
          disabled={locked || (scope === 'kirocrew' && offInFile)}
          busy={set.isPending}
          onChange={on => set.mutate({ scope, on })}
          label={t('pages.connectionsPage.on_in_place', { place: label })}
        />
        {label}
      </span>
    )
  }
  return (
    <Fact label={t('pages.connectionsPage.on_in')} tip={t('pages.mcpServers.on_in_hint')}>
      <span className="flex flex-wrap gap-x-5 gap-y-2">
        {place('kirocrew', t('pages.connectionsPage.on_in_crew'))}
        {server.presence && (!token || server.presence.kiroGlobal) && place('kiroGlobal', t('pages.connectionsPage.on_in_cli'))}
      </span>
      {/* No hand-off in any of these: an unsaved setup draft on this page would be lost. */}
      {offInFile && <div className="mt-1.5"><McpDisabledWhere server={server} askAgent={false} /></div>}
      {set.isError && <ErrorNotice variant="inline" message={t('pages.connectionsPage.on_in_failed')} report={reportForError(set.error)} className="mt-1" />}
      {set.data === false && <AgentSpecNotRewrittenNotice askAgent={false} className="mt-1" />}
    </Fact>
  )
}

/** A chat that is already running keeps the servers it started with, so the way
 *  to give it a new one is here; its tip says what restarts and what is kept. */
function PanelFoot({ docsUrl }: { docsUrl: string }) {
  const { t } = useTranslation()
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-3">
      <a href={docsUrl} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-[13px] text-accent hover:underline">
        {t('pages.connectionsPage.documentation')} <ExternalLink className="lucide-inline" aria-hidden="true" />
      </a>
      <span className="flex items-center gap-1.5">
        <RestartButton label={t('pages.connectionsPage.restart_open_chats')} />
        <InfoTip text={t('components.restartButton.beside_hint')} />
      </span>
    </div>
  )
}
