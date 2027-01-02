import type React from 'react'
import { createContext } from 'react'
import type { GatewayPlatform } from '../../hooks/useGatewayPlatform'

/**
 * The React contexts the markdown pipeline's modules share.
 *
 * The six exported through `MarkdownRenderer.tsx` are public API: callers wrap
 * the renderer in their providers and the element overrides consume them. Each
 * is created exactly once, here, so a provider and the component reading it can
 * never hold two different objects. `ChatProjectDirCtx` is provided by the chat
 * transcript hosts, and `PeerContentCtx` by the Channels page's crew rooms
 * (`CrewRooms`), which import them from here. The other four carry the renderer root's
 * (and `MdAnchor`'s) state down to overrides that react-markdown instantiates
 * deep inside its own tree, where no prop can reach. The one context kept out of
 * this module, `MediaApprovedCtx`, is private to `remoteMedia.tsx`: its provider
 * and its only reader are both there.
 */

/** Context providing the viewed file's directory path for resolving bare relative image paths. */
export const BasePathCtx = createContext<string | null>(null)

/**
 * The project folder of the chat whose transcript is being rendered.
 *
 * A relative path the agent writes (`run/checkin.sh`) is relative to the chat's
 * own project, but the backend's `resolve=1` joins it to the gateway-wide
 * project directory, which in the desktop app is the app bundle. A chat
 * transcript provides its slot's project here, so path chips and links join
 * the relative text to it before they probe or open. `null` (the default, and
 * a chat with no project or one that runs on another machine) keeps the
 * backend's resolution.
 */
export const ChatProjectDirCtx = createContext<string | null>(null)

/** The local chat slot a transcript's file peek reads on behalf of, sent as
 *  `?slot=` so the gateway can refuse a chat that runs on a remote
 *  environment (its files are not this machine's). Read by the peek alone.
 *  Null outside a chat and for another gateway's rows (the crew window); a
 *  link under a null slot gets no peek. */
export const ChatSlotCtx = createContext<string | null>(null)

/**
 * Whether the chat a transcript belongs to is confirmed to run on this computer
 * (`useSlotRunsHere`). A path in a chat that runs in a session environment names
 * a file on that machine, so a menu row that opens the same path on this one
 * would open another copy. A transcript root provides it (`useChatRunsHere`);
 * `false` (the default) is the safe answer for a surface that has not said, so
 * such a surface offers no local editor row.
 */
export const ChatRunsHereCtx = createContext<boolean>(false)

/**
 * When true, markdown images render as small previews (a compact thumbnail the
 * user can still click to open the full-size lightbox) instead of the default
 * large inline size. User-message ("sent prompt") rendering turns this on so
 * an attached screenshot doesn't dominate the bubble, while assistant/response
 * images keep the full inline size. Default false = full size.
 */
export const CompactImagesCtx = createContext<boolean>(false)

/**
 * When true, every fenced code block in the subtree renders copy-only (the
 * plain CodeBlock), as the `readOnlyCode` prop does for one renderer. For a
 * transcript whose code is another machine's (a crew window): Run in terminal
 * would act on THIS machine. And for a user's own message
 * (`renderUserContent`): the message's own edit is Edit & resend.
 * Default false.
 */
export const ReadOnlyCodeCtx = createContext<boolean>(false)

/**
 * When true, raw HTML in the subtree's messages shows as the characters that
 * were typed (`remarkLiteralHtml`). For a user's own message
 * (`renderUserContent`), whose `softBreaks` renderers read it. Default false.
 */
export const LiteralHtmlCtx = createContext<boolean>(false)

/**
 * When true, the subtree is a copy of another row's text (the sent quote
 * card), so nothing in it may load or mount: widget blocks render nothing and
 * images render as their alt text. The original row's per-row checks
 * (`meta.link_blocks`) do not travel with the copy. The renderer's own block
 * parser still decides what a widget is, so a tag inside code stays text.
 * Default false.
 */
export const QuotedContentCtx = createContext<boolean>(false)

