import { useSyncExternalStore } from 'react'
import type { Terminal } from '@xterm/xterm'
import type { FitAddon } from '@xterm/addon-fit'
import { queryClient } from '../api/queryClient'
import { shellBaseName } from './fenceShell'
import type { Osc52CopyHandle } from '../lib/terminalOsc52'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/**
 * sessionId → shell-ready WebSocket. Each terminal tab owns one entry.
 *
 * This is the EXECUTION tier: a socket lands here only once the backend's
 * `ready` frame says the shell has reached its first prompt, because releasing a
 * whole command line before then can hand it to a login profile still blocked in
 * `read`. Characters the user is TYPING need no such barrier and must not be
 * gated on this map -- see `getTerminalInputWs`.
 */
const registry = new Map<string, WebSocket>()

/** Per-session one-shot shell-ready or failed-handoff listeners. */
interface ReadyListener {
  onReady: () => void
  onFailure?: () => void
}
const readyListeners = new Map<string, Set<ReadyListener>>()

let _enabled = false
const enabledListeners = new Set<() => void>()

export function setTerminalEnabledFlag(v: boolean) {
  _enabled = v
  for (const cb of enabledListeners) cb()
}
export function isTerminalEnabled(): boolean { return _enabled }

function subscribeEnabled(cb: () => void): () => void {
  enabledListeners.add(cb)
  return () => { enabledListeners.delete(cb) }
}
function getEnabledSnapshot(): boolean { return _enabled }

export function useTerminalEnabled(): boolean {
  return useSyncExternalStore(subscribeEnabled, getEnabledSnapshot)
}

/* ── Per-session terminal title (live "what's running" / cwd basename) ── */
const titles = new Map<string, string>()
const titleListeners = new Map<string, Set<() => void>>()

/* ── Per-session live cwd (full path, pushed by the backend title poller).
 * Read imperatively at hand-off time (Send to chat), so a plain map with no
 * subscription machinery is enough. */
const cwds = new Map<string, string>()

/** Live current working directory of a session's shell, if the backend has
 *  reported one. Falls back to undefined (callers use the spawn cwd). */
export function getTerminalCwd(sessionId: string): string | undefined {
  return cwds.get(sessionId)
}

/* ── Per-session launched shell (absolute path, reported by the backend in the
 * `ready` frame). The client mints session ids and opens the socket without
 * asking what will be spawned, so this is the only place it learns which shell
 * will interpret the bytes it writes. Read imperatively at hand-off time, same
 * as `cwds`. */
const shells = new Map<string, string>()
/* ── Per-session map of fence-nameable shell name -> ABSOLUTE path, as the
 * backend resolved it on this host. A snippet handed to another shell must name
 * an absolute path: a bare name would be resolved again in the terminal's
 * project cwd, where a relative PATH entry could supply a planted binary. */
const fenceShells = new Map<string, Record<string, string>>()

/** Absolute path of the shell a session actually launched, if the backend has
 *  reported one. Undefined until the `ready` frame arrives, and on a gateway
 *  that does not report it -- callers must treat undefined as "unknown" and
 *  not guess. */
export function getTerminalShell(sessionId: string): string | undefined {
  return shells.get(sessionId)
}

/** Fence-nameable shells the backend resolved on this host, name -> absolute
 *  path. Empty until the `ready` frame arrives, and on a gateway that does not
 *  report them -- a shell missing from this map is one the caller must not try
 *  to invoke. */
export function getTerminalFenceShells(sessionId: string): Record<string, string> {
  return fenceShells.get(sessionId) ?? {}
}

function setSessionTitle(sessionId: string, title: string) {
  if (titles.get(sessionId) === title) return
  titles.set(sessionId, title)
  const ls = titleListeners.get(sessionId)
  if (ls) for (const cb of ls) cb()
}

/** A session's live terminal title right now, for code outside render. */
export function getTerminalTitle(sessionId: string): string | undefined {
  return titles.get(sessionId)
}

/** React hook: a session's live terminal title (undefined until the first
 *  title frame arrives — callers fall back to the tab's default cwd title). */
export function useTerminalTitle(sessionId: string): string | undefined {
  return useSyncExternalStore(
    (cb) => {
      let s = titleListeners.get(sessionId)
      if (!s) { s = new Set(); titleListeners.set(sessionId, s) }
      s.add(cb)
      return () => { s?.delete(cb) }
    },
    () => titles.get(sessionId),
    () => undefined,
  )
}

export function registerTerminalWs(sessionId: string, ws: WebSocket) {
  registry.set(sessionId, ws)
  const ls = readyListeners.get(sessionId)
  if (ls) {
    readyListeners.delete(sessionId)
    for (const listener of ls) listener.onReady()
  }
}

export function unregisterTerminalWs(sessionId: string) {
  registry.delete(sessionId)
}

export function getTerminalWs(sessionId: string): WebSocket | null {
  const ws = registry.get(sessionId)
  return ws && ws.readyState === WebSocket.OPEN ? ws : null
}

/** A shell that exited on its own, as the server reported it. `status` is null
 *  when the exit code is unavailable. */
export interface TerminalExit { status: number | null }

/** Listeners for a shell that exited on its own. This module owns sockets, not
 *  tabs, so tab owners subscribe and decide what closing means. */
const exitListeners = new Set<(sessionId: string, exit: TerminalExit) => void>()

/** Subscribe to shell exits. Returns an unsubscribe function. */
export function onTerminalExit(
  cb: (sessionId: string, exit: TerminalExit) => void,
): () => void {
  exitListeners.add(cb)
  return () => { exitListeners.delete(cb) }
}

