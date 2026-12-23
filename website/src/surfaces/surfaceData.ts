/**
 * Navigation identity of every built-in surface, as pure data.
 *
 * `builtins.tsx` registers each surface by spreading the matching entry here and
 * adding what only a running dashboard has (icon element, badge and activity
 * selectors). The find_ui index generator (`scripts/gen-ui-index.mjs`) reads the
 * same entries without importing React or the store, so the rail, Search
 * Everywhere and the agent's location index cannot name a surface three ways.
 *
 * Only route, label key, group and the advertising flags live here. A field the
 * registry documents (`appOnly`, `hiddenFromNav`, `previewFlag`, `pinnable`,
 * `configSwitch`, `configSwitchDefault`, `formerApp`) means exactly what
 * `registry.ts` says it means.
 */
import { PREVIEW_AUTOMATIONS, PREVIEW_WEBHOOKS } from '../utils/previewFlags'

/** Sidebar group bucket; `registry.ts` re-exports it as `SurfaceGroup`. */
export type SurfaceGroup = 'Main' | 'Apps' | 'Platform' | 'Bottom'

/**
 * Marks a registry literal as a machine value rather than rendered copy.
 *
 * Keep this wrapper narrow: `label` fallbacks in the built-in registry are
 * unreachable when `labelKey` is present (enforced by navLabels.test.tsx), and
 * `group` is a routing bucket. Other surface strings such as `badgeLabel` and
 * `activityLabel` are rendered and must not use this helper.
 */
export function surfaceMachineValue<T extends string>(value: T): T {
  return value
}

/** The data half of a `Surface` (see `registry.ts` for each field's contract). */
export interface SurfaceNavData {
  navId: string
  route: string
  label: string
  labelKey: string
  group: SurfaceGroup
  slotMode?: string
  appOnly?: boolean
  hiddenFromNav?: boolean
  previewFlag?: string
  pinnable?: boolean
  configSwitch?: string
  configSwitchDefault?: boolean
  formerApp?: string
}

/** One built-in surface per key, keyed by `navId`. Order = rail order. */
export const BUILTIN_SURFACE_NAV = {
  chat: {
    navId: 'chat', route: '/chat', label: surfaceMachineValue('Sessions'), labelKey: 'nav.sessions',
    group: surfaceMachineValue('Main'), slotMode: '',
  },
  members: {
    navId: 'members', route: '/members', label: surfaceMachineValue('Bots'), labelKey: 'nav.crew_members',
    group: surfaceMachineValue('Main'), slotMode: 'member', configSwitch: 'dashboard.bots_enabled',
  },
  notifications: {
    navId: 'notifications', route: '/notifications', label: surfaceMachineValue('Notifications'),
    labelKey: 'nav.notifications', group: surfaceMachineValue('Main'), hiddenFromNav: true,
  },
  projects: {
    navId: 'projects', route: '/projects', label: surfaceMachineValue('Task Runner'), labelKey: 'nav.task_runner',
    group: surfaceMachineValue('Apps'), configSwitch: 'taskrunner.enabled', configSwitchDefault: false,
    formerApp: 'projects',
  },
  channels: {
    navId: 'channels', route: '/channels', label: surfaceMachineValue('Channels'), labelKey: 'nav.channels',
    group: surfaceMachineValue('Apps'), configSwitch: 'dashboard.channels_enabled', configSwitchDefault: false,
    formerApp: 'channels',
  },
  schedule: {
    navId: 'schedule', route: '/schedule', label: surfaceMachineValue('Schedule'), labelKey: 'nav.schedule',
    group: surfaceMachineValue('Main'), configSwitch: 'dashboard.schedule_enabled',
  },
  webhooks: {
    navId: 'webhooks', route: '/webhooks', label: surfaceMachineValue('Webhooks'), labelKey: 'nav.webhooks',
    group: surfaceMachineValue('Main'), previewFlag: PREVIEW_WEBHOOKS, hiddenFromNav: true,
  },
  apps: {
    navId: 'apps', route: '/apps', label: surfaceMachineValue('Explore'), labelKey: 'nav.discover',
    group: surfaceMachineValue('Apps'), hiddenFromNav: true,
  },
  artifacts: {
    navId: 'artifacts', route: '/artifacts', label: surfaceMachineValue('Artifacts'), labelKey: 'nav.artifacts',
    group: surfaceMachineValue('Main'),
  },
  capabilities: {
    navId: 'capabilities', route: '/capabilities', label: surfaceMachineValue('Customize'),
    labelKey: 'nav.agent_capabilities', group: surfaceMachineValue('Bottom'),
  },
  settings: {
    navId: 'settings', route: '/settings', label: surfaceMachineValue('Settings'), labelKey: 'nav.settings',
    group: surfaceMachineValue('Bottom'),
  },
} as const satisfies Record<string, SurfaceNavData>

