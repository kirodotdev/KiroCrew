/**
 * The portal's shell: the dashboard's own grid, nav rail and top bar, with the
 * Kiro Crew Server's destinations in the rail.
 *
 * Built from the shell's parts rather than `AppShell`, which is bound to a
 * gateway (sessions, apps, the instance switcher): the rail's brand toggle
 * (`RailBrandToggle`), its rows (`NavItem`), the phone menu glyph
 * (`MobileNavGlyph`), the rail widths (`railWidthFor`, `MOBILE_NAV_WIDTH`) and
 * the same card, grid and topbar classes, so the portal draws exactly what the
 * dashboard draws around a page.
 */
import { useEffect, useState, type ReactNode } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { useLocation } from 'react-router-dom'
import { Activity, House, KeyRound, LockKeyhole, Menu, ScrollText, Server, Settings, Users } from 'lucide-react'
import { NavItem, NavRowLayoutKey } from '../../shell/nav/navRow'
import { RailBrandToggle } from '../../shell/nav/railChrome'
import { MobileNavGlyph } from '../../shell/topbar/shellHeader'
import { MOBILE_NAV_WIDTH } from '../../shell/appShell'
import { railWidthFor } from '../../hooks/useRailWidth'
import { useIsMobile } from '../../hooks/useIsMobile'
import { useEscapeLayer } from '../../hooks/useEscapeLayer'
import { useBranding } from '../../hooks/useBranding'
import { FileMenuResultToastFrame } from '../../components/notifications/FileMenuResultToast'
import { i18nT } from '../../i18n/t'
import { IconButton } from '../../components/ui'
import { safeGetItem, safeSetItem } from '../../utils/safeStorage'
import { ROUTES } from '../routes'
import type { Member } from '../types'
import { AccountMenu } from './AccountMenu'

const COLLAPSED_KEY = 'pcs-rail-collapsed'

interface Destination { path: string; label: string; icon: ReactNode; navId: string }

function destinations(member: Member): { main: Destination[]; admin: Destination[] } {
  const main = [
    { path: ROUTES.home, label: i18nT('kiroCrewServer.nav.home'), icon: <House />, navId: 'home' },
    { path: ROUTES.keys, label: i18nT('kiroCrewServer.nav.keys'), icon: <KeyRound />, navId: 'keys' },
    { path: ROUTES.secrets, label: i18nT('components.serverSecrets.title'), icon: <LockKeyhole />, navId: 'secrets' },
  ]
  if (member.role !== 'admin') return { main, admin: [] }
  return {
    main,
    admin: [
      { path: ROUTES.members, label: i18nT('kiroCrewServer.nav.members'), icon: <Users />, navId: 'members' },
      { path: ROUTES.runners, label: i18nT('kiroCrewServer.nav.runners'), icon: <Server />, navId: 'runners' },
      { path: ROUTES.monitoring, label: i18nT('kiroCrewServer.nav.monitoring'), icon: <Activity />, navId: 'monitoring' },
      { path: ROUTES.audit, label: i18nT('kiroCrewServer.nav.audit'), icon: <ScrollText />, navId: 'audit' },
      { path: ROUTES.settings, label: i18nT('kiroCrewServer.nav.settings'), icon: <Settings />, navId: 'settings' },
    ],
  }
}

function isActive(pathname: string, path: string): boolean {
  if (path === '/') return pathname === '/'
  return pathname === path || pathname.startsWith(`${path}/`)
}

function RailBody({ member, collapsed, onToggle, onNavigate, showAccount = true }: {
  member: Member
  collapsed: boolean
  showAccount?: boolean
  onToggle: () => void
  onNavigate?: () => void
}) {
  const { pathname } = useLocation()
  const { avatar, botName } = useBranding()
  const { main, admin } = destinations(member)
  const row = (d: Destination) => (
    <NavItem key={d.path} path={d.path} label={d.label} icon={d.icon} navId={d.navId}
      active={isActive(pathname, d.path)} collapsed={collapsed} onClick={onNavigate} />
  )
  return (
    <NavRowLayoutKey.Provider value={`${collapsed}`}>
      <div className="flex-1 min-h-0 overflow-y-auto overflow-x-hidden overscroll-y-none scrollbar-none" style={{ scrollbarWidth: 'none' }}>
        <div className="shrink-0 flex flex-col gap-0.5 px-2 pt-2">
          <RailBrandToggle effectiveCollapsed={collapsed} toggleNav={onToggle} avatar={avatar} branding={undefined} botName={botName} />
          {!collapsed && <div aria-hidden="true" className="h-px bg-border shrink-0 mb-[7px]" />}
          {main.map(row)}
        </div>
        {admin.length > 0 && (
          <div className="shrink-0 flex flex-col gap-0.5 px-2">
            {collapsed
              ? <div aria-hidden="true" className="h-px bg-border mx-2 my-2" />
              : (
                <div className="nav-section flex items-center pl-3 pr-1 pt-3 pb-1">
                  <span className="text-[13px] font-medium text-muted whitespace-nowrap overflow-hidden">{i18nT('kiroCrewServer.nav.administration')}</span>
                </div>
              )}
            {admin.map(row)}
          </div>
        )}
      </div>
      {/* The account row stays pinned under the destinations, as the
          dashboard's Account & Settings row does. */}
      {showAccount && (
        <div className="shrink-0 border-t border-border px-2 py-2" data-testid="portal-rail-account">
          <AccountMenu member={member} collapsed={collapsed} />
        </div>
      )}
    </NavRowLayoutKey.Provider>
  )
}

