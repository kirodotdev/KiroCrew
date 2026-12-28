/**
 * The whole document of a desktop window the Electron shell hosts for an app.
 *
 * `main.tsx` renders this instead of the dashboard when the document path is
 * `/popout/desktop/<app>/<window>` (see `desktopWindowTarget.ts`). It mounts the
 * one ESM `entry` the app's manifest declares for that window through `AppHost`,
 * on a transparent page, with no dashboard chrome around it. Without the shell's
 * bridge, or for a window the app does not declare, or for an app that is not
 * enabled, it renders nothing and asks the shell to close the window. An app
 * list that fails to load, or a bundle that fails or throws, closes it too: the
 * shell reveals a window only once the app calls `ready()`, so a failure is
 * never painted over the desktop, and the shell's next reconcile reopens an
 * `openOnEnable` window it finds closed.
 *
 * A mounted window runs the dashboard's live socket (`useWebSocket`), as an app
 * pop-out window does through the shell it mounts. The SDK's `ChatPanel` sends
 * only while that socket is connected, and its streamed replies arrive on it. A `panel`
 * also draws the dashboard's own dialog, for a question the SDK asks the person there.
 * The other kinds do not: an overlay passes clicks outside its hit regions through, and a
 * background window is never shown, so a question there is answered no.
 *
 * The router is a `MemoryRouter`. The shell answers a page message only while
 * the document URL is still this window's own path, so an app's SDK
 * `navigate()` must never move that URL: it moves the in-memory location, and
 * the page keeps rendering the one declared module. A dashboard page it names is
 * opened in the dashboard's own window (`DashboardLinks`).
 */
