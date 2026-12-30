import type { ConnectionCallsGrant } from './connectionCallGrant'
import { i18nT } from '../../i18n/t'
import type { BackendStatus } from '../../utils/backendStatus'
import type { AgentToolGrant } from './agentTools'
import type { DeclaredOwnerAction } from './ownerActions'

/** An app row's `composerActionGrant`: the approved composer buttons, and the ids
 *  of the ones an update added that wait (`apps/composer_action_grants.py`). */
export interface ComposerActionGrantRow {
  actions?: Array<{ id?: string; title?: string; icon?: string }>
  staged?: string[]
}

/** An app row's `linkPreviewGrant`: approved hosts and text patterns, and the ones held back. */
export interface LinkPreviewGrantRow {
  hosts?: string[]
  textPatterns?: string[]
  stagedHosts?: string[]
  stagedTextPatterns?: string[]
  /** Whole URLs (query and fragment) approved, and asked for but waiting. */
  fullUrl?: boolean
  stagedFullUrl?: boolean
}

/** An app row's `messageActionGrant` (`apps/message_action_grants.py`): each action
 *  at its approved reach, and the `<id>:role:<role>` / `<id>:format:markdown`
 *  entries an update holds back. */
export interface MessageActionGrantRow {
  actions?: { id: string; title: string; roles: string[]; format: string; maxChars: number; popover?: { width?: number; maxHeight?: number } }[]
  staged?: string[]
}

/** An app row's `linkOpenGrant`: approved hosts, and the ones an update holds back. */
export interface LinkOpenGrantRow {
  hosts?: string[]
  stagedHosts?: string[]
  /** Whole URLs (query and fragment) approved, and asked for but waiting. */
  fullUrl?: boolean
  stagedFullUrl?: boolean
}

/** An app row's `selectionActionGrant`: item ids the owner approved, and changed entries that wait. */
export interface SelectionActionGrantRow {
  approved?: string[]
  /** Grant entries (`<id>:<sources>:<min>-<max>:<effects>`) an update added or changed. */
  staged?: string[]
}

/**
 * Shared types for the Apps page (Discover + Library) surfaces.
 *
 * ``RegistryApp`` mirrors the backend ``app-registry.json`` schema (core file
 * or federated external registry index) after ``registry_pipeline/`` enrichment:
 *  - ``_registry``: source registry name tagged by ``_load_external_registries``
 *    (absent for core-file entries and for built-ins merged client-side).
 *  - ``featured``: curator flag carried on registry INDEX entries (not
 *    app.json) — ``true`` or a number for explicit ordering (lower first).
 */
export type RegistryApp = {
  name: string
  displayName: string
  description: string
  version: string
  author: string
  icon?: string
  iconUrl?: string
  // Dark-appearance variant of iconUrl. Raster icons have fixed bytes, so an
  // app that must read well on both backgrounds ships two files; first-party
  // /app-assets/ SVGs are inlined and repaint from theme tokens instead.
  iconUrlDark?: string
  tags?: string[]
  highlights?: string[]
  useCases?: string[]
  configuration?: string[]
  /** Store-page links from app.json, validated server-side (`apps/store_links.py`). */
  links?: { label: string; url: string }[]
  screenshots?: string[]
  heroImage?: string
  heroImageDark?: string
  heroImageDetail?: string
  heroImageDetailDark?: string
  license?: string
  repo?: string
  /** Server-resolved clone target shown and echoed by the trust consent flow. */
  trustRepository?: string
  branch?: string
  featured?: boolean | number
  /**
   * GitHub star count baked into git-type third-party rows by the publisher.
   * Display-only; the server sanitizes it to a non-negative int
   * (``_apply_trust_fields``) and built-ins never carry it.
   */
  stargazersCount?: number
  /**
   * When the app's repository was last updated: ISO 8601 UTC (`2026-10-27T21:33:03Z`),
   * baked into git-type catalog rows by the publisher. Absent means unknown (built-ins
   * and release entries); the Discover "Recently updated" sort lists those last.
   */
  updatedAt?: string
  _registry?: string
  /**
   * Server-computed trust fields — the API trust boundary of
   * ``/api/apps/registry`` (``_apply_trust_fields`` in
   * ``registry_pipeline/catalog.py``). Optional only because rows from an
   * older gateway lack them; when present they are authoritative and the
   * client must not re-derive trust from ``_registry`` absence.
   */
  // 'core' is the pre-migration spelling of 'official'; both mean "an app WE
  // list", the bundled index being the offline seed of that list.
  provenance?: 'official' | 'core' | 'external' | 'builtin'
  verified?: boolean
  installed: boolean
  installedVersion?: string
  /**
   * `"market"` when the installed app of this name came from a Kiro Space store
   * (its source is `market:<ref>@<n>`). The row then offers no Update: that would
   * reinstall it from this git row.
   */
  installedFrom?: 'market'
  enabled?: boolean
  updateAvailable?: boolean
  origin?: string     // "builtin" | "registry" | "local" | "external"
  resources?: string  // "gateway" | "app"
  lifecycle?: string  // "gateway" | "app" | "locked"
  platform?: { os?: string[]; installMode?: string; clientInstall?: { shell?: string; postInstall?: string }
    // Set when the app's UI needs the Electron shell (native windows,
    // global shortcuts, tray). A UX gate only — the marker is client-side.
    requiresDesktopApp?: boolean }
  manifest?: {
    permissions?: { api?: string[]; sessionApproval?: boolean; memberThreads?: boolean; workerAutoApprove?: boolean; chatSlots?: boolean; hiddenSessions?: boolean; chatLaunch?: unknown; reachableByUserSessions?: string[]; desktopCapabilities?: string[]; browser?: string[]; webhookSource?: boolean; mcpInventory?: boolean; sandboxedChildren?: boolean; githubCli?: string[]; crewApi?: string[]; awsCli?: string[]; workflows?: string[]; kasSession?: unknown; members?: boolean; unattended?: boolean; slack?: boolean; pods?: boolean; pullRequests?: boolean; hosts?: boolean; webhookConnections?: boolean; hostData?: string[] }
    mcpServers?: Record<string, McpServerView>
    platform?: { requiresDesktopApp?: boolean }
    /** The manifest `agentTools` block, as written: the install card lists its tools. */
    agentTools?: unknown
    /** The manifest `ownerActions` block, as written: the install card lists its kinds. */
    ownerActions?: unknown
  }
}

