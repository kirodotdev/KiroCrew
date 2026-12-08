import { memo, useState, useEffect, useMemo, useRef, type ComponentType } from 'react'
import { Check, Circle, Hourglass, LoaderCircle, Minus } from 'lucide-react'
import type { EnvironmentStart } from '../../components/sessionEnvironmentHooks'
import { motion } from 'framer-motion'

import { i18nT } from '../../i18n/t'
import { fmtElapsed } from '../../i18n/format'
import type { ChatMessage, ToolActivity } from '../../types'
import { toolReturned } from '../../utils/toolReturned'
import { GHOST_POSE_ICONS } from '../../components/GhostPoses'
import { GhostGameLoader, labelStem, pickLoaderChoice, type GhostGame, type LoaderChoice } from '../../components/GhostGames'
import { IconMotionLoader, pickIconMotion, type IconMotion, type IconMotionChoice } from '../../components/IconLoaderMotions'
import { getThemeBranding } from '../../themeBranding'
import { resolveThemeLoaderIcons } from '../../themeLoaderIcons'
import { useOptionalTheme } from '../../hooks/useTheme'
import ErrorBoundary from '../../components/ErrorBoundary'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { useBrowserLiveInControl } from '../../hooks/useBrowserLive'
import { PackLoaderImage } from './PackLoaderImage'
import { TOOL_LOG_CAP } from './types'
import type { ThinkingTipRowFn } from './ThinkingTip'
type StopState = 'idle' | 'soft_pending' | 'killing'

/** One carousel beat — the cadence the .csb4 cross-fade was built around. */
const CYCLE_MS = 2800
const SLOTS = 4

// Each slot stacks two layers that trade places over one cycle (csb-a / csb-b),
// and slots are staggered .25s apart. A layer may only be re-sampled while it is
// HIDDEN in every slot, or the swap would pop mid-fade. Derived from the keyframes
// plus the 0.75s worst-case stagger:
//   layer A (csb-a) is hidden in all slots ~1.81s–2.30s  -> swap at 2.00s
//   layer B (csb-b) is hidden in all slots ~0.47s–1.06s  -> swap at 0.80s
const SWAP_A_MS = 2000
const SWAP_B_MS = 800

/** The default icon pool, used by every theme that registers no artwork.
 *
 *  The mascot poses, not a neutral icon set. The ghost is a product-wide brand
 *  asset — the same art carries the boot splash and the crew avatars, and neither
 *  of those is theme-scoped — so the loader is not the surface where it becomes
 *  conditional on a palette. Keying the poses to one theme slug instead hides them
 *  from every user on another palette, including one whose stored
 *  `mc-color-theme` names a theme that is no longer the default: that value
 *  survives an upgrade, so the preference outlives the version that wrote it.
 *  A theme that wants its own artwork overrides this through the `themeBranding`
 *  seam. */
const DEFAULT_ICONS: ComponentType[] = GHOST_POSE_ICONS

/** Sample `SLOTS` DISTINCT indices out of `total`, avoiding any of the given sets
 *  so a swap always produces a visibly different group (never a repeat of what it
 *  replaces, and never a duplicate of the other layer). */
export function pickDistinct(total: number, ...avoid: (readonly number[] | undefined)[]): number[] {
  const n = Math.min(SLOTS, total)
  const same = (x: number[], y?: readonly number[]) =>
    !!y && y.length === x.length && x.every((v, i) => v === y[i])
  for (let attempt = 0; attempt < 12; attempt++) {
    const pool = Array.from({ length: total }, (_, i) => i)
    // Partial Fisher–Yates: draw `n` without replacement, so no duplicates.
    for (let i = 0; i < n; i++) {
      const j = i + Math.floor(Math.random() * (total - i))
      ;[pool[i], pool[j]] = [pool[j], pool[i]]
    }
    const next = pool.slice(0, n)
    if (!avoid.some(a => same(next, a))) return next
  }
  return Array.from({ length: n }, (_, i) => i)
}

const prefersReducedMotion = () =>
  typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches

/**
 * The active colour-theme slug, tracked reactively.
 *
 * Read off `<html data-theme>` rather than `useTheme()` so the footer stays
 * usable without a ThemeProvider. `applyTheme` composes that attribute as
 * `<slug>-<mode>` (and bare `<mode>` for the base 'emerald' theme), so the mode
 * suffix is stripped back off to recover the slug the themeBranding registry is
 * keyed by. Mirrors the CliPanel MutationObserver pattern, so
 * a mid-turn theme switch swaps the artwork without needing a remount.
 */
