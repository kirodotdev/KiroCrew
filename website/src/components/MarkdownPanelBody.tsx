import { memo, useMemo } from 'react'
import { MessageSquare, X, FileDiff, TriangleAlert, CaseSensitive, ChevronUp, ChevronDown } from 'lucide-react'
import { CommentList, type InlineComment } from './CommentOverlay'
import { PierreFilePair, PierrePatch } from '../pierre'
import { lazyRetry } from './lazyRetry'
import { i18nT } from '../i18n/t'
import { Badge, ContentSkeleton } from './ui'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import type { PartialCause } from '../utils/fileReadQuery'
import type { FileDiffView } from '../api/fileDiffTypes'
import type { useImeGuard } from '../hooks/useImeGuard'
import type { useMarkdownPanelFind } from './useMarkdownPanelFind'

/**
 * The blocks `MarkdownPanel`'s body stacks around the document: the one-time
 * comment hint, the missing-file banner, the empty and unavailable diff
 * notices, the Pierre diff view, the pending-comment overlay and the preview
 * find bar. Presentational: the panel owns every state they draw, and lays
 * them out in both the side-panel and the full-screen layouts.
 */

// The paged diff loads when a file first needs it, so the first page load does
// not carry it. A chunk that fails to load shows its notice in the diff's place.
// No hand-off: the panel can hold unsaved edits to the file.
const PagedFileDiff = lazyRetry(() => import('./largeDiff/PagedFileDiff'), {
  layout: 'block',
  title: () => i18nT('components.largeDiff.hunks_failed'),
  scope: 'paged-file-diff',
  askAgent: false,
})

/** Comment hint banner for markdown files, shown until the reader dismisses it.
 *  `image` names the image gesture, and `isNew` badges the tip when it is back
 *  for a reader who closed the text-only one (see `useCommentHint`). */
export function CommentHint({ image, isNew, onDismiss }: { image: boolean; isNew: boolean; onDismiss: () => void }) {
  return (
    <div
      className="flex items-center gap-2.5 px-3 py-2.5 bg-bg-elevated border rounded-lg text-[12px] animate-scale-in mx-1 mb-2"
      style={{ borderColor: 'color-mix(in srgb, var(--accent) 40%, transparent)' }}
    >
      <span className="text-muted shrink-0"><MessageSquare className="lucide-inline" /></span>
      <span className="flex-1 text-text">
        {isNew && <Badge variant="aim" className="me-1.5 align-middle text-[11px] font-sans">{i18nT('components.markdownPanel.new_badge')}</Badge>}
        <strong className="text-text-strong font-semibold">{i18nT('components.markdownPanel.tip')}</strong> {image
          ? i18nT('components.markdownPanel.select_any_text_or_drag_across_an_image_to_add_i')
          : i18nT('components.markdownPanel.select_any_text_to_add_inline_comments_then_subm')}
      </span>
      <button className="text-accent hover:text-accent-hover cursor-pointer bg-transparent border-none text-[11px] font-medium shrink-0" onClick={onDismiss}>{i18nT('components.markdownPanel.got_it')}</button>
    </div>
  )
}

/** Working-tree diff view (current buffer vs HEAD), Pierre-rendered.
 *
 * View-only: entering edit mode routes to the source editor in
 * `ContentRenderer` (the render sites gate on `editing`), so the diff surface
 * itself never hosts an editable buffer. Text selection inside the rendered
 * diff is ordinary DOM selection, which `SelectionToolbar`'s container
 * listener already picks up — no editor-specific selection bridge needed. */
/** Diff mode with nothing to show: the file matches its baseline, so the diff
 *  canvas would render empty. Say so and offer the way out. */
/** What a tab shows while its file is not on disk: a banner OVER the document,
 *  never in place of it. The buffer underneath may be the only copy left of a
 *  file deleted outside the dashboard, so the last copy stays on screen and the
 *  banner says what it is -- and carries the two ways to keep it, because a
 *  sentence that says "copy it or save it elsewhere" without them leaves the
 *  reader guessing which toolbar icon it means. Both act on the BUFFER: the ⋯
 *  menu's Download fetches the path, which a gone file answers 404, so this
 *  Download hands the browser the text on screen under the file's name, and
 *  Copy content puts it on the clipboard. A PARTIAL buffer -- a read the
 *  gateway cut at its size cap (`dashboard.file_preview_max_kb`), redacted, or could not decode as UTF-8
 *  -- says so and which, and never calls itself the only remaining version.
 *  Same band and the same action styles as the unsaved-changes banner, so the
 *  two conditions the tab can be in read alike. */
