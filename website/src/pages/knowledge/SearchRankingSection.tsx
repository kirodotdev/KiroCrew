import { useId, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import { Btn } from '../../components/ui'
import { fmtPercent } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { knowledgeApi } from './api'

const WEIGHT_MIN = 0
const WEIGHT_MAX = 10
const WEIGHT_STEP = 0.1

export const DEFAULT_RANKING_WEIGHTS = {
  keyword: 1.0,
  semantic: 2.0,
  graph: 1.0,
} as const

type WeightKey = keyof typeof DEFAULT_RANKING_WEIGHTS
type WeightMap = Record<WeightKey, number>

interface LegScore {
  rank: number
  raw: number
  weighted: number
  share: number
}

interface PreviewRow {
  id: string
  title: string
  score: number
  match_type: string
  rank: number
  next_rank?: number | null
  baseline_rank?: number | null
  rank_delta?: number | null
  leg_scores?: {
    keyword: LegScore | null
    graph: LegScore | null
    vector: LegScore | null
  }
}

interface PreviewResponse {
  query: string
  baseline: PreviewRow[]
  proposed: PreviewRow[]
  vector_available: boolean
}

function clampWeight(value: number | undefined, fallback: number): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) return fallback
  return Math.max(WEIGHT_MIN, Math.min(WEIGHT_MAX, value))
}

function fmtNum(value: number): string {
  return String(value)
}


function parseDraft(raw: string): number {
  const n = Number.parseFloat(raw)
  if (!Number.isFinite(n)) return 0
  return Math.max(WEIGHT_MIN, Math.min(WEIGHT_MAX, n))
}

function weightsEqual(a: WeightMap, b: WeightMap): boolean {
  return a.keyword === b.keyword && a.semantic === b.semantic && a.graph === b.graph
}

