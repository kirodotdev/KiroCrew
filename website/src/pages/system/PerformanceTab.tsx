/**
 * Performance — the resource-monitoring plane of the System page.
 *
 * Shaped after Task Manager's Performance tab: a left rail selects one resource
 * at a time, a right body shows a large live graph plus that resource's numbers.
 * No process/session table — that belongs to Sessions.
 */
import { type CSSProperties, type MutableRefObject, useCallback, useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useLocation, useSearchParams } from 'react-router-dom'
import { Trans } from 'react-i18next'
import { ChevronRight } from 'lucide-react'
import { api } from '../../api/client'
import { fmtSpeed } from '../../api/helpers'
import { Card } from '../../components/ui'
import { fmtBytes, fmtDateTime, fmtNumber, fmtPercent, fmtTime, fmtUnit } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { isMetricNumber, metricNumber } from '../../utils/metrics'
import type { NetLimitKey, NetLimits, SessionStorageReport, SystemData } from '../../types'
import type { PlaneState } from '../SystemPage'
import SessionStorageScreen from './SessionStorageScreen'
import { RadioChipGroup, radioChip } from '../../components/RadioChipGroup'

type Resource = 'cpu' | 'memory' | 'disk' | 'network'

/** Rolling history length — ~60s at 2s poll interval. */
const HISTORY_LEN = 30
/** Seconds between samples — must match the query's `refetchInterval` below, and
 *  is what turns a sample count into the window label under each graph. */
const SAMPLE_INTERVAL_S = 2
/** The window a full buffer is captioned with ("last 60s"). A hidden browser tab,
 *  a plane flip or an unreachable gateway takes no samples, so a new sample can
 *  come this long or longer after the one before it; the readings from before
 *  such a gap are no part of the window it starts. */
const HISTORY_WINDOW_MS = HISTORY_LEN * SAMPLE_INTERVAL_S * 1000

interface HistoryPoint {
  /** `dataUpdatedAt` of the poll the sample came from. */
  at: number
  cpu: number
  mem: number
  disk: number
  netRx: number
  netTx: number
}

/** Headline value shown on the left rail tile for each resource.
 *
 * Probe-derived fields are optional (see SystemData), so each headline proves
 * its inputs before dividing — the same predicate set as the topbar capsule's
 * memValid/dskValid, so one frame cannot show '—' in the topbar and a number
 * here. A zero total means "unmeasured", not "divide by a placeholder": the
 * frame {mem_used_gb: 4, mem_total_gb: 0} must read '—', never 400%.
 */
function headline(d: SystemData | null, resource: Resource): string {
  if (!d) return '—'
  switch (resource) {
    case 'cpu':
      return isMetricNumber(d.cpu_pct) ? fmtPercent(d.cpu_pct / 100) : '—'
    case 'memory':
      return isMetricNumber(d.mem_used_gb) && isMetricNumber(d.mem_total_gb) && d.mem_total_gb > 0
        ? fmtPercent(d.mem_used_gb / d.mem_total_gb)
        : '—'
    case 'disk': {
      if (!isMetricNumber(d.disk_total_gb) || d.disk_total_gb <= 0 || !isMetricNumber(d.disk_free_gb)) return '—'
      const used = d.disk_total_gb - d.disk_free_gb
      return fmtPercent(used / d.disk_total_gb)
    }
    case 'network': return fmtSpeed(d.net_rx_kbs + d.net_tx_kbs)
  }
}

/** Map resource to the history value used for its graph (0–100 scale for cpu/mem/disk). */
function graphValue(pt: HistoryPoint, resource: Resource): number {
  switch (resource) {
    case 'cpu': return pt.cpu
    case 'memory': return pt.mem
    case 'disk': return pt.disk
    case 'network': return pt.netRx + pt.netTx
  }
}

/**
 * Resource labels as a FUNCTION, not a module-level constant: a constant is
 * evaluated once at import and would freeze whichever language was active at
 * boot, leaving the rail untranslated after a language switch. Spelling the four
 * keys out also keeps them static literals, which is what the i18n key-reference
 * gate can verify — a template key cannot be checked against the catalogs.
 */
