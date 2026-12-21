/**
 * instancesSlice — shared client state for the multi-instance header switcher.
 *
 * `warm` holds the in-memory loopback port + minted token for each connected
 * instance whose iframe is kept mounted (hide-not-unmount). It is NEVER
 * persisted and never logged — it lives only for the dashboard session. The
 * header tab strip writes it (on connect) and the viewport reads it (to build
 * iframe src + render).
 *
 * `activeId` is the instance currently filling the page body, or `null` for the
 * native dashboard (the "Local" tab). `mru` is recency order (front = most
 * recent) for K-cap eviction. `unread` is the validated postMessage relay count.
 *
 * `host` is the ONLY field written inside an embedded remote pane: the parent
 * dashboard relays the switcher model (tabs + which one is active + this pane's
 * own tunnel status + macOS traffic-light inset) down via postMessage so the
 * embedded header can render the instance switcher inline — exactly like the
 * local tab — instead of the parent stacking a second standalone strip on top
 * of the pane (option B). It is null in the top-level (non-embedded) dashboard.
 */
import { createSlice, type PayloadAction } from '@reduxjs/toolkit'

// The shapes live in a neutral module, so the store does not depend on a page.
import type { InstanceDraft, InstanceFormValues } from '../types/instanceForm'
import type { RemoteCrewAddLink } from '../lib/remoteCrewAddLink'
import type { PaneRelayCrew } from '../lib/paneRelayCrews'
import type { CrewIconKey } from '../components/crewIcons'
import type { NotificationDnd } from '../hooks/useNotificationDnd'

export interface WarmConn {
  port: number
  token: string
  /** A minted pane-relay capability (RFC rfc-remote-crew-pane-relay), set only when
   *  the dashboard is on a non-loopback origin and the pane relay is on: the pane
   *  then loads from the hub's own origin under `/instance-pane/<capability>/`
   *  instead of the loopback forward port. Absent on the loopback path, which is
   *  unchanged. Not the peer relay-client feature (lib/relayCrewPanes.ts). */
  relayCapability?: string
  /** The forward `port` the `relayCapability` was minted against. A capability is
   *  bound to one forward generation; the gateway rebuilds the forward on a new
   *  port, so a capability whose `relayCapabilityPort` no longer equals `port` is
   *  stale and must be re-minted before the pane can load. */
  relayCapabilityPort?: number
  /** Epoch-ms deadline after which `relayCapability` is expired and must be
   *  re-minted. Set from the mint's `expires_in_secs`; the viewport renews a few
   *  seconds ahead of it so a long-lived pane never loads a dead capability. */
  relayCapabilityExpiresAt?: number
  /** Epoch-ms of the capability's ORIGINAL one-hour hard deadline. Renewal extends
   *  only the soft deadline (`relayCapabilityExpiresAt`) and can never pass this, so
   *  once the soft deadline reaches it there is nothing left to renew: only a fresh
   *  mint (which starts a new hour and a new URL) continues the pane, once. */
  relayCapabilityHardExpiresAt?: number
  /** The forward generation (`connected_at`) `relayCapability` was minted
   *  against. A same-port rebuild keeps `port` and changes the generation, so a
   *  capability whose generation no longer matches the reported one is stale. */
  relayCapabilityGeneration?: number
  /** The capability can no longer serve the pane (its forward was rebuilt, it
   *  lapsed, or it reached its hard deadline). The pane keeps its document (and
   *  any unsent text) and shows a reconnect card instead of navigating itself. */
  relayReconnectNeeded?: boolean
  /** The relay refused this pane's capability (the remote runs another version,
   *  the forward is down): the refusal's text, shown with a Retry in place of the
   *  localhost-only card. Cleared by Retry. */
  relayMintError?: string
}

/** What a crew's pane opens once it is ready: a session (`key`, a crew deep link) or a bot's
 *  page (`member`, a Bots page row). `staleToken`: the dead pane the switch's own reconnect
 *  replaces; its readiness does not count. */
export type PendingPaneSlot = { id: string; staleToken?: string }
  & ({ key: string; member?: never } | { member: string; key?: never })