export function SearchRankingSection({
  savedKeyword,
  savedSemantic,
  savedGraph,
  configReady,
}: {
  savedKeyword?: number
  savedSemantic?: number
  savedGraph?: number
  configReady: boolean
}) {
  const qc = useQueryClient()
  const saved: WeightMap = {
    keyword: clampWeight(savedKeyword, DEFAULT_RANKING_WEIGHTS.keyword),
    semantic: clampWeight(savedSemantic, DEFAULT_RANKING_WEIGHTS.semantic),
    graph: clampWeight(savedGraph, DEFAULT_RANKING_WEIGHTS.graph),
  }

  const [draft, setDraft] = useState<WeightMap>(saved)
  const [seeded, setSeeded] = useState(false)
  if (configReady && !seeded) {
    setSeeded(true)
    setDraft(saved)
  }

  const [saveMessage, setSaveMessage] = useState('')
  const [saveError, setSaveError] = useState('')
  const [previewQuery, setPreviewQuery] = useState('')
  const [previewError, setPreviewError] = useState('')
  const [previewSnapshot, setPreviewSnapshot] = useState<{
    query: string
    draft: WeightMap
    baseline: WeightMap
    data: PreviewResponse
  } | null>(null)

  const total = draft.keyword + draft.semantic + draft.graph
  const allZero = total <= 0
  const dirty = !weightsEqual(draft, saved)
  const isDefault = weightsEqual(draft, DEFAULT_RANKING_WEIGHTS) && weightsEqual(saved, DEFAULT_RANKING_WEIGHTS)

  const ratioLabel = allZero
    ? '0 : 0 : 0'
    : `${fmtNum(draft.keyword)} : ${fmtNum(draft.semantic)} : ${fmtNum(draft.graph)}`
  const shareLabel = allZero
    ? `${i18nT('pages.knowledge.settings.ranking_leg_keyword')} 0% · ${i18nT('pages.knowledge.settings.ranking_leg_vector')} 0% · ${i18nT('pages.knowledge.settings.ranking_leg_graph')} 0%`
    : [
        `${i18nT('pages.knowledge.settings.ranking_leg_keyword')} ${fmtPercent(draft.keyword / total)}`,
        `${i18nT('pages.knowledge.settings.ranking_leg_vector')} ${fmtPercent(draft.semantic / total)}`,
        `${i18nT('pages.knowledge.settings.ranking_leg_graph')} ${fmtPercent(draft.graph / total)}`,
      ].join(' · ')

  const saveMut = useMutation({
    mutationFn: async (target: WeightMap) => {
      // Save higher values first so transitioning e.g. (3,0,0) -> (0,0,2)
      // never trips the server's all-zero cross-field guard mid-sequence.
      const entries: Array<[string, number, number]> = [
        ['knowledge.keyword_weight', target.keyword, saved.keyword],
        ['knowledge.semantic_weight', target.semantic, saved.semantic],
        ['knowledge.graph_weight', target.graph, saved.graph],
      ]
      const changed = entries
        .filter(([, next, prev]) => next !== prev)
        .sort((a, b) => b[1] - a[1])
      for (const [path, value] of changed) {
        await api.patchConfig(path, value)
      }
      return target
    },
    onSuccess: (target) => {
      setSaveError('')
      setSaveMessage(i18nT('pages.knowledge.settings.ranking_saved'))
      setDraft(target)
    },
    onError: (err: unknown) => {
      setSaveMessage('')
      setSaveError(err instanceof Error ? err.message : i18nT('pages.knowledge.settings.save_failed'))
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ['kirocrewConfig'] })
      qc.invalidateQueries({ queryKey: ['knowledge-items'] })
    },
  })

  const previewMut = useMutation({
    mutationFn: async (vars: { query: string; draft: WeightMap; baseline: WeightMap }) =>
      knowledgeApi<PreviewResponse>('/search/preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          query: vars.query,
          limit: 6,
          weights: vars.draft,
        }),
      }),
    onSuccess: (res, vars) => {
      setPreviewError('')
      setPreviewSnapshot({ query: vars.query, draft: vars.draft, baseline: vars.baseline, data: res })
    },
    onError: (err: unknown) => {
      setPreviewSnapshot(null)
      setPreviewError(err instanceof Error ? err.message : i18nT('pages.knowledge.settings.ranking_preview_failed'))
    },
  })

  const previewData =
    previewSnapshot &&
    previewSnapshot.query === previewQuery.trim() &&
    weightsEqual(previewSnapshot.draft, draft) &&
    weightsEqual(previewSnapshot.baseline, saved)
      ? previewSnapshot.data
      : null

  const busy = !configReady || saveMut.isPending
  const canPreview = previewQuery.trim().length > 0 && !allZero && !previewMut.isPending

  function updateWeight(key: WeightKey, value: number) {
    setSaveMessage('')
    setSaveError('')
    setDraft(prev => ({ ...prev, [key]: value }))
  }

  function handleRestoreDefaults() {
    const defaults = { ...DEFAULT_RANKING_WEIGHTS }
    setDraft(defaults)
    setSaveError('')
    setSaveMessage('')
    if (!weightsEqual(saved, defaults) && configReady) {
      saveMut.mutate(defaults)
    }
  }

  function runPreview() {
    const q = previewQuery.trim()
    if (!q || allZero) return
    setPreviewError('')
    previewMut.mutate({ query: q, draft: { ...draft }, baseline: { ...saved } })
  }

  const rows: Array<{ key: WeightKey; label: string; hint: string; testId: string }> = [
    {
      key: 'keyword',
      label: i18nT('pages.knowledge.settings.ranking_keyword_label'),
      hint: i18nT('pages.knowledge.settings.ranking_keyword_desc'),
      testId: 'knowledge-weight-keyword',
    },
    {
      key: 'semantic',
      label: i18nT('pages.knowledge.settings.ranking_semantic_label'),
      hint: i18nT('pages.knowledge.settings.ranking_semantic_desc'),
      testId: 'knowledge-weight-semantic',
    },
    {
      key: 'graph',
      label: i18nT('pages.knowledge.settings.ranking_graph_label'),
      hint: i18nT('pages.knowledge.settings.ranking_graph_desc'),
      testId: 'knowledge-weight-graph',
    },
  ]

  return (
    <section className="mt-8 pt-6 border-t border-border" data-testid="knowledge-search-ranking">
      <div className="flex items-start justify-between gap-4 mb-2 flex-wrap">
        <h3 className="text-[15px] font-semibold text-text">
          {i18nT('pages.knowledge.settings.ranking_title')}
        </h3>
        <span className="text-[11px] font-medium px-2 py-1 rounded-md bg-bg border border-border text-muted">
          {i18nT('pages.knowledge.settings.ranking_ratio', { ratio: ratioLabel, shares: shareLabel })}
        </span>
      </div>

      {rows.map(row => (
        <WeightControlRow
          key={row.key}
          label={row.label}
          hint={row.hint}
          value={draft[row.key]}
          disabled={busy}
          testId={row.testId}
          onChange={v => updateWeight(row.key, v)}
        />
      ))}

      {allZero && (
        <p data-testid="knowledge-weight-zero-error" className="mt-3 text-[12px] text-muted">
          {i18nT('pages.knowledge.settings.ranking_zero_error')}
        </p>
      )}

      {/* No hand-off: unsaved draft weights */}
      <ErrorNotice message={saveError} className="mt-3" />

      {saveMessage && !dirty && (
        <div className="mt-3 text-[12px] text-muted" role="status">
          {saveMessage}
        </div>
      )}

      <div className="flex items-center gap-2 mt-4">
        <Btn
          type="button"
          primary
          data-testid="knowledge-weights-save"
          disabled={busy || allZero || !dirty}
          onClick={() => saveMut.mutate(draft)}
        >
          {saveMut.isPending
            ? i18nT('pages.knowledge.settings.ranking_saving')
            : i18nT('pages.knowledge.settings.ranking_save')}
        </Btn>
        <Btn
          type="button"
          data-testid="knowledge-weights-restore"
          disabled={busy || isDefault}
          onClick={handleRestoreDefaults}
        >
          {i18nT('pages.knowledge.settings.ranking_restore')}
        </Btn>
      </div>

      {/* Local library preview */}
      <div className="mt-6 p-4 rounded-lg border border-border bg-card">
        <div className="text-[13px] font-medium text-text mb-3">
          {i18nT('pages.knowledge.settings.ranking_preview_title')}
        </div>

        <form
          className="flex items-center gap-2"
          onSubmit={e => {
            e.preventDefault()
            runPreview()
          }}
        >
          <input
            type="text"
            data-testid="knowledge-preview-query"
            value={previewQuery}
            onChange={e => setPreviewQuery(e.target.value)}
            placeholder={i18nT('pages.knowledge.settings.ranking_preview_placeholder')}
            aria-label={i18nT('pages.knowledge.settings.ranking_preview_title')}
            className="flex-1 min-w-0 px-2.5 py-1.5 text-[12px] border border-border rounded-md bg-bg text-text"
          />
          <Btn
            type="submit"
            data-testid="knowledge-preview-run"
            disabled={!canPreview}
          >
            {previewMut.isPending
              ? i18nT('pages.knowledge.settings.ranking_preview_running')
              : i18nT('pages.knowledge.settings.ranking_preview_run')}
          </Btn>
        </form>

        {/* No hand-off: unsaved draft weights */}
        <ErrorNotice message={previewError} className="mt-3" />

        {previewData && (
          <div className="mt-4">
            {!previewData.vector_available && (
              <div className="mb-3 text-[11px] text-muted">
                {i18nT('pages.knowledge.settings.ranking_preview_no_vectors')}
              </div>
            )}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <PreviewColumn
                title={i18nT('pages.knowledge.settings.ranking_preview_baseline')}
                rows={previewData.baseline}
                mode="baseline"
              />
              <PreviewColumn
                title={i18nT('pages.knowledge.settings.ranking_preview_proposed')}
                rows={previewData.proposed}
                mode="proposed"
              />
            </div>
          </div>
        )}
      </div>
    </section>
  )
}

