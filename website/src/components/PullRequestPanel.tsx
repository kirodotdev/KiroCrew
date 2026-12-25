import { useEffect, useMemo, useRef, useState } from 'react'
import { withUnifiedPatchHeaders } from './unifiedPatchHeaders'
import {
  branchBehindHandoff,
  mergeConflictHandoff,
  rebaseRequiredHandoff,
  type MergeBlockerHandoffSource,
} from './mergeBlockerHandoff.prompt'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertCircle,
  ArrowRight,
  Check,
  ChevronDown,
  ChevronRight,
  Circle,
  ExternalLink,
  GitCommitHorizontal,
  GitMerge,
  GitPullRequest,
  GitPullRequestClosed,
  GitPullRequestDraft,
  Loader,
  RefreshCw,
  SkipForward,
  TriangleAlert,
  X,
  XCircle,
} from 'lucide-react'
import { usePullRequestClient } from './pullRequestClient'
import type {
  PullRequestCheck,
  PullRequestComment,
  PullRequestFile,
  PullRequestSource,
  PullRequestStatus,
  PullRequestStatusBatch,
} from '../types'
import {
  findSourceForUrl,
  MAX_PULL_REQUEST_SOURCES,
  sourceInstanceHost,
  sourceLinkKey,
  type PullRequestLink,
} from '../utils/pullRequestLinks'
import { sourceProviderMeta, sourceTabQualifier } from '../utils/sourceProviderMeta'
import CopyBranchButton from './CopyBranchButton'
import SecretNameCopy from './SecretNameCopy'
import { PierrePatch } from '../pierre'
import SourceProviderMark from './SourceProviderMark'
import { timeAgo } from '../utils/timeAgo'
import MarkdownRenderer from './MarkdownRenderer'
import CommentThreads from './CommentThreads'
import { Btn } from './ui'
import { useRovingTabs } from './Tablist'


import { fmtList } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { pullRequestErrorDetails } from '../utils/pullRequestErrors'
import ErrorNotice from './ErrorNotice'
import { useLatestMutationError } from '../utils/latestMutationError'
const CHECK_POLL_BASE_MS = 10_000
const CHECK_POLL_MAX_MS = 60_000
/** How long an UNMOUNTED detail payload survives in the query cache. React
 *  Query's default is five minutes, which is shorter than a typical gap between
 *  two looks at the same pull request — so reopening the panel after a coffee
 *  break started from a spinner and re-ran the provider fanout although nothing
 *  had changed. A remount now renders the retained payload at once and
 *  revalidates in the background (`refetchOnMount: 'always'` on the detail
 *  query), so a long retention buys instant paint without presenting stale
 *  data as final. Bounded so a day of browsing PRs cannot grow the cache
 *  without limit. */
export const SOURCE_DETAIL_GC_MS = 60 * 60_000
/** Retained detail data older than this is revalidated in the background when
 *  the panel mounts. Matches the gateway's full-payload cache window: inside
 *  it a refetch would return the same cached bytes, so it is not sent. */
export const SOURCE_REMOUNT_REVALIDATE_MS = 30_000
// Strip-wide status poll. Steady state is paced by the TTL the server reports
// for its chip-status cache (falling back to 60s when absent), so the client
// never hardcodes a copy of it. While the server says a background refresh is in
// flight the panel polls again quickly instead — otherwise a state change that
// lands just after a poll would stay invisible for a further full TTL.
const STATUS_POLL_FALLBACK_MS = 60_000
const STATUS_POLL_MIN_MS = 5_000
const STATUS_POLL_MAX_MS = 300_000
const STATUS_FOLLOWUP_MS = 5_000
/** First delay after a failed poll; doubles per consecutive failure up to
 *  STATUS_POLL_MAX_MS. Polling is never abandoned — a transient network or
 *  gateway blip must not freeze the strip's glyphs until the user intervenes. */
const STATUS_ERROR_BACKOFF_MS = 30_000
/** Retries allowed when the gateway reports it is at its concurrent-fetch
 *  ceiling (`code: source_busy`). The server already waited its own admission
 *  budget before answering, so these are spaced attempts at a ceiling that
 *  clears as in-flight fetches complete — not a tight poll. Bounded so a
 *  genuinely saturated gateway still surfaces the error instead of spinning. */
const SOURCE_BUSY_RETRIES = 2
const SOURCE_BUSY_RETRY_BASE_MS = 2_000
/** Consecutive in-flight-refresh polls allowed at the fast interval before
 *  falling back to TTL pacing — bounds a provider that never settles. */
export const STATUS_FOLLOWUP_MAX = 3

/** Delay until the next strip-status poll: bounded exponential backoff while
 * polls are failing, the fast follow-up while the server reports a refresh in
 * flight (bounded by STATUS_FOLLOWUP_MAX), otherwise the server-reported cache
 * TTL clamped to a sane range. */
export function statusPollDelay(
  batch: PullRequestStatusBatch | undefined,
  consecutiveFollowups: number,
  consecutiveFailures = 0,
): number {
  if (consecutiveFailures > 0) {
    return Math.min(
      STATUS_ERROR_BACKOFF_MS * 2 ** (consecutiveFailures - 1),
      STATUS_POLL_MAX_MS,
    )
  }
  if (batch?.refreshing?.length && consecutiveFollowups <= STATUS_FOLLOWUP_MAX) {
    return STATUS_FOLLOWUP_MS
  }
  const ttl = Number(batch?.ttlSecs)
  const paced = Number.isFinite(ttl) && ttl > 0 ? ttl * 1000 : STATUS_POLL_FALLBACK_MS
  return Math.min(Math.max(paced, STATUS_POLL_MIN_MS), STATUS_POLL_MAX_MS)
}
export const CHECK_POLL_MAX_FAILURES = 3

export function pullRequestCheckPollDelay(
  checks: PullRequestCheck[] | undefined,
  failureCount: number,
): number | false {
  if (!checks?.some(check => check.bucket === 'pending')) return false
  if (failureCount >= CHECK_POLL_MAX_FAILURES) return false
  return Math.min(CHECK_POLL_BASE_MS * (2 ** failureCount), CHECK_POLL_MAX_MS)
}
type SourceTab = 'changes' | 'description' | 'commits' | 'checks' | 'reviews'

function age(value: string): string {
  const ms = Date.parse(value)
  return timeAgo(Number.isFinite(ms) ? ms / 1000 : 0)
}

/** Whether a failed source read is worth another attempt.
 *
 * Only admission pressure retries. A provider error (not authenticated, PR gone,
 * malformed payload) is a message the user has to act on, so retrying it just
 * delays that; `source_busy` instead means the gateway was at its
 * concurrent-fetch memory ceiling, which clears on its own as in-flight fetches
 * complete. */
export function shouldRetrySourceRead(failureCount: number, error: unknown): boolean {
  return pullRequestErrorDetails(error).sourceBusy && failureCount < SOURCE_BUSY_RETRIES
}

/** Backoff for a `source_busy` retry: 2s, then 4s. */
export function sourceBusyRetryDelay(failureCount: number): number {
  return SOURCE_BUSY_RETRY_BASE_MS * 2 ** failureCount
}

function safeExternalUrl(value: string): string | undefined {  if (!value) return undefined
  try {
    const url = new URL(value)
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : undefined
  } catch {
    return undefined
  }
}

export interface PullRequestMergeBlocker {
  tone: 'danger' | 'warn'
  title: string
  detail: string
  /** Prefilled chat handoff for blockers the agent can act on. */
  handoff?: string
}

/** Derive the merge blocker to surface for an open pull request, or null when
 * nothing blocks the merge (or the PR is not plainly open — draft, merged,
 * closed, locked, ... — where merge state is either expected or moot).
 * Conflicts and behind-base are agent-actionable and carry a chat handoff;
 * branch-protection blocks need a human. The behind handoff deliberately
 * avoids history rewriting (merge base into head); rebase + force-push is
 * reserved for genuine conflicts. */
