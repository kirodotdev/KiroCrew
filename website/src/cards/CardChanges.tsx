/**
 * What a card changes, as the gateway computed it, in ONE form per row: a list
 * edit is its added / removed items as +/− chips, a scalar is old → new. A
 * list row also carries the whole list before and after; printing that beside
 * the chips said the same change twice, so the chips alone stand for it.
 */
import type { ReactNode } from 'react'
import { useScrollEdges } from '../hooks/useScrollEdges'
import { PartRestartNote, partRestartFromRows, partRestartWords } from '../components/settingRef/RestartRequiredBadge'
import { i18nT } from '../i18n/t'
import { effortLabel } from '../lib/effort'
import { fmtList } from '../i18n/format'
import type { CardAddition, CardChange } from '../api/cards'
import { CardRow } from './kindBodies'
import { CARD_AUTHOR_DEFAULT, useCardAuthor } from './cardAuthor'
import { fmtCardCron } from './scheduleText'
import { toolMeta } from '../components/crew/toolMeta'

/** Localized labels for the card fields the gateway names in `field`. */
export const FIELD_LABELS: Record<string, () => string> = {
  value: () => i18nT('components.changeCards.field_value'),
  name: () => i18nT('components.changeCards.field_name'),
  message: () => i18nT('components.changeCards.field_message'),
  cron_expr: () => i18nT('components.changeCards.field_cron_expr'),
  at: () => i18nT('components.changeCards.field_at'),
  timezone: () => i18nT('components.changeCards.field_timezone'),
  goal: () => i18nT('components.changeCards.field_goal'),
  key_results: () => i18nT('components.changeCards.field_key_results'),
  auto_approve: () => i18nT('components.changeCards.field_auto_approve'),
  enabled: () => i18nT('components.changeCards.field_enabled'),
  display_name: () => i18nT('components.changeCards.field_display_name'),
  description: () => i18nT('components.changeCards.field_description'),
  model: () => i18nT('components.changeCards.field_model'),
  reasoning_effort: () => i18nT('components.changeCards.field_reasoning_effort'),
  approval_mode: () => i18nT('components.changeCards.field_approval_mode'),
  sender: () => i18nT('components.changeCards.field_sender'),
  not_included: () => i18nT('components.changeCards.field_not_included'),
  not_imported: () => i18nT('components.changeCards.field_not_imported'),
  template_auto_approve: () => i18nT('components.changeCards.field_template_auto_approve'),
  rules: () => i18nT('components.changeCards.field_rules'),
  model_hint: () => i18nT('components.changeCards.field_model_hint'),
  import_skills: () => i18nT('components.changeCards.field_import_skills'),
  import_crons: () => i18nT('components.changeCards.field_import_crons'),
  dashboard_template: () => i18nT('components.changeCards.field_dashboard_template'),
  carried_skills: () => i18nT('components.changeCards.field_carried_skills'),
  carried_scripts: () => i18nT('components.changeCards.field_carried_scripts'),
  carried_avatar: () => i18nT('components.changeCards.field_carried_avatar'),
  workflow_command: () => i18nT('components.changeCards.field_workflow_command'),
  workflow_source: () => i18nT('components.changeCards.field_workflow_source'),
  workflow_diff: () => i18nT('components.changeCards.field_workflow_diff'),
  hook_matcher: () => i18nT('components.changeCards.field_hook_matcher'),
  hook_command: () => i18nT('components.changeCards.field_hook_command'),
  hook_does: () => i18nT('components.changeCards.field_hook_does'),
  hook_effect: () => i18nT('components.changeCards.field_hook_effect'),
  hook_block_message: () => i18nT('components.changeCards.field_hook_block_message'),
  // App, skill and plugin cards (`change_card_app_plans`, `change_card_skill_plans`).
  app_state: () => i18nT('components.changeCards.field_app_state'),
  app_name: () => i18nT('components.changeCards.field_app_name'),
  app_version: () => i18nT('components.changeCards.field_app_version'),
  app_trust: () => i18nT('components.changeCards.field_app_trust'),
  app_data: () => i18nT('components.changeCards.field_app_data'),
  skill_name: () => i18nT('components.changeCards.field_skill_name'),
  skill_state: () => i18nT('components.changeCards.field_skill_state'),
  plugin_skill: () => i18nT('components.changeCards.field_plugin_skill'),
  skill_from: () => i18nT('components.changeCards.field_skill_from'),
  plugin_folder: () => i18nT('components.changeCards.field_plugin_folder'),
  // A skill removal's folder: the skill's key, which no other skill shares.
  skill_folder: () => i18nT('components.changeCards.field_skill_folder'),
  plugin_server: () => i18nT('components.changeCards.field_plugin_server'),
  plugin_not_imported: () => i18nT('components.changeCards.field_plugin_not_imported'),
}