/** Below this width the rail starts as icons, unless the person chose otherwise. */
export const RAIL_EXPANDED_MIN_WIDTH = 1024

/**
 * Whether the rail starts collapsed: the person's own choice when they made
 * one, else collapsed on a window narrower than {@link RAIL_EXPANDED_MIN_WIDTH}.
 * An expanded rail on a 768px tablet, beside the settings sub-nav, left a
 * page column as narrow as a phone's; the dashboard starts its rail collapsed.
 */
export function railStartsCollapsed(stored: string | null, width: number): boolean {
  if (stored === '1') return true
  if (stored === '0') return false
  return width < RAIL_EXPANDED_MIN_WIDTH
}

export function PortalShell({ member, children }: { member: Member; children: ReactNode }) {
  const isMobile = useIsMobile()
  const { avatar } = useBranding()
  const { pathname } = useLocation()
  const [collapsed, setCollapsed] = useState(() => railStartsCollapsed(safeGetItem(COLLAPSED_KEY), window.innerWidth))
  const [drawerOpen, setDrawerOpen] = useState(false)
  const toggleRail = () => setCollapsed(c => {
    safeSetItem(COLLAPSED_KEY, c ? '0' : '1')
    return !c
  })
  // A route change closes the phone drawer, whichever control caused it.
  useEffect(() => { setDrawerOpen(false) }, [pathname])
  // Escape closes the phone drawer, after any dialog open above it.
  useEscapeLayer(drawerOpen, () => { setDrawerOpen(false) })

  return (
    <div
      data-testid="portal-shell"
      className={`relative z-[1] h-dvh grid animate-rise overflow-hidden bg-bg p-safe ${isMobile ? 'grid-cols-[minmax(0,1fr)] grid-rows-[minmax(42px,auto)_minmax(0,1fr)]' : 'grid-rows-[minmax(0,1fr)]'}`}
      style={{
        gridTemplateAreas: isMobile ? '"topbar" "content"' : '"nav content"',
        ...(!isMobile && {
          gridTemplateColumns: `${railWidthFor({ isMobile, collapsed })}px minmax(0,1fr)`,
          transition: 'grid-template-columns 150ms cubic-bezier(0.2, 0, 0, 1)',
        }),
      }}
    >
      {/* Desktop has no top bar: the rail carries the brand and the account,
          as the dashboard's does, so an empty band never sits over the page. */}
      {isMobile && (
        <header
          className="topbar topbar-glass topbar-phone relative pl-2 pr-3"
          style={{ gridArea: 'topbar', zIndex: 40 }}
        >
          <div className="relative h-full flex items-center gap-1.5 min-w-0">
            <IconButton
              className="group flex items-center gap-1 p-2 rounded-md shrink-0 focus-visible:outline-offset-[-2px]"
              onClick={() => setDrawerOpen(true)}
              aria-label={i18nT('app.open_menu')}
              aria-expanded={drawerOpen}
              data-testid="portal-menu-button"
            >
              <Menu size={18} aria-hidden="true" className="text-muted" data-testid="portal-menu-icon" />
              <MobileNavGlyph avatar={avatar} />
            </IconButton>
          </div>
          <span aria-hidden="true" className="w-0" />
          <div className="flex items-center justify-end gap-1.5 min-w-0">
            <AccountMenu member={member} compact />
          </div>
        </header>
      )}

      {isMobile ? (
        <AnimatePresence>
          {drawerOpen && (
            <>
              <motion.div
                key="scrim"
                className="fixed inset-0 z-[46] bg-black/50 backdrop-blur-xs"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                onClick={() => setDrawerOpen(false)}
                aria-hidden="true"
              />
              <motion.nav
                key="drawer"
                style={{ width: MOBILE_NAV_WIDTH }}
                initial={{ x: -MOBILE_NAV_WIDTH - 16 }}
                animate={{ x: 0 }}
                exit={{ x: -MOBILE_NAV_WIDTH - 16 }}
                transition={{ type: 'spring', stiffness: 420, damping: 40 }}
                className="bg-bg-elevated border border-border rounded-xl flex flex-col mx-2 mt-2 mb-2 shadow-sm z-50 overflow-hidden fixed top-safe left-safe bottom-safe"
                role="navigation"
                aria-label={i18nT('app.main_navigation')}
                data-testid="portal-drawer"
              >
                <RailBody member={member} collapsed={false} showAccount={false} onToggle={() => setDrawerOpen(false)} onNavigate={() => setDrawerOpen(false)} />
              </motion.nav>
            </>
          )}
        </AnimatePresence>
      ) : (
        <nav
          className="bg-bg-elevated border border-border rounded-xl flex flex-col mx-2 mt-2 mb-2 shadow-sm z-50 overflow-hidden"
          style={{ gridArea: 'nav', width: 'auto' }}
          role="navigation"
          aria-label={i18nT('app.main_navigation')}
          data-testid="portal-rail"
        >
          <RailBody member={member} collapsed={collapsed} onToggle={toggleRail} />
        </nav>
      )}

      <main className={`relative flex min-h-0 min-w-0 flex-col overflow-hidden ${isMobile ? '' : 'pt-4'}`} style={{ gridArea: 'content' }}>
        {children}
      </main>
      <FileMenuResultToastFrame />
    </div>
  )
}
