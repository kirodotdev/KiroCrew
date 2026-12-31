import { i18nT } from '../../i18n/t'
import { OWN_BOTS_PREFIX } from './stagedGrants'

/** What each Crew API scope an installed App's grant may hold lets the App do, in plain
 * words (`apps/crew_api_grant.py` `INSTALLED_SCOPES`). The owner reads these before
 * approving; the scope id stays beside each line. */
const SCOPE_LINES: Record<string, () => string> = {
  'responses:write': () => i18nT('components.appstore.trustAppModal.crew_api_scope_responses_write'),
  'conversations:read': () => i18nT('components.appstore.trustAppModal.crew_api_scope_conversations_read'),
  'instance:read': () => i18nT('components.appstore.trustAppModal.crew_api_scope_instance_read'),
  'bots:chat': () => i18nT('components.appstore.trustAppModal.crew_api_scope_bots_chat', { card: i18nT('pages.appDetailPage.bots_title') }),
  'bots:read': () => i18nT('components.appstore.trustAppModal.crew_api_scope_bots_read'),
  'artifacts:read': () => i18nT('components.appstore.trustAppModal.crew_api_scope_artifacts_read'),
  'artifacts:write': () => i18nT('components.appstore.trustAppModal.crew_api_scope_artifacts_write'),
  'github:run': () => i18nT('components.appstore.trustAppModal.crew_api_scope_github_run'),
  'bots:create': () => i18nT('components.appstore.trustAppModal.crew_api_scope_bots_create'),
}

/** Whether *scopes* reach the Bots the owner ticks on the App's page, so copy names them. */
export function reachesTickedBots(scopes: string[]): boolean {
  return scopes.includes('bots:chat') || scopes.includes('bots:read')
}

/** A `permissions.crewApi` entry that names one tool its Crew API turns run without
 * asking (`apps/crew_api_grant.py` `UNATTENDED_ENTRY_PREFIX`). */
export const UNATTENDED_PREFIX = 'turns.unattended:'

/** The tool an unattended entry names, whichever work it covers; '' for any other entry. */
export function unattendedTool(entry: string): string {
  const prefix = [UNATTENDED_PREFIX, OWN_BOTS_PREFIX].find(p => entry.startsWith(p))
  return prefix ? entry.slice(prefix.length) : ''
}

/** What an install approves of a manifest's `permissions.crewApi`: its entries, then for
 * an App with Bots of its own each unattended tool again for those Bots' work. */
export function crewApiInstallEntries(declared: string[], members: boolean): string[] {
  if (!members) return declared
  const tools = declared.filter(s => s.startsWith(UNATTENDED_PREFIX)).map(unattendedTool).filter(Boolean)
  return [...declared, ...tools.map(tool => OWN_BOTS_PREFIX + tool)]
}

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
export function unattendedAction(tool: string): string {
  const mcp = /^@([^/]+)\/(.+)$/.exec(tool)
  if (mcp) return i18nT('components.appstore.trustAppModal.crew_api_unattended_mcp', { tool: mcp[2], server: mcp[1] })
  return UNATTENDED_ACTIONS[tool]?.() ?? i18nT('components.appstore.trustAppModal.crew_api_unattended_other', { tool })
}

/** Whether *scopes* let any tool run without asking, so no line says every call asks. */
export function runsToolsUnasked(scopes: string[]): boolean {
  return scopes.some(s => !!unattendedTool(s))
}

/** The plain line for *scope*; a scope this build does not know is shown as written.
 * *unasked*: the App also has tools that run without asking (`runsToolsUnasked`).
 * *memoryWrites*: the owner gives its Bots read and write memory (`BotMemoryChoice`). */
export function crewApiScopeLine(scope: string, unasked = false, memoryWrites = false): string {
  if (scope === 'bots:chat' && (unasked || memoryWrites)) {
    const card = { card: i18nT('pages.appDetailPage.bots_title') }
    if (unasked && memoryWrites) return i18nT('components.appstore.trustAppModal.crew_api_scope_bots_chat_unasked_writes', card)
    if (unasked) return i18nT('components.appstore.trustAppModal.crew_api_scope_bots_chat_unasked', card)
    return i18nT('components.appstore.trustAppModal.crew_api_scope_bots_chat_writes', card)
  }
  const tool = unattendedTool(scope)
  if (tool) {
    const action = unattendedAction(tool)
    if (scope.startsWith(OWN_BOTS_PREFIX)) return i18nT('components.appstore.trustAppModal.crew_api_unattended_bots_line', { action })
    return i18nT('components.appstore.trustAppModal.crew_api_unattended_line', { action })
  }
  return SCOPE_LINES[scope]?.() ?? scope
}

/** One row per scope: what it lets the App do, then the scope id. *approved*: what the
 * owner approved before, when *scopes* are only the ones that wait. *toolIds*: show a
 * tool's id beside its line; a banner leaves it to the card. */
export function CrewApiScopeList({ scopes, approved = [], label, testId, toolIds = true, memoryWrites = false }: { scopes: string[]; approved?: string[]; label?: string; testId: string; toolIds?: boolean; memoryWrites?: boolean }) {
  if (scopes.length === 0) return null
  const unasked = runsToolsUnasked([...approved, ...scopes])
  return (
    <div>
      {label && <div className="text-[13px]">{label}</div>}
      <ul className="flex flex-col gap-1 mt-1" data-testid={testId}>
        {scopes.map(scope => (
          <li key={scope} className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-text">
            <span className="min-w-0 [overflow-wrap:anywhere]">{crewApiScopeLine(scope, unasked, memoryWrites)}</span>
            {(toolIds || !unattendedTool(scope)) && <code className="max-w-full break-all bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-muted">{unattendedTool(scope) || scope}</code>}
          </li>
        ))}
      </ul>
    </div>
  )
}