function resourceLabels(): Record<Resource, string> {
  return {
    cpu: i18nT('pages.performanceTab.resource_cpu'),
    memory: i18nT('pages.performanceTab.resource_memory'),
    disk: i18nT('pages.performanceTab.resource_disk'),
    network: i18nT('pages.performanceTab.resource_network'),
  }
}

export default function PerformanceTab({ planeStateRef }: { planeStateRef: MutableRefObject<PlaneState> }) {
  const savedResource = planeStateRef.current.performance?.selected as Resource | undefined
  const savedHistory = planeStateRef.current.performance?.history as HistoryPoint[] | undefined
  const [selected, setSelected] = useState<Resource>(savedResource ?? 'cpu')
  const [history, setHistory] = useState<HistoryPoint[]>(savedHistory ?? [])
  // The drill-down lives in the URL so it is shareable and survives a reload,
  // the same reason the plane itself does.
  const [params, setParams] = useSearchParams()
  const showStorage = params.get('view') === 'storage'
  // The replace keeps the entry's state, as SystemPage's plane write does.
  const entryState: unknown = useLocation().state
  const setStorageView = useCallback((on: boolean) => {
    setParams(prev => {
      const next = new URLSearchParams(prev)
      if (on) next.set('view', 'storage')
      else next.delete('view')
      return next
    }, { replace: true, state: entryState })
  }, [setParams, entryState])
  const openStorage = useCallback(() => setStorageView(true), [setStorageView])
  const closeStorage = useCallback(() => setStorageView(false), [setStorageView])
  // Restored, not zeroed: see PerformancePlaneState.lastSampleAt.
  const lastDataId = useRef<number>(planeStateRef.current.performance?.lastSampleAt ?? 0)

  // Persist the resource choice, the collected samples AND the de-dup guard so
  // all three survive a plane flip. Writing a ref costs no re-render, so running
  // this on every new sample is cheap.
  useEffect(() => {
    planeStateRef.current = {
      ...planeStateRef.current,
      performance: { selected, history, lastSampleAt: lastDataId.current },
    }
  }, [selected, history, planeStateRef])

  const { data, dataUpdatedAt } = useQuery<SystemData>({
    queryKey: ['system'],
    queryFn: () => api.system(),
    refetchInterval: SAMPLE_INTERVAL_S * 1000,
  })

  // Accumulate one sample per successful fetch. The signal must be
  // `dataUpdatedAt`, not `data`: react-query's structural sharing hands back the
  // SAME object reference when a poll returns a byte-identical payload, so keying
  // on `data` silently stops sampling an idle machine whose metrics have not
  // moved. `dataUpdatedAt` advances on every fetch regardless.
  useEffect(() => {
    if (!data || !dataUpdatedAt) return
    if (dataUpdatedAt === lastDataId.current) return
    lastDataId.current = dataUpdatedAt
    // The history buffer requires numbers, but any probe-derived field can be
    // absent (see SystemData) — including net_rx_kbs/net_tx_kbs, which the
    // server assigns inside the same per-probe try/except. An unmeasured
    // sample records as 0 (a one-sample dip; the tile headline's '—' is the
    // signal that it was unmeasured, and fabricating a carried-forward value
    // would be worse) — never NaN, which would render as invalid clip-path
    // vertices and blank the trace for the whole buffer. A subtraction from
    // an absent operand must not coerce it: a missing disk_free_gb would
    // otherwise read as a 100%-full disk.
    const memTotal = metricNumber(data.mem_total_gb)
    const diskTotal = metricNumber(data.disk_total_gb)
    const point: HistoryPoint = {
      at: dataUpdatedAt,
      cpu: metricNumber(data.cpu_pct),
      mem: memTotal > 0 ? (metricNumber(data.mem_used_gb) / memTotal) * 100 : 0,
      disk: diskTotal > 0 && isMetricNumber(data.disk_free_gb)
        ? ((diskTotal - data.disk_free_gb) / diskTotal) * 100
        : 0,
      netRx: metricNumber(data.net_rx_kbs),
      netTx: metricNumber(data.net_tx_kbs),
    }
    // A sample stamped after this one means the clock was set back; it goes. A
    // whole window since the newest one left means a gap, and the graph starts
    // again from this sample rather than join readings from before the gap onto
    // it. Any other sample is appended as before, so a run that is only slower
    // than one sample per 2s keeps every point it had.
    setHistory(prev => {
      const kept = prev.filter(p => p.at <= dataUpdatedAt)
      const lastAt = kept.length > 0 ? kept[kept.length - 1].at : undefined
      const next = lastAt !== undefined && dataUpdatedAt - lastAt < HISTORY_WINDOW_MS ? [...kept, point] : [point]
      return next.length > HISTORY_LEN ? next.slice(-HISTORY_LEN) : next
    })
  }, [data, dataUpdatedAt])

  const d = data ?? null
  const resources: Resource[] = ['cpu', 'memory', 'disk', 'network']
  const labels = resourceLabels()

  // Its own room, not a panel wedged under the graph: the drill-down is a
  // control plane and shares none of Performance's monitoring furniture.
  if (showStorage) return <SessionStorageScreen onBack={closeStorage} />

  return (
    <Card>
      {/* The rail is a fixed 196px only once there is room for it. As an inline
          `gridTemplateColumns` it applied at EVERY width and no responsive class
          could override it — the same defect as the `columns` style below, which
          is why both are classes now. Measured at 390px it left the right pane
          147px, which collapsed the storage row's text column to 0px and broke
          its title over 4 lines; at 320px the row overflowed by 35px.
          Below `sm` the rail becomes a 2x2 grid rather than a stack: stacking
          four sparkline tiles is 362px of rail before the graph, where 2x2 is
          178px and still gives each tile ~175px, enough for the longest
          localized label. */}
      <div className="grid gap-4 sm:grid-cols-[196px_minmax(0,1fr)]">
        {/* Left rail — resource selector tiles */}
        <RadioChipGroup
          className="grid grid-cols-2 gap-1.5 sm:flex sm:flex-col"
          ariaLabel={i18nT('pages.performanceTab.resource_nav')}
        >
          {resources.map(r => (
            <button
              key={r}
              type="button"
              {...radioChip(selected === r)}
              onClick={() => setSelected(r)}
              className={`text-left rounded-md border px-3 py-2.5 transition-all ${
                selected === r
                  ? 'border-accent bg-bg-elevated shadow-sm'
                  : 'border-border bg-card hover:border-border-strong hover:bg-bg-hover'
              }`}
            >
              <div className="text-[12px] font-semibold text-text-strong">
                {labels[r]}
              </div>
              <div className="text-[11px] text-muted font-mono tabular-nums mt-0.5">
                {headline(d, r)}
              </div>
              <MiniSparkline history={history} resource={r} />
            </button>
          ))}
        </RadioChipGroup>

        {/* Right body — graph + stats */}
        <div className="flex flex-col gap-4 min-w-0">
          <div>
            <h3 className="text-sm font-semibold text-text-strong">
              {labels[selected]}
            </h3>
            <p className="text-[11.5px] text-muted mt-0.5">
              <ResourceSubtitle d={d} resource={selected} />
            </p>
          </div>

          {/* Large graph */}
          <div className="relative h-36 border border-border rounded bg-bg-elevated overflow-hidden">
            <LargeGraph history={history} resource={selected} />
          </div>

          {/* Stats grid */}
          {/* Stats grid. Starts at one column: `grid-cols-2` with no narrow
              override held two columns at 390px, leaving each value about 60px
              and wrapping labels beside their own numbers. */}
          <div className="grid grid-cols-1 gap-x-6 gap-y-1.5 sm:grid-cols-2 lg:grid-cols-3">
            <ResourceStats d={d} resource={selected} />
          </div>

          {/* Disk answers "how full is this machine". "What is using it, and can
              I have it back" is the next question, and it is a control plane —
              so it is one quiet row that opens its own screen, not more numbers
              here. Same shape as the Skills page entry row. */}
          {selected === 'disk' && <StorageEntryRow onOpen={openStorage} />}

          {/* Machine identity strip */}
          <div className="border-t border-border pt-3 mt-auto flex flex-wrap gap-x-6 gap-y-1 text-[11.5px] text-muted">
            {/* Each row is one message, so the catalog places the colon (CJK writes a
                full-width one with no space, French a narrow space before it). */}
            {/* The value is the tag's own child, never a Trans value, so a host string
                such as a directory named `a<br>b` is shown exactly as written. */}
            <span><Trans i18nKey="pages.performanceTab.hostname_row" components={{ value: <strong className="text-text font-mono">{d?.hostname ?? '—'}</strong> }} /></span>
            <span><Trans i18nKey="pages.performanceTab.os_row" components={{ value: <strong className="text-text font-mono">{d?.os ?? '—'}</strong> }} /></span>
            <span><Trans i18nKey="pages.performanceTab.python_row" components={{ value: <strong className="text-text font-mono">{d?.python ?? '—'}</strong> }} /></span>
            <span><Trans i18nKey="pages.performanceTab.working_directory_row" components={{ value: <strong className="text-text font-mono text-[11px] break-all">{d?.cwd ?? '—'}</strong> }} /></span>
          </div>
        </div>
      </div>
    </Card>
  )
}

