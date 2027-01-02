import { useCallback, useEffect, useRef, useState } from 'react'
import { Scissors } from 'lucide-react'
import { fetchFileDiffLinePart } from '../../api/fileDiff'
import { fmtBytes, fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { downloadFileToDisk } from '../../utils/fileReadUrl'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import ErrorNotice from '../ErrorNotice'
import { MORE_BELOW_MASK } from '../ModelEffortDropdown'
import { Btn } from '../ui'
import { useExpiredAwareRetry } from './diffRecovery'

/** Where the rest of a cut line is read from: the side and line that hold it,
 *  and the byte the shown start ends at (`line_next_offset`, `cut_lines[].next_offset`). */
export interface LinePartSource {
  diffId: string
  side: 'old' | 'new'
  line: number
  offset: number
}

/** The React key of a notice: a new source (another comparison, side, line or
 *  start) mounts a new notice, so no part, offset or request of the old one carries over. */
export function linePartKey(part: LinePartSource | undefined, fallback: string): string {
  return part ? `${part.diffId}:${part.side}:${part.line}:${part.offset}` : fallback
}

/** The part box's look for the line's kind: the theme's danger tokens for a removed line, its
 *  success tokens for an added one (red and green in the default theme), none for context. */
const PART_TINT = {
  old: 'border-l-2 pl-2 bg-danger-subtle border-danger',
  new: 'border-l-2 pl-2 bg-ok-subtle border-ok',
  none: '',
} as const
/** Height budget of a part box before it scrolls, counted in nominal `ROW_PX` rows, as a cut hunk line. */
const PART_ROWS = 12
const ROW_PX = 20

/**
 * Says that a segment holds a line the gateway cut (`line_cut`): the line is
 * longer than one segment may carry, so only its start is drawn. With `part`
 * the next part (at most 4 MiB) of the line is read on a press and shown in
 * place of the one before it, so an edit past the cut can be read without the
 * whole line in memory; the download is the whole file.
 */
export default function LineCutNotice({ lineBytes, path, canDownload, part, tint }: {
  /** The cut line's full length in bytes (`line_bytes`), when the gateway sent it. */
  lineBytes?: number
  path: string
  /** The current file exists, so a download has something to fetch. */
  canDownload: boolean
  /** Where the rest of the line is read from; absent when the gateway named no offset. */
  part?: LinePartSource
  /** The line's kind in the diff: `old` for a removed line, `new` for an added one, absent
   *  for an unchanged (context) line, whose part wears no tint. */
  tint?: 'old' | 'new'
}) {
  const [downloadError, setDownloadError] = useState<string | null>(null)
  // The part on screen: its text and byte range, and where the next one starts.
  const [shown, setShown] = useState<{ text: string; from: number; to: number } | null>(null)
  const [next, setNext] = useState<number | null>(part?.offset ?? null)
  const [busy, setBusy] = useState(false)
  // The failed read's own error: a 404 `diff_expired` recovers through the summary, not a re-read.
  const [error, setError] = useState<unknown>(null)
  const abort = useRef<AbortController | null>(null)
  useEffect(() => () => { abort.current?.abort() }, [])
  // The part box scrolls inside the hunk: its lower edge fades while more of the part sits below.
  const [attachPart, partEdges, remeasurePart] = useScrollEdgesY<HTMLPreElement>()
  const partBox = useRef<HTMLPreElement | null>(null)
  const attachBox = useCallback((node: HTMLPreElement | null) => { partBox.current = node; attachPart(node) }, [attachPart])
  // Each part opens at its first byte: the box is reused, so its scroll offset is reset first.
  useEffect(() => {
    if (partBox.current) partBox.current.scrollTop = 0
    remeasurePart()
  }, [shown, remeasurePart])
  const message = typeof lineBytes === 'number'
    ? i18nT('components.largeDiff.line_cut', { size: fmtBytes(lineBytes) })
    : i18nT('components.largeDiff.line_cut_unknown')
  const readNext = () => {
    if (!part || next === null || busy) return
    const from = next
    abort.current?.abort()
    const ctrl = new AbortController()
    abort.current = ctrl
    setBusy(true)
    setError(null)
    fetchFileDiffLinePart(part.diffId, part.side, part.line, from, ctrl.signal).then(page => {
      if (ctrl.signal.aborted) return
      const end = page.next_offset ?? null
      setShown({ text: page.lines[0] ?? '', from, to: end ?? lineBytes ?? from })
      setNext(end)
    }, (e: unknown) => { if (!ctrl.signal.aborted) setError(e) }).finally(() => { if (!ctrl.signal.aborted) setBusy(false) })
  }
  // A 404 `diff_expired` recovers through the summary: the pages reset, this notice is
  // replaced, and the reader presses "Show the next part" again.
  const retry = useExpiredAwareRetry(error, readNext)
  return (
    <div className="flex flex-col gap-1 px-3 py-1.5 bg-bg-elevated border-b border-border" data-testid="large-diff-line-cut">
      <div className="flex items-center gap-2 text-[12px] text-muted" role="note">
        <Scissors size={13} aria-hidden className="shrink-0" />
        <span className="flex-1 min-w-0">{message}</span>
        {part && next !== null && (
          <Btn className="h-[24px] text-[12px]" busy={busy} onClick={readNext} data-testid="large-diff-line-part-next">
            {i18nT('components.largeDiff.line_part_next')}
          </Btn>
        )}
        {canDownload && (
          <Btn className="h-[24px] text-[12px]" onClick={() => { setDownloadError(null); void downloadFileToDisk(path, setDownloadError) }} data-testid="large-diff-line-cut-download">
            {i18nT('components.largeDiff.download')}
          </Btn>
        )}
      </div>
      {shown && (
        <div data-testid="large-diff-line-part" data-from={shown.from} data-to={shown.to}>
          <div className="text-[11.5px] text-muted">
            {i18nT('components.largeDiff.line_part_range', { from: fmtNumber(shown.from), to: fmtNumber(shown.to), total: fmtNumber(lineBytes ?? shown.to) })}
          </div>
          {/* One part is megabytes on one line: it scrolls in a box of a few rows. */}
          {/* The tint is the line's own in the diff: red for removed text, green for added, none for context. */}
          <pre ref={attachBox} className={`overflow-auto whitespace-pre-wrap break-all font-mono text-[12px] ${PART_TINT[tint ?? 'none']} ${partEdges.bottom ? MORE_BELOW_MASK : ''}`} style={{ maxHeight: PART_ROWS * ROW_PX }} data-tint={tint ?? 'none'}>{shown.text}</pre>
        </div>
      )}
      {/* No hand-off: the composer and the file panel beside this view may hold unsaved drafts. */}
      {/* The inline notice draws no actions, so the retry sits beside it. */}
      {error !== null && (
        <div className="flex items-center gap-2">
          <ErrorNotice variant="inline" message={i18nT('components.largeDiff.lines_failed')} testId="large-diff-line-part-error" />
          <Btn className="h-[24px] text-[12px]" onClick={retry} data-testid="large-diff-line-part-retry">{i18nT('components.largeDiff.retry')}</Btn>
        </div>
      )}
      {downloadError && <ErrorNotice variant="inline" message={downloadError} testId="large-diff-line-cut-download-error" />}
    </div>
  )
}
