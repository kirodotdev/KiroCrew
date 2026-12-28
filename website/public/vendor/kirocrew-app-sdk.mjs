// Vendor stub: re-exports @kirocrew/app-sdk from the host.
const m = window.__kirocrew_modules?.['@kirocrew/app-sdk']
if (!m) throw new Error('[vendor/kirocrew-app-sdk] Host modules not initialized.')
export const {
  useAppApi, useAppEvents, useTheme, useAppInfo, useNavigate, useNotify,
  useNavBadge, useAppNotifications, useChatLauncher, AppApiProvider,
  useImeGuard, useLanguageGeneration, activeLocale,
  fmtNumber, fmtCurrency, fmtDate, fmtTime, fmtDateTime, fmtRelative, compareText,
  // The App Kit seam level, so an app can feature-detect what this host provides.
  APP_SDK_LEVEL,
  // An app's own origin on the dashboard's port (level 8), and why it has one or not (level 11).
  appWebOrigin, appWebOriginStatus,
  // Marker protocol. Naming an export the host does not provide is a load-time failure for the
  // whole app, so this list is checked against the protocol barrel by chatProtocolBoundary.test.ts.
  parseOptions, deriveFollowUpOptions, extractSteeringAcks, isStatusRow, stripPartialOptionMarker,
  // Chat surfaces and the transcript row registry.
  useChatSession, ChatPanel, ChatEmbed, ChatMessageList,
  // The dashboard's pull-request panel, behind the app's declared source paths (level 2).
  PullRequestPanel,
  // The dashboard's diff viewer, and a session's changed files with their diffs behind the
  // app's declared session-file paths (level 12).
  DiffView, SessionChanges,
  // Issue lists behind the app's declared `/api/source/issues` (level 6).
  useIssues, IssueList, IssueCard,
  // The dashboard's project picker behind the app's declared listing paths (level 7).
  ProjectPicker,
  // The dashboard's live session list and session acts behind the app's declared chat paths (level 8).
  useHostSessions,
  // Media buttons on the tab the app's own agent browses (level 10).
  useBrowserMedia, BROWSER_MEDIA_PATH,
  // The app's browsing list; adding a site asks the owner in the dashboard's dialog (level 13).
  useBrowserSites,
  // Keep the routed page running, hidden, while the app is busy (level 16).
  useKeepAlive,
  // Mark a declared control a guide may point at (level 80).
  useGuideTarget,
  // Guide steps the page starts itself, and the app's own drawing of a guide (level 127).
  AppGuide, useGuideUi,
  // Show a hover card's chat link on the routed page instead of moving to /chat (level 86).
  useClaimChatLinks,
  // Hold an app send that waits for drafts while the page keeps one (level 95).
  useDraftReport,
  // What a chat the app's declaration covers is doing (level 125).
  useChatActivity,
  // A startup app's own box beside the docked composer's send button (level 99).
  useComposerSpots,
  // The live view of the app's own slot, take over and hand back, coordinates (level 11).
  BrowserView, useBrowserView, useBrowserCoords,
  // The dashboard's project file tree, behind the app's declared tree read (level 19).
  FileTree,
  defaultMessageRenderers, mergeRenderers, resolveRenderer, ToolCallPill, GROUPED_ROLES,
  // WS event scope prediction, so a subscription that will never be delivered warns at
  // development time instead of silently receiving nothing.
  checkSubscribeAllowed,
} = m
