import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import ErrorNotice from '../components/ErrorNotice'
import { serverDownNotice } from '../utils/backendStatus'

/** The details page's notice of an enabled app whose own server does not run. The
 *  state is on the app list, and nothing says when a server ends, so it is read again. */
export default function AppDetailServerDown({ name, label }: { name: string; label: string }) {
  // A failed read is shown once, by AppDetailStartup: the page mounts it below this
  // for every installed app, on this same query, with its ErrorNotice and hand-off.
  const { data: apps } = useQuery({ queryKey: ['apps'], queryFn: () => api.listApps(), refetchOnMount: 'always' })
  // Enabled and running come from one row: the page's own copy of the app can be older.
  const row = Array.isArray(apps) ? apps.find(app => app.name === name) : undefined
  const notice = serverDownNotice(label, row?.enabled ? row.backend_status : null)
  if (!notice) return null
  // Enabling an app that manages itself starts no server, so it gets the state alone, without the way to retry.
  const own = row?.resources === 'app'
  // No hand-off: the page can hold unsaved ticks of the Bot permissions (AppDetailBotGrants).
  return <ErrorNotice title={own ? undefined : notice.title} message={own ? notice.title : notice.message} className="mb-4" />
}