/**
 * When true, the subtree is another machine's text (a connected crew's room
 * message): `MarkdownRenderer` draws it through `PeerMarkdown`'s allowed list,
 * so nothing in it reads from or acts on THIS machine.
 * Default false.
 */
export const PeerContentCtx = createContext<boolean>(false)

/**
 * A per-message token appended to local image URLs.
 *
 * `/api/file-raw?path=…` addresses a file by PATH, so every impression of a file
 * an agent rewrites across turns resolves to one URL — and a browser treats one
 * URL in one document as one resource. The second `<img>` is then served from the
 * in-document memory cache with no network request at all, so the new message
 * paints the OLD bytes. Measured in Chrome: without a distinct URL the edited
 * file is never re-fetched, and no HTTP cache header changes that — `ETag`,
 * `Cache-Control: no-cache` and even `no-store` are not consulted, because the
 * request is never made.
 *
 * Making the URL per-message gives each impression its own cache entry, so a new
 * message shows the current bytes while an earlier one keeps what it fetched.
 * Stable within a message, so re-renders and streaming do not re-request.
 */
export const ImageVersionCtx = createContext<string | null>(null)

/** The exact markdown string handed to ReactMarkdown, so components can map a
 *  node's source position back to the original text. ImgWithFallback uses it
 *  to see whether an image destination was `<…>`-wrapped — micromark strips
 *  the wrap and percent-encodes BOTH forms identically, so the parsed url
 *  alone cannot distinguish producer-encoded content from a legacy raw path
 *  that happens to contain `%XX` (which must be preserved verbatim). */
export const MdSourceCtx = createContext<string | null>(null)

/** The document line the block handed to ReactMarkdown starts on. The renderer
 *  splits a document into blocks at code fences and parses each on its own, so
 *  a node's `position.start.line` counts from its block. Text comments add this
 *  offset through `data-block-start`; ImgWithFallback adds it from here, so an
 *  image below a fence gets its document line. */
export const MdBlockStartCtx = createContext(1)

/**
 * Per-consumer override for rendered markdown LINKS.
 *
 * A provider returns its own element for the hrefs it wants to own, or null to
 * fall through to the default anchor. Issue Radar uses it to render same-repo
 * issue/PR references as in-app affordances (dashed accent underline + hover
 * preview) without the renderer knowing anything about issues — and without any
 * consumer having to post-process React-owned DOM.
 *
 * Only the anchor is delegated; the surrounding markdown pipeline is untouched.
 */
export type LinkOverride = (link: { href: string; children: React.ReactNode }) => React.ReactNode | null
export const LinkOverrideCtx = createContext<LinkOverride | null>(null)

/**
 * Link-unfurl gate for the markdown subtree.
 *
 * `enabled` mirrors `cfg.dashboard.link_previews` (default OFF): the user has to
 * opt in before this machine will fetch a URL the model wrote.
 *
 * `live` means the block is STILL STREAMING. It is a hard, independent gate: a
 * URL in the streaming tail may be half-typed (`https://exa`), and resolving
 * that would send the model's in-progress text to a host nobody named. Nothing
 * is fetched while `live` is true — the chip/card simply appears once the block
 * settles.
 *
 * Both default to false, so any markdown rendered outside a provider (file
 * previews, artifact pages, app-embedded chat) keeps today's plain anchors.
 */
export interface LinkUnfurl {
  enabled: boolean
  live: boolean
}
export const LinkUnfurlCtx = createContext<LinkUnfurl>({ enabled: false, live: false })

/**
 * True for the markdown subtree rendered INSIDE an anchor's own text.
 *
 * `InlineCode` consults it so a code span used as a link label —
 * ``[`https://example.com/x`](https://example.com/x)`` — stays inert instead of
 * becoming a chip. Every chip's handler calls `preventDefault`, and that
 * cancels the anchor's default action from anywhere in propagation, so without
 * this the label copied (#5730, a regression from #4433, which gave non-path
 * spans a primary-click copy) or, on a link to a web page whose label named a
 * real local path, opened that path (#5745), and the link silently stopped
 * navigating.
 *
 * Provided only where `MdAnchor` places `children` inside an `<a>`. The Jira and
 * forge chips render a parsed label instead of `children`, and a `LinkOverride`
 * owns its element outright, so neither needs it.
 *
 * The value says where the link goes. `'external'`: its href carries a scheme
 * or is protocol-relative, so the click leaves the dashboard and the link wins
 * over every chip, a confirmed path chip included. `'local'`: a root-relative,
 * relative or fragment href. Such an href is often the very file the label
 * names (``[`README.md`](README.md)``) and the anchor cannot always open it
 * itself, so a confirmed path chip keeps the click there.
 */