/**
 * Why a former built-in's move to its registry copy is waiting or blocked. Mirrors
 * the gateway's closed set (`/api/apps` `adoption.reason`).
 */
export type AdoptionReasonCode =
  // Transient: retried with backoff.
  | 'network_unreachable' | 'network_timeout' | 'http_status' | 'disk_full' | 'config_unreadable'
  | 'stage_io_failed'
  // Deterministic, re-checked each boot without a network call.
  | 'admission_denied' | 'trust_conflict' | 'trust_overlay_owned' | 'permission_widening'
  | 'platform_mismatch' | 'host_too_old' | 'host_sdk_too_old'
  // Deterministic, never retried for this pin.
  | 'commit_not_found' | 'archive_digest_mismatch' | 'tree_digest_mismatch'
  | 'manifest_identity_mismatch' | 'version_mismatch' | 'tree_requires_build' | 'tree_has_link'
  | 'tree_unportable_name' | 'tree_too_large' | 'pinned_feature_unsupported'

/**
 * The gateway's adoption state for a former built-in (`/api/apps` `adoption`),
 * present only for an app the wheel pins for adoption.
 */
export interface AppAdoptionRow {
  state: 'pending' | 'staged' | 'blocked' | 'adopted'
  /** Present only while `state` is `'pending'` (the last transient failure) or `'blocked'`. */
  reason?: AdoptionReasonCode
  /** Beside `reason`, when this Kiro Crew ships no copy of the app that could run until then. */
  copyGone?: boolean
  /** Present only once adopted, for a record whose source is the pinned repository.
   *  Copied from the wheel's pin, never from the app's manifest. */
  legacyNav?: { route: string; icon: string }
  /** The installed manifest's `minKiroCrewVersion` is newer than this host. */
  hostTooOld?: boolean
}

/**
 * The grant rows an installed app's record carries (``manager_lookup``) for each grant family
 * an update can hold back: what the owner approved and what waits for them. The store's
 * `InstalledApp` and the detail page's `AppInfo` both read them.
 */
