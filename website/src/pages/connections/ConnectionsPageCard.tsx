/**
 * One connection's card: the logo, what it reaches, and the next step.
 *
 * Not connected, that is one Connect button. While a sign-in is under way it is
 * Cancel and the line that says where the sign-in is. Connected, it is the status
 * word, the button that fixes it when something needs the user, Manage (the panel)
 * and a menu. Google's six products share one card. `ConnectionsPage.tsx` runs the
 * actions; this module never imports it.
 */
import { useEffect, useId, useRef, useState } from 'react'
import { motion } from 'framer-motion'
import { Link } from 'react-router-dom'
import type { TFunction } from 'i18next'
import { Trans, useTranslation } from 'react-i18next'
import { Ellipsis, ExternalLink, KeyRound, ListChecks, Loader2, LogIn, RefreshCw, Unplug } from 'lucide-react'
import { Btn, IconButton, Input } from '../../components/ui'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from '../../components/ui/dropdown-menu'
import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
import { GROUP_MOVE } from '../../hooks/useGroupMoves'
import { useImeGuard } from '../../hooks/useImeGuard'
import { useMenuOpensDialog } from '../../hooks/useMenuOpensDialog'
import { fmtList, joinSentences } from '../../i18n/format'
import { isValidLoopbackReturnAddress, normalizeLoopbackReturnAddress } from '../../utils/loopbackReturnAddress'
import { ConnectionFeedback } from './ConnectionsPageFeedback'
import { ConnectionStatusWord, ConnectionTile } from './ConnectionsPageStatus'
import PrerequisiteTip from './ConnectionsPageTip'
import type { Feedback } from './connectionsPageCardState'
import { MCP_SERVERS_HREF } from './connectionsLinks'
import {
  accessOf, adminGuideOf, isGoogleEntry, leadView, needsSetup, productShortName,
  type ConnectionEntry, type ConnectionView,
} from './connectionsPageView'
import type { SignInTab } from './useConnectionsPageTabs'

/** What the card says an agent can reach, in a few words. The keys are literal
 *  because a key built at runtime is invisible to every static tool. */
const ABOUT_KEYS: Record<string, string> = {
  notion: 'pages.connectionsPage.about_notion',
  github: 'pages.connectionsPage.about_github',
  linear: 'pages.connectionsPage.about_linear',
  atlassian: 'pages.connectionsPage.about_atlassian',
  stripe: 'pages.connectionsPage.about_stripe',
  vercel: 'pages.connectionsPage.about_vercel',
  gitlab: 'pages.connectionsPage.about_gitlab',
  ticktick: 'pages.connectionsPage.about_ticktick',
  slack: 'pages.connectionsPage.about_slack',
  asana: 'pages.connectionsPage.about_asana',
}

/** The Google products by name: a list of brands, so there is nothing to translate. */
const productNames = (products: ConnectionEntry['providers']) => fmtList(products.map(productShortName), { style: 'narrow' })

export function aboutText(entry: ConnectionEntry, t: TFunction): string {
  if (isGoogleEntry(entry)) return productNames(entry.providers)
  return t(ABOUT_KEYS[entry.slug] ?? 'pages.connectionsPage.service_value_prop', { provider: entry.name })
}

/** What the provider's side must have before a sign-in works. */
const NOTE_KEYS: Record<string, string> = {
  atlassian: 'pages.connectionsPage.note_atlassian',
  gitlab: 'pages.connectionsPage.note_gitlab',
}

/** Where focus goes back to when a menu item opened the dialog; null when the
 *  pressed button is still on the page. */
export type Opener = HTMLElement | null

export interface ConnectionCardActions {
  onConnect: (opener?: Opener) => void
  /** The other way in, where the provider takes an access token too. */
  onUseToken?: () => void
  onCancel: (view: ConnectionView) => void
  onFix: (view: ConnectionView) => void
  onReconnect: (view: ConnectionView) => void
  onChangeKeys?: (opener?: Opener) => void
  onDisconnect: (opener?: Opener) => void
  onManage: () => void
  onRelay: (view: ConnectionView, returnAddress: string) => Promise<boolean>
}

/** The Google products still to sign in to, one press each: a browser opens a tab
 *  only for a press. */
export interface ConnectionQueue { next: string; onContinue: () => void; onStop: () => void }