export function pullRequestMergeBlocker(source: PullRequestSource): PullRequestMergeBlocker | null {
  // A provider that does not report merge state has nothing to block on, and a
  // banner derived from absent fields would read as "clean" or invent a blocker.
  if (!sourceProviderMeta(source.provider).capabilities.mergeState) return null
  // GitLab reports open MRs as 'opened'; the full payload carries the raw
  // provider state (matching stateTone below), so accept both spellings.
  const state = source.state.toLowerCase()
  if ((state !== 'open' && state !== 'opened') || source.mergedAt || source.draft) return null
  const base = source.baseBranch || 'the base branch'
  // The handoff bodies are agent-facing prompts, so they live in the
  // `*.prompt.ts` module beside this file; only the banner copy is translated.
  const handoffSource: MergeBlockerHandoffSource = {
    provider: source.provider,
    title: source.title,
    headBranch: source.headBranch,
    label: sourceProviderMeta(source.provider).refLabel(source.number),
    base,
    sourceUrl: safeExternalUrl(source.url) ?? '',
  }
  if (source.mergeable === 'conflicting') {
    return {
      tone: 'danger',
      title: i18nT('components.pullRequestPanel.merge_conflicts'),
      detail: i18nT('components.pullRequestPanel.merge_conflicts_detail', { base }),
      handoff: mergeConflictHandoff(handoffSource),
    }
  }
  if (source.mergeStateStatus === 'need_rebase') {
    // The project requires a rebase (a fast-forward-only merge method on
    // GitLab, or a fast-forward-only Gerrit project) -- a merge commit cannot
    // unblock it.
    return {
      tone: 'warn',
      title: i18nT('components.pullRequestPanel.rebase_required'),
      detail: i18nT('components.pullRequestPanel.rebase_required_detail', { base }),
      handoff: rebaseRequiredHandoff(handoffSource),
    }
  }
  if (source.mergeStateStatus === 'behind') {
    return {
      tone: 'warn',
      title: i18nT('components.pullRequestPanel.branch_is_behind'),
      detail: i18nT('components.pullRequestPanel.branch_is_behind_detail', { base }),
      handoff: branchBehindHandoff(handoffSource),
    }
  }
  if (source.mergeStateStatus === 'blocked') {
    // GitHub reports `blocked` while required checks are still running, which
    // the generic branch-protection copy cannot distinguish from a missing
    // approval. Say checks are still running when any are, and lead with the
    // failure when one has already failed, so a red check is never hidden
    // behind "still running". Only GitHub gets this copy: GitLab reports a
    // merge-gating running pipeline as `unstable`, so a GitLab `blocked` with
    // jobs running is blocked by something else (approvals, open discussions)
    // and keeps the generic copy, as does every other provider.
    const checks = source.provider === 'github' ? source.checks || [] : []
    const running = checks.filter(checkInFlight).length
    const failed = checks.filter(check => check.bucket === 'failed').length
    if (running > 0 && failed > 0) {
      return {
        tone: 'danger',
        title: i18nT('components.pullRequestPanel.checks_failed_others_still_running'),
        detail: i18nT('components.pullRequestPanel.checks_failed_still_running_detail', { failed, running, total: checks.length }),
      }
    }
    if (running > 0) {
      return {
        tone: 'warn',
        title: i18nT('components.pullRequestPanel.merge_blocked'),
        detail: i18nT('components.pullRequestPanel.waiting_on_checks_detail'),
      }
    }
    // Gerrit has no branch protection: a change that is open, mergeable and not
    // submittable is waiting on the votes its submit rules require, and the
    // verb Gerrit uses for landing it is "submit".
    if (source.provider === 'gerrit') {
      return {
        tone: 'warn',
        title: i18nT('components.pullRequestPanel.submit_blocked'),
        detail: i18nT('components.pullRequestPanel.submit_requirements_not_met'),
      }
    }
    return {
      tone: 'warn',
      title: i18nT('components.pullRequestPanel.merge_blocked'),
      detail: i18nT('components.pullRequestPanel.branch_protection_requirements_approving_reviews'),
    }
  }
  return null
}

function stateTone(source: PullRequestSource): string {
  const state = source.state.toLowerCase()
  if (source.mergedAt || state === 'merged') return 'bg-aim/15 text-aim'
  if (state === 'open' || state === 'opened') return 'bg-ok/15 text-ok-text'
  return 'bg-bg-hover text-muted'
}

export function stateLabel(source: PullRequestSource): string {
  const state = source.state.toLowerCase()
  // Terminal states win over draft, matching pullRequestLifecycleState below:
  // GitLab keeps `draft` set on a merge request that was closed while still a
  // draft, and the badge must not contradict the tab's lifecycle glyph.
  if (source.mergedAt || state === 'merged') return i18nT('components.pullRequestPanel.merged')
  if (state === 'closed') return i18nT('components.pullRequestPanel.closed')
  if (source.draft) return i18nT('components.pullRequestPanel.draft')
  const label = source.state || 'Open'
  return label.charAt(0).toUpperCase() + label.slice(1).toLowerCase()
}

type LifecycleState = NonNullable<PullRequestStatus['state']>

/** Lifecycle state of a fully loaded pull request, in the same vocabulary the
 * lightweight status endpoint uses — so the selected tab's chip can be driven by
 * the authoritative payload instead of waiting for the next status poll.
 * Merged wins over draft: a merged pull request is terminal. Returns undefined
 * for anything outside the known set (GitLab also reports states like `locked`),
 * so the tab shows no lifecycle glyph rather than mislabeling it "Open". */
export function pullRequestLifecycleState(
  source: PullRequestSource,
): LifecycleState | undefined {
  const state = source.state.toLowerCase()
  if (source.mergedAt || state === 'merged') return 'merged'
  if (state === 'closed') return 'closed'
  if (source.draft) return 'draft'
  if (state === 'open' || state === 'opened') return 'open'
  return undefined
}

/** Roll a check list up to one CI signal, matching the backend's chip rollup
 * (any failure fails; otherwise any pending runs; otherwise passed). */
export function pullRequestCiSignal(
  checks: PullRequestCheck[] | undefined,
): PullRequestStatus['ci'] {
  if (!checks?.length) return undefined
  if (checks.some(check => check.bucket === 'failed')) return 'failed'
  if (checks.some(check => check.bucket === 'pending')) return 'running'
  return 'passed'
}

/** Whether one check is still running: bucketed `pending` and not a manual
 * gate. A GitLab required manual job is bucketed `pending` with status
 * `MANUAL`; it waits on a person, so it is never "running". */
export function checkInFlight(check: PullRequestCheck): boolean {
  return check.bucket === 'pending' && (check.status || '').toUpperCase() !== 'MANUAL'
}

/** A merge field the provider actually answered, or undefined.
 *
 * Both `''` and `'unknown'` are non-answers rather than values (see
 * `PullRequestSource.mergeable`): `''` is the provider omitting the field, and
 * `'unknown'` is GitHub reporting that it has not finished computing the merge
 * commit yet -- a transient state every push re-enters. Neither may overwrite a
 * value that WAS settled, or the pair would flicker off and back on through the
 * recompute window. */
const settledMergeField = (value: string | undefined): string | undefined =>
  (value && value !== 'unknown' ? value : undefined)

/** The status entry for the SELECTED pull request: its cached chip status with
 * the fields the full payload can speak to layered on top.
 *
 * A per-FIELD preference, not a whole-record replacement. Both sides describe
 * the same pull request, but neither is a superset of the other -- the payload
 * is fresher and user-refreshable, while the cache is the only source for
 * anything this panel does not recompute. Rebuilding the record from the
 * payload alone silently dropped every field it does not mention (the settled
 * `mergeable` / `mergeStateStatus` pair), and dropped it for the selected
 * source ONLY, so the one tab with the most authoritative data behind it was
 * the one carrying the least.
 *
 * Two rules keep the fallback from being worse than the drop it replaces:
 *
 *  - an UNSETTLED payload field keeps the cached one rather than erasing it,
 *    the same keep-known rule `keptCi` applies to CI below and the backend's
 *    `record_full_payload_status` applies on the other side of the wire;
 *  - a TERMINAL pull request carries no merge pair at all. Mergeability is a
 *    question about a merge that can still happen, so once merged or closed a
 *    retained `conflicting` is not stale data, it is an answer to a question
 *    nobody asked. `SourceTabState` suppresses CI on the same predicate and for
 *    the same reason -- the lifecycle glyph is the terminal signal.
 */
/** A source's partial sections split by cause. A failed read is an error the
 *  panel shows through `ErrorNotice`; a section cut at a page limit failed
 *  nothing, so it stays the status note. */
export function partialSectionsByCause(source: { partialSections?: string[]; failedSections?: string[] }) {
  const failed = source.failedSections ?? []
  return { failed, truncated: (source.partialSections ?? []).filter(section => !failed.includes(section)) }
}

export function selectedSourceStatus(
  source: PullRequestSource,
  cached: PullRequestStatus | undefined,
): PullRequestStatus {
  // A degraded payload (the provider's checks read failed or truncated, so
  // `checks` is flagged in `partialSections`) carries nothing to recompute CI
  // from, so fall back to the chip status the backend deliberately kept alive
  // instead of erasing the glyph. A genuinely empty checks section (no CI
  // configured, not flagged partial) still clears a stale glyph.
  const keptCi = source.partialSections?.includes('checks') ? cached?.ci : undefined
  const state = pullRequestLifecycleState(source)
  const terminal = state === 'merged' || state === 'closed'
  // An aggregate (GitLab's pipeline status) wins over the job rollup, as in the chip's
  // projection: the job list stays faithful (an allow_failure job stays red, a second
  // page is missing). Only the three glyph values are read; others roll up the checks.
  const aggregateCi = source.ciStatus === 'running' || source.ciStatus === 'passed' || source.ciStatus === 'failed'
    ? source.ciStatus
    : undefined
  return {
    ...cached,
    state,
    ci: aggregateCi ?? pullRequestCiSignal(source.checks) ?? keptCi,
    mergeable: terminal
      ? undefined
      : (settledMergeField(source.mergeable) ?? settledMergeField(cached?.mergeable)),
    mergeStateStatus: terminal
      ? undefined
      : (settledMergeField(source.mergeStateStatus) ?? settledMergeField(cached?.mergeStateStatus)),
  }
}

/**
 * Lifecycle glyph and tone for a pull request's state.
 *
 * Presentational fields only. The display copy lives in `LIFECYCLE_LABEL_KEY`
 * below, named once so the two cannot drift apart.
 */