export type StagedGrantRows = {
  /** Whether the owner approved `permissions.workerAutoApprove`; absent when undeclared. */
  workerAutoApproveGrant?: { approved: boolean; staged: boolean }
  /** Whether the owner approved `permissions.members`; absent when undeclared. */
  membersGrant?: { approved: boolean; staged: boolean }
  /** Whether the owner approved `permissions.unattended`; absent when undeclared. */
  unattendedGrant?: { approved: boolean; staged: boolean }
  /** Whether the owner approved `permissions.slack`; absent when undeclared. */
  slackGrant?: { approved: boolean; staged: boolean }
  /** Whether the owner approved `permissions.pods`; absent when undeclared. */
  podsGrant?: { approved: boolean; staged: boolean }
  /** Whether the owner approved `permissions.pullRequests`; absent when undeclared. */
  pullRequestsGrant?: { approved: boolean; staged: boolean }
  /** Whether the owner approved `permissions.hosts`; absent when undeclared. */
  hostsGrant?: { approved: boolean; staged: boolean }
  /** Whether the owner approved `permissions.webhookConnections`; absent when undeclared. */
  webhookConnectionsGrant?: { approved: boolean; staged: boolean }
  /** `permissions.reachableByUserSessions` verbs the owner approved, and the ones an update holds back; absent when undeclared. */
  userSessionReachGrant?: { approved: string[]; staged: string[] }
  /** `permissions.desktopCapabilities` the owner approved, and the ones an update holds back; absent when undeclared. */
  desktopCapabilitiesGrant?: { approved: string[]; staged: string[] }
  /** `ui.frameSources` origins the owner approved, and the ones an update or edit holds back; absent when undeclared. */
  frameSourcesGrant?: { approved: string[]; staged: string[] }
  /** `permissions.browserSites` pages the owner approved, and the ones waiting; absent when undeclared. */
  browserSitesGrant?: { approved: string[]; staged: string[] }
  /** `permissions.kiroOperations` the owner approved, and the ones waiting; absent when undeclared. */
  kiroOperationsGrant?: { approved: string[]; staged: string[] }
  /** `permissions.connectionCalls` `<connection>/<tool>` entries the owner approved, and the ones waiting; absent when undeclared. */
  connectionCallsGrant?: ConnectionCallsGrant
  /** `permissions.harnessRequirements` guarantees the owner approved, and the ones waiting; absent when none is known. */
  harnessRequirementsGrant?: { approved: string[]; staged: string[] }
  /** `permissions.githubCli` commands: approved, and held for the owner (apps/github_cli_commands.py). */
  githubCliGrant?: { approved: string[]; staged: string[] }
  /** `permissions.crewApi` scopes: approved, and held for the owner (apps/crew_api_grant.py). `unknown`: the approval could not be read, so nothing is listed as waiting. `ownBots`, on the detail row and for the owner alone: the Bots the App made, null when they could not be read. */
  crewApiGrant?: { approved: string[]; staged: string[]; unknown?: boolean; ownBots?: string[] | null }
  /** `permissions.awsCli` operations: approved, and held for the owner (apps/aws_cli_operations.py). */
  awsCliGrant?: { approved: string[]; staged: string[] }
  /** `permissions.workflows` ids: approved, and held for the owner (apps/app_workflows.py). */
  workflowsGrant?: { approved: string[]; staged: string[] }
  /** `permissions.kasSession` entries (`mode:<id>`, `setting:<key>`): approved, and held for the owner (apps/kas_session_grant.py). */
  kasSessionGrant?: { approved: string[]; staged: string[] }
  /** The `ownerActions` kinds the owner approved, and the ones an install or update holds back. */
  ownerActionsGrant?: { approved: DeclaredOwnerAction[]; staged: DeclaredOwnerAction[] }
  /** `permissions.hostData` entries: approved, and held for the owner (apps/host_data_grants.py). */
  hostDataGrant?: { approved: string[]; staged: string[] }
  /** `permissions.browserRecipes` the owner approved, the ones waiting, the watch ones split by the separate run-by-itself yes, and whether the `app_browser_sdk` preview is on; grant entries, absent when undeclared. */
  browserRecipesGrant?: { approved: string[]; staged: string[]; watchOn?: string[]; watchOff?: string[]; preview?: boolean }
  /** Third-party `agentTools` the owner approved, the ones an install or update holds back, and the ones the owner turned off; absent when none. */
  agentToolsGrant?: { approved: AgentToolGrant[]; staged: AgentToolGrant[]; revoked?: AgentToolGrant[] }
  /** `permissions.browser` verbs the owner approved, the ones waiting, and whether the `app_browser_sdk` preview is on; absent when undeclared. */
  browserGrant?: { approved: string[]; staged: string[]; preview: boolean }
}

