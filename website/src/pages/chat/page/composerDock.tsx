import { useCallback, useMemo } from 'react'
import { SendRaceNotice } from '../shared-crew/SendRaceNotice'
import { SessionCollabStrip } from '../shared-crew/SessionCollabStrip'
import { composerTypingSignal } from '../shared-crew/typingSignal'
import { AnimatePresence } from 'framer-motion'
import { FolderGit2 } from 'lucide-react'

import ErrorNotice, { HiddenWhileWaiting } from '../../../components/ErrorNotice'
import { Glass } from '../../../components/Glass'
import { COMPOSER_RADIUS } from '../../../components/composerRadius'
import { setMovedSlot, useMovedSlot } from '../../../hooks/useMoveSlotToFolder'
import { pathBasename } from '../../../utils/pathBasename'
import { TipCard, type useTipTrigger } from '../../../components/TipCard'
import VoicePlaybackBar from '../../../components/VoicePlaybackBar'
import { VoiceSpeedProvider, VoiceSpeedSaveNotice } from '../../../components/VoiceSpeedControl'
import { i18nT } from '../../../i18n/t'
import type { RootState } from '../../../store'
import FolderSuggestionCard from '../FolderSuggestionCard'
import ProjectSuggestionCard from '../ProjectSuggestionCard'
import { folderProjectMismatch } from '../../../utils/folderAgent'
import { sessionControlsFailure, type useComposerSessionControls } from '../../../hooks/composerSessionControls'

/**
 * The memoized band the composer dock shows above the composer (read-aloud
 * playback, session-control failures, the folder-suggestion card, the ambient
 * tip). The dock's own measurement — the clearance the scroller underneath
 * pays — is `pages/chat/composerDockMetrics.ts`, shared with the pane.
 */

interface ComposerAboveBandOptions {
  /** Catalog generation: the band's i18nT labels re-key on a catalog load. */
  langGen: number
  controls: Pick<ReturnType<typeof useComposerSessionControls>,
    'sessionControls' | 'sessionControlsError' | 'sessionControlStatusError' | 'chatFolders' | 'chatFoldersError' | 'folderSortMode' | 'folderSortError'>
  folderSuggestion: RootState['chat']['folderSuggestions'][string] | undefined
  activeSlot: string | null
  /** Whether the sidebar (and its folder-order banner) is on this screen. */
  sidebarOnScreen: boolean
  folderSuggestionAccept: (folderId: string) => void
  /** Undo an auto-applied filing. */
  folderSuggestionUndo: () => void
  folderSuggestionDecline: () => void
  /** The active slot's project-suggestion card, and how it is taken away. */
  projectSuggestion: RootState['chat']['projectSuggestions'][string] | undefined
  projectSuggestionDone: () => void
  /** The active session's folder and project, for the folder-project hint. */
  slotFolderId: string | undefined
  slotProject: string | undefined
  setProject: (path: string, opts?: { quiet?: boolean }) => Promise<string | null>
  /** The project picker's lock (sub-agents attached); the hint's rebind obeys it. */
  projectLocked: boolean
  activeTip: ReturnType<typeof useTipTrigger>['tip']
  dismissTip: ReturnType<typeof useTipTrigger>['dismiss']
  /** Why this turn's tip read failed, or null. */
  tipError: ReturnType<typeof useTipTrigger>['error']
  /** Send now after a lost send race: a new send of the session's draft. */
  onSendNow: (sessionKey: string) => void
}

