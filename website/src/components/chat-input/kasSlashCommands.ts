/**
 * Gap 15: the Kiro Agent workflow slash commands — `/workflow-run`,
 * `/workflow-resume`, `/workflow-status`, `/workflow-cancel` — handled by the
 * client the way the IDE handles them, instead of reaching the model as prose
 * (Crew drops KAS's `available_commands_update`, so a typed `/workflow-run foo`
 * would otherwise be sent verbatim and the model might call `run_workflow`
 * itself, unvalidated).
 *
 * These names deliberately carry a hyphen so they NEVER collide with Crew's own
 * `/workflow` (the saved dynamic-workflow runner, `dashboard/chat_utils.py`) or
 * `/workflows`: `/workflow` is an exact token and `/workflow-run` is a different
 * one. The commands are only offered while the KAS preview is on (see
 * `SlashCommandMenu`), so a non-KAS chat shows none of them.
 *
 * `/workflow-run` starts the run in the chat it is typed in, on that chat's own
 * session, so a command typed with no chat open is refused like the others.
 *
 * The parser is pure; the executor takes injected effects so both are tested
 * without a store or a network.
 */
import type { KasRecipe, KasRunAction, KasRunRow } from '../../api/client'
import { runTitle } from '../workflows/kas/kasModel'

/** The four KAS workflow commands, as the menu lists them. */
export const KAS_WORKFLOW_COMMAND_NAMES = [
  '/workflow-run',
  '/workflow-resume',
  '/workflow-status',
  '/workflow-cancel',
] as const

export type KasWorkflowCommand =
  | { verb: 'run'; recipe: string; inputs: Record<string, string> }
  | { verb: 'resume' | 'cancel'; runId: string | null }
  | { verb: 'status' }

// One token: `/workflow-<verb>` then the rest of the line. The verb set is
// closed, so `/workflow-foo` is NOT one of these (returns null, falls through).
const KAS_CMD_RE = /^\/workflow-(run|resume|status|cancel)(?:\s+([\s\S]+))?$/

// `/workflow-run "<name or path>"`, `/workflow-cancel "<run name>"`: the double-quoted name at the start.
const QUOTED_NAME_RE = /^"([^"]*)"/

/** `key=value` / `key="quoted value"` pairs, the shape the IDE's recipe form
 *  serialises inputs as. A key is all of a word up to its first `=`, so a
 *  recipe's `target.region` stays whole. Bare tokens (no `=`) are ignored. The map has no
 *  prototype, so an input named `constructor` or `__proto__` is one like any
 *  other, and one that was not typed is absent. */