/**
 * Settle once the shell is ready, startup reports an error, or its local connection
 * is released. Known ready/refused outcomes fire immediately. Failure consumes
 * the ready listener even without an onFailure callback, so a later manual retry
 * cannot run an old command.
 * Returns an unsubscribe fn (no-op once it fires).
 */
export function onTerminalReady(
  sessionId: string,
  onReady: () => void,
  onFailure?: () => void,
): () => void {
  const known = conns.get(sessionId)
  if (known?.invalidCwd || known?.wrongMachine || known?.atLimit || known?.disabledByConfig) { onFailure?.(); return () => {} }
  if (getTerminalWs(sessionId)) { onReady(); return () => {} }
  let set = readyListeners.get(sessionId)
  if (!set) { set = new Set(); readyListeners.set(sessionId, set) }
  const listener = { onReady, onFailure }
  set.add(listener)
  return () => { set?.delete(listener) }
}

/** Whether a session's shell submits a line on CR rather than LF. Under ConPTY a
 *  bare LF reaches the console as Ctrl+Enter, which PSReadLine binds to
 *  InsertLineAbove: a multi-line snippet lands in reverse order and is never
 *  submitted. CR is the Enter key. Only PowerShell is matched: an unknown shell
 *  keeps LF, today's behavior. */
function submitsWithEnter(sessionId: string): boolean {
  const shell = shells.get(sessionId)
  if (!shell) return false
  const name = shellBaseName(shell)
  return name === 'powershell' || name === 'pwsh'
}

/**
 * Send a line of code to a specific terminal session. Returns false if that
 * session has no open shell-ready socket. Commands confirmed verbatim can
 * preserve trailing whitespace and an existing line terminator: trimming an
 * escaped space changes shell syntax; an extra newline can answer a prompt.
 */
export function sendToTerminalSession(
  sessionId: string, code: string, options?: { preserveTrailingWhitespace?: boolean },
): boolean {
  const ws = getTerminalWs(sessionId)
  if (!ws) return false
  try {
    const input = options?.preserveTrailingWhitespace
      ? code + (/[\r\n]$/.test(code) ? '' : '\n')
      : code.trimEnd() + '\n'
    // The line bypasses xterm's onData, so close the OSC 52 copy window here:
    // the command's output must not be able to replace the clipboard.
    conns.get(sessionId)?.osc52?.closeWindow()
    ws.send(new TextEncoder().encode(submitsWithEnter(sessionId) ? input.replace(/\r?\n/g, '\r') : input))
    return true
  } catch {
    return false
  }
}

/**
 * Send raw bytes to a terminal session WITHOUT appending a newline — used by
 * inline path completion to type an accepted suggestion into the shell's line
 * editor. Returns false if that session has no open socket.
 *
 * Uses the TYPING tier, so it works on a session whose readiness hook a login
 * profile replaced (#7657). Newline-terminated dispatch keeps using the
 * ready-gated tier; see `getTerminalInputWs` for why the two differ.
 */
export function sendRawToTerminalSession(sessionId: string, data: string): boolean {
  // Submitting a line is the one thing this tier must be unable to do, since
  // that is what lets it type before `ready`: a carriage return or newline
  // reaching a profile still blocked in `read` is the exact loss the barrier
  // exists to prevent. Callers already refuse a filesystem name holding either
  // one (`isSafeName`), so this is the tier's own invariant, not a filter -- a
  // future caller that loses that check fails closed here instead of executing
  // something.
  if (/[\r\n]/.test(data)) return false
  const ws = getTerminalInputWs(sessionId)
  if (!ws) return false
  try {
    ws.send(new TextEncoder().encode(data))
    return true
  } catch {
    return false
  }
}

/* ── Persistent per-session connection manager ──
 * The WebSocket lives here (module scope), NOT in the TerminalView component,
 * so unmounting the terminal tab (activity-bar close, tab switch, chat switch,
 * route change) does NOT close the socket. The connection is created once per
 * session and torn down on explicit tab close or local ownership release to a
 * popout (disposeTerminalConnection). Genuine socket drops
 * (reload/network/server) reconnect with backoff; the backend keeps the PTY
 * alive for the orphan-reaper window so a reconnect re-attaches. */

const MAX_RETRIES = 10
const BASE_DELAY_MS = 1000
const MAX_DELAY_MS = 30_000
// Paired with the terminal handler: the shell is gone, so do not redial.
const TERMINAL_WS_CLOSE_SHELL_EXITED = 4001

/** Coarse connection state a session's terminal view can render. */
export type TerminalConnStatus = 'connected' | 'reconnecting' | 'disconnected'