/** The rows whose value is a code the gateway sends (`change_card_app_plans.INSTALLED`, …),
 *  and the words for each; an app switch row is labelled with the app's own name. */
const VALUE_CODE_FIELDS: ReadonlySet<string> = new Set(['app_state', 'skill_state', 'app_data', 'app_switch'])
const VALUE_CODES: Record<string, () => string> = {
  not_installed: () => i18nT('components.changeCards.value_not_installed'),
  installed: () => i18nT('components.changeCards.value_installed'),
  removed: () => i18nT('components.changeCards.value_removed'),
  kept: () => i18nT('components.changeCards.value_kept'),
  on: () => i18nT('components.changeCards.value_on'),
  off: () => i18nT('components.changeCards.value_off'),
}

/** The import rows whose text the crewmate reads every turn: shown whole, line breaks kept. */
const FULL_TEXT_FIELDS: ReadonlySet<string> = new Set(['rules', 'description', 'import_crons'])

/** A workflow card's script: code, shown whole in a scrolling block. */
const CODE_FIELDS: ReadonlySet<string> = new Set(['workflow_source'])

type DiffLineKind = 'add' | 'remove' | 'context'

const DIFF_ROW: Record<DiffLineKind, string> = {
  add: 'bg-ok-subtle',
  remove: 'bg-danger-subtle',
  context: '',
}

/** The row the server puts where a hunk starts (`⋯ lines A-B ⋯`, or `⋯ after line A ⋯`
 *  for a hunk that only removes lines), numbered as the script block is. Script lines
 *  always start with `+`, `-` or a space, so this shape is never one of them. */
const DIFF_GAP_RE = /^\u22ef lines (\d+)-(\d+) \u22ef$/
const DIFF_GAP_AFTER_RE = /^\u22ef after line (\d+) \u22ef$/

type DiffGapRow = { kind: 'gap'; start: string; end: string } | { kind: 'gap'; after: string }

/** One line of the server's header-free unified diff: its kind and its source text,
 *  or the lines a hunk separator names. The server sends the whole diff or refuses
 *  the card, so every other line is a script line. */
function diffLine(line: string): { kind: DiffLineKind; text: string } | DiffGapRow {
  const gap = DIFF_GAP_RE.exec(line)
  if (gap) return { kind: 'gap', start: gap[1], end: gap[2] }
  const after = DIFF_GAP_AFTER_RE.exec(line)
  if (after) return { kind: 'gap', after: after[1] }
  if (line.startsWith('+')) return { kind: 'add', text: line.slice(1) }
  if (line.startsWith('-')) return { kind: 'remove', text: line.slice(1) }
  return { kind: 'context', text: line.startsWith(' ') ? line.slice(1) : line }
}

/** Where unchanged lines are left out before a hunk: a dashed, muted, centered row
 *  in the sans face, so it never reads as a script line. Its visible text and its
 *  separator label both say lines were hidden and name the lines that follow. */
function DiffGap({ row }: { row: DiffGapRow }) {
  const [label, text] = 'after' in row
    ? [
        i18nT('components.changeCards.diff_gap_after_label', { line: row.after }),
        i18nT('components.changeCards.diff_gap_after', { line: row.after }),
      ]
    : [
        i18nT('components.changeCards.diff_gap_label', { start: row.start, end: row.end }),
        i18nT('components.changeCards.diff_gap', { start: row.start, end: row.end }),
      ]
  return (
    <div
      role="separator"
      aria-label={label}
      data-testid="change-card-diff-gap"
      className="my-0.5 flex border-y border-dashed border-border bg-bg py-0.5 font-sans text-[11px] italic leading-4 text-muted"
    >
      {/* Pinned to the block's left edge: the row is as wide as the longest
          script line, and a label placed by that width could sit out of view. */}
      <span className="sticky left-0 flex items-center gap-2 px-5">
        <span aria-hidden="true">{'\u22ef'}</span>
        <span aria-hidden="true">{text}</span>
        <span aria-hidden="true">{'\u22ef'}</span>
      </span>
    </div>
  )
}

