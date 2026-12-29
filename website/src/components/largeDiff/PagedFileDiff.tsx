/**
 * A file's diff of any size and any format, computed by the gateway and paged
 * into the browser (`/api/file-diff/*`, client `api/fileDiff.ts`).
 *
 * The header carries the change counts, the base picker, the view switcher
 * (`summary.views`) and "Open in <editor>". The body is, by the summary:
 * - a reason notice with its action, when there is no diff to draw; on the
 *   chat's snapshot base with no whole sides (`no_snapshot`), the caller's
 *   `recorded` view of the change's recorded pair instead, when given;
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
import { useMemo, useRef, useState, type ReactNode } from 'react'
import { FileDiff as FileDiffIcon, ShieldCheck } from 'lucide-react'
import type { FileDiffBase, FileDiffSummary, FileDiffView } from '../../api/fileDiffTypes'
import { PierreFilePair, type PierreDiffOptions } from '../../pierre'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { pathBasename } from '../../utils/pathBasename'
import { Badge, Btn, ContentSkeleton } from '../ui'
import DiffBasePicker from './DiffBasePicker'
import DiffReasonNotice, { requestFailureReason } from './DiffReasonNotice'
import HunkList, { keepsSourceLines } from './HunkList'
import MediaSides from './MediaSides'
import OpenInEditorLink from './OpenInEditorLink'
import { firstChangedLine, firstOpenLine } from './hunkPatch'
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
    <span className="inline-flex gap-1.5 text-[12px] font-mono tabular-nums shrink-0" aria-label={label} title={label} data-testid="large-diff-stats">
      <span className="text-ok">+{fmtNumber(additions)}</span>
      <span className="text-danger">-{fmtNumber(deletions)}</span>
    </span>
  )
}

export default function PagedFileDiff({ path, fileName, initialBase = 'head', initialView, slot, change, recorded, options, autoLineByLine = true, className = '' }: {
  /** Absolute path of the file on the gateway host. */
  path: string
  fileName?: string
  initialBase?: FileDiffBase
  /** The view to open on instead of the kind's default: `text` for a pair whose
   *  bytes are not UTF-8, which a parsing view would draw as equal. */
  initialView?: FileDiffView
  /** The chat this view belongs to: enables the `snapshot` base. */
  slot?: string | null
  /** The recorded chat edit shown (`FileDiffSummaryParams.change`): a newer
   *  edit of the same file reads a fresh summary. */
  change?: string
  /** What to show when the chat's snapshot base has no whole sides: the
   *  recorded pair. Called with the reason notice the body would show, for
   *  the view to fall back to when the record holds no pair either. */
  recorded?: (notice: ReactNode) => ReactNode
  /** Layout of the Pierre surfaces (split or unified, line numbers, wrap). */
  options?: PierreDiffOptions
  /** Start an over-budget pair's diff without a click (opened, visible views).
   *  False also stops asking the gateway for the summary until it is true again. */
  autoLineByLine?: boolean
  className?: string
}) {
  useLanguageGeneration()
  const name = fileName || pathBasename(path) || path
  const [base, setBase] = useState<FileDiffBase>(initialBase)
  const [view, setView] = useState<FileDiffView | null>(initialView ?? null)
  // A tab reused for another recorded change starts from that change's own
  // base: a base picked while the earlier one was shown would compare the file
  // with git instead of showing this change, or saying that it expired.
  // The picker holds its own choice, so it is keyed by the change and starts over too.
  const [shownChange, setShownChange] = useState(change)
  if (shownChange !== change) {
    setShownChange(change)
    setBase(initialBase)
    setView(initialView ?? null)
  }
  const baseRef = useRef<HTMLElement>(null)
  // `autoLineByLine` is the view being on screen: a hidden tab stops asking.
  const summaryQuery = useFileDiffSummary({ path, base, slot, view, change }, true, autoLineByLine)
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
  // The header link opens at the first changed line of the file's own text: read
  // off the whole pair when it is inline, off the first hunk when the diff pages.
  const editorLine = !summary || !keepsSourceLines(summary, base !== 'snapshot') ? 1
    : small ? firstChangedLine(small.original, small.current)
      : firstOpenLine(hunks.hunks)
  const chooseBase = () => baseRef.current?.focus()
  // git reports a mode change (the executable bit) even when the bytes match.
  const modeChange = summary && settled && summary.old.mode && summary.new.mode && summary.old.mode !== summary.new.mode
    ? (
      <div className="px-3 py-1.5 text-[12px] text-muted border-b border-border" data-testid="large-diff-mode-change">
        {i18nT('components.largeDiff.mode_changed', { from: summary.old.mode, to: summary.new.mode })}
      </div>
    )
    : null
  // `status` compares the raw files, the hunks the two sides as they are
  // served. A `modified` file with nothing to draw changed inside a masked
  // credential (or in its line endings): an empty list would read as no
  // change, so the body says a change exists and names no line.
  const modeOnly = !!modeChange && !!summary?.same_bytes
  // A zero-byte file added or deleted has no line to draw: the pair renderer
  // shows a blank body for it, so the body says the file is empty.
  const emptyFile = !!summary && !!settled && summary.stats.hunks === 0
    && summary.old.exists !== summary.new.exists && (summary.new.exists ? summary.new.size : summary.old.size) === 0
  const changeNotShown = !emptyFile && summary?.status === 'modified' && summary.view !== 'media' && summary.stats.hunks === 0
    && (!summary.small || summary.small.original === summary.small.current)

  let body: ReactNode
  if (summaryQuery.isPending) {
    body = (
      <div role="status" aria-live="polite" className="p-3 flex flex-col gap-2" data-testid="large-diff-loading">
        <span className="text-[12px] text-muted">{i18nT('components.largeDiff.computing')}</span>
        <ContentSkeleton rows={4} />
      </div>
    )
  } else if (summaryQuery.error || !summary) {
    const failed = requestFailureReason(summaryQuery.error)
    body = (
      <DiffReasonNotice
        reason={failed?.reason}
        detail={failed?.detail}
        baseRef={base.startsWith('ref:') ? base.slice('ref:'.length) : undefined}
        path={path}
        canDownload={false}
        onRetry={() => { void summaryQuery.refetch() }}
        onChooseBase={chooseBase}
      />
    )
  } else if (summary.status === 'error' || summary.status === 'not_git') {
    const notice = (
      <DiffReasonNotice
        reason={summary.reason ?? (summary.status === 'not_git' ? 'not_git' : undefined)}
        detail={summary.reason_detail}
        baseRef={base.startsWith('ref:') ? base.slice('ref:'.length) : undefined}
        path={path}
        canDownload={summary.new.exists && base !== 'snapshot'}
        onRetry={() => { void summaryQuery.refetch() }}
        onChooseBase={chooseBase}
      />
    )
    // The change's record holds only windows around the edit, or no pair:
    // the caller draws what the record has rather than a bare notice.
    const noSnapshot = base === 'snapshot' && summary.status === 'error'
      && summary.reason === 'base_missing' && summary.reason_detail === 'no_snapshot'
    body = noSnapshot && recorded ? recorded(notice) : notice
  } else if (summary.status === 'clean') {
    body = (
      <div className="p-6 flex flex-col items-center gap-2 text-muted text-center" data-testid="large-diff-clean">
        <FileDiffIcon size={20} className="opacity-50" aria-hidden />
        <span className="text-[12.5px]">{i18nT('components.largeDiff.no_changes')}</span>
      </div>
    )
  } else if (emptyFile) {
    body = (
      <div className="p-6 flex flex-col items-center gap-2 text-muted text-center" role="status" data-testid="large-diff-empty-file" data-side={summary.new.exists ? 'added' : 'deleted'}>
        <FileDiffIcon size={20} className="opacity-50" aria-hidden />
        <span className="text-[12.5px]">{i18nT('components.fileRenderers.empty_file')}</span>
      </div>
    )
  } else if (changeNotShown) {
    // Only the mode changed (the bytes are equal): the banner above says so.
    // A mode change beside changed bytes still needs the notice.
    body = modeOnly ? null : (
      <div className="p-6 flex flex-col items-center gap-2 text-muted text-center" role="status" data-testid="large-diff-change-not-shown">
        <FileDiffIcon size={20} className="opacity-50" aria-hidden />
        <span className="text-[12.5px]">{i18nT('components.markdownPanel.diff_change_not_shown')}</span>
      </div>
    )
  } else if (mode === 'small') {
    body = <PierreFilePair oldFile={oldFile} newFile={newFile} options={bodyOptions} autoLineByLine={autoLineByLine} />
  } else if (mode === 'media') {
    body = <MediaSides summary={summary} />
  } else {
    body = <HunkList summary={summary} hunks={hunks} fileName={name} path={path} options={bodyOptions} editor={editor} liveFile={base !== 'snapshot'} />
  }

  return (
    <div className={`flex flex-col min-h-0 ${className}`} data-testid="large-diff">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 px-3 py-1.5 border-b border-border bg-bg-elevated">
        <span className="text-[12.5px] font-medium text-text truncate min-w-0 max-w-full" title={path}>{name}</span>
        {/* Line counts mean nothing for an image, audio or video compare. */}
        {summary && settled && mode !== 'media' && <Stats summary={summary} />}
        {summary?.redacted && (summary.redacted_count ?? 0) > 0 && (
          <Badge variant="muted" className="text-[11px] inline-flex items-center gap-1" title={i18nT('components.largeDiff.redacted_hint')}>
            <ShieldCheck size={11} aria-hidden />{i18nT('components.largeDiff.redacted')}
          </Badge>
        )}
        <span className="flex-1" />
        <DiffBasePicker key={shownChange ?? ''} ref={baseRef} base={base} slot={slot} onChange={next => { setBase(next); setView(initialView ?? null) }} />
        {summary && <ViewSwitcher views={summary.views} view={summary.view} onChange={setView} />}
        {editor && summary?.new.exists && <OpenInEditorLink editor={editor} line={editorLine} />}
      </div>
      <div className="flex-1 min-h-0 overflow-auto pierre-surface">
        {modeChange}
        <DiffRecoveryContext.Provider value={recovery}>{body}</DiffRecoveryContext.Provider>
      </div>
    </div>
  )
}
