/**
 * What one connection shows, decided without rendering anything: which group its
 * card sits in, its one status word, whether a sign-in is under way, and the
 * button that fixes it. `connectionsPageCardState.ts` folds the raw answers into
 * a card state; this module turns that state into the words on the page.
 */
import { docSectionHref } from '../../utils/docsLink'
import { failedLast } from '../overview/mcpServerModel'
import type { ConnectionAction, ConnectionCardState, OAuthState, PendingConnect } from './connectionsPageCardState'
import { errorIndicatesProviderRejection } from './connectionsPageCardState'
import type { ConnectionServerRow, ConnectionStatusRow } from './connectionsPageApi'
import { GOOGLE_ENTRY_SLUG, isGoogleSlug } from './connectionsLinks'
import providerForms from './providerForms.json'
import { CONNECTION_PROVIDERS, isPreregisteredProvider, type ConnectionProvider } from './registry'

export type StatusWord = 'ok' | 'signed' | 'signin' | 'noconn' | 'unchecked' | 'blocked' | 'off' | 'checking'
/** `opening`: the sign-in page has no address yet. `waiting`: it is up to the user. */
export type ConnectionPhase = 'idle' | 'opening' | 'waiting'
/** `retry`: check again with what is saved. */
export type ConnectionFix = 'signin' | 'reconnect' | 'setup' | 'retry'

/** Everything the page knows about one provider. */
export interface ConnectionModel {
  provider: ConnectionProvider
  server?: ConnectionServerRow
  oauth?: OAuthState
  status?: ConnectionStatusRow
  /** Confirmed only: undefined is "could not tell", never "no". */
  grantPresent?: boolean
  /** A Connect on this page found that the saved sign-in no longer works. */
  unproven: boolean
  state: ConnectionCardState
  checking: boolean
  /** The first status answer is still on its way, and only it says whether this
   *  provider needs keys before a sign-in can start. */
  unread: boolean
  pending?: PendingConnect
  busy?: ConnectionAction
  /** The entry on this row is the one the attempt under way is adding. */
  adding: boolean
}

export interface ConnectionView {
  model: ConnectionModel
  /** The user has this connection: it sits in "Your connections". */
  have: boolean
  phase: ConnectionPhase
  /** Null while there is nothing to say: not connected, or a sign-in under way. */
  word: StatusWord | null
  fix: ConnectionFix | null
  /** The provider's or the probe's own words for a connection that failed. */
  error: string
  approvalUrl: string
}

/** Only a web address may become a link or a tab. */
export function safeApprovalUrl(value: string): string {
  try {
    const url = new URL(value)
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.toString() : ''
  } catch {
    return ''
  }
}

function idleWord(model: ConnectionModel): StatusWord {
  const { server, oauth, status, state, grantPresent, unproven, checking } = model
  if (server?.policyBlocked) return 'blocked'
  if (checking) return 'checking'
  switch (state) {
    case 'connected':
      // A probe that answered is the check; a sign-in alone is only that.
      return server?.status === 'ok' ? 'ok' : 'signed'
    case 'needs-attention':
      if (server?.status === 'disabled') return 'off'
      // The provider refused the grant Crew holds (the gateway's dead-grant record).
      return (!oauth?.error && server?.authCrewHeld && server?.authGrantRefused)
        || errorIndicatesProviderRejection(oauth?.error || server?.error) ? 'signin' : 'noconn'
    case 'needs-configuration':
      // An entry that handles its own sign-in: this page cannot tell.
      return status?.crewSignInNotOwned ? 'unchecked' : 'signin'
    default:
      if (grantPresent === false || unproven) return 'signin'
      // Its check is the only verdict a pasted token gets, and a server that failed
      // several in a row is left out of the next ones.
      if (status?.authKind === 'token' && server && failedLast(server)) return 'noconn'
      // A row with no verdict yet and no sign-in under way says what is known.
      return grantPresent === true ? 'signed' : 'unchecked'
  }
}

function fixFor(word: StatusWord, model: ConnectionModel): ConnectionFix | null {
  if (word !== 'signin' && word !== 'noconn') return null
  const { status, state } = model
  if (status?.crewSignInNotOwned || status?.crewMintRefused === 'not_owned') return null
  if (state === 'needs-configuration' || status?.crewMintRefused === 'sign_in_off') return 'setup'
  // A refused token is replaced; one the check could not use is tried again.
  // Neither starts a browser sign-in, which this connection does not use.
  if (status?.authKind === 'token') return word === 'signin' ? 'setup' : 'retry'
  return word === 'signin' ? 'signin' : 'reconnect'
}

export function connectionView(model: ConnectionModel): ConnectionView {
  const { server, state, status, oauth, pending, busy, adding } = model
  const approvalUrl = safeApprovalUrl(oauth?.oauthUrl || '')
  const live = !!pending || status?.status === 'awaiting_consent' || status?.mintInFlight === true
    || (!!oauth?.oauthUrl && !oauth.completed && !oauth.failed)
  const waiting = live && state === 'waiting-for-approval'
  const phase: ConnectionPhase = waiting && approvalUrl ? 'waiting' : waiting || busy === 'connect' ? 'opening' : 'idle'
  const have = !!server && !adding
  const word = have && phase === 'idle' ? idleWord(model) : null
  return {
    model,
    have,
    phase,
    word,
    fix: word ? fixFor(word, model) : null,
    error: have && state === 'needs-attention' && word !== 'off' ? oauth?.error || server?.error || '' : '',
    approvalUrl,
  }
}