export function MissingFileBanner({ onDownload, onCopy, copied, partial }: { onDownload: () => void; onCopy: () => void; copied: boolean; partial: PartialCause | false }) {
  return (
    <div data-testid="markdown-panel-missing-file" role="status" className="flex flex-wrap items-center gap-2 min-h-[40px] px-3 py-2 bg-[color-mix(in_srgb,var(--warn)_12%,transparent)] border-b border-[color-mix(in_srgb,var(--warn)_30%,transparent)] shrink-0">
      <TriangleAlert size={13} className="text-warn shrink-0" />
      <span className="flex-1 basis-[12rem] min-w-0 text-[12px] text-text">{partial ? i18nT('components.markdownPanel.file_not_found_partial_copy', { reason: partialReason(partial) }) : i18nT('components.markdownPanel.file_not_found_last_copy')}</span>
      <button className="px-2.5 h-[26px] rounded-md text-[11.5px] font-medium text-muted hover:text-text border border-border bg-transparent cursor-pointer transition-colors shrink-0" onClick={onCopy}>{copied ? i18nT('components.markdownPanel.copied') : i18nT('components.markdownPanel.copy_content')}</button>
      <button className="px-3 h-[26px] rounded-md text-[11.5px] font-semibold border border-accent text-accent-fg bg-accent cursor-pointer hover:bg-accent-hover transition-all shrink-0" onClick={onDownload}>{i18nT('components.markdownPanel.download')}</button>
    </div>
  )
}

/** Why a partial buffer is partial, as the `{{reason}}` of the missing-file
 *  banner, the close prompt and the Save notice. */
export function partialReason(cause: PartialCause): string {
  switch (cause) {
    case 'truncated': return i18nT('components.markdownPanel.partial_reason_truncated')
    case 'redacted': return i18nT('components.markdownPanel.partial_reason_redacted')
    case 'lossy': return i18nT('components.markdownPanel.partial_reason_lossy')
  }
}

export function ZeroDiffNotice({ onExitDiff, message }: { onExitDiff?: () => void; message?: string }) {
  return (
    <div className="h-full flex flex-col items-center justify-center gap-2.5 text-muted px-6 text-center">
      <FileDiff size={20} className="opacity-50" />
      <span className="text-[12.5px]">{message ?? i18nT('components.markdownPanel.no_changes_in_file')}</span>
      {/* The escape hatch leaves diff mode for the full file. A read-only diff
          tab (#9695) is locked to diff mode (toggleDiffMode returns early), so
          the host passes no onExitDiff there and the dead button is hidden —
          the plain file: tab is the editable view of the path instead. */}
      {onExitDiff && (
        <button
          className="px-2.5 h-[26px] rounded-md text-[11.5px] font-medium text-muted hover:text-text border border-border bg-transparent cursor-pointer transition-colors"
          onClick={onExitDiff}
        >{i18nT('components.markdownPanel.show_full_file')}</button>
      )}
    </div>
  )
}

export function DiffViewBlock({ diffMode, fileName, originalContent, content, gitPatch, lineNums, wordWrap, collapseUnchanged, flush, sideBySide = true, autoLineByLine, pagedPath, pagedView, gatewayPath }: {
  diffMode: boolean; fileName: string; originalContent: string; content: string
  /** The file's path when the gateway's summary has no `small` pair for it (an
   *  over-budget or byte-backed file): the paged view, which reads the diff
   *  from the gateway, replaces the in-panel pair. */
  pagedPath?: string | null
  /** The file's path when the pair on screen is exactly the gateway's (a clean
   *  buffer against HEAD), so an over-budget pair is diffed by the gateway. */
  gatewayPath?: string | null
  /** The view the paged diff opens on (`useMarkdownPanelDiff`'s `pagedDiffView`). */
  pagedView?: FileDiffView
  /** Git's own unified diff, drawn INSTEAD of comparing the two bodies. Set
   *  when the buffer is only part of the file (see `gitPatch` in the panel). */
  gitPatch?: string | null
  lineNums: boolean; wordWrap: boolean
  /** Fold the unchanged stretches between hunks (panel preference, default off). */
  collapseUnchanged?: boolean
  /** Split vs unified layout — shares the app-wide `mc-diff-split` preference. */
  sideBySide?: boolean
  /** Drop the rounded border box — host surface frames the content. */
  flush?: boolean
  /** Start an over-budget pair's worker diff without the click. Set only
   *  while this tab is the visible one, so a hidden tab computes nothing. */
  autoLineByLine?: boolean
}) {
  const oldFile = useMemo(
    () => (originalContent ? { name: fileName, contents: originalContent } : null),
    [fileName, originalContent],
  )
  const newFile = useMemo(
    () => (content ? { name: fileName, contents: content } : null),
    [fileName, content],
  )
  const options = useMemo(
    () => ({
      diffStyle: (sideBySide ? 'split' : 'unified') as 'split' | 'unified',
      disableLineNumbers: !lineNums,
      overflow: (wordWrap ? 'wrap' : 'scroll') as 'wrap' | 'scroll',
      expandUnchanged: !collapseUnchanged,
    }),
    [sideBySide, lineNums, wordWrap, collapseUnchanged],
  )
  const gatewayDiff = useMemo(() => (gatewayPath ? { path: gatewayPath } : undefined), [gatewayPath])
  if (!diffMode) return null
  if (pagedPath) {
    return (
      <div className={`w-full h-full flex flex-col overflow-hidden ${flush ? '' : 'border border-border rounded-md'}`}>
        <PagedFileDiff
          path={pagedPath}
          initialView={pagedView}
          fileName={fileName}
          options={options}
          autoLineByLine={autoLineByLine}
          className="flex-1"
          loading={<ContentSkeleton rows={6} />}
        />
      </div>
    )
  }
  return (
    <div className={`w-full h-full overflow-auto pierre-surface ${flush ? '' : 'border border-border rounded-md'}`}>
      {gitPatch != null
        ? <PierrePatch patch={gitPatch} options={options} />
        : <PierreFilePair oldFile={oldFile} newFile={newFile} options={options} autoLineByLine={autoLineByLine} gatewayDiff={gatewayDiff} />}
    </div>
  )
}

