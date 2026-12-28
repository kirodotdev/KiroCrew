/**
 * Waiting for a chat the gateway still has to rebuild.
 *
 * After a start the gateway answers before it has every open chat back. A request that
 * names one of the others, or that acts on every chat, is held while they are rebuilt, and
 * answered `409` with the code `session_loading` when that takes too long. The code is a
 * promise: the chats exist, and the request did nothing. So it is asked again, and is
 * neither a failure to show nor a missing chat to take off the list. An approval, or an
 * approval mode, is the exception: said again later, it would land on top of what was
 * picked meanwhile. A message whose chat somebody stops while it is held has a code of its
 * own, `stopped_before_start`, and is not asked again.
 *
 * What changes a chat is asked again in the order it was asked first (`askInTurn`): a
 * second message never arrives before the first, nor a message before the model picked for it.
 *
 * Who asks again: the transport (`sendWhileSessionLoads`) for every read, and for every
 * write it can put in a line, unless the caller sends it as `askedOnce`; `sendTurn` for a
 * message and a side question; and `whileSessionLoads` around a POST whose address names
 * no chat. A module that calls the browser's own `fetch` asks once. A read ends with its
 * `signal`, so a query passes the one it is given: nothing is asked for a reader who left.
 */
import { apiErrorCode } from './apiError'
import { registerModuleStateReset } from '../lib/moduleStateReset'

const SESSION_LOADING_CODE = 'session_loading'

/** How long a send or an open keeps asking before it is reported as failed. The gateway
 *  rebuilds a chat somebody asked for next, so a chat still missing then has a problem of
 *  its own. */
export const SESSION_LOADING_WAIT_MS = 60_000

/** The pause before the next ask: half a second, then double, up to four. The gateway
 *  holds a request for seconds itself, so this only spaces out answers that come at once. */
const pauseMs = (asked: number): number => Math.min(500 * 2 ** asked, 4_000)

/** Whether a response body is that answer. */
export const saysSessionLoading = (body: unknown): boolean =>
  (body as { code?: unknown } | null | undefined)?.code === SESSION_LOADING_CODE

/** One request that changes a chat and has not settled. */
interface Asking {
  /** The chat was still loading when it was asked, so it is asked again. */
  refused: boolean
  settled: Promise<unknown>
}

/** Each chat's unsettled changes and messages, in the order they were asked. */
const asking = new Map<string, Asking[]>()
registerModuleStateReset(() => { asking.clear() })

/**
 * Run *ask* until *loading* says its answer is anything else, or the wait is used up:
 * then the last answer stands. *signal* ends a pause, and with it the asking.
 *
 * On one *chat* a request refused this way is asked again only once every earlier one has
 * settled, and one that comes after it waits for it before it is asked at all; *signal*
 * then rejects that wait with an `AbortError`. While nothing was refused nothing waits.
 * A null *chat* has no order to keep.
 */
export async function askInTurn<T>(
  chat: string | null, ask: () => Promise<T>, loading: (answer: T) => boolean, signal?: AbortSignal,
): Promise<T> {
  const until = Date.now() + SESSION_LOADING_WAIT_MS
  const line = (chat !== null && asking.get(chat)) || []
  const ahead = [...line]
  let settle: () => void = () => {}
  const mine: Asking = { refused: false, settled: new Promise<void>(resolve => { settle = resolve }) }
  line.push(mine)
  if (chat !== null) asking.set(chat, line)
  const myTurn = () => settledOrAborted(Promise.all(ahead.map(other => other.settled)), signal)
  try {
    if (ahead.some(other => other.refused)) {
      await myTurn()
      if (signal?.aborted) throw new DOMException('aborted', 'AbortError')
    }
    for (let asked = 0; ; asked += 1) {
      const answer = await ask()
      if (!loading(answer) || signal?.aborted || Date.now() >= until) return answer
      mine.refused = true
      await myTurn()
      await pause(pauseMs(asked), signal)
      if (signal?.aborted) return answer
    }
  } finally {
    line.splice(line.indexOf(mine), 1)
    if (chat !== null && line.length === 0) asking.delete(chat)
    settle()
  }
}

