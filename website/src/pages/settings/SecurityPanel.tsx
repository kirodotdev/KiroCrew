/**
 * SecurityPanel: Settings -> Security, a list-detail inspector over the sections
 * in `SECURITY_SECTIONS`. This file holds the rail (the section registry, the rail
 * summaries, the panel) and the Documentation section. Each other section lives in
 * a sibling owner, and every name callers import from here is re-exported:
 * - `SecurityPanelPosture.tsx`: Live security posture
 * - `SecurityPanelApprovalFlow.tsx`: How approvals work
 * - `SecurityPanelApprovals.tsx`: Auto-approve
 * - `SecurityPanelSshAgent.tsx`: SSH agent forwarding
 * - `SecurityPanelDeniedCommands.tsx`: Denied commands
 * - `SecurityPanelTailnet.tsx`: Tailnet
 * - `SecurityPanelTrust.tsx`: Third-party apps, Registry trust
 * - `SecurityPanelAppAccess.tsx`: the two app access switches, beside Third-party apps
 * - `SecurityPanelRedaction.tsx`: Redaction
 * - `SecurityPanelBodyFields.tsx`: Message body fields
 * - `SecurityPanelSafetySwitches.tsx`: Safety switches
 * - `SecurityPanelBrowser.tsx`: Browser
 * - `SecurityPanelLayers.tsx`: Defense-in-depth architecture
 * - `SecurityPanelGovernance.tsx`: Governance policy
 * Callers import from this file; an owner never imports it.
 */
import OwnerOnly from '../../components/OwnerOnly'
import React, { Suspense, lazy, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ShieldCheck, EyeOff, Terminal, Layers, ExternalLink, Gavel, Boxes, BookOpen,
  Network, GitBranch, Mail, ShieldAlert, KeyRound, Globe, Route, CloudAlert, Rocket,
} from 'lucide-react'
import { useAppSelector } from '../../store'
import { SettingsSubNav } from '../../components/SettingsSubNav'
import { SettingsSection, SettingsCard, SettingsLearnMore } from '../../components/settings'
import { api, type DeniedCommandsData, type TailnetStatusData } from '../../api/client'

import { i18nT } from '../../i18n/t'
import { CODE_BASE, PostureSection } from './SecurityPanelPosture'
import { type KirocrewCfgShape, YoloDurationCard } from './SecurityPanelApprovals'
import { DeniedCommandsSection } from './SecurityPanelDeniedCommands'
import { SoftConfirmSection } from './SecurityPanelSoftConfirm'
import { TAILNET_STATE_KEY, TailnetOriginCard } from './SecurityPanelTailnet'
import { ThirdPartyAppsCard, TrustedRegistriesCard } from './SecurityPanelTrust'
import { AppAccessCard } from './SecurityPanelAppAccess'
import { RedactionSection } from './SecurityPanelRedaction'
import { BodyFieldsSection } from './SecurityPanelBodyFields'
import { SafetySwitchesSection } from './SecurityPanelSafetySwitches'
import { BrowserSecuritySection } from './SecurityPanelBrowser'
import { FEATURES, LayersSection } from './SecurityPanelLayers'
import { GovernancePolicyViewer } from './SecurityPanelGovernance'
import { BotsMissingCards, type BotsRestored } from './SecurityPanelBotsMissing'
import { ConfigPendingCards } from './SecurityPanelConfigPending'
import { ApprovalModesSection } from './SecurityPanelApprovalModes'
export { trustFailureMessage, registryTrustFailureMessage } from './SecurityPanelTrust'
export { RedactionAllowedHostsCard, RedactionSection } from './SecurityPanelRedaction'
export { FEATURE_LABEL_KEY, FEATURE_DESCRIPTION_KEY } from './SecurityPanelLayers'
export { SCOPE_LABEL_KEY, humaniseScopeLeaf, GOV_PLANE_TITLE_KEY } from './SecurityPanelGovernance'

// Its own chunk: the figure's geometry and drawing kit are only needed once
// someone opens the section.
const ApprovalFlowSection = lazy(async () => ({
  default: (await import('./SecurityPanelApprovalFlow')).ApprovalFlowSection,
}))

