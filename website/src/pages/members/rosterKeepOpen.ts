/**
 * Settings > Display > Sidebar > "Keep the roster open on the Bots page": kept in
 * this browser's localStorage, off by default. `KeepBotsRosterOpenSetting`
 * writes it. `useMembersPageLayout` reads it when the Bots page mounts, and
 * writes it for the switcher's "Always keep it open". The
 * key has its own module so the Settings page can name it without importing
 * the Bots page's layout code.
 */
export const ROSTER_KEEP_OPEN_KEY = 'mc-members-roster-keep-open'