/** Installed app shape from ``GET /api/apps`` (mirrors app manager records). */
export type InstalledApp = StagedGrantRows & {
  name: string
  version: string
  displayName: string
  enabled: boolean
  sessionApprovalConsentPending?: boolean
  /** Approved api/events entries, present only while an update's new ones await approval. */
  approvedGrants?: { api?: string[]; events?: string[]; bots?: string[] }
  /** Approved link-preview hosts and text patterns, and the ones an update holds back. */
  linkPreviewGrant?: LinkPreviewGrantRow
  /** Approved message actions, and the entries an update holds back. */
  messageActionGrant?: MessageActionGrantRow
  /** Approved link-open hosts, and the ones an update holds back. */
  linkOpenGrant?: LinkOpenGrantRow
  composerActionGrant?: ComposerActionGrantRow
  /** Approved selection-action items, and the changed ones an update holds back. */
  selectionActionGrant?: SelectionActionGrantRow
  installedAt: string
  source?: string
  origin?: string     // "builtin" | "registry" | "local" | "external"
  /**
   * The git URL this app was installed from, recorded at install time. It is
   * the only repo identifier that survives independently of the store's
   * registry caches, so art resolution falls back to it when neither the row
   * nor the manifest names a repo. Empty on a built-in, a local-directory
   * install, and on records written before provenance was captured.
   */
  sourceUrl?: string
  /** Server-normalized source URL used as the trust-consent scope. */
  trustRepository?: string
  resources?: string  // "gateway" | "app"
  lifecycle?: string  // "gateway" | "app" | "locked"
  migratedTo?: string
  orphaned?: boolean
  updateAvailable?: boolean
  /**
   * Live backend process status, present on a `GET /api/apps` row when the app
   * runs a tracked backend. `restart_exhausted` is set when that backend is
   * repeatedly failing to restart (see `backendStatus.ts`); the rest mirror the
   * tracking record.
   */
  backend_status?: BackendStatus
  /** Present for a former built-in the gateway moves to its registry copy. */
  adoption?: AppAdoptionRow
  /**
   * The app's `ui.startup` module and whether this dashboard may mount it, from
   * `apps/startup_modules.py`. Absent when the app declares none. Only `admitted`
   * mounts; the gateway recomputes it on every read.
   */
  startup?: { entry: string; state: 'admitted' | 'needs-approval' | 'denied'; reason: string; digest?: string }
  manifest: {
    name: string
    version: string
    displayName: string
    description: string
    author: string
    /** The manifest `agentTools` block, as written: the install card lists its tools. */
    agentTools?: unknown
    /** The manifest `ownerActions` block, as written: the install card lists its kinds. */
    ownerActions?: unknown
    agents?: string[]
    skills?: string[]
    sops?: string[]
    crons?: { name: string }[]
    tags?: string[]
    jobFamilies?: string[]
    ui?: {
      entry?: string
      pages?: { route: string; label: string; icon: string }[]
      /**
       * Host surfaces this app replaces while enabled. Serialized by the manifest
       * but previously undeclared here, so a reader outside `overlaySlots.ts` (which
       * carries its own record type) could not see it.
       */
      overlays?: { id: string; replaces: string }[]
    }
    /**
     * Rows this app adds to host-owned surfaces. Declared here for the same reason
     * `ui.overlays` above is: the manifest serializes it, and a reader outside
     * `contributedCommands.ts` (which carries its own record type, and validates the
     * shape because this data is third-party) could not otherwise see the field
     * exists. Left as `unknown` on purpose — the only code allowed to decide what a
     * contribution IS is the module that checks it. `panelTabs` is read the same way,
     * by `hooks/panelTabRegistry.ts`.
     */
    contributes?: {
      commands?: unknown
      panelTabs?: unknown
      messageActions?: unknown
    }
    /** Normalized by `mcpServerConfigs`: object entries only, display fields typed. */
    mcpServers?: Record<string, McpServerView>
    permissions?: {
      api?: string[]
      events?: string[]
      mcpTools?: string[]
      storage?: boolean
      cron?: boolean
      network?: boolean
      sessionApproval?: boolean
      memberThreads?: boolean
      workerAutoApprove?: boolean
      chatSlots?: boolean
      hiddenSessions?: boolean
      chatLaunch?: unknown
      reachableByUserSessions?: string[]
      desktopCapabilities?: string[]
      /** `permissions.browser` verbs (apps/browser_sdk.py). */
      browser?: string[]
      webhookSource?: boolean
      /** `permissions.mcpInventory` (apps/mcp_inventory_sdk.py). */
      mcpInventory?: boolean
      /** Long-lived sandboxed children of its own (apps/backend_sdk/children.py). */
      sandboxedChildren?: boolean
      /** The gh commands the gateway runs for it (apps/github_cli_commands.py). */
      githubCli?: string[]
      /** The Crew API scopes of its installed grant (apps/crew_api_grant.py). */
      crewApi?: string[]
      /** The AWS CLI operations it runs through the gateway's chokepoint (apps/aws_cli_sdk.py). */
      awsCli?: string[]
      /** The workflows it ships and runs as itself (apps/app_workflows.py). */
      workflows?: string[]
      /** The KAS modes and settings keys its own chats may start with (apps/kas_session_grant.py). */
      kasSession?: { modes?: string[]; settings?: string[] }
      /** Bots of its own it creates, runs and retires (apps/app_members_sdk.py). */
      members?: boolean
      /** Its own agents' tasks run with nobody watching (apps/agent_turn_unattended.py). */
      unattended?: boolean
      /** Its own messages in the Slack channels the owner set up (apps/slack_sdk.py). */
      slack?: boolean
      /** A pinned pod's API, and its sign-in link for the owner (apps/pods_sdk.py). */
      pods?: boolean
      /** Reads of a pull request and its checks under the owner's code site sign-in (apps/source_sdk.py). */
      pullRequests?: boolean
      /** Its own remote hosts through core's cloud launcher, inside the owner's limits (apps/hosts_sdk.py). */
      hosts?: boolean
      /** Webhook tokens for its own Bots and chats (apps/webhook_connections_sdk.py). */
      webhookConnections?: boolean
      /** The gateway's own records it reads or edits (apps/host_data_grants.py). */
      hostData?: string[]
      /** Bot scopes, `"read"` and `"wake"` (apps/bot_grants.py). */
      bots?: string[]
    }
    setup?: { onInstall?: string; onUpdate?: string; onUninstall?: string; onEnable?: string; onDisable?: string }
    minKiroCrewVersion?: string
    iconPath?: string
    repo?: string
    screenshots?: string[]
    /** Dark-appearance screenshots, when the manifest ships a second set. */
    screenshotsDark?: string[]
    heroImage?: string
    heroImageDark?: string
    // The wide detail-page banners. Ten of the twelve builtins ship them, but
    // they were absent from this shared type, so `AppsPage` could not forward
    // them to the Discover catalog even though `AppDetailPage` renders them.
    heroImageDetail?: string
    heroImageDetailDark?: string
    highlights?: string[]
    useCases?: string[]
    configuration?: string[]
    license?: string
    iconUrl?: string
    iconUrlDark?: string
    iconPathDark?: string
    openCommand?: string
    hidden?: boolean
    /** The app's own listing copy per locale (`l10n` in app.json); see `appL10nText`. */
    l10n?: unknown
  }
}

