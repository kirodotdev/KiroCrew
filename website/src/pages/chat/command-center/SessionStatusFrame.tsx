import { useMemo, useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { api } from '../../../api/client'
import { useTheme } from '../../../hooks/useTheme'
import { useSandboxDoc } from '../../../hooks/useSandboxDoc'
import { useFrameSrc } from '../../../hooks/useFrameSrc'
import { readThemeVars } from '../../../lib/widgetSrcdoc'
import { fmtDateTime } from '../../../i18n/format'
import { Btn } from '../../../components/ui'
import ErrorNotice from '../../../components/ErrorNotice'
import { dashboardDocument } from './dashboardDocument'
import { localizeCrewMainData } from './crewMainPhrases'
import type { DynamicDashboardCard } from '../../../types/dynamicDashboard'
import { useAppSelector } from '../../../store'
import { canCarryCard } from './model'
import { slotRowByKey } from '../../../store/slotIndex'

const STATUS_KEYS: Record<Exclude<DynamicDashboardCard['status'], 'published'>, string> = {
  disabled: 'commandCenter.card_disabled', waiting: 'commandCenter.card_waiting',
  queued: 'commandCenter.card_queued', generating: 'commandCenter.card_generating',
  budget: 'commandCenter.card_budget', failed: 'commandCenter.card_failed',
  unavailable: 'commandCenter.card_unavailable',
}

/** A presentation surface, deliberately NOT an agent-control bridge: no grant at
 * all, so the gateway's card can lay itself out but cannot run script, read the
 * host, or submit or approve on its behalf. */
export const TASK_DASHBOARD_SANDBOX = ''

/** The host owns freshness and controls. The isolated document owns presentation. */
export default function SessionStatusFrame({ slot, title, active }: { slot: string; title: string; active: boolean }) {
  const { t, i18n } = useTranslation()
  const { theme, colorTheme, themeVersion } = useTheme()
  const owner = useAppSelector(s => slotRowByKey(s.dashboard.slots, slot))
  // Mirrors the backend's _derived_allowed on the privacy half (privacy and remoteness),
  // and drops only the CREATOR-link cost term: a spawned conductor (`created_by` set) still
  // owns a DERIVED board, which the read route serves before the cost gate, so we must fetch
  // here or that board never reaches its own panel. When there is no derived card the route
  // answers 'unavailable', which renders as the unavailable status below. The session-tree
  // `parent` edge stays excluded: an ADOPTED worker is a member of someone else's team and
  // never carries its own board, so it must not fetch at all.
  //
  // The predicate itself lives in the shared model, because a surface that LISTS cards has
  // to decide who has one and must decide it the same way this frame does.
  const eligible = canCarryCard(owner)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const vars = useMemo(() => readThemeVars(), [theme, colorTheme, themeVersion])
  const query = useQuery({ queryKey: ['dashboard-card', slot, owner?.linked_session_key ?? '', owner?.memory_mode ?? 'persistent'], queryFn: ({ signal }) => api.dashboardCard(slot, signal),
    enabled: active && eligible, staleTime: Infinity, gcTime: 60_000, retry: false, refetchOnWindowFocus: false })
  const card = eligible ? query.data?.card : null
  // The crew main card's numbers arrive as English plus phrases; the phrases are rendered
  // here, in the active language, so the memo re-runs on a language switch.
  const language = i18n.resolvedLanguage
  const html = useMemo(() => active && card ? dashboardDocument(card.html, vars, theme, localizeCrewMainData(card.data)) : null,
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [active, card, vars, theme, language])
  const document = useSandboxDoc(html)
  // Later documents replace the first in place (hooks/useFrameSrc.ts).
  const frameRef = useRef<HTMLIFrameElement>(null)
  const frameSrc = useFrameSrc(frameRef, document.url)
  const status = eligible ? query.data?.status ?? 'waiting' : 'unavailable'
  return <section data-testid="session-status-frame" className="space-y-2 min-w-0">
    {eligible && query.data?.published_at != null && <p className="text-[11px] text-muted">{t('commandCenter.card_content_published', { time: fmtDateTime(query.data.published_at * 1000) })}</p>}
    {status !== 'published' && status !== 'failed' && <p role="status" className="text-[12px] text-muted">{t(STATUS_KEYS[status])}</p>}
    {query.data?.stale && card && <p className="text-[12px] text-muted">{t('commandCenter.card_stale')}</p>}
    {/* No hand-off: native decision cards above may hold unsent answers. */}
    <ErrorNotice message={query.isError || document.failed ? t('commandCenter.dashboard_error') : status === 'failed' ? t('commandCenter.card_failed') : undefined} />
    {(query.isError || document.failed) && <Btn onClick={() => { void query.refetch(); document.retry() }} disabled={query.isFetching || document.pending}>{t('commandCenter.refresh')}</Btn>}
    {active && document.url && <iframe ref={frameRef} title={title} src={frameSrc} sandbox={TASK_DASHBOARD_SANDBOX} referrerPolicy="no-referrer"
      className="w-full min-h-64 border border-border rounded-lg bg-bg" />}
  </section>
}
