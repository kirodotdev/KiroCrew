/**
 * Core pages that open in an app pop-out window, as a built-in app's page does.
 *
 * The app pop-out (`AppPopoutFrame`, the rail row's pop-out action) serves app
 * routes, which `BUILTIN_COMPONENT_REGISTRY` lists, the core pages listed here,
 * whose Apps-group rows offer the same pop-out action, and the legacy route an
 * adopted former built-in keeps, which only the installed-apps list names
 * (`popoutPageCheck`).
 */
import { lazy, Suspense, useMemo, type ComponentType, type LazyExoticComponent } from 'react'
import { hasBuiltinComponent } from '../apps/builtinRegistry'
import { adoptedLegacyNav, type AppNavRecord } from '../appNav'
import { ContentSkeleton } from '../components/ui'
import ErrorBoundary from '../components/ErrorBoundary'
import { useLoadedInstalledApps } from '../hooks/panelTabRegistry'

/** A core page a pop-out window can render, and the catalog key of its window title. */
export interface CorePopoutPageEntry {
  readonly page: LazyExoticComponent<ComponentType>
  readonly labelKey: string
}

/** Route -> the page a pop-out window renders for it. */
export const CORE_POPOUT_PAGES: Readonly<Record<string, CorePopoutPageEntry>> = {
  '/projects': { page: lazy(() => import('./ProjectsPage')), labelKey: 'nav.task_runner' },
  '/channels': { page: lazy(() => import('./ChannelPage')), labelKey: 'nav.channels' },
}

/** The entry for *route*, or `undefined` when it names no core pop-out page. */
export function corePopoutPage(route: string): CorePopoutPageEntry | undefined {
  return Object.hasOwn(CORE_POPOUT_PAGES, route) ? CORE_POPOUT_PAGES[route] : undefined
}

/** Whether *route* opens in an app pop-out window: a built-in app's page or a core page above. */
export function hasPopoutPage(route: string): boolean {
  return hasBuiltinComponent(route) || corePopoutPage(route) !== undefined
}

/**
 * `hasPopoutPage`, also true for the legacy route *apps* names for an adopted
 * former built-in. The match is `adoptedLegacyNav`, the one `BuiltinAppRoute`
 * renders that app's own bundle by, so the route keeps its pop-out once this
 * dashboard compiles no page for it and its registry row is gone. The route
 * comes from the gateway's adoption row, never from a table here.
 *
 * With no such route in *apps* (none adopted, or no list yet) this returns
 * `hasPopoutPage` itself, so a caller that memoises it on the list keeps one
 * function while the list loads.
 */
export function popoutPageCheck(apps: readonly AppNavRecord[] | undefined): (route: string) => boolean {
  const adopted = new Set<string>()
  for (const app of apps ?? []) {
    const nav = adoptedLegacyNav(app)
    if (nav) adopted.add(nav.route)
  }
  if (adopted.size === 0) return hasPopoutPage
  return route => hasPopoutPage(route) || adopted.has(route)
}

/**
 * `popoutPageCheck` over the `['apps']` list the shell's own read has cached.
 * It never asks for the list: where nothing is cached yet it is `hasPopoutPage`.
 */
export function usePopoutPageCheck(): (route: string) => boolean {
  const apps = useLoadedInstalledApps()
  return useMemo(() => popoutPageCheck(apps), [apps])
}

/** Renders *entry*'s page in a pop-out window, behind the boundary `BuiltinAppRoute` gives an app page. */
export function CorePopoutPage({ entry }: { entry: CorePopoutPageEntry }) {
  const Page = entry.page
  return (
    <ErrorBoundary>
      <Suspense fallback={<ContentSkeleton />}>
        <Page />
      </Suspense>
    </ErrorBoundary>
  )
}
