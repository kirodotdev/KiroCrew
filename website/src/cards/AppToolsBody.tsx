/**
 * The body of an app card (`app.install`, `app.update`, ...): every agent tool the
 * press approves, every other grant the install itself approves, and one plain line for
 * the grants an install never approves, which the app can ask for later on its own
 * page, where each is explained as it is asked. The gateway builds the rows from the
 * registry row the install acts on (`change_card_app_plans.tool_rows` / `grant_rows`);
 * the press approves exactly the tools drawn here. A grant is named in the words the
 * app's page uses (`permissionTitles`), with the App Store's plain lines saying what it
 * lets the app do (`permissionDescriptions`) and, as written, the names those lines
 * point at, and no manifest key. Text is the app publisher's: drawn as text, never as
 * markup.
 */
import { permissionEntries, permissionLines } from '../components/appstore/permissionDescriptions'
import { permissionTitle } from '../components/appstore/permissionTitles'
import { i18nT } from '../i18n/t'
import type { Card, CardChange } from '../api/cards'
import { CardRow, type KindBodyProps } from './kindBodies'

/** The `field` of one agent tool row (`change_card_app_plans.TOOL_FIELD`). */
export const APP_TOOL_FIELD = 'app_agent_tool'
/** The `field` of one grant the install approves (`change_card_app_plans.INSTALL_GRANT_FIELD`). */
export const APP_INSTALL_GRANT_FIELD = 'app_grant_install'
/** The `field` of one grant left for the app's page (`change_card_app_plans.GRANT_FIELD`). */
export const APP_GRANT_FIELD = 'app_grant'

/** The rows this body draws, which the shared change list leaves out. */
export const APP_BODY_FIELDS: ReadonlySet<string> = new Set([APP_TOOL_FIELD, APP_INSTALL_GRANT_FIELD, APP_GRANT_FIELD])

const text = (v: unknown) => (typeof v === 'string' ? v : '')

function Rows({ rows, testId }: { rows: CardChange[]; testId: string }) {
  return (
    <ul className="m-0 list-none p-0" data-testid={testId}>
      {rows.map(row => (
        <li key={row.label} className="mb-1 last:mb-0 [overflow-wrap:anywhere]">
          <code className="text-[12px] font-medium">{row.label}</code>
          {text(row.after) && <div className="text-[12px] leading-4 text-muted">{text(row.after)}</div>}
        </li>
      ))}
    </ul>
  )
}

/** A grant's title and its lines, each said once and none repeating the title. */
function grantWords(row: CardChange, appName: string, members: boolean): { title: string | null; lines: string[] | null } {
  const title = permissionTitle(row.label, row.after)
  const lines = permissionLines(row.label, row.after, appName, { members })
  const seen = new Set<string>()
  return { title, lines: lines && lines.filter(line => line !== title && !seen.has(line) && !!seen.add(line)) }
}

/**
 * One grant per row: the app page's name for it, plain lines saying what it lets the
 * app do (`permissionDescriptions`): one sentence, or a line per Crew API scope,
 * session verb, saved-data entry or desktop capability it lists, and under them, as
 * written, each path, event, tool, command, workflow or AWS operation it names and any
 * entry this build has no line for, so the card names everything the press approves.
 * Only a family this build cannot explain shows its manifest key. *members*: the card
 * also asks for Bots of the app's own, which the Crew API lines name.
 */
function GrantRows({ rows, appName, members, testId }: { rows: CardChange[]; appName: string; members: boolean; testId: string }) {
  return (
    <ul className="m-0 list-none p-0" data-testid={testId}>
      {rows.map(row => {
        const { title, lines } = grantWords(row, appName, members)
        const value = text(row.after)
        if (!title && !lines) {
          return (
            <li key={row.label} className="mb-1 last:mb-0 [overflow-wrap:anywhere]">
              <code className="text-[12px] font-medium">{row.label}</code>
              {value && <div className="text-[12px] leading-4 text-muted">{value}</div>}
            </li>
          )
        }
        const entries = permissionEntries(row.label, row.after)
        return (
          <li key={row.label} className="mb-1 last:mb-0 [overflow-wrap:anywhere]">
            {title && <div className="text-[12px] font-medium">{title}</div>}
            {lines?.map(line => (
              <div key={line} className={title ? 'text-[12px] leading-4 text-muted' : 'text-[12px] font-medium'} data-testid="app-card-grant-line">{line}</div>
            ))}
            {entries.length > 0 && (
              <div className="mt-0.5 flex flex-wrap gap-1">
                {entries.map(entry => (
                  <code key={entry} className="max-w-full break-all rounded border border-border bg-bg-elevated px-1.5 py-0.5 text-[11px] text-text" data-testid="app-card-grant-entry">{entry}</code>
                ))}
              </div>
            )}
          </li>
        )
      })}
    </ul>
  )
}

function rowsOf(card: Pick<Card, 'changes'>, field: string): CardChange[] {
  return card.changes.filter(c => c.field === field)
}

export function AppToolsBody({ card }: KindBodyProps) {
  const tools = rowsOf(card, APP_TOOL_FIELD)
  const installGrants = rowsOf(card, APP_INSTALL_GRANT_FIELD)
  const grants = rowsOf(card, APP_GRANT_FIELD)
  const appName = text(card.params.name)
  const members = [...installGrants, ...grants].some(row => row.label === 'members')
  if (!tools.length && !installGrants.length && !grants.length) return null
  return (
    <>
      {tools.length > 0 && (
        <CardRow label={i18nT('components.appstore.trustAppModal.agent_tools_heading')} testId="app-card-tools">
          <Rows rows={tools} testId="app-card-tool-list" />
        </CardRow>
      )}
      {installGrants.length > 0 && (
        <CardRow label={i18nT('components.changeCards.app_install_grants_heading')} testId="app-card-install-grants">
          <GrantRows rows={installGrants} appName={appName} members={members} testId="app-card-install-grant-list" />
        </CardRow>
      )}
      {grants.length > 0 && (
        // The press approves none of these, so they are not listed as if it did; the
        // app's page explains each one when the app asks for it.
        <div data-card-row="" data-testid="app-card-grants" className="py-2 text-[12px] leading-5 text-muted">
          {i18nT('components.changeCards.app_grants_later')}
        </div>
      )}
    </>
  )
}