function useThemeSlug(): string {
  const read = () => {
    const t = document.documentElement.getAttribute('data-theme') || ''
    // Bare 'dark'/'light' is the base theme (applyTheme omits its slug).
    if (t === '' || t === 'dark' || t === 'light') return 'emerald'
    // Strip only a trailing '-dark'/'-light' SEGMENT. A loose /-?(dark|light)$/
    // would also eat the tail of a slug that merely ends in those letters
    // (e.g. 'highlight' -> 'high').
    return t.replace(/-(dark|light)$/, '')
  }
  const [slug, setSlug] = useState(read)
  useEffect(() => {
    const update = () => setSlug(read())
    update()
    const obs = new MutationObserver(update)
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
    return () => obs.disconnect()
  }, [])
  return slug
}

/** The loader-relevant slice of an installed pack's assets. */
type LoaderAssets = {
  loaderIcons?: readonly string[]
  loaderImages?: readonly string[]
}

/** One component per loader-image URL. The footer resolves its loader on every
 *  render, and a fresh component type each time would remount the image in its
 *  carousel slot: an animated image restarts, and a held still frame goes blank
 *  until it is painted again. */
const loaderImageIcons = new Map<string, ComponentType>()

/** A theme-supplied loader image (raster art the pack ships). Decorative: no alt
 *  text, aria-hidden, same sizing class as the mascot poses so it drops into the
 *  carousel unchanged, and held on its first frame under reduced motion. */
function loaderImageIcon(url: string): ComponentType {
  let Icon = loaderImageIcons.get(url)
  if (!Icon) {
    Icon = function LoaderImage() {
      return <PackLoaderImage className="kp" src={url} />
    }
    loaderImageIcons.set(url, Icon)
  }
  return Icon
}

/** The installed-pack slug behind an active theme id, or undefined for a built-in. */
function packSlugOf(slug: string): string | undefined {
  return slug.startsWith('custom-') ? slug.slice('custom-'.length) : undefined
}

/** Resolve what the footer should show while a turn runs. Precedence:
 *    1. `loader`               — trusted compiled component
 *    2. pack `loaderImages`    — the pack's own images (L1): one renders on its
 *                                own (self-animating WebP/APNG/GIF/SVG), 2..8
 *                                feed the carousel
 *    3. manifest `loaderIcons` — stock symbols selected by an installed pack
 *    4. compiled `loaderIcons` — trusted compiled artwork
 *    5. the default pool (the mascot poses)
 *  Invalid or empty pools are ignored rather than rendering nothing. */
export function resolveLoader(slug: string, assets?: LoaderAssets):
  | { kind: 'custom'; Component: ComponentType }
  | { kind: 'image'; src: string }
  | { kind: 'icons'; icons: ComponentType[] } {
  const branding = getThemeBranding(slug)
  if (branding?.loader) return { kind: 'custom', Component: branding.loader }
  // A pack shipping exactly one loader image gets that image on its own — an
  // animated WebP/APNG/GIF or animated SVG self-animates in the <img>. Two or
  // more images are cycled by the carousel instead.
  const packSlug = packSlugOf(slug)
  const images = assets?.loaderImages
  if (packSlug && images && images.length === 1) {
    return { kind: 'image', src: `/api/theme/${encodeURIComponent(packSlug)}/assets/${images[0]}` }
  }
  return { kind: 'icons', icons: resolveLoaderIcons(slug, assets) }
}

/** The icon pool for the default carousel under a given theme. */
export function resolveLoaderIcons(slug: string, assets?: LoaderAssets): ComponentType[] {
  // A pack's own raster art (the author's images) — backend emits 4..8 relative
  // asset paths, resolved against the theme's asset route.
  const packSlug = packSlugOf(slug)
  const images = assets?.loaderImages
  if (packSlug && images && images.length > 0) {
    return images.map(path => loaderImageIcon(`/api/theme/${encodeURIComponent(packSlug)}/assets/${path}`))
  }
  const installed = resolveThemeLoaderIcons(assets?.loaderIcons)
  if (installed.length > 0) return installed
  const registered = getThemeBranding(slug)?.loaderIcons
  if (registered && registered.length > 0) return registered
  return DEFAULT_ICONS
}

