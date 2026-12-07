import { useState } from 'react'
import type { FileDiffReason } from '../../api/fileDiffTypes'
import { i18nT } from '../../i18n/t'
import { downloadFileToDisk } from '../../utils/fileReadUrl'
import ErrorNotice from '../ErrorNotice'
import { Btn } from '../ui'

/** What the reader can do about each reason: compute again, take the file
 *  itself, or compare with something else. */
export type ReasonAction = 'retry' | 'download' | 'choose_base'

export const REASON_ACTION: Readonly<Record<FileDiffReason, ReasonAction>> = {
  timeout: 'retry',
  unreadable: 'retry',
  unsafe_repo_driver: 'download',
  too_large: 'download',
  unsupported: 'download',
  not_git: 'choose_base',
  base_missing: 'choose_base',
  snapshot_expired: 'choose_base',
}

/** Resolved at render, so a language switch re-renders it. */
export function reasonMessage(reason: FileDiffReason | undefined): string {
  switch (reason) {
    case 'timeout': return i18nT('components.largeDiff.reason_timeout')
    case 'unsafe_repo_driver': return i18nT('components.largeDiff.reason_unsafe_repo_driver')
    case 'too_large': return i18nT('components.largeDiff.reason_too_large')
    case 'not_git': return i18nT('components.largeDiff.reason_not_git')
    case 'unreadable': return i18nT('components.largeDiff.reason_unreadable')
    case 'base_missing': return i18nT('components.largeDiff.reason_base_missing')
    case 'snapshot_expired': return i18nT('components.largeDiff.reason_snapshot_expired')
    case 'unsupported': return i18nT('components.largeDiff.reason_unsupported')
    default: return i18nT('components.largeDiff.reason_unknown')
  }
}

/**
 * Why there is no diff to draw, said as itself, with the one action that helps.
 * `detail` is the gateway's own wording (a timeout's limit, the driver's name),
 * shown as stored text under the sentence.
 */
export default function DiffReasonNotice({ reason, detail, path, canDownload, onRetry, onChooseBase }: {
  reason: FileDiffReason | undefined
  detail?: string
  path: string
  /** The current file exists, so a download has something to fetch. */
  canDownload: boolean
  onRetry: () => void
  onChooseBase: () => void
}) {
  const [downloadError, setDownloadError] = useState<string | null>(null)
  const action: ReasonAction = reason ? REASON_ACTION[reason] : 'retry'
  let button = null
  if (action === 'retry') {
    button = <Btn onClick={onRetry} data-testid="large-diff-retry">{i18nT('components.largeDiff.retry')}</Btn>
  } else if (action === 'download' && canDownload) {
    button = (
      <Btn onClick={() => { setDownloadError(null); void downloadFileToDisk(path, setDownloadError) }} data-testid="large-diff-download">
        {i18nT('components.largeDiff.download')}
      </Btn>
    )
  } else if (action === 'choose_base') {
    button = <Btn onClick={onChooseBase} data-testid="large-diff-choose-base">{i18nT('components.largeDiff.choose_base')}</Btn>
  }
  return (
    <div className="p-3 flex flex-col gap-2" data-testid="large-diff-reason" data-reason={reason ?? ''}>
      {/* No hand-off: the composer and the file panel beside this view may hold unsaved drafts. */}
      <ErrorNotice
        message={reasonMessage(reason)}
        // The main read failed, so there is no diff at all, whatever the action.
        impact="blocking"
        actions={button}
        footer={detail ? <span className="text-[11.5px] text-muted font-mono break-all">{detail}</span> : undefined}
        testId="large-diff-reason-notice"
      />
      {downloadError && <ErrorNotice variant="inline" message={downloadError} testId="large-diff-download-error" />}
    </div>
  )
}
