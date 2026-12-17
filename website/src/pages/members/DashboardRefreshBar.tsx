import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { Btn } from '../../components/ui'
import { api } from '../../api/client'
import type { DashboardRefreshSource } from '../../api/client/agents'
import { apiErrorCode } from '../../api/apiError'
import { timeAgo } from '../../utils/timeAgo'

/** How often the bar re-reads when each source last landed, so its ages move. */
const POLL_MS = 60_000

function sourceLine(source: DashboardRefreshSource, t: (key: string, values?: Record<string, unknown>) => string): string {
  const name = source.label || source.type
  if (source.failed_at) return t('pages.membersPage.dashboardRefresh.failed', { source: name })
  const at = source.at ? Date.parse(source.at) : NaN
  if (!Number.isFinite(at)) return t('pages.membersPage.dashboardRefresh.never', { source: name })
  return t('pages.membersPage.dashboardRefresh.updated', { source: name, ago: timeAgo(at / 1000) })
}

/**
 * The Dashboard tab's Refresh button and the age of each refresh script's data.
 *
 * Drawn by the HOST, above the sandboxed page, and only for a page that declares
 * refresh scripts. A press runs those scripts once, now, with no model turn; the
 * gateway holds presses to one per 30 s per page and the button waits that long.
 */
export default function DashboardRefreshBar({ slug, member }: { slug: string; member: string }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const key = ['member-dashboard-refresh', slug, member]
  const state = useQuery({
    queryKey: key,
    queryFn: () => api.memberDashboardRefreshState(slug, member),
    refetchInterval: POLL_MS,
  })
  const [waitUntil, setWaitUntil] = useState(0)
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const wait = state.data?.wait_s ?? 0
    if (wait > 0) setWaitUntil(Date.now() + wait * 1000)
  }, [state.data?.wait_s])
  useEffect(() => {
    if (waitUntil <= now) return
    const id = window.setTimeout(() => setNow(Date.now()), Math.min(1000, waitUntil - now))
    return () => window.clearTimeout(id)
  }, [waitUntil, now])
  const press = useMutation({
    mutationFn: () => api.memberDashboardRefresh(slug, member),
    onSuccess: (data) => {
      setWaitUntil(Date.now() + (data.wait_s || 30) * 1000)
      setNow(Date.now())
      queryClient.setQueryData(key, data)
      // The scripts land their records a moment later; read the ages again then.
      window.setTimeout(() => { void queryClient.invalidateQueries({ queryKey: key }) }, 5000)
    },
    onError: (err) => {
      if (apiErrorCode(err) === 'refresh_too_soon') void queryClient.invalidateQueries({ queryKey: key })
    },
  })
  const sources = state.data?.sources ?? []
  if (sources.length === 0) return null
  const waitS = Math.max(0, Math.ceil((waitUntil - now) / 1000))
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-1.5 text-xs text-[var(--muted)] border-b border-[var(--border)]" data-testid="dashboard-refresh-bar">
      {sources.map((source) => (
        <span key={source.type} data-testid="dashboard-refresh-source">{sourceLine(source, t)}</span>
      ))}
      <span className="ml-auto" />
      {waitS > 0 && <span aria-live="polite">{t('pages.membersPage.dashboardRefresh.too_soon', { seconds: waitS })}</span>}
      <Btn type="button" disabled={waitS > 0 || press.isPending} onClick={() => press.mutate()} data-testid="dashboard-refresh-button">
        {t('pages.membersPage.dashboardRefresh.button')}
      </Btn>
    </div>
  )
}
