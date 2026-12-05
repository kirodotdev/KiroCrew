import { i18nT } from '../../i18n/t'
import type { SlashStage } from './ChatInput'

// Per-action titles for the refused-press notice above the composer. A press
// added later gets its refusal surfaced by adding one entry here and calling
// `showRefusedPress` from its catch; the `as const` map keeps every key
// statically resolvable for the catalog-key gate. The chat page and a chat
// pane's send both title a refused slash command from this table.
export const REFUSED_PRESS_TITLE_KEYS = {
  continue: 'pages.chatPage.could_not_continue',
  regenerate: 'pages.chatPage.could_not_regenerate',
  switch_variant: 'pages.chatPage.could_not_switch_variant',
  // Two keys because the two /side failures leave different visible states: a
  // refused open leaves no panel, a refused turn leaves the panel open beside
  // the notice, and "couldn't open" over an open panel contradicts what the user sees.
  side_open: 'pages.chatPage.could_not_open_side_chat',
  side_turn: 'pages.chatPage.could_not_send_to_side_chat',
  agent_switch: 'pages.chatPage.could_not_switch_agent',
  fork: 'pages.chatPage.could_not_fork_session',
  fresh_session: 'pages.chatPage.could_not_start_fresh_session',
  repair_images: 'pages.chatPage.could_not_repair_images',
  edit_resend: 'pages.chatPage.could_not_edit_and_resend',
  // The workflows page's words for a run that did not start; the composer's
  // /workflow-run uses them so both name the same failure the same way.
  workflow_run: 'apps.workflows.workflowsPage.couldn_t_start_the_run',
  // The words the Workflows page's run controls show for a failed request;
  // a refused /workflow-resume, /workflow-cancel or /workflow-status uses them.
  workflow_control: 'pages.overview.workflowLibrary.request_failed',
} as const

/** A press whose refusal the notice above the composer titles. */
export type RefusedPressAction = keyof typeof REFUSED_PRESS_TITLE_KEYS

/** The refused-press notice for an intercepted slash command that failed. The
 *  title names the command that was refused; the message is the gateway's
 *  reason, or a fallback saying the draft is still in the composer. */
export function slashRefusal(res: { stage?: SlashStage; error?: string }): { action: RefusedPressAction; message: string } {
  if (res.stage === 'workflow') {
    return { action: 'workflow_run', message: res.error ?? '' }
  }
  if (res.stage === 'workflow_control') {
    return { action: 'workflow_control', message: res.error ?? '' }
  }
  if (res.stage === 'agent') {
    return { action: 'agent_switch', message: res.error || i18nT('pages.chatPage.agent_command_not_run') }
  }
  if (res.stage === 'fork') {
    return { action: 'fork', message: res.error ?? '' }
  }
  return {
    action: res.stage === 'turn' ? 'side_turn' : 'side_open',
    message: res.error || i18nT('pages.chatPage.side_command_not_run'),
  }
}
