/**
 * Tell the gateway what became of a Run in terminal click, so the chat the command
 * came from hears it (`POST /api/chat/slots/{slot}/terminal-run`,
 * `dashboard/handlers/mate_terminal_run.py`). A run that names its terminal tab
 * (`sessionId`) is watched by the gateway until it ends, and its exit code and
 * output tail reach that chat in a turn the gateway starts; otherwise a crewmate's
 * own thread is told, and any other chat gets a row saying its agent cannot see it.
 *
 * Fire and forget: it never navigates, never shows anything, and a failed request
 * is dropped. The run itself has already happened (or not) by the time this is sent.
 */

import { apiTransport } from '../api/apiTransport'

export type TerminalRunOutcome = 'ran' | 'copied' | 'failed'
export type TerminalRunReason = 'not_ready' | 'remote_chat' | 'no_tab' | 'not_sent' | 'copy_failed'
/** `composer`: a `!` command typed in the message box; sent only for a run. */
export type TerminalRunSource = 'run_yourself' | 'code_block' | 'composer'

/** Path of the note route, with the slot key encoded the way the request sends it. */
export const terminalRunNotePath = (slot: string): string =>
  '/api/chat/slots/' + encodeURIComponent(slot) + '/terminal-run'

export function noteTerminalRun(
  slot: string,
  note: { command: string; outcome: TerminalRunOutcome; reason?: TerminalRunReason; source: TerminalRunSource; sessionId?: string },
): void {
  if (!slot || !note.command) return
  try {
    void apiTransport.request(terminalRunNotePath(slot), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        command: note.command, outcome: note.outcome, reason: note.reason ?? '', source: note.source,
        ...(note.sessionId ? { session_id: note.sessionId } : {}),
      }),
    }).catch(() => undefined)
  } catch {
    // No fetch in this environment: nothing to tell.
  }
}
