/**
 * Which Bots an approval for an App's own Bots covers, under the approval notice and in
 * the page's tools card: only Bots the App makes (`crewApiGrant.ownBots`, sent to the owner
 * alone), and last, that one it makes later is covered too, since the gateway reads the
 * roster on every call. The App chose the names, so they show as plain text, and each in
 * full, wrapped: the owner has to tell apart the Bots they approve. A roster that could not
 * be read is an error, never "no Bots", and turns off every button that approves; where one
 * shows, its `OwnBotsUnreadableHint` says so alone.
 */
import { useState } from 'react'
import ErrorNotice from '../components/ErrorNotice'
import { Btn } from '../components/ui'
import { CrewApiScopeList, reachesTickedBots, unattendedAction, unattendedTool } from '../components/appstore/crewApiScopes'
import { OWN_BOTS_PREFIX } from '../components/appstore/stagedGrants'
import { i18nT } from '../i18n/t'
import { askAppConfirm } from '../lib/appConfirm'

/** The names shown before the rest fold behind a button. */
const SHOWN = 5

/** The lines before and after the names, in reading order. */
function sentences(names: string[] | null, label: string): { before: string[]; after: string[] } {
  const only = i18nT('pages.appDetailPage.own_bots_only', { name: label })
  if (names?.length === 0) return { before: [only, i18nT('pages.appDetailPage.own_bots_made_none')], after: [] }
  if (names === null) return { before: [only, i18nT('pages.appDetailPage.own_bots_made_unreadable')], after: [] }
  return { before: [only], after: [i18nT('pages.appDetailPage.own_bots_later', { name: label })] }
}

/** Why a button that approves for the App's own Bots is off, and what to do. Not "reload":
 * a gateway that read a broken config file once treats it as unread until it restarts. */
export function OwnBotsUnreadableHint({ id }: { id: string }) {
  return <div id={id}><ErrorNotice message={i18nT('pages.appDetailPage.own_bots_approve_unreadable')} variant="inline" askAgent /></div>
}

/** What the owner approved could not be read (`crewApiGrant.unknown`): nothing
 * is listed as waiting then, and no button approves. */
export function ApprovalsUnreadable({ id, label }: { id?: string; label: string }) {
  return <div id={id}><ErrorNotice message={i18nT('pages.appDetailPage.approvals_unreadable', { name: label })} variant="inline" askAgent /></div>
}

/** How the owner makes the App's own Bots ask again: there is no switch for that part alone.
 * *offInLibrary*: the page has no Disable button for this App (a self-managed one), so the
 * line names the one in Library's menu. */
export function ownBotsAskAgainHow(offInLibrary?: boolean): string {
  // Each sentence reads the label of the button it names: some locales word the two differently.
  return offInLibrary
    ? i18nT('pages.appDetailPage.own_bots_ask_again_how_library', { button: i18nT('components.appstore.installedAppCard.disable') })
    : i18nT('pages.appDetailPage.own_bots_ask_again_how', { button: i18nT('pages.appDetailPage.disable') })
}

/** Asks before *entries* are approved for the App's own Bots: that they stop asking and for
 * which tools, and how to make them ask again. The page names the Bots beside the button that asks. */
export function confirmOwnBots(entries: string[], offInLibrary?: boolean): Promise<boolean> {
  return askAppConfirm({
    // Short, since a phone cuts a dialog's title to one line.
    title: i18nT('pages.appDetailPage.own_bots_allow'),
    body: [
      [i18nT('pages.appDetailPage.own_bots_ask_risk'), ...entries.map(entry => `• ${unattendedAction(unattendedTool(entry))}`)].join('\n'),
      ownBotsAskAgainHow(offInLibrary),
    ].join('\n\n'),
    confirmLabel: i18nT('pages.appDetailPage.own_bots_allow'),
    danger: false,
    primary: true,
  })
}

export default function AppDetailOwnBotNames({ names, label }: {
  /** Null when the roster could not be read; absent for anyone but the owner. */
  names?: string[] | null
  /** The App's name as the page shows it. */
  label: string
}) {
  const [open, setOpen] = useState(false)
  if (names === undefined) return null
  const all = names ?? []
  const { before: [only, ...rest], after } = sentences(names, label)
  const folded = Math.max(0, all.length - SHOWN)
  return (
    <div className="text-[13px] text-text" data-testid="own-bot-names">
      <div>{only}</div>
      {rest.map(line => names === null
        ? <ErrorNotice key={line} message={line} variant="inline" askAgent className="mt-1" />
        : <div key={line}>{line}</div>)}
      {all.length > 0 && (
        <ul className="mt-1 flex flex-wrap items-center gap-1">
          {(open ? all : all.slice(0, SHOWN)).map((name, i) => (
            <li key={i} className="max-w-full [overflow-wrap:anywhere] rounded border border-border bg-bg-elevated px-1.5 py-0.5 text-[12px]">
              <bdi>{name}</bdi>
            </li>
          ))}
          {folded > 0 && (
            <li>
              <Btn type="button" aria-expanded={open} onClick={() => setOpen(v => !v)} className="border-transparent px-1 py-0.5 text-[12px] text-accent">
                {open ? i18nT('app.show_less') : i18nT('app.n_more', { count: folded })}
              </Btn>
            </li>
          )}
        </ul>
      )}
      {after.map(line => <div key={line} className="mt-1">{line}</div>)}
    </div>
  )
}

/** The Crew API entries that wait for the owner, then the App's Bots when some are for them. */
export function CrewApiWaiting({ waiting, grant, onlyOwnBots, approvable, label, memoryWrites = false }: {
  waiting: string[]
  grant?: { approved?: string[]; ownBots?: string[] | null }
  /** Nothing else waits: the notice's own heading says what this is. */
  onlyOwnBots: boolean
  /** The notice has a button that approves, which says itself why it is off. */
  approvable: boolean
  label: string
  /** The grant takes read and write Bot memory (`AppDetailBotMemory`). */
  memoryWrites?: boolean
}) {
  const approved = grant?.approved
  const names = waiting.some(e => e.startsWith(OWN_BOTS_PREFIX)) && !(approvable && grant?.ownBots === null)
  const heading = reachesTickedBots([...(approved || []), ...waiting]) ? 'pages.appDetailPage.grants_reconsent_crew_api' : 'pages.appDetailPage.grants_reconsent_crew_api_own'
  return (
    <>
      <CrewApiScopeList label={onlyOwnBots ? undefined : i18nT(heading)} scopes={waiting} approved={approved} testId="staged-crew-api" toolIds={false} memoryWrites={memoryWrites} />
      {names && <AppDetailOwnBotNames names={grant?.ownBots} label={label} />}
    </>
  )
}