interface Conn {
  term: Terminal
  fit: FitAddon
  cwd?: string | null
  remoteSlot?: string
  chatSlot?: string
  /** The terminal's OSC 52 copy handling, suspended while a socket replays saved output. */
  osc52?: Pick<Osc52CopyHandle, 'suspend' | 'resume' | 'closeWindow' | 'closeWindowFor'>
  ws: WebSocket | null
  disposed: boolean
  retries: number
  reconnectTimer?: ReturnType<typeof setTimeout>
  status: TerminalConnStatus
  /** A rejected open parks until the user explicitly retries. */
  invalidCwd: boolean
  /** The gateway refused to open this shell on that machine (`terminal_wrong_machine`):
   *  the chat runs elsewhere. */
  wrongMachine?: boolean
  /** The gateway already runs its most terminals (`terminal_max_sessions`):
   *  parks until the user closes one and retries. */
  atLimit?: boolean
  /** Consecutive `terminal_placement_unavailable` refusals. The refused socket
   *  still opens (so `onopen` would reset `retries`); this carries the backoff
   *  across them until a shell is ready. */
  placementRefusals?: number
  /**
   * Set when the user clicked "Reconnect" and cleared the moment the socket
   * next resolves (connected) or the redial chain gives up (disconnected). It
   * scopes the "Reconnecting…" banner to a user-initiated attempt: ordinary
   * automatic redials (transient tab-hide/visibility blips) leave it false and
   * stay bannerless, preserving the deliberate anti-flicker behaviour.
   */
  manualRetry: boolean
  /**
   * Set when the server told this socket that a newer connection now owns the
   * PTY (`error` frame with `code: 'displaced'`). The close that follows is
   * deliberate, not a drop: automatic redial would take the terminal straight
   * back and two open windows would displace each other forever. The session
   * parks in 'disconnected' until the user clicks Reconnect (a manual retry
   * clears the flag); the online/visibility revive listeners leave it alone.
   */
  displaced: boolean
  /**
   * The gateway refused the dial with `terminal_disabled`: the terminal is
   * turned off by configuration (`dashboard.terminal.enabled`) or by policy.
   * The redial chain stops; the mark clears when the enabled flag returns to
   * true (every parked tab redials) or on a manual Reconnect.
   */
  disabledByConfig: boolean
  /** Set by `dropTerminalDataForThisKey` until the key event being dispatched is handled. */
  dropData?: boolean
  /** Set when early input past EARLY_INPUT_CAP was dropped, until the pane's notice is dismissed. */
  inputCapped?: boolean
  /** Set once its first dial has settled (opened, or closed before opening);
   *  until then typed input is held in `earlyInput`. */
  opened?: boolean
}
const conns = new Map<string, Conn>()

/* ── "Some connection is parked on a `terminal_disabled` refusal" ──
 * Published for the popout window, which draws the off notice from the
 * enabled query and this Boolean, never from the registry flag's default. */
let disabledAny = false
const disabledAnyListeners = new Set<() => void>()
function notifyDisabledAny() {
  let next = false
  for (const c of conns.values()) if (c.disabledByConfig) { next = true; break }
  if (next === disabledAny) return
  disabledAny = next
  for (const cb of disabledAnyListeners) cb()
}

/** React hook: whether any managed connection is parked because the gateway
 *  said the terminal is turned off by configuration. */
export function useAnyTerminalDisabledByConfig(): boolean {
  return useSyncExternalStore(
    (cb) => { disabledAnyListeners.add(cb); return () => { disabledAnyListeners.delete(cb) } },
    () => disabledAny,
    () => false,
  )
}

// The owner turned the switch on, or a refetch answered `enabled: true`: every
// tab parked on a `terminal_disabled` refusal redials by itself.
subscribeEnabled(() => {
  if (!_enabled) return
  for (const [id, c] of conns) {
    if (!c.disabledByConfig) continue
    c.disabledByConfig = false
    c.retries = 0
    notifyStatus(id)
    retryTerminalConnection(id, false)
  }
  notifyDisabledAny()
})

/**
 * Input typed before a session's first dial settled, in typed order: keys as
 * the bytes xterm would send (an Enter runs the line, as it would have), and
 * pastes, which go through `term.paste` so the shell's bracketed paste applies.
 * From the stand-in fields shown while the terminal loads or is held, and from
 * xterm itself. Kept per session id, because the loading stand-in takes keys
 * before the connection exists. Capped; dropped if the first dial fails.
 */
interface EarlyInput {
  segs: { data: string; paste: boolean }[]
  size: number
  /** Set when input past EARLY_INPUT_CAP was dropped; the terminal says so on flush. */
  capped?: boolean
  /** While a held paste waits for bracketed paste: since when, and the poll. */
  since?: number
  wait?: ReturnType<typeof setInterval>
}
const earlyInput = new Map<string, EarlyInput>()
/** More than anyone types or pastes into a terminal that is still loading, in UTF-8 bytes. */
export const EARLY_INPUT_CAP = 64 * 1024
/** Longest a held paste waits for the shell to turn bracketed paste on. */
const EARLY_PASTE_WAIT_MS = 3000

/** UTF-8 length of one code point. */
const utf8Len = (cp: number): number => (cp < 0x80 ? 1 : cp < 0x800 ? 2 : cp < 0x10000 ? 3 : 4)

/** The longest prefix of `data` that fits in `room` UTF-8 bytes, cut only between code points. */
function fitUtf8(data: string, room: number): { text: string; bytes: number } {
  let bytes = 0
  let end = 0
  for (const ch of data) {
    const n = utf8Len(ch.codePointAt(0) ?? 0)
    if (bytes + n > room) break
    bytes += n
    end += ch.length
  }
  return { text: data.slice(0, end), bytes }
}

function holdEarly(sessionId: string, data: string, paste: boolean): void {
  let e = earlyInput.get(sessionId)
  if (!e) { e = { segs: [], size: 0 }; earlyInput.set(sessionId, e) }
  const { text: kept, bytes } = fitUtf8(data, EARLY_INPUT_CAP - e.size)
  if (kept.length < data.length) e.capped = true
  if (!kept) return
  e.size += bytes
  const last = e.segs[e.segs.length - 1]
  if (last && !last.paste && !paste) last.data += kept
  else e.segs.push({ data: kept, paste })
}

function dropEarly(sessionId: string): void {
  clearInterval(earlyInput.get(sessionId)?.wait)
  earlyInput.delete(sessionId)
}

/**
 * Send held input in order on an open socket. A paste waits until the shell has
 * turned bracketed paste on (its prompt does), so a pasted newline does not run
 * a line; past EARLY_PASTE_WAIT_MS it goes with its newlines removed. Input
 * typed meanwhile queues behind it, keeping the order.
 */