/* ── Session-storage entry row (Disk pane only) ── */

/**
 * One quiet line with a figure and an arrow — the pattern already used on the
 * Skills page. It fetches the report itself rather than lifting it into the
 * plane, so nothing is requested until someone is actually looking at Disk.
 */
function StorageEntryRow({ onOpen }: { onOpen: () => void }) {
  const { data } = useQuery<SessionStorageReport>({
    queryKey: ['session-storage'],
    queryFn: api.sessionStorage,
    refetchOnWindowFocus: false,
    staleTime: 60_000,
  })

  return (
    <button
      type="button"
      onClick={onOpen}
      className="w-full text-left rounded-md border border-border bg-card hover:border-border-strong hover:bg-bg-hover transition-all px-3 py-2.5 flex items-center gap-3"
    >
      <div className="min-w-0 flex-1">
        <div className="text-[12.5px] font-semibold text-text-strong">
          {i18nT('pages.performanceTab.session_storage')}
        </div>
        <div className="text-[11px] text-muted mt-0.5">
          {data
            ? i18nT('pages.performanceTab.session_storage_detail', {
                count: data.total_sessions,
                sessions: fmtNumber(data.total_sessions),
                reclaimable: fmtBytes(data.reclaimable_bytes),
              })
            : i18nT('pages.performanceTab.session_storage_measuring')}
        </div>
      </div>
      {data && (
        <span className="text-[12px] text-text font-mono tabular-nums">{fmtBytes(data.total_bytes)}</span>
      )}
      <ChevronRight className="w-4 h-4 text-muted shrink-0" />
    </button>
  )
}

