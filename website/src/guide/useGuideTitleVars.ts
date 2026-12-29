/**
 * A guide action's title values, with an `app.show` action's app named as the
 * person knows it (its display name) rather than by its manifest name.
 *
 * `guideActions` resolves a guide with no React and no query cache, so it
 * names the app by the name the gateway checked; the offer card and the
 * guide's pill swap in the display name here, from the installed-app list
 * the dashboard already holds. It reads that cache and never fetches, so a
 * failed or missing list leaves the checked name, with no request of its own.
 */
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import { appDisplayName } from '../components/appstore/appManifest'
import type { ResolvedGuideAction } from './guideActions'

export function useGuideTitleVars(action: ResolvedGuideAction | null | undefined): Record<string, string> | undefined {
  const isApp = action?.id === 'app.show'
  const { data: apps } = useQuery({ queryKey: ['apps'], queryFn: () => api.listApps(), enabled: false })
  if (!action) return undefined
  if (!isApp) return action.titleVars
  const name = action.titleVars.app
  const row = Array.isArray(apps) ? apps.find(a => a.name === name) : undefined
  const shown = row ? appDisplayName(row) : ''
  return shown ? { ...action.titleVars, app: shown } : action.titleVars
}
