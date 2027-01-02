/**
 * The memory list's controls and rows: the kind pills, the sort menu, the
 * filter panel with live counts, the active-filter chips and one record row.
 */
import { useLanguageGeneration } from '../../../i18n/useLanguageGeneration'
import { memo, useCallback, useDeferredValue, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type ComponentProps, type CSSProperties, type ReactNode } from 'react'
import InfoTip from '../../../components/InfoTip'
import TruncatedText from '../../../components/TruncatedText'
import { useTranslation } from 'react-i18next'
import { AlertTriangle, ArrowDownUp, Check, ChevronDown, Folder, History, Mail, MoreHorizontal, Plus, Search, Sparkles, X } from 'lucide-react'
import { Badge, Btn, IconButton, Input, PanelSectionHeader, Slider } from '../../../components/ui'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuSeparator, DropdownMenuTrigger } from '../../../components/ui/dropdown-menu'
import { compareText, fmtDateTimeNumeric, fmtNumber, fmtDate } from '../../../i18n/format'
import type { MemoryRecord, MemoryRecordFacetGroup, MemoryRecordFacets, MemoryRecordFilters, MemoryRecordSort } from '../../../types/memoryEditing'
import { MEMORY_RECORD_ICONS, MEMORY_RECORD_LABELS, memoryRecordBody } from '../memoryRecordParts'
import { rangeLabel } from './MemoryDateRange'
import { useIsMobile } from '../../../hooks/useIsMobile'
import { sourceTip } from './memoryTypeTips'
import type { DateRange } from './memoryDateRanges'
import { FACET_GROUPS, GROUP_KINDS, SCOPE_UNUSABLE, STRENGTH_STATES, effectiveSort, facetLabel, fmtScore, sourceGroup, lessonFacts, recordTags, recordTitle, type KindTab, type ListView, type SearchMode } from './memoryListView'
import type { MemoryStoreDecay } from '../../../types/memoryEditing'
import { StoreFadeChart, StrengthChip } from './MemoryStrength'
import { KindPills, PILL_ON } from './KindPills'

export { KindPills, PILL_ON }

const SORT_KEYS: Record<MemoryRecordSort, string> = { updated: 'memoryPage.field_updated', created: 'memoryPage.field_created', confidence: 'memoryPage.facet_confidence', importance: 'memoryPage.facet_importance', strength: 'memoryPage.strength', key: 'memoryPage.sort_key', match: 'memoryPage.sort_match' }
// The sort button's label: one sentence per field, so the field and its direction translate together.
const SORT_LABEL_KEYS: Record<Exclude<MemoryRecordSort, 'match'>, string> = { updated: 'memoryPage.sort_by_updated', created: 'memoryPage.sort_by_created', confidence: 'memoryPage.sort_by_confidence', importance: 'memoryPage.sort_by_importance', strength: 'memoryPage.sort_by_strength', key: 'memoryPage.sort_by_key' }
const ORDER_KEYS: Record<MemoryRecordSort, [string, string]> = {
  updated: ['memoryPage.order_newest', 'memoryPage.order_oldest'], created: ['memoryPage.order_newest', 'memoryPage.order_oldest'],
  confidence: ['memoryPage.order_highest', 'memoryPage.order_lowest'], importance: ['memoryPage.order_highest', 'memoryPage.order_lowest'],
  strength: ['memoryPage.order_highest', 'memoryPage.order_lowest'],
  key: ['memoryPage.order_z_a', 'memoryPage.order_a_z'], match: ['memoryPage.order_highest', 'memoryPage.order_lowest'],
}
const GROUP_KEYS: Record<MemoryRecordFacetGroup, string> = {
  category: 'pages.overview.memoryTab.category', applies: 'memoryPage.facet_applies', scope: 'pages.overview.memoryTab.scope', tag: 'memoryPage.facet_tags', source: 'pages.overview.memoryTab.source',
  surface: 'memoryV2.group_surface', crew: 'memoryV2.group_crew', strength: 'memoryPage.strength',
}
// A group heading names the kind it filters while the All pill shows every kind.
const GROUP_KIND_KEYS: Partial<Record<MemoryRecordFacetGroup, string>> = { category: 'memoryPage.for_lessons', applies: 'memoryPage.for_lessons', scope: 'memoryPage.for_lessons', tag: 'memoryPage.for_experiences', strength: 'memoryPage.for_experiences' }
// What a strength band means; Strong needs no tip.
const STRENGTH_TIPS: Record<string, string> = { fading: 'memoryPage.strength_tip_fading', faded: 'memoryPage.strength_tip_faded' }
// Each kind's icon colour, so facts, lessons and experiences read apart at a glance.
const KIND_TONE: Record<MemoryRecord['kind'], string> = { fact: 'text-info-text', directive: 'text-accent', episode: 'text-ok-text' }
// An open or picked row: an 8% accent tint (mock S2).
export const ROW_PICKED = 'bg-[color-mix(in_srgb,var(--accent)_8%,transparent)]'
// The lesson a "Lesson saved" link lands on: the saved tint and a bar on its left edge.
export const ROW_SAVED = 'bg-[color-mix(in_srgb,var(--ok-subtle)_55%,transparent)] shadow-[inset_3px_0_0_var(--ok)]'
const CHIP = 'inline-flex h-[22px] max-w-full items-center gap-1 whitespace-nowrap rounded-full text-[12px] leading-none'
// Red only below the review line; every other score is a plain number.
const REVIEW_LINE = 0.5
export { fmtScore }
const SCORE_KEYS = { confidence: 'memoryPage.confidence_value', importance: 'memoryPage.importance_value', match: 'memoryPage.match_value' } as const

