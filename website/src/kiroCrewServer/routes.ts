/**
 * The portal's addresses. The server serves the portal page for each prefix
 * here (`kiro_crew.kirocrew_server.portal.SPA_PATHS` mirrors this list), so a
 * reload or a shared link lands on the same screen.
 */
export const ROUTES = {
  home: '/',
  keys: '/keys',
  secrets: '/secrets',
  members: '/admin/members',
  runners: '/admin/runners',
  monitoring: '/admin/monitoring',
  audit: '/admin/audit',
  settings: '/admin/settings',
  signIn: '/sign-in',
  setup: '/setup',
  setPassword: '/set-password',
} as const

/** Where a signed-in person lands: their desktops, chats on runners and sign-ins. */
export const HOME = ROUTES.home

/** One runner's page. */
export function runnerPath(id: string): string {
  return `${ROUTES.runners}/${encodeURIComponent(id)}`
}

/** The Runners page's pools section. */
export const POOLS_SECTION = 'pools'
export const POOLS_PATH = `${ROUTES.runners}#${POOLS_SECTION}`

/** The Runners page's shared compute section: the groups people pick from. */
export const COMPUTE_SECTION = 'shared-compute'

export function settingsPath(section?: string): string {
  return section ? `${ROUTES.settings}/${encodeURIComponent(section)}` : ROUTES.settings
}
