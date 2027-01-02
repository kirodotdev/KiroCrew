/**
 * The pure half of Computer Use setup: which view a setup document asks for,
 * which steps a platform walks, how long the dialog may wait for a state to
 * move, and how System Settings is opened. No React here, so every rule is
 * asserted directly.
 *
 * The document comes from `GET /api/computer-use/setup` and is the only source
 * of truth for state and steps; the macOS grant readings come from the config
 * payload's out-of-process probe (`grantStep`). The dialog never decides on its
 * own that something is granted or ready; it renders what the two say and offers
 * the one action that moves it forward.
 */

import type { ComputerUsePermissions, ComputerUseSetupDoc, ComputerUseSetupState, ComputerUseSetupStep } from '../../api/client'
import type { ComputerUseResponsibleApp } from '../../api/client/browserAndComputerUse'

/** macOS System Settings deep links for the two privacy panes. Byte-equal to the
 *  two URLs the desktop app's external-scheme allowlist accepts
 *  (`electron/external-scheme.js`); any other URL is refused there. */
const PANES = {
  accessibility: { url: 'x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility' },
  screen_recording: { url: 'x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture' },
} as const
export const PANE_URL = {
  accessibility: PANES.accessibility.url,
  screen_recording: PANES.screen_recording.url,
} as const

export type SetupPane = keyof typeof PANE_URL

/** Hand a System Settings deep link to the OS.
 *
 *  MUST be `window.open`, not `window.location.href`. The dashboard renders
 *  inside an instance <iframe>, and a FRAME navigation is governed by the CSP
 *  `frame-src` directive, which names no custom scheme, so assigning
 *  `location.href` to an `x-apple.systempreferences:` URL is refused and the
 *  button is a dead click in the desktop app. `window.open` is a new top-level
 *  request: the browser hands it to the OS, and in Electron it reaches the main
 *  process's `setWindowOpenHandler`, which forwards the allowlisted URL to
 *  `shell.openExternal`.
 *
 *  Called ONLY from a click handler. Nothing in setup opens System Settings on
 *  its own: not a state change, not a poll, not reopening the dialog.
 */
export function openSystemSettings(pane: SetupPane): void {
  // `noopener` keeps the opened context from holding a handle on the dashboard.
  window.open(PANE_URL[pane], '_blank', 'noopener,noreferrer')
}

/** What the desktop app answered when asked to have macOS ask for a grant
 *  (`electron/computer-use-grant.js`). A closed set: the page maps each one to
 *  its own words, and anything else reads as `unsupported`. */
export const GRANT_ANSWERS = ['asked', 'already_granted', 'already_asked', 'not_owner', 'no_click', 'unsupported'] as const
export type GrantAnswer = (typeof GRANT_ANSWERS)[number]

/** Catalog key for each answer, one line each, on the card and in the dialog. */
export const GRANT_ANSWER_KEY: Record<GrantAnswer, string> = {
  asked: 'pages.settings.computerUseSetup.grant_asked',
  already_granted: 'pages.settings.computerUseSetup.grant_already_granted',
  already_asked: 'pages.settings.computerUseSetup.grant_already_asked',
  not_owner: 'pages.settings.computerUseSetup.grant_not_owner',
  no_click: 'pages.settings.computerUseSetup.grant_no_click',
  unsupported: 'pages.settings.computerUseSetup.grant_unsupported',
}

/** The answers where the app refused the click or could not ask, so macOS asked
 *  nothing: they show as an error. `no_click` is one, since the app's input check
 *  refused the call. `asked`, `already_granted` and `already_asked` are status:
 *  macOS asked, now or earlier in this run, or the grant is already on. */
const FAILED_GRANT_ANSWERS: ReadonlySet<GrantAnswer> = new Set<GrantAnswer>(['not_owner', 'no_click', 'unsupported'])

export function grantAnswerFailed(answer: GrantAnswer): boolean {
  return FAILED_GRANT_ANSWERS.has(answer)
}

/** Whether this window has the desktop app's ask: the macOS desktop app, on a
 *  gateway on this machine. Plain browsers and remote windows have no bridge, and
 *  keep only the Open System Settings button. */
