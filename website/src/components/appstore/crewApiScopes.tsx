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
  return scopes.includes('bots:chat') || scopes.includes('bots:read') || scopes.includes('chats:write')
}

/** The scopes the install dialog shows unticked: an install gives one only when the
 * owner ticks it (`apps/crew_api_grant.py` `TICKED_ONLY_SCOPES`). */
export const TICKED_ONLY_SCOPES: readonly string[] = ['chats:write']

/** A scope an App can use only beside another it declares: `chats:write` opens a chat
 * with a Bot `bots:chat` lets it run (`apps/crew_api_grant.py` `NEEDS_SCOPE`). */
const NEEDS_SCOPE: Record<string, string> = { 'chats:write': 'bots:chat' }

/** The `grantsConsent` key naming the `TICKED_ONLY_SCOPES` the install card showed a box
 * for, ticked or not (`apps/crew_api_grant.py` `CARD_BOXES_KEY`). */
export const CARD_BOXES_KEY = 'crewApiBoxes'

/** The install's `crewApi` entries less each ticked-only scope the owner left unticked. */
export function withTickedScopes(entries: string[], ticked: readonly string[]): string[] {
  return entries.filter(entry => !TICKED_ONLY_SCOPES.includes(entry) || ticked.includes(entry))
}

/** The `crewApiGiven` a consent dialog for an installed App carries: its grant's
 * `approved`, or undefined when the approval could not be read (`unknown`) or there is
 * no grant row, so the dialog lists no scope as not given on a read it lacks. */
