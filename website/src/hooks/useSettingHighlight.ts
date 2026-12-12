import { useEffect, useRef } from 'react'
import { useLocation, useSearchParams } from 'react-router-dom'
import { SETTINGS_REGISTRY } from '../components/commandPalette/settingsRegistry.gen'
import { setSettingsDeepLinkTarget } from '../components/settings'
import { settingsRoute } from '../components/commandPalette/settingsRoute'
import { parsePathSegments } from '../components/subNavParams'
import { i18nT } from '../i18n/t'
import { inUntrustedContent } from '../guide/guideMarkers'
import { useRenderedLocationIsCurrent } from './useRenderedLocationIsCurrent'
import { attachUserScrollIntent, pollRowSettled } from '../utils/searchScroll'
import type { SettingEntry } from '../components/commandPalette/settingsTypes'

/**
 * Legacy highlight-id migrations. Registry ids are `<tab>.<kebab-label>`, so
 * they shift when a tab or label is renamed; bookmarks and palette history
 * keep the old ids. Map old → new here instead of letting the link silently
 * lose its highlight.
 *
 * - `slack.*` — the Slack tab collapsed into the Channels tab (nav regroup).
 * - `voice.aws-*` — labels gained (Transcribe)/(Polly) qualifiers, replacing
 *   the positional `-2` disambiguation suffix. The Polly pair then shifted
 *   again when the qualifier was corrected to the service's real name,
 *   Amazon Polly — so BOTH the positional id and the short-form id have to
 *   land on the current one.
 *
 * No key may be an id a row has now (an older label can produce an id a later
 * row takes, as `chat.fallback-model` did): that row's links would land on
 * another one. `settingHighlightAliases.test.ts` pins it over every key.
 */