function WeightControlRow({
  label,
  hint,
  value,
  disabled,
  testId,
  onChange,
}: {
  label: string
  hint: string
  value: number
  disabled: boolean
  testId: string
  onChange: (value: number) => void
}) {
  const labelId = useId()
  return (
    <div className="flex items-center justify-between py-3 border-b border-border last:border-b-0 gap-4">
      <div className="flex-1 min-w-0 flex items-center gap-1.5">
        <div id={labelId} className="text-[13px] font-medium text-text">{label}</div>
        <InfoTip text={hint} />
      </div>
      <div className="shrink-0 flex items-center gap-2">
        <input
          type="range"
          aria-labelledby={labelId}
          min={WEIGHT_MIN}
          max={WEIGHT_MAX}
          step={WEIGHT_STEP}
          value={value}
          disabled={disabled}
          onChange={e => onChange(parseDraft(e.target.value))}
          className="w-[100px] accent-accent cursor-pointer disabled:opacity-50"
        />
        <input
          type="number"
          data-testid={testId}
          aria-labelledby={labelId}
          min={WEIGHT_MIN}
          max={WEIGHT_MAX}
          step={WEIGHT_STEP}
          value={fmtNum(value)}
          disabled={disabled}
          onChange={e => onChange(parseDraft(e.target.value))}
          className="w-[64px] px-2 py-1 text-[12px] text-right border border-border rounded-md bg-bg text-text"
        />
      </div>
    </div>
  )
}