/**
 * The 4-slot loading carousel: two layers per slot cross-fading via csb-a/csb-b,
 * cascading .25s apart. Every beat, each layer re-samples 4 distinct items from
 * the pool while it is off screen, so the icons keep changing instead of looping
 * the same eight forever.
 *
 * The animation lives on a persistent `.lyr` wrapper, NOT on the icon itself:
 * swapping an item changes the rendered component type, which remounts its <svg>
 * and would restart that element's animation, desyncing it from the other layer.
 * Animating the wrapper lets the artwork inside change freely.
 */
export function SwapCarousel({ icons }: { icons: ComponentType[] }) {
  const total = icons.length
  const reduce = useMemo(prefersReducedMotion, [])
  const [sets, setSets] = useState(() => {
    const a = pickDistinct(total)
    return { a, b: pickDistinct(total, a) }
  })

  // The swap timers read the pool size through a ref, so they are armed ONCE per
  // mount. Keying the timer effect on `total` would re-arm them on a theme switch
  // and re-phase the swaps against the CSS cross-fade — which never restarts,
  // because .lyr persists — landing a swap while a layer is visible.
  const totalRef = useRef(total)
  totalRef.current = total

  // Re-seed when the pool changes (theme switch) so the sets are distinct within
  // the NEW pool. Render is already index-safe (see the modulo below); this is
  // about keeping the 4-distinct guarantee, not about avoiding a crash.
  useEffect(() => {
    setSets(() => {
      const a = pickDistinct(total)
      return { a, b: pickDistinct(total, a) }
    })
  }, [total])

  useEffect(() => {
    if (reduce) return                       // hold one pair; no churn under reduced motion
    let intA = 0, intB = 0
    const swapA = () => setSets(s => ({ ...s, a: pickDistinct(totalRef.current, s.a, s.b) }))
    const swapB = () => setSets(s => ({ ...s, b: pickDistinct(totalRef.current, s.b, s.a) }))
    // Phase each layer's swap into its own hidden window, then hold the beat.
    const toA = window.setTimeout(() => { swapA(); intA = window.setInterval(swapA, CYCLE_MS) }, SWAP_A_MS)
    const toB = window.setTimeout(() => { swapB(); intB = window.setInterval(swapB, CYCLE_MS) }, SWAP_B_MS)
    return () => {
      window.clearTimeout(toA); window.clearTimeout(toB)
      window.clearInterval(intA); window.clearInterval(intB)
    }
  }, [reduce])

  // A theme switch changes the pool DURING render, while `sets` still holds the
  // previous pool's indices — the re-seed effect only runs afterwards. Two ways
  // that renders `<undefined />` (which throws "Element type is invalid" and takes
  // the footer down mid-turn), so guard both:
  //   pool SHRANK  — an index is now out of range        -> wrap it
  //   pool GREW    — the old sets are SHORTER than the   -> render only as many
  //                  slot count, so sets.a[3] is             slots as the sets can
  //                  undefined (and NaN once wrapped)        actually fill
  if (total === 0) return null
  const at = (i: number) => icons[i % total]
  const slotCount = Math.min(SLOTS, total, sets.a.length, sets.b.length)

  return (
    <div className="csb4" data-testid="loader-carousel">
      {Array.from({ length: slotCount }, (_, i) => {
        const A = at(sets.a[i])
        const B = at(sets.b[i])
        return (
          <div className="slot" key={i}>
            <span className="lyr" data-layer="a" data-item={sets.a[i] % total}><A /></span>
            <span className="lyr" data-layer="b" data-item={sets.b[i] % total}><B /></span>
          </div>
        )
      })}
    </div>
  )
}

/** How long the text stream must stay quiet before the footer takes over from the
 *  inline caret. Ordinary inter-chunk jitter is tens of milliseconds, so this is
 *  far above the noise floor while still short enough that the model's tool-call
 *  gap does not read as a stalled turn. */
export const STREAM_IDLE_MS = 700

/**
 * True once `tick` has not advanced for `ms` while `active` — i.e. the text stream
 * has gone quiet without the turn ending.
 *
 * One timer, re-armed on each tick: no polling interval, and nothing runs at all
 * once the stream is inactive.
 */