/** One switcher tab as relayed to an embedded pane (parent → frame). */
export interface HostTab {
  id: string
  name: string
  sshHost: string
  /** Live tunnel state driving the per-tab dot: connected|connecting|error|disconnected. */
  state?: string
  unread: number
  /** How many crews this one is reached THROUGH (0 = directly). The parent works
   *  the tree out from its own registry, which a pane cannot see, so the shape is
   *  relayed rather than re-derived. Absent from an older parent's model, which the
   *  bar renders as the flat list it always was. */
  depth?: number
  /** False when an ancestor's hop is down, so this crew greys out with it. */
  reachable?: boolean
  /** `parent \u203a child` for the flat chip surfaces; absent at depth 0. */
  pathName?: string
  /** The path's PARENT segment alone, so a chip can squeeze that half and keep the
   *  crew's own name whole. Absent at depth 0, and absent from an older parent's
   *  model, which falls back to the joined string. */
  pathParent?: string
  /** The nearest ANCESTOR that is actually down, so an unreachable row states the
   *  real cause instead of its immediate hop -- at depth 2 that hop is typically
   *  connected and merely unreachable itself, so naming it would be false. Absent
   *  when the chain is healthy, and absent from an older parent's model. */
  brokenAt?: string
  /** How the parent reaches this crew, for the row's "Private · <source>" line.
   *  Absent from an older parent's model, whose rows then show the host alone. */
  transport?: 'ssh' | 'ssm' | 'fargate'
  /** The crew's icon as the parent stored it (components/crewIcons). Absent from an
   *  older parent's model, whose tabs then show the bare state mark. */
  icon?: CrewIconKey
}

/** The embedded pane's OWN tunnel status, used by its readout capsule (item 1). */
export interface HostSelfTunnel {
  state?: string
  /** Seconds of token life remaining (parent-owned). */
  ttlRemaining?: number
  /** Total token TTL in seconds. */
  ttlTotal?: number
}