/** The element ChatInput renders above the composer (`aboveComposer`). */
export function useComposerAboveBand({
  langGen,
  controls,
  folderSuggestion,
  activeSlot,
  sidebarOnScreen,
  folderSuggestionAccept,
  folderSuggestionUndo,
  folderSuggestionDecline,
  projectSuggestion,
  projectSuggestionDone,
  slotFolderId,
  slotProject,
  setProject,
  projectLocked,
  activeTip,
  dismissTip,
  tipError,
  onSendNow,
}: ComposerAboveBandOptions) {
  const { chatFolders, folderSortMode, folderSortError } = controls
  const sessionControlsFailed = sessionControlsFailure(controls)
  // Memoized so the composer's memo holds across page renders that change
  // nothing it shows (a pin, a streamed frame): JSX written inline in the prop
  // is a new element on every render. `langGen`: i18nT labels inside.
  // A move never rewrites a session's project, so the hint says when the two
  // disagree for the session the user just moved. It stays until they press
  // Keep, switch projects, or move another session. A session created into the
  // folder may differ on purpose (a follow-up worktree), so it is never flagged.
  const movedSlot = useMovedSlot()
  const folderDir = activeSlot && activeSlot === movedSlot
    ? folderProjectMismatch(chatFolders, slotFolderId, slotProject) : undefined
  // The project-suggestion card: Yes and auto-apply post the pill's own route
  // (`setProject`), Undo posts the birth project back. Errors stay on the card.
  const projectSuggestionAccept = useCallback(
    () => (projectSuggestion ? setProject(projectSuggestion.path, { quiet: true }) : Promise.resolve(null)),
    [projectSuggestion, setProject])
  const projectSuggestionUndo = useCallback(
    () => (projectSuggestion?.previous ? setProject(projectSuggestion.previous, { quiet: true }) : Promise.resolve(null)),
    [projectSuggestion, setProject])
  return useMemo(() => {
    void langGen
    return (
    <>
      <VoiceSpeedProvider>
        <VoicePlaybackBar />
        <VoiceSpeedSaveNotice />
      </VoiceSpeedProvider>
      <SessionCollabStrip sessionKey={activeSlot} typing={composerTypingSignal} />
      <SendRaceNotice sessionKey={activeSlot} onSendNow={onSendNow} />
      {/* Session-control failures surface HERE, beside the chips they
          are about, rather than on the chat. Both hooks fail closed —
          a failed `/api/apps` renders no chips, a failed status probe
          renders a stateless one — and either is indistinguishable
          from "no app declares a control", so without this the user
          sees a feature silently missing and has nothing to act on.
          One notice covers both: they are the same feature to the
          user, and the composer shares a row with the message input.
          `askAgent` is on because nothing here holds an unsaved
          draft, and a failed app-list or status route is squarely
          something the agent can investigate.

          The folder query rides along rather than getting its own
          banner: it feeds the folder NAME handed to each control, and
          on `/embed/chat` no sidebar is mounted to consume the shared
          ['chat-folders'] cache — so this is the only place its
          failure can be seen at all. It is gated on a control
          actually existing, though: with no chips on screen a folder
          failure is not a session-control problem, and calling it one
          would put an unexplained notice on every composer.

          This notice and the folder-order one below sit on the dock's
          glass at the `thick` step, like the Read aloud bar: on their own
          they are bare text or a translucent tint, which lets the
          transcript scrolling under the dock show through their words.
          This pane takes no hue: the red text on a red-mixed pane falls
          below AA in some dark palettes. */}
      {sessionControlsFailed && (
        <HiddenWhileWaiting message={sessionControlsFailed.message} read>
          <div className="pt-1.5" key="session-controls-error">
            <Glass variant="chip" thickness="thick" radius={8} className="flex px-3 py-1.5">
              <ErrorNotice
                title={i18nT('components.sessionControlHost.controls_unavailable')}
                message={sessionControlsFailed.message}
                read
                askAgent
                variant="inline"
              />
            </Glass>
          </div>
        </HiddenWhileWaiting>
      )}
      {/* In-flow tip inside the composer's own width wrapper: shares
       the composer's exact box geometry (Raymond 2026-07-21: tip
       width must always match the input box) while still pushing
       chat content up like QueueStack (team decision: never cover
       thinking/output; queue and question card keep priority via
       tipSuppressed). ChatInput renders this slot LAST in the
       above-composer stack, so the card stays flush against the
       input box and an options row sits above it. */}
      {folderDir && (
        <div className="pt-1.5" key="folder-project-hint">
          <Glass variant="chip" radius={COMPOSER_RADIUS} role="status" data-testid="folder-project-hint"
            className="glass-accent glass-shadow w-full flex flex-wrap items-center gap-x-2.5 gap-y-1.5 px-4 py-2 text-xs">
            <FolderGit2 size={14} className="shrink-0" aria-hidden="true" style={{ color: 'var(--accent)' }} />
            <span className="flex-1 text-[12px] leading-tight min-w-0 break-words" style={{ color: 'var(--text)' }}>
              {i18nT('components.folderProjectHint.differs', { current: pathBasename(slotProject || '') || '—', folder: pathBasename(folderDir) })}
            </span>
            <div className="ml-auto flex flex-wrap items-center gap-1.5 min-w-0 max-w-full">
              <button onClick={() => { void setProject(folderDir) }} disabled={projectLocked} data-testid="folder-project-hint-use"
                title={projectLocked ? i18nT('components.chatInput.project_locked_while_subagents_run') : folderDir}
                className="max-w-full min-w-0 break-words whitespace-normal text-left px-2.5 py-1 rounded text-[11px] font-medium hover:brightness-110 transition disabled:opacity-40 disabled:cursor-not-allowed"
                style={{ color: 'var(--accent)', background: 'color-mix(in srgb, var(--accent) 12%, transparent)', border: '1px solid color-mix(in srgb, var(--accent) 30%, transparent)' }}>
                {i18nT('components.folderProjectHint.use_folder_project', { folder: pathBasename(folderDir) })}
              </button>
              <button onClick={() => setMovedSlot(null)} data-testid="folder-project-hint-dismiss" title={slotProject}
                className="max-w-full min-w-0 break-words whitespace-normal text-left px-2.5 py-1 rounded text-[11px] transition-colors hover:bg-[var(--bg-hover)]" style={{ color: 'var(--muted)', border: '1px solid var(--border)' }}>
                {i18nT('components.folderProjectHint.keep_current', { current: pathBasename(slotProject || '') || '—' })}
              </button>
            </div>
            <span className="basis-full text-[11px] leading-snug min-w-0 break-words" style={{ color: 'var(--muted)' }} data-testid="folder-project-hint-note">
              {projectLocked ? i18nT('components.chatInput.project_locked_while_subagents_run')
                : i18nT('components.folderProjectHint.switch_note', { path: folderDir })}
            </span>
          </Glass>
        </div>
      )}
      {/* Above the folder card: accepting a project first lets the folder
          card's directory match find the repository's folder. */}
      <AnimatePresence>
        {projectSuggestion && activeSlot && (
          <div className="pt-1.5" key="project-suggestion">
            <ProjectSuggestionCard
              key={projectSuggestion.ts}
              path={projectSuggestion.path}
              ts={projectSuggestion.ts}
              applied={projectSuggestion.applied}
              onAccept={projectSuggestionAccept}
              onUndo={projectSuggestionUndo}
              onDone={projectSuggestionDone}
            />
          </div>
        )}
      </AnimatePresence>
      <AnimatePresence>
        {folderSuggestion && activeSlot ? (
          <div className="pt-1.5" key="folder-suggestion">
        {/* The card's option list follows the sidebar's folder
            order. A failed read of that order is said once per
            screen -- by the sidebar's banner while the sidebar is
            on this screen, and here, above the card, only when it
            is not (embed chat, the drawer closed, the panel
            collapsed): otherwise the list is drawn in the stored
            order with nothing on screen to say why.
            No hand-off: the card's dropdown holds a pick that is
            not saved until Accept, and the hand-off navigates
            away and unmounts it -- so the line under the notice
            is the one phrase every surface uses for this failure
            plus where the hand-off lives.
            `nested`: the glass frames it, so it draws no box of its
            own. Its top rule and padding are the pane's top edge,
            which is why the pane pads only the other three sides.
            Radius and inset match the suggestion card below it. */}
        {folderSortError !== null && !sidebarOnScreen && (
          <Glass variant="chip" thickness="thick" radius={COMPOSER_RADIUS} className="glass-danger mb-1.5 px-4 pb-2.5">
            <ErrorNotice
              nested
              title={i18nT('pages.chatSidebar.folder_order_unavailable')}
              message={folderSortError}
              footer={i18nT('pages.chatSidebar.folder_order_unavailable_detail_picker_ask')}
              testId="folder-suggestion-order-unavailable"
            />
          </Glass>
        )}
            {/* Keyed by the suggestion's ts: a replacement card
                remounts the component, so its dropdown re-prefills
                and a selection made against the previous suggestion
                cannot leak onto the new one. `chatFolders` is the
                sidebar's own ['chat-folders'] cache (normalized to
                [] on error by useComposerSessionControls), so the dropdown costs no extra
                request and degrades to a suggestion-only option
                list when folders are unavailable. */}
            <FolderSuggestionCard
              key={folderSuggestion.ts}
              suggestedFolderId={folderSuggestion.folderId}
              suggestedFolderName={folderSuggestion.folderName}
              suggestedFolderBreadcrumb={folderSuggestion.breadcrumb}
              folders={chatFolders}
          folderSortMode={folderSortMode}
              onAccept={folderSuggestionAccept}
              onUndo={folderSuggestionUndo}
              onDecline={folderSuggestionDecline}
              applied={folderSuggestion.applied}
            />
          </div>
        ) : activeTip && (
          <div className="pt-1.5" key="tip">
            <TipCard tip={activeTip} onDismiss={dismissTip} />
          </div>
        )}
      </AnimatePresence>
      {tipError && (
        <HiddenWhileWaiting message={tipError} read>
          <div className="pt-1.5" key="tip-load-error">
            {/* No hand-off: this sits above the chat composer, whose draft is
                unsaved local state the hand-off's navigation would discard. */}
            <Glass variant="chip" thickness="thick" radius={8} className="flex px-3 py-1.5">
              <ErrorNotice variant="inline" impact="minor" message={tipError} read testId="tip-load-error" />
            </Glass>
          </div>
        </HiddenWhileWaiting>
      )}
    </>
    )
  }, [sessionControlsFailed, projectSuggestion, projectSuggestionAccept, projectSuggestionUndo, projectSuggestionDone, folderSuggestion, activeSlot, chatFolders, folderSortMode, folderSortError, sidebarOnScreen, folderSuggestionAccept, folderSuggestionUndo, folderSuggestionDecline, folderDir, slotProject, setProject, projectLocked, activeTip, dismissTip, tipError, langGen, onSendNow])
}
