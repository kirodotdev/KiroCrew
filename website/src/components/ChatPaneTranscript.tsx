import { useState, useCallback, useMemo, useRef } from 'react'
import { createTranscriptRenderers, type TranscriptRendererOptions } from '../pages/chat/transcriptRenderers'
import { namesOtherRow, queuedLabelRow, type QueuedLabelAnchor } from '../pages/chat/shared-crew/queuedAdmissionRow'
import { slotRowByKey } from '../store/slotIndex'
import type { ComposerBusyMode } from './ChatInput'
import type { CrewmateIdentity } from '../pages/chat/CrewmateMessage'
import ErrorNotice, { HiddenWhileWaiting } from './ErrorNotice'
import { Btn } from './ui'
import { i18nT } from '../i18n/t'
import { earlierConversationRenderer, foldEarlierConversation } from './EarlierConversation'
import { crewmateLiveCardRenderers } from './chat/crewmateLiveCards'
import CrewmateStarters from './chat/CrewmateStarters'
import type { ChatPaneProps } from './ChatPaneProps'
import { useAppDispatch, useAppSelector } from '../store'
import { speakReply } from '../pages/chat/speakReply'
import { usePersistedBool } from '../hooks/usePersistedBool'

/**
 * `ChatPane`'s transcript content. `useChatPaneRenderers` builds the row set the
 * pane hands `ChatMessageList`: the same store-connected host renderers the
 * single-chat surface uses, the tool rows' expanded state held above the rows,
 * and the fresh-start "Earlier conversation" fold. `ChatPaneAboveRows` is what
 * the transcript draws above its first row: the history-load failure with its
 * retry, the empty or crewmate-quiet hint, and the link to the full session.
 */

type Messages = Parameters<typeof foldEarlierConversation>[0]

/** The sign-in strip (`KiroSignInStrip`) opens its own dialog; the option only
 *  says this surface offers Kiro Crew's sign-in, so there is nothing to call. */
const SIGN_IN_IN_PLACE = () => {}

