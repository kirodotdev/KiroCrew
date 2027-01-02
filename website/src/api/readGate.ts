/**
 * Keeps reads from using every connection the browser has to the gateway.
 *
 * A browser opens at most six HTTP/1.1 connections to one origin, and a request
 * past that waits in the browser's own queue. The dashboard's re-reads (worker
 * lists, the board, the roster, the agent catalog) are ordinary requests on that
 * origin, and so is a send. When the gateway answers slowly the re-reads hold all
 * six, and the send waits behind them until the composer's own timer gives up on
 * a message that never left the browser.
 *
 * So a read waits here, in order, once `READ_GATE_WIDTH` reads to its origin are
 * out. Writes never wait here. A read holds its place until its answer's body has
 * arrived, because the connection is busy until then.
 *
 * A read a person is waiting on goes to the front of the line. Opening a chat
 * reads that chat's page inside `asFrontRead`, an older-history page is read
 * inside it (both older-page thunks in `store/chatSlice.ts`), an ↑ held for the
 * chat's sent prompts reads them inside it (`loadPromptHistory`), since nothing
 * reads them on open, and a Bot's dashboard reads its first page inside it
 * (`CrewDynamicDashboard`, a member target), since it shows only its skeleton
 * until that read lands. So does a read a person opens a picker, panel or menu
 * for: the folder and file pickers and file search (`api/client/files.ts`), the
 * `/` and `$` menus' lists and the Bot editor's Abilities pane. So does a chat's send
 * revision until it is known, because a send waits for it (`hooks/sharedCrew/sendRevisionSeed`). A panel that
 * re-reads on its own (the project tree, a chat's edited files) fronts its read
 * only until one has landed; its poll keeps the ordinary line. Opening the
 * dashboard queues about thirty reads at once, and the chat named in the URL is
 * read only once the session list has answered, so in line order its page would
 * go out behind the fifteen or so reads still waiting by then. The page a person
 * opened (Artifacts, Schedule, MCP servers, Customize, Knowledge) reads its own
 * list the same way (`frontUntilRead`), ahead of the lists the shell reads for its
 * badges.
 *
 * A front read may also use one place more than the ordinary ones
 * (`FRONT_READ_GATE_WIDTH`), so four slow background reads cannot hold up the chat
 * a person clicked. The reads that are out never exceed that, so a send keeps a
 * free connection. A read made past `api/client.ts`, by a module that calls the
 * browser's own `fetch`, takes no place and breaks that promise: the ones the
 * dashboard makes as it opens (`/api/auth/me`, `/api/config/schema`,
 * `/api/terminal/sessions`) call `gatedRead` themselves.
 *
 * The session list itself stays in the ordinary line on purpose. The sidebar
 * asks for its folders a moment before the list; sent first, the list answers
 * before the folders and the sidebar paints a flat list, then regroups it.
 *
 * While a page load puts its first screen together (`lib/firstScreen`), only the reads
 * that screen is made of go out (`asFirstScreenRead`): the session list, the open chat and
 * the workspace's look, on the Bots page the Bots and their teams (`ofBotsFirstScreen`), and in a browser that never finished setup the reads that say
 * whether it gets a setup screen instead (`setupRead`). Every other read is kept back whole, holding no place, and they all
 * go out when the first screen is over: what a person may have to decide first, then
 * the front reads, then the ordinary ones.
 *
 * Counts this document only: a second browser tab on the same gateway has its
 * own count.
 */
import type { QueryFunctionContext } from '@tanstack/react-query'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { holdDeadline } from '../lib/withDeadline'
import { botsFirstScreen, firstScreenOver, noteFirstScreenStatus, onFirstScreenOver } from '../lib/firstScreen'

export const READ_GATE_WIDTH = 4
/** With one of the browser's six connections left for a send. */
export const FRONT_READ_GATE_WIDTH = READ_GATE_WIDTH + 1