/** Full model the parent relays to each embedded pane. */
export interface HostModel {
  tabs: HostTab[]
  activeId: string | null
  self: HostSelfTunnel | null
  /** True when the parent is a macOS Electron window not in fullscreen, so the
   *  embedded header must inset its content clear of the native traffic lights. */
  macInset: boolean
  /** True when the parent is a Windows Electron frameless window, so the
   *  embedded header must inset its RIGHT side clear of the native caption
   *  buttons (the transparent titleBarOverlay's min/max/close cluster). */
  winInset: boolean
  /** True when the parent is a frameless Linux Electron window, so the
   *  embedded header must inset its RIGHT side clear of the caption buttons
   *  the shell injects there (#electron-linux-controls). */
  linuxInset: boolean
  /** The host window's live, zoom-aware caption reserve (e.g. `178px`), read
   *  from the `--mc-win-caption-reserve` the main process sets on the HOST
   *  <html>. The pane is a separate document, so it never inherits that value,
   *  yet it is painted at the host's page zoom: without it the pane header keeps
   *  the static 142px default, which paints narrower than the caption buttons
   *  below 100% zoom. Absent when the host has none to relay (an older host, a
   *  non-Windows host, or before the main process has pushed it). */
  winCaptionReserve?: string
  /** The parent window's focus mode, relayed so the pane hides its own chrome to
   *  match instead of landing fully-framed inside a focused window. `null` means
   *  the host SENT NO OPINION — an older host whose model predates the field —
   *  and the pane must keep its own state: coercing absence to `false` would
   *  snap a user-toggled pane back off on every host re-broadcast, since an old
   *  host also ignores the pane's echoed `mc-set-focus-mode`. The pane's OWN
   *  `mc-focus-mode` setting is left untouched either way — this is the host's
   *  view preference, and the pane has its own localStorage (cross-origin iframe). */
  focusMode: boolean | null
  /** True when the parent shell is Electron. Gates the embedded ⌘/Ctrl+digit
   *  instance-switch chord: in a plain browser those chords are reserved for
   *  browser tab switching, so the pane must not bind (or advertise) them. */
  electron: boolean
  /** The crews the parent has pinned into header chips, by id (`__local__` for
   *  the local dashboard). Relayed so the embedded bar shows the same chips as
   *  the local bar instead of reading its own cross-origin-iframe localStorage,
   *  which the parent's toggle can never reach. An embedded toggle posts
   *  `mc-set-crew-pin` back up so the set stays one shared value across every
   *  pane. A plain array because postMessage cannot carry a Set. */
  pinnedCrews: string[]
  /** The parent's Remote Crews rows (lib/paneRelayCrews.ts), so the pane's own
   *  switcher lists them too; empty from an older host or with the relay viewer off. */
  relayCrews?: PaneRelayCrew[]
  /** The parent's latest Remote Crews read failed; `relayCrews` are the last rows it
   *  loaded, none on a first read. False from an older host. */
  relayCrewsFailed?: boolean
  /** The parent's "keep tab order fixed" preference, relayed so the embedded bar
   *  applies the same ordering as the local bar instead of always reshuffling on
   *  switch (its own cross-origin-iframe localStorage the parent can never
   *  reach). An embedded toggle posts `mc-set-stable-order` back up so the value
   *  stays one shared preference across every pane.
   *
   *  Tri-state on purpose, exactly like `focusMode` above: `null` means the host
   *  SENT NO OPINION — an older parent whose model predates this field, and which
   *  therefore also has no `mc-set-stable-order` handler. Coercing that absence
   *  to `false` would leave the pane offering a toggle the host can never honor,
   *  so `null` orders by the pre-relay default AND hides the control instead. */
  stableOrder: boolean | null
  /** The parent's "a background chat finished" toast opt-in (Settings ›
   *  Notifications). Relayed because the pane's own cross-origin-iframe
   *  localStorage is one the parent's toggle never writes; the pane follows it
   *  unless that storage holds an explicit choice (`loadChatCompleteNotify`).
   *  An older parent sends none, read as `false`. */
  chatCompleteNotify: boolean
  /** The parent gateway's Do Not Disturb, which keeps the pane's routine sounds,
   *  banners and toasts off (`hooks/hostDnd.ts`): the pane plays them on the
   *  parent's computer. Absent from an older host or before the parent has read it. */
  dnd?: NotificationDnd
  /** The host opens its Remote Crews window on `mc-open-remote-crews`. False from an older host. */
  crewActions?: boolean
  /** The host's `dashboard.instance_label`, which names the pane switcher's
   *  Local entry the way it names the host's own; "" from an older host or
   *  with no label set, and the entry then reads the translated "Local". */
  localLabel?: string
  /** While the host cannot read that label again, when it last did (epoch ms); 0
   *  or absent otherwise. The pane's notice for it (`BrandingRefreshNotice`). */
  localLabelStaleSince?: number
}

/**
 * Unsaved Settings crew-form state, kept ABOVE the route that renders it.
 *
 * `RemoteCrewPanel` lives under `/settings/*`, so the error → agent hand-off's
 * navigation unmounts it along with anything half-typed. Component state cannot
 * survive that, and serialising a copy to storage answers a harder question than
 * the one being asked: a stored draft has to be re-measured against a server
 * record on the way back, and its slot key outlives every reload, so a crew
 * removed and re-added under the same name (ids are name slugs) inherits a
 * stranger's draft. State that simply never leaves memory has neither problem —
 * the baseline travels as the same object it was captured from, and the whole
 * thing dies with the tab.
 *
 * Deliberately NOT persisted: a full page reload is not the loss being fixed —
 * the hand-off is an in-app navigation — and the browser does not restore a
 * controlled React form across a reload either.
 */
interface CrewFormState {
  /** Add-form values, or `null` when the form holds nothing but its defaults. */
  add: InstanceFormValues | null
  /**
   * The crew being edited, its unsaved values and the record the edit OPENED on,
   * plus the rebase counter the form uses as its React key.
   *
   * `baseline` is carried rather than re-read: the form measures "changed"
   * against the record it opened on, so re-reading the live poll's newer copy
   * would count someone else's concurrent change as the user's own edit and
   * write back a field the user never touched.
   */
  edit: { id: string; draft: InstanceDraft; seq: number } | null
  /**
   * What the set-up tab's launch form holds that a launch has not used yet: the
   * optional subnet, and the Kiro sign-in choice once the reader has made one.
   * `null` when it holds neither. Same reasoning as above: kept in memory so it
   * outlives the hand-off, and dies with the tab. Optional because tests
   * preload partial slices.
   */
  launch?: CrewLaunchDraft | null
  /**
   * The desktop app's `kirocrew://remote-crew/add` link the add form's values
   * started from, or `null`. While it is set the form starts from it when `add`
   * holds nothing, and says the values came from a link. Dropping the add values
   * drops it too, so a successful add or a cleared form never brings the link's
   * values back. Optional because tests preload partial slices.
   */
  addLink?: RemoteCrewAddLink | null
  /** Bumped by every add link: Remote Crew's React key, so a panel already on
   *  screen remounts with the newest link's values on its first tab. */
  addLinkSeq?: number
}

