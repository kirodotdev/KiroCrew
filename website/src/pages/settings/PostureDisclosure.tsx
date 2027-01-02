import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { motion, AnimatePresence } from 'framer-motion'
import { ChevronRight, AlertTriangle, ExternalLink } from 'lucide-react'
import { Badge, SearchInput } from '../../components/ui'
import Clickable from '../../components/Clickable'
import ErrorNotice from '../../components/ErrorNotice'
import { queryOptions } from '@tanstack/react-query'
import { api, type PostureControl, type PostureItem, type SecurityPostureData } from '../../api/client'

import { i18nT } from '../../i18n/t'
/* ── Expandable security-posture row ──
 *
 * Each posture count is a disclosure rather than a dead pill: click it and the
 * concrete list it covers expands inline, filterable once it gets long.
 *
 * Counts come from the server as `items.length`, so the pill and the list can
 * never disagree. A `count` of null means the control was temporarily
 * unresolvable — rendered as an explicit warning, never as "0", so an operator
 * is never told a control covers nothing when it may well be active.
 */

/** Base for source deep links. Exported so `SecurityPanel` shares this one
 *  definition rather than each file carrying its own copy of the repo URL. */
export const CODE_BASE = 'https://github.com/kirodotdev/KiroCrew/blob/main'

/** Show the filter box once scanning the list by eye stops being practical. */
const FILTER_THRESHOLD = 12

/** Cap the initial render of a very long list; the rest is one click away.
 *  Keeps the 137-rule deny list from pushing 137 rows into the DOM on expand. */
const INITIAL_VISIBLE = 25

/** Heuristic: render an item label as code only when it looks like code.
 *
 *  Labels are heterogeneous by design — some are identifiers (`~/.aws`,
 *  `spawn_run`, `| bash`, `dashboard/state.py`) and some are English (a deny
 *  rule's description, "AWS access keys", "Slack handler"). Mono + `break-all`
 *  is right for the former and wrong for the latter (it hyphenates mid-word).
 *
 *  Requires a code SHAPE, not merely brevity: a length-only rule
 *  ("short ⇒ code") mis-fonts short *English phrases*, which are not
 *  identifiers. So: no spaces at all, or a path/glob/shell/extension marker. */
function isCodeLabel(label: string): boolean {
  return !label.includes(' ') || /[~/|*$\\]|^-|\.\w+$/.test(label)
}

/** "<count> <unit>" in the user's language, chosen by the control's stable `key`.
 *
 *  The server's `unit` is English (`security_posture_controls.py`), so the catalog
 *  owns the translated, plural-aware wording for every shipped control. A key this
 *  build does not know yet (a newer backend) falls back to the server's English
 *  unit rather than dropping the count. Each key is spelled out in full so the
 *  catalog's dead-key and key-reference checks can see it. */
export function postureAmount(key: string, count: number, unit: string): string {
  switch (key) {
    case 'sensitive_paths': return i18nT('pages.settings.postureDisclosure.count_sensitive_paths', { count })
    case 'write_protected_paths': return i18nT('pages.settings.postureDisclosure.count_write_protected_paths', { count })
    case 'denied_commands': return i18nT('pages.settings.postureDisclosure.count_denied_commands', { count })
    case 'suspicious_patterns': return i18nT('pages.settings.postureDisclosure.count_suspicious_patterns', { count })
    case 'tool_schemas': return i18nT('pages.settings.postureDisclosure.count_tool_schemas', { count })
    case 'redaction_paths': return i18nT('pages.settings.postureDisclosure.count_redaction_paths', { count })
    case 'credential_families': return i18nT('pages.settings.postureDisclosure.count_credential_families', { count })
    case 'exfil_heuristics': return i18nT('pages.settings.postureDisclosure.count_exfil_heuristics', { count })
    case 'audit_surfaces': return i18nT('pages.settings.postureDisclosure.count_audit_surfaces', { count })
    case 'token_auth': return i18nT('pages.settings.postureDisclosure.count_token_auth', { count })
    default: return `${count} ${unit}`
  }
}

/** The control's name in the user's language, chosen by its stable `key`; the
 *  server's English `label` is the fallback for a key this build does not know. */