const LEGACY_ID_EXACT: Record<string, string> = {
  'voice.aws-profile': 'voice.aws-profile-transcribe',
  'voice.aws-region': 'voice.aws-region-transcribe',
  'voice.aws-profile-2': 'voice.aws-profile-amazon-polly',
  'voice.aws-region-2': 'voice.aws-region-amazon-polly',
  'voice.aws-profile-polly': 'voice.aws-profile-amazon-polly',
  'voice.aws-region-polly': 'voice.aws-region-amazon-polly',
  // The pin toggle's label moved from "prompt" to "turn" vocabulary, shifting
  // the derived id with it.
  'chat.pin-the-latest-prompt': 'chat.pin-the-latest-turn',
  // The reply-threads switch sits under the same page title and moved with it.
  'developer.reply-threads-on-crewmate-chat-messages': 'developer.reply-threads-on-bot-chat-messages',
  // "Mate" was renamed "Bot", shifting both derived ids again.
  'developer.reply-threads-on-mate-chat-messages': 'developer.reply-threads-on-bot-chat-messages',
  'developer.agent-harness-per-mate': 'developer.agent-harness-per-bot',
  // The peer-session card ("Remote instance sessions", then "Remote crew
  // sessions") folded into "Chat on a crew": one switch now holds both halves.
  'developer.remote-instance-sessions': 'developer.chat-on-a-crew',
  'developer.remote-crew-sessions': 'developer.chat-on-a-crew',
  // The About tab's earlier update switches, folded into "Update overnight".
  'about.auto-update-on-restart': 'about.update-overnight',
  'about.update-notifications': 'about.update-overnight',
  'about.install-app-updates-automatically': 'about.update-overnight',
  'about.update-the-gateway-automatically': 'about.update-overnight',
  // WeChat's access select took WhatsApp's "agent" wording in place of "bot".
  'channels.who-can-message-the-bot-wechat': 'channels.who-can-message-the-agent-wechat',
  // The Crew-owned sign-in preview covers every MCP server, not only GitHub.
  'developer.github-sign-in-by-kiro-crew': 'developer.mcp-sign-in-by-kiro-crew',
  // The six Google products' OAuth apps became one Google entry.
  'connections.oauth-client-gmail': 'connections.oauth-client-google',
  'connections.oauth-client-google-drive': 'connections.oauth-client-google',
  'connections.oauth-client-google-calendar': 'connections.oauth-client-google',
  'connections.oauth-client-google-sheets': 'connections.oauth-client-google',
  'connections.oauth-client-google-docs': 'connections.oauth-client-google',
  'connections.oauth-client-google-slides': 'connections.oauth-client-google',
  // The Decisions card dropped the provider name from its title, shifting the
  // derived id with it.
  'developer.decisions-jev': 'developer.decisions',
  // The banner switch is labelled by when it fires.
  'notifications.show-a-banner-for-new-notifications': 'notifications.show-a-banner-while-this-window-is-open',
  // The engine-memory switch is labelled by the product name, Kiro Memory.
  'agent.orchestrator-memory': 'agent.kiro-memory',
  // The Kiro sign-in card left the Agent Harness tab for a Kiro account tab.
  'agent.kiro-sign-in': 'kiro-account.kiro-sign-in',
  // The engine switch left Developer > Feature previews for the KAS row on
  // Agent Harness, as a two-way choice.
  'developer.run-kas-on-kiro-crew-s-own-engine': 'agent.engine',
  // Display's View page split: these rows moved to General.
  'display.language': 'general.language',
  'display.touch-screen-layout': 'general.touch-screen-layout',
  'display.show-search-in-the-top-bar': 'general.show-search-in-the-top-bar',
  'display.reopen-where-i-left-off': 'general.reopen-where-i-left-off',
  'display.reverse-trackpad-swipe': 'general.reverse-trackpad-swipe',
  'display.use-command-bar': 'general.use-command-bar',
  'display.explore': 'general.explore',
  'display.keep-running-in-the-background-after-closing-the-window':
    'general.keep-running-in-the-background-after-closing-the-window',
  'display.show-tray-icon': 'general.show-tray-icon',
  'display.minimize-to-tray': 'general.minimize-to-tray',
  // The session-tab switch covers a new chat too, so its label no longer names
  // the sidebar.
  'chat.open-sidebar-sessions-in-a-session-tab': 'chat.open-sessions-in-their-own-tab',
  // Chat or CLI moved to Chat > Transcript.
  'display.interface': 'chat.interface',
  // Display's Sidebar colors page moved to the foot of Chat > Sessions.
  'display.palette': 'chat.palette',
  'display.intensity': 'chat.intensity',
  'display.display-mode': 'chat.display-mode',
  'display.color-the-thread-header': 'chat.color-the-thread-header',
  'display.highlight-recent-sessions': 'chat.highlight-recent-sessions',
  'display.default-for-new-sessions': 'chat.default-for-new-sessions',
  'display.show-unread-dot-on-session-cards': 'chat.show-unread-dot-on-session-cards',
  'display.show-linked-items-expanded-on-session-cards': 'chat.show-linked-items-expanded-on-session-cards',
}

/** The ids `LEGACY_ID_EXACT` rewrites, for the test that none is live. */
export const LEGACY_EXACT_HIGHLIGHT_IDS: readonly string[] = Object.keys(LEGACY_ID_EXACT)

/** Current registry ids, for fail-safe legacy rewrites below. */
const REGISTRY_IDS = new Set(SETTINGS_REGISTRY.map(e => e.id))

/** Rewrite a legacy highlight id to its current form (identity for current ids). */
export function resolveLegacyHighlightId(id: string): string {
  // A current id is never rewritten: a retired label can be reused by a new
  // row ("Fallback Model" now names the throttle fallback), and that row
  // must keep its own highlight.
  if (LEGACY_ID_EXACT[id] && !REGISTRY_IDS.has(id)) return LEGACY_ID_EXACT[id]
  if (id.startsWith('slack.')) id = `channels.${id.slice('slack.'.length)}`
  // Per-channel rows gained a "(<Channel>)" label suffix so their ids are
  // channel-qualified and order-stable. Every pre-suffix `channels.*` id in a
  // bookmark was a SlackPanel row (the only channels panel the extractor
  // mapped before the fan-out), so retarget those to the `-slack` form —
  // fail-safe: only when the bare id no longer resolves and the slack form does.
  if (id.startsWith('channels.') && !REGISTRY_IDS.has(id) && REGISTRY_IDS.has(`${id}-slack`)) {
    return `${id}-slack`
  }
  return id
}