/* ── Documentation section ── */
// Its own chunk: the section is opened rarely, and inlining it put the
// SettingsPage chunk over its bundle budget.
const SshAgentConsentCard = lazy(async () => ({
  default: (await import('./SecurityPanelSshAgent')).SshAgentConsentCard,
}))

function DocsSection() {
  return (
    <SettingsSection title={i18nT('pages.settings.securityPanel.documentation')}>
      <SettingsCard>
        <div className="flex flex-col gap-2">
          {[
            { label: i18nT('pages.settings.securityPanel.security_model'), href: `${CODE_BASE}/src/kiro_crew/docs/security-model.md` },
            { label: i18nT('pages.settings.securityPanel.security_deep_dive'), href: `${CODE_BASE}/docs/architecture/security-deep-dive.md` },
            { label: i18nT('pages.settings.securityPanel.security_module_spec'), href: `${CODE_BASE}/docs/system-specs/modules/security.md` },
          ].map(link => (
            <a key={link.label} href={link.href} target="_blank" rel="noopener noreferrer" className="flex items-center gap-2 text-[13px] text-accent hover:underline py-1">
              <ExternalLink size={12} />
              {link.label}
            </a>
          ))}
        </div>
      </SettingsCard>
    </SettingsSection>
  )
}

/* ── Section registry ───────────────────────────────────────────────────────
 *
 * The panel is a list-detail inspector rather than one long scroll: it mixes
 * things the user can change (approval, rules, third-party apps) with things
 * that are enforced for them (the layers, the enterprise ceiling), and stacking
 * both in one column gave a knob and a read-only fact identical visual weight.
 * The rail states which is which before any row is read, and the two large
 * tables (137 rules, ~20 governed scopes) get a pane instead of a fold.
 */
type SecuritySectionKey = 'posture' | 'approvalFlow' | 'approval' | 'rules' | 'soft_confirm' | 'tailnet' | 'apps' | 'registries' | 'redaction' | 'bodyFields' | 'safety' | 'browser' | 'ssh_agent' | 'layers' | 'governance' | 'docs'
type SecuritySectionGroup = 'status' | 'yours' | 'enforced' | 'reference' | 'danger'

interface SecuritySectionDef {
  key: SecuritySectionKey
  icon: React.ReactNode
  group: SecuritySectionGroup
}

/**
 * Catalog KEY per rail label — reusing each section's EXISTING heading key, not
 * a new parallel set. The rail label and the pane's own `SettingsSection` title
 * are the same words by construction, so they cannot drift, and translators are
 * not asked to name the same section twice.
 *
 * The one deliberate exception is `registries`: the rail is an 11px line that
 * wraps on the longest names, so it keeps the short `…section_title_rail`
 * ("Registry trust"), while the pane's `SettingsSection` uses the descriptive
 * `…section_title` ("Registries trusted with your Git credentials") — a
 * first-time reader has to be told WHOSE credentials are at stake, and that
 * sentence does not fit the rail. The two keys live under the same
 * `trustedRegistries` block so a translator still names the section once.
 *
 * Keys, not copy, and indexed inline at the `i18nT()` call for the reason given
 * on `FEATURE_LABEL_KEY`: a module-scope `i18nT()` would freeze the boot
 * language, and a key the i18n lint cannot resolve statically is a key it cannot
 * verify exists.
 */
export const SECTION_LABEL_KEY: Record<SecuritySectionKey, string> = {
  posture: 'pages.settings.securityPanel.live_security_posture',
  approvalFlow: 'pages.settings.securityPanel.approvalFlow.title',
  rules: 'pages.settings.securityPanel.denied_commands',
  soft_confirm: 'pages.settings.securityPanel.softConfirm.section_title',
  tailnet: 'pages.settings.securityPanel.tailnet_section',
  apps: 'pages.settings.securityPanel.third_party_apps_section',
  registries: 'pages.settings.securityPanel.trustedRegistries.section_title_rail',
  redaction: 'pages.settings.securityPanel.redaction_section',
  bodyFields: 'pages.settings.securityPanel.bodyFields.section_title',
  safety: 'pages.settings.securityPanel.safetySwitches.section_title',
  browser: 'pages.settings.securityPanel.browserSection.section_title',
  ssh_agent: 'pages.settings.securityPanel.ssh_agent_section',
  layers: 'pages.settings.securityPanel.defense_in_depth_architecture',
  governance: 'pages.settings.securityPanel.governance_policy',
  docs: 'pages.settings.securityPanel.documentation',
  // Last, as on the rail: the Danger zone.
  approval: 'pages.settings.securityPanel.yolo_auto_approve',
}

