/**
 * Sessions — the Processes plane of the System page.
 *
 * Shaped after Task Manager's Processes tab: a resource is a COLUMN, never a
 * mode. Sorting picks the focus; a Columns menu toggles what shows.
 *
 * `Group by` folds rows on an ATTRIBUTE (agent, channel). Sorting, expansion,
 * grouping, and aggregation come from `@tanstack/react-table`.
 */
import { type MutableRefObject, type ReactNode, useCallback, useEffect, useMemo, useState } from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import {
  createColumnHelper,
  flexRender,
  getCoreRowModel,
  getExpandedRowModel,
  getFilteredRowModel,
  getGroupedRowModel,
  getSortedRowModel,
  useReactTable,

  type GroupingState,
  type SortingState,
  type VisibilityState,
} from '@tanstack/react-table'
import { ChevronDown, ChevronRight, ChevronUp, MemoryStick, Columns3, TriangleAlert } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import { queryReadFailed } from '../../utils/queryReadFailed'
import { api } from '../../api/client'
import { Btn, Card, ContentSkeleton, EmptyState, IconButton, SearchInput } from '../../components/ui'
import { Popover, PopoverContent, PopoverTrigger } from '../../components/ui/popover'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '../../components/ui/table'
import InfoTip from '../../components/InfoTip'
import { SettingRef } from '../../components/settingRef/SettingRef'
import SegmentedControl, { type Segment } from '../../components/SegmentedControl'
import { fmtList, fmtNumber, fmtPercent } from '../../i18n/format'
import { MemoryBreakdownButton } from './MemoryBreakdown'
import {
  buildTree,
  columnMaxima,
  fmtCredits,
  fmtGb,
  fmtHostPct,
  fmtMb,
  fmtTurns,
  fmtUptime,
  heatLevel,
  rowName,
  aggregateOncePerRuntime,
  sumOncePerRuntime,
  sumGroupCredits,
  sumGroupColumn,
  type SessionRow,
} from './sessionRows'

import { i18nT } from '../../i18n/t'
import { channelLabel } from '../../utils/channelLabel'
import type { PlaneState, SessionsPlaneState } from '../SystemPage'

type Payload = Awaited<ReturnType<typeof api.sessionsMemory>>

/**
 * Shared empty fallbacks for a payload that carries no rows yet.
 *
 * These MUST be stable references, not inline `?? []` literals. An inline literal
 * mints a NEW array on every render, which changes the identity of `rows` (and so
 * of the `data` handed to `useReactTable`) even though nothing about the content
 * changed. TanStack reads a new `data` identity as "the data changed" and fires
 * its auto-reset queue, which calls `setState` — re-rendering, minting another
 * array, and looping. The window where it bites is any render with no `sessions`
 * field at all: the first fetch, and an error payload such as a 403.
 */
const EMPTY_SESSIONS: Payload['sessions'] = []
const EMPTY_TASKS: Payload['tasks'] = []

/** Attribute the table folds on. `none` is a flat ranking, Task Manager's default. */
export type GroupBy = 'none' | 'app' | 'agent' | 'channel'

/**
 * Folds that cannot be served yet. `app` requires sessions to carry an app
 * attribute, which they do not yet.
 */
export const UNAVAILABLE_GROUPINGS: ReadonlySet<GroupBy> = new Set<GroupBy>(['app'])

/**
 * Grouping state for a fold choice. Unavailable folds resolve to flat rather
 * than crashing on a missing column.
 */
export function groupingFor(by: GroupBy): GroupingState {
  if (by === 'none' || UNAVAILABLE_GROUPINGS.has(by)) return []
  return [by]
}

const NUM = 'text-right font-mono text-[12.5px] tabular-nums whitespace-nowrap'
const HEAT = ['', 'bg-accent/[0.05]', 'bg-accent/[0.12]', 'bg-accent/[0.22]'] as const

const helper = createColumnHelper<SessionRow>()

/**
 * Heat tint as a class. Three distinct levels — strengthened so first place is
 * visibly darker than third at a glance.
 */
export function heatClass(value: number | null, max: number | null): string {
  return HEAT[heatLevel(value, max)]
}

interface Props {
  planeStateRef: MutableRefObject<PlaneState>
}

