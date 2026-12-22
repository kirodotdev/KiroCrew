/**
 * The Automations tab of Customize (`/capabilities?tab=automations`, Feature
 * Preview `automations`, default off): everything that starts work on its own,
 * read-only, laid out as the Memory page lays out its categories.
 *
 * One underline tab per trigger, each with its count: Time (schedules, the
 * stale-wake job among them; Bot check-ins; HEARTBEAT.md tasks), Watches
 * (AutoNudge loops, monitors, conductor patrols) and Events (webhook sources,
 * `register_hook` callbacks, resource subscriptions). In a tab each kind is a
 * short list; a row shows its name, a state chip and one meta line (kind, owner,
 * next and last run as relative time), and opens in place to its details and
 * its Open link. No table, so no width scrolls sideways.
 *
 * Rows come from `GET /api/automations`, read on every visit and every 30 s
 * while open. The tab writes nothing: Open goes to the page that already
 * controls the row. A missing store lists as empty; an unreadable one says so in
 * its section, and its tab's count and the total are marked incomplete. The
 * open sub-tab is kept in this browser.
 */
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, ChevronRight } from 'lucide-react'
import { api, type AutomationRow, type AutomationStore, type AutomationsResponse } from '../../api/client'
import { Badge } from '../../components/ui'
import { Tabs, TabsContent, TabsCount, TabsList, TabsTrigger } from '../../components/ui/tabs'
import ErrorNotice from '../../components/ErrorNotice'
import { fmtDateTimeNumeric, fmtNumber, fmtRelative } from '../../i18n/format'
import { i18nT } from '../../i18n/t'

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

const TAB_KEY = 'kc-automations-tab'

/** How often the open tab reads the stores again. */
const REFRESH_MS = 30_000

/** The sub-tab this browser left open, Time when none or an unknown one. */
function loadTab(): GroupId {
  try {
    const saved = localStorage.getItem(TAB_KEY)
    if (GROUPS.some(g => g.id === saved)) return saved as GroupId
  } catch { /* noop */ }
  return 'time'
}

function saveTab(tab: GroupId): void {
  try {
    localStorage.setItem(TAB_KEY, tab)
  } catch { /* noop */ }
}

/** The chip's tone: on is calm, a pause or a hold asks for a look, the rest are quiet. */
function stateVariant(state: string): 'ok' | 'warn' | 'muted' {
  if (state === 'on' || state === 'waiting') return 'ok'
  if (state.startsWith('paused') || state.startsWith('held') || state.startsWith('not running') || state.startsWith('off')) return 'warn'
  return 'muted'
}

/** A store a section reads, when it could not be read. */
const unreadable = (data: AutomationsResponse, store: string) =>
  data.stores.find(s => s.source === store && s.state === 'unreadable')

function TriggerItem({ row }: { row: AutomationRow }) {
  const [open, setOpen] = useState(false)
  const detailId = `automation-detail-${row.source}-${row.id}`
  const meta = [
    row.kind,
    row.owner,
    row.next_fire ? i18nT('pages.automationsPage.next_when', { when: fmtRelative(row.next_fire * 1000) }) : '',
    row.last_fire ? i18nT('pages.automationsPage.last_when', { when: fmtRelative(row.last_fire * 1000) }) : '',
  ].filter(Boolean)
  const fields: [string, string][] = [
    [i18nT('pages.automationsPage.col_kind'), row.kind],
    [i18nT('pages.automationsPage.col_owner'), row.owner],
    [i18nT('pages.automationsPage.col_target'), row.target || '—'],
    [i18nT('pages.automationsPage.col_next'), row.next_fire ? fmtDateTimeNumeric(row.next_fire * 1000) : '—'],
    [i18nT('pages.automationsPage.col_last'), row.last_fire ? fmtDateTimeNumeric(row.last_fire * 1000) : '—'],
    [i18nT('pages.automationsPage.col_state'), row.state],
  ]
  return (
    <li data-testid={`automation-row-${row.source}-${row.id}`}>
      <button
        type="button"
        onClick={() => setOpen(v => !v)}
        aria-expanded={open}
        aria-controls={detailId}
        className="flex w-full min-w-0 items-start gap-2 bg-transparent border-none cursor-pointer px-0 py-3 text-left text-text focus-ring"
      >
        <ChevronRight size={14} aria-hidden className={`mt-1 shrink-0 text-muted transition-transform ${open ? 'rotate-90' : ''}`} />
        <span className="min-w-0 flex-1 space-y-1">
          <span className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="min-w-0 break-words text-[14px] [overflow-wrap:anywhere]">{row.name || row.id}</span>
            {row.managed && <Badge variant="muted">{i18nT('pages.automationsPage.managed')}</Badge>}
          </span>
          <span className="block text-[12px] text-muted [overflow-wrap:anywhere]">
            {meta.flatMap((item, i) => (i ? [' · ', item] : [item]))}
          </span>
        </span>
        <Badge variant={stateVariant(row.state)} className="shrink-0">{row.state}</Badge>
      </button>
      {open && (
        <div id={detailId} className="mb-3 ml-6 space-y-3 rounded-lg border border-border p-3" data-testid={`automation-detail-${row.source}-${row.id}`}>
          <dl className="grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-4 gap-y-1.5 text-[13px]">
            {fields.map(([label, value]) => (
              <div key={label} className="contents">
                <dt className="text-muted">{label}</dt>
                <dd className="min-w-0 break-words text-text [overflow-wrap:anywhere]">{value}</dd>
              </div>
            ))}
          </dl>
          {row.open?.startsWith('/') && (
            <Link to={row.open} className="inline-flex min-h-11 items-center text-[13px] font-medium text-accent hover:underline sm:min-h-0">
              {i18nT('pages.automationsPage.open')}
            </Link>
          )}
        </div>
      )}
    </li>
  )
}