/** The sort menu with its direction, and a one-press Reverse beside it. */
export function SortControl({ view, onChange, decays = false }: { view: ListView; onChange: (sort: MemoryRecordSort, order: 'asc' | 'desc') => void
  /** The store fades experiences, so Strength is a sort. */
  decays?: boolean }) {
  const { t } = useTranslation()
  const sort = effectiveSort(view)
  const sorts: [MemoryRecordSort, string?][] = [
    ...(view.q ? [['match'] as [MemoryRecordSort]] : []),
    ['updated'], ['created'],
    ...(view.kind !== 'episode' ? [['confidence', view.kind === 'all' ? 'memoryPage.sort_hint_confidence' : undefined] as [MemoryRecordSort, string?]] : []),
    ...(view.kind === 'all' || view.kind === 'episode' ? [['importance', view.kind === 'all' ? 'memoryPage.sort_hint_importance' : undefined] as [MemoryRecordSort, string?]] : []),
    ...(decays && (view.kind === 'all' || view.kind === 'episode') ? [['strength', view.kind === 'all' ? 'memoryPage.sort_hint_importance' : undefined] as [MemoryRecordSort, string?]] : []),
    ['key'],
  ]
  const [desc, asc] = ORDER_KEYS[sort]
  const label = sort === 'match' ? t('memoryPage.sort_by_value', { value: t(SORT_KEYS.match) }) : t(SORT_LABEL_KEYS[sort], { order: t(view.order === 'desc' ? desc : asc) })
  return <div className="flex min-h-11 shrink-0 overflow-hidden rounded-lg border border-border sm:min-h-10">
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button type="button" className="flex min-w-0 flex-1 items-center gap-1.5 whitespace-nowrap px-3 text-[13px] text-text focus-ring">
          <span className="min-w-0 truncate">{label}</span><ChevronDown className="lucide-inline ml-auto text-muted" aria-hidden="true" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-64">
        <DropdownMenuRadioGroup value={sort} onValueChange={value => onChange(value as MemoryRecordSort, value === 'key' ? 'asc' : view.order)}>
          {sorts.map(([key, hint]) => <DropdownMenuRadioItem key={key} value={key}><span className="flex-1">{t(SORT_KEYS[key])}</span>{hint && <span className="text-[12px] text-muted">{t(hint)}</span>}</DropdownMenuRadioItem>)}
        </DropdownMenuRadioGroup>
        {sort !== 'match' && <><DropdownMenuSeparator /><DropdownMenuRadioGroup value={view.order} onValueChange={value => onChange(sort, value as 'asc' | 'desc')}>
          <DropdownMenuRadioItem value="desc">{t(desc)}</DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="asc">{t(asc)}</DropdownMenuRadioItem>
        </DropdownMenuRadioGroup></>}
      </DropdownMenuContent>
    </DropdownMenu>
    {sort !== 'match' && <button type="button" aria-label={t('memoryPage.reverse_order')} title={t('memoryPage.reverse_order')} onClick={() => onChange(sort, view.order === 'desc' ? 'asc' : 'desc')} className="flex w-11 items-center justify-center border-l border-border text-muted focus-ring sm:w-9"><ArrowDownUp className="lucide-inline" aria-hidden="true" /></button>}
  </div>
}

/** One rail value: its checkbox, label and count. A `hint` adds a (?) after the
 *  label that explains it; the (?) sits outside the label, so pressing it, by
 *  mouse, key or touch, opens the tip and never ticks the box. */
// The (?) does not change with the count, so a recount leaves it alone.
const FacetTip = memo(function FacetTip(props: ComponentProps<typeof InfoTip>) {
  useLanguageGeneration()
  return <InfoTip {...props} />
})

// Memoized: a facet recount re-renders only the rows whose count or tick changed,
// when the caller passes a stable `onToggle` (FilterPanel does).
export const FacetCheck = memo(function FacetCheck({ label, count, on, warn, hint, tipReady = true, onToggle }: { label: string; count: number; on: boolean; warn?: boolean; hint?: string
  /** False on the frames that first mount the row: the (?) keeps its place and mounts after paint. */
  tipReady?: boolean; onToggle: () => void }) {
  useLanguageGeneration()
  const id = useId()
  return <div data-facet-row className="grid min-h-11 items-center gap-x-2 text-[13px] text-text sm:min-h-8" style={{ gridTemplateColumns: `16px minmax(0,1fr)${hint ? ' auto' : ''} 48px` }}>
    <input id={id} type="checkbox" aria-label={label} className="h-4 w-4 cursor-pointer accent-accent" checked={on} onChange={onToggle} />
    <label htmlFor={id} className={`cursor-pointer break-words py-1 [overflow-wrap:anywhere] ${warn ? 'text-warn-text' : ''}`}>{label}</label>
    {hint && (tipReady ? <FacetTip text={hint} /> : <span className="h-4 w-4" aria-hidden="true" />)}
    <label htmlFor={id} className="cursor-pointer text-right text-[12px] tabular-nums text-muted">{fmtNumber(count)}</label>
  </div>
})

