/**
 * A file's diff of any size and any format, computed by the gateway and paged
 * into the browser (`/api/file-diff/*`, client `api/fileDiff.ts`).
 *
 * The header carries the change counts, the base picker, the view switcher
 * (`summary.views`) and "Open in <editor>". The body is, by the summary:
 * - a reason notice with its action, when there is no diff to draw;
 * - the in-panel Pierre pair, when the gateway sent both texts (`small`);
 * - for `media`, the unsupported notice with its download;
 * - otherwise the hunk list, fetched a page at a time as the reader scrolls
 *   through the paging frame (`HunkPages`: loading state, failure notice, next
 *   page). Each hunk sits on the Pierre patch surface (which
 *   honours plain-diff mode) and each gap of unchanged lines is expandable
 *   through the lines API.
 *
 * A page or lines read that answers `diff_expired` recovers through the summary
 * (`diffRecovery.ts`), provided here.
 */
import { useMemo, useRef, useState } from 'react'
import { FileDiff as FileDiffIcon, ShieldCheck } from 'lucide-react'
import type { FileDiffBase, FileDiffSummary, FileDiffView } from '../../api/fileDiffTypes'
import { PierreFilePair, type PierreDiffOptions } from '../../pierre'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { pathBasename } from '../../utils/pathBasename'
import { Badge, Btn, ContentSkeleton } from '../ui'
import DiffBasePicker from './DiffBasePicker'
import DiffReasonNotice from './DiffReasonNotice'
import HunkList, { keepsSourceLines } from './HunkList'
import MediaSides from './MediaSides'
import OpenInEditorLink from './OpenInEditorLink'
import { hunkOpenLine } from './hunkPatch'
import { DiffRecoveryContext, useDiffRecovery } from './diffRecovery'
import { useFileDiffHunks, useFileDiffSummary } from './fileDiffQueries'
import { useOpenInEditor } from './useOpenInEditor'

const VIEW_LABEL_KEYS: Readonly<Record<FileDiffView, string>> = {
  text: 'components.largeDiff.view_text',
  pretty: 'components.largeDiff.view_pretty',
  cells: 'components.largeDiff.view_cells',
  cells_outputs: 'components.largeDiff.view_cells_outputs',
  extracted: 'components.largeDiff.view_extracted',
  listing: 'components.largeDiff.view_listing',
  hex: 'components.largeDiff.view_hex',
  media: 'components.largeDiff.view_media',
}

function viewLabel(view: FileDiffView): string {
  return i18nT(VIEW_LABEL_KEYS[view])
}

/** A single-choice switch over the views the gateway offers for this kind. */
function ViewSwitcher({ views, view, onChange }: { views: FileDiffView[]; view: FileDiffView; onChange: (v: FileDiffView) => void }) {
  if (views.length < 2) return null
  return (
    <div role="radiogroup" aria-label={i18nT('components.largeDiff.view_label')} className="inline-flex items-center rounded-md border border-border p-0.5 shrink-0" data-testid="large-diff-views">
      {views.map(v => (
        <Btn
          key={v}
          type="button"
          role="radio"
          aria-checked={v === view}
          onClick={() => onChange(v)}
          className={`h-[22px] px-2 py-0 rounded text-[12px] border-none ${v === view ? 'bg-accent-subtle text-accent hover:bg-accent-subtle' : 'text-muted hover:text-text'}`}
        >{viewLabel(v)}</Btn>
      ))}
    </div>
  )
}

function Stats({ summary }: { summary: FileDiffSummary }) {
  const { additions, deletions } = summary.stats
  const label = i18nT('components.largeDiff.stats_label', { added: fmtNumber(additions), removed: fmtNumber(deletions) })
  return (
    <span className="text-[12px] font-mono tabular-nums shrink-0" aria-label={label} title={label} data-testid="large-diff-stats">
      <span className="text-ok">+{fmtNumber(additions)}</span>
      <span className="text-danger ms-1.5">-{fmtNumber(deletions)}</span>
    </span>
  )
}

