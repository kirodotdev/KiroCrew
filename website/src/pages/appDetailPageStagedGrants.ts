/**
 * The detail page's staged-grant reads. They live in
 * `components/appstore/stagedGrants.ts`, outside the page family, because the
 * Library tile and the sidebar marks read the same banner condition.
 */
export { PODS_GRANT_ENTRIES, hasPermissionsWaiting, stagedBotScopes, stagedGrantsOf } from '../components/appstore/stagedGrants'
