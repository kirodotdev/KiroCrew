/**
 * EmbeddedHostBridge — the embedded (remote-pane) half of the
 * consolidated-header relay.
 *
 * When this dashboard SPA runs inside an InstancesViewport <iframe> it has no
 * knowledge of the parent's instance list, which pane is active, or whether the
 * parent is a macOS Electron window whose native traffic lights overlap the top
 * of the pane. The parent relays all of that down as a single `mc-host-model`
 * postMessage; this bridge stores it in `instances.host` so the embedded header
 * can render the instance switcher inline (EmbeddedInstanceTabBar) and the
 * readout capsule can show the tunnel refresh countdown — collapsing
 * the remote pane's two bars into one.
 *
 * Security: we only trust messages whose `event.source` is our direct parent
 * (`window.parent`). The parent independently validates the loopback ORIGIN of
 * our switch requests (see InstancesViewport / tunnelOrigin), so trust is gated
 * on both ends. Non-embedded (top-level) dashboards mount this as a no-op.
 */
import { useEffect } from 'react'
import { useAppDispatch, useAppStore } from '../store'
import { setHostModel, type HostModel } from '../store/instancesSlice'
import { isEmbeddedPane } from '../lib/embedded'
import { setFocusModeEnabled } from '../hooks/useFocusMode'
import { noteChatCompleteChanged, setChatCompleteHostReader } from '../hooks/chatCompleteNotify'
import { setHostDndReader } from '../hooks/hostDnd'
import { parseNotificationDnd } from '../hooks/useNotificationDnd'
import { noteClipboardRelayHost, PANE_CLIPBOARD_VERSION } from '../lib/paneClipboardRelay'
import { noteHostCrewPopout, noteHostOrigin, setHostElectronReader } from '../lib/hostRelay'
import { CREW_POPOUT_VERSION } from '../lib/crewPopout'
import { connectParentPort, isPortEvent } from '../lib/panePort'
import { parsePaneRelayCrews } from '../lib/paneRelayCrews'
import { openOffOriginLink } from '../lib/paneLinkOpen'
import { isCrewIconKey } from './crewIcons'

const MAC_INSET_CLASS = 'embedded-mac-inset'
const WIN_INSET_CLASS = 'embedded-win-inset'
const LINUX_INSET_CLASS = 'embedded-linux-inset'
const WIN_CAPTION_RESERVE_PROP = '--mc-win-caption-reserve'
// Whole-pixel lengths only: the value crosses a postMessage boundary and is
// written into this document's inline style.
const WIN_CAPTION_RESERVE_RE = /^\d{1,4}px$/

// Backoff (ms) between re-announcements of `mc-embedded-ready`, applied AFTER
// the initial announce. The handshake is: child posts `mc-embedded-ready`, the
// parent marks the pane ready (lifting its loading overlay) AND answers with a
// distinct `mc-embedded-ack`. A single announce loses that race whenever the
// parent's message listener / origin map isn't wired when it fires — a first
// mount, or a reload — and the pane then loads but strands the parent on
// "loading" forever. Re-announcing on a bounded schedule closes that race; the
// ack is what stops it.
//
// Deliberately BOUNDED, not an infinite loop: the schedule is capped and its
// total (~7.75s of cumulative delay) stays comfortably under the parent's
// PANE_LOAD_TIMEOUT_MS (15s). So a pane the parent genuinely never answers stops
// re-posting and falls through to the parent's error panel (which carries Retry)
// instead of spinning — the cure and the give-up are both finite.
const HANDSHAKE_RETRY_DELAYS_MS = [250, 500, 1000, 2000, 4000]