export function canRequestGrant(): boolean {
  return typeof window.computerUseGrantAPI?.ask === 'function'
}

/** Whether the desktop app started the gateway this window shows
 *  (`window.gatewayRestartAPI.available`, the check About's Restart gateway uses:
 *  the main window, on a gateway this app spawned). An app that only adopted the
 *  gateway, one started from a terminal, does not run it under its own grants. A
 *  shell without the call, a refusal, and any answer but `true` read as no. */
async function startedTheGateway(): Promise<boolean> {
  const gateway = window.gatewayRestartAPI
  if (typeof gateway?.available !== 'function') return false
  try {
    return (await gateway.available()) === true
  } catch {
    return false
  }
}

/** Whether a click here can have macOS ask for a grant: the bridge, on a
 *  gateway the desktop app started. On any other gateway the app answers
 *  `not_owner` to every click, so no Ask button is offered there; the answer
 *  still covers a gateway that changed hands after this read. */
export async function canAskForGrant(): Promise<boolean> {
  return canRequestGrant() && (await startedTheGateway())
}

/** The two grants the desktop app can have macOS ask for. */
export type AskableGrant = 'accessibility' | 'screen_recording'

/** Ask the desktop app to have macOS ask for a grant. After an ask, now or
 *  earlier in its run, the app opens the grant's pane and its permission guide.
 *
 *  Called ONLY from a click handler. The app refuses a call no real click in
 *  this window came just before, so a call from anywhere else asks nothing and
 *  answers `no_click`. A missing bridge, a refusal and an answer outside the set
 *  all read as `unsupported`. */
export async function requestGrant(grant: AskableGrant): Promise<GrantAnswer> {
  const api = window.computerUseGrantAPI
  if (!api) return 'unsupported'
  try {
    const answer: unknown = await api.ask(grant)
    return (GRANT_ANSWERS as readonly unknown[]).includes(answer) ? (answer as GrantAnswer) : 'unsupported'
  } catch {
    return 'unsupported'
  }
}

/** Every state, in contract order. Tests iterate it so a new state cannot ship
 *  without a view. */
export const SETUP_STATES: readonly ComputerUseSetupState[] = [
  'disabled',
  'not_configured',
  'validating',
  'ready',
  'temporarily_unavailable',
  'unsupported',
  'error',
]

/** What the dialog shows for a document. */
export type SetupView =
  | 'intro'
  | 'verify'
  | 'permission'
  | 'ready'
  | 'unavailable'
  | 'session0'
  | 'no_desktop'
  | 'unsupported'
  | 'error'
  | 'private_desktop'

/** The private desktop's problems. Each gets the private desktop's view rather than
 *  the driver's error view, whose steps cannot start a desktop. */
const PRIVATE_DESKTOP_PROBLEMS = new Set([
  'private_desktop_missing',
  'private_desktop_unavailable',
  'private_desktop_failed',
  'private_desktop_crash_loop',
  'private_desktop_stuck',
])

/** Whether the private desktop decides the view: Start is the next step, or it
 *  cannot run. Start is the next step while its key is off, as the backend decides;
 *  it sits on the check step a start leaves current. Once the next call or the
 *  desktop check can start it, the check's own views answer, as on any desktop. The
 *  offer keeps its view under a refused Start's problem. */
export function privateDesktopAsks(doc: ComputerUseSetupDoc): boolean {
  if (!doc.private_desktop || doc.state === 'disabled') return false
  if (doc.problem && PRIVATE_DESKTOP_PROBLEMS.has(doc.problem.code)) return true
  return doc.state === 'not_configured' && doc.private_desktop.state === 'off'
}

/** Whether the private desktop stands in for the desktop session: its block is in the
 *  document, it does not run yet, and the host is not refused for good. With the key off
 *  there is a block only where no desktop session was found, a display forwarded over
 *  the network included; with the key on the session is the private desktop's own once
 *  it runs. The session's facts and its advice (start Kiro Crew inside a desktop
 *  session) are then not shown; a host refused for good keeps them, since that advice is
 *  the way on, and so does a running private desktop, whose facts they are. */