/** A rail group's values, at most 16 rows high; past that the group scrolls, with a
 *  fade and a hint at its foot until the last row is in view. */
export function GroupScroll({ capped, fade = 'from-bg', children }: { capped: boolean; /** The colour behind it. */ fade?: string; children: ReactNode }) {
  const { t } = useTranslation()
  const ref = useRef<HTMLDivElement>(null)
  const [more, setMore] = useState(false)
  const check = useCallback(() => {
    const box = ref.current
    setMore(!!box && box.scrollHeight - box.scrollTop - box.clientHeight > 1)
  }, [])
  // After every render: the values or their count may have changed the height.
  useLayoutEffect(check)
  if (!capped) return <>{children}</>
  // The fade sits over the last rows; the hint has a row of its own below them.
  return <div>
    <div className="relative">
      <div ref={ref} onScroll={check} data-scroll="y" className="max-h-[32rem] overflow-y-auto overscroll-contain" data-testid="facet-group-scroll">{children}</div>
      {more && <div aria-hidden="true" className={`pointer-events-none absolute inset-x-0 bottom-0 h-10 bg-gradient-to-t ${fade} to-transparent`} />}
    </div>
    {more && <p aria-hidden="true" className="pt-0.5 text-right text-[11px] leading-4 text-muted" data-testid="facet-group-more">{t('memoryPage.scroll_more')}</p>}
  </div>
}

/** How long a confidence slider rests before the list reloads: the search box's delay. */
export const RANGE_SETTLE_MS = 250

/** A slider that shows each step at once but reports only the value it rests on,
 *  so a drag or a run of arrow keys reloads the list once. A value still pending
 *  when the sheet closes is reported then. */
function SettledSlider({ value, onSettle, resetKey, ...rest }: Omit<ComponentProps<typeof Slider>, 'onChange'> & { onSettle: (value: number) => void; resetKey?: number }) {
  const [draft, setDraft] = useState<number | null>(null)
  const pending = useRef<number | null>(null)
  // The range was cleared (Clear all, its chip): a value still pending is dropped, not applied after.
  const [seenReset, setSeenReset] = useState(resetKey)
  if (seenReset !== resetKey) { setSeenReset(resetKey); pending.current = null; setDraft(null) }
  const settle = useRef(onSettle)
  settle.current = onSettle
  useEffect(() => {
    if (draft === null) return
    const timer = setTimeout(() => { pending.current = null; settle.current(draft); setDraft(null) }, RANGE_SETTLE_MS)
    return () => clearTimeout(timer)
  }, [draft])
  useEffect(() => () => { if (pending.current !== null) settle.current(pending.current) }, [])
  return <Slider {...rest} value={draft ?? value} onChange={next => { pending.current = next; setDraft(next) }} />
}

// Rendering time a growing list may take per frame, leaving the rest of the
// 16.7 ms frame for style, layout and paint.
const FRAME_BUDGET_MS = 6
// Whole-frame time a batch may take with its style, layout and paint.
const FRAME_TOTAL_MS = 12

/** For a list that mounts over several frames: how many items the next frame
 *  may add, from what the last batch cost to render and commit. */
export function useFrameBudget() {
  const cost = useRef({ start: 0, added: 0, perItem: 1, floor: 0.05, firstAt: 0, firstAdded: 0, calibrated: false })
  // Timed from this render, not from the frame callback: the render itself can
  // run a task later, after the browser has painted that frame.
  if (cost.current.added && !cost.current.start) cost.current.start = performance.now()
  useLayoutEffect(() => {
    const last = cost.current
    if (!last.added) return
    if (last.start) last.perItem = Math.max(last.floor, (performance.now() - last.start) / last.added)
    last.added = 0
    last.start = 0
  })
  // `frameTime` is the animation-frame timestamp. The first batch is also timed
  // by the real gap to the next frame, which includes style, layout and paint,
  // and the per-item cost is raised once to fit that. One check, not a loop.
  return useCallback((frameTime: number) => {
    const last = cost.current
    if (last.firstAt && !last.calibrated) {
      last.calibrated = true
      // The whole gap, frame baseline included, so a busy device mounts less; at least two items a frame.
      const perFrameItem = (frameTime - last.firstAt) / last.firstAdded
      last.floor = Math.min(FRAME_BUDGET_MS / 2, Math.max(0.05, perFrameItem * FRAME_BUDGET_MS / FRAME_TOTAL_MS))
      last.perItem = Math.max(last.perItem, last.floor)
    }
    const add = Math.max(1, Math.floor(FRAME_BUDGET_MS / last.perItem))
    if (!last.firstAt) { last.firstAt = frameTime; last.firstAdded = add }
    last.added = add
    return add
  }, [])
}

/** The filter groups with live counts from `facets=1`, and the confidence range.
 *  A box at the top narrows every group's values by label. */
/** Memoized: it renders again only when its view, counts or handlers change, and a
 *  confidence change re-renders the sliders while the value groups below keep theirs. */
