/**
 * AppHost and the app SDK it provides, loaded with the first installed app a
 * page or a kept page mounts instead of with the dashboard.
 *
 * While the chunk loads it shows the same fallback AppHost shows while an app's
 * own bundle loads (`AppLoadingFallback`, in the shape the manifest names), so
 * one placeholder covers both fetches and nothing jumps between them.
 */
import type { AppHostProps } from './AppHost'
import AppLoadingFallback from './AppLoadingFallback'
import { appDisplayName } from './appstore/appManifest'
import { lazyRetry } from './lazyRetry'
import { i18nT } from '../i18n/t'

const LoadedAppHost = lazyRetry(() => import('./AppHost'), {
  layout: 'page',
  title: () => i18nT('components.appHost.failed_to_load'),
  scope: 'app-host',
})

export default function LazyAppHost(props: AppHostProps) {
  // AppHost guards a null `app` itself (its "not installed" state), which has no
  // app to name: it waits with the plain page shape.
  const { app, entry, onFailure } = props as Omit<AppHostProps, 'app'> & { app: AppHostProps['app'] | null }
  const loading = onFailure ? null : app
    ? <AppLoadingFallback appName={appDisplayName(app)} appId={app.name} loading={entry ? undefined : app.manifest?.ui?.loading} />
    : <AppLoadingFallback appName="" appId="" />
  return <LoadedAppHost {...props} loading={loading} />
}
