/**
 * Settings -> Security -> Live security posture: the posture section, and the
 * status row and chip primitives it shares with the tailnet card. One of the
 * sections `SecurityPanel.tsx` composes.
 */
import React from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import {
  ShieldCheck, ShieldAlert, Lock, Eye, FileWarning, Terminal, Globe, Fingerprint, KeyRound,
  ScanLine, AlertTriangle, ExternalLink, ChevronRight,
} from 'lucide-react'
import { useAppSelector } from '../../store'
import { Badge } from '../../components/ui'
import { SettingsSection, SettingsCard } from '../../components/settings'
import { api, type DeniedCommandsData, type SandboxPosture, type SecurityPostureData } from '../../api/client'
import { AGENT_SANDBOX_PATH } from '../overview/agentSandboxLink'
import { LINUX_SANDBOX_GUIDE_URL, OS_SANDBOX_DOC_URL } from '../../utils/docsLink'
import { PostureDisclosureRow, CODE_BASE as POSTURE_CODE_BASE } from './PostureDisclosure'
import { MobileConnectMethodsReadError } from './MobileConnectMethodsReadError'
import { i18nT } from '../../i18n/t'
import ErrorNotice from '../../components/ErrorNotice'
import { reportForError } from '../../utils/errorReport'

// Shared with PostureDisclosure so the repo URL lives in exactly one place.
export const CODE_BASE = POSTURE_CODE_BASE

/** Icon per posture-control key. A control the server registers that has no entry
 *  here still renders — with a generic shield — so a new backend control is never
 *  silently dropped from the panel just because the frontend hasn't been updated. */
const POSTURE_ICONS: Record<string, React.ReactNode> = {
  sensitive_paths: <FileWarning size={14} />,
  write_protected_paths: <Lock size={14} />,
  denied_commands: <Terminal size={14} />,
  suspicious_patterns: <AlertTriangle size={14} />,
  tool_schemas: <ScanLine size={14} />,
  redaction_paths: <KeyRound size={14} />,
  credential_families: <Fingerprint size={14} />,
  exfil_heuristics: <Globe size={14} />,
  audit_surfaces: <Eye size={14} />,
  token_auth: <Fingerprint size={14} />,
}

/* ── Live status row ── */
function StatusRow({ icon, label, value, variant, href }: {
  icon: React.ReactNode
  label: string
  /** Omitted while the state is unread: a row never shows a value nobody sent. */
  value?: string
  variant: 'ok' | 'err' | 'warn'
  href?: string
}) {
  const content = (
    <div className={`flex items-center justify-between py-2 group ${href ? 'cursor-pointer' : ''}`}>
      <div className="flex items-center gap-2.5 min-w-0">
        <span className="text-muted shrink-0">{icon}</span>
        <span className="text-[13px] font-semibold text-text group-hover:text-text-strong transition-colors">{label}</span>
      </div>
      <div className="flex items-center gap-1.5">
        {value !== undefined && <Badge variant={variant}>{value}</Badge>}
        {/* Slot is always rendered so linked and unlinked rows keep their badges
         *  on the same right edge — otherwise only the linked rows get pushed
         *  left by the icon's width. */}
        <span className="w-[11px] shrink-0" aria-hidden="true">
          {href && <ExternalLink size={11} className="text-muted opacity-0 group-hover:opacity-100 transition-opacity" />}
        </span>
      </div>
    </div>
  )
  return href
    ? <a href={href} target="_blank" rel="noopener noreferrer" className="block no-underline">{content}</a>
    : content
}

/** A label:value micro-pill. Two-part on purpose: a bare "Added" pill states a
 *  value with no subject, and the three chips only mean something read against
 *  what they measure. Colour comes from theme variables via `Badge`, so the
 *  chips follow a custom palette instead of pinning a hex. */
export function StatusChip({ label, value, variant }: { label: string; value: string; variant: 'ok' | 'warn' | 'muted' }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-[11px] text-muted">
      <span className="uppercase tracking-wider font-medium">{label}</span>
      <Badge variant={variant} className="text-[11px] px-1.5 py-0">{value}</Badge>
    </span>
  )
}

/* ── Process Sandbox row ── */

/** The tier's name on the badge. A tier with no catalog name (`cc`, which only a
 *  policy floor can select) shows as the gateway spells it. */
function tierLabel(tier: string): string {
  if (tier === 'standard') return i18nT('pages.settings.securityPanel.standard')
  if (tier === 'strict') return i18nT('pages.settings.securityPanel.strict')
  return tier
}

const SANDBOX_LINK_CLS = 'inline-flex items-center gap-0.5 rounded text-[12px] text-accent hover:underline focus-ring'

/** The line under the row, with the next step on a line of its own: a link
 *  glued to the end of a translated sentence would be one sentence assembled
 *  from two catalog keys. Indented to the row's label.
 *
 *  `row` and the line share ONE wrapper: the card draws a hairline above each
 *  of its direct children, so as siblings the line would read as a row of its
 *  own, cut off from the state it explains. */
