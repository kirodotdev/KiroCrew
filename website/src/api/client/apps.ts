/**
 * The App Kit platform: the installed-app lifecycle, registries and the app
 * store, registry installs including the streamed install, registration, an
 * app's declared per-session status route, app-contributed file-menu
 * actions, and app-contributed Sessions New rows.
 */

import {
  normalizeInstalledApps,
  normalizeInstalledApp,
  type MarketInstallConfirm,
  type MarketListingResponse,
  type MarketListingsResponse,
  type MarketRegistriesResponse,
  type MarketSignInView,
} from '../../components/appstore/types'
import { i18nT } from '../../i18n/t'
import { SESSION_CONTROL_STATUS_PATH_RE } from '../../lib/sessionControlStatusPath'
import { ApiError, toApiError } from '../apiError'
import type { ClientTransport } from './transport'

/** Final payload resolved by installFromRegistryStream's SSE `done` event. */
export interface InstallStreamResult {
  ok?: boolean
  error?: string
  /**
   * Machine-readable failure code. The registry install path checks the
   * execution gate BEFORE cloning, so a third-party install can be refused with
   * `app_execution_denied` — and because the stream RESOLVES that refusal (SSE
   * `done`) instead of rejecting, the code has to travel on the result for the
   * consent modal to open at all.
   */
  code?: string
  /**
   * On an `app_trust_local_only` refusal: the repository this update installs
   * from, as the server normalized it. The update route takes it back as consent
   * proof (`updateApp(name, 'registry:' + name, trustRepository)`).
   */
  trustRepository?: string
  /** What the new version gains at once (`updateAsk.ts`), when the update waits for a yes to it. */
  version?: string
  added?: unknown
  consent?: string
  /** On a `git_unavailable` refusal: git's download page for the gateway host's OS. */
  downloadUrl?: string
  needsClientInstall?: boolean
  clientInstall?: { shell?: string; postInstall?: string }
}

/**
 * One row of `GET /api/apps/registries`, in either the `registries` (operator)
 * or `pinned` (build) list.
 *
 * `name` is the IDENTITY: the index cache path and every installed app's
 * `_registry` tag are keyed by it, so it is what per-registry counts and refresh
 * calls must use. `label` is a display name shown instead of it, and `review`
 * says how thoroughly the listings were reviewed before publication. Both are
 * display-only and neither changes the credential posture — that is `trust`
 * alone. The backend reports both empty on an operator row and drops them from a
 * PUT, because only the build may make either claim.
 */
export type ExternalRegistryRow = {
  name: string
  repo: string
  branch: string
  trust?: string
  label?: string
  review?: string
}

/** `GET/PUT /api/apps/{name}/bot-grants`: the ticked Bot slugs and the Bot scopes. */
/** `GET/PUT /api/apps/{name}/bot-memory`: the Bot memory the owner gives an app's
 * `bots:chat` grant. `read` unless the owner picks `read_write`; bot messaging serves
 * the app only at `read_write`. 404 `no_bots_chat_grant` while it holds no such grant. */
export type AppBotMemory = 'read' | 'read_write'

export interface AppBotGrants {
  bots: string[]
  /** Names of the Bots the app made itself and can use through the Crew API with no tick. */
  appCreatedBots?: string[]
  /** What the manifest's `permissions.bots` declares. */
  declaredScopes: string[]
  /** The declared scopes the owner approved; an update's new scope waits until then. */
  scopes: string[]
}

/** One field of an app's owner-only ceiling, as `app.json`'s `ownerCeilings` declares it. */
export interface AppOwnerCeilingField {
  key: string
  /** The app's own label for the field, shown as written. */
  label: string
  type: 'choice' | 'choices' | 'text' | 'pairs' | 'list'
  help?: string
  required: boolean
  choices?: { value: string; label: string }[]
  maxLength?: number
  maxItems?: number
  /** A `list` field's row fields. */
  fields?: AppOwnerCeilingField[]
}

/**
 * `GET /api/apps/{name}/owner-ceilings` row: one declared ceiling file. `values` is sent
 * only in a state a save may go over (`ok`, `absent`); `revision` goes back with a save.
 */
