/**
 * The desktop agent panel's feed, read from the desktop chat's own rows: one
 * step per tool call of the current request, and the reply text.
 * The current request is everything after the last row the person sent.
 *
 * A step names the verb, the app and, for a key press, the key. It never shows
 * the text a step types or sets: that stays in the chat's History. A call of
 * any other tool is a step that says only what kind of work it is
 * (`StepFamily`), and for a connector its name: no argument, path or title.
 * The panel lists no steps: how the last one went says how a run ended, and its
 * words (`stepLabel`) say what did not get done. A step whose
 * call did not do what it asked (its approval denied, the gateway refused it, or
 * it answered with an error) says so, whatever `meta.done` says: a returned
 * call is not a done one. The reply is the words the chat shows for its row:
 * the chat's own markup (a choice marker, a discussion card, steering
 * acknowledgments) is no part of them.
 */
import type { ChatMessage, ToolActivity } from '../../types'
import { isToolCallRow, isToolRefusedRow, stripToolCallLead } from '../../lib/toolRowContract'
import { isRejectedDecision } from '../../utils/approvalDecision'
import { classifyToolCall, declaredMcpToolTitle, humanizeToolName, mcpIdentityFromTitle, parseToolArgs, salientMcpArg } from '../../utils/toolCallTitle'
import { extractInlineThinking } from '../../app-sdk/protocol/inlineThinking'
import { parseOptions } from '../../app-sdk/protocol/options'
import { stripPartialOptionMarker } from '../../app-sdk/protocol/optionMarker'
import { parseGrill, stripPartialGrillMarker } from '../../app-sdk/protocol/grillMarker'
import { extractSteeringAcks } from '../../app-sdk/protocol/steering'
import { showInvisible } from '../../utils/invisibleText'
import { i18nT } from '../../i18n/t'
import backendPhrases from '../../lib/backendPhrases.json'

/** The Computer Use tools a step can name (`computer_use/types_tools.py`).
 *  `computer_end_turn` is the control plane and never shows. */
export const COMPUTER_TOOLS = [
  'computer_list_apps',
  'computer_launch_app',
  'computer_get_state',
  'computer_click',
  'computer_drag',
  'computer_type_text',
  'computer_press_key',
  'computer_set_value',
  'computer_scroll',
  'computer_perform_action',
  'computer_end_turn',
] as const

export type ComputerTool = (typeof COMPUTER_TOOLS)[number]

/** The kind of work a call of another tool does. `connector` is another MCP
 *  server's tool, `own` one of Kiro Crew's with no kind of its own here, and
 *  `tool` one nothing is known of. */
export type StepFamily = 'read_file' | 'edit_file' | 'run_command' | 'search_web' | 'read_page' | 'browser' | 'helper' | 'reminder' | 'memory' | 'draw' | 'own' | 'connector' | 'tool'

/** Kiro Crew's own MCP servers start with this. */
const OWN_SERVER = 'kirocrew-'
/** Those whose tools a row may name without the server. */
const OWN_UNNAMED = ['kirocrew-core', 'kirocrew-cron', 'kirocrew-dashboard']
/** What the names of Kiro Crew's own tools start with, by kind. */
const OWN_FAMILIES: readonly [string, StepFamily][] = [
  ['browser', 'browser'], ['spawn_', 'helper'], ['workflow_', 'helper'], ['cron_', 'reminder'],
  ['memory_', 'memory'], ['learn_', 'memory'], ['pinned_memory', 'memory'], ['screen_', 'draw'],
]
/** The web tools of the backends themselves. */
const WEB_TOOLS: Readonly<Record<string, StepFamily | undefined>> = { web_search: 'search_web', WebSearch: 'search_web', web_fetch: 'read_page', WebFetch: 'read_page' }
/** Own tools that are no work to show: a question has its card. */
const SILENT: ReadonlySet<string> = new Set(['ask_question', 'nothing_to_do'])
/** Words of a server's name that say nothing to a person. */
const SERVER_WORDS: ReadonlySet<string> = new Set(['mcp', 'server'])