/** Filter identity, not a display name: external ids cannot alias host buckets. */
export function sourceKey(app: Pick<RegistryApp, 'origin' | '_registry'>): string {
  if (app._registry) return `registry:${app._registry}`
  if (app.origin === 'builtin') return '__builtin__'
  return '__core__'
}

/** The row keeps its raw name for display and metadata lookups. */
export function sourceRowKey(row: { name: string; builtin: boolean }): string {
  return row.builtin ? row.name : sourceKey({ _registry: row.name })
}

/**
 * Human label for the registry an app came from (trust provenance).
 *
 * The server-computed ``provenance`` field is authoritative
 * (``_apply_trust_fields`` in ``registry_pipeline/catalog.py`` computes it
 * where the ``_registry`` tag is applied and overwrites anything an index
 * publishes). The ``_registry`` tag is still checked FIRST: it is equally
 * server-attached, and a row carrying it is external by construction — so
 * a ``provenance`` value smuggled through an OLDER gateway (which copies
 * index keys verbatim and computes nothing) can never relabel an external
 * row as built-in or official. The ``origin`` fallback exists only for rows
 * from older gateways that emit neither field.
 *
 * ``'core'`` is the previous spelling of ``'official'`` and is accepted for as
 * long as a client can meet an older gateway. Both mean "an app WE list": the
 * bundled ``app-registry.json`` is the offline seed of that list, not a
 * separate kind of app.
 */
export function sourceLabel(app: Pick<RegistryApp, '_registry' | 'origin' | 'provenance'>): string {
  if (app._registry) return app._registry
  if (app.provenance === 'builtin') return i18nT('components.appstore.types.built_in')
  if (app.provenance === 'official' || app.provenance === 'core') {
    return i18nT('components.appstore.types.kirocrew_registry')
  }
  // An installed record carries no ``provenance``: a local install claims no registry.
  if (app.origin === 'local') return i18nT('appStoreSources.local')
  // Legacy fallback (older gateway: no ``provenance`` field).
  if (app.origin === 'builtin') return i18nT('components.appstore.types.built_in')
  return i18nT('components.appstore.types.kirocrew_registry')
}

/**
 * The verified mark asserts FIRST-PARTY provenance, so it must never be
 * awardable from manifest or index content: the badge sits next to an Install
 * button that runs setup code with gateway privileges.
 *
 * The server-computed ``verified`` field is authoritative when present
 * (``_apply_trust_fields`` in ``registry_pipeline/catalog.py`` overwrites
 * anything an index publishes). ``_registry`` is still rejected BEFORE it:
 * the tag is equally server-attached and the server never emits
 * ``verified: true`` on a tagged row, so this order only differs for a
 * ``verified`` smuggled through an OLDER gateway that copies index keys
 * verbatim — exactly the case that must lose. The ``origin``/``author``
 * derivation below is the legacy fallback for rows from older gateways that
 * emit neither field; genuine built-ins merged client-side set
 * ``verified: true`` directly and never carry ``_registry``.
 */
export function isVerified(app: Pick<RegistryApp, 'origin' | 'author' | '_registry' | 'verified'>): boolean {
  if (app._registry) return false
  if (typeof app.verified === 'boolean') return app.verified
  // Legacy fallback (older gateway: no ``verified`` field).
  if (app.origin === 'builtin') return true
  return (app.author || '').toLowerCase() === 'kirocrew'
}

