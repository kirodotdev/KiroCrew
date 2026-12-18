/**
 * Which documents follow the theme another document of this dashboard picks, as
 * it is picked. Each pick is written to `mc-theme` / `mc-color-theme`, and
 * `storage` delivers the write to every other document of the origin:
 *
 * - the look-preview frame (`utils/lookPreview.ts`), which mirrors its parent;
 * - the desktop agent's panel window, a second document the desktop app keeps
 *   beside the main window for as long as it runs, so a theme picked in the
 *   main window repaints the panel at once, and its permission guide window.
 *
 * An ordinary tab keeps the gateway as its source of truth.
 */
import { appPathname } from '../lib/basePath'
import { isDesktopAgentWindowPath } from '../lib/framedWindow'
import { isLookPreviewFrame } from '../utils/lookPreview'

/** Whether this document follows the theme the dashboard's other documents pick. */
export function followsStoredTheme(): boolean {
  if (isLookPreviewFrame()) return true
  if (typeof window === 'undefined') return false
  return isDesktopAgentWindowPath(appPathname())
}
