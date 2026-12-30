/**
 * Launch a KAS workflow into a VISIBLE dashboard chat.
 *
 * A KAS run's parent is a chat the user can read: KAS posts the run's summary
 * there when it ends. The launch route starts the run on that chat's own Kiro
 * Agent session (`POST /api/workflows/kas/runs`), so a launch takes one of two
 * paths:
 *
 *   - given a chat (`/workflow-run`, typed in the chat the person is in), it
 *     asks the route to start the run in that chat and creates nothing;
 *   - given none (the two Overview launch forms), it first finds or creates the
 *     "Workflows" chat folder (`/api/chat/folders`), creates a chat filed into it
 *     and titled "Workflow: <recipe>" (`POST /api/chat/slots`) with its project
 *     set to the run's project (the chat's project IS the run's project on the
 *     backend; the `createSlot` thunk applies it before the slot is published),
 *     then starts the run in that chat, and removes the chat again when the
 *     launch is refused.
 *
 * The orchestration is a plain function over injected steps so its order and
 * its rollback are tested without a store (`launchKasWorkflow.test.ts`).
 */
import { useCallback } from 'react'

import { AcceptedBodyUnreadable, ApiError } from '../../../api/apiError'
import { api, type KasRecipe, type KasRunRow } from '../../../api/client'
import { useAppDispatch, type RootState } from '../../../store'
import { clearSlotState, createSlot, dropActiveSlot } from '../../../store/chatSlice'
import { armConfirmedCloseHold, removeSlotOptimistic } from '../../../store/dashboardSlice'
import { i18nT } from '../../../i18n/t'
import { ensureChatFolder } from '../../../utils/ensureChatFolder'
import { KAS_CHAT_TITLE_PREFIX, KAS_WORKFLOWS_FOLDER } from './wireNames'

/** The folder every KAS run's chat is filed into, and the chat title prefix.
 *  Both are durable server-side names, not catalog copy (see `wireNames.ts`). */
export { KAS_CHAT_TITLE_PREFIX, KAS_WORKFLOWS_FOLDER }

export function kasChatTitle(recipeName: string): string {
  return `${KAS_CHAT_TITLE_PREFIX}${recipeName}`
}

export interface KasLaunchSteps {
  ensureFolder: () => Promise<string>
  /** Create the chat with its project already set; resolves to its slot key. */
  createChat: (opts: { title: string; folderId: string; project: string }) => Promise<string>
  launch: (body: {
    slot: string
    source: string
    inputs?: Record<string, string>
    name?: string
    runLabel?: string
    model?: string
    effort?: string
  }) => Promise<KasLaunchResult>
  /** Remove the new chat while it is still empty. The server refuses once a run belongs
   *  or may belong to it, or a turn runs, waits or was written in it, which is how a
   *  launch that created its run keeps its chat. A refusal leaves the chat, and the
   *  person in it, as they are. */
  discardChat: (slot: string) => Promise<unknown>
}

export interface KasLaunchArgs {
  recipe: Pick<KasRecipe, 'name' | 'source'>
  project: string
  inputs?: Record<string, string>
  /** The chat the run starts in; absent, a Workflows chat is created for it. */
  slot?: string
  /** Launch options: the run's display name (default: the recipe's), and the
   *  model / effort its steps run on (absent: each step's own). */
  name?: string
  model?: string
  effort?: string
}

/** The started run: the chat it runs in, its id, and the router's row for it
 *  when the route sent one. */
export interface KasLaunchResult {
  slot: string
  workflowId: string
  run?: KasRunRow
}

/** Drop blank inputs so an untouched field is "not given" rather than "". A recipe
 *  names its inputs, and `fromEntries` keeps one named `__proto__`, which an
 *  assignment by that name would lose. */
export function cleanInputs(inputs: Record<string, string> | undefined): Record<string, string> | undefined {
  if (!inputs) return undefined
  const given = Object.entries(inputs).filter(([, value]) => value.trim())
  return given.length ? Object.fromEntries(given) : undefined
}