export interface AppOwnerCeiling {
  file: string
  title: string
  description?: string
  fields: AppOwnerCeilingField[]
  state: 'ok' | 'absent' | 'unreadable' | 'corrupt' | 'outside_shape' | 'refused'
  revision: string
  values?: Record<string, unknown>
  error?: string
  /** In a state the page cannot show (not `refused`): where the file is, to fix it by hand. */
  path?: string
  /** For `outside_shape`: the declared key whose stored value does not fit. */
  errorField?: string
}

export interface AppOwnerCeilings {
  ceilings: AppOwnerCeiling[]
}

/** One site on an app's browsing list: where it came from and where it stands. */
export interface AppBrowserSite {
  site: string
  /** `app`: the manifest's `permissions.browserSites` declares it; `owner`: the owner added it. */
  source: 'app' | 'owner'
  /**
   * `pending`: declared, not yet approved; `disabled`: the owner turned it off;
   * `removed`: declared, the owner removed it (never in force; only `add` acts on it).
   */
  status: 'approved' | 'pending' | 'disabled' | 'removed'
}

/** `GET/POST /api/apps/{name}/browser-sites`: every listed site, and the ones in force. */
export interface AppBrowserSites {
  sites: AppBrowserSite[]
  active: string[]
}

/** What the owner may do to one site. Only `add` widens what the app's agent may open. */
export type AppBrowserSiteAction = 'add' | 'remove' | 'disable'

/** The surfaces a contributed file-menu row can appear on. */
export type FileMenuSurface = 'file-overflow' | 'tree-context' | 'folder-row' | 'file-change-row'

/**
 * What core POSTs to a row's endpoint when it is activated.
 *
 * The PATH only — deliberately never file CONTENT. A contributed row is declared in a
 * manifest and needs no permission to exist, so shipping the bytes with the activation
 * would hand any app that declares one the contents of whatever file the reader clicked,
 * with no install-time declaration and no consent step. An app that needs the bytes reads
 * them through a route its own `permissions` cover.
 */
export interface FileMenuContext {
  surface: FileMenuSurface
  path: string
  kind?: 'file' | 'dir'
  root?: string
}

/** One standing grant: the owner's yes, given once, to one kind of an app's owner actions. */
export interface OwnerActionGrant {
  id: string
  app: string
  kind: string
  scope: { destination?: string; clean?: boolean; modes?: string[]; for_app?: string }
  uses_left: number | null
  created_at: number
  expires_at: number
}