export const FilterPanel = memo(function FilterPanel({ view, facets, decay, trailing, capped = false, bot, onToggle, onRange, rangeReset }: {
  view: ListView; facets?: MemoryRecordFacets
  /** The store's fade rates, drawn above the Strength values; a store that does not fade has none. */
  decay?: MemoryStoreDecay
  /** The bot this store belongs to, named in the (?) tips. */
  bot?: string
  /** A control at the end of the search row (the wide rail's hide button). */
  trailing?: ReactNode
  /** The wide rail: each group scrolls inside 16 rows. */
  capped?: boolean
  onToggle: (group: MemoryRecordFacetGroup, value: string) => void
  /** Each Clear all or chip removal changes it, dropping a slider value still settling. */
  rangeReset?: number
  /** Clamps the bound to the other one as it is when applied (setConfidenceBound). */
  onRange: (bound: 'conf_min' | 'conf_max', value: number | undefined) => void
}) {
  // The value search matches translated labels, so a language change filters again.
  const language = useLanguageGeneration()
  const { t } = useTranslation()
  const [find, setFind] = useState('')
  const needle = find.trim().toLocaleLowerCase()
  // One stable handler per value, calling the latest onToggle, so a recount
  // leaves the memoized rows whose count did not change alone.
  const toggleRef = useRef(onToggle)
  useLayoutEffect(() => { toggleRef.current = onToggle })
  const [handlers] = useState(() => new Map<string, () => void>())
  const handler = useCallback((group: MemoryRecordFacetGroup, value: string) => {
    const key = JSON.stringify([group, value])
    let toggle = handlers.get(key)
    if (!toggle) { toggle = () => toggleRef.current(group, value); handlers.set(key, toggle) }
    return toggle
  }, [handlers])
  // The sheet mounts with no value rows, then a frame budget of them each frame
  // from the next one, so opening it never lays out the values in its first frame.
  const [budget, setBudget] = useState(capped ? Infinity : 0)
  const nextBatch = useFrameBudget()
  // The two sliders hold most of the sheet's first elements (a tick per step), so
  // they mount in the frame after the sheet opens, and the value rows after them.
  const [slidersIn, setSlidersIn] = useState(capped)
  useEffect(() => {
    if (slidersIn) return
    const frame = requestAnimationFrame(() => setSlidersIn(true))
    return () => cancelAnimationFrame(frame)
  }, [slidersIn])
  // New counts render at transition priority, between frames: most values'
  // counts change on every filter change, and the ticks must not wait for them.
  const counted = useDeferredValue(facets)
  const low = view.filters.conf_min ?? 0
  const high = view.filters.conf_max ?? 1
  // Sorting every group's values is the panel's main cost; each frame that
  // mounts more rows reuses it.
  // The groups read the ticked values only, so a confidence change leaves them as they are.
  const { kind } = view
  const facetKey = JSON.stringify(Object.entries(view.filters).filter(([key]) => key !== 'conf_min' && key !== 'conf_max'))
  const filters = useMemo(() => Object.fromEntries(JSON.parse(facetKey)) as MemoryRecordFilters, [facetKey])
  const shown = useMemo(() => FACET_GROUPS.filter(group => kind === 'all' || GROUP_KINDS[group].includes(kind)).map(group => {
    const view = { filters }
    const counts = counted?.[group] || {}
    const ticked = view.filters[group] || []
    // A ticked value stays listed even when the other filters leave it no rows.
    const values = [...new Set([...Object.keys(counts).filter(value => counts[value] > 0), ...ticked])]
      .filter(value => !needle || facetLabel(group, value).toLocaleLowerCase().includes(needle))
      .sort(group === 'strength'
        // Bands keep their own order, strongest first.
        ? (a, b) => STRENGTH_STATES.indexOf(a as never) - STRENGTH_STATES.indexOf(b as never)
        : (a, b) => Number(ticked.includes(b)) - Number(ticked.includes(a)) || (counts[b] || 0) - (counts[a] || 0) || compareText(a, b))
    return { group, counts, ticked, values }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- facetLabel reads the catalog of `language`
  }).filter(item => item.values.length), [counted, kind, filters, needle, language])
  const rowCount = shown.reduce((sum, item) => sum + item.values.length, 0)
  // The (?) tips mount once every row is in and has painted, not in the frames that lay the rows out.
  const [tipsReady, setTipsReady] = useState(capped)
  const allMounted = budget >= rowCount
  useEffect(() => {
    if (tipsReady || !allMounted) return
    const frame = requestAnimationFrame(() => setTipsReady(true))
    return () => cancelAnimationFrame(frame)
  }, [tipsReady, allMounted])
  useEffect(() => {
    if (!slidersIn || budget >= rowCount) return
    const frame = requestAnimationFrame(time => { const add = nextBatch(time); setBudget(old => old + add) })
    return () => cancelAnimationFrame(frame)
  }, [slidersIn, budget, rowCount, nextBatch])
  const mounted = useMemo(() => {
    let left = budget
    return shown.map(item => { const values = item.values.slice(0, Math.max(0, left)); left -= values.length; return { ...item, values } }).filter(item => item.values.length)
  }, [shown, budget])
  // Layout and style contained: rows mounting into the panel do not restyle the page around it.
  return <div className="space-y-5 [contain:layout_style]">
    <div className="flex items-center">
      <div className="relative min-w-0 flex-1">
        <Search className="lucide-inline pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-muted" aria-hidden="true" />
        <Input type="search" className="min-h-11 w-full pl-9 sm:min-h-9" aria-label={t('memoryPage.search_filters')} placeholder={t('memoryPage.search_filters')} value={find} onChange={event => setFind(event.target.value)} />
      </div>
      {trailing}
    </div>
    {view.kind !== 'episode' && !needle && <section aria-label={t('memoryPage.facet_confidence')}>
      <PanelSectionHeader label={view.kind === 'all' ? t('memoryPage.for_facts_lessons', { group: t('memoryPage.facet_confidence') }) : t('memoryPage.facet_confidence')} />
      {slidersIn && <div className="space-y-3 pt-1">
        <SettledSlider label={t('memoryPage.conf_lowest')} showValue min={0} max={1} step={0.05} value={low} formatValue={fmtScore} resetKey={rangeReset} onSettle={value => onRange('conf_min', value)} />
        <SettledSlider label={t('memoryPage.conf_highest')} showValue min={0} max={1} step={0.05} value={high} formatValue={fmtScore} resetKey={rangeReset} onSettle={value => onRange('conf_max', value)} />
      </div>}
    </section>}
    {needle && !shown.length && <p role="status" className="text-[13px] text-muted">{t('memoryV2.no_matches')}</p>}
    <FacetGroups mounted={mounted} kind={kind} capped={capped} bot={bot} decay={decay} handler={handler} tipsReady={tipsReady} />
  </div>
})

