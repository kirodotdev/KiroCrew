/**
 * Whether a guide link may open a setting (rule B3 of
 * `docs/request-for-change/rfc-guide-links.md`).
 *
 * The same rule as the gateway's `guidable_settings()` in
 * `src/kiro_crew/guide_catalog.py`, which is wider than the guide's own
 * `isSensitiveSetting`: it also leaves out the Connections tab and every id or
 * config key with a segment that marks a credential or who may reach the agent.
 * `npm run gen:settings` writes its answer on every entry of the agent registry
 * (`guidable` in `settings-registry.generated.json`), and
 * `test_guide_link_routes.py` pins that flag equal to the gateway's own answer
 * for every entry. The tab runs this same function on its own entries, so a tab
 * with an older gateway still cannot open a setting the gateway would refuse.
 *
 * A leaf module with no imports: the registry generator reads it too.
 */

/** Tabs whose every control is a credential or a ceiling (`_EXCLUDED_SETTING_TABS`). */
export const LINK_EXCLUDED_TABS: ReadonlySet<string> = new Set(['security', 'secrets', 'connections', 'computer-use'])

/** Single controls the gateway also leaves out (`_EXCLUDED_SETTING_IDS`). */
export const LINK_EXCLUDED_IDS: ReadonlySet<string> = new Set([
  'developer.chat-on-a-crew',
  'skills.require-approval-before-generated-skills-go-live',
  // Reads by default: every plain New chat auto-approves read-only tools.
  'chat.approval-mode-for-new-chats',
  // The mode new chats start on, Trust included, and moving every open chat.
  'chat.default-approval-mode',
  // Its card publishes the dashboard and makes a sign-in code.
  'instances.phone-access',
])

/** Id and config-key segments that mark a credential or a ceiling (`_EXCLUDED_SETTING_SEGMENTS`). */
export const LINK_EXCLUDED_SEGMENTS: ReadonlySet<string> = new Set([
  'token', 'secret', 'password', 'key', 'credential', 'credentials', 'client',
  'allowed', 'who', 'owner', 'autopilot', 'approve', 'yolo', 'trust',
])

const segments = (value: string): string[] => value.toLowerCase().split(/[-._%:]+/).filter(Boolean)

/** Whether a link may open the setting with this id, tab and config key. */
export function isLinkGuidableSetting(entry: { id: string; tab: string; configKey?: string }): boolean {
  if (LINK_EXCLUDED_TABS.has(entry.tab) || LINK_EXCLUDED_IDS.has(entry.id)) return false
  const words = [...segments(entry.id), ...segments(entry.configKey ?? '')]
  return !words.some(w => LINK_EXCLUDED_SEGMENTS.has(w))
}