/** The ``source`` prefix ``install_from_registry`` records on a cloned app. */
const REGISTRY_SOURCE_PREFIX = 'registry:'

/**
 * Whether an installed app's bytes came from a registry clone rather than from a
 * directory on this machine.
 *
 * This is the discriminator ``handle_update_app`` itself branches on, and the two
 * refresh paths are not interchangeable: a registry-sourced app is re-cloned
 * through ``/api/apps/registry/install``, while an app installed from a path is
 * re-copied from that path by ``POST /api/apps/{name}/update``. A local-source app
 * has no registry row at all, so sending it down the registry path fails with
 * "not found in registry" however it was installed.
 *
 * ``origin`` is the fallback for a record written before ``source`` was stored —
 * the same secondary signal ``manager.py`` accepts for the same question. It is
 * also the fallback when ``source`` is present but not a string: the detail page
 * spreads a CATALOG row into its app object when the installed-record fetch
 * fails, and ``registry_pipeline/`` copies index keys verbatim for a row it has
 * not installed, so an external index can publish ``source: {type: "git"}``. The
 * declared type says ``string``, but the payload is untrusted and this runs
 * inside the ``autoAction`` effect — an unguarded ``startsWith`` throws there and
 * Sync never dispatches at all.
 */
export function isRegistrySourced(app: Pick<InstalledApp, 'source' | 'origin'>): boolean {
  const source = app.source
  if (typeof source === 'string' && source) return source.startsWith(REGISTRY_SOURCE_PREFIX)
  return app.origin === 'registry'
}

/**
 * Whether an installed app came from a Kiro Space store (`market:<ref>@<n>`).
 *
 * Such an app has no Sync and no Update yet: its recorded source is not a folder,
 * and the gateway refuses both (`app_update_market_source`). Same untrusted-shape
 * guard as {@link isRegistrySourced}.
 */
export function isMarketSourced(app: Pick<InstalledApp, 'source'>): boolean {
  return typeof app.source === 'string' && app.source.startsWith('market:')
}

/** One Kiro Space store the build offers (`GET /api/apps/market/registries`). */
export type MarketRegistryOffer = { id: string; label: string; web: string }

/** A store's sign-in state; `detail` says why it is `unknown`, when known. */
export type MarketRegistryStatus = {
  state: 'signed_in' | 'needs_sign_in' | 'no_access' | 'unknown'
  account: string
  detail?: 'cli_missing' | 'cli_outdated'
}

export type MarketRegistriesResponse = {
  offers: MarketRegistryOffer[]
  added: string[]
  status: Record<string, MarketRegistryStatus>
}

/** A number the store gave (`ok`), did not give (`absent`) or could not read. */
export type MarketCount = { status: 'ok'; value: number } | { status: 'absent' | 'unavailable' }

/** One app listing in a Kiro Space store, as the gateway shapes it. */
export type MarketListingRow = {
  registry: string
  ref: string
  name: string
  displayName: string
  summary: string
  category: string
  tags: string[]
  publisher: string
  latestVersion: number | null
  latestSemver: string
  trust: string
  official: boolean
  canPublish: boolean
  rating: MarketCount
  ratingCount: MarketCount
  downloads: MarketCount
  installed: boolean
  installedVersion: number | null
  /** An app of this name is installed from another source. */
  nameTaken: boolean
  lastPublishedAt?: string
}

/** A failed store read: the code, and the status read again after it. */
export type MarketReadError = { code: string }

export type MarketListingsResponse = {
  ok: boolean
  registry: string
  status: MarketRegistryStatus
  /** The account the rows were read for; `''` with no rows. */
  account: string
  rows: MarketListingRow[]
  truncated: boolean
  error?: MarketReadError
}

export type MarketListingResponse = {
  ok: boolean
  registry: string
  status: MarketRegistryStatus
  /** The account the listing was read for; `''` without one. */
  account: string
  listing: MarketListingRow | null
  error?: MarketReadError
}

/** A store sign-in view: a device code and the page to approve it on. */
export type MarketSignInView = {
  ok: boolean
  registry: string
  state?: string
  reason?: string
  code?: string
  approvalPage?: string
}

/** The confirm data `POST /api/apps/market/install` answers (`build_confirm`). */
export type MarketInstallConfirm = {
  app: { ref: string; version: number; appVersion: string; publisher: string; sha256Prefix: string }
  components: { kind: string; name: string; sha256Prefix: string }[]
  permissions: {
    notice: string
    commands: string[]
    network: string[]
    files: string[]
    background: string[]
    mcpServers: string[]
    agents: string[]
  }
  size: number
  trustLabel: string
}