export function useStreamIdle(tick: number | string, active: boolean, ms: number = STREAM_IDLE_MS): boolean {
  const [idle, setIdleState] = useState(false)
  // Every tick re-arms the timer and clears `idle`; while text flows it is
  // already false, so the ref skips the update instead of scheduling a render
  // of the host on every tick.
  const idleRef = useRef(false)
  useEffect(() => {
    const setIdle = (v: boolean) => { if (idleRef.current !== v) { idleRef.current = v; setIdleState(v) } }
    setIdle(false)
    if (!active) return
    const t = window.setTimeout(() => setIdle(true), ms)
    return () => window.clearTimeout(t)
  }, [tick, active, ms])
  return active && idle
}

/** Quiet time, past a slow first token, before the footer says a running turn has shown nothing new. */
export const STALL_MS = 45_000

const EMPTY_ACTIVITY_KEY = '0::0'

/** Changes whenever the current turn visibly moves: a row lands, the newest row
 *  changes role, or a row near the end grows (a reasoning burst grows a thinking
 *  row that sits above the trailing streaming row). It reads only the newest
 *  rows, so loading an older page above them leaves it unchanged. */
export function transcriptActivityKey(messages: ReadonlyArray<Pick<ChatMessage, 'role' | 'content' | 'ts'>>): string {
  if (messages.length === 0) return EMPTY_ACTIVITY_KEY
  // shortcut: only the newest three rows are read, so growth further up is not
  // seen; widen if a turn ever grows a row more than two rows from the end.
  return messages.slice(-3).map(m => `${m.role}:${m.content.length}:${m.ts ?? ''}`).join('|')
}

function lastUserIndex(messages: ReadonlyArray<Pick<ChatMessage, 'role'>>): number {
  for (let i = messages.length - 1; i >= 0; i--) if (messages[i].role === 'user') return i
  return -1
}

/** The current turn's opener is this tab's own optimistic send. */
export function turnSentHere(messages: ReadonlyArray<Pick<ChatMessage, 'role' | 'meta'>>): boolean {
  const i = lastUserIndex(messages)
  return i >= 0 && !!messages[i].meta?.optimistic
}

/** Every tool call in the slot's tool log (`selectSlotToolLog`, where each new
 *  call adds an entry not yet returned) has returned, was refused or belongs
 *  to a turn that ended without its result (`turn_ended`); false
 *  while the log holds none. A call is judged by its newest entry per
 *  `tool_call_id`, the one a result lands on, and a full log is never trusted:
 *  it may have dropped a call still running. */
export function allToolCallsReturned(log: ReadonlyArray<Pick<ToolActivity, 'type' | 'output' | 'output_partial' | 'rejected' | 'turn_ended' | 'tool_call_id'>>): boolean {
  if (log.length >= TOOL_LOG_CAP) return false
  const calls = new Map<string | number, (typeof log)[number]>()
  log.forEach((e, i) => { if (e.type === 'tool') calls.set(e.tool_call_id || i, e) })
  return calls.size > 0 && [...calls.values()].every(e => e.rejected || e.turn_ended || (toolReturned(e) && !e.output_partial))
}

/** Whether this view may watch the turn for a stall. A turn already running
 *  when the view opened on its session (a reload, a switch, a split pane) is
 *  read from a saved page, which cannot tell a quiet tool call from a stall,
 *  so it is watched only once its transcript moves after the first loaded
 *  key. A turn this view sent, or one that starts after the view
 *  read an authoritative idle page (`activityKey` set while not running), is
 *  watched at once. The store's running flag during a switch is provisional,
 *  so a session change always starts as restored.
 *  shortcut: a session already stuck when opened stays silent until it moves;
 *  upgrade when the slot record carries the turn's live phase. */
function useStallArmed(session: string, running: boolean, activityKey: string | undefined, sentHere: boolean): boolean {
  const seen = useRef({ session, restored: true, base: undefined as string | undefined, moved: false })
  if (seen.current.session !== session) seen.current = { session, restored: true, base: undefined, moved: false }
  if (sentHere || (!running && activityKey !== undefined)) seen.current.restored = false
  const s = seen.current
  // The first key is the baseline, however few rows it has: a host passes no
  // key until its authoritative page lands, so that page is not movement. A
  // running turn always has its opener, so an empty transcript (a switch that
  // failed and cleared it) is never that page.
  if (s.restored && running && activityKey !== undefined && activityKey !== EMPTY_ACTIVITY_KEY) {
    if (s.base === undefined) s.base = activityKey
    else if (activityKey !== s.base) s.moved = true
  }
  return !s.restored || s.moved
}