const LIFECYCLE_META: Record<LifecycleState, { icon: typeof GitMerge; tone: string }> = {
  merged: { icon: GitMerge, tone: 'text-aim' },
  closed: { icon: GitPullRequestClosed, tone: 'text-danger' },
  draft: { icon: GitPullRequestDraft, tone: 'text-muted' },
  open: { icon: GitPullRequest, tone: 'text-ok' },
}

/**
 * Catalog keys for the lifecycle states, flat and indexed inline at the
 * `i18nT()` call so the key gate can resolve them. Split out of
 * `LIFECYCLE_META` for that reason alone — the glyph/tone table below still
 * carries the presentational fields.
 */
const LIFECYCLE_LABEL_KEY: Record<LifecycleState, string> = {
  merged: 'components.pullRequestPanel.state_merged',
  closed: 'components.pullRequestPanel.state_closed',
  draft: 'components.pullRequestPanel.state_draft',
  open: 'components.pullRequestPanel.state_open',
}

/** Catalog keys for the CI rollup. See LIFECYCLE_LABEL_KEY for why it is flat. */
const CI_LABEL_KEY: Record<NonNullable<PullRequestStatus['ci']>, string> = {
  running: 'components.pullRequestPanel.checks_running',
  passed: 'components.pullRequestPanel.checks_passed',
  failed: 'components.pullRequestPanel.checks_failed',
}

/** Catalog keys for a changed file's `status` — GitHub's per-file vocabulary
 * (added|modified|removed|renamed|copied|changed|unchanged). The wire value was
 * printed raw and CSS-capitalized: untranslated in every locale and invisible
 * to the i18n added-lines gate. Flat and indexed inline so the key gate
 * resolves the map, like LIFECYCLE_LABEL_KEY. `?? file_status_changed` covers a
 * value outside the known set so an unmapped status still reads as a word. */
const FILE_STATUS_LABEL_KEY: Record<string, string> = {
  added: 'components.pullRequestPanel.file_status_added',
  modified: 'components.pullRequestPanel.file_status_modified',
  removed: 'components.pullRequestPanel.file_status_removed',
  renamed: 'components.pullRequestPanel.file_status_renamed',
  copied: 'components.pullRequestPanel.file_status_copied',
  changed: 'components.pullRequestPanel.file_status_changed',
  unchanged: 'components.pullRequestPanel.file_status_unchanged',
}

/** CI rollup glyph, tone, and catalog KEY. Keys not strings — see LIFECYCLE_META. */
const CI_META: Record<NonNullable<PullRequestStatus['ci']>, { icon: typeof Check; tone: string; spin?: boolean }> = {
  running: { icon: Loader, tone: 'text-warn', spin: true },
  passed: { icon: Check, tone: 'text-ok' },
  failed: { icon: XCircle, tone: 'text-danger' },
}

/** State markers for one pull-request tab in the source strip: lifecycle glyph
 * plus one health glyph while the pull request is live. Failed CI wins; a merge
 * conflict otherwise replaces pending/passed CI so an unmergeable branch never
 * reads as ready. Merged/closed suppress both CI and conflict because lifecycle
 * is the terminal signal there. `SessionSourceChips.tsx::chipStatusGlyph` applies the
 * same precedence to the sidebar chip. */
function SourceTabState({ status }: { status: PullRequestStatus | undefined }) {
  const lifecycle = status?.state
  const terminal = lifecycle === 'merged' || lifecycle === 'closed'
  const ci = terminal ? undefined : status?.ci
  const conflicting = !terminal && (
    status?.mergeable === 'conflicting' || status?.mergeStateStatus === 'dirty'
  )
  // Failed CI is already a red, actionable stop signal. Otherwise a settled
  // conflict outranks a pending/passing rollup, matching the sidebar chip.
  const showConflict = conflicting && ci !== 'failed'
  const shownCi = showConflict ? undefined : ci
  if (!lifecycle && !shownCi && !showConflict) return null
  const life = lifecycle ? LIFECYCLE_META[lifecycle] : null
  const check = shownCi ? CI_META[shownCi] : null
  const LifeIcon = life?.icon
  const CheckIcon = check?.icon
  // Resolved here, in the component body, so a language switch re-renders into
  // the new locale — LIFECYCLE_META / CI_META hold keys, not strings.
  // Indexed inline off the discriminant, not `life.labelKey`: reading the key
  // through a looked-up object is a shape `scripts/check-i18n-keys.mjs` cannot
  // resolve, which would exempt these sites from every catalog check.
  const lifeLabel = lifecycle ? i18nT(LIFECYCLE_LABEL_KEY[lifecycle]) : ''
  const checkLabel = shownCi ? i18nT(CI_LABEL_KEY[shownCi]) : ''
  const conflictLabel = showConflict ? i18nT('components.pullRequestPanel.merge_conflicts') : ''
  return (
    <>
      {LifeIcon && life && (
        <span className={`inline-flex shrink-0 ${life.tone}`} aria-label={lifeLabel} title={lifeLabel}>
          <LifeIcon className="lucide-inline" aria-hidden="true" />
        </span>
      )}
      {showConflict && (
        <span className="inline-flex shrink-0 text-danger" aria-label={conflictLabel} title={conflictLabel}>
          <TriangleAlert className="lucide-inline" aria-hidden="true" />
        </span>
      )}
      {CheckIcon && check && (
        <span className={`inline-flex shrink-0 ${check.tone}`} aria-label={checkLabel} title={checkLabel}>
          <CheckIcon className={`lucide-inline ${check.spin ? 'animate-spin' : ''}`} aria-hidden="true" />
        </span>
      )}
    </>
  )
}

/** Defer heavy subtree mounting until just after the drawer's slide-in
 * animation (120ms), so opening the panel animates with lightweight file
 * headers instead of the diff surface's first paint. */
function useDeferredMount(delayMs = 140): boolean {
  const [ready, setReady] = useState(false)
  useEffect(() => {
    const id = window.setTimeout(() => setReady(true), delayMs)
    return () => window.clearTimeout(id)
  }, [delayMs])
  return ready
}

function DiffView({ patch, path }: { patch: string; path: string }) {
  const ready = useDeferredMount()
  // The provider hands back a per-file patch body: hunks only, with no
  // `diff --git` / `---` / `+++` headers. Pierre identifies a file from those
  // headers, so synthesize them around the body.
  const filePatch = useMemo(
    () => withUnifiedPatchHeaders(path, patch),
    [patch, path],
  )
  // ChangeRow already draws the file header (path, status, +/- counts), so the
  // shared default (header off) is what we want; wrap because the drawer column
  // is narrow.
  const options = useMemo(() => ({ overflow: 'wrap' as const }), [])
  if (!ready) return <div className="px-3 py-3 text-[11px] text-muted">{i18nT('components.pullRequestPanel.loading_diff')}</div>
  return (
    <div className="pierre-surface" data-testid="pr-diff-surface">
      <PierrePatch patch={filePatch} options={options} />
    </div>
  )
}

function ChangeRow({ file }: { file: PullRequestFile }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="border-b border-border last:border-b-0">
      <Btn
        type="button"
        onClick={() => setOpen(value => !value)}
        className="w-full flex items-center gap-2 px-3 py-2.5 bg-transparent border-none text-left cursor-pointer hover:bg-bg-hover transition-colors"
        aria-expanded={open}
      >
        {open ? <ChevronDown className="lucide-inline shrink-0 text-muted" /> : <ChevronRight className="lucide-inline shrink-0 text-muted" />}
        <span className="text-[13px] text-text truncate min-w-0 flex-1">{file.path}</span>
        {file.symlink && (
          <span className="text-[11px] text-muted shrink-0" data-testid="pr-file-symlink">{i18nT('components.pullRequestPanel.file_symlink')}</span>
        )}
        <span className="text-[11px] text-muted shrink-0">{i18nT(FILE_STATUS_LABEL_KEY[file.status?.toLowerCase()] ?? 'components.pullRequestPanel.file_status_changed')}</span>
        <span className="text-[11px] shrink-0"><span className="text-ok">+{file.additions}</span> <span className="text-danger">-{file.deletions}</span></span>
      </Btn>
      {open && (
        <div className="border-t border-border">
          {file.patch ? (
            <DiffView patch={file.patch} path={file.path} />
          ) : (
            <div className="px-3 py-4 text-[12px] text-muted">{i18nT('components.pullRequestPanel.the_provider_did_not_return_a_patch_for_this_fil')}</div>
          )}
        </div>
      )}
    </div>
  )
}

/**
 * Per-check bucket glyph, colour, and label.
 *
 * `label` is a GETTER, not a string: this table is module-level, so a plain
 * `i18nT()` call in it would resolve once at import and keep the boot language
 * forever. An accessor moves the lookup to whichever consumer reads it, each of
 * which runs per render. The key is a literal inside the getter, which is the
 * shape `scripts/check-i18n-keys.mjs` resolves statically.
 */
const CHECK_META = {
  failed: { icon: XCircle, color: 'text-danger', get label() { return i18nT('components.pullRequestPanel.check_failed') } },
  pending: { icon: Loader, color: 'text-warn', get label() { return i18nT('components.pullRequestPanel.check_in_progress') } },
  passed: { icon: Check, color: 'text-ok', get label() { return i18nT('components.pullRequestPanel.check_passed') } },
  skipped: { icon: SkipForward, color: 'text-muted', get label() { return i18nT('components.pullRequestPanel.check_skipped') } },
} as const

