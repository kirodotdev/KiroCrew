/**
 * The desktop agent's state as the dashboard holds it: one React Query entry,
 * filled by `GET /api/computer-use/desktop-agent` and replaced by the `data`
 * of every `desktop_agent_state` frame the owner's socket receives
 * (`hooks/websocket/desktopAgentState.ts`). A value of the wrong shape is
 * dropped, so the panel keeps the last state it could read.
 */
import type { DesktopAgentRun, DesktopAgentState } from './client/browserAndComputerUse'

export const DESKTOP_AGENT_STATE_QUERY_KEY = ['desktop-agent-state'] as const
/** The setup row's choice of a duplex voice provider (`GET .../voice-provider`). */
export const DUPLEX_VOICE_CHOICE_QUERY_KEY = ['duplex-voice-choice'] as const
/** The desktop app's own answer (`desktopAgentAPI.getConfig`), which has it read the switch. */
export const DESKTOP_AGENT_CONFIG_QUERY_KEY = ['desktop-agent-config'] as const

const RUN_STATES: ReadonlySet<string> = new Set(['idle', 'running', 'paused', 'stopped'])
const RUN_REASONS: ReadonlySet<string> = new Set(['', 'person', 'computer_use_off', 'done', 'activity_unreadable'])

const text = (value: unknown): string => (typeof value === 'string' ? value : '')

function readRun(value: unknown): DesktopAgentRun | null {
  if (!value || typeof value !== 'object') return null
  const run = value as Record<string, unknown>
  const state = run.state
  if (typeof state !== 'string' || !RUN_STATES.has(state)) return null
  const reason = typeof run.reason === 'string' && RUN_REASONS.has(run.reason) ? run.reason : ''
  return {
    state: state as DesktopAgentRun['state'],
    reason: reason as DesktopAgentRun['reason'],
    target_app: text(run.target_app),
    ...(text(run.waits_in) ? { waits_in: text(run.waits_in) } : {}),
    ...(run.helpers === true ? { helpers: true } : {}),
    ...(typeof run.stops === 'number' ? { stops: run.stops } : {}),
  }
}

/** A State from a read or a frame, or null when it is not one. Only a literal
 *  `true` counts for the booleans, as the backend writes them. */
export function readDesktopAgentState(value: unknown): DesktopAgentState | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const raw = value as Record<string, unknown>
  if (typeof raw.available !== 'boolean') return null
  const run = readRun(raw.run)
  if (!run) return null
  return {
    available: raw.available,
    reason: text(raw.reason),
    screenshots: raw.screenshots === true,
    speak_replies: raw.speak_replies === true,
    preview: raw.preview === true,
    ...(text(raw.duplex_voice) ? { duplex_voice: text(raw.duplex_voice) } : {}),
    ...(raw.voice_converses === true ? { voice_converses: true } : {}),
    ...(typeof raw.voice_forgotten === 'number' ? { voice_forgotten: raw.voice_forgotten } : {}),
    ...(typeof raw.voice_consent === 'number' ? { voice_consent: raw.voice_consent } : {}),
    ...(typeof raw.voice_input === 'boolean' ? { voice_input: raw.voice_input } : {}),
    slot: text(raw.slot),
    session_key: text(raw.session_key),
    run,
    ...(typeof raw.waiting === 'number' && raw.waiting > 0 ? { waiting: raw.waiting } : {}),
    ...(typeof raw.cleared === 'number' && raw.cleared > 0 ? { cleared: raw.cleared } : {}),
  }
}
