import type { TFunction } from 'i18next'
import { settingsTabLabelKey } from '../components/commandPalette/settingsTabLabel'
import { getBuiltinSurfaces, surfaceLabel } from '../surfaces/registry'
import { alreadyAt } from './guideActions'

/**
 * The name a person knows the page *route* opens by, for a button that opens
 * it: a Settings tab by its tab name (`/settings/memory` is "Memory"), else
 * the most specific rail page that holds it, query included
 * (`/capabilities?tab=mcp-servers` is "MCP Servers", not "Customize"). Null
 * when neither names it.
 */
export function guidePageLabel(route: string, t: TFunction): string | null {
  const url = new URL(route, 'http://guide.invalid')
  const tab = /^\/settings\/([a-z0-9-]+)/.exec(url.pathname)?.[1]
  if (tab) {
    const name = t(settingsTabLabelKey(tab), { defaultValue: '' })
    if (name) return name
  }
  const here = { pathname: url.pathname, search: url.search }
  const surface = [...getBuiltinSurfaces()]
    .filter(s => alreadyAt(s.route, here))
    .sort((a, b) => b.route.length - a.route.length)[0]
  return surface ? surfaceLabel(surface) : null
}
