/**
 * The detail page's staged-grant reads. They live in
 * `components/appstore/stagedGrants.ts`, outside the page family, because the
 * Library tile and the sidebar marks read that condition: the banner as it is,
 * the marks with an unread approval added.
 */
export { PODS_GRANT_ENTRIES, hasApprovalBanner, stagedBotScopes, stagedGrantsOf } from '../components/appstore/stagedGrants'