export default function SessionsTab({ planeStateRef }: Props) {
  const navigate = useNavigate()
  const saved = planeStateRef.current.sessions

  const [sorting, setSorting] = useState<SortingState>(
    saved?.sorting ?? [{ id: 'rssMb', desc: true }],
  )
  const [groupBy, setGroupBy] = useState<GroupBy>(
    (saved?.groupBy as GroupBy) ?? 'none',
  )
  const [filter, setFilter] = useState(saved?.filter ?? '')
  const [visibility, setVisibility] = useState<VisibilityState>(
    saved?.visibility ?? { share: false, channel: false },
  )
  const [pickerOpen, setPickerOpen] = useState(false)

  // Persist state to planeStateRef on every change so it survives plane flips.
  useEffect(() => {
    const state: SessionsPlaneState = { sorting, groupBy, filter, visibility }
    planeStateRef.current = { ...planeStateRef.current, sessions: state }
  }, [sorting, groupBy, filter, visibility, planeStateRef])

  const { data, isPending, isError, isFetching, errorUpdateCount, refetch } = useQuery<Payload>({
    queryKey: ['sessionsMemory'],
    queryFn: () => api.sessionsMemory(),
    refetchInterval: 5000,
    // Keep the last sample on screen while the next one is in flight. Without it a
    // slow sample blanks the whole table for its duration — every five seconds, on a
    // page whose job is to be watched — and the rows jump back as it lands. The
    // lineage phase of this payload is now ~0, so the remaining latency is the /proc
    // and spend passes; this makes their cost invisible instead of disruptive.
    placeholderData: keepPreviousData,
  })
  // Every refetch of a no-data query, the 5s poll as well as Retry, goes back to
  // pending; `queryReadFailed` keeps the could-not-read panel (and a focused
  // Retry) up through it until data lands.
  const readFailed = !data && queryReadFailed({ isError, isPending, errorUpdateCount })

  const sessions = data?.sessions ?? EMPTY_SESSIONS
  const tasks = data?.tasks ?? EMPTY_TASKS
  const totals = data?.totals
  const hostMb = totals?.host_mb ?? null
  const rows = useMemo(() => buildTree(sessions, tasks), [sessions, tasks])
  const maxima = useMemo(() => columnMaxima(rows), [rows])
  // Every row's OWN credits once: the whole a Credits bar is a share of.
  const creditsAll = useMemo(
    () => [...sessions, ...tasks].reduce((sum, r) => sum + (r.credits ?? 0), 0),
    [sessions, tasks],
  )
  // The creator's display name for a created session's citation, keyed by the
  // full session key `parent.key` carries and by the bare slot key a crew log
  // cites. A creator with no live row here is named by the slot the log cited.
  const nameOf = useMemo(() => {
    const byKey = new Map<string, string>()
    for (const s of sessions) {
      byKey.set(s.key, rowName(s))
      if (s.slot_key) byKey.set(s.slot_key, rowName(s))
    }
    return byKey
  }, [sessions])
  const creatorOf = (r: SessionRow): string | null => {
    if (r.kind !== 'session' || r.parent == null) return null
    // `key` names the CREATOR only on an ordinary edge. On a re-parented row it is
    // the nearest open ancestor, and naming that one here would credit the creating
    // to a session that did not do it -- so the citation falls back to `slot`, which
    // is the creator either way.
    const named = r.parent.key != null && r.parent.ancestor !== true
      ? nameOf.get(r.parent.key)
      : undefined
    // Only a readable NAME, never the raw slot id. `nameOf` is built from the live
    // rows in this payload, so a creator that has CLOSED resolves to nothing here --
    // the id it leaves is one no reader recognises, which explains the nesting no
    // better than silence. The caller renders a graceful "a closed session" label
    // for that case instead (see the `created_by*_unnamed` strings below).
    return named ?? nameOf.get(r.parent.slot) ?? null
  }

  // Whether this row hangs from a creator at all -- the gate for the explanatory
  // line, kept separate from `creatorOf` because the line is needed EXACTLY when
  // the creator has closed and no name resolves: that is the re-parented row whose
  // nesting the line exists to explain. Gating the line on a resolved name instead
  // would hide it on the one row that needs it most.
  const citesCreator = (r: SessionRow): boolean =>
    r.kind === 'session' && r.parent != null && typeof r.parent.slot === 'string' && r.parent.slot !== ''

  const columns = useMemo(
    () => [
        // `size` is load-bearing here, not decorative. The table is
        // `table-layout: fixed`, and a fixed table with no declared widths splits
        // the width EQUALLY across all ~12 columns — which left the name column
        // ~83px and clipped every session name to nothing. These sizes are
        // emitted as a <colgroup> below; the name column is oversized so it
        // absorbs the leftover width instead of the numeric columns growing.
        helper.accessor('name', {
          header: i18nT('pages.sessionsTab.session_task'),
          enableHiding: false,
          enableGrouping: false,
          size: 320,
          minSize: 200,
        }),
        helper.accessor('rssMb', {
          header: i18nT('pages.sessionsTab.memory'),
          enableGrouping: false,
          aggregationFn: (_id, leafRows) => sumGroupColumn('rssMb', leafRows),
          size: 88,
          cell: c => fmtMb(c.getValue<number | null>()),
        }),
        helper.accessor('peakMb', {
          header: i18nT('pages.sessionsTab.peak'),
          enableGrouping: false,
          aggregationFn: 'max',
          size: 78,
          cell: c => fmtMb(c.getValue<number | null>()),
        }),
        helper.accessor('cpuCores', {
          header: i18nT('pages.sessionsTab.cpu_cores'),
          enableGrouping: false,
          aggregationFn: (_id, leafRows) => sumGroupColumn('cpuCores', leafRows),
          size: 88,
          cell: c => {
            const v = c.getValue<number | null>()
            return v == null ? '—' : fmtNumber(v, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
          },
        }),
        helper.accessor('procs', {
          header: i18nT('pages.sessionsTab.procs'),
          enableGrouping: false,
          // Runtime-level count: added once per runtime, not once per co-tenant.
          aggregationFn: (_id, leafRows) => aggregateOncePerRuntime('procs', leafRows),
          size: 68,
          cell: c => {
            const v = c.getValue<number | null>()
            return v == null ? '—' : fmtNumber(v)
          },
        }),
        helper.accessor('mcp', {
          header: i18nT('pages.sessionsTab.mcp_stubs'),
          enableGrouping: false,
          // Runtime-level count: added once per runtime, not once per co-tenant.
          aggregationFn: (_id, leafRows) => aggregateOncePerRuntime('mcp', leafRows),
          size: 92,
          cell: c => {
            const v = c.getValue<number | null>()
            return v == null ? '—' : fmtNumber(v)
          },
        }),
        // A row's total holds its nested tasks but not a created session under it,
        // so a group adds the figure of every session row it still shows, at any depth.
        helper.accessor('creditsTotal', {
          id: 'credits',
          header: i18nT('pages.sessionsTab.credits'),
          enableGrouping: false,
          aggregationFn: (_id, leafRows) => sumGroupCredits(leafRows),
          size: 82,
          cell: c => {
            const v = c.getValue<number | null>()
            // Each credit draws once: a task under another row is already in that
            // row's bar, and an open group's rows draw their own.
            const parent = c.row.getParentRow()
            const drawnElsewhere = c.row.getIsGrouped()
              ? c.row.getIsExpanded()
              : c.row.original.kind === 'task' && parent != null && !parent.getIsGrouped()
            // The bar sits in the cell's bottom padding, so a row is as tall with one as without.
            return (
              <div className="relative">
                {fmtCredits(v)}
                {v != null && creditsAll > 0 && !drawnElsewhere && (
                  <div data-testid="credit-bar" aria-hidden="true" className="absolute right-0 top-full mt-px h-[2px] w-12 overflow-hidden rounded-full bg-border">
                    <div className="h-full rounded-full bg-accent" style={{ width: `${(v * 100) / creditsAll}%` }} />
                  </div>
                )}
              </div>
            )
          },
        }),
        helper.accessor('turns', {
          header: i18nT('pages.sessionsTab.turns'),
          enableGrouping: false,
          aggregationFn: (_id, leafRows) => sumGroupColumn('turns', leafRows),
          size: 68,
          cell: c => fmtTurns(c.getValue<number | null>()),
        }),
        helper.accessor('uptimeS', {
          header: i18nT('pages.sessionsTab.uptime'),
          enableGrouping: false,
          aggregationFn: 'max',
          size: 82,
          cell: c => fmtUptime(c.getValue<number | null>()),
        }),
        helper.accessor('agent', { header: i18nT('pages.sessionsTab.agent'), size: 112 }),
        helper.accessor('channel', { header: i18nT('pages.sessionsTab.channel'), size: 100, cell: c => {
          // A group row of another column carries no channel; render it empty, as before.
          const v = c.getValue<string | null | undefined>()
          if (!v) return v
          // A translated label can outgrow the 100px column; clip it, keep the whole word in the title.
          const label = channelLabel(v)
          return <span className="block truncate" title={label}>{label}</span>
        } }),
        helper.accessor('rssMb', {
          id: 'share',
          header: i18nT('pages.sessionsTab.host_share'),
          enableGrouping: false,
          aggregationFn: (_id, leafRows) => sumGroupColumn('rssMb', leafRows),
          size: 88,
          cell: c => fmtHostPct(c.getValue<number | null>(), hostMb),
        }),
        helper.accessor('pid', {
          header: i18nT('pages.sessionsTab.pid'),
          enableGrouping: false,
          // A pid is an identifier, not a quantity: the default numeric roll-up
          // added four pids into one impossible number on every group row. A
          // group spans several runtimes, so it HAS no single pid -- the honest
          // aggregate is none, and the cell falls through to its em-dash.
          aggregationFn: () => null,
          size: 74,
          cell: c => {
            const v = c.getValue<number | null>()
            return v == null ? '—' : String(v)
          },
        }),
    ],
    [hostMb, creditsAll],
  )
  const table = useReactTable({
    data: rows,
    columns,
    state: { sorting, grouping: groupingFor(groupBy), globalFilter: filter, columnVisibility: visibility },
    onSortingChange: setSorting,
    onColumnVisibilityChange: setVisibility,
    getSubRows: row => row.subRows,
    getRowId: row => `${row.kind}:${row.id}`,
    globalFilterFn: (row, _col, value: string) => {
      const needle = String(value ?? '').trim().toLowerCase()
      if (!needle) return true
      const r = row.original
      return r.name.toLowerCase().includes(needle) || r.agent.toLowerCase().includes(needle)
    },
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getFilteredRowModel: getFilteredRowModel(),
    getGroupedRowModel: getGroupedRowModel(),
    getExpandedRowModel: getExpandedRowModel(),
    autoResetExpanded: false,
    // This table does not paginate — `getPaginationRowModel` is never supplied, so
    // `pageIndex` / `pageSize` describe nothing. Auto-reset defaults to ON anyway,
    // and with no `onPaginationChange` supplied it routes through TanStack's own
    // `makeStateUpdater('pagination')`, i.e. `table.setState` → a React render.
    // Paired with any change in `data` identity that becomes a render loop, since
    // the render feeds the next auto-reset. Resetting a page index that cannot
    // exist has no upside to trade against that, so it is off.
    autoResetPageIndex: false,
    initialState: {
      expanded: true,
    },
  })

  const usedMb = totals?.rss_mb ?? 0
  const breakdown = totals?.breakdown ?? null
  const sharePct = breakdown ? breakdown.host_pct : (totals?.host_pct ?? null)
  const topLevelSessions = rows.filter(r => r.kind === 'session').length
  const largestMb = sessions.reduce<number | null>(
    (m, s) => (s.rss_mb != null && (m == null || s.rss_mb > m) ? s.rss_mb : m),
    null,
  )
  // Each runtime's process count ONCE. `procs` is the runtime's own total,
  // reported whole on every co-tenant row, so a plain sum over rows multiplies a
  // shared runtime by its tenant count -- three co-tenants of one 9-process
  // runtime read as 27. Same rule as the `procs` column's group aggregate; this
  // footer is a second reader of the same figure and needs the same key.
  const procTotal = sumOncePerRuntime(sessions.map(s => [s.pid, s.procs] as const)) ?? 0

  // Finding 7a: surface the disabled reason via InfoTip, not just title
  const groupSegments: Array<Segment<GroupBy>> = [
    { key: 'none', label: i18nT('pages.sessionsTab.group_none') },
    {
      key: 'app',
      label: i18nT('pages.sessionsTab.group_app'),
      disabled: true,
      tooltip: i18nT('pages.sessionsTab.group_app_unavailable'),
    },
    { key: 'agent', label: i18nT('pages.sessionsTab.group_agent') },
    { key: 'channel', label: i18nT('pages.sessionsTab.group_channel') },
  ]
  const hideable = table.getAllLeafColumns().filter(c => c.getCanHide())


  /** Radix returns focus to the trigger when the popover closes. */
  const closePicker = useCallback(() => {
    setPickerOpen(false)
  }, [])

  return (
    <Card className="mb-6">
      {/* Stale-data notice. Shown when a poll has failed but a previous payload is
          still on screen: the rows below are real, just not current, and saying so
          is what lets the user trust them without mistaking them for live. */}
      {isError && data && (
        <div
          data-testid="sessions-stale"
          className="flex items-center gap-2 px-3.5 py-2 border-b border-border"
        >
          {/* A failed read with nothing to lose: the rows are server data and
              the filter is a view setting, so the hand-off is on. */}
          <ErrorNotice
            variant="inline"
            askAgent
            className="flex-1 min-w-0"
            message={i18nT('pages.sessionsTab.could_not_refresh')}
          />
          {/* The banner stays up while its retry runs (the old rows keep
              `isError`), so `aria-disabled` plus the guard, NOT `disabled`,
              which leaves the tab order and drops a keyboard user's focus. */}
          <Btn
            type="button"
            onClick={() => { if (!isFetching) void refetch() }}
            aria-disabled={isFetching || undefined}
            className="ml-auto text-[11px] aria-disabled:opacity-30 aria-disabled:cursor-default"
          >
            {isFetching ? i18nT('pages.sessionsTab.retrying') : i18nT('pages.sessionsTab.retry')}
          </Btn>
        </div>
      )}
      {/* Toolbar: Group by + segments + filter on left, Columns on right */}
      <div className="flex items-center gap-2.5 px-3.5 py-2.5 flex-wrap">
        <span className="text-[10.5px] text-muted">{i18nT('pages.sessionsTab.group_by')}</span>
        <SegmentedControl<GroupBy> segments={groupSegments} value={groupBy} onChange={setGroupBy} collapse={false} />
        {/* Finding 7a: InfoTip next to the App segment explaining why it is disabled */}
        <InfoTip text={i18nT('pages.sessionsTab.group_app_unavailable')} />
        <SearchInput
          placeholder={i18nT('pages.sessionsTab.filter_sessions')}
          value={filter}
          onChange={e => setFilter(e.currentTarget.value)}
          className="w-[150px]"
        />
        {/* The Radix popover primitive owns what a menu surface needs to get
            right: focus moves into the panel on open and back to the trigger on
            close, Escape and outside-press dismiss, and the panel stays anchored
            to its trigger across scroll and resize instead of being positioned
            once at open time. */}
        <Popover open={pickerOpen} onOpenChange={setPickerOpen}>
          <PopoverTrigger asChild>
            <Btn type="button" className="ml-auto text-[11.5px] gap-1.5">
              <Columns3 size={13} aria-hidden="true" className="lucide-inline" />
              {i18nT('pages.sessionsTab.columns')}
            </Btn>
          </PopoverTrigger>
          <PopoverContent
            align="end"
            sideOffset={4}
            aria-label={i18nT('pages.sessionsTab.columns')}
            className="w-auto min-w-40 p-1.5"
          >
            {hideable.map(col => (
              <label key={col.id} className="flex items-center gap-2 px-1.5 py-1 text-[12px] cursor-pointer">
                {/* eslint-disable-next-line jsx-a11y/control-has-associated-label -- the wrapping <label> IS the association, and its text is the column's own header: every `header` in the column defs above is a translated string, so the name is never empty. Only `flexRender` resolving it at runtime hides it from static analysis */}
                <input
                  type="checkbox"
                  checked={col.getIsVisible()}
                  onChange={col.getToggleVisibilityHandler()}
                />
                {flexRender(col.columnDef.header, {} as never) as never}
              </label>
            ))}
            <div className="mt-1 border-t border-border pt-1">
              <Btn type="button" onClick={closePicker} className="w-full text-[11px] justify-center">
                {i18nT('pages.sessionsTab.done')}
              </Btn>
            </div>
          </PopoverContent>
        </Popover>
      </div>

      <div className="overflow-hidden rounded-b-lg">
      {isPending && !readFailed ? (
        // "No active sessions" is a claim about the machine, and during the first
        // fetch it is one we cannot make — a slow or failing endpoint made the page
        // assert there were none while it was still asking. A skeleton says
        // "not known yet", which is the truth.
        <ContentSkeleton rows={6} />
      ) : readFailed ? (
        // The same false claim, by a different route: a failed request resolves the
        // query with no data, so the empty state would render — indistinguishable
        // from a healthy idle host, and re-asserted every 5s. That lands hardest on
        // the shared-MCP-gateway users this page's own failure mode affects, so
        // silence here reads as "nothing is running" while the truth is "we cannot
        // tell".
        //
        // Gated on `!data` deliberately. react-query keeps the last payload while
        // flipping status to `error`, so an unguarded `isError` would let one failed
        // BACKGROUND poll unmount a table the user is mid-read on. Stale rows with a
        // "can't refresh" notice (below) beat correct rows replaced by a panel.
        <EmptyState
          testId="sessions-error"
          icon={<TriangleAlert className="lucide-inline" />}
          title={i18nT('pages.sessionsTab.could_not_read_sessions')}
          action={
            <div className="flex flex-col items-center gap-2 max-w-[320px]">
              {/* A failed read with nothing to lose (no rows, no draft), so the
                  hand-off is on, as on the stale-rows banner above. */}
              <ErrorNotice
                variant="inline"
                askAgent
                message={i18nT('pages.sessionsTab.could_not_read_sessions_hint')}
              />
              {/* Relabelled off `isFetching`, not decorative: the default retry +
                  backoff leaves the screen pixel-identical for several seconds
                  after the click, so an unacknowledged button reads as a dead one
                  and gets clicked again. The panel stays up while any refetch
                  runs, so `aria-disabled` plus the guard, NOT `disabled`, which
                  would drop a keyboard user's focus. */}
              <Btn
                type="button"
                onClick={() => { if (!isFetching) void refetch() }}
                aria-disabled={isFetching || undefined}
                className="text-[11.5px] aria-disabled:opacity-30 aria-disabled:cursor-default"
              >
                {isFetching ? i18nT('pages.sessionsTab.retrying') : i18nT('pages.sessionsTab.retry')}
              </Btn>
            </div>
          }
        />
      ) : table.getRowModel().rows.length === 0 ? (
        <EmptyState
          icon={<MemoryStick className="lucide-inline" />}
          title={i18nT('pages.sessionsTab.no_active_sessions')}
          subtitle={i18nT('pages.sessionsTab.no_active_sessions_hint')}
        />
      ) : (
        <Table className="table-striped" style={{ tableLayout: 'fixed' }}>
          {/* Without this, `table-layout: fixed` ignores the columnDef sizes and
              splits the width equally, starving the name column. Driven off the
              VISIBLE leaf columns so hiding a column via the picker re-flows the
              widths instead of leaving a dangling <col>. */}
          <colgroup>
            {table.getVisibleLeafColumns().map(col => (
              <col key={col.id} style={{ width: `${col.getSize()}px` }} />
            ))}
          </colgroup>
          <TableHeader>
            <TableRow className="bg-bg-elevated">
              {table.getHeaderGroups()[0]?.headers.map(h => {
                const first = h.column.id === 'name'
                const dir = h.column.getIsSorted()
                // Finding 5: InfoTip on cpu and mcp headers
                const infoTipKey = headerInfoTip(h.column.id)
                return (
                  <TableHead
                    key={h.id}
                    aria-sort={dir === 'desc' ? 'descending' : dir === 'asc' ? 'ascending' : 'none'}
                    className={`px-3 py-1.5 text-[10px] font-medium tracking-wider uppercase ${
                      first ? 'text-left' : 'text-right'
                    }`}
                  >
                    <Btn
                      type="button"
                      onClick={h.column.getToggleSortingHandler()}
                      className={`border-transparent bg-transparent px-0 py-0 gap-1 text-[10px] font-medium ${
                        dir ? 'text-accent' : 'text-muted hover:text-text'
                      }`}
                    >
                      {flexRender(h.column.columnDef.header, h.getContext())}
                      {dir === 'desc' && <ChevronDown size={12} aria-hidden="true" className="lucide-inline" />}
                      {dir === 'asc' && <ChevronUp size={12} aria-hidden="true" className="lucide-inline" />}
                    </Btn>
                    {infoTipKey && <InfoTip text={i18nT(infoTipKey)} />}
                  </TableHead>
                )
              })}
            </TableRow>
          </TableHeader>
          <TableBody>
            {table.getRowModel().rows.map(row => {
              const r = row.original
              const grouped = row.getIsGrouped()
              // On a fold, the name column is the only place the grouping value
              // can appear: `channel` (and `share`) are hidden on first paint, so
              // their own cell is never rendered. Without this the name cell fell
              // through to the first member's title and the row claimed to be a
              // session it merely contained.
              const groupValue = grouped && row.groupingColumnId != null ? row.getGroupingValue(row.groupingColumnId) : null
              const groupLabel = !grouped || row.groupingColumnId == null
                ? null
                : groupValue == null ? '—'
                : row.groupingColumnId === 'channel' ? channelLabel(String(groupValue))
                : String(groupValue)
              const href = grouped ? null : r.href
              return (
                <TableRow
                  key={row.id}
                  className={`${grouped ? 'bg-bg-elevated' : ''} ${href ? 'cursor-pointer hover:bg-bg-hover' : ''}`}
                  style={{ height: '28px' }}
                  {...(href ? { onClick: () => navigate(href) } : {})}
                >
                  {row.getVisibleCells().map(cell => {
                    const isName = cell.column.id === 'name'
                    // heatClass() picks one of the HEAT literals above; the lint
                    // cannot read through the call, so the values are checked at
                    // their declaration instead.
                    // A group row's `original` is its first member's row, so its
                    // own figures would tint the group's total with one member's
                    // heat; the tint ranks rows, and a group header is not one.
                    const heat = grouped
                      ? ''
                      : cell.column.id === 'rssMb'
                        // eslint-disable-next-line shadcn/require-static-classes -- see above
                        ? heatClass(r.rssMb, maxima.rssMb)
                        : cell.column.id === 'cpuCores'
                          // eslint-disable-next-line shadcn/require-static-classes -- see above
                          ? heatClass(r.cpuCores, maxima.cpuCores)
                          : ''
                    if (cell.getIsPlaceholder()) return <TableCell key={cell.id} className={NUM} />
                    return (
                      <TableCell
                        key={cell.id}
                        className={
                          isName
                            ? `relative px-3 py-1 text-left text-[12.5px] truncate ${
                                row.depth > 0 ? 'text-text' : 'text-text-strong font-medium'
                              }`
                            : `px-3 py-1 ${NUM} ${heat}`
                        }
                        // One step of indent per level. A session opened by a
                        // session nests under it and that session's tasks nest
                        // under IT, so the tree has no fixed depth and a
                        // per-level class cannot draw it. 12px is the cell's own
                        // `px-3`; each level adds 24px.
                        {...(isName && row.depth > 0
                          ? { style: { paddingLeft: `${12 + row.depth * 24}px` } }
                          : {})}
                        {...(isName ? { title: grouped ? (groupLabel ?? '') : r.name } : {})}
                      >
                        {/* One guide line per ancestor level, under that
                            ancestor's expander (the chevron is 12px wide and
                            ends where its row's text starts, so its centre is
                            6px before that row's indent). Sorting orders each
                            parent's children by the sorted column, so a shallow
                            row can sit below a deeper one; with indent as the
                            only cue that reads as deeper still. The lines say
                            which ancestors a row has. Full cell height, so they
                            run through the row padding and join up. */}
                        {isName &&
                          Array.from({ length: row.depth }, (_, level) => (
                            <span
                              key={level}
                              aria-hidden="true"
                              data-depth-guide={level}
                              className="absolute top-0 bottom-0 border-l border-border pointer-events-none"
                              style={{ left: `${6 + level * 24}px` }}
                            />
                          ))}
                        {isName ? (
                          // Two lines. The first is a flex row so that, when the
                          // cell is too narrow for everything, the NAME is what
                          // shrinks and ellipsizes while the badges keep their
                          // size. The second, only on a row that has something
                          // to say about its lineage, gets the whole cell width
                          // and wraps rather than truncates: a citation whose
                          // tail is cut off names nobody, and naming the creator
                          // is its only job.
                          <span className="flex flex-col min-w-0">
                            <span className="flex items-center min-w-0">
                              {row.getCanExpand() && (
                                <IconButton
                                  aria-expanded={row.getIsExpanded()}
                                  aria-label={i18nT(
                                    row.subRows.some(sub => sub.original.kind === 'session')
                                      ? row.getIsExpanded()
                                        ? 'pages.sessionsTab.collapse_sessions'
                                        : 'pages.sessionsTab.expand_sessions'
                                      : row.getIsExpanded()
                                        ? 'pages.sessionsTab.collapse_tasks'
                                        : 'pages.sessionsTab.expand_tasks',
                                    { name: r.name },
                                  )}
                                  onClick={e => {
                                    e.stopPropagation()
                                    row.toggleExpanded()
                                  }}
                                  className="shrink-0 w-3 -ml-3 mr-0.5 p-0 text-muted hover:text-text"
                                >
                                  {row.getIsExpanded() ? (
                                    <ChevronDown size={12} aria-hidden="true" className="lucide-inline" />
                                  ) : (
                                    <ChevronRight size={12} aria-hidden="true" className="lucide-inline" />
                                  )}
                                </IconButton>
                              )}
                              {groupLabel != null ? (
                                <span className="truncate min-w-0">{groupLabel}</span>
                              ) : href ? (
                                <Btn
                                  type="button"
                                  onClick={e => {
                                    e.stopPropagation()
                                    navigate(href)
                                  }}
                                  // `Btn` is inline-flex, which does not shrink below
                                  // its content width, so without `min-w-0` the button
                                  // overflows the cell instead of ellipsizing. The
                                  // column has a real declared width (columnDef `size`
                                  // + the <colgroup> above), which is what keeps the
                                  // name inside the cell the expander shares.
                                  className="border-transparent bg-transparent px-0 py-0 text-left text-inherit hover:underline min-w-0 shrink"
                                >
                                  {/* The folded badge beside it can clip a long name in the
                                      default column width; the full name rides on the clipped
                                      span (the column is also resizable). */}
                                  <span className="truncate" title={r.name}>{r.name}</span>
                                </Btn>
                              ) : (
                                <span className="truncate min-w-0">
                                  {/* A task's kind, said in the row: once created sessions
                                      nest too, indent alone no longer says "task", and the
                                      kind otherwise shows only on hover (a session's name
                                      underlines, a task's does not). */}
                                  {r.kind === 'task' && (
                                    <span className="mr-1.5 text-[10px] uppercase tracking-[.06em] text-muted align-middle">
                                      {i18nT('pages.sessionsTab.task_marker')}
                                    </span>
                                  )}
                                  {flexRender(cell.column.columnDef.cell, cell.getContext())}
                                </span>
                              )}
                              {/* A count beside a folded row too, not only a group:
                                  the rows under it are hidden, not rolled up (only
                                  Credits adds its tasks), and a reader judging the
                                  parent's own figure should see that N rows with
                                  figures of their own sit below. */}
                              {grouped && (
                                <span className="shrink-0 ml-2 text-[10.5px] text-muted font-mono">
                                  {fmtNumber(row.subRows.length)}
                                </span>
                              )}
                              {/* The folded count says what it is IN the text: it
                                  counts every hidden descendant, sessions and tasks,
                                  where the footer's "nested" counts sessions only
                                  and the group count above counts direct children.
                                  A bare numeral beside those reads as any of them,
                                  and a unit that lives only in a title is one a
                                  touch reader never sees. */}
                              {!grouped && row.getCanExpand() && !row.getIsExpanded() && (() => {
                                // The hidden rows' memory rides on the badge: a folded parent's
                                // own figure is not a family total, and without the roll-up
                                // beside it the fold reads as one.
                                const hidden = row.getLeafRows()
                                const rows = i18nT('pages.sessionsTab.hidden_rows', { count: hidden.length })
                                const memory = hidden.reduce((sum, leaf) => sum + (leaf.original.rssMb ?? 0), 0)
                                return (
                                  <span className="shrink-0 ml-2 text-[10.5px] text-muted font-mono cursor-default whitespace-nowrap">
                                    {memory > 0
                                      ? i18nT('pages.sessionsTab.hidden_rows_memory', { rows, memory: fmtMb(memory) })
                                      : rows}
                                  </span>
                                )
                              })()}
                              {/* On a LEAF row the badge qualifies that row's own
                                  rss/cpu as an attributed share. On a GROUP row it
                                  says the fold contains a multiplexed runtime --
                                  the group's own total is de-duplicated per pid, but
                                  the member figures it rolls up are still shares, and
                                  a group row's `original` is a synthetic placeholder
                                  whose `shared` says nothing, so the answer comes
                                  from the leaves. */}
                              {(grouped
                                ? row.getLeafRows().some(leaf => leaf.original.shared)
                                : r.shared) && (
                                <span className="shrink-0 ml-1.5 text-[10px] px-1.5 rounded border border-warn/40 text-warn">
                                  {i18nT('pages.sessionsTab.shared')}
                                </span>
                              )}
                            </span>
                            {/* A created row sitting under its creator needs no
                                citation: its place in the tree is one, and the
                                creator's expander names the relation. A created
                                row that could not be nested (nothing open above
                                it, a cycle) says who opened it here, as visible
                                text and not a title: a keyboard or touch reader
                                never sees a native tooltip, and this row has
                                nothing else that says it. `nested` comes from
                                buildTree, not from the row tree: under a fold a
                                top-level row's parent row is a group row.

                                A row placed on an `ancestor` edge is the one
                                nested row that still needs the line, and the
                                reason is the rule above: its place in the tree
                                is NOT its creator. It hangs from the nearest
                                open ancestor, so the expander above it names a
                                session that did not open it, and without this
                                line nothing on screen says the creator closed. */}
                            {!grouped && citesCreator(r) && (!r.nested || r.parent?.ancestor === true) && (
                              <span className="block whitespace-normal break-words leading-tight text-[10.5px] text-muted cursor-default">
                                {(() => {
                                  // Never the raw slot id: a resolved name reads
                                  // `created_by`, and a closed creator with no
                                  // name in this payload reads the graceful
                                  // `created_by_closed_unnamed` label instead of an
                                  // id nobody knows. The orphan and ancestor rows
                                  // share that label: the user-facing fact is the
                                  // same ("the creator has closed"), and where the
                                  // row sits is already visible in the tree. A name
                                  // resolves only when the creator is live, which an
                                  // ancestor edge never is, so a resolved name is
                                  // always a top-level created row.
                                  const name = creatorOf(r)
                                  if (name == null) {
                                    // A closed creator is still named when the
                                    // backend remembers its last-known title
                                    // (`parent.title`, sent only for a creator
                                    // with no live row); the generic label is the
                                    // fallback for one it never saw live.
                                    const closedTitle = r.parent?.title
                                    if (typeof closedTitle === 'string' && closedTitle !== '') {
                                      return i18nT('pages.sessionsTab.created_by_closed_named', { name: closedTitle })
                                    }
                                    return i18nT('pages.sessionsTab.created_by_closed_unnamed')
                                  }
                                  return i18nT('pages.sessionsTab.created_by', { name })
                                })()}
                              </span>
                            )}
                            {/* The servers this runtime's harness starts from its own
                                config (Codex's config.toml) beside Crew's, as visible
                                text for the same reason as the line above. The row's
                                memory and process figures already count them. */}
                            {!grouped && (r.configMcp?.length ?? 0) > 0 && (
                              <span className="block whitespace-normal break-words leading-tight text-[10.5px] text-muted cursor-default">
                                {i18nT('pages.sessionsTab.config_mcp', {
                                  names: fmtList(
                                    [
                                      ...(r.configMcp ?? []),
                                      ...((r.configMcpMore ?? 0) > 0
                                        ? [i18nT('pages.sessionsTab.config_mcp_more', { count: r.configMcpMore })]
                                        : []),
                                    ],
                                    { type: 'unit' },
                                  ),
                                })}
                              </span>
                            )}
                          </span>
                        ) : (
                          flexRender(cell.column.columnDef.cell, cell.getContext())
                        )}
                      </TableCell>
                    )
                  })}
                </TableRow>
              )
            })}
          </TableBody>
        </Table>
      )}

      {/* Footer — single horizontal strip of stat pairs.
          Suppressed until a payload lands: the body above says "not known yet"
          (skeleton) or "cannot tell" (error), and a footer reading a concrete
          "0" beside either of those makes the card tell two different stories. */}
      {!isPending && data && (
      <div className="flex items-center flex-wrap px-3.5 py-2 border-t border-border bg-bg-elevated">
        {/* The total is everything the product runs on this host, so it can be
            held against the OS's own figure for the app, and it opens the
            breakdown that says where it went. An older gateway sends no
            breakdown: the stat then shows the sessions' own total, as before. */}
        <FooterStat
          label={i18nT('pages.sessionsTab.footer_kirocrew_gb')}
          value={breakdown ? <MemoryBreakdownButton breakdown={breakdown} /> : fmtGb(usedMb)}
          {...(breakdown ? { hint: i18nT('pages.sessionsTab.footer_kirocrew_gb_hint') } : {})}
        />
        <FooterStat label={i18nT('pages.sessionsTab.footer_share_of_machine')} value={sharePct != null ? fmtPercent(sharePct / 100, { maximumFractionDigits: 2 }) : '—'} />
        <FooterStat label={i18nT('pages.sessionsTab.footer_largest_session_gb')} value={fmtGb(largestMb)} />
        {/* Nesting broke the old 1:1 between this count and the top-level rows a
            reader can see, so when any session sits under another the value
            also says how many are top-level. */}
        <FooterStat
          label={i18nT('pages.sessionsTab.footer_sessions')}
          value={
            topLevelSessions < sessions.length
              ? i18nT('pages.sessionsTab.footer_sessions_nested', {
                  total: fmtNumber(sessions.length),
                  top: fmtNumber(topLevelSessions),
                  // Named in the value, not only in the hint: beside "Task
                  // sessions N" a bare "(M top-level)" reads as if the
                  // difference were the tasks whenever the two numbers agree.
                  nested: fmtNumber(sessions.length - topLevelSessions),
                })
              : fmtNumber(sessions.length)
          }
          {...(topLevelSessions < sessions.length
            ? { hint: i18nT('pages.sessionsTab.footer_sessions_nested_hint', { tasks: fmtNumber(tasks.length) }) }
            : {})}
        />
        <FooterStat label={i18nT('pages.sessionsTab.footer_task_sessions')} value={fmtNumber(tasks.length)} />
        <FooterStat label={i18nT('pages.sessionsTab.footer_session_procs')} value={fmtNumber(procTotal)} />
        {/* The store holds more session logs than the backend's lineage scan
            admits. What the stat says is that old logs are piling up, as a "N+"
            and not a count (counting them would mean walking them all), under
            a label that names logs on disk, since the strip already counts
            sessions, task sessions and session procs; the hint names the cap
            itself, because it opens away from the value it explains. Shown
            only when there is something to say. The retention command sits
            beside the stat as a SettingRef, not in the hint: a hint is a
            tooltip, and a command a reader has to copy cannot live in one. */}
        {totals?.lineage_over_cap === true && (
          <FooterStat
            label={i18nT('pages.sessionsTab.footer_lineage_over_cap')}
            value={`${fmtNumber(totals.lineage_cap)}+`}
            hint={i18nT('pages.sessionsTab.footer_lineage_over_cap_hint', { cap: fmtNumber(totals.lineage_cap) })}
            action={<SettingRef configKey="session.archive_retention_days" valuePlaceholder="7" />}
          />
        )}
      </div>
      )}
      </div>
    </Card>
  )
}

/** Map column ids to their InfoTip i18n key. */
function headerInfoTip(colId: string): string | null {
  switch (colId) {
    // Nesting invites reading a parent's figure as a sum of the rows under
    // it; the hint says each row is its own runtime's usage.
    case 'rssMb': return 'pages.sessionsTab.memory_hint'
    case 'cpuCores': return 'pages.sessionsTab.cpu_cores_hint'
    case 'mcp': return 'pages.sessionsTab.mcp_stubs_hint'
    default: return null
  }
}

function FooterStat({
  label,
  value,
  warn,
  hint,
  action,
}: {
  label: string
  /** A plain figure, or a control that IS the figure (the memory total opens its breakdown). */
  value: ReactNode
  warn?: boolean
  /** The page's "?" hint (the column-header pattern), for a stat a reader cannot act on from its label alone. */
  hint?: string
  /** An interactive affordance for the stat, rendered after the value; never inside the hint's tooltip. */
  action?: ReactNode
}) {
  // An inline-flex row: the hint's button is a flex box of its own, and inline
  // text beside a block would break the stat over two lines.
  return (
    <span className="inline-flex items-center gap-1.5 text-[11px] text-muted pr-3.5 mr-3.5 border-r border-border last:border-r-0 last:mr-0 last:pr-0">
      <span>{label}</span>
      {/* Above, not beside: the default placement opens to the right, over
          the very value the hint explains. */}
      {hint && <InfoTip text={hint} placement="top" />}
      <span className={`font-mono tabular-nums text-[12px] font-medium ${warn ? 'text-warn' : 'text-text-strong'}`}>
        {value}
      </span>
      {action}
    </span>
  )
}