export type InsideLink = false | 'external' | 'local'
export const InsideLinkCtx = createContext<InsideLink>(false)

/**
 * Whether inline-code chips and path links may issue stat probes on render.
 *
 * Set per markdown block (`MarkdownBlock`), false only for the text a
 * streaming message is still typing: its open markdown block, every paragraph
 * piece of it, while that block ends the message. There a path arrives one
 * chunk at a time, and the prefixes are themselves valid candidates (`/Users`
 * is a real directory on the way to `/Users/me/project/file.ts`), so probing
 * every chunk would burn requests and briefly render the wrong affordance
 * before settling. A block the assembler has closed (a fence or widget
 * follows it, open or not) no longer moves, so it probes while the turn still
 * runs. Where it is false, a path-shaped inline-code span is probed on demand
 * instead (`InlineCode`): when the pointer comes to it. It becomes the path
 * chip if it names a file or directory, and until then its click copies.
 */
export const PathProbeCtx = createContext<boolean>(true)

/**
 * Where a confirmed path chip sends its activation.
 *
 * A context because `MD_COMPONENTS` is module-level — the `code` renderer cannot
 * receive MarkdownRenderer's props directly. Both handlers are optional: most of
 * the ~30 MarkdownRenderer call sites pass neither, and those fall back to the
 * OS file manager.
 */
export type PathActions = { onFileOpen?: (path: string, opts?: { line?: number; endLine?: number }) => void; onFolderOpen?: (path: string) => void }
export const PathActionCtx = createContext<PathActions>({})

/**
 * Where a session chip sends its activation, plus the roster that decides whether
 * a chip is offered at all.
 *
 * `sessions` ABSENT is deliberately not the same as an empty map: a caller that
 * never wired it (most of the ~30 call sites) does not KNOW which sessions exist,
 * so no chip is offered. An empty map is the opposite claim — a caller that does
 * know, and has nothing open.
 *
 * The value is the display title, for the tooltip only. It is never substituted
 * for the chip's text, which would make the visible span disagree with what
 * Ctrl+click copies.
 */
export type SessionActions = {
  onSessionOpen?: (key: string) => void
  sessions?: ReadonlyMap<string, string>
  activeSession?: string
  /** Epoch seconds this message was written at, when the host knows it. Only the
   *  SHORT-name lookup uses it, to refuse a slot minted after the text naming it
   *  (see `sessionKeyFromShort`). Absent on surfaces that render markdown with no
   *  message identity, and there NO short name resolves — the full key still does. */
  writtenAtEpoch?: number
  /** Chat message text: offer a plain click on a chat link to a routed app page's
   *  `useClaimChatLinks` claim before the session switcher opens it. */
  claimChatLinks?: boolean
}
export const SessionActionCtx = createContext<SessionActions>({})

/**
 * How a session chip reaches a session that is NOT open: a closed conversation
 * whose transcript is still on disk.
 *
 * `lookup` asks the gateway about ONE full key (`GET /api/sessions/{key}/meta`)
 * and answers that session's transcript key and title, or null when no such
 * session exists, so a forged key still gets no chip. It is a background read
 * and raises nothing itself: a failed read keeps the chip live, and only the
 * reader's click on it shows `ClosedSessionNotice` at that spot. `open` resumes it,
 * the same way the sidebar's Older-sessions row does. Both absent (every host but
 * the chat page and a Bot's thread on the Bots page) keeps today's rule: only an
 * open session chips.
 *
 * Provided ONCE by the page, like `SidebarFolderCtx`, so every renderer under
 * it offers the same chip without each re-plumbing it. Only consulted while the
 * open roster is wired (`SessionActions.sessions`), so offline it stays off too.
 */
