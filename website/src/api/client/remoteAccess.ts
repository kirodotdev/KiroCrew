/**
 * Reaching this dashboard from another device: the mobile sign-in link,
 * the connect-your-phone methods, and the tailnet origin with its mobile
 * configure, publish, unpublish and QR flow.
 */

import type { ClientTransport } from './transport'

/**
 * GET /api/tailnet/status — whether this machine's Tailscale MagicDNS name is in
 * the dashboard's Origin allow-list.
 *
 * `state` is derived SERVER-SIDE and the UI must render off it directly rather
 * than recomputing it from the other fields: one owner for the state machine
 * means the two layers cannot disagree about what "active" means. Precedence is
 * `pinned` > `off` > `unresolved` > `active`.
 *
 * `host` / `origin` / `resolved_at` describe the STARTUP resolution — the value
 * that actually went into `build_allowed_origins` — not a fresh probe. A live
 * probe could report a name the running origin set does not contain (daemon came
 * up after the gateway), and rendering that as trusted is the same
 * checked-but-never-ran defect the posture registry guards against.
 */
export interface TailnetStatusData {
  /** `dashboard.tailscale.enabled` as actually loaded, post-hydration. */
  enabled: boolean
  /** `capabilities.tailnet_origin` pinned off at the POLICY layer. */
  governance_pinned: boolean
  /** MagicDNS name resolved at startup; `''` when none was. */
  host: string
  /** `https://<host>`; `''` when `host` is `''`. */
  origin: string
  /** Epoch seconds of that startup resolution; `0` when it never resolved. */
  resolved_at: number
  state: 'pinned' | 'off' | 'unresolved' | 'active'
}

/** The single next action for tailnet mobile access.
 *
 * Ordered by what blocks what, and derived SERVER-side (see
 * `handlers/tailnet_mobile._derive_step`) so this list is rendered, never
 * re-computed here — one owner for the state machine.
 *
 * - `policy_off` — an LTS build whose policy does not turn tailnet on. Dead end.
 * - `pinned` — an administrator's policy forbids tailnet access. Dead end.
 * - `untrusted_cli` / `install` / `start_daemon` / `sign_in` / `approve_device` /
 *   `enable_magicdns` — the ways there is no usable tailnet name, kept apart
 *   because each is a different errand for the operator. `untrusted_cli` means
 *   Tailscale IS installed, at a path the gateway refuses to run
 *   (user-writable), so the remedy is `dashboard.url` rather than a download.
 *   `approve_device` is signed in but waiting for an admin to approve this
 *   device, which another sign-in cannot do.
 * - `enable_https` — the tailnet has not granted certificate provisioning for
 *   that name; this requires one-time tailnet administrator consent.
 * - `trust_off` — a name exists but the gateway will not accept it as an origin
 *   yet, so publishing would yield a reachable dashboard answering 403.
 * - `restart_gateway` — configured and resolvable NOW, but this server did not
 *   trust that exact name at startup. The one-click flow restarts and resumes.
 * - `occupied` — serve holds the mount for something that is not this dashboard,
 *   or its state is undeterminable; publishing would REPLACE it.
 * - `publish` — everything in place, one action left.
 * - `ready` — published and trusted.
 */
export type TailnetMobileStep =
  | 'policy_off'
  | 'pinned'
  | 'untrusted_cli'
  | 'install'
  | 'start_daemon'
  | 'sign_in'
  | 'approve_device'
  | 'enable_magicdns'
  | 'enable_https'
  | 'trust_off'
  | 'restart_gateway'
  | 'occupied'
  | 'publish'
  | 'ready'

/** Live readiness for tailnet mobile access (`GET /api/tailnet/mobile`).
 *
 * Unlike `TailnetStatusData` this IS a live daemon probe: it answers "what can
 * this machine do next", where the other answers "what does the running server
 * already trust". Both are needed and they are not interchangeable. */
