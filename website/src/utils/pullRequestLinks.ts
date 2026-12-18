import type { ComponentType } from 'react'
import type { ChatMessage, ChatSlot, SourceProviderId } from '../types'
import { reportSeamCollision } from '../apps/seamCollision'
import { safeGetItem, safeSetItem } from './safeStorage'
import { bitbucketServerHostSet, bitbucketServerLink, gerritHostSet, gerritLink } from './selfHostedForgeLinks'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/** A provider brand glyph. Rendered by the chip / tab sites at THEIR size, so a
 *  descriptor supplies a component rather than an element: the same mark draws
 *  at 10px in a sidebar chip and 13px in a panel tab. Kept as a component
 *  REFERENCE (no JSX in this util) — the renderer instantiates it. */
export type SourceProviderIcon = ComponentType<{ size?: number; className?: string }>

/** Which source system a link belongs to.
 *
 *  Open by design — see `SourceProviderId` in `../types`. The three built-ins
 *  are still literal, so every existing `provider === 'github'` narrowing keeps
 *  working; a provider registered by a downstream edition flows through as its
 *  own id. */
export type PullRequestProvider = SourceProviderId

/**
 * What a mentioned provider URL points at. 'change' is a pull request / merge
 * request; 'issue' is a GitHub issue / GitLab issue. Both kinds are extracted by
 * ONE scan and share one dedup map (a session routinely mentions both, and the
 * per-role cap must be a single budget); callers split the result by `kind` to
 * feed the Changes and Issues panels.
 */
export type SourceLinkKind = 'change' | 'issue'

export interface PullRequestLink {
  url: string
  provider: PullRequestProvider
  number: number
  repo: string
  kind: SourceLinkKind
  /** A self-managed GitLab's relative URL root (`gitlab` for
   *  `https://host/gitlab/group/project/...`). Present only for such a link; it is
   *  part of `url` but not of the project path. */
  urlRoot?: string
}

/** Minimum shape needed to extract a project path or host from a link URL.
 *  Both PullRequestLink and the sidebar's SidebarSourceLink satisfy this. */
export interface SourceLinkRef {
  url: string
  provider: PullRequestProvider
  urlRoot?: string
}

/** Split one extraction result into its two kinds, preserving first-seen order. */
export function partitionSourceLinks(
  links: readonly PullRequestLink[],
): { changes: PullRequestLink[]; issues: PullRequestLink[] } {
  const changes: PullRequestLink[] = []
  const issues: PullRequestLink[] = []
  for (const link of links) (link.kind === 'issue' ? issues : changes).push(link)
  return { changes, issues }
}

/**
 * The key two mentions of ONE change share, so the panels list it once.
 *
 * A built-in parser emits exactly one canonical url per object, so its url is
 * the key. A registered provider may keep a revision pin in its canonical url
 * (`.../cr/123` and `.../cr/123/revisions/2` are one review), so its links key
 * on the object's own fields instead, the way the backend's `SourceRef.identity`
 * leaves the url out. The host stays in, because a number is only unique per
 * instance. Gerrit is the one built-in that keeps a pin (`/+/123` and
 * `/+/123/2` are one change), so it keys on its canonical url with the pin
 * removed. The url, not the object's fields, because a Gerrit url also carries
 * the instance's context path (`/one/c/tools/+/1` and `/two/c/tools/+/1` are
 * two instances on one host, and two changes), which `repo` leaves out.
 *
 * A GitHub url keys case-folded. GitHub resolves owner and repository names
 * case-insensitively, so `Acme/Widgets/pull/10` and `acme/widgets/pull/10`
 * are one pull request, and a sidebar chip can carry a different spelling from
 * the one the panel lists. Every other part of the canonical url (host, the
 * `pull`/`issues` segment, the number) is already lowercase.
 */
export function sourceLinkKey(link: PullRequestLink): string {
  if (link.provider === 'github') return link.url.toLowerCase()
  if (link.provider === 'gerrit') return link.url.replace(/^(.*\/\+\/\d+)\/\d+$/, '$1')
  if (!sourceProviderDescriptor(link.provider)) return link.url
  let host = ''
  try {
    host = new URL(link.url).host
  } catch {
    return link.url
  }
  return JSON.stringify([link.provider, link.kind, host, link.repo, link.number])
}

/**
 * The listed source a remembered url names: the exact url, or else the same
 * change at another url. A tab remembered at an older revision of a review is
 * still that review, so the panel stays on it after a newer revision appears
 * instead of jumping to the first tab.
 */
export function findSourceForUrl<T extends PullRequestLink>(
  sources: readonly T[],
  url: string,
): T | undefined {
  const exact = sources.find(source => source.url === url)
  if (exact || !url) return exact
  // Matched without re-parsing, because a GitHub url keys case-folded.
  const folded = url.toLowerCase()
  const spelling = sources.find(source => source.provider === 'github' && sourceLinkKey(source) === folded)
  if (spelling) return spelling
  // The remembered url is parsed the way every persisted url is: permissively
  // per self-hosted provider, since the allowlist is not to hand here. That is
  // not an authorization: the result only ever selects among sources that are
  // already listed, each of which passed the allowlist when it was extracted.
  // The bare parser would reject a self-hosted Gerrit, GHE or Bitbucket url
  // outright, so a Gerrit tab remembered at patchset 1 would fall back to the
  // first tab the moment a message mentioned patchset 2.
  const remembered = parseStoredCanonicalLink(url)
  if (!remembered) return undefined
  const key = sourceLinkKey(remembered)
  return sources.find(source => sourceLinkKey(source) === key)
}

/**
 * The pull-request URLs a slot's sidebar chips name — the set a turn-boundary
 * invalidation is scoped to. Issue links are skipped (their panel has no
 * turn-boundary refresh), an unknown slot yields nothing, and the list is the
 * serialized chip subset, not every link in the transcript: the slots payload
 * carries only the first few, so a session with more PRs than chips has its
 * overflow left to the status-delta path.
 */
export function slotChangeUrls(slots: readonly ChatSlot[], slotKey: string): string[] {
  const slot = slots.find(s => s.key === slotKey)
  if (!slot?.source_links) return []
  const urls: string[] = []
  for (const link of slot.source_links) {
    if (link.kind === 'issue' || !link.url || urls.includes(link.url)) continue
    urls.push(link.url)
  }
  return urls
}

/* ── Source-provider registry (edition extension seam) ────────────────────────
 *
 * The three built-in providers stay hard-coded below, byte-for-byte: their host
 * checks, path grammars, and chip conventions are unchanged and are consulted
 * FIRST. This registry is what lets a downstream edition add a fourth — an
 * internal code-review system, say — from its own `extensions.tsx` composition
 * root, instead of shadowing this file on every upstream sync.
 *
 * A descriptor owns exactly the knowledge only its provider has: how to
 * recognize its URLs, what its objects are called, and which panel affordances
 * its backend can actually serve. Everything else — dedup, first-mention
 * attribution, the per-role cap, persistence, the incremental index — is shared
 * and needs no per-provider branch.
 */

/** What the panel may offer for a provider. Each flag gates a UI affordance
 *  whose backing call the provider's BACKEND plugin must implement; a `false`
 *  here is what keeps the dashboard from rendering a button that can only 400.
 *
 *  Read as "this provider can serve it", never as "the user may do it": owner
 *  gating and every other authorization check stay entirely server-side. */
export interface SourceProviderCapabilities {
  /** CI checks are fetchable — gates the Checks tab and its poll. Backend
   *  hooks: `fetch_checks` (required anyway) plus `fetch_check_status` for the
   *  sidebar chip badge. */
  checks: boolean
  /** Mergeability / merge-state detail is reported — gates the merge-blocker
   *  banner. */
  mergeState: boolean
  /** The ready-for-review and auto-merge WRITES exist on this provider — gates
   *  those two buttons. Backend hooks: `mark_ready` and `enable_auto_merge`.
   *  Optional: a descriptor that omits it inherits `mergeState`, which is what
   *  every descriptor written before this flag existed meant by it. Gerrit is
   *  the provider that splits the two: it reports merge state but has no
   *  auto-merge, so a button there could only answer "unsupported". */
  mergeActions?: boolean
  /** Review threads can be resolved / reopened / replied to. One flag for all
   *  three: the backend plugin must implement `resolve_thread` (dispatched with
   *  `resolved=True` and `False`) AND `reply_to_thread`, because this flag is
   *  what renders the reply box and the reopen toggle. */
  resolveThreads: boolean
  /** A top-level comment can be posted. Backend hook: `comment`. */
  comment: boolean
}

export interface SourceProviderDescriptor {
  /** The `provider` value this descriptor owns. Must equal the `provider` field
   *  of every link its `parse` returns, and must match the backend plugin id so
   *  one payload round-trips through both layers. */
  id: string
  /** Human-readable provider name for the panel header (e.g. `'Acme Review'`).
   *  Not translated: it is a product name, like `'GitHub'`. */
  displayName: string
  /** Recognize one URL, or return null. Receives a defensive COPY of the parsed
   *  `URL`, so mutating it cannot affect the built-in parse or another
   *  descriptor. Must return an already-canonical `url` (the exact string the
   *  panel will persist and re-parse) or its tabs will not survive a reload,
   *  and a `kind` of `'change'` — issue refs are refused at admission because
   *  the issue pipeline is built-in-only (see `validRegisteredLink`). */
  parse(url: URL): PullRequestLink | null
  /** Sidebar chip label, or null to fall back to the provider-neutral form. */
  chipLabel(link: PullRequestLink): string | null
  /** The provider's own short reference for an object (`'CR-123'`), used in tab
   *  strips, titles, and agent handoffs. */
  refLabel(number: number): string
  /** Optional brand glyph for chips and tab strips. Absent → the renderer's
   *  provider-neutral fallback glyph (never another provider's mark). */
  icon?: SourceProviderIcon
  capabilities: SourceProviderCapabilities
}