/**
 * Sanitize a self-reported GitHub star count for display.
 *
 * Internal to `normalizeRegistryApp`: every surface that renders a registry
 * row (Discover and `AppDetailPage`) normalizes the `listRegistry()` payload
 * where it is fetched, so this has exactly one caller. An older gateway does not sanitize this field
 * server-side and external indexes are user-supplied JSON, so the client must
 * hold the line alone: only a safe non-negative integer renders (`1e308` is
 * finite but compact-formats into hundreds of digits; `NaN`/`-1`/`3.5` are
 * `typeof number` and would pass a bare typeof gate).
 */
function sanitizeStargazersCount(v: unknown): number | undefined {
  return typeof v === 'number' && Number.isSafeInteger(v) && v >= 0 ? v : undefined
}

/** One `mcpServers` entry as the detail page's MCP card reads it. */
export interface McpServerView {
  url?: string
  command?: string
  autoApprove?: string[]
  [key: string]: unknown
}

/**
 * `mcpServers` from third-party app.json. The manifest parser checks only that
 * the map is an object, so an entry can be `null`, a string, or carry a
 * non-list `autoApprove`; keep object entries and type the fields the card
 * renders, so one bad entry cannot take the page down.
 */
export function mcpServerConfigs(v: unknown): Record<string, McpServerView> | undefined {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return undefined
  // `fromEntries` defines each name as an own key, so a server named
  // `__proto__` (a plain JSON key the backend registers and launches) stays
  // listed instead of hitting the object-literal prototype setter.
  return Object.fromEntries(
    Object.entries(v as Record<string, unknown>)
      .filter(([, raw]) => raw && typeof raw === 'object' && !Array.isArray(raw))
      .map(([name, raw]) => {
        const c = raw as Record<string, unknown>
        const view: McpServerView = {
          ...c,
          url: typeof c.url === 'string' ? c.url : undefined,
          command: typeof c.command === 'string' ? c.command : undefined,
          autoApprove: Array.isArray(c.autoApprove) ? c.autoApprove.filter((t): t is string => typeof t === 'string') : [],
        }
        return [name, view]
      }),
  )
}

/**
 * A store row's `manifest.permissions`, read the way the manifest parser grants
 * them (`Permissions.from_dict`): a yes/no grant only on a literal `true`, a list
 * grant only from a real list of strings, `memory` only as a string. The row
 * carries the raw app.json block, so `"storage": "false"` or `"api": "/x"`
 * would otherwise show as granted or reach `.map`.
 */
export function storePermissions(v: unknown): Record<string, unknown> | undefined {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return undefined
  const p = v as Record<string, unknown>
  const list = (x: unknown) => (Array.isArray(x) ? x.filter((s): s is string => typeof s === 'string') : [])
  const out: Record<string, unknown> = { ...p }
  for (const k of ['api', 'events', 'mcpTools', 'reachableByUserSessions']) out[k] = list(p[k])
  for (const k of ['storage', 'network', 'cron', 'sessionApproval', 'memberThreads', 'workerAutoApprove']) out[k] = p[k] === true
  out.memory = typeof p.memory === 'string' ? p.memory : ''
  return out
}

/**
 * Normalize a registry row for rendering.
 *
 * ``registry_pipeline/manifests.py`` intentionally yields a MINIMAL index row
 * when an app's ``app.json`` fetch fails (name/repo only, no display fields),
 * and external registries are user-supplied JSON — so display fields can be
 * missing or the wrong type. Every consumer sorts, lowercases, and renders
 * these, so coerce once at the query boundary instead of defending at each
 * call site.
 */
export function normalizeRegistryApp(raw: RegistryApp): RegistryApp {
  const str = (v: unknown, fallback = '') => (typeof v === 'string' ? v : fallback)
  const name = str(raw?.name)
  return {
    ...raw,
    name,
    displayName: str(raw?.displayName, name),
    description: str(raw?.description),
    version: str(raw?.version, '0.0.0'),
    author: str(raw?.author),
    tags: Array.isArray(raw?.tags) ? raw.tags.filter((t): t is string => typeof t === 'string') : [],
    // The store page maps these; app.json is third-party, so a string or an
    // object here would otherwise reach `.map` (the installed path coerces too).
    highlights: Array.isArray(raw?.highlights) ? raw.highlights.filter((h): h is string => typeof h === 'string') : [],
    ...(raw?.manifest && typeof raw.manifest === 'object'
      ? {
          manifest: {
            ...raw.manifest,
            mcpServers: mcpServerConfigs(raw.manifest.mcpServers),
            permissions: storePermissions(raw.manifest.permissions),
          },
        }
      : {}),
    stargazersCount: sanitizeStargazersCount(raw?.stargazersCount),
  }
}