/** One card on the page: a provider, or the six Google products together. */
export interface ConnectionEntry {
  slug: string
  /** The brand name on the card. */
  name: string
  providers: ConnectionProvider[]
}

const GOOGLE_NAME = 'Google'

function buildEntries(): ConnectionEntry[] {
  const entries: ConnectionEntry[] = []
  for (const provider of CONNECTION_PROVIDERS) {
    const google = isGoogleSlug(provider.slug)
    const shared = google ? entries.find(entry => entry.slug === GOOGLE_ENTRY_SLUG) : undefined
    if (shared) shared.providers.push(provider)
    else entries.push(google
      ? { slug: GOOGLE_ENTRY_SLUG, name: GOOGLE_NAME, providers: [provider] }
      : { slug: provider.slug, name: provider.name, providers: [provider] })
  }
  return entries
}

export const CONNECTION_ENTRIES: readonly ConnectionEntry[] = buildEntries()

/** The card a provider lives on. */
export function entrySlugOf(slug: string): string {
  return isGoogleSlug(slug) ? GOOGLE_ENTRY_SLUG : slug
}

export function isGoogleEntry(entry: Pick<ConnectionEntry, 'slug'>): boolean {
  return entry.slug === GOOGLE_ENTRY_SLUG
}

/** The product's own name inside the Google card, where "Google" is already said. */
export function productShortName(provider: ConnectionProvider): string {
  return provider.name.replace(/^Google /, '')
}

/** The order in which one Google status word outranks another: what needs the
 *  user comes first, then what works. */
const WORD_ORDER: StatusWord[] = ['signin', 'noconn', 'ok', 'signed', 'checking', 'unchecked', 'blocked', 'off']

/** The one view that stands for a card: its only provider's, or for Google the
 *  product whose sign-in is under way, else the one that needs the user first. */
export function leadView(views: ConnectionView[]): ConnectionView {
  const active = views.find(view => view.phase === 'waiting') ?? views.find(view => view.phase === 'opening')
  if (active) return active
  const had = views.filter(view => view.word !== null)
  for (const word of WORD_ORDER) {
    const hit = had.find(view => view.word === word)
    if (hit) return hit
  }
  return views[0]
}

/** A provider's own page that lists access tokens, with the name it has there. */
export interface TokenListPage { name: string; url: string }

/** Where each provider lets a user create what the sign-in needs, and the words its
 *  own form uses. Data: they read the same in every language. */
export interface ProviderForm {
  createPage: string
  tokenPage?: string
  /** Where a token made there is listed and deleted: one page per kind of token, under
   *  the name the provider gives that page. */
  tokenListPages?: TokenListPage[]
  tokenPick?: string
  tokenExample?: string
  homepage?: string
  appType?: string
  /** The field that takes the redirect addresses, and the box to tick beside it. */
  redirectField?: string
  agentOption?: string
}
export const PROVIDER_FORMS: Record<string, ProviderForm | undefined> = providerForms

/** Where to delete the token this connection uses. Tokens are listed away from the
 *  authorized OAuth apps, and nothing here knows which kind was saved, so each kind's
 *  page is named. Undefined for a sign-in, which ends at the provider's own page. */
export function tokenListPagesOf(provider: ConnectionProvider, authKind: ConnectionStatusRow['authKind']): TokenListPage[] | undefined {
  return authKind === 'token' ? PROVIDER_FORMS[provider.slug]?.tokenListPages : undefined
}

/** What the sign-in can do at the provider, for the providers whose scopes say so. */
const CAN_WRITE = new Set(['github', 'gitlab', 'atlassian', 'ticktick', 'asana', 'notion'])
export function accessOf(provider: ConnectionProvider): 'read' | 'write' | null {
  if (CAN_WRITE.has(provider.slug)) return 'write'
  return provider.slug === 'linear' || provider.slug === 'slack' || isGoogleSlug(provider.slug) ? 'read' : null
}

/** Whether Connect needs a step at the provider before it can sign in. */
export function needsSetup(view: ConnectionView): boolean {
  const { status, state } = view.model
  if (status?.crewSignInNotOwned || status?.crewMintRefused === 'not_owned') return false
  return state === 'needs-configuration' || status?.crewMintRefused === 'sign_in_off'
}

/** Whether this provider signs in with keys the user registers there. */
export function usesOwnKeys(provider: ConnectionProvider): boolean {
  return isPreregisteredProvider(provider)
}

/** The provider's checklist for an organization admin, when the registry has one. */
export function adminGuideOf(provider: ConnectionProvider): string {
  return docSectionHref(provider.org_admin_guide) ?? ''
}