export async function launchKasWorkflow(steps: KasLaunchSteps, args: KasLaunchArgs): Promise<KasLaunchResult> {
  const project = args.project.trim()
  if (!project) throw new Error(i18nT('apps.workflows.kas.project_required'))
  // A recipe KAS listed without a `source` cannot be launched (the launch form
  // disables the button; this guards the path regardless).
  const source = args.recipe.source
  if (!source) throw new Error(i18nT('apps.workflows.kas.not_launchable'))
  const typedName = args.name?.trim()
  const name = typedName || args.recipe.name
  const model = args.model?.trim()
  const effort = args.effort?.trim()
  const inputs = cleanInputs(args.inputs)
  const launchIn = (slot: string) =>
    steps.launch({
      slot,
      source,
      ...(inputs ? { inputs } : {}),
      name,
      // A typed display name is the run's own label in Kiro Agent (`runLabel`),
      // so the run lists, titles its steps and reports back under it.
      ...(typedName ? { runLabel: typedName } : {}),
      ...(model ? { model } : {}),
      ...(effort ? { effort } : {}),
    })
  // The chat is the person's own, so a refusal leaves it as it was.
  if (args.slot) return launchIn(args.slot)
  const folderId = await steps.ensureFolder()
  const slot = await steps.createChat({ title: kasChatTitle(name), folderId, project })
  try {
    return await launchIn(slot)
  } catch (err) {
    // A 2xx whose body could not be read: the server ACCEPTED the run, which
    // lives in this chat. Discarding it would close the chat and cancel that
    // run, so keep it and pass the error on (as `appSendWire.ts` does).
    if (err instanceof AcceptedBodyUnreadable) throw err
    // No answer from the gateway at all: a restart that dropped the launch also
    // drops its record of it, and could then discard the chat of a run that Kiro
    // Agent created and has not listed yet. So the chat stays.
    if (!(err instanceof ApiError)) throw err
    // A refused launch leaves the chat empty, and an empty "Workflow: …" chat
    // left behind would read as a run that started. But an error does not say
    // there is no run: a reply can be lost, and Kiro Agent can fail to answer the
    // run's creation or its start (a 409 here). Only the server knows, so the
    // discard is its empty-only one, which keeps a chat a run belongs to or may
    // belong to. A failed or refused cleanup must not mask the error the user
    // needs to see.
    await steps.discardChat(slot).catch(() => {})
    throw err
  }
}

/** Ask the server to discard the empty chat `slot`, then take its row, and the
 *  selection when the person is in it, away. Not `deleteSlot`, which does both
 *  before it asks: the person may have opened the new chat, and a refusal must
 *  leave them in it. */
function discardEmptyChat(slot: string) {
  return async (dispatch: ReturnType<typeof useAppDispatch>, getState: () => RootState) => {
    await api.discardChatSlot(slot)
    if (getState().chat.activeSlot === slot) {
      dispatch(dropActiveSlot())
      dispatch(clearSlotState())
    }
    dispatch(armConfirmedCloseHold(slot))
    dispatch(removeSlotOptimistic(slot))
  }
}

/** The real steps: the shared folder helper, the `createSlot` thunk (which
 *  POSTs the slot and then its project, and deletes the slot itself if the
 *  project is refused), the KAS launch route, and the server's empty-only
 *  discard for rollback. */
export function kasLaunchSteps(dispatch: ReturnType<typeof useAppDispatch>): KasLaunchSteps {
  return {
    ensureFolder: async () => {
      const id = await ensureChatFolder({
        list: () => api.chatFolders(),
        create: name => api.createChatFolder(name),
        name: KAS_WORKFLOWS_FOLDER,
      })
      if (!id) throw new Error(i18nT('apps.workflows.kas.folder_failed'))
      return id
    },
    createChat: async ({ title, folderId, project }) => {
      const slot = await dispatch(
        createSlot({ title, folder_id: folderId, project, activate: false, sessionFolder: false }),
      ).unwrap()
      return slot.key
    },
    launch: body => api.kasLaunchRun(body),
    discardChat: slot => dispatch(discardEmptyChat(slot)),
  }
}

/** `launch(args)` for components. */
export function useKasLaunch(): (args: KasLaunchArgs) => Promise<KasLaunchResult> {
  const dispatch = useAppDispatch()
  return useCallback((args: KasLaunchArgs) => launchKasWorkflow(kasLaunchSteps(dispatch), args), [dispatch])
}