import { StrictMode, useCallback, useEffect } from 'react'
import { MemoryRouter, useLocation, useNavigate, useNavigationType } from 'react-router-dom'
import { Provider } from 'react-redux'
import { QueryClientProvider, useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import { queryClient } from '../api/queryClient'
import AppConfirmHost from '../components/AppConfirmHost'
import AppHost from '../components/AppHost'
import { usePreventFileDropNavigation } from '../hooks/usePreventFileDropNavigation'
import { useWebSocket } from '../hooks/useWebSocket'
import { BrandingProvider } from '../hooks/useBranding'
import { ThemeProvider } from '../hooks/useTheme'
import { LanguageProvider } from '../i18n/LanguageProvider'
import { appPathname, routerBasename } from '../lib/basePath'
import { ProviderProvider } from '../providers'
import { store } from '../store'
import { claimChatLaunch } from '../utils/navIntent'
import {
  declaredDesktopWindow,
  desktopWindowBridge,
  type DesktopWindowBridge,
  type DesktopWindowTarget,
} from './desktopWindowTarget'

/** A hosted window draws only what the app paints; the rest of it is the desktop. */
function useTransparentDocument(): void {
  useEffect(() => {
    for (const el of [document.documentElement, document.body, document.getElementById('root')]) {
      if (el) el.style.background = 'transparent'
    }
  }, [])
}

/** The live socket alone, with none of the dashboard chrome that mounts it there. */
function DesktopWindowSocket(): null {
  useWebSocket()
  return null
}

/** This window's own path and the chat panel's own views: not dashboard pages. */
const OWN_VIEW_RE = /^\/(popout|embed)\//

/** The dashboard address a plain left click on a link of this origin names, else null. */
function clickedRoute(event: MouseEvent): string | null {
  if (event.defaultPrevented || event.button !== 0) return null
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return null
  const link = event.target instanceof Element ? event.target.closest('a[href]') : null
  if (!link || link.hasAttribute('download')) return null
  let url: URL
  try {
    url = new URL(link.getAttribute('href') ?? '', document.baseURI)
  } catch {
    return null
  }
  // A blob: address has its maker's origin, so the protocol is compared too.
  if (url.origin !== window.location.origin || url.protocol !== window.location.protocol) return null
  const path = appPathname(url.pathname)
  return OWN_VIEW_RE.test(path) ? null : path + url.search + url.hash
}

/**
 * Hands a followed link to the shell, which opens it in the dashboard's window. An
 * older shell has no call to hand it to, and the link then does nothing here.
 *
 * A link the router follows is a push; stepping back keeps this window's own location
 * where it was. A plain link would load a document, which the shell refuses in this
 * window. The listener is on `window`, so an app's own click handler goes first.
 */
function DashboardLinks({ bridge }: { bridge: DesktopWindowBridge }): null {
  const location = useLocation()
  const pushed = useNavigationType() === 'PUSH'
  const navigate = useNavigate()
  useEffect(() => {
    if (!pushed || !bridge.openRoute || OWN_VIEW_RE.test(location.pathname)) return
    // A chat launch rides this window's own memory, so the dashboard would open without
    // the message or the new chat it asks for. One that only names a chat is whole.
    const launch = location.pathname === '/chat' ? claimChatLaunch() : undefined
    if (!launch || (launch.slotKey && !launch.message)) {
      bridge.openRoute(location.pathname + location.search + location.hash)
    }
    navigate(-1)
  }, [location, pushed, bridge, navigate])
  useEffect(() => {
    if (!bridge.openRoute) return
    const onClick = (event: MouseEvent) => {
      const route = clickedRoute(event)
      if (route === null) return
      event.preventDefault()
      bridge.openRoute?.(route)
    }
    window.addEventListener('click', onClick)
    return () => window.removeEventListener('click', onClick)
  }, [bridge])
  return null
}

export function DesktopWindowPage({ target, bridge }: { target: DesktopWindowTarget; bridge: DesktopWindowBridge }) {
  useTransparentDocument()
  usePreventFileDropNavigation()
  const { data: apps, isError, error, refetch } = useQuery({
    queryKey: ['apps'],
    queryFn: () => api.listApps(),
    staleTime: Infinity,
  })
  // No dashboard shell reads the list again here when an app is turned off or approved.
  useEffect(() => {
    const reread = () => void refetch()
    window.addEventListener('mc:apps-changed', reread)
    return () => window.removeEventListener('mc:apps-changed', reread)
  }, [refetch])
  const app = apps?.find(a => a.name === target.app)
  const declared = app ? declaredDesktopWindow(app.manifest, target.window) : null
  const usable = !!app && !!declared && app.enabled !== false
  useEffect(() => {
    // A failed read closes the window only while there is no list to go by.
    if (isError && !apps) {
      // eslint-disable-next-line no-console -- the window is never revealed, so the log is the only trace
      console.error(`[DesktopWindow] ${target.app}/${target.window}: could not read the app list:`, error)
    }
    if ((isError && !apps) || (apps && !usable)) bridge.close()
  }, [isError, error, apps, usable, bridge, target.app, target.window])
  const onFailure = useCallback(() => bridge.close(), [bridge])
  if (!usable || !app || !declared) return null
  return (
    <>
      <DesktopWindowSocket />
      <DashboardLinks bridge={bridge} />
      {declared.kind === 'panel' && <AppConfirmHost />}
      <AppHost app={app} entry={declared.entry} onFailure={onFailure} />
    </>
  )
}

export default function DesktopWindowRoot({ target }: { target: DesktopWindowTarget }) {
  const bridge = desktopWindowBridge(target)
  if (!bridge) return null
  return (
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <Provider store={store}>
          <LanguageProvider>
            <ThemeProvider>
              <MemoryRouter basename={routerBasename()} initialEntries={[window.location.pathname]}>
                <BrandingProvider>
                  <ProviderProvider>
                    <DesktopWindowPage target={target} bridge={bridge} />
                  </ProviderProvider>
                </BrandingProvider>
              </MemoryRouter>
            </ThemeProvider>
          </LanguageProvider>
        </Provider>
      </QueryClientProvider>
    </StrictMode>
  )
}
