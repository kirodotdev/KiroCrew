/**
 * Side-panel tab contributions.
 *
 * Turns the `contributes.panelTabs` declarations of the installed apps into the
 * body-owning tabs the chat side panel can open. The host reads the answer as
 * data — it never names a specific app — and mounts each tab's `entry` through
 * the same in-process ESM app host `ui.pages` use (an `AppHost`), so a second
 * tab-contributing app costs no host change and no app code crosses the boundary.
 *
 * Kept as a pure function over a locally pinned subset of `GET /api/apps` (same
 * reason `overlaySlots.ts` and `appNav.ts` pin their own records): a field this
 * derivation depends on cannot quietly change shape underneath it. The manifest
 * is the source of truth for app tabs; the core registers none.
 *
 * A downstream edition can also add a tab of its own with `registerPanelTabs`
 * (an extension seam, see `docs/extension-seams.md`). Its body is an
 * edition-bundled React component, not an app entry, so it needs no installed
 * app record and no app enable state can drop it. Its descriptors join the same
 * list, under the reserved app name {@link EDITION_TAB_APP}, so the strip, chip,
 * icon, persistence and prune code treat it as any other contributed tab.
 */
import { useMemo, type ComponentType } from 'react'
import type { InstalledApp } from '../components/appstore/types'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import { reportSeamCollision } from '../apps/seamCollision'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'

/** One `contributes.panelTabs[]` entry as it arrives from the manifest. */
export interface AppPanelTabDecl {
  id?: string
  title?: string
  menuLabel?: string
  menuDescription?: string
  icon?: string
  entry?: string
}

/** The subset of `GET /api/apps` this module reads. */
export interface PanelTabAppRecord {
  name: string
  enabled?: boolean
  /** Set when the gateway skipped this built-in at boot: it has no routes, so it is not live. */
  unavailable?: { reason: string }
  manifest?: {
    contributes?: { panelTabs?: AppPanelTabDecl[] }
  }
}

/**
 * A resolved, ready-to-render side-panel tab. `kind` is the persisted tab kind
 * `app:<appName>:<id>`. `title`/`icon`/`entry` are re-read from the manifest on
 * every resolve, so a manifest change is reflected without rewriting a persisted
 * tab (only `{ kind, appName, tabId }` is persisted).
 */
export interface PanelTabDescriptor {
  kind: `app:${string}`
  appName: string
  tabId: string
  title: string
  menuLabel: string
  menuDescription?: string
  /** Lucide icon NAME (resolved to a glyph by the consumer, not a ReactNode —
   *  the descriptor crosses no React boundary). */
  icon: string
  /** ESM entry relative to the app root that the AppHost mounts as the body.
   *  Empty for an edition tab, which has `component` instead. */
  entry: string
  /** An edition tab's body (`registerPanelTabs`), rendered in place of an
   *  `AppHost`. Absent on every app tab. */
  component?: ComponentType<EditionPanelTabProps>
  /** An edition tab kept in the pinned block of every chat (see `syncPinned`). */
  pinned?: boolean
}

/** What an edition tab's component receives. */
export interface EditionPanelTabProps {
  /** Whether the tab is the one the person sees, so a hidden body can pause work. */
  active: boolean
  /** The chat slot that owns this tab body. */
  slot: string
}

/** One `registerPanelTabs` entry. */
export interface EditionPanelTab {
  /** Stable id, unique among edition tabs. The persisted kind is
   *  `app:(edition):<id>`. */
  id: string
  /** The labels are read at render time, so they follow the language the person
   *  picked after registration (a string fixed at module load would not). */
  title: () => string
  menuLabel: () => string
  menuDescription?: () => string
  /** Lucide icon name, as for an app tab. */
  icon: string
  component: ComponentType<EditionPanelTabProps>
  /** Keep the tab in every chat: pinned after the core's block, never closable,
   *  not offered in the + menu. */
  pinned?: boolean
}