export function privateDesktopReplacesSession(doc: ComputerUseSetupDoc): boolean {
  const block = doc.private_desktop
  return Boolean(block) && block?.state !== 'running' && doc.problem?.code !== 'private_desktop_unavailable'
}

/** A macOS permission step the dialog walks: a grant that reads missing,
 *  Accessibility before Screen Recording, then one restart once the person turned
 *  Screen Recording on, because macOS applies that grant only to an app started
 *  after it. */
export type GrantStep = 'accessibility' | 'screen_recording' | 'restart'

/** Where the setup document leaves room for the permission steps: the built-in
 *  macOS driver at its desktop check, current or failed (no check runs and none
 *  passed, so a restart loses nothing). A plain Ready there is a passed check for
 *  this install, which wins over a grant reading: the probe runs in a child
 *  process, and macOS can read it `missing` while the gateway holds the grant.
 *  Every other document keeps its own view: a running check, a missing session,
 *  a turned-off feature. */
function atGrantCheck(doc: ComputerUseSetupDoc): boolean {
  if (doc.platform !== 'macos' || doc.driver.kind !== 'native') return false
  const verify = doc.steps.find(step => step.id === 'verify')?.status
  if (doc.state === 'not_configured' && verify === 'current') return true
  return doc.state === 'error' && doc.problem?.code === 'verify_failed'
}

/** The one readiness derivation for the macOS grants: the card's badge
 *  (`readinessFor`) and the dialog's view (`viewFor`) both come from it, so they
 *  cannot disagree. `permissions` is the config payload's out-of-process probe,
 *  which is advisory: the step's view keeps Run check, and a passed check makes
 *  setup Ready whatever the probe reads, but not when the gateway says that it may
 *  not record the screen (`may_record`): a Mac can take the grant back later. With
 *  the grant allowed it then waits for a restart. `screenRecordingTurnedOn` is true
 *  once the dialog saw Screen Recording read missing and then granted under one
 *  gateway (`watchScreenRecording`), for a gateway that says nothing of the kind. */
export function grantStep(
  doc: ComputerUseSetupDoc,
  permissions: ComputerUsePermissions | undefined,
  screenRecordingTurnedOn = false,
): GrantStep | null {
  if (!permissions) return null
  const atCheck = atGrantCheck(doc)
  if (atCheck && permissions.accessibility === 'missing') return 'accessibility'
  if (permissions.may_record === false && (atCheck || macosCheckPassed(doc))) {
    return permissions.screen_recording === 'granted' ? 'restart' : 'screen_recording'
  }
  if (!atCheck) return null
  if (permissions.screen_recording === 'missing') return 'screen_recording'
  if (screenRecordingTurnedOn && permissions.screen_recording === 'granted') return 'restart'
  return null
}

/** What the dialog saw of Screen Recording, for its restart step. macOS applies
 *  the grant only to an app started after it, so the step follows a reading of
 *  `missing` and then one of `granted`, both under the gateway that runs now.
 *  `readSince` is the config query's `dataUpdatedAt` the dialog had when it
 *  learned of that gateway: a reading not newer than it came from the gateway
 *  before, even when the cache hands it out again. */
export interface ScreenRecordingWatch {
  /** The gateway start time (`start_time` in the status push) the readings belong to. */
  gatewayStart: number | undefined
  readSince: number
  /** A reading under this gateway said Screen Recording is missing. */
  sawMissing: boolean
}

/** The watch a dialog opens with: the gateway it knows of, if any, is the one
 *  running, and the reading it was handed counts as that gateway's. */
export function openScreenRecordingWatch(gatewayStart: number | undefined): ScreenRecordingWatch {
  return { gatewayStart, readSince: Number.NEGATIVE_INFINITY, sawMissing: false }
}

/** The watch after one render's inputs: `gatewayStart` from the status push, and
 *  the grant reading with the `dataUpdatedAt` it arrived at. A new start time
 *  after a known one is Kiro Crew started again: it ends the wait, and every
 *  reading the dialog has so far is from the gateway before. The first start time
 *  the dialog learns of is the gateway already running. Returns `watch` itself
 *  when nothing changed, so a render can store the answer without looping. */
