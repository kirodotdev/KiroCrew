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
  'chats:write': () => i18nT('components.appstore.trustAppModal.crew_api_scope_chats_write'),
  'github:run': () => i18nT('components.appstore.trustAppModal.crew_api_scope_github_run'),
}

/** A `permissions.crewApi` entry that names one tool its Crew API turns run without
 * asking (`apps/crew_api_grant.py` `UNATTENDED_ENTRY_PREFIX`). */
const UNATTENDED_PREFIX = 'turns.unattended:'

/** What each built-in an App may list does, in plain words; the tool id stays beside the
 * line. These are the built-ins `apps/crew_api_grant.py` `UNATTENDED_BUILTINS` accepts. */
const UNATTENDED_ACTIONS: Record<string, () => string> = {
  fs_read: () => i18nT('components.appstore.trustAppModal.crew_api_unattended_fs_read'),
  fs_write: () => i18nT('components.appstore.trustAppModal.crew_api_unattended_fs_write'),
  execute_bash: () => i18nT('components.appstore.trustAppModal.crew_api_unattended_execute_bash'),
  grep: () => i18nT('components.appstore.trustAppModal.crew_api_unattended_grep'),
  glob: () => i18nT('components.appstore.trustAppModal.crew_api_unattended_glob'),
  web_fetch: () => i18nT('components.appstore.trustAppModal.crew_api_unattended_web_fetch'),
  web_search: () => i18nT('components.appstore.trustAppModal.crew_api_unattended_web_search'),
  use_aws: () => i18nT('components.appstore.trustAppModal.crew_api_unattended_use_aws'),
  code: () => i18nT('components.appstore.trustAppModal.crew_api_unattended_code'),
  use_subagent: () => i18nT('components.appstore.trustAppModal.crew_api_unattended_use_subagent'),
  knowledge: () => i18nT('components.appstore.trustAppModal.crew_api_unattended_knowledge'),
}

/** What one unattended tool lets the App do. An MCP tool is named with its add-on; a
 * built-in added after these words were written is named by its id. */
function unattendedAction(tool: string): string {
  const mcp = /^@([^/]+)\/(.+)$/.exec(tool)
  if (mcp) return i18nT('components.appstore.trustAppModal.crew_api_unattended_mcp', { tool: mcp[2], server: mcp[1] })
  return UNATTENDED_ACTIONS[tool]?.() ?? i18nT('components.appstore.trustAppModal.crew_api_unattended_other', { tool })
}

/** The plain line for *scope*; a scope this build does not know is shown as written. */
export function crewApiScopeLine(scope: string): string {
  if (scope.startsWith(UNATTENDED_PREFIX) && scope.length > UNATTENDED_PREFIX.length) {
    const action = unattendedAction(scope.slice(UNATTENDED_PREFIX.length))
    return i18nT('components.appstore.trustAppModal.crew_api_unattended_line', { action })
  }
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
