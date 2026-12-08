/** The gateway's spawn-approval prompt text, split into the task and the reason.
 *
 * The prompt is `spawn_run(<task preview>)`, with a sentence ahead of it when the
 * gateway holds the start for a person (`subagent_backend_guards.with_hold_sentence`):
 * `<sentence> spawn_run(<task preview>)`. The task is the text after the FIRST
 * `spawn_run(`, minus one final `)`; the reason is whatever precedes it, trimmed.
 * Text with no `spawn_run(` is the task whole, with no reason. */
export function spawnApprovalParts(tool: string): { task: string; reason: string } {
  const marker = /spawn_run\(/.exec(tool)
  if (!marker) return { task: tool, reason: '' }
  const rest = tool.slice(marker.index + marker[0].length)
  return {
    task: rest.endsWith(')') ? rest.slice(0, -1) : rest,
    reason: tool.slice(0, marker.index).trim(),
  }
}

/** The reason a spawn approval (`spawn:<id>`) carries, or `''` for any other request.
 *
 * *text* is the server's prompt, or a permission row's `[<source>] <prompt>`, whose
 * one leading `[<source>]` tag is not part of the reason. */
export function spawnHoldReason(id: unknown, text: string): string {
  if (typeof id !== 'string' || !id.startsWith('spawn:')) return ''
  return spawnApprovalParts(text.replace(/^\[[^\]\s]*\]\s*/, '')).reason
}

/** A spawn approval's prompt as a label or title: *text* without its reason, so the
 *  task leads it as on a prompt that carries none. A leading `[<source>]` tag stays.
 *  Any other request's text, and a spawn prompt with no reason, come back unchanged. */
export function spawnPromptLabel(id: unknown, text: string): string {
  const reason = spawnHoldReason(id, text)
  if (!reason) return text
  const at = text.indexOf(reason)
  return (text.slice(0, at) + text.slice(at + reason.length).trimStart())
}