interface Gate {
  out: number
  /** Reads a person is waiting on, in the order they arrived. Served first. */
  front: Array<() => void>
  waiting: Array<() => void>
}

const gates = new Map<string, Gate>()
/** How many `asFrontRead` calls are on the stack right now. */
let frontDepth = 0
/** How many `asFirstScreenRead` calls are on the stack right now. */
let firstScreenDepth = 0

/** How many `asBackgroundRead` calls are on the stack right now. */
let backgroundDepth = 0

/** A read kept back until the first screen is over, and its place in that order. */
interface KeptBack {
  rank: number
  go: () => void
}
let keptBack: KeptBack[] = []

/** The reads behind an approval or a question an agent waits on. The approvals are asked
 *  for once the notifications are in (`websocket/reconnectCatchUp`). */
const DECISION_READS: ReadonlySet<string> = new Set(['/api/notifications', '/api/approvals', '/api/ask-question/pending'])

onFirstScreenOver(() => {
  const reads = keptBack.sort((a, b) => a.rank - b.rank)
  keptBack = []
  for (const read of reads) read.go()
})

/** Test seam: forget every read that is out or waiting. */
export function __resetReadGateForTests(): void {
  gates.clear()
  frontDepth = 0
  firstScreenDepth = 0
  backgroundDepth = 0
  keptBack = []
}
registerModuleStateReset(__resetReadGateForTests)

/**
 * Run *read*, and put every gated read it starts before it returns at the front
 * of the line. For a read a person is waiting on. Only the reads started inside
 * the call count: one that *read* starts later, after an `await`, waits in the
 * ordinary line.
 */
export function asFrontRead<T>(read: () => T): T {
  frontDepth += 1
  try {
    return read()
  } finally {
    frontDepth -= 1
  }
}

/**
 * Run *read*, and let every gated read it starts before it returns out while the first
 * screen is not over. For the reads that screen is made of, and no other. Like
 * `asFrontRead`, it covers only what starts inside the call.
 */
export function asFirstScreenRead<T>(read: () => T): T {
  firstScreenDepth += 1
  try {
    return read()
  } finally {
    firstScreenDepth -= 1
  }
}

/** Run *read* for a chat nobody is opening: one the gateway said has moved. What it starts
 *  before it returns is no part of the first screen, and leaves the chat `index.html` asked
 *  for to the pane that opens it. */
export function asBackgroundRead<T>(read: () => T): T {
  backgroundDepth += 1
  try {
    return read()
  } finally {
    backgroundDepth -= 1
  }
}

export const inBackgroundRead = (): boolean => backgroundDepth > 0

/** Run *read* as the Bots page's first screen does while a load puts that page together: the
 *  page draws no row without it. In the ordinary line at any other time and on any other page. */
export function ofBotsFirstScreen<T>(read: () => T): T {
  return botsFirstScreen() ? asFirstScreenRead(() => asFrontRead(read)) : read()
}

/**
 * *read*, bound to the line the caller is in now: started later, after an `await`,
 * it still goes to the front when this call was made inside `asFrontRead`, and out
 * during the first screen when it was made inside `asFirstScreenRead`.
 */
export function keepReadLine<T>(read: () => T): () => T {
  const kept = firstScreenDepth > 0 ? () => asFirstScreenRead(read) : read
  return frontDepth > 0 ? () => asFrontRead(kept) : kept
}

/**
 * Run the *read* of a query at the front of the line until the query holds data, and
 * in the ordinary line from then on. For the list a page or a panel is empty without:
 * a person waits on the first read of it, and on none of the re-reads under it.
 */
export function frontUntilRead<T>(
  { client, queryKey }: Pick<QueryFunctionContext, 'client' | 'queryKey'>, read: () => T,
): T {
  return client.getQueryData(queryKey) === undefined ? asFrontRead(read) : read()
}

function gateFor(input: string): Gate {
  let origin = ''
  try {
    origin = new URL(input, globalThis.location?.href).origin
  } catch {
    // An address that does not parse shares the page's own line.
  }
  let gate = gates.get(origin)
  if (!gate) {
    gate = { out: 0, front: [], waiting: [] }
    gates.set(origin, gate)
  }
  return gate
}

