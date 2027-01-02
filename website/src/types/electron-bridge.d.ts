/**
 * Type contract for the dashboard bridges exposed by electron/preload.js.
 *
 * Every property is optional because the same renderer bundle also runs in a
 * browser, where no Electron preload is present.
 */

declare global {
  interface KiroCrewBridge {
    platform?: string
    isElectron?: boolean
    linuxFrameless?: boolean
    /** This shell answers frameless-Linux application-menu IPC. Optional:
     *  absent on a shell older than the feature, whose `menuItems` guard is
     *  still Windows-only and returns `[]` for a Linux window. */
    linuxAppMenu?: boolean
    getPathForFile?: (file: File) => string
    windowControl?: (action: string) => void
  }

  interface ElectronMemorySample {
    realm: string
    usedHeapKB: number | null
    limitHeapKB: number | null
    externalKB: number | null
  }

  /** What the remote Crews loaded in this window cost (`remote-crew:usage`). */
  interface RemoteCrewUsage {
    /** Remote Crews loaded now, SSH and relay. */
    panes: number
    /** Of those, panes in the main window's own process: counted, not measured. */
    sharedPanes: number
    memoryMb: number
    cpuPercent: number
  }

  interface ElectronMenuSeparator {
    type: 'separator'
    index: number
  }

  interface ElectronMenuItem {
    type: 'normal' | 'checkbox' | 'radio'
    index: number
    label: string
    accelerator: string
    enabled: boolean
    /**
     * True when THIS ROW was disabled by the app-menu:* per-action gate
     * (LOCAL_ONLY_* set membership and a remote sender). False when a row is
     * disabled for any other reason — Electron's own dispatch marks role
     * items disabled based on runtime state (an `undo` role with no history,
     * a `paste` role for a WebContents that lost text-selection focus,
     * etc.). The renderer scopes its "unavailable from this window —
     * shortcut still works here" affordance to `gated: true` rows only,
     * because that message is only accurate for gate-caused disables.
     */
    gated: boolean
    checked: boolean
  }

  type ElectronAppMenuItem = ElectronMenuSeparator | ElectronMenuItem

  interface ElectronGlobalHotkeyInfo {
    accelerator: string
    /** Optional: absent on an older shell. */
    requested?: string
    default: string
  }

  interface ElectronAPI {
    onStatus: (cb: (msg: unknown) => void) => () => void
    onBootReady: (cb: () => void) => () => void
    /** Tell the shell that the page has drawn its sessions. Optional: absent on an older shell. */
    pageDrawn?: () => void
    setThemeAccent: (hex: string) => void
    /** Hand the shell the active theme pack's boot-splash art, or null when it
     *  ships none; `fit: 'cover'` fills the window instead of the centre box.
     *  Optional: absent on a shell older than the feature. */
    setThemeSplash?: (image: { type: string; bytes: Uint8Array; fit?: 'cover' } | null) => void
    setThemeMode: (pref: string) => void
    setTitleBarOverlayTheme: (mode: string) => void
    setFocusModeChrome: (visible: boolean) => void
    /** Watch how far the cursor travels OUTSIDE this window while a focus-mode
     *  reveal is open. Fires the callback once — `true` past the dismissal
     *  distance, `false` if the cursor came back inside — and returns an
     *  unsubscribe that also disarms the main-process poll. Optional: absent in a
     *  browser and on a shell older than the feature. */
    watchCursorAway?: (cb: (away: boolean) => void) => (() => void) | undefined
    setDevMode: (enabled: boolean) => void
    getAppMenuItems: (id: string) => Promise<ElectronAppMenuItem[]>
    /**
     * Answers whether the per-action gate dispatched the click. Returns `void`
     * on a shell older than that gate, whose bridge is still a fire-and-forget
     * `send` — it has already forwarded the command and cannot answer. A
     * caller must therefore treat a non-thenable answer as dispatched and
     * require strict `true` only of one that acknowledges.
     */
    executeAppMenuItem: (id: string, index: number) => Promise<boolean> | void
    onNavigate: (cb: (path: string) => void) => () => void
    /** View > Toggle Focus Mode. Optional: absent on a shell older than the menu item. */
    onToggleFocusMode?: (cb: () => void) => () => void
    /** The OS session locked (macOS and Windows only). Optional: absent in a
     *  browser and on an older shell. */
    onSessionLocked?: (cb: () => void) => () => void
    /** The OS refused to open an http(s) link the page asked for. */
    onExternalOpenFailed?: (cb: (url: string) => void) => () => void
    /** A macOS swipe the shell relays as one route-history step (-1 Back,
     *  1 Forward). Optional: absent in a browser and on an older shell. */
    onHistoryStep?: (cb: (delta: unknown) => void) => () => void
    /** The trackpad's real finger-down (`begin`) and finger-up (`end`), from
     *  Chromium's gesture-scroll events (macOS only). Optional: absent in a
     *  browser and on an older shell. See lib/scrollTouch. */
    onScrollTouch?: (cb: (phase: unknown) => void) => () => void
    /** macOS Natural scrolling: `true` on, `false` off, `null` not known yet
     *  (macOS only). Optional: absent in a browser and on an older shell. See
     *  lib/scrollTouch `shellNaturalScrolling`. */
    getNaturalScrolling?: () => unknown
    /** `menuBarOverlap` is false when macOS placed the fullscreen window below
     *  the menu bar (a notched display), so no band needs keeping clear. */
    onFullScreenChanged: (cb: (isFullScreen: boolean, menuBarOverlap: boolean, pageRaised: boolean) => void) => () => void
    setBadgeCount: (count: number) => void
    reportMicDenied: () => void
    reportMemorySample: (sample: ElectronMemorySample) => void
    heapStatisticsKB: () => { usedHeapKB: number | null } | null
    getGlobalHotkey: () => Promise<ElectronGlobalHotkeyInfo>
    /** Store and bind a recorded summon hotkey ("" turns it off); resolves what is bound afterwards.
     *  Absent on a remote gateway window and an older shell, where the config file is the way to change it. */
    setGlobalHotkey?: (accelerator: string) => Promise<ElectronGlobalHotkeyInfo>
    /** Evict the HTTP cache of one loopback pane origin; resolves to whether a purge ran. */
    clearPaneHttpCache?: (origin: string) => Promise<boolean>
    /** A remote-crew pane failed to load a document (its URL). Absent on a remote gateway window and an older shell. */
    onPaneLoadFailed?: (cb: (url: string) => void) => () => void
    /** Memory and CPU of the remote Crews loaded in this window. Absent on a remote gateway window and an older shell. */
    remoteCrewUsage?: (origins: string[]) => Promise<RemoteCrewUsage>
    /** Copy the image drawn at a main-frame point (CSS pixels). Optional: absent on an older shell. */
    copyImageAt?: (x: number, y: number) => Promise<boolean>
  }

  interface LocalGatewayAPI {
    get: () => Promise<boolean>
    set: (enabled: boolean) => Promise<boolean>
  }

  type CloseAction = 'background' | 'quit'

  interface CloseActionAPI {
    get: () => Promise<CloseAction>
    set: (action: CloseAction) => Promise<CloseAction>
  }

  /** Whether the tray icon shows, and whether it may be hidden right now
   *  (on Windows and Linux, only while the close button quits). */
  interface TrayIconState {
    show: boolean
    canHide: boolean
  }

  interface TrayIconAPI {
    get: () => Promise<TrayIconState>
    set: (show: boolean) => Promise<TrayIconState>
  }

  /** Whether minimizing hides the window to the tray. Offered on Windows, and
   *  on Linux when the desktop has a tray; it can be turned on only while the
   *  tray icon shows. */
  interface MinimizeToTrayState {
    on: boolean
    offered: boolean
    canEnable: boolean
  }

  interface MinimizeToTrayAPI {
    get: () => Promise<MinimizeToTrayState>
    set: (on: boolean) => Promise<MinimizeToTrayState>
  }

  /** Whether the desktop pets' overlays are hidden from screen capture. On by
   *  default; the answer is the value the main process holds. */
  interface PetContentProtectionAPI {
    get: () => Promise<boolean>
    set: (on: boolean) => Promise<boolean>
  }

  /** First-run setup's "connect to a crew on another machine" exit. `start`
   *  opens the desktop app's remote-crew form; on "switching" the window is
   *  about to leave this page for the crew's dashboard. */
  interface RemoteCrewSetupAPI {
    available: () => Promise<boolean>
    start: () => Promise<'switching' | 'cancelled' | 'unavailable'>
  }

  /** Settings → About's Restart gateway for the gateway this desktop app runs.
   *  `available` is true only where `restart` can work; "restarting" means the
   *  app is replacing this page with its splash and will reconnect. Absent in
   *  plain browsers and in windows on another machine's gateway. */
  interface GatewayRestartAPI {
    available: () => Promise<boolean>
    restart: () => Promise<'restarting' | 'unavailable'>
  }

  /** Signs the page back in before the session banner shows
   *  (electron/sign-in-again.js): the app mints a token for the gateway it runs
   *  and exchanges it in this window's own session. Resolves two facts about
   *  that exchange, never the token. Absent in plain browsers and in windows on
   *  another machine's gateway. */
  interface DesktopSignInAPI {
    signInAgain: () => Promise<{ tokenAccepted: boolean; ownerOk: boolean }>
  }

  /** Has macOS ask for one of Computer Use's two grants, from a setup click,
   *  for the gateway the desktop app runs (`electron/computer-use-grant.js`),
   *  then opens the grant's pane and the permission guide. Resolves one word;
   *  see `GrantAnswer` in pages/settings/computerUseSetup.ts. macOS desktop app
   *  only. */
  interface ComputerUseGrantAPI {
    ask: (grant: 'accessibility' | 'screen_recording') => Promise<string>
    /** This app's own readings of the two grants, which never prompt
     *  (`computer-use:grant-state`): `{ accessibility, screen_recording }`, each
     *  `granted`, `missing`, `unknown`, or `restart` for Screen Recording turned
     *  on after a reading in this run said otherwise. Optional: a desktop app
     *  older than this page has only `ask`. */
    state?: () => Promise<unknown>
    /** Hears that those readings changed while a permission guide this
     *  document's Allow showed is open (`computer-use:grant-changed`), with no
     *  payload; returns its unsubscribe. Optional, as `state` is. */
    onChanged?: (cb: () => void) => () => void
  }

  /** The permission guide window's own bridge (`permission-guide:*`): the tile
   *  (this app's bundle name and Finder icon as a data URL, or null), the drag
   *  of that bundle, which main starts and names, the close button, and the
   *  hand-off of the prompts its "Ask the agent" staged, which resolves whether
   *  the main window staged them in its chat. `onHandoff` is the main window's
   *  side: it hears those prompts once the desktop app let this window take
   *  them up, with no deadline from then on, answers or resolves true once it
   *  staged them (main closes the guide only then), and returns its
   *  unsubscribe. macOS desktop app only. */
  interface PermissionGuideAPI {
    tile: () => Promise<unknown>
    drag: () => void
    close: () => void
    handoff: (prompts: string[]) => Promise<unknown>
    onHandoff: (cb: (prompts: unknown) => boolean | Promise<boolean>) => () => void
  }

  /** The desktop agent's shortcut and setup, as the app holds them
   *  (electron-store `desktopAgent.*`). `offered` is false when this app did
   *  not spawn the gateway the window loads, or its feature preview is off. */
  interface DesktopAgentConfig {
    enabled: boolean
    hotkey: string
    suggested: string
    offered: boolean
    /** This app spawned the gateway the window loads, whatever the preview says.
     *  Absent in an app that predates it, whose `offered` says just that. */
    owned?: boolean
    /** Whether this build carries the Ask app. Absent in an app that predates it. */
    askApp?: boolean
    /** The accelerator the app holds now, '' for none: `hotkey` is what is stored, which
     *  another program may hold. Absent in an app that predates it. */
    registered?: string
    /** Whether the app's menu bar icon is shown. Absent in an app that predates it. */
    menuBarIcon?: boolean
    /** The shortcut or the menu bar can stop a run while the panel is hidden, and the app brings
     *  such a panel back once neither can. Not said by an app from before that. */
    stopsOutside?: boolean
  }

  /** Why the app refused a shortcut: `reserved` when another owner holds it,
   *  `unavailable` when macOS would not register it, `invalid` when it does not
   *  parse. Empty on success. */
  type DesktopAgentConfigError = '' | 'reserved' | 'unavailable' | 'invalid'

  type DesktopAgentMicStatus = 'granted' | 'denied' | 'not-determined' | 'restricted' | 'unknown'

  /** The menu bar item's face, the app's closed list
   *  (`runtime/desktop-agent/tray-face.js`). */
  type DesktopAgentTrayFace = 'rest' | 'done' | 'notdone' | 'needs' | 'mic'

  /** The desktop agent's bridge (`electron/` desktop agent owner): its
   *  shortcut, the panel window, the microphone and the tray Stop. macOS
   *  desktop app that spawned its own gateway only; every listener returns its
   *  unsubscribe. */
  interface DesktopAgentAPI {
    getConfig: () => Promise<DesktopAgentConfig>
    setConfig: (cfg: { enabled?: boolean; hotkey?: string }) => Promise<{ ok: boolean; error: DesktopAgentConfigError }>
    /** Start the Ask app nested in this app, as a Dock click does. Resolves
     *  whether it opened. Absent in an app that predates it. */
    openAskApp?: () => Promise<boolean>
    /** The shortcut was pressed; the panel decides what it means. */
    onShortcut: (cb: () => void) => () => void
    /** The Ask app was clicked: the field takes the keys, never a listen, a send or a
     *  stop. Absent in an app that predates it. */
    onSummon?: (cb: () => void) => () => void
    /** The shortcut was pressed while the last report said `askFirst`: open the
     *  run with its field. Absent in an app that predates it. */
    onOpenField?: (cb: () => void) => () => void
    /** What the panel is doing, for the tray Stop item, the shortcut and the
     *  menu bar item's face (`tray`; without it the app shows `rest`).
     *  Resolves true once the app has applied it, false when it refused it
     *  (the panel's document went away while it waited, or the app's gate
     *  refused the sender): the panel asks for a run only after a live report
     *  the app took, so the app can stop that run if the panel goes away.
     *  `askFirst`: only sub-agents of the run work and its field is not on
     *  screen, so the shortcut opens it (`onOpenField`) and stops at the next press.
     *  An app that predates it stops at the first. */
    reportState: (state: { live: boolean; listening: boolean; tray?: DesktopAgentTrayFace; askFirst?: boolean; show?: boolean }) => Promise<boolean>
    /** *toDashboard*: the person goes on in the main window, so the app they came
     *  from is not brought forward. An app that predates it takes no notice. */
    hidePanel: (toDashboard?: boolean) => void
    /** Nothing in the panel is to be typed in: the keys go back to where the person was,
     *  and the panel stays in view. Absent in an app that predates it. */
    giveKeys?: () => void
    /** Clicks go to what lies under the panel's window (true) while the pointer is
     *  over one of its clear corners. Absent in an app that predates it. */
    passClicks?: (on: boolean) => void
    /** Never prompts. */
    getMicStatus: () => Promise<DesktopAgentMicStatus>
    /** Asks macOS for the microphone, from a setup click only. */
    askMic: () => Promise<{ granted: boolean; error: '' | 'no_recent_input' | 'unavailable' }>
    /** The shell sent a stop (the tray's Stop, the shortcut during a run):
     *  the panel ends its listening and sends and sends no stop of its own. */
    onShellStop: (cb: () => void) => () => void
    /** The panel's window hid, whatever hid it: the panel ends its listening.
     *  Absent in an app that predates it. */
    onPanelHidden?: (cb: () => void) => () => void
    /** The panel is in the person's view again: its window shows and no lock
     *  covers it. Absent in an app that predates it. */
    onPanelShown?: (cb: () => void) => () => void
    /** Whether the panel is in the person's view now: the app also loads its page hidden,
     *  before the person opens it. Absent in an app that predates it. */
    isPanelShown?: () => Promise<boolean>
    /** Where the click that activated the panel's window went down (`down`), then came
     *  up, in CSS pixels, and when (`Date.now()`): the page gets no event of the press. Absent in
     *  an app that predates it. */
    onFirstClick?: (cb: (at: { down: boolean; x: number; y: number; when: number }) => void) => () => void
    /** The click `onFirstClick` told of is to do what any click does: the page gets its
     *  press now, and its release as it comes. Resolves whether it does. Absent in an app
     *  that predates it. */
    pressAgain?: () => Promise<boolean>
    /** Where the pointer is on the screens, in CSS pixels from the page's top-left corner, or
     *  null while the panel does not show. The page hears nothing of a pointer that was there
     *  as the page came under it. Absent in an app that predates it. */
    pointerAt?: () => Promise<{ x: number; y: number } | null>
    /** The panel started listening: a dashboard window's dictation stops. */
    onStopOtherVoice: (cb: () => void) => () => void
    /** The panel takes the microphone; the app tells every other window. */
    claimMic: () => void
    /** How large the person made the panel's icon by its grip, in CSS pixels, as the app keeps
     *  it now, and the smallest, the largest and the usual size. Null where this is not the
     *  panel, absent in an app that predates it: the icon has its usual size there. */
    iconSize?: () => { size: number; least: number; most: number; usual: number } | null
    /** The person chose another size for the icon. Absent with `iconSize`. */
    keepIconSize?: (size: number) => void
    /** The size of what the panel shows, and how large it draws the icon in it (*icon*), which
     *  the app centers on the display; the app clamps it and resizes the
     *  panel window: its top-left corner fixed when `pinsPanelOrigin` while the icon keeps
     *  its size, else its top edge and center. Resolves true once the window has taken it,
     *  the room it has in CSS pixels when its display holds less, and
     *  false when it was refused. Absent in an app that predates it. */
    setPanelSize?: (size: { width: number; height: number; icon?: number }) => Promise<boolean | { width: number; height: number }>
    /** This app keeps the panel window's top-left corner on a new size, so
     *  the page pins its orb there and grows right and down. Absent in an
     *  older app, whose window keeps its top edge and center: the page there
     *  grows from the center. */
    pinsPanelOrigin?: boolean
    /** `true` where the shell shows a hidden panel with `reportState({ show: true })` and says
     *  whether it is on the screen. Absent in an older app, whose yes says nothing of that. */
    bringsUpRuns?: boolean
    /** Bring up a route of the dashboard, a session's own included, in the
     *  app's window. Resolves true
     *  once the window shows it, false at or past `expiresAt` (epoch ms) and once the
     *  gateway says that the open `id` may not show. Absent in an app that predates it. */
    openInApp?: (request: { id: string; route: string; expiresAt: number }) => Promise<boolean | null>
  }

  /** Remote Crew pane ports the desktop app's managed SSH forward carries in
   *  client-only mode. `forwardPorts` names the ports this window's panes load
   *  and resolves once each has been tried: `up` or `down` per port, or null
   *  where the app keeps no forward. See lib/paneForward.ts. */
  interface RemoteCrewPaneAPI {
    forwardPorts: (ports: number[]) => Promise<Record<string, 'up' | 'down'> | null>
  }

  /** The count of new crashes, the newest one's time and, when the file log is
   *  off, its cause code; never a path, file name, module name, exception code
   *  or logs directory. */
  interface CrashReportsSummary {
    newCount: number
    /** ISO 8601 UTC time of the newest new crash, or null when none parses.
     *  Optional: absent on an older shell. */
    lastCrashAt?: string | null
    /** Why Chromium's file log is off this launch, as a cause code; absent when it is on. */
    nativeLogOff?: 'disk_full' | 'no_access' | 'in_use' | 'unreadable' | 'other'
  }

  interface CrashReportsAPI {
    get: () => Promise<CrashReportsSummary>
    reveal: () => Promise<{ ok: boolean; error?: string }>
  }

  interface WslDistro {
    name: string
    state: 'running' | 'stopped' | 'unknown'
    stateLabel: string
    version: number
    isDefault: boolean
  }

  interface WslDetectResult {
    available: boolean
    distros: WslDistro[]
    defaultDistro: string | null
    error?: string
    reason?: string
  }

  interface WslAPI {
    detect: () => Promise<WslDetectResult>
  }

  /**
   * The OS-native folder chooser (desktop shell only). The dialog's options are
   * fixed in the main process; the page can only suggest where it starts.
   */
  interface FolderPickAPI {
    /** Whether this window's gateway runs on this machine, so a pick can work. */
    available: () => Promise<boolean>
    /**
     * The chosen absolute folder, or null when the user cancels; rejects when no dialog could be shown.
     * `startFolder` is where the dialog opens; the shell uses the home folder unless it is an existing local directory.
     */
    pick: (startFolder?: string) => Promise<string | null>
  }

  interface WakaTimeConnectAPI {
    /** Opens this dashboard's WakaTime panel in the system browser; false when the OS hand-off failed. */
    openInBrowser: () => Promise<boolean>
  }

  interface ZoomAPI {
    get: () => Promise<number>
    set: (factor: number) => Promise<number>
    step: (direction: 1 | -1) => Promise<number>
  }

  interface NativeBrowserState {
    open: boolean
    visible: boolean
    url: string
    bounds: { x: number; y: number; width: number; height: number } | null
    overlayActive?: boolean
    refused?: boolean
  }

  interface NativeBrowserEvent {
    panelId?: string
    url: string
    title: string
  }

  /** One picked element as the in-page overlay reports it. `ref` is the
   *  agent-visible element ref (the same `eN` `snapshot` mints). The NOTE is
   *  not here: it is typed and kept in the panel, never in the page realm. */
  interface BrowserAnnotationTarget {
    id: number
    /** 1-based marker number shown on the page. */
    n: number
    ref: string
    tag: string
    role: string
    name: string
    selector: string
    /** The element left the document since it was annotated (or the page it
     *  was on navigated away). */
    detached: boolean
  }

  type BrowserAnnotateFailure = { ok: false; code: string; error: string }

  interface BrowserAnnotatePoll {
    ok: true
    picking: boolean
    url: string
    title: string
    items: BrowserAnnotationTarget[]
    /** One-shot: an element was just picked -- open the note editor for it. */
    picked?: number
    /** One-shot: a marker on the page was clicked -- edit that note. */
    edit?: number
  }

  interface BrowserAnnotateCapture {
    ok: true
    /** Base64 PNG of the viewport with the numbered markers rendered in. */
    png: string
    url: string
    title: string
  }

  type BrowserAnnotateOp = 'start' | 'stop' | 'poll' | 'remove' | 'clear' | 'capture' | 'teardown'

  interface BrowserAPI {
    open: (panelId: string, url: string) => Promise<NativeBrowserState | null>
    navigate: (panelId: string, url: string) => Promise<NativeBrowserState | null>
    setBounds: (
      panelId: string,
      rect: { x: number; y: number; width: number; height: number },
      viewport: { width: number; height: number },
    ) => Promise<NativeBrowserState | null>
    setOverlayActive: (panelId: string, active: boolean) => Promise<NativeBrowserState | null>
    setInactive: (panelId: string, inactive: boolean) => Promise<NativeBrowserState | null>
    close: (panelId: string) => Promise<NativeBrowserState | null>
    getState: (panelId: string) => Promise<NativeBrowserState | null>
    /** Element annotation on the native page. Optional: absent on a desktop
     *  shell older than the feature, which is what hides the button. */
    annotate?: (
      panelId: string,
      op: BrowserAnnotateOp,
      args?: Record<string, unknown>,
    ) => Promise<
      | BrowserAnnotateFailure
      | BrowserAnnotatePoll
      | BrowserAnnotateCapture
      | { ok: true; url?: string; title?: string }
      | null
    >
    onDidNavigate: (cb: (event: NativeBrowserEvent) => void) => () => void
    onTitleUpdated: (cb: (event: NativeBrowserEvent) => void) => () => void
  }

  interface UpdateState {
    state: 'checking' | 'found' | 'available' | 'downloading' | 'downloaded' | 'installing' | 'not-available' | 'error'
    version?: string
    notes?: string
    pubDate?: string
    // On the feed lane's `found`: whether the automatic download follows, as the
    // main process decided it. Absent from an older shell and from the managed lane.
    autoDownload?: boolean
    // On `downloaded`: the user armed this update, so it installs when they quit
    // (never while the app runs). Absent from an older shell.
    armed?: boolean
    channel?: string
    message?: string
    phase?: 'check' | 'download' | 'install'
    code?: string
    httpStatus?: number
    // Set with code 'gateway-still-running': the command that stops the
    // gateway the install was refused for.
    stopCommand?: string
    percent?: number
    bytesPerSecond?: number
    installHandoff?: 'windows-installer' | 'automatic-relaunch'
    // On the feed lane's `installing`: the stage of the quit-time install, and
    // whether the app comes back by itself afterwards. Absent from an older shell.
    // On `downloading`, `preparing`: the bytes are here and are unpacked (Windows, macOS).
    stage?: 'checking' | 'stopping' | 'preparing' | 'closing'
    reopens?: boolean
    laneVersion?: string
    runningAheadOfLane?: boolean | null
    replayed?: boolean
    /** The main process's confirmed governance verdict — true only when the
     *  local bundled gateway's policy provider was accepted via the three-gate
     *  assertLocalDashboard check. False for remote (SSH-tunneled) gateways. */
    policyGoverned?: boolean
    /** `'edition'`: the install's EXTERNALLY-MANAGED marker says the edition's
     *  own update widget is the update surface, so the core opens neither its
     *  "update available" popup nor its "update ready" dialog for this lane.
     *  Absent on every other install. */
    updatePrompts?: 'edition'
  }

  interface UpdateInfo {
    version?: string
    channel?: string
    stampedChannel?: string | null
    channelSwitchable?: boolean
    // The organization's policy sets the channel (an LTS build).
    channelLockedByPolicy?: boolean
    // The channel the policy requires, "" when none.
    requiredChannel?: string
    channelPreference?: string
    autoDownload?: boolean
    platform?: string
    downloadUrl?: string | null
    packaged?: boolean
    disabled?: string
    managedBy?: string
    updateCommand?: string
    /** Same as `UpdateState.updatePrompts`. */
    updatePrompts?: 'edition'
    laneVersion?: string
    runningAheadOfLane?: boolean | null
    /** The main process's confirmed policy governance verdict — true only when
     *  the local bundled gateway's policy provider was accepted via the
     *  three-gate assertLocalDashboard check. */
    policyGoverned?: boolean
    /** The version an overnight restart did not bring in; "" when none. */
    overnightFailed?: string
    /** The version that did not install, while the app still runs the version it
     *  left: on macOS once the start-time retry gave up, on Windows at the next
     *  start. "" when none. */
    installRetryFailed?: string
  }

  interface UpdateResult {
    ok: boolean
    error?: string
    info?: UpdateInfo
  }

  interface UpdateAPI {
    onState: (cb: (state: UpdateState) => void) => () => void
    check: () => Promise<UpdateResult>
    download?: () => Promise<UpdateResult>
    /** True when `install` only arms the update. Absent on an older shell, whose
     *  `install` applies the update at once and stops the gateway. */
    armsOnQuit?: boolean
    /** Arms the update: it installs when the user quits, never while the app runs. */
    install: () => Promise<UpdateResult>
    /** A plain quit and relaunch with no update command of its own; an armed
     *  update is applied by the quit it triggers. Absent on an older shell. */
    relaunch?: () => Promise<UpdateResult>
    /** Whether `relaunch` would be accepted from this window: false where the
     *  shell's local-dashboard gate refuses it. Absent on an older shell. */
    canRelaunch?: () => Promise<boolean>
    getInfo?: () => Promise<(UpdateInfo & { lastState?: UpdateState | null }) | undefined>
    setChannel?: (channel: string) => Promise<UpdateResult>
    setAutoDownload?: (enabled: boolean) => Promise<UpdateResult>
    /** Notify the main process that a security policy provider now governs (or
     *  no longer governs) this install's updates. Fire-and-forget; no return.
     *  Absent on shells that predate the feature. */
    notifyPolicyGoverned?: (governed: boolean) => void
  }

  interface Window {
    kirocrew?: KiroCrewBridge
    electronAPI?: ElectronAPI
    localGatewayAPI?: LocalGatewayAPI
    closeActionAPI?: CloseActionAPI
    trayIconAPI?: TrayIconAPI
    minimizeToTrayAPI?: MinimizeToTrayAPI
    petContentProtectionAPI?: PetContentProtectionAPI
    remoteCrewSetupAPI?: RemoteCrewSetupAPI
    gatewayRestartAPI?: GatewayRestartAPI
    desktopSignInAPI?: DesktopSignInAPI
    computerUseGrantAPI?: ComputerUseGrantAPI
    permissionGuideAPI?: PermissionGuideAPI
    desktopAgentAPI?: DesktopAgentAPI
    remoteCrewPaneAPI?: RemoteCrewPaneAPI
    crashReportsAPI?: CrashReportsAPI
    wslAPI?: WslAPI
    folderPickAPI?: FolderPickAPI
    wakatimeConnectAPI?: WakaTimeConnectAPI
    zoomAPI?: ZoomAPI
    browserAPI?: BrowserAPI
    updateAPI?: UpdateAPI
  }
}

export {}