type MountedGroup = { group: MemoryRecordFacetGroup; counts: Record<string, number>; ticked: string[]; values: string[] }

/** The value groups, apart from the sliders so a confidence change skips them. */
const FacetGroups = memo(function FacetGroups({ mounted, kind, capped, bot, decay, handler, tipsReady }: { mounted: MountedGroup[]; kind: KindTab; capped: boolean; bot?: string; decay?: MemoryStoreDecay; handler: (group: MemoryRecordFacetGroup, value: string) => () => void; tipsReady: boolean }) {
  useLanguageGeneration()
  const { t } = useTranslation()
  return <>{mounted.map(({ group, counts, ticked, values }) => {
    const heading = kind === 'all' && GROUP_KIND_KEYS[group] ? t(GROUP_KIND_KEYS[group]!, { group: t(GROUP_KEYS[group]) }) : t(GROUP_KEYS[group])
    return <section key={group} aria-label={heading}>
      <PanelSectionHeader label={heading} />
      {group === 'strength' && decay && <StoreFadeChart decay={decay} />}
      <GroupScroll capped={capped}>
        {values.map(value => <FacetCheck key={value} label={facetLabel(group, value)} hint={group === 'source' ? sourceTip(value, bot) : group === 'strength' && STRENGTH_TIPS[value] ? t(STRENGTH_TIPS[value]) : undefined} tipReady={tipsReady} count={counts[value] || 0} on={ticked.includes(value)} warn={group === 'scope' && value === SCOPE_UNUSABLE} onToggle={handler(group, value)} />)}
      </GroupScroll>
    </section>
  })}</>
})

/** One removable chip per ticked filter value, and Clear all. */
export const ActiveFilters = memo(function ActiveFilters({ filters, range, rangeField, onClearRange, onToggle, onRange, onClear, onClearRefs }: { filters: MemoryRecordFilters; onClearRefs?: () => void; onToggle: (group: MemoryRecordFacetGroup, value: string) => void; onRange: (bound: 'conf_min' | 'conf_max', value: undefined) => void; onClear: () => void
  /** The date range, and the time it filters on. */
  range?: DateRange; rangeField?: 'updated' | 'created'; onClearRange?: () => void }) {
  useLanguageGeneration()
  const { t } = useTranslation()
  const chips = FACET_GROUPS.flatMap(group => (filters[group] || []).map(value => ({ key: `${group}:${value}`, label: facetLabel(group, value), remove: () => onToggle(group, value) })))
  // A graph selection is one chip: removing it brings the whole list back.
  const picked = filters.box ? filters.box_count ?? 0 : filters.ref?.length ?? 0
  if ((filters.ref?.length || filters.box) && onClearRefs) chips.unshift({ key: 'ref', label: t('memoryPage.graph_selected', { count: picked, formatted: fmtNumber(picked) }), remove: onClearRefs })
  if (range && onClearRange) chips.unshift({ key: 'range', label: t('memoryPage.range_on_field', { field: t(rangeField === 'created' ? 'memoryPage.field_created' : 'memoryPage.field_updated'), range: rangeLabel(range) }), remove: onClearRange })
  if (filters.conf_min !== undefined || filters.conf_max !== undefined) chips.push({ key: 'conf', label: t('memoryPage.confidence_range', { low: fmtScore(filters.conf_min ?? 0), high: fmtScore(filters.conf_max ?? 1) }), remove: () => { onRange('conf_min', undefined); onRange('conf_max', undefined) } })
  if (!chips.length) return null
  return <div className="flex flex-wrap items-center gap-x-1 gap-y-0">
    {chips.map(chip => <button key={chip.key} type="button" aria-label={t('memoryPage.remove_filter', { value: chip.label })} onClick={chip.remove} className="flex min-h-11 items-center sm:min-h-8">
      <span className="inline-flex h-8 max-w-[240px] items-center gap-1.5 rounded-full border border-border bg-card pl-3 pr-2 text-[13px] text-text"><span className="truncate">{chip.label}</span><X className="lucide-inline shrink-0 text-muted" aria-hidden="true" /></span>
    </button>)}
    <Btn className="min-h-11 border-transparent sm:min-h-8" onClick={onClear}>{t('memoryPage.clear_all')}</Btn>
  </div>
})