/**
 * The ONE rendered control a registry entry names, or `null`.
 *
 * The same attribute contract the highlight probe below uses
 * (`data-setting-id` > `data-setting-key` > `data-setting-label`), minus both of
 * its forgiving fallbacks: a duplicate label resolves only at its exact
 * `occurrence` (never "the first match instead"), and a label match that carries
 * ANOTHER control's key or id never stands in. A caller that points at the
 * control it returns (the registered-action guide's arrow) must be able to say
 * "not here" rather than point at a neighbour.
 */
export function resolveSettingElementStrict(entry: SettingEntry): HTMLElement | null {
  // Content an agent or a file controls (a markdown reply, an SVG artifact)
  // can carry the same attribute strings: it is never a settings row, and it
  // never counts toward a label's occurrence either.
  const trusted = (sel: string) => Array.from(document.querySelectorAll<HTMLElement>(sel)).filter(el => !inUntrustedContent(el))
  if (entry.settingId) {
    return trusted(settingAnchorSelector('data-setting-id', entry.settingId))[0] ?? null
  }
  if (entry.configKey) {
    const byKey = trusted(settingAnchorSelector('data-setting-key', entry.configKey))[0]
    if (byKey) return byKey
  }
  const label = entry.labelKey ? i18nT(entry.labelKey) : entry.label
  const matches = trusted(settingAnchorSelector('data-setting-label', label))
  const candidate = matches[entry.occurrence - 1]
  if (!candidate) return null
  const foreignKey = candidate.getAttribute('data-setting-key')
  if (candidate.hasAttribute('data-setting-id')) return null
  if (foreignKey !== null && foreignKey !== entry.configKey) return null
  return candidate
}

/**
 * Deep-link target for the "Default Model" row in Settings → Chat.
 *
 * Registry ids are derived from the setting's LABEL, so renaming that row
 * silently breaks any hard-coded link. Callers (the in-session model picker)
 * import this constant instead of inlining the string, and
 * `ModelEffortDropdown.defaultLink.test.tsx` asserts it still resolves in
 * SETTINGS_REGISTRY — so a rename fails a test instead of shipping a dead link.
 */
export const SETTINGS_DEFAULT_MODEL_ID = 'chat.default-model'

/**
 * Deep-link target for the Turn Time Limit row in Settings → Chat → Advanced,
 * the field a `turn_timeout` error row links to. Keyed on the config path the
 * row writes, not its label, so rewording the label cannot break the link.
 */
export const SETTINGS_TURN_TIME_LIMIT_KEY = 'agent.chat_turn_timeout_secs'
export const SETTINGS_TURN_TIME_LIMIT_HIGHLIGHT = `key:${SETTINGS_TURN_TIME_LIMIT_KEY}`

/**
 * `data-setting-key` anchor of the Kiro sign-in card on Settings → Kiro
 * account, the target of the chat error row's "Sign in to Kiro" link
 * (`KIRO_SIGN_IN_PATH` in `pages/developer/kiroSignInLink.ts`). A pseudo key,
 * not a config path: nothing reads it as a setting. Declared HERE, beside the
 * other deep-link ids, because the hook has to know it: the card mounts LATE
 * (its tab loads it as a lazy chunk), so
 * the probe waits for this anchor the way it waits for a declared UI identity
 * instead of stripping it as unknown on the first tick. Every other `key:`
 * value with no registry entry and no element is still stripped at once, so
 * a typo cannot leave a dangling `?highlight=` in the URL.
 */
