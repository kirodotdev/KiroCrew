/**
 * Settings -> Security -> How approvals work, top section: the full text of each
 * approval mode. The chat's approval-mode menu shows one short line per mode and
 * links here (`#approval-modes`), so this is where a mode is explained whole.
 */
import { useEffect, useRef } from 'react'
import { useLocation } from 'react-router-dom'
import { ShieldCheck, BookOpen, BadgeCheck, Handshake, Rocket } from 'lucide-react'
import { SettingsSection } from '../../components/settings'
import { APPROVAL_MODES_ANCHOR } from '../../components/approvalModeLinks'
import { i18nT } from '../../i18n/t'


function modes() {
  return [
    { key: 'normal', icon: <ShieldCheck size={16} />, label: i18nT('components.approvalModePicker.normal_label'), text: i18nT('pages.settings.securityPanel.approvalFlow.mode_normal') },
    { key: 'trust_reads', icon: <BookOpen size={16} />, label: i18nT('components.approvalModePicker.reads_label'), text: i18nT('pages.settings.securityPanel.approvalFlow.mode_reads') },
    {
      key: 'approve_for_me', icon: <BadgeCheck size={16} />, label: i18nT('components.approvalModePicker.approve_for_me_label'), text: i18nT('pages.settings.securityPanel.approvalFlow.mode_approve_for_me'),
      details: [
        i18nT('pages.settings.securityPanel.approvalFlow.mode_approve_for_me_checks'),
        i18nT('pages.settings.securityPanel.approvalFlow.mode_approve_for_me_fails'),
        i18nT('pages.settings.securityPanel.approvalFlow.mode_approve_for_me_blocks'),
        i18nT('pages.settings.securityPanel.approvalFlow.mode_approve_for_me_allows'),
        i18nT('pages.settings.securityPanel.approvalFlow.mode_approve_for_me_off'),
        i18nT('pages.settings.securityPanel.approvalFlow.mode_approve_for_me_logged'),
      ],
    },
    { key: 'trust', icon: <Handshake size={16} />, label: i18nT('components.approvalModePicker.trust_label'), text: i18nT('pages.settings.securityPanel.approvalFlow.mode_trust') },
    { key: 'yolo', icon: <Rocket size={16} />, label: i18nT('components.approvalModePicker.yolo_label'), text: i18nT('pages.settings.securityPanel.approvalFlow.mode_yolo'), danger: true },
  ]
}

export function ApprovalModesSection() {
  const ref = useRef<HTMLDivElement>(null)
  const { hash } = useLocation()
  // The menu's link lands here: bring the section into view once it mounts.
  useEffect(() => {
    if (hash === `#${APPROVAL_MODES_ANCHOR}`) ref.current?.scrollIntoView({ block: 'start' })
  }, [hash])
  return (
    <div id={APPROVAL_MODES_ANCHOR} ref={ref} className="scroll-mt-4">
      <SettingsSection title={i18nT('pages.settings.securityPanel.approvalFlow.title')}>
        {/* Room under the page's own title, so "Approval modes" reads as its first part. */}
        <h3 className="text-[14px] font-semibold text-text-strong m-0 mt-4 mb-2">{i18nT('pages.settings.securityPanel.approvalFlow.modes_title')}</h3>
        {/* mx-4: the card's edge lines up with the titles above it, which the section insets by px-4. */}
        <div data-settings-box className="mx-4 rounded-[var(--container-radius)] border border-border bg-card divide-y divide-border max-w-[720px] mb-6">
          {modes().map(m => (
            <div key={m.key} className="flex gap-3 px-4 py-3" data-testid={`approval-modes-${m.key}`}>
              <span className={`mt-0.5 shrink-0 ${m.danger ? 'text-danger' : 'text-text'}`} aria-hidden="true">{m.icon}</span>
              <div className="min-w-0">
                <h4 className={`text-[13px] font-semibold m-0 ${m.danger ? 'text-danger' : 'text-text-strong'}`}>{m.label}</h4>
                <p className="text-[13px] leading-relaxed text-muted m-0 mt-0.5">{m.text}</p>
                {m.details && (
                  <ul className="mt-1.5 list-disc space-y-0.5 pl-4 text-[12.5px] leading-relaxed text-muted">
                    {m.details.map(line => <li key={line}>{line}</li>)}
                  </ul>
                )}
              </div>
            </div>
          ))}
        </div>
      </SettingsSection>
    </div>
  )
}