export interface TailnetMobileData {
  /** Per-process marker used only to prove a requested restart completed. */
  boot_id: string
  step: TailnetMobileStep
  origin: string
  /** Other devices on this tailnet. `0` means there is nothing to reach this
   *  dashboard FROM — publishing and the QR both still succeed, so this is the
   *  only signal that the scan is going to fail. */
  peer_count: number
  /** How many of those are online right now. */
  peers_online: number
  keep_awake: boolean
  /** Verbatim daemon/serve text. Shown as-is; never rephrased client-side. */
  detail: string
  /** On `untrusted_cli`, the path of the Tailscale CLI the gateway refuses to
   *  run. Optional because an older gateway does not send it. */
  refused_cli?: string
  /** On `untrusted_cli`, the `tailscale serve` command that publishes this
   *  dashboard by hand. Optional because an older gateway does not send it. */
  serve_command?: string
  download_url: string
}

/** Result of a publish/unpublish attempt. `detail` carries the daemon's own
 *  words, which is the only part guaranteed to stay correct if Tailscale
 *  rewords its errors. */
export interface TailnetMobileMutation {
  ok: boolean
  detail: string
}

/** Phone-connection methods surviving the governance filter. `kind` names the
 *  renderer; the dashboard skips a kind it does not recognise, so an edition's
 *  new method degrades to absent on an older frontend, never to a broken panel. */
export interface MobileConnectMethodsData {
  methods: { id: string; kind: string }[]
}

/** Durable config established by the explicit mobile setup action. */
export interface TailnetMobileConfigure {
  /** Trust/origin settings are snapshotted by middleware at gateway boot. */
  restart_required: boolean
}

/** One `config.local.json` key a `409 config_overlay_conflict` setup answer
 *  names: the value that file holds and the `config.json` value that applies
 *  once it is removed. */
export interface TailnetMobileOverride {
  field: string
  local: unknown
  applies: unknown
}

/** A minted mobile-access QR. Carries a LIVE session token in both fields, so
 *  it is fetched only on explicit user action and never cached. */
export interface TailnetMobileQr {
  /** `https://<host>/?token=<token>` — treat as a credential. */
  url: string
  /** PNG data URI, rendered server-side (no client QR library). */
  image: string
  /** Lifetime of the session the link opens. */
  ttl_secs: number
  /** Window in which the LINK must be opened — much shorter than `ttl_secs`,
   *  and the part that surprises people. */
  link_window_secs: number
}

/**
 * GET/PUT /api/remote-control: personal Remote Control, whose one control is
 * `tunnel.relay_enabled`. `requested` is what config asks for. `locked` says this
 * build ignores the setting (an LTS build's tunnel lock), so no restart connects.
 * `running` says the relay client is connected now, so other devices can reach this
 * Crew. `relayed` says this page reached the Crew through the Kiro relay, where the
 * server refuses the off (it could only be undone at the machine), so the card
 * shows the state read-only. The dashboard can only turn it off; turning it on is
 * the terminal command.
 */
/** The one key of the `/api/remote-control` read (the card and the settings search). */
export const REMOTE_CONTROL_QUERY_KEY = ['remote-control'] as const

export interface RemoteControlState {
  requested: boolean
  locked: boolean
  running: boolean
  /** The relay's id for this Crew's endpoint, which a relay admin maps a Slack channel to.
   *  Present only while connected. */
  endpoint_id?: string
  /** Not connected yet but on its way (starting, or waiting for a host token): no restart needed. */
  connecting?: boolean
  /** On, but this gateway runs no relay client (turned on since it started), or config names
   *  changed lease settings that pass the relay's settings check while its relay runs but is not
   *  connected, or after a start its lease settings refused: only a restart connects it. */
  restart_needed?: boolean
  /** A personal Crew on only by default that cannot host yet: nothing is connected. */
  cannot_host_yet?: boolean
  relayed?: boolean
  /** This edition composed its own tunnel, so the Kiro relay never runs here and no restart
   *  connects it. The card shows the edition's notice, or reads as `locked` without one. */
  edition_tunnel?: boolean
  /** Why config keeps a requested relay from starting, in plain words; absent otherwise. */
  problem?: string
  /** Why the relay stopped and does not retry, as the Tunnel tile says it; absent otherwise. */
  stop_reason?: string
}