/** A text button that reads as a link, for an action inside a line. */
export const LINE_BTN = 'border-transparent bg-transparent p-0 text-[12.5px] text-accent hover:border-transparent hover:bg-transparent hover:underline'

export function ConnectionCard({ entry, views, feedback, tab, hidden, highlighted, panelOpen, panelId, layoutKey, moved, queue, actions }: {
  entry: ConnectionEntry
  views: ConnectionView[]
  feedback: Record<string, Feedback>
  tab: SignInTab
  /** Out of the current search: hidden, not unmounted, so a pasted address survives. */
  hidden: boolean
  highlighted: boolean
  panelOpen: boolean
  panelId: string
  /** Changes when a card changes group, the only time cards slide (`useGroupMoves`). */
  layoutKey: number
  /** This card is the one that changed group last. */
  moved: boolean
  queue?: ConnectionQueue
  actions: ConnectionCardActions
}) {
  const { t } = useTranslation()
  const headingId = useId()
  const google = isGoogleEntry(entry)
  const lead = leadView(views)
  const live = lead.phase !== 'idle'
  const { model } = lead
  const { status, busy, pending } = model
  const have = views.some(view => view.have)
  // A fact about the connection as it is, so it is said here; before there is one it
  // is a reason to think twice, and sits behind the icon beside Connect.
  const notInEveryChat = have && !live && views.some(view => view.have && view.model.status?.backendLacksOauth)
  const name = google && live ? model.provider.name : entry.name
  const lines = views.flatMap(view => {
    const value = feedback[view.model.provider.slug]
    return value ? [{ view, value }] : []
  })
  const declined = !have && lines.some(({ value }) => value.declined)
  const notOwned = !have && (status?.crewSignInNotOwned === true || status?.crewMintRefused === 'not_owned')

  // A press on Connect unmounts the pressed button, and the browser then drops
  // focus to the page body. Hand it to Cancel, once per attempt this page started,
  // and only while nothing else has taken it: a user who moved on keeps their place.
  const cancelRef = useRef<HTMLButtonElement>(null)
  const focusedFor = useRef<unknown>(undefined)
  useEffect(() => {
    if (!live || !pending || focusedFor.current === pending) return
    focusedFor.current = pending
    if (document.activeElement && document.activeElement !== document.body) return
    cancelRef.current?.focus()
  }, [live, pending])

  const about = google && have
    ? productNames(views.filter(view => view.have).map(view => view.model.provider))
    : aboutText(entry, t)

  return (
    // A card that was just connected slides to Your connections, so the eye can follow it.
    <motion.article
      layout="position"
      layoutDependency={layoutKey}
      transition={GROUP_MOVE}
      id={`connection-${entry.slug}`}
      data-state={model.state}
      hidden={hidden}
      aria-labelledby={headingId}
      className={`flex flex-col gap-3 rounded-xl border bg-card p-4 transition-colors ${hidden ? 'hidden' : ''} ${moved ? 'relative z-[1]' : ''} ${
        highlighted ? 'border-accent ring-1 ring-accent/40' : 'border-border hover:border-border-strong'
      }`}
    >
      <div className="flex items-start gap-3">
        <ConnectionTile slug={entry.slug} name={entry.name} />
        <div className="min-w-0 flex-1">
          <h4 id={headingId} className="m-0 truncate text-[14px] font-semibold text-text-strong" data-i18n-opaque="">{entry.name}</h4>
          <p className="m-0 text-[12.5px] leading-snug text-muted [overflow-wrap:anywhere]" data-i18n-opaque={google ? '' : undefined}>{about}</p>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {live ? (
            <Btn ref={cancelRef} busy={!!busy} onClick={() => actions.onCancel(lead)}>{t('pages.connectionsPage.cancel')}</Btn>
          ) : !have && !notOwned ? (
            <>
              <ConnectCaveats entry={entry} view={lead} />
              <Btn onClick={() => actions.onConnect()} disabled={!!busy || model.unread} aria-label={declined ? undefined : t('pages.connectionsPage.connect_provider', { provider: entry.name })}>
                {declined ? t('pages.connectionsPage.try_again') : t('pages.connectionsPage.connect')}
              </Btn>
            </>
          ) : null}
          {have && <CardMenu entry={entry} view={lead} actions={actions} />}
        </div>
      </div>

      {have && !live && lead.word && (
        <div className="mt-auto flex min-h-8 flex-wrap items-center justify-between gap-2">
          <ConnectionStatusWord word={lead.word} />
          <span className="flex gap-2">
            <FixButton view={lead} name={name} onFix={actions.onFix} />
            <Btn id={`connection-manage-${entry.slug}`} onClick={actions.onManage} aria-expanded={panelOpen} aria-controls={panelId}
              aria-label={t('pages.connectionsPage.manage_provider', { provider: entry.name })}>
              {t('pages.connectionsPage.manage')}
            </Btn>
          </span>
        </div>
      )}
      {notInEveryChat && (
        <p className="m-0 text-[12.5px] leading-snug text-muted" data-testid="connection-chat-use">{t('pages.connectionsPage.chat_use_lacks_oauth')}</p>
      )}
      {!have && !live && (
        notOwned ? lines.length === 0 && (
          <p className="m-0 mt-auto text-[12.5px] leading-snug text-muted" data-testid="crew-sign-in-not-owned">
            <Trans
              i18nKey="pages.connectionsPage.crew_sign_in_not_owned_help"
              values={{ provider: entry.name }}
              components={{ mcpLink: <Link to={MCP_SERVERS_HREF} className="underline hover:text-accent" /> }}
            />
          </p>
        ) : <CardNote onUseToken={actions.onUseToken} onChangeKeys={actions.onChangeKeys} />
      )}
      {lead.phase === 'opening' && (
        <p className="m-0 inline-flex items-center gap-2 text-[12.5px] text-text" role="status">
          <Loader2 size={13} className="shrink-0 animate-spin motion-reduce:animate-none" aria-hidden="true" />
          {t('pages.connectionsPage.opening', { provider: name })}
        </p>
      )}
      {lead.phase === 'waiting' && <WaitingLine view={lead} name={name} tab={tab} onRelay={actions.onRelay} />}
      {lines.map(({ view, value }) => (
        <ConnectionFeedback
          key={view.model.provider.slug}
          value={value}
          product={google ? productShortName(view.model.provider) : undefined}
          crewSignInOffered={view.model.status?.crewSignInOffered === true}
        />
      ))}
      {queue && !live && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3 text-[12.5px] text-text">
          <span>{t('pages.connectionsPage.next_product', { product: queue.next })}</span>
          <span className="flex gap-2">
            <Btn onClick={queue.onStop}>{t('pages.connectionsPage.not_now')}</Btn>
            <Btn primary onClick={queue.onContinue}>{t('pages.connectionsPage.continue')}</Btn>
          </span>
        </div>
      )}
    </motion.article>
  )
}

