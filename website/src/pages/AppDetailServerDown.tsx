import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import ErrorNotice from '../components/ErrorNotice'
import { i18nT } from '../i18n/t'
import { serverDownNotice, startingRereadMs } from '../utils/backendStatus'

/** The details page's notice of an enabled app whose own server starts or does not run. The
 *  state is on the app list, and nothing says when a server ends, so it is read again: on
 *  each mount, and until a start is over. */
export default function AppDetailServerDown({ name, label }: { name: string; label: string }) {
  // A failed read is shown once, by AppDetailStartup: the page mounts it below this
  // for every installed app, on this same query, with its ErrorNotice and hand-off.
  const { data: apps } = useQuery({ queryKey: ['apps'], queryFn: () => api.listApps(), refetchOnMount: 'always', refetchInterval: query => startingRereadMs(query.state.data) })
  // Enabled and running come from one row: the page's own copy of the app can be older.
  const row = Array.isArray(apps) ? apps.find(app => app.name === name) : undefined
  const status = row?.enabled ? row.backend_status : null
  if (status?.starting) return <p role="status" className="mb-4 text-sm text-muted">{i18nT('apps.backend.server_starting')}</p>
  const notice = serverDownNotice(label, status)
  if (!notice) return null
  // Enabling an app that manages itself starts no server, so it gets the state alone, without the way to retry.
  const own = row?.resources === 'app'
  // No hand-off: the page can hold unsaved ticks of the Bot permissions (AppDetailBotGrants).
  return <ErrorNotice title={own ? undefined : notice.title} message={own ? notice.title : notice.message} className="mb-4" />
}
