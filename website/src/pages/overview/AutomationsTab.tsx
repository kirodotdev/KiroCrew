/**
 * The Automations tab of Customize (`/capabilities?tab=automations`, Feature
 * Preview `automations`, default off): everything that starts work on its own,
 * read-only, grouped by trigger.
 *
 * - Time: schedules (the stale-wake job among them, marked managed), Bot
 *   check-ins and HEARTBEAT.md tasks, both marked managed.
 * - Watches: AutoNudge loops, monitors and conductor patrols.
 * - Events: webhook sources, `register_hook` callbacks and resource subscriptions.
 *
 * Rows come from `GET /api/automations`. The page writes nothing: each row's Open
 * link goes to the page that already controls it (a schedule opens its job on the
 * Schedule page), and a row nothing controls yet has none. A missing store shows
 * as empty and one that cannot be read says so, without hiding the others. Watches
 * and Events start closed; a group opened or closed stays so in this browser.
 *
 * Kind and state values are the gateway's own words, shown as sent.
 */
import { useCallback, useId, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ChevronRight } from 'lucide-react'
import { api, type AutomationRow, type AutomationStore, type AutomationsResponse } from '../../api/client'
import { Badge, Card } from '../../components/ui'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '../../components/ui/table'
import ErrorNotice from '../../components/ErrorNotice'
import { fmtDateTimeNumeric, fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { useScrollEdges } from '../../hooks/useScrollEdges'

type GroupId = 'time' | 'watches' | 'events'

interface SectionDef {
  id: string
  /** The store the section's rows come from. */
  store: string
  title: () => string
  holds: (row: AutomationRow) => boolean
}

const watchKind = (row: AutomationRow) => row.kind.split(' ', 1)[0]

const GROUPS: readonly { id: GroupId; title: () => string; sections: readonly SectionDef[] }[] = [
  {
    id: 'time',
    title: () => i18nT('pages.automationsPage.group_time'),
    sections: [
      { id: 'schedules', store: 'cron', title: () => i18nT('pages.automationsPage.section_schedules'), holds: r => r.source === 'cron' && r.kind !== 'check-in' },
      { id: 'check_ins', store: 'cron', title: () => i18nT('pages.automationsPage.section_check_ins'), holds: r => r.source === 'cron' && r.kind === 'check-in' },
      { id: 'heartbeat', store: 'heartbeat', title: () => i18nT('pages.automationsPage.section_heartbeat'), holds: r => r.source === 'heartbeat' },
    ],
  },
  {
    id: 'watches',
    title: () => i18nT('pages.automationsPage.group_watches'),
    sections: [
      { id: 'loops', store: 'autonudge', title: () => i18nT('pages.automationsPage.section_loops'), holds: r => r.source === 'autonudge' && watchKind(r) === 'loop' },
      { id: 'monitors', store: 'autonudge', title: () => i18nT('pages.automationsPage.section_monitors'), holds: r => r.source === 'autonudge' && watchKind(r) === 'monitor' },
      { id: 'patrols', store: 'autonudge', title: () => i18nT('pages.automationsPage.section_patrols'), holds: r => r.source === 'autonudge' && watchKind(r) === 'patrol' },
    ],
  },
  {
    id: 'events',
    title: () => i18nT('pages.automationsPage.group_events'),
    sections: [
      { id: 'webhook_source', store: 'webhook_source', title: () => i18nT('pages.automationsPage.section_webhook_source'), holds: r => r.source === 'webhook_source' },
      { id: 'register_hook', store: 'register_hook', title: () => i18nT('pages.automationsPage.section_register_hook'), holds: r => r.source === 'register_hook' },
      { id: 'resource_subscription', store: 'resource_subscription', title: () => i18nT('pages.automationsPage.section_resource_subscription'), holds: r => r.source === 'resource_subscription' },
    ],
  },
]

/** Groups open until the person closes them; the rest start closed. */
const OPEN_BY_DEFAULT: Record<GroupId, boolean> = { time: true, watches: false, events: false }

const OPEN_GROUPS_KEY = 'kc-automations-open-groups'

/** How often the open tab reads the stores again. */
const REFRESH_MS = 30_000

/** The groups this browser opened or closed, as the Schedule page keeps its
 *  folders' collapse (`kc-cron-folders-collapsed`). */
function loadOpenGroups(): Partial<Record<GroupId, boolean>> {
  try {
    const raw = localStorage.getItem(OPEN_GROUPS_KEY)
    const parsed: unknown = raw ? JSON.parse(raw) : null
    if (parsed && typeof parsed === 'object') return parsed as Partial<Record<GroupId, boolean>>
  } catch { /* noop */ }
  return {}
}

function saveOpenGroups(open: Partial<Record<GroupId, boolean>>): void {
  try {
    localStorage.setItem(OPEN_GROUPS_KEY, JSON.stringify(open))
  } catch { /* noop */ }
}

function when(stamp: number | null): string {
  return stamp ? fmtDateTimeNumeric(stamp * 1000) : '—'
}

function TriggerSection({ section, store, rows }: { section: SectionDef; store: AutomationStore | undefined; rows: AutomationRow[] }) {
  const title = section.title()
  // The scrollbar is hidden at rest, so a phone-width table would just end at
  // State. Edge fades say columns are past the edge. `Table` owns the scroller
  // (its wrapping div), so the hook binds to the table's parent, and observes
  // the table itself, whose width moves with its rows.
  const [attachEdges, edges, , attachContent] = useScrollEdges<HTMLElement>()
  const tableRef = useCallback((node: HTMLTableElement | null) => {
    attachEdges(node?.parentElement ?? null)
    attachContent(node)
  }, [attachEdges, attachContent])
  return (
    <section aria-label={title} data-testid={`automations-${section.id}`} className="mt-4">
      <h3 className="flex items-center gap-2 text-[13px] font-medium text-text mb-2">
        {title}
        <Badge variant="muted">{fmtNumber(rows.length)}</Badge>
      </h3>
      {store?.state === 'unreadable' ? (
        <ErrorNotice
          variant="inline"
          message={i18nT('pages.automationsPage.store_unreadable', { error: store.error })}
          testId={`automations-${section.id}-unreadable`}
          askAgent
        />
      ) : rows.length === 0 ? (
        <p className="text-[13px] text-muted">{i18nT('pages.automationsPage.none')}</p>
      ) : (
        <div className="relative">
          <Table ref={tableRef}>
            <TableHeader>
              <TableRow>
                <TableHead>{i18nT('pages.automationsPage.col_name')}</TableHead>
                <TableHead>{i18nT('pages.automationsPage.col_kind')}</TableHead>
                <TableHead>{i18nT('pages.automationsPage.col_owner')}</TableHead>
                <TableHead>{i18nT('pages.automationsPage.col_target')}</TableHead>
                <TableHead>{i18nT('pages.automationsPage.col_next')}</TableHead>
                <TableHead>{i18nT('pages.automationsPage.col_last')}</TableHead>
                <TableHead>{i18nT('pages.automationsPage.col_state')}</TableHead>
                <TableHead>{i18nT('pages.automationsPage.col_open')}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map(row => (
                <TableRow key={`${row.source}:${row.id}`}>
                  <TableCell>
                    <span className="flex items-center gap-2">
                      <span className="block max-w-[240px] truncate" title={row.name || row.id}>{row.name || row.id}</span>
                      {row.managed && <Badge variant="muted">{i18nT('pages.automationsPage.managed')}</Badge>}
                    </span>
                  </TableCell>
                  <TableCell>{row.kind}</TableCell>
                  <TableCell><span className="block max-w-[200px] truncate" title={row.owner}>{row.owner}</span></TableCell>
                  <TableCell><span className="block max-w-[200px] truncate" title={row.target}>{row.target || '—'}</span></TableCell>
                  <TableCell>{when(row.next_fire)}</TableCell>
                  <TableCell>{when(row.last_fire)}</TableCell>
                  <TableCell>{row.state}</TableCell>
                  <TableCell>
                    {row.open?.startsWith('/') ? (
                      <Link to={row.open} className="text-accent hover:underline">
                        {i18nT('pages.automationsPage.open')}
                      </Link>
                    ) : null}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          {edges.left && (
            <div aria-hidden="true" data-testid={`automations-${section.id}-cue-left`} className="pointer-events-none absolute left-0 top-0 bottom-0 w-6 z-10 bg-gradient-to-r from-card to-transparent" />
          )}
          {edges.right && (
            <div aria-hidden="true" data-testid={`automations-${section.id}-cue-right`} className="pointer-events-none absolute right-0 top-0 bottom-0 w-6 z-10 bg-gradient-to-l from-card to-transparent" />
          )}
        </div>
      )}
    </section>
  )
}

function TriggerGroup({ group, data, open, onToggle }: {
  group: (typeof GROUPS)[number]
  data: AutomationsResponse
  open: boolean
  onToggle: () => void
}) {
  const bodyId = useId()
  const sections = group.sections.map(section => ({ section, rows: data.rows.filter(section.holds) }))
  const total = sections.reduce((sum, s) => sum + s.rows.length, 0)
  return (
    <Card className="p-3 mb-4" data-testid={`automations-group-${group.id}`}>
      <h2 className="text-[14px] font-medium text-text">
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          aria-controls={bodyId}
          data-testid={`automations-group-${group.id}-toggle`}
          className="flex w-full min-w-0 items-center gap-2 bg-transparent border-none cursor-pointer p-0 text-left text-text hover:text-accent transition-colors"
        >
          <ChevronRight size={14} aria-hidden className={`shrink-0 transition-transform ${open ? 'rotate-90' : ''}`} />
          <span className="shrink-0">{group.title()}</span>
          <Badge variant="muted">{fmtNumber(total)}</Badge>
          <span className="hidden sm:flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 pl-2 text-[12px] font-normal text-muted" data-testid={`automations-group-${group.id}-counts`}>
            {sections.filter(s => s.rows.length > 0).map(s => (
              <span key={s.section.id} className="whitespace-nowrap">
                {i18nT('pages.automationsPage.kind_count', { kind: s.section.title(), n: fmtNumber(s.rows.length) })}
              </span>
            ))}
          </span>
        </button>
      </h2>
      {open && (
        <div id={bodyId}>
          {sections.map(({ section, rows }) => (
            <TriggerSection key={section.id} section={section} store={data.stores.find(s => s.source === section.store)} rows={rows} />
          ))}
        </div>
      )}
    </Card>
  )
}

export default function AutomationsTab() {
  const { data, error } = useQuery({
    queryKey: ['automations'],
    queryFn: () => api.automations(),
    // Each row is controlled on another page, and the scheduler changes stores
    // on its own (a one-shot job removes itself after it runs). Read again on
    // every visit and every half minute while the tab is open; the app default
    // never goes stale.
    refetchOnMount: 'always',
    refetchInterval: REFRESH_MS,
  })
  const [chosen, setChosen] = useState(loadOpenGroups)
  const isOpen = (id: GroupId) => chosen[id] ?? OPEN_BY_DEFAULT[id]
  const toggle = (id: GroupId) => setChosen(prev => {
    const next = { ...prev, [id]: !(prev[id] ?? OPEN_BY_DEFAULT[id]) }
    saveOpenGroups(next)
    return next
  })
  if (error) return <ErrorNotice message={i18nT('pages.automationsPage.load_failed')} testId="automations-error" askAgent />
  if (!data) return null
  return (
    <div data-testid="automations-tab">
      <p className="mb-3 text-[13px] text-muted" data-testid="automations-total">
        {i18nT('pages.automationsPage.total', { n: fmtNumber(data.total) })}
      </p>
      {GROUPS.map(group => (
        <TriggerGroup key={group.id} group={group} data={data} open={isOpen(group.id)} onToggle={() => toggle(group.id)} />
      ))}
    </div>
  )
}