export const KIRO_SIGN_IN_HIGHLIGHT_ANCHOR = 'kiro-sign-in'
/** `data-setting-key` of the Default crewmate row on Developer → Config
 *  (`KiroCrewCfgTab`), the one control that changes which crewmate a new
 *  session starts as. The Crewmates roster's `default` badge links here. */
export const DEFAULT_CREWMATE_HIGHLIGHT_ANCHOR = 'default-crewmate'
/** `data-setting-key` of the Sandbox select on Developer → Config
 *  (`KiroCrewCfgTab`), keyed on the config path it writes. Settings → Session
 *  Environments links here when the strict tier withholds git logins. */
export const AGENT_SANDBOX_HIGHLIGHT_ANCHOR = 'agent.sandbox'
/** Anchors whose card mounts AFTER its page: the sign-in card waits on its
 *  lazy chunk, the Default crewmate and Sandbox rows on the config query. A
 *  `key:` link to one of these waits for the element instead of stripping the param. */
const LATE_MOUNT_ANCHORS: ReadonlySet<string> = new Set([
  KIRO_SIGN_IN_HIGHLIGHT_ANCHOR,
  DEFAULT_CREWMATE_HIGHLIGHT_ANCHOR,
  AGENT_SANDBOX_HIGHLIGHT_ANCHOR,
])


/**
 * useSettingHighlight — deep-link + highlight hook for Settings.
 *
 * Reads `?highlight=<id>` from the URL, resolves the id to the label rendered
 * in the active locale via SETTINGS_REGISTRY, finds the element by
 * `data-setting-label` (waiting for it while its panel has not mounted yet),
 * scrolls it into view, applies a temporary 2s ring flash, then strips the param.
 * Entries with an explicit settingId instead wait for that data-setting-id
 * row, so a cold panel cannot highlight a different same-label control, and
 * an entry with a configKey takes its own `data-setting-key` row first.
 *
 * Also accepts `?highlight=key:<configKey>` — first tries direct DOM lookup
 * via `data-setting-key` attribute (zero round-trip), waiting for the element
 * when it is a late-mounting anchor (LATE_MOUNT_ANCHORS); falls back to
 * resolving the dotted config key to the registry entry's id via the
 * configKey field, then proceeds with the same label lookup.
 */
/**
 * Build a `[data-setting-*="…"]` attribute selector from a settings DOM anchor
 * attribute and its value. `attr` is one of the three machine anchor names the
 * rows carry (`data-setting-id` / `data-setting-key` / `data-setting-label`) and
 * `value` is a resolved id/key/label; neither is user-visible copy — the result
 * is fed to `querySelector`/`matches`, never rendered — so this is where the
 * selector literals live, exempted by callee in `eslint.i18n.config.js`.
 */
export function settingAnchorSelector(
  attr: 'data-setting-id' | 'data-setting-key' | 'data-setting-label',
  value: string,
): string {
  return `[${attr}="${CSS.escape(value)}"]`
}

const routeSegments = (entry: SettingEntry): string[] => parsePathSegments('/settings', settingsRoute(entry).split('?')[0])
const renderedLabel = (entry: SettingEntry): string => entry.labelKey ? i18nT(entry.labelKey) : entry.label

/**
 * Whether the page shows a different Settings pane from the one a link to *id*
 * opens, for an entry with no settingId. A pane or tab click keeps `highlight`,
 * and one label repeats on sibling panes (every channel's "Folder name"). A
 * location naming no pane shows its tab's list, or its first pane in the wide
 * layout, so it is another pane only for a label that repeats; a legacy `?tab=`
 * URL names its tab in the query. A mismatch only holds the link back; the
 * param stays for the pane it names.
 */