/* ── Mini sparkline for the left rail tiles ── */

/* ── Traces are CSS clip-path polygons, NOT inline SVG ──────────────────────
 * `use-lucide-icons` in code-review.yml is a BLOCKING gate that greps ADDED
 * lines for an inline svg tag carrying a viewBox attribute, exempting only
 * brand assets (KiroGhost, *Logo, *Ghost). An SVG polyline here fails CI, so
 * the trace is drawn by clipping a filled div. Coordinates are percentages,
 * which is what lets these scale with the container without measuring it.
 *
 * Do not spell that tag-and-attribute pair out on one line anywhere in this
 * file, comments included: the gate is a plain grep and cannot tell prose
 * about the rule from a violation of it. */

/** Vertices as `x% y%` pairs across a 0–100 box; y is inverted for screen space. */
function vertices(values: number[], max: number): { x: number; y: number }[] {
  const lastX = values.length - 1
  return values.map((v, i) => ({
    x: lastX === 0 ? 0 : (i / lastX) * 100,
    y: 100 - Math.min(100, (v / max) * 100),
  }))
}

/** Filled region under the trace.
 *
 * Returns the style OBJECT, not a bare clip-path string. Two reasons, and the
 * second is load-bearing: a bare string can be dropped into any attribute, and
 * the `unitLiterals` gate recognises CSS context by the shape of the code —
 * "an object property whose key is a CSS property". Building `${n}%` inside a
 * function that returns a plain string reads to that gate as user-visible copy
 * that should have gone through `fmtPercent`, and it fails the build. Naming
 * `clipPath` here is what makes the CSS intent visible at the construction
 * site instead of only at the call site. */
