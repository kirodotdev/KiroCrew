/**
 * The top of the MCP page: the hero card (title, Learn more, the page-wide
 * sharing switch, the measured numbers and the reload banner), the approval
 * card, and the reload confirm. `McpManagement` owns the state and the writes;
 * these only draw it.
 *
 * The numbers are the gateway's own reading of this host
 * (`GET /api/mcp-gateway/footprint`, PSS from /proc). The row is drawn only
 * when both figures came back; nothing here estimates one.
 */
import { useEffect, useState } from 'react'
import { AlertTriangle, Check, ExternalLink, Info, Loader2, RefreshCw, Share2 } from 'lucide-react'
import type { McpGatewayFootprint, McpManagedServer } from '../../api/client'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../../components/ui/dialog'
import { useIsNarrowViewport } from '../../hooks/useIsMobile'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import InfoTip from '../../components/InfoTip'
import {
  type CurrentLaunch,
  detailsWhyKey,
  DOCS_URL,
  launchDiff,
  launchIsApprovable,
  type LaunchRefusal,
  memorySize,
  withCurrentLaunch,
} from './mcpManagementModel'
import { RefusalLaunch, SHARE_BUTTON_CLASS } from './McpManagementLaunchReview'
import { useMcpHandoffHint, useMcpHandoffWouldLoseEdits } from '../connections/mcpStagedEditsContext'
import { safeGetItem, safeSetItem } from '../../utils/safeStorage'
import { McpShareDiagram } from './McpShareDiagram'
import { uiLocation } from '../../uiLocations/uiLocation'

export const HERO_TITLE_ID = 'mcp-hero-title'
const SWITCH_NOTE_ID = 'mcp-hero-switch-note'
const SHARE_DIAGRAM_ID = 'mcp-share-diagram'
/** The sharing card's anchor: `/capabilities?tab=mcp-servers&view=sharing#mcp-sharing`
 *  opens the Sharing view and scrolls here. */
export const SHARING_ANCHOR_ID = 'mcp-sharing'
/** Set once sharing has been turned on here, so the diagram stops showing by default. */
export const SHARE_DIAGRAM_SEEN_KEY = 'kirocrew.mcp.shareDiagramSeen'

function memoryText(bytes: number, approx = false): string {
  const size = memorySize(bytes)
  if (size.unit === 'mb') {
    const value = fmtNumber(size.value, { maximumFractionDigits: 0, useGrouping: false })
    return i18nT(approx ? 'pages.mcpManagement.mb_value_approx' : 'pages.mcpManagement.mb_value', { value })
  }
  const value = fmtNumber(size.value, { minimumFractionDigits: 1, maximumFractionDigits: 1 })
  return i18nT(approx ? 'pages.mcpManagement.gb_value_approx' : 'pages.mcpManagement.gb_value', { value })
}

/** The page-wide switch, drawn larger than a row's, with its own name. */
function HeroSwitch({
  on,
  disabled,
  describedBy,
  onClick,
}: {
  on: boolean
  disabled: boolean
  describedBy?: string
  onClick: () => void
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={i18nT('pages.mcpManagement.share_switch_label')}
      aria-describedby={describedBy}
      {...uiLocation('mcp.share-switch')}
      disabled={disabled}
      onClick={onClick}
      className="inline-flex shrink-0 items-center rounded-full p-1 transition-colors hover:bg-[var(--hover)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)] disabled:cursor-not-allowed disabled:opacity-50"
    >
      <span
        aria-hidden="true"
        className={[
          'relative inline-flex h-[24px] w-[42px] shrink-0 items-center rounded-full transition-colors',
          on ? 'bg-accent' : 'bg-[var(--border-strong,var(--border))]',
        ].join(' ')}
      >
        {/* The knob rides on the accent fill, so it keeps one light face in every theme. */}
        <span
          className={[
            'absolute h-[20px] w-[20px] rounded-full bg-white shadow transition-all',
            on ? 'left-[20px]' : 'left-[2px]',
          ].join(' ')}
        />
      </span>
    </button>
  )
}

