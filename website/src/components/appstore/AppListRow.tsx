/**
 * AppListRow — dense marketplace row in Discover's "All apps" list.
 *
 * The row shows a 16:9 hero capsule
 * (developer-supplied ``heroImage``, theme-aware, gradient + icon fallback),
 * then name with verified mark, publisher / category / source provenance, and
 * a one-line description. The right side carries state — Install (routes to
 * the detail page and starts the install there), Update, Enable (for hidden
 * built-ins), or an Installed check. The row opens the detail page, honoring
 * Cmd/Ctrl-click for a new tab.
 */
import { useId } from 'react'
import { ArrowUp, BadgeCheck, Check, Monitor, Power, Star } from 'lucide-react'
import { Btn } from '../ui'
import Clickable from '../Clickable'
import AppIconTile from './AppIconTile'
import { categoryFor, categoryLabel } from './categories'
import { isVerified, type RegistryApp } from './types'
import AppSource, { type SourceName } from './AppSource'
import { appDisplayName, appDescription } from './appManifest'
import { needsDesktopApp } from '../../lib/electron'
import { fmtCompact } from '../../i18n/format'
import { offlineProps } from '../../utils/offline'

import { i18nT } from '../../i18n/t'
import { guidePick } from '../../uiLocations/targetRegistry'
export default function AppListRow({ app, sources, busy, connected, connecting = false, onOpen, onGet, onUpdate, onEnable }: {
  app: RegistryApp
  sources?: SourceName[]
  busy?: boolean
  /** The gateway connection flag: offline, Enable is refused. */
  connected: boolean
  /** With `connected` false: the page's first socket is still opening (`useGatewayConnecting()`). */
  connecting?: boolean
  onOpen: (e?: React.MouseEvent | React.KeyboardEvent) => void
  onGet: () => void
  onUpdate: () => void
  onEnable: () => void
}) {
  const isBuiltin = app.origin === 'builtin' && !!app.installed
  const desktopHintId = useId()

  return (
    <Clickable
      aria-label={i18nT('components.appstore.appListRow.view_details_for', { name: appDisplayName(app) })}
      // The app's name: a control drawn on every row (Install) is told apart
      // by it in a guide's list of matches.
      {...guidePick(appDisplayName(app))}
      className="flex items-center gap-3.5 px-3.5 py-3 border border-border rounded-xl bg-card mb-2 cursor-pointer hover:border-border-strong transition-colors focus-ring"
      onClick={onOpen}
    >
      {/* The app's icon, not its hero art: a list is scanned, and hero art
          belongs to the editorial surfaces that can give it a wide panel. */}
      <AppIconTile name={app.name} icon={app.icon} iconUrl={app.iconUrl} iconUrlDark={app.iconUrlDark} />
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-1.5 text-[14px] font-semibold text-text-strong">
          <span className="truncate">{appDisplayName(app)}</span>
          {isVerified(app) && (
            <BadgeCheck size={14} className="text-accent shrink-0" aria-label={i18nT('components.appstore.appListRow.verified_publisher')}>
              <title>{i18nT('components.appstore.appListRow.verified_publisher_first_party')}</title>
            </BadgeCheck>
          )}
        </div>
        <div className="flex items-center gap-1.5 text-[12px] text-muted min-w-0" title={`${app.author} · ${categoryLabel(categoryFor(app.tags))}${typeof app.stargazersCount === 'number' ? ` · ${i18nT('components.appstore.appListRow.github_stars')}: ${fmtCompact(app.stargazersCount)}` : ''}`}>
          <span className="truncate min-w-0">{app.author} · {categoryLabel(categoryFor(app.tags))}</span>
          {/* Publisher-baked GitHub star count — only git-type third-party rows
              carry the field (built-ins never do), so presence is the gate.
              Kept OUTSIDE the truncating span with shrink-0: on a narrow card
              the publisher/category text ellipsizes but the count stays visible (the
              row title above carries the full metadata line for hover). The
              visible title disambiguates ★+number from a user RATING — an
              aria-label alone tells only screen readers this is GitHub stars. */}
          {typeof app.stargazersCount === 'number' && (
            <span className="inline-flex items-center gap-0.5 shrink-0" title={i18nT('components.appstore.appListRow.github_stars')}>
              <Star size={12} className="shrink-0" role="img" aria-label={i18nT('components.appstore.appListRow.github_stars')} />
              {fmtCompact(app.stargazersCount)}
            </span>
          )}
        </div>
        <div className="text-[12.5px] text-muted truncate" title={appDescription(app)}>{appDescription(app)}</div>
        <AppSource app={app} sources={sources} />
      </div>
      {/* Actions: stop propagation so nested controls keep their own
          click/keyboard activation instead of triggering the row. */}
      <div
        className="flex flex-col items-end gap-1.5 shrink-0"
        onClick={e => e.stopPropagation()}
        onKeyDown={e => e.stopPropagation()}
        role="presentation"
      >
        {isBuiltin ? (
          app.enabled ? (
            <span className="inline-flex items-center gap-1 text-[12px]" style={{ color: 'var(--ok)' }}>
              <Power size={12} /> {i18nT('components.appstore.installedAppCard.enabled')}
            </span>
          ) : (
            /* A desktop-only builtin is still ENABLE-able from a browser: enabling
               is a server-side state change (backend, agents and crons run in the
               gateway); only its UI needs the desktop shell. Offer the action and
               say what it needs — a static tag would strand a remote user with no
               way to turn it on. The Monitor badge's hint lives in a hover title,
               so carry the same hint as the button's accessible description for
               keyboard / screen-reader users (same reason AppDetailPage shows it in
               text). The name stays the visible label, so a voice-control user can
               say the word printed on the button. */
            <span className="inline-flex items-center gap-2">
              <Btn
                disabled={busy || !connected}
                onClick={onEnable}
                aria-describedby={needsDesktopApp(app) ? desktopHintId : undefined}
                {...offlineProps(connected, i18nT('utils.offline.manage_apps'), i18nT('components.appstore.appListRow.enable'), connecting)}
              ><Power size={14} /> {i18nT('components.appstore.appListRow.enable')}</Btn>
              {needsDesktopApp(app) && (
                <span className="inline-flex items-center gap-1 text-[12px] text-muted" title={i18nT('components.appstore.appListRow.desktop_app_hint')}>
                  <Monitor size={12} /> {i18nT('components.appstore.appListRow.desktop_app')}
                  <span id={desktopHintId} className="sr-only">{i18nT('components.appstore.appListRow.desktop_app_hint')}</span>
                </span>
              )}
            </span>
          )
        ) : app.installed && app.updateAvailable && app.installedFrom !== 'market' ? (
          <Btn disabled={busy} className="border-[var(--info)] text-[var(--info)] hover:text-[var(--info)] hover:border-[var(--info)]" onClick={onUpdate}>
            <ArrowUp size={14} /> {i18nT('components.appstore.appListRow.update')}
          </Btn>
        ) : app.installed && app.installedFrom === 'market' ? (
          /* Installed from a Kiro Space store under this name: this git row
             neither updates nor reinstalls it. */
          <span className="inline-flex items-center gap-1 text-[12px] text-muted" data-testid="installed-from-market"><Check size={12} /> {i18nT('components.appstore.marketStore.installed_from_market')}</span>
        ) : app.installed ? (
          <span className="inline-flex items-center gap-1 text-[12px] text-muted"><Check size={12} /> {i18nT('components.appstore.appListRow.installed')}</span>
        ) : (
          <Btn primary className="rounded-full px-3.5 text-[12px] font-semibold" disabled={busy} onClick={onGet}>{i18nT('components.appstore.appListRow.install')}</Btn>
        )}
      </div>
    </Clickable>
  )
}