const CHAT_PATH = '/api/chat/slots/'

/** What a person answers or allows is never said a second time for them. */
const ASKED_ONCE = new Set(['approve', 'approve-for-me'])

/** How many `askedOnce` calls are on the stack right now. */
let onceDepth = 0

/**
 * Run *request*, and ask nothing it starts before it returns a second time. For a write that
 * carries an approval mode where the address does not say so (a Bot's, which its own chat
 * can also be given meanwhile), and for a read whose caller does better without the answer
 * than with a long wait for it.
 */
export function askedOnce<T>(request: () => T): T {
  onceDepth += 1
  try { return request() } finally { onceDepth -= 1 }
}

/**
 * The line a write waits in while its chat loads, or null for a write that is not asked
 * again: a message and a side question, which `sendTurn` asks again itself, an approval or
 * an approval mode, and a POST that is not to a chat. A change to one chat waits in the
 * chat's own line, the messages to it included; any other write in the line of its address.
 */
function lineOf(method: string, url: string): string | null {
  const path = url.split('?', 1)[0]
  const at = path.indexOf(CHAT_PATH)
  if (at < 0) return method === 'POST' ? null : path
  const [chat, ...action] = path.slice(at + CHAT_PATH.length).split('/')
  // The last word: a worker's approval is answered under its root chat.
  if (action[0] === 'side' || ASKED_ONCE.has(action[action.length - 1])) return null
  // On a connected crew the address before it names whose chat it is.
  try { return path.slice(0, at) + decodeURIComponent(chat) } catch { return path }
}

/** *send*, which makes the request *url* with *init*, asked again while the chats it needs
 *  are loading: a write in its turn, a read by itself. */
export function sendWhileSessionLoads(
  url: string, init: RequestInit | undefined, send: () => Promise<Response>,
): Promise<Response> {
  const method = (init?.method ?? 'GET').toUpperCase()
  const read = method === 'GET'
  const line = read ? null : lineOf(method, url)
  if (onceDepth > 0 || (!read && line === null)) return send()
  const askOn = (first?: Response) => {
    let refused = false
    return askInTurn(line, async () => {
      const response = first ?? await send()
      first = undefined
      refused = response.status === 409 && typeof response.clone === 'function'
        && saysSessionLoading(await response.clone().json().catch(() => null))
      return response
    }, () => refused, init?.signal ?? undefined)
  }
  // A read has no turn to keep, so nothing but a refusal delays its answer.
  return read ? send().then(response => (response.status === 409 ? askOn(response) : response)) : askOn()
}

/** *request*, asked again while the chats load, for what the transport asks only once: a
 *  POST whose address names no chat (`lineOf`), or more than one step that has to be taken
 *  again together. It rejects as *request* does. */
export async function whileSessionLoads<T>(request: () => Promise<T>): Promise<T> {
  const settled = await askInTurn(
    null,
    () => request().then(value => ({ value, error: undefined, ok: true as const }), (error: unknown) => ({ error, ok: false as const })),
    answer => !answer.ok && apiErrorCode(answer.error) === SESSION_LOADING_CODE,
  )
  if (settled.ok) return settled.value
  throw settled.error
}

/** Resolves once *others* has, or at once when *signal* aborts. */
function settledOrAborted(others: Promise<unknown>, signal?: AbortSignal): Promise<void> {
  return new Promise(resolve => {
    if (signal?.aborted) { resolve(); return }
    const done = () => {
      signal?.removeEventListener('abort', done)
      resolve()
    }
    signal?.addEventListener('abort', done, { once: true })
    void others.then(done)
  })
}

async function pause(ms: number, signal?: AbortSignal): Promise<void> {
  let timer: ReturnType<typeof setTimeout> | undefined
  await settledOrAborted(new Promise(resolve => { timer = setTimeout(resolve, ms) }), signal)
  clearTimeout(timer)
}