function TriggerSection({ section, store, rows }: { section: SectionDef; store: AutomationStore | undefined; rows: AutomationRow[] }) {
  const title = section.title()
  return (
    <section aria-label={title} data-testid={`automations-${section.id}`} className="mt-5 first:mt-0">
      <h3 className="flex items-center gap-2 text-[13px] font-medium text-text">
        {title}
        <Badge variant="muted">{fmtNumber(rows.length)}</Badge>
      </h3>
      {store?.state === 'unreadable' ? (
        <ErrorNotice
          className="mt-2"
          variant="inline"
          message={i18nT('pages.automationsPage.store_unreadable', { error: store.error })}
          testId={`automations-${section.id}-unreadable`}
          askAgent
        />
      ) : rows.length === 0 ? (
        <p className="mt-1 text-[13px] text-muted">{i18nT('pages.automationsPage.none')}</p>
      ) : (
        <ul className="divide-y divide-border">
          {rows.map(row => <TriggerItem key={`${row.source}:${row.id}`} row={row} />)}
        </ul>
      )}
    </section>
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
  const [tab, setTab] = useState<GroupId>(loadTab)
  if (error) return <ErrorNotice message={i18nT('pages.automationsPage.load_failed')} testId="automations-error" askAgent />
  if (!data) return null
  const partial = data.stores.some(s => s.state === 'unreadable')
  return (
    <div data-testid="automations-tab" className="min-w-0">
      <p className="mb-3 flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px] text-muted" data-testid="automations-total">
        <span>{i18nT('pages.automationsPage.total', { n: fmtNumber(data.total) })}</span>
        {partial && (
          <span className="inline-flex items-center gap-1 text-warn-text" data-testid="automations-partial">
            <AlertTriangle size={13} aria-hidden />
            {i18nT('pages.automationsPage.partial')}
          </span>
        )}
      </p>
      <Tabs variant="underline" layoutId="automations-tabs" value={tab} onValueChange={value => { setTab(value as GroupId); saveTab(value as GroupId) }}>
        <TabsList aria-label={i18nT('pages.capabilitiesPage.automations_label')} className="mb-4">
          {GROUPS.map(group => {
            const rows = group.sections.flatMap(section => data.rows.filter(section.holds))
            const incomplete = group.sections.some(section => unreadable(data, section.store))
            return (
              <TabsTrigger key={group.id} value={group.id} data-testid={`automations-tab-${group.id}`}>
                {group.title()}
                <TabsCount value={rows.length} />
                {incomplete && (
                  <span className="ml-1 inline-flex text-warn-text" title={i18nT('pages.automationsPage.incomplete')} data-testid={`automations-tab-${group.id}-incomplete`}>
                    <AlertTriangle size={12} aria-label={i18nT('pages.automationsPage.incomplete')} />
                  </span>
                )}
              </TabsTrigger>
            )
          })}
        </TabsList>
        {GROUPS.map(group => (
          <TabsContent key={group.id} value={group.id} data-testid={`automations-group-${group.id}`}>
            {group.sections.map(section => (
              <TriggerSection key={section.id} section={section} store={data.stores.find(s => s.source === section.store)} rows={data.rows.filter(section.holds)} />
            ))}
          </TabsContent>
        ))}
      </Tabs>
    </div>
  )
}
