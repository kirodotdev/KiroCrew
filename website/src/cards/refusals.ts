/**
 * What a card refusal or step failure tells the person, localized by the
 * gateway's code. A code this build does not know falls back to the message the
 * gateway (or the route) sent.
 */
import { i18nT } from '../i18n/t'
import { errorCode } from '../api/cards'

const REFUSALS: Record<string, () => string> = {
  owner_only: () => i18nT('components.changeCards.refusal_owner_only'),
  plan_mismatch: () => i18nT('components.changeCards.refusal_plan_mismatch'),
  changed_since_preview: () => i18nT('components.changeCards.refusal_changed_since_preview'),
  // A hook card's press, or a tick's re-preview, after its bot or folder changed.
  bot_deleted: () => i18nT('components.changeCards.refusal_hook_bot_deleted'),
  folder_moved: () => i18nT('components.changeCards.refusal_hook_folder_moved'),
  changed_since_apply: () => i18nT('components.changeCards.refusal_changed_since_apply'),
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

export function problemFrom(e: unknown): CardProblem {
  return { code: errorCode(e), message: e instanceof Error ? e.message : String(e) }
}

/** What *p* tells the person. A deleted bot, and a folder that moved, are named
 *  when the card knows them. */
export function problemText(p: CardProblem, ctx?: { botName?: string; folder?: string }): string {
  if (p.code === 'bot_deleted' && ctx?.botName) return i18nT('components.changeCards.refusal_hook_bot_deleted_named', { name: ctx.botName })
  if (p.code === 'folder_moved' && ctx?.folder) return i18nT('components.changeCards.refusal_hook_folder_moved_named', { folder: ctx.folder })
  return (p.code && REFUSALS[p.code]?.()) || p.message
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