export function ScoreChip({ value, label }: { value: number; label: 'confidence' | 'importance' | 'match' }) {
  const { t } = useTranslation()
  const low = label === 'confidence' && value < REVIEW_LINE
  const text = t(SCORE_KEYS[label], { value: fmtScore(value) })
  return <span className={`${CHIP} px-2 ${low ? 'bg-danger-subtle text-danger-text' : 'bg-bg-hover text-muted'}`}>{low && <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" />}<span className="tabular-nums">{text}</span></span>
}

/** The kind, and for a lesson its category: "Lesson · Tool". */
export function KindLabel({ row }: { row: MemoryRecord }) {
  const { t } = useTranslation()
  const Icon = MEMORY_RECORD_ICONS[row.kind]
  const kind = t(MEMORY_RECORD_LABELS[row.kind])
  return <><Icon className={`lucide-inline ${KIND_TONE[row.kind]}`} aria-hidden="true" />{row.kind === 'directive' ? t('memoryPage.lesson_category', { kind, category: facetLabel('category', lessonFacts(row).category) }) : kind}</>
}

export type ChipFilter = { filters: MemoryRecordFilters; onToggle: (group: MemoryRecordFacetGroup, value: string) => void }

/** A row chip that is also a filter: a press ticks its value in the matching
 *  group, a second press clears it, and the row behind it does not open. A touch
 *  screen gets a 44 px hit area around the 22 px chip. */
export function FilterChip({ group, value, tone, chip, title, children }: { group: MemoryRecordFacetGroup; value: string; tone: string; chip?: ChipFilter; title?: string; children: ReactNode }) {
  if (!chip) return <span className={`${CHIP} ${tone}`} title={title}>{children}</span>
  const on = !!chip.filters[group]?.includes(value)
  return <button type="button" aria-pressed={on} title={title} onClick={event => { event.stopPropagation(); chip.onToggle(group, value) }}
    className={`${CHIP} ${tone} relative cursor-pointer transition-colors hover:brightness-95 hover:ring-1 hover:ring-inset hover:ring-border-strong focus-ring pointer-coarse:before:absolute pointer-coarse:before:-inset-y-[11px] pointer-coarse:before:inset-x-0 pointer-coarse:before:content-[''] ${on ? 'ring-1 ring-inset ring-accent' : ''}`}>{children}</button>
}

/** The chips under a row's text: what it is, how sure, where from, when. */
export function RecordMeta({ row, sort, chip, meaning = false, end }: { row: MemoryRecord; sort: MemoryRecordSort; chip?: ChipFilter; meaning?: boolean; end?: ReactNode }) {
  const { t } = useTranslation()
  const lesson = row.kind === 'directive' ? lessonFacts(row) : null
  const score = typeof row.importance === 'number' ? row.importance : null
  const created = sort === 'created'
  const when = created ? row.created_at : row.updated_at
  const source = sourceGroup(row.source)
  const sourceText = facetLabel('source', source)
  return <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1.5">
    {lesson ? <FilterChip group="category" value={lesson.category} tone="px-1 text-muted" chip={chip}><KindLabel row={row} /></FilterChip> : <span className={`${CHIP} text-muted`}><KindLabel row={row} /></span>}
    {lesson && lesson.applies !== 'unstated' && <FilterChip group="applies" value={lesson.applies} tone={`px-2 ${lesson.applies === 'always' ? 'bg-accent-subtle text-accent' : 'bg-bg-hover text-muted'}`} chip={chip}>{facetLabel('applies', lesson.applies)}</FilterChip>}
    {lesson?.scope === SCOPE_UNUSABLE && <FilterChip group="scope" value={SCOPE_UNUSABLE} tone="bg-warn-subtle px-2 text-warn-text" chip={chip} title={t('pages.overview.memoryTab.scope_unusable_hint')}><AlertTriangle className="lucide-inline" aria-hidden="true" />{facetLabel('scope', SCOPE_UNUSABLE)}</FilterChip>}
    {lesson && lesson.scope && lesson.scope !== SCOPE_UNUSABLE && <FilterChip group="scope" value={lesson.scope} tone="bg-bg-hover px-2 text-muted" chip={chip}><Folder className="lucide-inline" aria-hidden="true" /><span className="truncate font-mono">{lesson.scope}</span></FilterChip>}
    {typeof row.match === 'number' && <span className={`${CHIP} px-2 ${meaning ? 'bg-accent-subtle text-accent' : 'bg-bg-hover text-muted'}`} title={t(meaning ? 'memoryPage.meaning_match_hint' : 'memoryPage.match_hint')}><span className="tabular-nums">{t('memoryPage.match_value', { value: fmtScore(row.match) })}</span></span>}
    {row.kind === 'episode' && recordTags(row).map(tag => <FilterChip key={tag} group="tag" value={tag} tone="bg-bg-hover px-2 text-muted" chip={chip}>#{tag}</FilterChip>)}
    {score !== null && <ScoreChip value={score} label={row.kind === 'episode' ? 'importance' : 'confidence'} />}
    {row.decay && <StrengthChip decay={row.decay} />}
    {/* The facet counts spell a blank source as `unknown` (memory_record_facets.SOURCE_UNKNOWN). */}
    {/* The title names the full origin only when the chip shows just its group. An unknown source shows as its raw tag. */}
    <FilterChip group="source" value={source} tone="px-1 text-muted" chip={chip}><span className="min-w-0 truncate" title={row.source && row.source !== source ? row.source : undefined} data-i18n-opaque={sourceText === source || undefined}>{sourceText}</span></FilterChip>
    {when && <span className={`${CHIP} text-muted`}><time dateTime={when} className="tabular-nums" title={fmtDateTimeNumeric(when)} data-i18n-opaque>{t(created ? 'memoryPage.created_on' : 'memoryPage.updated_on', { date: fmtDate(when) })}</time></span>}
    {end}
  </div>
}

/** The attributes a windowed list (react-virtuoso) sets on each item it lays out. */
export type VirtualItemAttrs = { 'data-index'?: number; 'data-item-index'?: number; 'data-known-size'?: number; 'aria-setsize'?: number; 'aria-posinset'?: number
  /** Its `overflowAnchor: 'none'`, so the browser never anchors scrolling on a row the list re-measures. */
  style?: CSSProperties }

type RecordRowProps = {
  row: MemoryRecord; sort: MemoryRecordSort; meaning?: boolean; selecting: boolean; selected: boolean; selectDisabled: boolean; open: boolean; focus?: boolean; saved?: boolean; chip?: ChipFilter
  onSelect: (row: MemoryRecord) => void; onOpen: (row: MemoryRecord) => void; onEdit: (row: MemoryRecord) => void; onForget: (row: MemoryRecord) => void
}

/** One record in the list: text, chips, key, and its actions menu. Memoized, and
 *  each handler takes the row, so stable handlers let an unchanged row skip a render.
 *  The windowed list's place attributes change for every row below one that
 *  comes or goes; they sit on the `<li>` alone, so the row's content skips that render. */
export const RecordRow = memo(function RecordRow({ focusRef, row, sort, meaning, selecting, selected, selectDisabled, open, focus, saved, chip, onSelect, onOpen, onEdit, onForget, ...item }: RecordRowProps & {
  focusRef?: React.Ref<HTMLLIElement>
} & VirtualItemAttrs) {
  useLanguageGeneration()
  const phone = useIsMobile()
  // The first and last rows take the list's inner corner radius (16 px less its
  // 1 px border), so the saved and open tints follow the rounded corners. An
  // off-screen row is neither laid out nor painted (`content-visibility`), so a
  // list scrolled thousands of rows deep stays as quick as its first page.
  return <li ref={focusRef} {...item} data-memory-focus={focus || undefined} className={`grid gap-x-4 border-b [contain:layout_style] [contain-intrinsic-size:auto_112px] [content-visibility:auto] border-border px-4 py-3.5 first:rounded-t-[15px] last:rounded-b-[15px] last:border-b-0 ${focus ? ROW_SAVED : open || selected ? ROW_PICKED : ''}`} style={{ ...item.style, gridTemplateColumns: `${selecting ? '20px ' : ''}minmax(0,1fr)${phone ? '' : ' auto'}` }}>
    <RecordRowContent row={row} sort={sort} meaning={meaning} selecting={selecting} selected={selected} selectDisabled={selectDisabled} open={open} focus={focus} saved={saved} chip={chip} onSelect={onSelect} onOpen={onOpen} onEdit={onEdit} onForget={onForget} />
  </li>
})

const RecordRowContent = memo(function RecordRowContent({ row, sort, meaning = false, selecting, selected, selectDisabled, open, focus, saved = false, chip, onSelect: select, onOpen: openRow, onEdit: editRow, onForget: forgetRow }: RecordRowProps) {
  useLanguageGeneration()
  const { t } = useTranslation()
  const onSelect = () => select(row)
  const onOpen = () => openRow(row)
  const onEdit = () => editRow(row)
  const onForget = () => forgetRow(row)
  const body = memoryRecordBody(row)
  const title = recordTitle(row, body)
  const negative = row.kind === 'directive' ? lessonFacts(row).negative : undefined
  const pending = row.metadata?.pending_conflicts || 0
  // A phone puts the menu at the end of the chip row, so the text keeps the card's full width.
  const phone = useIsMobile()
  const menu = <DropdownMenu>
    <DropdownMenuTrigger asChild><IconButton aria-label={t('memoryPage.record_actions')} className={`flex h-11 w-11 items-center justify-center ${phone ? '-my-3 -mr-2 ml-auto' : 'self-start sm:h-8 sm:w-8'}`}><MoreHorizontal className="lucide-inline" aria-hidden="true" /></IconButton></DropdownMenuTrigger>
    <DropdownMenuContent align="end">
      <DropdownMenuItem onSelect={onOpen}>{t('memoryV2.view_details')}</DropdownMenuItem>
      <DropdownMenuItem disabled={!row.revision || row.removed} onSelect={onEdit}>{t('memoryV2.edit_action')}</DropdownMenuItem>
      <DropdownMenuItem disabled={!row.revision || row.removed} onSelect={onForget}>{t('memoryV2.forget')}</DropdownMenuItem>
    </DropdownMenuContent>
  </DropdownMenu>
  return <>
    {selecting && <span className="pt-1"><input type="checkbox" className="h-4 w-4 accent-accent" aria-label={t('memoryEditing.select_record', { text: body })} checked={selected} disabled={selectDisabled} onChange={onSelect} /></span>}
    <div className="min-w-0 space-y-1.5">
        {focus && saved && <p data-testid="memory-just-saved" className="flex items-center gap-1 text-[12px] font-medium text-ok-text"><Check className="lucide-inline" aria-hidden="true" />{t('memoryPage.just_saved')}</p>}
      <button type="button" onClick={onOpen} className="block w-full text-left focus-ring" aria-label={t('memoryV2.view_details')} aria-expanded={open}>
        <p className="line-clamp-3 whitespace-pre-wrap break-words text-[15px] leading-[22px] text-text [overflow-wrap:anywhere]">{title}</p>
      </button>
      {negative && <p className="line-clamp-2 text-[13px] leading-5 text-muted">{t('memoryPage.lesson_dont', { text: negative })}</p>}
      {!!row.metadata?.email_addresses?.length && <p className="flex flex-wrap gap-x-3 text-[13px] leading-5 text-muted">{row.metadata.email_addresses.slice(0, 3).map(email => <span key={email} className="inline-flex min-w-0 items-start gap-1 break-all"><Mail className="lucide-inline shrink-0" aria-hidden="true" />{email}</span>)}</p>}
      <RecordMeta row={row} sort={sort} chip={chip} meaning={meaning} end={phone ? menu : undefined} />
      {row.key && <TruncatedText full={row.key} className="block font-mono text-[11px] text-muted" />}
      {row.removed && <Badge variant="warn">{t('memoryEditing.removed_record')}</Badge>}
      {pending > 0 && <Btn className="mt-1 min-h-11" onClick={onOpen}><History className="lucide-inline" />{t('memoryEditing.review_proposals', { count: fmtNumber(pending) })}</Btn>}
    </div>
    {!phone && menu}
  </>
})


/** Words or Meaning: how the one search box reads what is typed in it. */
export function SearchModeSwitch({ mode, onChange, wide = false }: { mode: SearchMode; onChange: (mode: SearchMode) => void; wide?: boolean }) {
  const { t } = useTranslation()
  return <div role="radiogroup" aria-label={t('memoryPage.search_by')} className={`flex rounded-lg bg-bg-hover p-0.5 ${wide ? 'h-11 w-full' : 'h-8'}`}>
    {(['words', 'meaning'] as const).map(key => {
      const on = key === mode
      return <button key={key} type="button" role="radio" aria-checked={on} onClick={() => onChange(key)} className={`flex flex-1 items-center justify-center gap-1 whitespace-nowrap rounded-md px-2.5 text-[12px] focus-ring ${on ? 'bg-card text-text shadow-sm' : 'text-muted'}`}>
        {key === 'meaning' && <Sparkles className="lucide-inline" aria-hidden="true" />}{t(key === 'words' ? 'memoryPage.mode_words' : 'memoryPage.mode_meaning')}
      </button>
    })}
  </div>
}

/** Saved topics: one click runs that search by meaning; × removes it. Save shows in Meaning mode. */
export function SavedTopics({ topics, query, canSave, onRun, onRemove, onSave }: { topics: string[]; query: string; canSave: boolean; onRun: (topic: string) => void; onRemove: (topic: string) => void; onSave: () => void }) {
  const { t } = useTranslation()
  const showSave = canSave && !!query && !topics.includes(query)
  if (!topics.length && !showSave) return null
  return <div className="flex flex-wrap items-center gap-x-1.5 gap-y-0" aria-label={t('memoryPage.topics')} role="group">
    {topics.length > 0 && <span className="mr-1 text-[12px] text-muted">{t('memoryPage.topics')}</span>}
    {topics.map(topic => <span key={topic} className="flex min-h-11 items-center sm:min-h-8"><span className="inline-flex h-8 max-w-[240px] items-center rounded-full border border-border bg-card text-[13px] text-text">
      <button type="button" className="truncate pl-3 pr-1.5 focus-ring" title={topic} onClick={() => onRun(topic)}>{topic}</button>
      <button type="button" aria-label={t('memoryPage.remove_topic', { topic })} className="flex h-full w-9 shrink-0 items-center justify-center text-muted focus-ring sm:w-7" onClick={() => onRemove(topic)}><X className="lucide-inline" aria-hidden="true" /></button>
    </span></span>)}
    {showSave && <Btn className="min-h-11 border-transparent text-accent sm:min-h-8" onClick={onSave}><Plus className="lucide-inline" aria-hidden="true" />{t('memoryPage.save_topic', { topic: query })}</Btn>}
  </div>
}