/** When the turn last moved, once it has held still for `STALL_MS` while `active`; null until then. */
function useStallSince(activityKey: string, active: boolean): number | null {
  const stalled = useStreamIdle(activityKey, active, STALL_MS)
  // The real time of the last move, not the notice's mount: a throttled
  // background tab fires the timer late and must still show the true gap.
  const lastMoveRef = useRef(0)
  useEffect(() => { lastMoveRef.current = Date.now() }, [activityKey, active])
  return stalled ? lastMoveRef.current : null
}

/** The sentence is a live region announced once; the ticking time opts out of
 *  live announcements, including those from the surrounding transcript. */
function StallNotice({ since }: { since: number }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(t)
  }, [])
  const elapsed = Math.floor(Math.max(STALL_MS, now - since) / 1000) * 1000
  return (
    <div data-testid="chat-footer-stall" className="mt-2 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-[13px] text-muted">
      <span role="status">{i18nT('pages.chat.chatFooter.stalled')}</span>
      <span aria-live="off" className="tabular-nums" data-testid="chat-footer-stall-elapsed">{i18nT('pages.chat.chatFooter.stall_elapsed', { elapsed: fmtElapsed(elapsed, { wholeSeconds: true }) })}</span>
    </div>
  )
}

/** `streamIdleMs` is how long `streamTick` must hold still before a quiet
 *  stream counts as quiet. A live-socket host keeps the default; a POLLING host
 *  (ChatEmbed) passes a window wider than its poll interval, because its tick
 *  only advances once per poll and a shorter window would flash the indicator
 *  between every two reads of a reply that is still arriving. */