export function SharingHero({
  on,
  switchDisabled,
  switchNote,
  stateKnown = true,
  onToggle,
  footprint,
  footprintFailed,
  footprintRefused,
  staleCount,
  reloadBusy,
  reloadNote,
  reloadError,
  onReload,
}: {
  on: boolean
  switchDisabled: boolean
  /** Why the switch is disabled, read to assistive tech only (no visible line). */
  switchNote?: string | null
  /** False while the sharing state is still loading: the diagram waits for it,
   *  so a gateway that already shares never flashes the first-use diagram. */
  stateKnown?: boolean
  onToggle: () => void
  footprint?: McpGatewayFootprint
  /** The footprint read itself failed (a request error, not a null figure). */
  footprintFailed?: boolean
  /** The read was refused for this viewer (a non-owner's 403). It is asked
   *  once, with no retry or polling, and the error notice names the owner-only
   *  reason instead of the generic read failure. */
  footprintRefused?: boolean
  /** Open chats still running their own copy of a server shared now. */
  staleCount: number
  reloadBusy: boolean
  /** Busy chats the last reload skipped, shown in the banner. */
  reloadNote?: string | null
  /** Chats the last reload could not reload: a request failure. */
  reloadError?: string | null
  onReload: () => void
}) {
  const handoffWouldLoseEdits = useMcpHandoffWouldLoseEdits()
  const handoffHint = useMcpHandoffHint()
  const now = footprint?.using_now_bytes
  const withSharing = footprint?.with_sharing_bytes
  // Each figure shows when it was measured, on its own: with sharing off no stub
  // runs to price "with sharing", and that is when the reading now matters most.
  // No placeholder stands in for a missing one.
  const showNow = typeof now === 'number'
  const showWithSharing = showNow && typeof withSharing === 'number'
  const showBanner = on && (staleCount > 0 || !!reloadNote || !!reloadError)
  // Shown until sharing is first turned on; after that, behind the info button.
  const [unseen, setUnseen] = useState(() => safeGetItem(SHARE_DIAGRAM_SEEN_KEY) !== '1')
  const firstUse = stateKnown && !on && unseen
  const [diagramOpen, setDiagramOpen] = useState(false)
  const [diagramRun, setDiagramRun] = useState(0)
  // The page is lazy, so the browser's own jump to #mcp-sharing finds nothing yet.
  useEffect(() => {
    if (window.location.hash === `#${SHARING_ANCHOR_ID}`) {
      document.getElementById(SHARING_ANCHOR_ID)?.scrollIntoView?.({ block: 'start' })
    }
  }, [])
  useEffect(() => {
    if (!on) return
    safeSetItem(SHARE_DIAGRAM_SEEN_KEY, '1')
    setUnseen(false)
  }, [on])
  return (
    <section
      id={SHARING_ANCHOR_ID}
      // What the footprint read is doing, for a test to wait on instead of a
      // timer: pending, ready (answered, figures or not), refused or error.
      data-footprint={footprintRefused ? 'refused' : footprintFailed ? 'error' : footprint ? 'ready' : 'pending'}
      className="min-w-0 space-y-4 rounded-xl border border-[var(--border)] bg-[var(--card)] px-4 py-4 md:px-5"
    >
      <div className="flex min-w-0 items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-3">
          <span
            aria-hidden="true"
            className="mt-0.5 inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[var(--accent-subtle,var(--hover))] text-[var(--accent)]"
          >
            <Share2 size={16} />
          </span>
          <div className="min-w-0">
            <div className="flex min-w-0 items-center gap-1">
              <h2 id={HERO_TITLE_ID} className="text-[15px] font-semibold leading-snug text-[var(--text)]">
                {i18nT('pages.mcpManagement.hero_title')}
              </h2>
              {/* Toggles the diagram; each time it opens, it plays again. */}
              <button
                type="button"
                aria-label={i18nT('pages.mcpManagement.share_diagram_show')}
                aria-expanded={firstUse || diagramOpen}
                aria-controls={SHARE_DIAGRAM_ID}
                onClick={() => {
                  if (firstUse || diagramOpen) {
                    setUnseen(false)
                    setDiagramOpen(false)
                  } else {
                    setDiagramRun(n => n + 1)
                    setDiagramOpen(true)
                  }
                }}
                className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]"
              >
                <Info size={14} aria-hidden="true" />
              </button>
            </div>
            <a
              href={DOCS_URL}
              target="_blank"
              rel="noopener noreferrer"
              className="mt-0.5 inline-flex items-center gap-1 rounded text-[12.5px] text-[var(--accent)] hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]"
            >
              {i18nT('pages.mcpManagement.learn_more')}
              <ExternalLink size={12} aria-hidden="true" />
            </a>
          </div>
        </div>
        <HeroSwitch
          on={on}
          disabled={switchDisabled}
          describedBy={switchNote ? SWITCH_NOTE_ID : undefined}
          onClick={onToggle}
        />
        {switchNote && (
          <span id={SWITCH_NOTE_ID} className="sr-only">
            {switchNote}
          </span>
        )}
      </div>

      {(firstUse || diagramOpen) && <McpShareDiagram id={SHARE_DIAGRAM_ID} run={diagramRun} />}

      {/* A non-owner's 403 is still a rejected request, so it goes through
          ErrorNotice (errors-use-error-notice), but says what happened: the
          figures are owner-only, not "could not be read". */}
      <ErrorNotice
        variant="inline"
        message={
          footprintRefused
            ? i18nT('pages.mcpManagement.footprint_owner_only')
            : footprintFailed
              ? i18nT('pages.mcpManagement.footprint_failed')
              : null
        }
        askAgent={!handoffWouldLoseEdits}
        handoffHint={handoffHint}
      />

      {showNow && (
        <dl className="flex min-w-0 flex-wrap items-end gap-x-4 gap-y-2">
          <div className="min-w-0">
            <dt className="text-[11px] font-semibold uppercase tracking-wider text-[var(--muted)]">
              {i18nT('pages.mcpManagement.using_now')}
            </dt>
            <dd className="m-0 font-mono text-[22px] font-semibold tabular-nums text-[var(--text)]">
              {memoryText(now)}
            </dd>
          </div>
          {showWithSharing && (
            <>
              <span aria-hidden="true" className="pb-1.5 text-[18px] text-[var(--muted)]">
                →
              </span>
              <div className="min-w-0">
                <dt className="text-[11px] font-semibold uppercase tracking-wider text-[var(--muted)]">
                  {i18nT('pages.mcpManagement.with_sharing')}
                </dt>
                <dd className="m-0 font-mono text-[22px] font-semibold tabular-nums text-[var(--accent)]">
                  {memoryText(withSharing, true)}
                </dd>
              </div>
            </>
          )}
        </dl>
      )}

      {showBanner && (
        <div
          role="status"
          className="flex min-w-0 flex-wrap items-center justify-between gap-x-3 gap-y-2 rounded-lg border border-[var(--warn)] bg-[var(--hover)] px-3 py-2 text-[13px] text-[var(--text)]"
        >
          <div className="min-w-0 space-y-0.5">
            {staleCount > 0 && (
              <p id="mcp-stale-banner" className="m-0">
                {i18nT('pages.mcpManagement.stale_banner', { count: staleCount })}
              </p>
            )}
            {reloadNote && <p className="m-0 text-[12.5px] text-[var(--muted)]">{reloadNote}</p>}
            <ErrorNotice variant="inline" message={reloadError ?? null} askAgent={!handoffWouldLoseEdits} handoffHint={handoffHint} />
          </div>
          {staleCount > 0 && (
            <Btn
              type="button"
              className={SHARE_BUTTON_CLASS}
              disabled={reloadBusy}
              aria-describedby="mcp-stale-banner"
              onClick={onReload}
            >
              <RefreshCw size={14} aria-hidden="true" />
              {i18nT('pages.mcpManagement.reload_button', { count: staleCount })}
            </Btn>
          )}
        </div>
      )}
    </section>
  )
}

