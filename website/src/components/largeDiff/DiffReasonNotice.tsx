import { useState } from 'react'
import { apiErrorCode } from '../../api/apiError'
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

/** A `base_missing` detail that has a sentence of its own: the base is there,
 *  or was never there, for a reason the reader can act on. */
function baseMissingMessage(detail: string | undefined, ref: string | undefined): string {
  switch (detail) {
    case 'unknown_ref':
    case 'invalid_ref':
      return ref
        ? i18nT('components.largeDiff.reason_unknown_ref', { ref })
        : i18nT('components.largeDiff.reason_base_missing')
    // The gateway refused the revision's spelling before asking git, so it may exist.
    case 'invalid_base': return i18nT('components.largeDiff.reason_invalid_base')
    case 'unmerged': return i18nT('components.largeDiff.reason_unmerged')
    case 'still_changing': return i18nT('components.largeDiff.reason_still_changing')
    case 'no_snapshot':
    case 'no_recorded_change':
    case 'not_edited':
      return i18nT('components.largeDiff.reason_no_snapshot')
    default: return i18nT('components.largeDiff.reason_base_missing')
  }
}

/** The reason a failed summary REQUEST (the gateway answered 4xx with a code, rather
 *  than a summary with `status: 'error'`) says in the notice's own words, so the
 *  reader sees why and gets the action that helps; undefined for a code that has no
 *  sentence of its own (a network failure, a 5xx), which keeps the plain retry. */
export function requestFailureReason(error: unknown): { reason: FileDiffReason; detail?: string } | undefined {
  switch (apiErrorCode(error)) {
    // Neither side exists: the file is gone, so compare with something else.
    case 'not_found': return { reason: 'base_missing' }
    case 'not_edited': return { reason: 'base_missing', detail: 'not_edited' }
    // A ref the gateway refuses (too long, or not a ref at all) before git reads it:
    // it may still exist, so the sentence says the name was refused, with the picker.
    case 'invalid_base': return { reason: 'base_missing', detail: 'invalid_base' }
    // A path the policy refuses (`access_denied`, `unc_path_refused`) or a transcript that
    // cannot be read (a 503) has no sentence that would be true here, and a retry of the
    // same request repeats it: they keep the generic notice.
    default: return undefined
  }
}

/** Resolved at render, so a language switch re-renders it. `detail` is the
 *  gateway's code for why; `ref` the commit, branch or tag the reader typed. */
export function reasonMessage(reason: FileDiffReason | undefined, detail?: string, ref?: string): string {
  switch (reason) {
    case 'timeout': return i18nT('components.largeDiff.reason_timeout')
    case 'unsafe_repo_driver': return i18nT('components.largeDiff.reason_unsafe_repo_driver')
    case 'too_large': return i18nT('components.largeDiff.reason_too_large')
    case 'not_git': return i18nT('components.largeDiff.reason_not_git')
    case 'unreadable': return i18nT('components.largeDiff.reason_unreadable')
    case 'base_missing': return baseMissingMessage(detail, ref)
    case 'snapshot_expired': return i18nT('components.largeDiff.reason_snapshot_expired')
    case 'unsupported': return i18nT('components.largeDiff.reason_unsupported')
    default: return i18nT('components.largeDiff.reason_unknown')
  }
}

/**
 * Why there is no diff to draw, said as itself, with the one action that helps.
 * `detail` is the gateway's code for the cause. It picks the sentence; only a
 * repository driver's name (which the reader set up, and can look for) is
 * shown as stored text under it. Any other code is kept on the element for a
 * bug report, never drawn: `unknown_ref` under a sentence explains nothing.
 */
export default function DiffReasonNotice({ reason, detail, baseRef, path, canDownload, onRetry, onChooseBase }: {
  reason: FileDiffReason | undefined
  detail?: string
  /** The commit, branch or tag the reader asked to compare with, when there is one. */
  baseRef?: string
  path: string
  /** The current file exists, so a download has something to fetch. */
  canDownload: boolean
  onRetry: () => void
  onChooseBase: () => void
}) {
  const [downloadError, setDownloadError] = useState<string | null>(null)
  const action: ReasonAction = reason ? REASON_ACTION[reason] : 'retry'
  const shownDetail = reason === 'unsafe_repo_driver' ? detail : undefined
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
    <div className="p-3 flex flex-col gap-2" data-testid="large-diff-reason" data-reason={reason ?? ''} data-detail={detail ?? ''}>
      {/* No hand-off: the composer and the file panel beside this view may hold unsaved drafts. */}
      <ErrorNotice
        message={reasonMessage(reason, detail, baseRef)}
        // The main read failed, so there is no diff at all, whatever the action.
        impact="blocking"
        actions={button}
        footer={shownDetail ? <span className="text-[11.5px] text-muted font-mono break-all">{shownDetail}</span> : undefined}
        testId="large-diff-reason-notice"
      />
      {/* No hand-off: the composer and the file panel beside this view may hold unsaved drafts. */}
      {downloadError && <ErrorNotice variant="inline" message={downloadError} testId="large-diff-download-error" />}
    </div>
  )
}