export function postureLabel(key: string, label: string): string {
  switch (key) {
    case 'sensitive_paths': return i18nT('pages.settings.postureDisclosure.label_sensitive_paths')
    case 'write_protected_paths': return i18nT('pages.settings.postureDisclosure.label_write_protected_paths')
    case 'denied_commands': return i18nT('pages.settings.postureDisclosure.label_denied_commands')
    case 'suspicious_patterns': return i18nT('pages.settings.postureDisclosure.label_suspicious_patterns')
    case 'tool_schemas': return i18nT('pages.settings.postureDisclosure.label_tool_schemas')
    case 'redaction_paths': return i18nT('pages.settings.postureDisclosure.label_redaction_paths')
    case 'credential_families': return i18nT('pages.settings.postureDisclosure.label_credential_families')
    case 'exfil_heuristics': return i18nT('pages.settings.postureDisclosure.label_exfil_heuristics')
    case 'audit_surfaces': return i18nT('pages.settings.postureDisclosure.label_audit_surfaces')
    case 'token_auth': return i18nT('pages.settings.postureDisclosure.label_token_auth')
    default: return label
  }
}

/** The posture read both SEL rows share. Nothing pushes when the security log stops
 *  or resumes recording, so each section reads again when it opens and while open. */
export const securityPostureQuery = queryOptions<SecurityPostureData>({
  queryKey: ['security-posture'],
  queryFn: () => api.securityPosture(),
  staleTime: 0,
  refetchInterval: 30_000,
})

/** The security log's state chip while it drops events, on both of its rows (here
 *  and Defense-in-depth). The reason and its repair render beside it through
 *  `RecordingProblemNotice`. */
export function NotRecordingBadge() {
  return (
    <Badge variant="warn" className="shrink-0">
      <AlertTriangle className="lucide-inline" /> {i18nT('pages.settings.postureDisclosure.not_recording')}
    </Badge>
  )
}

/** Why the security log drops events, or that its end is missing, in the gateway's
 *  words. askAgent on: both hosts are read-only lists with nothing to lose. */
export function RecordingProblemNotice({ problem }: { problem?: string }) {
  return <ErrorNotice variant="inline" impact="partial" askAgent message={problem} />
}

export const POSTURE_LINK_CLS = 'inline-flex items-center gap-0.5 rounded text-[12px] text-accent hover:underline focus-ring'

/** Link to the Security section that changes a control, for the controls that have
 *  one. The posture and layer lists hold no switches, so a row says where its own are. */
export function ControlSettingsLink({ controlKey }: { controlKey: string }) {
  const target = controlKey === 'denied_commands'
    ? { to: '/settings/security/rules?highlight=security.denied-commands', page: i18nT('pages.settings.securityPanel.denied_commands') }
    : controlKey === 'redaction_paths'
      ? { to: '/settings/security/redaction?highlight=security.redact-credentials', page: i18nT('pages.settings.securityPanel.redaction_section') }
      : null
  if (!target) return null
  return (
    <Link to={target.to} className={POSTURE_LINK_CLS}>
      <span>{i18nT('hooks.frameLinkBridge.openNamedPage', { page: target.page })}</span>
      <ChevronRight size={12} aria-hidden="true" className="shrink-0" />
    </Link>
  )
}

function ItemRow({ item, rowRef }: { item: PostureItem; rowRef?: React.Ref<HTMLDivElement> }) {
  const code = isCodeLabel(item.label)
  return (
    <div ref={rowRef} tabIndex={rowRef ? -1 : undefined} className="py-1.5 pl-6 pr-1 focus-ring-accent">
      <div
        className={
          code
            ? 'text-[13px] text-text font-mono break-all'
            : 'text-[13px] text-text font-body leading-relaxed break-words'
        }
      >
        {item.label}
      </div>
      {item.detail && (
        <div className="text-[12px] text-muted mt-0.5 leading-relaxed break-words font-body">{item.detail}</div>
      )}
    </div>
  )
}

