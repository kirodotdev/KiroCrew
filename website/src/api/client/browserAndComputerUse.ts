/**
 * Agent-driven UI automation on the gateway host: the computer-use opt-in
 * config. (The agent's browser has its own status and install routes, owned
 * by the browser live harness; nothing here drives it.)
 */

import type { ClientTransport } from './transport'
import { TAB_ID } from '../tabId'
import { withDeadline } from '../../lib/withDeadline'

/** How many characters of the utterance and of the agent's last line the
 *  addressee check sends. The server keeps less (`computer_use.text_limit`) and
 *  sizes the route's body for this many (`ADDRESSED_TEXT_MAX_CHARS` in
 *  `dashboard/handlers/computer_use_desktop_agent.py`). */
export const ADDRESSED_TEXT_MAX_CHARS = 2000

/** How long the addressee check may take, its answer read included, before it
 *  reads as `none`. The decision model's own wait is `REALTIME_LATENCY_MS`
 *  (500 ms, `computer_use/desktop_agent/addressed.py`); the rest is room for the
 *  route's settings reads and the decision log's write around it. A check
 *  nothing answers in time is held for a press, as a none is. */
export const ADDRESSED_DEADLINE_MS = 1500

/** *text*'s first `ADDRESSED_TEXT_MAX_CHARS` characters, never half a pair. */
function clipForAddressee(text: string): string {
  if (text.length <= ADDRESSED_TEXT_MAX_CHARS) return text
  const next = text.charCodeAt(ADDRESSED_TEXT_MAX_CHARS)
  const halvesAPair = next >= 0xdc00 && next <= 0xdfff
  return text.slice(0, halvesAPair ? ADDRESSED_TEXT_MAX_CHARS - 1 : ADDRESSED_TEXT_MAX_CHARS)
}

/** The app macOS holds responsible for the grants: a kind and a display name.
 * `kind` is one of `unknown`, `self`, `this_app`, `program`, `terminal` and
 * `other_app`; `self` names no holder (macOS answers it for a background service
 * and after the starting app quit alike), and its `name` is the app to reopen.
 * `app_started_gateway` is sent, as true, only on an `other_app` answer where the
 * desktop app started this gateway: quitting that app ends the gateway too. */
export interface ComputerUseResponsibleApp {
  kind: string
  name: string
  app_started_gateway?: boolean
}

/** ADVISORY macOS permission rows. Never a gate — macOS attributes a TCC grant
 * to the process it holds responsible, so `missing` can coexist with a working
 * capture, and `unknown` means the probe could not be run. The payload's
 * `responsible_hint` is always empty and is not read. */
export interface ComputerUsePermissions {
  accessibility: string
  screen_recording: string
  responsible: ComputerUseResponsibleApp
}

/** Computer-use config as returned by GET /api/computer-use/config.
 *
 * `enabled` comes from the keystone `computer_use.json`, not `config.json`; the
 * numeric fields are the config.json budgets. Computer use has no governance scope,
 * so an oss build never locks it; an LTS build ignores the local opt-in and
 * says so with `locked_by_policy`. An unsupported platform is the separate
 * `supported: false` branch. */