/** Catalog KEY per rail group header. */
export const SECTION_GROUP_KEY: Record<SecuritySectionGroup, string> = {
  status: 'pages.settings.securityPanel.section_group_status',
  yours: 'pages.settings.securityPanel.section_group_your_settings',
  enforced: 'pages.settings.securityPanel.section_group_enforced',
  reference: 'pages.settings.securityPanel.section_group_reference',
  danger: 'pages.settings.securityPanel.section_group_danger',
}

/** Display order. The group of each entry drives the rail's headers, so entries
 *  sharing a group must stay adjacent. */
const SECURITY_SECTIONS: readonly SecuritySectionDef[] = [
  { key: 'posture', icon: <ShieldCheck size={15} />, group: 'status' },
  { key: 'approvalFlow', icon: <Route size={15} />, group: 'status' },
  { key: 'rules', icon: <Terminal size={15} />, group: 'yours' },
  { key: 'soft_confirm', icon: <CloudAlert size={15} />, group: 'yours' },
  { key: 'tailnet', icon: <Network size={15} />, group: 'yours' },
  { key: 'apps', icon: <Boxes size={15} />, group: 'yours' },
  { key: 'registries', icon: <GitBranch size={15} />, group: 'yours' },
  { key: 'redaction', icon: <EyeOff size={15} />, group: 'yours' },
  { key: 'bodyFields', icon: <Mail size={15} />, group: 'yours' },
  { key: 'safety', icon: <ShieldAlert size={15} />, group: 'yours' },
  { key: 'browser', icon: <Globe size={15} />, group: 'yours' },
  { key: 'ssh_agent', icon: <KeyRound size={15} />, group: 'yours' },
  { key: 'layers', icon: <Layers size={15} />, group: 'enforced' },
  { key: 'governance', icon: <Gavel size={15} />, group: 'enforced' },
  { key: 'docs', icon: <BookOpen size={15} />, group: 'reference' },
  // YOLO, at the bottom on its own: it approves nearly everything.
  { key: 'approval', icon: <Rocket size={15} className="text-danger" />, group: 'danger' },
]

/** One rail row. `summary` is a live, FACTUAL value (a count, an on/off) — never
 *  a verdict: a rail that renders its own "OK" is a security claim made by the
 *  navigation, and it would keep claiming it while the underlying read failed.
 *
 *  Two lines, with the summary UNDER the label rather than beside it. Side-by-side
 *  they compete for the same row: at any rail width that still fits the settings
 *  page, a badge next to the label truncated the longest names to
 *  "Denied Comman…" and "Defense-in-Dept…". Stacking is what lets the rail reuse
 *  each section's real heading instead of inventing shorter rail-only copy. */
/** Security tab. `basePath` opts the section sub-nav into path navigation
 *  (`${basePath}/security/<section>`); omitted, the historical ?sub= /
 *  ?section= query behavior is unchanged. Passed by the Settings host. */