function showsOtherPane(id: string, pathname: string, legacyTab: string | null): boolean {
  const entry = SETTINGS_REGISTRY.find(e => e.id === id)
  if (!entry || entry.settingId) return false
  const [tab = legacyTab, sub] = parsePathSegments('/settings', pathname)
  const [entryTab, entrySub] = routeSegments(entry)
  if (tab !== entryTab) return true
  if (!entrySub) return false
  if (sub) return sub !== entrySub
  const label = renderedLabel(entry)
  return SETTINGS_REGISTRY.some(o => o.tab === entry.tab && renderedLabel(o) === label && routeSegments(o)[1] !== entrySub)
}

/** How long the outline shows before it fades, and how long the fade takes. */
const HIGHLIGHT_HOLD_MS = 2000
const HIGHLIGHT_FADE_MS = 300

function clearHighlightStyles(el: HTMLElement): void {
  el.style.outline = ''
  el.style.outlineOffset = ''
  el.style.borderRadius = ''
  el.style.transition = ''
}

/** Outline *el* for a moment, tracking its fade in *pending*. A second flash of
 *  the same element restarts the hold instead of letting the first flash's fade
 *  cut it short. */
function flashSetting(pending: Map<HTMLElement, ReturnType<typeof setTimeout>>, el: HTMLElement): void {
  clearTimeout(pending.get(el))
  // A row that sits beside selectable options marks itself `data-setting-flash=
  // "neutral"`: there an accent ring reads as the option being selected.
  if (el.closest('[data-setting-flash="neutral"]') !== null) {
    el.style.outlineWidth = '2px'
    el.style.outlineStyle = 'dashed'
    el.style.outlineColor = 'var(--text)'
  } else {
    el.style.outline = '2px solid var(--accent)'
  }
  el.style.outlineOffset = '4px'
  el.style.borderRadius = '8px'
  el.style.transition = 'outline-color 0.3s ease'
  pending.set(el, setTimeout(() => {
    el.style.outlineColor = 'transparent'
    pending.set(el, setTimeout(() => {
      pending.delete(el)
      clearHighlightStyles(el)
    }, HIGHLIGHT_FADE_MS))
  }, HIGHLIGHT_HOLD_MS))
}

const nextFrame = (cb: () => void): number =>
  typeof requestAnimationFrame === 'function' ? requestAnimationFrame(cb) : (setTimeout(cb, 16) as unknown as number)

const dropFrame = (id: number): void => {
  if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(id)
  else clearTimeout(id)
}

/** Where *el* sits in the page's layout; scrolling leaves it unchanged. */
function layoutTop(el: HTMLElement): number {
  let top = 0
  for (let node: HTMLElement | null = el; node; node = node.offsetParent as HTMLElement | null) top += node.offsetTop
  return top
}

/**
 * Center *el*, then keep it centered while the page is still laying out. A
 * panel opened for the link, or a card still loading above the row, can push
 * the row down after the first scroll took its aim, leaving it below the fold.
 * The poll re-centers only when the row's layout position moves, stops once it
 * holds still (or at the poll's backstop), and gives way at once to the
 * reader's own scrolling. Returns a cancel.
 */
export function centerWhileSettling(
  el: HTMLElement,
  clock: { raf?: (cb: () => void) => number; caf?: (id: number) => void; now?: () => number } = {},
): () => void {
  const { raf = nextFrame, caf = dropFrame, now } = clock
  el.scrollIntoView({ block: 'center', behavior: 'smooth' })
  let aimed = layoutTop(el)
  let detach: () => void = () => {}
  // The poll does not cancel its own next frame, so an ended settle drops it
  // here: nothing of it may outlive the page.
  let frame: number | null = null
  const stop = pollRowSettled({
    measure: () => (el.isConnected ? layoutTop(el) : null),
    step: () => {
      const top = layoutTop(el)
      if (Math.abs(top - aimed) < 1) return
      aimed = top
      // A correction snaps: re-issuing a smooth scroll restarts the glide
      // (see glideOnceStep).
      el.scrollIntoView({ block: 'center', behavior: 'auto' })
    },
    raf: cb => (frame = raf(cb)),
    ...(now ? { now } : {}),
    onEnd: () => {
      if (frame !== null) caf(frame)
      detach()
    },
  })
  detach = attachUserScrollIntent(typeof window === 'undefined' ? undefined : window, () => stop())
  return stop
}