function CheckRow({ check, source, onAddToChat }: { check: PullRequestCheck; source: PullRequestSource; onAddToChat?: (text: string) => void }) {
  const meta = CHECK_META[check.bucket]
  const Icon = meta.icon
  // `meta.label` is the last-resort status, read where it renders (and in the
  // handoff closure) so a language switch picks it up; `check.conclusion` /
  // `check.status` ahead of it are raw provider tokens and stay verbatim.
  const checkUrl = safeExternalUrl(check.url)
  const sourceUrl = safeExternalUrl(source.url)
  const handoff = () => {
    const label = sourceProviderMeta(source.provider).refLabel(source.number)
    const lines = [
      `Failing CI check on ${label} (${source.title}):`,
      '',
      `- Check: ${check.name}${check.workflow ? ` (${check.workflow})` : ''}`,
      `- Status: ${check.conclusion || check.status || meta.label}`,
    ]
    if (checkUrl) lines.push(`- Details: ${checkUrl}`)
    if (sourceUrl) lines.push(`- Pull request: ${sourceUrl}`)
    lines.push('', 'Investigate why this check is failing and propose a fix.')
    onAddToChat?.(lines.join('\n'))
  }
  const details = (
    <>
      <Icon className={`lucide-inline shrink-0 ${meta.color} ${check.bucket === 'pending' ? 'animate-spin' : ''}`} />
      <div className="min-w-0 flex-1">
        <div className="text-[13px] text-text truncate">{check.name}</div>
        {check.workflow && <div className="text-[11px] text-muted truncate mt-0.5">{check.workflow}</div>}
      </div>
      <span className={`text-[11px] shrink-0 ${meta.color}`}>{check.conclusion || check.status || meta.label}</span>
      {checkUrl && <ExternalLink className="lucide-inline shrink-0 text-muted" aria-hidden="true" />}
    </>
  )
  return (
    <div className="flex items-center border-b border-border last:border-b-0">
      {checkUrl ? (
        <a
          href={checkUrl}
          target="_blank"
          rel="noopener noreferrer"
          className="flex min-w-0 flex-1 items-center gap-2.5 px-3 py-2.5 no-underline hover:bg-bg-hover transition-colors"
          aria-label={i18nT('components.pullRequestPanel.open_check_details', { name: check.name })}
        >
          {details}
        </a>
      ) : (
        <div className="flex min-w-0 flex-1 items-center gap-2.5 px-3 py-2.5">{details}</div>
      )}
      {check.bucket === 'failed' && onAddToChat && (
        <Btn
          type="button"
          onClick={handoff}
          className="text-[11px] shrink-0 mr-3 px-2 py-1 rounded-md border border-border bg-transparent text-muted hover:text-text hover:bg-bg-hover cursor-pointer"
        >
          {i18nT('components.pullRequestPanel.add_to_chat')}
        </Btn>
      )}
    </div>
  )
}

/** The text handed to the composer for one comment.
 *
 *  The frame is localized and the comment body is quoted verbatim. The composer
 *  is something the USER reads before sending, so the scaffolding follows the
 *  dashboard's language (the same reason the failing-check handoff reads its
 *  status label through the catalog); the reviewer's own words are never
 *  rewritten. */
function commentHandoff(c: PullRequestComment): string {
  const location = c.path ? `${c.path}${c.line ? `:${c.line}` : ''}` : ''
  const author = c.author || i18nT('components.pullRequestPanel.a_reviewer')
  const frame = location
    ? i18nT('components.pullRequestPanel.quoting_a_pull_request_comment_by_author_on_loca', { author, location })
    : i18nT('components.pullRequestPanel.quoting_a_pull_request_comment_by_author', { author })
  // Markdown block quote: joined rather than interpolated so no prose-shaped
  // template literal sits here for the string gate to (rightly) flag.
  const quoted = '> ' + (c.body || '').split('\n').join('\n> ')
  return [frame, '', quoted].join('\n')
}

function EmptyTab({ children }: { children: string }) {
  return <div className="flex flex-col items-center justify-center gap-2 py-12 text-[13px] text-muted"><Circle className="lucide-inline" />{children}</div>
}

/** Whether the pull request is still live — actions are pointless (and the
 * provider rejects them) once it is merged or closed. */
export function pullRequestIsLive(source: PullRequestSource): boolean {
  const state = source.state.toLowerCase()
  if (source.mergedAt) return false
  return state === 'open' || state === 'opened' || state === 'draft'
}

/** Provider-write actions on the loaded pull request: take it out of draft, and
 * arm auto-merge. Both are owner-only server-side; failures surface inline
 * rather than as a toast, so the reason stays next to the button that caused it.
 *
 * Auto-merge takes a second confirming click because it authorizes a merge. That
 * click sends no acknowledgement flag: if the server finds nothing would defer
 * the merge (GitLab with no pipeline pending) it refuses and says so, and only
 * that refusal escalates the UI to a third, explicitly-worded confirmation which
 * carries the flag. The acknowledgement is therefore never a constant the client
 * asserts up front, and the wording always describes the real situation.
 *
 * Confirm and Cancel are separate buttons, so the second half of an accidental
 * double-click cannot land on a confirm that appeared under the cursor. */