function release(gate: Gate): void {
  gate.out -= 1
  // A finished read makes room for one read at most: an ordinary one still waits
  // while a front read uses the place past `READ_GATE_WIDTH`.
  const next = gate.front.shift() ?? (gate.out < READ_GATE_WIDTH ? gate.waiting.shift() : undefined)
  if (!next) return
  gate.out += 1
  next()
}

/** Resolves once *response*'s body has arrived (or failed, or there is none). */
async function bodyArrived(response: Response): Promise<void> {
  if (typeof response?.clone !== 'function' || !response.body || response.bodyUsed) return
  try {
    const reader = response.clone().body?.getReader()
    if (!reader) return
    while (!(await reader.read()).done) { /* discard: the caller reads its own copy */ }
  } catch {
    // A body that fails to arrive has stopped using its connection too.
  }
}

/**
 * Run *start* (the read) now when fewer than `READ_GATE_WIDTH` reads to its origin
 * are out (`FRONT_READ_GATE_WIDTH` for a read started inside `asFrontRead`),
 * otherwise when one of them finishes. A read whose *signal* aborts while it waits
 * rejects with the signal's reason and is never started. A front read waits ahead
 * of the ordinary ones, behind the front reads already waiting. A read that is not
 * the first screen's takes its place in line only once that screen is over, and a
 * deadline on it (`lib/withDeadline`) runs from then on.
 */
export function gatedRead(input: string, signal: AbortSignal | null | undefined, start: () => Promise<Response>): Promise<Response> {
  const front = frontDepth > 0
  if (firstScreenOver()) return takeTurn(input, signal, start, front)
  if (firstScreenDepth > 0) {
    const read = takeTurn(input, signal, start, front)
    read.then(response => noteFirstScreenStatus(response.status), () => undefined)
    return read
  }
  return new Promise<Response>((resolve, reject) => {
    const aborted = () => signal?.reason ?? new DOMException('aborted', 'AbortError')
    if (signal?.aborted) { reject(aborted()); return }
    const startDeadline = holdDeadline(signal)
    const leave = () => {
      keptBack = keptBack.filter(read => read !== mine)
      reject(aborted())
    }
    const mine: KeptBack = {
      rank: DECISION_READS.has(input) ? 0 : front ? 1 : 2,
      go: () => {
        signal?.removeEventListener('abort', leave)
        startDeadline()
        takeTurn(input, signal, start, front).then(resolve, reject)
      },
    }
    signal?.addEventListener('abort', leave, { once: true })
    keptBack.push(mine)
  })
}

function takeTurn(input: string, signal: AbortSignal | null | undefined, start: () => Promise<Response>, front: boolean): Promise<Response> {
  const gate = gateFor(input)
  const line = front ? gate.front : gate.waiting
  const run = (): Promise<Response> => {
    let request: Promise<Response>
    try {
      request = start()
      // Inside the try: a `start` that returns no promise throws here, and must
      // still give its place back.
      request.then(bodyArrived, () => undefined).finally(() => release(gate))
    } catch (error) {
      release(gate)
      return Promise.reject(error)
    }
    return request
  }
  if (gate.out < (front ? FRONT_READ_GATE_WIDTH : READ_GATE_WIDTH)) {
    gate.out += 1
    return run()
  }
  return new Promise<Response>((resolve, reject) => {
    const aborted = () => signal?.reason ?? new DOMException('aborted', 'AbortError')
    if (signal?.aborted) { reject(aborted()); return }
    const turn = () => {
      signal?.removeEventListener('abort', leave)
      run().then(resolve, reject)
    }
    const leave = () => {
      const at = line.indexOf(turn)
      if (at >= 0) line.splice(at, 1)
      reject(aborted())
    }
    signal?.addEventListener('abort', leave, { once: true })
    line.push(turn)
  })
}
