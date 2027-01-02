/**
 * WebPreviewPanel: the side panel's Preview tab (`WebPreviewPanelView`), loaded
 * the first time the tab shows instead of with the dashboard: most chats never
 * open it. The window events, history and URL helpers its hosts use load with
 * the dashboard, from the owners re-exported here.
 */
import { lazyRetry } from './lazyRetry'
import { i18nT } from '../i18n/t'
import { freshChunkImport } from '../lib/freshChunkImport'

export {
  EMBEDDABLE_LOOPBACK_HOSTS, httpEmbedRefusal, isDashboardOrigin, isPotentiallyTrustworthyHost, isolatePreviewHost, normalizeUrl,
  setSessionPreviewPending, setSessionPreviewUrl,
} from './webPreviewPanelUrl'
export { PREVIEW_EXPAND_EVENT, PREVIEW_SNIP_EVENT, pushNav, withCacheBuster, type NavState } from './webPreviewPanelNav'

// While the chunk loads the tab is empty. A failed load shows its notice in the
// tab's place, with Try Again, which fetches the chunk again (freshChunkImport).
// No hand-off: the chat's composer beside the panel can hold an unsent draft.
const WebPreviewPanel = lazyRetry<{ sessionKey?: string | null; active?: boolean }>(
  freshChunkImport(() => import('./WebPreviewPanelView')),
  {
    layout: 'page',
    title: () => i18nT('components.webPreviewPanel.panel_load_failed'),
    scope: 'web-preview-panel',
    askAgent: false,
  },
)

export default WebPreviewPanel
