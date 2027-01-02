/**
 * Remote crew instances: registry CRUD, connect/token/disconnect/restart,
 * session transfer (file export, file import, send to an instance), and a
 * connected peer's federated session search, capabilities and live slots.
 */

import type { InstanceBots, InstanceVersions, RemoteCrewApprovalState, RemoteCrewCapabilities, RemoteUpdateJob } from '../../types'
import { toApiError } from '../apiError'
import type { ClientTransport } from './transport'

/** One step of a connected crew's own erase of its memory in the Kiro account
 *  (`POST /api/instances/{id}/memory-erase`). `reason` is set when `state` is
 *  'stopped': nothing more was deleted by that step. */
export interface InstanceMemoryErase {
  state: 'done' | 'more' | 'stopped'
  deleted: number
  remaining: number
  reason: string
}

export interface PodCommandPaths {
  root: string | null
  registry: string | null
  launcher: string
}

export interface InstanceTunnelStatus {
  instance_id: string
  state: 'disconnected' | 'connecting' | 'connected' | 'error' | 'stopped'
  local_port?: number
  remote_port?: number
  error?: string
  /** The gateway's name for the cause of `error`, when it has one; `error` is
   *  then the raw detail (see `remoteCrewTunnelError.tsx`). */
  error_code?: string
  connected_at?: number
  token_ttl_remaining?: number
  /** Seconds the CURRENT token was issued for -- what `token_ttl_remaining`
   *  counts down from. Read it, never the row's `ttl`, when measuring how far a
   *  token has run: a chained crew's token is minted by the crew holding the
   *  hop, so the row's figure is a different number. See `lib/tokenTtl`. */
  token_ttl_total?: number
  /** Fargate only: the loopback URL of the crew's turn API through the open
   *  forward. Present only while connected; never accompanied by a token. */
  turn_url?: string
  diagnosis?: {
    code:
      | 'ok'
      | 'not_connected'
      | 'ssh_unreachable'
      | 'ssh_client_missing'
      | 'ssm_unreachable'
      | 'ssm_target_missing'
      | 'ssm_target_unresolved'
      | 'ssm_access_denied'
      | 'ssm_user_unknown'
      | 'remote_wrong_port'
      | 'remote_not_installed'
      | 'remote_down'
      | 'tunnel_down'
      | 'unknown'
    ok: boolean
    reason: string
    probes: { name: string; ok: boolean }[]
  }
}

export interface SsoStatus {
  state: 'ok' | 'expiring' | 'expired' | 'unknown'
  seconds_remaining: number | null
  expires_at: number | null
  reason: string
}

export interface InstanceView {
  id: string
  name: string
  ssh_host: string
  remote_port: number
  local_port: number
  ttl: string
  remote_bin: string
  /** Transport used to reach the instance. Older records default to 'ssh'.
   *  'fargate' forwards SSM to an ECS task that serves a turn API and no
   *  dashboard, so its status carries `turn_url` and never a token. */
  connection_method: 'ssh' | 'ssm' | 'fargate'
  /** SSM: EC2 instance id (i-...) or SSM managed-instance id (mi-...).
   *  Fargate: ECS task target (ecs:<cluster>_<task-id>_<runtime-id>). */
  ssm_target: string
  /** SSM/fargate: named AWS profile ('' = default credential chain). */
  aws_profile: string
  /** SSM/fargate: AWS region ('' = profile/environment default). */
  aws_region: string
  ssm_run_as: string
  /** Provisioner that created this crew, when it came from a launcher. */
  provisioner_id?: string
  /** Set when this crew is reached by riding another crew's hop: that crew's id,
   *  and the loopback port ON THAT CREW where its own forward listens. All empty
   *  for a top-level crew, which is every crew added before chaining existed.
   *  `via_remote_id` is this crew's id in the PARENT's registry -- the id the
   *  parent looks it up by when it mints this crew's token. */
  via_instance_id?: string
  via_remote_port?: number
  via_remote_id?: string
  was_connected: boolean
  /** The owner turned this crew off: no tunnel is opened for it until enabled. */
  disabled?: boolean
  /** The owner stopped this crew's EC2 instance from the panel: no tunnel is
   *  opened for it until the panel's Start clears this. */
  cloud_stopped?: boolean
  status: InstanceTunnelStatus
}