function flushEarly(sessionId: string, c: Conn): void {
  const e = earlyInput.get(sessionId)
  if (!e) return
  if (c.ws?.readyState !== WebSocket.OPEN) { dropEarly(sessionId); return }
  clearInterval(e.wait)
  earlyInput.delete(sessionId) // so the sends below go straight to the socket
  if (e.capped) {
    // The pane says so (useTerminalInputCapped): a line written into xterm
    // would scroll away under the echo of the input that was kept.
    e.capped = false
    c.inputCapped = true
    notifyStatus(sessionId)
  }
  const waitedOut = e.since !== undefined && Date.now() - e.since >= EARLY_PASTE_WAIT_MS
  while (e.segs.length) {
    const seg = e.segs[0]
    if (seg.paste && !c.term.modes?.bracketedPasteMode && !waitedOut) {
      earlyInput.set(sessionId, e)
      e.since ??= Date.now()
      e.wait = setInterval(() => flushEarly(sessionId, c), 50)
      return
    }
    e.segs.shift()
    if (!seg.paste) c.ws?.send(new TextEncoder().encode(seg.data))
    else pasteKeepingCtrlLatch(c.term, c.term.modes?.bracketedPasteMode ? seg.data : seg.data.replace(/[\r\n]/g, ''))
  }
}

function sendOrHold(sessionId: string, data: string, paste: boolean): void {
  const c = conns.get(sessionId)
  const held = earlyInput.has(sessionId)
  if (!held && c?.ws?.readyState === WebSocket.OPEN) {
    if (!paste) { c.ws.send(new TextEncoder().encode(data)); return }
    if (c.term.modes?.bracketedPasteMode) { c.term.paste(data); return }
    // Open, but the shell has not turned bracketed paste on yet: wait for it.
    holdEarly(sessionId, data, paste)
    flushEarly(sessionId, c)
    return
  }
  if (c?.opened && !held) return // a dropped or parked socket: input goes nowhere, as before
  holdEarly(sessionId, data, paste)
}

/** Whether input for this session still goes through the early-input buffer
 *  (its first dial has not settled, or held input is still waiting). */
export function takesEarlyInput(sessionId: string): boolean {
  return !conns.get(sessionId)?.opened || earlyInput.has(sessionId)
}

/** Send hand-typed key bytes to the shell now, or hold them until the first dial settles. */
export function typeIntoTerminal(sessionId: string, data: string): void {
  sendOrHold(sessionId, data, false)
}

/** Paste `text` into the shell (bracketed when the shell asks), now or once the first dial settles. */
export function pasteIntoTerminal(sessionId: string, text: string): void {
  sendOrHold(sessionId, text, true)
}

/**
 * Drop what xterm sends to the shell while it handles the key event being dispatched now; the
 * flag clears when this task's microtasks run, before any later event or timer.
 */
export function dropTerminalDataForThisKey(sessionId: string): void {
  const c = conns.get(sessionId)
  if (!c) return
  c.dropData = true
  queueMicrotask(() => { c.dropData = false })
}

/** The touch key bar's sticky Ctrl, per terminal: what to call once the latch is spent. */
const ctrlLatches = new WeakMap<Terminal, () => void>()

/**
 * Latch Ctrl for the next character typed into `term`, or cancel it with null.
 * It is applied on the data path because a touch keyboard types through input
 * and composition events, which carry no Ctrl.
 */
export function latchTerminalCtrl(term: Terminal, onUsed: (() => void) | null): void {
  if (onUsed) ctrlLatches.set(term, onUsed)
  else ctrlLatches.delete(term)
}

/** One character typed while Ctrl is latched goes out as its control code and
 *  spends the latch. Longer data (a multi-character paste, a predicted word, an
 *  escape sequence such as xterm's own replies) passes untouched and keeps it. */
function applyCtrlLatch(term: Terminal, data: string): string {
  const onUsed = ctrlLatches.get(term)
  if (!onUsed || [...data].length !== 1) return data
  ctrlLatches.delete(term)
  onUsed()
  const code = data.charCodeAt(0)
  if (code >= 0x61 && code <= 0x7a) return String.fromCharCode(code - 0x60) // a-z
  if (code >= 0x40 && code <= 0x5f) return String.fromCharCode(code - 0x40) // @, A-Z, [ \ ] ^ _
  if (code === 0x20) return '\x00' // space, as xterm's Ctrl+Space
  return data
}

/** A paste this registry sends is text, never a chord: the latch sits it out and stays for the next key. */
function pasteKeepingCtrlLatch(term: Terminal, text: string): void {
  const onUsed = ctrlLatches.get(term)
  ctrlLatches.delete(term)
  try { term.paste(text) } finally { if (onUsed) ctrlLatches.set(term, onUsed) }
}

/**
 * The session's live socket for TYPING, or null if it has none.
 *
 * Terminal input arrives in two tiers whose safety needs are not the same, and
 * the `ready` frame bounds only one of them:
 *
 * - EXECUTION (`getTerminalWs`) -- a whole newline-terminated line released on
 *   the user's behalf. It waits for `ready`, because a line submitted while a
 *   login profile is still blocked in `read` is consumed by that `read`:
 *   executed never, reported sent.
 * - TYPING (this) -- characters put into the shell's line editor, submitting
 *   nothing. No barrier applies: a human is watching the screen, and
 *   `term.onData` already writes hand-typed keystrokes to this very socket
 *   without consulting the registry.
 *
 * Serving both from the ready-gated registry is #7657. The `ready` frame rides
 * an inherited `PROMPT_COMMAND` hook; a login profile that ASSIGNS that variable
 * replaces the hook, so the frame never arrives for the life of that session,
 * and inline path completion went dead there while the same characters typed by
 * hand still reached the shell.
 *
 * Either map may hold the socket: `connect` owns it, and `registry` is the
 * subset that has also cleared the execution barrier (the same object, in the
 * connection manager's path). Ownership is enforced server-side regardless -- the
 * gateway drops input frames from a socket that no longer owns the PTY.
 */
