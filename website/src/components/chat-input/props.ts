import type { SessionRef } from '../../utils/sessionRefs'
import type { MessageQuote } from '../../chat-core/composer/messageQuote'
import type { ResizeInfo } from '../../utils/resizeImage'
import type { SendMode } from '../../pages/chat/ChatSettings'
import type { AutomationRecord } from '../../monitoring/automation'
import type { PasteBlock } from '../../utils/pasteTokens'
import type { ComposerActionItem } from '../../composerActions/composerActionRegistry'
import type { FileKind } from '../FilePickerMenu'
import type { PromptHistoryItem } from '../composerPromptHistory'
import type { ApprovalModeRemote } from '../ApprovalModePicker'
import type { MemorySource } from '../../lib/agentMemorySource'
import type { ComposerSpotDraftState } from './AppComposerSpots'

/* The composer's public prop contract. `components/ChatInput.tsx` takes it
   and re-exports `ComposerBusyMode`; the owners under this directory take the
   props they need as their own parameters, a few by indexed access
   (`ChatInputProps['onFileSelect']`). */
/** Who holds the typing lease that locks this composer (`ChatInputProps.typingLock`). */
export interface ComposerTypingLockView {
  holderName: string
  /** The holder took the lease over from this user: the banner says so. */
  tookOver?: boolean
  /** Shows Take over on the banner (Shared Crew preview only). */
  onTakeOver?: () => void
  takeOverPending?: boolean
  /** A failed takeover, shown under the banner with the agent hand-off. */
  takeOverError?: string
}

/** Busy-composer send affordance — see `ChatInputProps.busyMode`. */
export type ComposerBusyMode = 'split' | 'steer-only' | 'responsive'

/** The modifier state a Backspace/Delete keydown carries into `onMentionKey`,
 *  so the host can tell a plain or Shift-held delete (treated alike) from a
 *  word-delete chord (Ctrl/Alt), the way the paste-token atom does. */
export interface MentionKeyMods {
  meta: boolean
  ctrl: boolean
  alt: boolean
  shift: boolean
}