/** Ids the core owns. A descriptor may never claim one: the built-in branches
 *  run first, so a shadowing registration would be silently dead for extraction
 *  yet live for chip labels — two layers disagreeing about one provider. */
const BUILTIN_PROVIDER_IDS: ReadonlySet<string> = new Set(['github', 'gitlab', 'jira', 'bitbucket_server', 'gerrit'])

/** Registration order is consultation order, so a later provider cannot
 *  intercept an earlier one's URLs. */
const SOURCE_PROVIDERS = new Map<string, SourceProviderDescriptor>()

/** A provider id must be a short, lowercase, URL-and-storage-safe token: it is
 *  embedded in payloads, compared across the frontend/backend boundary, and
 *  rendered into query keys. */
const PROVIDER_ID_RE = /^[a-z][a-z0-9_-]{0,31}$/

/**
 * Register a source provider. Call once, from the edition composition root
 * (`extensions.tsx`), before `App` mounts — the registry is read during
 * extraction and render, not reactively.
 *
 * Collisions and malformed descriptors route through `reportSeamCollision`
 * (throws in dev/test, warns and ignores in production), the same policy every
 * other frontend seam uses. The core's built-ins always win.
 */
export function registerSourceProvider(descriptor: SourceProviderDescriptor): void {
  const id = descriptor?.id
  if (typeof id !== 'string' || !PROVIDER_ID_RE.test(id)) {
    reportSeamCollision(
      'sourceProviders',
      `provider id ${String(id)} is not a lowercase token matching ` +
        `${PROVIDER_ID_RE} — ignoring`,
    )
    return
  }
  if (BUILTIN_PROVIDER_IDS.has(id)) {
    reportSeamCollision('sourceProviders', `provider ${id} is a built-in; ignoring override`)
    return
  }
  if (SOURCE_PROVIDERS.has(id)) {
    reportSeamCollision('sourceProviders', `provider ${id} already registered; ignoring duplicate`)
    return
  }
  if (typeof descriptor.parse !== 'function'
    || typeof descriptor.chipLabel !== 'function'
    || typeof descriptor.refLabel !== 'function'
    || !descriptor.capabilities) {
    reportSeamCollision(
      'sourceProviders',
      `provider ${id} descriptor is missing parse/chipLabel/refLabel/capabilities — ignoring`,
    )
    return
  }
  SOURCE_PROVIDERS.set(id, descriptor)
}

/** The descriptor for a provider id, or undefined for a built-in / unknown one. */
export function sourceProviderDescriptor(
  provider: PullRequestProvider,
): SourceProviderDescriptor | undefined {
  return SOURCE_PROVIDERS.get(provider)
}

/** Drop every registration. Test-only — the registry is module state, so a test
 *  that registers a fake provider must not leak it into the next file. */
export function resetSourceProvidersForTests(): void {
  SOURCE_PROVIDERS.clear()
}
registerModuleStateReset(resetSourceProvidersForTests)

/** Validate a descriptor-returned link the same way the built-in parsers are
 *  validated by construction. A descriptor is edition code, not chat content, but
 *  a malformed link would be persisted and re-parsed, so it is checked rather
 *  than trusted: a link that does not round-trip makes a revealed tab vanish on
 *  reload, which is exactly the failure this seam must not introduce. */
function validRegisteredLink(
  link: PullRequestLink | null,
  descriptor: SourceProviderDescriptor,
): boolean {
  if (!link || typeof link !== 'object') return false
  if (link.provider !== descriptor.id) return false
  if (typeof link.url !== 'string' || !link.url.startsWith('https://')) return false
  if (link.url.length > MAX_PERSISTED_SOURCE_URL_LENGTH) return false
  if (!Number.isInteger(link.number) || link.number <= 0) return false
  // Change refs only. The issue pipeline (fetch, panel, chip status) is
  // built-in-only, so an admitted `kind: 'issue'` link from a descriptor would
  // render a chip whose panel can only fail. The backend admission check
  // mirrors this; widening both is additive if a plugin issue path ever exists.
  if (link.kind !== 'change') return false
  return typeof link.repo === 'string'
}

/** Consult every registered provider, in registration order. A descriptor that
 *  throws is skipped rather than allowed to break the whole scan — one edition
 *  bug must not stop GitHub links from being extracted. */
function parseRegisteredCandidate(url: URL): PullRequestLink | null {
  for (const descriptor of SOURCE_PROVIDERS.values()) {
    let link: PullRequestLink | null
    try {
      // A fresh URL per descriptor: URL is mutable, so a descriptor that
      // rewrote it would otherwise change what the next one sees.
      link = descriptor.parse(new URL(url.href))
    } catch {
      continue
    }
    if (validRegisteredLink(link, descriptor)) return link
  }
  return null
}


/**
 * First-mention attribution: whoever mentioned a PR FIRST owns its
 * classification. 'user' means the person referenced it for context (it belongs
 * in Resources, not Changes); 'agent' means the assistant / a tool / thinking
 * output surfaced or created it (a real Change). Because the dedup map keeps the
 * first occurrence of each URL, an agent later echoing a user-referenced PR
 * cannot reclassify it — the user's earlier mention stands. "Each URL" means
 * each `sourceLinkKey`, so a newer revision of a user-pasted review stays a
 * Resource too.
 */
type MentionRole = 'agent' | 'user'
interface AttributedLink extends PullRequestLink {
  mentionedBy: MentionRole
}

/**
 * Emit only links whose FIRST mention came from the agent. User-referenced links
 * are kept in the dedup map (so a later agent echo is still recognized as a
 * duplicate and skipped) but excluded here — they surface in the Files-tab
 * Resources list instead. Clean PullRequestLink objects are rebuilt so the
 * public shape never leaks the internal attribution field. Both kinds
 * (pull requests and issues) pass through unchanged; the caller splits them.
 */
function emitChangeSources(found: Map<string, AttributedLink>): PullRequestLink[] {
  const out: PullRequestLink[] = []
  for (const link of found.values()) {
    // Changes (PRs/MRs) and GitHub/GitLab issues are only surfaced when the
    // agent mentions them — a user pasting a URL is context, not a "source"
    // the panel should track. Jira issues are the exception: users paste
    // Jira URLs as the primary interaction pattern (there is no agent-side
    // Jira integration that would mention them first), so they are always
    // surfaced regardless of who mentioned them.
    if (link.mentionedBy === 'user' && !(link.kind === 'issue' && link.provider === 'jira')) continue
    out.push({
      url: link.url,
      provider: link.provider,
      number: link.number,
      repo: link.repo,
      kind: link.kind,
      ...(link.urlRoot ? { urlRoot: link.urlRoot } : {}),
    })
  }
  return out
}

export const MAX_PULL_REQUEST_SOURCES = 64

const SEEN_SOURCES_STORAGE_KEY = 'mc-pr-source-seen-v1'
const MAX_PERSISTED_SOURCE_SLOTS = 32
const MAX_PERSISTED_SOURCE_URLS = 512
const MAX_PERSISTED_SOURCE_URL_LENGTH = 2048
const MAX_PERSISTED_SLOT_LENGTH = 512

