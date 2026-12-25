/**
 * The app detail page's "Approved to run without asking you" card: the tools the owner
 * approved for this App's Crew API turns to run unattended (`permissions.crewApi`
 * entries `turns.unattended:<tool>`, `apps/crew_api_grant.py`), in the same plain words
 * the install's trust prompt used. Read from the App row's `crewApiGrant.approved`, so a
 * tool an update added that still waits for the owner is not here: the page's approval
 * notice offers it. Shown only for an installed App with at least one approved tool.
 *
 * The card states the approval and when it applies; it does not claim the tools are
 * running now. Whether a listed call runs unasked is decided on every call by the
 * gateway (`dashboard/crew_api_unattended.py`), from more than this page can see.
 */
import { crewApiScopeLine } from '../components/appstore/crewApiScopes'
import { Card, CardTitle } from '../components/ui'
import { i18nT } from '../i18n/t'

const UNATTENDED_PREFIX = 'turns.unattended:'

/** The approved unattended entries among *approved*, in their order, each once. */
export function approvedUnattended(approved: unknown): string[] {
  if (!Array.isArray(approved)) return []
  const out: string[] = []
  for (const entry of approved) {
    if (typeof entry === 'string' && entry.startsWith(UNATTENDED_PREFIX) && entry.length > UNATTENDED_PREFIX.length && !out.includes(entry)) out.push(entry)
  }
  return out
}

export default function AppDetailUnattendedTools({ approved }: { approved?: unknown }) {
  const entries = approvedUnattended(approved)
  if (entries.length === 0) return null
  return (
    <Card data-testid="app-unattended-tools">
      <CardTitle>{i18nT('pages.appDetailPage.unattended_title')}</CardTitle>
      <ul className="mt-2 flex flex-col gap-1 text-[13px]" data-testid="app-unattended-tools-list">
        {entries.map(entry => (
          <li key={entry} className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-text">
            <span className="min-w-0 [overflow-wrap:anywhere]">{crewApiScopeLine(entry)}</span>
            <code className="max-w-full break-all bg-bg-elevated border border-border px-1.5 py-0.5 rounded text-[11px] text-muted">{entry.slice(UNATTENDED_PREFIX.length)}</code>
          </li>
        ))}
      </ul>
      <p className="mt-3 text-[12px] text-muted">{i18nT('pages.appDetailPage.unattended_stop')}</p>
    </Card>
  )
}
