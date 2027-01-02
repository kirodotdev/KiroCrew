/**
 * Reading what someone pastes to add an MCP server, and turning the form back
 * into a config entry. Pure functions: a web address, a command line, or the
 * JSON block a README shows all become the same draft, so one form serves all
 * three and editing a saved server.
 */
import { i18nT } from '../../i18n/t'
import type { McpCustomSpec } from '../../types'

/** One header or environment variable in the form. */
export interface KeyRow {
  /** Stable while the row is edited, so typing a name never remounts its input. */
  id: string
  name: string
  value: string
  /** The marker a read returned in place of the stored value. Sent back when the
   *  value is left empty, which keeps the stored one. */
  saved?: string
  /** The name that value is stored under: under another one it cannot be kept. */
  savedName?: string
  /** The guide left this value for the reader to fill in. */
  needed?: boolean
  /** What the guide puts before that value: the `Bearer` of `Bearer <token>`. */
  prefix?: string
  /** The name the pasted text gives this row. A row added in the form has none. */
  given?: string
  /** The origin this header value was typed for: it is sent to no other one. */
  typedFor?: string
}

/** What a read of a saved server returns in place of every stored value
 *  (`MCP_REDACTED_HEADER_VALUE` in the gateway). */
export const STORED_VALUE = '[REDACTED: credential]'

/** A value the guide asked for and nobody typed yet. */
export const isUnfilled = (r: KeyRow) => !!r.needed && !r.value.trim() && !!r.name.trim()

/** The word that starts a header value and says what kind of key follows. */
const SCHEME = /^(bearer|basic|token|apikey|api-key)\s+/i
/** What goes in front of the row's value, unless it was typed along with it. */
export const prefixOf = (r: KeyRow) => (r.prefix && !SCHEME.test(r.value.trim()) ? r.prefix : '')
const valueOf = (r: KeyRow) => (r.value.trim() && prefixOf(r) ? `${prefixOf(r)} ${r.value.trim()}` : r.value)

/** Where a server's headers go, or `undefined` for a command and for an address that is
 *  not complete yet. */
export function originOf(d: Pick<OwnServerDraft, 'remote' | 'target'>): string | undefined {
  if (!d.remote) return undefined
  try { return new URL(d.target.trim()).origin } catch { return undefined }
}

/** A value typed for another address than the server now has. */
export const isStrayed = (r: KeyRow, d: Pick<OwnServerDraft, 'remote' | 'target'>) => !!r.value && r.typedFor !== undefined && r.typedFor !== originOf(d)

/** The row's stored value is still its own: typing the name back keeps it. */
export const keepsSaved = (r: KeyRow) => !!r.saved && r.name.trim() === r.savedName

export interface OwnServerDraft {
  name: string
  remote: boolean
  /** The address, or the whole command line. */
  target: string
  keys: KeyRow[]
  /** The entry's other fields (`scopes`, `disabledTools`, ...), kept as they are. */
  rest: Record<string, unknown>
}

export interface OwnServerInput {
  drafts: OwnServerDraft[]
  /** Settings in the pasted JSON that Kiro Crew has no place for. */
  ignored: string[]
  error?: string
}

let rowSeq = 0
export const newKeyRow = (name = '', value = '', saved?: string): KeyRow => ({ id: `k${++rowSeq}`, name, value, saved, savedName: saved ? name : undefined })

/**
 * Split a command line on spaces, keeping quoted parts whole. A backslash is an
 * ordinary character, so a Windows path survives; inside double quotes it
 * escapes a double quote only.
 */
export function splitCommand(line: string): string[] {
  const out: string[] = []
  let word = ''
  let started = false
  let quote = ''
  for (let i = 0; i < line.length; i++) {
    const c = line[i]
    if (quote) {
      if (c === '\\' && quote === '"' && line[i + 1] === '"') { word += '"'; i++ }
      else if (c === quote) quote = ''
      else word += c
    } else if (c === '"' || c === "'") { quote = c; started = true }
    else if (/\s/.test(c)) {
      if (started) out.push(word)
      word = ''
      started = false
    } else { word += c; started = true }
  }
  if (started) out.push(word)
  return out
}