const TOOL_SET: ReadonlySet<string> = new Set(COMPUTER_TOOLS)
/** The MCP server that ships them (`mcp_computer.py`). */
const SERVER = 'kirocrew-computer'
/** What each backend writes before the tool's name when it names one of its calls. The
 *  whole of a title must be one of these and the name; the recorded frames are under
 *  `test/fixtures/acp_frames/`. */
const NAME_LEADS = [
  '', // the bare name: Strands, and a stamped name with its server apart
  `Running: @${SERVER}/`, // kiro-cli
  `@${SERVER}/`, // KAS
  `${SERVER}___`, // the pooled MCP gateway
  `mcp__${SERVER}__`, // DeepSeek and Strands, and Claude's own stamp
  'mcp__kirocrew_computer__', // pi, which writes `-` as `_`
  `mcp.${SERVER}.`, // Codex
  `${SERVER}_`, // opencode, MiMo Code and Antigravity
] as const
/** Claude writes `<server>: <tool>`, and goose the same with the name's `_` as spaces. */
const SPACED_LEAD = `${SERVER}: `
/** Longest app or key text a step shows. */
const MAX_FIELD = 40
/** What a Computer Use tool's error answer starts with (`ERROR_PREFIX` in
 *  `computer_use/types.py`): the hold's refusals and every failed call. A wire
 *  value matched byte for byte, not copy, so it lives with the backend prose
 *  the UI matches (`lib/backendPhrases.json`), which a backend test pins. */
export const TOOL_ERROR_LEAD: string = backendPhrases.computerUseErrorPrefix
/** What the gateway writes before the title of a sub-agent's request it could not verify. */
export const UNVERIFIED: string = backendPhrases.unverifiedChildPrefix
/** The approval decision a timeout writes: a denial nobody chose. */
const EXPIRED = 'expired'

export interface DesktopAgentStep {
  /** Stable for the row it came from. */
  id: string
  tool: ComputerTool | StepFamily
  /** The app a Computer Use step acts on, or a connector's name. */
  app: string
  key: string
  /** The call returned: the gateway marked its row done (`meta.done`). */
  done: boolean
  /** The call did not do what it asked: its approval was denied, the gateway
   *  refused it, or it answered with an error. */
  failed: boolean
  /** Its backend says that it failed, or Kiro Crew did not apply it (`meta.tool_failed`).
   *  The agent goes on from there, so it says nothing of how the run ended. */
  error?: boolean
}

export interface DesktopAgentFeed {
  steps: DesktopAgentStep[]
  /** The reply text so far, '' before it starts. */
  reply: string
  /** The reply came after the last step, so it can say why that one failed. */
  replyLast: boolean
  /** The reply is still streaming. */
  streaming: boolean
  /** How the fast run ended whose end line the reply is, when it is not done (`meta.ending`). */
  ending?: 'needs-you' | 'not-done'
  /** The request row this feed follows, as one comparable value ('' before
   *  the first): a feed that follows another request is another turn's. */
  request?: string
  /** The name of the routine whose run this is: no one at the panel asked for it (`meta.routine`). */
  routine?: string
}

/** The Computer Use tool *text* is the name of, or null. The whole text must be the name
 *  in a form a backend writes: a command, a path or a sentence that mentions a tool is
 *  not a call of it, and neither is another server's tool of the same name. */
export function computerToolNamed(text: string): ComputerTool | null {
  const title = text.trim()
  const names = NAME_LEADS.filter(lead => title.startsWith(lead)).map(lead => title.slice(lead.length))
  if (title.startsWith(SPACED_LEAD)) names.push(title.slice(SPACED_LEAD.length).replaceAll(' ', '_'))
  return (names.find(name => TOOL_SET.has(name)) as ComputerTool | undefined) ?? null
}