export function watchScreenRecording(
  watch: ScreenRecordingWatch,
  gatewayStart: number | undefined,
  permissions: ComputerUsePermissions | undefined,
  readAt: number,
): ScreenRecordingWatch {
  let next = watch
  if (gatewayStart !== undefined && gatewayStart !== watch.gatewayStart) {
    next = watch.gatewayStart === undefined ? { ...watch, gatewayStart } : { gatewayStart, readSince: readAt, sawMissing: false }
  }
  if (!next.sawMissing && permissions?.screen_recording === 'missing' && readAt > next.readSince) next = { ...next, sawMissing: true }
  return next
}

/** Whether Screen Recording is on and the gateway still may not use it: the cue `grantStep`
 *  takes for the restart step. A gateway that does not say so itself (`may_record`) is taken
 *  for one when the watch saw the grant missing before. */
export function sawScreenRecordingTurnOn(watch: ScreenRecordingWatch, permissions: ComputerUsePermissions | undefined): boolean {
  if (permissions?.screen_recording !== 'granted') return false
  return permissions.may_record === undefined ? watch.sawMissing : !permissions.may_record
}

/** How often the dialog re-reads the grants while it shows a missing one, and
 *  for how long at most after its last click. The same cadence and bound as the
 *  card's poll (`permissionPollInterval` in `ComputerUsePanel.tsx`): both read
 *  one query, so their reads land together and each tick spawns one probe. */
export const GRANT_POLL_MS = 5000
export const GRANT_POLL_MAX_MS = 180_000

export function grantPollInterval(step: GrantStep | null, since: number, now: number): number | false {
  if (step !== 'accessibility' && step !== 'screen_recording') return false
  if (now - since >= GRANT_POLL_MAX_MS) return false
  return GRANT_POLL_MS
}

/** Whether an older gateway's document is, or may be, about the driver this page no
 *  longer knows, whatever its state. The dialog then offers Check again alone: the
 *  page's other actions would turn on, run or remove that driver there.
 *
 *  A document with no driver (`none`) is a status that could not be read, and on an
 *  older gateway the driver can still be installed behind it. Every release that had
 *  the driver sends `progress` in every document, and no later one does, so that key
 *  tells the two gateways apart. */
export function namesRetiredDriver(doc: ComputerUseSetupDoc): boolean {
  const { kind } = doc.driver
  return kind !== 'native' && (kind !== 'none' || 'progress' in doc)
}

/** Map a document to the one view that answers it. Total over the contract's
 *  states; a state outside them (an older gateway's) is the error view. A
 *  permission step (`grantStep`) comes first. The backend reports Session 0 and a
 *  missing desktop (macOS, Windows or Linux) as `temporarily_unavailable`;
 *  `session.kind` gives each its own view. Any other unavailable document (a status
 *  read that timed out, a gateway that is stopping) gets the unavailable view, whose one
 *  step is Check again. */
export function viewFor(
  doc: ComputerUseSetupDoc,
  permissions?: ComputerUsePermissions,
  screenRecordingTurnedOn = false,
): SetupView {
  if (namesRetiredDriver(doc)) return 'error'
  if (grantStep(doc, permissions, screenRecordingTurnedOn) !== null) return 'permission'
  if (privateDesktopAsks(doc)) return 'private_desktop'
  switch (doc.state) {
    case 'disabled':
      return 'intro'
    case 'not_configured':
      // Never checked here: the backend reports not_configured with the verify
      // step current, and the answer is Run check.
    case 'validating':
      return 'verify'
    case 'ready':
      return 'ready'
    case 'temporarily_unavailable':
      if (doc.session.kind === 'session0') return 'session0'
      if (doc.platform !== 'unknown' && doc.session.kind === 'none') return 'no_desktop'
      return 'unavailable'
    case 'unsupported':
      return 'unsupported'
    case 'error':
    default:
      return 'error'
  }
}

/** The step list the progress rail shows. The document's own steps win; a
 *  document that carries none it knows (an early error, a backend that has not run yet)
 *  gets the built-in driver's walk for its platform, all pending. That driver
 *  installs nothing: on Linux and macOS it runs a desktop check, and on Windows it
 *  runs none yet, so its walk is Ready alone; the macOS grants are advisory rows on
 *  the card. */