export function crewApiGivenOf(grant: { approved: string[]; unknown?: boolean } | undefined): string[] | undefined {
  return grant && !grant.unknown ? grant.approved : undefined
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
export function crewApiInstallEntries(all: string[], members: boolean): string[] {
  // A scope usable only beside another the App does not declare asks for nothing
  // (`apps/crew_api_grant.py` `NEEDS_SCOPE`).
  const declared = all.filter(s => !Object.hasOwn(NEEDS_SCOPE, s) || all.includes(NEEDS_SCOPE[s]))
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
  // Own keys only: a tool named `constructor` or `__proto__` is not a built-in.
  return Object.hasOwn(UNATTENDED_ACTIONS, tool)
    ? UNATTENDED_ACTIONS[tool]()
    : i18nT('components.appstore.trustAppModal.crew_api_unattended_other', { tool })
}

/** Whether *scopes* let any tool run without asking, so no line says every call asks. */
export function runsToolsUnasked(scopes: string[]): boolean {
  return scopes.some(s => !!unattendedTool(s))
}

/** Whether *scopes* let the App make Bots, which its chats may then use too
 * (`dashboard/local_authorization.py` `_installed_bots`). */
export function makesOwnBots(scopes: string[]): boolean {
  return scopes.includes('bots:create')
}

/** The plain line for *scope*; a scope this build does not know is shown as written.
 * *unasked*: the App also has tools that run without asking (`runsToolsUnasked`).
 * *ownBots*: the App may also make Bots (`makesOwnBots`). */
export function crewApiScopeLine(scope: string, unasked = false, ownBots = false): string {
  if (unasked && scope === 'bots:chat') return i18nT('components.appstore.trustAppModal.crew_api_scope_bots_chat_unasked', { card: i18nT('pages.appDetailPage.bots_title') })
  if (scope === 'chats:write') {
    const card = { card: i18nT('pages.appDetailPage.bots_title') }
    if (ownBots) return unasked
      ? i18nT('components.appstore.trustAppModal.crew_api_scope_chats_write_unasked_own_bots', card)
      : i18nT('components.appstore.trustAppModal.crew_api_scope_chats_write_own_bots', card)
    return unasked
      ? i18nT('components.appstore.trustAppModal.crew_api_scope_chats_write_unasked', card)
      : i18nT('components.appstore.trustAppModal.crew_api_scope_chats_write', card)
  }
  const tool = unattendedTool(scope)
  if (tool) {
    const action = unattendedAction(tool)
    if (scope.startsWith(OWN_BOTS_PREFIX)) return i18nT('components.appstore.trustAppModal.crew_api_unattended_bots_line', { action })
    return i18nT('components.appstore.trustAppModal.crew_api_unattended_line', { action })
  }
  return Object.hasOwn(SCOPE_LINES, scope) ? SCOPE_LINES[scope]() : scope
}

/** A small word beside a scope id: whether the owner chooses it. */
function ScopeMark({ text, tone }: { text: string; tone?: 'optional' | 'off' }) {
  const look = tone === 'optional' ? 'border-accent/40 text-accent' : tone === 'off' ? 'border-warn/40 text-warn' : 'border-border text-muted'
  return <span className={`rounded border px-1.5 py-0.5 text-[11px] leading-none ${look}`}>{text}</span>
}

/** One row per scope: what it lets the App do, with the scope id under it. *approved*:
 * what the owner approved before, when *scopes* are only the ones that wait. *toolIds*:
 * show a tool's id under its line; a banner leaves it to the card. *ticks*: the install
 * dialog's boxes for the `TICKED_ONLY_SCOPES`, unticked until the owner ticks one; every
 * other row there is marked required. *notGiven*: scopes marked not given. *locked*: the boxes cannot change, while the dialog's
 * confirm is on its way. */
export function CrewApiScopeList({ scopes, approved = [], label, testId, toolIds = true, ticks, notGiven = [], locked = false }: { scopes: string[]; approved?: string[]; label?: string; testId: string; toolIds?: boolean; ticks?: { ticked: readonly string[]; onTick: (scope: string, on: boolean) => void }; notGiven?: readonly string[]; locked?: boolean }) {
  if (scopes.length === 0) return null
  const unasked = runsToolsUnasked([...approved, ...scopes])
  const ownBots = makesOwnBots([...approved, ...scopes])
  const mark = (scope: string) => {
    if (notGiven.includes(scope)) return <ScopeMark tone="off" text={i18nT('components.appstore.trustAppModal.crew_api_not_given')} />
    if (!ticks) return null
    return TICKED_ONLY_SCOPES.includes(scope)
      ? <ScopeMark tone="optional" text={i18nT('components.appstore.trustAppModal.crew_api_optional')} />
      : <ScopeMark text={i18nT('components.appstore.trustAppModal.crew_api_required')} />
  }
  const body = (scope: string) => {
    const id = (toolIds || !unattendedTool(scope)) && <code className="max-w-full break-all bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-muted">{unattendedTool(scope) || scope}</code>
    const badge = mark(scope)
    return (
      <span className="flex flex-col items-start gap-1 min-w-0">
        <span className={`min-w-0 [overflow-wrap:anywhere] ${notGiven.includes(scope) ? 'text-muted' : ''}`}>{crewApiScopeLine(scope, unasked, ownBots)}</span>
        {(id || badge) && <span className="flex flex-wrap items-center gap-1.5">{id}{badge}</span>}
      </span>
    )
  }
  return (
    <div>
      {label && <div className="text-[13px]">{label}</div>}
      <ul className={`flex flex-col mt-1 ${ticks || notGiven.length ? 'gap-3' : 'gap-2'}`} data-testid={testId}>
        {scopes.map(scope => ticks && TICKED_ONLY_SCOPES.includes(scope) ? (
          <li key={scope} className="text-text">
            <label className="flex items-start gap-2 cursor-pointer" data-testid={`${testId}-tick-${scope}`}>
              <input type="checkbox" className="rounded mt-[3px] shrink-0" aria-label={crewApiScopeLine(scope, unasked, ownBots)} checked={ticks.ticked.includes(scope)} disabled={locked} onChange={e => ticks.onTick(scope, e.target.checked)} />
              {body(scope)}
            </label>
          </li>
        ) : ticks ? (
          <li key={scope} className="flex items-start gap-2 text-text" data-testid={`${testId}-required-${scope}`}>
            <input type="checkbox" className="rounded mt-[3px] shrink-0" aria-label={crewApiScopeLine(scope, unasked, ownBots)} checked disabled readOnly />
            {body(scope)}
          </li>
        ) : (
          <li key={scope} className="text-text">{body(scope)}</li>
        ))}
      </ul>
    </div>
  )
}
