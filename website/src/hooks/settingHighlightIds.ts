/**
 * Deep-link ids and anchors other modules link to Settings with, in a module
 * of their own: a link names a row without loading the highlight hook or the
 * settings registry it reads (`useSettingHighlight.ts` re-exports them).
 */

/**
 * Deep-link target for the "Default Model" row in Settings → Chat.
 *
 * Registry ids are derived from the setting's LABEL, so renaming that row
 * silently breaks any hard-coded link. Callers (the in-session model picker)
 * import this constant instead of inlining the string, and
 * `ModelEffortDropdown.defaultLink.test.tsx` asserts it still resolves in
 * SETTINGS_REGISTRY — so a rename fails a test instead of shipping a dead link.
 */
export const SETTINGS_DEFAULT_MODEL_ID = 'chat.default-model'

/**
 * Deep-link target for the Turn Time Limit row in Settings → Chat → Advanced,
 * the field a `turn_timeout` error row links to. Keyed on the config path the
 * row writes, not its label, so rewording the label cannot break the link.
 */
export const SETTINGS_TURN_TIME_LIMIT_KEY = 'agent.chat_turn_timeout_secs'
export const SETTINGS_TURN_TIME_LIMIT_HIGHLIGHT = `key:${SETTINGS_TURN_TIME_LIMIT_KEY}`

/**
 * `data-setting-key` anchor of the Kiro sign-in card on Settings → Kiro
 * account, the target of the chat error row's "Sign in to Kiro" link
 * (`KIRO_SIGN_IN_PATH` in `pages/developer/kiroSignInLink.ts`). A pseudo key,
 * not a config path: nothing reads it as a setting. Declared HERE, beside the
 * other deep-link ids, because the hook has to know it: the card mounts LATE
 * (its tab loads it as a lazy chunk), so
 * the probe waits for this anchor the way it waits for a declared UI identity
 * instead of stripping it as unknown on the first tick. Every other `key:`
 * value with no registry entry and no element is still stripped at once, so
 * a typo cannot leave a dangling `?highlight=` in the URL.
 */
export const KIRO_SIGN_IN_HIGHLIGHT_ANCHOR = 'kiro-sign-in'
/** `data-setting-key` of the Default crewmate row on Developer → Config
 *  (`KiroCrewCfgTab`), the one control that changes which crewmate a new
 *  session starts as. The Crewmates roster's `default` badge links here. */
export const DEFAULT_CREWMATE_HIGHLIGHT_ANCHOR = 'default-crewmate'
/** `data-setting-key` of the Sandbox select on Developer → Config
 *  (`KiroCrewCfgTab`), keyed on the config path it writes. Settings → Session
 *  Environments links here when the strict tier withholds git logins. */
export const AGENT_SANDBOX_HIGHLIGHT_ANCHOR = 'agent.sandbox'
/** `data-setting-key` of the screenshots switch in the desktop agent's setup on
 *  Settings → Computer Use (`DesktopAgentCard`). Settings search leaves that card
 *  out, so it has no registry id. The chat's live card links here. */
export const DESKTOP_AGENT_SCREENSHOTS_HIGHLIGHT_ANCHOR = 'desktop-agent-screenshots'