export interface AddInstanceBody {
  name: string
  /** Required when connection_method is 'ssh' (the default). */
  ssh_host?: string
  remote_port?: number
  ttl?: string
  remote_bin?: string
  /** Transport to reach the instance. Defaults to 'ssh' when omitted. */
  connection_method?: 'ssh' | 'ssm' | 'fargate'
  /** Required when connection_method is 'ssm' (i-... / mi-... instance id)
   *  or 'fargate' (ecs:<cluster>_<task-id>_<runtime-id> task target). */
  ssm_target?: string
  aws_profile?: string
  aws_region?: string
  ssm_run_as?: string
  /** Chain this crew behind one already configured here: that crew's id, plus the
   *  loopback port on it where its own forward to this crew listens, plus this
   *  crew's own id IN THAT CREW's registry, which is what the parent looks it up
   *  by when it mints the token. The gateway decides whether the chain is allowed
   *  (depth cap, parent transport) and refuses with a `chain_*` code. */
  via_instance_id?: string
  via_remote_port?: number
  via_remote_id?: string
  id?: string
  /** PATCH only. True tears the tunnel down and blocks reconnects. */
  disabled?: boolean
}

/**
 * The saved filename a `Content-Disposition` asks for, or `fallback`.
 *
 * Prefers the RFC 5987 `filename*=UTF-8''<percent-encoded>` form, because that is
 * what the dashboard's own download handlers emit so a non-Latin name survives an
 * ASCII header. The bare `filename=` form is still read for anything that sends
 * it. Exported so the precedence can be unit-tested without a DOM.
 *
 * A malformed percent sequence falls through to the next candidate rather than
 * throwing: `decodeURIComponent` raises on bad input, and a broken header must not
 * take the download with it.
 */
export function filenameFromDisposition(disposition: string, fallback: string): string {
  const star = /filename\*=(?:UTF-8'')?([^;]+)/i.exec(disposition)
  if (star) {
    try {
      const decoded = decodeURIComponent(star[1].trim())
      if (decoded) return decoded
    } catch {
      // fall through to the bare form
    }
  }
  const plain = /filename="?([^";]+)"?/.exec(disposition)
  return (plain && plain[1].trim()) || fallback
}

/** The hub URL that proxies *path* to a connected peer's own API. */
export function crewPeerUrl(instanceId: string, path: string): string {
  return '/api/instances/' + encodeURIComponent(instanceId) + '/proxy/' + path
}

/** One remote Crew the person can open through the Kiro relay. Never carries a token. */
export interface RelayCrewEntry {
  endpointId: string
  name: string
  crewType: string
  presence: string
  relayConnectionStatus: string
  crewUrl: string
  /** The Crew's last lease renewal in epoch seconds, or null when the control plane gave none. */
  lastSeenAt?: number | null
  /** A team Crew announced to this person that they have not opened or seen listed yet. */
  unseen?: boolean
}

/** The kind of Kiro account the crews list was read for, only when the gateway proved it
 *  unchanged across the read. `startUrl` is the Identity Center portal. No e-mail. */
export interface RelayViewerAccount {
  accountType: string
  startUrl?: string
}