function areaStyle(pts: { x: number; y: number }[]): CSSProperties {
  const closed = [{ x: 0, y: 100 }, ...pts, { x: 100, y: 100 }]
  return {
    clipPath: `polygon(${closed.map(p => `${p.x.toFixed(2)}% ${p.y.toFixed(2)}%`).join(', ')})`,
  }
}

/**
 * The trace itself, as a band of constant PIXEL thickness: forward along the
 * top edge, back along the bottom. `calc(y% ± half)` is what keeps the line the
 * same weight in a 16px rail and a 240px graph — a purely percentage-based band
 * would grow with the container, which is the same distortion an SVG stroke
 * suffers under `preserveAspectRatio: none`.
 */
function strokeStyle(pts: { x: number; y: number }[], weightPx: number): CSSProperties {
  const half = (weightPx / 2).toFixed(2)
  const fwd = pts.map(p => `${p.x.toFixed(2)}% calc(${p.y.toFixed(2)}% - ${half}px)`)
  const back = [...pts].reverse().map(p => `${p.x.toFixed(2)}% calc(${p.y.toFixed(2)}% + ${half}px)`)
  return { clipPath: `polygon(${[...fwd, ...back].join(', ')})` }
}

function MiniSparkline({ history, resource }: { history: HistoryPoint[]; resource: Resource }) {
  if (history.length < 2) return null
  const values = history.map(pt => graphValue(pt, resource))
  const max = resource === 'network' ? Math.max(...values, 1) : 100
  const pts = vertices(values, max)

  return (
    <div className="relative w-full h-4 mt-1.5" aria-hidden="true">
      <div
        className="absolute inset-0 bg-accent/55"
        style={strokeStyle(pts, 1.25)}
      />
    </div>
  )
}

/* ── Large graph (line + area, matching Task Manager's trace) ── */

function LargeGraph({ history, resource }: { history: HistoryPoint[]; resource: Resource }) {
  if (history.length < 2) {
    return (
      <div className="flex items-center justify-center h-full text-[11.5px] text-muted">
        {i18nT('pages.performanceTab.collecting_samples')}
      </div>
    )
  }

  const values = history.map(pt => graphValue(pt, resource))
  const max = resource === 'network' ? Math.max(...values, 1) : 100
  const pts = vertices(values, max)
  // Network is the only self-scaled trace, so idle chatter would otherwise fill
  // the frame and read as a crisis. Naming the full-scale value and the window
  // is what lets a viewer tell 3 KB/s from 3 MB/s at the same trace height.
  const caption =
    resource === 'network'
      ? i18nT('pages.performanceTab.graph_scale_network', {
          max: fmtSpeed(max),
          seconds: fmtUnit(values.length * SAMPLE_INTERVAL_S, 'second'),
        })
      : i18nT('pages.performanceTab.graph_scale_percent', {
          seconds: fmtUnit(values.length * SAMPLE_INTERVAL_S, 'second'),
        })

  return (
    <div className="absolute inset-0 flex flex-col">
      <div className="flex-1 min-h-0 px-1 pt-1">
        <div className="relative w-full h-full" role="img" aria-label={caption}>
          <div
            className="absolute inset-0 bg-accent/15"
            style={areaStyle(pts)}
          />
          <div
            className="absolute inset-0 bg-accent"
            style={strokeStyle(pts, 1.5)}
          />
        </div>
      </div>
      <div className="px-1 pb-0.5 text-[10px] text-muted tabular-nums">{caption}</div>
    </div>
  )
}