export function PostureDisclosureRow({
  control,
  icon,
  /** Overrides the server count — used by the denied-commands row, whose live
   *  effective count (after opt-outs + policy pins) differs from the shipped
   *  rule-table length the registry reports. */
  countOverride,
  /** Extra note rendered under the summary, e.g. "N of M enabled". */
  note,
}: {
  control: PostureControl
  icon: React.ReactNode
  countOverride?: number | null
  note?: string
}) {
  const [open, setOpen] = useState(false)
  const [filter, setFilter] = useState('')
  // Which filter query the user asked to see in full (null = none).
  const [expandedFor, setExpandedFor] = useState<string | null>(null)
  // Show more leaves the DOM once pressed, taking keyboard focus with it, so
  // focus moves to the first row it revealed.
  const firstRevealedRef = useRef<HTMLDivElement>(null)
  const [revealPending, setRevealPending] = useState(false)
  useEffect(() => {
    if (!revealPending) return
    setRevealPending(false)
    firstRevealedRef.current?.focus()
  }, [revealPending])

  const count = countOverride !== undefined ? countOverride : control.count
  // Keyed off the RESOLVED count, not `control.unavailable`: when a caller supplies
  // a live override the row has a real number to show, so the server's degraded
  // flag must not override it into a warning. A null count is the only honest
  // "unresolved" — and it is never rendered as 0, which would read as "this
  // control covers nothing".
  const unresolved = count === null

  const filtered = useMemo(() => {
    const q = filter.trim().toLowerCase()
    if (!q) return control.items
    return control.items.filter(
      i => i.label.toLowerCase().includes(q) || i.detail.toLowerCase().includes(q)
    )
  }, [control.items, filter])

  // "Show all" is scoped to the filter it was granted under. Keying it to the
  // query (not a bare boolean) resets the INITIAL_VISIBLE DOM cap whenever the
  // set changes, so an expansion of a NARROW filtered subset cannot survive
  // clearing that filter and dump every row — while still letting the user
  // reach the tail of a filtered list (which a plain `expanded && !filter`
  // guard would make unreachable).
  const query = filter.trim()
  const showAll = expandedFor !== null && expandedFor === query
  const visible = showAll ? filtered : filtered.slice(0, INITIAL_VISIBLE)
  const hidden = filtered.length - visible.length
  // An expandable row needs something to expand INTO. A resolved control with no
  // items (possible for a future control whose list is genuinely empty) stays a
  // plain row rather than an affordance that opens onto nothing.
  const canExpand = control.items.length > 0

  // The badge carries the row's actual payload, so fold it into the accessible
  // name — an `aria-label` overrides name-from-content, and a keyboard user
  // hearing only "Show Output redaction details" would miss the count entirely.
  const name = postureLabel(control.key, control.label)
  const amount = unresolved ? null : postureAmount(control.key, count, control.unit)
  const notRecording = !unresolved && !!control.recording_problem
  const labelVars = {
    label: name,
    amount: notRecording
      ? i18nT('pages.settings.postureDisclosure.not_recording')
      : amount ?? i18nT('pages.settings.postureDisclosure.currently_unavailable'),
  }
  const headerLabel = !canExpand
    ? undefined
    : open
      ? i18nT('pages.settings.postureDisclosure.hide_details', labelVars)
      : i18nT('pages.settings.postureDisclosure.show_details', labelVars)

  const headerInner = (
    <>
      <div className="flex items-center gap-2.5 min-w-0">
        {canExpand ? (
          <motion.span
            className="shrink-0 text-muted group-hover:text-text transition-colors flex items-center"
            animate={{ rotate: open ? 90 : 0 }}
            transition={{ type: 'spring', damping: 22, stiffness: 300 }}
          >
            <ChevronRight className="lucide-inline" />
          </motion.span>
        ) : (
          <span className="shrink-0 w-3.5" aria-hidden="true" />
        )}
        <span className="text-muted shrink-0 flex items-center">{icon}</span>
        <span className="text-[13px] font-semibold text-text group-hover:text-text-strong transition-colors truncate">
          {name}
        </span>
      </div>
      <div className="flex items-center gap-1.5 shrink-0">
        {unresolved ? (
          /* errors-use-error-notice: status chip only — the failure message and
             the agent hand-off render through the ErrorNotice directly under
             this header row (see `unresolved` below). The chip sits inside the
             row's Clickable, so a hand-off button here would nest a button in a
             button and toggle the disclosure on click. */
          <Badge variant="warn"><AlertTriangle className="lucide-inline" /> {i18nT('pages.settings.postureDisclosure.unavailable')}</Badge>
        ) : notRecording ? (
          <NotRecordingBadge />
        ) : (
          <Badge variant={control.history_notice ? 'warn' : 'ok'} className="tabular-nums">{amount}</Badge>
        )}
      </div>
    </>
  )

  const headerClass = `flex items-center justify-between gap-3 py-2.5 group rounded-md transition-colors ${canExpand ? 'cursor-pointer hover:bg-bg-hover/40' : 'cursor-default'}`

  return (
    <div className="border-t border-border first:border-t-0">
      {/* A control with nothing to expand renders as a PLAIN row, not a disabled
          Clickable: `disabled` would emit role="button" + aria-disabled, so an
          unavailable control would announce as a broken button instead of the
          status row it actually is (matching StatusRow's plain-div precedent). */}
      {canExpand ? (
        <Clickable
          onClick={() => setOpen(o => !o)}
          aria-expanded={open}
          aria-label={headerLabel}
          className={headerClass}
        >
          {headerInner}
        </Clickable>
      ) : (
        <div className={headerClass}>{headerInner}</div>
      )}
      {/* A null count is a FAILED resolution (the denied-commands query
          rejected, or the server flagged the control unavailable), so the
          message goes through ErrorNotice. Outside the Clickable header so the
          hand-off is a real button, not one nested in another. askAgent on: a
          read-only posture list holds nothing to lose. */}
      {unresolved && (
        <div className="pb-2 pl-6">
          <ErrorNotice
            variant="inline"
            askAgent
            message={i18nT('pages.settings.postureDisclosure.live_count_unavailable')}
          />
        </div>
      )}
      {[control.recording_problem, control.history_notice].map(notice => !unresolved && notice && (
        <div key={notice} className="pb-2 pl-6">
          <RecordingProblemNotice problem={notice} />
        </div>
      ))}
      <AnimatePresence initial={false}>
        {open && canExpand && (
          <motion.div
            key="detail"
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: 'auto', opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ type: 'spring', damping: 26, stiffness: 280, mass: 0.7 }}
            style={{ overflow: 'hidden' }}
          >
            <div className="pb-2 pl-6">
              {/* The notice above already gives the reason; the summary would repeat
                  it, or still claim a verifiable chain. */}
              {control.summary && !notRecording && !control.history_notice && (
                <div className="text-[12px] text-muted leading-relaxed pr-2 pb-1.5">{control.summary}</div>
              )}
              {note && <div className="text-[12px] text-muted leading-relaxed pr-2 pb-1.5">{note}</div>}
              <div className="pb-1.5 empty:hidden"><ControlSettingsLink controlKey={control.key} /></div>

              {control.items.length >= FILTER_THRESHOLD && (
                <div className="pb-1.5 pr-2">
                  <SearchInput
                    value={filter}
                    onChange={e => setFilter(e.target.value)}
                    placeholder={i18nT('pages.settings.postureDisclosure.filter_amount', {
                      amount: postureAmount(control.key, control.items.length, control.unit),
                    })}
                    aria-label={i18nT('pages.settings.postureDisclosure.filter', { label: name })}
                  />
                </div>
              )}

              {filtered.length === 0 ? (
                <div className="text-[12px] text-muted py-2 pl-6">{i18nT('pages.settings.postureDisclosure.no_matches_for_query', { query: filter })}</div>
              ) : (
                <div className="divide-y divide-border rounded-md bg-bg-elevated/40">
                  {/* Index-keyed: labels are unique across every shipped control
                      today, but a future duplicate must not trip React's
                      duplicate-key path — and the list is only ever re-rendered
                      wholesale (filter/expand), so index keys cost nothing. */}
                  {visible.map((item, i) => (
                    <ItemRow key={`${control.key}-${i}`} item={item} rowRef={showAll && i === INITIAL_VISIBLE ? firstRevealedRef : undefined} />
                  ))}
                </div>
              )}

              {hidden > 0 && (
                <button
                  type="button"
                  className="text-[12px] text-accent hover:underline bg-transparent border-none cursor-pointer p-0 mt-1.5 ml-6"
                  onClick={() => { setExpandedFor(query); setRevealPending(true) }}
                >
                  {i18nT('pages.settings.postureDisclosure.show_more_count', { count: hidden })}
                </button>
              )}

              {control.source && (
                <a
                  href={`${CODE_BASE}/${control.source}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1.5 text-[12px] text-accent hover:underline mt-2 ml-6 no-underline"
                >
                  <ExternalLink className="lucide-inline" />
                  <span className="font-mono">{control.source}</span>
                </a>
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}