/** Narrow an untrusted payload to a HostModel, dropping anything malformed. */
export function parseHostModel(data: unknown): HostModel | null {
  if (!data || typeof data !== 'object') return null
  const d = data as Record<string, unknown>
  if (d.type !== 'mc-host-model') return null
  const rawTabs = Array.isArray(d.tabs) ? d.tabs : []
  const tabs = rawTabs
    .filter((t): t is Record<string, unknown> => !!t && typeof t === 'object')
    .map(t => ({
      id: String(t.id ?? ''),
      name: String(t.name ?? ''),
      sshHost: String(t.sshHost ?? ''),
      state: typeof t.state === 'string' ? t.state : undefined,
      unread: Number(t.unread) || 0,
      // Element-wise, like every other field here: a malformed depth must degrade
      // to "no indent" rather than putting a non-number into the row's padding.
      // `undefined` is also what an older host sends (no field at all), and the
      // bar reads that as the flat list it always rendered.
      depth: typeof t.depth === 'number' && Number.isFinite(t.depth) && t.depth >= 0
        ? Math.floor(t.depth)
        : undefined,
      // Only an explicit `false` greys a row out. Absence must not: an older host
      // sends no field, and reading that as unreachable would grey out every crew.
      reachable: typeof t.reachable === 'boolean' ? t.reachable : undefined,
      pathName: typeof t.pathName === 'string' ? t.pathName : undefined,
      // The parent segment travels too. Without it a pane's chip falls back to
      // ellipsising the joined label from the right, which eats the crew's own
      // name -- the very thing the two-box chip exists to stop -- and it would do
      // so in every pane while looking correct in the window.
      pathParent: typeof t.pathParent === 'string' ? t.pathParent : undefined,
      // The row's reason travels with its `reachable`, or a pane would dim a row
      // and have nothing to say about it. Absent is legitimate -- an older host,
      // and a healthy chain -- so the label falls back to the bare word.
      brokenAt: typeof t.brokenAt === 'string' ? t.brokenAt : undefined,
      // One of three words or nothing: an unknown value shows the host alone.
      transport: t.transport === 'ssh' || t.transport === 'ssm' || t.transport === 'fargate'
        ? t.transport as 'ssh' | 'ssm' | 'fargate'
        : undefined,
      // One of the known icon words or nothing, like `transport`: the bar looks the
      // word up in its own table, so an unknown one must never reach it.
      icon: isCrewIconKey(t.icon) ? t.icon : undefined,
    }))
    .filter(t => t.id)
  const rawSelf = d.self && typeof d.self === 'object' ? (d.self as Record<string, unknown>) : null
  const self = rawSelf
    ? {
        state: typeof rawSelf.state === 'string' ? rawSelf.state : undefined,
        ttlRemaining: typeof rawSelf.ttlRemaining === 'number' ? rawSelf.ttlRemaining : undefined,
        ttlTotal: typeof rawSelf.ttlTotal === 'number' ? rawSelf.ttlTotal : undefined,
      }
    : null
  return {
    tabs,
    activeId: typeof d.activeId === 'string' ? d.activeId : null,
    self,
    macInset: !!d.macInset,
    // Absence -> false is correct here (unlike `focusMode`): an older host that
    // omits the field simply has no Windows caption inset to relay.
    winInset: !!d.winInset,
    winCaptionReserve: typeof d.winCaptionReserve === 'string' && WIN_CAPTION_RESERVE_RE.test(d.winCaptionReserve)
      ? d.winCaptionReserve
      : undefined,
    // Same absence rule as `winInset`: an older host has nothing to relay.
    linuxInset: !!d.linuxInset,
    // Tri-state on purpose: `false` and "the host never sent the field" must
    // not collapse. An older host omits it AND ignores the pane's echoed
    // `mc-set-focus-mode`, so coercing absence to `false` would revert a
    // user-driven pane toggle on every host-model re-broadcast.
    focusMode: typeof d.focusMode === 'boolean' ? d.focusMode : null,
    electron: !!d.electron,
    // Element-wise validation, not a blind cast: this crosses a postMessage
    // boundary, so a malformed or hostile payload must degrade to "nothing
    // pinned" rather than putting non-strings into the pin set.
    pinnedCrews: Array.isArray(d.pinnedCrews)
      ? d.pinnedCrews.filter((id): id is string => typeof id === 'string')
      : [],
    relayCrews: parsePaneRelayCrews(d.relayCrews),
    // Absence -> false: an older host sends no failure, and the group shows as before.
    relayCrewsFailed: d.relayCrewsFailed === true,
    // Tri-state, mirroring `focusMode` above: a non-boolean (typically absent)
    // means the host predates this relay, so it has no `mc-set-stable-order`
    // handler either. `null` records "no opinion" so the bar can order by the
    // pre-relay default AND withhold a toggle that host could never honor;
    // coercing to `false` would make the two cases indistinguishable.
    stableOrder: typeof d.stableOrder === 'boolean' ? d.stableOrder : null,
    // Absence -> false, like `winInset`: an older host relays no opt-in, and
    // the pane's own storage then decides, as it always did.
    chatCompleteNotify: d.chatCompleteNotify === true,
    // Absent -> no opinion: only the pane's own Do Not Disturb applies.
    dnd: d.dnd && typeof d.dnd === 'object' ? parseNotificationDnd(d.dnd) : undefined,
    // Absence -> false: an older host would drop the pane's request.
    crewActions: d.crewActions === true,
    // Plain text, rendered as such; capped like the host's loader caps it, so an
    // oversized payload cannot widen the switcher row.
    localLabel: typeof d.localLabel === 'string' ? Array.from(d.localLabel.trim()).slice(0, 50).join('') : '',
    // Absence -> 0: an older host sends no failure, and no notice shows.
    localLabelStaleSince: typeof d.localLabelStaleSince === 'number' && d.localLabelStaleSince > 0 ? d.localLabelStaleSince : 0,
  }
}