/* ── Subtitle (static facts about the selected resource) ── */

function ResourceSubtitle({ d, resource }: { d: SystemData | null; resource: Resource }) {
  if (!d) return <>{'—'}</>
  // One interpolated string per resource rather than a label glued onto a
  // number: word order after a quantity is not the same in every language, and
  // a fragment translated alone has no grammatical context to translate into.
  switch (resource) {
    case 'cpu':
      return (
        <>
          {i18nT('pages.performanceTab.cpu_subtitle', { arch: d.arch, count: fmtNumber(d.cpu_count) })}
        </>
      )
    case 'memory':
      return (
        <>
          {i18nT('pages.performanceTab.memory_subtitle', {
            size: isMetricNumber(d.mem_total_gb)
              ? fmtUnit(d.mem_total_gb, 'gigabyte', { maximumFractionDigits: 1 })
              : '—',
          })}
        </>
      )
    case 'disk':
      return (
        <>
          {i18nT('pages.performanceTab.disk_subtitle', {
            size: isMetricNumber(d.disk_total_gb)
              ? fmtUnit(d.disk_total_gb, 'gigabyte', { maximumFractionDigits: 0 })
              : '—',
          })}
        </>
      )
    case 'network':
      return <>{d.ip}</>
  }
}

/* ── Per-resource stats ── */

function ResourceStats({ d, resource }: { d: SystemData | null; resource: Resource }) {
  if (!d) return null
  switch (resource) {
    case 'cpu':
      return (
        <>
          <Stat label={i18nT('pages.performanceTab.utilization')} value={isMetricNumber(d.cpu_pct) ? fmtPercent(d.cpu_pct / 100) : '—'} />
          <Stat label={i18nT('pages.performanceTab.gateway_cpu')} value={fmtPercent(d.proc_cpu_pct / 100)} />
          <Stat label={i18nT('pages.performanceTab.cores')} value={fmtNumber(d.cpu_count)} />
          <Stat label={i18nT('pages.performanceTab.load_1m')} value={fmtNumber(d.load_1m, { maximumFractionDigits: 2 })} />
          <Stat label={i18nT('pages.performanceTab.load_5m')} value={fmtNumber(d.load_5m, { maximumFractionDigits: 2 })} />
          <Stat label={i18nT('pages.performanceTab.load_15m')} value={fmtNumber(d.load_15m, { maximumFractionDigits: 2 })} />
          <Stat label={i18nT('pages.performanceTab.threads')} value={fmtNumber(d.thread_count)} />
          <Stat label={i18nT('pages.performanceTab.processes_mcp')} value={fmtNumber(d.mcp_total ?? 0)} />
          {d.mcp_processes && (
            <>
              <Stat label={i18nT('pages.performanceTab.sandbox_procs')} value={fmtNumber(d.mcp_processes.sandbox)} />
              <Stat label={i18nT('pages.performanceTab.kiro_cli_procs')} value={fmtNumber(d.mcp_processes.kiro_cli)} />
              <Stat label={i18nT('pages.performanceTab.builder_mcp_procs')} value={fmtNumber(d.mcp_processes.builder_mcp)} />
            </>
          )}
          {/* child_processes excluded: reads /proc/<pid>/task (threads), contradicts thread_count */}
        </>
      )
    case 'memory':
      return (
        <>
          <Stat label={i18nT('pages.performanceTab.total')} value={isMetricNumber(d.mem_total_gb) ? fmtUnit(d.mem_total_gb, 'gigabyte', { maximumFractionDigits: 1 }) : '—'} />
          <Stat label={i18nT('pages.performanceTab.used')} value={isMetricNumber(d.mem_used_gb) ? fmtUnit(d.mem_used_gb, 'gigabyte', { maximumFractionDigits: 1 }) : '—'} />
          <Stat label={i18nT('pages.performanceTab.free')} value={isMetricNumber(d.mem_free_gb) ? fmtUnit(d.mem_free_gb, 'gigabyte', { maximumFractionDigits: 1 }) : '—'} />
          <Stat label={i18nT('pages.performanceTab.gateway_rss')} value={fmtUnit(d.proc_mem_mb, 'megabyte', { maximumFractionDigits: 0 })} />
        </>
      )
    case 'disk':
      return (
        <>
          <Stat label={i18nT('pages.performanceTab.total')} value={isMetricNumber(d.disk_total_gb) ? fmtUnit(d.disk_total_gb, 'gigabyte', { maximumFractionDigits: 0 }) : '—'} />
          <Stat label={i18nT('pages.performanceTab.free')} value={isMetricNumber(d.disk_free_gb) ? fmtUnit(d.disk_free_gb, 'gigabyte', { maximumFractionDigits: 0 }) : '—'} />
          <Stat
            label={i18nT('pages.performanceTab.used_pct')}
            value={
              isMetricNumber(d.disk_total_gb) && d.disk_total_gb > 0 && isMetricNumber(d.disk_free_gb)
                ? fmtPercent((d.disk_total_gb - d.disk_free_gb) / d.disk_total_gb)
                : '—'
            }
          />
        </>
      )
    case 'network':
      return (
        <>
          {/* One wrapping row instead of three fixed grid cells: an IP plus a
              four-digit MB/s rate overflowed their cells and ran together. */}
          <div className="col-span-full flex flex-wrap gap-x-8 gap-y-1">
            <Stat label={i18nT('pages.performanceTab.ip_address')} value={d.ip} />
            <Stat label={i18nT('pages.performanceTab.download')} value={fmtSpeed(d.net_rx_kbs)} />
            <Stat label={i18nT('pages.performanceTab.upload')} value={fmtSpeed(d.net_tx_kbs)} />
          </div>
          {d.net_limits && <NetLimitsStats limits={d.net_limits} />}
        </>
      )
  }
}

