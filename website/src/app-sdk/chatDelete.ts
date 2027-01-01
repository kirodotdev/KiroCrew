/**
 * `useChatLauncher().requestDelete`: an app's page asks for the delete of a chat it may
 * launch, and the person decides. The question is the dashboard's own dialog, drawn
 * outside the app's tree, and nothing is sent before its button is pressed.
 *
 * It is the person's own delete, so it is refused to whoever may not delete that chat,
 * and the gateway also holds it to the app's `permissions.chatLaunch`
 * (`dashboard/app_chat_launch.app_delete_refusal`). The dialog keeps a page from deleting
 * by accident; app code runs in the dashboard's document, so it is not a boundary
 * against a hostile app (see the trust model).
 */
import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import { askAppConfirm } from '../lib/appConfirm'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { store } from '../store'
import { noteUnsavedLinkRelease } from '../store/chatSlice'
import { CHANNEL_LINK_RELEASE_UNSAVED_CODE, deleteErrorBody } from '../utils/historyDeleteRefusal'
import { removePromptStashKeys, snapshotPromptStash } from '../utils/promptStash'
import { sessionDisplayTitle } from '../utils/sessionDisplayTitle'
import { readAskingApp } from './browserSites'

/** `deleted`: no history of the chat is left. `kept`: the person said no, or was not asked. */
export type ChatDeleteOutcome = 'deleted' | 'kept'

/** One question at a time: a second ask while one is open answers `kept`. */
let asking = false
registerModuleStateReset(() => { asking = false })

/** *onScreen* is false once the asking page has left the screen: its question would open
 *  over the page the person went to, so it is not asked. */
export async function requestChatDelete(app: string, slotKey: string, onScreen: () => boolean): Promise<ChatDeleteOutcome> {
  if (asking) return 'kept'
  asking = true
  try {
    const sessionKey = `dashboard:${slotKey}`
    const slot = store.getState().dashboard.slots.find(s => s.key === slotKey)
    const chat = slot ?? await api.sessionMeta(sessionKey)
    if (!chat) return 'deleted'
    const lines = [i18nT('appSdk.chatDelete.asked_by', { app: (await readAskingApp(app)).displayName })]
    if (slot?.running) lines.push(i18nT('appSdk.chatDelete.running'))
    if (!onScreen()) return 'kept'
    const ok = await askAppConfirm({
      title: i18nT('appSdk.chatDelete.title', { title: sessionDisplayTitle(chat) }),
      body: lines.join('\n'),
      confirmLabel: i18nT('appSdk.chatDelete.confirm'),
    })
    if (!ok) return 'kept'
    // The gateway answers `ok: false` for a chat with no saved history yet, and an error
    // status (a rejection here) while a chat it could not delete is still there.
    // The prompts parked in this chat go with it, as for every delete of a session: a new
    // chat under the same key would offer them. Listed before the request, so one parked
    // meanwhile stays.
    const parked = await snapshotPromptStash(slotKey)
    let removed: boolean
    try {
      const answer = await api.deleteAppChat(sessionKey, app) as { ok?: unknown } | null
      removed = answer?.ok === true
    } catch (e) {
      // One error is no refusal: the chat is gone, by this delete (`deleted`) or an
      // earlier one, and only the release of its channel link is unsaved.
      const body = deleteErrorBody(e)
      if (body.code !== CHANNEL_LINK_RELEASE_UNSAVED_CODE) throw e
      store.dispatch(noteUnsavedLinkRelease({ key: sessionKey, title: chat.title ?? '' }))
      removed = body.deleted === true
    }
    if (removed) await removePromptStashKeys(parked)
    return 'deleted'
  } finally {
    asking = false
  }
}