export function createRemoteAccessEndpoints({ get, post, put, j, jMobileLinkStatus }: ClientTransport) {
  const mobileAccess = {
    // `sessionKey` MUST carry the active slot's key (`dashboard:<slot>`) when one
    // is active: the server's restricted-session guard reads X-Session-Key, and
    // the shared `dashboard:ui` default answers "not restricted" — which would
    // let an incognito/temporary slot mint a durable any-device credential. Same
    // cooperative-honesty contract as the tailnet mobile surface.
    mobileLoginLink: (sessionKey?: string) =>
      post('/api/auth/mobile-link', undefined, sessionKey).then(j) as Promise<{
      url: string
      expires_in: number
      /** The same link as a PNG data URI QR code, rendered server-side. Absent
       *  when the encode failed: the link alone still works. A credential. */
      image?: string
    }>,
    // Whether a link this session lent (the sign-in link above or the phone QR
    // below) has been opened yet. The token rides the body, never the URL: it
    // is a credential until its click window closes. A link the caller's
    // session did not lend answers 404 `not_found`, which is not journaled.
    mobileLinkStatus: (token: string) =>
      post('/api/auth/mobile-link/status', { token }).then(jMobileLinkStatus) as Promise<{ redeemed: boolean }>,
    // Phone-connection methods available on this deployment under the current
    // governance ceiling (CPP mobile_connect seam). Descriptor-only: minting the
    // credential stays on each method's own endpoint above/below. An empty list
    // hides the sidebar "Connect your phone" entry entirely.
    mobileConnectMethods: () =>
      get('/api/mobile-connect/methods').then(j) as Promise<MobileConnectMethodsData>,
    // Tailnet origin (Settings → Security). READ ONLY here: the toggle writes
    // `dashboard.tailscale.enabled` through the generic config PATCH, because the
    // setting IS a config value and the status endpoint reports what the running
    // server resolved from it at startup.
    tailnetStatus: () => get('/api/tailnet/status').then(j) as Promise<TailnetStatusData>,
    // Mobile access. `tailnetMobile` is a LIVE probe (two daemon round trips
    // server-side), so poll it gently; the mutations below are user-driven.
    tailnetMobile: () => get('/api/tailnet/mobile').then(j) as Promise<TailnetMobileData>,
    tailnetMobileConfigure: () =>
      post('/api/tailnet/mobile/configure', {}).then(j) as Promise<TailnetMobileConfigure>,
    // Removes only the listed keys from config.local.json; the card calls it
    // after the owner confirms the overrides a setup conflict listed.
    tailnetMobileClearOverrides: (fields: string[]) =>
      post('/api/tailnet/mobile/clear-overrides', { fields }).then(j) as Promise<{
        removed: string[]
      }>,
    tailnetMobilePublish: () =>
      post('/api/tailnet/mobile/publish', {}).then(j) as Promise<TailnetMobileMutation>,
    tailnetMobileUnpublish: () =>
      post('/api/tailnet/mobile/unpublish', {}).then(j) as Promise<TailnetMobileMutation>,
    // Mints a session token. Called ONLY from an explicit user action — never on
    // render — because the response is a live credential. `sessionKey` carries
    // the caller's REAL slot key so the server's restricted-session guard sees
    // it instead of the shared `dashboard:ui` placeholder.
    tailnetMobileQr: (sessionKey?: string) =>
      post('/api/tailnet/mobile/qr', {}, sessionKey).then(j) as Promise<TailnetMobileQr>,
    remoteControl: () => get('/api/remote-control').then(j) as Promise<RemoteControlState>,
    /** One-click off writes an explicit `false`, so it stays off across a restart. */
    turnOffRemoteControl: () =>
      put('/api/remote-control', { enabled: false }).then(j) as Promise<RemoteControlState>,
  }

  return { mobileAccess }
}