export function createInstancesEndpoints({ get, post, del, patch, j, jfetch: fetch, jInstancesDisabled, jRelayViewer, jCrewPeerFolders, jInstanceChatSlots, jCrewPeerRooms, jCrewPeerInbox, sessionKeyHeader: _sk }: ClientTransport) {
  const registryAndTransfer = {
    // Instances (multi-instance management) — owner-only, gated by instances.enabled.
    // listInstances throws ApiError(403) when the feature is disabled; callers
    // should catch and render the enable toggle rather than an error. `active`
    // is true only when the SSH manager is actually running (the flag was on at
    // gateway startup) — enabled-but-not-active means a restart is required.
    //
    // `jInstancesDisabled` rather than `j`: because the plane is deny-by-default,
    // that 403 is the EXPECTED answer on most installs, so journaling it published a
    // spurious "/api/instances -> HTTP 403" error report on whatever route
    // mounted the sidebar that runs this probe. The parser is pre-bound to the
    // gateway's own `instances_disabled` code, not to the status, so this
    // endpoint's other 403s (a non-owner caller, a Slack-origin request) still
    // journal — they are real authorization failures and a reader needs them.
    listInstances: () => get('/api/instances').then(jInstancesDisabled) as Promise<{ active: boolean; instances: InstanceView[]; warm_set_cap: number; default_destination?: string; pane_relay?: boolean; pod?: string; pod_paths?: PodCommandPaths | null; sso: SsoStatus }>,
    // Remote Crews reachable through the Kiro relay. Its routine refusals (signed out,
    // remote access off, a build that keeps it off) throw but are not journaled.
    // `offDomain`: how many listed Crews the dev relay domain setting alone left out.
    relayViewerCrews: () => get('/api/relay-viewer/crews').then(jRelayViewer) as Promise<{ crews: RelayCrewEntry[]; account?: RelayViewerAccount; offDomain?: number }>,
    // A browser tab's open: the gateway keeps the grant and answers only the tab's URL.
    relayViewerBrowserOpen: (endpointId: string) =>
      post('/api/relay-viewer/browser-open', { endpointId }).then(j) as Promise<{ url: string }>,
    // Clears the dot of each named Crew; an ID the gateway does not hold is ignored.
    relayViewerCrewsSeen: (endpointIds: string[]) =>
      post('/api/relay-viewer/crews/seen', { endpointIds }).then(j) as Promise<{ ok: boolean }>,
    addInstance: (body: AddInstanceBody) => post('/api/instances', body).then(j) as Promise<InstanceView>,
    updateInstance: (id: string, body: Partial<AddInstanceBody>, opts?: { signal?: AbortSignal }) =>
      patch('/api/instances/' + encodeURIComponent(id), body, undefined, opts?.signal).then(j) as Promise<InstanceView>,
    removeInstance: (id: string) => del('/api/instances/' + encodeURIComponent(id)).then(j),
    // One bounded step of a connected crew's own erase of its memory in the Kiro
    // account; the caller repeats it while `state` is 'more'.
    eraseInstanceMemory: (id: string) =>
      post('/api/instances/' + encodeURIComponent(id) + '/memory-erase', {}).then(j) as Promise<InstanceMemoryErase>,
    instanceStatus: (id: string, diagnose = false) =>
      get('/api/instances/' + encodeURIComponent(id) + '/status' + (diagnose ? '?diagnose=1' : '')).then(j) as Promise<InstanceTunnelStatus>,
    connectInstance: (id: string, opts?: { rebuild?: boolean; onlyIfConnected?: boolean }) =>
      post(
        '/api/instances/' +
          encodeURIComponent(id) +
          '/connect' +
          (opts?.rebuild ? '?rebuild=1' : opts?.onlyIfConnected ? '?only_if_connected=1' : ''),
      ).then(j) as Promise<InstanceTunnelStatus & { token?: string }>,
    refreshInstanceToken: (id: string) =>
      post('/api/instances/' + encodeURIComponent(id) + '/refresh-token').then(j) as Promise<
        InstanceTunnelStatus & { token?: string }
      >,
    /** Mint a short-lived pane-relay capability for one crew's pane (RFC
     *  rfc-remote-crew-pane-relay). Owner-only; refused while instances.pane_relay
     *  is off and unless the forward is up. The capability is a bearer secret in a
     *  URL; it is the first path segment the pane loads under `/instance-pane/`. An
     *  optional `paneSlot` binds it to the pane's slot. */
    mintPaneRelayCapability: (id: string, paneSlot?: string) =>
      post('/api/instances/' + encodeURIComponent(id) + '/pane-relay'
        + (paneSlot ? '?pane_slot=' + encodeURIComponent(paneSlot) : '')).then(j) as Promise<
        { capability: string; expires_in_secs: number; hard_expires_in_secs: number; forward_generation?: number }
      >,
    /** Renew a LIVE pane-relay capability, carrying its ORIGINAL one-hour hard
     *  deadline forward (so renewing cannot extend relay authority past it). The
     *  current capability is sent in the body, never the URL. Returns the fresh
     *  capability and the REMAINING hard lifetime; the old one is revoked. A
     *  capability past its hard deadline is refused, and the pane then re-mints. */
    renewPaneRelayCapability: (id: string, capability: string) =>
      post('/api/instances/' + encodeURIComponent(id) + '/pane-relay/renew', { capability }).then(
        j,
      ) as Promise<{ capability: string; expires_in_secs: number; hard_expires_in_secs: number; forward_generation?: number }>,
    /** A token for the crew's pane naming `embedParentPort`, the port THIS page is
     *  served on, with the gateway's forward it pairs with. Stores nothing on the
     *  gateway; `own_page` says the page is the gateway's own (lib/paneCredential). */
    embedInstanceToken: (id: string, embedParentPort: number) =>
      post('/api/instances/' + encodeURIComponent(id) + '/embed-token', {
        embed_parent_port: embedParentPort,
        own_page: true,
      }).then(j) as Promise<{ token: string; port: number; ttl: string }>,
    disconnectInstance: (id: string) =>
      post('/api/instances/' + encodeURIComponent(id) + '/disconnect').then(j) as Promise<{
        disconnected: string
        was_connected: boolean
      }>,
    /** Restart the crew once it reports no in-flight work (refused 409 `busy`
     *  otherwise); `force` restarts it at once and stops whatever is running. */
    restartInstance: (id: string, opts?: { force?: boolean }) =>
      post('/api/instances/' + encodeURIComponent(id) + '/restart', opts?.force ? { force: true } : undefined).then(j) as Promise<{
        ok: boolean
        message: string
      }>,
    /** Start the crew's own `kirocrew update` (then a restart once its
     *  in-flight work is done) as a background job. The remote command is a
     *  fixed literal. `force` ("Restart now", after a job stopped short of its
     *  restart) skips the update and restarts without waiting. A
     *  chained or headless crew, and a crew already updating, are refused 409. */
    updateRemoteInstance: (id: string, opts?: { force?: boolean }) =>
      post('/api/instances/' + encodeURIComponent(id) + '/update', opts?.force ? { force: true } : undefined).then(j) as Promise<{
        ok: boolean
        job: RemoteUpdateJob
      }>,
    /** The latest update job for this crew; `job: null` when none has run. */
    remoteUpdateStatus: (id: string) =>
      get('/api/instances/' + encodeURIComponent(id) + '/update').then(j) as Promise<{
        job: RemoteUpdateJob | null
      }>,
    // Copies a session to another instance. The local session is left untouched:
    // the peer allocates its own key, so this is a copy and never a move.
    /** Download one session as a single file.
     *
     *  Fetches rather than navigating, so a refusal (an incognito session, an
     *  empty one) raises here and the menu row can report it, instead of replacing
     *  the dashboard with a raw JSON error body. The saved filename comes from the
     *  endpoint's own Content-Disposition, whose slug is built from the REDACTED
     *  title — the frontend must not reconstruct a name from `slot.title`, which
     *  is the unredacted copy.
     *
     *  `format` picks the rendering: the default gzipped JSON bundle, which is the
     *  one an Install reads back, or `'md'` for the human-readable Markdown
     *  transcript. The fallback filename follows it, and is only ever used when a
     *  proxy strips the header. */
    exportSession: async (slot: string, format?: 'json' | 'md') => {
      const markdown = format === 'md'
      const r = await get(
        '/api/chat/slots/' + encodeURIComponent(slot) + '/export' + (markdown ? '?format=md' : ''),
      )
      if (!r.ok) {
        throw await toApiError(r)
      }
      const blob = await r.blob()
      const filename = filenameFromDisposition(
        r.headers.get('Content-Disposition') || '',
        `${slot}.kcsession.${markdown ? 'md' : 'json.gz'}`,
      )
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = filename
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
    },
    /** Install a session from an exported file, as its own new session.
     *
     *  Posts the file's BYTES unchanged — no gunzip, no re-encode, no JSON wrapper.
     *  The endpoint reads the format off the first two bytes, so a `.gz` straight
     *  off disk and a plain `.json` a user unpacked by hand both work, and the
     *  browser never has to know which it was handed. Sending
     *  `application/octet-stream` is honest for the same reason: the file's type is
     *  whatever the platform recorded, and it is not this call's to assert.
     *
     *  An install ADDS a session and touches no existing one, so a repeat needs no
     *  confirm step: installing the same file twice is two sessions, which is the
     *  documented behaviour rather than an accident to guard against. */
    importSessionFromFile: async (file: Blob) => {
      const r = await fetch('/api/chat/slots/import', {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream', ..._sk },
        body: file,
      })
      return (await j(r)) as {
        ok: boolean
        key: string
        title: string
        messages: number
        resume_mode: string
        // The folder the import was filed in; '' when unfiled, absent from an
        // older gateway.
        folder_id?: string
      }
    },
    sendSessionToInstance: (id: string, slot: string) =>
      post('/api/instances/' + encodeURIComponent(id) + '/send-session', { slot }).then(j) as Promise<{
        ok: boolean
        instance: string
        remote_key: string
        messages: number
        // '' when the peer is too old to report it — treated as unknown.
        resume_mode?: 'session_load' | 'prefix' | ''
      }>,
  }

  const peerReads = {
    // Federated session search across the local gateway + every CONNECTED remote
    // instance (backend rank-interleaves; remote rows carry instance_id/_name).
    // 403 = instances feature disabled — callers fall back to sessionsSearch.
    instancesSearchSessions: (q: string, limit = 50) => fetch('/api/instances/search-sessions?q=' + encodeURIComponent(q) + '&limit=' + limit).then(j),
    /** What a connected crew can do: its version, agent roster, model list, effort
     *  levels and workspaces. The per-instance counterpart to `/api/agents`,
     *  `/api/models`, `/api/effort-levels` and `/api/workspaces`, which are all
     *  same-origin reads of THIS machine — a session bound to a peer for execution
     *  must offer the peer's options, since picking a crew or model that only exists
     *  here would fail on the first send.
     *
     *  `version_match` is the dashboard's own gate: the backend reports it and the
     *  UI refuses a mismatched peer before the user types rather than after.
     *  `unavailable` names the reads that failed, per field, so one unreachable
     *  roster disables exactly its own control instead of blanking the shelf. */
    instancesCapabilities: (instanceId: string) =>
      fetch('/api/instances/' + encodeURIComponent(instanceId) + '/capabilities').then(j) as Promise<RemoteCrewCapabilities>,
    /** A connected peer's YOLO flag, for the crew window's approval-mode
     *  picker. `yolo` is null when unread. */
    instancesApprovalState: (instanceId: string) =>
      fetch('/api/instances/' + encodeURIComponent(instanceId) + '/approval-state').then(j) as Promise<RemoteCrewApprovalState>,
    /** Every CONNECTED crew's version beside this machine's, in one read, with
     *  `behind` set where the crew runs an older build. Same deny-by-default
     *  parser as `listInstances`: the 403 is the routine answer on an install
     *  that has not turned remote crews on, so it is not journaled. */
    instancesVersions: () =>
      get('/api/instances/versions').then(jInstancesDisabled) as Promise<InstanceVersions>,
    /** Every CONNECTED crew's bots in one read, for the Bots page's section of
     *  bots on other crews. Read on the gateway through the same closed roster
     *  read the crew window's header uses, never through the proxy. */
    instancesBots: () =>
      get('/api/instances/bots').then(jInstancesDisabled) as Promise<InstanceBots>,

    // A CONNECTED remote instance's LIVE sessions, read through an owner-only,
    // GET-only hub route. NOT the generic instance proxy, which this first used: the
    // peer also lists the slots THIS hub drives for its own remote-EXECUTION
    // bindings (a local session with `executor: 'remote'`), and those must not come
    // back as peer rows or one conversation renders twice — once as the local row
    // the user can chat in, once as a read-only row pointing at the instance pane.
    // Only the gateway can tell them apart, because the correlating `remote_slot`
    // is deliberately never projected to the browser, so the dedupe lives there.
    // READ ONLY on purpose: remote rows offer no rename or close, because those are
    // local-slot operations that cannot reach a session on another machine — so no
    // peer mutation method is defined here either.
    // A remote instance's OLDER sessions are deliberately absent: they live under the
    // peer's /api/sessions, and the prefix row that would admit them would also admit
    // clear-all, session-restart, a memory read and a token-spending summarize.
    // Only the sidebar poll calls it, so it skips the journal for the same two
    // routine answers as the folder poll below (`jInstanceChatSlots`).
    instanceChatSlots: (id: string) =>
      fetch('/api/instances/' + encodeURIComponent(id) + '/chat-slots').then(jInstanceChatSlots),
    // The crew chat window's wire: a call on a CONNECTED peer's own chat API,
    // through the owner-only proxy. `path` is the peer path (`api/chat/...`,
    // query included); the hub refuses anything outside `api/chat`,
    // `api/stream` and its three room routes (list, read, post), and redacts
    // every reply before it reaches the browser. A crew that has just started and
    // still loads its chats is asked again, as our own gateway is.
    crewPeerGet: (instanceId: string, path: string, signal?: AbortSignal) =>
      get(crewPeerUrl(instanceId, path), undefined, signal).then(j),
    // The sidebar's folder poll: a connected crew's folder tree, over the same
    // wire as `crewPeerGet`. A crew that answers `proxy_peer_not_connected` or
    // `proxy_peer_restarting` is shown offline in its own group, not journaled as
    // a dashboard-wide error (`jCrewPeerFolders`); every other refusal journals as
    // `crewPeerGet`'s do.
    // `unknown` on purpose: the hook validates the tree it renders.
    crewPeerFolders: (instanceId: string): Promise<unknown> =>
      get(crewPeerUrl(instanceId, 'api/chat/folders')).then(jCrewPeerFolders),
    // The Channels page's two crew room polls, `path` `api/channels` or `api/channels/<id>`: the
    // folder poll's two routine answers and the crew's boot-time `channels_unavailable` are not journaled.
    crewPeerRooms: (instanceId: string, path: string) =>
      get(crewPeerUrl(instanceId, path)).then(jCrewPeerRooms),
    // The bell's poll of what waits on the person on that crew (`useRemoteInbox`).
    // `whole`: a crew that has just started answers once its chats are back, or a routine
    // `session_loading`, never with part of its list: what it lists later would ring as new.
    // `unknown` on purpose: `remoteItems` checks each field it draws.
    crewPeerInbox: (instanceId: string): Promise<unknown> =>
      get(crewPeerUrl(instanceId, 'api/notifications/inbox') + '?whole=1').then(jCrewPeerInbox),
    crewPeerDelete: (instanceId: string, path: string, body: object) =>
      del(crewPeerUrl(instanceId, path), body).then(j),
    crewPeerPost: (instanceId: string, path: string, body: object = {}) =>
      post(crewPeerUrl(instanceId, path), body).then(j),
  }

  return { registryAndTransfer, peerReads }
}