export type ClosedSessionActions = {
  lookup?: (key: string) => Promise<{ key: string; title: string } | null>
  /** Resumes the session after checking again that it still exists, and says
   *  so itself when it cannot. `gone` tells the chip to drop; `superseded`
   *  (a later pick owns the pane) ends the click quietly. */
  open?: (session: { key: string; title: string }) => Promise<'opened' | 'gone' | 'failed' | 'superseded'>
}
export const ClosedSessionCtx = createContext<ClosedSessionActions>({})

/**
 * Which workflow runs an inline code span that is exactly a run's id (`wf_…`)
 * can open, and how. `runs` maps each run id the host can open to the name
 * the chip shows; `onRunOpen` opens one, on its current or last step. Both
 * absent (every host but a chat transcript with Kiro Workflows on) keeps the
 * span a copy chip.
 */
export type WorkflowRunLinks = {
  runs?: ReadonlyMap<string, string>
  onRunOpen?: (workflowId: string) => void
}
export const WorkflowRunLinkCtx = createContext<WorkflowRunLinks>({})

/**
 * Where a SIDEBAR-folder chip sends its activation, plus the folder list that
 * decides whether a chip is offered at all.
 *
 * The sidebar's folder tree, not a filesystem directory: `PathActions.onFolderOpen`
 * browses a directory on disk, this reveals a row in the chat sidebar. An agent
 * that files a team into `goal/worker` names that folder in prose by its human
 * path -- the same `/`-joined spelling `chat_folder_tree` and `session_create`
 * take, or the ` › ` breadcrumb the header shows -- and the chip turns the name
 * into the click the sidebar's own rows already answer.
 *
 * Same absent-vs-empty rule as `SessionActions.sessions`: `folders` ABSENT means
 * the host does not know the tree (most MarkdownRenderer call sites), so no chip;
 * an empty list is a host that knows there are none. Provided ONCE by the page,
 * not threaded through MarkdownRenderer props: the folder tree is page state,
 * and every renderer under the chat page -- message bodies, subagent and workflow
 * cards, system notices -- should offer the same chip without each re-plumbing it.
 */
export type SidebarFolderActions = {
  /** Reveal the folder in the sidebar: expand its ancestors, scroll to it, flash it. */
  onFolderReveal?: (folderId: string) => void
  /** The sidebar's folder rows, from the shared `['chat-folders']` query. */
  folders?: readonly { id: string; name: string; parent_id?: string }[]
}
export const SidebarFolderCtx = createContext<SidebarFolderActions>({})

/**
 * Where a paragraph's closed-session notices render: a block the paragraph
 * draws right after itself, so a notice about a link or chip in mid-sentence
 * sits BELOW the paragraph instead of inside it, and the sentence reads whole.
 * `null` where no paragraph provides one (a tight list item, a heading, a
 * table cell): the notice then renders inline, after the reference's own
 * trailing punctuation. Provided by `MdParagraph` for a paragraph that holds a
 * session reference, and only then, so other paragraphs keep their exact DOM.
 */
export const ParagraphNoticeSlotCtx = createContext<HTMLElement | null>(null)

/**
 * The jump a sent message's `>` quote offers back to the reply it quotes.
 * Called with the quote's markdown source; returns the jump, or null when no
 * reply holds those words. Provided only by a sent message (`UserMessage`)
 * whose host offers the jump, so a quote everywhere else gets no jump control.
 */
export type QuoteJumpFor = (quoted: string) => (() => void) | null
export const QuoteJumpCtx = createContext<QuoteJumpFor | null>(null)

/**
 * The gateway host's platform (`useGatewayPlatform`), which words the path
 * chip's reveal hint. Read once per markdown block (`MarkdownBlock`) and handed
 * down, so a message full of code spans holds one query observer, not one per
 * span. `'other'` (the generic wording) outside a block.
 */
export const GatewayPlatformCtx = createContext<GatewayPlatform>('other')