/**
 * Customize-panel tabs a user may promote onto the rail (`pinnable` surfaces).
 *
 * `labelKey` reuses the tab strip's own catalog keys
 * (`pages.capabilitiesPage.*_label`), so the promoted row and the tab it
 * promotes cannot drift apart per locale. `previewFlag` is set on a tab the
 * page shows only while that Feature Preview is on, so the pinnable row and the
 * palette entry follow the same gate.
 */
export const CAPABILITY_SUB_ITEM_NAV: readonly { tab: string; labelKey: string; label: string; previewFlag?: string }[] = [
  { tab: 'crews', labelKey: 'pages.capabilitiesPage.crews_label', label: surfaceMachineValue('Crews') },
  { tab: 'skills', labelKey: 'pages.capabilitiesPage.skills_label', label: surfaceMachineValue('Skills') },
  { tab: 'mcp-servers', labelKey: 'nav.mcp_servers', label: surfaceMachineValue('MCP Servers') },
  { tab: 'knowledge', labelKey: 'pages.capabilitiesPage.knowledge_label', label: surfaceMachineValue('Knowledge') },
  { tab: 'prompts', labelKey: 'pages.capabilitiesPage.prompts_label', label: surfaceMachineValue('Prompts') },
  { tab: 'steering', labelKey: 'pages.capabilitiesPage.steering_label', label: surfaceMachineValue('Steering files') },
  { tab: 'hooks', labelKey: 'pages.capabilitiesPage.hooks_label', label: surfaceMachineValue('Hooks') },
  { tab: 'workflows', labelKey: 'pages.capabilitiesPage.workflows_label', label: surfaceMachineValue('Workflows') },
  { tab: 'automations', labelKey: 'pages.capabilitiesPage.automations_label', label: surfaceMachineValue('Automations'), previewFlag: PREVIEW_AUTOMATIONS },
]

/** The pinnable surface for one Customize tab, as `builtins.tsx` registers it. */
export function capabilitySubItemNav(s: { tab: string; labelKey: string; label: string; previewFlag?: string }): SurfaceNavData {
  return {
    navId: `capabilities-${s.tab}`,
    route: `/capabilities?tab=${s.tab}`,
    label: s.label,
    labelKey: s.labelKey,
    group: surfaceMachineValue('Main'),
    pinnable: true,
    ...(s.previewFlag ? { previewFlag: s.previewFlag } : {}),
  }
}

/**
 * The built-in apps a core surface replaced (`formerApp`), each to the route of
 * the surface that replaced it. A built-in record such an app left behind, kept
 * because the boot cleanup could not retire it yet, is not a second rail row or
 * palette result, and its old `/apps/<name>` URL opens the surface. An app a user
 * installed under the same name is its own app.
 */
export const SURFACE_FORMER_APPS: ReadonlyMap<string, string> = new Map(
  Object.values(BUILTIN_SURFACE_NAV as Record<string, SurfaceNavData>).flatMap(s => (s.formerApp ? [[s.formerApp, s.route] as const] : [])),
)

/**
 * Whether a surface's `configSwitch` lets it be offered, given the
 * `['kirocrewConfig']` read. A surface with no switch is offered. A switch that
 * holds no boolean (a config not read yet) reads as its `configSwitchDefault`:
 * on unless that is `false`, so a default-on surface is offered as before and a
 * default-off one stays off until the gateway says it is on.
 */
export function surfaceSwitchedOn(s: { configSwitch?: string; configSwitchDefault?: boolean }, config: unknown): boolean {
  if (!s.configSwitch) return true
  let value: unknown = config
  for (const part of s.configSwitch.split('.')) {
    value = value !== null && typeof value === 'object' ? (value as Record<string, unknown>)[part] : undefined
  }
  return typeof value === 'boolean' ? value : s.configSwitchDefault !== false
}
