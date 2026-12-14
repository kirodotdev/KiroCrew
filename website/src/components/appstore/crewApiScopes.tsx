import { i18nT } from '../../i18n/t'

/** What each Crew API scope an installed App's grant may hold lets the App do, in plain
 * words (`apps/crew_api_grant.py` `INSTALLED_SCOPES`). The owner reads these before
 * approving; the scope id stays beside each line. */
const SCOPE_LINES: Record<string, () => string> = {
  'responses:write': () => i18nT('components.appstore.trustAppModal.crew_api_scope_responses_write'),
  'conversations:read': () => i18nT('components.appstore.trustAppModal.crew_api_scope_conversations_read'),
  'instance:read': () => i18nT('components.appstore.trustAppModal.crew_api_scope_instance_read'),
  'bots:chat': () => i18nT('components.appstore.trustAppModal.crew_api_scope_bots_chat'),
  'bots:read': () => i18nT('components.appstore.trustAppModal.crew_api_scope_bots_read'),
  'artifacts:read': () => i18nT('components.appstore.trustAppModal.crew_api_scope_artifacts_read'),
  'artifacts:write': () => i18nT('components.appstore.trustAppModal.crew_api_scope_artifacts_write'),
  'github:run': () => i18nT('components.appstore.trustAppModal.crew_api_scope_github_run'),
}

/** The plain line for *scope*; a scope this build does not know is shown as written. */
export function crewApiScopeLine(scope: string): string {
  return SCOPE_LINES[scope]?.() ?? scope
}

/** One row per scope: what it lets the App do, then the scope id. */
export function CrewApiScopeList({ scopes, label, testId }: { scopes: string[]; label?: string; testId: string }) {
  if (scopes.length === 0) return null
  return (
    <div>
      {label && <div className="text-[13px]">{label}</div>}
      <ul className="flex flex-col gap-1 mt-1" data-testid={testId}>
        {scopes.map(scope => (
          <li key={scope} className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-text">
            <span>{crewApiScopeLine(scope)}</span>
            <code className="max-w-full break-all bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-muted">{scope}</code>
          </li>
        ))}
      </ul>
    </div>
  )
}
