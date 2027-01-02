/**
 * ChatPanel — mounts the full KiroCrew ChatPage inside an app.
 *
 * ChatPage accepts `embedded` prop which skips URL sync effects.
 * ChatPanel makes the workspace session the active slot (`useOwnSlotChat`) and
 * shows the chat once it is, so a session that is gone or fails to open never
 * puts another conversation in its place.
 * The result is the complete native chat experience with no redirects.
 *
 * An app usually creates the session a moment before mounting the panel, and
 * the dashboard's slot list only learns of it from the next live push. ChatPage
 * clears an active slot that is missing from that list and falls back to the
 * last-used session, so the panel adds a placeholder row first, the same way
 * the artifact companion does, and refreshes the list to fill the row in.
 *
 * `expandSteps` opens the transcript's reasoning and tool rows for this panel
 * only, through ExpandStepsContext, without writing the user's chat settings.
 * `hide` removes parts of this panel's chat through ChatPanelHideContext; a
 * hidden part is not mounted, and the chat page and other panels keep theirs.
 * `onStatus` tells the app what the chat shows (`ChatPanelStatus`), so an app
 * that reads the same session can tell the chat has caught up by row id.
 * `attachRef` lets the app put files (a screenshot it took) into this panel's composer.
 * They go the way of a drop: the chat checks and uploads them and shows them as chips,
 * the person can take them off, and nothing is sent.
 *
 * Usage:
 *   const { ChatPanel } = window.__kirocrew_modules['@kirocrew/app-sdk']
 *   <ChatPanel slotKey="coder-abc123" />
 */
import { useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { useAppDispatch, useAppSelector, useAppStore } from '../store'
import { addSlotOptimistic, fetchSlots } from '../store/dashboardSlice'
import type { ChatMessage, ChatSlot } from '../types'
import ChatPage from '../pages/ChatPage'
import ErrorNotice from '../components/ErrorNotice'
import { Btn } from '../components/ui'
import { useOwnSlotChat } from '../hooks/useOwnSlotChat'
import { ExpandStepsContext } from '../hooks/useToolCallsStartExpanded'
import { AppSdkContext } from './scopedApi'
import type { ChatPanelHideKey } from './chatEmbedHide'
import { ChatPanelAttachContext, type PanelFileIntake } from './chatPanelAttachContext'
import { ChatPanelHideContext } from './chatPanelHideContext'
import { ChatPanelTranscriptContext } from './chatPanelTranscriptContext'
import { midKeyOf, useReportStatus } from './reportStatus'

import { i18nT } from '../i18n/t'

/** What the panel's chat shows, as `onStatus` reports it (level 45). */
export type ChatPanelStatus =
  /** The panel's session is not on screen yet. */
  | { state: 'opening' }
  /** The chat drew the session: `mids` are its rows' `meta.mid`, oldest first. */
  | { state: 'shown'; mids: string[] }
  /** The session failed to open; `error` is the message the panel shows. */
  | { state: 'failed'; error: string }
  /** The session no longer exists. */
  | { state: 'gone' }

const warnStatusThrew = (err: unknown) => {
  // eslint-disable-next-line no-console -- the app's own callback failed; the chat stays up
  console.warn('ChatPanel: onStatus threw', err)
}

export interface ChatPanelProps {
  slotKey: string
  conversationOnly?: boolean
  expandSteps?: boolean
  hide?: readonly ChatPanelHideKey[]
  /** Called once the panel is on screen and again whenever what it shows changes. */
  onStatus?: (status: ChatPanelStatus) => void
  /** Filled while the panel's chat is on screen: puts files into its composer (level 122). */
  attachRef?: { current: ((files: readonly File[]) => void) | null }
}

const NOTHING_HIDDEN: readonly ChatPanelHideKey[] = []

export default function ChatPanel({ slotKey, conversationOnly = false, expandSteps = false, hide, onStatus, attachRef }: ChatPanelProps) {
  // Keyed on the content, so an app passing a fresh array literal each render does not re-render the chat.
  const hideKey = hide?.join('\n') ?? ''
  const hidden = useMemo(() => (hideKey ? hideKey.split('\n') as ChatPanelHideKey[] : NOTHING_HIDDEN), [hideKey])
  const dispatch = useAppDispatch()
  const store = useAppStore()
  // Off screen (a kept app page the person left), the panel leaves the visible chat
  // alone. Read softly: the panel also renders with no app host above it.
  const hostActive = useContext(AppSdkContext)?.info.active !== false
  const prevSlotRef = useRef<string | null>(null)
  // A memory-mode pick replaces the session while the app still names the old
  // key, so the panel follows the replacement itself.
  const [replaced, setReplaced] = useState<{ from: string; to: string } | null>(null)
  const ownKey = replaced?.from === slotKey ? replaced.to : slotKey
  const [goneKey, setGoneKey] = useState<string | null>(null)

  useEffect(() => {
    if (slotKey && slotKey !== prevSlotRef.current) {
      prevSlotRef.current = slotKey
      const { slots, closingSlots } = store.getState().dashboard
      // A key the user is closing stays out: re-adding it would drop its close tombstone.
      if (!slots.some(s => s.key === slotKey) && !closingSlots?.[slotKey]) {
        dispatch(addSlotOptimistic({ key: slotKey, messages: 0, running: false } as ChatSlot))
        dispatch(fetchSlots())
      }
    }
  }, [slotKey, dispatch, store])

  const followReplacement = useCallback(
    (_old: string, next: string) => setReplaced({ from: slotKey, to: next }),
    [slotKey],
  )
  const { showChat, failure, retry } = useOwnSlotChat({
    slotKey: ownKey,
    onSessionGone: setGoneKey,
    onSessionReplaced: followReplacement,
    followsNavigation: !conversationOnly,
    active: hostActive,
  })

  // Read only for an app that asked. The ids come from the snapshot the chat page's
  // rows committed (ChatPanelTranscriptContext), which can trail the store's list.
  const reports = onStatus !== undefined
  const switching = useAppSelector(state => reports && state.chat.slotSwitchRequestId !== null)
  const [drawnMids, setDrawnMids] = useState<string | null>(null)
  const reportDrawn = useCallback(
    (messages: readonly ChatMessage[] | null) => setDrawnMids(messages ? midKeyOf(messages) : null),
    [],
  )
  const status = useMemo<ChatPanelStatus>(() => {
    if (goneKey === ownKey) return { state: 'gone' }
    if (failure) return { state: 'failed', error: failure }
    // While a switch is in flight the transcript may still be the last session's.
    if (showChat && !switching && drawnMids !== null) return { state: 'shown', mids: drawnMids ? drawnMids.split('\n') : [] }
    return { state: 'opening' }
  }, [goneKey, ownKey, failure, showChat, switching, drawnMids])
  useReportStatus(onStatus, hostActive, status, warnStatusThrew)

  const intake = useRef<PanelFileIntake | null>(null)
  const takesFiles = showChat && !failure && goneKey !== ownKey && hostActive
  useEffect(() => {
    if (!attachRef || !takesFiles) return
    const attach = (files: readonly File[]) => {
      const own = files.filter(file => file instanceof File)
      if (own.length) intake.current?.(own)
    }
    attachRef.current = attach
    return () => { if (attachRef.current === attach) attachRef.current = null }
  }, [attachRef, takesFiles])

  return (
    <div className="flex flex-col h-full min-h-0 overflow-hidden">
      {goneKey === ownKey ? (
        // No hand-off: it navigates to the chat page and unmounts the host app, discarding a draft the app holds (an editor buffer, a half-filled form).
        <ErrorNotice className="m-2" message={i18nT('appSdk.chatPanel.session_gone')} />
      ) : failure ? (
        // No hand-off: it navigates to the chat page and unmounts the host app, discarding a draft the app holds (an editor buffer, a half-filled form).
        <ErrorNotice
          className="m-2"
          message={failure}
          actionPlacement="below"
          footer={<Btn type="button" onClick={retry}>{i18nT('components.webPreviewPanel.try_again')}</Btn>}
        />
      ) : showChat ? (
        <ExpandStepsContext.Provider value={expandSteps}>
          <ChatPanelHideContext.Provider value={hidden}>
            <ChatPanelTranscriptContext.Provider value={reports ? reportDrawn : null}>
              <ChatPanelAttachContext.Provider value={attachRef ? intake : null}>
                <ChatPage
                  embedded
                  embedMode={conversationOnly ? 'chat' : undefined}
                  noUrlSync={conversationOnly || undefined}
                />
              </ChatPanelAttachContext.Provider>
            </ChatPanelTranscriptContext.Provider>
          </ChatPanelHideContext.Provider>
        </ExpandStepsContext.Provider>
      ) : null}
    </div>
  )
}