/** The launch form's sign-in choice: Builder ID, or an Identity Center portal. */
export interface CrewLaunchIdentity {
  mode: 'builder_id' | 'identity_center'
  start_url: string
  region: string
}

export interface CrewLaunchDraft {
  subnet_id: string
  /** `null` until the reader picks one: the inherited preselection is not kept. */
  identity: CrewLaunchIdentity | null
  /** Absent means sign in; only the choice to skip needs to be kept. */
  signinOnLaunch?: boolean
  /** A custom EC2 instance type picked instead of a size tier. Optional: a
   *  draft held before the field existed reads as none. */
  instance_type?: string
}

const sameLaunchDraft = (a: CrewLaunchDraft | null, b: CrewLaunchDraft | null): boolean =>
  a === b
  || (!!a && !!b && a.subnet_id === b.subnet_id
    && (a.signinOnLaunch ?? true) === (b.signinOnLaunch ?? true)
    && (a.instance_type ?? '') === (b.instance_type ?? '')
    && (a.identity === b.identity
      || (!!a.identity && !!b.identity
        && a.identity.mode === b.identity.mode
        && a.identity.start_url === b.identity.start_url
        && a.identity.region === b.identity.region)))

interface InstancesState {
  warm: Record<string, WarmConn>
  activeId: string | null
  mru: string[]
  unread: Record<string, number>
  /** Panes whose embedded SPA announced `mc-embedded-ready` for the CURRENT
   *  src (port+token). Cleared whenever the src changes (a reload is coming),
   *  so the viewport can tell a live pane from one still loading / dead. */
  ready: Record<string, boolean>
  /** Why the last connect for each crew was rejected, whichever path sent it
   *  (tab click, auto-connect, auto-warm, Retry), so the in-pane panel can say
   *  why. Cleared when a connect warms the crew, the user leaves it, or its
   *  warm entry is dropped.
   *  Optional because tests preload partial slices. */
  connectError?: Record<string, string>
  /** A `kirocrew://chat?crew=` link, or a click on a bot of another crew, waiting
   *  for that crew's pane to be ready (see lib/crewDeepLink.ts). One in total: a
   *  newer one replaces it, and any switch to another pane drops it. */
  pendingPaneSlot: PendingPaneSlot | null
  host: HostModel | null
  crewForms: CrewFormState
  /** Relay Crew tabs in opening order, after the SSH tabs. Optional because tests preload partial slices. */
  relayTabs?: RelayTab[]
  /** Relay Crews with a pane open, most recent first: the same Crews as relayTabs. */
  relayLive?: string[]
  /** The relay Crew filling <main>, or null. */
  relayActive?: string | null
  /** Relay Crews whose pane's page the desktop shell confirmed drew its own header
   *  (a `header` pane event). Layout only: it lets the local top bar keep to its tab
   *  strip above that pane, and decides nothing else. Absent means none. */
  relayHeaders?: string[]
  /** Bumped by every choice of what fills <main> (Local, an SSH Crew, a relay tab, the start of
   *  a relay open). A relay open's answer makes its Crew active only while this still holds the
   *  value its start returned, so a late answer never overrides a newer choice. */
  pickSeq?: number
  /** A relay Crew whose open is waiting for its answer, with the `pickSeq` its start left:
   *  the window shows it as connecting while no newer choice was made. */
  relayOpening?: (RelayTab & { gen: number }) | null
}

/** A relay Crew tab: its endpoint ID and the name it was opened under. */
export interface RelayTab { id: string; name: string }

