/** The one-off "this new chat did not open where it was meant to" signal.
 *
 * `POST /api/chat/slots` answers `session_folder_notice` beside the slot when this
 * chat opened where new chats start instead: `session_folder_unavailable` when the
 * owner turned on a fresh folder per new chat (`dashboard.session_folder_root`) and
 * the root was refused or the create failed, or `previous_project_unavailable` when
 * the previous chat's working directory (`dashboard.new_chat_previous_project`) could
 * not be used. The notice describes this create, not the slot, so the API client
 * takes it off the payload and announces its value on `window` (the event's
 * `detail`). Every create path then reaches the App shell's notice, including the
 * ones that call the client directly instead of the `createSlot` thunk. */

export const SESSION_FOLDER_UNAVAILABLE_EVENT = 'kc-session-folder-unavailable'

/** The notice value for a previous chat's working directory that could not be used. */
export const PREVIOUS_PROJECT_UNAVAILABLE = 'previous_project_unavailable'

/** Strip the notice from a create response and announce it when present. */
export function takeSessionFolderNotice<T>(created: T): T {
  if (created && typeof created === 'object' && 'session_folder_notice' in created) {
    const { session_folder_notice: notice, ...slot } = created as T & { session_folder_notice?: unknown }
    if (notice && typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent(SESSION_FOLDER_UNAVAILABLE_EVENT, { detail: notice }))
    }
    return slot as T
  }
  return created
}