/* ── EC2 network limits (ENA allowance counters) ── */

const NET_LIMIT_KEYS: NetLimitKey[] = ['bw_in', 'bw_out', 'pps', 'conntrack', 'linklocal']

function netLimitLabel(key: NetLimitKey): string {
  switch (key) {
    case 'bw_in': return i18nT('pages.performanceTab.net_limit_bw_in')
    case 'bw_out': return i18nT('pages.performanceTab.net_limit_bw_out')
    case 'pps': return i18nT('pages.performanceTab.net_limit_pps')
    case 'conntrack': return i18nT('pages.performanceTab.net_limit_conntrack')
    case 'linklocal': return i18nT('pages.performanceTab.net_limit_linklocal')
  }
}

/** One limit's throttled-packet count: over the last interval (`delta`) or
 *  since the first reading (`since_start`). */
function netLimitCount(limits: NetLimits, key: NetLimitKey, span: 'delta' | 'since_start'): number | undefined {
  return limits[`${key}_${span}`]
}

/** The first reading's time: the time alone on the viewer's current local day,
 *  with the date otherwise, so a total that began yesterday never reads like
 *  one that began this morning. */
function netLimitsSince(epochMs: number): string {
  return new Date(epochMs).toDateString() === new Date().toDateString() ? fmtTime(epochMs) : fmtDateTime(epochMs)
}

/** Packets EC2 throttled per limit: over the interval the server measured
 *  (`window_s`: about 10 s while something polls, longer after a gap), and
 *  since the first reading. Throughput alone cannot show this -- an instance
 *  can hit its packets-per-second or connection limit at modest kB/s. */