export function stepsFor(doc: ComputerUseSetupDoc): ComputerUseSetupStep[] {
  // A step this page has no label for (an older gateway's) is not shown.
  const known = doc.steps.filter(s => s.id === 'verify' || s.id === 'ready')
  if (known.length > 0) return known
  const ids: ComputerUseSetupStep['id'][] = doc.platform === 'linux' || doc.platform === 'macos' ? ['verify', 'ready'] : ['ready']
  return ids.map(id => ({ id, status: 'pending' }))
}

/** Whether the document's driver runs a desktop check (Run check): the built-in
 *  driver on Linux and macOS. The built-in Windows driver runs none yet, so its
 *  verify step does not apply. */
export function runsDesktopCheck(doc: ComputerUseSetupDoc): boolean {
  return doc.driver.kind === 'native' && (doc.platform === 'linux' || doc.platform === 'macos')
}

/** Catalog key for a step's label. A flat record of literal keys so the i18n
 *  key checker can resolve every one. */
const STEP_LABEL_KEY: Record<string, string> = {
  verify: 'pages.settings.computerUseSetup.step_verify',
  ready: 'pages.settings.computerUseSetup.step_ready',
}

/** Catalog key for each desktop session kind. A flat record of literal keys so
 *  the i18n key checker can resolve every one. */
const SESSION_KIND_KEY: Record<ComputerUseSetupDoc['session']['kind'], string> = {
  x11: 'pages.settings.computerUseSetup.session_x11',
  wayland: 'pages.settings.computerUseSetup.session_wayland',
  windows_interactive: 'pages.settings.computerUseSetup.session_windows_interactive',
  session0: 'pages.settings.computerUseSetup.session_session0',
  aqua: 'pages.settings.computerUseSetup.session_aqua',
  none: 'pages.settings.computerUseSetup.session_none',
}

export function sessionKindKey(kind: ComputerUseSetupDoc['session']['kind']): string {
  return Object.prototype.hasOwnProperty.call(SESSION_KIND_KEY, kind) ? SESSION_KIND_KEY[kind] : SESSION_KIND_KEY.none
}

export function stepLabelKey(id: string): string {
  return Object.prototype.hasOwnProperty.call(STEP_LABEL_KEY, id) ? STEP_LABEL_KEY[id] : STEP_LABEL_KEY.verify
}

/** States in which the backend is busy on its own and the dialog should look
 *  again shortly. Every other state waits for the user. */
const MOVING_STATES = new Set<ComputerUseSetupState>(['validating'])

/** How often to read the document while waiting, and for how long at most.
 *  Each read re-detects the desktop session and reads the driver's state, so the
 *  wait is bounded: past the bound the dialog stops and offers Check again, and the
 *  view says it is taking longer than expected. */
export const SETUP_POLL_MS = 2000
export const SETUP_POLL_MAX_MS = 120_000

/** Next read of the document, or `false` to stop. Only the states the backend
 *  moves on its own are re-read. `since` is when the current wait began (the
 *  last user action or state change), so a Check again starts a fresh window. */
export function setupPollInterval(
  state: ComputerUseSetupState | undefined,
  since: number,
  now: number,
): number | false {
  if (state === undefined || !MOVING_STATES.has(state)) return false
  if (now - since >= SETUP_POLL_MAX_MS) return false
  return SETUP_POLL_MS
}

/** True once a moving state has outlasted its bound: the view swaps its
 *  spinner for "taking longer than expected" and a Check again button, the
 *  same moment the polling stops. */
export function waitExpired(state: ComputerUseSetupState | undefined, since: number, now: number): boolean {
  if (state === undefined || !MOVING_STATES.has(state)) return false
  return now - since >= SETUP_POLL_MAX_MS
}

/** Private desktop states the gateway leaves on its own: a start ends running or
 *  failed, and a stuck desktop clears once the programs it could not stop end. */
const PRIVATE_MOVING_STATES = new Set<string>(['starting', 'stuck'])

export function privateDesktopMoving(doc: ComputerUseSetupDoc | undefined): boolean {
  const state = doc?.private_desktop?.state
  return state !== undefined && PRIVATE_MOVING_STATES.has(state)
}