/**
 * The app name an edition tab is recorded under. An app name starts with a
 * letter or digit and holds no parenthesis (`APP_NAME_RE` in
 * `kiro_crew/apps/execution.py`), so no installed app can contribute a tab that
 * collides with one.
 */
export const EDITION_TAB_APP = '(edition)'

/** True for an edition tab's kind (`app:(edition):<id>`). Such a body holds no
 *  frame a remount would lose, so it is rendered by the active chat only and is
 *  kept out of the cross-slot app-tab hosting (`useAllAppTabs`). */
export function isEditionPanelTabKind(kind: string): boolean {
  return typeof kind === 'string' && kind.startsWith(`${KIND_PREFIX}${EDITION_TAB_APP}:`)
}

const KIND_PREFIX = 'app:'

/**
 * Most tabs one app may contribute, mirroring `_MAX_PANEL_TABS_PER_APP` in
 * `apps/manifest.py`. Enforced on this side too: a cap only the manifest checks
 * would let a hand-edited `app.json` render an unbounded strip, and one only the
 * reader checks silently truncates without telling the app author.
 */
export const MAX_PANEL_TABS_PER_APP = 8

/** The persisted tab kind for a contributed tab. Exported so the reader and the
 *  persistence layer derive it the same way. */
export function panelTabKind(appName: string, tabId: string): `app:${string}` {
  return `${KIND_PREFIX}${appName}:${tabId}`
}

/** True for a kind produced by {@link panelTabKind} — an app-contributed,
 *  re-mountable tab, as opposed to a core kind or the ephemeral `app` MCP tab.
 *  A type predicate, so a caller that narrows on it can index a `Record` keyed by
 *  the built-in kinds without a cast.
 *
 *  The `typeof` guard is load-bearing, not defensive noise: the persisted bucket is
 *  parsed straight out of localStorage and cast, so a hand-edited or
 *  downgrade-written `kind` can be a number or null by the time hydration reaches
 *  here. `kind.startsWith` on one of those throws inside the tab-projection memo,
 *  which is upstream of the whole chat render — one malformed stored value would
 *  take the page down, and clearing it would need devtools. */
export function isPanelTabKind(kind: string): kind is `app:${string}` {
  return typeof kind === 'string' && kind.startsWith(KIND_PREFIX)
}

/**
 * Resolve the contributed side-panel tabs across the installed apps.
 *
 * Only ENABLED apps contribute: an app's enable state is the user's opt-in. Apps
 * are considered in name order so the strip order is stable across gateway
 * restarts rather than depending on a directory scan.
 *
 * A declaration missing id/title/menuLabel/entry, or a duplicate kind, is warned
 * and skipped rather than applied — each would otherwise fail as a silent absence
 * or an unrenderable tab. Tabs past {@link MAX_PANEL_TABS_PER_APP} are warned and
 * dropped for the same reason. These declarations arrive from installed app
 * manifests (a third party, or a hand-edited app.json), so they warn rather than
 * throw: a bad manifest must never take the dashboard down.
 */