export function createAppsEndpoints({ get, post, put, del, j, jApps, jfetch: fetch, sessionKeyHeader: _sk, checkSessionExpired, removeAuthBanner }: ClientTransport) {
  // A `relay_apps_teammate` refusal is kept by the transport (`refusedReads` in
  // `api/client.ts`), so a later ask of `/api/apps` makes no request (#32031).
  const listApps = (): Promise<ReturnType<typeof normalizeInstalledApps>> =>
    fetch('/api/apps').then(jApps).then(normalizeInstalledApps)
  const platform = {
    // --- Apps ---
    // Installed-app payloads are normalized HERE rather than in a queryFn. The
    // registry feed has one consumer, so `AppsPage` can narrow it at its own
    // `useQuery`; `/api/apps` has four (the Apps page, the left rail, the command
    // palette, the migration check), and normalizing per consumer is how the
    // fourth one gets forgotten. This is the boundary all four share.
    listApps,
    getApp: (name: string) => fetch('/api/apps/' + encodeURIComponent(name)).then(j).then(normalizeInstalledApp),
    getAppManifest: (name: string) => fetch('/api/apps/' + encodeURIComponent(name) + '/manifest').then(j),
    // The Bots the owner ticked for an app (`permissions.bots`), and its approved scopes.
    // An app's standing owner action grants: listed and ended here, made only by a card.
    getOwnerActionGrants: (name: string) => fetch('/api/owner-actions/grants?app=' + encodeURIComponent(name)).then(j) as Promise<{ grants: OwnerActionGrant[] }>,
    revokeOwnerActionGrant: (id: string) => post('/api/owner-actions/grants/revoke', { id }).then(j) as Promise<{ ok: boolean; revoked: number }>,
    getAppBotGrants: (name: string) => fetch('/api/apps/' + encodeURIComponent(name) + '/bot-grants').then(j) as Promise<AppBotGrants>,
    setAppBotGrants: (name: string, bots: string[]) => put('/api/apps/' + encodeURIComponent(name) + '/bot-grants', { bots }).then(j) as Promise<AppBotGrants>,
    getAppBotMemory: (name: string) => fetch('/api/apps/' + encodeURIComponent(name) + '/bot-memory').then(j) as Promise<{ memory: AppBotMemory }>,
    setAppBotMemory: (name: string, memory: AppBotMemory) => put('/api/apps/' + encodeURIComponent(name) + '/bot-memory', { memory }).then(j) as Promise<{ memory: AppBotMemory }>,
    // The pages an app's own agent may browse (`permissions.browserSites` and the
    // owner's own edits). The change is owner-only on the gateway.
    getAppBrowserSites: (name: string) => fetch('/api/apps/' + encodeURIComponent(name) + '/browser-sites').then(j) as Promise<AppBrowserSites>,
    changeAppBrowserSite: (name: string, action: AppBrowserSiteAction, site: string) => post('/api/apps/' + encodeURIComponent(name) + '/browser-sites', { action, site }).then(j) as Promise<AppBrowserSites>,
    // The settings only the owner changes, per ceiling file the app declares
    // (`ownerCeilings`). Both are owner-only on the gateway.
    getAppOwnerCeilings: (name: string) => fetch('/api/apps/' + encodeURIComponent(name) + '/owner-ceilings').then(j) as Promise<AppOwnerCeilings>,
    setAppOwnerCeiling: (name: string, file: string, values: Record<string, unknown>, revision: string) => put('/api/apps/' + encodeURIComponent(name) + '/owner-ceilings/' + encodeURIComponent(file), { values, revision }).then(j) as Promise<AppOwnerCeiling>,
    installApp: (source: string) => post('/api/apps/install', { source }).then(j),
    // grantsConsent names the staged entries the owner was shown; only those are approved.
    enableApp: (name: string, sessionApprovalConsent = false, grantsConsent?: { api: string[]; events: string[]; bots?: string[]; linkPreviewHosts?: string[]; linkPreviewTextPatterns?: string[]; linkPreviewFullUrl?: string[]; messageActions?: string[]; linkOpenHosts?: string[]; linkOpenFullUrl?: string[]; composerActions?: string[]; selectionActions?: string[]; workerAutoApprove?: string[]; members?: string[]; unattended?: string[]; slack?: string[]; pods?: string[]; pullRequests?: string[]; hosts?: string[]; webhookConnections?: string[]; reachableByUserSessions?: string[]; desktopCapabilities?: string[]; frameSources?: string[]; browserSites?: string[]; kiroOperations?: string[]; connectionCalls?: string[]; harnessRequirements?: string[]; githubCli?: string[]; crewApi?: string[]; awsCli?: string[]; workflows?: string[]; hostData?: string[]; browserRecipes?: string[]; browserRecipeWatch?: string[]; browser?: string[]; agentTools?: string[]; ownerActions?: string[] }, memberThreadsConsent = false, connectionCallGrants?: Record<string, string>) => post('/api/apps/' + encodeURIComponent(name) + '/enable', {
      sessionApprovalConsent,
      // Only a consent whose disclosure named member threads says so; the
      // server refuses a consent that omits a scope the live manifest declares.
      ...(sessionApprovalConsent && memberThreadsConsent ? { memberThreadsConsent: true } : {}),
      ...(grantsConsent ? { grantsConsent } : {}),
      // The sign-in each approved Connection tool was shown under; the server refuses a stale one.
      ...(connectionCallGrants ? { connectionCallGrants } : {}),
    }).then(j),
    // Takes approved `agentTools` entries out; owner only, and it does not enable the app.
    revokeAgentTools: (name: string, entries: string[]) => post('/api/apps/' + encodeURIComponent(name) + '/enable', { agentToolsRevoke: entries }).then(j),
    // Turns the whole app off and pauses its grant, so its Bots ask again too.
    disableApp: (name: string) => post('/api/apps/' + encodeURIComponent(name) + '/disable').then(j),
    /** `POST /api/browser/recipe-watch-off`: takes back one watch recipe's run-by-itself yes (owner only). */
    stopAppRecipeWatch: (name: string, recipe: string) => post('/api/browser/recipe-watch-off', { app: name, recipe }).then(j) as Promise<{ ok: boolean; removed?: boolean; error?: string }>,
    openApp: (name: string) => post('/api/apps/' + encodeURIComponent(name) + '/open').then(j),
    uninstallApp: (name: string, keepData = true, keepDependencies?: boolean, keepSpecific?: string[]) =>
      post('/api/apps/' + encodeURIComponent(name) + '/uninstall', {
        ...(keepData === false ? { purge_data: true } : {}),
        ...(keepDependencies ? { keep_dependencies: true } : {}),
        ...(keepSpecific?.length ? { keep_specific: keepSpecific } : {}),
      }).then(j),
    uninstallPreview: (name: string) =>
      fetch('/api/apps/' + encodeURIComponent(name) + '/uninstall/preview').then(j) as Promise<{
        app: string
        resources: { agents: string[]; skills: string[]; crons: string[] }
        dependencies: {
          removable: { id: string; type: string; reason: string }[]
          shared: { id: string; type: string; usedBy: string[]; reason: string }[]
          userInstalled: { id: string; type: string; reason: string }[]
        }
      }>,
    // `trustRepository` is the consent proof from an `app_trust_local_only`
    // refusal, sent with `source: registry:<name>` to switch the app's local-only
    // grant to that repository for this update (the server puts it back on failure).
    // `permissionsConsent` is the yes to what the new version adds (`updateAsk.ts`).
    updateApp: (name: string, source?: string, trustRepository?: string, permissionsConsent?: string) => post(
      '/api/apps/' + encodeURIComponent(name) + '/update',
      { ...(source ? { source } : {}), ...(trustRepository ? { trustRepository } : {}), ...(permissionsConsent ? { permissionsConsent } : {}) },
    ).then(j),
    migrateCleanup: (name: string) => del('/api/apps/' + encodeURIComponent(name) + '/migrate-cleanup').then(j),
    // apps is intentionally `any[]`: each page (AppsPage/MigrationPage/AppDetailPage)
    // narrows it to its own local RegistryApp shape at the call site. Typing it as
    // unknown[] here would break those structural assignments across files.
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    listRegistry: () => fetch('/api/apps/registry').then(j) as Promise<{ apps: any[]; catalogUnavailable?: boolean; catalogFetchSkipped?: boolean; registryStatus?: unknown[]; serverPlatform: { os: string; arch: string }; categoryOrder?: string[]; editorialSections?: unknown[]; usageScores?: unknown }>,
    listRegistries: () => fetch('/api/apps/registries').then(j) as Promise<{ registries: ExternalRegistryRow[]; pinned?: ExternalRegistryRow[] }>,
    updateRegistries: (registries: { name: string; repo: string; branch: string; trust?: string }[]) => put('/api/apps/registries', { registries }).then(j) as Promise<{ ok: boolean; registries: ExternalRegistryRow[]; newlyTrustedHosts: string[] }>,
    // Drops the server's on-disk caches of the published documents (catalog /
    // category order / editorial) so the NEXT listRegistry() is rebuilt from
    // fresh fetches instead of waiting out TTLs. A POST because it is a state
    // change (cache deletion + outbound fetches) and must sit behind the CSRF
    // boundary a GET query param would bypass. Deliberately NOT under
    // /api/apps/: that namespace grants an app named `registry` implicit
    // path ownership (token_auth._app_owns_path).
    refreshAppStore: () => post('/api/app-store/refresh').then(j) as Promise<{ ok: boolean }>,
    refreshRegistries: (repo?: string) => post('/api/apps/registries/refresh', repo ? { repo } : {}).then(j) as Promise<{ ok: boolean; refreshed: string[]; failed: string[]; results: { name: string; ok: boolean; reason?: string; host?: string; cached?: boolean }[]; apps: number; lastSyncedAt: string }>,
    // agentToolsConsent: the `agentTools` entries the trust card listed; only those are approved.
    installFromRegistry: (name: string, agentToolsConsent?: string[]) => post('/api/apps/registry/install', { name, ...(agentToolsConsent?.length ? { agentToolsConsent } : {}) }).then(j),
    /**
     * Stream install logs via SSE.  Calls `onLog` for each line and resolves
     * with the final result JSON when the install completes.
     */
    installFromRegistryStream: async (
      name: string,
      onLog: (line: string) => void,
      signal?: AbortSignal,
      agentToolsConsent?: string[],
      // The `pods`, `api`, `hosts` and `ownerActions` entries the same card listed (`listedGrantsConsent`).
      grantsConsent?: Record<string, string[]>,
      permissionsConsent?: string,
    ): Promise<InstallStreamResult> => {
      const listed = grantsConsent && Object.values(grantsConsent).some(entries => entries.length)
      const res = await fetch('/api/apps/registry/install-stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ..._sk },
        body: JSON.stringify({ name, ...(agentToolsConsent?.length ? { agentToolsConsent } : {}), ...(listed ? { grantsConsent } : {}), ...(permissionsConsent ? { permissionsConsent } : {}) }),
        signal,
      })
      if (!res.ok) {
        // A refusal answered before the stream opens (owner-only, a bad body, an
        // expired or stale-owner session) is a JSON error body: read it through
        // the shared parser every other call uses, so the page shows its message
        // and code, not the raw JSON, and the sign-in recovery runs. `j` always
        // throws on a non-2xx.
        await j(res)
      }
      if (!res.body) {
        const text = await res.text()
        throw new Error(text || `HTTP ${res.status}`)
      }
      const reader = res.body.getReader()
      const decoder = new TextDecoder()
      let buf = ''
      try {
        while (true) {
          const { done, value } = await reader.read()
          if (done) break
          buf += decoder.decode(value, { stream: true })
          // Parse SSE frames: "event: <type>\ndata: <payload>\n\n"
          const frames = buf.split('\n\n')
          buf = frames.pop() || ''
          for (const frame of frames) {
            if (!frame.trim()) continue
            let eventType = ''
            const dataLines: string[] = []
            for (const line of frame.split('\n')) {
              if (line.startsWith('event: ')) eventType = line.slice(7)
              else if (line.startsWith('data: ')) dataLines.push(line.slice(6))
              else if (line === 'data:') dataLines.push('')
            }
            const data = dataLines.join('\n')
            if (eventType === 'log') {
              onLog(data)
            } else if (eventType === 'done') {
              try { return JSON.parse(data) } catch { return { ok: false, error: data } }
            }
          }
        }
        return { ok: false, error: i18nT('api.client.stream_ended_without_completion') }
      } finally {
        reader.releaseLock()
      }
    },
    // Kiro Space stores as App Store sources (`apps/routes_market_registry.py`).
    // The open-source build has no store provider: the first answers `offers: []`.
    getMarketRegistries: () => fetch('/api/apps/market/registries').then(j) as Promise<MarketRegistriesResponse>,
    setMarketRegistries: (added: string[]) => put('/api/apps/market/registries', { added }).then(j) as Promise<{ ok: boolean; added: string[] }>,
    marketSignIn: (id: string) => post('/api/apps/market/registries/' + encodeURIComponent(id) + '/signin', {}).then(j) as Promise<MarketSignInView>,
    marketSignOut: (id: string) => post('/api/apps/market/registries/' + encodeURIComponent(id) + '/signout', {}).then(j) as Promise<MarketSignInView>,
    listMarketListings: (registry: string) => fetch('/api/apps/market/listings?' + new URLSearchParams({ registry })).then(j) as Promise<MarketListingsResponse>,
    getMarketListing: (registry: string, ref: string) => fetch('/api/apps/market/listing?' + new URLSearchParams({ registry, ref })).then(j) as Promise<MarketListingResponse>,
    prepareMarketInstall: (ref: string, account?: string, registry?: string) => post('/api/apps/market/install', {
      ref,
      ...(account === undefined ? {} : { account }),
      ...(registry === undefined ? {} : { registry }),
    }).then(j) as Promise<{ ok: boolean; stagingId: string; confirm: MarketInstallConfirm }>,
    confirmMarketInstall: (stagingId: string, confirmed: boolean) => post('/api/apps/market/install/confirm', { stagingId, confirmed }).then(j) as Promise<{ ok: boolean; name?: string; discarded?: boolean }>,
    registerApp: (body: object) => post('/api/apps/register', body).then(j),
  }

  const sessionStatus = {
    /**
     * GET an app's declared per-session status route.
     *
     * Routed through `get()` + `j()` rather than a bare `fetch`, so this call
     * carries the X-Session-Key gate and runs `checkSessionExpired` like every
     * other app call. `statusPath` is validated by the caller against the same
     * allowlist the backend applies at install time.
     *
     * `processBacked` selects the prefix, because an app's backend is served at
     * one of TWO places and picking the wrong one is a silent permanent failure
     * rather than a visible error: in-gateway hook routes are registered under
     * `/api/apps/<app>/`, while an app running its own backend PROCESS is
     * reverse-proxied at `/apps/<app>/api/`. Calling the hook prefix for a
     * process-backed app answers 502 ("no reachable backend"), which the chip
     * renders as a permanently stateless control with nothing saying why.
     */
    appSessionStatus: (
      appName: string,
      statusPath: string,
      params: Record<string, string>,
      processBacked = false,
    ) => {
      // Defensive: the boundary is enforced here rather than deferred to every
      // call site. statusPath comes from a third-party app manifest and is
      // interpolated into the path, so a caller that forgets to sanitize it must
      // not be able to reach /api/apps/<app>/../other-app/... . This is the
      // client-side backstop for the same allowlist the backend applies at
      // install time — callers still validate too, this is not the only check.
      if (!SESSION_CONTROL_STATUS_PATH_RE.test(statusPath)) {
        // A machine code, not UI copy: this throw is a programmer-error backstop for
        // a manifest that got past the caller's own check, so it never renders and
        // must not become a translated string. The comment above is the explanation;
        // the code is what a caller can match on.
        throw new ApiError(400, 'invalidAppStatusPath')
      }
      const qs = new URLSearchParams(params).toString()
      // Both prefixes are built HERE from the app name rather than read from the
      // manifest, so the only app-authored value interpolated into the URL is the
      // `statusPath` already validated above.
      const base = processBacked
        ? '/apps/' + encodeURIComponent(appName) + '/api/'
        : '/api/apps/' + encodeURIComponent(appName) + '/'
      return get(base + statusPath + (qs ? '?' + qs : '')).then(j)
    },
  }

  const fileMenu = {
    // Activate a file-menu row an installed app contributed. The declarations ride on
    // `GET /api/apps` (see `fileMenuContributions.ts`) rather than an endpoint of their
    // own, so only the dispatch lives here: core POSTs the file's path to the row's own
    // endpoint and never imports app code.
    //
    // `sessionKey` is the OWNING SLOT (`dashboard:<slot>`), supplied by the shared
    // dispatcher. It rides the header rather than the body because the server's
    // restricted-session gate reads the header, and the body is the app-facing contract
    // documented in the manifest reference.
    //
    // `redirect: 'error'` is what makes the endpoint allowlist mean anything. The URL is
    // the APP's to choose, and it is validated once, before the request; `fetch` follows a
    // 3xx by default, and a 307 preserves the method, the body AND this header, so an
    // approved endpoint answering `307 /api/apps/<victim>/disable` would have the reader's
    // own session disable another app on a row they merely clicked. Refusing to follow
    // keeps the checked url the only url.
    invokeFileMenuItem: async (
      item: { id: string; endpoint: string },
      ctx: FileMenuContext,
      sessionKey?: string,
    ) => {
      const r = await post(item.endpoint, { item_id: item.id, ...ctx }, sessionKey, undefined, 'error')
      checkSessionExpired(r)
      if (r.ok) { removeAuthBanner(); return r.json() }
      throw await toApiError(r)
    },
  }

  const sessionCreate = {
    // Ask the app behind a Sessions New row to prepare the project the new session
    // opens on (`sessionCreateContributions.tsx`). No session exists yet, so no
    // session key rides it. `redirect: 'error'` for the reason `invokeFileMenuItem`
    // gives: the checked endpoint must be the only URL the request reaches.
    prepareAppSession: async (item: { id: string; endpoint: string }) => {
      const r = await post(item.endpoint, { item_id: item.id }, undefined, undefined, 'error')
      checkSessionExpired(r)
      if (r.ok) { removeAuthBanner(); return r.json() as Promise<unknown> }
      throw await toApiError(r)
    },
  }

  return { platform, sessionStatus, fileMenu, sessionCreate }
}