export function ApprovalCard({
  waiting,
  onReview,
}: {
  waiting: readonly McpManagedServer[]
  onReview: () => void
}) {
  if (waiting.length === 0) return null
  return (
    <section
      aria-labelledby="mcp-approval-title"
      className="min-w-0 space-y-3 rounded-xl border border-[var(--warn)] bg-[var(--card)] px-4 py-3.5 md:px-5"
    >
      <h2
        id="mcp-approval-title"
        className="m-0 flex items-center gap-2 text-[14px] font-semibold text-[var(--text)]"
      >
        <AlertTriangle size={15} className="shrink-0 text-[var(--warn)]" aria-hidden="true" />
        {i18nT('pages.mcpManagement.approval_title', { count: waiting.length })}
      </h2>
      {/* What waiting costs: the title asks, this says what happens meanwhile. */}
      <p className="m-0 text-[12.5px] text-[var(--muted)]">{i18nT('pages.mcpManagement.approval_body')}</p>
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-3 gap-y-2">
        <ul aria-labelledby="mcp-approval-title" className="m-0 flex min-w-0 list-none flex-wrap gap-1.5 p-0">
          {waiting.map(s => (
            <li
              key={s.name}
              className="break-all rounded-full border border-[var(--border)] px-2 py-0.5 font-mono text-[11.5px] text-[var(--text)]"
            >
              {s.name}
            </li>
          ))}
        </ul>
        <Btn
          type="button"
          primary
          className={SHARE_BUTTON_CLASS}
          aria-describedby="mcp-approval-title"
          onClick={onReview}
          {...uiLocation('mcp.review-approve')}
        >
          {i18nT('pages.mcpManagement.review_approve')}
        </Btn>
      </div>
    </section>
  )
}