/** A script line's text, never wrapped: a wrapped tail would start at column 0 of
 *  the next row and read as a line of its own at another indent. A long line
 *  scrolls sideways instead. */
const CODE_TEXT = 'whitespace-pre pr-2'

/** A code box that scrolls sideways, and says so. Its scrollbar stays hidden until
 *  scrolled, so a line running past the right edge would read as ending there:
 *  the clipped edge fades (`edge-fade-x`) and a line under the box says some
 *  lines continue, measured rather than guessed from the line lengths. */
function useCodeOverflow() {
  const [attach, edges, , attachContent] = useScrollEdges<HTMLElement>()
  const fade = { 'data-fade-left': edges.left ? 'true' : undefined, 'data-fade-right': edges.right ? 'true' : undefined }
  const note = edges.left || edges.right
    ? <p data-testid="change-card-code-overflow" className="mt-1 text-[11px] leading-4 text-muted">{i18nT('components.changeCards.code_scrolls')}</p>
    : null
  return { attach, attachContent, fade, note }
}

/** A workflow update's script diff, one row per line: the +/− mark sits in its
 *  own gutter, and each row keeps its line whole, scrolling sideways. */
function ScriptDiff({ diff }: { diff: string }) {
  const overflow = useCodeOverflow()
  return (
    <>
    <div ref={overflow.attach} {...overflow.fade} data-testid="change-card-diff" className="edge-fade-x mt-1 overflow-x-auto rounded bg-bg-hover py-1 font-mono text-[12px] leading-4">
      <div ref={overflow.attachContent} className="w-max min-w-full">
        {diff.split('\n').map((line, i) => {
          const parsed = diffLine(line)
          // A hunk that opens at line 1 hides nothing above it, so it gets no row.
          if (parsed.kind === 'gap') return 'start' in parsed && parsed.start === '1' ? null : <DiffGap key={i} row={parsed} />
          const { kind, text } = parsed
          return (
            <div key={i} data-testid="change-card-diff-line" data-kind={kind} className={`flex px-1 ${DIFF_ROW[kind]}`}>
              <span aria-hidden="true" data-testid="change-card-diff-mark" className="mr-1 w-4 shrink-0 select-none border-r border-border text-center">
                {kind === 'add' ? '+' : kind === 'remove' ? '−' : ''}
              </span>
              {kind === 'add' && <span className="sr-only">{i18nT('components.changeCards.added')} </span>}
              {kind === 'remove' && <span className="sr-only">{i18nT('components.changeCards.removed')} </span>}
              <span data-testid="change-card-line-text" className={CODE_TEXT}>{text || '\u00a0'}</span>
            </div>
          )
        })}
      </div>
    </div>
    {overflow.note}
    </>
  )
}