export function getTerminalInputWs(sessionId: string): WebSocket | null {
  for (const ws of [conns.get(sessionId)?.ws, registry.get(sessionId)]) {
    if (ws && ws.readyState === WebSocket.OPEN) return ws
  }
  return null
}

/* ── Per-session connection status, published to the terminal view ──
 * The status lives on the Conn but is surfaced through its own listener set so
 * a view can subscribe with useSyncExternalStore without reaching into the
 * connection manager. 'disconnected' is the terminal state after the retry
 * ceiling is hit; 'reconnecting' covers both the automatic backoff chain and a
 * socket that has not opened yet. */
const statusListeners = new Map<string, Set<() => void>>()

function notifyStatus(sessionId: string) {
  const ls = statusListeners.get(sessionId)
  if (ls) for (const cb of ls) cb()
}

function setConnStatus(sessionId: string, c: Conn, status: TerminalConnStatus) {
  // A resolved outcome ends any user-initiated attempt: 'connected' means the
  // redial succeeded, 'disconnected' means the chain gave up — both return the
  // banner to its non-manual presentation.
  const clearManual = (status === 'connected' || status === 'disconnected') && c.manualRetry
  if (clearManual) c.manualRetry = false
  if (c.status === status) {
    // Status unchanged but the manual flag flipped off: still publish so the
    // "Reconnecting…" banner can retire.
    if (clearManual) notifyStatus(sessionId)
    return
  }
  c.status = status
  notifyStatus(sessionId)
}

/**
 * Mark a session as being under a user-initiated reconnect and publish it, so
 * the view can distinguish a manual retry (banner stays, as "Reconnecting…")
 * from an automatic redial (bannerless). Idempotent notify-wise.
 */
function setManualRetry(sessionId: string, c: Conn) {
  if (c.manualRetry) return
  c.manualRetry = true
  notifyStatus(sessionId)
}

/** Imperative read of whether a session's reconnect was user-initiated. */
function manualRetryActive(sessionId: string): boolean {
  return conns.get(sessionId)?.manualRetry ?? false
}

/**
 * React hook: whether this session's current reconnect attempt was started by
 * the user clicking "Reconnect". Drives the "Reconnecting…" banner, which is
 * deliberately NOT shown for ordinary automatic redials.
 */
export function useTerminalManualRetry(sessionId: string): boolean {
  return useSyncExternalStore(
    (cb) => {
      let s = statusListeners.get(sessionId)
      if (!s) { s = new Set(); statusListeners.set(sessionId, s) }
      s.add(cb)
      return () => { s?.delete(cb) }
    },
    () => manualRetryActive(sessionId),
    () => false,
  )
}

/**
 * React hook: whether this session is parked because a newer window took the
 * terminal (server `error` frame with `code: 'displaced'`). Lets the banner
 * say so instead of rendering the generic network-failure copy. Publishes on
 * the same listener set as the status, since it only ever changes alongside a
 * status transition (the displaced close, or the manual Reconnect that clears it).
 */
export function useTerminalDisplaced(sessionId: string): boolean {
  return useSyncExternalStore(
    (cb) => {
      let s = statusListeners.get(sessionId)
      if (!s) { s = new Set(); statusListeners.set(sessionId, s) }
      s.add(cb)
      return () => { s?.delete(cb) }
    },
    () => conns.get(sessionId)?.displaced ?? false,
    () => false,
  )
}

/** React hook: whether this session is parked because the gateway said the
 *  terminal is turned off by configuration (`dashboard.terminal.enabled`).
 *  Same listener set as the status: it only changes alongside a status transition. */
export function useTerminalDisabledByConfig(sessionId: string): boolean {
  return useSyncExternalStore(
    (cb) => {
      let s = statusListeners.get(sessionId)
      if (!s) { s = new Set(); statusListeners.set(sessionId, s) }
      s.add(cb)
      return () => { s?.delete(cb) }
    },
    () => conns.get(sessionId)?.disabledByConfig ?? false,
    () => false,
  )
}

/** React hook: a session's live connection status. Undefined until a
 *  connection is managed for the session. */
export function useTerminalConnStatus(sessionId: string): TerminalConnStatus | undefined {
  return useSyncExternalStore(
    (cb) => {
      let s = statusListeners.get(sessionId)
      if (!s) { s = new Set(); statusListeners.set(sessionId, s) }
      s.add(cb)
      return () => { s?.delete(cb) }
    },
    () => conns.get(sessionId)?.status,
    () => undefined,
  )
}

/** Whether the gateway refused to open this shell on its machine, published with the status. */
export function useTerminalWrongMachine(sessionId: string): boolean {
  return useSyncExternalStore(
    (cb) => {
      let s = statusListeners.get(sessionId)
      if (!s) { s = new Set(); statusListeners.set(sessionId, s) }
      s.add(cb)
      return () => { s?.delete(cb) }
    },
    () => conns.get(sessionId)?.wrongMachine ?? false,
    () => false,
  )
}

/** Whether the gateway refused this shell at its terminal ceiling. */
export function isTerminalAtLimit(sessionId: string): boolean {
  return conns.get(sessionId)?.atLimit ?? false
}

/** Whether input typed before the socket opened went past EARLY_INPUT_CAP and was cut. */
export function useTerminalInputCapped(sessionId: string): boolean {
  return useSyncExternalStore(
    (cb) => {
      let s = statusListeners.get(sessionId)
      if (!s) { s = new Set(); statusListeners.set(sessionId, s) }
      s.add(cb)
      return () => { s?.delete(cb) }
    },
    () => conns.get(sessionId)?.inputCapped ?? false,
    () => false,
  )
}