function SandboxNote({ row, text, children }: { row: React.ReactNode; text: string; children?: React.ReactNode }) {
  return (
    <div>
      {row}
      <div className="pl-6 flex flex-col items-start gap-0.5">
        <p className="text-[12px] text-muted leading-relaxed" data-testid="sandbox-row-note">{text}</p>
        {children}
      </div>
    </div>
  )
}

/** What the process sandbox does to a new session's process, as the gateway's
 *  spawn path reports it (`posture.sandbox`). The row shows that verdict and
 *  never one of its own: while the read is in flight it has no badge, and a
 *  state the gateway did not send reads "unavailable", like a control whose
 *  detail could not be resolved.
 *
 *  Only an `enforced` state gets the ok colour. The other three are the danger
 *  colour and carry the next step: the setting's own control when the setting is
 *  what leaves the sandbox off, the host guide when the host cannot build one
 *  (the remedies are opposite, so they never share a link). */
function SandboxRow({ sandbox, loading, platform }: {
  sandbox: SandboxPosture | null | undefined
  loading: boolean
  platform: string | undefined
}) {
  const row = (value: string | undefined, variant: 'ok' | 'err' | 'warn') => (
    <StatusRow icon={<Lock size={14} />} label={i18nT('pages.settings.securityPanel.process_sandbox')}
      value={value} variant={variant} href={`${CODE_BASE}/src/kiro_crew/sandbox.py`} />
  )
  if (!sandbox) {
    return row(loading ? undefined : i18nT('pages.settings.postureDisclosure.unavailable'), 'warn')
  }
  if (sandbox.state === 'enforced') {
    const enforced = row(tierLabel(sandbox.tier), 'ok')
    return sandbox.raised_by_policy
      ? <SandboxNote row={enforced} text={i18nT('pages.settings.securityPanel.sandbox_raised_note')} />
      : enforced
  }
  if (sandbox.state === 'off') {
    return (
      <SandboxNote
        row={row(i18nT('pages.settings.securityPanel.sandbox_off'), 'err')}
        text={i18nT('pages.settings.securityPanel.sandbox_off_note')}
      >
        <Link to={AGENT_SANDBOX_PATH} data-testid="sandbox-row-link" className={SANDBOX_LINK_CLS}>
          <span>{i18nT('pages.settings.securityPanel.ssh_agent_sandbox_link')}</span>
          <ChevronRight size={12} aria-hidden="true" className="shrink-0" />
        </Link>
      </SandboxNote>
    )
  }
  const refused = sandbox.state === 'refused'
  return (
    <SandboxNote
      row={row(i18nT(refused
        ? 'pages.settings.securityPanel.sandbox_unavailable'
        : 'pages.settings.securityPanel.sandbox_unenforced'), 'err')}
      text={i18nT(refused
        ? 'pages.settings.securityPanel.sandbox_refused_note'
        : 'pages.settings.securityPanel.sandbox_unenforced_note')}
    >
      <a
        href={platform === 'linux' ? LINUX_SANDBOX_GUIDE_URL : OS_SANDBOX_DOC_URL}
        target="_blank"
        rel="noopener noreferrer"
        data-testid="sandbox-row-link"
        className={SANDBOX_LINK_CLS}
      >
        <span>{i18nT('pages.settings.securityPanel.sandbox_guide_link')}</span>
        <ExternalLink size={11} aria-hidden="true" className="shrink-0" />
      </a>
    </SandboxNote>
  )
}

/* ── Live Security Posture section ── */

/** The two single-valued modes plus the live posture registry.
 *
 *  Reads `denied-commands` on the SAME query key the rules section uses, so the
 *  two share one cache entry and one request rather than racing: the deny gate's
 *  pill has to show the EFFECTIVE count (after opt-outs), which only that
 *  endpoint knows. */
