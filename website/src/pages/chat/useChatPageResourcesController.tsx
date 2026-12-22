import {
  type Dispatch,
  type SetStateAction,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import { type QueryClient, useQuery } from '@tanstack/react-query'

import { api } from '../../api/client'
import { usePanelFileIntake } from '../../app-sdk/chatPanelAttachContext'
import { useChatFileDrop } from '../../components/ChatDropOverlay'
import { makeRelative } from '../../components/FilePickerMenu'
import { PREVIEW_SNIP_EVENT } from '../../components/WebPreviewPanel'
import { PREVIEW_ANNOTATE_EVENT, type PreviewAnnotateDetail } from '../../utils/browserAnnotations'
import { useMessageSearch } from '../../hooks/useMessageSearch'
import { usePanelTabDescriptors } from '../../hooks/panelTabRegistry'
import { useAnyLiveAppTab, usePanelTabs } from '../../hooks/usePanelTabs'
import {
  captureScreen,
  currentTabCaptureDeps,
  screenSnipSupported,
  ScreenSnipRefusedError,
} from '../../hooks/useScreenSnip'
import { useTheme } from '../../hooks/useTheme'
import { i18nT } from '../../i18n/t'
import { offlineUploadHint, readsOfflineNow, usePaneOnline } from '../../lib/offlineReading'
import { store, type AppDispatch } from '../../store'
import { openActivityPanel, switchSlot } from '../../store/chatSlice'
import { openCrewSession } from './command-center/CrewWorkerList'
import type { ChatMessage } from '../../types'
import { mergeIntoDraft, setDraft } from '../../utils/chatDrafts'
import { classifyDrop } from '../../utils/dropClassify'
import { spliceDirTokens } from '../../utils/fileTokens'
import { loadUploadLimits, oversizeHint, oversizeRefusal, type ServedUploadLimits } from '../../utils/uploadLimits'
import type { UploadAnywayOffer } from '../../components/UploadAnyway'
import { pinSlotSuccession, releaseSlotSuccession, resolveSlotSuccession } from '../../utils/slotSuccession'
import { holdSlotUploadFailure } from '../../utils/slotUploadFailures'
import {
  adoptSourceSelections,
  commitDismissedSource,
  commitSourceSelection,
  isSourceSelectionKey,
  loadDismissedSources,
  loadRevealedSources,
  loadSeenPullRequestLinks,
  loadSourceSelections,
  findSourceForUrl,
  partitionSourceLinks,
  persistSeenPullRequestLinks,
  PullRequestLinkIndex,
  recordNewPullRequestLinks,
  type PullRequestLink,
  sourceLinkKey,
  sourceSelection,
  type RevealedSources,
  type SourceLinkKind,
  withGitlabUrlRoot,
  withSourceSelection,
} from '../../utils/pullRequestLinks'
import type { ResizeInfo } from '../../utils/resizeImage'
import { errMessage } from '../../utils/thunkError'
import { usePanelDocumentActions } from '../../hooks/usePanelDocumentActions'
import { fetchDashboardConfig } from '../../api/dashboardConfigQuery'
import { isUnansweredRead } from '../../api/queryClient'
import { CHAT_HISTORY_SEARCH_TAB_IDS } from './useChatHistorySearchTab'
import {
  composerUploadSlot,
  holdComposerSend,
  registerComposerUpload,
  finishComposerAttachment,
  landComposerAttachments,
  releaseComposerSend,
  reportComposerUploadProgress,
  unregisterComposerUpload,
} from '../../utils/composerSendHolds'
import { runQueuedUpload } from '../../utils/uploadQueue'

type MutableRef<T> = { current: T }

interface ChatPageResourcesComposerPorts {
  inputRef: MutableRef<string>
  setInput: Dispatch<SetStateAction<string>>
  drafts: MutableRef<Record<string, string>>
  currentProjectRef: MutableRef<string | undefined>
  voiceCaretRef: MutableRef<{ start: number; end: number } | null>
  voicePendingCaretRef: MutableRef<number | { start: number; end: number } | null>
  saveDrafts: () => void
  /** True while the composer is locked (a memory-mode switch in flight):
   *  composer drops, pastes and attachments are refused. */
  composerLockedRef: MutableRef<boolean>
}

interface ChatPageResourcesCapturePorts {
  setUploading: Dispatch<SetStateAction<boolean>>
  setUploadError: Dispatch<SetStateAction<string>>
  setUploadHint: Dispatch<SetStateAction<string>>
  /** Set a validation hint and its offer for the chat whose files were picked. */
  setUploadHintFor: (slot: string | null, hint: string, offer?: UploadAnywayOffer<string | null> | null) => void
  setResizedInfo: Dispatch<SetStateAction<Record<string, ResizeInfo>>>
  snipSlotRef: MutableRef<string | null>
  setSnipFrame: Dispatch<SetStateAction<HTMLCanvasElement | null>>
}

interface UseChatPageResourcesControllerOptions {
  activeSlot: string | null
  activeSlotRef: MutableRef<string | null>
  messages: ChatMessage[]
  slotLoading: boolean
  dispatch: AppDispatch
  queryClient: QueryClient
  showActionError: (message: string, title?: string) => void
  composer: ChatPageResourcesComposerPorts
  capture: ChatPageResourcesCapturePorts
  /** The active chat is a conductor mode chat (a crew root or one of its
   *  workers): only a person moves its panel focus (`usePanelTabs` boardFirst). */
  boardFirst?: boolean
}

/**
 * Owns the page's right-dock resources and composer attachment ingress.
 *
 * The option groups are intentionally state/ref ports rather than a context:
 * session identity changes synchronously during render, while async resource
 * completions must address the slot that initiated them. Keeping those refs
 * explicit makes that ordering contract visible in this signature.
 */
export function useChatPageResourcesController({
  activeSlot,
  activeSlotRef,
  messages,
  slotLoading,
  dispatch,
  queryClient,
  showActionError,
  composer,
  capture,
  boardFirst = false,
}: UseChatPageResourcesControllerOptions) {
  const {
    inputRef,
    setInput,
    drafts,
    currentProjectRef,
    voiceCaretRef,
    voicePendingCaretRef,
    saveDrafts,
    composerLockedRef,
  } = composer
  const {
    setUploading,
    setUploadError,
    setUploadHint,
    setUploadHintFor,
    setResizedInfo,
    snipSlotRef,
    setSnipFrame,
  } = capture
  // An embedded pane offline declines a drop or paste before an upload that can
  // only fail; the refusal goes once the pane is back.
  const paneOnline = usePaneOnline()
  useEffect(() => {
    if (paneOnline) setUploadHint(prev => (prev === offlineUploadHint() ? '' : prev))
  }, [paneOnline, setUploadHint])
  // Resolved here, inside the query provider, and handed to the strip model:
  // `usePanelTabs` stays provider-free so every other consumer of it does not
  // inherit a `QueryClientProvider` requirement.
  const panelTabDescriptors = usePanelTabDescriptors()
  // The Search tab holds the strip's focus while the history search is open.
  const tabsCtl = usePanelTabs(activeSlot, panelTabDescriptors, { boardFirst, keepFocusIds: CHAT_HISTORY_SEARCH_TAB_IDS })
  // An MCP App tab hosts a null-origin iframe with no storage: unmounting it
  // reloads the app and destroys whatever the user has drawn (see
  // docs/architecture/dashboard-iframe-hosts.md). The whole SidePanel subtree is normally
  // gated on `activityOpen`, so closing the panel would unmount it. While an app
  // tab is live we therefore keep the subtree MOUNTED and hide it instead — the
  // same hide-not-unmount rule SidePanel already applies to its own tab bodies.
  // With no app tab, behaviour is unchanged (the panel still unmounts on close,
  // preserving the existing exit animation).
  // Across ALL slots, not just the active one: with cross-slot hosting a frame
  // belonging to another chat lives in this panel subtree, so deciding to unmount
  // on the active slot's (possibly empty) tab list would destroy that canvas.
  const hasLiveAppTab = useAnyLiveAppTab()
  // Current slot only — unlike app tabs (hosted cross-slot via `allAppTabs`), a
  // Browser tab renders solely from the active slot's strip, and a background
  // slot's browser view already unmounts (its WebContentsView released) on the
  // slot switch. So keep-mounted follows THIS slot's tabs, not every slot's.
  const hasBrowserTab = tabsCtl.tabs.some(t => t.kind === 'browser')
  // History search state. A tab the person opens from the chat (a file, a
  // diff, an app) only switches tabs: the Search tab and its query stay until
  // the person closes it, as in a bot chat. With no chat open there is nothing
  // to search, so ⌘F falls through to the browser.
  const search = useMessageSearch(activeSlot, !!activeSlot)
  const sourceLinkIndex = useRef(new PullRequestLinkIndex())
  // Self-managed GitLab hosts the operator authorized (config-only, read-only
  // here). Without them a pasted self-hosted MR link is not a Changes source.
  // No refetchInterval: polling this shared ['dashboardConfig'] key turned every
  // same-key observer into a poller and wrote a dashboard_config_read SEL entry
  // on each tick. Instead the WS 'slots' push carries the allowlist generation
  // (see useWebSocket), which invalidates this query only when the allowlist
  // actually changes — an edit on disk still propagates, without the churn.
  const { data: sourceHostCfg, error: sourceHostError, errorUpdatedAt: sourceHostErrorAt } = useQuery<{ gitlab_hosts?: string[]; jira_hosts?: string[]; github_hosts?: string[]; bitbucket_server_hosts?: string[]; gerrit_hosts?: string[] } & ServedUploadLimits>({
    queryKey: ['dashboardConfig'],
    queryFn: fetchDashboardConfig,
    staleTime: 30_000,
  })
  // A failed read leaves self-hosted source chips inert, so say so -- once
  // per failure (keyed on errorUpdatedAt), not on every re-render. A re-read
  // the gateway never answered (a dropped link, a restart) while an earlier
  // answer is still cached says nothing: the chips keep working from that
  // answer, and the next connection's first 'slots' frame re-reads this key.
  useEffect(() => {
    if (!sourceHostErrorAt || !sourceHostError) return
    if (sourceHostCfg && isUnansweredRead(sourceHostError)) return
    showActionError(i18nT('pages.chatPage.source_hosts_failed_reason', { reason: errMessage(sourceHostError) || i18nT('pages.chatPage.unknown_error') }))
    // eslint-disable-next-line react-hooks/exhaustive-deps -- one notice per failure
  }, [sourceHostErrorAt])
  const gitlabSourceHosts = sourceHostCfg?.gitlab_hosts
  const sourceHosts = useMemo(() => gitlabSourceHosts ?? [], [gitlabSourceHosts])
  const jiraSourceHosts = sourceHostCfg?.jira_hosts ?? []
  const githubSourceHosts = sourceHostCfg?.github_hosts ?? []
  const bitbucketServerSourceHosts = sourceHostCfg?.bitbucket_server_hosts ?? []
  const gerritSourceHosts = sourceHostCfg?.gerrit_hosts ?? []
  // Operator link rules (dashboard.link_patterns) are registered into the
  // autolink registry by the app shell (useConfigAutolinkRules), so every
  // surface linkifies regardless of whether a chat page has rendered. This
  // controller reads the same ['dashboardConfig'] query only for source hosts.
  // Read through refs by callbacks that must stay identity-stable (they are
  // handed to the sidebar, which re-renders every session row).
  const sourceHostsRef = useRef(sourceHosts)
  sourceHostsRef.current = sourceHosts
  const jiraSourceHostsRef = useRef(jiraSourceHosts)
  jiraSourceHostsRef.current = jiraSourceHosts
  const githubSourceHostsRef = useRef(githubSourceHosts)
  githubSourceHostsRef.current = githubSourceHosts
  const bitbucketServerSourceHostsRef = useRef(bitbucketServerSourceHosts)
  bitbucketServerSourceHostsRef.current = bitbucketServerSourceHosts
  const gerritSourceHostsRef = useRef(gerritSourceHosts)
  gerritSourceHostsRef.current = gerritSourceHosts
  const indexedSourceLinks = sourceLinkIndex.current.update(
    activeSlot,
    messages,
    sourceHosts,
    jiraSourceHosts,
    githubSourceHosts,
    bitbucketServerSourceHosts,
    gerritSourceHosts,
  )
  // One scan, one dedup map, two panels: the extractor returns pull requests and
  // issues together (they share the per-role cap), and the two side-panel tabs
  // consume the halves. useMemo keyed on the index's own result identity — the
  // index returns the SAME array reference until the transcript actually changes,
  // so the halves stay reference-stable and don't retrigger the reconciliation
  // effects below on every render.
  const { changes: sourceLinks, issues: issueLinks } = useMemo(
    () => partitionSourceLinks(indexedSourceLinks),
    [indexedSourceLinks],
  )
  // Which Change / Issue tab is focused, PER SLOT and persisted (see
  // pullRequestLinks.SourceSelections). Per-slot because a single shared value
  // reconciles to the first link of whichever transcript is active, so switching
  // A→B→A dropped A's selection; persisted because the panel tab strip itself
  // survives reloads (mc-panel-tabs:<slot>) and a strip that comes back focused
  // on a tab the user never chose is the bug this closes.
  //
  // React state holds this window's view for rendering; commitSourceSelection
  // does the durable write, merging ONE slot into a freshly read snapshot so a
  // second chat window (a popped-out session shares this localStorage) cannot
  // publish its stale view of the slots it is not looking at. That means this
  // window's map can lag another window's writes to OTHER slots — harmless,
  // since only the active slot is ever read, and far better than losing them.
  const [sourceSelections, setSourceSelections] = useState(loadSourceSelections)
  const selectedSourceUrl = sourceSelection(sourceSelections, activeSlot, 'change')
  const selectedIssueUrl = sourceSelection(sourceSelections, activeSlot, 'issue')
  // The links sidebar chips asked to see, per slot and per kind.
  //
  // The chips and these panels do NOT scan for links the same way: the backend
  // chip scan (state.py) keeps every provider url in the transcript, while the
  // panel's extractor emits only links the AGENT surfaced — a pull request the
  // USER pasted is deliberately a Resource, not a Change. A chip is also drawn
  // from the whole server-side transcript, while the extractor sees only the
  // messages this window has loaded. Either gap would make the chip a dead end
  // (the panel would normalise straight back to the first link it does know), so
  // the clicked link is injected into the list for the session it belongs to.
  //
  // Keyed by slot AND kind, matching the two selection ledgers below. A single
  // last-one-wins record could not hold a revealed pull request and a revealed
  // issue at the same time: revealing an issue evicted the pull request, its
  // injection vanished from `panelSources`, and the Changes reconciliation then
  // normalised the selection onto a DIFFERENT pull request behind the user's back.
  //
  // Durable, for the same reason. The SELECTION pointing at a revealed link is
  // already persisted; without persisting the link too, a reload remembered the
  // url but could no longer produce it, and reconciliation performed that same
  // silent swap one page load later.
  const [revealedSources, setRevealedSources] = useState<RevealedSources>(loadRevealedSources)
  const revealedForSlot = activeSlot ? revealedSources[activeSlot] : undefined
  // A reveal restored from storage was parsed without the allowlist, so its
  // GitLab URL root is resolved here before its project path is read.
  const storedChange = revealedForSlot?.change
  const storedIssue = revealedForSlot?.issue
  const revealedChange = useMemo(
    () => (storedChange ? withGitlabUrlRoot(storedChange, sourceHosts) : null),
    [storedChange, sourceHosts],
  )
  const revealedIssue = useMemo(
    () => (storedIssue ? withGitlabUrlRoot(storedIssue, sourceHosts) : null),
    [storedIssue, sourceHosts],
  )
  // The pull requests the user closed from the Changes strip, per slot. A slot
  // this window has not written is read from storage when it is shown; a close
  // or a reopen writes storage and keeps the slot's new list here.
  const [dismissedBySlot, setDismissedBySlot] = useState<Record<string, ReadonlyMap<string, string>>>({})
  const dismissedSources = useMemo(
    () => (activeSlot ? dismissedBySlot[activeSlot] ?? loadDismissedSources(activeSlot) : new Map<string, string>()),
    [activeSlot, dismissedBySlot],
  )
  const setSourceDismissed = useCallback((slot: string, url: string, dismissed: boolean) => {
    const stored = commitDismissedSource(slot, url, dismissed)
    setDismissedBySlot(previous => ({ ...previous, [slot]: stored }))
  }, [])
  const dismissSource = useCallback((url: string) => {
    if (activeSlotRef.current) setSourceDismissed(activeSlotRef.current, url, true)
  }, [activeSlotRef, setSourceDismissed])
  // The scan without the closed pull requests: what the panel lists, and what
  // may open the Changes tab when it grows.
  const shownSourceLinks = useMemo(
    () => (dismissedSources.size ? sourceLinks.filter(link => !dismissedSources.has(sourceLinkKey(link))) : sourceLinks),
    [sourceLinks, dismissedSources],
  )
  // Compared by `sourceLinkKey`, not url: a link revealed (and persisted) at an
  // older revision is the same review the scan now lists at its newest one, and
  // injecting it would show that review twice. The scan's url wins, since it
  // follows the transcript as new revisions are mentioned.
  const panelSources = useMemo(() => {
    if (!revealedChange) return shownSourceLinks
    const revealedKey = sourceLinkKey(revealedChange)
    return dismissedSources.has(revealedKey) || shownSourceLinks.some(link => sourceLinkKey(link) === revealedKey)
      ? shownSourceLinks
      : [revealedChange, ...shownSourceLinks]
  }, [shownSourceLinks, revealedChange, dismissedSources])
  const panelIssues = useMemo(() => (
    revealedIssue && !issueLinks.some(link => link.url === revealedIssue.url)
      ? [revealedIssue, ...issueLinks]
      : issueLinks
  ), [issueLinks, revealedIssue])
  // Fields whose durable write storage REFUSED, per slot. Storage then holds an
  // older url than the user's live choice, so adoption must not take it back
  // (see adoptSourceSelections). A ref, not state: it changes nothing on screen
  // and must not re-render.
  const unpersistedSelectionsRef = useRef<Record<string, Partial<Record<SourceLinkKind, boolean>>>>({})
  // Fields whose on-screen value is a provisional fallback rather than a real
  // choice. The value is the link count seen when the fallback was taken, so the
  // storage re-read below can retry only once the transcript has actually GROWN
  // rather than on every render. Cleared by an explicit pick or a successful
  // restore.
  const provisionalFallbackRef = useRef<Record<string, Partial<Record<SourceLinkKind, number>>>>({})
  const selectSource = useCallback((kind: SourceLinkKind, url: string, forSlot?: string) => {
    // `forSlot` is for a pick made on a session that is not on screen yet — a
    // sidebar chip switches sessions and selects in one gesture, and
    // activeSlotRef is assigned during RENDER, so at call time it still names the
    // chat being left.
    const slot = forSlot ?? activeSlotRef.current
    setSourceSelections(previous => withSourceSelection(previous, slot, kind, url))
    const outcome = commitSourceSelection(slot, kind, url)
    if (!slot) return
    // An explicit choice supersedes any provisional fallback for this field.
    const provisional = { ...provisionalFallbackRef.current[slot] }
    delete provisional[kind]
    provisionalFallbackRef.current = { ...provisionalFallbackRef.current, [slot]: provisional }
    const failed = { ...unpersistedSelectionsRef.current[slot] }
    // 'failed' means storage refused the write and still holds an older url;
    // 'unchanged' means storage already agrees. Both are explicit writes, so the
    // ledger records exactly whether this selection reached storage.
    if (outcome === 'failed') failed[kind] = true
    else delete failed[kind]
    unpersistedSelectionsRef.current = { ...unpersistedSelectionsRef.current, [slot]: failed }
  }, [activeSlotRef])
  const selectSourceUrl = useCallback((url: string) => selectSource('change', url), [selectSource])
  const selectIssueUrl = useCallback((url: string) => selectSource('issue', url), [selectSource])
  // A RECONCILED pick is derived from the transcript, not chosen by the user, and
  // is deliberately IN-MEMORY ONLY — it never writes to storage.
  //
  // Persisting it bought nothing and cost correctness. The fallback is
  // deterministic (`sourceLinks[0]`), so a session where the user never picked a
  // tab recomputes the same answer on return without any stored value; the only
  // case persistence changes is a choice that DIFFERS from the first link, which
  // is exactly what an explicit click already records. Meanwhile every write from
  // here could destroy a real choice, because the fallback also fires whenever the
  // transcript on screen is provisional — `switchSlot.pending` serves a cached
  // transcript with `slotLoading` already false while the fetch is still in
  // flight, and a transcript missing a url is not proof the url is gone.
  //
  // The slot is marked provisional so the reconciliation effects know to look in
  // storage once for a better answer (see the effects below).
  const reconcileSelection = useCallback((kind: SourceLinkKind, url: string, seen = 0) => {
    const slot = activeSlotRef.current
    setSourceSelections(previous => withSourceSelection(previous, slot, kind, url))
    if (!slot) return
    provisionalFallbackRef.current = {
      ...provisionalFallbackRef.current,
      [slot]: { ...provisionalFallbackRef.current[slot], [kind]: seen },
    }
  }, [activeSlotRef])
  // The panels normalize their own selection when the remembered url is not among
  // the tabs they render, and that is NOT a user choice — route it to the
  // in-memory path so it cannot overwrite storage. Before this split the panels
  // were handed the persisting callback, which made their normalize a durable
  // write and defeated the whole in-memory-only rule.
  const reconcileSourceUrl = useCallback(
    (url: string) => reconcileSelection('change', url, panelSources.length),
    [reconcileSelection, panelSources.length],
  )
  const reconcileIssueUrl = useCallback(
    (url: string) => reconcileSelection('issue', url, panelIssues.length),
    [reconcileSelection, panelIssues.length],
  )

  // Re-read storage for a slot whose on-screen value is a provisional fallback.
  //
  // Without this the fallback would stick for the life of the document: nothing
  // else re-reads storage in the window that wrote it — loadSourceSelections runs
  // only in the useState initializer, and the `storage` event never fires in the
  // writing document — so the user would keep seeing the fallback instead of the
  // tab they left open until a reload.
  //
  // Retried only when the transcript has GROWN since the fallback was taken. A
  // transcript is append-only within a slot, so growth is the only way a
  // previously-absent url can appear, and gating on it keeps this off the
  // per-render (and per-streaming-chunk) path. Membership in `links` is the
  // "the fetch proved it still exists" condition. A stored url names its review
  // even when `links` now carries that review at a newer revision, so the
  // restore lands on the listed url for the same review.
  const restoreFromStorage = useCallback((
    kind: SourceLinkKind,
    links: readonly PullRequestLink[],
  ): boolean => {
    const slot = activeSlotRef.current
    if (!slot) return false
    const seen = provisionalFallbackRef.current[slot]?.[kind]
    if (seen === undefined || links.length <= seen) return false

    const stored = sourceSelection(loadSourceSelections(), slot, kind)
    const listed = stored ? findSourceForUrl(links, stored) : undefined
    if (listed) {
      const provisional = { ...provisionalFallbackRef.current[slot] }
      delete provisional[kind]
      provisionalFallbackRef.current = { ...provisionalFallbackRef.current, [slot]: provisional }
      setSourceSelections(previous => withSourceSelection(previous, slot, kind, listed.url))
      return true
    }
    // Not there yet — wait for further growth rather than re-reading every render.
    provisionalFallbackRef.current = {
      ...provisionalFallbackRef.current,
      [slot]: { ...provisionalFallbackRef.current[slot], [kind]: links.length },
    }
    return false
  }, [activeSlotRef])

  // Adopt a sibling window's writes. `storage` fires in every OTHER document on
  // this origin, so the window that did NOT write is the one that needs to
  // re-read. Without this, a window carries its mount-time view until reload and
  // two windows focused on the same session would each show their own last
  // choice. The event's newValue is ignored in favour of a full re-read, so the
  // loader's own validation and bounds apply to whatever a sibling wrote.
  //
  // The urls THIS window can actually SHOW go in with the read: adoption is
  // conditional on them for the active slot, which is what keeps two windows
  // with divergent transcripts from overwriting each other in a loop (see
  // adoptSourceSelections). The panel lists rather than the raw scan, so a link
  // revealed from a sidebar chip is not taken back by a sibling's write. Read
  // through a ref because the listener is registered once and must see the
  // current lists at event time.
  const availableSourceUrls = useMemo(() => ({
    change: panelSources.map(source => source.url),
    issue: panelIssues.map(issue => issue.url),
  }), [panelSources, panelIssues])
  const availableSourceUrlsRef = useRef(availableSourceUrls)
  availableSourceUrlsRef.current = availableSourceUrls
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.storageArea && event.storageArea !== localStorage) return
      // key === null is a storage.clear(), which does concern us. Otherwise
      // match the store's key prefix — the selection lives in one key per
      // (slot, kind), so there is no single literal to compare against.
      if (event.key !== null && !isSourceSelectionKey(event.key)) return
      setSourceSelections(previous => adoptSourceSelections(
        previous,
        activeSlotRef.current,
        availableSourceUrlsRef.current,
        unpersistedSelectionsRef.current,
      ))
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [activeSlotRef])

  // Add and focus the per-slot Changes / Issues tabs for newly detected URLs,
  // but leave panel visibility under explicit user control. Both kinds share one
  // seen-url bookkeeping set (it is keyed by url, and the cap is a per-slot
  // budget), so each kind is recorded separately only to learn WHICH tab to open.
  const [seenSourceUrls] = useState(loadSeenPullRequestLinks)
  useEffect(() => {
    const newChanges = recordNewPullRequestLinks(seenSourceUrls, activeSlot, shownSourceLinks)
    const newIssues = recordNewPullRequestLinks(seenSourceUrls, activeSlot, issueLinks)
    if (!newChanges && !newIssues) return
    persistSeenPullRequestLinks(seenSourceUrls)
    // Automatic: a discovery focus, not a request, so a panel opened later
    // with Pin Summary on still lands on Summary, and a Summary the landing
    // chose keeps the focus (see `openView`).
    if (newChanges) tabsCtl.openView('changes', { automatic: true })
    if (newIssues) tabsCtl.openView('issues', { automatic: true })
    // tabsCtl is intentionally not a dependency: this effect reacts only to
    // source discovery, not tab focus or panel visibility changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSlot, shownSourceLinks, issueLinks, seenSourceUrls])

  useEffect(() => {
    // An uncached slot temporarily has no messages while its history hydrates.
    // Preserve the persisted strip until that source-of-truth load settles.
    if (slotLoading) return
    // Reconciled against the list the PANEL renders, not the raw transcript scan:
    // a link revealed from a sidebar chip is a real, user-chosen tab, and judging
    // it against the scan alone would normalise the selection straight off it.
    // A previous provisional render may have fallen back in memory while storage
    // still holds the tab the user chose; look there first once links appear.
    if (restoreFromStorage('change', panelSources)) return
    if (panelSources.length === 0) {
      // Changes is a permanently pinned tab (SidePanel.syncPinned) — never
      // auto-close it here. Just clear the source selection; the tab stays put
      // and renders its empty state until sources are detected again.
      //
      // Two guards, both load-bearing:
      //  - transcript LOADED, not merely empty. switchSlot.rejected (a dropped
      //    history fetch) empties `messages` AND drops slotLoading in one reducer
      //    pass, so the guard above does not hold; since the selection is durable,
      //    clearing there would outlive the failure and lose the tab on retry.
      //  - something to clear. commitSourceSelection enumerates storage to decide
      //    whether the value already matches, and these effects re-run on every
      //    streaming chunk (the link index hands back a fresh array per chunk), so
      //    an unconditional clear costs a full enumeration per chunk for every
      //    session that never mentions a pull request — the common case.
      if (messages.length && selectedSourceUrl) reconcileSelection('change', '')
      return
    }
    // First-wins fallback ONLY when the remembered url is gone from the
    // transcript: while it is still present, selectedSourceUrl already carries
    // the restored per-slot choice and this reconciliation leaves it alone.
    if (!panelSources.some(source => source.url === selectedSourceUrl)) {
      // Storage may still hold the tab the user actually chose — absent from an
      // earlier PROVISIONAL transcript but present now that the fetch landed.
      // Look there once before falling back, gated on the url being in THIS
      // transcript (that gate IS the "the fetch proved it exists" condition).
      //
      // A remembered url can also be an older revision of a review the list now
      // carries at its newest url. That is still the user's tab, so stay on the
      // same review rather than jumping to the first one.
      const sameChange = findSourceForUrl(panelSources, selectedSourceUrl)
      reconcileSelection('change', (sameChange ?? panelSources[0]).url, panelSources.length)
    }
    // reconcileSourceUrl reads the active slot through a ref, so it is stable and
    // this effect reacts only to sources, selection, and hydration state.
  }, [panelSources, selectedSourceUrl, slotLoading, messages.length, reconcileSelection, restoreFromStorage])

  useEffect(() => {
    // Same first-wins / clear-on-empty reconciliation as the Changes selection
    // above, including the loaded-transcript guard on the clear.
    if (slotLoading) return
    if (restoreFromStorage('issue', panelIssues)) return
    if (panelIssues.length === 0) {
      if (messages.length && selectedIssueUrl) reconcileSelection('issue', '')
      return
    }
    if (!panelIssues.some(issue => issue.url === selectedIssueUrl)) {
      reconcileSelection('issue', panelIssues[0].url, panelIssues.length)
    }
  }, [panelIssues, selectedIssueUrl, slotLoading, messages.length, reconcileSelection, restoreFromStorage])

  const addSourceCommentToChat = useCallback((text: string) => {
    setInput(previous => previous.trim() ? [previous.trimEnd(), text].join('\n\n') : text)
  }, [setInput])

  const { colorTheme } = useTheme()
  // Mirror colorTheme into a ref so the `send` callback (which does not depend
  // on colorTheme, to avoid re-creating on every theme switch) can always read
  // the current theme without going stale — otherwise a theme change with no
  // activeSlot change sends the previous theme's color_theme to the backend,
  // mis-injecting the persona.
  const colorThemeRef = useRef(colorTheme)
  useEffect(() => { colorThemeRef.current = colorTheme }, [colorTheme])
  // Opening a document into the side panel has one page-level consequence the
  // shared actions do not know about: the panel must be revealed. An open
  // history search keeps its Search tab and query behind the tab just focused.
  /** The side panel is bound to activeSlot, and split view never moves
   *  activeSlot with pane focus. So a document a split pane opens for a chat
   *  the panel is not showing switches the panel to that chat, the way
   *  `openCrewSession` does. A click on a listed session: it announces and is
   *  a gesture. */
  const showPaneChat = useCallback((slot: string) => {
    dispatch(switchSlot({ key: slot, announceOnMissing: true, gesture: true }))
  }, [dispatch])
  // `slot` is the chat a split pane opened the tab for. The document actions
  // pass it only for an explicit pane open, and only when the active chat did
  // not change during the read, so this compares against the chat that was
  // active at the click. An open the user walked away from never pulls them
  // back. Switching only here, after the tab is open, means a failed read
  // never switches the panel. A read can still succeed offline from the
  // query cache, so the switch also waits for a live gateway: offline its
  // fetch is rejected and blanks the pane until reconnect (the reason
  // ChatPage withholds the folder opener offline). Read at call time from the
  // store, so the callback keeps one identity across connection changes.
  const revealDockAfterOpen = useCallback((slot?: string | null) => {
    if (slot != null && slot !== activeSlotRef.current && store.getState().dashboard.connected) showPaneChat(slot)
    dispatch(openActivityPanel())
  }, [dispatch, showPaneChat, activeSlotRef])
  // File open / artifact open / file save are the shared SidePanel host actions
  // (`usePanelDocumentActions`) — one implementation with the Members page, so
  // the 404-vs-error read contract, the artifact involvement breadcrumb and the
  // save-baseline reconcile cannot drift between hosts.
  const {
    openFile: openFileTab,
    openWorkingTreeDiff: handleOpenWorkingTreeDiff,
    openArtifact: handleArtifactOpen,
    saveFile: handleFileSave,
  } = usePanelDocumentActions({
    tabsCtl,
    slotRef: activeSlotRef,
    queryClient,
    showActionError,
    onOpened: revealDockAfterOpen,
  })

  /** Open a file as a panel tab. `opts.slot` is the split-pane override
   *  (#9921). The tab lands in the pane's own strip, and once it is open
   *  `revealDockAfterOpen` switches the panel to that chat. Without the switch
   *  the panel kept showing another chat's strip, so a file chip or a diff's
   *  Open button in a split pane seemed to do nothing. Held, because the
   *  pane's chat loads its history after the switch and a link found there
   *  must not take the focus from the file. */
  const handleFileOpen = useCallback((filePath: string, opts?: Parameters<typeof openFileTab>[1]) => {
    const slot = opts?.slot
    if (slot == null || slot === activeSlotRef.current) return openFileTab(filePath, opts)
    return openFileTab(filePath, { ...opts, hold: true })
  }, [openFileTab, activeSlotRef])

  /** Open a DIRECTORY as a panel tab.
   *
   *  The folder twin of handleFileOpen, and deliberately much thinner: there is
   *  no content to prefetch (FolderPanel owns its own ['browse-files', path]
   *  query). Only reachable for paths the backend already
   *  confirmed are directories, so there is no not-found branch to handle.
   *  `opts.slot` is the same split-pane override openFile takes (#9921); a
   *  pane whose chat is not the one the panel shows switches the panel to it. */
  const handleFolderOpen = useCallback((dirPath: string, opts?: { slot?: string | null }) => {
    const slot = opts?.slot !== undefined ? opts.slot : (activeSlotRef.current ?? null)
    if (slot !== null && slot !== activeSlotRef.current) {
      // The panel is bound to activeSlot, so reveal the pane's chat the way
      // `openCrewSession` does: open held (its history loads after the
      // switch), then switch.
      tabsCtl.openFolder(dirPath, slot, { hold: true })
      showPaneChat(slot)
    } else {
      tabsCtl.openFolder(dirPath, slot)
    }
    dispatch(openActivityPanel())
  // eslint-disable-next-line react-hooks/exhaustive-deps -- `activeSlotRef` is a ref, read at call time; listing it changes nothing
  }, [tabsCtl, dispatch, showPaneChat])


  /** Reveal the Crew (Workers) tab from the Crew Mode dispatch-notice button.
   *
   *  The slot rebind + tab select + panel open is the SHARED
   *  `openCrewSession` reveal (switch to the card's slot so the panel it opens
   *  is that chat's, not the active one's in split view; select Workers; open
   *  the dock) — reused rather than re-spelled, so there is ONE reveal path.
   *  `keepPanel` is true: the button is a deliberate "open the Crew tab", so it
   *  always reveals, on desktop and the phone overlay alike. This single
   *  callback is threaded to every notice surface (single chat and split pane),
   *  so there is no second copy. */
  const handleOpenCrewTab = useCallback((slot: string) => {
    openCrewSession(dispatch, slot, true)
  }, [dispatch])


  // Open the diff panel from a file-change chip click. Closes the
  // markdown viewer and the activity panel so panels stay mutually exclusive.
  const handleOpenDiff = useCallback((filePath: string, modified: string, original: string) => {
    // If the IntelliJ plugin's file bridge is active, dispatch the event
    // with before/after content so the plugin can show a native IntelliJ
    // diff viewer (with syntax highlighting). Skip the dashboard's
    // own DiffPanel in that case — the plugin sets the flag on page load.
    try {
      window.dispatchEvent(new CustomEvent('kirocrew-file-open', {
        detail: { path: filePath, before: original, after: modified },
      }))
    } catch { /* the IDE bridge is optional; the dashboard path below still runs */ }
    if ((window as unknown as { __kirocrewPluginHandlesFiles?: boolean }).__kirocrewPluginHandlesFiles) return
    // Brand-new file (no prior content): a diff would render as one big green
    // all-additions block, which hurts readability. Open the normal readable
    // file view instead — there's no meaningful "before" to compare against.
    // Identical content (no-op): the diff editor shows two identical panes with
    // zero signal — fall through to the readable file view as well.
    if (!original || !original.trim() || original === modified) { handleFileOpen(filePath); return }
    tabsCtl.openDiff(filePath, modified, original)
    dispatch(openActivityPanel())
  }, [tabsCtl, dispatch, handleFileOpen])


  /** Report an attachment failure to the slot whose files failed. On screen it
   *  is `showOnScreen` (the banner or the action notice). Any other slot holds
   *  it (`holdSlotUploadFailure`) until that chat is shown, where the upload
   *  banner takes it. A slot a memory-mode switch replaced reports to its
   *  successor once that switch commits; until then the failure stays with
   *  the slot, which keeps it if the switch fails. */
  // The page can unmount while a request runs (the person left /chat). Its
  // setters then go nowhere, so the failure is held for the remount.
  const pageMountedRef = useRef(true)
  useEffect(() => {
    pageMountedRef.current = true
    return () => { pageMountedRef.current = false }
  }, [])
  const reportAttachmentFailure = useCallback((message: string, fromSlot: string | null, showOnScreen: (m: string) => void) => {
    // A slot still on screen in a mounted page was not replaced, whatever an
    // older entry in the succession table says. An unmounted page's ref is
    // frozen, so it always follows the table.
    const forSlot = pageMountedRef.current && fromSlot === activeSlotRef.current ? fromSlot : (resolveSlotSuccession(fromSlot, { committedOnly: true }) ?? null)
    if (!forSlot || (pageMountedRef.current && forSlot === activeSlotRef.current)) { showOnScreen(message); return }
    holdSlotUploadFailure(forSlot, message)
  }, [activeSlotRef])

  const takeScreenshot = useCallback(async () => {
    // Capture the slot at click-time. If the user switches away before the
    // screenshot promise resolves, we must land the file in the slot the user
    // was looking at when they clicked — not whatever slot is now active.
    const requestSlot = activeSlotRef.current
    // A capture needs a session to land in, so none starts without one.
    if (!requestSlot) return
    setUploading(true)
    holdComposerSend(requestSlot)
    // A memory-mode switch can replace the slot while the capture runs; the pin
    // keeps its successor resolvable so the file or a failure lands where it lives.
    pinSlotSuccession(requestSlot)
    let completedPaths: string[] = []
    try {
      const { path } = await api.screenshot()
      if (path) completedPaths = [path]
    } catch (e) {
      // Cancellation is NOT an error path, so nothing that lands here is one:
      // a cancelled capture answers 200 with `{"path": ""}` (the `if (path)`
      // guard above absorbs it). What reaches this catch is a real failure --
      // the 400 off macOS, the 120s capture timeout, or the request never
      // reaching the gateway -- and the bare `catch {}` this replaces left the
      // user clicking Screenshot with no attachment and no notice. The server
      // states the cause, so pass it through rather than paraphrasing it.
      reportAttachmentFailure(
        i18nT('pages.chatPage.screenshot_failed_reason', { reason: errMessage(e) || i18nT('pages.chatPage.unknown_error') }),
        requestSlot,
        m => showActionError(m),
      )
    } finally {
      // Where the slot lives once a switch has committed; until then that switch
      // collects what lands in `requestSlot`. The hold stays where it was taken.
      const landing = resolveSlotSuccession(requestSlot, { committedOnly: true }) ?? requestSlot
      releaseSlotSuccession(requestSlot)
      landComposerAttachments(landing, completedPaths)
      releaseComposerSend(requestSlot)
      setUploading(false)
    }
  }, [activeSlotRef, setUploading, showActionError, reportAttachmentFailure])

  // Every capture owns a token and a counted hold. The active overlay releases
  // only its token, while capture failure and unmount release the specific
  // tokens they own. A stale capture cannot publish over a newer generation.
  const snipTokenRef = useRef(0)
  const latestSnipTokenRef = useRef<number | null>(null)
  const activeSnipTokenRef = useRef<number | null>(null)
  const snipHoldsRef = useRef(new Map<number, string | null>())
  const endSnipHold = useCallback((token = activeSnipTokenRef.current) => {
    if (token === null) return
    const held = snipHoldsRef.current.get(token)
    if (held === undefined) return
    snipHoldsRef.current.delete(token)
    if (activeSnipTokenRef.current === token) activeSnipTokenRef.current = null
    releaseComposerSend(held)
  }, [])
  const beginSnipHold = useCallback((slot: string | null) => {
    const token = ++snipTokenRef.current
    latestSnipTokenRef.current = token
    holdComposerSend(slot)
    snipHoldsRef.current.set(token, slot)
    return token
  }, [])
  useEffect(() => () => {
    for (const token of [...snipHoldsRef.current.keys()]) endSnipHold(token)
  }, [endSnipHold])
  /** Hold the send, then capture. A capture with no frame releases its own
   * hold. A capture superseded by a newer generation drops its frame too. */
  const snipFrom = useCallback(async (capture: () => Promise<HTMLCanvasElement | null>) => {
    const token = beginSnipHold(activeSlotRef.current)
    let canvas: HTMLCanvasElement | null = null
    try {
      canvas = await capture()
    } catch (e) {
      // A pane refusal (the packaged app's display-capture trust gate) is not
      // a cancel: say so, or the snip button reads as broken.
      if (!(e instanceof ScreenSnipRefusedError)) throw e
      showActionError(i18nT('pages.chatPage.snip_refused_in_embedded_pane'))
    } finally {
      if (!canvas) endSnipHold(token)
    }
    if (!canvas) return
    if (token !== latestSnipTokenRef.current) {
      endSnipHold(token)
      return
    }
    activeSnipTokenRef.current = token
    setSnipFrame(canvas)
  }, [beginSnipHold, endSnipHold, activeSlotRef, setSnipFrame, showActionError])

  /** Screen capture entry: cross-platform snip+crop when supported, else native macOS screenshot. */
  const handleCapture = useCallback(async () => {
    // Locked by a memory-mode switch: a capture finishing after the upload
    // handover would land in the slot being deleted and vanish.
    if (!activeSlotRef.current || composerLockedRef.current) return
    // An embedded pane offline refuses the upload this capture is for.
    if (!paneOnline) { setUploadHint(offlineUploadHint()); return }
    snipSlotRef.current = activeSlotRef.current
    if (!screenSnipSupported) { takeScreenshot(); return }
    await snipFrom(() => captureScreen())
  }, [composerLockedRef, snipSlotRef, activeSlotRef, takeScreenshot, snipFrom, paneOnline, setUploadHint])

  // The Web Preview tab's crop button asks for an area screenshot via a window
  // event. Same crop→attach pipeline as the composer button, but capture pre-
  // targets THIS tab (preferCurrentTab) so the browser prompt is a single
  // "Share this tab?" confirm instead of the full source picker. (Desktop app:
  // no prompt either way via setDisplayMediaRequestHandler.)
  useEffect(() => {
    const onSnip = async () => {
      if (!activeSlotRef.current || composerLockedRef.current) return
      // Same refusal as handleCapture, before the browser asks to share.
      if (readsOfflineNow(store.getState().dashboard)) { setUploadHint(offlineUploadHint()); return }
      snipSlotRef.current = activeSlotRef.current
      if (!screenSnipSupported) { takeScreenshot(); return }
      await snipFrom(() => captureScreen(currentTabCaptureDeps()))
    }
    window.addEventListener(PREVIEW_SNIP_EVENT, onSnip)
    return () => window.removeEventListener(PREVIEW_SNIP_EVENT, onSnip)
  }, [composerLockedRef, snipSlotRef, activeSlotRef, takeScreenshot, snipFrom, setUploadHint])

  /** Upload files via browser File API (cross-platform) */
  // The client-side pre-checks that refuse a file set BEFORE anything is sent:
  // too many files, or one over its limit. Returns the hint to show and
  // whether "Upload anyway" can send the set, or null when it passes.
  // Synchronous and side-effect-free so a caller (handleDrop) can decide the
  // refusal in the same tick as the drop, rather than after an upload's
  // network round-trip. A file over its limit would otherwise upload in full,
  // a long wait for a large video, only for the server to refuse it. A video
  // is held to the video limit, anything else to `dashboard.upload_max_mb`. A
  // limit not served is not checked; the server's 413 is the only check for it.
  const localUploadRefusal = useCallback((files: File[], limits: ServedUploadLimits | undefined): { hint: string; anyway: boolean } | null => {
    if (files.length > 20) return { hint: i18nT('pages.chatPage.too_many_files_max_20'), anyway: false }
    const over = oversizeRefusal(files, limits)
    if (over) return { hint: oversizeHint(over), anyway: over.anyway }
    return null
  }, [])

  // Resolves true when a client-side pre-check refused the files and set its
  // own hint (too many, or one over the cap), so a caller that also wants to
  // show a hint (a mixed drop carrying a refused folder) does not overwrite it.
  // `overLimit` is the hint's "Upload anyway": no size check, and the server
  // holds the request to its "Upload anyway" ceilings.
  const uploadFiles = useCallback(async (files: File[], targetSlot?: string | null, { overLimit = false }: { overLimit?: boolean } = {}): Promise<boolean> => {
    if (!files.length) return false
    // Same slot-capture pattern as takeScreenshot — see note there. An explicit
    // targetSlot (e.g. the slot that initiated a snip) overrides the live slot
    // so an async capture lands where it started, not where the user switched to.
    const requestSlot = targetSlot !== undefined ? targetSlot : activeSlotRef.current
    setUploadError('')
    // Every size hint and offer here is keyed to the chat the files belong to,
    // never through setUploadHint, which is bound to the chat on screen: a
    // Browser panel annotation can upload for a chat the person has since left.
    setUploadHintFor(requestSlot, '')
    // Read when it runs: a snip overlay holds the callback it got at release,
    // and the link can come back while the crop encodes. The offline hint is
    // about the link, not the files, so it goes to the chat on screen, where
    // the pane's online effect clears it.
    if (readsOfflineNow(store.getState().dashboard)) { setUploadHint(offlineUploadHint()); return true }
    const refuse = (refusal: { hint: string; anyway: boolean }, offered: File[] = files, at: string | null = requestSlot) => {
      setUploadHintFor(at, refusal.hint, refusal.anyway ? { files: offered, target: at } : null)
    }
    // The limits have not been read yet (the page just loaded) or the read
    // failed: the size check waits for them below, after Send is held.
    const awaitLimits = !overLimit && sourceHostCfg === undefined
    const refusal = files.length > 20 || (!overLimit && !awaitLimits) ? localUploadRefusal(files, sourceHostCfg) : null
    if (refusal) { refuse(refusal); return true }
    setUploading(true)
    // One request per file, each with its own AbortController, Send hold and
    // registry entry (so its own chip, progress and cancel). Each controller
    // is registered per slot in the shared composerSendHolds registry, not
    // kept on this hook: the hold outlives a remount of the page, so a page
    // remounted mid-upload still shows the chip and can cancel a request it
    // did not start. Every hold is taken here, before the first await, so the
    // snip hand-off in handleSnipComplete never leaves Send free.
    const controllers = files.map(file => {
      const controller = new AbortController()
      holdComposerSend(requestSlot)
      registerComposerUpload(requestSlot, controller, file.name)
      return controller
    })
    if (awaitLimits) {
      // Each file shows as uploading, and holds Send, while the limits load;
      // nothing is sent until they are checked against them.
      const limits = await loadUploadLimits(queryClient)
      // A file cancelled from its chip during the wait is neither checked nor
      // offered again: "Upload anyway" must never send it.
      const kept = files.filter((_, index) => !controllers[index].signal.aborted)
      const late = kept.length ? localUploadRefusal(kept, limits) : null
      // Where the set lives now, read before any file is unregistered: a
      // memory-mode switch during the wait hands every upload of requestSlot,
      // with its hold, to the replacement chat, and deletes requestSlot's chat.
      const at = composerUploadSlot(controllers[0]) ?? requestSlot
      if (late) {
        for (const controller of controllers) {
          const landing = composerUploadSlot(controller) ?? requestSlot
          unregisterComposerUpload(landing, controller)
          finishComposerAttachment(landing, [])
        }
        setUploading(false)
        // Off screen the hint keeps its files and Upload anyway offer until
        // that chat is shown again.
        refuse(late, kept, at)
        return true
      }
      // No limit could be read: the server checks each file alone. Said beside
      // the attempt; the server's 413 replaces it if a file is refused. Not
      // said when every file was cancelled, since then nothing is sent.
      if (limits === undefined && kept.length > 0) {
        reportAttachmentFailure(
          i18nT('pages.chatPage.upload_limit_unavailable'),
          at,
          message => setUploadError(message),
        )
      }
    }
    await Promise.all(files.map(async (file, index) => {
      const controller = controllers[index]
      let completedPaths: string[] = []
      // Reported in `finally`, once the slot this upload lands in is known.
      let failure = ''
      try {
        // Through the shared in-flight limit: a file waiting its turn has sent
        // nothing, and a cancel while it waits drops it unsent (an AbortError).
        const res = await runQueuedUpload(controller.signal, () => api.uploadFiles([file], controller.signal,
          (loaded, total) => reportComposerUploadProgress(controller, loaded, total), { overLimit }))
        if (res.error) {
          failure = i18nT('pages.chatPage.upload_failed_error', { error: res.error })
        } else if (res.paths?.length) {
          completedPaths = res.paths
        }
        if (!res.error && res.resizedByPath && Object.keys(res.resizedByPath).length) {
          setResizedInfo(prev => ({ ...prev, ...res.resizedByPath }))
        }
      } catch (err) {
        // A cancel the user asked for is not a failure. A refusal of the file
        // itself returns as `res.error` above, so a throw here is the transport
        // or the session, never the file's type or size. A transport reject is
        // a TypeError reading "Failed to fetch", which is not user-facing copy.
        if ((err as Error | undefined)?.name !== 'AbortError') {
          const message = (err as Error | undefined)?.message
          const reason = !message || err instanceof TypeError ? i18nT('pages.chatPage.connection_error') : message
          failure = i18nT('pages.chatPage.upload_failed_error', { error: reason })
        }
      } finally {
        // Where THIS upload lives now: the replacement when a memory-mode switch
        // handed it over (with its hold) while it ran, else where it started.
        const landing = composerUploadSlot(controller) ?? requestSlot
        if (failure) reportAttachmentFailure(failure, landing, m => setUploadError(m))
        // Drop only THIS request's controller: its siblings keep their chips.
        unregisterComposerUpload(landing, controller)
        finishComposerAttachment(landing, completedPaths)
      }
    }))
    // Once the whole set has settled. Still shared with a concurrent set or a
    // screenshot, which can clear it first; Send reads the holds, not this.
    setUploading(false)
    // The files were sent (a server-side refusal surfaces as an error above,
    // not a local pre-check hint), so no local-refusal hint was set.
    return false
  }, [activeSlotRef, localUploadRefusal, sourceHostCfg, queryClient, setUploadError, setUploadHint, setUploadHintFor, setUploading, setResizedInfo, reportAttachmentFailure])

  // The too-large hint's "Upload anyway": the same files, to the slot they
  // were picked in, once, past the configured limits. No setting changes.
  const uploadAnyway = useCallback((offer: UploadAnywayOffer<string | null>) => {
    void uploadFiles(offer.files, offer.target, { overLimit: true })
  }, [uploadFiles])

  // An app's `ChatPanel` hands files in through its `attachRef`: for the session on screen
  // at that moment, which in a panel with the sessions rail is the one the person chose. A
  // locked composer takes none, as for a snip.
  usePanelFileIntake(useCallback((files: File[]) => {
    if (activeSlotRef.current && !composerLockedRef.current) void uploadFiles(files, activeSlotRef.current)
  }, [activeSlotRef, composerLockedRef, uploadFiles]))

  /** The overlay's crop: `uploadFiles` takes its own hold synchronously (before
   *  its first await) and only then is the snip's released, so Send is never
   *  free between the two. */
  const handleSnipComplete = useCallback((file: File) => {
    // Offline the upload is refused, so the capture and its crop stay open:
    // releasing the selection again once the pane is back attaches it. Read
    // from the store when the encode lands: the overlay bound this callback
    // when the crop was released, and the link can drop during the encode.
    if (readsOfflineNow(store.getState().dashboard)) { setUploadHint(offlineUploadHint()); return }
    uploadFiles([file], snipSlotRef.current)
    endSnipHold()
    setSnipFrame(null)
  }, [uploadFiles, snipSlotRef, endSnipHold, setSnipFrame, setUploadHint])
  /** Escape, the Cancel button, or an encode failure (onError then onCancel). */
  const handleSnipCancel = useCallback(() => {
    endSnipHold()
    setSnipFrame(null)
  }, [endSnipHold, setSnipFrame])

  // The Browser panel's element annotations arrive as a DRAFT plus a marker
  // screenshot. The text goes into the composer (never sent -- the user adds
  // a sentence and sends), the PNG through the same attachments pipeline as a
  // drop or a snip. Both are routed to the slot whose panel produced them:
  // the panel is session-scoped, the composer is not, so an annotation set
  // finished after switching sessions lands in that session's draft.
  useEffect(() => {
    const onAnnotate = (e: Event) => {
      const d = (e as CustomEvent<PreviewAnnotateDetail>).detail
      if (!d) return
      const slot = d.slot || activeSlotRef.current || ''
      if (d.draft) {
        if (slot && slot !== activeSlotRef.current) {
          setDraft(drafts.current, slot, mergeIntoDraft(drafts.current[slot], d.draft))
          saveDrafts()
        } else {
          setInput(previous => mergeIntoDraft(previous, d.draft))
        }
      }
      if (d.files?.length) void uploadFiles(d.files, slot || undefined)
    }
    window.addEventListener(PREVIEW_ANNOTATE_EVENT, onAnnotate)
    return () => window.removeEventListener(PREVIEW_ANNOTATE_EVENT, onAnnotate)
  }, [uploadFiles, activeSlotRef, drafts, saveDrafts, setInput])

  // Deliver an optimize result to the session that started it when the user
  // navigated away before the request settled. ChatInput only calls this for
  // the cross-session case (it writes the result itself when the originating
  // session is still on screen). Same slot-capture pattern as uploadFiles /
  // the send-failure draft restore: persist into the originating slot's draft
  // unconditionally (recoverable on disk + shown when the user returns), and
  // only splice into the live input when that slot is what's currently on
  // screen — compared against activeSlotRef.current, never the stale closure.
  const handleOptimizeResult = useCallback((slot: string | null, optimized: string) => {
    if (!slot) return
    setDraft(drafts.current, slot, optimized)
    saveDrafts()
    if (slot === activeSlotRef.current) setInput(optimized)
  }, [drafts, saveDrafts, activeSlotRef, setInput])

  const handleDrop = useCallback((dataTransfer: DataTransfer) => {
    if (composerLockedRef.current) return
    // Classify BEFORE acting (issue #743): a dropped folder inserts its path
    // into the composer as an `@rel/` token — the same reference the @-picker
    // stages — instead of taking the upload route, which cannot ingest a
    // directory. Files keep uploading; a mixed drop takes both routes. In a
    // plain browser no real path is visible, so classifyDrop leaves folders
    // on the upload route there (today's behaviour) rather than inserting a
    // misleading bare name.
    // Short relative form when the folder lies inside the project root, absolute
    // otherwise — exactly the picker's own fallback convention. The drop is judged
    // on that form, since it is the text inserted.
    const toToken = (p: string) => makeRelative(p, currentProjectRef.current || '')
    const { files, dirPaths, refusedDirs } = classifyDrop(dataTransfer, toToken)
    if (dirPaths.length) {
      const rels = dirPaths.map(toToken)
      const spliced = spliceDirTokens(inputRef.current, voiceCaretRef.current?.start ?? null, rels)
      if (spliced.changed) {
        // Arm the caret restore the same way the dictation splice does, so the
        // cursor lands just past the inserted tokens once the value commits.
        // Only on a real change: an all-duplicates drop leaves the value
        // identical, React bails out of the no-op setInput, the restore effect
        // never fires, and the armed offset would fire stale on the next
        // unrelated edit, yanking the user's cursor.
        voicePendingCaretRef.current = spliced.caret
        setInput(spliced.value)
      }
    }
    // Decide the files' local refusal SYNCHRONOUSLY, before the upload's
    // network round-trip, so the folder hint is written in the same tick as the
    // drop — not from an async callback that could land in another session or
    // over a newer refusal if the user switches session or drops again while
    // the upload runs.
    const filesRefusedLocally = files.length > 0 && localUploadRefusal(files, sourceHostCfg) !== null
    if (files.length) uploadFiles(files)
    // A dropped folder whose resolved path can't be written as a composer
    // folder token (a space or `@`, or a filesystem root) is refused — nothing
    // is uploaded or inserted — but the reason is the path, not the file type
    // or size. Show it through the upload HINT (the same validation-refusal
    // surface the too-many-files / file-too-large pre-checks use — nothing was
    // sent), not the danger error banner. Set it AFTER uploadFiles' synchronous
    // clear, and only when the files were NOT themselves refused locally: their
    // refusal hint is the one the user must see in that case (#30416).
    if (refusedDirs.length && !filesRefusedLocally) {
      // A refused-folder-only drop skips uploadFiles, so clear any stale
      // upload-error banner from a previous failed upload here (uploadFiles is
      // what clears it otherwise) — the refusal is not that error. A mixed drop
      // already cleared it synchronously inside uploadFiles, and a real upload
      // failure from this drop surfaces later, so this does not wipe it.
      if (!files.length) setUploadError('')
      setUploadHint(i18nT('components.chatInput.tree_drop_folder_refused'))
    }
  }, [composerLockedRef, currentProjectRef, inputRef, voiceCaretRef, voicePendingCaretRef, setInput, setUploadError, setUploadHint, uploadFiles, localUploadRefusal, sourceHostCfg])
  /** The composer's own paste/attach entry: refused while it is locked, unlike
   *  a snip or panel annotation, which name the slot they land in. */
  const composerUploadFiles = useCallback((files: File[]): Promise<void> | undefined => {
    if (composerLockedRef.current) return
    // The paste/attach entry does not carry a refused folder, so the local-
    // refusal bool uploadFiles now returns is irrelevant here; discard it to
    // keep this entry's Promise<void> contract.
    return uploadFiles(files).then(() => {})
  }, [composerLockedRef, uploadFiles])
  const { active: dragOver, dropTargetProps } = useChatFileDrop(handleDrop)
  return {
    tabsCtl,
    hasLiveAppTab,
    hasBrowserTab,
    search,
    sourceHostsRef,
    jiraSourceHosts,
    jiraSourceHostsRef,
    githubSourceHostsRef,
    bitbucketServerSourceHostsRef,
    gerritSourceHostsRef,
    panelSources,
    panelIssues,
    selectedSourceUrl,
    selectedIssueUrl,
    selectSource,
    selectSourceUrl,
    selectIssueUrl,
    reconcileSourceUrl,
    reconcileIssueUrl,
    setRevealedSources,
    dismissSource,
    setSourceDismissed,
    addSourceCommentToChat,
    colorThemeRef,
    handleFileOpen,
    handleOpenWorkingTreeDiff,
    handleFolderOpen,
    handleOpenCrewTab,
    handleArtifactOpen,
    handleOpenDiff,
    handleFileSave,
    handleCapture,
    handleSnipComplete,
    handleSnipCancel,
    uploadFiles,
    composerUploadFiles,
    uploadAnyway,
    handleOptimizeResult,
    dragOver,
    dropTargetProps,
  }
}