/** Whether a start of the private desktop is running. Until it ends, the card's switch
 *  is the only control that acts on it: a check or a second Start would race it. */
export function privateDesktopStarting(doc: ComputerUseSetupDoc | undefined): boolean {
  return doc?.private_desktop?.state === 'starting'
}

/** The state whose poll and bound a view waits on: the document's own, or
 *  `validating` while the private desktop moves on its own. */
export function waitingState(doc: ComputerUseSetupDoc | undefined): ComputerUseSetupState | undefined {
  return privateDesktopMoving(doc) ? 'validating' : doc?.state
}

/** The card's poll: only while the private desktop moves on its own, with the
 *  dialog's interval and bound; the dialog polls every other wait. */
export function privateDesktopPollInterval(doc: ComputerUseSetupDoc | undefined, since: number, now: number): number | false {
  return privateDesktopMoving(doc) ? setupPollInterval(waitingState(doc), since, now) : false
}

/** Settings panel readiness summary. */
export type Readiness =
  | 'off'
  | 'ready'
  | 'needs_permission'
  | 'needs_restart'
  | 'needs_setup'
  | 'attention'
  | 'unavailable'

/** The one place the card's status badge is derived. A plain Ready is shown
 *  only when nothing is wrong: the state is `ready` and there is no `problem`. On
 *  the built-in macOS driver that state is a passed check, so no grant reading
 *  in `permissions` (the config payload's out-of-process probe) turns it into
 *  anything else. A missing grant reads Needs permission wherever the dialog
 *  shows its permission step (`grantStep`), and one that waits for Kiro Crew to
 *  start again Needs restart. Otherwise the badge names the
 *  specific short status, so it never sits above a problem. */
export function readinessFor(doc: ComputerUseSetupDoc, permissions: ComputerUsePermissions): Readiness {
  if (doc.state !== 'disabled' && namesRetiredDriver(doc)) return 'attention'
  const step = grantStep(doc, permissions)
  if (step) return step === 'restart' ? 'needs_restart' : 'needs_permission'
  switch (doc.state) {
    case 'disabled':
      return 'off'
    case 'ready':
      return doc.problem ? 'attention' : 'ready'
    case 'unsupported':
      return 'unavailable'
    case 'not_configured':
    case 'validating':
      return 'needs_setup'
    default:
      // An error, an unavailable driver, or a state this page does not know
      // (an older gateway's), which the dialog shows as an error.
      return 'attention'
  }
}

/** The query string the chat affordance uses to open the dialog on arrival. */
export const SETUP_QUERY_PARAM = 'setup'

/** The `permissions.responsible` kinds that name the app holding the grants. A
 *  `self` answer names none: macOS holds Kiro Crew's own program responsible, so
 *  no app takes the grants. */
const HOLDER_KINDS = ['this_app', 'terminal', 'other_app', 'program'] as const
export type HolderKind = (typeof HOLDER_KINDS)[number]

export function isHolderKind(kind: string | undefined): kind is HolderKind {
  return (HOLDER_KINDS as readonly (string | undefined)[]).includes(kind)
}

/** The name of the app macOS holds responsible for the grants, or '' when it
 *  names none. */
export function holderName(responsible: ComputerUseResponsibleApp | undefined): string {
  return isHolderKind(responsible?.kind) ? (responsible?.name ?? '') : ''
}

/** What a permission step asks of the person, from the step and macOS's answer:
 *  - `start_again`: every step of a `self` answer, named or not: macOS then holds
 *    Kiro Crew's own program responsible, so no app can take the grant, and the
 *    program it names is only the live parent (a Python, say), which nobody quits.
 *    The fix is to start Kiro Crew from the desktop app or a terminal that stays
 *    open;
 *  - `reopen`: the restart step on any other answer: quit and reopen the app that
 *    holds the grant, or the app that started Kiro Crew when macOS named none;
 *  - `grant`: switch the grant on in System Settings. */
export type PermissionNeed = 'grant' | 'reopen' | 'start_again'

/** A button a permission step offers. */
export type PermissionAction = 'run_check' | 'open_settings' | 'ask' | 'close'

/** The one label of each action, on the card and in the dialog, so a button is
 *  named for what its click does; `ask` names its grant (`ASK_LABEL`). Literal
 *  keys so the i18n key checker resolves them. */
