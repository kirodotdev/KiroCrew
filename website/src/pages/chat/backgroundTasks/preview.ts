/**
 * The background-tasks Feature Preview as this browser reads it. Its own small
 * module so the transcript's turn block can read it without the list query.
 */
import { usePreviewFlag } from '../../../hooks/usePreviewFlag'
import { PREVIEW_FLAG_PREFIX } from '../../../utils/previewFlags'

/** The Feature Preview's browser key. The backend change that adds the
 *  gateway's `kas_background_jobs` preview adds it to `PREVIEW_FLAGS` too; until
 *  then the gateway does not fill this key and nothing reads the list.
 *  shortcut: a local copy of that key, replace it with the exported constant
 *  once `previewFlags.ts` names it. */
export const BACKGROUND_TASKS_PREVIEW_KEY = `${PREVIEW_FLAG_PREFIX}kas-background-jobs`

/** Whether this browser reads the feature's preview as on. */
export function useBackgroundTasksPreview(): boolean {
  return usePreviewFlag(BACKGROUND_TASKS_PREVIEW_KEY)
}
