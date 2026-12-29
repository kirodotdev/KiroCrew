/**
 * UpdatesList — the Discover Updates sub-tab's content (PR2 App Store split).
 *
 * One row per updatable app: the shared icon tile, the display name, the
 * version diff, and an in-place Update button; the header carries Update All
 * with the sequential batch's progress. The rows are `useAppsData.updatables`
 * — the list the sub-tab count is sized from, and whose enabled rows the
 * sidebar badge counts — so a row leaves this list by the data refresh that
 * confirms its update
 * (`useAppUpdates` announces each success, the registry refetch clears the
 * app's `updateAvailable`), never by local bookkeeping that could disagree
 * with the badge.
 *
 * Presentational on purpose: update BEHAVIOR (recorded-source routing, the
 * per-app pending state, the Update All loop) is `useAppUpdates`' contract,
 * instantiated by the page that owns the notice surfaces. This component only
 * renders the state it is handed, so it cannot fork that behavior from the
 * Library's.
 *
 * No last-updated timestamps and no release notes here — the backend has no
 * `updatedAt` and the catalog carries no release-notes field, so the version
 * diff is everything an honest row can say (deferred, see the PR2 spec).
 *
 * `PermissionsWaitingList` below is the same tab's second list.
 */
import { useId } from 'react'
import { ArrowUp } from 'lucide-react'
import { Btn } from '../../components/ui'
import AppIconTile from '../../components/appstore/AppIconTile'
import { appDisplayName } from '../../components/appstore/appManifest'
import { installedIcon } from '../../components/appstore/useHeroArt'
import type { InstalledApp } from '../../components/appstore/types'
import { i18nT } from '../../i18n/t'
import { offlineProps } from '../../utils/offline'
import type { LibraryApp } from './useAppsData'

/** A button running the update it started is held with `aria-disabled`, never
 *  native `disabled`, which would blur the pressed button to <body> while it
 *  stays on screen. These are the `aria-disabled:` twins of `Btn`'s dimming. */
const HELD = 'aria-disabled:cursor-not-allowed aria-disabled:opacity-30'

/** A row's icon: the shared installed-app icon chain verbatim, so an app wears
 *  the same mark on this tab as on its Library card: a page icon glyph, else the
 *  app's own installed art through the resolver that refuses external hosts,
 *  else the name-hashed gradient inside AppIconTile. */
function RowIcon({ app }: { app: InstalledApp }) {
  const m = app.manifest
  // `iconPath` FIRST, matching every other surface: the order is only
  // observable for a manifest declaring both, and there it decides which
  // file the app wears. See LaunchpadTile for the full rationale.
  return (
    <AppIconTile
      name={app.name}
      icon={m?.ui?.pages?.[0]?.icon || ''}
      iconUrl={installedIcon(m?.iconPath, m?.iconUrl, app.name)}
      iconUrlDark={installedIcon(m?.iconPathDark, m?.iconUrlDark, app.name)}
    />
  )
}

