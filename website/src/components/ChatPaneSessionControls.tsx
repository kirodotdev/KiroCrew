import { useQueryClient } from '@tanstack/react-query'

import {
  sessionControlClickHandler, sessionControlContext, sessionControlsFailure,
  useComposerSessionControls, useSessionControlChips,
} from '../hooks/composerSessionControls'
import ErrorNotice from './ErrorNotice'
import { OpenSessionControlHost } from './OpenSessionControlHost'
import { i18nT } from '../i18n/t'
import type { ChatSlot } from '../types'

/**
 * App session controls (`contributes.sessionControls`) for a pane's composer,
 * bound to the pane's own slot. The same hook, chips, click handler and host
 * the chat page's dock uses; only the slot differs, so a control opened here is
 * handed this pane's `dashboard:<slot>` session and never the main chat's.
 *
 * Off unless the host opts in (`appSessionControls`): with it off the pane gets
 * no chips, no notice and no host, and no status is polled.
 */
export function useChatPaneSessionControls(
  slotKey: string,
  paneSlot: ChatSlot | undefined,
  enabled: boolean,
  agents: readonly { name: string; display_name?: string; selection_kind?: string }[],
  /** The pane's composer sits at the top (top-down layout), so the popover opens below its chip. */
  openBelow = false,
) {
  const queryClient = useQueryClient()
  const activeSlot = enabled ? slotKey : null
  const {
    sessionControls, sessionControlsError, sessionControlStatusError, chatFoldersError,
    openSessionControl, setOpenSessionControl, sessionControlRect, anchorSessionControl,
    refreshSessionControlStatuses, sessionControlKey, sessionControlStatuses, activeFolderName,
  } = useComposerSessionControls({ activeSlot, currentSlot: paneSlot, queryClient })
  const chips = useSessionControlChips({ sessionControls, openSessionControl, activeSlot, sessionControlStatuses })
  if (!activeSlot) return { sessionControls: undefined, onSessionControlClick: undefined, notice: null, host: null }

  const failure = sessionControlsFailure({ sessionControls, sessionControlsError, sessionControlStatusError, chatFoldersError })
  return {
    sessionControls: chips,
    onSessionControlClick: sessionControlClickHandler({
      activeSlot, openSessionControl, setOpenSessionControl, anchorSessionControl, refreshSessionControlStatuses,
    }),
    notice: failure ? (
      <>
        {/* No hand-off: the pane's composer draft below is unsaved local state. */}
        <ErrorNotice
          variant="inline"
          className="mx-4 mt-2"
          testId="chat-pane-session-controls-error"
          title={i18nT('components.sessionControlHost.controls_unavailable')}
          message={failure.message}
        />
      </>
    ) : null,
    host: (
      <OpenSessionControlHost
        sessionControls={sessionControls}
        openSessionControl={openSessionControl}
        activeSlot={activeSlot}
        anchorRect={sessionControlRect}
        openBelow={openBelow}
        onClose={() => {
          setOpenSessionControl(null)
          refreshSessionControlStatuses()
        }}
        session={() => sessionControlContext({
          sessionKey: sessionControlKey,
          currentSlot: paneSlot,
          folderName: activeFolderName,
          agents,
        })}
      />
    ),
  }
}