/** Close the pane's "input was cut" notice. */
export function dismissTerminalInputCapped(sessionId: string): void {
  const c = conns.get(sessionId)
  if (!c?.inputCapped) return
  c.inputCapped = false
  notifyStatus(sessionId)
}

/** Whether the gateway refused this shell at its terminal ceiling, published with the status. */
export function useTerminalAtLimit(sessionId: string): boolean {
  return useSyncExternalStore(
    (cb) => {
      let s = statusListeners.get(sessionId)
      if (!s) { s = new Set(); statusListeners.set(sessionId, s) }
      s.add(cb)
      return () => { s?.delete(cb) }
    },
    () => conns.get(sessionId)?.atLimit ?? false,
    () => false,
  )
}

/** Whether the requested cwd was rejected, published with the connection status. */
export function useTerminalInvalidCwd(sessionId: string): boolean {
  return useSyncExternalStore(
    (cb) => {
      let s = statusListeners.get(sessionId)
      if (!s) { s = new Set(); statusListeners.set(sessionId, s) }
      s.add(cb)
      return () => { s?.delete(cb) }
    },
    () => conns.get(sessionId)?.invalidCwd ?? false,
    () => false,
  )
}

/**
 * Re-arm and immediately redial a session's connection: clears the retry
 * ceiling and any pending backoff timer, then dials at once. Used by the
 * manual "Reconnect" button and by the network/visibility revive listeners.
 * No-op for a disposed, unmanaged, or already-live (OPEN/CONNECTING) socket.
 *
 * `manual` marks a user-initiated retry so the view keeps the banner visible
 * as "Reconnecting…"; the automatic revive listeners pass false so transient
 * redials stay bannerless.
 */
export function retryTerminalConnection(sessionId: string, manual = true, cwd?: string): void {
  const c = conns.get(sessionId)
  if (!c || c.disposed) return
  // Only the user re-arms a deliberate handoff or a rejected cwd. Automatic
  // revives must neither displace another window nor retry an unchanged path.
  if (c.displaced || c.invalidCwd || c.wrongMachine || c.atLimit || c.disabledByConfig) {
    if (!manual) return
    // Only explicit recovery from a refused directory can change the target.
    // An empty override asks the server to use its terminal starting directory.
    if (c.invalidCwd && cwd !== undefined) c.cwd = cwd
    c.displaced = false
    c.invalidCwd = false
    c.wrongMachine = false
    c.atLimit = false
    c.disabledByConfig = false
    notifyStatus(sessionId)
    notifyDisabledAny()
  }
  if (manual) setManualRetry(sessionId, c)
  const rs = c.ws?.readyState
  if (rs === WebSocket.OPEN || rs === WebSocket.CONNECTING) return
  if (rs === WebSocket.CLOSING) {
    // The socket's own onclose is imminent and will schedule a redial. Dialing
    // here too would race it into two competing PTY attachments (each reset()
    // + scrollback replay corrupting the display). Reset the budget so that
    // onclose redials promptly even if the chain was exhausted, and let it own
    // the dial.
    c.retries = 0
    c.placementRefusals = 0
    return
  }
  c.retries = 0
  c.placementRefusals = 0
  clearTimeout(c.reconnectTimer)
  c.reconnectTimer = undefined
  connect(sessionId, c)
}

/**
 * Revive every managed session whose socket is not currently OPEN/CONNECTING.
 * Registered once at module load against the events that signal a stalled
 * backoff chain can make progress again: the tab regaining network ('online')
 * and a backgrounded tab returning to the foreground ('visibilitychange' →
 * visible), where mobile browsers freeze setTimeout so the backoff chain can
 * silently stall or exhaust while hidden.
 */
function reviveAllConnections() {
  for (const [sessionId] of conns) retryTerminalConnection(sessionId, false)
}

if (typeof window !== 'undefined') {
  window.addEventListener('online', reviveAllConnections)
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') reviveAllConnections()
  })
}

