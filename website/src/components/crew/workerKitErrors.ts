/**
 * The words a failure of a Bot's worker-kit or capabilities routes shows (Add
 * abilities, and the Abilities pane's load and Remove errors). Both refuse with
 * a machine `code` (`stale_revision`, `invalid_spec`, …) that is also their
 * `error`, so the raw message is an identifier, never a sentence. Each known
 * code reads as a localized sentence saying what to do; any other failure (an
 * owner-only refusal, a dropped connection) keeps the message the transport
 * already made readable. A refusal about one field or rule carries it as
 * `detail`, and the sentence names it.
 */
import { i18nT } from '../../i18n/t'
import { ApiError, apiErrorCode } from '../../api/apiError'
import { isDeadlineError } from '../../api/queryClient'

// The write tool's `fallbackAction`, under any spelling of the write tool's key
// (kiro-cli's `write` alias group). A bot keeps it only when it is `deny`, so
// this refusal can say how to fix the agent instead of only to pick another.
const WRITE_FALLBACK = /^toolsSettings\.(write|fsWrite|fs_write)\.fallbackAction$/

/**
 * The write `fallbackAction` field a refusal names when it is the only thing the
 * bot can't keep, or `''`. The pane then offers to add the agent without it.
 */
export function refusedWriteFallback(err: unknown): string {
  if (apiErrorCode(err) !== 'template_restrictions_uncarried') return ''
  const detail = refusalField(err, 'detail')
  return WRITE_FALLBACK.test(detail) ? detail : ''
}

function uncarriedText(detail: string): string {
  if (!detail) return i18nT('crewWorkerKit.error_template_restrictions_uncarried')
  if (WRITE_FALLBACK.test(detail)) {
    return i18nT('crewWorkerKit.error_template_write_fallback_not_deny')
  }
  return i18nT('crewWorkerKit.error_template_restrictions_uncarried_named', { fields: detail })
}

// Literal keys, so the catalog gates can see each one.
const CODE_TEXT: Record<string, (detail: string, file: string) => string> = {
  stale_revision: () => i18nT('crewWorkerKit.error_stale_revision'),
  revision_required: () => i18nT('crewWorkerKit.error_revision_required'),
  template_required: () => i18nT('crewWorkerKit.error_template_required'),
  template_unreadable: detail => (detail
    ? i18nT('crewWorkerKit.error_template_unreadable_field', { field: detail })
    : i18nT('crewWorkerKit.error_template_unreadable')),
  template_restrictions_uncarried: uncarriedText,
  template_policy_backend_unsupported: detail => i18nT('crewWorkerKit.error_template_policy_backend', { fields: detail }),
  invalid_spec: (detail, file) => {
    if (!detail) return i18nT('crewWorkerKit.error_invalid_spec')
    return file
      ? i18nT('crewWorkerKit.error_invalid_spec_field_file', { field: detail, file })
      : i18nT('crewWorkerKit.error_invalid_spec_field', { field: detail })
  },
  spec_too_large: (detail, file) => (file
    ? i18nT('crewWorkerKit.error_spec_too_large_file', { field: detail, file })
    : i18nT('crewWorkerKit.error_spec_too_large', { field: detail })),
  not_a_mate_file: () => i18nT('crewWorkerKit.error_not_a_mate_file'),
  invalid_json: () => i18nT('crewWorkerKit.error_invalid_request'),
  invalid_request: () => i18nT('crewWorkerKit.error_invalid_request'),
  // The GET's read of the crewmate's file did not finish in time: the same
  // load failure the Abilities pane above it names.
  capabilities_unavailable: () => i18nT('crewEditorNext.load_error'),
}

/** A string field of a refusal body (`detail`, `reason`), or `''`. */
function refusalField(err: unknown, field: 'detail' | 'file' | 'reason'): string {
  if (!(err instanceof ApiError)) return ''
  try {
    const parsed = JSON.parse(err.body) as unknown
    const value = parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>)[field] : undefined
    return typeof value === 'string' ? value : ''
  } catch {
    return ''
  }
}

/** The sentence naming a field of the Bot's file this page cannot read or
 * would make too large, or `null` for every other failure, so a pane with its
 * own generic notice still names the field the owner has to fix. */
export function specFieldErrorText(err: unknown): string | null {
  const code = apiErrorCode(err)
  if (code !== 'spec_too_large' && !(code === 'invalid_spec' && refusalField(err, 'detail'))) return null
  return CODE_TEXT[code](refusalField(err, 'detail'), refusalField(err, 'file'))
}

/** The sentence a worker-kit failure shows, or `null` when there is none. */
export function workerKitErrorText(err: unknown): string | null {
  if (!err) return null
  // A read past either deadline: the dashboard's own (the untranslated
  // `deadline exceeded`) or the gateway's (`reason: timed_out`). Both read as
  // the same load failure, with its likely causes.
  if (isDeadlineError(err) || refusalField(err, 'reason') === 'timed_out') {
    return i18nT('crewEditorNext.load_error_timed_out')
  }
  const code = apiErrorCode(err)
  if (Object.hasOwn(CODE_TEXT, code)) return CODE_TEXT[code](refusalField(err, 'detail'), refusalField(err, 'file'))
  return err instanceof Error ? err.message : String(err)
}