const ChatFooter = memo(function ChatFooter({ running, stopping, state, lastRole, regenerating, stopState, streamTick = 0, sendUnconfirmed = false, streamIdleMs = STREAM_IDLE_MS, statusLabel, browserSessionKey = null, activityKey, sentHere = false, waitingOnUser = false, toolsReturned = false, thinkingTipRow = null, admissionQueued = false }: {
  /** Shared Crew: the turn still waits in fair admission, so nothing runs yet and
   *  the queued message's own line is the only status. */
  admissionQueued?: boolean
  running: boolean; stopping: boolean; state: string; lastRole: string; regenerating?: boolean; stopState?: StopState; streamTick?: number; sendUnconfirmed?: boolean; streamIdleMs?: number
  /** `transcriptActivityKey(messages)` whenever the host's transcript is
   *  authoritative (loaded, no switch in flight), running or not; a host may
   *  pass it only while a turn runs. A host that passes it opts in to the
   *  notice that the turn has shown nothing new for `STALL_MS`. */
  activityKey?: string
  /** `turnSentHere(messages)`: this tab sent the current turn, so its stall
   *  watch starts at once even when the footer mounts with the turn running. */
  sentHere?: boolean
  /** The turn is parked on the person (a tool approval or a question card), so
   *  its quiet is theirs to end and the stall notice stays off. */
  waitingOnUser?: boolean
  /** `allToolCallsReturned` over this slot's tool log. The slot reads
   *  `tool_running` from a tool row until the next text chunk, so once its
   *  calls returned the quiet is the model's and the stall notice is watched. */
  toolsReturned?: boolean
  /** Replaces "Thinking…" while the turn is not yet thinking — a remote session
   *  environment still starting (`useEnvironmentStartLabel`). */
  statusLabel?: EnvironmentStart | null
  /** The slot this footer stands under. While the person holds that session's
   *  browser (BrowserLiveCard takeover) the line reads "Waiting for you to hand
   *  the browser back" instead of "Thinking…", because the agent is not. */
  browserSessionKey?: string | null
  /** Draws the "Thinking…" row with its exploratory tip after it
   *  (`ThinkingTip.tsx`). Only the full dashboard chat passes it, and only
   *  while there is a tip or a failed tip load; every other host leaves the
   *  row as it was. */
  thinkingTipRow?: ThinkingTipRowFn | null
}) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const browserInControl = useBrowserLiveInControl(browserSessionKey)
  const slug = useThemeSlug()
  const themeState = useOptionalTheme()
  const packSlug = packSlugOf(slug)
  const installedTheme = packSlug ? themeState?.customThemeDataMap.get(packSlug) : undefined
  const loader = resolveLoader(slug, installedTheme?.assets)
  // Set when a loader image fails to load; a new theme brings new art, so retry it.
  const [artFailed, setArtFailed] = useState(false)
  useEffect(() => { setArtFailed(false) }, [slug])
  // One loader per turn: the pose carousel or one of the ghost games, drawn when
  // the turn starts and held until it ends, so the indicator does not change
  // scene each time it reappears between streamed segments. Adjusting state
  // during render (rather than in an effect) lands the new draw on the same
  // render the turn starts, with no frame of the previous turn's loader.
  const thinkingLabel = i18nT('pages.chat.chatFooter.thinking')
  const turnActive = !!regenerating || running
  const [prevTurnActive, setPrevTurnActive] = useState(turnActive)
  const [loaderChoice, setLoaderChoice] = useState<LoaderChoice>(() => pickLoaderChoice(thinkingLabel))
  // A game whose art fails to load falls back to the carousel for the rest of
  // that turn. It is kept apart from `artFailed`, which hides ALL loader art:
  // one broken game asset must not take the carousel down on later turns too.
  const [gameFailed, setGameFailed] = useState(false)
  // A THEME's icon pool draws the same way, over the carousel and the icon
  // motions, with the icons the motion shows sampled once for the turn.
  const iconPoolSize = loader.kind === 'icons' ? loader.icons.length : 0
  const [iconMotion, setIconMotion] = useState<IconMotionChoice>(() => pickIconMotion())
  const [iconPicks, setIconPicks] = useState(() => pickDistinct(iconPoolSize))
  if (turnActive !== prevTurnActive) {
    setPrevTurnActive(turnActive)
    if (turnActive) {
      setLoaderChoice(pickLoaderChoice(thinkingLabel))
      setGameFailed(false)
      setIconMotion(pickIconMotion())
      setIconPicks(pickDistinct(iconPoolSize))
    }
  }
  const reduceMotion = useMemo(prefersReducedMotion, [])
  // Games replace only the DEFAULT pose pool: a theme's own artwork always wins,
  // and reduced motion keeps the carousel, which already holds still for it.
  // `ellipsis` also needs a label that still ends in "…" (a language switch
  // mid-turn may have changed it), and "Thinking…" itself on screen: while a
  // remote environment's stage label, or the browser hand-back label, stands in
  // for it there is no "…" to eat.
  // Without either it falls back to the carousel.
  const labelWithoutEllipsis = labelStem(thinkingLabel)
  const game: GhostGame | null =
    loader.kind === 'icons' && loader.icons === DEFAULT_ICONS && !reduceMotion && !gameFailed && loaderChoice !== 'carousel'
      && (loaderChoice !== 'ellipsis' || (labelWithoutEllipsis !== null && !statusLabel && !browserInControl))
      ? loaderChoice : null
  // Motions apply to a theme's icon pool only (the default poses have the ghost
  // games), and never under reduced motion. They are choreographed for four
  // slots (the spotlight dot's stops, the shuffle's pairs), so a pool of fewer
  // than four icons keeps the carousel, which already handles a short pool.
  const iconLoaderMotion: IconMotion | null =
    loader.kind === 'icons' && loader.icons !== DEFAULT_ICONS && !reduceMotion && iconMotion !== 'carousel'
      && iconPicks.length >= 4
      ? iconMotion : null
  // Text is only ACTIVELY streaming while the slot says so AND chunks keep
  // arriving. `lastRole` alone cannot tell the two apart: the trailing
  // 'streaming' message is deliberately left unfinalized across a whole tool
  // group (chat_segment is withheld so tool ordering survives), and the model
  // also goes quiet for seconds while it generates a tool call. Both looked like
  // "still streaming", so the loader stayed hidden with nothing else moving.
  const streamingText = lastRole === 'streaming' && state === 'streaming'
  const streamQuiet = useStreamIdle(streamTick, streamingText, streamIdleMs)
  // Off where the footer already names the wait (a tool call not yet returned,
  // which may rightly run for many minutes, a stop, a compaction, an
  // environment start, a browser hand-back), while the turn waits on the
  // person, and while the newest send is unconfirmed.
  const stallArmed = useStallArmed(browserSessionKey ?? '', running, activityKey, sentHere)
  const stallWatched = stallArmed && activityKey !== undefined && running && !stopping && !sendUnconfirmed && !waitingOnUser
    && !statusLabel && !browserInControl && (state !== 'tool_running' || toolsReturned) && state !== 'compacting'
    && stopState !== 'soft_pending' && stopState !== 'killing'
  const stallSince = useStallSince(`${browserSessionKey ?? ''}:${activityKey ?? ''}`, stallWatched)
  // Hidden once the turn is inactive. While the turn RUNS the indicator shows for
  // thinking, tool calls, AND the gaps between steps: the backend keeps
  // slot.running true for the whole turn, so the post-tool gap stays covered
  // rather than letting the indicator vanish mid-turn.
  if (!regenerating && !running && stopState !== 'soft_pending' && stopState !== 'killing') return null
  if (admissionQueued && !regenerating && !stopping && stopState !== 'soft_pending' && stopState !== 'killing') return null
  // ...but never while text is actively arriving: MarkdownRenderer already renders
  // the real blinking caret (.streaming-caret) there, and a second indicator
  // alongside it reads as two cursors.
  if (!regenerating && streamingText && !streamQuiet && stopState !== 'soft_pending' && stopState !== 'killing') return null
  // ...and not while the newest send is a bubble whose receipt never came
  // (`selectTrailingSendUnconfirmed`): that row already says "Delivery
  // pending…" and the WARN notice under it says the delivery is unconfirmed,
  // so "Thinking…" beneath both would claim the agent is working on a message
  // nothing proves it received. Exactly the PLAIN running branch below yields;
  // a stop in flight, a kill, a compaction or a regenerate is a different
  // statement about the slot and still shows. The receipt or echo that finally
  // confirms the row clears the mark, and the indicator returns by itself.
  if (sendUnconfirmed && !regenerating && !stopping && state !== 'compacting' && stopState !== 'soft_pending' && stopState !== 'killing') return null
  // The ghost poses animate; the "Thinking…" label sits beside them (see the
  // comment where it renders). Built here so the exploratory tip can sit after
  // it without adding a wrapper to the row when there is no tip.
  const showThinkingTip = !browserInControl && !statusLabel
  const statusRow = (
          <div
            className="inline-flex items-center gap-2"
            role="status"
            // The stage name only, not the ticking elapsed time, so assistive
            // tech is not re-announced every second.
            aria-label={browserInControl ? i18nT('pages.chat.browserLiveCard.waiting_for_hand_back') : statusLabel ? statusLabel.stage : i18nT('pages.chat.chatFooter.thinking')}
          >
            {/* A throwing theme loader must not reach the route-level boundary and
                blank the chat; it renders nothing (the label alone then carries
                the indicator). */}
            {game && game !== 'ellipsis' && <span className="contents" onErrorCapture={() => setGameFailed(true)}>
              <ErrorBoundary fallback={null}><GhostGameLoader game={game} /></ErrorBoundary>
            </span>}
            {!game && !artFailed && <span className="contents" onErrorCapture={() => setArtFailed(true)}>
            <ErrorBoundary fallback={null}>
              {loader.kind === 'custom'
                // The theme replaced the whole loader — it owns its size and motion.
                ? <loader.Component />
                : loader.kind === 'image'
                  // The pack shipped a single image — rendered on its own, self-
                  // animating if it's an animated WebP/APNG/GIF or SVG, and held on
                  // its first frame under reduced motion. Sized to a carousel slot
                  // (14px) with object-contain so an intrinsically large image
                  // cannot expand the footer band; decorative, so aria-hidden + no alt.
                  ? <PackLoaderImage
                      className="kp"
                      src={loader.src}
                      style={{ width: 14, height: 14, objectFit: 'contain' }}
                    />
                  : iconLoaderMotion
                    ? <IconMotionLoader motion={iconLoaderMotion} icons={loader.icons} picks={iconPicks} />
                    : <SwapCarousel icons={loader.icons} />}
            </ErrorBoundary>
            </span>}
            {/* A starting remote environment names its stage, with the elapsed
                time, in place of "Thinking…". Either label is aria-hidden: the
                status row's aria-label carries the accessible name. */}
            {browserInControl
              ? <span aria-hidden="true" className="text-muted text-[13px] font-mono">{i18nT('pages.chat.browserLiveCard.waiting_for_hand_back')}</span>
              : statusLabel
              ? <span aria-hidden="true" className="text-muted text-[13px] font-mono tabular-nums">{statusLabel.label}</span>
              : <span aria-hidden="true" className="thinking-shimmer text-[13px] font-mono">{game === 'ellipsis' ? labelWithoutEllipsis : thinkingLabel}</span>}
            {/* The ellipsis game follows the label: it eats the "…" the label just dropped. */}
            {game === 'ellipsis' && <span className="contents" onErrorCapture={() => setGameFailed(true)}>
              <ErrorBoundary fallback={null}><GhostGameLoader game="ellipsis" /></ErrorBoundary>
            </span>}
          </div>
  )
  // width from CSS var --mc-content-width
  return (
    <div data-testid="chat-footer" className={`px-4 mx-auto w-full py-1${regenerating ? '' : ' animate-slide-up'}`} style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
      {/* Vertical breathing room only. A horizontal pad here would stack on the
          row wrapper's own `px-4` gutter and inset the indicator 14px right of
          every message, tool and card row it sits under. */}
      <div className="py-2.5">
        {stopState === 'soft_pending' ? (
          <motion.span
            className="text-danger text-[13px] font-mono"
            animate={{ opacity: [0.6, 1, 0.6] }}
            transition={{ duration: 1.2, repeat: Infinity }}
          >{i18nT('pages.chat.chatFooter.stopping')}</motion.span>
        ) : stopState === 'killing' ? (
          <span className="text-danger text-[13px] font-mono">{i18nT('pages.chat.chatFooter.killing')}</span>
        ) : !regenerating && stopping ? (
          <span className="text-muted text-[13px] font-mono animate-pulse">{i18nT('pages.chat.chatFooter.stopping')}</span>
        ) : !regenerating && state === 'compacting' ? (
          <span className="text-muted text-[13px] font-mono animate-pulse"><Hourglass className="lucide-inline" /> {i18nT('pages.chat.chatFooter.compacting')}</span>
        ) : (
          // The ghost poses animate; the "Thinking…" label sits beside them so a
          // first-time (sighted) user reads what the row means instead of guessing
          // at bare glyphs (#19377). `role=status` + aria-label keep a stable
          // accessible name for assistive tech (the pose art is aria-hidden), so
          // the label is now visible to everyone, not screen-reader-only (#13779).
          showThinkingTip && thinkingTipRow ? thinkingTipRow(statusRow) : statusRow
        )}
        {stallSince !== null && <StallNotice since={stallSince} />}
        {statusLabel && !stopping && stopState !== 'soft_pending' && stopState !== 'killing' && (
          // The whole start, not just its current stage: which steps are done,
          // which one is running and for how long, and what is still ahead.
          <ol className="m-0 mt-2 p-0 list-none grid gap-1" data-testid="environment-start-steps">
            {statusLabel.steps.map((step) => (
              <li
                key={step.key}
                className={`flex items-center gap-2 text-[12.5px] ${step.state === 'current' ? 'text-text' : 'text-muted'} ${step.state === 'pending' || step.state === 'skipped' ? 'opacity-60' : ''}`}
                aria-current={step.state === 'current' ? 'step' : undefined}
              >
                {step.state === 'done' ? (
                  <Check className="lucide-inline shrink-0 text-ok" aria-hidden />
                ) : step.state === 'current' ? (
                  <LoaderCircle className="lucide-inline shrink-0 text-accent motion-safe:animate-spin" aria-hidden />
                ) : step.state === 'skipped' ? (
                  <Minus className="lucide-inline shrink-0" aria-hidden />
                ) : (
                  <Circle className="lucide-inline shrink-0" aria-hidden />
                )}
                <span>{step.label}</span>
                {step.state === 'current' && <span className="tabular-nums text-muted">{statusLabel.elapsed}</span>}
                <span className="sr-only">
                  {step.state === 'done'
                    ? i18nT('sessionEnvironments.picker.stepDone')
                    : step.state === 'skipped'
                      ? i18nT('sessionEnvironments.picker.stepSkipped')
                      : step.state === 'pending'
                        ? i18nT('sessionEnvironments.picker.stepPending')
                        : ''}
                </span>
              </li>
            ))}
          </ol>
        )}
      </div>
    </div>
  )
})

export default ChatFooter