export default function UpdatesList({
  rows, updatingAll, updatePending, connected, connecting = false, onUpdate, onUpdateAll,
}: {
  /** The updatable Library rows (`useAppsData.updatables`) — non-empty; the page owns the empty state. */
  rows: LibraryApp[]
  /** Sequential Update All progress from `useAppUpdates`, or null when idle. */
  updatingAll: { done: number; total: number } | null
  /** Name of the app whose single in-place update is in flight, or null. */
  updatePending: string | null
  /** The gateway connection flag: offline, every update control is held and refuses. */
  connected: boolean
  /** With `connected` false: the page's first socket is still opening (`useGatewayConnecting()`). */
  connecting?: boolean
  /** Per-row update dispatch (`useAppUpdates.runUpdate`). */
  onUpdate: (name: string) => void
  /** The shared sequential batch (`useAppUpdates.updateAll`). */
  onUpdateAll: () => void
}) {
  const offlineVerb = i18nT('utils.offline.manage_apps')
  return (
    <div>
      {/* Header: the same count sentence the Library hint row shows (same
          plural key), so the two surfaces describe one worklist in one voice.
          The progress label replaces the button text while the batch runs —
          the disabled button IS the progress surface. */}
      <div className="flex items-center justify-between gap-3 mb-3">
        <h3 className="text-[17px] font-semibold text-text-strong">
          {i18nT('pages.appsPage.updates_hint', { count: rows.length })}
        </h3>
        <Btn
          className={`!bg-[var(--info)] !text-info-fg hover:!opacity-80 ${HELD}`}
          onClick={() => { if (connected && !updatingAll && !updatePending) onUpdateAll() }}
          {...offlineProps(connected, offlineVerb, i18nT('pages.appsPage.update_all'), connecting)}
          aria-disabled={!!updatingAll || !connected || undefined}
          // A row's own update owns the single pending slot: a batch started
          // now would post that app a second time. Nobody pressed this button
          // for that run, so plain `disabled` drops no focus.
          disabled={!updatingAll && !!updatePending}
        >
          {updatingAll
            ? i18nT('pages.appsPage.updating_progress', { done: updatingAll.done, total: updatingAll.total })
            : i18nT('pages.appsPage.update_all')}
        </Btn>
      </div>
      <div className="space-y-2">
        {rows.map(app => {
          // Disabled while ANY update runs — the batch, this row's own call,
          // or another row's: `updatePending` is a single slot, so letting a
          // sibling stay clickable would invite a dispatch the hook refuses
          // silently. Mirrors how the Library freezes its cards' actions.
          const busy = !!updatingAll || !!updatePending
          return (
            <div
              key={app.name}
              className="border border-border rounded-lg p-3 flex items-center gap-3"
            >
              <RowIcon app={app} />
              <div className="flex-1 min-w-0">
                <div className="font-medium text-text truncate">{appDisplayName(app)}</div>
                <div className="text-[12px] text-muted">
                  {i18nT('pages.discoverPage.version_diff', {
                    from: app.version,
                    to: app._newVersion || '',
                  })}
                </div>
              </div>
              <Btn
                className={`!bg-[var(--info)] !text-info-fg hover:!opacity-80 shrink-0 ${HELD}`}
                onClick={() => { if (connected && !busy) onUpdate(app.name) }}
                title={i18nT('components.appstore.installedAppCard.update_to', { version: app._newVersion || app.version })}
                {...offlineProps(connected, offlineVerb, i18nT('components.appstore.installedAppCard.update'), connecting)}
                // The pressed row is held rather than disabled, so it keeps
                // focus while it runs and after a failed update leaves it here.
                aria-disabled={updatePending === app.name || !connected || undefined}
                disabled={busy && updatePending !== app.name}
              >
                {/* In-flight form at the point of action: a slow registry
                    re-clone otherwise leaves a silently disabled button. */}
                {updatePending === app.name
                  ? <>{i18nT('pages.discoverPage.updating')}</>
                  : <><ArrowUp size={14} /> {i18nT('components.appstore.installedAppCard.update')}</>}
              </Btn>
            </div>
          )
        })}
      </div>
    </div>
  )
}

/**
 * The Updates tab's "Permissions waiting for approval" list: one row per app the
 * page hands it (each enabled app whose detail page asks the owner to approve
 * permissions, by the Library mark's own test). A row's button only opens that
 * app's detail page, which shows each waiting entry and is the one place that
 * approves or leaves the request as it is; this list approves nothing and is not
 * a count.
 */
export function PermissionsWaitingList({ rows, onOpen }: {
  /** The waiting apps — non-empty; the page renders nothing when none waits. */
  rows: InstalledApp[]
  /** Opens the app's detail page (`useAppActions.openDetail`). */
  onOpen: (name: string, e?: React.MouseEvent) => void
}) {
  const headingId = useId()
  return (
    <section className="mt-6" aria-labelledby={headingId}>
      <h3 id={headingId} className="text-[17px] font-semibold text-text-strong mb-3">
        {i18nT('app.app_permissions_waiting')}
      </h3>
      <div className="space-y-2">
        {rows.map(app => <PermissionsWaitingRow key={app.name} app={app} onOpen={onOpen} />)}
      </div>
    </section>
  )
}

function PermissionsWaitingRow({ app, onOpen }: { app: InstalledApp; onOpen: (name: string, e?: React.MouseEvent) => void }) {
  const nameId = useId()
  const buttonId = useId()
  return (
    <div className="border border-border rounded-lg p-3 flex items-center gap-3">
      <RowIcon app={app} />
      <div id={nameId} className="flex-1 min-w-0 font-medium text-text truncate">{appDisplayName(app)}</div>
      {/* The bell note's own words for the same hand-off. Every row's button
          reads the same, so its accessible name adds the row's app name. */}
      <Btn id={buttonId} className="shrink-0" aria-labelledby={`${buttonId} ${nameId}`} onClick={e => onOpen(app.name, e)}>
        {i18nT('components.notifications.systemNote.app_permissions_waiting_link')}
      </Btn>
    </div>
  )
}