function NetLimitsStats({ limits }: { limits: NetLimits }) {
  const secs = fmtNumber(Math.round(limits.window_s))
  const since = netLimitsSince(limits.since_epoch * 1000)
  const present = NET_LIMIT_KEYS.filter((k) => isMetricNumber(netLimitCount(limits, k, 'since_start')))
  if (present.length === 0) return null
  const now = present.filter((k) => (netLimitCount(limits, k, 'delta') ?? 0) > 0)
  const earlier = present.filter((k) => (netLimitCount(limits, k, 'since_start') ?? 0) > 0)
  const status = now.length > 0
    ? { cls: 'text-danger', text: i18nT('pages.performanceTab.net_limits_hit_now', { secs, limits: now.map(netLimitLabel).join(', ') }) }
    : earlier.length > 0
      ? { cls: 'text-warn', text: i18nT('pages.performanceTab.net_limits_hit_earlier', { secs, limits: earlier.map(netLimitLabel).join(', ') }) }
      : { cls: 'text-muted', text: i18nT('pages.performanceTab.net_limits_ok', { time: since }) }
  // Own full-width table, not grid Stats: the 3-column stats grid squeezed
  // "356,190 now · 8,891,189 total" onto two or three lines. Narrow-first: the
  // numbers stay on one line while the labels and headers wrap (tighter
  // gutters below `sm:`), and whatever still does not fit at 320px scrolls
  // inside the table's own box instead of running out of the Network panel.
  const num = 'py-1 pl-2 sm:pl-4 text-right align-top font-mono tabular-nums whitespace-nowrap'
  const rowLabel = 'py-1 pr-1 text-left align-top text-[11.5px] font-normal text-muted break-words'
  const colHead = 'py-1 pl-2 sm:pl-4 text-right align-bottom font-normal'
  return (
    <div className="col-span-full min-w-0 border-t border-border pt-2 mt-1" data-testid="net-limits">
      <div className="text-[11.5px] font-medium text-text-strong break-words">
        {i18nT('pages.performanceTab.net_limits_heading', { iface: limits.iface })}
      </div>
      <div className={`text-[11.5px] mt-0.5 break-words ${status.cls}`} data-testid="net-limits-status">{status.text}</div>
      <div className="mt-1.5 max-w-[520px] overflow-x-auto" data-testid="net-limits-table">
      <table className="w-full text-[12.5px]">
        <thead>
          <tr className="text-[11px] text-muted">
            <td className="py-1" aria-hidden="true" />
            <th scope="col" className={colHead}>{i18nT('pages.performanceTab.net_limit_now', { secs })}</th>
            <th scope="col" className={colHead}>{i18nT('pages.performanceTab.net_limit_total', { time: since })}</th>
          </tr>
        </thead>
        <tbody>
          {present.map((k) => {
            const nowV = netLimitCount(limits, k, 'delta') ?? 0
            const totalV = netLimitCount(limits, k, 'since_start') ?? 0
            return (
              <tr key={k} data-testid={`net-limit-${k}`}>
                <th scope="row" className={rowLabel}>{netLimitLabel(k)}</th>
                <td className={`${num} ${nowV > 0 ? 'text-danger' : 'text-text-strong'}`}>{fmtNumber(nowV)}</td>
                <td className={`${num} ${totalV > 0 ? 'text-warn' : 'text-text-strong'}`}>{fmtNumber(totalV)}</td>
              </tr>
            )
          })}
          {isMetricNumber(limits.conntrack_available) && (
            <tr data-testid="net-limit-conntrack-available">
              <th scope="row" className={rowLabel}>
                {i18nT('pages.performanceTab.net_limit_conntrack_available')}
              </th>
              <td colSpan={2} className={`${num} text-text-strong`}>{fmtNumber(limits.conntrack_available)}</td>
            </tr>
          )}
        </tbody>
      </table>
      </div>
    </div>
  )
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-baseline justify-between gap-2 py-1">
      <span className="text-[11.5px] text-muted whitespace-nowrap">{label}</span>
      <span className="text-[12.5px] font-mono tabular-nums text-text-strong whitespace-nowrap">{value}</span>
    </div>
  )
}