/** The id of a Review block's Approve button. */
export function reviewApproveId(name: string): string {
  return `mcp-review-approve-${name}`
}

/** One waiting server as the Review dialog opened on it. */
export type ReviewItem = { server: McpManagedServer; refusal: LaunchRefusal }

/**
 * What one Approve in the dialog came back with: null when it landed, else the
 * rejection the block shows through ErrorNotice. `error` is a refusal, said
 * under the launch; `launchMoved` is a moved-past refusal, said above the newer
 * launch the block now shows, which its copy points down to.
 */
export type ReviewAnswer = null | { error: string } | { launchMoved: string }

type ReviewState = { kind: 'pending' | 'approving' | 'approved' | 'skipped'; error?: string; launchMoved?: string }

/**
 * "Review and approve": the servers that wait for an OK, one block each, with
 * what it runs and its own Approve and Skip. No approve-all: every approval is
 * one server's exact launch.
 *
 * The list is the one the dialog opened on, so an approved block stays (as
 * "Approved") instead of vanishing when the status read moves on. Approve
 * pins the launch shown in the block (`refusal.expected_launch` as it was
 * when the dialog opened); a launch that changed underneath is refused by the
 * endpoint, and that refusal is shown in the block. When the refusal itself
 * was moved past, the block shows and pins the launch the endpoint sent back
 * (`currentLaunches`) from then on, and says so above it through ErrorNotice,
 * with the same agent hand-off as the block's other refusals. Skip writes
 * nothing. When every block is handled the dialog closes itself.
 */
