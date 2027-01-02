/**
 * What a card refusal or step failure tells the person, localized by the
 * gateway's code. A code this build does not know falls back to the message the
 * gateway (or the route) sent.
 */
import { i18nT } from '../i18n/t'
import { errorCode, type CardOp, type Card } from '../api/cards'

const REFUSALS: Record<string, () => string> = {
  owner_only: () => i18nT('components.changeCards.refusal_owner_only'),
  plan_mismatch: () => i18nT('components.changeCards.refusal_plan_mismatch'),
  changed_since_preview: () => i18nT('components.changeCards.refusal_changed_since_preview'),
  // A hook card's press, or a tick's re-preview, after its bot or folder changed.
  bot_deleted: () => i18nT('components.changeCards.refusal_hook_bot_deleted'),
  folder_moved: () => i18nT('components.changeCards.refusal_hook_folder_moved'),
  changed_since_apply: () => i18nT('components.changeCards.refusal_changed_since_apply'),
  // The Undo of a goal the card added, while a milestone serves that goal.
  goal_has_milestones: () => i18nT('components.changeCards.refusal_goal_has_milestones'),
  stale_revision: () => i18nT('components.changeCards.refusal_stale_revision'),
  card_busy: () => i18nT('components.changeCards.refusal_card_busy'),
  step_out_of_order: () => i18nT('components.changeCards.refusal_step_out_of_order'),
  undo_unavailable: () => i18nT('components.changeCards.refusal_undo_unavailable'),
  // A Connect card's sign-in with "Remember MCP sign-ins across sessions" off.
  mint_sign_in_not_saved: () => i18nT('pages.connectionsPage.mint_granted_not_saved'),
}

export interface CardProblem {
  code: string | null
  message: string
}

/** `changed_meanwhile` is a goal route's own last look, right before it writes. It means
 *  what the card's first look says for the same step, so it reads and recovers the same. */
function stepCode(code: string | null, op?: CardOp): string | null {
  if (code !== 'changed_meanwhile' || !op) return code
  return op === 'undo' ? 'changed_since_apply' : 'changed_since_preview'
}

/** What a request answered; *op* when it was a step of the card's plan. */
export function problemFrom(e: unknown, op?: CardOp): CardProblem {
  return { code: stepCode(errorCode(e), op), message: e instanceof Error ? e.message : String(e) }
}

/** The failure the gateway keeps on the card. */
export function recordedProblem(error: Card['error']): CardProblem | null {
  return error ? { code: stepCode(error.code, error.op), message: error.message } : null
}

/** What *p* tells the person. A deleted bot, and a folder that moved, are named
 *  when the card knows them. A theme card's own failure (*themePath* set) names the
 *  Settings step that shows what to fix, never the route's code. */
export function problemText(p: CardProblem, ctx?: { botName?: string; folder?: string; themePath?: string }): string {
  if (p.code === 'bot_deleted' && ctx?.botName) return i18nT('components.changeCards.refusal_hook_bot_deleted_named', { name: ctx.botName })
  if (p.code === 'folder_moved' && ctx?.folder) return i18nT('components.changeCards.refusal_hook_folder_moved_named', { folder: ctx.folder })
  const known = p.code ? REFUSALS[p.code]?.() : undefined
  if (!known && p.code && ctx?.themePath) return i18nT('components.changeCards.refusal_theme_install_failed', { path: ctx.themePath })
  return known || p.message
}

/** Refusals no retry of this card can clear: the card's bot or folder is gone. The
 *  card then offers no press, only a way to ask for a new card and to dismiss it. */
const TERMINAL = new Set(['bot_deleted', 'folder_moved'])
export const isTerminalProblem = (p: CardProblem | null): boolean => !!p?.code && TERMINAL.has(p.code)

/** A refusal that a fresh read of the card resolves. */
export function wantsRefresh(code: string | null): boolean {
  // `changed_since_apply` is not one: a re-read cannot make the undo valid again.
  // `step_out_of_order` is one: its line says to refresh the card, so the card
  // offers that refresh rather than naming a control it does not show.
  return code === 'changed_since_preview' || code === 'stale_revision' || code === 'step_out_of_order'
}