export function PullRequestActions({ source }: { source: PullRequestSource }) {
  const queryClient = useQueryClient()
  const client = usePullRequestClient()
  const [confirmAutoMerge, setConfirmAutoMerge] = useState(false)
  const [immediateMergeWarning, setImmediateMergeWarning] = useState('')
  const meta = sourceProviderMeta(source.provider)
  // Selects between the existing GitHub/GitLab catalog key pairs — "pull
  // request" vs "merge request" wording — rather than asserting the provider IS
  // GitHub. A registered provider takes the pull-request wording.
  const isGitHub = meta.pullRequestWording

  const invalidate = () => {
    // The mutation knows exactly which pull request it changed; marking the
    // whole family stale would make every other session's panel refetch on its
    // next open for a click that touched none of them.
    void queryClient.invalidateQueries({ queryKey: ['pull-request-source', source.url] })
    void queryClient.invalidateQueries({ queryKey: ['pull-request-statuses'] })
  }
  const readyMutation = useMutation({
    mutationFn: () => client.markReady(source.url),
    onSuccess: invalidate,
  })
  const autoMergeMutation = useMutation({
    mutationFn: (acknowledgeImmediateMerge: boolean) =>
      client.enableAutoMerge(source.url, acknowledgeImmediateMerge),
    onSuccess: () => {
      setConfirmAutoMerge(false)
      setImmediateMergeWarning('')
      invalidate()
    },
    onError: (error: unknown) => {
      // The server is the only thing that knows whether a merge would actually
      // be deferred, so its refusal — not a client guess — is what escalates.
      const details = pullRequestErrorDetails(error)
      if (details.confirmationRequired) setImmediateMergeWarning(details.message)
    },
  })

  const dismissAutoMerge = () => {
    setConfirmAutoMerge(false)
    setImmediateMergeWarning('')
    autoMergeMutation.reset()
  }

  // A hook, so it runs before the early returns below.
  const actionError = useLatestMutationError(readyMutation, autoMergeMutation)

  if (!pullRequestIsLive(source)) return null
  // Ready-for-review and auto-merge are writes. A provider whose gateway plugin
  // does not implement them must not get buttons that can only return
  // "unsupported by this provider" -- even one that reports merge state, since
  // the banner and the buttons are different things (Gerrit has the former only).
  if (!(meta.capabilities.mergeActions ?? meta.capabilities.mergeState)) return null
  const showReady = source.draft
  const showAutoMerge = !source.draft && !source.autoMerge
  const errorDetails = pullRequestErrorDetails(actionError)
  // The immediate-merge refusal is rendered as its own confirmation prompt, so
  // repeating it as a failure would read as a dead end rather than a question.
  const error = immediateMergeWarning ? '' : errorDetails.message
  const busy = readyMutation.isPending || autoMergeMutation.isPending
  const armedMethod = autoMergeMutation.data?.mergeMethod
  if (!showReady && !showAutoMerge && !source.autoMerge && !error) return null

  return (
    <>
    <div className="mt-2 flex flex-wrap items-center gap-2">
      {showReady && (
        <Btn
          type="button"
          onClick={() => readyMutation.mutate()}
          disabled={busy}
          title={isGitHub
            ? i18nT('components.pullRequestPanel.take_this_pull_request_out_of_draft')
            : i18nT('components.pullRequestPanel.take_this_merge_request_out_of_draft')}
          className="inline-flex items-center gap-1.5 px-2 py-1 rounded-md border border-border bg-transparent text-[11px] text-muted hover:text-text hover:bg-bg-hover cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
        >
          {readyMutation.isPending ? <Loader className="lucide-inline animate-spin" /> : <GitPullRequest className="lucide-inline" />}
          {i18nT('components.pullRequestPanel.ready_for_review')}
        </Btn>
      )}
      {source.autoMerge && (
        <span className="inline-flex items-center gap-1.5 px-2 py-1 rounded-md bg-aim/15 text-[11px] text-aim" title={isGitHub ? i18nT('components.pullRequestPanel.github_will_merge_this_pull_request_once_its_req') : i18nT('components.pullRequestPanel.gitlab_will_merge_this_merge_request_when_the_pi')}>
          <GitMerge className="lucide-inline" /> {i18nT('components.pullRequestPanel.auto_merge_enabled')}{armedMethod ? ` (${armedMethod})` : ''}
        </span>
      )}
      {showAutoMerge && (confirmAutoMerge || immediateMergeWarning) && (
        <Btn
          type="button"
          onClick={dismissAutoMerge}
          disabled={busy}
          className="inline-flex items-center gap-1.5 px-2 py-1 rounded-md border border-border bg-transparent text-[11px] text-muted hover:text-text hover:bg-bg-hover cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
        >
          {i18nT('components.pullRequestPanel.cancel')}
        </Btn>
      )}
      {showAutoMerge && (
        <Btn
          type="button"
          onClick={() => {
            if (immediateMergeWarning) autoMergeMutation.mutate(true)
            else if (confirmAutoMerge) autoMergeMutation.mutate(false)
            else setConfirmAutoMerge(true)
          }}
          disabled={busy}
          title={isGitHub
            ? i18nT('components.pullRequestPanel.github_merges_this_pull_request_automatically_on')
            : i18nT('components.pullRequestPanel.gitlab_merges_this_merge_request_when_the_pipeli')}
          className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-md border text-[11px] cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed ${confirmAutoMerge || immediateMergeWarning ? 'border-warn text-warn hover:text-warn-text hover:bg-warn/10' : 'border-border bg-transparent text-muted hover:text-text hover:bg-bg-hover'}`}
        >
          {autoMergeMutation.isPending ? <Loader className="lucide-inline animate-spin" /> : <GitMerge className="lucide-inline" />}
          {immediateMergeWarning ? i18nT('components.pullRequestPanel.merge_now') : confirmAutoMerge ? i18nT('components.pullRequestPanel.confirm_auto_merge') : i18nT('components.pullRequestPanel.enable_auto_merge')}
        </Btn>
      )}
      {immediateMergeWarning && !autoMergeMutation.isPending && (
        <span role="alert" className="text-[11px] text-warn">{immediateMergeWarning}</span>
      )}
      {confirmAutoMerge && !immediateMergeWarning && !autoMergeMutation.isPending && (
        <span className="text-[11px] text-warn">
          {isGitHub
            ? i18nT('components.pullRequestPanel.this_authorizes_the_merge_as_soon_as_requirement')
            : i18nT('components.pullRequestPanel.this_authorizes_the_merge_when_the_pipeline_succ')}
        </span>
      )}
      <ErrorNotice message={error} variant="inline" askAgent />
    </div>
    </>
  )
}

function PullRequestBody({ source, tab, onAddToChat, writesPaused = false }: { source: PullRequestSource; tab: SourceTab; onAddToChat?: (text: string) => void; writesPaused?: boolean }) {
  if (tab === 'description') {
    return source.description
      ? <div className="px-4 py-4 text-[13px]"><MarkdownRenderer content={source.description} /></div>
      : <EmptyTab>{i18nT('components.pullRequestPanel.no_description_was_provided')}</EmptyTab>
  }
  if (tab === 'changes') {
    if (!source.files.length) return <EmptyTab>{i18nT('components.pullRequestPanel.no_changed_files_were_returned')}</EmptyTab>
    const totalAdds = source.files.reduce((sum, file) => sum + file.additions, 0)
    const totalDels = source.files.reduce((sum, file) => sum + file.deletions, 0)
    return (
      <div>
        <div className="sticky top-0 z-[1] flex items-center gap-2 px-3 py-2 border-b border-border bg-bg text-[12px]">
          <span className="font-medium text-text">{i18nT('components.pullRequestPanel.files_changed', { count: source.files.length })}</span>
          <span className="text-ok">+{totalAdds}</span>
          <span className="text-danger">-{totalDels}</span>
        </div>
        {source.files.map(file => <ChangeRow key={file.path} file={file} />)}
      </div>
    )
  }
  if (tab === 'commits') {
    return source.commits.length ? (
      <div>
        {source.commits.map(commit => {
          const commitUrl = safeExternalUrl(commit.url)
          const content = (
            <>
              <GitCommitHorizontal className="lucide-inline text-muted shrink-0 mt-0.5" />
              <div className="min-w-0 flex-1">
                <div className="text-[13px] font-medium text-text">{commit.title || i18nT('components.pullRequestPanel.untitled_commit')}</div>
                <div className="flex items-center gap-2 mt-1 text-[11px] text-muted">
                  {commit.author && <span className="truncate">{commit.author}</span>}
                  {commit.date && <span className="shrink-0">{age(commit.date)}</span>}
                  {commit.sha && <code className="shrink-0 bg-bg-hover rounded px-1 py-0.5">{commit.sha.slice(0, 7)}</code>}
                </div>
              </div>
            </>
          )
          const className = "flex gap-3 px-3 py-3 border-b border-border last:border-b-0 no-underline transition-colors"
          return commitUrl ? (
            <a key={commit.sha} href={commitUrl} target="_blank" rel="noopener noreferrer" className={`${className} hover:bg-bg-hover`}>
              {content}
            </a>
          ) : (
            <div key={commit.sha} className={className}>{content}</div>
          )
        })}
      </div>
    ) : <EmptyTab>{i18nT('components.pullRequestPanel.no_commits_were_returned')}</EmptyTab>
  }
  if (tab === 'checks') {
    if (!source.checks.length) return <EmptyTab>{i18nT('components.pullRequestPanel.no_ci_checks_were_returned')}</EmptyTab>
    const groups = (['failed', 'pending', 'passed', 'skipped'] as const)
      .map(bucket => ({ bucket, rows: source.checks.filter(check => check.bucket === bucket) }))
      .filter(group => group.rows.length)
    return (
      <div className="py-1">
        {groups.map(group => (
          <section key={group.bucket}>
            <div className="px-3 pt-3 pb-1.5 text-[11px] font-semibold text-muted uppercase tracking-wide">
              {CHECK_META[group.bucket].label} {group.rows.length}
            </div>
            {group.rows.map((check, index) => <CheckRow key={`${check.name}-${index}`} check={check} source={source} onAddToChat={onAddToChat} />)}
          </section>
        ))}
      </div>
    )
  }
  // Threads, replies, resolve/unresolve and a top-level comment box all live in
  // the shared `CommentThreads`. The provider returns a FLAT comment list, but
  // inline comments carry a `threadId`, so the conversation structure is
  // recoverable -- and a reply separated from the line it answers is not a review.
  //
  // Rendered unconditionally: it owns the "comment on this pull request" composer,
  // so gating it on an existing comment would make the FIRST comment the one you
  // cannot post. It draws its own empty state.
  return (
    <div className="p-3">
      <CommentThreads
        src={source}
        writesPaused={writesPaused}
        // The panel owns what it says to the agent; the thread list only
        // reports which comment was picked.
        onAddToChat={onAddToChat && ((c) => onAddToChat(commentHandoff(c)))}
      />
    </div>
  )}

export default function PullRequestPanel({
  sources,
  selectedUrl,
  onSelect,
  onReconcile,
  onDismiss,
  onAddToChat,
}: {
  sources: PullRequestLink[]
  selectedUrl: string
  onSelect: (url: string) => void
  // Called when this panel normalizes an out-of-range selection on its own,
  // rather than the user picking a tab. Kept separate from onSelect because the
  // parent persists an explicit choice and must NOT persist this one: a
  // transcript that lacks the remembered url may simply be a cached one that is
  // still being refetched. Defaults to onSelect for callers that do not care.
  onReconcile?: (url: string) => void
  // Closes a tab in the source strip. The chat window passes it and remembers
  // the close per session; a host without it renders tabs with no close control.
  onDismiss?: (url: string) => void
  // Optional so the panel can render outside chat (e.g. an app's detail pane),
  // where there is no composer to hand text to. When absent the
  // chat-handoff affordances are hidden rather than rendered inert.
  onAddToChat?: (text: string) => void
}) {
  const cappedSources = sources.slice(0, MAX_PULL_REQUEST_SOURCES)
  const selected = findSourceForUrl(cappedSources, selectedUrl) || cappedSources[0]
  // A GitLab MR IID is unique only within its project, so tabs read as bare
  // `MR !1` and two projects sharing an IID become indistinguishable. When the
  // rendered tabs span more than one distinct project, qualify each tab label
  // with its project; a single-project panel keeps the concise form. Identity
  // is host-aware (self-managed GitLab can carry the same group/project path as
  // gitlab.com), and sources whose project cannot be recovered (Jira, an
  // unparseable url) never force qualification on their own.
  const tabQualifier = useMemo(
    () => sourceTabQualifier(sources.slice(0, MAX_PULL_REQUEST_SOURCES)),
    [sources],
  )
  const [tab, setTab] = useState<SourceTab>('changes')
  const [checkPollState, setCheckPollState] = useState({ url: '', failures: 0 })
  const checkPollStateRef = useRef({ url: '', failures: 0 })
  const forceRefreshRef = useRef(false)
  const queryClient = useQueryClient()
  const client = usePullRequestClient()

  useEffect(() => {
    if (selected && selected.url !== selectedUrl) (onReconcile || onSelect)(selected.url)
  }, [selected, selectedUrl, onSelect, onReconcile])

  const selectedKey = selected ? sourceLinkKey(selected) : undefined
  useEffect(() => {
    setTab('changes')
  }, [selectedKey])

  const queryKey = useMemo(
    () => ['pull-request-source', selected?.url] as const,
    [selected?.url],
  )
  const query = useQuery<PullRequestSource>({
    queryKey,
    // Keep the composer mounted across revisions of this review, but never
    // carry another review's payload into the newly selected one.
    placeholderData: (previousData, previousQuery) => {
      const previousUrl = previousQuery?.queryKey[1]
      return selected && typeof previousUrl === 'string'
        && findSourceForUrl([selected], previousUrl)
        ? previousData
        : undefined
    },
    queryFn: () => {
      const force = forceRefreshRef.current
      forceRefreshRef.current = false
      return client.source(selected!.url, force)
    },
    enabled: !!selected,
    staleTime: Infinity,
    gcTime: SOURCE_DETAIL_GC_MS,
    // Stale-while-revalidate on open: the retained payload renders at once
    // (`isLoading` stays false while data exists, so no spinner) and a
    // background refetch runs on mount whenever the retained data is older
    // than the gateway's own cache window — not only after an event. Events
    // from this gateway (turn boundary, status delta) cannot see a teammate's
    // review or comment, so without this a reopened panel could present an
    // hour-old discussion as current. Younger data is NOT refetched: the
    // gateway would answer from its cache with the same bytes, and a sibling
    // view that shares this key would otherwise pay two provider reads per
    // open. Past that window the refetch is cheap by construction: the gateway
    // revalidates with conditional GETs, so an unchanged pull request costs no
    // provider fanout and no rate limit. Returns 'always' rather than true:
    // with `staleTime: Infinity` a plain true would still defer to staleness
    // and never refetch.
    refetchOnMount: query =>
      Date.now() - query.state.dataUpdatedAt > SOURCE_REMOUNT_REVALIDATE_MS ? 'always' : false,
    // Provider errors (auth, missing PR, bad payload) stay fail-fast: retrying
    // them only delays a message the user has to act on. Capacity pressure is
    // the one retryable case -- the gateway is holding its concurrent-fetch
    // ceiling and already waited its own budget, so a couple of spaced attempts
    // turn a dead-end error card into a slower load.
    retry: shouldRetrySourceRead,
    retryDelay: sourceBusyRetryDelay,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  const source = query.data
  const queryError = pullRequestErrorDetails(query.error)
  const sourceUrl = safeExternalUrl(source?.url || '')
  // A failed read still knows which review it was asked for, so the failure
  // card can open it on the provider's own site.
  const requestedUrl = safeExternalUrl(selected?.url || '')
  const instanceHost = source ? sourceInstanceHost(source) : null
  // One meta lookup for every provider-shaped decision in this component: the
  // Checks tab and its poll, the merge affordances, and the labels.
  const providerChecks = Boolean(
    source && sourceProviderMeta(source.provider).capabilities.checks,
  )
  const sourceHasPendingChecks = Boolean(
    source?.checks.some(check => check.bucket === 'pending'),
  )
  const checksQueryKey = useMemo(
    () => ['pull-request-checks', selected?.url] as const,
    [selected?.url],
  )
  const checksQuery = useQuery<{ checks: PullRequestCheck[] }>({
    queryKey: checksQueryKey,
    queryFn: async () => {
      const url = selected!.url
      try {
        const result = await client.checks(url)
        const nextState = { url, failures: 0 }
        checkPollStateRef.current = nextState
        setCheckPollState(nextState)
        return result
      } catch (error) {
        const previousFailures = checkPollStateRef.current.url === url
          ? checkPollStateRef.current.failures
          : 0
        const nextState = {
          url,
          failures: Math.min(previousFailures + 1, CHECK_POLL_MAX_FAILURES),
        }
        checkPollStateRef.current = nextState
        setCheckPollState(nextState)
        throw error
      }
    },
    enabled: Boolean(selected && providerChecks && sourceHasPendingChecks && !query.isFetching),
    retry: false,
    staleTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    refetchInterval: currentQuery => pullRequestCheckPollDelay(
      currentQuery.state.data?.checks || source?.checks,
      checkPollStateRef.current.url === selected?.url
        ? checkPollStateRef.current.failures
        : 0,
    ),
  })

  useEffect(() => {
    const checks = checksQuery.data?.checks
    if (!checks || checksQuery.dataUpdatedAt < query.dataUpdatedAt) return
    queryClient.setQueryData<PullRequestSource>(queryKey, current =>
      current ? { ...current, checks } : current,
    )
  }, [
    checksQuery.data,
    checksQuery.dataUpdatedAt,
    query.dataUpdatedAt,
    queryClient,
    queryKey,
  ])

  const checkPollFailures = checkPollState.url === selected?.url
    ? checkPollState.failures
    : 0
  const checksPollingPaused = sourceHasPendingChecks
    && checkPollFailures >= CHECK_POLL_MAX_FAILURES
  // Lifecycle + CI state for EVERY tab in the strip, so a merged, closed, or
  // failing pull request is legible without selecting it. Served from the
  // gateway's short-TTL chip cache (one bounded request per poll, no provider
  // call on the request path), so entries appear as background refreshes land.
  const statusUrls = useMemo(
    () => sources.slice(0, MAX_PULL_REQUEST_SOURCES).map(item => item.url),
    [sources],
  )
  const statusFollowupsRef = useRef(0)
  useEffect(() => { statusFollowupsRef.current = 0 }, [statusUrls])
  const statusQuery = useQuery<PullRequestStatusBatch>({
    queryKey: ['pull-request-statuses', statusUrls] as const,
    queryFn: async () => {
      const result = await client.statuses(statusUrls)
      // Count consecutive polls that found a refresh in flight, so a provider
      // that never settles can't hold the panel on the fast interval forever.
      statusFollowupsRef.current = result.refreshing?.length
        ? statusFollowupsRef.current + 1
        : 0
      return result
    },
    enabled: statusUrls.length > 0,
    staleTime: 0,
    refetchOnWindowFocus: false,
    retry: false,
    // A dropped connection is exactly when the chips went stale, so re-poll on
    // reconnect instead of waiting out the backoff.
    refetchOnReconnect: true,
    refetchInterval: currentQuery => statusPollDelay(
      currentQuery.state.data,
      statusFollowupsRef.current,
      // Failing polls back off but never stop: parking permanently would leave
      // every unselected tab's glyph stale after one transient error, with no
      // recovery until the user hit refresh or the source list changed.
      currentQuery.state.fetchFailureCount,
    ),
  })
  const handleRefresh = () => {
    if (query.isFetching) return
    forceRefreshRef.current = true
    // Also force the strip-wide status poll now, instead of waiting out its
    // current interval (or its post-error backoff).
    void statusQuery.refetch()
    void query.refetch().then(result => {
      if (
        selected
        && result.data?.checks.some(check => check.bucket === 'pending')
        && checkPollFailures >= CHECK_POLL_MAX_FAILURES
      ) {
        const nextState = { url: selected.url, failures: 0 }
        checkPollStateRef.current = nextState
        setCheckPollState(nextState)
        void queryClient.resetQueries({ queryKey: checksQueryKey, exact: true })
      }
    })
  }
  const checkCounts = useMemo(() => {
    const checks = source?.checks || []
    return {
      complete: checks.filter(check => check.bucket === 'passed' || check.bucket === 'skipped').length,
      failed: checks.filter(check => check.bucket === 'failed').length,
      pending: checks.filter(check => check.bucket === 'pending').length,
      running: checks.filter(checkInFlight).length,
      total: checks.length,
    }
  }, [source?.checks])
  const checksUnavailable = checksPollingPaused
  const checksRunning = checkCounts.pending > 0 && !checksUnavailable
  // A `complete/total` fraction counts a failed check as not complete, so it
  // cannot say whether the rest are still running or one has failed; once a
  // check has failed while others run, the tab counts both instead.
  const checksFailedStillRunning = checksRunning && checkCounts.failed > 0 && checkCounts.running > 0
  const allChecksPassed = checkCounts.total > 0
    && checkCounts.failed === 0
    && checkCounts.pending === 0
    && checkCounts.complete === checkCounts.total
  const showAllChecksPassed = allChecksPassed && !query.isFetching
  const mergeBlocker = source ? pullRequestMergeBlocker(source) : null
  const partial = partialSectionsByCause(source ?? {})
  const statusByUrl = useMemo(() => {
    const cached = statusQuery.data?.statuses || {}
    const merged: Record<string, PullRequestStatus> = { ...cached }
    // The selected pull request already has a full, user-refreshable payload —
    // prefer it over the cached chip status so its own chip never lags the
    // header badge it sits above. Field by field: see `selectedSourceStatus`.
    if (source) {
      merged[source.url] = selectedSourceStatus(source, cached[source.url])
    } else if (query.error && selected) {
      // The selected pull request's read failed outright (no payload loaded
      // at all), which is what the error card above already tells the user.
      // Falling through to `cached` here would keep a stale glyph — a green
      // tick from the LAST successful load — contradicting that card, so the
      // tab clears to neutral instead. A background revalidation failure on
      // already-loaded data takes the `if (source)` branch above and keeps
      // its last-known glyph, which is the separate, deliberate behavior the
      // compact notice at `query.error && source` below exists for.
      delete merged[selected.url]
    }
    return merged
  }, [statusQuery.data, source, query.error, selected])

  const allTabs: Array<{ id: SourceTab; label: string; count?: number; countText?: string; tone?: string }> = source ? [
    { id: 'changes', label: i18nT('components.pullRequestPanel.changes'), count: source.files.length },
    { id: 'description', label: i18nT('components.pullRequestPanel.description') },
    { id: 'commits', label: i18nT('components.pullRequestPanel.commits'), count: source.commits.length },
    {
      id: 'checks',
      label: checksUnavailable
        ? i18nT('components.pullRequestPanel.checks_unavailable')
        : checksFailedStillRunning
          ? i18nT('components.pullRequestPanel.checks')
          : checksRunning
            ? i18nT('components.pullRequestPanel.checks_running')
            : showAllChecksPassed
              ? i18nT('components.pullRequestPanel.all_checks_passed')
              : i18nT('components.pullRequestPanel.checks'),
      count: checkCounts.total,
      countText: checksFailedStillRunning
        ? i18nT('components.pullRequestPanel.checks_count_running_failed', { running: checkCounts.running, failed: checkCounts.failed })
        : checkCounts.total
          ? `${checkCounts.complete}/${checkCounts.total}`
          : undefined,
      tone: checkCounts.failed
        ? 'text-danger'
        : checksUnavailable || checksRunning
          ? 'text-warn'
          : showAllChecksPassed
            ? 'text-ok'
            : '',
    },
    { id: 'reviews', label: i18nT('components.pullRequestPanel.reviews'), count: source.comments.length },
  ] : []
  // The Checks tab is dropped for a provider that cannot report CI, rather than
  // rendered as a permanently empty section.
  const tabs = allTabs.filter(item => item.id !== 'checks' || providerChecks)
  // A provider without a Checks tab must not leave the panel on a tab that no
  // longer has a button: `tab` is component state and survives switching between
  // source tabs, so it can name a section this provider does not have. Falling
  // back to the first tab is derived rather than an effect, so the very first
  // render is already correct instead of flashing an empty section.
  const activeTab: SourceTab = tabs.some(item => item.id === tab) ? tab : 'changes'
  // Both rails are one tab stop with arrow keys, like the shared Tablist.
  const sourceRoving = useRovingTabs(cappedSources.map(item => ({ key: item.url })), selected?.url, onSelect)
  const sectionRoving = useRovingTabs(tabs.map(item => ({ key: item.id })), activeTab, setTab)

  return (
    <div className="flex flex-col h-full min-h-0">
      {/* The source strip only earns its row when there is a choice to make, or
          a tab to close. A single-source host with no close (an app's detail
          pane, where the app's own list already picked the pull request) would
          otherwise get a tab bar holding exactly one tab that does nothing. */}
      {(cappedSources.length > 1 || onDismiss) && (
      <div role="tablist" aria-label={i18nT('components.pullRequestPanel.pull_requests')} className="shrink-0 border-b border-border px-2 py-2 flex items-center gap-1 overflow-x-auto">
        {cappedSources.map((item, i) => {
          const itemMeta = sourceProviderMeta(item.provider)
          const qualifier = tabQualifier(item)
          const isSelected = item.url === selected?.url
          const closeLabel = i18nT('components.pullRequestPanel.close_source_tab', {
            label: qualifier ? `${qualifier} ${itemMeta.refLabel(item.number)}` : itemMeta.refLabel(item.number),
          })
          return (
          // The close control is the tab's sibling, not its child: a button
          // cannot hold another button. The wrapper carries the tab's fill so
          // the two read as one tab.
          <span key={item.url} className={`group shrink-0 flex items-center rounded-md transition-colors ${isSelected ? 'bg-bg-hover text-text' : 'text-muted hover:text-text hover:bg-bg-hover/60'}`}>
          <Btn
            type="button"
            role="tab"
            {...sourceRoving(i)}
            aria-selected={isSelected}
            onClick={() => onSelect(item.url)}
            className={`flex items-center gap-1.5 ${onDismiss ? 'pl-2.5 pr-1' : 'px-2.5'} py-1.5 rounded-md border-none cursor-pointer text-[12px] bg-transparent text-inherit hover:bg-transparent`}
            title={item.url}
          >
            <SourceProviderMark provider={item.provider} size={13} />
            {/* No CSS truncation here: sourceTabQualifier shortens deep paths
                to their minimal unique trailing suffix, so the discriminating
                segment is always visible. The full url stays on the Btn's
                title. The reference (`MR !1`) is the part that must stay
                legible. */}
            {qualifier && <span>{qualifier}</span>}
            <span>{itemMeta.refLabel(item.number)}</span>
            <SourceTabState status={statusByUrl[item.url]} />
          </Btn>
          {onDismiss && (<>
            {/* A divider and a smaller glyph keep the close control apart from
                the tab's status marks, so it never reads as a "failed" mark.
                Both show on the selected tab, and on another only on hover or focus. */}
            <span aria-hidden="true" className={`ml-1 h-3.5 w-px bg-border ${isSelected ? 'opacity-70' : 'opacity-0 group-hover:opacity-70 group-focus-within:opacity-70 [@media(hover:none)]:opacity-70'}`} />
            <Btn
              type="button"
              // Only the selected tab's close is a Tab stop, so the strip stays
              // two stops however many tabs it holds.
              tabIndex={isSelected ? 0 : -1}
              onClick={(e) => {
                // Closing the selected tab hands the selection, and focus, to a
                // neighbour first, so a keyboard user keeps their place.
                const next = cappedSources[i + 1] ?? cappedSources[i - 1]
                if (isSelected && next) {
                  onSelect(next.url)
                  const wrapper = e.currentTarget.parentElement
                  const neighbour = wrapper?.nextElementSibling ?? wrapper?.previousElementSibling
                  neighbour?.querySelector<HTMLElement>('[role="tab"]')?.focus()
                }
                onDismiss(item.url)
              }}
              aria-label={closeLabel}
              title={closeLabel}
              className={`ml-1 mr-1 p-1 rounded-sm border-none bg-transparent text-muted hover:text-text hover:bg-bg-hover ${isSelected ? 'opacity-70' : 'opacity-0 group-hover:opacity-70 group-focus-within:opacity-70 [@media(hover:none)]:opacity-70'}`}
            >
              <X size={11} aria-hidden="true" />
            </Btn>
          </>)}
          </span>
          )
        })}
      </div>
      )}

      {query.isLoading && <div className="flex-1 flex items-center justify-center gap-2 text-[13px] text-muted"><Loader className="lucide-inline animate-spin" />{i18nT('components.pullRequestPanel.loading_source_provider')}</div>}
      {/* The full-height error card is for a panel with NOTHING to show. Once a
          payload has loaded, a failed background revalidation (expired provider
          login, registry outage) must not stack "could not load" over a pull
          request that is visibly on screen: it renders as a compact notice above
          the retained content instead, naming the login command when there is
          one, so the user knows the data is the last loaded version and how to
          fix the refresh. */}
      {query.error && !source && (
        // A vertical scroller, centred with `m-auto` rather than
        // `items-center`: a notice carrying a long per-host secret name has no
        // height cap, and on a short phone pane it can be taller than the panel.
        // `items-center` would push its top and the Retry button below it out
        // of reach; `m-auto` centres it while it fits and lets it scroll once it
        // does not.
        <div className="flex-1 min-h-0 overflow-y-auto flex px-6 py-4" data-testid="pull-request-panel-load-error-scroller">
          <div className="m-auto max-w-md w-full flex flex-col items-center">
            {/* askAgent on, as in the Issues panel: the panel is read-only (no
                draft), and a provider CLI that is missing or logged out is the
                kind of failure the agent can diagnose. The login command rides
                in the notice's footer, so it reads as the answer to the message. */}
            {queryError.loginCommand ? (
              <ErrorNotice
                className="w-full"
                title={queryError.loginCommand.startsWith('gh ')
                  ? i18nT('components.pullRequestPanel.github_cli_login_required')
                  : i18nT('components.pullRequestPanel.gitlab_cli_login_required')}
                message={i18nT('components.pullRequestPanel.kiro_crew_uses_your_local_provider_cli_to_load_p')}
                footer={<code className="inline-block mt-2 px-2 py-1 rounded bg-bg-hover text-[12px] text-text break-all">{queryError.loginCommand}</code>}
                actionPlacement="below"
                askAgent
                testId="pull-request-panel-load-error"
              />
            ) : (
              <ErrorNotice
                // A notice carrying a secret name is two short sentences and the
                // name block: it is shown whole, because the height cap would
                // turn the sentence into a scroll area the block squeezes, and
                // its last line says why the shorter shared name stopped working.
                className={queryError.secretName ? 'w-full leading-relaxed' : 'w-full max-h-64 leading-relaxed'}
                messageClassName="font-mono whitespace-pre-wrap break-words"
                title={i18nT('components.pullRequestPanel.could_not_load_this_pull_request')}
                message={queryError.message}
                messagePlacement="below"
                actionPlacement="below"
                scrollMessage={!queryError.secretName}
                askAgent
                // A provider read over its own REST API names the token's vault
                // entry; the name rides beside the sentence so it is copied whole.
                footer={queryError.secretName ? <SecretNameCopy name={queryError.secretName} /> : undefined}
                testId="pull-request-panel-load-error"
              />
            )}
            <div className="mt-3 flex flex-wrap items-center justify-center gap-2">
              <Btn type="button" onClick={handleRefresh} className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md border border-border bg-transparent text-[12px] text-muted hover:text-text hover:bg-bg-hover cursor-pointer"><RefreshCw className="lucide-inline" aria-hidden="true" />{i18nT('components.pullRequestPanel.retry')}</Btn>
              {requestedUrl && <a href={requestedUrl} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md border border-border text-[12px] text-muted no-underline hover:text-text hover:bg-bg-hover"><ExternalLink className="lucide-inline" aria-hidden="true" />{i18nT('components.pullRequestPanel.open_pull_request')}</a>}
            </div>
          </div>
        </div>
      )}

      {source && (
        <>
          {query.error && (
            <div role="status" className="shrink-0 flex items-center gap-2 px-4 py-1.5 border-b border-border bg-bg-hover/40 text-[11px] text-muted">
              <AlertCircle className="lucide-inline shrink-0 text-warn" />
              <span className="min-w-0 truncate">{i18nT('components.pullRequestPanel.could_not_refresh_showing_cached')}</span>
              {/* The login command is the one actionable fix, so it must survive a narrow
                  panel: it sits outside the truncating span and never clips. */}
              {queryError.loginCommand && <code className="shrink-0 text-text" title={queryError.loginCommand}>{queryError.loginCommand}</code>}
              <Btn type="button" onClick={handleRefresh} className="ml-auto inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-border bg-transparent text-[11px] text-muted hover:text-text hover:bg-bg-hover cursor-pointer"><RefreshCw className="lucide-inline" />{i18nT('components.pullRequestPanel.retry')}</Btn>
            </div>
          )}
          <div className="shrink-0 px-4 py-3 border-b border-border">
            <div className="flex items-center gap-2 text-[11px] text-muted">
              <span className={`px-1.5 py-0.5 rounded font-medium ${stateTone(source)}`}>{stateLabel(source)}</span>
              <span>{sourceProviderMeta(source.provider).displayName}</span>
              {/* Which INSTANCE: two Gerrit servers (or a GitHub Enterprise and
                  github.com) render the same provider word, and until now only
                  the open-in-browser tooltip told them apart. A host is an
                  identifier, not prose, so it is not translated. Elided when
                  the provider name already implies the host (github.com). */}
              {instanceHost && <span className="min-w-0 truncate" title={instanceHost} data-testid="pull-request-panel-instance-host">{instanceHost}</span>}
              {source.headBranch && source.baseBranch && (
                <span className="min-w-0 flex items-center gap-1 truncate"><CopyBranchButton branch={source.headBranch} /><ArrowRight className="lucide-inline shrink-0" /><span className="truncate">{source.baseBranch}</span></span>
              )}
              <Btn
                type="button"
                onClick={handleRefresh}
                // Inert-but-focusable while busy, like the Discover store Refresh:
                // `aria-disabled` plus the guard in handleRefresh, NOT `disabled`,
                // which leaves the tab order and drops a keyboard user's focus to
                // the page for the whole refresh.
                aria-disabled={query.isFetching || undefined}
                className="ml-auto p-1 rounded border-none bg-transparent text-muted hover:text-text hover:bg-bg-hover cursor-pointer aria-disabled:opacity-60 aria-disabled:cursor-default"
                aria-label={query.isFetching ? i18nT('components.pullRequestPanel.refreshing_pull_request') : i18nT('components.pullRequestPanel.refresh_pull_request')}
                title={query.isFetching ? i18nT('components.pullRequestPanel.refreshing_pull_request') : i18nT('components.pullRequestPanel.refresh_pull_request')}
              >
                <RefreshCw className={`lucide-inline ${query.isFetching ? 'animate-spin' : ''}`} />
              </Btn>
              {sourceUrl && <a href={sourceUrl} target="_blank" rel="noopener noreferrer" className="p-1 rounded text-muted hover:text-text hover:bg-bg-hover" aria-label={i18nT('components.pullRequestPanel.open_pull_request')} title={i18nT('components.pullRequestPanel.open_pull_request')}><ExternalLink className="lucide-inline" /></a>}
            </div>
            <div className="mt-2 text-[15px] font-semibold text-text-strong leading-snug">{source.title} <span className="font-normal text-muted">{sourceProviderMeta(source.provider).numberLabel(source.number)}</span></div>
            <div className="mt-1 flex items-center gap-2 text-[11px] text-muted">
              {source.author && <span>{source.author}</span>}
              <span><span className="text-ok">+{source.additions}</span> <span className="text-danger">-{source.deletions}</span></span>
              {source.updatedAt && <span>{i18nT('components.pullRequestPanel.updated')} {age(source.updatedAt)}</span>}
            </div>
            {/* A placeholder payload belongs to an earlier revision, so its
                merge-state writes would land on that revision's url. */}
            {!query.isPlaceholderData && <PullRequestActions key={source.url} source={source} />}
          </div>

          {mergeBlocker && (
            <div role="alert" className={`shrink-0 flex items-start gap-2 px-4 py-2 border-b border-border text-[11px] text-muted ${mergeBlocker.tone === 'danger' ? 'bg-danger/10' : 'bg-warn/10'}`}>
              <GitMerge className={`lucide-inline shrink-0 mt-0.5 ${mergeBlocker.tone === 'danger' ? 'text-danger' : 'text-warn'}`} />
              <span className="min-w-0 flex-1">
                <span className={`font-medium ${mergeBlocker.tone === 'danger' ? 'text-danger' : 'text-warn'}`}>{mergeBlocker.title}.</span> {mergeBlocker.detail}
              </span>
              {mergeBlocker.handoff && onAddToChat && (
                <Btn
                  type="button"
                  onClick={() => onAddToChat(mergeBlocker.handoff!)}
                  // Filled, with the strong edge: the plain edge vanishes on the tint.
                  className="text-[11px] shrink-0 px-2 py-1 rounded-md border border-border-strong bg-bg-elevated text-muted hover:text-text hover:bg-bg-hover cursor-pointer"
                >
                  {i18nT('components.pullRequestPanel.add_to_chat')}
                </Btn>
              )}
            </div>
          )}

          {partial.failed.length > 0 && (
            // askAgent on: the panel is read-only (no draft), and a secondary
            // read the provider refused is the kind of failure the agent can
            // diagnose.
            <ErrorNotice
              className="shrink-0 mx-4 my-2"
              variant="inline"
              message={sourceProviderMeta(source.provider).pullRequestWording
                ? i18nT('components.pullRequestPanel.provider_results_failed_pull_request', { sections: fmtList(partial.failed, { style: 'narrow' }) })
                : i18nT('components.pullRequestPanel.provider_results_failed_merge_request', { sections: fmtList(partial.failed, { style: 'narrow' }) })}
              askAgent
              testId="pull-request-panel-failed-sections"
            />
          )}

          {partial.truncated.length > 0 && (
            <div role="status" className="shrink-0 flex items-start gap-2 px-4 py-2 border-b border-border bg-warn/10 text-[11px] text-muted">
              <AlertCircle className="lucide-inline shrink-0 mt-0.5 text-warn" />
              <span>
                {sourceProviderMeta(source.provider).pullRequestWording
                  ? i18nT('components.pullRequestPanel.provider_results_may_be_partial_pull_request', { sections: fmtList(partial.truncated, { style: 'narrow' }) })
                  : i18nT('components.pullRequestPanel.provider_results_may_be_partial_merge_request', { sections: fmtList(partial.truncated, { style: 'narrow' }) })}
              </span>
            </div>
          )}

          <div role="tablist" aria-label={i18nT('components.pullRequestPanel.pull_request_sections')} className="shrink-0 border-b border-border px-2 py-2 flex items-center gap-1 overflow-x-auto">
            {tabs.map((item, i) => (
              <Btn
                key={item.id}
                type="button"
                role="tab"
                {...sectionRoving(i)}
                id={`pr-tab-${item.id}`}
                aria-selected={activeTab === item.id}
                aria-controls="pr-tabpanel"
                onClick={() => setTab(item.id)}
                className={`shrink-0 flex items-center gap-1.5 px-2 py-1.5 rounded-md border-none cursor-pointer text-[11px] transition-colors ${activeTab === item.id ? 'bg-bg-hover text-text' : `bg-transparent text-muted hover:text-text ${item.tone || ''}`}`}
              >
                {item.id === 'checks' && checksUnavailable ? (
                  <AlertCircle className="lucide-inline text-warn" />
                ) : item.id === 'checks' && checksRunning ? (
                  <Loader className="lucide-inline text-warn animate-spin" />
                ) : item.id === 'checks' && showAllChecksPassed ? (
                  <Check className="lucide-inline text-ok" />
                ) : null}
                {item.label}
                {item.countText !== undefined
                  ? <span className="text-muted">{item.countText}</span>
                  : item.count !== undefined && <span className="text-muted">{item.count}</span>}
              </Btn>
            ))}
          </div>

          <div id="pr-tabpanel" role="tabpanel" aria-labelledby={`pr-tab-${activeTab}`} className="flex-1 min-h-0 overflow-y-auto">
            <PullRequestBody source={source} tab={activeTab} onAddToChat={onAddToChat} writesPaused={query.isPlaceholderData} />
          </div>
        </>
      )}
    </div>
  )
}
