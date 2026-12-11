import { Fragment, useMemo } from 'react'
import { PierrePatch, type PierreDiffOptions } from '../../pierre'
import type { FileDiffHunk, FileDiffSummary } from '../../api/fileDiffTypes'
import ContextGap from './ContextGap'
import HunkPages, { type FileDiffHunksQuery } from './HunkPages'
import LineCutNotice from './LineCutNotice'
import OpenInEditorLink from './OpenInEditorLink'
import { gapAfter, gapBefore, gapKey, hunkOpenLine, hunkPatch } from './hunkPatch'
import type { OpenInEditor } from './useOpenInEditor'
import { useNearViewport } from './useNearViewport'

/** Rendered height of one diff row, for the placeholder an off-screen hunk
 *  holds so the scroll box keeps its length. */
const ROW_PX = 20

/**
 * One hunk. It mounts the Pierre patch surface only while it is near the
 * viewport, and otherwise holds a placeholder of its estimated height: a diff
 * of thousands of hunks then costs the browser what is on screen.
 */
function HunkCard({ hunk, fileName, path, canDownload, options, editor }: {
  hunk: FileDiffHunk
  fileName: string
  path: string
  canDownload: boolean
  options: PierreDiffOptions
  editor: OpenInEditor | null
}) {
  const [ref, near] = useNearViewport<HTMLDivElement>()
  const patch = useMemo(() => hunkPatch(fileName, hunk), [fileName, hunk])
  const rows = hunk.old_lines + hunk.new_lines + 1
  return (
    <div ref={ref} data-testid="large-diff-hunk" data-hunk={hunk.index}>
      <div className="flex items-center gap-2 px-3 h-[26px] bg-bg-elevated border-y border-border">
        <code className="flex-1 min-w-0 truncate text-[11.5px] text-muted font-mono">{hunk.header}</code>
        {editor && <OpenInEditorLink editor={editor} line={hunkOpenLine(hunk)} compact />}
      </div>
      {hunk.line_cut && <LineCutNotice lineBytes={hunk.line_bytes} path={path} canDownload={canDownload} />}
      {near
        ? <PierrePatch patch={patch} options={options} />
        : <div aria-hidden style={{ height: Math.min(rows, 4000) * ROW_PX }} />}
    </div>
  )
}

/** Whether a hunk's line numbers are the file's own: only the `text` view keeps
 *  them, while a formatted, cell or extracted view numbers the lines it wrote. */
export function keepsSourceLines(summary: FileDiffSummary): boolean {
  return summary.view === 'text'
}

/** The paged hunks of one diff, each gap of unchanged lines between them
 *  expandable through the lines API. A hunk links to its line in the editor
 *  only where that line is the file's own. */
export default function HunkList({ summary, hunks, fileName, path, options, editor }: {
  summary: FileDiffSummary
  hunks: FileDiffHunksQuery
  fileName: string
  /** Absolute path of the file, for the download a cut line offers. */
  path: string
  options: PierreDiffOptions
  editor: OpenInEditor | null
}) {
  const list = hunks.hunks
  // Context comes from the new side, so a deleted file (no new side) has none.
  const contextSide = summary.new.exists
  const tail = contextSide && !hunks.hasNextPage ? gapAfter(list, summary.new.lines ?? 0) : null
  const body = (
      <div data-testid="large-diff-hunks">
        {list.map((hunk, i) => {
          const gap = contextSide ? gapBefore(list, i) : null
          return (
            <Fragment key={hunk.index}>
              {gap && <ContextGap key={gapKey(summary.diff_id, gap)} diffId={summary.diff_id} fileName={fileName} gap={gap} options={options} path={path} canDownload={summary.new.exists} />}
              <HunkCard hunk={hunk} fileName={fileName} path={path} canDownload={summary.new.exists} options={options} editor={keepsSourceLines(summary) ? editor : null} />
            </Fragment>
          )
        })}
        {tail && <ContextGap key={gapKey(summary.diff_id, tail)} diffId={summary.diff_id} fileName={fileName} gap={tail} options={options} path={path} canDownload={summary.new.exists} />}
      </div>
  )
  return <HunkPages hunks={hunks}>{body}</HunkPages>
}