/** Whether a tool's answer is an error answer. */
export function isToolErrorOutput(output: unknown): boolean {
  return typeof output === 'string' && output.trimStart().startsWith(TOOL_ERROR_LEAD)
}

const str = (value: unknown): string => (typeof value === 'string' ? value : '')

function shortField(value: unknown): string {
  if (typeof value !== 'string') return ''
  const text = value.trim()
  return text.length > MAX_FIELD ? text.slice(0, MAX_FIELD - 1) + '…' : text
}

/** The step one tool row is, or null for any other row. A row that names its
 *  tool (`meta.tool_name`) is that tool only; a row without the name (a Claude,
 *  Codex or opencode call) is read from its title. Either must be the tool's
 *  name (`computerToolNamed`), so a shell call whose title mentions
 *  `computer_click` is no step. */
export function stepFromRow(row: ChatMessage, index: number): DesktopAgentStep | null {
  if (row.role !== 'tool' || !isToolCallRow(row.content)) return null
  const meta = row.meta ?? {}
  const named = typeof meta.tool_name === 'string' && meta.tool_name !== ''
  const tool = computerToolNamed(named ? meta.tool_name as string : stripToolCallLead(row.content))
  if (!tool || tool === 'computer_end_turn') return null
  const args = parseToolArgs(meta.input) ?? {}
  const callId = typeof meta.tool_call_id === 'string' && meta.tool_call_id ? meta.tool_call_id : ''
  return {
    id: callId || String(index),
    tool,
    app: shortField(args.app),
    key: tool === 'computer_press_key' ? shortField(args.key) : '',
    done: meta.done === true,
    failed: isToolErrorOutput(meta.output),
    error: meta.tool_failed === true || undefined,
  }
}

/** The arguments of a call to *tool*: *input*, or what it holds in the envelope of a deferred
 *  call or of Codex, by the gateway's own rule (`mcp_call_arguments` in `agent_sdk`). An
 *  envelope that names another call, or that holds more, is not opened. */
function callArguments(tool: ComputerTool, input: unknown): Record<string, unknown> | undefined {
  const args = parseToolArgs(input)
  const inner = parseToolArgs(args?.arguments)
  if (!args || !inner) return args
  const id = `${SERVER}::${tool}`
  const holds = Object.keys(args).filter(key => key !== '_meta').sort().join()
  const deferred = holds === 'arguments,tool_id' && (args.tool_id === id || args.tool_id === `tool::${id}`)
  const codex = holds === 'arguments,server,tool' && args.tool === tool && (args.server === SERVER || args.server === `@${SERVER}`)
  return deferred || codex ? inner : args
}

/** A request's own words on one line, a hidden character at their end too. */
const onLine = (text: string): string => showInvisible(text, false, true).trim()
/** An app or a key as `mcp_computer.py` takes it: a whole number too, as its digits. */
const spoken = (value: unknown): string => (Number.isInteger(value) ? String(value) : onLine(str(value)))

