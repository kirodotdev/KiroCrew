import { createChatForView, handOffUnstagedPrefill } from '../../lib/createdChatView'
import type { AppDispatch, RootState } from '../../store'
import type { ChatSlot } from '../../types'

/** The source session's settings the new session carries. */
export type InitialPromptSource = Pick<ChatSlot, 'agent' | 'agent_kind' | 'project' | 'folder_id'> | undefined

/**
 * "Draft a new session from this prompt" (#25977): open a fresh session on the
 * source session's agent, project and sidebar folder, with `prompt` in its
 * composer, unsent. Resolves `true` once the new session took the view (the
 * host then closes its menu), `false` when the session was created but the
 * user had moved to another session meanwhile: it stays listed, nothing is put
 * in the composer they are looking at, and the prompt staged on the create
 * reaches the new session's composer only if they open it soon after (the
 * staged prefill's own lifetime). Throws when no session was created.
 */
export async function startFromInitialPrompt(
  dispatch: AppDispatch,
  getState: () => RootState,
  { prompt, source, mode }: { prompt: string; source: InitialPromptSource; mode?: string },
): Promise<boolean> {
  const agent = source?.agent || undefined
  const agentKind = agent ? (source?.agent_kind || undefined) : undefined
  const project = source?.project || undefined
  // One create names the agent, its namespace and the project together, through
  // the shared create-and-show path: the server resolves the agent inside that
  // project, so an agent defined only in its `.kiro/agents` is found, and the
  // session is born on it. Picking the agent after a create would move a
  // session born on the default agent, and a conductor there makes the new
  // session a conductor mode root the lock refuses to move (#45816). The
  // prompt rides the create as `prefill`, which the slot restore delivers once
  // to the new session's composer, merged with anything typed while the create
  // ran.
  const view = await createChatForView(dispatch, getState, {
    agent,
    agent_kind: agentKind,
    mode,
    folder_id: source?.folder_id,
    ...(project ? { project, projectAtCreate: true } : {}),
    prefill: prompt,
  })
  if (!view.shown) return false
  handOffUnstagedPrefill(dispatch, view.slot.key, prompt, view.prefillStaged)
  return true
}
