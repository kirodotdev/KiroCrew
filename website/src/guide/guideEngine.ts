/**
 * What GuideProvider calls on a guide, in one module it loads with the first
 * guide (`guideEngineLoader.ts`) rather than with the dashboard: resolving
 * actions against the settings registry and the generated guide plans, the
 * name search, and guide links. Those modules, the registry and the plans stay
 * off the first load.
 */
export { currentGuideViewport, guideClaimPlacements, replanPlacementFor, resolveGuideActions, subscribeGuideViewport } from './guideActions'
export { abortProbes, findReport } from './findByName'
export { linkWalkableHere, resolveGuideLink } from './guideLinks'