function connect(sessionId: string, c: Conn) {
  if (c.disposed || c.invalidCwd || c.wrongMachine || c.atLimit || c.disabledByConfig) return
  if (c.retries >= MAX_RETRIES) {
    // Backoff exhausted: no further dial will happen until a revive event
    // (online / tab foreground) or a manual Reconnect re-arms it. This is the
    // one place dialing truly stops, so it owns the terminal 'disconnected'
    // state — an earlier onclose still has a redial pending.
    setConnStatus(sessionId, c, 'disconnected')
    return
  }
  setConnStatus(sessionId, c, 'reconnecting')
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:'
  // A remote shell is resolved by the gateway from the chat slot; the local cwd
  // does not apply, and the gateway refuses rather than falling back to local.
  // A local shell opened for a chat names that chat, so the gateway can refuse
  // it when the chat runs on a remote environment.
  const query: Record<string, string> = c.remoteSlot
    ? { remote_slot: c.remoteSlot }
    : { ...(c.cwd ? { cwd: c.cwd } : {}), ...(c.chatSlot ? { slot: c.chatSlot } : {}) }
  // `+` is how URLSearchParams spells a space; a literal `+` is already `%2B`.
  const encoded = new URLSearchParams(query).toString().replace(/\+/g, '%20')
  const qs = encoded ? `?${encoded}` : ''
  const ws = new WebSocket(`${proto}//${location.host}/api/ws/terminal/${sessionId}${qs}`)
  ws.binaryType = 'arraybuffer'
  c.ws = ws

  ws.onopen = () => {
    c.retries = 0
    setConnStatus(sessionId, c, 'connected')
    // Copies stay off until xterm finishes parsing the output before `replayed`.
    c.osc52?.suspend()
    // The server upgrades the socket before it spawns a fresh login shell.
    // Registration waits for its explicit ready frame so automated command
    // batches cannot land while shell startup still owns the terminal.
    // Only fit when the terminal is actually laid out. A reconnect can fire
    // while this tab is hidden (display:none), where fit() measures 0×0 and
    // would ship bogus cols/rows to the PTY. When the tab becomes visible,
    // doRefit -> term.onResize sends the correct dimensions.
    if (c.term.element?.offsetParent) {
      c.fit.fit()
      ws.send(JSON.stringify({ type: 'resize', cols: c.term.cols, rows: c.term.rows }))
    }
    // Before any key typed from now on: xterm sends those straight to this socket.
    c.opened = true
    flushEarly(sessionId, c)
  }

  // The server replays this session's scrollback on (re)connect, so the cached
  // term's retained screen is reset first. A refusal over the upgraded socket
  // sends only an error frame and no replay, so it leaves the screen as it was.
  let attached = false
  const attach = () => { if (!attached) { attached = true; c.term.reset() } }
  ws.onmessage = (ev) => {
    if (ev.data instanceof ArrayBuffer) { attach(); c.term.write(new Uint8Array(ev.data)); return }
    if (typeof ev.data === 'string') {
      try {
        const m = JSON.parse(ev.data)
        if (m?.type !== 'error') attach()
        if (m && m.type === 'exit') {
          handleShellExit(sessionId, c, { status: typeof m.status === 'number' ? m.status : null })
          return
        }
        if (m && m.type === 'ready' && !c.invalidCwd) {
          c.placementRefusals = 0
          // Record the shell BEFORE registering: registerTerminalWs drains the
          // ready listeners synchronously, and Run-in-terminal's listener reads
          // the shell to decide how to hand over the snippet.
          if (typeof m.shell === 'string' && m.shell) shells.set(sessionId, m.shell)
          if (m.fence_shells && typeof m.fence_shells === 'object') {
            fenceShells.set(sessionId, m.fence_shells as Record<string, string>)
          }
          registerTerminalWs(sessionId, ws)
        }
        if (m && m.type === 'size' && typeof m.cols === 'number' && typeof m.rows === 'number'
          && !c.term.element?.offsetParent) {
          // The replay that follows was drawn for the PTY's size. A tab that is
          // still opening or hidden cannot fit, so it would parse the replay at
          // its current size (80x24 on a fresh page); the later fit then matches
          // the PTY, no SIGWINCH reaches the shell, and nothing redraws the
          // reflowed screen.
          c.term.resize(m.cols, m.rows)
        }
        if (m && m.type === 'replayed') {
          // The server marks the replay boundary independently of shell readiness.
          // xterm runs this callback once preceding output is parsed, so copies
          // resume only past the replay, and only for the socket still in use.
          const osc52 = c.osc52
          if (osc52 && c.ws === ws) {
            c.term.write('', () => { if (c.ws === ws) osc52.resume() })
          }
        }
        if (m && m.type === 'title' && typeof m.text === 'string') setSessionTitle(sessionId, m.text)
        if (m && m.type === 'cwd' && typeof m.path === 'string') cwds.set(sessionId, m.path)
        if (m && m.type === 'error' && m.code === 'displaced') c.displaced = true
        if (m && m.type === 'error' && m.code === 'terminal_placement_unavailable') {
          // Redial (Coder or the chat may be back soon), but back off: the
          // refused socket opened, which reset `retries` to zero.
          c.placementRefusals = (c.placementRefusals ?? 0) + 1
          c.retries = c.placementRefusals - 1
        }
        if (m && m.type === 'error' && (m.code === 'terminal_invalid_cwd' || m.code === 'terminal_wrong_machine' || m.code === 'terminal_max_sessions' || m.code === 'terminal_disabled')) {
          if (m.code === 'terminal_invalid_cwd') c.invalidCwd = true
          else if (m.code === 'terminal_max_sessions') c.atLimit = true
          else if (m.code === 'terminal_disabled') c.disabledByConfig = true
          else c.wrongMachine = true
          clearTimeout(c.reconnectTimer)
          c.reconnectTimer = undefined
          unregisterTerminalWs(sessionId)
          setConnStatus(sessionId, c, 'disconnected')
          if (m.code === 'terminal_disabled') {
            notifyDisabledAny()
            // The refusal may predate an enable, so the list route rules on the
            // flag; an answer of enabled redials this tab through the mirror. A
            // read already in flight is dropped, since it may predate the refusal.
            void queryClient.cancelQueries({ queryKey: ['terminal-enabled'] })
              .then(() => queryClient.invalidateQueries({ queryKey: ['terminal-enabled'] }))
          }
        }
        if (m && m.type === 'error') {
          // A new socket may recover the terminal, but cannot inherit a command
          // whose startup already failed. This also covers uncoded spawn errors
          // and callers that subscribed without a failure callback.
          const listeners = readyListeners.get(sessionId)
          readyListeners.delete(sessionId)
          if (listeners) for (const listener of listeners) listener.onFailure?.()
        }
      } catch { /* ignore non-JSON control frames */ }
    }
  }

  ws.onclose = (ev) => {
    unregisterTerminalWs(sessionId)
    if (c.disposed) return
    // A first dial that never opened drops what was typed for it: a replay
    // seconds or minutes later, on a redial, would surprise the user.
    if (!c.opened) { c.opened = true; dropEarly(sessionId) }
    if (ev.code === TERMINAL_WS_CLOSE_SHELL_EXITED) {
      // The exit frame can be lost to backpressure; the coded close cannot.
      handleShellExit(sessionId, c, { status: null })
      return
    }
    if (c.displaced || c.invalidCwd || c.wrongMachine || c.atLimit || c.disabledByConfig) {
      // A deliberate handoff, rejected cwd, refused machine, full gateway or turned-off terminal needs an explicit user retry.
      clearTimeout(c.reconnectTimer)
      c.reconnectTimer = undefined
      setConnStatus(sessionId, c, 'disconnected')
      return
    }
    const attempt = c.retries++
    if (attempt >= MAX_RETRIES) {
      // Already past the ceiling (a straggler close after dialing stopped):
      // reflect the terminal state without scheduling another dial.
      setConnStatus(sessionId, c, 'disconnected')
      return
    }
    setConnStatus(sessionId, c, 'reconnecting')
    const delay = Math.min(BASE_DELAY_MS * 2 ** attempt, MAX_DELAY_MS)
    // The scheduled connect() flips to 'disconnected' itself once retries has
    // reached the ceiling, so exhaustion is surfaced even on the last redial.
    c.reconnectTimer = setTimeout(() => connect(sessionId, c), delay + delay * 0.2 * Math.random())
  }

  ws.onerror = () => ws.close()
}