export function resolvePanelTabs(apps: readonly PanelTabAppRecord[]): PanelTabDescriptor[] {
  const out: PanelTabDescriptor[] = []
  const seen = new Set<string>()
  // `api.listApps` is not guaranteed to hand back an array — `normalizeInstalledApps`
  // returns its input untouched when it is not one — and this runs inside a `useMemo`
  // during render, so spreading a non-array would throw `apps is not iterable` and
  // take the whole chat page down. Same guard the sibling contributed-commands
  // resolver makes, and the reason this module warns rather than throws throughout.
  const list = Array.isArray(apps) ? apps : []
  // Byte order, not a locale comparison: `name` is the `/api/apps` identifier, and
  // the strip order must be the same answer for every viewer.
  const sorted = [...list].sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0))
  for (const app of sorted) {
    if (!app.enabled || app.unavailable) continue
    // A hand-edited app.json can carry `"panelTabs": {}` — an object satisfies the
    // optional-chain and the `?? []` default, then `.slice` is not a function. The
    // manifest normalizer does not coerce `contributes`, so the shape is checked here.
    const rawDeclared = app.manifest?.contributes?.panelTabs
    const declared = Array.isArray(rawDeclared) ? rawDeclared : []
    if (declared.length > MAX_PANEL_TABS_PER_APP) {
      // eslint-disable-next-line no-console -- a dropped contribution is invisible otherwise
      console.warn(`[panelTabs] app ${app.name} declares ${declared.length} tabs; only the first ${MAX_PANEL_TABS_PER_APP} are used`)
    }
    for (const decl of declared.slice(0, MAX_PANEL_TABS_PER_APP)) {
      const tabId = decl.id
      if (!tabId || !decl.title || !decl.menuLabel || !decl.entry) {
        // eslint-disable-next-line no-console -- a refused contribution is invisible otherwise
        console.warn(`[panelTabs] app ${app.name} tab ${tabId ?? '(no id)'} missing id/title/menuLabel/entry; ignoring`)
        continue
      }
      const kind = panelTabKind(app.name, tabId)
      if (seen.has(kind)) {
        // eslint-disable-next-line no-console -- a refused contribution is invisible otherwise
        console.warn(`[panelTabs] app ${app.name} declares duplicate tab ${tabId}; ignoring`)
        continue
      }
      seen.add(kind)
      out.push({
        kind,
        appName: app.name,
        tabId,
        title: decl.title,
        menuLabel: decl.menuLabel,
        menuDescription: decl.menuDescription,
        icon: decl.icon ?? '',
        entry: decl.entry,
      })
    }
  }
  return out
}

const EDITION_TABS: EditionPanelTab[] = []

/**
 * Register one or more edition side-panel tabs (an extension seam). Call at
 * module load, from the edition's composition root, before the panel renders:
 * this registry is not reactive. A duplicate or empty `id` is a collision
 * (`reportSeamCollision`) and is ignored.
 */
export function registerPanelTabs(tabs: EditionPanelTab[]): void {
  for (const t of tabs) {
    if (!t.id || EDITION_TABS.some(e => e.id === t.id)) {
      reportSeamCollision('panelTabs', `edition panel tab ${t.id || '(no id)'} already registered or has no id; ignoring`)
      continue
    }
    EDITION_TABS.push(t)
  }
}

/** One edition tab as a descriptor, its labels read now. */
function describe(t: EditionPanelTab): PanelTabDescriptor {
  return {
    kind: panelTabKind(EDITION_TAB_APP, t.id),
    appName: EDITION_TAB_APP,
    tabId: t.id,
    title: t.title(),
    menuLabel: t.menuLabel(),
    menuDescription: t.menuDescription?.(),
    icon: t.icon,
    entry: '',
    component: t.component,
    pinned: !!t.pinned,
  }
}

/** The registered edition tabs, in registration order, labelled in the current language. */
export function editionPanelTabDescriptors(): PanelTabDescriptor[] {
  return EDITION_TABS.map(describe)
}

/** The edition tabs that stay in every chat's pinned block. */
export function pinnedEditionPanelTabs(): PanelTabDescriptor[] {
  return EDITION_TABS.filter(t => t.pinned).map(describe)
}

registerModuleStateReset(() => { EDITION_TABS.length = 0 })

/** Pure lookup over an already-resolved list. */
export function panelTabDescriptor(
  kind: string,
  tabs: readonly PanelTabDescriptor[],
): PanelTabDescriptor | undefined {
  return tabs.find(d => d.kind === kind)
}