export const STEP_ACTION_LABEL: Record<Exclude<PermissionAction, 'ask'>, string> = {
  run_check: 'pages.settings.computerUseSetup.verify_action',
  open_settings: 'pages.settings.computerUseSetup.open_settings',
  close: 'pages.settings.computerUseSetup.close',
}

/** The label of the button that has macOS ask, for each grant. */
export const ASK_LABEL: Record<AskableGrant, string> = {
  accessibility: 'pages.settings.computerUseSetup.ask_accessibility',
  screen_recording: 'pages.settings.computerUseSetup.ask_screen_recording',
}

/** One permission step, whole: the dialog renders it, and the card's line under the
 *  first missing grant renders its title, hint, line and grant buttons.
 *  - `title`: the heading's catalog key and its variables;
 *  - `line`: the one line under it: the desktop app's answer to the ask, on a
 *    grant's step once there is one, or what a restart does to open chats;
 *  - `instead`: the catalog key of a visible line for an app that started the desktop
 *    app (`other_app`): the other thing to do, open Kiro Crew directly;
 *  - `hint`: the catalog key of the InfoTip beside the title: why macOS wants the
 *    grant on that app;
 *  - `primary`, `secondary`: the buttons, at most two. */
export interface PermissionStep {
  need: PermissionNeed
  title: { key: string; vars?: Record<string, string> }
  line: 'grant_answer' | 'restart_cost' | null
  instead: string | null
  hint: string | null
  primary: PermissionAction
  secondary: PermissionAction | null
}

/** The heading of each grant step, with and without the app's name. Literal keys
 *  so the i18n key checker resolves them. */
const GRANT_TITLE: Record<'accessibility' | 'screen_recording', { plain: string; named: string }> = {
  accessibility: {
    plain: 'pages.settings.computerUseSetup.permission_title_accessibility',
    named: 'pages.settings.computerUseSetup.permission_title_accessibility_named',
  },
  screen_recording: {
    plain: 'pages.settings.computerUseSetup.permission_title_screen_recording',
    named: 'pages.settings.computerUseSetup.permission_title_screen_recording_named',
  },
}
const REOPEN_TITLE = 'pages.settings.computerUseSetup.permission_title_restart'
const REOPEN_TITLE_NAMED = 'pages.settings.computerUseSetup.permission_title_restart_named'
const START_AGAIN_TITLE = 'pages.settings.computerUseSetup.permission_title_self'
const HOLDER_HINT = 'pages.settings.computerUseSetup.holder_hint'
const HOLDER_HINT_UNKNOWN = 'pages.settings.computerUseSetup.holder_hint_unknown'
const OPEN_DIRECTLY = 'pages.settings.computerUseSetup.open_directly'

/** The one table for a permission step's title, line, hint and buttons, so a
 *  heading never asks for one thing while a button does another. `askOffered` is
 *  `useGrantAsk`'s `offered` for the step's grant; the ask opens the pane too, so with
 *  `checkFailed` (the last check did not pass, `checkFailedKey`) Run check stands
 *  beside it. A step that asks for a restart offers Close
 *  alone: only the person can quit the app, and the status push ends the step once
 *  Kiro Crew started again (`watchScreenRecording`). The desktop app needs no hint,
 *  being Kiro Crew's own. Only an `other_app` answer gets `instead`, and only with
 *  its `app_started_gateway` and `ownsGateway` (this desktop app started the gateway
 *  the window shows, `useGrantAsk`): any other gateway stays when the app here quits,
 *  so opening it directly would not change the holder. Not known is no. */