export function useChatPaneRenderers({ slotKey, busyMode, onFileOpen, onFolderOpen, onOpenCrewTab, onOpenCapabilities, crewmate, crewmateTranscript, appInPanel, onOpenApp, onSessionOpen, sessions, activeSession, messages, admissionRows, foldBefore, noSignIn = false, revealActions = false, linkPreviews = false, onSwitchProject, onOpenProjectPicker, resume: { continuable, interrupted, continuing, onContinue } }: {
  slotKey: string
  busyMode: ComposerBusyMode
  onFileOpen?: ChatPaneProps['onFileOpen']
  onFolderOpen?: ChatPaneProps['onFolderOpen']
  onOpenCrewTab?: (slot: string) => void
  onOpenCapabilities?: ChatPaneProps['onOpenCapabilities']
  crewmate?: CrewmateIdentity
  crewmateTranscript: TranscriptRendererOptions['crewmateTranscript']
  appInPanel?: ChatPaneProps['appInPanel']
  onOpenApp?: ChatPaneProps['onOpenApp']
  onSessionOpen?: (key: string) => void
  sessions?: ReadonlyMap<string, string>
  activeSession?: string
  messages: Messages
  /** The slot's rows before the crewmate filter, which drops notification rows: the
   *  row a waiting turn runs on is looked up there. Defaults to `messages`. */
  admissionRows?: Messages
  foldBefore?: string
  /** The Resume press for this slot (`useChatPaneContinue`), for the newest error row. */
  resume: { continuable: boolean; interrupted: boolean; continuing: boolean; onContinue: () => void }
  /** `ChatPaneProps.noSignIn`: a signed-out row draws as text, no Sign in. */
  noSignIn?: boolean
  /** The browser blocked this slot's playback: a crewmate reply shows its
   *  action row without hover, so the notice's More → Read aloud is reachable. */
  revealActions?: boolean
  /** Settings -> Chat -> Link Previews (the gateway's `link_previews`). */
  linkPreviews?: boolean
  /** A `project_identity_changed` row's fixes through this pane's own project
   *  picker; omitted where the pane may not switch its chat's project. */
  onSwitchProject?: TranscriptRendererOptions['onSwitchProject']
  onOpenProjectPicker?: TranscriptRendererOptions['onOpenProjectPicker']
}) {
  // Split-view panes draw the SAME transcript rows as the single-chat surface,
  // through the SDK's row registry: the live ToolCallLine (purpose / input /
  // output / live status), the workflow and sub-agent launch cards, thinking
  // traces, sent files, auto-nudge turns, workflow completions. The SDK's
  // built-in registry is store-free by design and so draws weaker rows — or
  // nothing at all — for most of these; the
  // store-connected set is supplied here as host entries instead, which is the
  // registry's intended extension path and keeps app-sdk/ChatMessageList
  // Redux-free for the embed SDK.
  //
  // The tool rows' expanded state is held ABOVE the rows: a row remounts
  // whenever the message list updates, and would otherwise forget it.
  const [toolDisclosure, setToolDisclosure] = useState<Record<string, boolean>>({})
  const setToolDisclosureFor = useCallback((key: string, expanded: boolean) => {
    setToolDisclosure((prev) => ({ ...prev, [key]: expanded }))
  }, [])
  // The fresh-start fold opens per fresh start: a newer one closes it again.
  const [openFold, setOpenFold] = useState<string | undefined>(undefined)
  const dispatch = useAppDispatch()
  const onSpeak = useCallback((content: string) => speakReply(dispatch, slotKey, content), [dispatch, slotKey])
  const foldOpen = !!foldBefore && openFold === foldBefore
  // Settings -> Chat -> Copy on Select, the same device-only key the Sessions
  // chat reads (transcriptRendering), so a reply here copies a selection too.
  const [copyOnSelect] = usePersistedBool('mc-chat-copy-on-select', false)
  const unfold = useCallback(() => setOpenFold(foldBefore), [foldBefore])
  const listMessages = useMemo(
    () => foldEarlierConversation(messages, foldBefore, foldOpen),
    [messages, foldBefore, foldOpen],
  )
  // A crewmate's chat draws the Shared Crew queued line and Start now on the row
  // the waiting turn runs on, chosen by the same rule as the Sessions chat.
  const admissionQueued = useAppSelector((s) => !!crewmate && !!slotRowByKey(s.dashboard.slots, slotKey)?.admission_queued)
  const admissionWorkId = useAppSelector((s) => slotRowByKey(s.dashboard.slots, slotKey)?.admission_work_id ?? '')
  const admissionQueueKey = useAppSelector((s) => slotRowByKey(s.dashboard.slots, slotKey)?.admission_queue_ids?.join('\n'))
  const admissionRowMid = useAppSelector((s) => slotRowByKey(s.dashboard.slots, slotKey)?.admission_row_mid ?? '')
  const queuedAnchorRef = useRef<QueuedLabelAnchor | null>(null)
  const queuedSend = useMemo(() => {
    if (!crewmate) return undefined
    // The turn waits on a notification row this pane hides: no send carries the line.
    if (admissionQueued && namesOtherRow(admissionRows ?? listMessages, admissionRowMid)) {
      queuedAnchorRef.current = null
      return undefined
    }
    const queueIds = admissionQueueKey === undefined ? undefined : admissionQueueKey ? admissionQueueKey.split('\n') : []
    const next = queuedLabelRow(listMessages, slotKey, admissionQueued, admissionWorkId, queuedAnchorRef.current, queueIds, admissionRowMid)
    queuedAnchorRef.current = next.anchor
    const ts = next.row >= 0 ? listMessages[next.row].ts : ''
    return ts ? { ts, admissionQueued, workId: next.anchor?.workId || undefined } : undefined
  }, [crewmate, listMessages, admissionRows, slotKey, admissionQueued, admissionWorkId, admissionQueueKey, admissionRowMid])
  const baseRenderers = useMemo(
    () => createTranscriptRenderers({
      slot: slotKey,
      revealSlot: slotKey,
      queuedSend,
      toolDisclosure,
      onToolDisclosureChange: setToolDisclosureFor,
      // A steer-only surface has no steer/queue concept to explain, so a
      // confirmed steer draws as an ordinary message: no badge, no tint.
      hideSteerBadge: busyMode === 'steer-only',
      // Attachment cards / @mention chips open through the host's file viewer
      // (#9487); without it they render without an opener.
      onFileOpen,
      onFolderOpen,
      onOpenCrewTab,
      // An error card's fix that opens a bot's settings, from a host that can.
      onOpenCapabilities,
      crewmate,
      crewmateTranscript,
      // Session links resolve through the SAME renderer path the single-chat
      // page uses; there is no second resolver. Absent from the host = the
      // renderer's own gate leaves them plain.
      onSessionOpen,
      sessions,
      activeSession,
      // The newest error row's Resume, with the row set's own per-row remedies
      // (a sign-in, a fresh session) still withholding it where a retry cannot help.
      continuable,
      interrupted,
      continuing,
      onContinue,
      // A signed-out row offers Sign in here as on the single-chat page: the
      // row's strip opens the sign-in dialog in place, so the pane needs no route.
      onOpenSignIn: noSignIn ? undefined : SIGN_IN_IN_PLACE,
      // A crewmate's reply offers Read aloud like a Sessions reply. Only the
      // crewmate thread is read aloud off the active chat (`storeFocusedSlot`),
      // so a split pane keeps its menu as it is.
      onSpeak: crewmate ? onSpeak : undefined,
      revealActions: !!crewmate && revealActions,
      copyOnSelect,
      linkPreviews,
      onSwitchProject,
      onOpenProjectPicker,
    }),
    [slotKey, queuedSend, noSignIn, toolDisclosure, setToolDisclosureFor, busyMode, onFileOpen, onFolderOpen, onOpenCrewTab, onOpenCapabilities, crewmate, crewmateTranscript, onSessionOpen, sessions, activeSession, continuable, interrupted, continuing, onContinue, onSpeak, revealActions, copyOnSelect, linkPreviews, onSwitchProject, onOpenProjectPicker],
  )
  const renderers = useMemo(() => {
    // A crewmate's chat keeps each turn's browser and Computer Use call as a card
    // row, and each MCP App (crewmateLiveCards).
    const rows = crewmate ? [...crewmateLiveCardRenderers(slotKey, { appInPanel, onOpenApp }), ...baseRenderers] : baseRenderers
    return foldBefore
      ? [earlierConversationRenderer(foldOpen, () => setOpenFold(foldOpen ? undefined : foldBefore)), ...rows]
      : rows
  }, [baseRenderers, foldBefore, foldOpen, crewmate, slotKey, appInPanel, onOpenApp])

  // Every other chat the pane shows draws the Computer Use card through its turns, as
  // the chat page does, so each session that drives the desktop shows it in its chat.
  const liveSessionKey = crewmate ? undefined : slotKey
  return { listMessages, renderers, unfold, liveSessionKey }
}