export function SecurityPanel({ basePath }: { basePath?: string } = {}) {
  // Held HERE, not in the rules pane: picking another rail section unmounts that
  // pane, and a half-typed deny pattern living in its local state would be
  // silently discarded. The 137-row rule table still unmounts — only the draft
  // string is lifted, so the reason the rail mounts lazily is preserved.
  const [denyDraft, setDenyDraft] = useState('')
  // Lifted for the same reason as denyDraft: the rules section unmounts on rail
  // navigation, which would discard a half-typed note.
  const [denyNoteDraft, setDenyNoteDraft] = useState('')
  // Lifted too: a phone moves the banner when a section opens.
  const [botsRestored, setBotsRestored] = useState<BotsRestored | null>(null)

  // Rail summaries. Both reads are shared cache entries with the sections that
  // own them, so the rail adds no extra request.
  // Deliberately NOT an error surface: on a failed read the summaries below
  // return nothing (a blank rail line, never a fake value), and the failure
  // itself is reported through ErrorNotice by the card that owns each read —
  // YoloDurationCard for `cfgError`, TailnetOriginCard for `tailnetError`,
  // DeniedCommandsSection for the denied-commands list. A second notice in a
  // 192px rail would repeat the card's message without room to act on it.
  const status = useAppSelector(s => s.dashboard.status)
  const { data: dc } = useQuery<DeniedCommandsData>({ queryKey: ['denied-commands'], queryFn: api.deniedCommands })
  const { data: cfg, isError: cfgError } = useQuery<KirocrewCfgShape>({ queryKey: ['kirocrewConfig'], queryFn: api.kirocrewConfig })
  // Same key and staleTime the card uses, so the rail adds no second request.
  const { data: tailnet, isError: tailnetError } = useQuery<TailnetStatusData>({
    queryKey: ['tailnet-status'],
    queryFn: api.tailnetStatus,
    staleTime: 300_000,
  })

  // The ssh-agent row has no rail summary either: no rail-level read of an
  // owner-gated GET for every non-owner who opens Security.
  //
  // NO rail summary for the credential-redaction row, deliberately, and this is a
  // gate decision rather than a design preference. `SettingsSubNav` renders a
  // label and a summary as two adjacent catalog keys, which the render-time i18n
  // gate counts as one `fragment/multi-unit` finding per site
  // (SettingsSubNav.tsx:241 and :264). The YOLO and third-party-apps rows already
  // carry exactly that finding on this surface, and `[vs-base]` fails on ANY
  // per-surface increase against a goal of zero -- a summary on this row was
  // measured at +4 findings. The real remedy is the one the gate prints ("merge
  // the adjacent catalog keys into one key with {{vars}}"), and it belongs to
  // `SettingsSubNav` for every panel at once rather than to this row: doing it
  // here alone would also break SECTION_LABEL_KEY's rule that a rail label
  // REUSES its section's heading key. A rail-level read would also hit the
  // owner-gated GET for every allow-listed non-owner who merely opens Security,
  // writing an audited refusal per mount. The OFF state is one click away, where
  // the card shows it with a warning and the time it was turned off.

  const summaryFor = (key: SecuritySectionKey): string | undefined => {
    switch (key) {
      case 'approval': {
        // `== null`, NOT `=== undefined`: `dashboard.status` is typed
        // `StatusData | null` and initialises to `null`. An unread state is
        // reported as no summary, never as the reassuring one.
        if (status == null) return undefined
        // An older gateway sends no scope: its `yolo` is the whole-gateway grant.
        const scope = status.yolo_scope ?? (status.yolo ? 'gateway' : 'off')
        if (scope === 'gateway') return i18nT('pages.settings.securityPanel.rail_yolo_on_gateway')
        if (scope === 'chat') return i18nT('pages.settings.securityPanel.rail_yolo_on_chat')
        return i18nT('pages.settings.securityPanel.rail_yolo_off')
      }
      case 'rules':
        return dc ? String(dc.builtins.filter(r => r.enabled).length) : undefined
      case 'tailnet':
        // An unread state gets no summary, never the reassuring one. The label
        // is the server-owned `state`, so the rail cannot disagree with the
        // card it navigates to.
        if (tailnetError || tailnet === undefined) return undefined
        return i18nT(TAILNET_STATE_KEY[tailnet.state])
      case 'apps':
        // An UNREADABLE value is not "off" — mirror the card's own handling and
        // render no summary rather than asserting a state we could not read.
        if (cfgError || cfg === undefined) return undefined
        return cfg.agent?.apps_allow_third_party === true
          ? i18nT('pages.settings.securityPanel.state_allowed')
          : i18nT('pages.settings.securityPanel.state_blocked')
      case 'layers':
        return String(FEATURES.length)
      default:
        return undefined
    }
  }

  const items = SECURITY_SECTIONS.map(section => {
    const summary = summaryFor(section.key)
    return {
      key: section.key,
      label: i18nT(SECTION_LABEL_KEY[section.key]),
      icon: section.icon,
      group: i18nT(SECTION_GROUP_KEY[section.group]),
      summary: summary ? (
        <span className="block text-[11px] text-muted tabular-nums truncate mt-px">{summary}</span>
      ) : undefined,
    }
  })

  return (
    <SettingsSubNav
      items={items}
      railWidth={248}
      listLabel={i18nT('pages.settings.securityPanel.security_sections')}
      backLabel={i18nT('settings.tabs.security.label')}
      basePath={basePath}
      // Missing Bots, and settings files edited outside the dashboard: pinned above
      // every section, so a bell note's link lands on them whichever section is open.
      banner={<><BotsMissingCards restored={botsRestored} onRestored={setBotsRestored} /><ConfigPendingCards /></>}
    >
      {active => {
        const key = active as SecuritySectionKey | null
        return (
          <>
            {key === 'posture' && <PostureSection />}
            {key === 'approvalFlow' && (
              <>
                <ApprovalModesSection />
                <Suspense fallback={<div className="h-24" aria-hidden />}>
                  <ApprovalFlowSection />
                </Suspense>
              </>
            )}
            {key === 'approval' && (
              <SettingsSection title={i18nT('pages.settings.securityPanel.yolo_auto_approve')}>
                <YoloDurationCard />
              </SettingsSection>
            )}
            {key === 'soft_confirm' && <SoftConfirmSection />}
            {key === 'rules' && (
              <DeniedCommandsSection draft={denyDraft} onDraftChange={setDenyDraft} noteDraft={denyNoteDraft} onNoteDraftChange={setDenyNoteDraft} />
            )}
            {key === 'tailnet' && (
              <SettingsSection title={i18nT('pages.settings.securityPanel.tailnet_section')}>
                <TailnetOriginCard />
              </SettingsSection>
            )}
            {key === 'apps' && (
              <>
                <SettingsSection title={i18nT('pages.settings.securityPanel.third_party_apps_section')} description={i18nT('pages.settings.securityPanel.trustedApps.description')}>
                  <OwnerOnly action="security_policy.write" askAgent><ThirdPartyAppsCard /></OwnerOnly>
                </SettingsSection>
                <SettingsSection title={i18nT('pages.settings.securityPanel.appAccess.section')}>
                  <OwnerOnly action="config.security" askAgent><AppAccessCard /></OwnerOnly>
                </SettingsSection>
              </>
            )}
            {key === 'registries' && (
              <SettingsSection title={i18nT('pages.settings.securityPanel.trustedRegistries.section_title')} description={i18nT('pages.settings.securityPanel.trustedRegistries.description')}>
                <TrustedRegistriesCard />
              </SettingsSection>
            )}
            {key === 'redaction' && <RedactionSection />}
            {key === 'bodyFields' && <OwnerOnly action="security_policy.write"><BodyFieldsSection /></OwnerOnly>}
            {key === 'safety' && <SafetySwitchesSection />}
            {key === 'browser' && <BrowserSecuritySection />}
            {key === 'ssh_agent' && (
              <SettingsSection title={i18nT('pages.settings.securityPanel.ssh_agent_section')}>
                <Suspense fallback={<div className="h-24" aria-hidden />}>
                  <OwnerOnly action="owner_credentials.consent" askAgent><SshAgentConsentCard /></OwnerOnly>
                </Suspense>
              </SettingsSection>
            )}
            {key === 'layers' && <LayersSection />}
            {key === 'governance' && <GovernancePolicyViewer />}
            {key === 'docs' && <DocsSection />}
            {/* One guide link per section, except under the list of guides. */}
            {(key === 'approvalFlow' || key === 'safety') && <SettingsLearnMore doc="tool-approvals.md" />}
            {(key === 'rules' || key === 'soft_confirm') && <SettingsLearnMore doc="blocked-commands.md" />}
            {(key === 'posture' || key === 'layers') && <SettingsLearnMore doc="security-model.md#the-layers" />}
            {key !== null && !['approvalFlow', 'safety', 'rules', 'soft_confirm', 'posture', 'layers', 'docs'].includes(key) && (
              <SettingsLearnMore doc="dashboard.md#security" label={i18nT('pages.settings.securityPanel.security_guide')} />
            )}
          </>
        )
      }}
    </SettingsSubNav>
  )
}