export function permissionStep(step: GrantStep, responsible: ComputerUseResponsibleApp | undefined, askOffered: boolean, { checkFailed = false, ownsGateway = false }: { checkFailed?: boolean; ownsGateway?: boolean } = {}): PermissionStep {
  if (responsible?.kind === 'self') {
    return { need: 'start_again', title: { key: START_AGAIN_TITLE }, line: 'restart_cost', instead: null, hint: null, primary: 'close', secondary: null }
  }
  const holder = holderName(responsible)
  if (step === 'restart') {
    return holder
      ? { need: 'reopen', title: { key: REOPEN_TITLE_NAMED, vars: { name: holder } }, line: 'restart_cost', instead: null, hint: null, primary: 'close', secondary: null }
      : { need: 'reopen', title: { key: REOPEN_TITLE }, line: 'restart_cost', instead: null, hint: HOLDER_HINT, primary: 'close', secondary: null }
  }
  if (!holder) {
    return { need: 'grant', title: { key: GRANT_TITLE[step].plain }, line: 'grant_answer', instead: null, hint: HOLDER_HINT_UNKNOWN, primary: 'open_settings', secondary: 'run_check' }
  }
  const title = { key: GRANT_TITLE[step].named, vars: { name: holder } }
  const instead = ownsGateway && responsible?.kind === 'other_app' && responsible.app_started_gateway ? OPEN_DIRECTLY : null
  const hint = responsible?.kind === 'this_app' ? null : HOLDER_HINT
  if (askOffered) return { need: 'grant', title, line: 'grant_answer', instead, hint, primary: 'ask', secondary: checkFailed ? 'run_check' : 'open_settings' }
  return { need: 'grant', title, line: 'grant_answer', instead, hint, primary: 'open_settings', secondary: 'run_check' }
}

/** Whether the document's problem is a desktop check that did not pass: one that
 *  failed (`verify_failed`, or `private_desktop_no_apps` on an empty private
 *  desktop), or one that had not ended (`verify_waiting`). Only a new check clears
 *  any of them, so the button for it runs the check; never an older gateway's. */
export function retriesCheck(doc: ComputerUseSetupDoc): boolean {
  if (namesRetiredDriver(doc)) return false
  const code = doc.problem?.code
  return code === 'verify_failed' || code === 'verify_waiting' || code === 'private_desktop_no_apps'
}

/** Whether the built-in macOS driver's desktop check passed for this install: its
 *  Ready. The card then shows no grant reading: the probe runs in a child process,
 *  and macOS can read a grant missing that the gateway holds. */
export function macosCheckPassed(doc: ComputerUseSetupDoc): boolean {
  return doc.platform === 'macos' && doc.driver.kind === 'native' && doc.state === 'ready'
}

/** The i18n key for the one step a desktop check on the built-in macOS driver
 *  that did not pass shows instead of the check's own reason, or null. That reason
 *  is the backend's English for the CLI and the agent (an empty accessibility
 *  tree, a capture that brought no image, a bound that passed); on a Mac a failed
 *  check's fix is the two grants, and a check that had not ended is waiting on a
 *  question macOS shows, so the card's Diagnostics keeps the reason and the notice
 *  says what to do. On Linux the reason names what to fix (a window to open, the
 *  accessibility bus), so it stays the notice. */
export function checkFailedKey(doc: ComputerUseSetupDoc): string | null {
  if (doc.platform !== 'macos' || doc.driver.kind !== 'native' || !retriesCheck(doc)) return null
  return doc.problem?.code === 'verify_waiting'
    ? 'pages.settings.computerUseSetup.verify_waiting_macos'
    : 'pages.settings.computerUseSetup.verify_failed_macos'
}

/** The reason of the document's current problem, for `ErrorNotice`, or null when
 *  nothing is wrong. A macOS check that did not pass uses its localized step
 *  (`checkFailedMessage`, from `checkFailedKey`); otherwise the problem's own
 *  message. The backend's next step (`user_action`) is never added: it is English
 *  for the CLI and the agent, and the view's heading and buttons already say what
 *  to do. On a permission step (`step`, from `grantStep`) `verify_failed` gives
 *  null: while that grant reads missing the step's heading is the fix, and an open
 *  window would not make the check pass. Any other problem there still shows, a check
 *  that found no window (`no_window`) included: the reading can be wrong, and
 *  the check needs a window either way. */
export function problemText(doc: ComputerUseSetupDoc, step: GrantStep | null, checkFailedMessage: string | null = null): string | null {
  const problem = doc.problem
  if (!problem || (step !== null && problem.code === 'verify_failed' && !problem.no_window)) return null
  if (checkFailedMessage && checkFailedKey(doc)) return checkFailedMessage
  return problem.message || null
}
