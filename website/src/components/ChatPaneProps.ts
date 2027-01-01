import type { ComponentType } from 'react'
import type { ThreadHooks } from '../app-sdk/messageRenderers'
import type { ComposerBusyMode } from './ChatInput'
import type { ChatInputProps } from './chat-input/props'
import type { CrewmateIdentity } from '../pages/chat/CrewmateMessage'
import type { PaneDraftHost } from '../utils/chatPaneDrafts'
import type { CapabilityFix } from '../pages/chat/ErrorCard'

/** What the top-left split pane does about the shell's sidebar toggle — see
 *  ChatPane's `leading` prop. */
export type PaneLeading = { inset?: boolean; control?: React.ReactNode }

/** The props of `ChatPane`: one live chat session inside a host's layout (a
 *  split-view pane, a crewmate's DM thread, a page-embedded chat). */
export interface ChatPaneProps {
  slotKey: string
  focused?: boolean
  onFocus?: () => void
  onRemove?: () => void
  onSplitRight?: () => void
  onSplitDown?: () => void
  /** Hands this pane's slot to the full session, leaving split view. Without it
   *  the earlier-messages row is hidden rather than shown inert. The optional ts
   *  anchors the destination near the pane's oldest message, not the newest. */
  onOpenFull?: (slot: string, anchorTs?: string, anchorMid?: string) => void
  /** Shows another session in this pane's place (split view's own leaf). Only
   *  then does a new session offer the Memory mode chip: a memory-mode switch
   *  replaces the session, and the replacement must take the pane's place. */
  onReplaceSession?: (slot: string) => void
  /** Moves the host page's own unsent draft of a session the pane replaces to its replacement. */
  carryHostDraft?: (from: string, next: string) => void
  /** The chat page this Split View pane sits in: the pane opens with the
   *  page's unsent draft of its chat and keeps the page's saved copy current. */
  draftHost?: PaneDraftHost
  /** The host declares the slot's agent server-pinned (member DM threads):
   *  the agent picker is not offered at all, instead of offering a control
   *  whose every selection the backend 409s. */
  agentLocked?: boolean
  /** The input the pane's composer draws, fed every ChatInput prop. Absent:
   *  the ordinary ChatInput. The Crewmates page passes its own CrewComposer,
   *  which reuses ChatInput without the session toolbar line. */
  composerInput?: ComponentType<ChatInputProps>
  /** Split view: this pane owns the surface's top-left corner, where the shell
   *  keeps the sessions-sidebar toggle. `inset` reserves that toggle's column
   *  (desktop: the toggle is the shell's absolutely positioned button, and the
   *  header would otherwise run under it); `control` renders the toggle inline
   *  (mobile, where the single-chat title row that normally carries it is not
   *  rendered in split view). Undefined = the header starts at its own inset. */
  leading?: PaneLeading
  /** Embedded-in-a-page mode (member DM threads): the HOST renders the
   *  identity header, so the pane's own title bar and its card chrome
   *  (border, rounded corners) would duplicate it. Split-view panes keep
   *  the chrome — there the bar IS the pane's identity. */
  frameless?: boolean
  /** Height, in px, of a host band that floats OVER the pane's top edge (the
   *  Members DM header, #18325): the scroller pads its rows below it, so at
   *  scroll top nothing hides under the band while the conversation still
   *  scrolls under it; the pinned-prompt band hangs under it too. Measured
   *  by the host, never a constant. 0 (default): the pane's top edge is the
   *  host's own content edge, as in a split pane under its title bar. */
  topInset?: number
  /** The pane follows the user's Content width setting (transcript AND
   *  composer, both halves of CONTENT_WIDTH), resolved from the pane's own
   *  live chatConfig. Defaults to false = both variables pinned to '100%':
   *  a split-view pane is already narrow, so capping inside it wastes
   *  width. A full-width host (the Members page's DM column) sets it so
   *  long transcripts keep the same user-configured measure as the main
   *  chat. */
  followContentWidth?: boolean
  /** This pane's composer owns the document-wide "Start Dictation with a Key"
   *  binding. Defaults to false: the key listens on the whole document, so
   *  exactly one mounted composer may have it set (N armed panes would
   *  open N captures on one keystroke). The Members page's DM pane sets it;
   *  in split view the grid sets it on the focused pane only, since the
   *  single-chat composer is not mounted there. */
  pushToTalk?: boolean
  /** ⌘F / Ctrl+F opens Find in chat for this pane, the Sessions chat's find
   *  bar over this transcript. Only the one pane a page's chat key belongs to
   *  sets it (a Bot's chat on the Bots page): the key listens on the whole
   *  document, and the Sessions chat answers it itself. False closes the bar. */
  findInChat?: boolean
  /** The element the history search draws into: the host's side panel tab,
   *  so the search never covers this transcript. */
  historySearchHost?: HTMLElement | null
  /** Told when the history search opens (again on each ⌘F while open) and
   *  closes, so the host can show the tab `historySearchHost` lives in. */
  onHistorySearchOpenChange?: (open: boolean) => void
  /** Handed the pane's own opener and closer for its history search on mount,
   *  and null on unmount, so the host's Search button and side panel + menu
   *  open the same search ⌘F does, and its Search tab's close button ends it. */
  onHistorySearchOpener?: (open: (() => void) | null, close?: () => void) => void
  /** Suppress the "Session ready. Type a message to start." hint on an empty
   *  transcript. A host that is showing its own verdict about this thread
   *  above the pane (the Members page's "Couldn't reconnect" notice) sets it,
   *  so the pane does not say "go" one line under a host that says "broken". */
  hideEmptyHint?: boolean
  /** Withhold the Sign in button on a signed-out (`auth_required`) row, so it
   *  reads as text. Set where the single-chat page withholds it too (an
   *  embedded or popout chat); every other pane offers it in place. */
  noSignIn?: boolean
  /** ISO time of a fresh start on this thread. Rows written before it fold
   *  under one closed "Earlier conversation" divider the reader can open.
   *  Display only: the rows stay in the transcript. */
  foldBefore?: string
  /** Bring a Side Chat surface for this pane's slot on screen. The selection
   *  toolbar offers "Ask" only when the host provides it: the pane owns its
   *  composer (so Quote is always there) but no Side Chat of its own — the
   *  split view's lives in the chat page's activity panel, the Members page's
   *  in its detail drawer. Capability by omission, like `onOpenFull`. */
  openSideChat?: (slot: string) => boolean | void | Promise<boolean | void>
  /** A Bot's chat: open the host's Pins tab, from a pinned message's mark and
   *  on the chat's first pin. Read only with `crewmate`. Its presence also
   *  offers Pin and Mark unread on the rows, so a host passes it only while
   *  `slotKey` is the slot the gateway confirmed. */
  onShowPins?: () => void
  /** A Bot's chat: an unpin from the host's Pins tab that failed, shown with
   *  this pane's own pin notices. */
  hostPinError?: { error: 'pin' | 'pin_limit' | 'unpin' | null; onDismiss: () => void }
  /** A Bot's chat: show the Background tasks bar, whose Stop acts on `slotKey`'s
   *  jobs. A host passes `false` while the gateway has not confirmed the slot;
   *  the bar is then hidden but stays mounted.
   *  Only meaningful with `crewmate`. */
  backgroundTasks?: boolean
  /** Open a file in the host's file viewer, the way the main chat does.
   *  Without it an attachment card / @mention chip renders without an opener:
   *  the pane shows every attachment but cannot open one. Capability by
   *  omission, like `openSideChat`. */
  onFileOpen?: (path: string, opts?: { line?: number; endLine?: number }) => void
  /** Open a directory a reply names in the host's side panel. Without it a
   *  folder chip falls back to the OS file manager, which a remote or
   *  headless gateway answers by copying the path. Capability by omission,
   *  like `onFileOpen`. */
  onFolderOpen?: (path: string) => void
  /** Reveal the Crew (Workers) tab from a Crew Mode dispatch-notice row. The
   *  host's single reveal (`handleOpenCrewTab`), threaded down so a split pane
   *  uses the SAME path as the single-chat surface — it closes Find and rebinds
   *  the card's slot before opening, which a pane cannot do itself. Capability
   *  by omission, like `onFileOpen`: a pane with no host reveal leaves the
   *  notice button disabled rather than half-revealing. */
  onOpenCrewTab?: (slot: string) => void
  /** Open a bot's settings from an error card's fix (a capability refusal, a
   *  tool-limits refusal): `TranscriptRendererOptions.onOpenCapabilities`.
   *  Capability by omission, like `onFileOpen`: a host that cannot open a
   *  bot's settings leaves the card without the button. */
  onOpenCapabilities?: (member: string, fix: CapabilityFix) => void
  /** Open an artifact named in a reply (`/artifacts/<slug>` link) in the
   *  host's side panel, the way the main chat does. Without it the link is a
   *  plain `target="_blank"` anchor to the standalone artifact view -- a
   *  crewmate's reply that names the artifact it just made then opens it in
   *  another browser tab, or nowhere when the shell swallows the popup
   *  (#18320). Capability by omission, like
   *  `onFileOpen`: the Members page wires its panel's artifact opener, a
   *  split-view pane passes nothing (its dock is `activeSlot`-keyed). */
  onArtifactOpen?: (slug: string) => void
  /** What the composer's send does while the slot is busy. Defaults to
   *  `'split'` — the same Steer/Queue split button as the main chat, which
   *  split-view (⌘D) panes keep: they are the main chat's own sessions seen
   *  side by side. A host that presents a conversation with ONE named peer
   *  may pass `'steer-only'`. A `crewmate` host instead uses `'responsive'`:
   *  always ordinary Send, with priority owned by the gateway. Other panes
   *  retain the explicit busy mode the host passed. */
  busyMode?: ComposerBusyMode
  /** This pane is a CREWMATE's chat (a member-mode slot on the Members page):
   *  the transcript shows only what the crewmate says to the user — the
   *  auto-nudge turns, cron and sub-agent envelopes, tool rows and say-nothing
   *  rows stay in the slot's history for the Work log but are not drawn — and
   *  the assistant rows draw as a run of bubbles under the crewmate's avatar
   *  (components/chat/crewmateBubbles). Undefined = an ordinary transcript;
   *  decided by the host, never inferred from the slot. */
  crewmate?: CrewmateIdentity
  /** Whether a person can see this crewmate's thread right now: the window is
   *  visible AND focused and nothing covers the chat. The unread landing marks
   *  a message read only while this is true; a reply landing in a parked or
   *  covered window stays unseen, so the next visit still lands on it. Default
   *  `true`. Only meaningful with `crewmate`. */
  crewmateShown?: boolean
  /** Focus the crewmate's Work log tab (the side-panel tab that holds what
   *  the filter hid). When given, the quiet hint's "where the work went" line
   *  is a link that opens it, so the words that read as a destination are one;
   *  without it the line is plain text. Only meaningful with `crewmate`. */
  onOpenCrewWorkLog?: () => void
  /** MCP Apps open in the host's side panel (`dashboard.mcp_app_panel`): an app
   *  row draws the control that calls `onOpenApp` instead of the app, disabled
   *  while there is none (the thread is not confirmed). `'pending'`: not known
   *  yet. In both the row starts no app and keeps one it runs; `'refused'`
   *  stops that one too.
   *  Only meaningful with `crewmate`. */
  appInPanel?: boolean | 'pending' | 'refused'
  onOpenApp?: (toolCallId: string) => void
  /** The host already knows, from data it holds at this render, that the
   *  slot's transcript has messages (a roster row, a slot record). Only then
   *  does the pane draw the transcript skeleton while its first page loads.
   *  Default `false`: a chat that never talked, or one the host cannot vouch
   *  for, opens exactly as before, with no placeholder that appears and then
   *  vanishes. */
  historyKnown?: boolean
  /** Reply threads on this pane's messages. Only a host presenting a
   *  crewmate's chat (the Members page) passes it; absent, the rows draw no
   *  thread footer and no "Reply in thread" action. */
  threads?: ThreadHooks
  /** Session routing for this pane's transcript: switch to the session a
   *  `/chat?sid=…` link, a slot-key chip or a short name names, plus the roster
   *  that decides whether such a chip is offered at all and the key the reader
   *  is already in. Capability by omission, like `onFileOpen`: a host that
   *  passes none of it renders those links exactly as before, because the
   *  markdown renderer gates on (`onSessionOpen` AND `sessions`) -- so a side
   *  chat and an embedded chat are unchanged. `sessions` must be WITHHELD, not
   *  emptied, while the host does not know which sessions exist (see
   *  `markdown/contexts.ts`), and it should hold only slots the handler can
   *  actually land on (`utils/sessionRoster.sessionTitleRoster`): a chip to a
   *  destination the switch clears is worse than plain text. `onSessionOpen`
   *  alone also makes a fork's `↳ <parent>` tag open its parent. */
  onSessionOpen?: (key: string) => void
  sessions?: ReadonlyMap<string, string>
  activeSession?: string
  /** Draw app session controls (`contributes.sessionControls`) in this pane's
   *  composer, bound to this pane's own slot. The Members page's Bot thread
   *  passes it: there the pane is the only composer, so without it a control
   *  cannot be opened for a Bot at all. Split-view panes and a Bot's Sessions
   *  tab leave it off and draw no controls. */
  appSessionControls?: boolean
}
