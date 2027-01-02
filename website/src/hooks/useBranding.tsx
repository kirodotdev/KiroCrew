import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import { refetchWhileFailed } from '../api/queryClient'
import { safeGetItem, safeRemoveItem, safeSetItem } from '../utils/safeStorage'

/**
 * `directLocal` and `desktopLauncher` are the two halves of the gate on the
 * OS-desktop file actions (see `useCanReveal` in FilePathMenu): the browser is on
 * the gateway host, and that host can open a file manager right now (the gateway
 * decides that from its own launcher and desktop session). Both default to
 * false, so a gateway that could not be read offers neither action.
 *
 * `instanceLabel` is `dashboard.instance_label`, empty when unset. Until the
 * branding read answers it is the label this origin last served (the tab title's
 * pre-load cache), which may be another gateway's when a forwarded address is
 * reused. `localName` is the same label, but only as this gateway answered it:
 * empty until then. Whatever names the local dashboard as a destination (the
 * switcher, the sidebar's Local group, the label relayed to a pane) reads it.
 */
interface Branding {
  botName: string
  instanceLabel: string
  localName: string
  /** While re-reads fail and the last answer carried a label, when that answer came (epoch ms); 0
   *  otherwise. `BrandingRefreshNotice`. Two cases read "Local" and stay silent: a first label set
   *  while re-reads fail, and a first read that has no answer yet. */
  nameStaleSince: number
  avatar: string
  directLocal: boolean
  desktopLauncher: boolean
  /** `dashboard.remote_editor.editor` and `.host` for the "Open in <editor>"
   *  row in the Markdown panel's ⋯ menu (`MarkdownPanelHeader.tsx`); "" = not set. */
  remoteEditor: string
  remoteEditorHost: string
}

const defaults: Branding = {
  botName: 'Kiro Crew',
  instanceLabel: '',
  localName: '',
  nameStaleSince: 0,
  avatar: '/logo.png',
  directLocal: false,
  desktopLauncher: false,
  remoteEditor: '',
  remoteEditorHost: '',
}
const BrandingContext = createContext<Branding>(defaults)

/** The last instance label this origin served, read by index.html to title the
 *  tab before React mounts and used here until the branding fetch lands. */
const INSTANCE_LABEL_KEY = 'mc-instance-label'

function cachedInstanceLabel(): string {
  return safeGetItem(INSTANCE_LABEL_KEY) ?? ''
}

export function BrandingProvider({ children }: { children: ReactNode }) {
  // Runs on the app-wide QueryClient (both production mounts sit inside it).
  // With staleTime: Infinity nothing refetches later by itself, so a gateway that
  // was down at load would strand directLocal false until a page reload. The
  // interval does all the retrying: 1s, 2s and 4s after the first failures of a
  // read with no answer yet, then every 30s. Once data lands it stops, except
  // while a later re-read has failed (`refetchWhileFailed`): an `instance_label`
  // frame re-reads the label (`refreshBranding`), and an HTTP blip on that read
  // would otherwise keep the old one.
  // Not React Query's own `retry`: in a hidden tab it pauses until the tab is
  // shown, every later read joins the paused one, and the title of a hidden tab
  // is what tells it from another gateway's. `networkMode` for the same reason: a
  // read begun while the browser says it is offline would pause until then too.
  // No `refetchAfterOutage`: with a proxy that refuses this read alone, each health
  // probe that gets through would re-read it at once, and the refusal would start the
  // outage, and its banner, again. A failed re-read waits for the interval instead.
  const { data, isRefetchError, dataUpdatedAt } = useQuery({
    queryKey: ['branding'],
    queryFn: () => api.branding(),
    retry: false,
    networkMode: 'always',
    staleTime: Infinity,
    refetchInterval: q => {
      if (q.state.data) return refetchWhileFailed(q)
      const failures = q.state.errorUpdateCount
      return failures >= 1 && failures <= 3 ? 1_000 * 2 ** (failures - 1) : 30_000
    },
    refetchIntervalInBackground: true,
  })
  const [cachedLabel] = useState(cachedInstanceLabel)
  const instanceLabel = data?.instance_label ?? ''
  useEffect(() => {
    if (!data) return
    if (instanceLabel) safeSetItem(INSTANCE_LABEL_KEY, instanceLabel)
    else safeRemoveItem(INSTANCE_LABEL_KEY)
  }, [data, instanceLabel])
  const b: Branding = data
    ? {
        botName: data.bot_name || defaults.botName,
        instanceLabel,
        localName: instanceLabel,
        nameStaleSince: isRefetchError && instanceLabel ? dataUpdatedAt : 0,
        avatar: data.avatar || defaults.avatar,
        directLocal: !!data.direct_local,
        desktopLauncher: !!data.desktop_launcher,
        remoteEditor: data.remote_editor?.editor ?? '',
        remoteEditorHost: data.remote_editor?.host ?? '',
      }
    : { ...defaults, instanceLabel: cachedLabel }
  return <BrandingContext.Provider value={b}>{children}</BrandingContext.Provider>
}

export const useBranding = () => useContext(BrandingContext)