export interface ComputerUseConfigData {
  enabled: boolean
  /** True when this build ignores the local opt-in (LTS); the enable is greyed out. */
  locked_by_policy?: boolean
  /** True when no policy term can lift that lock (LTS, no enterprise term). */
  locked_by_edition?: boolean
  supported: boolean
  platform: string
  reason: string
  max_tree_nodes: number
  max_tree_depth: number
  text_limit: number
  attach_screenshot: boolean
  screenshot_max_px: number
  screenshot_jpeg_quality: number
  /** Draw a visible cursor gliding to each real-pointer target. macOS and Windows. */
  cursor_motion: boolean
  /** The owner's live view of the window the agent drives (`computer_use.live`). */
  live: ComputerUseLiveSetting
  /** False off macOS and Windows, where there is no overlay to draw: the row is hidden. */
  cursor_motion_supported: boolean
  /** Keep the screen awake while Computer Use acts. Owner-only, default off. */
  keep_screen_awake: boolean
  /** True when a policy pins `capabilities.keep_screen_awake` off: the toggle is locked. */
  keep_screen_awake_locked_by_policy?: boolean
  allowed_apps: string[]
  extra_denied_apps: string[]
  /** Non-empty ONLY when the keystone's policy could not be parsed. The two lists
   *  above are then empty because they were unreadable — not because no restriction
   *  is configured — and the panel must be able to tell those apart. The GET
   *  deliberately still succeeds in that case: a hand-edited keystone used to 500
   *  this endpoint, which made the only UI that can repair the file unreachable. */
  policy_error?: string
  permissions: ComputerUsePermissions
  limits: Record<string, [number, number]>
  /** Sessions restarted by the last PUT so kiro-cli re-reads the tool list.
   *  Only ever non-zero on a save that FLIPPED `enabled` (see the handler);
   *  absent on GET. */
  sessions_reset?: number
  /** Present when the enable changed; false when the agent spec was not rewritten. */
  agent_spec_rewritten?: boolean
}

/** `computer_use.live`: a display preference in `config.json`, never an enable. */
export interface ComputerUseLiveSetting {
  enabled: boolean
  /** Frames a second at most; one of `max_fps_choices`. */
  max_fps: number
  max_fps_choices: number[]
}

/** Writable computer-use fields sent to PUT /api/computer-use/config. */
export interface ComputerUseConfigSave {
  enabled: boolean
  max_tree_nodes: number
  max_tree_depth: number
  text_limit: number
  attach_screenshot: boolean
  screenshot_max_px: number
  screenshot_jpeg_quality: number
  cursor_motion: boolean
  /** Merged key by key into `computer_use.live`, so either field may be sent alone. */
  live: Partial<Pick<ComputerUseLiveSetting, 'enabled' | 'max_fps'>>
  keep_screen_awake: boolean
  /** Keystone leaf: the desktop agent may send screenshots. Only `true` turns it on. */
  desktop_agent_screenshots: boolean
  allowed_apps: string[]
  extra_denied_apps: string[]
}

/** What the desktop agent's run is doing (`State.run`). `reason` says why it
 *  last stopped or paused: the person, their own input to the target app, Computer
 *  Use turning off, its work ending, or nobody being able to tell whether its
 *  sub-agents still work. `target_app` names the app of the last mutating step, or
 *  the one a takeover took back. */
export interface DesktopAgentRun {
  state: 'idle' | 'running' | 'paused' | 'stopped'
  reason: '' | 'person' | 'takeover' | 'computer_use_off' | 'done' | 'activity_unreadable'
  target_app: string
  /** The chat's turn is over and sub-agents of the run, or their report, still work, or an
   *  approval card of it is still open. */
  helpers?: boolean
  /** How many Stops the gateway has taken since it started. */
  stops?: number
}

/** `GET /api/computer-use/desktop-agent`, and the `data` of each `desktop_agent_state` frame. */
export interface DesktopAgentState {
  available: boolean
  /** Why `available` is false: `not_macos` or `computer_use_off`; empty otherwise. */
  reason: string
  screenshots: boolean
  speak_replies: boolean
  /** The gateway's answer for the Ask Kiro Crew feature preview. */
  preview: boolean
  /** The duplex voice provider the owner picked, by name. Absent with none. */
  duplex_voice?: string
  /** False while transcription is switched off, or who may listen could not be read. An older gateway does not say. */
  voice_input?: boolean
  /** The current desktop chat, empty when there is none yet. */
  slot: string
  session_key: string
  run: DesktopAgentRun
}

/** What "this" can mean in the app a summon named: whether text is selected there, and
 *  the name of the document or site, or ''. The texts stay with the gateway, under `id`. */
export interface DesktopAgentContext {
  id: string
  selection: boolean
  /** Only the start of the selected text fits. */
  cut?: boolean
  /** The text selected, or the one it lies in, is larger than goes along. */
  too_long?: boolean
  document: string
  /** Which summon read it. */
  read: number
}