/**
 * @param owns Whether the mounting page currently owns the URL's `highlight`.
 *   Default `true` (Settings, which is the only element under its route). A
 *   page that also mounts this hook while REDIRECTING legacy links to Settings
 *   passes a route check here, so it does not read the Settings-bound
 *   highlight, find no anchor, and strip it before SettingsPage ever mounts.
 */
export function useSettingHighlight(owns: boolean = true): void {
  const [params, setParams] = useSearchParams()
  const location = useLocation()
  const rawHighlightId = params.get('highlight')

  /* The pending fade of each outlined element. Kept outside the probe effect on
   * purpose: that effect re-runs as soon as it strips `?highlight`, so its own
   * cleanup would cancel every fade the moment the outline appeared. */
  const fades = useRef(new Map<HTMLElement, ReturnType<typeof setTimeout>>())
  // The outlined row's running settle, kept outside the probe effect like `fades`.
  const settle = useRef<(() => void) | null>(null)

  /* A probe must not resolve while history is on another entry than the one it
   * was armed for (a pane click that committed first, or a navigation still
   * pending): its strip is a replace built from the armed location. */
  const renderedLocationIsCurrent = useRenderedLocationIsCurrent()

  // On unmount, cancel every pending fade and take the outline down now.
  useEffect(() => {
    const pending = fades.current
    return () => {
      settle.current?.()
      for (const [el, timer] of pending) {
        clearTimeout(timer)
        clearHighlightStyles(el)
      }
      pending.clear()
    }
  }, [])

  // Resolve key: prefix to a registry id via configKey lookup
  let highlightId: string | null = null
  let directConfigKey: string | null = null
  if (rawHighlightId) {
    if (rawHighlightId.startsWith('key:')) {
      const configKey = rawHighlightId.slice(4)
      directConfigKey = configKey
      const entry = SETTINGS_REGISTRY.find(e => e.configKey === configKey)
      highlightId = entry ? entry.id : null
      // If no entry found for this configKey, still null — effect will strip param
      if (!highlightId) highlightId = rawHighlightId // let the effect handle the strip
    } else {
      highlightId = resolveLegacyHighlightId(rawHighlightId)
    }
  }
  const onOtherPane = !!highlightId && !directConfigKey && showsOtherPane(highlightId, location.pathname, params.get('tab'))

  useEffect(() => {
    /* Announce the pending link BEFORE the probe, and withdraw it as soon as
     * there is none. A collapsed `SettingsSection` renders no rows, so without
     * this the probe below searches a document its target was never put into --
     * see the signal's own comment in `components/settings`. Keyed off
     * `highlightId` alone, so the withdrawal rides the re-run that the strip
     * already causes: resolved, unknown and not-ours all arrive here as "no
     * highlight", which is the one condition that means nothing is pending. */
    if (!owns || !highlightId) { setSettingsDeepLinkTarget(null); return }
    // Another pane's same-label row is not this link's; it waits for its own.
    if (onOtherPane) { setSettingsDeepLinkTarget(null); return }

    const entry = SETTINGS_REGISTRY.find(e => e.id === highlightId)
    const settingId = entry?.settingId
    /* The selector a collapsed group answers "is that row inside me?" with. Built
     * from the SAME three identities the probe resolves by, in the same precedence,
     * so a group can never reveal itself for something the probe would not accept.
     * Deliberately coarser than `findTarget`: the `occurrence` tiebreak disambiguates
     * a repeated label, which is a question only the probe can answer and which no
     * group needs to in order to know whether it holds the row. */
    const containmentSelector = settingId
      ? settingAnchorSelector('data-setting-id', settingId)
      : directConfigKey
        ? settingAnchorSelector('data-setting-key', directConfigKey)
        : entry
          ? settingAnchorSelector('data-setting-label', entry.labelKey ? i18nT(entry.labelKey) : entry.label)
          : null
    setSettingsDeepLinkTarget(containmentSelector)
    // Registry entries and known schema keys survive an async panel load.
    if (entry || directConfigKey) {
      const findDirectTarget = (): HTMLElement | null => {
        if (settingId) return document.querySelector<HTMLElement>(`[data-setting-id="${CSS.escape(settingId)}"]`)
        const key = directConfigKey ?? entry?.configKey
        if (key) return document.querySelector<HTMLElement>(`[data-setting-key="${CSS.escape(key)}"]`)
        return null
      }
      const findTarget = (): HTMLElement | null => {
        const direct = findDirectTarget()
        // A declared UI identity is authoritative even before it mounts.
        if (direct || settingId) return direct
        if (!entry) return null
        const label = entry.labelKey ? i18nT(entry.labelKey) : entry.label
        const matches = document.querySelectorAll<HTMLElement>(`[data-setting-label="${CSS.escape(label)}"]`)
        const candidate = matches[entry.occurrence - 1] ?? matches[0]
        // Keep legacy unidentified controls reachable, but another setting's UI
        // identity never satisfies a same-label request. An entry with its own
        // key was matched by it above, so only an unkeyed row stands in for it;
        // one that records none may take a keyed row, since the registry misses
        // keys a panel computes.
        const key = candidate?.getAttribute('data-setting-key')
        return candidate && !candidate.hasAttribute('data-setting-id') && (key == null || !entry.configKey) ? candidate : null
      }
      // A declared identity -- a registry entry, or a late-mounting anchor
      // (LATE_MOUNT_ANCHORS) -- is authoritative even before it mounts, so the probe waits
      // for it. An anchor already in the DOM is highlighted at once. Any other
      // `key:` value with no entry and no element is unknown enough to strip.
      if (entry || (directConfigKey && LATE_MOUNT_ANCHORS.has(directConfigKey)) || findDirectTarget()) {
        let observer: MutationObserver | null = null
        const highlightTarget = (): boolean => {
          if (!renderedLocationIsCurrent()) return false
          const el = findTarget()
          if (!el) return false
          observer?.disconnect()
          settle.current?.()
          settle.current = centerWhileSettling(el)
          flashSetting(fades.current, el)

          setParams(prev => {
            const next = new URLSearchParams(prev)
            next.delete('highlight')
            return next
          }, { replace: true })
          return true
        }
        const timer = setTimeout(() => {
          if (highlightTarget()) return
          // A cold settings query may outlive the initial render tick. Wait
          // only while this known target is pending, rather than guessing latency.
          observer = new MutationObserver(() => { highlightTarget() })
          observer.observe(document.body, { childList: true, subtree: true })
        }, 100)
        return () => {
          clearTimeout(timer)
          observer?.disconnect()
          // A page torn down mid-probe leaves nothing to resolve the link, so the
          // signal must not outlive it into the next tree.
          setSettingsDeepLinkTarget(null)
        }
      }
    }

    // An unknown id or key: strip the param.
    setParams(prev => {
      const next = new URLSearchParams(prev)
      next.delete('highlight')
      return next
    }, { replace: true })
    // location.key: every navigation re-arms the probe, which must happen
    // because a probe armed for an earlier location matches nothing. So the
    // legacy-URL translation (SettingsPage replace-navigates ?tab=X onto the
    // path form, mounting the target panel one commit LATER) starts a fresh
    // probe on the tree it lands on, rather than relying on react-router's
    // setParams identity churning with the search string, an implementation
    // detail nothing pins.
  }, [owns, highlightId, directConfigKey, onOtherPane, setParams, location.key, renderedLocationIsCurrent])
}
