/**
 * The short settings sections: the read-only Server section, and the
 * JSON editor for a section this portal has no form for.
 */
import { useEffect, useState } from 'react'
import { SettingsCard, SettingsField } from '../../components/settings'
import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import { PortalSettingsSection, SectionFrame } from './fields'
import { useSectionEditor } from './useSectionEditor'

/** The values only `server.json` sets: shown, never edited here. */
export const BOOTSTRAP_KEYS = ['public_url', 'listen', 'tls', 'trusted_proxies', 'dev_login'] as const

export function ServerSection({ bootstrap }: { bootstrap: Record<string, unknown> }) {
  const shown = BOOTSTRAP_KEYS.filter(k => bootstrap[k] !== undefined && bootstrap[k] !== null && bootstrap[k] !== '')
  return (
    <div className="pb-8" data-testid="settings-section">
      <PortalSettingsSection title={i18nT('kiroCrewServer.settingsNav.server')} description={i18nT('kiroCrewServer.serverSettings.body')}>
        <SettingsCard>
          <dl className="grid grid-cols-1 gap-x-6 gap-y-3 sm:grid-cols-[minmax(140px,max-content)_minmax(0,1fr)]">
            {shown.map(k => (
              <div key={k} className="contents">
                <dt className="font-mono text-[12px] text-muted">{k}</dt>
                <dd className="break-all font-mono text-[13px] text-text-strong">{typeof bootstrap[k] === 'string' ? String(bootstrap[k]) : JSON.stringify(bootstrap[k])}</dd>
              </div>
            ))}
          </dl>
        </SettingsCard>
        <p className="mt-2 px-4 text-[12px] text-muted">{i18nT('kiroCrewServer.serverSettings.restart_hint')}</p>
      </PortalSettingsSection>
    </div>
  )
}

export function JsonSection({ id, title }: { id: string; title: string }) {
  const editor = useSectionEditor(id)
  const [text, setText] = useState('')
  const [invalid, setInvalid] = useState(false)
  const saved = editor.view?.settings
  useEffect(() => { if (saved) { setText(JSON.stringify(saved, null, 2)); setInvalid(false) } }, [saved, editor.generation])
  return (
    <SectionFrame editor={editor} title={title} description={i18nT('kiroCrewServer.jsonSettings.body')}>
      <SettingsCard>
        <SettingsField /* no-config-key: a Kiro Crew Server setting, not a gateway config path */ label={i18nT('kiroCrewServer.jsonSettings.label')} description={i18nT('kiroCrewServer.jsonSettings.hint')} controlId={`pcs-json-${id}`}>
          <textarea
            id={`pcs-json-${id}`}
            spellCheck={false}
            aria-label={i18nT('kiroCrewServer.jsonSettings.label')}
            rows={16}
            value={text}
            onChange={e => {
              setText(e.target.value)
              try {
                const parsed: unknown = JSON.parse(e.target.value)
                const ok = !!parsed && typeof parsed === 'object' && !Array.isArray(parsed)
                setInvalid(!ok)
                if (ok) editor.update(d => { for (const k of Object.keys(d)) delete d[k]; Object.assign(d, parsed) })
              } catch {
                setInvalid(true)
              }
            }}
            className="w-full rounded-md border border-border bg-bg-elevated px-3 py-2 font-mono text-[13px] text-text focus-ring"
          />
        </SettingsField>
        {/* No hand-off: the editor holds the unsaved document. */}
        {invalid && <ErrorNotice impact="partial" message={i18nT('kiroCrewServer.jsonSettings.invalid')} noHandoffReason="unsaved JSON draft" />}
      </SettingsCard>
    </SectionFrame>
  )
}