/** The duplex voice providers this edition has (none in core), and the one the owner picked. */
export interface DuplexVoiceChoice {
  chosen: string
  /** The label of a recorded provider this edition lacks. Nothing hears the microphone for it. */
  missing?: string
  providers: unknown
}

/** The answer to `POST /api/computer-use/desktop-agent/addressed`. */
export type DesktopAgentAddressee = 'act' | 'reply' | 'none' | 'unjudged'

/** The answer to `POST /api/computer-use/desktop-agent/ask`: the slot the panel
 *  sends to, or the 409 `error` code (`desktop_agent_busy`, `computer_use_off`,
 *  `desktop_agent_stopped`). */
export type DesktopAgentAskResult =
  | { ok: true; slot: string; session_key: string; stops: number }
  | { ok: false; error: string }

/** The answer to a live view visibility post. `session_key` is the gateway's own
 *  spelling of the session, which every live frame and state event carries. */
export interface ComputerUseLiveVisibility {
  ok: true
  session_key: string
  visible: boolean
  /** Seconds between the visible posts that keep the stream running. */
  heartbeat_s: number
}

/** A refused visibility post (403 or 404) and the gateway's `code`, '' when unreadable. */
export interface ComputerUseLiveRefusal {
  ok: false
  code: string
}

/** Wire states of the setup document, as `GET /api/computer-use/setup` names them.
 *  The handler maps anything outside this list to `error`. */
export type ComputerUseSetupState =
  | 'disabled'
  | 'not_configured'
  | 'validating'
  | 'ready'
  | 'temporarily_unavailable'
  | 'unsupported'
  | 'error'

/** Actions `POST /api/computer-use/setup` accepts. None of them turns the feature
 *  on: that stays the keystone enable behind `PUT /api/computer-use/config`. The
 *  private desktop's Start and Stop write only its own keystone key. */
export type ComputerUseSetupAction =
  | 'verify'
  | 'reset'
  | 'start_private_desktop'
  | 'stop_private_desktop'

/** The private desktop of a Linux gateway with no desktop session, as the setup
 *  document's `private_desktop` block carries it. `state` is `off` while its
 *  keystone key is off, else what its owner is doing. */
export interface ComputerUsePrivateDesktop {
  /** Start is offered: no desktop session was found and the host allows a start. */
  offered: boolean
  state: 'off' | 'unavailable' | 'idle' | 'starting' | 'running' | 'failed' | 'latched' | 'stuck'
  /** `:<n>` and `<w>x<h>` while it runs, else empty. */
  display: string
  size: string
  /** Programs it still needs, and the line that installs them. */
  missing: string[]
  install_hint: string
  /** Apps open on it while it runs. */
  apps: number
  reason: string
  /** The restart the host check's refusal waits on: the gateway's (an agent process
   *  that started while the agent sandbox was off still runs, or its folder was
   *  removed while it ran), or none. */
  restart: '' | 'gateway'
}

export interface ComputerUseSetupStep {
  id: 'verify' | 'ready'
  status: 'done' | 'current' | 'pending' | 'failed' | 'not_applicable'
}

/** Why macOS refused the session: nobody at the login window, another user at
 *  the Mac, or a process outside the Mac's desktop session. */
export type ComputerUseSessionCause = 'nobody_signed_in' | 'other_user_at_console' | 'outside_window_server'

/** The setup document. Every key is always present (the handler fills absent
 *  ones), so the UI never guards a missing branch. It carries no macOS grant
 *  readings: those are `ComputerUseConfigData.permissions`, probed out of process. */