/**
 * The contributed side-panel tabs from the installed apps. Reuses the shared
 * `['apps']` query so it costs no extra fetch and reflects enable/disable and
 * install/uninstall the same moment every other apps consumer does.
 *
 * The `queryFn` guards the CALL, not just its rejection, matching
 * `useSessionControls` — the other `['apps']` observer — for the reason its note
 * gives: a partially-mocked or trimmed `api` surface makes `api.listApps`
 * undefined, and handing that straight to `useQuery` registers an observer with
 * no function. Observers on one key share the fetch, so ours would then decide
 * the key has no `queryFn` and take the OTHER consumer down with it — the
 * composer's session-control chips render "Session controls unavailable" even
 * though their own hook guarded correctly.
 *
 * That guard is why the query lives HERE and is exported rather than written at each
 * call site: a second hand-rolled `['apps']` observer is a second chance to register
 * the unguarded form, and the failure it causes surfaces in an unrelated feature.
 */
export function useInstalledApps(): {
  apps: InstalledApp[]
  error: unknown
  isError: boolean
  /** No answer yet: `apps` is empty because the list has not loaded, not because nothing is installed. */
  isPending: boolean
  /**
   * The FIRST load failed, so there is no list at all. Distinct from `isError`,
   * which a failed background refetch also raises while the cached list is
   * still served: a reader that would replace its view on failure wants this one.
   */
  isLoadingError: boolean
  /** Ask the gateway for the list again (a Retry control after a failed load). */
  refetch: () => void
} {
  const { data, error, isError, isPending, isLoadingError, refetch } = useQuery({
    queryKey: ['apps'],
    queryFn: () => (typeof api?.listApps === 'function' ? api.listApps() : []),
  })
  // Array-checked, not just nullish-checked: `api.listApps` can answer with a
  // non-array (the normalizer passes a bad payload through), and every consumer here
  // goes on to `.find`/`.filter` it.
  return {
    apps: Array.isArray(data) ? (data as InstalledApp[]) : [],
    error,
    isError,
    isPending,
    isLoadingError,
    refetch,
  }
}

/**
 * The installed apps the `['apps']` cache already holds, without asking for them.
 *
 * A disabled observer: it reads whatever answer the shell's own `['apps']` read has
 * put in the cache and re-renders when that answer arrives, but never starts a
 * request, waits on one, or reports one failing. `undefined` means "nothing known
 * yet" (no answer cached, or one that is not a list), so an empty array is a list
 * that really names no app. It registers the same guarded `queryFn` as
 * `useInstalledApps`, so the key keeps a guarded function whichever observer
 * registered last.
 */
export function useLoadedInstalledApps(): InstalledApp[] | undefined {
  return useInstalledAppsWhen(false).apps
}

/**
 * `useLoadedInstalledApps` when *fetch* is false. When it is true, the list is
 * asked for if no read has cached it, and `settled` is false until an answer (a
 * list, or a failed first load) is in, so a reader whose render DOES depend on
 * the list can wait for it instead of reading "nothing installed" too early.
 *
 * `apps` is `undefined` until a list is cached, as for `useLoadedInstalledApps`.
 * `loadError` is set only when *fetch* is true and the list never loaded, and
 * `retry` asks again. A failed background refetch keeps the cached list and no
 * error.
 */
export function useInstalledAppsWhen(fetch: boolean): {
  apps: InstalledApp[] | undefined
  settled: boolean
  loadError: unknown
  retry: () => void
} {
  const { data, error, isPending, isLoadingError, refetch } = useQuery({
    queryKey: ['apps'],
    queryFn: () => (typeof api?.listApps === 'function' ? api.listApps() : []),
    enabled: fetch,
  })
  return {
    apps: Array.isArray(data) ? (data as InstalledApp[]) : undefined,
    settled: !fetch || !isPending,
    loadError: fetch && isLoadingError ? error : null,
    retry: () => { void refetch() },
  }
}

export function usePanelTabDescriptors(): PanelTabDescriptor[] {
  const { apps } = useInstalledApps()
  // Edition tabs do not depend on the app list: they are present while it loads
  // and when it fails. Their labels are read again after a language switch.
  const language = useLanguageGeneration()
  return useMemo(
    () => {
      void language
      return [...resolvePanelTabs(apps as unknown as PanelTabAppRecord[]), ...editionPanelTabDescriptors()]
    },
    [apps, language],
  )
}