export interface ChatInputProps {
  /** The editor text. Omit it under a `<Composer draft>` root, which hands the
   *  text over through its store so the host does not re-render per keystroke. */
  value?: string
  onChange: (v: string) => void
  /** Send the composer. A host that can tell returns a promise of whether the
   *  server confirmed delivery: a draft restored from the prompt stash keeps
   *  its stash entry until that resolves `true`, so a host returning nothing
   *  keeps the entry (safe default). */
  onSend: () => void | Promise<boolean>
  /** Keep identified sessions pending until their local/remote metadata is available. */
  terminalCommands?: 'local' | 'remote' | 'pending'
  /** Rendered inside the composer's own width wrapper, directly above the
   * bordered input box. Children here share the EXACT box geometry of the
   * composer (same padding container, same resolved max-width), so band
   * surfaces like the feature tip can never drift out of alignment the way
   * parallel sibling containers with percentage widths do. */
  aboveComposer?: React.ReactNode
  /** When true (composer is busy — a running turn, or background sub-agents
   * still running for the slot), show the split Steer/Queue send button.
   * Steer's meaning follows the state: mid-turn it injects into the live turn;
   * with only sub-agents running it starts a turn now instead of parking the
   * message behind them. If the slot's backend is not steer-capable (e.g.
   * claude), the POST safely falls through to the queue server-side.
   * Plumbing a per-slot capability flag is a follow-up. */
  canSteer?: boolean
  /** Act on the composer NOW rather than queueing: a mid-turn steer into the
   * running turn, or a fresh turn when only sub-agents are running. Reads the
   * composer text and pending files itself (ChatPage) and clears them
   * atomically — ChatInput must NOT clear the value around this call.
   *
   * `auto` asks the GATEWAY to choose between steering and queueing for this one
   * message (`steer: "auto"`, `decisions/points/message_steer.py`). It rides this
   * callback rather than a second one because it is the same send down the same
   * route: only the flag differs, and a host that ignores the argument keeps
   * today's behaviour, which is the steer this callback has always meant.
   *
   * `text` is a follow-up chip's own text: steer exactly that, leaving the
   * composer draft and its staging untouched (the rule an option send follows).
   * A host that renders follow-up chips while busy must honour it.
   *
   * Like `onSend`, a composer steer may return a promise of confirmed delivery
   * for the prompt stash; returning nothing keeps a restored entry. */
  onSteer?: (opts?: { auto?: boolean; text?: string }) => void | Promise<boolean>
  /** Whether the host may offer `Auto (decision model)` in the split button's mode picker:
   * the gateway reports the Decisions seam as permitted by governance AND
   * consented to. Defaults to false, so a surface that never asks cannot offer a
   * mode the gateway would refuse to act on. */
  jevAutoAvailable?: boolean
  /** How the BUSY composer offers its send. `'split'` (default): the
   * Steer/Queue split button with its per-slot mode picker — the main chat
   * and split-view panes. `'steer-only'`: the surface has no queue concept —
   * while busy the plain send button stays in place and Enter/click steers
   * into the running turn (or starts one when only sub-agents run). A
   * conversation with ONE named peer (a member DM thread) uses it: talking to
   * a person has no "wait until they finish, then they'll listen" step, so
   * offering one would present a console control inside a chat. Needs
   * `canSteer` + `onSteer` exactly like the split button; without a steer
   * path the busy send still falls back to the queue button.
   * 'responsive' keeps ordinary Send at every runtime state and calls onSend;
   * the host asks the gateway to prioritize the message, never stops locally. */
  busyMode?: ComposerBusyMode
  disabled?: boolean
  /** Set while another collaborator holds the session's typing lease: the box
   *  turns read-only (the draft in it is kept, and focus with it), the button
   *  row gives way to a banner naming who is typing, and only Stop and Steer
   *  stay for a running turn. Cleared the moment the lease ends. */
  typingLock?: ComposerTypingLockView | null
  /** Who else is in this shared session, drawn at the end of the context row
   *  beside the model chip. Omitted when the session is not shared. */
  presence?: React.ReactNode
  placeholder?: string
  /** Shown instead of the default "Stopping…" while `disabled` is set, naming
   *  why the composer is locked. */
  lockedPlaceholder?: string
  prefillHint?: boolean
  onDismissHint?: () => void
  /** macOS-only screenshot */
  onScreenshot?: () => void
  /** Browser-native file upload (cross-platform) */
  onUploadFiles?: (files: File[]) => void
  /** Whether file actions are in progress */
  uploading?: boolean
  /** An attachment for THIS composer is still on its way (upload or
   *  screenshot). Holds every composer send (Send, Enter, steer, queue): a
   *  message fired now would leave without the file, which would then land in
   *  the emptied composer as a stray attachment. */
  holdSend?: boolean
  /** What `holdSend` waits for, in words, when it is not an attachment. */
  holdSendReason?: string
  /** The slot this composer's uploads run in: each one in flight shows as a
   *  chip above the composer with its own status and cancel. */
  uploadSlot?: string | null
  /** Pending file paths (images + non-images) for preview strip */
  pendingFiles?: string[]
  /** Pending folder references for the preview strip: RELATIVE paths with trailing slash, derived from `@rel/` composer tokens (a path reference handed to the agent, not an upload) */
  pendingDirs?: string[]
  /** Resize details keyed by pending-file path; renders a badge on the chip */
  resizedInfo?: Record<string, ResizeInfo>
  /** Remove a pending file by path */
  onRemoveFile?: (path: string) => void
  /** Replace the staged files with this list. The prompt stash calls it with
   *  `[]` when it clears the composer and with the files it kept when it
   *  restores a draft, so staged files travel with a stashed draft. Staged
   *  files make the stash refuse like any other attachment unless this prop
   *  is given or the composer uses its `Composer` root's file pick and remove. */
  onPendingFilesChange?: (files: string[]) => void
  /**
   * Polite screen-reader announcement for a file chip the composer's own
   * reconciliation un/restaged (a hand-edited or pasted `@mention`), which
   * moves no focus. `text` is the localized message, `nonce` advances on every
   * announcement so a repeated message still re-fires the `aria-live` region
   * (which announces only on a text change). #14597.
   */
  attachmentAnnouncement?: { text: string; nonce: number }
  /** Remove a pending folder reference by its relative path (strips its composer token) */
  onRemoveDir?: (path: string) => void
  /** Session references staged by dragging a session onto the chat pane.
   *  Rendered as chips above the textarea, the same treatment as attachments.
   *  Serialized as links (never transcripts) when the message is sent. */
  pendingSessions?: SessionRef[]
  /** Unstage a session reference by its session key */
  onRemoveSessionRef?: (key: string) => void
  /** A whole message staged as the quote of the next send (`messageQuote.ts`).
   *  Drawn INSIDE the text area, above the caret, as a card with a remove
   *  control -- part of what is being written, not a strip of chrome. The host
   *  owns the state and folds it into the send; ChatInput only shows it and
   *  hands the card's remove and jump clicks back to the host. A staged quote
   *  counts as a draft for the send button. */
  pendingQuote?: MessageQuote | null
  onRemoveQuote?: () => void
  /** Scroll the transcript to the staged quote's message, as a sent card's
   *  click does. Absent: the card is not a jump control. */
  onJumpToQuote?: (quote: MessageQuote) => void
  /** Show macOS-only buttons (screenshot) */
  isMac?: boolean
  /** Drag-and-drop handler for the entire input bar */
  onDrop?: (e: React.DragEvent) => void
  /** Drag-over event handler */
  onDragOver?: (e: React.DragEvent) => void
  /** Drag-leave event handler */
  onDragLeave?: (e: React.DragEvent) => void
  /*
   * Voice. There are no voice props any more (chat-core P3-b): dictation is the
   * Voice atom the `<Composer>` root mounts beside this input, read by
   * `components/ChatInput.tsx` through `useComposerVoiceSlice()`. A host gets a microphone by wrapping this in a
   * `<Composer>` root; a host that wants none does not mount the root.
   */
  /** Chat-level controls in input bar */
  agentName?: string
  /**
   * Display label for the agent chip when it must differ from the raw alias.
   * The chip shows this; everything else keyed on the agent (the skills query,
   * the `agent` prop, the switch title) keeps using `agentName`, the real
   * alias. It carries the inherited-default marker (`kirocrew · default`) so an
   * agent-less slot that resolves to the current default is distinguishable
   * from one explicitly pinned to that same alias (#8770). Falls back to
   * `agentName` when unset. */
  agentLabel?: string
  /**
   * True when the agent chip shows an INHERITED default (agent-less slot
   * resolving to the current default), not an explicit pin. Drives an
   * explanatory tooltip on the chip -- reachable on hover (`title`) and on
   * keyboard focus / screen readers (`aria-label`) -- because the ` . default`
   * marker alone reads as opaque (#8770 UX review). Only the inherited case
   * gets it; a pinned chip has nothing to explain. */
  agentIsInheritedDefault?: boolean
  /**
   * The memory the session's agent runs on, set only when a crewmate and a
   * custom agent share its name (`sessionMemoryTag`, #19472). The chip then
   * marks its label and spoken name with it. Null or unset: no mark. */
  agentMemory?: MemorySource | null
  agentSource?: string
  modelName?: string
  /**
   * True when `modelName` is the model an INHERITING slot actually runs on (the
   * backend's served default), not a pin. The chip then carries the same
   * ` · default` marker and explanatory tooltip the agent chip uses for its
   * inherited case, so a served model does not read as something the user
   * chose. A pinned chip has nothing to explain. Yields to
   * `modelIsJevRouted` below, which describes the same unpinned slot more
   * specifically. */
  modelIsInheritedDefault?: boolean
  /**
   * True when `modelName` was picked FOR the user -- an Auto router's choice, or
   * a withheld pin's fallback -- and is not the Settings default. The chip then
   * carries an ` · auto` marker, so it never reads as a pin or as the default.
   * Yields to `modelIsJevRouted` and `modelIsInheritedDefault`. */
  modelIsAutoChosen?: boolean
  /**
   * True when `modelName` is the model the chat's agent sets (its crew pin,
   * template setting or template file) and the chat has no model of its own.
   * The chip then carries an ` · agent` marker, so it never reads as a pick or
   * as the Default Model. Yields to `modelIsJevRouted`. */
  modelIsAgentSet?: boolean
  /**
   * True when THIS turn's model is Jev's to pick: the slot names no model
   * (`auto`, or the empty string a freshly dispatched slot carries) and the Jev
   * preview is on, so `model.route` puts the turn in a tier and runs it on that
   * tier's model.
   *
   * The chip then names the POLICY (`Auto (decision model)`) in place of `modelName`, rather
   * than an id with a marker beside it. A routed session's model changes from turn
   * to turn, so naming one makes a chip that reads like a pin and is stale by the
   * next reply; the model a given turn actually ran on is on that turn's routing
   * receipt, which is per-turn and cannot go stale. It is also the exact label the
   * picker highlights for this slot (`jevRouteShownModel`), so the chip and the
   * open menu say the same word for the same choice.
   *
   * Hosts compute it from the SAME `jevRouteOffered()` the picker's row is drawn
   * from (`lib/jevRoute.ts`) against the slot's raw `model`, which is what the
   * routing gate reads. One condition, so the chip cannot say Auto for a turn that
   * routed, nor Auto (decision model) for one that did not.
   *
   * Wins over `modelIsInheritedDefault`: both describe a slot that pinned nothing,
   * and this one names WHO picks instead, which is the more specific fact and the
   * one that costs money. */
  modelIsJevRouted?: boolean
  /**
   * The session's harness when it is not this install's own: selection-
   * capabilities' `models_backend` (config spelling, e.g. `'claude'`), which the
   * server sets only then (`own_models_backend`; Kiro CLI and KAS count as one).
   * The model chip draws that harness's mark before the model, named in its
   * tooltip (`Runs on Claude Code`). Unset: the chip is unchanged. */
  harnessBackend?: string
  /**
   * Picker openers (agent, model, project, and `onSessionControlClick` below).
   * Each hands the host the chip's click-time rect AND the chip element itself:
   * the host owns the picker's portal and must keep it glued to the chip while
   * it is open (the composer moves under an open menu when the mobile keyboard
   * closes, the composer grows, or a container scrolls), which needs a live
   * element to re-read, not a one-time snapshot (#10616). Hosts feed both into
   * `useAnchoredTriggerRect`.
   */
  onAgentClick?: (rect: DOMRect, trigger?: HTMLElement) => void
  /** A label, not a control, drawn where the agent chip starts: a Crew Mode
   *  chat's mark, alone or before a kept agent picker. */
  agentBadge?: React.ReactNode
  /** Shown where the model chip sits when the session has no model picker (a
   *  Kiro Workflows step runs on the model its run gave it): a label, not a
   *  control. Draws the context shelf on its own. */
  modelBadge?: React.ReactNode
  /** `composerHadFocus` is whether the message editor held focus when the chip
   *  was pressed, read before the press moved focus onto the chip. The picker
   *  uses it to hand focus back to the editor after a pick, and only then: a
   *  user who was not typing does not get the composer focused under them. */
  onModelClick?: (rect: DOMRect, trigger?: HTMLElement, composerHadFocus?: boolean) => void
  onProjectClick?: (rect: DOMRect, trigger?: HTMLElement) => void
  /** Session Environment chip for this slot (`SessionEnvironmentChip`). It owns
   *  its own separated shelf group and renders nothing until profiles exist. */
  environmentSlot?: string | null
  /** App-contributed composer actions (contributes.composerActions in app.json):
   *  rows in the "+" menu whose app offers text the composer inserts as visible
   *  text, refused when it holds anything the composer would resolve. */
  composerActions?: readonly ComposerActionItem[]
  /** The region startup apps draw in beside send (`useComposerSpots`), drawn at the
   *  end of the right-hand cluster with the draft and send-slot state it reports.
   *  Only the main chat page's dock passes one. */
  appSpots?: (state: ComposerSpotDraftState) => React.ReactNode
  /** App-contributed session controls (contributes.sessionControls in app.json). */
  sessionControls?: {
    key: string
    label: string
    icon?: string
    /** True while this control's popover is open. */
    active?: boolean
    /**
     * App-reported per-session state. `ok` tints the chip with --ok so a
     * configured control is visible without opening it; `warn` uses --warn.
     * Absent for apps that declare no status route — the original appearance.
     */
    state?: 'ok' | 'warn' | 'none'
    /** Replaces the tooltip when the app explains its state. */
    statusTooltip?: string
    /**
     * App-reported per-session name, shown after `label` on the chip. `label`
     * stays the manifest label, so a detail cannot relabel the control.
     */
    detail?: string
  }[]
  onSessionControlClick?: (key: string, rect: DOMRect, trigger?: HTMLElement) => void
  contextPct?: number
  /** The slot has no context reading yet: the meter says so instead of 0%. */
  contextUnknown?: boolean
  contextUsedTokens?: number
  contextWindowTokens?: number
  derivePctFromUsed?: boolean
  showContextPct?: boolean
  /** Show used/window token counts in the inline context readout. */
  showContextTokens?: boolean
  isRunning?: boolean
  /** Names the chat's current turn (`stagedProjectTurnKey`), so a queued turn
   *  that starts without the composer going idle re-takes the start project
   *  the staged-pick badge compares against (#20350). */
  projectTurnKey?: string
  /** Lock the project chip: the composer is busy only because sub-agents are
   *  attached. A pick there cannot land at the next turn, because the deferred
   *  session reset stays armed while children share the runtime. */
  projectLocked?: boolean
  /** A project pick is still waiting on its route (it holds the turn-
   *  preparation lock): the chip shows a spinner and announces it (#20351). */
  projectSwitching?: boolean
  onStop?: () => void
  /** This box answers the user's stop-reply chord (`stop-turn` in Settings →
   *  Shortcuts) and names it in the Stop tooltip. Only the main chat sets it. */
  stopShortcut?: boolean
  /**
   * True when an EMPTY composer can hand the thread back to the agent, so the
   * dead send button becomes a Continue control instead. Offered on any idle
   * slot with a conversation — a force-quit leaves no trace of the turn it
   * killed, so restricting this to visibly-broken transcripts would miss exactly
   * the case that needs it most.
   */
  continuable?: boolean
  /**
   * True when the transcript SHOWS the last turn ending badly (unanswered user
   * row, or a trailing error). Picks between "the last turn was interrupted" and
   * the neutral "keep going" wording, so the button never asserts a breakage it
   * cannot see. NOT copy-only any more: `ChatPage` composes this into the
   * `continuable` it passes, so on the dashboard it also decides whether the
   * control appears at all. A caller may still pass `continuable` alone — the
   * component keeps working, it just gets the neutral wording.
   */
  continueIsRecovery?: boolean
  /** The newest error row is a sign-in error: Resume stays (it works once the
   *  sign-in lands), and its placeholder names the sign-in first. */
  resumeAfterSignIn?: boolean
  /** Queue cards restored from before a gateway restart. Resume runs only the
   *  interrupted turn and leaves them for the user to send, so while Resume is
   *  offered the placeholder says how many wait. */
  restoredQueueCount?: number
  onContinue?: () => void
  /** True while a continue request is in flight. */
  continuing?: boolean
  isQueued?: boolean
  stopState?: 'idle' | 'soft_pending' | 'killing'
  /** An automatic context compaction is running on this session. With no turn
   *  running and nothing typed, the send slot shows a non-destructive
   *  "compacting" state instead of Send: a Stop here would cancel the
   *  compaction, not a turn, and the backend declines it. */
  compacting?: boolean
  /** Sends this chat's own `/compact` for the context popover's Compact control,
   *  leaving the draft, the staged files and the quote in the composer. Without
   *  it the popover offers no manual compaction. */
  onCompact?: () => void
  /** A cooperative Stop was declined moments ago because the session was
   *  compacting; the next press is the force stop and the armed Stop says so. */
  stopDeclined?: boolean
  approvalMode?: string
  /** The approval-mode picker drives another machine's session (crew window). */
  approvalModeRemote?: ApprovalModeRemote
  /** The KAS session's approve-for-me read-back; `undefined` while it offers none,
   *  which keeps the choice out of the approval-mode picker. */
  approveForMe?: boolean
  /** Drawn directly right of the approval-mode picker (the mid-chat conductor mode chip). */
  afterApprovalMode?: React.ReactNode
  /** Rows a host adds to the ⋯ menu, after the app rows; given, the menu
   *  mounts. A row that opens a dialog reads `useComposerMoreMenuLayer`. */
  moreMenuRows?: React.ReactNode
  reasoningEffort?: string
  /** True when `reasoningEffort` is the configured default rather than a
   *  per-slot pick. Only the chip's hover / accessible name says so: outside
   *  the picker the two states otherwise read identically. */
  effortIsDefault?: boolean
  /** The slot's level when the serving model does not offer it: `reasoningEffort`
   *  is then the level that runs instead, and the chip's hover / accessible name
   *  says this one is not offered. */
  effortNotOffered?: string
  /** True when the session's model takes a reasoning-effort level. The chip
   *  then names the level in force beside the model; the slider that CHANGES
   *  it lives inside the model picker the chip opens -- model + effort are one
   *  control, never a second composer button (docs/decisions/2026-06-14). */
  hasEffort?: boolean
  providerId?: string
  /** Invoked when an @-mention picks a file or directory. `kind` defaults to
   *  'file'. `token` is the exact composer text the pick inserted (e.g.
   *  "@src/pages/"), computed against the picker's search root — the staging
   *  side records it so a later chip-remove can strip precisely this token. */
  onFileSelect?: (path: string, kind?: FileKind, token?: string) => void
  /** A Files-panel tree row dropped on the composer: the host's "Add to
   *  chat" handler (absolute path, entry kind), which inserts and stages the
   *  same mention the row's context menu does. `at` is the text offset under
   *  the drop point, or null to use the caret. Absent: tree rows are not
   *  accepted. */
  onTreeEntryDrop?: (absPath: string, kind: FileKind, at?: number | null) => void
  /** The host's clamp for a drop offset (out of mentions and pasted chips),
   *  so the drop caret previews where `onTreeEntryDrop` will insert. */
  clampDropOffset?: (text: string, at: number) => number
  /** Backspace/Delete on or next to a STAGED file mention: the host returns
   *  the atomic-delete result (new text + caret) that removes the whole
   *  `@mention` as one unit, or null to let the key do its default edit.
   *  Keeps an edited mention from leaving a half-reference whose chip then
   *  silently unstages (#14675). Covers a collapsed Backspace/Delete, a
   *  Shift-held one, a word-delete chord (Ctrl/Alt, including across the
   *  whitespace next to the mention), and a selection that overlaps a mention.
   *  Absent: mentions delete one character at a time, as before.
   *  KEYBOARD BACKSPACE/DELETE ONLY: it runs on the keydown, so a mention
   *  erased through the value-change seam — cut, typing over a selection, or
   *  pasting over one — is NOT caught here (handled by `mentionEditRange`).
   *  TEXTAREA ONLY: the plain-textarea composer passes the key here; the
   *  Lexical composer (`inlineMarkdown` on) edits a node model and does not
   *  call this (tracked in #18186). */
  onMentionKey?: (text: string, selStart: number, selEnd: number, key: string, mods: MentionKeyMods) => { value: string; caret: number } | null
  /** The host's file-mention guard for "Optimize prompt", taken with the
   *  draft when the optimize starts. The check it returns says whether a
   *  rewrite leaves the draft's file attachments unchanged; a rewrite it
   *  refuses is discarded like one the optimizer did not change. Absent: no
   *  file mention is protected. Folder mentions need no host guard: their
   *  chips derive from the text, so the optimizer checks them itself. */
  optimizerMentionGuard?: (draft: string) => (rewrite: string) => boolean
  /** The value-change companion to `onMentionKey` (#18263), structural. A cut,
   *  type-over, paste-over or drop erases part of a staged `@mention` through
   *  the textarea's value-change seam, not a keydown. Given the pre-edit text
   *  and the selection [s, e) the browser is about to replace, this returns
   *  that range EXPANDED to cover the whole of every staged mention it cuts
   *  into, or null when it touches none. The composer then replaces the
   *  expanded range with the edit's own inserted data via the controlled value,
   *  so a half-reference is never produced and no after-the-fact text diff is
   *  needed. Read at two seams: the native `beforeinput` listener (for the
   *  browser's own edits), and the JS clipboard interceptors (`usePasteTokens`),
   *  whose paste collapse/trailing-blank branches and the `handleCut` branch
   *  `preventDefault` and splice the value themselves so no `insertFromPaste` /
   *  `deleteByCut` `beforeinput` fires. The
   *  `beforeinput` seam also owns SELECTION-deletes (and the keydown-miss
   *  collapsed delete the gated `onMentionKey` path lets through), so a delete
   *  that reaches it still removes the whole mention rather than a fragment.
   *  TEXTAREA ONLY, like `onMentionKey`; the Lexical composer is tracked in
   *  #18186. */
  mentionEditRange?: (text: string, selStart: number, selEnd: number) => { start: number; end: number } | null
  onFileOpen?: (path: string) => void
  project?: string
  /** The session runs on another machine (the crew window). `project` is
   *  then that machine's folder: drawn as a plain label, never a picker, and
   *  nothing on this machine is rooted at it (no `./path` completion, no file
   *  drop, no `!` shell). The context popover shows the reading only, without
   *  this machine's auto-compact slider. */
  sessionOnPeer?: boolean
  /** The running reply's own project as the server reports it (the slot's
   *  `turn_project`). Preferred over the composer's start-of-response
   *  snapshot, which a reload would take from a mid-reply pick. */
  turnProject?: string | null
  /** True when `turnProject` is a fallback from a hidden scratch folder the chat
   *  still stores, not a pick waiting to take effect (the slot's
   *  `turn_project_fallback`). */
  turnProjectFallback?: boolean
  /** Checked-out branch of the active project (or short SHA when detached). */
  projectBranch?: string
  /** True when the project's HEAD is detached, so the label is a commit. */
  projectDetached?: boolean
  memoryMode?: string
  /** User-sent messages for ↑/↓ history navigation (oldest → newest). */
  sentMessages?: PromptHistoryItem[]
  /** ⌘↑ (macOS) / Ctrl+↑ elsewhere — edit the last user message.
   *  Claimed by the composer, not the global shortcut handler; fires only from
   *  an EMPTY composer so it never shadows multi-line caret movement or the
   *  ↑/↓ history recall. */
  onEditLastRequest?: () => void
  /** Authoritative automation record for this slot (if any). */
  onAutomationClick?: (open: boolean) => void
  automation?: AutomationRecord | null
  automationOpen?: boolean
  onAutomationChange?: (automation: AutomationRecord | null) => void
  automationCreationReady?: boolean
  automationSnapshotFailed?: boolean
  /** No loop is known and the per-slot read has not proven there is none. */
  automationAbsenceUnproven?: boolean
  /** Session routing mode; crew/member cannot host direct monitor turns. */
  sessionMode?: string
  /** Send-key mode. Omitted means the user's stored Settings -> Chat ->
   *  Composer preference; pass it only to override that (e.g. mobile). */
  sendOnEnter?: SendMode
  /** Follow-up options from assistant message */
  followUpOptions?: readonly string[]
  /** Options the user has picked (visual highlight in FollowUpBar) */
  followUpPicked?: Set<string>
  /** Select a follow-up option — handler toggles text in input (see ChatPage wiring).
   *  Third arg is `followUpSourceKey` as it was when the chip was CLICKED (the
   *  chip debounces, and the row can advance inside that window); `undefined`
   *  when no `followUpSourceKey` is supplied. Fourth arg sends an option the way
   *  `onFollowUpSend` does after the composer's busy decision (steer or queue,
   *  per the slot's busy-send mode): the host's quick-send uses it. */
  onFollowUpSelect?: (option: string, event: React.MouseEvent, sourceKeyAtClick: string | null | undefined, sendNow: (text: string) => void) => void
  /** A chip's immediate send (double-click / Send-now / quick send) when the
   *  composer's busy decision does not steer it; a steered chip goes to
   *  `onSteer` with its text. Second arg is the click-time row identity
   *  FollowUpBar already snapshots for onSelect. */
  onFollowUpSend?: (text?: string, sourceKeyAtClick?: string | null) => void
  /** Quick Send enabled — clicking sends immediately */
  quickSend?: boolean
  /** Layout mode for the follow-up bar: 'multiline' (default) or 'scroll' (original single-line). */
  followUpLayout?: 'multiline' | 'scroll'
  /** Identity of the transcript row the follow-up options were derived from.
   *  Forwarded to FollowUpBar so a chip click carries the row it acted on. */
  followUpSourceKey?: string | null
  /** `false` for a single-select `[OPTION:]` row (a pick replaces the previous
   *  one). Forwarded to FollowUpBar for the chip tooltip. Defaults to `true`. */
  followUpMulti?: boolean
  /** Labels whose follow-up dispatch is outstanding. Only a host that actually
   *  dispatches a chip passes this. */
  followUpPendingOptions?: ReadonlySet<string> | null
  /** Labels whose click the dispatch would refuse; this is what dims. */
  followUpRefusedOptions?: ReadonlySet<string> | null
  /** Detail of the last failed chip dispatch, or null when none failed. */
  followUpError?: string | null
  /** The labels the newest reply's `<!-- option-action:note=… -->` tags offer. */
  followUpNotes?: readonly string[]
  /** Writes a note chip's label into the session as the person's note. Without it no note
   *  chip renders. */
  onFollowUpNote?: (label: string) => Promise<unknown>
  /** Collapsed paste blocks backing `⌜🗒 Pasted …⌟` tokens in `value`. */
  pasteBlocks?: PasteBlock[]
  /** Replace the current list of paste blocks (add/remove). */
  onPasteBlocksChange?: (next: PasteBlock[]) => void
  /** Leave a long paste as full editable text instead of collapsing it into a
   *  `[ Paste #N · M lines ]` chip. Defaults false — the chip is the established
   *  behaviour, and it is what keeps a very large paste off the main thread.
   *  Cmd/Ctrl+Shift+V still forces one raw paste when this is off. */
  showFullPastes?: boolean
  /** Opt into the first Lexical composer migration slice. Defaults off so the
   *  established textarea path remains the production fallback until parity is complete.
   *  The Style Markdown While Typing setting also turns it on for that user. */
  lexicalComposer?: boolean
  /** Optional knowledge chip rendered above the input */
  knowledgeChip?: React.ReactNode
  /** When this key changes, focus the textarea (e.g. on chat session switch). */
  /** Focus-on-switch key. Any new consumer of this prop must honor the
   *  composerFocus one-shot (consumeComposerRelease) or macOS keyboard
   *  switches will autofocus through the release — see composerFocus.ts. */
  autoFocusKey?: string | null
  /**
   * Accessible name for the textarea. Defaults to the main chat's "Message
   * input". A host mounting a SECOND composer on the same screen (the side
   * panel) must pass a distinct name, or a screen-reader user tabbing between
   * the two hears the same announcement for both.
   */
  inputAriaLabel?: string
  /**
   * The typed '/' command and '$' skill triggers, their pickers, and their
   * rows in the plus menu. Defaults on. A host whose sends bypass command
   * handling (the side panel's isolated Q&A turns treat text literally)
   * turns this off so the menus cannot offer commands that would be sent as
   * plain text. The plus menu's Use workflows row goes with them: it sets how
   * the chat's own model starts workflows, which no such turn reads.
   */
  typedCommandMenus?: boolean
  /** Slash commands this host refuses, left out of the '/' menu so it never
   *  offers one a send would turn down (a pane has no knowledge picker). */
  hiddenCommands?: readonly string[]
  /**
   * The slot's approval chrome (tool-approval bar, spawn-approval banner).
   * Defaults on. These are store-driven for the composer's slot, so a second
   * composer on the SAME slot (the side panel) must opt out or the main
   * turn's approvals render twice on one screen.
   */
  slotApprovalChrome?: boolean
  /**
   * The prompt-optimizer button. Defaults on. Its slot-mismatch completion
   * path routes a late result through `onOptimizeResult`; a host whose
   * displayed slot can change mid-optimize and that supplies no such route
   * (the side panel) must opt out, or an optimize finished after a session
   * switch silently discards the draft it produced.
   */
  promptOptimizer?: boolean
  /**
   * Closes the chat side panel. Passed by the main chat only while the panel
   * is open: a bare Escape no other owner takes then closes it
   * (optimizeEscape.ts).
   */
  onCloseSidePanel?: () => void
  /**
   * One row while the draft fits on one line. The attach button, the text and
   * the mic / send cluster share a single line until the text wraps (or holds
   * a newline), or a file, quote or session ref is staged; then the toolbar
   * moves under the text (the ordinary two-row shape) so the draft gets the
   * full width, and comes back up when the draft fits the single line again.
   * The box's height animates between the shapes. Defaults OFF: the ordinary
   * composer draws session chrome (automation, approval mode) in that toolbar
   * and keeps its two rows. The Crewmates DM, which strips that chrome, is the
   * caller.
   *
   * Stands down for a pinned manual height (the user asked for a tall box),
   * the terminal line, hold-to-talk and dictation, each of which owns the
   * composer's shape itself.
   */
  inlineToolbarWhileFits?: boolean
  /**
   * This chat's transcript draws the row that says why Kiro's safety check left a
   * call to the person, so while that row is loaded the approval card says only that
   * the check flagged it. Only the main chat draws it: in any other the card says why.
   */
  safetyReasonAbove?: boolean
  /**
   * Persisted prompt stash. Defaults on for ordinary on-record composers.
   * Off-record composers whose drafts intentionally live only in memory must
   * opt out so their text cannot cross that persistence boundary.
   */
  promptStash?: boolean
  /**
   * The user-driven collapse: the "put the message box away while I read" entry
   * point, the bar that replaces it, and the persisted preference.
   *
   * Defaults OFF, which is the opposite of its siblings above, and the default
   * is the feature's central invariant rather than caution. The preference is
   * one `localStorage` key and the expand request is one window-level event, so
   * both address "the composer" in the singular -- correct only while exactly
   * one composer can be collapsed. `composerFocus.ts`'s own header records that
   * the split view breaks the one-composer assumption (each `ChatPane` mounts
   * its own), so a default-on flag would mean: collapse the main composer, and
   * every pane and side-chat composer mounted afterwards reads the same key and
   * comes up collapsed; then one typing intent anywhere broadcasts the expand
   * and every listener answers it, silently undoing a preference the user set
   * per pane. Review found that chain. Opting IN keeps the singular true by
   * construction -- ChatPage's single main composer is the only caller -- so the
   * shared key and the broadcast are correct rather than lucky.
   *
   * Making the split view collapsible therefore is NOT a matter of passing this
   * flag: it needs the key scoped per surface and the event targeted at the
   * pane the intent resolved to. Left as a follow-up, deliberately.
   */
  collapsible?: boolean
  /** Gateway WebSocket connection state. When false, send is blocked and a
   *  warning banner appears above the input. Defaults to true so callers that
   *  don't track connectivity (e.g. tests, embedded previews) keep working. */
  connected?: boolean
  /** Deliver an optimize result to the session that initiated it when that
   *  session is no longer the one displayed in this ChatInput (the user
   *  navigated away mid-optimize). The parent routes `optimized` into
   *  `slotId`'s draft so the result is never written to the wrong session and
   *  never silently lost. When the originating session is still on screen,
   *  ChatInput writes the result itself (undoable) and does NOT call this. */
  onOptimizeResult?: (slotId: string | null, optimized: string) => void
  /** Told whether an optimize started on the session shown here is still in
   *  flight. The host uses it to hold back a memory-mode switch, which would
   *  otherwise carry the pre-optimize text and send the rewrite to the
   *  session it then deletes. */
  onOptimizingChange?: (optimizing: boolean) => void
}