function PreviewColumn({
  title,
  rows,
  mode,
}: {
  title: string
  rows: PreviewRow[]
  mode: 'baseline' | 'proposed'
}) {
  return (
    <div className="border border-border rounded-md p-2.5 bg-bg">
      <div className="text-[11px] font-semibold text-muted uppercase tracking-wide mb-2">
        {title}
      </div>
      {rows.length === 0 ? (
        <div className="text-[12px] text-muted py-2">
          {i18nT('pages.knowledge.settings.ranking_preview_empty')}
        </div>
      ) : (
        <div className="flex flex-col gap-2">
          {rows.map(row => (
            <div key={row.id} className="p-2 rounded border border-border bg-card">
              <div className="flex items-center justify-between gap-2">
                <div className="min-w-0 flex items-center gap-1.5">
                  <span className="text-[11px] font-semibold text-muted shrink-0">#{row.rank}</span>
                  <span className="text-[12px] font-medium text-text truncate" title={row.title}>
                    {row.title}
                  </span>
                </div>
                <RankBadge row={row} mode={mode} />
              </div>
              <LegBreakdown row={row} />
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function RankBadge({ row, mode }: { row: PreviewRow; mode: 'baseline' | 'proposed' }) {
  if (mode === 'baseline') {
    if (row.next_rank == null) {
      return (
        <span className="text-[10px] font-medium px-1.5 py-0.5 rounded bg-warn-subtle text-warn-text shrink-0">
          {i18nT('pages.knowledge.settings.ranking_preview_dropped')}
        </span>
      )
    }
    return null
  }
  if (row.baseline_rank == null) {
    return (
      <span className="text-[10px] font-medium px-1.5 py-0.5 rounded bg-accent/15 text-accent shrink-0">
        {i18nT('pages.knowledge.settings.ranking_preview_new')}
      </span>
    )
  }
  const delta = row.rank_delta ?? 0
  if (delta === 0) {
    return (
      <span className="text-[10px] font-medium px-1.5 py-0.5 rounded bg-bg text-muted shrink-0">
        {i18nT('pages.knowledge.settings.ranking_preview_same')}
      </span>
    )
  }
  return (
    <span
      className={`text-[10px] font-semibold px-1.5 py-0.5 rounded shrink-0 ${
        delta > 0 ? 'bg-ok-subtle text-ok-text' : 'bg-warn-subtle text-warn-text'
      }`}
    >
      {delta > 0 ? `+${delta}` : String(delta)}
    </span>
  )
}

function LegBreakdown({ row }: { row: PreviewRow }) {
  const ls = row.leg_scores
  if (!ls) return null
  const legs = [
    { key: 'kw', label: i18nT('pages.knowledge.settings.ranking_leg_keyword'), entry: ls.keyword, bar: 'bg-info' },
    { key: 'vec', label: i18nT('pages.knowledge.settings.ranking_leg_vector'), entry: ls.vector, bar: 'bg-accent' },
    { key: 'kg', label: i18nT('pages.knowledge.settings.ranking_leg_graph'), entry: ls.graph, bar: 'bg-ok' },
  ].filter(l => l.entry && l.entry.share > 0)

  return (
    <div className="mt-1.5" title={i18nT('pages.knowledge.settings.ranking_rrf_score', { score: row.score.toFixed(6) })}>
      <div className="flex h-1.5 w-full rounded overflow-hidden bg-bg gap-px">
        {legs.map(l => (
          <div
            key={l.key}
            className={l.bar}
            style={{ width: `${Math.max(4, Math.round((l.entry?.share ?? 0) * 100))}%` }}
          />
        ))}
      </div>
      <div className="flex flex-wrap gap-x-2 gap-y-0.5 mt-1 text-[10px] text-muted">
        {legs.map(l => (
          <span key={l.key}>
            {l.label} {fmtPercent(l.entry?.share ?? 0)} (#{l.entry?.rank})
          </span>
        ))}
      </div>
    </div>
  )
}
