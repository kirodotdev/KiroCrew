/**
 * The app detail page's "Tools without asking" card: the tools the owner
 * approved for this App's Crew API turns to run unattended (`permissions.crewApi`
 * entries `turns.unattended:<tool>`), and those approved for work it gives its own Bots
 * (`turns.unattended.bots:<tool>`, `apps/crew_api_grant.py`), under a heading each, since
 * one tool can be approved for both. Read from the App row's `crewApiGrant`, so a tool an
 * update added that still waits for the owner is not here: the page's approval notice
 * offers it. Shown only for an installed App with at least one such tool.
 *
 * The Bots' part has no button of its own: the owner makes its Bots ask again by turning
 * the App off, or by pausing or revoking its Crew API grant, and the card says how. While
 * the approval cannot be read (`unknown`), the card says so, offers nothing to approve and
 * lists no tool for the Bots, whose calls all ask meanwhile.
 *
 * The card states the approval and when it applies; it does not claim the tools are
 * running now. Whether a listed call runs unasked is decided on every call by the
 * gateway (`dashboard/crew_api_unattended.py`), from more than this page can see. While
 * the App is off, none does, and the card says so.
 */
import { UNATTENDED_PREFIX, unattendedAction, unattendedTool } from '../components/appstore/crewApiScopes'
import { OWN_BOTS_PREFIX } from '../components/appstore/stagedGrants'
import AppDetailOwnBotNames, { ApprovalsUnreadable, ownBotsAskAgainHow } from './AppDetailOwnBotNames'
import { Card, CardTitle } from '../components/ui'
import { i18nT } from '../i18n/t'

/** The approved unattended entries among *approved*, in their order, each once. */
export function approvedUnattended(approved: unknown): string[] {
  if (!Array.isArray(approved)) return []
  const out: string[] = []
  for (const entry of approved) {
    if (typeof entry === 'string' && unattendedTool(entry) && !out.includes(entry)) out.push(entry)
  }
  return out
}

function ToolRows({ entries }: { entries: string[] }) {
  return (
    <ul className="mt-1 flex flex-col gap-1">
      {entries.map(unattendedTool).map(tool => (
        <li key={tool} className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-text">
          <span className="min-w-0 [overflow-wrap:anywhere]">{unattendedAction(tool)}</span>
          <code className="max-w-full break-all bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-muted">{tool}</code>
        </li>
      ))}
    </ul>
  )
}

export default function AppDetailUnattendedTools({ label, enabled, approved, unknown, declared, ownBots, offInLibrary, unreadableSaidAbove }: {
  /** The App's name as the page shows it. */
  label: string
  enabled: boolean
  approved?: unknown
  /** The approval could not be read. */
  unknown?: boolean
  /** The manifest's permissions: whether the App can have a Bots' part at all. */
  declared?: { crewApi?: unknown; members?: unknown }
  /** The Bots the App made (`AppDetailOwnBotNames`). */
  ownBots?: string[] | null
  /** This page has no Disable button for the App. */
  offInLibrary?: boolean
  /** The approval notice already says the approval could not be read, beside its button. */
  unreadableSaidAbove?: boolean
}) {
  const entries = approvedUnattended(approved)
  const chats = entries.filter(e => e.startsWith(UNATTENDED_PREFIX))
  const bots = entries.filter(e => e.startsWith(OWN_BOTS_PREFIX))
  // Nothing says whether there is a Bots' part, nor that there is none.
  const mayHoldBots = !!unknown && bots.length === 0 && declared?.members === true && approvedUnattended(declared.crewApi).length > 0
  if (entries.length === 0 && (!unknown || (unreadableSaidAbove && !mayHoldBots))) return null

  const chatsHeading = i18nT('pages.appDetailPage.unattended_chats')
  const botsHeading = i18nT('pages.appDetailPage.unattended_bots')
  return (
    <Card data-testid="app-unattended-tools">
      <CardTitle>{i18nT('pages.appDetailPage.unattended_title')}</CardTitle>
      {!enabled && entries.length > 0 && <p className="mt-2 text-[13px] text-text">{i18nT('pages.appDetailPage.unattended_app_off')}</p>}
      <div className="mt-2 flex flex-col gap-3 text-[13px]" data-testid="app-unattended-tools-list">
        {unknown && !unreadableSaidAbove && <ApprovalsUnreadable label={label} />}
        {chats.length > 0 && (
          <section aria-label={chatsHeading}>
            <h4 className="font-medium text-text">{chatsHeading}</h4>
            <ToolRows entries={chats} />
          </section>
        )}
        {bots.length > 0 && (
          <section aria-label={botsHeading}>
            <h4 className="font-medium text-text">{botsHeading}</h4>
            <ToolRows entries={bots} />
            <div className="mt-2"><AppDetailOwnBotNames names={ownBots} label={label} /></div>
            {enabled && <p className="mt-2 text-text" data-testid="own-bots-ask-again">{ownBotsAskAgainHow(offInLibrary)}</p>}
          </section>
        )}
        {mayHoldBots && <p className="text-text">{i18nT('pages.appDetailPage.own_bots_ask_unreadable')}</p>}
      </div>
      {enabled && entries.length > 0 && <p className="mt-3 text-[12px] text-muted">{i18nT('pages.appDetailPage.unattended_stop')}</p>}
    </Card>
  )
}