/**
 * Normalize an installed-app record for rendering — the ``InstalledApp``
 * counterpart of ``normalizeRegistryApp``.
 *
 * ``GET /api/apps`` mirrors on-disk app records, so a manifest field exists only
 * if the installed ``app.json`` published it: a hand-written or older app can
 * arrive with no ``manifest`` object at all, and every list-valued field is
 * independently optional. Defended per render site, that shape produces the
 * failure mode of #3689 — a ``!`` assertion whose guard lives in another
 * expression and drifts out of step with it. Coerce once where the payload
 * enters the client instead, so the manifest object and its lists are always
 * there to read.
 *
 * Generic in the record type because normalization only fills gaps: fields a
 * caller carries beyond ``InstalledApp`` (``managed``, ``_newVersion``) survive,
 * and the call site keeps the type it already had.
 */
export function normalizeInstalledApp<T extends InstalledApp>(raw: T): T {
  // A non-object payload is passed through untouched: filling a manifest into it
  // would invent a record the server never sent, and every caller already has to
  // handle the request having failed.
  if (!raw || typeof raw !== 'object') return raw
  const str = (v: unknown, fallback = '') => (typeof v === 'string' ? v : fallback)
  const strings = (v: unknown): string[] =>
    Array.isArray(v) ? v.filter((s): s is string => typeof s === 'string') : []
  // A `desktop` block the list moved out of the manifest for older desktop shells
  // (`apps/desktop_manifest.py`) goes back in: every reader here, the question that asks
  // the person to trust the app among them, sees all the windows it declares.
  const leftOut = (raw as { desktopLeftOut?: { desktop?: unknown } }).desktopLeftOut
  const manifest = {
    ...(leftOut && typeof leftOut === 'object' && leftOut.desktop ? { desktop: leftOut.desktop } : {}),
    ...raw.manifest,
  } as InstalledApp['manifest']
  const ui = (manifest.ui && typeof manifest.ui === 'object' ? manifest.ui : {}) as
    NonNullable<InstalledApp['manifest']['ui']>
  const name = str(raw?.name)
  const version = str(raw?.version, '0.0.0')
  const displayName = str(raw?.displayName, name)
  return {
    ...raw,
    name,
    version,
    displayName,
    manifest: {
      ...manifest,
      name: str(manifest.name, name),
      version: str(manifest.version, version),
      displayName: str(manifest.displayName, displayName),
      description: str(manifest.description),
      author: str(manifest.author),
      agents: strings(manifest.agents),
      skills: strings(manifest.skills),
      sops: strings(manifest.sops),
      tags: strings(manifest.tags),
      jobFamilies: strings(manifest.jobFamilies),
      highlights: strings(manifest.highlights),
      mcpServers: mcpServerConfigs(manifest.mcpServers),
      useCases: strings(manifest.useCases),
      configuration: strings(manifest.configuration),
      // Art fields, coerced here for the reason in this function's docstring: the
      // payload's entry point is where a wrong TYPE stops being every consumer's
      // problem. `screenshots` was coerced and its dark sibling was not, which is
      // how `"screenshotsDark": {}` reached a bare `.map`, and `"iconPath": {}` a
      // bare `startsWith` — each throwing on the surface that read it rather than
      // degrading. `repo` rides along because it is the base the others resolve
      // against, so a non-string there produces a nonsense request instead of none.
      iconUrl: str(manifest.iconUrl),
      iconUrlDark: str(manifest.iconUrlDark),
      iconPath: str(manifest.iconPath),
      iconPathDark: str(manifest.iconPathDark),
      heroImage: str(manifest.heroImage),
      heroImageDark: str(manifest.heroImageDark),
      heroImageDetail: str(manifest.heroImageDetail),
      heroImageDetailDark: str(manifest.heroImageDetailDark),
      repo: str(manifest.repo),
      screenshots: strings(manifest.screenshots),
      screenshotsDark: strings(manifest.screenshotsDark),
      // A cron entry is only useful for its name, which is also the only field
      // the dashboard reads, so an entry without one is dropped rather than
      // rendered as a blank row.
      crons: Array.isArray(manifest.crons)
        ? manifest.crons.filter(
            (c): c is { name: string } => !!c && typeof (c as { name?: unknown }).name === 'string',
          )
        : [],
      // Preserve ``ui.entry`` (and any extra keys) untouched: ``hasUI`` and
      // AppHost routing read entry truthiness, so injecting one would change
      // eligibility. Only ``pages`` is coerced; rows without a string route
      // are dropped because every consumer routes through ``pages[0].route``.
      ui: {
        ...ui,
        pages: Array.isArray(ui.pages)
          ? ui.pages.filter((p): p is NonNullable<typeof p> => !!p && typeof (p as { route?: unknown }).route === 'string')
          : [],
      },
    },
  } as T
}

/** ``normalizeInstalledApp`` over a ``GET /api/apps`` list payload. */
export function normalizeInstalledApps<T extends InstalledApp>(raw: T[]): T[] {
  return Array.isArray(raw) ? raw.map(normalizeInstalledApp) : raw
}