export function ChatPaneAboveRows({ slotKey, activeSlot, messages, paneMessages, crewmate, crewmateLive, running, slotDetailFailed, refetchSlotDetail, hideEmptyHint, crewmateQuietUnproven, onOpenCrewWorkLog, warmHasMore, pagesPane, onOpenFull, starters, onStarter }: {
  slotKey: string
  activeSlot: string | null
  messages: Messages
  paneMessages: Messages
  crewmate?: CrewmateIdentity
  crewmateLive: boolean
  running: boolean
  slotDetailFailed: boolean
  refetchSlotDetail: () => unknown
  hideEmptyHint?: boolean
  crewmateQuietUnproven: boolean
  onOpenCrewWorkLog?: () => void
  warmHasMore?: boolean
  pagesPane: boolean
  onOpenFull?: ChatPaneProps['onOpenFull']
  /** The Bot's conversation starters, set only while its chat is empty and settled. */
  starters?: string[]
  onStarter?: (text: string) => void
}) {
  return (
    <>
      {slotDetailFailed && (
        <div className="mx-4 my-2 flex items-start gap-2 empty:hidden">
          {/* No hand-off: the composer draft (`input`) in this pane is unsaved local
              state. The retry is the recovery path for the hydration read. */}
          <ErrorNotice
            className="flex-1"
            testId="chat-pane-hydrate-error"
            message={i18nT('components.chatPane.history_load_failed')}
            read
          />
          <HiddenWhileWaiting message={i18nT('components.chatPane.history_load_failed')} read>
            <Btn onClick={() => { void refetchSlotDetail() }}>{i18nT('components.chatPane.retry')}</Btn>
          </HiddenWhileWaiting>
        </div>
      )}
      {/* A crewmate whose whole history is machinery (a patroller that
          has not spoken yet) filters to an empty chat. That is not a
          fresh thread, so it must not read as one: say who has not
          spoken and where the work went, instead of "type a message
          to start" beside a summary that counts its wakes. Said only
          once no older history is left to page (`crewmateQuietUnproven`
          in ChatPane.tsx): a bounded window with no speech in it is not proof.
          Nor while the crewmate is at work (`crewmateLive`, the same
          liveness the status line and footer read): its current step
          is on screen, so "hasn't said anything" would sit under a
          line that shows it busy. */}
      {messages.length === 0 && !(crewmate ? crewmateLive : running) && !slotDetailFailed && !hideEmptyHint && !crewmateQuietUnproven && crewmate && paneMessages.length > 0 && (
        <div className="text-center text-muted text-[13px] px-4 py-8" data-testid="crewmate-quiet-hint">
            <>
              <div>{i18nT('components.chatPane.crewmate_quiet', { name: crewmate.label || crewmate.name })}</div>
              {/* Where the work went: Profile > Sessions. A link when the host
                  can open that tab — the words read as a destination,
                  so they must be one. */}
              {onOpenCrewWorkLog ? (
                <button
                  type="button"
                  onClick={onOpenCrewWorkLog}
                  data-testid="crewmate-quiet-where"
                  className="mt-1 text-accent underline bg-transparent border-none cursor-pointer hover:text-accent-hover transition-colors"
                >
                  {i18nT('components.chatPane.crewmate_quiet_where')}
                </button>
              ) : (
                <div className="mt-1" data-testid="crewmate-quiet-where">{i18nT('components.chatPane.crewmate_quiet_where')}</div>
              )}
            </>
        </div>
      )}
      {starters && starters.length > 0 && onStarter && <CrewmateStarters starters={starters} onPick={onStarter} />}
      {/* Suppressed on the active slot: that pane renders the store's full
          history, so the bound does not apply and the row would be false.
          Also suppressed while the pane can page itself: the bar above
          already loads the older rows in place. */}
      {warmHasMore && slotKey !== activeSlot && !pagesPane && onOpenFull && (
        <button
          onClick={() => onOpenFull(slotKey, messages[0]?.ts, messages[0]?.meta?.mid as string | undefined)}
          className="block w-full text-center text-accent text-[12px] underline py-2 bg-transparent border-none cursor-pointer hover:text-accent-hover transition-colors"
        >
          {i18nT('components.chatPane.earlier_messages_open_session')}
        </button>
      )}
    </>
  )
}
