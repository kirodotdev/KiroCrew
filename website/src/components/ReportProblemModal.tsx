import { useId, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import {
  CheckCircle2,
  AlertCircle,
  Download,
  ExternalLink,
  Loader2,
  Lock,
} from 'lucide-react'
import { Btn, Toggle } from './ui'
import Modal from './Modal'
import { api, ApiError } from '../api/client'

import { i18nT } from '../i18n/t'
import { Trans } from 'react-i18next'
import { fmtNumber } from '../i18n/format'

type CollectResult = Awaited<ReturnType<typeof api.collectDiagnostics>>

interface ReportProblemModalProps {
  open: boolean
  onClose: () => void
  /**
   * Text the "What happened?" note starts with, and returns to after a close.
   * A surface that already knows what went wrong (the crash notice) passes it
   * so the report does not open blank; the user can still edit or clear it.
   */
  initialNote?: string
}

/**
 * The "Report a Problem" flow, shared by every surface that offers it.
 *
 * Three entry points mount this same modal — Settings › About › Support
 * (`ReportProblemCard`), the nav rail's "Report issue" link
 * (`shell/nav/railChrome.tsx`) and the crash notice (`CrashReportNotice`) —
 * so a user who reaches for the rail gets the redacted bundle instead of a bare
 * link to the issue tracker. Keeping ONE component means the collect call, the
 * redaction notice, and the deliveries can never drift between surfaces.
 *
 * Calls the shared diagnostics collector (the same engine behind
 * `kirocrew doctor --bundle`): collects gateway + kiro-cli logs and crash
 * reports, scrubs secrets, zips them, and offers two deliveries — download the
 * bundle, or open a pre-filled GitHub issue. The saved path is shown above the
 * actions, so a local user can find the bundle on disk without a third button
 * in the row (the two-button-per-row cap).
 */
export default function ReportProblemModal({ open, onClose, initialNote = '' }: ReportProblemModalProps) {
  const [note, setNote] = useState(initialNote)
  const [includeLogs, setIncludeLogs] = useState(true)
  const logsHintId = useId()
  const [result, setResult] = useState<CollectResult | null>(null)
  const [error, setError] = useState('')

  const mut = useMutation({
    mutationFn: () => api.collectDiagnostics({ note, include_logs: includeLogs }),
    onMutate: () => {
      setError('')
      setResult(null)
    },
    onSuccess: (r) => setResult(r),
    onError: (e) =>
      setError(
        e instanceof ApiError
          ? e.message
          : i18nT('components.reportProblemModal.collect_failed'),
      ),
  })

  const close = () => {
    if (mut.isPending) return
    onClose()
    // Reset for the next open (after the close animation).
    window.setTimeout(() => {
      setResult(null)
      setError('')
      setNote(initialNote)
    }, 200)
  }

  return (
    <Modal
      open={open}
      onClose={close}
      guardAccidentalDismiss={note !== initialNote && !result && !mut.isPending}
      title={i18nT('components.reportProblemModal.report_a_problem')}
      maxWidth={560}
      footer={
        result ? (
          <Btn primary onClick={close}>
            {i18nT('components.reportProblemModal.done')}
          </Btn>
        ) : (
          <>
            <Btn onClick={close} disabled={mut.isPending}>
              {i18nT('components.reportProblemModal.cancel')}
            </Btn>
            <Btn primary disabled={mut.isPending} onClick={() => mut.mutate()}>
              {mut.isPending ? (
                <>
                  <Loader2 size={13} className="lucide-inline animate-spin" />{' '}
                  {i18nT('components.reportProblemModal.collecting')}
                </>
              ) : (
                i18nT('components.reportProblemModal.create_report')
              )}
            </Btn>
          </>
        )
      }
    >
      {!result ? (
        <div className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <span className="text-[13px] text-text font-medium">
              {i18nT('components.reportProblemModal.what_happened')}
            </span>
            <textarea
              aria-label={i18nT('components.reportProblemModal.what_happened')}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder={i18nT('components.reportProblemModal.note_placeholder')}
              rows={3}
              disabled={mut.isPending}
              className="text-sm px-2.5 py-2 rounded-md bg-bg border border-border resize-none"
            />
          </div>

          <div className="flex items-center justify-between gap-4">
            <div>
              <div className="text-[13px] text-text font-medium">
                {i18nT('components.reportProblemModal.include_recent_logs')}
              </div>
              <div id={logsHintId} className="text-[12px] text-muted">
                {i18nT('components.reportProblemModal.include_logs_hint')}
              </div>
            </div>
            <Toggle checked={includeLogs} onChange={setIncludeLogs} disabled={mut.isPending} label={i18nT('components.reportProblemModal.include_recent_logs')} describedBy={logsHintId} />
          </div>

          <div
            className="text-[12px] text-muted rounded-md border border-border px-3 py-2 flex items-start gap-2"
            style={{ background: 'var(--ok-subtle)' }}
          >
            <Lock size={13} className="lucide-inline mt-0.5 shrink-0" />
            <span>{i18nT('components.reportProblemModal.redaction_notice')}</span>
          </div>

          {error && (
            <div className="text-[13px] text-danger flex items-center gap-1.5">
              <AlertCircle size={13} className="lucide-inline" /> {error}
            </div>
          )}
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          <div className="text-[13px] text-ok flex items-center gap-1.5">
            <CheckCircle2 size={14} className="lucide-inline" />{' '}
            {i18nT('components.reportProblemModal.diagnostics_ready', {
              secrets: i18nT('components.reportProblemModal.diagnostics_secrets_redacted', {
                count: result.total_redactions,
                n: fmtNumber(result.total_redactions),
              }),
              where: i18nT('components.reportProblemModal.diagnostics_in_files', {
                count: result.included.length,
                n: fmtNumber(result.included.length),
              }),
            })}
          </div>
          <div className="text-[12px] text-muted break-all">
            <Trans i18nKey="components.reportProblemModal.saved_to_path" components={{ path: <code>{result.zip_path}</code> }} />
          </div>
          <div className="flex flex-wrap gap-2">
            <a href={result.download_url} download>
              <Btn>
                <Download size={13} className="lucide-inline" />{' '}
                {i18nT('components.reportProblemModal.download_zip')}
              </Btn>
            </a>
            <a href={result.github_issue_url} target="_blank" rel="noopener noreferrer">
              <Btn primary>
                <ExternalLink size={13} className="lucide-inline" />{' '}
                {i18nT('components.reportProblemModal.open_github_issue')}
              </Btn>
            </a>
          </div>
          <div className="text-[12px] text-muted">
            {i18nT('components.reportProblemModal.prefill_hint')}
          </div>
        </div>
      )}
    </Modal>
  )
}