function parseInputs(rest: string): Record<string, string> {
  const out: Record<string, string> = Object.create(null)
  const re = /(?:^|\s)([^\s="]+)=(?:"([^"]*)"|(\S+))/g
  let m: RegExpExecArray | null
  while ((m = re.exec(rest)) !== null) {
    out[m[1]] = m[2] ?? m[3] ?? ''
  }
  return out
}

/** Parse composer text into a KAS workflow command, or null when it is not one. */
export function parseKasWorkflowCommand(raw: string): KasWorkflowCommand | null {
  const m = raw.trim().match(KAS_CMD_RE)
  if (!m) return null
  const verb = m[1]
  const rest = (m[2] ?? '').trim()
  if (verb === 'status') return { verb: 'status' }
  if (verb === 'resume' || verb === 'cancel') return { verb, runId: rest.match(QUOTED_NAME_RE)?.[1] || rest || null }
  // run: the recipe's name or source, then its `key=value` inputs. A name in
  // double quotes, as an input value is quoted, runs to the closing quote, so
  // a name or path with spaces stays whole. Otherwise the name is the first
  // whitespace-delimited token, which is also how an unclosed quote is read.
  const quoted = rest.match(QUOTED_NAME_RE)
  if (quoted) return { verb: 'run', recipe: quoted[1], inputs: parseInputs(rest.slice(quoted[0].length)) }
  const firstSpace = rest.search(/\s/)
  const recipe = firstSpace === -1 ? rest : rest.slice(0, firstSpace)
  const inputs = parseInputs(firstSpace === -1 ? '' : rest.slice(firstSpace + 1))
  return { verb: 'run', recipe, inputs }
}

/** Whether composer text is any KAS workflow command (cheap sync gate). */
export function isKasWorkflowCommand(raw: string): boolean {
  return KAS_CMD_RE.test(raw.trim())
}

/** What `/workflow-run` found for the name it was given in the chat's project:
 *  the one recipe of that name or source, or why there is none to launch. */
export type KasRecipeLookup = { recipe: KasRecipe } | { problem: 'no-project' | 'none' | 'several' }

/** The localized reasons a command is refused with, passed in so this module
 *  carries no i18n dependency. */
export interface KasWorkflowCommandReasons {
  noSlot: string
  noRun: string
  ambiguous: string
  /** `/workflow-run` with no workflow named. */
  noName: string
  noProject: string
  noRecipe: (name: string) => string
  severalRecipes: (name: string) => string
  /** A declared input the command did not fill. */
  inputsRequired: string
}

/** The effects the executor needs, injected so it is testable. */
export interface KasWorkflowCommandCtx {
  slot: string | null
  /** This chat's runs (already narrowed to its slot). */
  listRuns: () => Promise<readonly KasRunRow[]>
  control: (workflowId: string, action: KasRunAction) => Promise<unknown>
  /** Resolve the recipe the user named (by display name or opaque source) for
   *  this chat's project. */
  resolveRecipe: (nameOrSource: string) => Promise<KasRecipeLookup>
  /** Start a resolved recipe with its inputs in this chat, `slot` (the
   *  `launchKasWorkflow` flow, given the chat, so no new chat is made). */
  launch: (slot: string, recipe: KasRecipe, inputs: Record<string, string>) => Promise<unknown>
  /** Bring the Workflows view on screen, for `/workflow-status`. */
  openWorkflows: () => void
}

export interface KasWorkflowCommandResult {
  failed?: boolean
  /** A short, already-localized reason when `failed` — shown on the composer. */
  error?: string
}

const TERMINAL = new Set(['completed', 'failed', 'aborted'])

/**
 * Which run `/workflow-resume` or `/workflow-cancel` is for. `named` is what was typed
 * after it: a run's id, or its name as the chat shows it, since no row shows an id.
 * With nothing typed it is the chat's single live run, where a resume looks at the
 * paused ones first. Several that fit are reported, never guessed between.
 */
export function resolveRunTarget(
  named: string | null,
  runs: readonly KasRunRow[],
  verb: 'resume' | 'cancel' = 'cancel',
): { ok: true; runId: string } | { ok: false; reason: 'none' | 'ambiguous' } {
  const live = runs.filter(r => !TERMINAL.has(r.status) && (!named || runTitle(r) === named))
  const paused = verb === 'resume' ? live.filter(r => r.status === 'paused') : []
  const fits = paused.length > 0 ? paused : live
  if (fits.length > 1) return { ok: false, reason: 'ambiguous' }
  if (fits.length === 1) return { ok: true, runId: fits[0].workflowId }
  // No live run has that name: taken as an id, which the gateway answers for.
  return named ? { ok: true, runId: named } : { ok: false, reason: 'none' }
}

/** Run a parsed KAS workflow command. Returns a plain result the caller maps
 *  onto its own intercept type. */
export async function runKasWorkflowCommand(
  cmd: KasWorkflowCommand,
  ctx: KasWorkflowCommandCtx,
  reasons: KasWorkflowCommandReasons,
): Promise<KasWorkflowCommandResult> {
  if (cmd.verb === 'status') {
    ctx.openWorkflows()
    return {}
  }
  if (cmd.verb === 'run') {
    // Launch the named recipe with the typed inputs, or say why it cannot
    // launch as typed, so the composer keeps the command for another try. The
    // IDE treats every declared input as required, so a blank one refuses the
    // command rather than starting an under-specified run. The run starts in
    // this chat, so with no chat there is nowhere to start it.
    if (!ctx.slot) return { failed: true, error: reasons.noSlot }
    if (!cmd.recipe) return { failed: true, error: reasons.noName }
    const found = await ctx.resolveRecipe(cmd.recipe)
    if ('problem' in found) {
      const error =
        found.problem === 'no-project'
          ? reasons.noProject
          : found.problem === 'several'
            ? reasons.severalRecipes(cmd.recipe)
            : reasons.noRecipe(cmd.recipe)
      return { failed: true, error }
    }
    const { recipe } = found
    if (recipe.validationError) return { failed: true, error: recipe.validationError }
    const missing = recipe.inputs.some(input => {
      const value = cmd.inputs[input.name]
      return value === undefined || value.trim() === ''
    })
    if (missing) return { failed: true, error: reasons.inputsRequired }
    await ctx.launch(ctx.slot, recipe, cmd.inputs)
    return {}
  }
  if (!ctx.slot) return { failed: true, error: reasons.noSlot }
  const runs = await ctx.listRuns()
  const target = resolveRunTarget(cmd.runId, runs, cmd.verb)
  if (!target.ok) {
    return { failed: true, error: target.reason === 'none' ? reasons.noRun : reasons.ambiguous }
  }
  await ctx.control(target.runId, cmd.verb)
  return {}
}