export function PostureSection() {
  const status = useAppSelector(s => s.dashboard.status)
  const yolo = status?.yolo ?? false
  const { data: dc, isError: dcError, error: dcReadError } = useQuery<DeniedCommandsData>({ queryKey: ['denied-commands'], queryFn: api.deniedCommands })
  // The posture registry supersedes the old flat `securityStats` counts — it
  // carries the same numbers PLUS the items behind them, so the panel reads one
  // endpoint instead of two. Long staleTime: the controls are code-derived and
  // only change on upgrade (the one runtime-variable count, denied_commands,
  // comes from the `denied-commands` query above and is invalidated on mutation).
  // Its `sandbox` field follows config.json, so the config refresh frame and the
  // reconnect re-read both invalidate this key (`hooks/websocket/serverState.ts`).
  const { data: posture, isLoading: postureLoading, isError: postureError, error: postureReadError } = useQuery<SecurityPostureData>({
    queryKey: ['security-posture'],
    queryFn: api.securityPosture,
    staleTime: 300_000,
  })
  const controls = posture?.controls ?? []
  // Enabled BUILT-INS only. `dc.effective_count` is builtins + user_added, which
  // is the right number for "rules enforced overall" but wrong for the posture
  // row, whose denominator is the built-in table: one custom deny made it read
  // "138 of 137 built-in rules".
  const enabledBuiltins = (dc?.builtins ?? []).filter(r => r.enabled).length

  return (
    <SettingsSection title={i18nT('pages.settings.securityPanel.live_security_posture')}>
      <MobileConnectMethodsReadError />
      {/* data-setting-label: deep-link anchor for the manual registry entry
        * (settingsManual.ts `security.live-security-posture`) — the section is
        * raw markup the extractor cannot see, so without this the highlight
        * would querySelector a label no element carries and silently no-op. */}
      <div data-setting-label={i18nT('pages.settings.securityPanel.live_security_posture')}>
      <SettingsCard>
        {/* Non-expandable rows: single-valued modes, not counted sets. */}
        <SandboxRow sandbox={postureError ? undefined : posture?.sandbox} loading={postureLoading} platform={status?.platform} />
        <StatusRow
          icon={yolo ? <ShieldAlert size={14} /> : <ShieldCheck size={14} />}
          label={i18nT('pages.settings.securityPanel.tool_approval')}
          value={yolo ? i18nT('pages.settings.securityPanel.yolo_auto_approve') : i18nT('pages.settings.securityPanel.interactive')}
          variant={yolo ? 'err' : 'ok'}
        />

        {/* Expandable rows, driven entirely by the live posture registry — each
            count is derived server-side from the control it describes, and
            clicking it reveals the concrete list. */}
        <div className="mt-1 pt-1 border-t border-border">
          {postureError ? (
            // Read failure on a read-only status list → hand-off on.
            <ErrorNotice
              className="my-1"
              message={i18nT('pages.settings.securityPanel.security_posture_detail_is_temporarily_unavailab')}
              report={reportForError(postureReadError)}
              askAgent
            />
          ) : postureLoading ? (
            <div className="text-[12px] text-muted py-2">{i18nT('pages.settings.securityPanel.loading_security_posture')}</div>
          ) : (
            controls.map(control => (
              <PostureDisclosureRow
                key={control.key}
                control={control}
                icon={POSTURE_ICONS[control.key] ?? <ShieldCheck size={14} />}
                // The registry counts the SHIPPED built-in rule table; the live
                // effective count reflects the user's opt-outs and policy pins,
                // so the pill must show the latter to match what is enforced.
                //
                // Three distinct states, because conflating them misreports the
                // gate in one direction or the other:
                //   resolved  → enabledBuiltins (what is actually enforced)
                //   LOADING   → undefined, i.e. fall back to the server's shipped
                //               total. Honest while in flight: it is the real rule
                //               count, just not yet narrowed by opt-outs. Passing
                //               null here instead would paint "unavailable" over a
                //               fully-enforced gate — the misleading-security-signal
                //               failure the governance viewer also guards against.
                //   ERROR     → null, i.e. "unavailable". We cannot know the opt-out
                //               state, so claiming the shipped total is enforced
                //               would over-report — a rule the user disabled would
                //               be counted as active, indefinitely (the query has
                //               stopped retrying).
                //
                // Counts ENABLED BUILTINS, not `dc.effective_count`: that field is
                // builtins + user_added, so a single custom deny made this row read
                // "138 of 137 built-in rules" — a nonsense ratio against a
                // built-in-only denominator. Custom rules have their own card in
                // the Denied Commands section.
                countOverride={control.key !== 'denied_commands'
                  ? undefined
                  : dc ? enabledBuiltins : dcError ? null : undefined}
                // Only the denied-commands read is a gateway failure; a control the
                // server itself flags unavailable has no failed call to report.
                report={control.key === 'denied_commands' && !dc && dcReadError ? reportForError(dcReadError) : undefined}
                // The custom-pattern sentence carries no count on purpose: a count
                // here would need per-locale plural forms to say "1 pattern" vs
                // "2 patterns" (the previous raw-English version read "1 custom
                // pattern are"), and the number is already on the rail and in the
                // Denied Commands pane. This sentence's job is to explain the
                // DENOMINATOR, not to enumerate.
                note={control.key === 'denied_commands' && dc
                  ? i18nT('pages.settings.securityPanel.built_in_rules_enforced_note', {
                    enabled: enabledBuiltins,
                    total: dc.builtins.length,
                  })
                    + (dc.user_added.length > 0
                      ? ' ' + i18nT('pages.settings.securityPanel.custom_patterns_counted_separately')
                      : '')
                  : undefined}
              />
            ))
          )}
        </div>
      </SettingsCard>
      </div>
    </SettingsSection>
  )
}