export default function EmbeddedHostBridge() {
  const dispatch = useAppDispatch()
  const store = useAppStore()

  useEffect(() => {
    if (!isEmbeddedPane()) return

    // The pop-out controls ask whether the hub is the desktop app. They read
    // the stored host model through this getter, so the value has one home.
    setHostElectronReader(() => store.getState().instances.host?.electron === true)
    // Same for the hub's "a background chat finished" toast opt-in.
    setChatCompleteHostReader(() => store.getState().instances.host?.chatCompleteNotify === true)
    // And for its Do Not Disturb.
    setHostDndReader(() => store.getState().instances.host?.dnd)

    // Stop re-announcing ONLY on the parent's distinct `mc-embedded-ack`, not on
    // a host model. The parent broadcasts its model to every warm pane on any
    // input change (InstancesViewport's broadcast effect), independent of the
    // readiness handshake — so a received model is NOT proof the parent recorded
    // our readiness, and treating it as an ack would (a) let a spontaneous
    // broadcast that raced past a dropped announce stop the retries prematurely,
    // and (b) worse, let a late announce re-mark readiness after the parent gave
    // the pane up on auth-budget exhaustion, suppressing its Retry panel. The ack
    // is sent only from the parent's ready handler, after readiness is recorded,
    // so once it lands there is no pending announce left to revive readiness.
    let acked = false
    const retryTimers: number[] = []

    // The App tree reached this bridge: the last `boot` stage before `ready`.
    // A parent journal showing `boot stage=render` but not `stage=bridge` means
    // something between main.tsx and this effect (the prerequisite gate, a
    // provider, an error boundary) swallowed the tree.
    try {
      // nosemgrep: javascript.browser.security.wildcard-postmessage-configuration.wildcard-postmessage-configuration
      window.parent?.postMessage({ type: 'mc-embedded-boot', v: 1, stage: 'bridge' }, '*')
    } catch {
      /* covered by announceReady's retries */
    }

    const announceReady = () => {
      try {
        // `offlineReading`: this page keeps its content while offline
        // (lib/offlineReading), so the host may leave it on screen then.
        // `lease: 1`: this document answers `mc-embedded-ping` (lib/paneLeaseAnswer.ts).
        // nosemgrep: javascript.browser.security.wildcard-postmessage-configuration.wildcard-postmessage-configuration
        window.parent?.postMessage({ type: 'mc-embedded-ready', v: 1, lease: 1, offlineReading: true }, '*')
      } catch {
        /* no parent / cross-origin restriction — a later retry covers it */
      }
    }

    const onMessage = (e: MessageEvent) => {
      // Only trust our direct parent — origin is validated on the parent side.
      if (e.source !== window.parent) return
      // The distinct readiness ack: the parent has recorded our readiness, so
      // stop re-announcing. This is the ONLY signal that cancels the retries.
      if ((e.data as { type?: unknown })?.type === 'mc-embedded-ack') {
        if (!acked) {
          acked = true
          for (const t of retryTimers) window.clearTimeout(t)
          retryTimers.length = 0
        }
        return
      }
      const model = parseHostModel(e.data)
      if (!model) return
      dispatch(setHostModel(model))
      noteChatCompleteChanged()
      // Where the tab bar's switch / pin / stable-order relays go: exactly the
      // origin this model came from, never '*'.
      noteHostOrigin(e.origin)
      // A model that came by window `postMessage` is how a document (re)bootstraps: ask the
      // host for this document's MessagePort (RFC rfc-remote-crew-pane-relay §6.4).
      if (!isPortEvent(e)) connectParentPort(e.origin)
      // Whether this host performs image copies for us, and where to ask. Read
      // off the raw payload: it is a pane-side capability, not header state.
      noteClipboardRelayHost(
        e.origin,
        (e.data as { clipboardRelay?: unknown }).clipboardRelay === PANE_CLIPBOARD_VERSION,
      )
      // Whether this host serves the page that frames our pop-outs in the desktop app.
      noteHostCrewPopout((e.data as { crewPopout?: unknown }).crewPopout === CREW_POPOUT_VERSION)
      document.documentElement.classList.toggle(MAC_INSET_CLASS, model.macInset)
      document.documentElement.classList.toggle(WIN_INSET_CLASS, model.winInset)
      document.documentElement.classList.toggle(LINUX_INSET_CLASS, model.linuxInset)
      // Adopt the host's zoom-aware reserve; without one the pane's own :root
      // default (142px) applies.
      if (model.winInset && model.winCaptionReserve) {
        document.documentElement.style.setProperty(WIN_CAPTION_RESERVE_PROP, model.winCaptionReserve)
      } else {
        document.documentElement.style.removeProperty(WIN_CAPTION_RESERVE_PROP)
      }
      // Adopt the host window's focus mode. `echo: false` because this IS the
      // relayed value — sending it back up is what would make the two frames
      // ping-pong. A toggle the user drives inside this pane still echoes.
      // `null` = the host sent no opinion (older host): keep the pane's state.
      if (model.focusMode !== null) setFocusModeEnabled(model.focusMode, { echo: false })
    }
    window.addEventListener('message', onMessage)
    // A link to another origin opens like a target=_blank one, never in this pane.
    document.addEventListener('click', openOffOriginLink)

    // Announce readiness now, then re-announce on a bounded backoff until the
    // parent's `mc-embedded-ack` arrives — closes the mount/reload race where the
    // parent's listener wasn't wired for the first announce. Each retry no-ops
    // once acked, and the whole schedule is finite (see HANDSHAKE_RETRY_DELAYS_MS):
    // a parent that never acks lets the pane fall through to the parent's error
    // panel rather than re-posting forever.
    announceReady()
    let elapsed = 0
    for (const delay of HANDSHAKE_RETRY_DELAYS_MS) {
      elapsed += delay
      retryTimers.push(window.setTimeout(() => { if (!acked) announceReady() }, elapsed))
    }

    return () => {
      window.removeEventListener('message', onMessage)
      document.removeEventListener('click', openOffOriginLink)
      for (const t of retryTimers) window.clearTimeout(t)
      document.documentElement.classList.remove(MAC_INSET_CLASS)
      document.documentElement.classList.remove(WIN_INSET_CLASS)
      document.documentElement.classList.remove(LINUX_INSET_CLASS)
      document.documentElement.style.removeProperty(WIN_CAPTION_RESERVE_PROP)
      setFocusModeEnabled(false, { echo: false })
      noteClipboardRelayHost(null, false)
      noteHostCrewPopout(false)
      setHostElectronReader(null)
      setChatCompleteHostReader(null)
      setHostDndReader(null)
      dispatch(setHostModel(null))
    }
  }, [dispatch, store])

  return null
}