export function ReviewApprovalsDialog({
  open,
  items,
  supported,
  returnFocusTo,
  currentLaunches = {},
  onApprove,
  onClose,
}: {
  open: boolean
  items: readonly ReviewItem[]
  supported: boolean
  /** Where focus goes when the dialog closes: the button that opened it. */
  returnFocusTo?: HTMLElement | null
  /** Per server, the launch that stands in for a moved-past refusal. */
  currentLaunches?: Readonly<Record<string, CurrentLaunch>>
  /**
   * The table button's own write, given the launch pinned and the refusal's
   * own `expected_launch`; resolves with what the block then says, or null.
   */
  onApprove: (name: string, expectedLaunch: string, refused?: string, trustChanges?: boolean) => Promise<ReviewAnswer>
  onClose: () => void
}) {
  const handoffWouldLoseEdits = useMcpHandoffWouldLoseEdits()
  const handoffHint = useMcpHandoffHint()
  const narrow = useIsNarrowViewport()
  const [states, setStates] = useState<Record<string, ReviewState>>({})
  // Per server, "Always trust changes to this server"; unchecked each time the dialog opens.
  const [trust, setTrust] = useState<Record<string, boolean>>({})
  // A fresh list each time the dialog opens.
  useEffect(() => {
    if (open) {
      setStates({})
      setTrust({})
    }
  }, [open, items])
  const stateOf = (name: string): ReviewState => states[name] ?? { kind: 'pending' }
  const allHandled =
    items.length > 0 && items.every(i => ['approved', 'skipped'].includes(stateOf(i.server.name).kind))
  useEffect(() => {
    if (open && allHandled) onClose()
  }, [open, allHandled, onClose])

  // After a block is handled, focus the next pending block's Approve (after
  // it, else before it), so the keyboard never lands on the collapsed block
  // or falls back to the page.
  const focusNextPending = (name: string, next: Record<string, ReviewState>) => {
    const at = items.findIndex(i => i.server.name === name)
    const order = [...items.slice(at + 1), ...items.slice(0, at)]
    const target = order.find(i => (next[i.server.name]?.kind ?? 'pending') === 'pending')
    if (!target) return
    window.requestAnimationFrame(() => {
      const button = document.getElementById(reviewApproveId(target.server.name))
      button?.focus({ preventScroll: true })
      button?.scrollIntoView?.({ block: 'nearest' })
    })
  }
  const settle = (name: string, state: ReviewState) =>
    setStates(s => {
      const next = { ...s, [name]: state }
      if (state.kind === 'approved' || state.kind === 'skipped') focusNextPending(name, next)
      return next
    })

  const approve = async (item: ReviewItem) => {
    const name = item.server.name
    const shown = withCurrentLaunch(item.refusal, currentLaunches, name)
    setStates(s => ({ ...s, [name]: { kind: 'approving' } }))
    const answer = await onApprove(name, shown.expected_launch as string, item.refusal.expected_launch, trust[name] === true)
    settle(name, answer ? { kind: 'pending', ...answer } : { kind: 'approved' })
  }

  return (
    <Dialog
      open={open}
      onOpenChange={next => {
        if (!next) onClose()
      }}
    >
      <DialogContent
        maxWidth={narrow ? 10_000 : 760}
        onCloseAutoFocus={e => {
          if (returnFocusTo?.isConnected) {
            e.preventDefault()
            returnFocusTo.focus()
          }
        }}
        // Below md the dialog is a full-screen sheet sized to the DYNAMIC
        // viewport (100dvh, 100vh where dvh is unknown), so a mobile browser's
        // toolbar never hides the last block.
        style={narrow ? { maxHeight: 'none', width: '100%', borderRadius: 0 } : undefined}
        className={narrow ? 'h-screen supports-[height:100dvh]:h-dvh' : undefined}
      >
        <DialogHeader>
          {/* A yes/no question the two buttons answer; its number form follows
              what still waits, so it drops as blocks are handled. */}
          <DialogTitle>
            {i18nT('pages.mcpManagement.review_title', {
              count: Math.max(1, items.filter(i => stateOf(i.server.name).kind !== 'approved' && stateOf(i.server.name).kind !== 'skipped').length),
            })}
          </DialogTitle>
        </DialogHeader>
        {/* The body is the only scroller; its overscroll never reaches the page. */}
        <DialogBody data-testid="mcp-review-body" className="overscroll-contain">
          <div className="space-y-3">
          {/* No explainer here: what sharing risks is said once, in the confirm
              shown when sharing is turned on, and each block's buttons are named
              by their result. */}
          {items.map(item => {
            const { server } = item
            const refusal = withCurrentLaunch(item.refusal, currentLaunches, server.name)
            const st = stateOf(server.name)
            const handled = st.kind === 'approved' || st.kind === 'skipped'
            const nameId = `mcp-review-name-${server.name}`
            const reasonId = `mcp-review-reason-${server.name}`
            // Drop the "what changed" line only when the diff below draws one:
            // an env-value-only change, or a refusal with no approved display,
            // draws none, and there the line is the only sign of a change.
            const diff = refusal.approved_commands !== undefined ? launchDiff(refusal) : null
            const changedHint =
              refusal.reason === 'changed_needs_reapproval' &&
              launchIsApprovable(refusal) &&
              diff !== null &&
              diff.added.length + diff.removed.length + diff.envAdded.length + diff.envRemoved.length > 0
            return (
              <section
                key={server.name}
                aria-labelledby={nameId}
                className="min-w-0 rounded-lg border border-[var(--border)] bg-[var(--bg)] px-3 py-2.5"
              >
                <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
                  <h3 id={nameId} className="m-0 break-all font-mono text-[13px] font-semibold text-[var(--text)]">
                    {server.name}
                  </h3>
                  {handled && (
                    <span role="status" className="inline-flex items-center gap-1 text-[12.5px] text-[var(--muted)]">
                      {st.kind === 'approved' && <Check size={14} className="text-[var(--accent)]" aria-hidden="true" />}
                      {i18nT(st.kind === 'approved' ? 'pages.mcpManagement.review_approved' : 'pages.mcpManagement.review_skipped')}
                    </span>
                  )}
                </div>
                {!handled && (
                  <div className="mt-1.5 min-w-0 space-y-2 text-[12px] text-[var(--muted)]">
                    {/* A changed launch needs no "what changed" line: the diff below
                        says it and the button says what pressing it does. Other
                        reasons (never approved here, not approvable) stay. */}
                    {!changedHint && (
                      <p id={reasonId} className="m-0 text-[12.5px]">
                        {i18nT(detailsWhyKey(server, 'needs_reapproval', refusal))}
                      </p>
                    )}
                    {/* The endpoint's compare-and-set rejected the write and handed
                        back the newer launch drawn just below. A rejected request, so
                        an ErrorNotice; above the launch, not with the error below it,
                        because its copy points down at that launch. */}
                    <ErrorNotice variant="inline" message={st.launchMoved ?? null} askAgent={!handoffWouldLoseEdits} handoffHint={handoffHint} />
                    <RefusalLaunch refusal={refusal} />
                    <ErrorNotice variant="inline" message={st.error ?? null} askAgent={!handoffWouldLoseEdits} handoffHint={handoffHint} />
                    <div className="flex min-w-0 items-center gap-1.5">
                      <label className="flex min-w-0 items-center gap-2 text-[12.5px] text-[var(--text)]">
                        <input
                          type="checkbox"
                          aria-label={i18nT('pages.mcpManagement.trust_changes_label')}
                          className="h-4 w-4 shrink-0 accent-[var(--accent)]"
                          checked={trust[server.name] === true}
                          disabled={st.kind === 'approving'}
                          onChange={e => setTrust(t => ({ ...t, [server.name]: e.target.checked }))}
                        />
                        {i18nT('pages.mcpManagement.trust_changes_label')}
                      </label>
                      {/* Above the checkbox: beside it, a tall tip runs down over
                          the Don't share / Share buttons it is meant to explain. */}
                      <InfoTip text={i18nT('pages.mcpManagement.trust_changes_tip')} placement="top" />
                    </div>
                    <div className={['flex gap-2', narrow ? 'flex-col' : 'flex-wrap justify-end'].join(' ')}>
                      <Btn
                        type="button"
                        className={[SHARE_BUTTON_CLASS, narrow ? 'w-full justify-center' : ''].join(' ')}
                        disabled={st.kind === 'approving'}
                        aria-describedby={nameId}
                        onClick={() => settle(server.name, { kind: 'skipped' })}
                      >
                        {i18nT('pages.mcpManagement.review_skip')}
                      </Btn>
                      <Btn
                        id={reviewApproveId(server.name)}
                        type="button"
                        primary
                        className={[SHARE_BUTTON_CLASS, narrow ? 'w-full justify-center' : ''].join(' ')}
                        disabled={st.kind === 'approving' || !supported}
                        aria-describedby={changedHint ? nameId : `${nameId} ${reasonId}`}
                        onClick={() => void approve(item)}
                      >
                        {st.kind === 'approving' ? (
                          <Loader2 size={14} className="animate-spin" aria-hidden="true" />
                        ) : (
                          <Check size={14} aria-hidden="true" />
                        )}
                        {/* An approval restarts the shared servers and resets open
                            chats, which takes seconds: say it is under way. */}
                        {i18nT(st.kind === 'approving' ? 'pages.mcpManagement.review_sharing' : 'pages.mcpManagement.approve_button')}
                      </Btn>
                    </div>
                  </div>
                )}
              </section>
            )
          })}
          </div>
        </DialogBody>
      </DialogContent>
    </Dialog>
  )
}

export function ConfirmReload({
  open,
  count,
  busy,
  onCancel,
  onConfirm,
}: {
  open: boolean
  count: number
  busy: boolean
  onCancel: () => void
  onConfirm: () => void
}) {
  return (
    <Dialog
      open={open}
      onOpenChange={next => {
        if (!next && !busy) onCancel()
      }}
    >
      <DialogContent maxWidth={460}>
        <DialogHeader>
          <DialogTitle>{i18nT('pages.mcpManagement.reload_confirm_title', { count })}</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <DialogDescription>
            {i18nT('pages.mcpManagement.reload_confirm_body')}
          </DialogDescription>
        </DialogBody>
        <DialogFooter>
          <div className="flex gap-2.5">
            <button
              type="button"
              onClick={onCancel}
              className="rounded-md border border-border px-3.5 py-2 text-[13.5px] text-text"
            >
              {i18nT('pages.mcpManagement.cancel')}
            </button>
            <button
              type="button"
              autoFocus
              disabled={busy}
              onClick={onConfirm}
              className="rounded-md bg-accent px-3.5 py-2 text-[13.5px] font-medium text-accent-fg disabled:opacity-60"
            >
              {i18nT('pages.mcpManagement.reload_button', { count })}
            </button>
          </div>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
