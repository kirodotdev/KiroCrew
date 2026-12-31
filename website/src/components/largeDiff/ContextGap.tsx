import { useMemo, useState } from 'react'
import { UnfoldVertical } from 'lucide-react'
import { FILE_DIFF_LINES_PAGE_MAX } from '../../api/fileDiff'
import { PierrePatch, type PierreDiffOptions } from '../../pierre'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import ErrorNotice from '../ErrorNotice'
import LineCutNotice from './LineCutNotice'
import { Btn } from '../ui'
import { useExpiredAwareRetry } from './diffRecovery'
import { contextPatches, type ContextGapRange, type ContextPage } from './hunkPatch'
import { useContextChunks, type LinesChunk } from './fileDiffQueries'

/** Lines one "Show more" press reveals. */
export const CONTEXT_STEP = 20

/** Lines pages one press reads at most. A page stops at the gateway's byte
 *  budget, so a press over very long lines takes more than one to reach the
 *  lines it names; past this bound the bar stays and the next press goes on. */
export const PAGES_PER_PRESS = 8

/**
 * A stretch of unchanged lines between two hunks, hidden until asked. Each
 * press reads the next lines of the new side through the lines API, starting
 * after the last line a page returned (the old
 * side's are the same text, numbered `oldFrom + k`) and draws each page as its
 * own context-only hunk, so the gutter keeps both sides' real line numbers.
 * The parent keys a gap by its diff and coordinates, so a new comparison
 * starts with nothing expanded. A line the gateway cut (`cut_lines`) gets the
 * same notice and download a cut hunk line gets.
 */
export default function ContextGap({ diffId, fileName, gap, options, path, canDownload }: {
  diffId: string
  fileName: string
  gap: ContextGapRange
  options: PierreDiffOptions
  /** Absolute path of the file, for the download a cut line offers. */
  path: string
  /** The current file exists, so a download has something to fetch. */
  canDownload: boolean
}) {
  const [chunks, setChunks] = useState<LinesChunk[]>([])
  // What the last press asked for: the lines shown once it is done, and the
  // chunk count it may grow to (`PAGES_PER_PRESS`).
  const [press, setPress] = useState({ goal: 0, until: 0 })
  const results = useContextChunks(diffId, chunks)
  // The pages read so far, in order, up to the first one not in yet.
  const pages = useMemo(() => {
    const out: ContextPage[] = []
    for (const r of results) {
      if (!r.data) break
      out.push({ start: r.data.start, lines: r.data.lines })
    }
    return out
  }, [results])
  const shown = pages.reduce((n, page) => n + page.lines.length, 0)
  const cuts = useMemo(() => {
    const out: { line: number; bytes: number; next_offset?: number }[] = []
    for (const r of results) {
      if (!r.data) break
      out.push(...(r.data.cut_lines ?? []))
    }
    return out
  }, [results])
  const failed = results.find(r => r.error)
  const pending = results.some(r => r.isPending)
  // The gateway caps a lines page by bytes, so a page may hold fewer lines than
  // asked: the gap advances by the lines that came back. A page that came back
  // empty would be asked again unchanged, so it ends the gap instead.
  const stalled = results.length > 0 && results[results.length - 1].data?.lines.length === 0
  const remaining = stalled ? 0 : gap.count - shown
  const retry = useExpiredAwareRetry(failed?.error ?? null, () => { for (const r of results) if (r.error) void r.refetch() })
  // A page cut short by the byte budget leaves the press's lines unread: the
  // next page is asked as soon as this one is in, so "Show all" shows all.
  // Set during render, guarded by the state it changes, so it runs once per page.
  const owed = Math.min(press.goal, gap.count) - shown
  if (owed > 0 && !stalled && !pending && !failed && results.length === chunks.length && chunks.length < press.until) {
    setChunks([...chunks, { start: gap.newFrom + shown, count: Math.min(owed, FILE_DIFF_LINES_PAGE_MAX) }])
  }
  const add = (count: number) => {
    // The next start is known only once every earlier page is in.
    if (pending || failed) return
    const n = Math.min(count, remaining, FILE_DIFF_LINES_PAGE_MAX)
    if (n <= 0) return
    setPress({ goal: shown + n, until: chunks.length + PAGES_PER_PRESS })
    setChunks(prev => [...prev, { start: gap.newFrom + shown, count: n }])
  }
  const patches = useMemo(() => contextPatches(fileName, gap, pages), [fileName, gap, pages])
  return (
    <div data-testid="large-diff-gap">
      {/* One surface per page read: a page is bounded, the pages together are not. */}
      {patches.map(({ start, patch }) => <PierrePatch key={start} patch={patch} options={options} />)}
      {cuts.map(cut => (
        <LineCutNotice key={cut.line} lineBytes={cut.bytes} path={path} canDownload={canDownload}
          part={typeof cut.next_offset === 'number' ? { diffId, side: 'new', line: cut.line, offset: cut.next_offset } : undefined} />
      ))}
      {failed && (
        <div className="px-3 py-2">
          {/* No hand-off: the composer and the file panel beside this view may hold unsaved drafts. */}
          <ErrorNotice variant="inline" message={i18nT('components.largeDiff.lines_failed')} testId="large-diff-lines-error"
            actions={<Btn onClick={retry}>{i18nT('components.largeDiff.retry')}</Btn>} />
        </div>
      )}
      {remaining > 0 && !failed && (
        <div className="flex items-center gap-2 px-3 py-1 bg-bg-elevated border-y border-border text-[12px] text-muted">
          <UnfoldVertical size={13} aria-hidden className="shrink-0" />
          <span className="flex-1 min-w-0 truncate">{i18nT('components.largeDiff.unchanged_hidden', { hidden: fmtNumber(remaining) })}</span>
          {/* The bar names the count, so a gap one step covers offers "all", not "20 more" of fewer. */}
          <Btn className="h-[24px] text-[12px]" busy={pending} onClick={() => add(CONTEXT_STEP)}>
            {remaining <= CONTEXT_STEP ? i18nT('components.largeDiff.show_all_lines') : i18nT('components.largeDiff.show_more_lines')}
          </Btn>
          {/* One press asks for at most one lines page of lines, read in at most PAGES_PER_PRESS pages, so a gap of millions of lines never becomes thousands of requests. */}
          {remaining > CONTEXT_STEP && (
            <Btn className="h-[24px] text-[12px]" busy={pending} onClick={() => add(FILE_DIFF_LINES_PAGE_MAX)}>
              {remaining <= FILE_DIFF_LINES_PAGE_MAX ? i18nT('components.largeDiff.show_all_lines') : i18nT('components.largeDiff.show_many_lines', { lines: fmtNumber(FILE_DIFF_LINES_PAGE_MAX) })}
            </Btn>
          )}
        </div>
      )}
    </div>
  )
}