/** Publish one shell exit, whichever protocol signal arrives first, then
 *  release the dead connection. */
function handleShellExit(sessionId: string, c: Conn, exit: TerminalExit): void {
  // Frame and coded close both land here; only the first one acts.
  if (c.disposed) return
  c.disposed = true
  clearTimeout(c.reconnectTimer)
  c.reconnectTimer = undefined
  // Snapshot: a listener may unsubscribe itself while we iterate.
  for (const cb of [...exitListeners]) {
    try { cb(sessionId, exit) } catch { /* one bad listener must not strand the others */ }
  }
  // Release it even when no host had a tab for it, but not a replacement a
  // listener installed under the same id.
  if (conns.get(sessionId) === c) disposeTerminalConnection(sessionId)
}

/**
 * Ensure a persistent WebSocket exists for `sessionId`, wired to the given
 * (cached) xterm instance. Idempotent — safe to call on every TerminalView
 * mount; the socket is created only once and survives subsequent unmounts.
 */
export function ensureTerminalConnection(
  sessionId: string, term: Terminal, fit: FitAddon, cwd?: string | null,
  /** A chat slot whose REMOTE workspace this shell opens in (gateway-side `coder ssh`). */
  remoteSlot?: string,
  /** The chat a LOCAL shell was opened for, so the gateway checks its placement. */
  chatSlot?: string,
  /** The terminal's OSC 52 copy handling, kept off while a reconnect replays saved output. */
  osc52?: Pick<Osc52CopyHandle, 'suspend' | 'resume' | 'closeWindow' | 'closeWindowFor'>,
): void {
  if (conns.has(sessionId)) return
  const c: Conn = { term, fit, cwd, remoteSlot, chatSlot, osc52, ws: null, disposed: false, retries: 0, status: 'reconnecting', invalidCwd: false, manualRetry: false, displaced: false, disabledByConfig: false }
  conns.set(sessionId, c)
  // Wire terminal I/O once (the term is cached for the session's lifetime;
  // its listeners are cleaned up by term.dispose() in destroyTerm).
  term.onData((typed) => {
    // A released connection's listener stays on the cached term; the live one handles input.
    if (c.dropData || c.disposed) return
    const data = applyCtrlLatch(term, typed)
    // The OSC 52 copy guard saw the letter, not the control code the shell gets.
    if (data !== typed) c.osc52?.closeWindowFor(data)
    if (c.ws?.readyState === WebSocket.OPEN || !c.opened) {
      typeIntoTerminal(sessionId, data)
      return
    }
    // A parked terminal has no socket, so its keystrokes go nowhere. A bare
    // Enter typed into it is the keyboard form of "Use terminal here": the
    // focused pane asks for the shell back. The Enter itself is not replayed
    // into the reattached PTY, so it cannot run whatever the other window left
    // on the prompt. Other keys stay dropped, so stray typing never steals it.
    if (data === '\r' && c.displaced && c.status === 'disconnected') {
      retryTerminalConnection(sessionId)
    }
  })
  term.onResize(({ cols, rows }) => {
    if (c.ws?.readyState === WebSocket.OPEN) c.ws.send(JSON.stringify({ type: 'resize', cols, rows }))
  })
  connect(sessionId, c)
}

/** Release a session's local connection on tab close or transfer to a popout. */
export function disposeTerminalConnection(sessionId: string): void {
  // A waiter can precede the connection. Consume it before teardown, then
  // report failure after cleanup so a callback can safely start a fresh wait.
  const listeners = readyListeners.get(sessionId)
  readyListeners.delete(sessionId)
  dropEarly(sessionId)
  const c = conns.get(sessionId)
  if (c) {
    c.disposed = true
    clearTimeout(c.reconnectTimer)
    if (c.ws) { c.ws.onclose = null; c.ws.close() }
    conns.delete(sessionId)
    unregisterTerminalWs(sessionId)
    titles.delete(sessionId)
    titleListeners.delete(sessionId)
    cwds.delete(sessionId)
    shells.delete(sessionId)
    fenceShells.delete(sessionId)
    statusListeners.delete(sessionId)
    notifyDisabledAny()
  }
  if (listeners) for (const listener of listeners) listener.onFailure?.()
}

/** Test seam: the terminal off, with no connection, socket, ready waiter or held input,
 *  as at load. A connection is released as a tab close releases it; a waiter is dropped,
 *  not failed, so no callback of an earlier test runs in this one. */
export function __resetTerminalRegistryForTests(): void {
  readyListeners.clear()
  for (const sessionId of [...conns.keys(), ...earlyInput.keys()]) disposeTerminalConnection(sessionId)
  registry.clear()
  _enabled = false
}
registerModuleStateReset(__resetTerminalRegistryForTests)