export interface ComputerUseSetupDoc {
  state: ComputerUseSetupState
  platform: 'macos' | 'windows' | 'linux' | 'unknown'
  driver: { kind: 'native' | 'none'; installed: boolean }
  /** `cause` says why a session was refused, from a closed set ("" otherwise). */
  session: { kind: 'x11' | 'wayland' | 'windows_interactive' | 'session0' | 'aqua' | 'none'; detail: string; cause: ComputerUseSessionCause | '' }
  capabilities: {
    observe_tree: boolean
    screenshot: boolean
    background_input: boolean
    foreground_input: boolean
    window_capture: boolean
  }
  /** Plain sentences from the backend, shown as they are. */
  limitations: string[]
  steps: ComputerUseSetupStep[]
  /** One plain sentence saying what the user should do next, or empty. */
  user_action: string
  /** What is wrong now (failure states only); null otherwise. Failure reasons
   *  never travel in `limitations`, which holds standing platform limits.
   *  `no_window` is sent, as true, when the desktop check found no window to read. */
  problem?: { code: string; message: string; recoverable: boolean; no_window?: boolean } | null
  /** Present only on a Linux gateway where the private desktop applies. */
  private_desktop?: ComputerUsePrivateDesktop
}

export function createBrowserAndComputerUseEndpoints({ get, put, post, j, jfetch: fetch, sessionKeyHeader: _sk }: ClientTransport) {
  const hostAutomation = {
    // Computer use (desktop automation). The PUT returns the refreshed snapshot so
    // the panel re-renders from server truth rather than its optimistic guess.
    getComputerUseConfig: () => get('/api/computer-use/config').then(j) as Promise<ComputerUseConfigData>,
    saveComputerUseConfig: (body: Partial<ComputerUseConfigSave>) =>
      put('/api/computer-use/config', body).then(j) as Promise<ComputerUseConfigData>,
    // The setup document. Each POST runs one step and answers with the document
    // that step left behind, so the dialog renders from server truth.
    getComputerUseSetup: () => get('/api/computer-use/setup').then(j) as Promise<ComputerUseSetupDoc>,
    runComputerUseSetupAction: (action: ComputerUseSetupAction) =>
      post('/api/computer-use/setup', { action }).then(j) as Promise<ComputerUseSetupDoc>,
    // The owner's live view, posted under the card's own client id (this tab's id by
    // default) so one card or tab that stops watching leaves another watching. A refusal (403: the view or Computer Use is off, or the caller
    // is not the owner; 404: no such session) comes back with its code, not as an
    // error, because the card keeps showing the relayed screenshots then.
    computerUseLiveVisibility: async (sessionKey: string, visible: boolean, client: string = TAB_ID, run?: string): Promise<ComputerUseLiveVisibility | ComputerUseLiveRefusal> => {
      const r = await post('/api/computer-use/live/visibility', { session_key: sessionKey, visible, client, ...(run ? { run } : {}) })
      if (r.status === 403 || r.status === 404) {
        const body: unknown = await r.json().catch(() => null)
        const code = body && typeof body === 'object' ? (body as { code?: unknown }).code : undefined
        return { ok: false, code: typeof code === 'string' ? code : '' }
      }
      return await j(r) as ComputerUseLiveVisibility
    },
    /** The card painted frame `seq` of `stream`; the gateway sends the next one after this. */
    computerUseLiveAck: (sessionKey: string, stream: string, seq: number, run?: string) =>
      post('/api/computer-use/live/ack', { session_key: sessionKey, stream, seq, ...(run ? { run } : {}) }).then(j) as Promise<{ ok: boolean; acked: boolean }>,
    // The desktop agent (owner only, macOS only). `ask` readies the desktop chat
    // and answers its slot; the panel then sends the words through the chat
    // send every composer uses. Its 409 is an answer, not a failure.
    getDesktopAgentState: () => get('/api/computer-use/desktop-agent').then(j) as Promise<DesktopAgentState>,
    summonDesktopAgent: (fresh = false) =>
      post('/api/computer-use/desktop-agent/summon', { new: fresh }).then(j) as Promise<{ front_app: { name: string; bundle_id: string; context?: DesktopAgentContext } | null }>,
    /** Drop what a summon found selected or open: the panel closed with no words. */
    forgetDesktopAgentContext: (read: number) => post('/api/computer-use/desktop-agent/summon', { forget: read }).then(j) as Promise<unknown>,
    /** `sendId`: the id the words go out under next. Their own turn starts the run. `clicked`:
     *  the person did not say them, such as a card's answer, so no fast run takes them.
     *  *context*: what the panel showed of the front app and the person left in. */
    askDesktopAgent: async (fresh: boolean, sendId: string, clicked?: boolean, context?: DesktopAgentContext): Promise<DesktopAgentAskResult> => {
      const r = await post('/api/computer-use/desktop-agent/ask', { new: fresh === true, send_id: sendId, clicked: clicked === true, ...(context && { context: { id: context.id, selection: context.selection, document: context.document !== '' } }) })
      if (r.status === 409) {
        const body: unknown = await r.json().catch(() => null)
        const error = body && typeof body === 'object' ? (body as { error?: unknown }).error : undefined
        return { ok: false, error: typeof error === 'string' ? error : '' }
      }
      const data = await j(r) as { slot?: unknown; session_key?: unknown; stops?: unknown }
      const slot = typeof data?.slot === 'string' ? data.slot : ''
      return slot ? { ok: true, slot, session_key: typeof data.session_key === 'string' ? data.session_key : '', stops: typeof data.stops === 'number' ? data.stops : 0 } : { ok: false, error: '' }
    },
    stopDesktopAgent: () => post('/api/computer-use/desktop-agent/stop', {}).then(j) as Promise<DesktopAgentState>,
    pauseDesktopAgent: () => post('/api/computer-use/desktop-agent/pause', {}).then(j) as Promise<DesktopAgentState>,
    resumeDesktopAgent: () => post('/api/computer-use/desktop-agent/resume', {}).then(j) as Promise<DesktopAgentState>,
    /** Tell the gateway the person just pressed a key or the pointer in the panel, so
     *  the run does not read that input as a takeover of the app it drives. */
    noteDesktopAgentPanelInput: () => post('/api/computer-use/desktop-agent/panel-input', {}).then(j) as Promise<{ ok: true }>,
    /** The panel's answer to a `desktop_agent_open` frame: whether the app showed it. */
    desktopAgentOpened: (id: string, opened: boolean) =>
      post('/api/computer-use/desktop-agent/opened', { id, opened }).then(j) as Promise<{ ok: true }>,
    getDuplexVoiceChoice: () => get('/api/computer-use/desktop-agent/voice-provider').then(j) as Promise<DuplexVoiceChoice>,
    setDuplexVoiceChoice: (provider: string) =>
      put('/api/computer-use/desktop-agent/voice-provider', { provider }).then(j) as Promise<{ chosen: string }>,
    /** Whether an utterance the voice session heard was meant for the agent, or
     *  `unjudged` when the gateway says that no decision model answered. Every
     *  failure of the request reads as `none`, a check past `ADDRESSED_DEADLINE_MS`
     *  included. */
    desktopAgentAddressed: async (text: string, lastLine: string, spokeRecently: boolean): Promise<DesktopAgentAddressee> => {
      try {
        return await withDeadline(ADDRESSED_DEADLINE_MS, undefined, async (signal): Promise<DesktopAgentAddressee> => {
          const r = await fetch('/api/computer-use/desktop-agent/addressed', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', ..._sk },
            body: JSON.stringify({
              text: clipForAddressee(text),
              last_line: clipForAddressee(lastLine),
              spoke_recently: spokeRecently,
            }),
            signal,
          })
          if (!r.ok) return 'none'
          const body: unknown = await r.json().catch(() => null)
          const answer = body && typeof body === 'object' ? (body as { answer?: unknown }).answer : undefined
          // The gateway read only the clip: the rest may hold what it would refuse.
          if (answer === 'unjudged') return clipForAddressee(text) === text ? answer : 'none'
          return answer === 'act' || answer === 'reply' ? answer : 'none'
        })
      } catch {
        return 'none'
      }
    },
  }

  return { hostAutomation }
}
