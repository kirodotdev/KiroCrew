import { useState } from 'react'
import { Scissors } from 'lucide-react'
import { fmtBytes } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { downloadFileToDisk } from '../../utils/fileReadUrl'
import ErrorNotice from '../ErrorNotice'
import { Btn } from '../ui'

/**
 * Says that a segment holds a line the gateway cut (`line_cut`): the line is
 * longer than one segment may carry, so only its start is drawn. The whole
 * line is in the file itself, so the action is the file's download.
 */
export default function LineCutNotice({ lineBytes, path, canDownload }: {
  /** The cut line's full length in bytes (`line_bytes`), when the gateway sent it. */
  lineBytes?: number
  path: string
  /** The current file exists, so a download has something to fetch. */
  canDownload: boolean
}) {
  const [downloadError, setDownloadError] = useState<string | null>(null)
  const message = typeof lineBytes === 'number'
    ? i18nT('components.largeDiff.line_cut', { size: fmtBytes(lineBytes) })
    : i18nT('components.largeDiff.line_cut_unknown')
  return (
    <div className="flex flex-col gap-1 px-3 py-1.5 bg-bg-elevated border-b border-border" data-testid="large-diff-line-cut">
      <div className="flex items-center gap-2 text-[12px] text-muted" role="note">
        <Scissors size={13} aria-hidden className="shrink-0" />
        <span className="flex-1 min-w-0">{message}</span>
        {canDownload && (
          <Btn className="h-[24px] text-[12px]" onClick={() => { setDownloadError(null); void downloadFileToDisk(path, setDownloadError) }} data-testid="large-diff-line-cut-download">
            {i18nT('components.largeDiff.download')}
          </Btn>
        )}
      </div>
      {/* No hand-off: the composer and the file panel beside this view may hold unsaved drafts. */}
      {downloadError && <ErrorNotice variant="inline" message={downloadError} testId="large-diff-line-cut-download-error" />}
    </div>
  )
}