// Cheap URL candidate scan; each candidate is then parsed with the URL API and
// validated with linear string ops. This is an ALLOWLIST of URL-safe ASCII
// characters (RFC 3986 unreserved + gen-/sub-delims + '%'), minus the bracket
// and quote characters we deliberately treat as delimiters -- ()[]{}"' -- so a
// PR wrapped in parens or a markdown link still parses. Because it is an
// allowlist, the scan stops at the first byte that cannot appear in a URL,
// including every CJK ideograph and fullwidth punctuation mark. A URL packed
// against CJK text with no ASCII space -- routine in Chinese/Japanese/Korean
// messages, e.g. a fullwidth "(" placed right after the PR number -- therefore
// no longer swallows the trailing text and fails the numeric-tail check.
// extractChatLinks.ts uses the same allowlist approach for its bare-URL scan.
// Still a single greedy character class (no lazy quantifier), preserving the
// linear, no-backtracking shape.
const URL_CANDIDATE_RE = /https:\/\/[A-Za-z0-9!#$%&*+,.\/:;=?@_~-]+/g

/** Normalize the configured self-hosted GitLab hosts to a lookup set.
 * Entries arrive from dashboard config (already `host[:port]`), never from chat
 * content, and are matched exactly — the backend re-validates every URL before
 * a provider CLI runs, so this only decides which links become source tabs.
 * An entry may carry the instance's relative URL root (`host/gitlab`). The set
 * then holds both the bare `host[:port]` and the full `host[:port]/root` entry;
 * `gitlabUrlRoot` reads the root back out of it.
 * An explicit `:443` is dropped to match the URL API (and the backend), which
 * omits the default HTTPS port. */
function gitlabHostLookup(hosts: readonly string[] | undefined): ReadonlySet<string> {
  const out = new Set<string>()
  for (const entry of hosts ?? []) {
    const text = entry.trim()
    const cut = text.indexOf('/')
    const authority = (cut < 0 ? text : text.slice(0, cut)).toLowerCase().replace(/:443$/, '')
    if (!authority) continue
    out.add(authority)
    let root = cut < 0 ? '' : text.slice(cut + 1)
    while (root.startsWith('/')) root = root.slice(1)
    while (root.endsWith('/')) root = root.slice(0, -1)
    if (root) out.add(`${authority}/${root}`)
  }
  return out
}

/** The configured self-hosted GitLab instances served at the root, normalized
 * like {@link gitlabHostLookup}. An entry carrying a relative URL root
 * (`host/gitlab`) is left out, for callers such as Issue Radar's instance
 * picker that build URLs and glab calls without one. */
export function gitlabHostSet(hosts: readonly string[] | undefined): ReadonlySet<string> {
  return gitlabHostLookup((hosts ?? []).filter(host => !host.includes('/')))
}

/** The URL root configured for `authority` that `path` sits under: '' when the
 *  instance has none, null when it has one and `path` is outside it (the backend
 *  refuses such a link too). */
function gitlabUrlRoot(hosts: ReadonlySet<string>, authority: string, path: string): string | null {
  let rooted = false
  for (const entry of hosts) {
    if (!entry.startsWith(`${authority}/`)) continue
    rooted = true
    const root = entry.slice(authority.length + 1)
    if (path.startsWith(`/${root}/`)) return root
  }
  return rooted ? null : ''
}

/** Normalize the configured Jira hosts to a lookup set.
 * Same normalization as gitlabHostSet — entries are exact `host[:port]` values
 * from operator config (dashboard.jira_hosts). Atlassian Cloud instances
 * (`*.atlassian.net`) are recognized automatically without listing, but
 * self-hosted Jira/Data Center instances must be explicitly allowlisted here. */
export function jiraHostSet(hosts: readonly string[] | undefined): ReadonlySet<string> {
  return new Set(
    (hosts ?? [])
      .map(host => host.trim().toLowerCase().replace(/:443$/, ''))
      .filter(Boolean),
  )
}

/** Normalize the configured GitHub Enterprise hosts to a lookup set.
 * Same normalization as gitlabHostSet — entries are exact hostnames from
 * operator config (dashboard.github_hosts, which refuses a ported entry).
 * github.com needs no entry; any other GitHub host is recognized only when it
 * is listed here exactly. */
export function githubHostSet(hosts: readonly string[] | undefined): ReadonlySet<string> {
  return new Set(
    (hosts ?? [])
      .map(host => host.trim().toLowerCase().replace(/:443$/, ''))
      .filter(Boolean),
  )
}

const NO_GITLAB_HOSTS: ReadonlySet<string> = new Set<string>()
const NO_JIRA_HOSTS: ReadonlySet<string> = new Set<string>()
const NO_GITHUB_HOSTS: ReadonlySet<string> = new Set<string>()
const NO_BITBUCKET_SERVER_HOSTS: ReadonlySet<string> = new Set<string>()

const NO_GERRIT_HOSTS: ReadonlySet<string> = new Set<string>()

// The Bitbucket Server and Gerrit grammars live in their own module; the host-set
// functions are re-exported so this file stays the import path callers use.
export { bitbucketServerHostSet, gerritHostSet }

/** GitLab path markers, in match order. Both a merge request and an issue live
 * under the project's `/-/` namespace and end in a numeric id, so the marker
 * that matches also decides the link's kind. */
const GITLAB_MARKERS: ReadonlyArray<{ marker: string; kind: SourceLinkKind }> = [
  { marker: '/-/merge_requests/', kind: 'change' },
  { marker: '/-/issues/', kind: 'issue' },
  // GitLab's newer work-item URL for an issue; it shares the issue number space.
  { marker: '/-/work_items/', kind: 'issue' },
]

function gitlabLink(origin: string, path: string, urlRoot = ''): PullRequestLink | null {
  // Under a URL root the project path starts after it, as the backend parses it.
  const projectPath = urlRoot ? path.slice(urlRoot.length + 1) : path
  for (const { marker, kind } of GITLAB_MARKERS) {
    const idx = projectPath.lastIndexOf(marker)
    if (idx <= 0) continue
    const project = projectPath.slice(1, idx)
    const number = projectPath.slice(idx + marker.length)
    if (!project || !/^\d+$/.test(number)) continue
    // A group-level work item (an epic, /groups/<g>/-/work_items/<n>) is not a
    // project issue: the project issues API can never fetch it.
    if (marker === '/-/work_items/' && project.toLowerCase().startsWith('groups/')) continue
    return {
      url: `https://${origin}${path}`,
      provider: 'gitlab',
      number: Number(number),
      repo: project.split('/').at(-1) || project,
      kind,
      ...(urlRoot ? { urlRoot } : {}),
    }
  }
  return null
}

/** Jira issue key pattern: 1-10 uppercase ASCII letters, a hyphen, then 1+ digits.
 * Covers both `/browse/PROJ-123` and `/browse/PROJ-123?focusedId=...` paths. */
const JIRA_KEY_RE = /^[A-Z][A-Z0-9]{0,9}-\d+$/

function jiraLink(origin: string, path: string): PullRequestLink | null {
  // Jira issues live at /browse/KEY-123 (classic) or /jira/browse/KEY-123
  // (some Cloud paths include /jira prefix).
  const browseIdx = path.indexOf('/browse/')
  if (browseIdx < 0) return null
  const keyPart = path.slice(browseIdx + '/browse/'.length)
  // The key is the first path segment after /browse/ (ignore sub-paths).
  const key = keyPart.split('/')[0].toUpperCase()
  if (!JIRA_KEY_RE.test(key)) return null
  // Extract the numeric part as the "number" — consistent with how GitHub/GitLab
  // use the issue/MR number for chip display.
  const dashIdx = key.lastIndexOf('-')
  const number = Number(key.slice(dashIdx + 1))
  // repo = project key (the letters before the dash), useful for chip label.
  const repo = key.slice(0, dashIdx)
  // Preserve any context-path prefix (e.g. /jira/browse/KEY or /custom/browse/KEY)
  // so self-hosted Jira/Data Center installations open the correct endpoint.
  const prefix = path.slice(0, browseIdx)
  return {
    url: `https://${origin}${prefix}/browse/${key}`,
    provider: 'jira',
    number,
    repo,
    kind: 'issue',
  }
}

/** True when the host is an Atlassian Cloud instance (*.atlassian.net). */
function isAtlassianCloudHost(host: string): boolean {
  return host.endsWith('.atlassian.net') && host.length > '.atlassian.net'.length
}

/** GitHub's third path segment decides the kind: `/pull/12` vs `/issues/12`. */
function githubSegmentKind(segment: string): SourceLinkKind | null {
  // An explicit comparison, not an object-literal lookup: a Record index also
  // resolves INHERITED keys, so `/owner/repo/constructor/5` would survive the
  // falsy-kind guard and yield a link whose kind is neither 'change' nor
  // 'issue' -- routed to Changes, then rejected by the backend with a 400.
  if (segment === 'pull') return 'change'
  if (segment === 'issues') return 'issue'
  return null
}

/** A GitHub pull request or issue on `origin` (github.com or a listed
 *  Enterprise host): `[owner, repo, 'pull' | 'issues', number]`. */
function githubLink(origin: string, path: string): PullRequestLink | null {
  const parts = path.split('/').filter(Boolean)
  if (parts.length !== 4 || !/^\d+$/.test(parts[3])) return null
  const kind = githubSegmentKind(parts[2])
  if (!kind) return null
  return {
    url: `https://${origin}/${parts[0]}/${parts[1]}/${parts[2]}/${parts[3]}`,
    provider: 'github',
    number: Number(parts[3]),
    repo: parts[1],
    kind,
  }
}

function parseCandidate(
  raw: string,
  gitlabHosts: ReadonlySet<string> = NO_GITLAB_HOSTS,
  anyGitlabHost = false,
  jiraHosts: ReadonlySet<string> = NO_JIRA_HOSTS,
  anyJiraHost = false,
  githubHosts: ReadonlySet<string> = NO_GITHUB_HOSTS,
  anyGithubHost = false,
  bitbucketServerHosts: ReadonlySet<string> = NO_BITBUCKET_SERVER_HOSTS,
  anyBitbucketServerHost = false,
  gerritHosts: ReadonlySet<string> = NO_GERRIT_HOSTS,
  anyGerritHost = false,
): PullRequestLink | null {
  // Trim trailing punctuation and markdown emphasis (**bold**, *italic*,
  // `code`, _underscore_, ~~strike~~) that the candidate scan may have
  // swallowed — agent messages routinely wrap PR URLs in emphasis, and a
  // trailing "**" makes the numeric tail check fail silently. Safe for
  // this parser: a valid PR/MR URL always ends in a numeric component, so
  // these characters can never be part of a legitimate link tail.
  const cleaned = raw.replace(/[.,!?;:*_~`]+$/, '')
  let url: URL
  try {
    url = new URL(cleaned)
  } catch {
    return null
  }
  // Strip a trailing dot (absolute-FQDN form) so the parsed host matches the
  // allowlist, whose entries are dot-normalized by the config loader; the two
  // sides must agree or a self-hosted MR link is silently dropped.
  const host = url.hostname
    .toLowerCase()
    .replace(/\.+$/, '')
    .replace(/^www\./, '')
  const path = url.pathname.replace(/\/+$/, '')
  if (host === 'github.com') return githubLink('github.com', path)
  if (host === 'gitlab.com') return gitlabLink('gitlab.com', path)
  // Self-managed instance: the exact host (with its port, when the URL carries
  // one) must be allowlisted. `www.` is not stripped here — the allowlist and
  // the backend both match the host as configured.
  const rawHost = url.hostname.toLowerCase().replace(/\.+$/, '')
  const hostWithPort = url.port ? `${rawHost}:${url.port}` : rawHost
  // GitHub Enterprise first, matching the backend's order; config load refuses
  // a host listed under two providers.
  if (anyGithubHost || githubHosts.has(hostWithPort)) return githubLink(hostWithPort, path)
  if (anyGitlabHost || gitlabHosts.has(hostWithPort)) {
    const urlRoot = gitlabUrlRoot(gitlabHosts, hostWithPort, path)
    return urlRoot === null ? null : gitlabLink(hostWithPort, path, urlRoot)
  }
  // Bitbucket Server is recognized only through its allowlist, after GitHub
  // Enterprise and GitLab, matching the backend's order.
  if (anyBitbucketServerHost || bitbucketServerHosts.has(hostWithPort)) return bitbucketServerLink(hostWithPort, path)
  // Gerrit: the same allowlist-only recognition, for the same reason.
  if (anyGerritHost || gerritHosts.has(hostWithPort)) return gerritLink(hostWithPort, path)
  // Jira: Atlassian Cloud (*.atlassian.net) is recognized automatically;
  // self-hosted Jira/Data Center instances require explicit allowlisting via
  // dashboard.jira_hosts, matching the same discipline as self-hosted GitLab.
  if (isAtlassianCloudHost(host) || anyJiraHost || jiraHosts.has(hostWithPort)) return jiraLink(hostWithPort, path)
  // Registered providers are consulted LAST, so a built-in host can never be
  // reinterpreted by an edition and the three built-in grammars keep exactly the
  // precedence they had. Note this is only reached for a host no built-in
  // branch claimed — including the permissive `anyGitlabHost` / `anyJiraHost`
  // probes, which claim (and may reject) any host. `parseStoredCanonicalLink`
  // therefore adds its own registry-only probe.
  return parseRegisteredCandidate(url)
}

/** True when a stored URL is already in canonical form.
 *
 * Used only for the persisted "seen sources" bookkeeping set, which is NOT an
 * authorization decision — whether a host may be loaded is decided at extraction
 * time and re-validated by the backend. Applying the allowlist here would drop
 * every self-hosted URL from the seen set, so after a reload those MRs would look
 * new again and reopen the Changes panel. */
/** Parse a STORED url with the same dual probe `isCanonicalStoredUrl` trusts.
 *
 * Two probes: the first with anyGitlabHost covers GitHub + GitLab (cloud +
 * self-hosted), the second with anyJiraHost covers Jira (cloud + self-hosted).
 * A single combined call cannot work because anyGitlabHost=true makes the
 * GitLab self-hosted branch fire first for ANY unknown host — returning null
 * for a /browse/ path and short-circuiting before the Jira check. Every reader
 * of persisted urls must go through this one helper: a write-side probe that
 * accepts what a read-side probe rejects silently drops the entry on reload
 * (a revealed Jira issue vanished from the panel this way).
 */
function parseStoredCanonicalLink(value: string): PullRequestLink | null {
  return parseCandidate(value, NO_GITLAB_HOSTS, true)
    ?? parseCandidate(value, NO_GITLAB_HOSTS, false, NO_JIRA_HOSTS, true)
    // Third probe, non-permissive, for the REGISTERED providers. The two probes
    // above cannot reach them: each turns on a permissive host branch that
    // claims every unknown host and returns null for a path it does not
    // recognize, short-circuiting before the registry. Without this probe a
    // registered provider's url is never canonical, so `isCanonicalStoredUrl`
    // rejects it and every revealed tab and selected tab silently vanishes on
    // reload — the same class of bug a mismatched write/read probe caused for
    // Jira. Every reader of a persisted url goes through this one helper.
    ?? parseCandidate(value)
    // Fourth probe, permissive, for GitHub Enterprise: the stored url is checked
    // before the allowlist loads, so the host cannot be matched here, exactly as
    // the first probe does for self-hosted GitLab. It runs after the registry
    // probe so a registered provider with GitHub-shaped paths keeps its own id.
    ?? parseCandidate(value, NO_GITLAB_HOSTS, false, NO_JIRA_HOSTS, false, NO_GITHUB_HOSTS, true)
    // Fifth probe, permissive, for Bitbucket Server, for the same reason as the
    // fourth: the stored url is checked before the allowlist loads.
    ?? parseCandidate(
      value, NO_GITLAB_HOSTS, false, NO_JIRA_HOSTS, false, NO_GITHUB_HOSTS, false,
      NO_BITBUCKET_SERVER_HOSTS, true,
    )
    // Sixth probe, permissive, for Gerrit, for the same reason.
    ?? parseCandidate(
      value, NO_GITLAB_HOSTS, false, NO_JIRA_HOSTS, false, NO_GITHUB_HOSTS, false,
      NO_BITBUCKET_SERVER_HOSTS, false, NO_GERRIT_HOSTS, true,
    )
}

function isCanonicalStoredUrl(value: string): boolean {
  return parseStoredCanonicalLink(value)?.url === value
}

function linksInMessage(
  message: ChatMessage | undefined,
  gitlabHosts: ReadonlySet<string> = NO_GITLAB_HOSTS,
  jiraHosts: ReadonlySet<string> = NO_JIRA_HOSTS,
  githubHosts: ReadonlySet<string> = NO_GITHUB_HOSTS,
  limit = MAX_PULL_REQUEST_SOURCES,
  bitbucketServerHosts: ReadonlySet<string> = NO_BITBUCKET_SERVER_HOSTS,
  gerritHosts: ReadonlySet<string> = NO_GERRIT_HOSTS,
): AttributedLink[] {
  if (message?.role === 'streaming' || message?.role === 'chunk' || limit <= 0) return []
  // Non-transient roles other than 'user' (assistant, tool, thinking, …) are all
  // agent output — a PR URL in a tool result (e.g. `gh pr create`) is as much an
  // agent-surfaced Change as one the assistant types.
  const mentionedBy: MentionRole = message?.role === 'user' ? 'user' : 'agent'
  const found = new Map<string, AttributedLink>()
  const rawContent = message?.content
  const content = typeof rawContent === 'string' ? rawContent : ''
  URL_CANDIDATE_RE.lastIndex = 0
  for (const match of content.matchAll(URL_CANDIDATE_RE)) {
    const link = parseCandidate(
      match[0], gitlabHosts, false, jiraHosts, false, githubHosts, false, bitbucketServerHosts, false,
      gerritHosts,
    )
    if (!link) continue
    // A later mention of the same change replaces the url in place: text is read
    // front to back, so the last url written is the most recent mention. That is
    // the newest revision whenever the transcript cites revisions in order.
    const key = sourceLinkKey(link)
    const repeat = found.has(key)
    found.set(key, { ...link, mentionedBy })
    if (repeat) continue
    if (found.size >= limit) break
  }
  return [...found.values()]
}

/** `link` with the URL root its GitLab instance is configured under, for a link
 *  parsed without the allowlist (a reveal restored from storage). Every other link
 *  is returned as is. */
export function withGitlabUrlRoot<T extends PullRequestLink>(link: T, gitlabHosts: readonly string[]): T {
  if (link.provider !== 'gitlab' || link.urlRoot) return link
  const urlRoot = parseCandidate(link.url, gitlabHostLookup(gitlabHosts))?.urlRoot
  return urlRoot ? { ...link, urlRoot } : link
}

/** Parse ONE url into a source link, or null when it is not a pull request /
 *  merge request / issue on a permitted host.
 *
 *  Exposed for callers that hold a url but no transcript — the sidebar chips,
 *  whose links the BACKEND scanned out of the slot's messages. Going through the
 *  same parser as the transcript extractor means such a caller gets the identical
 *  canonical shape (canonicalised url, provider, number, repo, kind) instead of a
 *  second, drifting hand-rolled one. */
export function parseSourceLinkUrl(
  url: string,
  gitlabHosts: readonly string[] = [],
  jiraHosts: readonly string[] = [],
  githubHosts: readonly string[] = [],
  bitbucketServerHosts: readonly string[] = [],
  gerritHosts: readonly string[] = [],
): PullRequestLink | null {
  return parseCandidate(
    url,
    gitlabHostLookup(gitlabHosts),
    false,
    jiraHostSet(jiraHosts),
    false,
    githubHostSet(githubHosts),
    false,
    bitbucketServerHostSet(bitbucketServerHosts),
    false,
    gerritHostSet(gerritHosts),
  )
}

/** Chip label for a GitHub / GitLab link, in each forge's own reference
 *  convention: `owner/repo#123` for GitHub (issues and pull requests alike),
 *  `group/project#123` for GitLab issues and `group/project!123` for merge
 *  requests. The FULL project path (subgroups included) is recovered from the
 *  parser's own canonical `url` — `repo` deliberately keeps only the last
 *  segment for the sidebar chips, so it cannot label a chip unambiguously.
 *  Derives from a url THIS module built, never from raw chat text; returns
 *  null for Jira (which labels itself with the issue key) and for any shape
 *  the parser would not have produced. */
export function forgeChipLabel(link: PullRequestLink): string | null {
  if (link.provider !== 'github' && link.provider !== 'gitlab') {
    // Jira labels itself with its issue key, so it has no forge-style chip and
    // still returns null (no descriptor can be registered under a built-in id).
    // A REGISTERED provider gets to name its own chip instead of being dropped
    // to the provider-neutral fallback.
    const descriptor = sourceProviderDescriptor(link.provider)
    if (!descriptor) return null
    let label: string | null
    try {
      label = descriptor.chipLabel(link)
    } catch {
      return null
    }
    return typeof label === 'string' && label ? label : null
  }
  const project = sourceProjectPath(link)
  if (project === null) return null
  const sigil = link.provider === 'gitlab' && link.kind === 'change' ? '!' : '#'
  return `${project}${sigil}${link.number}`
}

/** The providers whose canonical url carries a recoverable project path. */
const PROJECT_PATH_PROVIDERS: ReadonlySet<string> = new Set(['github', 'gitlab', 'gerrit'])

/** The FULL project path a GitHub / GitLab / Gerrit link belongs to —
 *  `owner/repo` for GitHub, `group/subgroup/project` for GitLab (subgroups
 *  included), the Gerrit project (`platform/hal`). Recovered from the parser's
 *  own canonical `url`, because `link.repo` deliberately keeps only the last
 *  path segment (see the `PullRequestLink` docs), which two same-named projects
 *  in different groups would collide on. Returns null for Jira, for a
 *  registered provider (which owns its own chip grammar), and for any shape the
 *  parser would not have produced. Derives only from a url THIS module built,
 *  never from raw chat text. */
export function sourceProjectPath(link: SourceLinkRef): string | null {
  if (!PROJECT_PATH_PROVIDERS.has(link.provider)) return null
  return projectPathFromUrl(link)
}

/** The host a GitHub / GitLab / Gerrit link lives on (`gitlab.com`,
 *  `gitlab.internal`, `gerrit.example.test:9080`). Project paths are only unique
 *  per host — self-managed GitLab is a supported configuration, so `group/svc`
 *  can exist on two hosts at once, and a Gerrit project name is unique only on
 *  its own server — which makes the host part of a project's identity even
 *  though it is usually elided from labels. Null for Jira and registered
 *  providers, matching sourceProjectPath. */
export function sourceProjectHost(link: SourceLinkRef): string | null {
  if (!PROJECT_PATH_PROVIDERS.has(link.provider)) return null
  try {
    return new URL(link.url).host
  } catch {
    return null
  }
}

/** The one public host a provider's name already implies, so a link there needs
 *  no host beside the name. A provider absent here (Bitbucket Server, Gerrit)
 *  has no public instance at all: every host is somebody's own server. */
const IMPLIED_PROVIDER_HOST: Readonly<Record<string, string>> = {
  github: 'github.com',
  gitlab: 'gitlab.com',
}

/** The host to NAME beside the provider so the user can tell which instance a
 *  change is on, or null when the provider name already says it. `GitHub` on
 *  github.com and `GitLab` on gitlab.com name their instance; a GitHub
 *  Enterprise or self-managed GitLab host, and every Bitbucket Server or Gerrit
 *  host, does not — two Gerrit servers render the same word, and only the url
 *  tells them apart. Null for Jira and for a registered provider, which owns
 *  its own grammar. Derives only from a url this module built. */
export function sourceInstanceHost(link: SourceLinkRef): string | null {
  if (link.provider === 'jira' || !BUILTIN_PROVIDER_IDS.has(link.provider)) return null
  let host: string
  try {
    host = new URL(link.url).host
  } catch {
    return null
  }
  if (!host) return null
  return IMPLIED_PROVIDER_HOST[link.provider] === host ? null : host
}

function projectPathFromUrl(link: SourceLinkRef): string | null {
  let path: string
  try {
    path = new URL(link.url).pathname
  } catch {
    return null
  }
  if (link.provider === 'github') {
    // Canonical shape: /owner/repo/(pull|issues)/N
    const parts = path.split('/').filter(Boolean)
    if (parts.length !== 4) return null
    return `${parts[0]}/${parts[1]}`
  }
  if (link.provider === 'gerrit') {
    // Canonical shape: [/<context>]/c/<project...>/+/N[/P]. The project is every
    // segment between the `c` marker and the `+` marker (Gerrit project names
    // nest, `platform/hal`).
    const parts = path.split('/')
    const cIndex = parts.indexOf('c', 1)
    const plusIndex = cIndex < 0 ? -1 : parts.indexOf('+', cIndex + 2)
    if (plusIndex < 0) return null
    return parts.slice(cIndex + 1, plusIndex).join('/')
  }
  // GitLab: the project path is everything before the /-/ marker.
  const rootPrefix = link.urlRoot ? `/${link.urlRoot}` : ''
  if (rootPrefix && path.startsWith(`${rootPrefix}/`)) path = path.slice(rootPrefix.length)
  for (const { marker } of GITLAB_MARKERS) {
    const idx = path.lastIndexOf(marker)
    if (idx <= 0) continue
    return path.slice(1, idx)
  }
  return null
}

function roleCount(found: Map<string, AttributedLink>, role: MentionRole): number {
  let n = 0
  for (const link of found.values()) if (link.mentionedBy === role) n += 1
  return n
}

function addLinks(
  found: Map<string, AttributedLink>,
  links: AttributedLink[],
): void {
  for (const link of links) {
    const key = sourceLinkKey(link)
    const earlier = found.get(key)
    if (earlier) {
      // The same change mentioned again, e.g. at a newer revision. The first
      // mention keeps its place and its attribution; the url follows the most
      // recent mention, the same rule the backend sidebar chip uses. Core does
      // not compare revision numbers, so citing an older revision later moves
      // the card back to it.
      if (earlier.url !== link.url) found.set(key, { ...link, mentionedBy: earlier.mentionedBy })
      continue
    }
    // Cap each role INDEPENDENTLY. The emitted Change sources are the agent
    // links, so counting user-referenced links against a single shared limit
    // let a flood of pasted PRs exhaust the budget and starve every later
    // agent-created PR out of the Changes tab. User links must still be
    // retained (bounded) so a later agent echo of a user-first PR stays
    // classified as a Resource — hence a per-role cap rather than dropping them.
    if (roleCount(found, link.mentionedBy) >= MAX_PULL_REQUEST_SOURCES) continue
    found.set(key, link)
  }
}

export function extractPullRequestLinks(
  messages: ChatMessage[],
  gitlabHosts: readonly string[] = [],
  jiraHosts: readonly string[] = [],
  githubHosts: readonly string[] = [],
  bitbucketServerHosts: readonly string[] = [],
  gerritHosts: readonly string[] = [],
): PullRequestLink[] {
  const hosts = gitlabHostLookup(gitlabHosts)
  const jHosts = jiraHostSet(jiraHosts)
  const ghHosts = githubHostSet(githubHosts)
  const bbsHosts = bitbucketServerHostSet(bitbucketServerHosts)
  const grHosts = gerritHostSet(gerritHosts)
  const found = new Map<string, AttributedLink>()
  for (const message of messages) {
    addLinks(found, linksInMessage(message, hosts, jHosts, ghHosts, MAX_PULL_REQUEST_SOURCES, bbsHosts, grHosts))
    // Once MAX agent sources are captured, no further message can add an emitted
    // Change source, so stop scanning (user links past this point are moot).
    if (roleCount(found, 'agent') >= MAX_PULL_REQUEST_SOURCES) break
  }
  return emitChangeSources(found)
}

function sameMessagePrefix(
  previous: ChatMessage[],
  next: ChatMessage[],
  length: number,
): boolean {
  for (let index = 0; index < length; index += 1) {
    if (previous[index] !== next[index]) return false
  }
  return true
}

/**
 * Incremental per-slot link index. Durable prefixes remain settled while the
 * changing tail is rescanned. Every chunk/streaming message stays transient
 * regardless of position, so appended tool/thinking events cannot prematurely
 * publish a numeric URL that an earlier stream is still extending.
 */
export class PullRequestLinkIndex {
  private slot: string | null = null
  private messages: ChatMessage[] = []
  private settled = new Map<string, AttributedLink>()
  private tail: AttributedLink[] = []
  private tailTransient = false
  private result: PullRequestLink[] = []
  private hosts: ReadonlySet<string> = NO_GITLAB_HOSTS
  private jHosts: ReadonlySet<string> = NO_JIRA_HOSTS
  private ghHosts: ReadonlySet<string> = NO_GITHUB_HOSTS
  private bbsHosts: ReadonlySet<string> = NO_BITBUCKET_SERVER_HOSTS
  private grHosts: ReadonlySet<string> = NO_GERRIT_HOSTS
  private hostsKey = ''

  update(
    slot: string | null,
    messages: ChatMessage[],
    gitlabHosts: readonly string[] = [],
    jiraHosts: readonly string[] = [],
    githubHosts: readonly string[] = [],
    bitbucketServerHosts: readonly string[] = [],
    gerritHosts: readonly string[] = [],
  ): PullRequestLink[] {
    // An operator adding a self-managed host mid-session must retro-detect the
    // MRs already in the transcript, so a changed allowlist forces a full
    // rescan rather than only applying to future messages.
    const hostsKey = [...gitlabHostLookup(gitlabHosts)].sort().join(',')
      + '|' + [...jiraHostSet(jiraHosts)].sort().join(',')
      + '|' + [...githubHostSet(githubHosts)].sort().join(',')
      + '|' + [...bitbucketServerHostSet(bitbucketServerHosts)].sort().join(',')
      + '|' + [...gerritHostSet(gerritHosts)].sort().join(',')
    if (hostsKey !== this.hostsKey) {
      this.hostsKey = hostsKey
      this.hosts = gitlabHostLookup(gitlabHosts)
      this.jHosts = jiraHostSet(jiraHosts)
      this.ghHosts = githubHostSet(githubHosts)
      this.bbsHosts = bitbucketServerHostSet(bitbucketServerHosts)
      this.grHosts = gerritHostSet(gerritHosts)
      this.rebuild(slot, messages)
      return this.result
    }
    if (slot !== this.slot) {
      this.rebuild(slot, messages)
      return this.result
    }
    if (messages === this.messages) return this.result

    const previous = this.messages
    const previousLength = previous.length
    const nextLength = messages.length
    const appended = nextLength > previousLength
      && sameMessagePrefix(previous, messages, previousLength)
    const tailOnlyChanged = nextLength === previousLength
      && nextLength > 0
      && messages[nextLength - 1] !== previous[previousLength - 1]
      && sameMessagePrefix(previous, messages, nextLength - 1)

    if (appended) {
      if (!this.tailTransient) addLinks(this.settled, this.tail)
      for (let index = previousLength; index < nextLength - 1; index += 1) {
        addLinks(this.settled, linksInMessage(messages[index], this.hosts, this.jHosts, this.ghHosts, MAX_PULL_REQUEST_SOURCES, this.bbsHosts, this.grHosts))
        if (roleCount(this.settled, 'agent') >= MAX_PULL_REQUEST_SOURCES) break
      }
      this.setTail(messages[nextLength - 1])
      this.messages = messages
      this.materialize()
    } else if (tailOnlyChanged) {
      this.setTail(messages[nextLength - 1])
      this.messages = messages
      this.materialize()
    } else {
      this.rebuild(slot, messages)
    }
    return this.result
  }

  private rebuild(slot: string | null, messages: ChatMessage[]): void {
    this.slot = slot
    this.messages = messages
    this.settled = new Map()
    for (let index = 0; index < Math.max(0, messages.length - 1); index += 1) {
      addLinks(this.settled, linksInMessage(messages[index], this.hosts, this.jHosts, this.ghHosts, MAX_PULL_REQUEST_SOURCES, this.bbsHosts, this.grHosts))
      if (roleCount(this.settled, 'agent') >= MAX_PULL_REQUEST_SOURCES) break
    }
    this.setTail(messages.at(-1))
    this.materialize()
  }

  private setTail(message: ChatMessage | undefined): void {
    this.tailTransient = message?.role === 'streaming' || message?.role === 'chunk'
    this.tail = linksInMessage(message, this.hosts, this.jHosts, this.ghHosts, MAX_PULL_REQUEST_SOURCES, this.bbsHosts, this.grHosts)
  }

  private materialize(): void {
    const found = new Map(this.settled)
    addLinks(found, this.tail)
    this.result = emitChangeSources(found)
  }
}

/** Record source URLs per slot and report only links that slot has never seen. */
export function recordNewPullRequestLinks(
  seenBySlot: Map<string, Set<string>>,
  slot: string | null,
  links: PullRequestLink[],
): boolean {
  if (!slot) return false
  const seen = seenBySlot.get(slot) ?? new Set<string>()
  let hasNew = false
  for (const link of links) {
    if (seen.has(link.url)) continue
    if (seen.size >= MAX_PULL_REQUEST_SOURCES) break
    seen.add(link.url)
    hasNew = true
  }
  seenBySlot.delete(slot)
  seenBySlot.set(slot, seen)
  return hasNew
}

/** Per-slot, per-kind links a sidebar chip explicitly revealed into the panel. */
export type RevealedSources = Record<string, Partial<Record<SourceLinkKind, PullRequestLink>>>

const REVEALED_SOURCE_PREFIX = 'mc-pr-source-revealed:'

/** `mc-pr-source-revealed:<kind>:<slot>` — kind first so the slot is the whole
 *  remainder and needs no escaping, exactly like `selectionStorageKey`. */
function revealedStorageKey(slot: string, kind: SourceLinkKind): string {
  return `${REVEALED_SOURCE_PREFIX}${kind}:${slot}`
}

function parseRevealedStorageKey(key: string): { slot: string; kind: SourceLinkKind } | null {
  if (!key.startsWith(REVEALED_SOURCE_PREFIX)) return null
  const rest = key.slice(REVEALED_SOURCE_PREFIX.length)
  const split = rest.indexOf(':')
  if (split <= 0) return null
  const kind = rest.slice(0, split)
  const slot = rest.slice(split + 1)
  if (!slot || slot.length > MAX_PERSISTED_SLOT_LENGTH) return null
  if (kind !== 'change' && kind !== 'issue') return null
  return { slot, kind }
}

interface StoredRevealed {
  slot: string
  kind: SourceLinkKind
  link: PullRequestLink
  at: number
}

/** Largest raw entry worth handing to JSON.parse — a url plus its `{u,t}` wrapper
 *  with room to spare. Bounds the parse itself rather than only rejecting the url
 *  afterwards. */
const MAX_STORED_REVEALED_BYTES = MAX_PERSISTED_SOURCE_URL_LENGTH + 128
/** Upper bound on a plausible recency stamp (2100-01-01Z). Storage is untrusted
 *  and `Number.isFinite` alone admits `Number.MAX_VALUE`; because
 *  `MAX_VALUE + 1 === MAX_VALUE`, such an entry could tie a genuine write and —
 *  being earlier in a stable sort — cap the genuine one out. An absolute bound is
 *  used rather than "not in the future" because a clock stepping BACKWARD is a
 *  real scenario (`commitRevealedSource` guards it), and a future-relative rule
 *  would make every previously-written real stamp look crafted. */
const MAX_PLAUSIBLE_STAMP_MS = 4102444800000
/** Highest stamp a genuine write may take. Strictly below the trusted ceiling so a
 *  crafted entry sitting AT the ceiling is demoted rather than tying — otherwise 32
 *  entries stamped exactly `MAX_PLAUSIBLE_STAMP_MS` would tie a clamped genuine
 *  write and, being earlier in a stable sort, keep it out of the read cap. */
const MAX_WRITABLE_STAMP_MS = MAX_PLAUSIBLE_STAMP_MS - 1

/**
 * Enumerate and validate every stored revealed link.
 *
 * ONE KEY PER FIELD, for the same reason the selection store next door uses one:
 * a popped-out session shares this localStorage, and a whole-map write publishes
 * this window's stale view of the slots it is not looking at — so the later write
 * would delete a sibling window's reveal, and the reload it was meant to survive
 * would silently swap the panel after all.
 *
 * Only the URL is stored, never the parsed shape: localStorage is untrusted, so
 * every entry is re-derived by the same parser that built it. The host allowlist
 * is deliberately NOT applied (same reasoning as `isCanonicalStoredUrl`): whether
 * a host may be loaded was decided at reveal time and is re-validated by the
 * backend, and applying it here would drop every self-hosted link because the
 * allowlist arrives asynchronously from dashboard config.
 */
function readStoredRevealed(): StoredRevealed[] {
  const out: StoredRevealed[] = []
  try {
    if (typeof localStorage === 'undefined') return out
    for (let index = 0; index < localStorage.length; index += 1) {
      const key = localStorage.key(index)
      if (!key) continue
      const parsedKey = parseRevealedStorageKey(key)
      if (!parsedKey) continue
      const raw = localStorage.getItem(key)
      // Bound the parse, not just its result: an oversized value is rejected
      // before JSON.parse rather than after the url check.
      if (!raw || raw.length > MAX_STORED_REVEALED_BYTES) continue
      let value: unknown
      try {
        value = JSON.parse(raw)
      } catch {
        continue
      }
      if (!value || typeof value !== 'object' || Array.isArray(value)) continue
      const { u, t } = value as { u?: unknown; t?: unknown }
      if (typeof u !== 'string' || !u || u.length > MAX_PERSISTED_SOURCE_URL_LENGTH) continue
      const link = parseStoredCanonicalLink(u)
      // Re-derived, canonical, and its own parsed kind must agree with the key it
      // was filed under — a 'change' key holding an issue url would inject into
      // the panel the other kind owns.
      if (!link || link.url !== u || link.kind !== parsedKey.kind) continue
      // A stamp is trusted for RECENCY only within a plausible range; outside it
      // the entry keeps its link but forfeits recency and sorts oldest, so a
      // crafted stamp cannot displace a genuine reveal from the read cap.
      const trusted = typeof t === 'number'
        && Number.isFinite(t)
        && t >= 0
        && t < MAX_PLAUSIBLE_STAMP_MS
      out.push({ ...parsedKey, link, at: trusted ? (t as number) : 0 })
    }
  } catch {
    // Enumerating storage can throw in locked-down environments.
    return out
  }
  return out
}

/** Restore revealed links, capped on READ to the most recently written slots.
 *
 *  The cap is applied here and nothing deletes another slot's key, for the reason
 *  `loadSourceSelections` documents at length: a prune pass computes its doomed
 *  set from a walk, and a sibling window can refresh one of those slots before the
 *  removals run. */
export function loadRevealedSources(): RevealedSources {
  const stored = readStoredRevealed()
  const newest = new Map<string, number>()
  for (const entry of stored) {
    newest.set(entry.slot, Math.max(newest.get(entry.slot) ?? 0, entry.at))
  }
  const keep = new Set(
    [...newest.entries()].sort((a, b) => b[1] - a[1]).slice(0, MAX_PERSISTED_SOURCE_SLOTS).map(([slot]) => slot),
  )
  const out: RevealedSources = {}
  for (const entry of stored) {
    if (!keep.has(entry.slot)) continue
    out[entry.slot] = { ...out[entry.slot], [entry.kind]: entry.link }
  }
  return out
}

/** Persist ONE revealed link. Never touches another slot's or kind's key. */
export function commitRevealedSource(
  slot: string | null,
  kind: SourceLinkKind,
  url: string,
): boolean {
  if (!slot || slot.length > MAX_PERSISTED_SLOT_LENGTH) return false
  if (url.length > MAX_PERSISTED_SOURCE_URL_LENGTH || !isCanonicalStoredUrl(url)) return false
  // Never stamp below what is already stored: a clock stepping BACKWARD (an NTP
  // correction, a resumed VM) would otherwise sort a brand-new reveal below the
  // read cap. Mirrors `commitSourceSelection`.
  const newestAt = readStoredRevealed().reduce((max, entry) => Math.max(max, entry.at), 0)
  // Clamped BELOW the reader's trusted ceiling, so a write can never produce a
  // stamp its own reader would discard, and a crafted at-the-ceiling entry cannot
  // tie it.
  const at = Math.min(Math.max(Date.now(), newestAt + 1), MAX_WRITABLE_STAMP_MS)
  return safeSetItem(revealedStorageKey(slot, kind), JSON.stringify({ u: url, t: at }))
}

/** `mc-pr-source-dismissed:<slot>` holds the urls of the pull requests the user
 *  closed in that session's Changes strip. One key per session, like the stores
 *  above, so a write never touches another session's list. */
const DISMISSED_SOURCE_PREFIX = 'mc-pr-source-dismissed:'

/** How many closes a session keeps. Agent links and user links are each capped
 *  at `MAX_PULL_REQUEST_SOURCES` (see `extractPullRequestLinks`), so up to twice
 *  that many tabs can be closed; a smaller bound would drop the oldest close. */
const MAX_DISMISSED_SOURCES = 2 * MAX_PULL_REQUEST_SOURCES

/** Closes and reopens whose write storage refused, per session, replayed over
 *  every later read so the next change does not undo them. A write that lands
 *  drops them. Kept in memory only, so they last as long as the page. */
const unsavedDismissals = new Map<string, Map<string, string | null>>()
registerModuleStateReset(() => unsavedDismissals.clear())

/** A session's closed pull requests, `sourceLinkKey` -> url, so a later revision
 *  of a closed review stays closed. Each stored url is re-parsed like every
 *  persisted url; anything else reads as not closed. */
export function loadDismissedSources(slot: string): Map<string, string> {
  const dismissed = new Map<string, string>()
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(DISMISSED_SOURCE_PREFIX + slot) || '[]')
    for (const url of Array.isArray(stored) ? stored.slice(-MAX_DISMISSED_SOURCES) : []) {
      const link = typeof url === 'string' ? parseStoredCanonicalLink(url) : null
      if (link && link.url === url) dismissed.set(sourceLinkKey(link), url)
    }
  } catch {
    // Unreadable storage closes nothing.
  }
  for (const [key, kept] of unsavedDismissals.get(slot) ?? []) {
    if (kept === null) dismissed.delete(key)
    else dismissed.set(key, kept)
  }
  return dismissed
}

/** Close (`dismissed`) or reopen one pull request in a session and return what
 *  is now closed. Applied to a fresh read, so a second window's closes and
 *  reopens on the same session are kept. */
export function commitDismissedSource(slot: string, url: string, dismissed: boolean): Map<string, string> {
  const current = loadDismissedSources(slot)
  const unsaved = unsavedDismissals.get(slot)
  const link = parseStoredCanonicalLink(url)
  if (!link || link.url !== url) return current
  const key = sourceLinkKey(link)
  if (current.has(key) === dismissed) return current
  if (dismissed) current.set(key, url)
  else current.delete(key)
  if (safeSetItem(DISMISSED_SOURCE_PREFIX + slot, JSON.stringify([...current.values()].slice(-MAX_DISMISSED_SOURCES)))) {
    unsavedDismissals.delete(slot)
  } else {
    unsavedDismissals.set(slot, new Map(unsaved).set(key, dismissed ? url : null))
  }
  return current
}

/**
 * Restore the bounded seen-source index used to distinguish live discovery
 * from historical transcript hydration after ChatPage remounts or reloads.
 * localStorage is untrusted input, so malformed slots and non-canonical URLs
 * are ignored instead of entering source-selection state.
 */
export function loadSeenPullRequestLinks(): Map<string, Set<string>> {
  let parsed: unknown
  try {
    parsed = JSON.parse(safeGetItem(SEEN_SOURCES_STORAGE_KEY) || '[]')
  } catch {
    return new Map()
  }
  if (!Array.isArray(parsed)) return new Map()

  const restored: Array<[string, Set<string>]> = []
  let remainingUrls = MAX_PERSISTED_SOURCE_URLS
  for (
    let index = parsed.length - 1;
    index >= 0 && restored.length < MAX_PERSISTED_SOURCE_SLOTS && remainingUrls > 0;
    index -= 1
  ) {
    const entry = parsed[index]
    if (!Array.isArray(entry) || entry.length !== 2) continue
    const [slot, urls] = entry
    if (
      typeof slot !== 'string'
      || !slot
      || slot.length > MAX_PERSISTED_SLOT_LENGTH
      || !Array.isArray(urls)
    ) continue

    const seen = new Set<string>()
    for (const value of urls) {
      if (
        typeof value !== 'string'
        || value.length > MAX_PERSISTED_SOURCE_URL_LENGTH
        || seen.size >= MAX_PULL_REQUEST_SOURCES
        || seen.size >= remainingUrls
      ) continue
      if (isCanonicalStoredUrl(value)) seen.add(value)
    }
    if (!seen.size) continue
    remainingUrls -= seen.size
    restored.unshift([slot, seen])
  }
  return new Map(restored)
}

/* ── Per-slot selected source tab (which Change / Issue tab is focused) ────
 * The Changes and Issues panels each render one tab per detected url, and the
 * focused one is per chat slot. Kept HERE (persisted, keyed by slot) rather than
 * as a single component-local value so that leaving a session and returning —
 * including across a reload, where the panel tab strip itself rehydrates from
 * mc-panel-tabs:<slot> — restores the tab the user was reading instead of
 * snapping back to the first pull request in the transcript. Not stored on the
 * PanelTab itself: the selection must survive while the Changes tab does not yet
 * exist (the strip is created by SidePanel.syncPinned, which only runs while the
 * panel subtree is mounted), and patchTab silently no-ops on an absent tab.
 *
 * ONE KEY PER (slot, kind), never a shared blob. The dashboard can run several
 * chat windows against one origin (a popped-out session is a second document
 * sharing this localStorage), and localStorage offers no cross-document
 * atomicity: with a single blob, two windows reconciling at the same moment both
 * read it and the later write silently drops whatever the other had just added.
 * A one-field key makes every write a single scalar setItem with nothing to
 * merge, so two windows can only ever collide on the exact same field — which is
 * last-writer-wins by nature rather than collateral loss. usePanelTabs stores the
 * tab strip the same way, for the same reason ("Per-slot writes mean a GC'd slot
 * key is never resurrected by an unrelated slot's mutation").
 *
 * Recency for the slot cap therefore cannot come from key insertion order, so
 * each value carries the epoch millis it was written and the cap is applied on
 * read (and pruned after a write). */

const SOURCE_SELECTION_PREFIX = 'mc-pr-source-sel:'

/** True for a `storage` event key belonging to this store, so a window can tell
 *  a sibling's selection write from every other key on the origin. */
export function isSourceSelectionKey(key: string): boolean {
  return key.startsWith(SOURCE_SELECTION_PREFIX)
}

/** `mc-pr-source-sel:<kind>:<slot>` — kind first so the slot is the whole
 *  remainder and needs no escaping, whatever characters a slot key contains. */
function selectionStorageKey(slot: string, kind: SourceLinkKind): string {
  return `${SOURCE_SELECTION_PREFIX}${kind}:${slot}`
}

function parseSelectionStorageKey(key: string): { slot: string; kind: SourceLinkKind } | null {
  if (!isSourceSelectionKey(key)) return null
  const rest = key.slice(SOURCE_SELECTION_PREFIX.length)
  const split = rest.indexOf(':')
  if (split <= 0) return null
  const kind = rest.slice(0, split)
  const slot = rest.slice(split + 1)
  if (!slot || slot.length > MAX_PERSISTED_SLOT_LENGTH) return null
  if (kind !== 'change' && kind !== 'issue') return null
  return { slot, kind }
}

/** Focused source url per slot, split by kind (one Changes tab + one Issues
 *  tab per slot, each with its own selection). */
export type SourceSelections = Record<string, Partial<Record<SourceLinkKind, string>>>

/** Set one slot's selection for one kind, returning the SAME object when
 *  nothing changes so a React state update bails instead of re-rendering.
 *  Clearing ('' url) is a no-op when there is nothing stored for that slot, so
 *  the many sessions that never mention a pull request do not each accumulate
 *  an empty entry. In-memory only — durability goes through
 *  commitSourceSelection, which writes one field at a time. */
export function withSourceSelection(
  selections: SourceSelections,
  slot: string | null,
  kind: SourceLinkKind,
  url: string,
): SourceSelections {
  if (!slot) return selections
  const current = selections[slot]
  if ((current?.[kind] ?? '') === url) return selections
  if (!url && !current) return selections
  return { ...selections, [slot]: { ...current, [kind]: url } }
}

/** Read one slot's selection for one kind. '' when nothing is remembered. */
export function sourceSelection(
  selections: SourceSelections,
  slot: string | null,
  kind: SourceLinkKind,
): string {
  return (slot && selections[slot]?.[kind]) || ''
}

const SOURCE_KINDS: readonly SourceLinkKind[] = ['change', 'issue']

interface StoredSelection {
  slot: string
  kind: SourceLinkKind
  url: string
  /** Epoch millis of the write. Carries the recency the slot cap trims by, which
   *  independent keys cannot express as insertion order. */
  at: number
}

/** Enumerate and validate every stored field. localStorage is untrusted input,
 *  so a malformed key, a non-canonical url, or an unparseable value is skipped
 *  rather than trusted. A restored url is additionally compared against the live
 *  transcript before it selects anything, so this validation is bounding rather
 *  than authorization. */
function readStoredSelections(): StoredSelection[] {
  const out: StoredSelection[] = []
  try {
    if (typeof localStorage === 'undefined') return out
    for (let index = 0; index < localStorage.length; index += 1) {
      const key = localStorage.key(index)
      if (!key) continue
      const parsedKey = parseSelectionStorageKey(key)
      if (!parsedKey) continue
      let value: unknown
      try {
        value = JSON.parse(localStorage.getItem(key) ?? 'null')
      } catch {
        continue
      }
      if (!value || typeof value !== 'object' || Array.isArray(value)) continue
      const { u, t } = value as { u?: unknown; t?: unknown }
      if (typeof u !== 'string' || !u || u.length > MAX_PERSISTED_SOURCE_URL_LENGTH) continue
      if (!isCanonicalStoredUrl(u)) continue
      out.push({ ...parsedKey, url: u, at: typeof t === 'number' && Number.isFinite(t) ? t : 0 })
    }
  } catch {
    // Enumerating storage can throw in locked-down environments.
    return out
  }
  return out
}

/** Slots ordered newest-write-first. A slot's recency is its most recent field,
 *  so the two kinds of one session are capped together rather than competing. */
function slotsByRecency(stored: readonly StoredSelection[]): string[] {
  const newest = new Map<string, number>()
  for (const entry of stored) {
    newest.set(entry.slot, Math.max(newest.get(entry.slot) ?? 0, entry.at))
  }
  return [...newest.entries()].sort((a, b) => b[1] - a[1]).map(([slot]) => slot)
}

/** Restore the per-slot focused-tab selections, capped to the most recently
 *  written slots.
 *
 *  The cap is applied HERE, on read, and nothing deletes another slot's key.
 *  Deleting by snapshot cannot be made safe across documents: the set of doomed
 *  slots is computed from a walk, and a sibling window can refresh one of them
 *  before the removals run — so a "prune the tail" pass can delete a selection
 *  that just became live. (Re-reading each key immediately before removing it
 *  only shrinks that window, which is the same reasoning that made the old
 *  single-blob read-modify-write unsafe.) The only removal this store performs is
 *  the one the calling document owns: clearing its own field.
 *
 *  The cost is that keys accumulate — two at most per session that ever had a
 *  selection, roughly a hundred bytes each. usePanelTabs takes the same trade for
 *  the tab strip (no cap; a key is removed only when its own bucket empties), and
 *  this is orders of magnitude smaller than the per-session `vc_heights_*` caches
 *  that safeStorage's reclaim tiers exist for. */
export function loadSourceSelections(): SourceSelections {
  const stored = readStoredSelections()
  const keep = new Set(slotsByRecency(stored).slice(0, MAX_PERSISTED_SOURCE_SLOTS))
  const out: SourceSelections = {}
  for (const entry of stored) {
    if (!keep.has(entry.slot)) continue
    out[entry.slot] = { ...out[entry.slot], [entry.kind]: entry.url }
  }
  return out
}

/**
 * Outcome of a durable write. `unchanged` and `failed` are deliberately
 * distinct: both mean "storage was not written", but only `failed` means storage
 * now DISAGREES with what the caller intended, which is what
 * `adoptSourceSelections` needs to know to avoid adopting a stale value back
 * over a live selection.
 */
export type CommitOutcome = 'persisted' | 'unchanged' | 'failed'

/**
 * Write ONE (slot, kind) through to its OWN storage key.
 *
 * There is deliberately nothing to merge here: the value is a scalar under a key
 * no other field shares, so this is a single setItem with no read-modify-write
 * for a concurrent window to interleave with. That is what makes several chat
 * windows on one origin safe — see the store's header comment. Two windows can
 * still race the exact same field, which is last-writer-wins by nature; what
 * cannot happen any more is one window's write dropping a field it never touched.
 *
 * NOT free to call speculatively. It enumerates storage to clamp the stamp, and
 * a valid url is always written through (see the recency note below), so callers
 * must skip it when they know nothing changed — the reconciliation effects gate
 * their clear on there being a selection to clear rather than calling this on
 * every render. `unchanged` therefore means "no write was attempted at all"
 * (no slot, an over-long or non-canonical url, or a clear with nothing stored),
 * never "the value already matched".
 */
export function commitSourceSelection(
  slot: string | null,
  kind: SourceLinkKind,
  url: string,
): CommitOutcome {
  if (!slot || slot.length > MAX_PERSISTED_SLOT_LENGTH) return 'unchanged'
  const key = selectionStorageKey(slot, kind)
  const stored = readStoredSelections()
  const current = stored.find(entry => entry.slot === slot && entry.kind === kind)?.url ?? ''

  if (!url) {
    if (!current) return 'unchanged'
    try {
      localStorage.removeItem(key)
    } catch {
      return 'failed'
    }
    return 'persisted'
  }
  // Re-selecting the SAME url is deliberately NOT a no-op: it rewrites the entry
  // to refresh recency. The read cap hides all but the most recent slots, so a
  // slot that has aged out is excluded on load and the panel shows the fallback.
  // If re-picking the value already stored there did nothing, the user's click
  // could never bring that slot back inside the cap and the tab would reset on
  // every reload — the exact failure this store exists to prevent.
  if (url.length > MAX_PERSISTED_SOURCE_URL_LENGTH || !isCanonicalStoredUrl(url)) return 'unchanged'
  // Never stamp below what is already stored. A clock that steps BACKWARD (an
  // NTP correction, a resumed VM, a user setting the date) would otherwise put a
  // brand-new selection at the bottom of the recency order, where the read cap
  // hides it behind 32 older slots and the tab resets on the next reload.
  const newest = stored.reduce((max, entry) => Math.max(max, entry.at), 0)
  const at = Math.max(Date.now(), newest + 1)
  if (!safeSetItem(key, JSON.stringify({ u: url, t: at }))) return 'failed'
  return 'persisted'
}

function sameSelections(a: SourceSelections, b: SourceSelections): boolean {
  const slots = new Set([...Object.keys(a), ...Object.keys(b)])
  for (const slot of slots) {
    for (const kind of SOURCE_KINDS) {
      if ((a[slot]?.[kind] ?? '') !== (b[slot]?.[kind] ?? '')) return false
    }
  }
  return true
}

/**
 * Re-read storage and fold another window's writes into this window's map.
 *
 * Meant for the `storage` event, which fires in every OTHER document on the
 * origin when one of them writes — so a window learns about a sibling's change
 * instead of carrying its mount-time view until reload. Storage is the merged
 * truth for slots this window is not showing (every window commits through
 * `commitSourceSelection`), so those are taken wholesale.
 *
 * The ACTIVE slot is the one that needs a rule, because it is the only slot this
 * window's own reconciliation also writes to. It is merged per KIND, and a stored
 * value replaces this window's own only when both hold:
 *
 *   - It is in `available` — the urls this window's transcript currently offers
 *     for that kind. Two windows can show the same session with DIFFERENT
 *     transcripts (one has received a newer message mentioning another pull
 *     request). Adopting a url this window has no tab for makes its own
 *     reconciliation immediately overwrite the sibling's choice, discarding
 *     whichever selection the user actually made. (Whether that exchange also
 *     repeats depends on how the two transcripts diverged; the selection loss
 *     does not.) Refusing an unusable value ends it: this window keeps its own,
 *     its reconciliation sees nothing to change, and it writes nothing.
 *   - That kind is not in `unpersisted[slot]` — the fields whose own write storage
 *     REFUSED (`safeSetItem` returns false once nothing reclaimable is left).
 *     Storage then holds an older url (or none) for a field the user has already
 *     moved, and without this the next sibling event would quietly revert it. The
 *     ledger is honored for EVERY slot, not just the active one: a refused write
 *     is equally lost whether or not the user happens to be looking at that
 *     session right now.
 *
 * Returns the SAME object when nothing differs, so a state update bails.
 */
export function adoptSourceSelections(
  previous: SourceSelections,
  activeSlot: string | null,
  available: Partial<Record<SourceLinkKind, readonly string[]>> = {},
  unpersisted: Record<string, Partial<Record<SourceLinkKind, boolean>>> = {},
): SourceSelections {
  const stored = loadSourceSelections()
  const next: SourceSelections = { ...stored }
  // Slots this window holds a refused write for, plus the active slot (whose
  // transcript gates adoption). Everything else is taken from storage as-is.
  const reconcile = new Set([...Object.keys(unpersisted), ...(activeSlot ? [activeSlot] : [])])
  for (const slot of reconcile) {
    const incoming = stored[slot]
    const own = previous[slot]
    const refused = unpersisted[slot] ?? {}
    const merged: Partial<Record<SourceLinkKind, string>> = {}
    for (const kind of SOURCE_KINDS) {
      const candidate = incoming?.[kind] ?? ''
      // The transcript check applies only to the slot on screen — it is the one
      // whose reconciliation would answer an unusable value with a write.
      const showable = slot !== activeSlot || (available[kind] ?? []).includes(candidate)
      const usable = Boolean(candidate) && !refused[kind] && showable
      const value = usable ? candidate : (own?.[kind] ?? '')
      if (value) merged[kind] = value
    }
    if (Object.keys(merged).length) next[slot] = merged
    else delete next[slot]
  }
  return sameSelections(previous, next) ? previous : next
}

/** Persist recent per-slot seen sources without allowing unbounded growth. */
export function persistSeenPullRequestLinks(
  seenBySlot: Map<string, Set<string>>,
): boolean {
  const persisted: Array<[string, string[]]> = []
  const entries = [...seenBySlot.entries()]
  let remainingUrls = MAX_PERSISTED_SOURCE_URLS
  for (
    let index = entries.length - 1;
    index >= 0 && persisted.length < MAX_PERSISTED_SOURCE_SLOTS && remainingUrls > 0;
    index -= 1
  ) {
    const [slot, seen] = entries[index]
    if (!slot || slot.length > MAX_PERSISTED_SLOT_LENGTH) continue
    const urls: string[] = []
    for (const value of seen) {
      if (
        value.length > MAX_PERSISTED_SOURCE_URL_LENGTH
        || urls.length >= MAX_PULL_REQUEST_SOURCES
        || urls.length >= remainingUrls
      ) continue
      if (isCanonicalStoredUrl(value)) urls.push(value)
    }
    if (!urls.length) continue
    remainingUrls -= urls.length
    persisted.unshift([slot, urls])
  }
  return safeSetItem(SEEN_SOURCES_STORAGE_KEY, JSON.stringify(persisted))
}
