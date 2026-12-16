/**
 * The App Store detail page's handling of a `git_unavailable` install refusal.
 *
 * The page hands every failed install result to `capture`, and a failed update's
 * error to `captureError`, which keep the refusal's `downloadUrl` (git's download
 * page for the gateway host's OS) and say whether git's absence refused it.
 * `notice` renders the git notice while the journaled error carries that code,
 * with the link and an in-place Retry.
 */
import { useState, type ReactNode } from 'react'
import { ApiError } from '../api/apiError'
import type { InstallStreamResult } from '../api/client/apps'
import GitMissingNotice, { GIT_UNAVAILABLE } from '../components/appstore/GitMissingNotice'
import type { ErrorReport } from '../utils/errorReport'

type RefusedOp = 'install' | 'update'
type NoticeProps = { name: string; busy: boolean; onRetry: (op: RefusedOp) => void; onDismiss: () => void }

export function useGitMissingRefusal(): {
  capture: (result: Partial<InstallStreamResult>) => boolean
  captureError: (e: unknown) => boolean
  notice: (report: ErrorReport | undefined, props: NoticeProps) => ReactNode
} {
  const [downloadUrl, setDownloadUrl] = useState('')
  const [op, setOp] = useState<RefusedOp>('install')
  const capture = (result: Partial<InstallStreamResult>, refused: RefusedOp = 'install') => {
    setDownloadUrl(typeof result.downloadUrl === 'string' ? result.downloadUrl : '')
    setOp(refused)
    return result.code === GIT_UNAVAILABLE
  }
  return {
    capture: (result) => capture(result),
    captureError: (e) => {
      try { return capture(e instanceof ApiError ? JSON.parse(e.body) ?? {} : {}, 'update') } catch { return capture({}, 'update') }
    },
    notice: (report, { onRetry, ...props }) => (report?.code === GIT_UNAVAILABLE
      ? <GitMissingNotice downloadUrl={downloadUrl} report={report} onRetry={() => onRetry(op)} {...props} />
      : null),
  }
}