/** The one button that makes a connection work again. */
export function FixButton({ view, name, primary, onFix }: { view: ConnectionView; name: string; primary?: boolean; onFix: (view: ConnectionView) => void }) {
  const { t } = useTranslation()
  if (!view.fix) return null
  if (replacesToken(view)) {
    return (
      <Btn primary={primary} onClick={() => onFix(view)} disabled={!!view.model.busy} aria-label={t('pages.connectionsPage.change_token_for', { provider: name })}>
        <KeyRound size={13} aria-hidden="true" /> {t('pages.connectionsPage.change_token')}
      </Btn>
    )
  }
  const reconnect = view.fix === 'reconnect' || view.fix === 'retry'
  return (
    <Btn primary={primary} onClick={() => onFix(view)} disabled={!!view.model.busy}
      aria-label={reconnect
        ? t('pages.connectionsPage.reconnect_provider', { provider: name })
        : t('pages.connectionsPage.sign_in_provider', { provider: name })}>
      {reconnect ? <RefreshCw size={13} aria-hidden="true" /> : <LogIn size={13} aria-hidden="true" />}
      {reconnect ? t('pages.connectionsPage.reconnect') : t('pages.connectionsPage.sign_in')}
    </Btn>
  )
}

/** The fix is a new token, so the button says that and no second one offers it. */
export const replacesToken = (view: ConnectionView): boolean => view.fix === 'setup' && view.model.status?.authKind === 'token'

/** Whether Reconnect can do anything: not while the policy or the user keeps it
 *  off, and not for an entry that handles its own sign-in. */
export function canReconnect(view: ConnectionView): boolean {
  const { status, busy } = view.model
  return !busy && view.phase === 'idle' && view.word !== 'blocked' && view.word !== 'off'
    && !status?.crewSignInNotOwned && status?.crewMintRefused !== 'not_owned'
}