/** Shared comment overlay — the pending-comment list. (The input itself lives
 *  in `SelectionToolbar`'s composer, which opens on selection.) */
export const CommentOverlayBlock = memo(function CommentOverlayBlock({ onSubmitComments, comments, editComment, removeComment, submitAllComments, connected = true, connecting = false, submitting = false, onEditingChange, draftKey, shortcut }: {
  onSubmitComments?: (message: string) => void; comments: InlineComment[]; editComment: (id: string, text: string) => void; removeComment: (id: string) => void; submitAllComments: (extraPrompt?: string) => void | boolean | Promise<void | boolean>; connected?: boolean; connecting?: boolean; submitting?: boolean
  /** The panel is the one in front, so its list answers the Submit All chord. */
  shortcut?: boolean
  onEditingChange?: (id: string, editing: boolean) => void
  /** The document the pending instruction belongs to (kept across an unmount). */
  draftKey?: string
}) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  if (!onSubmitComments) return null
  return (
    <CommentList comments={comments} onEdit={editComment} onRemove={removeComment} onSubmitAll={submitAllComments} enableExtraPrompt connected={connected} connecting={connecting} submitting={submitting} onEditingChange={onEditingChange} draftKey={draftKey} shortcut={shortcut} />
  )
})

/** The preview find bar (Cmd+F): the term, case toggle, match count and
 *  steps. State and the highlight painting live in `useMarkdownPanelFind`. */
export function MarkdownPanelFindBar({ find, ime }: { find: ReturnType<typeof useMarkdownPanelFind>; ime: ReturnType<typeof useImeGuard> }) {
  const { findInputRef, findTerm, setFindTerm, findCase, setFindCase, findIdx, findCount, stepFind, closeFind } = find
  return (
    <div data-mc-mdpanel className="absolute top-2 right-3 z-30 flex items-center gap-1.5 bg-bg-elevated border border-border focus-within:border-accent rounded-lg shadow-md px-2.5 py-1.5 text-[13px]">
      <input
        ref={findInputRef}
        type="text"
        value={findTerm}
        onChange={(e) => setFindTerm(e.target.value)}
        {...ime.bindComposition()}
        onKeyDown={(e) => {
          if (e.key === 'Enter') { if (!ime.claimEnter(e)) return; stepFind(e.shiftKey ? -1 : 1) }
          if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeFind() }
        }}
        placeholder={i18nT('components.markdownPanel.find_in_document')}
        className="bg-transparent border-none outline-hidden text-text placeholder:text-muted w-[170px] text-[13px]"
        aria-label={i18nT('components.markdownPanel.find_in_document_2')}
      />
      <button onClick={() => setFindCase((c) => !c)} aria-pressed={findCase} className={`p-0.5 rounded cursor-pointer border-none transition-colors ${findCase ? 'bg-accent/20 text-accent' : 'bg-transparent text-muted hover:text-text'}`} title={i18nT('components.markdownPanel.case_sensitive')} aria-label={i18nT('components.markdownPanel.case_sensitive')}><CaseSensitive size={15} /></button>
      {findTerm && <span className="text-muted text-[12px] whitespace-nowrap tabular-nums">{findCount > 0 ? i18nT('components.markdownPanel.match_position', { current: findIdx + 1, total: findCount }) : i18nT('components.markdownPanel.no_results')}</span>}
      <button onClick={() => stepFind(-1)} className="p-0.5 rounded text-muted hover:text-text cursor-pointer border-none bg-transparent" title={i18nT('components.markdownPanel.previous_shift_enter')} aria-label={i18nT('components.markdownPanel.previous_match')}><ChevronUp size={15} /></button>
      <button onClick={() => stepFind(1)} className="p-0.5 rounded text-muted hover:text-text cursor-pointer border-none bg-transparent" title={i18nT('components.markdownPanel.next_enter')} aria-label={i18nT('components.markdownPanel.next_match')}><ChevronDown size={15} /></button>
      <button onClick={closeFind} className="p-0.5 rounded text-muted hover:text-text cursor-pointer border-none bg-transparent" title={i18nT('components.markdownPanel.close_esc')} aria-label={i18nT('components.markdownPanel.close_find')}><X size={15} /></button>
    </div>
  )
}