/** Whether a remote Crew, SSH or relay, covers the local one: `setActiveId(null)` brings it forward. */
export const localCovered = (s: { instances?: Pick<InstancesState, 'activeId' | 'relayActive'> }) =>
  s.instances?.activeId != null || s.instances?.relayActive != null

/** Whether the relay Crew in front draws its own header, as the desktop shell confirmed
 *  for that pane. False for every other tab, and for a pane whose page is older, still
 *  loading or reloaded without one: the local top bar then keeps all its controls. */
export const relayHeaderInFront = (s: { instances?: Pick<InstancesState, 'relayActive' | 'relayHeaders'> }) => {
  const front = s.instances?.relayActive
  return front != null && (s.instances?.relayHeaders ?? []).includes(front)
}

// Switch the page body to instance `id`, or to the local dashboard for null.
function activate(state: InstancesState, id: string | null) {
  // Leaving a crew drops its connect failure: coming back shows what
  // happens next, not the old refusal.
  if (state.activeId && state.activeId !== id && state.connectError) {
    delete state.connectError[state.activeId]
  }
  state.activeId = id
  if (state.pendingPaneSlot && state.pendingPaneSlot.id !== id) state.pendingPaneSlot = null
  if (id) {
    state.mru = [id, ...state.mru.filter(x => x !== id)]
    // Selecting an instance clears its unread badge.
    if (state.unread[id]) state.unread[id] = 0
  }
}

const initialState: InstancesState = {
  warm: {},
  activeId: null,
  mru: [],
  unread: {},
  ready: {},
  pendingPaneSlot: null,
  host: null,
  crewForms: { add: null, edit: null },
}