/** What a call of each of these does to the control it numbers, by the control's name. */
const ON_CONTROL = {
  computer_click: 'desktopAgent.step.click_control',
  computer_type_text: 'desktopAgent.step.type_text_control',
  computer_press_key: 'desktopAgent.step.press_key_control',
  computer_set_value: 'desktopAgent.step.set_value_control',
  computer_scroll: 'desktopAgent.step.scroll_control',
  computer_perform_action: 'desktopAgent.step.perform_action_control',
} as const
/** The actions that press a control, on a Mac and elsewhere. */
const PRESSES = new Set(['axpress', 'press'])
/** Every mark a language quotes with: a name with one of its own would seem to end there. */
const QUOTES_RE = /["\u2018-\u201F\u00AB\u00BB\u300C-\u300F]/g

/** The words of a step for a card that asks for a Computer Use call, or '' for any other
 *  call: what is done and in which app, in the reader's language. Only for a call the gateway
 *  itself says is of the server that ships these tools: a title alone can be another tool's
 *  or a command. Nothing the request says is lost or cut: the gateway's warning about a
 *  request it could not verify stays before the words, and an argument the tool's own title
 *  names, or a title of the call's own, after them. All of it can be the agent's, so hidden
 *  characters show as their codes. `control` is what the gateway read as the name of the
 *  control the call numbers (`dashboard/computer_card.py`): another app's text, so it stands
 *  in quotes. `app` is the name of that app, since the call can name it by a window's title. With none, the card says that the control is not known. */
export function computerCallTitle(call: { title: string; toolName: string; mcpServer: string; rawInput?: unknown; control?: string; app?: string }): string {
  const tool = call.mcpServer === SERVER ? computerToolNamed(call.toolName) : null
  if (!tool) return ''
  const lead = call.title.startsWith(UNVERIFIED) ? UNVERIFIED : ''
  const title = onLine(call.title.slice(lead.length))
  const args = callArguments(tool, call.rawInput)
  const app = onLine(call.app ?? '') || spoken(args?.app)
  const key = tool === 'computer_press_key' ? spoken(args?.key) : ''
  const control = onLine(call.control ?? '').replace(QUOTES_RE, "'")
  const plain = tool === 'computer_end_turn' ? i18nT('desktopAgent.step.end_turn') : stepLabel({ id: '', tool, app, key, done: false, failed: false })
  const step = !(tool in ON_CONTROL) ? plain
    : control && app && (key || tool !== 'computer_press_key') ? i18nT(ON_CONTROL[tool as keyof typeof ON_CONTROL], { app, key, control })
      : i18nT('desktopAgent.step.control_unknown', { step: plain })
  // `unknown` is the gateway's word for a request with no title.
  const own = title === '' || title === 'unknown' || title === step || title === plain || computerToolNamed(title) ? '' : title
  // A press is what "Use" says; any other action, as to unfold, is named. So is a click or a
  // drag that is not one with the left button.
  const action = tool === 'computer_perform_action' ? spoken(args?.action) : ''
  const button = spoken(args?.mouse_button)
  const count = tool === 'computer_click' ? spoken(args?.click_count) : ''
  const more = [PRESSES.has(action.toLowerCase()) ? '' : action, button === 'left' ? '' : button, count === '' || count === '1' ? '' : `×${count}`, salientMcpArg(args), own].filter(Boolean).join(', ')
  return onLine(lead + (more ? i18nT('utils.toolCallTitle.mcp_with_arg', { title: step, arg: more }) : step))
}

/** What a call that touches a file, runs a command or reads the web does. A
 *  command line counts as reading only when that is all it does. */
function nativeFamily(meta: NonNullable<ChatMessage['meta']>, title: string): StepFamily | null {
  // By their names first: a backend can give them a file's kind.
  const web = WEB_TOOLS[str(meta.tool_name)]
  if (web) return web
  const kind = str(meta.kind)
  const shell = meta.is_shell === true || kind === 'execute'
  const call = classifyToolCall({ toolName: str(meta.tool_name), kind, rawInput: meta.input, title, isShell: shell })
  switch (call?.action.type) {
    case undefined:
    case 'mcp':
      if (shell) return 'run_command'
      if (kind === 'read' || kind === 'search') return 'read_file'
      if (kind === 'edit' || kind === 'delete' || kind === 'move') return 'edit_file'
      return kind === 'fetch' ? 'read_page' : null
    case 'read':
    case 'list_files':
    case 'search':
    case 'find_files':
    case 'view_image':
      return shell && call?.more ? 'run_command' : 'read_file'
    case 'edit':
    case 'create':
      return 'edit_file'
    case 'search_web':
      return 'search_web'
    case 'fetch':
      return call?.kind === 'fetch' ? 'read_page' : 'run_command'
    default:
      return 'run_command'
  }
}

/** The step a call of a tool other than Computer Use's is, or null for one that
 *  is no work to show. Its words come from the tool's kind and its server's
 *  name alone, never from a title or an argument. */
function otherStep(row: ChatMessage, index: number): DesktopAgentStep | null {
  if (row.role !== 'tool' || !isToolCallRow(row.content)) return null
  const meta = row.meta ?? {}
  const title = stripToolCallLead(row.content)
  const named = str(meta.tool_name)
  if (computerToolNamed(named || title)) return null
  const mcp = mcpIdentityFromTitle(named || title)
  const name = mcp?.tool || named
  const server = (str(meta.mcp_server) || mcp?.server || '').replaceAll('_', '-')
  const native = server ? null : nativeFamily(meta, title)
  const own = server ? server.startsWith(OWN_SERVER) : !native && OWN_UNNAMED.some(s => declaredMcpToolTitle(s, name) !== undefined)
  if (own && SILENT.has(name)) return null
  const tool = native ?? (own ? OWN_FAMILIES.find(([lead]) => name.startsWith(lead))?.[1] ?? 'own' : server ? 'connector' : 'tool')
  return {
    id: str(meta.tool_call_id) || String(index),
    tool,
    app: tool === 'connector' ? shortField(humanizeToolName(server.split('-').filter(word => !SERVER_WORDS.has(word)).join('-') || server)) : '',
    key: '',
    done: meta.done === true,
    failed: false,
    error: meta.tool_failed === true || undefined,
  }
}

/** The calls of *rows* and *log* that did not do what they asked, by
 *  `tool_call_id`: a `Refused:` row (a denial or a refusal, which never ran), a
 *  permission card denied or expired, a log entry marked rejected, or an error
 *  answer to a Computer Use call (*computer*, by id) in the log (the live copy
 *  of a row's output). Another tool's answer is its content, whatever it starts with. */
function notDoneCalls(rows: readonly ChatMessage[], log: readonly ToolActivity[], computer: ReadonlySet<string>): Set<string> {
  const ids = new Set<string>()
  for (const row of rows) {
    const id = row.meta?.tool_call_id
    if (typeof id !== 'string' || !id) continue
    if (row.role === 'tool' && isToolRefusedRow(row.content)) ids.add(id)
    const decision = row.meta?.resolved
    if (row.role === 'permission' && (isRejectedDecision(decision) || decision === EXPIRED)) ids.add(id)
  }
  for (const entry of log) {
    if (entry.type !== 'tool' || !entry.tool_call_id) continue
    if (entry.rejected === true || (computer.has(entry.tool_call_id) && isToolErrorOutput(entry.output))) ids.add(entry.tool_call_id)
  }
  return ids
}

/** The words of an assistant row as the chat's transcript shows them
 *  (`AssistantMessage`, the same parsers in the same order), with no markup. */
function replyWords(content: string, streaming: boolean): string {
  const prose = extractInlineThinking(content, { hidePartial: true }).cleaned
  const { text } = parseOptions(parseGrill(prose).text)
  const shown = streaming ? stripPartialOptionMarker(stripPartialGrillMarker(text)) : text
  return extractSteeringAcks(shown, { hidePartial: streaming }).cleaned.trim()
}

/** Whether *row* starts a request: the person's words, apart from a steer,
 *  which guides the turn already running and starts none. */
function isRequestRow(row: ChatMessage): boolean {
  return row.role === 'user' && row.meta?.steer !== true
}

/** The name of the routine whose run begins at *row*, its notice. */
const routineOf = (row: ChatMessage): string | undefined =>
  row.role === 'notice' && typeof row.meta?.routine === 'string' ? row.meta.routine : undefined

const ENDINGS = ['needs-you', 'not-done'] as const

/** The feed of the request the person sent last, or of the routine's run that began since. *log*: the chat's tool log,
 *  which carries each call's answer while the turn is live. */
export function desktopAgentFeed(messages: readonly ChatMessage[], log: readonly ToolActivity[] = []): DesktopAgentFeed {
  let start = 0
  let asked: ChatMessage | undefined
  for (let i = messages.length - 1; i >= 0 && !asked; i -= 1) {
    // A routine works in one chat of its own, and each run begins with its notice.
    if (isRequestRow(messages[i]) || routineOf(messages[i])) { asked = messages[i]; start = i + 1 }
  }
  const rows = messages.slice(start)
  const computer = new Set(rows.flatMap((row, i) => stepFromRow(row, i)?.id ?? []))
  const notDone = notDoneCalls(rows, log, computer)
  const steps: DesktopAgentStep[] = []
  let reply = ''
  let replyLast = false
  let streaming = false
  let ending: DesktopAgentFeed['ending']
  const routine = asked && routineOf(asked)
  for (let i = start; i < messages.length; i += 1) {
    const row = messages[i]
    const step = stepFromRow(row, i) ?? otherStep(row, i)
    if (step) {
      const callId = row.meta?.tool_call_id
      steps.push(typeof callId === 'string' && notDone.has(callId) ? { ...step, failed: true } : step)
      replyLast = false
      continue
    }
    if (row.role === 'assistant' || row.role === 'streaming') {
      const text = replyWords(row.content ?? '', row.role === 'streaming')
      if (text) { reply = text; replyLast = true; streaming = row.role === 'streaming'; ending = ENDINGS.find(e => e === row.meta?.ending) }
    }
  }
  const request = asked ? [asked.ts ?? '', asked.content ?? ''].join('\u0000') : ''
  return { steps, reply, replyLast, streaming, ending, request, ...(routine ? { routine } : {}) }
}

/** The words a step shows, in the reader's language. */
export function stepLabel(step: DesktopAgentStep): string {
  const app = step.app || i18nT('desktopAgent.step.an_app')
  switch (step.tool) {
    case 'computer_list_apps': return i18nT('desktopAgent.step.list_apps')
    case 'computer_launch_app': return i18nT('desktopAgent.step.launch_app', { app })
    case 'computer_get_state': return i18nT('desktopAgent.step.get_state', { app })
    case 'computer_click': return i18nT('desktopAgent.step.click', { app })
    case 'computer_drag': return i18nT('desktopAgent.step.drag', { app })
    case 'computer_type_text': return i18nT('desktopAgent.step.type_text', { app })
    case 'computer_press_key': return step.key
      ? i18nT('desktopAgent.step.press_key', { key: step.key, app })
      : i18nT('desktopAgent.step.press_a_key', { app })
    case 'computer_set_value': return i18nT('desktopAgent.step.set_value', { app })
    case 'computer_scroll': return i18nT('desktopAgent.step.scroll', { app })
    case 'computer_perform_action': return i18nT('desktopAgent.step.perform_action', { app })
    case 'computer_end_turn': return ''
    case 'read_file': return i18nT('desktopAgent.step.read_file')
    case 'edit_file': return i18nT('desktopAgent.step.edit_file')
    case 'run_command': return i18nT('desktopAgent.step.run_command')
    case 'search_web': return i18nT('desktopAgent.step.search_web')
    case 'read_page': return i18nT('desktopAgent.step.read_page')
    case 'browser': return i18nT('desktopAgent.step.browser')
    case 'helper': return i18nT('desktopAgent.step.helper')
    case 'reminder': return i18nT('desktopAgent.step.reminder')
    case 'memory': return i18nT('desktopAgent.step.memory')
    case 'draw': return i18nT('desktopAgent.step.draw')
    case 'own': return i18nT('desktopAgent.step.own')
    case 'connector': return i18nT('desktopAgent.step.connector', { app })
    case 'tool': return i18nT('desktopAgent.step.tool')
  }
}