/** Shell punctuation a long command may break after when no space is near. */
const COMMAND_BREAK_AFTER = /([/|;&,=:(])/

/** *line* with a break opportunity (`<wbr>`) after each shell punctuation mark. A
 *  `<wbr>` adds no character, so copying the command gets exactly its text. */
function commandBreaks(line: string) {
  const parts = line.split(COMMAND_BREAK_AFTER)
  return parts.map((part, i) => (i % 2 === 1 ? <span key={i}>{part}<wbr /></span> : part))
}

/** A hook card's command, wrapped: every character stays in view, a source line
 *  keeps one number, and a wrapped part hangs two columns in so it reads as the
 *  same line continuing, not a new one. A line wraps at spaces and after shell
 *  punctuation first; it breaks inside a word only when one word is wider than the
 *  line (`overflow-wrap: anywhere`). */
function WrappedScriptBlock({ source }: { source: string }) {
  return (
    <pre data-testid="change-card-code" data-wrapped="" className="m-0 mt-1 rounded bg-bg-hover py-1 font-mono text-[12px] leading-4">
      {source.split('\n').map((line, i) => (
        <span key={i} data-testid="change-card-code-line" className="flex">
          <span aria-hidden="true" data-testid="change-card-line-number" className="w-[5ch] shrink-0 select-none border-r border-border pr-1 text-right text-muted">
            {i + 1}
          </span>
          <span data-testid="change-card-line-text" className="min-w-0 flex-1 whitespace-pre-wrap [overflow-wrap:anywhere] pl-[calc(0.5rem+2ch)] [text-indent:-2ch]">{line ? commandBreaks(line) : '\u00a0'}</span>
        </span>
      ))}
    </pre>
  )
}

/** A workflow card's whole script, one numbered row per source line, so how many
 *  lines there are and where each starts is read off the gutter, not the wrapping. */
function ScriptBlock({ source }: { source: string }) {
  // Rows are spans: a <pre> holds phrasing content only.
  const overflow = useCodeOverflow()
  return (
    <>
    <pre ref={overflow.attach} {...overflow.fade} data-testid="change-card-code" className="edge-fade-x m-0 mt-1 overflow-x-auto rounded bg-bg-hover py-1 font-mono text-[12px] leading-4">
      <span ref={overflow.attachContent} className="block w-max min-w-full">
        {source.split('\n').map((line, i) => (
          <span key={i} data-testid="change-card-code-line" className="flex">
            <span aria-hidden="true" data-testid="change-card-line-number" className="w-[5ch] shrink-0 select-none border-r border-border pr-1 text-right text-muted">
              {i + 1}
            </span>
            <span data-testid="change-card-line-text" className={`pl-2 ${CODE_TEXT}`}>{line || '\u00a0'}</span>
          </span>
        ))}
      </span>
    </pre>
    {overflow.note}
    </>
  )
}

/** One imported cron: its name, schedule and that it lands paused, then the
 *  full message it sends (or its script) and its time zone, so two crons that
 *  would do different things never read the same. */
function importCronText(job: unknown): string {
  const o = (job && typeof job === 'object' ? job : {}) as {
    name?: unknown; cron_expr?: unknown; message?: unknown; script?: unknown; timezone?: unknown
  }
  const when = typeof o.cron_expr === 'string' ? fmtCardCron(o.cron_expr) : ''
  const lines = [
    typeof o.message === 'string' ? o.message : '',
    typeof o.script === 'string' ? o.script : '',
    typeof o.timezone === 'string' && o.timezone ? i18nT('components.changeCards.import_cron_timezone', { tz: o.timezone }) : '',
  ].filter(Boolean)
  return i18nT('components.changeCards.import_cron_paused', { name: String(o.name ?? ''), when, detail: lines.join('\n') }).trimEnd()
}

/** One skill reference: the skill and the app it comes from. */
function importSkillText(ref: unknown): string {
  const o = (ref && typeof ref === 'object' ? ref : {}) as { name?: unknown; source?: unknown }
  const app = typeof o.source === 'string' && o.source.startsWith('app:') ? o.source.slice(4) : ''
  return i18nT('components.changeCards.import_skill_app', { name: String(o.name ?? ''), app })
}

/** One carried skill: its name and how many files it brings (each shown in full below). */
function carriedSkillText(skill: unknown): string {
  const o = (skill && typeof skill === 'object' ? skill : {}) as { name?: unknown; files?: unknown }
  const count = Array.isArray(o.files) ? o.files.length : 0
  return i18nT('components.changeCards.carried_skill_files', { name: String(o.name ?? ''), count })
}

/** One inherited MCP server, said as what it reaches: a service's host or a local program. */
function reachText(r: unknown): string {
  const o = (r && typeof r === 'object' ? r : {}) as { name?: unknown; host?: unknown; command?: unknown }
  const name = String(o.name ?? '')
  if (typeof o.host === 'string' && o.host) return i18nT('components.changeCards.reach_remote', { name, host: o.host })
  if (typeof o.command === 'string' && o.command) return i18nT('components.changeCards.reach_local', { name, command: o.command })
  return name
}

/** The servers a widen row names, for the warning above the rows. */
export function reachNames(v: unknown): string {
  if (Array.isArray(v)) return fmtList(v.map(r => String((r as { name?: unknown })?.name ?? r)))
  return typeof v === 'string' ? v : ''
}

/** Where the owner changes which servers new crewmates use unasked. */
export const TEMPLATES_HREF = '/capabilities?tab=templates'

/** The parts an import card says it leaves out, sent as codes. */
const LEFT_OUT_LABELS: Record<string, () => string> = {
  crons: () => i18nT('components.changeCards.left_crons'),
  keyResults: () => i18nT('components.changeCards.left_key_results'),
  avatar: () => i18nT('components.changeCards.left_avatar'),
  model: () => i18nT('components.changeCards.left_model'),
  dashboardTemplate: () => i18nT('components.changeCards.left_dashboard'),
}

/** The approval modes a crewmate's own chat can be set to, in the picker's words. */
const APPROVAL_MODE_LABELS: Record<string, () => string> = {
  normal: () => i18nT('components.approvalModePicker.normal_label'),
  trust_reads: () => i18nT('components.approvalModePicker.reads_label'),
  trust: () => i18nT('components.approvalModePicker.trust_label'),
}

/** What the mode the card asks for means for the crewmate, one line: this is
 *  the permission the user is approving, so the card says it rather than
 *  leaving the reader to look the word up. */
const APPROVAL_MODE_HINTS: Record<string, () => string> = {
  normal: () => i18nT('components.changeCards.approval_mode_hint_normal'),
  trust_reads: () => i18nT('components.changeCards.approval_mode_hint_trust_reads'),
  trust: () => i18nT('components.changeCards.approval_mode_hint_trust'),
}

/** A line under a row's value explaining what the new value means, when the field has one. */
export function changeHint(c: CardChange): string | null {
  if (c.field === 'approval_mode' && typeof c.after === 'string' && APPROVAL_MODE_HINTS[c.after]) return APPROVAL_MODE_HINTS[c.after]()
  if (c.field === 'import_approval') return i18nT('components.changeCards.approval_hint_import')
  return null
}

/** A row's label: the localized field name when known, else the gateway's. */
export function changeLabel(c: CardChange): string {
  if (c.field === 'goal' && typeof c.number === 'number') return i18nT('pages.membersPage.goals_goal_number', { number: c.number })
  if (c.field === 'import_approval') return FIELD_LABELS.approval_mode()
  return (c.field && FIELD_LABELS[c.field]?.()) || c.label
}

/** A matcher made only of plain tool names, alone or joined by `|`. */
const MATCHER_TOOL_NAMES = /^[\w@./-]+(\|[\w@./-]+)*$/
/** KAS's name for the shell tool; it reads as the same tool as `execute_bash`. */
const TOOL_ALIASES: Record<string, string> = { shell: 'execute_bash' }

/** Plain tool names in the words the agent's Tools list uses ("Run shell commands"),
 *  once each; an id with no such words (an MCP tool) stays as written. */
function toolNamesInWords(matcher: string): string {
  // Own keys only: a tool named `toString` must not read an inherited function.
  const labels = matcher.split('|').map(id => toolMeta(Object.hasOwn(TOOL_ALIASES, id) ? TOOL_ALIASES[id] : id).label)
  return fmtList([...new Set(labels)], { type: 'disjunction' })
}

/** A row's value as the Schedule page would show it: cron reads as a clock and
 *  days, plus the recurrence the card must always state. */
function changeValue(c: CardChange, v: unknown): string {
  if (c.field === 'cron_expr' && typeof v === 'string') return fmtCardCron(v)
  if (c.field && VALUE_CODE_FIELDS.has(c.field) && typeof v === 'string' && Object.hasOwn(VALUE_CODES, v)) return VALUE_CODES[v]()
  // What a hook does when it matches, from its event: the system's words, not the agent's.
  // It names the card's own "Runs before" row, the steps it checks, not "the call".
  if (c.field === 'hook_effect' && v === 'can_stop') return i18nT('components.changeCards.hook_effect_can_stop', { runs_before: i18nT('components.changeCards.field_hook_matcher') })
  // A hook's empty matcher means it runs before every tool call.
  if (c.field === 'hook_matcher' && v === '') return i18nT('components.changeCards.hook_matcher_all')
  // Plain tool names read as the tools' own words, alternatives as "a or b", not as code.
  if (c.field === 'hook_matcher' && typeof v === 'string' && MATCHER_TOOL_NAMES.test(v)) return toolNamesInWords(v)
  // An effort level is a code identifier on the wire; "" is the inherit
  // sentinel, which the crew editor also labels as inherited.
  if (c.field === 'reasoning_effort' && typeof v === 'string') return v === '' ? i18nT('pages.kiroCrewAgentsPage.inherited') : effortLabel(v)
  // An approval mode is a code identifier on the wire; the card shows the word
  // the picker shows for it, so "trust" reads as the same thing in both places.
  if ((c.field === 'approval_mode' || c.field === 'import_approval') && typeof v === 'string' && APPROVAL_MODE_LABELS[v]) return APPROVAL_MODE_LABELS[v]()
  // Codes on the wire, so the words are in the reader's language.
  if (c.field === 'not_included' && v === 'private') return i18nT('components.changeCards.not_included_private')
  if (c.field === 'template_auto_approve' && Array.isArray(v)) return v.map(reachText).join('; ')
  if (c.field === 'not_imported' && Array.isArray(v)) return fmtList(v.map(code => LEFT_OUT_LABELS[String(code)]?.() ?? String(code)))
  if (c.field === 'import_crons' && Array.isArray(v)) return v.map(importCronText).join('\n')
  if (c.field === 'import_skills' && Array.isArray(v)) return fmtList(v.map(importSkillText))
  if (c.field === 'carried_skills' && Array.isArray(v)) return fmtList(v.map(carriedSkillText))
  if (c.field === 'carried_scripts' && Array.isArray(v)) return fmtList(v.map(s => String((s as { file?: unknown })?.file ?? '')))
  if (c.field === 'carried_avatar' && v && typeof v === 'object') return i18nT('components.changeCards.carried_avatar_kind', { type: String((v as { type?: unknown }).type ?? '') })
  return formatCardValue(v)
}

export function formatCardValue(v: unknown): string {
  if (v === undefined || v === null || v === '') return i18nT('components.changeCards.empty_value')
  if (typeof v === 'string') return v
  if (typeof v === 'number' || typeof v === 'boolean') return String(v)
  if (Array.isArray(v) && v.every(item => typeof item === 'string')) {
    // A string-list setting (e.g. hidden models): read as a list, not JSON.
    return v.length ? fmtList(v as string[], { style: 'narrow' }) : i18nT('components.changeCards.empty_value')
  }
  try {
    return JSON.stringify(v)
  } catch {
    return String(v)
  }
}

/** True when the row is a list edit: its items, not its whole list, are the change. */
export function isListChange(c: CardChange): boolean {
  return !!(c.add?.length || c.remove?.length)
}

const CHIP = 'inline-flex max-w-full items-baseline rounded px-1.5 text-[12px] leading-5 text-text [overflow-wrap:anywhere]'

/** Marks where an emphasised value sits inside a translated sentence. */
const SLOT = '\u0000'

/** `key` translated with `value` drawn by `wrap` in its place, so a sentence
 *  keeps its word order in every language and the value is still emphasised. */
function sentenceWith(key: string, vars: Record<string, unknown>, slot: string, wrap: (v: string) => ReactNode): ReactNode {
  const parts = i18nT(key, { ...vars, [slot]: SLOT }).split(SLOT)
  return parts.flatMap((part, i) => (i === 0 ? [part] : [<span key={i}>{wrap(String(vars[slot] ?? ''))}</span>, part]))
}

const strong = (v: string) => <strong className="font-semibold [overflow-wrap:anywhere]">{v}</strong>
const code = (v: string) => <code className="font-mono text-[12px] [overflow-wrap:anywhere]">{v}</code>

/** One addition of a capabilities card, as a plain line: what the worker gets,
 *  where it comes from, and what runs without asking. */
export function AdditionLine({ addition, name }: { addition: CardAddition; name: string }) {
  if (addition.kind === 'skill') {
    return (
      <p data-card-row="" data-testid="change-card-addition" className="m-0 py-2 text-[13px] leading-5 text-text">
        {sentenceWith('components.changeCards.addition_skill', { name, skill: addition.name }, 'skill', strong)}
      </p>
    )
  }
  const from = addition.origin === 'gateway'
    ? i18nT('components.changeCards.addition_from_gateway')
    : addition.origin === 'registry'
      ? addition.registry_name
        ? i18nT('components.changeCards.addition_from_source', { source: addition.registry_name, id: addition.registry_id ?? '', name })
        : i18nT('components.changeCards.addition_from_registry', { id: addition.registry_id ?? '', name })
      : i18nT('components.changeCards.addition_from_card', { name })
  const tools = addition.auto_approve
  return (
    <p data-card-row="" data-testid="change-card-addition" className="m-0 py-2 text-[13px] leading-5 text-text">
      {sentenceWith('components.changeCards.addition_server', { name, server: addition.name }, 'server', strong)}
      {' '}{from}{' '}
      {addition.auto_approve_all
        ? i18nT('components.changeCards.addition_runs_all_unasked')
        : tools.length
        ? sentenceWith('components.changeCards.addition_runs_unasked', { tools: fmtList(tools, { style: 'narrow' }) }, 'tools', code)
        : i18nT('components.changeCards.addition_no_new_grants')}
    </p>
  )
}

/** One main row. The gateway sends a part restart as rows (`restarts_part`,
 *  `restart_interrupts`, and `restart_scope` when it reaches every chat) worded in
 *  English; a part this bundle has words for reads as one localized note, and a part it
 *  does not know keeps the gateway's rows. */
function MainRow({ c, author, wide, restored }: { c: CardChange; author: string; wide: boolean; restored: boolean }) {
  if (c.addition) return <AdditionLine addition={c.addition} name={author} />
  if (c.field === 'restarts_part' || c.field === 'restart_interrupts' || c.field === 'restart_scope') {
    const words = partRestartWords(c.part)
    if (words) {
      return c.field === 'restarts_part'
        ? <PartRestartNote words={words} wide={wide} testId="change-card-part-restart" />
        : null
    }
  }
  return <ChangeRow c={c} restored={restored} />
}

/** *restored*: the card was undone, so each row reads as the change the Undo made: the
 *  value the card had written, muted, then the earlier one, which holds again,
 *  emphasised. A strike alone was read as the change still holding. */
export function CardChanges({ changes, restored = false }: { changes: CardChange[]; restored?: boolean }) {
  const author = useCardAuthor()
  const main = changes.filter(c => !c.detail)
  const details = changes.filter(c => c.detail)
  const wide = partRestartFromRows(main)?.wide ?? false
  return (
    <>
      {main.map((c, i) => <MainRow key={`${c.addition ? 'add-' : ''}${c.label}-${i}`} c={c} author={author} wide={wide} restored={restored} />)}
      {details.length > 0 && (
        <details data-card-row="" data-testid="change-card-details" className="py-2">
          <summary className="cursor-pointer text-[12px] leading-5 text-muted hover:text-text">
            {i18nT('components.changeCards.details')}
          </summary>
          <div className="[&>[data-card-row]+[data-card-row]]:border-t [&>[data-card-row]+[data-card-row]]:border-border">
            {details.map((c, i) => <ChangeRow key={`${c.label}-${i}`} c={c} restored={restored} />)}
          </div>
        </details>
      )}
    </>
  )
}

/** True when the row has no previous value to show, so it reads as an add:
 *  the gateway sent no `before`, or one that would only print "(empty)". A
 *  field that names its empty value (an inherited effort) keeps old → new. */
export function isAddChange(c: CardChange): boolean {
  if (c.before === undefined) return true
  const empty = c.before === null || c.before === '' || (Array.isArray(c.before) && c.before.length === 0)
  return empty && changeValue(c, c.before) === i18nT('components.changeCards.empty_value')
}

/** The class of a written value: emphasised while it holds, muted once undone. A row
 *  with no earlier value states a fact (an uninstall's "Its data: kept"), so an undone
 *  card shows it plain. A list's added chip is struck once undone. */
const WRITTEN = 'font-medium'
const UNDONE = 'text-muted line-through'
const afterClass = (restored: boolean, showBefore: boolean) => (restored ? (showBefore ? 'text-muted' : '') : WRITTEN)

function ChangeRow({ c, restored }: { c: CardChange; restored: boolean }) {
  const showBefore = !isAddChange(c)
  // An undone card reads its row as the Undo's own change: written value → earlier value.
  const reversed = restored && showBefore
  const arrow = (
    <>
      <span aria-hidden="true" className="text-muted">→</span>
      <span className="sr-only">{i18nT('components.changeCards.becomes')}</span>
    </>
  )
  const afterValue = c.after !== undefined && (
    <span data-testid="change-card-after" className={`${afterClass(restored, showBefore)} [overflow-wrap:anywhere]${c.field && FULL_TEXT_FIELDS.has(c.field) ? ' whitespace-pre-wrap' : ''}`}>
      {changeValue(c, c.after)}
    </span>
  )
  const author = useCardAuthor()
  // The Does row is the proposing bot's own words, so it is labelled as theirs.
  const label = c.field === 'hook_does'
    ? (author !== CARD_AUTHOR_DEFAULT ? i18nT('components.changeCards.field_hook_does_named', { name: author }) : i18nT('components.changeCards.field_hook_does'))
    : changeLabel(c)
  return (
    <CardRow label={label}>
      {isListChange(c) ? (
        <ul className="m-0 flex list-none flex-wrap gap-1.5 p-0" data-testid="change-card-items">
          {(c.add ?? []).map((v, j) => (
            <li key={`a${j}`} className={`${CHIP} bg-ok-subtle${restored ? ` ${UNDONE}` : ''}`}>
              <span aria-hidden="true">+&nbsp;</span><span className="sr-only">{i18nT('components.changeCards.added')} </span>{formatCardValue(v)}
            </li>
          ))}
          {(c.remove ?? []).map((v, j) => (
            <li key={`r${j}`} className={`${CHIP} bg-danger-subtle${restored ? ' font-medium' : ''}`}>
              <span aria-hidden="true">−&nbsp;</span><span className="sr-only">{i18nT('components.changeCards.removed')} </span>{formatCardValue(v)}
            </li>
          ))}
        </ul>
      ) : c.field === 'workflow_diff' && typeof c.after === 'string' ? (
        <ScriptDiff diff={c.after} />
      ) : c.field === 'hook_command' && typeof c.after === 'string' ? (
        <WrappedScriptBlock source={c.after} />
      ) : c.field === 'plugin_server' && typeof c.after === 'string' ? (
        // The helper's name and the command that starts it (`name: command`), as code.
        <code data-testid="change-card-command" className="block rounded bg-bg-hover px-1.5 py-0.5 font-mono text-[12px] leading-5 whitespace-pre-wrap [overflow-wrap:anywhere]">{c.after}</code>
      ) : c.field && CODE_FIELDS.has(c.field) && typeof c.after === 'string' ? (
        <ScriptBlock source={c.after} />
      ) : (c.before !== undefined || c.after !== undefined) && (
        <>
          <span className="inline-flex max-w-full flex-wrap items-baseline gap-x-1.5" data-testid="change-card-value">
            {reversed && afterValue}
            {reversed && arrow}
            {showBefore && <span data-testid="change-card-before" className={`${restored ? 'font-medium text-text' : 'text-muted'} [overflow-wrap:anywhere]`}>{changeValue(c, c.before)}</span>}
            {showBefore && !reversed && arrow}
            {!reversed && afterValue}
          </span>
          {changeHint(c) && (
            <span className="block text-[12px] leading-4 text-muted" data-testid="change-card-hint">{changeHint(c)}</span>
          )}
          {c.field === 'template_auto_approve' && (
            <a className="block text-[12px] leading-4 text-accent underline" href={TEMPLATES_HREF} data-testid="change-card-template-link">{i18nT('components.changeCards.template_link')}</a>
          )}
        </>
      )}
    </CardRow>
  )
}