const instancesSlice = createSlice({
  name: 'instances',
  initialState,
  reducers: {
    setWarm(
      state,
      action: PayloadAction<{ id: string; conn: WarmConn; keepTokenIfPortUnchanged?: boolean; keepRecency?: boolean }>,
    ) {
      const { id, keepTokenIfPortUnchanged, keepRecency } = action.payload
      const prev = state.warm[id]
      // A connect warm-writer (`connectInstanceInto`) re-mints a token on every
      // call, so two warm paths firing on load — auto-connect and auto-warm —
      // each hand back a different token for the SAME already-up port. The token
      // is part of the iframe src, so writing the second one reloads a pane that
      // is still loading. The predecessor token is not revoked by a later mint,
      // so the one already on screen stays valid: when the port is unchanged and
      // a token is mounted, keep it. The explicit remint path (`refreshToken`)
      // and a port change (tunnel rebuild) both leave this flag off and swap the
      // token as before.
      const keepToken = !!keepTokenIfPortUnchanged && !!prev && prev.port === action.payload.conn.port && !!prev.token
      const next: WarmConn = keepToken ? { ...action.payload.conn, token: prev.token } : action.payload.conn
      // No writer drops a LOADED relay pane's capability. A writer that knows
      // nothing of the relay (a token refresh, an auto-reconnect, a connect that
      // lands on a new port) hands back a bare `{port, token}`; dropping the
      // capability there would unmount the pane and reload it, losing unsent
      // text. So the relay fields carry over, and a forward that moved to another
      // port raises the reconnect card instead (the capability is bound to the
      // old forward, so only the person decides when to start over). A writer
      // that means to clear them (the reconnect card itself) names the key.
      const carryRelay = !!prev?.relayCapability && !('relayCapability' in next)
      const conn: WarmConn = carryRelay
        ? {
            ...next,
            relayCapability: prev.relayCapability,
            relayCapabilityPort: prev.relayCapabilityPort,
            relayCapabilityGeneration: prev.relayCapabilityGeneration,
            relayCapabilityExpiresAt: prev.relayCapabilityExpiresAt,
            relayCapabilityHardExpiresAt: prev.relayCapabilityHardExpiresAt,
            relayReconnectNeeded: prev.relayReconnectNeeded || prev.port !== next.port,
          }
        : next
      // A new port/token changes the iframe src (srcFor), which reloads the
      // pane — its previous readiness no longer describes what's on screen.
      // Tests preload partial slices, so tolerate a missing `ready` map.
      if (!state.ready) state.ready = {}
      // A relayed pane's URL holds only its capability, so a carried capability
      // reloads nothing whatever the port or token did.
      const reloads = !prev
        || (!carryRelay && (prev.port !== conn.port || prev.token !== conn.token))
        || prev.relayCapability !== conn.relayCapability
      if (reloads) {
        delete state.ready[id]
      }
      if (state.connectError) delete state.connectError[id]
      state.warm[id] = conn
      // A background write (a relay capability renewal or status) is not a visit:
      // it keeps the pane's place in `mru`, which the warm-set eviction reads, so
      // it never makes another pane the least recent one.
      if (!(keepRecency && state.mru.includes(id))) state.mru = [id, ...state.mru.filter(x => x !== id)]
    },
    setConnectError(state, action: PayloadAction<{ id: string; error: string }>) {
      if (!state.connectError) state.connectError = {}
      state.connectError[action.payload.id] = action.payload.error
    },
    setActiveId(state, action: PayloadAction<string | null>) {
      activate(state, action.payload)
      state.relayActive = null
      state.pickSeq = (state.pickSeq ?? 0) + 1
    },
    /** A relay open was asked for: a choice, so it retires every open still waiting. Its
     *  answer carries the value this leaves in `pickSeq`. */
    relayOpenStarted(state, action: PayloadAction<RelayTab | undefined>) {
      state.pickSeq = (state.pickSeq ?? 0) + 1
      state.relayOpening = action.payload ? { ...action.payload, gen: state.pickSeq } : null
    },
    /** The open started at `gen` was refused, or shown in a window of its own. */
    relayOpenEnded(state, action: PayloadAction<number>) {
      if (state.relayOpening?.gen === action.payload) state.relayOpening = null
    },
    /** A relay Crew's pane opened, or came forward from another tab: it fills <main> under
     *  the local top bar, so no instance is active. With `gen` (an open's answer) it does so
     *  only while no newer choice was made; otherwise the pane stays a hidden tab, least
     *  recent, and nothing on screen changes. */
    relayPaneOpened(state, action: PayloadAction<RelayTab & { gen?: number }>) {
      const { id, name, gen } = action.payload
      if (state.relayOpening?.id === id) state.relayOpening = null
      const tabs = state.relayTabs ?? []
      if (!tabs.some(t => t.id === id)) state.relayTabs = [...tabs, { id, name }]
      const live = (state.relayLive ?? []).filter(x => x !== id)
      if (gen !== undefined && gen !== (state.pickSeq ?? 0) && state.relayActive !== id) {
        if (!(state.relayLive ?? []).includes(id)) state.relayLive = [...live, id]
        return
      }
      state.relayLive = [id, ...live]
      activate(state, null)
      state.relayActive = id
      if (gen === undefined) state.pickSeq = (state.pickSeq ?? 0) + 1
    },
    /** A pane closed, by main, its tab's close or the warm cap: its tab goes with it. */
    relayPaneClosed(state, action: PayloadAction<string>) {
      const id = action.payload
      state.relayLive = (state.relayLive ?? []).filter(x => x !== id)
      state.relayTabs = (state.relayTabs ?? []).filter(t => t.id !== id)
      if (state.relayHeaders) state.relayHeaders = state.relayHeaders.filter(x => x !== id)
      if (state.relayActive === id) state.relayActive = null
    },
    /** The shell read whether a pane's page drew its own header: after each load, and again
     *  while the pane is in front. Anything but `true` takes the Crew off the list. */
    relayPaneHeader(state, action: PayloadAction<{ id: string; drawn: boolean }>) {
      const { id, drawn } = action.payload
      const listed = (state.relayHeaders ?? []).includes(id)
      // The shell says it again each time the tab comes to the front: no change, no new list.
      if ((drawn === true) === listed) return
      state.relayHeaders = drawn === true ? [...(state.relayHeaders ?? []), id] : (state.relayHeaders ?? []).filter(x => x !== id)
    },
    /** Pure client-state teardown for one connection (no API call). */
    removeWarm(state, action: PayloadAction<string>) {
      const id = action.payload
      delete state.warm[id]
      delete state.unread[id]
      if (state.ready) delete state.ready[id]
      if (state.connectError) delete state.connectError[id]
      state.mru = state.mru.filter(x => x !== id)
      if (state.activeId === id) state.activeId = null
      if (state.pendingPaneSlot?.id === id) state.pendingPaneSlot = null
    },
    setPendingPaneSlot(state, action: PayloadAction<PendingPaneSlot | null>) {
      state.pendingPaneSlot = action.payload
    },
    /** The pane's embedded SPA mounted and announced `mc-embedded-ready`. */
    setPaneReady(state, action: PayloadAction<string>) {
      if (!state.ready) state.ready = {}
      state.ready[action.payload] = true
    },
    /**
     * The parent no longer believes this pane is loaded, without a src change.
     * `mc-embedded-ready` fires on mount, so a pane whose shell mounted but
     * whose session is unrecoverable counts as ready while showing nothing
     * usable; retracting that is what lets the load verdict surface.
     */
    clearPaneReady(state, action: PayloadAction<string>) {
      if (state.ready) delete state.ready[action.payload]
    },
    setUnread(state, action: PayloadAction<{ id: string; count: number }>) {
      state.unread[action.payload.id] = action.payload.count
    },
    /** Embedded panes only: store the switcher model relayed by the parent. */
    setHostModel(state, action: PayloadAction<HostModel | null>) {
      state.host = action.payload
    },
    /**
     * Hold (or drop, with `null`) the Add form's unsaved values.
     *
     * Written on every change rather than only when a button hands off: the
     * navigation unmounts the whole panel, so the crew rows above the form and the
     * viewport overlay destroy it just as thoroughly — as does a sidebar click.
     * Making it a property of the form covers every exit instead of the one wired.
     */
    setCrewAddForm(state, action: PayloadAction<InstanceFormValues | null>) {
      // Tests preload partial slices, so tolerate a missing container.
      if (!state.crewForms) state.crewForms = { add: null, edit: null }
      state.crewForms.add = action.payload
      if (action.payload === null && state.crewForms.addLink) state.crewForms.addLink = null
    },
    /**
     * A `kirocrew://remote-crew/add` link: the add form starts from these values
     * the next time it mounts, in place of whatever it held, so the newest link
     * wins. Form state only: nothing is saved and nothing connects.
     */
    prefillCrewAddForm(state, action: PayloadAction<RemoteCrewAddLink>) {
      if (!state.crewForms) state.crewForms = { add: null, edit: null }
      state.crewForms.add = null
      state.crewForms.addLink = action.payload
      state.crewForms.addLinkSeq = (state.crewForms.addLinkSeq ?? 0) + 1
    },
    /** Hold (or drop, with `null`) the unsaved edit of one crew, with the record
     *  it was opened on. */
    setCrewEditForm(state, action: PayloadAction<CrewFormState['edit']>) {
      if (!state.crewForms) state.crewForms = { add: null, edit: null }
      state.crewForms.edit = action.payload
    },
    /** Hold (or drop, with `null`) the launch form's unlaunched entries. Written
     *  on every change, like the add form. */
    setCrewLaunchDraft(state, action: PayloadAction<CrewLaunchDraft | null>) {
      if (!state.crewForms) state.crewForms = { add: null, edit: null }
      state.crewForms.launch = action.payload
    },
    /**
     * A launch has used the draft it was sent with. Dropped only if the held
     * draft is still that one: an edit typed while the launch request was in
     * flight is a new draft, and stays.
     */
    dropLaunchedCrewDraft(state, action: PayloadAction<CrewLaunchDraft | null>) {
      if (!state.crewForms) return
      if (sameLaunchDraft(state.crewForms.launch ?? null, action.payload)) state.crewForms.launch = null
    },
    clearInstances() {
      return initialState
    },
  },
})

export const {
  setWarm,
  setConnectError,
  setActiveId,
  relayOpenStarted,
  relayOpenEnded,
  relayPaneOpened,
  relayPaneClosed,
  relayPaneHeader,
  removeWarm,
  setPendingPaneSlot,
  setPaneReady,
  clearPaneReady,
  setUnread,
  setHostModel,
  setCrewAddForm,
  prefillCrewAddForm,
  setCrewEditForm,
  setCrewLaunchDraft,
  dropLaunchedCrewDraft,
  clearInstances,
} = instancesSlice.actions
export default instancesSlice.reducer
