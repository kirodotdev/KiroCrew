/**
 * Move ChatPage's own unsent draft of a session to the session replacing it
 * (a memory-mode switch). Its own module so the page imports it statically
 * without pulling the lazily loaded switch into the first load.
 */
import { copyExternalPrefill } from '../../utils/externalPrefill'

type Ref<T> = { current: T }

/** ChatPage's composer: the live one, and the drafts it parks per session. */
export interface DraftCarryStores {
  composerSlotRef: Ref<string | null>
  inputRef: Ref<string>
  pendingFilesRef: Ref<string[]>
  pasteBlocksRef: Ref<object[]>
  pendingSessionsRef: Ref<object[]>
  drafts: Ref<Record<string, string>>
  fileDrafts: Ref<Record<string, string[]>>
  pasteDrafts: Ref<Record<string, object[]>>
  sessionRefDrafts: Ref<Record<string, object[]>>
  pickedFileTokens: Ref<Record<string, object | undefined>>
  saveDrafts: () => void
}

/**
 * Copy the draft of `from` to `next` and persist it. Reads the live composer
 * when it shows `from` (the debounced save may not have caught the last
 * keystrokes), else the draft parked under `from`. Returns the carried files.
 */
export function carryComposerDraft(c: DraftCarryStores, from: string, next: string): string[] {
  const live = c.composerSlotRef.current === from
  const text = live ? c.inputRef.current : c.drafts.current[from]
  const files = (live ? c.pendingFilesRef.current : c.fileDrafts.current[from] ?? []).slice()
  const pastes = live ? c.pasteBlocksRef.current : c.pasteDrafts.current[from] ?? []
  const sessions = live ? c.pendingSessionsRef.current : c.sessionRefDrafts.current[from] ?? []
  if (text) { c.drafts.current[next] = text; copyExternalPrefill(from, next) }
  if (files.length) c.fileDrafts.current[next] = files.slice()
  if (pastes.length) c.pasteDrafts.current[next] = pastes.map(b => ({ ...b }))
  if (sessions.length) c.sessionRefDrafts.current[next] = sessions.map(r => ({ ...r }))
  const tokens = c.pickedFileTokens.current[from]
  if (tokens) c.pickedFileTokens.current[next] = { ...tokens }
  c.saveDrafts()
  return files
}