function quoteWord(word: string): string {
  if (word && !/[\s'"]/.test(word)) return word
  return word.includes("'") ? `"${word.replace(/"/g, '\\"')}"` : `'${word}'`
}

export const joinCommand = (words: string[]) => words.map(quoteWord).join(' ')

/** A variable the gateway fills in when the server starts: a value, and no secret itself. */
export const isReference = (v: string) => /^\$\{(env:)?[A-Za-z_]\w*\}$/.test(v.trim())

/** A value a README leaves for the reader to fill in, which is not a value. A setting
 *  that holds JSON or markup is one, so only words may stand between the brackets. */
const isPlaceholder = (v: string) => /^(<[^<>]*>|\$\{input:.*\}|\{ *[\w.-][\w .-]*\}|your[-_ ].*|xxx+|\.\.\.)$/i.test(v.trim())
/** The headers whose value is a key after a scheme, so a scheme alone is no value. */
const AUTHORIZATION = /^(proxy-)?authorization$/i
/** A name whose value is the key itself: `SSH_AUTH_SOCK` is hidden as one, and may be empty. */
const KEY_NAME = /key|token|secret|pass|credential|cookie|authorization/i
function pastedRow(name: string, value: string): KeyRow {
  const row = { ...newKeyRow(name), given: name }
  const text = value.trim()
  // Left empty, a key is still to be filled in. Another setting may be meant empty.
  if (isPlaceholder(text) || (!text && KEY_NAME.test(name))) return { ...row, needed: true }
  const prefix = SCHEME.exec(AUTHORIZATION.test(name) ? `${text} ` : text)?.[1]
  const after = prefix && text.slice(prefix.length).trim()
  return prefix && (!after || isPlaceholder(after)) ? { ...row, needed: true, prefix } : { ...row, value }
}

const cleanName = (raw: string) => raw.replace(/[^a-zA-Z0-9_.-]+/g, '-').replace(/^[-.]+|[-.]+$/g, '')

function nameFromUrl(url: string): string {
  let host: string
  try { host = new URL(url).hostname } catch { return '' }
  if (host === 'localhost' || /^[\d.]+$|:/.test(host)) return 'local-server'
  return cleanName(host.replace(/^(mcp|www|api)\./, '').split('.')[0])
}

/** File names that say nothing about which server it is; its folder does. */
const GENERIC = /^(index|main|server|run|cli|app|start|dist|build|src|bin|out)$/i

function nameFromCommand(words: string[]): string {
  const [program = '', ...args] = words
  const runner = program.split(/[\\/]/).pop()?.replace(/\.(exe|cmd)$/i, '') ?? ''
  const plain = args.filter(a => !a.startsWith('-'))
  // `docker run -e KEY image`: options take values, so the image is the last word.
  let pick = runner === 'docker' || runner === 'podman' ? plain[plain.length - 1]
    : plain.filter(a => !(a === 'dlx' || a === 'run' || a === 'exec' || a === 'tool')).pop()
  if (/^(npx|bunx|uvx|pnpm|yarn|pipx)$/.test(runner)) pick = plain.find(a => !/^(dlx|run|exec|tool)$/.test(a))
  if (!pick) return cleanName(runner)
  const parts = pick.replace(/^@[^/]+\//, '').replace(/(.)[@:=].*$/, '$1').split(/[\\/]/).filter(Boolean)
  while (parts.length > 1 && GENERIC.test(parts[parts.length - 1].replace(/\.\w+$/, ''))) parts.pop()
  return cleanName((parts.pop() ?? '').replace(/\.(m?js|cjs|ts|py|sh)$/, ''))
}

const isObject = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v)
const isPlain = (v: unknown) => ['string', 'number', 'boolean'].includes(typeof v)
/** The entry's first field that holds something else than MCP reads there. A number in a
 *  list or a map is fine: written as text it says the same. */
const wrongField = (entry: Record<string, unknown>) =>
  entry.args !== undefined && !(Array.isArray(entry.args) && entry.args.every(isPlain)) ? 'args'
    : ['env', 'headers'].find(f => entry[f] !== undefined && !(isObject(entry[f]) && Object.values(entry[f]).every(isPlain)))
/** Two fields of the entry that belong to different servers, so one would be dropped.
 *  An empty one loses nothing. */
function mixedFields(entry: Record<string, unknown>): [string, string] | undefined {
  const has = (f: string) => (isObject(entry[f]) || Array.isArray(entry[f]) ? Object.keys(entry[f] as object).length > 0 : entry[f] !== undefined && entry[f] !== null && entry[f] !== '')
  const [address, ...others] = ADDRESS.filter(has)
  const [first, rest] = has('command') ? ['command', [...ADDRESS, 'headers', 'scopes', 'clientId']]
    : [address, ['args', 'env', ...others.filter(f => entry[f] !== entry[address])]]
  const second = first && rest.find(has)
  return second ? [first, second] : undefined
}
const keyRows = (map: unknown): KeyRow[] => Object.entries((map ?? {}) as Record<string, unknown>).map(([k, v]) => pastedRow(k, String(v)))

/** Fields other tools write that Kiro Crew works out itself, so dropping them
 *  changes nothing. */
const REDUNDANT = new Set(['type', 'transport', 'name', 'description'])
/** The dialog's own switch says whether the server is on, and starts on. So an entry that
 *  says so loses nothing, and one that says it is off is told. */
const saysOn = (key: string, value: unknown) => (key === 'disabled' && value === false) || (key === 'enabled' && value === true)
/** `serverUrl` and `httpUrl` are what two other tools call `url`. */
const ADDRESS = ['url', 'serverUrl', 'httpUrl']
const KNOWN = new Set(['command', 'args', 'env', ...ADDRESS, 'headers', 'scopes', 'clientId'])

/** The rows, with each value they hold bound to this address. */
const typedAt = (rows: KeyRow[], at: Pick<OwnServerDraft, 'remote' | 'target'>) => rows.map(r => (r.value ? { ...r, typedFor: originOf(at) } : r))

function draftFromEntry(name: string, entry: Record<string, unknown>, ignored: Set<string>): OwnServerDraft | null {
  const url = ADDRESS.map(f => entry[f]).find(v => v && typeof v === 'string') as string | undefined
  const command = typeof entry.command === 'string' ? entry.command : undefined
  if (!url && !command) return null
  for (const [k, v] of Object.entries(entry)) if (!KNOWN.has(k) && !REDUNDANT.has(k) && !saysOn(k, v)) ignored.add(k)
  if (url) {
    const rest: Record<string, unknown> = {}
    if (entry.scopes !== undefined) rest.scopes = entry.scopes
    if (entry.clientId !== undefined) rest.clientId = entry.clientId
    const at = { remote: true, target: url }
    return { name: name || nameFromUrl(url), ...at, keys: typedAt(keyRows(entry.headers), at), rest }
  }
  const args = ((entry.args ?? []) as unknown[]).map(String)
  // Some guides put the whole line in `command`. A path is one program, spaces and
  // all, unless it is in quotes, which end where the program does.
  const wholeLine = args.length === 0 && /^([^\s\\/]+\s|["'])/.test(command!)
  const words = wholeLine ? splitCommand(command!) : [command!, ...args]
  return { name: name || nameFromCommand(words), remote: false, target: joinCommand(words), keys: keyRows(entry.env), rest: {} }
}

function readJson(text: string): OwnServerInput {
  const none = { drafts: [], ignored: [] }
  let parsed: unknown
  // A README often shows only the inner `"name": { ... }`.
  const body = text.startsWith('"') ? `{${text.replace(/,\s*$/, '')}}` : text
  try { parsed = JSON.parse(body) } catch (e) {
    return { ...none, error: i18nT('pages.mcpServers.json_invalid', { reason: e instanceof Error ? e.message : String(e) }) }
  }
  if (!isObject(parsed)) return { ...none, error: i18nT('pages.mcpServers.json_no_server') }
  const ignored = new Set<string>()
  const nested = isObject(parsed.mcp) && isObject(parsed.mcp.servers) ? parsed.mcp.servers : undefined
  const map = parsed.mcpServers ?? parsed.servers ?? nested
    ?? (['command', ...ADDRESS].some(k => typeof parsed[k] === 'string') ? { '': parsed } : parsed)
  if (!isObject(map)) return { ...none, error: i18nT('pages.mcpServers.json_no_server') }
  const drafts: OwnServerDraft[] = []
  for (const [name, entry] of Object.entries(map)) {
    const wrong = isObject(entry) && wrongField(entry)
    if (wrong) return { ...none, error: i18nT('pages.mcpServers.json_wrong_value', { field: name ? `${name}.${wrong}` : wrong }) }
    const mixed = isObject(entry) && mixedFields(entry)
    if (mixed) {
      const [first, second] = mixed.map(f => (name ? `${name}.${f}` : f))
      return { ...none, error: i18nT('pages.mcpServers.json_mixed', { first, second }) }
    }
    const draft = isObject(entry) ? draftFromEntry(name, entry, ignored) : null
    if (!draft) return { ...none, error: name ? i18nT('pages.mcpServers.json_entry_incomplete', { name }) : i18nT('pages.mcpServers.json_no_server') }
    drafts.push(draft)
  }
  if (drafts.length === 0) return { ...none, error: i18nT('pages.mcpServers.json_no_server') }
  return { drafts, ignored: [...ignored] }
}

/** The text inside a Markdown code block, when a guide's whole block was copied with its fences. */
function withoutFence(input: string): string {
  const text = input.trim()
  return /^(([`~])\2{2,})[^\n`]*\n([\s\S]*?)\n?\s*\1\2*$/.exec(text)?.[3].trim() ?? text
}

/** What the pasted text adds: a web address, a command, or a JSON block. */
export function readOwnServers(input: string): OwnServerInput {
  const text = withoutFence(input).replace(/^\$\s+/, '')
  if (!text) return { drafts: [], ignored: [] }
  // A quoted word is a JSON name only before a colon; a quoted path starts a command.
  if (/^([{[]|"[^"]*"\s*:)/.test(text)) return readJson(text)
  // Before the text is read as a command, where a quote mark inside an address is lost.
  const address = text.replace(/^(["'])(.*)\1$/, '$2')
  if (/^https?:\/\/\S+$/i.test(address)) {
    return { drafts: [{ name: nameFromUrl(address), remote: true, target: address, keys: [], rest: {} }], ignored: [] }
  }
  const words = splitCommand(text.replace(/\\\r?\n/g, ' '))
  const keys: KeyRow[] = []
  while (/^[A-Za-z_][A-Za-z0-9_]*=/.test(words[0] ?? '')) {
    const [name, ...value] = words.shift()!.split('=')
    keys.push(pastedRow(name, value.join('=')))
  }
  if (words.length === 0) return { drafts: [], ignored: [], error: i18nT('pages.mcpServers.command_missing') }
  return { drafts: [{ name: nameFromCommand(words), remote: false, target: joinCommand(words), keys, rest: {} }], ignored: [] }
}

/**
 * What the form shows after the pasted text changed from `before` to `after`: what
 * was typed in the form for the same server stays, unless the text now says
 * something else there: a value, a row's new name, a row that was removed. `replaced`:
 * the text was pasted over and not typed in, so
 * another name, address or command is another server, and gets none of it. Of several
 * servers, each one whose name and launch are unchanged keeps the values typed for it.
 */
export function keepTyped(form: OwnServerDraft[], before: OwnServerDraft[], after: OwnServerDraft[], replaced: boolean): OwnServerDraft[] {
  const rowOf = (rows: KeyRow[], name: string) => rows.find(r => r.name === name)
  const merged = (mine: OwnServerDraft, was: OwnServerDraft, now: OwnServerDraft): OwnServerDraft => {
    const used = new Set<string>()
    const keys = now.keys.flatMap(k => {
      const row = mine.keys.find(r => r.given === k.name) ?? mine.keys.find(r => !r.given && r.name === k.name)
      const unchanged = rowOf(was.keys, k.name)?.value === k.value
      if (!row) return unchanged ? [] : [k]
      used.add(row.id)
      // A value nobody typed over is the text's, and so goes where the text says.
      return [unchanged && row.value !== k.value ? { ...row, needed: k.needed, prefix: k.prefix } : { ...k, id: row.id, name: row.name }]
    })
    // Rows added in the form, unless the text now has that very row.
    const added = mine.keys.filter(k => !k.given && !used.has(k.id))
    return {
      ...now,
      name: was.name === now.name ? mine.name : now.name,
      target: was.target === now.target ? mine.target : now.target,
      keys: [...keys, ...added],
    }
  }
  const same = (a: OwnServerDraft, b: OwnServerDraft) => a.name === b.name && a.remote === b.remote && a.target === b.target
  if (form.length === 1 && before.length === 1 && after.length === 1) {
    if (form[0].remote !== after[0].remote || (replaced && !same(before[0], after[0]))) return after
    return [merged(form[0], before[0], after[0])]
  }
  const next = after.map(now => {
    const i = before.findIndex(was => same(was, now))
    return i >= 0 && form[i] ? merged(form[i], before[i], now) : now
  })
  // A name typed for one server can be what the new text calls another one.
  const taken = twiceNamed(next)
  return next.map((d, i) => (d.name.trim() === taken ? { ...d, name: after[i].name } : d))
}

/** A name two of these servers have, so only one could be saved under it. */
export function twiceNamed(drafts: OwnServerDraft[]): string | undefined {
  const names = drafts.map(d => d.name.trim())
  return names.find((n, i) => n && names.indexOf(n) !== i)
}

/** A name two rows of one server have, so one value would replace the other. A header's
 *  name is the same in capitals or not. */
export function twiceKey(d: OwnServerDraft): string | undefined {
  const names = d.keys.map(k => (d.remote ? k.name.trim().toLowerCase() : k.name.trim()))
  return d.keys.find((_, i) => names[i] && names.indexOf(names[i]) !== i)?.name.trim()
}

const isTextMap = (v: unknown) => v === undefined || (isObject(v) && Object.values(v).every(x => typeof x === 'string'))

/**
 * A saved server as a draft, or null when the form cannot show it exactly, and
 * the JSON is edited instead. A read hides every stored header and environment
 * value behind one marker, so each comes back as a saved row with no value. Any other
 * value was typed in the JSON view, and stays on screen as one.
 */
export function draftFromSaved(name: string, spec: McpCustomSpec): OwnServerDraft | null {
  const { command, args = [], env, url, headers, ...rest } = spec
  // The JSON view hands over whatever was typed there.
  if (![command ?? '', url ?? ''].every(v => typeof v === 'string') || !isTextMap(env) || !isTextMap(headers)) return null
  if (!Array.isArray(args) || !args.every(a => typeof a === 'string')) return null
  const saved = (map?: Record<string, string>) => Object.entries(map ?? {}).map(([k, v]) => (v === STORED_VALUE ? newKeyRow(k, '', v) : newKeyRow(k, v)))
  if (url) return { name, remote: true, target: url, keys: typedAt(saved(headers), { remote: true, target: url }), rest }
  if (!command) return null
  const words = [command, ...args]
  const target = joinCommand(words)
  const back = splitCommand(target)
  if (back.length !== words.length || back.some((w, i) => w !== words[i])) return null
  return { name, remote: false, target, keys: saved(env), rest }
}

/** The config entry a draft saves as. */
export function draftToSpec(d: OwnServerDraft): McpCustomSpec {
  const map: Record<string, string> = {}
  for (const k of d.keys) if (k.name.trim()) map[k.name.trim()] = valueOf(k) || k.saved || ''
  const keys = Object.keys(map).length > 0
  if (d.remote) return { ...d.rest, url: d.target.trim(), ...(keys ? { headers: map } : {}) }
  const [command = '', ...args] = splitCommand(d.target)
  return { ...d.rest, command, ...(args.length > 0 ? { args } : {}), ...(keys ? { env: map } : {}) }
}

/**
 * The edited entry as the gateway must get it. A read lists every stored header, so an
 * entry that has none left had them removed; the gateway keeps the stored ones unless it
 * is told so with an empty map.
 */
export const withClearedHeaders = (next: McpCustomSpec, saved?: McpCustomSpec): McpCustomSpec =>
  next.url && next.headers === undefined && Object.keys(saved?.headers ?? {}).length > 0 ? { ...next, headers: {} } : next

/** Whether a value should be typed hidden, by the name it is stored under. */
export const isSecretName = (name: string) => /key|token|secret|pass|auth|credential|cookie/i.test(name)