function CardMenu({ entry, view, actions }: { entry: ConnectionEntry; view: ConnectionView; actions: ConnectionCardActions }) {
  const { t } = useTranslation()
  const { rememberOpener, openLayer, onCloseAutoFocus, openerRef } = useMenuOpensDialog()
  const token = view.model.status?.authKind === 'token'
  // Disconnecting deletes the saved token, which is the owner's to do.
  const disconnectHeld = useOwnerOnlyAction('saved_credentials.write') && token
  const { onReconnect, onChangeKeys } = actions
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <IconButton
          id={`connection-menu-${entry.slug}`}
          aria-label={t('pages.connectionsPage.more_for', { provider: entry.name })}
          disabled={view.model.busy === 'disconnect'}
          onPointerDown={rememberOpener}
          onKeyDown={rememberOpener}
          onClick={rememberOpener}
        >
          <Ellipsis size={16} aria-hidden="true" />
        </IconButton>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" onCloseAutoFocus={onCloseAutoFocus}>
        {isGoogleEntry(entry) ? (
          <DropdownMenuItem onSelect={() => openLayer(() => actions.onConnect(openerRef.current))}>
            <ListChecks size={13} aria-hidden="true" /> {t('pages.connectionsPage.choose_products')}
          </DropdownMenuItem>
        ) : !token && (
          <DropdownMenuItem disabled={!canReconnect(view)} onSelect={() => onReconnect(view)}>
            <RefreshCw size={13} aria-hidden="true" /> {t('pages.connectionsPage.reconnect')}
          </DropdownMenuItem>
        )}
        {onChangeKeys && (
          <DropdownMenuItem onSelect={() => openLayer(() => onChangeKeys(openerRef.current))}>
            <KeyRound size={13} aria-hidden="true" /> {token ? t('pages.connectionsPage.change_token') : t('pages.connectionsPage.change_keys')}
          </DropdownMenuItem>
        )}
        <DropdownMenuSeparator />
        <DropdownMenuItem disabled={disconnectHeld} onSelect={() => openLayer(() => actions.onDisconnect(openerRef.current))}>
          <span className="flex items-center gap-2 text-danger-text"><Unplug size={13} aria-hidden="true" /> {t('pages.connectionsPage.disconnect')}</span>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

/** The other ways on from a card that is not connected. Everything to know first is
 *  behind the warning icon beside Connect. Saved keys have no menu yet, so the way to
 *  correct them is here, whatever the last action said: a mistyped one would
 *  otherwise fail every Connect. */
function CardNote({ onUseToken, onChangeKeys }: Pick<ConnectionCardActions, 'onUseToken' | 'onChangeKeys'>) {
  const { t } = useTranslation()
  if (!onUseToken && !onChangeKeys) return null
  return (
    <div className="mt-auto flex flex-wrap items-center gap-x-4 gap-y-1">
      {onUseToken && <Btn className={LINE_BTN} onClick={() => onUseToken()}>{t('pages.connectionsPage.use_access_token')}</Btn>}
      {onChangeKeys && <Btn className={LINE_BTN} onClick={event => onChangeKeys(event.currentTarget)}>{t('pages.connectionsPage.change_keys')}</Btn>}
    </div>
  )
}

/** What to know before pressing Connect: one warning icon beside it holds it all. */
function ConnectCaveats({ entry, view }: { entry: ConnectionEntry; view: ConnectionView }) {
  const { t } = useTranslation()
  const { provider, status, state, grantPresent } = view.model
  // Not connected means this card has no entry, so a sign-in that is there belongs
  // to another holder (for example, the user's own agent spec): say why.
  const stored = state === 'not-connected' && grantPresent === true
    ? t('pages.connectionsPage.stored_sign_in_no_server', { provider: entry.name }) : ''
  const backend = status?.backendLacksOauth ? t('pages.connectionsPage.backend_oauth_caveat', { provider: entry.name }) : ''
  // One exact address when Crew registers it, else the loopback origins on any port.
  const sent = status?.signInRedirect
  const addresses = sent?.exact ? [sent.exact] : (sent?.anyPort ?? [])
  const guide = adminGuideOf(provider)
  const admin = addresses.length > 0 ? t('pages.connectionsPage.org_admin_note') : ''
  const noteKey = NOTE_KEYS[entry.slug]
  const first = noteKey ? t(noteKey) : needsSetup(view) ? t('pages.connectionsPage.one_time_setup') : ''
  const access = accessOf(provider) === 'write' ? t('pages.connectionsPage.can_write_sentence') : ''
  const text = joinSentences([first, access, stored, backend, admin])
  if (!text) return null
  return (
    <PrerequisiteTip
      label={t('pages.connectionsPage.prerequisites_for_provider', { provider: entry.name })}
      heading={t('pages.connectionsPage.before_you_connect', { provider: entry.name })}
      text={text}
      redirect={addresses.length > 0 ? {
        caption: sent?.exact
          ? t('pages.connectionsPage.sign_in_redirect_exact')
          : t('pages.connectionsPage.sign_in_redirect_any_port'),
        values: addresses,
      } : undefined}
      link={addresses.length > 0 && guide ? { href: guide, label: t('pages.connectionsPage.org_admin_checklist_link') } : undefined}
    />
  )
}

/** The sign-in is up to the user now. The provider's last page is a local address,
 *  so it cannot load when the gateway runs on another machine; pasting that address
 *  here finishes the sign-in. */
function WaitingLine({ view, name, tab, onRelay }: {
  view: ConnectionView
  name: string
  tab: SignInTab
  onRelay: ConnectionCardActions['onRelay']
}) {
  const { t } = useTranslation()
  const ime = useImeGuard()
  const { busy, oauth, provider } = view.model
  const [pasting, setPasting] = useState(false)
  const [address, setAddress] = useState('')
  const [invalid, setInvalid] = useState(false)
  const errorId = useId()
  const relaying = busy === 'relay'
  // "Finish in your browser" names a page, so it is said only when one opened: this
  // click's own tab, the desktop app's hand-over, or a sign-in a chat opened.
  const opened = tab === 'open' || tab === 'external' || (tab === 'none' && !oauth?.minted)

  const finish = async () => {
    if (relaying) return
    // A phone's paste can lack the scheme (#7406); send the normalized form.
    const normalized = normalizeLoopbackReturnAddress(address)
    if (!isValidLoopbackReturnAddress(normalized)) {
      setInvalid(true)
      return
    }
    setInvalid(false)
    if (await onRelay(view, normalized)) setAddress('')
  }

  return (
    <div className="text-[12.5px] text-text">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
        <span className="inline-flex items-center gap-2" role="status">
          <span aria-hidden="true" className="h-2 w-2 shrink-0 animate-pulse rounded-full bg-info motion-reduce:animate-none" />
          {opened ? t('pages.connectionsPage.finish_in_browser') : t('pages.connectionsPage.sign_in_to_finish', { provider: name })}
        </span>
        <a href={view.approvalUrl} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-accent hover:underline">
          {opened ? t('pages.connectionsPage.open_again') : t('pages.connectionsPage.open_page')} <ExternalLink className="lucide-inline" aria-hidden="true" />
        </a>
        <Btn className={LINE_BTN} aria-expanded={pasting} onClick={() => setPasting(value => !value)}>
          {t('pages.connectionsPage.page_did_not_load')}
        </Btn>
      </div>
      {pasting && (
        <div className="mt-2 flex gap-2">
          <Input
            id={`return-address-${provider.slug}`}
            type="url"
            // The press on "Last page didn't load?" asked for this field.
            autoFocus
            aria-label={t('pages.connectionsPage.page_address')}
            placeholder={t('pages.connectionsPage.paste_page_address')}
            value={address}
            onChange={event => { setAddress(event.target.value); setInvalid(false) }}
            {...ime.bindEnter({ onEnter: () => { void finish() } })}
            autoComplete="off"
            spellCheck={false}
            // `readOnly`, not `disabled`, while it is being sent: the card stays in
            // this state throughout, and a disabled field would drop the focus.
            readOnly={relaying}
            aria-invalid={invalid}
            aria-describedby={invalid ? errorId : undefined}
            className="py-1 text-[13px] read-only:opacity-60"
          />
          <Btn primary busy={relaying} disabled={!address.trim() && !relaying} onClick={() => { void finish() }}>
            {t('pages.connectionsPage.finish')}
          </Btn>
        </div>
      )}
      {pasting && invalid && (
        <p id={errorId} role="alert" className="mb-0 mt-1.5 text-danger-text">{t('pages.connectionsPage.invalid_return_address')}</p>
      )}
    </div>
  )
}

export { PrerequisiteTip }