export default function PagedFileDiff({ path, fileName, initialBase = 'head', slot, change, options, autoLineByLine = true, className = '' }: {
  /** Absolute path of the file on the gateway host. */
  path: string
  fileName?: string
  initialBase?: FileDiffBase
  /** The chat this view belongs to: enables the `snapshot` base. */
  slot?: string | null
  /** The recorded chat edit shown (`FileDiffSummaryParams.change`): a newer
   *  edit of the same file reads a fresh summary. */
  change?: string
  /** Layout of the Pierre surfaces (split or unified, line numbers, wrap). */
  options?: PierreDiffOptions
  /** Start an over-budget pair's diff without a click (opened, visible views). */
  autoLineByLine?: boolean
  className?: string
}) {
  useLanguageGeneration()
  const name = fileName || pathBasename(path) || path
  const [base, setBase] = useState<FileDiffBase>(initialBase)
  const [view, setView] = useState<FileDiffView | null>(null)
  const baseRef = useRef<HTMLElement>(null)
  const summaryQuery = useFileDiffSummary({ path, base, slot, view, change })
  const summary = summaryQuery.data
  const settled = summary && summary.status !== 'error' && summary.status !== 'not_git' && summary.status !== 'clean'
  const mode: 'small' | 'media' | 'hunks' | null = !settled
    ? null
    : summary.small ? 'small'
      : summary.view === 'media' ? 'media'
        : 'hunks'
  const hunks = useFileDiffHunks(summary?.diff_id ?? null, mode === 'hunks')
  const recovery = useDiffRecovery(summary?.diff_id ?? null, summaryQuery.refetch)
  const editor = useOpenInEditor(summary?.new.exists === false ? null : path)
  // This header names the file, so neither Pierre surface draws its own.
  const bodyOptions = useMemo<PierreDiffOptions>(() => ({ ...options, disableFileHeader: true }), [options])
  const small = summary?.small
  const oldFile = useMemo(() => (small?.original ? { name, contents: small.original } : null), [name, small])
  const newFile = useMemo(() => (small?.current ? { name, contents: small.current } : null), [name, small])
  const chooseBase = () => baseRef.current?.focus()
  // git reports a mode change (the executable bit) even when the bytes match.
  const modeChange = summary && settled && summary.old.mode && summary.new.mode && summary.old.mode !== summary.new.mode
    ? (
      <div className="px-3 py-1.5 text-[12px] text-muted border-b border-border" data-testid="large-diff-mode-change">
        {i18nT('components.largeDiff.mode_changed', { from: summary.old.mode, to: summary.new.mode })}
      </div>
    )
    : null

  let body: React.ReactNode
  if (summaryQuery.isPending) {
    body = (
      <div role="status" aria-live="polite" className="p-3 flex flex-col gap-2" data-testid="large-diff-loading">
        <span className="text-[12px] text-muted">{i18nT('components.largeDiff.computing')}</span>
        <ContentSkeleton rows={4} />
      </div>
    )
  } else if (summaryQuery.error || !summary) {
    body = <DiffReasonNotice reason={undefined} path={path} canDownload={false} onRetry={() => { void summaryQuery.refetch() }} onChooseBase={chooseBase} />
  } else if (summary.status === 'error' || summary.status === 'not_git') {
    body = (
      <DiffReasonNotice
        reason={summary.reason ?? (summary.status === 'not_git' ? 'not_git' : undefined)}
        detail={summary.reason_detail}
        path={path}
        canDownload={summary.new.exists}
        onRetry={() => { void summaryQuery.refetch() }}
        onChooseBase={chooseBase}
      />
    )
  } else if (summary.status === 'clean') {
    body = (
      <div className="p-6 flex flex-col items-center gap-2 text-muted text-center" data-testid="large-diff-clean">
        <FileDiffIcon size={20} className="opacity-50" aria-hidden />
        <span className="text-[12.5px]">{i18nT('components.largeDiff.no_changes')}</span>
      </div>
    )
  } else if (modeChange && summary.stats.hunks === 0 && !summary.small && summary.view !== 'media') {
    body = null // only the mode changed: the notice above says so
  } else if (mode === 'small') {
    body = <PierreFilePair oldFile={oldFile} newFile={newFile} options={bodyOptions} autoLineByLine={autoLineByLine} />
  } else if (mode === 'media') {
    body = <MediaSides summary={summary} />
  } else {
    body = <HunkList summary={summary} hunks={hunks} fileName={name} path={path} options={bodyOptions} editor={editor} />
  }

  return (
    <div className={`flex flex-col min-h-0 ${className}`} data-testid="large-diff">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 px-3 py-1.5 border-b border-border bg-bg-elevated">
        <span className="text-[12.5px] font-medium text-text truncate min-w-0 max-w-full" title={path}>{name}</span>
        {/* Line counts mean nothing for an image, audio or video compare. */}
        {summary && settled && mode !== 'media' && <Stats summary={summary} />}
        {summary?.redacted && (
          <Badge variant="muted" className="text-[11px] inline-flex items-center gap-1" title={i18nT('components.largeDiff.redacted_hint')}>
            <ShieldCheck size={11} aria-hidden />{i18nT('components.largeDiff.redacted')}
          </Badge>
        )}
        <span className="flex-1" />
        <DiffBasePicker ref={baseRef} base={base} slot={slot} onChange={next => { setBase(next); setView(null) }} />
        {summary && <ViewSwitcher views={summary.views} view={summary.view} onChange={setView} />}
        {editor && summary?.new.exists && <OpenInEditorLink editor={editor} line={keepsSourceLines(summary) ? hunkOpenLine(hunks.hunks[0]) : 1} />}
      </div>
      <div className="flex-1 min-h-0 overflow-auto pierre-surface">
        {modeChange}
        <DiffRecoveryContext.Provider value={recovery}>{body}</DiffRecoveryContext.Provider>
      </div>
    </div>
  )
}
