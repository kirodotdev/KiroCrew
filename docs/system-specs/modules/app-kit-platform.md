# App Kit platform contracts (agents, MCP scoping, window entries)

Everything here is **generic App Kit surface**, not one app's arrangement: each
item is what the FIRST app to need it exposed, and every later app builds on the
same contract. The manifest field reference lives in
[../../app-kit/manifest-reference.md](../../app-kit/manifest-reference.md), and
the publish-facing policy in
[../../app-kit/publishing-guide.md](../../app-kit/publishing-guide.md); this
document is the behaviour and the one-way doors.

## Embedded chat title

A framed `ChatEmbed` with no title displays a localized label, never its
internal slot key as visible text. Until the slot's first page arrives the label
reads "Loading session…" (muted, `aria-busy`), so a titled conversation is never
called new while it loads, and the transcript's "Session ready" line waits for
that page too. A loaded page with no history reads "New session". A page with
history (rows on the page or older rows beyond it), or a failed first read,
reads the age-neutral "Untitled session", so a session that gets its first
message before its title reads "Untitled session" until the title arrives.
A settled title poll replaces any of these labels on the same mounted header,
and a slot change shows the loading label until the new slot's first read.
The slot key remains the header's hover title for debugging; `frameless` embeds
have no title strip. `ChatEmbed.title.test.tsx` covers the delayed first read,
fresh and resumed untitled pages, later title arrival and a slot change.

An installed app may declare top-level `config.json` object ownership with
`config_keys`. Config validation unions those declarations with the core
compatibility fallback before warning. A manifest on disk without
`installed.json` owns nothing, so stale or merely downloaded apps cannot silence
unknown-key warnings. Install, update and uninstall republish the declarations as
they finish, and so do both callers of `register_external_app` (the
`POST /api/apps/register` route and the registry pipeline's self-managed
install), off the event loop, so a running gateway sees a newly declared key
without a restart. Non-gateway CLI commands,
slim MCP startup and the MCP gateway helper (`mcp_gateway.gatewayd`) prime
installed app and admissible companion declarations before their first config
load and before an event loop starts. This priming reads the admission policy
without side effects: it seeds no policy file and writes no SEL record.

Gateway startup keeps registry scans off its socket-readiness path. Dashboard
startup runs `register_builtin_apps` in an executor to publish app declarations,
and companion admission publishes plugin declarations. A config load that runs
before that executor refresh can still log one unrecognized-key warning for an
installed app's key. Loads after the refresh do not warn.

Successful install, update, uninstall, and migrated-builtin cleanup operations
atomically refresh the published in-memory registry. A self-managed registry
install pre-registers the app without a registry scan; its declarations take
effect at the next startup prime or lifecycle refresh. Config validation only
reads this registry. It performs no app-directory, manifest, or
distribution-metadata I/O, including after config cache invalidation. Discovery
or registry failures degrade to the core fallback and never make validation
raise.

## Embedded chat `hide`

`ChatEmbed`'s `hide` prop takes `ChatEmbedHideKey` values (`header`, `attach`,
`stop`, `queue`, `toolDetails`, `followUps`), a closed union exported from the
SDK, so an unknown key is a type error. Each key gates the one place its part
mounts in `ChatEmbed.tsx`, and a hidden part is not mounted. Hiding only
removes:

- `attach` passes through `useEmbedAttachments` as an ungranted host, so a
  paste or drop is refused with the existing notice and never uploads, and the
  upload grant check still decides the visible case.
- `stop` removes Stop and its press hints; Send keeps its place and its
  disabled-when-empty and queue-while-running rules.
- `toolDetails` reaches `ChatMessageList`'s `toolDetails` prop and the render
  context, so built-in tool rows draw `ToolCallPill` with `expandable={false}`:
  no toggle, and an open panel closes and stays closed when the key is removed.
  A host `renderTool` row is its own.
- `header`, `queue` and `followUps` gate their strips; the sent message, the
  queue and the options themselves are unchanged. The sub-agent delivery
  progress line renders inside the queue strip, so `queue` hides it too.

No key grants a capability, and voice stays off. `ChatEmbed.hide.test.tsx`
checks each key both ways and compiles the union against an unknown key.

## Embedded chat `renderers`

`ChatEmbed`'s `renderers` prop (`readonly MessageRenderer[]`) is handed
unchanged to its `ChatMessageList`, which merges it over the built-in registry
with `mergeRenderers`, memoized on the array's identity: kind-matched
built-ins, then host entries, then role-keyed built-ins. Reusing a built-in id
drops that entry with every role it drew (the built-in `assistant` entry also
draws the `streaming` tail), and a role claim without `match` outranks the
role-keyed refinements (the compaction and session-reload notice on
`assistant`). The documented restyling pattern therefore claims exactly what
`resolveRenderer(m, defaultMessageRenderers)` gives the built-in `assistant`
entry and wraps that entry's render. Renderers draw rows only: the composer,
Stop, queue, approvals and follow-ups are mounted as before, and removing a
part stays `hide`'s job. `ChatEmbed.renderers.test.tsx` checks that pattern
draws the settled and the streaming reply while the user row and the
compaction notice keep their built-in rows.

## Scoped frontend HTTP transport

`useAppApi()` exposes `raw(path, RequestInit)`, `request(path, RequestInit)` and
JSON verb helpers through one API-path check. The check normalizes the request
before matching declared patterns using the backend's semantics: a bare prefix
matches itself and children at a slash boundary, trailing `/*` matches the base
and its children, and trailing `*` matches a string prefix. An entry that starts
with `=` (`EXACT_API_ENTRY_MARK` on both sides) matches the rest of it exactly, with
no wildcard read inside it, and the mark alone matches nothing. It is seam level 7:
a host below it reads the entry as a literal no path equals, so it fails closed
there. Outside an `=` entry, a `*` part before the entry's last part stands for
exactly one non-empty segment of the path at that place, and the rest of the
entry keeps its own rule: `/api/crons/*/enable` admits `/api/crons/<id>/enable`
and refuses `/api/crons/<id>`, `/api/crons/<id>/run` and `/api/crons/<id>/x/enable`,
so an app can hold one route of each of its own jobs (the cron handlers already
refuse another app's job). It is seam level 23: below it the entry matches only a
segment that is literally `*`, which no job id is, so the call is refused there.
The trust prompt's host-path box and the app page's box of held-back paths add one
sentence saying what such a `*` stands for (`hasOneSegmentWildcard`), and
`scripts/adoption_pin.py` records such an entry at level 23. Blank declarations
match nothing; declaration whitespace is stripped. No implicit feature grants are
added. A trailing slash without `*` follows the backend's literal rule.
`test_token_auth_credential_scope.py` and
`appSdkScopedApi.test.tsx` pin the exact entry and the one-segment `*` on each side,
and `TrustAppModalHostApi.test.tsx` and `AppDetailPageCoverage.test.tsx` the sentence.

Dev Fleet's wheel copy is the first to need it (owner ruling of 2026-11-13 on
#26967, comment 6841699202: an app gets what its built-in already uses, declared in
the wheel copy first so adoption is no widening). Its page POSTs four routes the
gateway serves in the app's namespace (`make-live`, `restart-gateway`, `pod-token`,
`create-release-worktree` under `/api/apps/dev-fleet/`), declared as bare entries
since none has a child, and its backend-down banner reads the app list, declared as
`=/api/apps`: a bare `/api/apps` would also cover install, uninstall, enable and
every other app's routes. Each of the four refuses an app token
(`_require_owner_human`), and its backend's own calls (`live-target`, its removal
lease) stay in the namespace the gateway admits without a declaration, so the one
reach the backend token gains is the read of the list. The app repository declares
the same list. Pinned by `test/test_builtin_permission_parity.py`, which
registers the real wheel copy and asks `permission_refusal` of that list (None), and
`test/test_dev_fleet_permission_parity.py`, which asks it of the list with a bare
`/api/apps` (`permission_widening`).

`raw` returns a successful `Response` without reading it, preserving binary
bytes, headers and streams. The caller owns consumption and cancellation;
streaming callers supply an abort signal and cancel on unmount. `request` and
JSON helpers retain JSON parsing and empty-response behavior. The generic method
forwards raw bodies; JSON verb helpers serialize their body argument and keep
their method authoritative.
Request options never add a permission. HTTP failures preserve the existing error
message and expose status plus unparsed response body through the type-only
`AppApiError` contract; network and parsing failures remain distinct. Both raw
and JSON transports signal an explicit `403` with `X-Auth-Required: true` to the
dashboard's installed recovery handler without consuming the response body.
The handler owns existing single-flight refresh, embedded handoff and banner
behavior. A document without that handler still throws the original HTTP error;
there is no SDK-owned credential refresh or automatic request replay.

`apiPathAllowed(declared, path)` answers the same check without throwing, so a
component can hide a control whose request the client would refuse. It shares
the client's matcher and its absolute-URL refusal; it grants nothing the check
would not.

`ChatEmbed` and `ChatInput` mount the store-free `chat-core/composer/Attach.tsx`
picker atom. Each host supplies its existing staging writer and keeps its own
trigger, file-type hint and focus-return behavior. File selection is reset in
one place so choosing the same file after removal still works. Only the picker
is shared: the embed's staging, paste/drop, upload holds, cancellation and
failed-send recovery stay in the SDK's `useEmbedAttachments`, beside its
explicit upload grant and scoped transport. Sharing that lifecycle with the
main chat is still open under #19994.
`ComposerSend` receives the embed's actual staged-file and upload state, so a
file-only turn remains sendable and an in-flight upload still holds Send.
The main chat's slot persistence, file mentions, upload cancellation and send
recovery keep their existing writers rather than a second private staging list.

`ChatEmbed`'s composer attachments use it for `/api/upload/file`. The upload
writes to the gateway's disk, so it is an explicit host grant and is never
implied by `/api/chat`: the attach control renders only when the host's
declared paths cover the upload path, and the permissions are read off the SDK
context so a surface with no provider fails closed. Uploads go through the
scoped `raw` transport with the multipart body untouched, so the token's own
manifest check still applies server-side. The upload body itself (image
downscaling, multipart parts, the `paths` contract) is the one
`utils/composerUpload.ts` the dashboard client also uses; only the transport
differs. Upload, staging and the send-recovery primitives (`clear`, `restore`,
`removeFile`) live in chat-core's store-free
`chat-core/composer/useComposerAttachments.ts`, which takes the grant, the
POST and the refusal text from its host; `app-sdk/useEmbedAttachments.ts` is
only the app adapter that supplies the declared-path grant and the scoped
`raw` POST. The import-graph test in `ChatEmbed.composerStoreFree.test.tsx`
pins the shared hook as store-free. A pasted or dropped file on an
ungranted host is refused in the composer with a visible notice; a drop with
files is always default-prevented so the browser never navigates to the file.
The send reuses chat-core's `buildOutgoingTurn`, so the wire text,
`meta.files` and `meta.pastes` match the main chat's, with `meta.sendId`
alongside. It is a `'send'` turn with `keepFolderTokens`: this surface has no
project root and carries no `meta.dirs`, so an `@rel/` folder token stays as
typed instead of becoming an `[attached_dir N]` marker naming a path nothing
travels with -- the same text a send without a file carries. The refusal notice names the page that accepts files by its rail
label (`nav.sessions`), as text, never a link that would leave the unsaved
draft. While an upload runs, the composer shows the files' names, refuses the
picker (its label reads "Uploading files…") and refuses Send through the Send
atom's `uploading` input; staged files reach the atom as `hasAttachments`, so
a file-only turn sends, or queues while a turn runs. Wherever
the send-recovery path hands a composer submit's text back (a refused send, an
unconfirmed one, a host `onSend` that rejects), its staged files come back with
it, ahead of any staged since, so a retry needs no new upload; the files ride
the parked receipt too, so an embed remounted for the slot gets them. Proof
that an unconfirmed send was delivered unstages the handed-back files still in
the composer, as it takes the text back, so they are not sent twice. That
proof is the send's own `sendId`. A host `onSend` gets it as `meta.sendId`
and has the same id proof when it forwards it on its chat POST. A host
`onSend` send whose host drops it carries none, so its only proof is its text arriving as a user row after the send's anchor row,
compared with edge whitespace trimmed since a host may strip what it stores;
text cannot say which send landed, so that proof never touches the composer:
the warning becomes a calm line saying the message is in the conversation and
its text is still in the composer, or simply goes away when there is no kept
text left to explain (a chip send, or text the user has cleared or edited). A
slot switch or unmount aborts in-flight
uploads and drops their late results.

`ChatEmbed`'s `/` command and `@` file pickers are the dashboard composer's own
picker atom: `chat-core/composer/pickers.ts` (`useComposerPickers`, which
decides from the text at the caret which menu opens) and
`chat-core/composer/PickerMenus.tsx` (`ComposerPickerMenus`), both store-free
and pinned by the same import-graph test. They read through a picker source
(`chat-core/composer/pickerSource.ts`), one member per read. `ChatInput` passes
the dashboard's (`components/dashboardPickerSource.ts`, with the query keys the
dashboard already uses), so the main chat, the panes and the side chat behave
as before. The embed passes `app-sdk/embedPickerSource.ts`, built over the
scoped client: a read is a member only when the host's declared paths cover
its endpoint (`/api/slash-commands`, `/api/file-search`), and a missing member
is a menu the atom does not mount, so an ungranted picker never opens and
never sends a request. The embed source has no `./` path read (no project to
resolve against) and no `$` skill read (the listing is resolved against the
chat's session key, which the scoped client does not let an app choose). Its
query keys carry an `app:<name>` prefix, so an embed never reads the
dashboard's cached lists. The Editor atom reports each edit with its caret
(`onEdit`), which is how the atom sees the text before the caret. An accepted
file is staged through the attach hook's `stage` (a gateway-side path: no
upload, no upload grant), and removing its chip strips the `@token` that pick
wrote (`useEmbedPickers.removeFile` → `stripPickedToken`, matched with the
shared `mentionTokenRegex`), skipping any spot where a still-picked token
that extends it begins (`@report final.pdf` survives removing `@report`); a
folder's token stays text. The `/` menu leaves out
the commands the main chat runs in the browser (`/side`, `/btw`, `/fork`,
`/onboarding`, `/kb`). The embed's `@` rows use `FilePickerMenu`'s `pathTail`
(`ComposerPickerMenus` `filePathTail`): each row shows its root-relative
folder cut from the start, so same-named results stay apart in the narrow
menu. Both menus are opt-in and fail closed per path: a host that declares
only `/api/slash-commands` gets the `/` menu and an `@` that stays plain text,
with no file search sent. Tests: `ChatEmbed.pickers.test.tsx`.

Long pastes collapse through the same chat-core Paste atom the main composer
uses, not a copy: `ChatEmbed` binds its textarea to
`chat-core/composer/pasteEditor.ts` (`usePasteTokens`, which `ChatInput` also
binds), keeps the blocks in `useComposerPastes` and hands them to the
`Composer` root as `pastes`. The chip background is the shared
`PasteHighlightLayer` mirror behind a transparent textarea, given the embed's
own box classes through its `typo` prop, and the hover/caret preview is the
shared `PasteHoverLayer`. A file paste goes to the attach path first; only a
paste it leaves alone can collapse. The user's `showFullPastes` chat setting
and the `Cmd/Ctrl+Shift+V` raw chord are honoured as in the main chat. On send
each live token expands on the wire and its block rides `meta.pastes` (and the
paste side table, `storeSentPastes`), and the optimistic row carries the same
blocks so it draws the chip. Recovery hands the blocks back with the text
(`restorePastes` on the parked receipt), carried through
`useComposerPastes().carry` so a block whose number the composer already uses
is renumbered. Undo/redo is the main composer's own snapshot history,
`chat-core/composer/undoHistory.ts` (`useUndoHistory`, which `ChatInput` also
mounts): each snapshot carries the blocks, so Cmd/Ctrl+Z after a chip is
deleted restores its content with its token, and the send never carries a
token without its block. Every user change to the draft (typing, a chip
delete or expand, a picker insert) goes through `setDraftFromUser`, which
marks it as the user's own, so the history records even the first edit after
a slot switch instead of reseeding at it as if the parent had restored that
slot's draft. `ChatEmbed.longPaste.test.tsx` covers collapse, the
wire shape, the optimistic row, the refused-send hand-back, atomic delete,
undo after a delete (also as the first edit after a slot switch) and the
setting; the import-graph test pins
`pasteEditor.ts`, `undoHistory.ts`, `composerPastes.ts` and both layers as
store-free.

The host owns session attribution. Chat hosts bind their session; routed app
pages bind the established `dashboard:ui` page identity. A provided host key
wins over caller headers; an unbound host rejects caller-selected session keys.
See the [API reference](../../app-kit/api-reference.md#app-sdk-hooks-dashboard-ui)
and [trust model](../../architecture/app-platform-trust-model.md) for the method
contract and the distinction between a frontend guardrail and token enforcement.

## Shared frontend module resolution

External app bundles import shared UI values through `@kirocrew/app-sdk/ui`.
Its vendor stub exports the same runtime names as the host UI barrel, including
`SourceBadge`. Settings primitives, `Clickable`, `Modal` and `ErrorNotice` also
reuse the host implementations rather than copied interaction/focus logic.
The registry key `@kirocrew/ui` is internal to the host registry,
not a browser import-map specifier.

The types of both specifiers ship the same way the values do: from the host.
`npm run build` runs `website/scripts/gen-app-sdk-types.mjs`, which writes
`kirocrew-app-sdk.d.ts` into the build's `vendor/` directory, and the gateway
serves it at `/vendor/kirocrew-app-sdk.d.ts` with the other vendor files. It is
generated, never committed, so it always describes the SDK that host runs and no
source change has a second file to keep in step. The generator emits declarations for the two barrels and, transitively, only the host
modules those declarations name; each lands in a `declare module` block, the
barrels under their public specifiers and the rest under a `kirocrew-host:` name
the import map does not resolve, which marks it as no entry point an app can load.
`src/test/appSdkTypes.test.ts` runs the generator and compiles an app
source against its output.

`@tanstack/react-query` resolves through the import map to a vendor stub backed
by the host's existing module instance. Its hooks, provider component and context
are shared with the dashboard; apps must externalize this dependency rather than
bundle a second copy. Runtime export parity and identity are regression-tested
against the pinned dependency. That runtime export surface is app-facing: a
dependency upgrade must preserve those names and their behavior, or ship an
explicit breaking App Kit migration rather than silently removing exports. The
export-parity test makes removed or renamed stub bindings fail the host build.
Apps needing a newly added export declare `minKiroCrewVersion` for the first
host release supplying it; this minimum-version gate is not protection against
future incompatible removals. No independent dependency-version negotiation is
introduced.

The module is shared; the CACHE is not. An external app renders inside a
host-mounted provider holding a client of that app's own, so `clear()`, the four
`*Queries` methods with an absent filter, `setQueryData` and an empty-prefix
`setQueryDefaults` all reach that app's keys only, and no host key is readable
from an app bundle. The boundary is the client rather than a guarded wrapper
because a missing filter means every key on four separate methods, so a separate
cache answers the whole surface at once instead of a list that must stay complete.
A builtin app keeps the dashboard's client, matching the namespace `useTrustedAppId()`
already grants it: builtin pages are host code and share key prefixes with the
dashboard deliberately. The client is held per app id AND per host session binding,
so the cache an app returns to under one binding is the one it left, two installed
apps cannot read each other's, and two mounts of ONE app under different bindings
cannot either. The binding belongs in that identity because the same app id is
hosted under several at once -- `AppPage` as `dashboard:ui`, a chat side panel as
`dashboard:<slot>` per slot -- while the binding travels only as the `X-Session-Key`
header `scopedApi` sends and an external app's query key is passed through
unprefixed, since `useTrustedAppId()` refuses it a namespace. Without the binding in
the key, two panels reading one key under two sessions share one entry and
`staleTime: Infinity` serves the first session's value to the second panel with no
error surface. A host that passes no binding shares one entry under a sentinel no
app id can spell. Holding the
client is not a retention guarantee for the queries in it: `resolveCacheRetention`
returns `null` for an external app, so its queries expire on the client's own
`gcTime` and the thirty-minute `APP_CACHE_RETENTION_MS` window belongs to builtin
pages, which `BuiltinAppRoute` mounts `AppCacheRetention` for.
Each app client registers with `registerRecoverableQueryClient`, and the host's
post-lapse recovery invalidation runs through `invalidateAcrossQueryClients`, so a
query an app lost to a session lapse heals on recovery like a dashboard query.
That direction is host to app: it refreshes an app's own failed query and reaches
no host key from an app bundle.
Pins reach the same clients: a `pins_changed` frame re-reads that slot's
`['chat-pins', slot]`, and a socket reconnect re-reads every `['chat-pins']`, on
the dashboard's client and every registered one, because an embedded `ChatPanel`
reads its pins on its app's client.
The dashboard's own client is reachable from host code only; it is absent from
the import map and from every vendor stub, which is what the boundary rests on.

## Embedded chat file deliveries

Every surface that draws a `file` row decides with one parser,
`parseFileRecord` in `website/src/lib/fileRecord.ts`: the SDK's default `file`
renderer, ChatPage's override and the crew window's sent-file row all call it.
It accepts a JSON record with a non-empty string `filename`. Optional
`content_type` and `description` fields must be strings when present, and
`size` must be a number. Omitted optional fields remain valid; other fields are
dropped. Anything else (invalid JSON, `null`, a non-object, a missing or empty
`filename`, malformed metadata) is rejected, so malformed metadata never
reaches `FileCard`. The surfaces differ only in what they draw: the crew window
names the peer's file in a line of text rather than a card, and for a rejected
record the SDK default and the crew window draw nothing, while ChatPage passes
the row to its `renderUnparsedFile` option, which the single-chat page fills
with its conversational bubble so the raw text stays visible.

For a raster image (`image/*` other than `image/svg+xml`), `FileCard` draws the
preview as a button that opens the shared image viewer (`dispatchLightbox`) at
that image; Save stays in the header. The preview's `<img>` carries
`data-lightbox-turn`, as a reply's markdown image does, and the transcript's
per-display-item wrapper carries `data-image-turn`, so the viewer pages through
a turn's markdown images and file-card images as one set in transcript order
(the single-chat page's `ChatTranscriptView` wrappers carry it too). Images in
a folded working-step row (`inert` or `data-collapsed="true"`) stay out of the
set.
`data-lightbox-filename` gives the viewer's Download the file's own name. A
surface without the wrapper keeps each message's own set. A preview that fails
to load becomes an inline `ErrorNotice` and is no longer a control.

For a video, `FileCard` holds the player's box before the clip's metadata
arrives, so the card does not grow under the reader each time its virtualized
row mounts. The player is as wide as the card, so the box is an aspect ratio:
the clip's own once it is known, from the record a transcript image's natural
size is kept in (`utils/imageDims.ts`, keyed by the outbox URL), else 16:9. When
the metadata reports no picture size the player takes its natural size. A local
clip a message references in markdown (`ImgWithFallback`'s `LocalMedia`) uses
the same record, keyed by its `/api/file-stream` URL, and before its first load
holds the fixed pending box an unloaded transcript image gets.

Every Save on a `FileCard` links to `/api/outbox/<filename>?download=1`, which
the gateway answers with `Content-Disposition: attachment`. The `download`
attribute alone is not enough: a browser that ignores it follows the header,
and the outbox serves a PDF `inline`, so Save would open a viewer instead of
saving. Players and previews keep the plain URL. A non-media file, a PDF
included, keeps the whole card as its Save link.

## Host-mediated chat launch and cron toggles

`useChatLauncher().openChat` accepts `slotKey` and `autoSend`. Without a target,
the default sends the message in a new session; `autoSend: false` instead creates
a new draft session through the existing session controller. With `slotKey`, the
routed chat activates that exact slot on cold entry and hot navigation before
filling or sending. Target activation owns the mount fetch, so a previously
active Redux slot cannot refresh itself over the app's target.
A target the session list does not show yet (an app that created the slot through
`POST /api/chat/slots` and opened it at once, before the create broadcast) is not
switched to straight away: its first detail read can 404, and that unwinds to the
outgoing chat. The claim holds URL sync, takes the sid from the deep-link path (so
neither the mount activation nor its not-found deadline acts on it) and waits for the
list, up to `APP_LAUNCH_LIST_WAIT_MS` (5s) from the launch, then switches either way.
A session the user opens during the wait, or an address that stops naming the target,
abandons the launch: the claim frees URL sync and hands the launch to the intake, whose
"send cancelled" notice returns an unsent message for copying. The `?sid=` in the
address bar keeps the page's auto-select from moving meanwhile. A claimed wait is
owned by the claim until it switches or is abandoned, past the 10s a staged intent
stays claimable, so a socket drop that outlasts that window resumes it on reconnect. A
newer launch supersedes the wait silently, as it does a pending activation. Pinned
by `src/test/ChatPageNewSessionPrefill.test.tsx` ("into a session the list does not
show yet").
An app that creates that session for the person, rather than through its own declared
`/api/chat/slots`, uses `useChatLauncher().createChat` inside its manifest's
`permissions.chatLaunch` (§44) and then opens the key it answers.
The controller retains a claimed message through slow
activation; a rejected switch reports failure and the unsent message together
in the existing copyable session-open notice, without sending to another slot.
Failure notices label the retained message and tell the user to copy it to retry;
unknown targets use a generic session label rather than exposing an internal key.
A user switch during activation reports cancellation explicitly.
A targeted draft appends to any unsent text through the shared draft merge helper,
persists the merged text, and leaves no second prefill to overwrite it on return.
An existing slot retains its agent. App auto-sends carry only their explicit
message: staged files, pasted blocks, session links and knowledge remain owned by
the composer. App text does not resolve composer file, directory or paste tokens.
It also captures no pending question or folder suggestion on behalf of the user:
accepted or queued app sends cannot dismiss a blocking ask, explicitly retire a
stateless card, or age a folder suggestion. Ordinary server-frame retirement of
stateless cards when a new turn is delivered remains unchanged. Manual composer
and explicit card-answer actions retain their existing behavior.
Once the server accepts a message into the interactive queue, the user's
separate **Cancel and move back to input** action retains the shared queue
contract: it merges that card's current text into the draft without overwriting
existing text or sending again. This explicit recovery action is distinct from
automatic launch-failure or activation-cancellation recovery. Edited entries and
entries reloaded in another tab retain the same queue behavior.
A rejected send leaves the composer unchanged and keeps the failed payload in
the existing page-level, copyable error notice. The notice survives slot switches
until dismissed, replaced by another action error, or the page is unmounted;
it is not persisted or sent to the OS notification center. Failed app creation
uses the same notice with or without an origin slot, without re-arming a new
session for the next manual send. No failed app turn inserts a synthetic user
row into a busy slot, so its pending approvals remain visible.
Embedded chat surfaces never consume the
dashboard's launch intent. Repeated rendering of a `new=1` navigation consumes
that new-session request once, including while creation is pending. A failed
fresh-draft creation retains the claimed prompt for the controller's retry.
No task-binding metadata or session-authority grant is introduced.
A draft launch creates its session before the user types, so the routed chat
discards that session when it stops showing it (another session, a new chat, or a
page other than the chat) only when the user never acted on it
(`pages/chat/useLaunchedDraftDiscard.ts`). Any key press, pointer press, input or
change inside the chat pane while it shows the session keeps it for good, the
pane's menus and pickers included; so does being shown in split view or a pop-out
window, since each keeps its own composer outside this window's stored drafts.
On leaving, it also needs no settings switch (model, agent, project, reasoning
effort) staged or in flight for it in `lib/slotSwitch.ts`, the session's row
unchanged since the create in every field but the ones the server writes on its
own (live turn and process state, what it resolved, identity, order revisions),
and the artifact companion chat's untouched reading (`lib/untouchedSession.ts`,
see [artifacts](artifacts.md)) with the composer holding exactly the launch's
message. The field list names what the server changes, not what the user can, so
a field it does not name, a new one included, keeps the session when it changes.
A click outside the pane, such as the sidebar row the user leaves by, is not an
act on the session.
The discard goes through `POST /api/chat/slots/{slot}/discard`, which closes the
slot and deletes its History row, and whose server re-check refuses a session that
has a message or a turn. Leaving for a page other than the chat discards the active
session, and no other session is opened, read or relayed as read in its place. A chat page mounted afresh that still shows the session
as active keeps it. Only a session this page created for a draft launch is
discarded: a plain `?new=1` window, a targeted launch and an auto-send launch keep
their sessions as before. Pinned by `src/test/ChatPageNewSessionPrefill.test.tsx`
("a draft launch left unsent").

`CronSDK.set_enabled` and `set_enabled_async` delegate to the existing cron
service's pause/resume transition, preserving the job ID and history. The service
checks the expected app owner inside its lock after reloading persisted state;
missing and foreign jobs are refused and the SDK audits ownership denial.
Sync calls refuse on a running event loop. `update_job` refuses both `enabled`
and `user_paused` updates explicitly instead of silently ignoring a toggle.
Callers use the scoped transition method rather than assigning pause fields.
This validation is deliberately pause-field-only, not a general unknown-key
validator. Other kwargs such as `script`, `command` and `context_enabled` are not
made updatable or newly validated here; their underlying service behavior is
unchanged. Existing app cron permission
and runtime execution checks remain required.

`CronSDK.run_job_async(job_id)` starts a manual run of an owned job now and leaves
its schedule as it is. It shares `CronService.trigger_run` with the dashboard Run
route: `False` when a run of the job is already in flight, `True` once the run is
dispatched, which does not promise that it executes. Ownership is checked against
the cache first (`PermissionError`, SEL-audited), then, as `set_enabled` does,
against the store: the run does not start for a job gone or owned by another app
by then. Like the Run button it runs a paused job, and the fire-time vet still
applies. There is no sync form: the run starts as a task on the running loop.

`CronSDK.list_jobs_async(include_disabled=False)` (seam level 27) is the service's own
fresh read, `CronService.list_jobs_async` (the store re-read under its lock on a worker
thread), held to the jobs `created_by` stamps as the app's, as `list_jobs` holds the
cache read; the flag reaches the service as given, with its default, and a non-bool is
`ValueError` before the service is read. `raise_if_store_unreadable()` is the service's
own latch (`_load_failed`, no I/O, safe on the loop), raising
`cron_service.store.CronStoreUnreadable` after a load that could not read the store,
which otherwise lists as empty; the backend SDK names that class for an app's `except`
(§40). An app that arms its
jobs from a schedule reads fresh, then probes, before it concludes there is nothing to
change. Neither reaches a job another app owns or says more than whether the store
holding the app's own jobs could be read.

`CronSDK`'s three create methods share one closed keyword allowlist
(`_add_job_kwargs`), so the fields an app can set at create are exactly the ones
that allowlist threads — a field `CronService.add_job` accepts but the allowlist
omits is a `TypeError` at the SDK boundary, not a silent default. The allowlist
carries `approval_mode`, `timeout_secs` and `timeout` in addition to the
schedule, payload and calendar fields, so an app can register an unattended
agent job (`approval_mode="auto"`) in the job's single locked first save instead
of correcting it in a second write that a due-scan can beat. The rationale per
field, the fields still deliberately omitted, and the tests pinning each one are
in `learn-cron-dashboard.md` under "App SDK create allowlist".

## ChatEmbed approvals

`ChatEmbed`'s Approve, Reject and Trust (and a group's "Approve all") decide
the request the card's row names, not whichever request holds its id when the
press lands: each decide posts the row's native target to
`POST /api/chat/slots/{slot}/approve` (`origin: "native"`, the request id and
the row's `meta.mid` as `request_mid`, built by `permissionRowTarget`), which
the route resolves only while that very request is pending. `ChatMessageList`
hands the host the row's `meta` beside the id (`onApprove`'s and
`onApproveBatch`'s third argument) for that. A row with no native target (no
`mid`, or a row the coordinator injected, which an app token never resolves)
sends nothing and rolls back as no longer pending. The Python client's
`resolve_approval` sends the same target with `request_mid`, or a background
record's with `instance`. Tests: `website/src/test/ChatEmbed.approvalRollback.test.tsx`
("ChatEmbed approval target"), `website/src/test/ChatEmbed.test.tsx`, and the Python client's
`test_gateway_contract.py`.

## ChatEmbed Stop

`ChatEmbed` shows the dashboard composer's Stop control (`StopControls`) in the
send slot while a turn runs and the draft is empty. It drives the SAME press
protocol as the dashboard's `ChatPane`: one hook,
`website/src/chat-core/stop/useStopPress.ts`, that both hosts call, so there is
no second copy of the stop state machine. The host hands in only its transport:
`ChatPane` sends through the Redux `requestStop` thunk, and the embed through
the scoped API (`POST /api/chat/slots/{slot}/stop[?force=true]`, covered by the
embed's `/api/chat` grant) in `website/src/app-sdk/embedStopTransport.ts`, which
maps each reply to an outcome: `ok`, `declined` (compaction), `refused` (a
definite no), or `lost` (no answer). Both hosts pass `turnScoped` with the
slot's turn identity (`turn_gen:turn`), so a reply to a press made in one turn
is dropped once that turn is over: a slow refusal never shows its notice on
the next turn. Only the embed passes the backend's `stop_declined`
marker.
The embed has no WebSocket, so it reads
the stop phase from the `stop_state` field of `GET /api/chat/slots/{slot}`, and
it holds its own soft press as an optimistic `soft_pending` until the poll
reports a phase or the turn ends: otherwise a second press inside the poll lag
would read as a fresh soft press, which the backend escalates to a hard kill
with no warning. A request with no HTTP answer keeps the pending state (it may
have armed the cancel); a definite failure clears it. Because a lost press
keeps `soft_pending`, the next press is a force stop, so the embed shows the
force-stop hint, with its cost (work in progress and queued messages are
dropped), beside the failure notice; the notice then reads
`appSdk.chatEmbed.stop_did_not_go_through` without its own "press Stop again".

Everything the hook remembers about a press (the optimistic `soft_pending`, the
decline flag and the failure notice) belongs to ONE turn. `ChatEmbed` passes the slot read's
turn identity, `turn_gen` + `turn`, and a change of identity on the same slot
clears all of it and ignores any reply still due for the old turn. The one thing a
new turn keeps is the time of the last press, which the double-tap guard reads: the
press's own catch-up read is often the one that names the successor, already
`soft_pending`, so clearing that time would let the second tap of a double-click
force-stop the successor and drop the queue. A slot change clears the time too. That covers
failures as well as successes: an HTTP error, a 2xx refusal or a lost request
answered for an earlier press or turn changes nothing, since clearing the new
turn's armed time would let a double-tap inside the window force-stop it. A soft stop
with a message queued is why: the queue drain hands the floor straight to the
next turn, so a 1-second poll can read the successor without ever seeing
`running: false` or a stop phase, and the new, unpressed turn would otherwise
show "Stopping" and spend its first press as a force stop. A read without the
pair (the admission-only reservation before a turn is numbered) neither changes
the turn nor forgets the last one, so a press made during admission survives the
numbering of the turn it was aimed at; a new `turn_gen` with the same `turn`
(a gateway restart) is a new turn. A successful stop reply alone does not clear
the optimistic state, because the stop it reports may still be pending.

A soft press while the session's automatic compaction holds it is DECLINED by
`stop_slot_turn` (`{ok: true, compacting: true}`, `_stop_state` left `idle`,
`_stop_declined_at` armed for `STOP_DECLINED_ESCALATION_SECS`). The embed then
drops the optimistic `soft_pending`, so nothing reads "Stopping", and arms a
local decline flag that shows the embed's own reset warning
(`appSdk.chatEmbed.stop_restarts_session`). It says what Stop does now, not
"click again", because it also shows to a reader who opened or returned to the
embed after a press made elsewhere, and it names what survives (the chat
history) apart from what is dropped (work in progress and queued messages), the
same loss the force-stop hint names. When a press fails while the warning
shows, the failure reads `appSdk.chatEmbed.stop_did_not_go_through`, without the
generic "press Stop again", so one instruction remains. The header and the
footer carry "Stopping…"/"Force stopping…"; the placeholder stays neutral. The next press is debounced
against the declined one and sent as a plain stop: the backend's marker is what
makes it the hard kill while the compaction lasts, and once the compaction has
ended the backend drops the marker and the same press is an ordinary soft stop.
The flag is timed from the reply with the backend's 60-second window, so it
never ends before the marker does; it also clears when the press after it
lands, when the turn ends (a turn cannot finish while the compaction holds its
session, and the compaction's end drops the marker), when the slot changes, and
when the poll reports `soft_pending` or `killing`. A decline answered after its
turn ended or the slot changed is not armed. A definite failure of that press
leaves the flag set, because the marker is still armed, and the warning shows
beside the error notice. The slot-detail read also carries `stop_declined`, the
same `slot_projection.stop_declined_armed` read the slots frame and the stop
route use, so an embed that opens or returns inside the window warns before its
first press; an absent field reads as not armed. The warning is the local flag
OR that field, withdrawn only by a server-reported `soft_pending`/`killing` or
the end of the turn, never by the embed's own optimistic `soft_pending`: while
the press after a decline is unanswered it may still be the reset, so a lost
request keeps the warning beside its error. Known residual: the local flag is
not withdrawn when the poll reports the marker gone, because a poll issued
before the decline can answer after it; so if the compaction ends inside the
window the embed keeps warning of a reset that the next press will not perform
(an over-warning, never a silent reset).

A refused press shows one plain sentence, chosen by `stopRefusalCopy` in
`useStopPress.ts` from the transport's `StopRefusal`, checked in this order:

| Reason | Read from | Message (`components.chatPane.*`) | Detail line |
|---|---|---|---|
| proxy sign-in | `edgeChallenge` | the proxy's own remedy text (`r.error`) | none |
| signed out | `authRequired` | `stop_failed_signed_out`: "You're signed out, so nothing was stopped. Sign in again, then press Stop." | none |
| not found | `code: slot_not_found` or HTTP 404 | `stop_failed_not_found`: "This chat wasn't found, so nothing was stopped. Reload the page." | none |
| server error | HTTP 5xx | `stop_failed_server`: "The server hit a problem and couldn't stop this turn. Press Stop again." | backend text |
| other | anything else | `stop_failed`: "Couldn't stop this turn. Press Stop again." | backend text |

A press with no answer is not a refusal: it reads `stop_failed_network`
("Couldn't reach the server to stop this turn. Press Stop again."). The proxy
sign-in row applies only in the dashboard pane. The embed's scoped API
(`ScopedApiError` in `website/src/app-sdk/scopedApi.ts`) never sets
`edgeChallenge`, and it sets `authRequired` only for the gateway's own 403 with
`X-Auth-Required: true`. So a proxy sign-in page answering the embed shows the
generic `stop_failed` message, with the raw `API <status>: <body>` text as its
detail.
Writers: `website/src/chat-core/stop/useStopPress.ts`, `website/src/app-sdk/embedStopTransport.ts`,
`website/src/app-sdk/ChatEmbed.tsx`, `website/src/components/useChatPaneTurnControl.ts`,
`src/kiro_crew/dashboard/chat_api/slot_detail.py` (`stop_declined`).
Tests: `website/src/test/useStopPress.test.ts`, `website/src/test/ChatEmbed.stop.test.tsx`,
`website/src/test/ChatPane.stopEscalation.test.tsx`, `test/test_slot_detail_stop_state.py`.

## ChatEmbed live updates

`ChatEmbed` re-reads its slot when the host signals a change instead of waiting
for its next poll. The seam is the optional `slotPush` on the SDK context
(`app-sdk/slotPush.ts`): `watch(slotKey, {onChange, onConnection})` plus
`connected(slotKey)`. The signal is content-free: no rows, no text, no slot metadata.
Every row the embed renders still comes from its scoped since-cursor read
(`embedIncrementalRead`, history.md), so the app's declared `permissions.api`
and the gateway's slot-ownership check on `GET /api/chat/slots/{slot}` keep
deciding what an app sees. That is also why the embed does not fold `chat_*`
frames itself: doing so would need a store-free copy of the chat frame reducer
and would put frame payloads into app code. The session list's `mc:app:slots`
ping (`hooks/websocket/slotList.ts`) is the same shape.

The dashboard's provider (`utils/appSlotPush.ts`) is fed every frame
the dashboard socket decodes and the connectivity flag from
`markGatewayConnected`/`markGatewayDisconnected`. That socket is the dashboard
user's and carries every slot, so the provider is the permission boundary. It
signals an app only for a slot whose `ChatSlot.app` is that app, read again at
each delivery, and only for frames that change what the slot read returns
(`SLOT_CHANGE_FRAMES`), `slot_title` included because the embed header shows
the read's `title`. `slot_title` names its slot in `key`, not `slot`, and the
provider reads it from there (`KEY_SLOT_FRAMES`) exactly as the gateway gate
does. That is the set §13 admits to an app token with no
`slots:*` declaration, so this path grants no event an app token could not
already receive. Widening it to `slots:user`/`slots:all` slots would mean
mirroring the gate on the client, `exposeToApps` included; that is not done.
A slot the app does not own (the generic `POST /api/chat` creates one), or one
not yet in the slot list, is not signalled, and `connected(slotKey)` and
`onConnection` report it as not live even while the socket is up, so its embed
keeps the full 1 s / 5 s cadence rather than the backstop. The embed reads
`connected(slotKey)` again at each poll tick, so a slot that changes hands,
or one that enters the slot list after the embed mounted, moves cadence on the
next tick with no reconnect. `test/test_app_slot_push_frames.py`
pins that each frame in the set is slot-scoped, outside the subagent family,
and admitted by the gateway for an own slot only. It also pins the reverse:
every other slot-scoped frame is named in `_READ_UNCHANGED` with why it leaves
the read as it was, so a new slot-scoped frame fails until it is placed.

The slot list is the second signal source. A row can enter a slot with no
slot-scoped frame: the gateway sends no user-row `chat_message` for a `?ws=1`
send without `meta.sendId`, because its sender may have drawn the row. The
`slots` frame that follows still restates the slot's row. `useSlotListSync`
(`hooks/websocket/slotList.ts`) hands each list it applies, a full `slots` frame
or the partial rows of a `slot_patch`, to `noteAppSlotRows`. For a watched slot
it compares `messages`, `running`, `stopping`, `queue_depth`,
`pending_approval` and `needs_full_chat` (`SLOT_ROW_FIELDS`) with the values it last saw, and a change
signals the owning app as a frame does. A field a `slot_patch` row omits keeps
its last value. The first values are the row this tab lists when the watch
starts, because the embed reads at mount. A slot not listed then signals on its
first row, which can already carry a send the mount read missed: a spurious
signal costs one read, a missed one a backstop poll. An app token receives the same row for its own slot
(`filter_slots_for_app`), so this source grants nothing new either. The cost is
up to one extra read when a turn starts or ends, joined with the frame signals
of the same moment by the 250 ms gap below.

Reads: a signal reads at once. Signals during an in-flight read collapse into
one trailing read, at least 250 ms after the previous one, and the read joins
an in-flight request rather than aborting it (`cancelRefetch: false`), so a
fast stream cannot cancel every read. A signal that joins a poll read already
in flight still gets one trailing read, because that request was sent before
the change. The cost: while a reply streams, one
embed reads its slot up to four times a second where the poll alone reads once;
each is the since-cursor delta, so it carries only the rows after the held
cursor. Idle, the backstop reads once per 15 s where the poll alone reads once per 5 s.
The 250 ms gap is the price of showing a reply as it is written. Each `onConnection(true)`, reconnects
included, reads once, because a change made while the socket was down was
never signalled. An embed that mounts onto a channel already live for its slot,
with a cached page and no read under way, reads once too: frames that came while
it was unmounted refreshed nothing. While the page is hidden (React Query's
`focusManager`) or the host tab is inactive (`info.active === false`), no push
read is sent: signals, connects and the attach read only mark one read pending,
and it is sent once both are visible again. The poll is not gated by the host
flag: it pauses while the page is hidden (React Query's own rule) and keeps its
cadence in an inactive host tab, as it does with no channel.
While the channel is live for this slot and the read is healthy the poll is a
backstop (5 s running, 15 s idle). A failing read ignores the channel and keeps
the no-push cadence (1 s / 5 s, then the outage-length back-off), so the
stalled notice still appears 10 s into an outage: the channel being up says
nothing about whether the read works (a deleted session, lost access).
While the read is failing no push read is sent at all: change signals and
connects are dropped rather than held, so a stream of frames cannot hit a
failing endpoint every 250 ms, and the poll's next good read carries the change.

Hosts that pass it: `AppHost`. Others (`IncidentChat`,
whose slot is unowned; session controls; the vendored iframe SDK) pass none
and poll.
Writers: `website/src/app-sdk/slotPush.ts`, `website/src/app-sdk/ChatEmbed.tsx`,
`website/src/utils/appSlotPush.ts`, `website/src/hooks/useWebSocket.ts`,
`website/src/hooks/websocket/slotList.ts`,
`website/src/hooks/websocket/gatewayConnectivity.ts`.
Tests: `website/src/test/ChatEmbed.pushRead.test.tsx`,
`website/src/test/appSlotPush.test.ts`,
`website/src/test/useWebSocket.appSlotRows.test.ts`, `test/test_app_slot_push_frames.py`.

## ChatEmbed full-chat notice

`ChatEmbed` cannot draw a change card or a guide offer (the `card` row is
undrawn), has no browser card, and draws an MCP server's question read-only. So
it shows one text notice above its composer, naming Sessions, while either holds:

- the newest read, not stalled, carries `needs_full_chat: true`. The slot-detail
  handler reads it on the event loop, before its off-loop render, from the same
  `slot._full_chat_waits` the slot list reads (`full_chat_waits.py`: a change
  card the person can still act on, a live guide offer, or a parked browser
  `ask`), so it comes from the stores that own these waits, never from rows;
- the session's turn is running and a read row has role `elicitation` with no
  `meta.resolved`.

When the first holds, the notice says the session waits on something this view
can't show or answer. When only the second holds, the question is on screen, so
it says the question can't be answered here.

The notice has no button or link: navigating away would drop the unsent draft
and staged files. Rows draw as before and applying a change stays owner-only.
Sessions does not list a chat an app keeps out of the session lists
(`permissions.hiddenSessions`), so such an app shows those chats with `ChatPanel`.
Writers: `src/kiro_crew/dashboard/chat_api/slot_detail.py`,
`website/src/app-sdk/ChatEmbed.tsx`.
Tests: `test/test_slot_detail_needs_full_chat.py`,
`website/src/test/ChatEmbed.fullChatNotice.test.tsx`.

## ChatEmbed read relay

While a `ChatEmbed` is seen, the rows it renders count as read: it sends the
dashboard's `slot_read` through `emitExactSlotRead`, watermarked at exactly the
newest gateway-minted row it renders (`newestServerRowTs`), never client time,
so a row that lands after the read keeps its badge on every device. Unlike
`emitSlotRead`, the exact entry point does not widen the watermark to permission
rows the dashboard socket received or to a conductor's read cover: the embed has
not necessarily fetched those rows. Both entry points share the per-slot
throttle, and a coalesced send carries the newest watermark either caller passed.

Seen means the host tab is active (`info.active`), the person is not away from
the window (`isWindowAway`: the page is visible and the window has focus), the
transcript scroller is on screen (`elementOnScreen`: a box with area, some of it
inside the viewport, and a hit test that lands inside it, so a header without the
transcript, an overflow clip or an opaque cover counts as unseen), and it is not
hidden by `visibility` or `opacity` (`checkVisibility`). An embed mounted under
`display: none` to load ahead, with no mounted transcript scroller, collapsed to
no height, scrolled out of view or covered reads nothing. The gate reads the
scroller ref at each check, so a scroller that mounts later is eligible at the
next poll or visibility event. The gate is judged on demand: on every landed read
of the slot (`dataUpdatedAt`) and on focus, blur and visibility changes, never by
an observer. So an embed scrolled or expanded into view, or a cover that lifts,
with no other event, is read at the next poll; a watermark already sent is not
sent again. When the embed stops being seen on a focus, blur, visibility or
host-tab change, its pending trailing read is sent at once (`flushSlotRead`).
The read rides the dashboard user's own socket, so the gateway's owner gate on
`slot_read` still applies.

Writers: `website/src/app-sdk/embedSlotRead.ts`, `website/src/app-sdk/ChatEmbed.tsx`.
Tests: `website/src/test/ChatEmbed.slotRead.test.tsx`.

## App Store source selection

Discover's Sources rail filters the catalog shelf by namespaced source identity.
External ids are prefixed with `registry:` for filtering and React keys, so even
a registry named `__builtin__` or `__core__` cannot join a first-party bucket.
Server-attached `_registry` takes precedence over installed origin. Raw registry
names remain unchanged for display and metadata lookups.
Selecting a source composes with text search and category selection; All sources
clears only the source filter. Removing the selected source clears that filter.
Source-row counts describe the full catalog population. Category counts and their
All apps total describe the selected source and search, before category selection;
zero-count categories remain selectable. The live result count describes the
intersection of all active filters and announces changes to screen readers.
Featured placements are hidden during a source filter, so unrelated apps do not
appear above its results. Source selection never changes trust or review tier.

The rail's INSTALL STATE facet (All / Installed) narrows the registry shelf only:
an installed app the catalog does not list is never added (Library lists it). It
composes with search, category and source, is not persisted across visits, and
leaves the category counts unchanged. The Installed count is the number of rows
selecting it shows.
Truncated rail names expose the complete name on hover; review explanations stay
on the surrounding row.

List rows, featured app rows (including collections), and the detail header show
a visible Source line. Configured labels come from the shared registries query,
with the pinned row winning an operator-name collision. A missing source label
falls back to the server-attached registry id, not an endorsement. Details keep
catalog provenance when merging installed metadata. Local installs show Local
install even when a catalog listing shares their name. Other installed apps
absent from the catalog show Unknown rather than claiming official origin;
a built-in retains its built-in label. The source line describes the current
catalog listing, not an attestation of an installed clone's bytes. A matched
registry's known review tier appears beside its source name on every app surface;
unlisted, local, and unknown sources carry no invented review claim. A failed
registry-metadata read on the detail page keeps the known id visible and reports
the failure through an inline ErrorNotice, rather than silently losing review
information.

## A file opens in an app page through the page's registry row

The file viewer's ⋯ menu ("Open in <app>") hands a file's absolute path to an app
page without naming the app. A `BuiltinAppEntry` in
`website/src/apps/builtinRegistry.ts` declares `opensPathParam`, the query
parameter its page reads a path from. `website/src/apps/pathOpener.ts` takes the
first such entry whose app `appNavTarget` routes to that entry's own route, which
means enabled, not orphaned and not AppHost-routed, and builds
`<route>?<param>=<encoded path>`. The Files app's row is the one that declares it
today (`path`). With no such entry it takes the first installed or adopted record in
the `['apps']` list (`origin` other than `builtin`) whose manifest's first
`ui.pages[]` entry declares `opensPathParam` (seam level 21, `UIPage.opensPathParam`,
1 to 64 of `A-Z a-z 0-9 _ -`, refused otherwise by `AppManifest.validate` and
re-checked by the dashboard), at the route `appNavTarget` gives it: `/apps/<name>`, or
an adopted former built-in's legacy route, never an orphaned app's migration page. A
record the gateway adopted from a pin compiled into the wheel (`adoption.state` is
`adopted`) ranks ahead of one a person installed, and list order decides within each
group, so a later install cannot take the row from an adopted former built-in by where
it sits in the list. The
declaration is the app's own bundle saying it reads the parameter, which is why it
counts under AppHost while a builtin entry does not. A builtin record's manifest is not
read: its registry entry is its declaration. So once a former built-in's registry row
is deleted, its adopted record keeps the row by declaring the field. With neither the
row is absent. The link carries only a path the person chose from the menu, and the
app's backend gates every path it reads, so the field grants nothing. The adoption pin
tool counts it at level 21 (§33).

The Files app is held apart from the core on both sides.
`test/test_core_file_explorer_decoupling.py` fails on any module under
`src/kiro_crew` outside `apps/builtins/`, or any script under `scripts/`, that
imports `kiro_crew.apps.builtins.file_explorer` or names `file_explorer` /
`file-explorer` in a non-docstring string. `website/src/apps/file-explorer/fileExplorerBoundary.test.ts`
fails on any dashboard module outside `src/apps/file-explorer/` except
`builtinRegistry.ts` that imports from it. What the two share is core code the app
imports (`hooks/useDebouncedValue.ts`, `utils/parentDir.ts`), and the app pins its
copy of the core file-read endpoint's binary-extension set in its own `tests/`.

Code Review Sage needs no seam: it reaches core only through public surfaces it
imports itself (the ACP worker pool, `github_runner`, the dashboard's pull-request
panel and resize grip). `test/test_core_code_review_sage_decoupling.py` fails on any
core module or script that imports `kiro_crew.apps.builtins.code_review_sage` or names
`code_review_sage` / `code-review-sage` in a non-docstring string, except its pinned
rows: the `security_posture.py` redaction rows for the app's modules and the
`scripts/docs_lint.py` skip of the app's test fixtures, each deleted with the app.
`website/src/apps/code-review-sage/codeReviewSageBoundary.test.ts` fails on any
dashboard module outside that directory except `builtinRegistry.ts` that imports from
it. The app's backend and frontend tests live in its own directories, including its
rows of core-wide pins (the internal-credential port pairing, the Windows
replace-retry, the folder `created_at` stamp, the focus-refetch, touch-state and
resize-grip policies), which `codeReviewSageSharedPolicies.test.ts` and the app's
`tests/` hold.

Every backend app gate runs the same scanner, `test/core_app_independence.py`:
`core_app_imports` finds a core import of the app's package in any spelling, and
`core_name_strings` finds a core string naming it, minus the reasoned rows the gate
allows. Each app's gate, `test/test_core_<app>_decoupling.py`, calls it with its own
package and names (aws-control, Files, Design Critique, Auto-Improvement and Code
Review Sage among them), and the next app to leave adds a gate that does the same,
never another scanner. An app that core never calls, as with Auto-Improvement, needs no
seam: its gate pins that direction and the reasoned rows left (see `auto-improvement.md`,
"Repository boundary").
Issue Radar's gate (`test/test_core_issue_radar_decoupling.py`) pins the rows
that still name it; its three agent tools are its own, declared in its manifest and
served by its own route through the `agentTools` seam (section 30.1; `issue-radar.md`,
"Repository boundary").
Notes' gate (`test/test_core_md_notebook_decoupling.py`) pins the rows that still name
it: the masks, stubs, sweeps and moves for its earlier state layouts, which core keeps
for a host still holding them (`md-notebook.md`, "State Layout"). Notes ships no wheel
copy; it runs from its repository at the commit its pin row names.
Create Folders From Project's gate (`test/test_core_project_scaffolder_decoupling.py`)
pins that no core string names it: the two host routes its page calls are turned on by
an enabled app's approved `permissions.api` grant (section 30.2).

## 0. Three-axis classification: origin, resources, lifecycle

An installed app's `installed.json` carries three **independent** fields, each
answering one question. They exist as three because a single "managed" value
conflated them, and the valid combinations it could not express (a registry app
whose resources the app itself registers; a self-registered app that wants
gateway-managed symlinks) are ordinary cases.

| Field | Values | Question it answers |
|---|---|---|
| `origin` | `builtin`, `registry`, `local`, `external` | How the app was acquired: `registry` for a registry install and after a registry update of a non-built-in record, `local` for a folder or marketplace install. Otherwise read-only after install. |
| `resources` | `gateway`, `app` | Who registers agents/skills/SOPs/MCP/crons. |
| `lifecycle` | `gateway`, `app`, `locked` | Who owns updates and uninstall. |

`origin` is a categorical enum; `source` beside it is free-form concrete
provenance (a filesystem path, `registry:<name>`, or the literal `builtin`).
`origin` drives behavioural branching, `source` drives display and re-install
lookups. Both are needed and neither substitutes for the other.

**`builtin` is a closed set that is being emptied.** It names only the apps that
still ship inside the package, and no new name joins it: a new app, first-party
included, reaches people from a dedicated GitHub repository listed in the official
registry (`kirodotdev/KiroCrewApps`), and is installed
like any other non-built-in app. Each built-in that still ships moves out with its
user's record, data and enablement kept, so everything this document says about
`origin: builtin` holds for those apps until each one's move lands. A capability an
app could only get by being built in is a seam gap in these contracts, and the fix
is a seam every app can use ([decision](../../decisions/2026-11-01-kiro-crew-accepts-no-new-built-in-apps.md);
gated by `no-new-builtin-apps` in `AUTOSDE.yaml`).

Behaviour hangs off `resources` and `lifecycle`, never off `origin`:

| Operation | `resources: gateway` | `resources: app` |
|---|---|---|
| Enable | register resources, start backend, resolve dependencies, run `onEnable` | run `onEnable` only |
| Disable | run `onDisable`, run hooks, stop backend, deregister | run `onDisable` and hooks only |

| Operation | `lifecycle: gateway` | `lifecycle: app` | `lifecycle: locked` |
|---|---|---|---|
| Update | re-clone or re-copy, re-register, re-run `onEnable` if enabled | 400 | 400 |
| Uninstall | teardown then remove files | teardown then remove files | 400 (disable instead) |

An unknown value in any of the three is repaired to that field's default with a
warning rather than raising: `installed.json` is read on every boot, and a
metadata typo must not make an app unloadable. A record written before the fields
existed is migrated once from the old `managed` value and stamped
`schemaVersion: 2`.

**Provenance is immutable at runtime, in both directions.** A self-registration
(`POST /api/apps/register`) is REFUSED for a name a builtin owns: accepting it
would downgrade `origin`/`lifecycle` to `external`/`app`, handing a third party a
shipped builtin's execution exemption and leaving the boot-warmed first-party
name and MCP-server sets stale until the next restart. Symmetrically,
`register_builtin_apps` stands down when a user-installed app already occupies the
directory, leaving their install untouched, because taking it over is
unrecoverable. Until the wheel copy is released (§ Former built-in adoption), that
built-in still serves the name: its routes register and every hook root chooser
resolves the shipped package. A local or git build named like a built-in is a
legitimate way to test one, so it is not refused; `builtin_shadow.shadowed_builtin_notice`
names the situation instead, appended to the install result's `message` and set as
`shadowedBuiltin` on the app's `/api/apps` and `kirocrew app info` row, with the App
Store step added when the name is pinned for adoption.

Frontend badges and affordances read the same three fields
(`origin === 'builtin'`, `resources === 'app'`, `lifecycle === 'gateway'`,
`lifecycle !== 'locked'`). Provenance LABELS and the verified badge are a
separate question: `/api/apps/registry` rows carry server-computed
`provenance` (`"official" | "external" | "builtin"`, with `"core"` accepted by
clients as the pre-migration spelling of `"official"`) and `verified` fields,
stamped by `_apply_trust_fields` in `registry_pipeline/catalog.py` where the server-attached
`_registry` tag is authoritative. The helper OVERWRITES anything an index
publishes, and derives `verified` from the INDEX-declared author snapshotted
before the app.json merge — never from the repo-fetched manifest — because
`origin` and `author` are otherwise copied verbatim from index or manifest
content for a not-yet-installed app: deriving trust from either let an added
registry publish `origin: "builtin"`, or a third-party core repo publish
`author: "KiroCrew"`, and self-award the first-party mark next to a button
that runs its setup code with gateway privileges. The author comparison runs
through `_fold_author` (NFKC, drop category-`Cf`, collapse whitespace, lower)
against `FIRST_PARTY_AUTHORS`, so both the joined historical spelling and the
two-word org name we actually publish mint the mark, and a fullwidth or
zero-width rendering of our name does not silently lose it. Folding WIDENS the
match, which is safe only because the `_registry` short-circuit runs first:
the author is consulted exclusively for rows whose index we ship or sign.

`origin` on a registry row is stamped under the same rule. The install-status
enrichment matches installed apps by NAME alone, so it withholds the `origin`
copy from external rows (`_is_external_row`): an external index publishing an
app named after an installed built-in must not inherit `origin: "builtin"`
beside the `provenance: "external"` stamped on the same row.
`_apply_trust_fields` additionally scrubs any `origin` other than the
server-stamped `"external"` (a `detectInstalled` hit) from `_registry` rows,
because an index-published `origin` key survives a failed manifest fetch —
`_resolve_manifest` returns the row unprojected on that path — and would
otherwise reach the wire.

`"official"` means "an app WE list". The bundled `app-registry.json` is one
delivery of that list — the offline seed shipped inside the wheel — so it
carries the same value a signed remote catalog will, not a second one. Two
values for one claim would put a weaker integrity guarantee (it rides on the
install artifact and cannot be revoked before the next release) behind a label
the client cannot tell apart from the stronger one. Provenance names WHOSE list
an app is on; how that list reached the client is a separate axis and belongs in
a separate field once there is more than one answer to record.

The merge that builds those rows projects the index row explicitly rather than
copying it: `_merge_manifest` starts from `_REGISTRY_ROW_KEYS` — identity, the
clone coordinates, the install-path flags, the spotlight flag, and the two
server-attached tags — and takes every display field from the fetched
`app.json`. An index is untrusted content, so a key it invents reaches no
client, and it cannot publish display copy for an app whose manifest says
otherwise. Install-status and trust fields are absent from that projection by
design: `_enrich_with_install_status` and `_apply_trust_fields` run afterwards
and stamp them server-side, so an index-supplied value for one of them can
never be read before it is replaced.

The fetched `app.json` that feeds this merge is cached on disk
(`cache/app-manifests/`), and the cache identity is the row's FULL source
coordinates, not its name: `_manifest_cache_path` digests the normalized
credential-free clone origin, the effective ref (always the configured
branch, plus the pinned commit when the row carries one — non-catalog pins
are data fidelity, not what the listing fetch resolves, so the branch must
stay in the key), the repository subdirectory, and the app name into the
file name. Changing the configured branch is therefore a cache MISS by
construction, two same-name apps from different repositories never share (or
poison) each other's cached metadata, and a failed fetch cannot silently
attach a manifest cached for another branch or repo — the name-keyed
predecessor could not establish provenance and did all three. The
registry-refresh sweep expires caches through the same path derivation, so a
row whose coordinates changed in the new index expires the OLD coordinates'
file via the prior index's row. Coordinate churn orphans the old files
themselves — no reader ever derives their path again — so the write path
garbage-collects files older than every TTL plus a grace window
(`_gc_manifest_cache_dir`; the grace is derived from the expiry backdate
slack so an expired-but-preserved file is never GC-eligible in the same
breath), which bounds what an index that rotates its coordinates can
accumulate while staying invisible to reads. Manifest files live in the
`by-source/` subdirectory and only that subdirectory is swept: registry
index caches stay at the cache-dir root, making the GC boundary structural —
an index cannot spell a directory into an app name, where a name-prefix
convention (skip `_registry_*`) would be imitable by an app literally named
`_registry_x` and hand a hostile index files the sweep never reclaims.

A failed listing fetch is remembered too. `_resolve_manifest` writes an empty
`<stem>-<digest>.miss.json` marker beside where the manifest would go, keyed
through `_manifest_cache_path` on the same coordinates, and for
`_MANIFEST_NEGATIVE_CACHE_TTL` (one hour, read off the marker's mtime) the
listing shows that row's minimal info without cloning again, so a store listing
does not re-run a fetch (often a shallow clone bounded only by `_CLONE_TIMEOUT`)
for every source that keeps failing. A fresh marker only turns the remote off:
`_resolve_manifest` still calls `_fetch_app_manifest` with `allow_remote=False`,
so the installed clone's `app.json` is read first and an app installed since the
failure keeps its full row. A listing that skipped the remote leaves the
marker's mtime alone, so it still lapses on time. Only the listing reads
the marker: the install path calls `_fetch_app_manifest` directly and always
fetches. The registry-refresh sweep expires each row's marker alongside its
manifest file, so an explicit refresh always retries, and the marker lives in
`by-source/`, so the GC sweep reclaims it. A missing, expired or unreadable
marker reads as absent and the listing fetches.

A listing does not wait for slow fetches. The app page waits for the listing,
and a cold cache costs one clone per row, so each listing sets one deadline,
`_LISTING_MANIFEST_BUDGET` (five seconds) after its first manifest batch starts,
and passes it to every batch it runs through `_gather_listing_manifests`: the
seed or edition batch and the external batch together wait at most that long.
Catalog rows never enter that queue: they already carry their copy, so they
answer unchanged at once and are never dressed from a cache. A row still
fetching at the deadline reads the caches `_resolve_manifest` reads, in the same
order and whatever their age: the source's cache
(`_read_manifest_cache(..., ignore_ttl=True)`), then the installed checkout's
(`_read_installed_manifest_cache(..., ignore_ttl=True)`), else its minimal info.
Its fetch keeps running in the background to fill the cache for the next
listing. `_resolve_manifest_once` shares a running fetch, keyed on the same
source coordinates as the cache, with any listing that asks for it, so a
reopened page does not clone a source again. One gate per event loop keeps all
listings together at `_MANIFEST_RESOLVE_CONCURRENCY` clones. A shared fetch
(`_join_manifest_fetch`) holds only the row's `_slim_prewarm_row` projection
(its `_PREWARM_ROW_FIELDS`, with a null one kept as null) and a digest of the
whole row, and a batch past its deadline hands each row it has not settled
to that row's shared fetch and stops. So a fetch past the listing holds none of
the fields an index adds that no fetch reads. A fetch that hands its input back
unchanged answers each waiter with a copy of its own whole row.

An anonymous ssh fetch is also skipped while its ssh destination has just
refused the sign-in. ssh refuses before it names a repository, so a `Permission
denied (<methods>)` from one app's clone holds for every app at the same
`user@host[:port]` (`_anonymous_ssh_destination`). Only ssh's own whole line
counts (`_is_ssh_sign_in_refusal`, which ends a line at `\n` alone), never the
phrase inside git's echo of a repository path or branch, which an index chooses.
A row whose branch or URL holds a newline takes no part, because git echoes both
in its own errors, nor does a URL holding a `%` escape, because git decodes it
before it echoes the path. `_resolve_manifest`
records the refusal in process memory (`_SSH_SIGN_IN_REFUSED`), never in the
agent-writable data home, and for `_MANIFEST_NEGATIVE_CACHE_TTL` the other rows
there run with `allow_remote=False` and write the marker above. So a cold listing
pays one wave of refused clones per destination, not one clone per app. The
memory holds at most `_SSH_SIGN_IN_REFUSED_MAX` destinations of at most
`_SSH_DESTINATION_MAX_CHARS` characters and is cleared when full;
`refresh_registries` forgets it. Owner-designated fetches and https rows never
take part.

A failed registry-index fetch is remembered the same way, one level up.
`_fetch_and_cache_external_registry` writes an empty `_registry_<stem>.failed.json`
marker beside the index cache when the fetch fails, and removes it when a fetch
succeeds. For `_EXTERNAL_REGISTRY_FAILURE_TTL` (ten minutes, read off the
marker's mtime) `_load_external_registries` serves the stale index cache, or no
rows for that registry when there is none, instead of cloning the index again. A
marker dated more than `_EXTERNAL_REGISTRY_FAILURE_CLOCK_SLACK` (one minute) in
the future reads as absent, so a planted marker holds a fetch back for one window
plus a minute at most. The writer sets the marker's mtime to its own
`time.time()` at the failure, so the reader compares one clock with itself rather
than with the filesystem's stamp, which comes from a coarser clock on Windows and
from the file server on a network data home. The slack covers filesystem
rounding (FAT keeps two-second mtimes) and a clock stepped back between the write
and the read. Only the listing reads it: `refresh_registries`
calls the fetch directly, so an explicit refresh always retries. The marker sits
at the cache-dir root beside the index cache it describes, one per configured
registry identity, outside the `by-source/` sweep.

The marker also says why the fetch failed, because a registry that adds no rows
leaves a listing that still answers 200 and a source that reads a count of 0.
`_fetch_external_registry_index` records a fixed cause for every failure
(`_classify_registry_fetch_failure` in `git_targets.py`): `dns` when the host name
did not resolve, which is what a host behind a VPN looks like off it; `host_key`
when ssh did not trust the server's host key; `auth` when the server refused the
sign-in, an expired SSH certificate included; `network` when the host or a proxy
could not be reached; `timeout` when the clone ran past `_CLONE_TIMEOUT`; and
`other` for the rest, a repository with no index included. A private `https://github.com` source that the host's `gh` could not read either records `gh_missing`, `gh_signed_out`, `gh_no_access` or `gh_strict_mode` (`gh_credential.py`). Every class but `auth`
reads only git's own lines, never a `remote:` line the server chose to send; the
sign-in check reads the whole output, as `_git_output_is_auth_shaped` does for every
caller. The fetch still answers `None`, so the cause travels beside it
(`_registry_fetch_failure`) and `_fetch_and_cache_external_registry` writes it into
the marker as `{"cause": ...}`. A listing the marker holds back, and a restarted
gateway, therefore still know it. `_external_registry_fetch_status` reads it back
whatever the marker's age, since the marker stands until a successful fetch removes
it, as `{ok: false, cause, host, cached}`, plus `repo` (`owner/repo`) for a `gh_*` cause: `host` is the configured URL's host, and
`cached` whether an index cache from an earlier successful fetch still reads as one
through `_read_external_registry_cache`, the reader the listing serves from, so a
cache file that does not parse as a list reads as not cached. The cache directory is open to the agent, so that read
(`_read_external_registry_failure_cause`) never follows a link, never waits on a FIFO
and reads at most `_EXTERNAL_REGISTRY_FAILURE_MAX_BYTES`; an empty marker, an
oversized one and a cause outside the vocabulary, one that is not a string included,
read as `other`, and a marker dated past the clock slack reads as absent.

`GET /api/apps/registry` carries that status, with the registry's `name`, for each
registry in force whose latest fetch failed (`registryStatus`, read after the
listing has fetched, so it describes the fetch that built or held back the rows
just listed). `refresh_registries` reports the
same cause as `reason` on a failed row, for every cause but `other`, with the row's
`host`, and every failed row's `cached`. The store page renders `registryStatus` as one notice
(`registryListingFailureMessage` in `components/appstore/registryRefreshMessage.ts`).
When the same listing answers `catalogUnavailable: true` (the offline fallback,
below), the notice opens with `pages.appsPage.store_catalog_unreachable` on its own
line, so the first load says the shelf holds only the bundled seed rows, before any
refresh. The registry part
leads with one remedy per cause and host, then names the registries whose apps
are missing and the ones shown as last synced, one line each: connect to the VPN or check the
network for `dns`, `network` and `timeout`; run `ssh <host>` once to add or fix its
entry in `~/.ssh/known_hosts` for `host_key`; renew the git credentials for `auth`;
install `gh` and sign in with an account that can read the named `owner/repo` for a `gh_*` cause;
then try again, which the marker never holds back because the store's refresh calls
the fetch directly. The `auth` remedy names the credentials and not the gateway because
every network step that keeps the ssh agent repairs a stale `SSH_AUTH_SOCK` first
(`_git_network_step_env`): a gateway that outlived the login session whose agent
socket it was started with reaches the live agent again without a restart. The refresh banner uses the same remedies and the same split of
missing from last-synced registries (a row without `cached` reads as last synced).
The notice stays on screen beside that banner, because the banner speaks for one
refresh, a refresh request that failed outright included, and the notice for the
listing on screen. A dismissal holds until the notice's text changes.

An installed app's own `app.json` is cached apart. When `_fetch_app_manifest`
answers from the installed checkout (it reports that through its `provenance`
argument), `_resolve_manifest` writes the answer to
`<stem>-<digest>.installed.json` (`_installed_manifest_cache_path`), not to the
source's manifest file. That copy names the INSTALLED version, while the source
file is what the listing's `version`, `update_status` and the owner-tier
prewarm's warm check read as what the branch publishes; stored there, an
installed app read as current for the cache's life and the prewarm never renewed
it. The listing reads the source file first and the installed copy second, the
prewarm clones rows that have an installed copy ahead of every other row, and the
registry-refresh sweep expires the installed copy with the others, so a Sync
shows after the next refresh.

An index-tier registry has no prewarm, so its fresh index reads those tips
itself, on both paths that fetch one: `refresh_registries`, after the expiry
above, and the listing's own index fetch (`_load_external_registries`, whenever
its one-hour index cache lapsed), in the same gather as the owner-tier prewarm,
after every sibling's fetch settled and before the rows resolve.
`installed_app_tips.refresh_installed_tips` takes each row of an index-tier
registry's fresh index that carries no publishable version, names an app
installed from that row (same name, `registry:` source, same `sourceRegistry`
and the same repository as the row's clone URL) and has no fresh source manifest
cache. A fresh one already answers the listing and `update_status`, so the
listing clones each tip at most once per manifest TTL; the explicit refresh
expired it, so a refresh reads every qualifying row. For each row it takes, it
reads the row's `app.json` at the branch tip with `_fetch_app_manifest`'s throwaway
clone, made as `_resolve_manifest` makes it for that row, so the tip is what an
update installs. No app name is passed, so the installed checkout is skipped. No
`commit` is passed either. Such a row is never a catalog row, and
`install_from_registry` ignores a non-catalog pin and installs the branch tip.
The clone is anonymous, strict-sandboxed and limited to trusted hosts, except
for a row whose clone URL is the configured registry repository itself: that row
takes the same-repository carve-out (`_owner_designated_repo_target`), as the
listing and the install do. A manifest naming the row's app is written as the
source manifest cache. The batch reads at most `MAX_ROWS` rows per registry, the
first in index order that qualify, `CONCURRENCY` at a time, within `BATCH_BUDGET_SECS`. Rows past the cap are
not read by that batch, and a warning names the registry. A later listing batch
reaches them only while the rows before them still hold fresh caches; a refresh,
which expires every cache first, never does. A read still running
at the deadline is cancelled, and its row keeps the cache that lapsed or that
the refresh expired until a later batch reads the tip in time.

The client
(`isVerified`/`sourceLabel` in `website/src/components/appstore/types.ts`)
reads the server fields, still rejects a `_registry`-tagged row first (so
nothing smuggled through an older gateway can relabel an external row), and
falls back to the legacy `origin`/`author` derivation only for rows from
older gateways that emit neither field. An installed record carries no
`provenance`, so the trust dialog's source badge reads its `origin`: a `local`
one with no `_registry` tag shows Local install under a "Source" label, and its
review note drops the claim that Kiro Crew lists the app. `_registry` itself must keep being
emitted: besides the external-source label and older clients,
`appManifest.ts::keysFor` (first-party copy gate) and `pickFeatured`'s
legacy arm still read it.

## 1. App MCP servers land in Kiro Crew's agent config, never the shared kiro file

An app's `mcpServers` are written into Kiro Crew's own agent config
(`<kiro agents dir>/kirocrew.json`, resolved through `config.paths.kiro_agents_dir`
so test/dev home redirects are honoured), **not** the shared
`~/.kiro/settings/mcp.json`.

Why it is a contract and not a detail: the shared file is read by everything else
living under `~/.kiro` — the Kiro IDE and every other kiro-cli agent — so
registering an app's servers there leaked that app's private tools into surfaces
that never installed it, and a dead HTTP entry there broke EVERY kiro session, not
just the app's. Kiro Crew sessions read only the agent config (`includeMcpJson` is
pinned False in `agent.py`), so the narrower target is also sufficient.

**Every writer exposes what it declares.** kiro-cli connects every `mcpServers`
entry but gives the agent tools only from servers its `tools` list references. The
agent rebuild adds `@<app>:<server>` (`agent_materialization/mcp_sources.py`), and
the lifecycle writers (`_register_mcp_servers`, `_deregister_mcp_servers`, the
stale-server prune in `register_app`) keep the app's refs in step through
`_sync_app_tool_refs`: a declared server gets its ref, a removed one loses it, other
apps' and the owner's refs are untouched. Without this an app enabled after the last
rebuild ran its server in the main agent while none of its tools were callable, and
a skill that told the main agent to use them could not keep its promise until a
restart.

**Migration is finished at boot, not at disable.** The boot reconcile in
`start_enabled_app_backends` scrubs the app's entries out of the legacy shared file
for every ENABLED app on every gateway start: through
`reconcile_enabled_app_resources` for an admitted app, and in the revoke of a denied
one. Scrubbing only on deregister meant an already-enabled app kept leaking until the
user happened to disable it.

**The dashboard's whole-config PUT merges rather than replaces, for exactly this
reason.** `PUT /api/agent/config` persists a whole-file snapshot the client read
earlier, so an app registration landing between that read and the PUT used to be
silently clobbered — the app's tools stopped resolving with nothing logged. The
handler now takes bridges' own flock, re-reads the on-disk spec under it, and
applies one rule: **preservation requires positive evidence of app or host
ownership.** An absent `mcpServers` entry is kept only when its owner can be
named — a host-managed server, or one of the exact `<app>:<server>` names an
installed app's manifest DECLARES (`_register_mcp_servers` builds every key it
writes from `manifest.mcpServers`, so the declared set names precisely what an
app can own). Ownership is matched by exact name, never by namespace prefix: with
`demo` installed, a client entry named `demo:custom` that the app never declared
is the client's and is deletable. If that source cannot be read the PUT is
REFUSED (500, `code: app_ownership_unreadable`) rather than guessed — preserving
every namespaced entry would make entries undeletable, and treating the declared
set as empty would clobber live bridges over a possibly-transient fault.
Everything else is the client's and is deleted.

**"Host-managed" means the entries the rebuild RE-ADDS, not every name in the
managed map** — the preservation is justified by that re-add, so it reaches
exactly as far. The handler therefore asks the emitter
(`agent.emission_eligible_mcp_servers`, the one predicate both spec writers also
consult) rather than testing membership itself. Two managed entries are NOT
re-added and stay deletable: `kirocrew-dashboard` carries `opt_in`, an assignable
set that `build_agent_config` never emits and that a refresh keeps current without
ever re-granting, so preserving it left the grant unrevocable through the only
surface that can revoke it; and `kirocrew-computer` carries a `spec_gate` that both
writers `pop` while it is shut, so preserving it resurrected the backend the gate
exists to keep unspawned — and the next rebuild removed it again, the two surfaces
disagreeing about one config. A gate that raises counts as shut, matching the
emitter's own fail-closed reading.

The direction is load-bearing. The inverse test — keep anything no mcp.json scope
declares — reads as equivalent but made a server the user added *through this same
editor* permanently undeletable, because it lives only in the installed spec and
the spec is not a scope, so every retry re-read it and put it back. Requiring
evidence costs a bridge nothing, since a bridge is always identifiable. The scope
census plays no part in the decision: an earlier cut subtracted every
scope-declared name ahead of the ownership test as **precedence**, but against
exact manifest names that could only ever remove a name that IS provably owned, so
a user who also declared `demo:notes` in their own mcp.json had every stale PUT
delete app `demo`'s live bridge. Proven ownership outranks a declaration, and a
declared name with no proven owner is deleted by the general rule anyway.

| Case | Outcome |
|---|---|
| scope-declared name that an installed, ENABLED app also declares by exact name, absent | **preserved** — proven ownership outranks the declaration |
| scope-declared name with no proven app or host owner, absent | **deleted** — the general rule; the declaration adds nothing |
| direct entry the user added here, absent | **deleted** — the ordinary lifecycle works |
| `<app>:<server>` of an installed, ENABLED app that declares it, absent | **preserved** — remove it through the app lifecycle, not this editor |
| `<app>:<name>` the app never declared, absent | **deleted** — squatting a namespace confers nothing |
| `<app>:<server>` of a DISABLED app, absent | **deleted** — the disable lifecycle owns bridge removal, so a failed removal must be cleanable here |
| `<app>:<server>` whose app dir or `installed.json` is absent | **deleted** — not installed |
| host-managed server the rebuild always emits (`kirocrew-cron`, `kirocrew-core`, edition extras), absent | **preserved** — the rebuild re-adds it anyway, so removing it here never stuck |
| host-managed server flagged `opt_in` (`kirocrew-dashboard`), absent | **deleted** — an assignable grant no rebuild re-adds (a refresh keeps an existing one current but never re-grants), so revocation must stick here |
| host-managed server whose `spec_gate` is CLOSED (`kirocrew-computer` off or unsupported), absent | **deleted** — both spec writers `pop` it, so the rebuild would not re-add it and preserving it resurrects the backend the gate withholds |
| `installed.json` present but corrupt | **refused** (500, `app_ownership_unreadable`) |
| `installed.json` present but non-regular (broken symlink, directory, unstattable) | **refused** (500, `app_ownership_unreadable`) |
| `installed.json` a link into a protected location | **refused** (500, `app_ownership_unreadable`) |
| apps root present but not a directory | **refused** (500, `app_ownership_unreadable`) |
| apps-root child listable but unstattable (e.g. a symlink loop) | **refused** (500, `app_ownership_unreadable`) |
| app manifest unreadable | **refused** (500, `app_ownership_unreadable`) |
| apps directory unenumerable | **refused** (500, `app_ownership_unreadable`) |

Ownership therefore requires **installed AND enabled AND declared**. Enablement is
read through `manager.app_enabled_state`, whose tri-state exists for exactly this
kind of caller — its docstring separates "not installed" from "unreadable" because
collapsing them is the wrong answer for a caller deciding whether to *delete*.
`is_app_enabled` and `list_apps` are both unusable here: each turns an unreadable
record into a plain "no", which silently narrows ownership and deletes that app's
bridges.

A record with no `enabled` field counts as **enabled**, matching the manager's own
parse (`InstalledApp.from_dict` reads it through `_read_enabled`, where a missing key is enabled and a non-boolean value is disabled) so a legacy
record is treated here exactly as the rest of the tree treats it.

**Absence is proven by `lstat` raising `FileNotFoundError`, nothing weaker.**
`Path.is_file()` / `Path.is_dir()` answer False for a malformed path as readily as
for a missing one, so screening on them alone read a broken symlink or a
directory-where-a-file-belongs as "not installed" and made that app's live bridges
deletable. The shape screen lives at the handler's call site
(`_require_present_shape`), so `manager.app_enabled_state` keeps the contract its
other callers rely on. The apps-root ENUMERATION obeys the same rule: each child is
stat'ed explicitly instead of filtered through `is_dir()`, which routes its fault
through pathlib's `_ignore_error` and returns a plain False for ENOENT, ENOTDIR,
EBADF and ELOOP — so a child that is a symlink loop looked like a regular file and
was skipped, deleting the bridges of the app under that name.

The complete row-by-row table, including which test pins each row, is the docstring
of `dashboard/agent_admin/app_mcp_ownership.py::_app_declared_server_names`.

Scoped to `mcpServers`: all three bridges writers of this file touch that key and
nothing else, so every other key still replaces wholesale. The merge runs *ahead
of* the governance filter, so a preserved entry's `autoApprove` is governed like
any other. An unreadable spec preserves nothing and lets the snapshot land, which
keeps this endpoint the repair path for a corrupt spec.

The flock spans the merge read **and** the spec write, so neither an app
registration nor a deregistration can interleave. That matters asymmetrically:
the deregistration direction never self-healed, because
`reconcile_enabled_app_resources` only re-registers ENABLED apps, so a bridge
resurrected from a disabled or uninstalled app would have persisted indefinitely.
Lock order is unchanged (transaction → config → bridge-file); the widened hold is
the innermost one.

**An app's enable, update, disable or uninstall reaches the chats already open.** A
new chat mounts the spec's `<app>:<server>` entries when it starts; on a harness that
does not watch the spec file, a chat already open keeps the set it started with. So
these routes end with the step an MCP page write ends with,
`dashboard/handlers/template_server_request.py::_reach_sessions`: where every live
session applies an MCP change itself (`_mcp_hot_reload_active`), it marks the ones
that apply it at their next turn and resets nothing; otherwise it resets every
session and drains the warm pool, so the next message starts from the new spec. A
route takes the step after its lifecycle lock, and only when the app declares
`mcpServers` and was enabled or is being enabled, or an update registered one: a
disabled app's entries are already out of the spec, and an app with none changed
nothing a chat holds. A failure of the step is logged and never fails the route,
whose change has already landed.

| Path | Takes the step | Why |
|---|---|---|
| enable (`apps/routes_enable.py::handle_enable_app`), on success | yes, for a gateway-managed app | the registration wrote the app's entries, or the backend's health watch is about to write an HTTP one; an open chat would not have its tools. A re-enable of an app already enabled takes it too, since the registration rewrites them |
| a registry install over an installed app (`apps/routes_registry.py::handle_registry_install` and `handle_registry_install_stream`), on success | yes | it is the update a registry-sourced app's Update button runs: the take-down removed the old entries and the registration wrote the new version's |
| a fresh install, local path or registry (`apps/routes_install.py::handle_install_app`, the same registry routes) | no | `install_app` writes the record disabled, so the install registers nothing (§7.3); the enable that turns the app on takes the step |
| update, local or registry source (`apps/routes_install.py::handle_update_app`), on success | yes | the take-down removed the old entries and, for an app that may still run, the registration wrote the new version's, possibly with a new command, args or server list |
| disable (`apps/routes_enable.py::handle_disable_app`), on success | yes, for a gateway-managed app | the teardown removed the entries; an open chat would keep the removed server's tools |
| uninstall (`apps/routes_uninstall.py::_run_uninstall`, shared by the route and `uninstall_app_in_process`), on success | yes, for a gateway-managed app | the deregistration removed the entries, as on disable |
| a failed update (`apps/routes_lifecycle.py::_restore_app_after_failed_update`) | no | the restore registers again what the take-down removed, from the files `update_app` put back, so an open chat already holds that set |
| default installs (`apps/default_installs.py`) | no | a background pass the gateway starts once, right after its listener, with no request to reach the sessions through; a session already running mounts the app's servers at its next start. The public edition declares none |
| the health-gated re-registration (`apps/backend_runtime/registration.py::_gate_mcp_registration`) | no | it runs in the backend's health watch after the route has returned; an HTTP server on a gateway-managed backend with no live port yet is written only there, so on a harness that does not watch the spec file it reaches an open chat after a later MCP change or a reset |

Not covered: a failure that removes entries and then answers an error takes no
step: a restore whose registration fails, a failed registry update that leaves the
app waiting for consent, and a disable whose record write fails after the
teardown. An open chat keeps the removed servers until a later MCP change or a
reset.

Pinned by `test/test_app_lifecycle_reaches_open_chats.py`.

### 1a. The submission may not CREATE a name in the `<app>:<server>` region

Every row above is about a name the submission **omits**. The mirror question is a
name the submission **contains**, and the naive answer is "persist it
verbatim", and then an editor tab that loaded while an app was installed and running
would re-create that app's bridge on save after the app was uninstalled or
disabled. Same non-self-healing direction as above — reconciliation only revisits
ENABLED apps — so the resurrected bridge would stay live and callable.

`_drop_unbacked_app_entries` closes it with one rule: **a submitted name containing
`:` that the installed spec does not hold is dropped**, because that region is
reserved *from this endpoint* — the raw editor is not one of its writers. Two paths
legitimately put a colon-containing key here: `_register_mcp_servers` (every app
bridge, as `<app>:<server>`) and the MCP page's
`handlers/mcp_agent_sync.py::_sync_mcp_to_agent_unlocked` (a global mcp.json server copied in
under `mcp_server_alias`, which returns a slash-free name unchanged and so keeps a
colon). A name either of them actually wrote is present on disk, and therefore
untouched.

| Submitted `mcpServers` entry | Verdict |
| --- | --- |
| plain name (no `:`), not on disk | **persisted** — this is how the user adds a server here |
| `<app>:<server>` on disk | **persisted as submitted** — the snapshot still wins where the platform agrees the name exists |
| `<app>:<server>` NOT on disk, app uninstalled | **dropped** — `_deregister_mcp_servers` removed it |
| `<app>:<server>` NOT on disk, app installed but DISABLED | **dropped** — same, and reconciliation never revisits it |
| `<app>:<server>` NOT on disk, app installed, ENABLED and DECLARING it | **it depends** — `_register_mcp_servers` scrubs an HTTP server with no live port only when the app runs a GATEWAY-MANAGED backend (`backend.entryPoint` set); a manifest's illustrative port is then a dead URL that breaks every kiro session. A SELF-MANAGED app (empty `backend.entryPoint`) has an authoritative fixed url and is **persisted** — mirroring `_collect_app_mcp_servers`. Only a loopback url names the backend (`bridges_mcp.is_app_backend_mcp_url`): a url on any other host, such as a hosted MCP gateway, is **persisted** as declared for either kind of app, and its port is never swapped for the backend's |
| host-owned name containing `:` (an edition extra), not on disk | **persisted** — the host's key, not an app's; the host axis is unchanged |
| any, spec readable but carrying no `mcpServers` key | **dropped** — a keyless spec holds no bridge, which is a definite answer; reading it as "unknown" lets the resurrection through |
| any, spec unreadable, or `mcpServers` present but not an object | **persisted** — best-effort, so this endpoint stays the repair path for a corrupt spec, and nothing is deleted on evidence that cannot be read |

The declared-name census is deliberately **not** consulted on this axis, and the
last row above is why: it would rescue exactly the entry the registration path
scrubbed on purpose. The two directions ask different questions — the absent axis
must name an owner before KEEPING something the client asked to remove, while here
every candidate is one the client is ADDING to a region it does not author, which
the on-disk map answers alone. A consequence: this rule performs no manifest I/O
and cannot raise `app_ownership_unreadable`, so it adds no new failure mode. Both
rules read the spec **once**, through `_on_disk_mcp_servers`, so they cannot
disagree about their baseline.

The cost is that a name containing `:` can no longer be introduced through this raw
editor; the MCP page is the path that adds a server, after which the name is on
disk and this rule leaves it alone. Nothing becomes unremovable — an entry on disk
stays deletable through the absent-axis rule.

**Not closed here:** where the name is on disk and the submission carries a
SUPERSEDED definition of it (an older port or command), the submitted row still
wins and reverts a correction the registration path had made. Fixing that reverses
the editor-snapshot-wins contract kept in #5899, and unlike resurrection it
self-heals on the next gateway start, so it is left to a separate ruling.

What the ruling is weighing, since "less severe than resurrection" understates it:
the reverted value is the exact artefact `_register_mcp_servers` refuses to write
and scrubs on sight — a `backend.port:"auto"` app's illustrative manifest port,
i.e. a reachable-LOOKING dead URL whose cost that path states as breaking *every*
kiro session, not just this app's. Two facts set the window. The PUT's own tail
calls `_reset_all_sessions`, which drains every active session **and** the warm
pool, so the next cold start reads the reverted row rather than the revert lying
dormant. And the only writer that puts the live port back is
`reconcile_enabled_app_resources`, whose single call site is the gateway boot path
(`apps/backend_runtime/startup.py::start_enabled_app_backends`) — the mid-turn rung `_recover_app_agent_binding` is gated
on an UNRESOLVED agent binding, which a reverted port does not produce. So the
self-heal is a restart, and nothing shorter. Both axes above plus this open cell
are enumerated in one table by
`test_the_app_namespace_region_decides_every_axis_it_claims_to`, so a change to
any of them has to come through it.

Writer: `apps/bridges_agents.py::_apply_agent_mcp_policy`, `apps/bridges_mcp_config.py::_mcp_json_path`,
`apps/bridges_mcp.py::_scrub_legacy_shared_mcp`;
`dashboard/agent_admin/app_mcp_ownership.py::_merge_unowned_servers` and
`_drop_unbacked_app_entries` for the PUT side.

App agent registration materializes a host-managed server for both a whole-server
reference (`@kirocrew-core`) and a specific tool reference
(`@kirocrew-core/memory_recall`). It resolves the server portion for its launch
spec and preserves the original `tools` and `allowedTools` grants; requesting
one tool never becomes a grant to the whole server. A server whose `spec_gate` is
closed (`kirocrew-computer` while computer use is off) is not copied, as on the
host agent.

## 2. Auto-approve is intersected with the governance ceiling

A grant mounts the whole server (`@server` in `tools`) but auto-approves only the
tools its own `autoApprove` names, one literal `@server/<tool>` entry each in
`allowedTools` (a glob verb is skipped). That entry is the only carrier: the
registration's last pass strips an app map's server `autoApprove`
(`honour_owner_written=False`). A tool left out of the list asks before it runs,
which is what an app's per-tool approval setting promises; for an unattended app
agent that ask resolves to "rejected". A `mountOnly` grant writes no entry.

**Each entry is also intersected with the enterprise ceiling.** Auto-approve is the one path
that never reaches `hooks.on_tool_call`: kiro-cli only sends
`session/request_permission` for tools it must ask about, and the governance deny
hangs off that request. Writing a ceiling-denied server into `allowedTools` would
therefore route around the one control the docs promise cannot be routed around.

So the grant is intersected with Level 1 POLICY at policy-write time
(`apps/bridges_agents.py::_ceiling_filtered_allowed`, which asks
`platform.governance.may_skip_gate`; a server reference is probed as
`gate_decision(ceiling, None, "mcp__<server>__probe")`):

| Ceiling | Result |
|---|---|
| permits | the tools the grant's `autoApprove` names are auto-approved; the rest ask |
| **denies** | stays in `tools` (the grant is not discarded) but NOT in `allowedTools`, which forces every call through `request_permission`, where the gate denies it |
| absent (standalone) | unchanged behaviour |

A user may grant anything; whether it RUNS remains the policy's call.

**Documented residual:** Level 2 PROFILE is per-surface and resolved at call
time, so a profile that narrows FURTHER than the ceiling still cannot retro-deny
an auto-approved tool. Closing that would mean never auto-approving on any host
that has a profile at all — a real UX cost for a narrower guarantee, so it is
deliberately not done. Granularity is per-server for the same reason (a grant is
per-server); tools a per-tool ceiling rule denies are still denied at the gate on
every non-auto-approved path.

## 3. App agent JSONs are materialized copies, refreshed field-wise

App agents are written to `<kiro agents dir>/<app>--<agent>.json` as a **copy**,
not a symlink: the source may live inside the installed Python package (a builtin,
which must stay read-only) while the config needs per-user MCP policy merged in.

The copy is re-materialized on every registration, and the gateway reconciles
registration at startup, so an edit to the packaged template takes effect on the
next boot without a reinstall.

**A wholesale rewrite would silently revert user edits**, so the refresh is
field-wise, the same split `agent._refresh_dynamic_fields` uses for managed MCP
servers:

- **Framework-owned, always refreshed** (`_FRAMEWORK_OWNED_AGENT_KEYS`): `name`,
  `mcpServers`, `tools`, `allowedTools`, `prompt`, `managedToolPolicy`,
  `includeMcpJson`, `resources`. Each is derived from the
  manifest, the per-app policy, or the running install — a stale value is a bug,
  not a preference.
- **Everything else on disk wins when the user owns it**: `model`, `description`,
  `toolsSettings`, `excludedTools`, `permissions`… The previous registration wrote
  the template's own values there too, so each registration keeps a **template
  record** beside the spec, `<app>--<agent>.template` (`_template_record`): what it
  wrote from the template for these keys. A value on disk that still equals the
  record follows the new template, which may also drop the key. Any other value is
  the user's (`_user_owned_agent_keys`) and is kept, and the record leaves that key
  out from then on, so a later template that happens to equal the user's value and
  then changes it again cannot take it back. A spec with no record (written before
  records existed) keeps every value on disk, and those keys stay the user's from
  then on. Preserved keys are logged so the reason a template change did not appear
  is visible.

The record is not `.json`, so kiro-cli and every spec scan skip it. It sits in the
agents directory, which the sandbox seals read-only like the spec, and is written
after the spec, under the same lock, only when the spec write succeeded. A failed
record write leaves the previous record, so a value that write took from a changed
template reads as the user's next time and is kept. `_deregister_agents` removes the
record with the spec. The prune of an agent a new version dropped removes only the
spec; its record stays until the app is disabled or uninstalled and is ignored
meanwhile, because with no spec beside it there is nothing to compare.

The prior file is snapshotted BEFORE the replace (the write path unlinks a legacy
symlink first, so reading afterwards would find nothing). An unreadable prior file
means "nothing to preserve", never "abort the refresh".

**An update keeps the agent files.** Both branches of `POST /api/apps/{name}/update`
and a registry install over an installed app deregister with
`deregister_app(name, keep_agents=True)` (§17), so registration rewrites each file in
place and reads the edits from it. A file it does not rewrite keeps its last good
copy, as on the boot reconcile: a full disk, a data home that does not own a shared
agents directory (registration declines to write there, and a deleted file would
never come back), or an agent the new version ships unreadable. Once the new files
are in, `_prune_dropped_resources` removes the files the installed manifest no longer
declares (`_prune_stale_app_resources`), and an app the update left unable to run
loses them all: suspended on success, deregistered on a registry failure (a failed
local update restores the old tree and record together, so its app runs as before).
Pinned by `test_an_update_keeps_an_agent_file_it_cannot_rewrite` and
`test_an_update_that_needs_consent_leaves_no_agent_file`.

This keeps a user's `model` or `description` across a registry update, a pin-follow
of an adopted former built-in, or a local update, and brings a template value the
user did not change up to the new version. Pinned by
`test_an_update_refreshes_what_the_user_did_not_edit` and
`test_an_edit_stays_the_users_when_a_later_template_matches_it`. Disable and
re-enable still start from the template: a disabled app keeps no agent file, so the
same is true when an update newly asks for `sessionApproval` and suspends the app.
No route passes
`register_app`'s `prior_agent_configs` (a `snapshot_app_agent_configs` taken before
a deregister that deletes the files).

Writer: `apps/bridges_agents.py::_register_agents`, `_preserve_user_agent_edits`,
`_template_record`, `_read_agent_config`; the update route
`apps/routes_install.py::handle_update_app` with
`apps/routes_lifecycle.py::_reinstall_from_registry` and `_prune_dropped_resources`.

### 3.1 A granted server's launch spec is the one the default agent mounts

A per-app policy grant (`servers` in `agent_mcp_policy.json`) names a server and
carries only policy, so `_apply_agent_mcp_policy` copies a launch spec in. It takes
the first source that holds the name:

| Source | Why it ranks here |
|---|---|
| the agent's own `mcpServers`: its template, the app's own `<app>:<server>` entries, a materialized managed ref | the app declared it |
| `managed_mcp_spec_entry(name, include_opt_in=True)` | no scope may overwrite a managed name, on the default agent either |
| a built-in app only: the default agent's spec (`<kiro agents dir>/kirocrew.json`, read by `_mounted_mcp_servers`), minus every installed app's own servers (`_app_owned_mcp_keys`) | what `agent.rebuild_agent_config` wrote: the MCP Management store, registry installs, edition servers and provider globals merged over the Kiro global `mcp.json`, the store winning a tie, except that an edition server keeps the edition's `command` and `args`. Another app's server is that app's, never a grant's to copy |
| the Kiro global `~/.kiro/settings/mcp.json` | a server the default agent's spec does not hold: no rebuild has run yet, or its command did not resolve here |

A copied entry that is muted is withheld: turned off in MCP Management, a registry
install not yet consented, or a `secret://` env reference the rebuild withholds
(`mcp_provenance.WITHHELD_KEY`). The grant logs `turned off or withheld for the
default agent` and adds nothing. The rebuild's `DERIVED_KEY` record is not copied:
it describes the file the rebuild wrote. A copied spec needs a `command`, so a `url`
server is not granted this way.

Only a first-party app (`execution.builtin_app_names`: a shipped manifest names it
and the built-in holds its install) reads the default agent's spec. A user-installed
app, one under a built-in's name included, writes its own grant file, and no owner
consent covers what it names, so its grant keeps main's three other sources until
an owner-consent step exists. The managed-first order and the muted rule reach it
as well; both only narrow what it gets.

The copy is taken when the app's agents are materialized (enable, update, gateway
start, or a refresh such as Mochi's settings save), not on every MCP page write. A
server turned off, or changed, in MCP Management after the grant keeps its earlier
copy in the app agent until the next of those. A `secret://` server the gateway
routes is copied as the default agent's spec holds it, and its reference resolves
for the app agent only once the gateway's overlay wraps the app agent's copy.

Pinned by
`test_app_bridges_agent_configs.py::TestAGrantResolvesWhatTheDefaultAgentMounts`.

### 3.2 `neutralizeAmbient` denies every ambient server an entry does not grant (seam level 28)

An app that keeps its agents away from the user's own MCP servers had to list each of
them under `neutralize`, which needed the server inventory and a probe of every server
for its tool names. An agent's entry may instead carry `"neutralizeAmbient": true`:
`_apply_agent_mcp_policy` then adds a `neutralize` entry for every server of the Kiro
global `mcp.json` (`_global_mcp_specs`, read under `config.paths.kiro_home()`, so a
redirected `KIRO_HOME` such as a pod's is the file read, the one a session loads, and
parsed as JSONC as the session's MCP settings reader parses it, so a file with comments
or trailing commas still names every live server) that
the entry does not grant and that the
agent's own `mcpServers` does not hold (its template's servers, the app's own
`<app>:<server>` entries and a materialized managed ref), with the tool list an
explicit `neutralize` entry gives that server, else none. Each is written as every
`neutralize` entry is, the server's own launch with `disabled: true`, so it never starts,
and its `@server` refs leave `tools` and `allowedTools`. A server reached at a `url`, and
a registry pointer (`"type": "registry"`, kept on the override), are neutralized as one
started by a `command` is, for an explicit entry too (`mcp_entry_installs_server`); an
entry that installs nothing (a toggle placeholder) has nothing to override and is
skipped.

It only removes reach: a grant still wins over it, the agent's own servers are never
touched, and an entry without the key is applied exactly as before. It is a
restriction, so any value but a literal `false` turns it on. Every agent whose policy
mounted a granted server or switched one off (an explicit entry, `neutralizeAmbient`
or a fail-closed read) leaves one `app_mcp_policy_applied` event (caller `system`,
source `app_agent_materialization`) naming the app, the agent and those servers by name
only, at most 20 of each list and a count of the rest
(`agent_mcp_policy_entry.record_policy_applied`). `_register_agents` writes it only once
the agent's spec is written (`_apply_agent_mcp_policy`'s `applied`), so a declined or
failed write records no change.

A policy that cannot be read never reads as "grant nothing, deny nothing". An absent
file declares nothing, as before. A file that is there but is not a JSON object (not
UTF-8, not JSON, another type, a read that fails) is read as
`agent_mcp_policy_entry.unreadable_policy()`, and an `agents` map, an entry, or its
`servers` or `neutralize` that is present and not an object (`null` and `[]` included;
only an absent key declares nothing), and a grant under `servers` that is not an object
(a grant exempts its server from `neutralizeAmbient`), reads as `FAIL_CLOSED_ENTRY` for
that agent: no
grant, no prompt, and every ambient server neutralized. Each is logged and leaves one `app_mcp_policy_unreadable` denial in the
Security Event Log (caller `system`, source `app_agent_materialization`), once per read.

The global file is never read as no servers when it cannot be read either. Only an
absent file, an empty one and one with no `mcpServers` name none; a file that is there
but cannot be read after the Windows sharing-violation retry (`read_bytes_with_retry`),
is not UTF-8, does not parse even as JSONC, or is not an object of servers raises
`agent_mcp_policy_entry.AmbientMcpUnreadable`, an `OSError` that names the failure and
never the content. When `neutralizeAmbient` is on (the key or a fail-closed read), the
servers it must switch off cannot be named, so `_apply_agent_mcp_policy` re-raises it
after one `app_mcp_ambient_unreadable` denial row (`record_ambient_unreadable`). The
agent is then not written, as for any I/O failure in `_register_agents`: it keeps the
spec last written for it, or has none, and it is reported in `io_failures` so the
caller retries. Without the key the merge goes on without the file as before: a grant
whose launch is missing is skipped. The unresolved-reference warning reads an
unreadable file as naming no server, as before.

The pin tool counts a tree whose Python names the key at level 28
(`agent_mcp_policy_entry.POLICY_KEY_LEVELS`), since a host below it ignores the key.

Writer: `apps/agent_mcp_policy_entry.py`, `apps/bridges_agents.py::_agent_mcp_policy`,
`_apply_agent_mcp_policy`, `_apply_agent_prompt`; `scripts/adoption_pin.py`
(`_POLICY_KEY_LEVELS`). Pinned by `test/test_app_agent_mcp_policy_ambient.py` and
`test/test_app_metadata_undecodable.py`.

## 4. A generated prompt is pinned through the app's policy

An agent template packaged inside an app can only name paths that exist at
packaging time, so an agent whose system prompt is RENDERED at runtime (from user
settings — a pet name, a chosen persona) had no way to reference it.

`_apply_agent_prompt` reads a `prompt` key from the per-agent policy, validates
that the path exists, and writes it into the materialized agent JSON. The app
renders the file into its own data dir and points the policy at it; re-rendering
plus `refresh_app_agents` is what makes a settings change take effect.

Writer: `apps/bridges_agents.py::_apply_agent_prompt`. Consumer side is the app's own
policy builder.

## 5. Builtin resource paths resolve against the PACKAGE dir

For an installed app, manifest-relative resource paths (`agents/*.json`,
`skills/<dir>`) resolve against the app directory in the data home. **A builtin is
different**: its code ships inside the Python package and its data-home directory
holds only `installed.json`, the snapshot `app.json` and `data/`. Resolving
against the data home therefore always missed — silently, because registration
only logs a warning. That is how the first builtin to declare agents/skills
registered zero of them while its `mcpServers` (which need no path) registered
fine.

Builtin package dirs use **underscores** where the app name uses hyphens
(`auto-research` ships as `builtins/auto_research`) — the same normalisation
`lifecycle._resolve_hook` applies. Without it the lookup missed for every
hyphenated builtin and fell back to the data home, reproducing the exact silent
miss this function exists to prevent.

Writer: `apps/bridges_sources.py::_app_resource_root`.

The package root is chosen by `execution.shipped_builtin_app_root`, where the
shipped `app.json` is authoritative and installed metadata can only REMOVE that
provenance: for a name whose wheel copy is released (an adopted former built-in,
or one uninstalled after adoption) it answers None, and every root chooser
resolves the data-home tree (§ Former built-in adoption). The scan of the shipped
builtins behind it (a resolve and a manifest read per builtin) is kept per process,
because an agent-owner lookup asks it once per installed app. It is scanned again
when a manifest source's directory inode or mtime moves, when the sources change,
and after `execution.invalidate_shipped_builtin_apps`, which every app-record write
and `invalidate_orphan_cache` (uninstall, cleanup, adoption) call.

`discovery.discover_builtin_apps` keeps its scan of the package's own `builtins/`
per process too, so gateway boot's registration, orphan check and public-id read
share one scan. It is scanned again when that directory's inode or mtime moves, and
a scan that skipped a manifest or left a path unchecked is never kept. Each caller
gets its own copy of the list.

### 5.1 Resource-path containment is host-independent and flavour-explicit

Every manifest resource path (`agents`/`skills`/`sops`, `ui.entry`,
`ui.pages[].entryPoint`, `backend.entryPoint`, `contributes.panelTabs[].entry`,
`contributes.linkPreviews[].entry`, the `entry` of `desktop.windows[]`,
`contributes.messageActions[]`, `contributes.linkOpen[]`,
`contributes.composerActions[]` and `contributes.selectionActions[]`, session-control
`entryPoint`) is joined onto the app root, so
`manifest._app_path_refusal` refuses any path that could relocate that join.
It applies three checks, and the two lexical ones run **first and unconditionally**
— before, and independent of, whether `app_root` is known:

1. `_is_rooted_path` — `PureWindowsPath(p).drive or .root`.
2. `_has_dotdot_segment` — a `..` segment under **either** path flavour.
3. Canonical containment (only when `app_root` is given) — `hooks.screen_file_path`
   on the resource and on the root, then `is_relative_to`, which catches what no
   lexical check can see: a symlink or reparse point inside the root whose target
   leaves it. The screen reads each link's own target before anything follows it.

Each declared path gets one `Containment` answer: inside the root, outside it,
refused by the screen (lasting), or unchecked (one of the screen's checks did not
complete). The callers act on it as follows:

| Caller | Refused | Unchecked |
|---|---|---|
| `AppManifest.validate` (install) | error `is refused by the path screen` | error `could not be checked against the app root`, or the `unchecked` list when the caller passes one |
| `discovery.discover_builtin_apps` | builtin skipped | builtin stays listed, so it is not read as orphaned |
| `bridges._register_agents` / `_register_skills` | skipped, not retried | skipped and recorded for retry |
| `bridges._prune_stale_app_resources` (agents) | not a current link; the prune goes on | prune aborted, existing configs kept |
| `file_entry_point_refusal` (backend spawn) | `refused by the path screen` | `path resolution failed` |
| `_declared_agent_names` / `manager._app_agent_names` | no name | no name on this pass; the next pass asks again |

A session a palette command opens for its app's own agent (`app_agent_owner`) runs
only on a backend whose routing is `Routing.AGENT_SPEC` (KAS and Kiro), the hosts that
launch the agent from its spec. Any other backend would run the app-authored prompt
without the app's spec, so `dashboard/chat_turn/turn_admission.py` (`_turn_admit`) refuses the turn before the
claim (the selected backend) and again after it (the claimed provider's
capabilities), with `apps.manager.app_agent_backend_refusal` as the message and the
`app_agent_refused` row kind. The registration check `app_command_agent_refusal` runs
only on an allowed backend.

On Kiro the turn does not hand kiro-cli the bare name, which kiro-cli resolves
project-first. `apps.agent_launch.publish_app_agent_launch` copies the app's registered
`<app>--<agent>.json`, read by its path, to
`~/.kiro/agents/kirocrew-app-launch-<app tag>-<agent tag>.json` with `name` set to that
reserved name. The name is wire-only, like KAS's `kas_wire_agent_id`: the session is
allocated with `app_launch_agent`, and the Kiro runtime (`AcpRuntime(launch_agent=…)`)
hands it to kiro-cli on `--agent` and in `session/set_mode`, while the session's agent
stays the bare name every gate, task profile, audit row, hook and usage row reads; mode
names kiro-cli reports back are mapped to it (`crew_agent_name`). Both tags are plain
hashes of public names.

**The launch directory.** kiro-cli takes project agents from its *process* working
directory, not the ACP session's. It runs tools, `file://` resources, `AGENTS.md` and
`agentSpawn` hooks in the session's, and starts the MCP servers it launches itself in
the process's (all measured on kiro-cli 2.33.0). So the kiro-cli process that runs a
launch copy starts in `<data home>/app-agent-launch/cwd`
(`apps.agent_launch.launch_process_cwd`), while `session/new` and `session/load` still
name the checkout. No checkout's `.kiro/agents` is read for the name, however late a
writer acts.

| | |
|---|---|
| Owner | the gateway, the directory's only writer |
| Created | owner-only on the first launch-copy spawn; precreated empty before every sandbox spawn (`sandbox._CREW_PRECREATE_READONLY_DIR_LEAVES`, nofollow) |
| Sealed | Linux: read-only in every mode (`sandbox._CREW_READONLY_LEAVES`). Crew's launcher is created in the workspace and enters the directory by name after its seals (plan `exec_cwd`, `sandbox_launcher_program.enter_exec_cwd`), failing closed unless it reads back read-only and empty: a process created inside it would keep the writable mount under the seal. macOS and Windows: kiro-cli runs under its own sandbox or none, so the directory is as protected as `~/.kiro/agents` itself there. |
| Fenced | write-fenced from the file tools on every platform (`security._WRITE_PROTECTED_HOME_PATHS`) |
| Checked | at every spawn: a link or a file at either name, or a directory that is not empty, refuses the turn (`unverifiable`) |
| Cleaned | never: it stays empty, so there is nothing to remove |

kiro-cli reports a tool call's relative `diff` and `locations` paths, in `session/update`
and in permission requests, against its process directory, so the runtime maps any path
under the launch directory (either spelling of a linked home) to the session's cwd before
a frame is routed (`AcpRuntime._map_launch_cwd_paths`,
`apps.agent_launch.map_process_cwd_paths`). A `locations` spelling is resolved as the tool
resolves it: `~`, `$VAR` and `${VAR}` expanded, a Windows `%VAR%` kept literal. When this
host's expansion of the `%VAR%` names a different file, the location and its diff are made
unanchored, which the edit gates refuse. Crew's own session-start reads judge the copy
as read by its path at spawn (`apps.agent_launch.read_launch_copy`), never by name: the
control-plane elements take it as their `spec_override` with or without a skill
projection, and the unresolved-ref snapshot is that copy. The pooled MCP stubs are looked
up under the registered spec's file stem `<app>--<agent>`, the name the gateway overlay
keeps (`AcpRuntime._pool_lookup`), at user level. An app agent's own MCP servers that
kiro-cli starts begin in the empty launch directory, so one that relies on a relative
path or its starting directory no longer finds the checkout there. Agent-by-path in
kiro-cli would retire the launch directory; until then it is the interim.

The copy is the registered spec's native skill
view, the one every Kiro launch runs (`acp.skill_projection.project_agent_view`):
`skill://` resources are dropped and the agent's skills come through `kirocrew-core`'s
`skill_search`; a spec that view refuses (its `kirocrew-core` or `skill_search`
restricted) refuses the turn (`no_skill_view`). Past that only `name` and `description`
change, so grants and trust are the app's own. The session's skill scope is pinned to
the registered file (`skill_scope_pin`, set on each turn's admission and cleared on every
other turn of the key), so `skill_search`, dollar skills and the injected skill directory
read that file by its path and a checkout's same-named spec never sets the scope. The
spawn holds the copy as its prepared view and makes the same launch-steering decision
(`inherits_default_resources`) every Kiro launch makes. An app agent may not take the
`kirocrew-app-launch-*` prefix; a checkout spec of a copy's name is not refused, because
kiro-cli never reads it for the copy. A foreign file at the path, a second user-level spec declaring the name,
an unregistered agent, or a data home that does not own the shared agents directory
(`write_failed`: the copy is written through the guarded `_atomic_json_write`; pinned
by `test_a_launch_copy_is_refused_in_a_foreign_shared_dir`) refuses the turn. A warm-pool
process is never claimed for it
(`bypass_app_launch`). After the claim, a Kiro provider that did not ask kiro-cli for
exactly that copy is refused and reset. Rosters (`list_agents`,
`is_internal_agent_spec`) leave the copies out, and the copy spawns under its own
reserved name, never through a view built by a name lookup; `_deregister_agents` and an update that drops the agent
remove an app's copies. KAS keeps the bare
name: Crew reads the spec it sends, and a name the user level declares resolves to the
user-level spec, and a same-named checkout spec adds only its switch-off keys (a mute,
`disabledTools`) to servers that spec declares (`acp.harness.kas.resolve_projected_spec`).
Before the claim an admitted turn binds its session to the app's agent
(`apps.agent_launch.bind_session_app_agent`), and the KAS projection of a bound session
reads the registered file by its path (`read_bound_app_spec`): a file gone by then (the
app switched off after the check) refuses the session instead of falling back to a
checkout spec of the same name. A KAS turn pins its session's skill scope and injected prompt to the registered file
the same way, so a checkout's same-named spec sets neither on either backend.

No checkout is consulted for an app-owned turn, so a checkout spec of the agent's bare
name does not refuse it. `app_command_agent_refusal` refuses only what no checkout can
fix: a reserved name (a skill-view alias or the launch-copy prefix), and a registered
spec that is missing, unverifiable, or not the only user-level spec declaring the name.

A `contributes.commands[].agent` that no checked agent path declares is an install
error. When an agent path was unchecked, that miss is reported as unchecked too, so
builtin discovery keeps the app listed. An app root the screen refuses links no
agent, so the agent prune removes every `<app>--*.json` config it had registered.

The root is screened once per pass, so each declared path costs one screen call.
The app listing's command-agent containment (`contain_command_agents`, which runs on
every `GET /api/apps`) uses the same `_app_path_refusal`.

A manifest is portable data validated on whichever host installs the app, so all
three must reach the same verdict everywhere. Both lexical checks are therefore
written **flavour-explicitly** rather than via the running host's `os.path`
(matching the `PurePosixPath|PureWindowsPath` idiom in
`dashboard/handlers/knowledge_sources.py`), and neither is deferred to `resolve()`:

- **`is_absolute()` is flavour-bound.** It and `os.path.isabs` answer for the
  RUNNING host, and `os.path` **is** `ntpath` on Windows, so pairing the two in an
  `or` yields a single Windows-only test there. Windows' flavour reads
  `/etc/passwd` as unanchored (no drive), which would let a POSIX-absolute resource
  path through a Windows gateway. The Windows flavour treats both `/` and `\` as a
  root, making it a strict superset — testing it alone covers both syntaxes on
  either host.
- **Drive-relative paths need drive-OR-root.** `D:evil.py` carries a drive but no
  root, so `is_absolute()` is False, yet `app_root / "D:evil.py"` yields
  `D:evil.py` and escapes the root entirely.
- **`..` needs both flavours, and needs checking even when `app_root` is known.** A
  POSIX host reads `..\evil.py` as one opaque filename, so a POSIX-only split
  misses a backslash traversal — and `app_root / "..\evil.py"` *resolves inside*
  the root on POSIX, so relying on containment alone makes the verdict differ by
  host: accepted on POSIX, rejected on Windows. `a..b` and `notes..md` are single
  segments and remain accepted.

### 5.2 App skills are linked with a junction on Windows, not a symlink

`_register_skills` links each declared skill directory at the namespaced
`skills/<app>/<skill>`, which always exists, and usually also at a flat
`skills/<skill>`. The flat link is skipped when the skill has the same name as
its app (the flat path is the namespaced directory itself), when the name is
reserved (`_RESERVED_SKILL_DIRS`, i.e. `auto`), and when a real directory of that
name already exists; an existing flat link is repointed, so when two apps ship a
same-named skill it resolves to the one registered last. A `skill://` mapping of
an app skill therefore names the namespaced path, one skill or `<app>/*/SKILL.md`
for all of them, as `src/kiro_crew/docs/agent-spec-fields.md` (Resources)
documents. The catalog lists each skill once, under whichever link its walk reached
first; `_alias_selected` in `skill_runtime/catalog.py` still selects a row listed
under its flat link when the namespaced link one level under the mapping's literal
prefix resolves to the same target. The exact read served while the catalog is
`building` (`skill_runtime/search.py`) and the dashboard's "used by" annotation
(`_shared_skill_listing.py`) and a Bot's comes-with and added skill bands
(`mate_capabilities.worker_summary`) apply the same rule through `_alias_matches`, for a
path inside the skills roots only. Each link is a
symlink on POSIX and a **directory junction** on Windows, via
`platform_compat.symlink_or_junction`.

The mechanism is load-bearing, not an implementation detail: a Windows symlink
needs `SeCreateSymbolicLinkPrivilege`, which a standard (non-elevated,
non-Developer-Mode) account does **not** hold. Raw `os.symlink` there raises
`WinError 1314`, and because registration only logs a warning per skill, every app
on an ordinary Windows install registered **zero** skills — silently. A junction
needs no privilege and is transparent to every operation performed on the result
(`is_dir`, `resolve`, reading files through it, and the `_iter_skill_files` walk
that indexes app skills through their trusted-provider root).

**Consequence for every link test in this subsystem:** a junction reports
`is_symlink() is False`, so link-ness must be asked with
`platform_compat.is_link_or_junction` and removal done with
`platform_compat.unlink_link_or_junction`. Two failure modes follow from getting this
wrong, and both are Windows-only and silent:

- `is_symlink()` on re-registration classifies our own junction as a real
  directory and hands it to `shutil.rmtree`, which **refuses any directory link**
  — breaking every re-registration.
- `is_symlink()` in the `_deregister_skills` sweep and the `reconcile_app_skills`
  stale-link sweep finds zero links, so the **flat** link (which lives in the
  skills root, outside the namespaced directory the `rmtree` removes) leaks: the
  skills root keeps advertising a skill whose app is deregistered, and the link
  dangles once the app is uninstalled.

`_copy_app_tree` is the deliberate exception — it **omits** a junction found in an
app source rather than reproducing it, since `copytree` cannot preserve one as a
link and copying through it would duplicate the target's bytes (the multi-GB-walk
failure mode) or expose a sensitive location.

A link has no directory of its own to carry a provenance dotfile, so
`_write_app_skill_links` records each link's owner in `.app-skill-links.json` in the
skills root, for tools that run without a gateway:
`{"format": 1, "links": {"<app>/<skill>": {"app": "<app>"}, "<skill>": {"app": "<app>"}}}`.
It runs after every link change in `_register_skills`, `_deregister_skills` and the
`reconcile_app_skills` stale sweep, and rebuilds the whole file from disk under one lock:
a `skills/<name>/<skill>` link counts only when `<name>` has an
install record (`apps/<name>/installed.json`), so a user's own folder of links is not an
app, and a flat link belongs to the app whose namespaced link resolves to the same target.
A write that fails with `OSError` is logged, never raised. The one read is the
writer's own byte comparison (`_holds_exactly`), which opens the name without
following a link and without blocking and reads it only when `fstat` says it is a
regular file, so a FIFO or link planted there is replaced, never waited on. When the
rebuilt body differs from the file's (or the file is not a readable regular file),
the link set changed, and `skill_live_loaders.invalidate_loaders_of`
clears the catalog of every open `SkillsLoader` of that skills root, as the loader's own
create or delete would. So an app's skills enter and leave `GET /api/skills` and the
agents' catalog with its enable, disable and uninstall, not a catalog TTL later, and
the stored snapshot a restarted gateway would serve goes with them. An unchanged body
(the boot reconcile re-linking what is already linked) writes nothing and keeps the
snapshot, so a boot pays no cold walk for it. Another process (a CLI enable) has no
loader of the gateway's to clear and converges on the catalog TTL. The file is a published view of the layout above plus the install records,
versioned so that layout can change without breaking the scripts that read it. The user-facing list of provenance markers is
`src/kiro_crew/docs/skills.md`.

Writer: `apps/bridges_skills.py::_register_skills`, `_deregister_skills`,
`reconcile_app_skills`, `_write_app_skill_links`; the catalog
clear, `skill_live_loaders.py` (each `SkillsLoader` tracks itself there). Shim:
`platform_compat.symlink_or_junction` / `is_link_or_junction` / `unlink_link_or_junction`.

## 6. App window entries: discovery, nested routes

An app may ship standalone HTML windows (a separate Vite bundle loaded by a shell
window rather than the SPA router) as
`dist/src/apps/<app>/<name>.html`. At startup the gateway enumerates them and,
from that ONE enumeration, both registers `GET /app-windows/<app>/<name>.html` and
excludes that exact path from the unauthenticated SPA-shell fallback. Registering
both from one loop makes route/exclusion drift impossible — and the exclusion is
load-bearing: the fallback answers unauthenticated GETs so the token bootstrap can
load, and a window entry left inside it would be shadowed by an unauthenticated
dashboard shell (the window would open showing a full dashboard instead of its own
UI).

Routes are built from the enumerated FILES; the request path never participates in
building a filesystem path, so there is no traversal surface.

**The `/app-windows/<app>/<name>.html` route keeps the app and window in separate
path segments, so a collision is structurally impossible.** An earlier revision
served windows FLAT at `/<app>-<name>.html`, which is ambiguous the moment either
name contains a hyphen — app `foo` + window `bar-baz` and app `foo-bar` + window
`baz` both spell `/foo-bar-baz.html`. That cost two pieces of machinery: a
collision refusal in the gateway, and a `vite.config.ts` middleware that guessed
the split by trying each hyphen position (and could resolve to the WRONG file
rather than refuse). Putting the boundary the filesystem already has back into the
URL deletes the whole class — neither piece exists any more. A duplicate check is
kept only as a cheap invariant: with distinct segments the filesystem cannot
produce two identical routes, so a hit means the convention changed under us.

Writer: `dashboard/server_runtime/static_assets.py::discover_app_window_entries`
(`APP_WINDOW_URL_PREFIX = "app-windows"`);
exclusion: `dashboard/token_auth_paths.py::register_app_window_paths`.

The dashboard service worker also declines every `/app-windows/` request. These are standalone top-level documents, not SPA routes, so a failed app-window navigation must never fall back to the cached dashboard shell. In Electron that fallback can put the full dashboard inside a frameless, non-focusable, full-display overlay with no close controls.

Full-display window hosts additionally fail closed on their own network result. Mochi and Crew Companion hide an overlay whose main-frame navigation completes with a 4xx/5xx response or fails at the transport; Crew Companion also keeps its hidden notification owner inert on either failure. The shared latch classifies completed responses, transport failures, sub-frames, and superseded navigations; each host retains its own visibility, credential, retry, and ownership policy. The corresponding reconcile loop alone may reload failed windows after a gateway probe accepts the current credential. A failed page never performs its reveal or ownership handshake, and retries stay bounded by the reconcile cadence. Writers: `website/public/sw.js`, `website/electron/app-window-error-latch.js`, `website/electron/mochi/petOverlays.js`, `website/electron/crew-companion/petOverlay.js`; executable contracts: `website/src/test/serviceWorkerSkipRules.test.ts`, `website/electron/test/app-window-error-latch.test.js`, `website/electron/mochi/test/petOverlays.test.js`, `website/electron/crew-companion/test/petOverlay.test.js`.

## 7. Enabled-app resources are reconciled at startup

Registering ONLY in the enable path would leave an app that gains
agents/skills in a later version unregistered for a user who already
enabled it — silently, because a missing resource only logs a warning.
The boot reconcile re-registers every enabled, admitted gateway-managed app at
boot, making on-disk state a function of the current manifests instead of of
install history. Idempotent: agent configs are refreshed field-wise (§3), and
skills/crons/MCP registration overwrite in place.

Boot registers each enabled app ONCE, and only after it is vetted. The one boot
pass is the executable-resource reconcile in `start_enabled_app_backends`: per
enabled app it vets governance, admission (non-builtin) and execution, revokes a
denied app's agents, skills and MCP servers and scrubs its legacy shared MCP
entries, and calls the per-app
`reconcile_enabled_app_resources(name)` (prune what a manifest upgrade dropped,
`register_app`, scrub the legacy shared MCP entries) and `reconcile_app_skills`
for an admitted one. A denied app is never registered. `start_dashboard` runs no
earlier unvetted registration pass. Pinned by
`test_dashboard_server_boot_app_registration.py`.

Writer: `apps/bridges_register.py::reconcile_enabled_app_resources`, called from
`apps/backend_runtime/startup.py::start_enabled_app_backends`.

Enablement also decides which of an app's **`kirocrew-core` tools are advertised**.
The four apps reached through that server (Issue Radar, Dev Fleet, Ops Mission
Control, and Design Tweak, which ships no wheel copy) gate every agent route on
`is_app_enabled` (a 403
from `POST /api/app-tools/call`, which all four apps' declared tools go through,
named `app_not_enabled`), and `tools/list` emits a tool's
descriptor only
while the same `installed.json` read says the app is enabled; a read fault lists
rather than hides. The contract, the tool-to-app map and why the listing reads the
tri-state `app_enabled_state` are in
[mcp](../../architecture/mcp.md#an-apps-tools-follow-the-apps-enablement).

### 7.1 A hung startup lifecycle hook is bounded at the dispatch boundary

`LifecycleDispatcher` invokes startup hooks **serially** in lexicographic app-name
order, so one hook that never returns would stall the whole loop and keep the
gateway from ever reaching readiness. An awaited startup coroutine is therefore
bounded by a per-hook deadline (`lifecycle._HOOK_TIMEOUT_SEC`, 30s). The task
is registered in the dispatcher-owned map keyed by app immediately when it is
created, before the dispatcher first awaits it, so parent cancellation cannot
orphan live work during the pre-deadline window. A completion observer retrieves
its result and removes proven-terminal ownership. On deadline expiry the same
owned task remains tracked while startup continues; the dispatcher does not wait
indefinitely for it to settle and does not cancel it. Cancelling an asyncio task
awaiting `asyncio.to_thread` makes the wrapper terminal while its worker thread
still executes app code, so any observed child cancellation records a
process-lifetime residual marker before releasing the task reference. The timeout
is treated as a hook failure (the app is marked degraded and the event is
SEL-recorded with `outcome="timeout"`), and startup **continues with the remaining
apps**. The deadline is a safety net against a hang, not a performance budget,
which is why it is generous.

The per-app ownership is also a teardown contract. Dashboard disable, local or
registry install, update, uninstall, and registry replacement perform a bounded
ownership preflight and return a retryable refusal without mutating app state when
retained startup execution cannot be proven stopped. Trust withdrawal also remains
bounded, but if the hook continues executing, teardown fails and revocation leaves
the trust grant in place for a retry rather than claiming the app stopped while its
code remains live. In that failure case an app-declared `on_shutdown` is skipped:
it is unbounded third-party code and must not overlap the still-running startup
hook against partially initialized state.

Normal recovery is to retry after retained startup execution exits. If a startup
hook is permanently wedged, `kirocrew app disable <name>` performs runtime
teardown when it reaches the running Gateway through its owner-only Unix socket;
a retained hook can still make that live request return the retryable refusal
above. If the CLI cannot reach that socket, it only records `enabled=false` for
the next Gateway start. In that file-only case the operator must **stop the
Gateway completely** before running the command, then restart it: the disabled
app is skipped on startup, allowing the operator to repair or remove it without
re-entering the wedged hook.

Graceful gateway shutdown sweeps retained startup ownership for **every enabled
app**, including apps with no `on_shutdown` declaration. All ownership checks
start concurrently and are non-blocking: ownership that is already terminal
permits that app's shutdown hook, while active or residual startup work skips only
the affected hook fail-closed. The sweep consumes none of the gateway's remaining
10-second cooperative shutdown window, preserving time for unaffected app hooks
after the existing bounded slot-history save; the service manager's separate
10-second signal margin is not hook-execution time. An app's `on_shutdown` is
invoked in reverse lexicographic order only after that app's startup ownership
settled; otherwise the hook is skipped rather than running concurrently against
partially initialized state. Once an `on_shutdown` hook is invoked, it is
intentionally not detached at the deadline: the task still owns its `AppContext`
capabilities, so teardown awaits it to completion. The startup deadline governs
**async hooks only**: a synchronous hook returns before the
`asyncio.iscoroutine` check and runs to completion outside the timeout; a
successful async startup hook that returns within the deadline is unaffected.

Writer: `apps/lifecycle.py::LifecycleDispatcher._invoke`.

### 7.2 The gateway Application is granted per manifest, identically on both context paths

`AppContext.http_app` carries the gateway's own aiohttp `Application` for an app
whose background work must be anchored on it — a poller reading the same dashboard
state the app's request handlers read, and stashing its running service where those
handlers resolve it. It is populated for an app that declares a `routes` hook and
`None` for every other app. That gate is the grant's whole justification rather
than a policy knob: a routes-declaring app is dispatched the real `web.Request`, so
`request.app` is already the same object, while an app with lifecycle hooks and no
routes has no request path and would be gaining reach.

Two builders construct app contexts — `apps/hooks_integration.py::_build_app_context_from_info`
for enable and boot, `apps/lifecycle.py::LifecycleDispatcher._build_context` for
disable and gateway shutdown — and both resolve the grant through the single
predicate `apps/context.py::manifest_declares_routes`. The sharing is load-bearing, not
tidiness: a startup context that carried the Application while the shutdown context
did not would let an app start background work it can never be asked to stop, since
its `on_shutdown` would read `None` and return as though there were nothing to do,
and nothing re-supplies the handle afterwards (the cached shutdown entry is a
callable, not a context).

One predicate is not sufficient on its own, because the two builders do not read
the same manifest: a teardown is handed the CURRENT on-disk record, which the app
writes. So `_build_context` takes a required `phase`, records the answer at
`startup` (`apps/module_loader.py::cache_http_app_grant`, generation tagged and
cleared with the shutdown callable) and reuses it at `shutdown`. An app that drops
its `routes` hook while keeping `on_shutdown` therefore still receives the
Application at teardown instead of the `None` the app-kit guidance tells it to
early-return on, and one that adds `routes` after an enable that had none does not
gain the object at teardown. With no record from the current load generation the
manifest is read as before, so the fallback is the pre-existing behaviour rather
than a withheld handle.

Writers: `apps/context.py::manifest_declares_routes`,
`apps/module_loader.py::cache_http_app_grant`,
`apps/hooks_integration.py::_build_app_context_from_info`,
`apps/lifecycle.py::LifecycleDispatcher._build_context`.

After the hook sweep, graceful shutdown stops the backend **processes this
gateway spawned** (`apps/hooks_integration.py::on_gateway_shutdown` →
`stop_app_backend`). Spawned backends are gateway children: without this stop
they reparent to PID 1 when the gateway exits and keep listening on their
ports, and the startup stale-reap only recovers them at the **next** boot.
A backend is spawned with `start_new_session=True`, so it **leads its own process
group** and that group outlives it. A SIGKILLed gateway can therefore leave the
recorded leader dead while a worker or build child keeps the app's port bound, and
the leader pid is the only thing the pidfile names. The stale-reap handles both
shapes: a leader still alive is torn down through its group
(`kill_process_tree_pinned` resolves it via `getpgid`), while a leader already
**dead** is not simply dropped — its pgid is recoverable from the session-leader
contract (`pgid == leader pid`) and the group's members are reaped through
`session_pid.signal_orphaned_spawn_group`. That path never signals the group
NUMBER, which the kernel may have reissued to an unrelated session leader; it
lists the group's live members, keeps only those whose environment carries the
spawn's own `KIROCREW_SPAWN_INSTANCE` token (minted per spawn and persisted in the
pidfile row beside `(pid, start_time)`), and signals each one pinned to its own pid
plus start instant. No vouching member means no signal, and the vouch reads
`/proc/<pid>/environ`, so off Linux nothing is signalled at all. Nothing else
recovers those survivors either: the periodic orphan sweep identifies an agent
runtime, an MCP entrypoint, a gatewayd, a browser daemon or a **test-runner**
argv, and an app backend's worker is none of those — so off Linux such a group is
neither reaped nor reported, and the decline log line is its only record. That is
the deliberate trade against signalling a stranger's tree, and the operator's
recourse is to kill the process holding the port by hand. Without
this the next generation spawns onto a port an orphan still owns and the app's
routes answer 502.

The pidfile row is that orphan's **only** handle, so retention is decided from a
census taken at DECISION time. `signal_orphaned_spawn_group` reports the live members
it VOUCHED separately from the subset a signal actually reached, and the reap trusts
neither as the membership: the signalled set is incomplete, because a signal can fail
on one member and land on another (`pidfd_open` answering EMFILE, or EPERM), and the
OPENING census is stale, because a backend whose SIGTERM handler forks a replacement
into the same session group (a supervisor/worker server does) produces a live member that
snapshot could not contain. So the kill pass runs unconditionally — it is also the
fresh reading — with its `expected` restricting the SIGNAL to the members the first
pass vouched, so a post-census newcomer is observed but never signalled: it owes no
grace, and it is indistinguishable from a fresh occupant of a recycled group number.
An empty census is not evidence of an empty group either: every read the vouch makes
is fail-OPEN (the `/proc` scan, each `stat` and each `environ` read all swallow
`OSError`), so fd exhaustion silently yields an empty census rather than an error. The
row is therefore dropped only once absence is confirmed POSITIVELY — no live member in
the final reading AND `pgroup_exists` answering False, which it does on ESRCH alone and
never for a group it merely cannot read or signal. Being wrong that way costs one
retained pidfile row, which the app's next successful spawn replaces; being wrong the
other way costs a port held forever by a process nothing names. The two declines
detected before any census (no instance token, a host that cannot read the vouch) still
drop the row, since neither changes between starts.

That retention is real but **bounded by the spawn path**: `start_enabled_app_backends`
reaps and then spawns every enabled app, and `_record_app_pid` re-records the row
under the same app name, so a retained handle survives to a later start only while
the app stays down — disabled, failing to spawn, or not restarted. A start that
reaped only groups logs its own summary line, because the count the reap RETURNS is
leaders terminated and would otherwise be zero with nothing said.
Ordering is deliberate — hooks first, so an app's `on_shutdown` still has its
own backend alive. Stop targets come from the runtime tracking table
(`apps/backend_runtime/tracking.py::spawned_backend_names`), never from persisted `enabled`
metadata: the metadata filter is wrong in both directions (it would signal an
**adopted** externally-managed backend, whose contract is to survive gateway
exit and be re-adopted on the next start, and it would miss a still-running
child whose app was disabled cross-process, metadata-only). Driving the sweep
from the tracking table also keeps `stop_app_backend`'s pidfile-record erasure
away from apps with nothing running, so a retained prior-generation orphan
record stays recoverable by the stale-reap. The stops are offloaded to the
subprocess executor and run **concurrently under one shared deadline**
(`_BACKEND_STOP_BUDGET_SECS`, kept under the gateway's 10-second cooperative
shutdown budget): a serial sweep would multiply the per-app SIGTERM grace by
the number of apps, and the supervisor's force-exit would orphan every backend
the sweep had not reached. The sweep runs in a `finally` around hook dispatch,
so a wedged or failing `on_shutdown` hook (dispatch awaits an invoked hook to
completion) cannot skip it — the shutdown deadline's cancellation still reaches
the sweep on its way out. The stop futures are shielded from the deadline: the
executor is shared with the rest of shutdown, so a stop can still be queued
when the budget fires, and cancelling it then would mean that backend is never
signalled at all — instead the sweep returns and the stops finish in the
background. The sweep is not gated on the lifecycle dispatcher being
initialized, and one app's failing stop does not skip the rest.

The sweep is a dashboard cleanup hook, and the web server runs its cleanup hooks
only after its in-flight requests drain (aiohttp waits up to 60 seconds). A
request that outlives the gateway's graceful budget, such as an open `/api/logs`
stream, lets that budget cut the shutdown before any cleanup hook runs. So the
gateway's exit path asks again before its hard exit:
`hooks_integration.stop_spawned_backends_at_exit` runs the same sweep, which finds
nothing to stop when the cleanup hook already ran. Without it, a timed-out
shutdown left every spawned backend and its sandbox wrapper running under PID 1,
still holding its port. A stop drops the backend's tracking and pidfile records
before it signals, then waits up to 5 seconds before its SIGKILL escalation, so a
stop the hard exit cuts short leaves a backend nothing records. Every stop either
sweep hands to a worker is kept in `hooks_integration._unfinished_stops` until it
returns, and the exit pass waits, under the sweep's 6-second budget, for two
kinds together: each stop the cleanup hook started that is already running, and a
fresh stop for each backend still tracked, each on its own worker instead of a
slot in the shared subprocess pool, so every SIGTERM goes out at once. A
cleanup-hook stop still queued is cancelled first; it has not dropped its records,
so its backend is among the tracked ones.

**Every exit that signals a spawned backend reaches its whole tree, root alive or
not.** A backend launcher is free to fork its real server and return -- the
reported shape is a Python launcher that starts a Node process and exits 0 -- and
the tree it leaves is the gateway's to end at three exits: the startup-survival
failure branch (the launcher died inside the bind window, before any `AppProcess`
or pidfile row existed), the retired-spawn branch, and `stop_app_backend`
(disable, uninstall, repair/update, ceiling revocation, gateway shutdown) -- for a
root that is still alive AND for a tracked root that exited after startup while
the server it forked kept serving, which the live-root group signal cannot reach;
the health supervisor's restart drains that same dead root's tree before it spawns
the replacement, so a second server never comes up beside the one the launcher
left holding the app's files.
POSIX reaches a live root's tree through the process group the leader led, and
that path is unchanged; an exited root's tree cannot use `kill_process_tree`
(`getpgid` raises for a reaped leader), so both dead-root exits take the
stale-reap's route -- members vouched by the spawn's `KIROCREW_SPAWN_INSTANCE`,
which `AppProcess.spawn_instance` carries beside `pid_start_time`, signalled
pinned to their own identity, then an unconditional SIGKILL pass after
`_REAP_SIGTERM_GRACE` that is also the FINAL census (the opening one cannot
contain a replacement the SIGTERM handler forked into the group), with the
conclusion read off that final reading plus `pgroup_exists`, never off an empty
census; nothing is signalled off Linux where the vouch cannot be read. The drain
reports what may be concluded -- gone, a positive survivor, or nothing -- and
`stop_app_backend` under a withdrawn ceiling (`_retry_if_serving`) refuses and
restores tracking on a positive survivor, settles an inconclusive drain by the same
port probe the live-root branch uses, and tolerates a survivor on an ordinary stop
exactly as that branch does. Windows has no group: `taskkill /T /PID
<root>` walks FROM the root and reaches nothing once the root has exited, which is
how the surviving server became unmanaged. So the spawn reads the root's creation
identity (`_proc_start_time`) BEFORE the survival check, while the `Popen` still
pins the process object, and every Windows exit drains through
`platform_compat.kill_process_tree_pinned(root_pid, start_time, ...)` -- the
exact-handle drain from `platform-compat.md` §"Windows session-tree teardown",
keyed on the identity `AppProcess.pid_start_time` records, set before the record
is published so a stop racing the spawn drains it too -- instead of the
numeric `taskkill`. That drain walks parent PIDs from the pinned root, so it
cannot reach a process whose own parent exited first, and a source install
always has one: a venv's `Scripts\python.exe` is a redirector that runs the base
interpreter as its child, so the server a launcher starts hangs off that child,
gone with the launcher. So the backend is created `CREATE_SUSPENDED`, and
`termination._own_spawned_tree` pins its root (`pin_windows_process_tree`), puts
it in a Job that sets no ceiling (`assign_windows_tree_job`; `BREAKAWAY_OK` only,
never `KILL_ON_JOB_CLOSE`) and resumes it; the drain ends that Job once it
completes, as for an ACP session. Without an identity, a pin or a Job the backend
runs as before, on the drain alone; a root that cannot be resumed is killed and
the spawn fails. The pin holds one of the 64 Windows cleanup roots
(`_WINDOWS_CLEANUP_ROOT_LIMIT`) that ACP session starts also draw on, from the
spawn until a pinned drain of that identity retires it (a stop, the health
supervisor's restart, a start that replaces the exited record, a failed spawn);
a path that dropped the record without
that drain would keep the slot until the gateway restarts. At capacity the pin
is refused and the backend runs on the drain alone. Regression:
`test/test_app_backend_spawn_tree_job.py`. The live stops fall back to the
numeric `taskkill` when the pinned path declines (no recorded identity, identity
unpinnable, cleanup capacity refused, drain raised), so a stop is never weaker
than it was; the failure branch does not, because the root that fallback would
walk from is the exited one -- a refusal there is logged and the tree is left to the cleanup registry's
maintenance, exactly as the stale-reap treats one. Adopted records (`proc is
None`) have no spawned root and are never tree-drained. Out of scope, settled by
the design that landed the drain: a descendant that `setsid`s out of the POSIX
group, and a kill-on-close Job Object.

**A stop's SIGKILL is audited as what the kill call did.** When a live root
outlasts the 5-second SIGTERM wait, `stop_app_backend` calls
`platform_compat.kill_process_tree(root, SIGKILL)` and writes its
`app_backend_stop` row as soon as that call returns or raises, before any later
wait: `sigkill_escalation` when it returned, `sigkill_root_gone` on
`ProcessLookupError` (the root exited between the wait and the kill), and
`sigkill_failed` with the error text on any other `OSError`, such as an
access-denied refusal or a timed-out `taskkill`. After either of the first two
the stop goes on as one whose root ended. A failed kill is then judged by
whether the root exits within one second, because `taskkill /T` can end the
root and still fail on one descendant, and a timed-out call may already have
landed:

- **The root is still running.** A WARNING says the kill was refused and the
  backend may still be running, no `Stopped app` line is logged, and the stop
  returns False.
- **The root exited.** A WARNING says it exited after a SIGKILL that reported an
  error, and `_drain_exited_root_tree` drains what it left. An ordinary stop logs
  a positive survivor and reports the stop as done either way. The ceiling stop
  (next paragraph) refuses on a positive survivor (`rejected_descendant_serving`)
  and otherwise, as after any live-root stop it makes, refuses while the port
  still answers its health path.

After a failed kill only the ceiling stop gets its tracking record back: the
stop the health watch makes when the app's trust ceiling is closed
(`apps/backend_runtime/supervision.py`, the one caller passing
`_retry_if_serving`), while its backend may still be running and the next sweep
retries it. Every other stop (disable, trust withdrawal, uninstall, update and
gateway shutdown among them) still drops the record, because that pop ends the
health watch (§17): a kept record would let the watch re-register the app's MCP
servers, and the next start would hand the surviving process back as the app's
backend. For those stops the `sigkill_failed` row and the warning are what show
a backend survived, with the port re-check that disable, trust withdrawal and
uninstall run. Both points were settled by the maintainer decision on #42377.

Writers: `apps/backend_runtime/termination.py` (`_drain_exited_root_tree`,
`_signal_backend_tree`, `stop_app_backend`, `_terminate_retired_spawn`),
`apps/backend.py::_start_app_backend_body` (identity capture),
`apps/backend_runtime/tracking.py` (`AppProcess.spawn_instance`),
`apps/backend_runtime/restart.py::_restart_exited_backend`. Pinned by
`test/test_app_backend_launcher_tree_drain.py`.

The routes' async `app_lifecycle_lock` serializes route handlers only and does
not imply exclusive backend-lifecycle ownership; any new lifecycle path must
advance the generation through the public `start_app_backend` or
`stop_app_backend` entry points, which take `_health_reconcile_lock` and `_lock`
and call `_advance_lifecycle_locked`, never by mutating `_processes` directly. The one
other writer is `restart._keep_down`: it records a refusal that cannot clear as a STOP
under the same two locks, only while the generation is still the one it judged, and
touches no record.

### 7.3 An install registers and starts nothing for a disabled record

`register_app` never consults `enabled`, so whether an install publishes an app's
agents, skills, MCP servers and crons and starts its backend is decided by the
caller, from the live record. `apps/routes_lifecycle._app_may_run_after_install`
is that read, for a fresh install and an update alike: True only when the record
is enabled and not waiting for session-approval consent. `install_app` writes a
new record disabled, so a fresh managed install from the registry route, its SSE
stream or the local-path route registers nothing and starts no backend; its
`registration` is empty and `GET /api/apps` shows it disabled with no files in the
agents directory. The resources arrive at the guarded `enable_app` transition
(`routes_enable.handle_enable_app`, `kirocrew app enable`), which the detail
page's Enable button calls after the install. A record that is enabled after the
install (an update of an enabled app, a self-managed record
`register_external_app` writes enabled) registers and starts as before. The
file-only `kirocrew app install` follows the same rule and prints the enable
hint. Registry default installs (§15.1) read
`_app_may_enable_after_install` instead, which answers only "may this be enabled
without the user" (a record exists and no consent is pending), and then take the
same `enable_app` transition before registering.

Writers: `apps/routes_lifecycle.py` (`_app_may_run_after_install`,
`_app_may_enable_after_install`), `apps/routes_registry.py`,
`apps/routes_install.py::handle_install_app`, `apps/default_installs.py`,
`cli_commands_app.py`. Pinned by
`test/test_apps_install_registers_nothing_disabled.py`.

## 8. An app's EventBus only exists with a real broadcast function

`build_app_context` returns `events=None` when `broadcast_fn` is None, and
`EventBus.publish` is then never reached — so **every app event becomes a silent
no-op**. The gateway's broadcaster is named `broadcast_ws`, so a lookup of
`state.broadcast` passes None and disables app events with no error anywhere. Both halves are pinned by tests; a new host
surface that constructs an app context MUST pass a real broadcaster.

Writer: `apps/lifecycle.py`; consumer: an app's `publish`/`_broadcast`.

## 8a. `ctx.crewmate` proposes; only the owner's press creates

`build_app_context` builds `ctx.crewmate` (`apps/crewmate_sdk.py::CrewmateSDK`) only when `crewmate_sdk.PREVIEW_ENABLED` is on (off until the owner view below ships), the manifest's `permissions.proposeCrewmate` is literally `true` and the builder passed the gateway's Application as `crewmate_host`. Both builders pass it (`hooks_integration._build_app_context_from_info`, `LifecycleDispatcher._build_context`), whatever the app's `routes` hook says, because the SDK never hands the Application to the app.

`propose(bundle)` runs `crewmate_bundle.crewmate_import_params`, which fails closed on an unknown key in the bundle, `crewmate`, `agent`, `goals`, `rules`, `sender` or `avatar`, another format, a newer `formatVersion`, a grant, a `user:` or non-`builtin:` dashboard id, a bundled skill or `script` cron without its files (an app hands none), an avatar it does not carry, and any `agent.json` MCP server or skill (rfc-crewmate-share.md §5.7). Rules, crons, skill references and `avatarTraits` are imported; key results and a dashboard this build does not ship are listed in `not_imported`. `handlers/change_cards.py::propose_app_card` then stores one `crewmate.import` card under `slot_key` `app:<name>` with an empty `session_key`, and writes nothing else. `propose_for_caller` refuses that kind and any `app:` key from a chat caller, and `list_kinds` leaves the kind out, so no agent can raise it. The card's plan opens as `crewmate.create`'s: `POST /api/agents` with `approval_mode: "normal"`, then the long-term goal, then the rules, a shipped builtin dashboard and each message cron, created paused. It shares that kind's evidence, member-id-checked Undo and state reads through `CREWMATE_CREATING_KINDS`. The app token cannot run a plan step: `change_card_middleware` refuses it on every hooked route. Once a view shows the card, the owner edits its name before the press, as on every import card: the kind marks `name` editable and the card draws a name field in place of its Name row while it is pending or failed.

Not built yet: the owner-facing view that lists `app:` cards (they are stored but no chat slot shows them), cancelling them when the app is disabled, re-consent when an update adds the permission, and a provenance stamp on the crew record.

Writers: `apps/context.py::build_app_context`, `apps/crewmate_sdk.py`, `dashboard/handlers/change_cards.py::propose_app_card`. Pinned by `test/test_change_card_crewmate_import.py`.

## 9. Desktop-shell (Electron main-process) code is a first-party-only exception

App Kit apps are **renderer + backend** only. Mochi's `website/electron/mochi/`
(pet overlay windows, panel/settings windows, global-shortcut registration,
multi-instance) runs in the Electron **main process** — a deliberate first-party
exception because Mochi is a first-party desktop pet whose windows the shell must
own. It is **not** a precedent that a third-party (or non-desktop) builtin may
ship main-process code; those stay renderer+backend. See
`docs/system-specs/modules/mochi.md` § Deliberate divergences.

The exception is closing, not open. An app that needs a desktop window or a global
shortcut declares it in its manifest `desktop` block and the shell's generic window
host serves it (§35); no new app code enters the main process.
`website/electron/mochi/` and `website/electron/crew-companion/` remain until each app
moves onto that seam, and `website/electron/test/app-window-host-independence.test.js`
holds them to rows that only shrink.

Relatedly, Mochi's vendored `ChatPanel`/`panelBridge` are a **deliberately owned
fork**, not a convergence-pending copy of the dashboard's `ChatEmbed` — an
approval-flow or widget-protocol change in the dashboard chat must be ported to
Mochi's panel too. Do not replace `ChatPanel` with `ChatEmbed` in an upstream
sync.

## 10. Teardown order is a precondition chain, not a cleanup list

Uninstall is irreversible, so the whole sequence runs inside the per-app
lifecycle lock and the one step that can safely refuse runs FIRST:

1. **Cron cleanup** (every app). Owned jobs are removed in one atomic
   transaction. `resources` does not gate this step: that field is app-written
   metadata, so gating teardown on it would hand a trusted app a switch for its
   own cleanup, and it would not describe ownership even if it were trustworthy —
   an `app:<name>` job is persisted in the GATEWAY's cron store and fired by the
   gateway's own `CronService`, which applies no app-admission check at fire time.
   A contended store aborts the uninstall with a retryable 409 having changed
   nothing, and so does an unexpected write failure: the removal reports that
   rather than answering with the `0` that also means "this app owned nothing",
   and the rows cannot be re-counted to tell the two apart because a failing save
   leaves them filtered out of the in-memory job list until a reload. This must
   precede everything else: past this point
   deregistration drops the per-app cron manifest and the final step deletes the
   app directory, so still-enabled owned jobs become permanent orphans that the
   scheduler keeps firing with nothing left that knows they belong to a removed
   app. "Durably disable the jobs instead" is not a fallback, because disabling
   is itself a store mutation needing the very lock that is contended.
2. `onUninstall` script, reached only once cron cleanup succeeded, so a
   non-idempotent teardown never runs on an uninstall that will be retried.
3. In-process teardown (every app), then backend stop (every app), then resource
   deregistration (gateway-managed only). The in-process half is the one disable
   reaches through `teardown_app_runtime`, run by
   `teardown.stop_app_hooks_for_uninstall`: the app's disable hook is told, its
   `backend.hooks` routes leave the route registry (so they answer 404 once the
   uninstall returns, not at the hook reconciler's next tick), its `on_shutdown`
   runs from the manifest the hooks were LOADED from and only when one is retained,
   and its job runs, SDK entry, hook health and loaded-hook record are dropped. A
   failed `on_shutdown` or incomplete job or cron cleanup is reported in both
   `warnings` and the uninstall log; none of it aborts the uninstall.
   The stop is ungated for the same reason as step 1, and the port recorded for
   the app is observed after it. The stop signals the backend's process group but
   waits only on the root it spawned, and a sandboxed backend's root is the
   sandbox wrapper, which exits before the server inside it closes its socket, so
   `teardown.stop_backend_and_observe` (shared with disable and trust
   withdrawal) re-probes a still-listening port for a short bounded grace and
   only a port still listening at the end of it counts. A re-probe that stops
   seeing the listener ends the grace only once `teardown.port_released` confirms
   the port is free (a refused connect, or a completed port->PID lookup with no
   LISTEN socket), because the probe also reads a connect timeout, which a
   listener with a full backlog produces, as "not listening". Such a port is REPORTED,
   and on trust withdrawal it is a failure that refuses, because the stop's own
   boolean answers `False` both for "there was nothing to stop" and for
   "something is running that I did not stop", and `True` only for
   "the process I was tracking is gone", which is silent about a worker the app
   spawned for itself. When the gateway held no recorded port and the installed
   manifest declares a backend, the stop is reported as "could not verify ...
   stopped" instead: the probe had only the declared port to go on, and an
   untracked listener cannot be ruled out. The report reaches both `warnings` and
   the uninstall log, whose consumers are disjoint. Unlike steps 1 and 2 this one
   does not abort: the
   non-idempotent `onUninstall` has already run by here, so refusing would strand
   a half-removed app, and an app that cannot be uninstalled is a worse outcome
   than one whose port is named as still in use. Deregistration still honors
   `resources`, because an app that registered its own agents, skills and crons
   owns their lifecycle and the gateway must not delete them.
4. Dependency cleanup (see §11).
5. File removal, preserving `data/` unless the caller asked to purge. Every entry
   but `installed.json` goes first, then the record and folder. A removal that
   stops partway therefore leaves the app listed, and a retried uninstall finds
   it. On POSIX, `_rmtree_app_dir` opens the selected app folder with
   `O_DIRECTORY | O_NOFOLLOW` and verifies its device and inode. It enumerates
   and removes children through descriptor-relative `unlink` and `rmtree`
   calls. Replacing the app-root name therefore cannot redirect deletion. The
   descriptor-relative read-only handler changes and retries only parents
   beneath the opened folder. On Windows, `platform_compat.rmtree_force` clears
   a read-only entry copied from the source. `remove_with_retry` then waits out
   a file another process holds open. An app folder that is a link or junction
   is unlinked, never traversed. An install over a folder left with no record
   clears read-only entries the same way.
6. Resume pointers dropped for every conversation the app owned, on success only.
7. For a registry-sourced app, its clone under `app-sources/<registry-name>` is
   removed, on success only. The removal runs off-loop and inside the lifecycle
   lock, so a queued install cannot have the tree it just re-cloned deleted.
   `<registry-name>` is read back from the app-writable `installed.json`, so
   `app_source_dir` refuses one that `app_name_error` refuses, such as `..`,
   `../` or `.`; the removal is then skipped with a warning and the app is still
   uninstalled.

The owner-only migration cleanup route delegates to uninstall for a retired builtin
listed in `_MIGRATED_BUILTINS` or orphaned in this build. Eligibility is rechecked
under the app lifecycle lock; linked/junction app directories and shipped builtins
are refused with `not_orphaned` (HTTP 400). It keeps `data/`, purges uninstall's
generated dependency artifacts, skips the retired app's `onUninstall` script,
and removes the rest of the app tree. All other uninstall preconditions and cleanup
steps apply. Missing records and standalone successors return idempotent success.
A retired builtin listed in `_FOLDED_BUILTIN_SWITCHES` has its off state carried
into that row's core setting first, as the boot cleanup does (§ Folding a built-in
into core); a failed write refuses the removal with `io_error`.
Pointer flush failures and teardown warnings return a redacted `notice` on success;
the migration page shows it above the completion card and retains the Install from
Apps handoff. Without a notice, that handoff uses replacement navigation. Orphan
status comes from the installed-app list, not the single-app detail response.

Step 6 exists because an app's slot key is often DETERMINISTIC — one slot per object
it tracks, named after that object — and `session.py` resumes a slot's previous
kiro-cli conversation by that key. Correct while the app is installed; wrong once it
is gone, since a reinstall would open the same key and resume a transcript from the
previous installation.

Ownership is read from each conversation's own metadata line, which every save —
including the save that closes a tab — stamps with `app`. A conversation an app page's
`ChatEmbed` begins is a person's send, so its `app` is empty; the send names the
embed's app (`embed_app`) and the line written for the conversation it begins records
it, which every later save carries forward and the scan matches beside `app`. Only a
line that send writes takes it, so an embed naming an existing conversation's key does
not make it the app's, and the field authorizes nothing. A send that cannot write that
line is refused (503), and its retry, while the conversation still holds no row, begins
it and records the app. A session an app page creates (`useChatSession`, or the app's
own `POST /api/chat/slots` before it mounts `ChatPanel`) is a person's create, and the
sends that follow name no app; the scoped client's `post` adds `embed_app` to that
create, and `slot_create.py` records it on the first line the create writes, by the
same rule, so a key already on disk stays the person's. A create that cannot write that
line is refused (503). Read through
`get_metadata_status`, not `get_metadata`: the latter answers `{}` for both "no `app`"
and "could not read the record", and those are different answers. An unreadable record
is neither claimed (that would sweep up a conversation this app may not own, worse than
the pointer it leaves) nor dropped in silence — the keys are logged with a count, and
completion is not refused, because an uninstall the user asked for does not fail over
bookkeeping. It has to be a record that
outlives the tab: a closed app slot is the mainline state before an uninstall, and
both live `_ChatSlot._app` and `open_slots.json` are gone by then (the latter tracks
tabs to REOPEN, while the resume pointer deliberately survives close). The scan is
scoped to session-map keys that still hold a sid, so the index is exactly as wide as
the pointer problem.

**Known residual, and why it is left open.** An allocation that RESERVES after the
scan is not in the enumeration, so the conversation it goes on to publish keeps its
pointer. Closing that window means holding turn admission against this app's keys for
the duration of the uninstall, and the only admission gate on `SessionManager` is
`pause_turn_admission_for_update`, which sets `_closing` PROCESS-WIDE: it would refuse
turns for every app and every conversation while one app uninstalls. A per-key
admission gate is a change to the allocation boundary, not to this cleanup step. The
cost of the residual is one stale pointer on one key of an app the user has already
removed, and the next cold start under that key self-corrects once the suppression
flag is consumed — so it is stated rather than approximated by a retry loop that would
read as though the window were closed.

Who performs the write differs by path, because `SessionMap`'s rule 3 makes a
throwaway instance READ-ONLY — two instances that loaded `_data` independently do not
merge, each write being a whole-file rewrite of one snapshot:

- **In-gateway** (the uninstall route) both ENUMERATES and clears through the LIVE
  map. It clears via `SessionManager.discard_conversation`, which also tears the live
  session down, so a still-open tab of the uninstalled app cannot re-record a sid from
  the session it was holding. It enumerates via
  `SessionManager.mapped_session_keys() | session_keys()` rather than a detached read,
  for the same reason stated from the other side: the file lags the live map by
  whatever it has not flushed, so a detached enumeration can omit a key whose pointer
  already exists and the clear then leaves that pointer for a reinstall to resume
  (`session_keys()` covers an allocation still in flight). One pass: see the residual
  above for what that leaves and why the alternative is worse. It runs INSIDE
  `app_lifecycle_lock`, because a step of
  the uninstall released before the clear lands lets a concurrent reinstall be serving
  the same slot key again — and the pointer dropped is then the new installation's.
- **Gateway-less** (`kirocrew app uninstall`) writes through its own `SessionMap`
  while HOLDING `GatewayLock` across the scan and the write, and declines when it
  cannot take it. Asking whether a gateway is up cannot establish this: one starting
  between the question and the write lands in exactly the excluded case. Holding the
  lock the gateway itself takes makes the exclusion real both ways, and it is also
  what makes this path's detached READ sound — it is the one path that knows no live
  map exists. Cost: a gateway starting inside that window is refused as by any other
  holder.

  `uninstall` IS routed through a running gateway, the way `enable` and `disable`
  are, and that SUPERSEDES the earlier contract recorded here, under which it
  deliberately stayed in the CLI process and the decline was therefore an ORDINARY
  outcome. With a gateway reachable the uninstall is performed by the in-gateway
  path above, whose clear runs through the live map and so never has to decline at
  all. The decline remains reachable, and its text remains correct, on the
  platforms where delegation cannot happen: `unix_socket_urlopen` raises where
  AF_UNIX is unavailable, the lifecycle client maps that to "no gateway", and the
  CLI then takes this path while a gateway may well be running — which is why the
  file-only backend warning names RESTARTING the gateway rather than starting it.
  Two things follow, and both are part of the contract rather than
  polish. The clear returns `SessionPointerCleanup(dropped, declined, failed)` because
  `dropped == 0` is otherwise "owned nothing", "did not try", and "could not write",
  which need different messages — `failed` covers an ENOSPC or permission error on the
  write, where the pointer is still on disk and the default result would have said the
  app owned nothing. `failed` also covers a lock that could not be used at all
  (`LockFileError`: `gateway.lock` is not a regular file, or it or the home could not
  be opened, created or measured), since no gateway owns the map then and stopping
  one would not help. And the CLI prints both non-clear cases to stderr naming the
  consequence and the recovery, because the operator who can act on it is standing at
  the command that otherwise printed a success tick; they get different text because
  they need different actions — stop the gateway, versus fix the storage or lock-file
  error the log names. The recovery is re-running
  `kirocrew app uninstall <name>` with the gateway stopped, which works because the
  bookkeeping half also runs when `uninstall_app` fails with *not installed* — the
  pointers outlive the app, so that is the one failure whose cleanup is still owed.
  Every other failure leaves the app whole and must keep its pointers.

Dropping the pointer is only half of "a reinstall starts fresh". `clear_sid` stops
the NATIVE resume; the transcript stays on disk on purpose, so a cold start under the
same slot key would still have `build_session_replay` inject the removed app's history
into the next installation's first turn — the same user-visible bug through a second
channel. So both paths also set `SUPPRESS_REPLAY_FLAG` on every key they clear:

- Persisted on the session-map entry, not held in memory, because the two writers are
  different processes (the gateway-less CLI has no live manager) and because a gateway
  restart between the uninstall and the reinstall must not lose it.
- Honoured at one chokepoint, `SessionManager.consume_replay_suppression`, so the flag
  cannot be respected on one path and ignored on the other. The persisted marker is
  consumed there UNCONDITIONALLY, never as the `elif` tail of the in-memory branch: the
  in-gateway path sets both markers, so a chain that stopped at the first hit would
  leave the durable one standing and make a later cold start of the NEW installation
  start empty — a fix for stale history turned into amnesia about live history.
- One-shot: read and cleared together, matching the in-memory branch. Left set, every
  later cold start on that key — an idle-timeout expiry, a restart — would be silently
  amnesiac, which an uninstall never asked for.
- A member of `_DURABLE_FLAGS`, because `prune` deletes a sid-less entry that nothing
  holds back — and after the clear the entry is exactly that. Losing it there would
  lose it in the case the flag exists for: clear the pointer, restart the gateway,
  reinstall. The constant's "grows without bound" cost does not apply, since one-shot
  consumption makes the row collectable again at the first cold start.
- The in-gateway path additionally passes `replay=False` to `discard_conversation`.
  That is not belt-and-braces against the default: `replay=True` actively DISCARDS a
  standing suppression, so omitting the keyword is worse than neutral.

Durability is ordered, not incidental. The CLI path flushes before releasing
`GatewayLock`; the in-gateway path `await`s `sessions.aflush()` after all the clears
and BEFORE the uninstall reports success, because `clear_sid` on the loop only
schedules a debounced flush — without it the handler answers 200 while the drop is
still only in memory, and a restart inside that window brings the stale sid back with
the app already gone. Both flushes are REPORTED on failure, never raised: the files
are gone by then, so an ENOSPC there must not skip the teardown that follows it —
`invalidate_app_secret_cache`, `_unregister_notification_channels`, `forget_app_hooks`
— and a stale slot-close hook makes the removed app's leftover tabs undismissable. The
CLI path says so as `SessionPointerCleanup(failed=True)`, the route as a `uninstall_log`
line naming the pointer that did not persist; neither reports the sweep as clean.

Deliberately NOT part of step 3: deregistration also runs on **disable**, and App
Store Sync is a disable/enable pair, so clearing there would discard every
long-lived conversation's accumulated context on every sync. `clear_sid`, not
`delete` — the entry keeps its Slack linkage and the dropped value is stashed as
`discarded_sid`.

Stated cost: the index stays keyed on "still holds a sid", so a conversation whose
pointer was already dropped by something else (a provider switch, a poisoned-
conversation escalation) keeps its transcript and is not flagged. Widening to every
transcript an app owns means enumerating transcripts rather than session-map rows — a
different and much wider index, and a separate decision. The narrow answer fails
toward the pre-existing behaviour.

The lock spans the script deliberately: the script may itself be destructive, so
holding the lock across it stops a racing enable or update from starting a
backend mid-teardown. The cost is that a concurrent same-app lifecycle operation
waits up to the script timeout, which is acceptable because those operations
genuinely conflict and the lock is per-app.

Data deletion requires the dedicated literal `{"purge_data": true}`. Absence and
malformed values preserve data, and a legacy `keep_data: false` is deliberately
ignored, so no request shape can become an implicit purge. The script sees the
decision as both `KEEP_DATA` and `PURGE_DATA` in its environment.

`setup.onUpdate` parses, validates, and round-trips through `SetupConfig`, but
**no code path executes it**. Treat the field as declared-not-wired: an app whose
update correctness depends on it is broken. Work an update depends on goes in
`onEnable`, which an update of an enabled app re-runs (below), or in an idempotent
`onInstall` (a registry update re-runs it); a dispatch of `onUpdate` is a new call
site, not one added quietly.

**An update of an enabled app runs `setup.onEnable` again.** An update swaps in a
fresh copy of the app's files, which never carries `node_modules` or `.venv` (only
`data/` and `.app_secret` stay), and keeps the app enabled, so whatever
`onEnable` installed into the installed folder is gone. `onInstall` cannot put it
back: it runs in the registry clone before the copy, and not at all for a
local-path update. So every route that updates an installed app re-runs the NEW
version's `onEnable` once the app is re-registered and its backend started, the
order Enable uses, under the same app lifecycle lock: both branches of
`handle_update_app` (a local source, and a `registry:` source, which is what an
adopted record carries, so Apps > Update of an adopted app takes it too), and
`handle_registry_install` and `handle_registry_install_stream` over an installed
app (the App Store's Update and Sync). It runs only while the app may still run:
an update of a disabled app, or one that leaves the app waiting for
session-approval consent, runs no script. One runner serves Enable and these
routes (`routes_lifecycle._run_on_enable_script`), so the `onEnableTimeout` clamp,
the client-install advisory and `unsupported_platform` skip, and the credential
redaction are the same. The response carries the result as `onEnable`.
The adoption swap itself (`manager_adopt.adopt_builtin_record`) runs no script; no
wheel built-in and no tree pinned in `adoption-pins.json` declares `onEnable` today.

**A failed re-run never turns the app off.** An update must not take a working
enabled app away from its user, so unlike
Enable, which rolls back, a failed script for a server-install app leaves the app
enabled with the new files in place and its crons, agents, MCP servers and grants
as the update registered them. The update answers success, as it would without the
script, and adds `onEnableFailed`: the reason, which is the script's redacted output
(or a fixed sentence when it printed nothing). The failure is logged and reaches the
user as a bell note on the `system.apps` channel the app-update note uses
(`routes_lifecycle._note_on_enable_failed_after_update`), titled by the app's name and
linking its detail page. The next enable or update runs the script again. A
client-install app's failure stays advisory and reports nothing, as on Enable.

`setup.onEnableTimeout` and `setup.onDisableTimeout` run from 1 to
`LIFECYCLE_SCRIPT_TIMEOUT_MAX` seconds (300, the budget `onInstall` gets). Both
scripts run under the app lifecycle lock, so the cap is what bounds how long one
manifest can hold an enable or disable request and every same-app operation queued
behind it.

**Compatibility rule: every value the old bare `int()` accepted still installs,
and parses to the same `int`.** `SetupConfig.from_dict` keeps `int(raw)` unclamped
(an int, a numeric string such as `"60"`, a float truncated, `int(True)` = 1),
because `setup` is part of `AppManifest.signing_payload`: clamping there would
change the signed bytes of a manifest published with, say, `600`, and its
signature would stop verifying. Only a value `int()` raised on (a non-numeric
string, `null`, a list or object, NaN or infinity), which already made the install
fail, is recorded by `SetupConfig.from_dict` and refused with an error naming the
field: by `AppManifest.validate` on install and update, by the registry
install's pre-clone and cloned-manifest admission (`install_from_registry`,
`_clone_build_app`) so nothing is cloned, built or run by `onInstall` for it, and by
`register_external_app` before any write, since self-registration parses without
validating. The run sites read the record form `get_app` builds from
`SetupConfig.to_dict()`, which is the same canonical `int` the signature covers,
so the budget a script runs with is always one the publisher signed: `true` runs
as `int(True)`, 1 second.

The bound is applied where the script runs. The enable route and
`teardown_app_runtime` pass the value through `lifecycle_timeout_seconds`
(`clamp_lifecycle_timeout`): below 1 runs at the 30s default and above 300 runs at
300. A raw bool handed straight to the clamp runs at the default, but no record
carries one: the record holds `int(raw)`. Each clamp logs a warning naming the app, the field, the value as written
and the seconds used. It fires once per script run, not per listing, so it needs
no memory of what it already said.

The update's stop → deregister → swap → re-register → restart chain has one
terminal entry point besides the dashboard's Sync: `kirocrew app update <name>
[--source DIR]`, which is `POST /api/apps/{name}/update` sent through the
owner-only socket the way `enable`, `disable` and `uninstall` are. It is the one app
verb with NO gateway-less path. Only the gateway's process can run that chain; a
file-only `update_app` would leave a running gateway serving the old manifest over
new files — the half-updated state the route exists to prevent — and on Windows the
swap fails under the backend's open files anyway. So when the lifecycle client
reports "no gateway", the CLI changes nothing, exits 1 and points at the app's page
in the dashboard. On an AF_UNIX-less platform (native Windows) no gateway can take
the request, so the CLI does not ask: before reading any secret it exits 1, says the
verb is not available there and points at the app page's Update (or Sync) button, rather than
telling the operator to start a gateway that may well be running. The CLI
makes a given `--source` absolute (the gateway resolves paths against its own
working directory), refuses an empty one rather than reading it as the current
directory, and sends no body without the flag, so the gateway uses the app's
recorded source. The route records the directory it updated from, so a
`--source` update also moves the recorded source and later bare updates use
it. A version that newly declares `permissions.sessionApproval`
comes back disabled with a message saying so; the CLI prints it and offers no
`enable` step, since that consent is the dashboard's alone.

Writers: `apps/routes_uninstall.py::handle_uninstall_app`, `_run_lifecycle_script`,
`apps/routes_uninstall.py::_deregister_crons_with_retry`; `apps/manager_uninstall.py::uninstall_app`.

## 11. Dependencies are reference-counted, and only sole ownership is removable

`~/.kiro/crew/dependency-ledger.json` records which apps caused which capability
dependency to be resolved. Uninstall classifies each dependency the manifest
declares into one of three buckets, and the bucket alone decides what happens:

| Bucket | Condition | On uninstall |
|---|---|---|
| `removable` | in the ledger, this app is its only recorded owner | cleaned, unless the request names it in `keep_specific` |
| `shared` | in the ledger with other owners | kept; this app drops out of `installedBy` |
| `userInstalled` | absent from the ledger | never touched; the user installed it |

Classify-and-update is ONE operation under a single exclusive ledger lock. Doing
it as a read, then a decision, then a write would let two apps sharing a
dependency be uninstalled concurrently and both conclude they were the sole
owner.

A ledger that exists but cannot be read is never rewritten, so every app's
entries survive a transient read error: the install (or enable) records nothing
and reports that dependency as failed until a later install or enable records
it, and the uninstall removes no dependency and goes on. Each logs a warning. One
that does not decode, or is not an object, still reads as empty and the next
install rewrites it as an object.

A dependency type with no cleanup operation (`capability.agents`) keeps its
ledger row and only loses this app's ownership even when classified removable:
dropping the row for something nothing can uninstall would orphan the installed
package untraceably.

Client-supplied `keep_specific` ids are normalized to canonical keys before the
membership test, because a dashboard session that loaded its uninstall preview
from an older build echoes pre-rename ids back, and an unnormalized comparison
would silently delete a dependency the user explicitly chose to keep.

`GET /api/apps/{name}/uninstall/preview` is the read-only classification that
feeds the confirm dialog, and it is **additive**: a client that skips it and
POSTs straight to uninstall gets the same safe default (clean removable, keep
everything else). The route is registered by `register_app_routes` and
exercised by the dashboard client; `TestUninstallPreview` in
`test/test_apps_routes_coverage_update_uninstall.py` drives it over the router with an HTTP
test client, so removing the registration fails that test rather than
degrading silently. The frontend still treats the fetch as best-effort: on
failure the dialog renders without the dependency panel.

Dependency resolution itself is **non-blocking by design**: no capability manager
may exist (the public edition ships none), network failures are transient, and
some dependencies are optional for degraded operation. `resolve_dependencies`
returns a result the caller decides on, and the counts surface in the API
response as warnings. Missing REQUIRED `commands` and missing `optionalCommands`
are reported in separate lists precisely so "absent" stays distinguishable from
"broken".

Writers: `apps/dependency_ledger.py`, `apps/dependencies.py`;
`apps/routes_uninstall.py::handle_uninstall_preview`.

### 11.1 Python runtime dependency installation is serialized

Separately from capability resolution, `apps/backend_runtime/provisioning.py::provision_app_deps`
serializes each app's Python dependency install with `data/.kirocrew-deps.lock`.
The installer and the data-preserving uninstall path in `apps/manager_uninstall.py` both
first create that lock with `O_CREAT | O_EXCL`. Only `FileExistsError`
permits reopening the existing file, without creation or truncation flags.
Both opens retain `O_RDWR`, `O_NOFOLLOW` where supported, and the same pinned
parent directory descriptor. This avoids concurrent first-create `openat`
returning `ENOENT` on macOS before callers can reach the file lock. A lock that
vanishes before reopen is refused, not recreated. The file is never unlinked
on release; contenders acquire the same lock and reuse the completed install's
stamp instead of running pip twice.

## 12. Store visibility is a manifest flag, not a code removal

Built-in apps ship default-DISABLED. `manager._DEFAULT_ON_BUILTINS` is the single
source of truth for the exemption (empty today: `command-bar` and `projects`,
the Task Runner, are core settings now),
read by the policy tests over both the hardcoded list and the file-based
manifests, so a builtin cannot become default-on through one registration path
while the other path's test still forbids it. A default-enabled builtin is
persisted at first registration and never routes through `enable_app`, so the
governance `apps` activation allowlist is re-applied at that write: a
governance-denied app registers disabled.

`defaultEnabled` is read on FIRST registration only — every later start preserves
the user's own state — so ADDING a name to the exemption reaches new installs
alone. An install that registered the app while it was still default-off keeps
`enabled: false` through every restart, update and version bump, because the
record lives in the user's data home and a code update does not touch it. For a
builtin that replaces a host surface that is terminal rather than inconvenient:
it has no page, so it is absent from the launcher's own app list, and it is
absent from Discover unless the published catalog carries a row, which leaves a
disabled row in Library as the only trace of an app the user never heard of.

`manager.backfill_default_on_builtins()` closes that gap, invoked from
`agent.run_first_run_setup()`. It reads a SECOND set, `_DEFAULT_ON_BACKFILL`, and
the separation is load-bearing rather than bookkeeping: `_DEFAULT_ON_BUILTINS`
answers "what does a fresh install enable", while this one answers "which
promotion has not yet reached installs that predate it". Reading the first for the
second question reverses deliberate opt-outs: an app that shipped
`defaultEnabled: true` long before the allowlist existed has been enabled and
visible in the sidebar on every existing install, so a disabled record for it is a
user who found it and turned it off. A name qualifies only when a fresh install enables it AND existing installs
were never in a position to choose; a ratchet test pins both halves. The set is
empty today: the one app it promoted, `command-bar`, is the core setting
`dashboard.command_bar_enabled` now, and the boot cleanup that retires its record
reads a record still owed the promotion as on (`apps/builtin_fold.py`, see
[command-bar](command-bar.md)).

The backfill is ONE-SHOT, and the record of that is
`InstalledApp.defaultOnBackfilled`, written in the SAME atomic record write that
flips `enabled`. One document deliberately: a separate marker file has no correct
ordering, because whichever of the two writes goes first leaves a window the other
one owns — marker-last loses the record of an enable that happened, so every later
start re-applies the promotion and reverses the user's own disable forever;
marker-first can outlive a flip that failed, so the app is skipped forever and the
promotion is never delivered. Both are real failures; neither is reachable when the
flag and the state it guards land or fail together. A record created under the
promoted default is born `True`, because a first registration with `defaultEnabled`
IS the promotion being received — without that, "install, disable the app in the
same session, restart" would re-enable it, and no write ordering can fix that since
on a fresh install the record may not exist yet when first-run setup runs.
Disabling the app must survive, since it is the only thing that gives a replaced
host surface back. Both the `_builtin_owns_install` boundary (a user's own install
under the same name is never touched) and the governance activation gate are
re-applied, and a governance-denied app is deliberately left unflagged so the
promotion is still delivered if policy later permits. The activation is recorded in
the SEL, because it moves an app from inactive to active with no user request
behind it.

`hidden: true` on a builtin manifest removes it from the Discover catalog while
leaving its code and routes fully intact. It stays installable and enablable by
name from the CLI, and remains visible in the Library once enabled. **Workflows**
carries this flag; **Channels** carried it until it folded into core (§33, "Folding a
built-in into core"). **Board** is not hidden but removed: it is listed alongside
`knowledge` (promoted to a built-in surface) and `orchestrated` (merged into the
unified Chat surface) in the escalation-cleanup sweep, which deletes stale
installed-app directories so an orphaned entry cannot resurface in the store.
That sweep never follows a symlinked app directory and requires the resolved path
to stay under the apps root, so it cannot delete anything outside the tree.

Curator control over the Discover editorial layer is the registry entry's
`featured` flag, and it is honored **only** for core-registry entries. The
spotlight is the store's most persuasive install surface and its action runs
third-party setup code with gateway privileges, so an external registry cannot
flag itself into that slot: `_apply_trust_fields` strips `featured` from
external rows server-side, and `pickFeatured` additionally excludes any row
whose `provenance` (or legacy `_registry` tag) marks it external. With nothing
flagged, selection falls back to a
deterministic order (hero art, then verified publishers, then name), so the
surface is never empty and never arbitrary.

`stargazersCount` follows the same precedent, because it is a trust cue: only
the official catalog's publish step may mint it (baked at publish for
git-source entries from the GitHub API, bounded to the JS safe-integer range),
and `_apply_trust_fields` strips it entirely from external rows — an external
index self-reporting a count would render identically to a publisher-verified
one, and a false trust cue is worse than none. Client-side the count enters
through `official_catalog.inventory()` **alone**: the one projection where a
row's identity (repository) and its count come from the same catalog entry.
`annotate()` matches rows by name — a same-name seed row can pin a different
repository, so it never overlays the count — and the cache-served
`list_catalog_rows()` never carries it (the cache is agent-writable). The
count is **frozen at publish time**: it refreshes only when the catalog
republishes (each publish re-fetches; the content-digest revision changes
with it), so it is a trust-scale indicator, not a live metric. Absence means
"unknown" and renders nothing — never zero.

Writers: `apps/manager_builtins.py` (`_BUILTIN_APPS`, `_DEFAULT_ON_BUILTINS`,
`_DEFAULT_ON_BACKFILL`, `register_builtin_apps`, `backfill_default_on_builtins`),
`agent_parts/kirocrew_launcher.py::run_first_run_setup`, `apps/discovery.py::discover_builtin_apps`,
`apps/registry_pipeline/catalog.py::_apply_trust_fields`;
consumers: `website/src/pages/apps/useAppsData.ts` (`pickFeatured`),
`website/src/components/appstore/types.ts` (`isVerified`, `sourceLabel`).

## 13. An app token's WebSocket stream is scoped by its manifest, deny-by-default

`/api/ws` is the third surface an app token reaches, alongside the HTTP API and
MCP. Connecting grants no events by itself: the socket records the caller's app
identity and its `permissions.events` declarations, and every fan-out is filtered
per socket at ONE chokepoint — `DashboardState._send_ws_all` →
`_ws_client_allowed` → `dashboard/ws_event_scope.py`. Both dispatch paths
(`broadcast_ws` and the `_broadcast` `_type` translation) and the
subagent-subscriber fan-out funnel through it. An event absent from the module's
tables is DENIED, so a new event name is a silent loss of function for apps until
it is classified — `test_ws_event_scoping_frames.py` fails the build on an unclassified
broadcast name rather than letting it reach production.

Three tiers. Tier 0 (`dashboard`, `refresh`, `update_progress`, `models_changed`) carries no
sensitive payload and always delivers — and that classification is a claim about
CONTENT, so it has to be maintained: `_push_status` writes the `dashboard` frame
straight to each socket every few seconds, and its payload is deliberately
counts-and-environment only. The `cron_jobs` and `lessons` counts are nullable:
`null` means the gateway's count refresh has not succeeded yet (unknown), never
zero — app consumers must treat `null` as "no data", not `0`. The checkout's `branch`/`commit` are stripped for app
tokens (they say what the operator is working on and have no consumer outside the
owner surfaces), and so is `update_policy_file`, a path in the operator's home
directory; both doors strip them through one helper
(`ws_event_scope.strip_owner_only_status`), and the SSE stream audits each
status-frame grant as `_push_status` does. `/api/status` runs on dashboard-user
tokens and keeps the full snapshot. The live auto-approve grant (`yolo`, `yolo_expires_at` and the
rest of `status_counts.yolo_grant_fields`) joins only a dashboard user's frame; an app
socket's frame never carries it. Moving the whole frame behind a declaration was rejected:
every client needs its `version` to force a reload across a gateway upgrade, so
that would silently cut existing apps off from the upgrade signal. Tier 1 is slot-scoped: visibility follows
the slot's `SlotOrigin` and the app's `slots:*` declarations (`slots:own` is the
default, then `slots:user`, `slots:app:<name>`, `slots:all`), with `subagent:*` an
independent dimension so an app can watch subagent status without receiving chat
content. Tier 2 is global and needs an explicit declaration; notifications split
by source, so `notification` covers the app's own pushes while gateway-internal
ones (cron output, `send_message`, watchlist results) require
`notification:system` — bundling them would make one declaration a broad grant.
`lessons.changed` rides the `lessons` declaration: `{action, source, count}` for a
change to the default lesson store, never its text, and no read grant with it
([learn-cron-dashboard](learn-cron-dashboard.md)).

**An app backend subscribes the way its page does.** The gateway hands a backend
it spawns `KIROCREW_GATEWAY_ORIGIN` and `KIROCREW_PROXY_SECRET`, which is the
app's secret (kept in `member-records/app-secrets/<name>`, masked in every sandbox,
never in the app's folder; `token_auth.read_app_secret`); `POST /api/apps/<name>/token` with that value as
`X-App-Secret` returns the same app-scoped token the page uses (only while the
owner-enable marker the gateway sealed is present, see dashboard-token-auth), as
`{token, expires_in}`. `expires_in` is the seconds the token is accepted as a
`?token=` query parameter (its `exp`, the link window), the shorter of its two
windows; as the session cookie it lasts until `session_exp`. A caller that
renews by `expires_in` never presents an expired token, and one that ignores it
re-exchanges after the 401 or 403. `/api/ws`
with that token is the same scoped stream. `kirocrew_client.KiroCrewClient(app_name=...)`
does the exchange (`authenticate()`) and `create_ws()` opens that socket. There is no
second delivery channel, and an origin the gateway could not prove is omitted, so
such a backend has none. A backend that runs in the gateway process (`backend.hooks`
and no spawn) gets no secret: `await ctx.app_token()` returns that same app-scoped
token, passing `ctx.app_token` as the client's `on_auth_expired` renews it, and
`ctx.gateway_origin()` returns the origin a spawned backend gets
(`apps/gateway_origin.loopback_gateway_origin`, one rule for both).

The spawns that run an app's third-party code before its backend starts get
neither the secret nor the gateway's own credential. The `npm install` of a
`backend.entryPoint` app (`apps/backend.py`, lifecycle scripts) takes the
backend env as it is before `KIROCREW_PROXY_SECRET` and
`KIROCREW_GATEWAY_ORIGIN_PROOF` are added. That install, the `pip install -r`
of `apps/backend_runtime/provisioning.py` (source builds) and the `.venv`
interpreter probe of `apps/interpreter.py` each pass
`sandbox.app_backend_secret_mask_targets()` as `extra_hidden_dirs`, which
masks `.local_secret` and every `run/gateway-*.secret` file that exists at
spawn time and leaves `run/` itself readable.

**`SlotOrigin` is declared by the layer that knows it, never derived.**
`get_or_create_slot` cannot distinguish a person typing from a background
injection, so it leaves an undeclared non-app slot UNTAGGED (`""`) instead of
calling it USER. The request layer decides USER/APP because only it sees whether
an app token was presented; background callers pass CRON/SYSTEM explicitly. `""`
is invisible to every cross-slot scope, so a caller that forgets to declare loses
visibility rather than leaking. The origin round-trips through session metadata:
both the write (`_save_slot_to_history`) and the restore (the rehydrate paths) are
required, or every slot comes back unattributed after a restart.

**A socket's scope can only SHRINK while it stays open.** `permissions.events` is
resolved at connect, and `disable_app` rewrites the registry without closing
sockets, so every decision INTERSECTS the connect-time snapshot with the
currently declared set (`ws_event_scope.effective_allowed_events`).

**Revoking a disabled app takes TWO checks, because the own-slot default never
consults declarations.** `disable_app` flips `enabled` in `installed.json` and
leaves `app.json` intact, so a manifest-only read would report a disabled app's
declarations unchanged — hence enablement is read as part of the declared set, and
a disabled or uninstalled app declares nothing. That alone does not revoke it:
the token check (see "An app token lives only while its app is enabled" below)
refuses a disabled app's token on every NEW request and handshake, but a socket
opened before the disable stays authenticated, and `_slot_visible` grants an app its OWN
slots on the ownership check BEFORE `allowed_events` is read. Emptying the
declaration set cannot reach that branch. So the enablement flag is also exposed
as `ws_event_scope.app_events_revoked`, which the own-slot branches and the gate
consult; only then does a disabled app actually collapse to Tier 0.

The two facts come from ONE off-loop read and are cached as one entry, because a
separately-keyed enablement cache could report `enabled` for a declaration set
that was read while the app was disabled. They cannot be collapsed into the scope
set either: a disabled app and an enabled app that declares no events both present
an EMPTY set, and those must differ — the latter still sees its own slots.
Revocation therefore requires POSITIVE evidence of disablement, so an unreadable
`app.json` on a still-enabled app declares nothing but is NOT revoked; blanking a
working app's own chat over a transient filesystem error is the more costly error.

**An app token lives only while its app is enabled.** The token is HMAC-signed
with the gateway-wide key, so its signature outlives a disable or an uninstall.
`validate_token_with_app` therefore also reads the app's `installed.json`
(`apps.manager.app_token_cutoff`, the record alone, no manifest) and refuses the
token, with the same `invalid signature` reason a forged one gets, when the app is
not installed, is disabled (the record says so, or the owner's disable stands in
`apps.protected_app_state`, which an app rewriting its own record cannot clear), or
its record cannot be read, or when the token's
`iat` is not after the record's `appTokensNotBefore`. The record is read through
`jsonl_util.open_regular_nofollow` (no link, no FIFO, 256 KB cap), and a cutoff that is
not a finite float refuses every token. The record is read on every check, with
no cache, so a disable from any process (the CLI included) refuses the app's
tokens on the next request. The async auth middleware runs the check for a signed
app token in a worker thread (`validate_token_with_app_off_loop`), so the event
loop never reads the file; any other token is checked in place and reads nothing.
A name that does not match `APP_NAME_RE` refuses without a read. `_write_installed` moves that
cutoff to now on every write that leaves the app disabled and on the write that
creates the record, and never moves it back, so a token minted before a disable
or an uninstall stays dead after the app is enabled or installed again: the app
re-exchanges its secret at `POST /api/apps/<name>/token`, as it does when a token
expires. An owner disable of a record already marked off (an app can write
`enabled: false` itself) still writes the record, after revoking the host-exec
grant, so the cutoff moves then too. An app session cookie exchanged from an app
token carries that token's issue time (`app_iat`), and the cutoff judges the cookie
by it: a request whose token passed the check just before an owner's disable is
exchanged just after it, and the cookie stays as dead as that token after a
re-enable.
The record sits in the app's own directory, so this check is as strong
as `installed.json` itself and no stronger.

**The CONNECT path resolves enablement too, and refuses.** A socket a disabled
app already holds is not re-authenticated, and a connect-time
read of `app.json` alone would hand it a full snapshot from the intact manifest —
which the initial `slots` push and the log replay are then judged against before
any background refresh runs, with `app_events_revoked` reporting NOT revoked on
the cold cache. So `ws_event_scope.load_declared_events_for_connect` returns the
enablement flag with the scopes AND primes the cache, and `api_ws` closes the
socket when the app is disabled. Refusing (rather than admitting at Tier 0, which
is what an already-open socket narrows to) costs nothing at connect: there is no
in-flight streaming turn to cut, which was the reason narrowing does not close
live sockets. The read and the refusal both happen BEFORE `register_ws`, because
refusing after registration would need the cleanup scope that only exists once
registration succeeds.

**Every decision is audited, grants included.** `AUTOSDE.yaml`
(`backend-security-controls`) requires a SEL event for every permission
decision, so the gate records the grants as well as the refusals. Because a
decision is made per client per frame, both go through one deduplicated path
(`_audit_decision`, 5-minute window per app/event/reason, carrying the suppressed
count) — an un-deduplicated write per grant would be unbounded on the broadcast
path. Grants and refusals use different dedup keys so neither starves the other
out of the window, and the grant record is emitted from the `ws_event_allowed`
wrapper rather than from each `return True`, so a branch added later is covered
without having to remember to report itself.

The record covers every socket kind and every send path. A dashboard user's own
socket is gated at the same chokepoint, and its grants are recorded under the
reserved auditee `<dashboard-user>` (`ws_event_scope.DASHBOARD_USER_AUDITEE`), not
under its empty app claim. Three sends bypass the chokepoint — the initial slots
push's `yolo` field, the periodic `dashboard` status frame and the
`subscribe_logs` ring replay — so each records its grant at the send site
(`ws._audit_grant_quietly`), for both socket kinds, through the same
deduplicated path.

Four paths read the set and all four narrow: the gate, the `slots` payload
filter, the subagent-batch payload filter, and the LOG fan-out. The log path is
the odd one — `subscribe_logs` grants once and the ring handler then writes
straight to `_ws_log_subscribers` without passing the chokepoint, so the re-check
lives at the send (`handlers/updates_streams._safe_ws_send`), which also drops the
subscription. That check must stay on the event loop: the handler's `emit()` runs
on arbitrary threads, where a cold cache miss would fall back to a synchronous
manifest read.

A NARROWED or deleted manifest therefore takes effect within one refresh
interval, while a WIDENED one does not reach an open socket at all — that requires
a reconnect, so a live session can only ever hold scopes it was authenticated for.
The reload uses the same off-loop stale-while-revalidate shape as `exposeToApps`,
with one deliberate difference: a cold miss falls back to the connect snapshot
rather than to empty, because an empty fallback would withhold every event from
every app on the first broadcast after a restart. Closing the socket instead was
rejected — it would cut a streaming turn mid-flight and turn a manifest save into a
reconnect storm without giving a tighter guarantee than withholding already does.

**Cross-app visibility is mutual.** `slots:app:X` also requires X's manifest to
name the observer in `permissions.exposeToApps`, so an app cannot name a sibling
unilaterally. That list is read through a stale-while-revalidate cache because the
gate is synchronous and sits on the broadcast hot path: it never reads the disk
itself, a cold miss denies (fail-closed) and schedules an off-loop refresh, and a
stale entry serves the previous value while refreshing.

**A grant that is not a list denies.** `permissions.api`, `events`, `mcpTools` and
`exposeToApps` are list-valued; a JSON scalar is refused rather than coerced,
because iterating a string yields its characters (`"*"` → the wildcard, and
`"/api/chat"` → the prefix `"/"`, which matches every path).

**`permissions.mcpTools` scopes the app's own agents.** When it is non-empty,
`bridges_agents._register_agents` → `_enforce_declared_mcp_tools` adds every
host-managed tool the app did not declare (judged by
`permissions.check_tool_permission`) to each app agent's `managedToolPolicy.exclude`,
unioned with any exclude the agent spec authored. A host tool may be declared bare
(`memory_recall`) or in the ref form agent `tools` lists use
(`@kirocrew-core/memory_recall`); a ref whose server is a managed server counts as its
bare name. The managed-tool universe is each
managed server's unconditional declaration (`mcp_discovery_managed.managed_tool_names_for_policy`),
so a tool hidden behind a runtime enable is excluded before the enable flips. A managed
server whose declaration cannot be read has no names to exclude, so it fails closed: it
is written to `managedToolPolicy.excludeServers` instead, which the session-tool-policy
endpoint answers as an empty `include` entry for that server, so the server lists and
runs none of its tools for the agent (a declared one included) until a later
materialization reads it. Materialization reruns on gateway start (the boot resource
reconcile calls `register_app` for every enabled app), on enabling or updating the app, when
the app's backend comes up healthy and its MCP server is registered, and on
`refresh_app_agents` (an MCP reach-policy change, a health-scrub reconcile, or a
computer-use enable flip through `refresh_app_agents_if_enabled`); restarting
the gateway or re-enabling the app recovers a server withheld after a transient read failure. Each written app agent whose spec carries a derived restriction
is recorded with one bounded SEL event (`operation=app_mcp_tools_restricted`,
`source=app_agent_materialization`) naming the app, the agent, the count and first twenty
excluded tool names, and any servers withheld whole; an unrestricted app records none. Only
sessions on the app's agents are scoped: a cron with no `agent:` runs on the host default
agent unrestricted, the app's own MCP server tools and base built-ins are never excluded,
`skill_search` (the path an app agent's own skills are served through) is never derived
into the exclusion, a malformed authored `managedToolPolicy`, `exclude` or
`excludeServers` is left as written so the session gate keeps refusing it as
`policy_unreadable`, and an empty or absent list leaves the app unrestricted.

**User-session control is explicit.** App-token calls that send messages to
existing local user-owned sessions, choose generated response options, approve
or deny tool requests, or change approval modes require an enabled app whose
live manifest declares `permissions.sessionApproval: true`. The route must also
be allowed by `permissions.api`. Cron, system, remote, and other apps' sessions
are denied, and so is a member-mode session unless the manifest also declares
`permissions.memberThreads: true`: that scope widens the same grant, and
nothing else, to a Bot's pinned DM thread -- the live slot
`POST /api/members/{slug}/thread` minted, judged positively on both marks it is
born with (`slot_ownership.is_member_thread`: `mode="member"` AND a
`member-` key), USER origin, running on its own `dashboard:` session. The scope
alone grants nothing, and it is never read apart from the grant: one read
(`permissions.app_session_control_grant`, a `SessionControlGrant` of `granted`
and `member_threads`) reads the manifest once, judges consent and enablement
against it (`app_can_manage_session_approvals(..., manifest=)`) and takes the
scope from that same manifest, so a request overlapping a manifest update can
never pair the consented grant of the old manifest with the scope the new one
declares before the owner re-consents. Every app caller pays that one read
whatever session it named (`slot_ownership.read_session_control_grant`;
`session_grant` memoizes both fields, `member_thread_grant` reads the memo
synchronously), and a member-mode slot under any other key stays denied
whatever the manifest says. With it, `POST /api/chat/slots/{slot}/approve`,
`POST /api/chat/mode`, `POST /api/approvals/{id}/{action}` and a
`POST /api/chat` turn (an `[OPTIONS:]` choice is one) reach the thread through
the same session-control rule as a user session, the send's allow row naming
the scope (`permissions.sessionApproval+memberThreads|slot=member-<slug>`).
Such a turn speaks to the Bot in the owner's thread, so the consent text says
so (`session_approval_member_threads`: the app can send the owner's Bots
messages in the owner's name) and the transcript labels the row with the app
that sent it (`MessageByline`, see shared-crew "Message attribution").
It reaches no more than that: every `/api/members/*` and `/api/teams*` route
still answers an app 404, the thread's transcript stays owner-only, a resume or
`POST /v1/chat/completions` naming a member key stays refused, and an app still
never mints or holds a member slot -- `app_reserved_key_reason` stands down for
a `member-` key only when a live Bot thread holds exactly that key on a
grant route (`app_new_key_refusal(..., session_grant_route=True)`), so a send
to a member key with no live thread is the uniform 404 and creates nothing.
An app's own session does not run as a Bot either, whatever agent name the app
puts on it: crew-mode.md, "An app's session never runs as a Bot".
An app's existing access to its own slots is
unchanged. On a user-owned session a `POST /api/chat` from the app sends a
turn: a send carrying a change to the session's agent binding, persona settings,
or a harness slash command (the body's `agent` onto an agent-less slot, its
`color_theme` with `theme_consent` and `theme_consent_sha`, or a first word
`is_harness_slash_command` forwards) is refused with 403
`app_session_settings_forbidden` and an SEL denial before anything is written or
queued (`chat_handlers._deny_app_session_settings`), the same policy as the
agent route. Naming the agent the slot already runs is a
plain send. On that send the `steer` flag is ignored, so it waits behind running
sub-agents like any queued message; the gateway mints the row id; the row is
echoed to the user's open tabs; it starts no auto-title, does not count as a
user turn for titling or the refresh cadence, and the app's turn, its row and
the reply to it, is left out of the automatic title prompts and their truncated
fallback (`chat_title._titling_messages`; the user's own Regenerate title reads
every row); with `dashboard.merge_queued_messages` on, a queued app send never
merges with the user's queued words (`chat_utils._dequeue_next_message` stops a
run where the stamped actor changes); and an SSE send streams the app's own turn
only, including a recovery that same turn queues to retry it (matched by a
per-turn id the recovery carries, not by actor): the `turn_end` frame
lands before the drain or the cycle's end writes a held note, a drop notice or
the next turn's first row, the stream also stops at any user row that is not
its own gateway-minted row, and it skips `queued` placeholder rows (a
cron notification or MCP-App message queued meanwhile), while the user's tabs
keep receiving the session's rows. A queued
send that a gateway restart restores has lost its attribution, because the
restore drops the actor stamp: it drains alone, never merged with fresh words,
as a user row marked `turnProvenanceRestored`, which titling skips on a slot no
app owns, and never as a cron or sub-agent event. `test_chat_mode_security_send`
pins this, and `test_every_api_chat_body_key_is_classified` fails on a body
field nobody has classified as turn-only or settings-bearing. Mode changes
require an explicit live allowed slot and are limited to Normal, Reads and
Trust; YOLO is global rather than slot-scoped, so app tokens are refused
(``app_yolo_forbidden``) for both arming and revoking it. Consent is captured
when the user enables the app, so `update_app` disables an enabled app
whose new version widens user-session control
(`manager_records._session_control_widening`: the flag newly declared, or
`memberThreads` newly declared on a held grant; SEL operation
`session_approval_widened`, whose row names the keys actually added --
`permissions.memberThreads` when the grant was already held) and
returns `notice: "session_approval_reconsent"`; the detail page shows that notice
and the user re-enables the app after seeing the grant and, when declared, its
Bot-thread scope. Update All names each such app with a button that opens its
detail page without updating it again. `register_external_app`
does the same for self-managed apps (a registration that newly declares the flag
or the scope is written disabled, SEL caller `app_register`). App updates retain the prior
tree until the replacement and its metadata are durable, so a failed update
restores the old manifest and enabled state together. A replacement manifest
that removes the flag clears any lingering `sessionApprovalConsentPending` bit;
one that removes only the scope revokes the reach on the next live read and
leaves the consent as it stands. `test_member_thread_grant` pins the scope.

A record with no `sessionApprovalConsentPending` key is consent-pending. Every
record this host writes carries the key, so one without it comes from a host
that ignored `permissions.sessionApproval` and never had a consent moment.
`_read_installed` reads such a record as pending when the live manifest
declares the grant, so `app_can_manage_session_approvals` refuses it; that
check decides from one manifest read and one record read, and also refuses a
record it cannot read. `_write_installed` judges the record on disk, not the
caller's copy: it never turns one that is key-less or already pending into
"no consent needed" unless the write is `enable_app`'s consent write or the
live manifest is readable and does not declare the grant, so no save path (a
disable, an unreadable manifest, an early update, a stale copy written back by
a rollback) records a consent that was not given. The Bot-thread scope
follows the same rule: `enable_app`'s consent write records
`memberThreadsConsented` when the live manifest declares
`permissions.memberThreads` beside the grant. The consent is bound to the
message that was shown: the enable request carries `memberThreadsConsent`
only when the confirmed dialog named chats with the user's Bots, and `enable_app` refuses
(`session_approval_consent_required`) a consent without it while the manifest,
read once under the record lock, declares the scope, so an update that adds the
scope while the dialog is open is not covered by that click. A consented record without
that key (one written by a host that ignored the scope) reads as pending when
the live manifest declares both, so a host upgrade never lends the scope to a
consent that did not cover it. `_session_approval_consent_unrecorded` reads the
manifest even for an already-consented record, so a manifest that gains
`memberThreads` without going through an update (edited in place, for example)
leaves the app disabled at the next reconcile until the owner consents again.
After `KIROCREW_READY`, `apps/session_consent.reconcile_after_ready`
(a tracked background task started from `service_boot.run`) handles each such
record, and any record that reads both enabled and pending, under
`app_lifecycle_lock`: it re-checks the record, runs the disable route's bounded
startup-hook preflight (a hook still running defers the app to the next
start), runs `teardown_app_runtime` for an enabled app, then writes it disabled
and pending and audits `session_approval_widened` with SEL caller `app_boot`.
It rebuilds the agent spec once when it disabled anything. Nothing waits for
it, because the read-side refusal already holds; the owner re-enables through
the same consent step.

Writers of one app's `installed.json` never overlap. Each one (install, update,
external registration, enable, disable, dev mode, provenance, the builtin sync
and the consent reconcile) is decorated `@holds_app_record_locks` and calls
`hold_app_record_lock(name)` before it first reads the record, so the lock
spans its read, its checks and its replace; `_write_installed` also takes it.
`app_record_lock` is a cross-process `platform_compat.file_lock` on a sidecar,
`<data home>/app-record-locks/<name>.lock`, never on `installed.json` (replaced
via `os.replace`) nor inside the app tree (replaced by an install or uninstall; an update
replaces every entry of it but `data/` and `.app_secret`). It is
reentrant within one thread, bounded, and fails closed: a lock that cannot be
taken raises, so no writer runs unserialized. On the event-loop thread the
acquire is single-shot, as `file_lock` is everywhere.

`permissions.api` and `permissions.events` are read live as well, and an update
that adds any entry to either is held back rather than disabled. The entries the
owner has approved for each app are stored in
`member-records/app-grants/<app>.json` (`{"api": [...], "events": [...]}`,
`apps.protected_app_state`), outside the app's own tree: code in the app's
sandbox can write `apps/<name>/`, and `member-records/` is masked in every
sandbox mode. The owner's approval of an app's `ui.startup` module is kept
the same way, in `member-records/app-startup/<app>.json` (`apps.startup_modules`),
as `{version, entry, digest, files}` with per-file SHA-256 hashes. An uninstall
snapshots, forgets and on failure restores it with the approved set. An owner install
or update with no `ui.startup` forgets it in the record-writing transaction and
restores it if that transaction fails. A committed withdrawal emits SEL
`app_startup_revoke` (`completed`, with `install dropped ui.startup` or
`update dropped ui.startup`) through the approval verb's audit helper. The lifecycle
result's `message`, carried by the HTTP response and printed by the CLI, says that
startup approval was withdrawn and UI files are served without its checks. Keeping
`ui.startup` keeps the record; a failed transaction emits no completed withdrawal.
A direct edit of `app.json` never withdraws this record or bypasses serving checks. Every
enforcement point -- `token_auth._app_api_allowlist`,
`ws_event_scope._read_declared_events`, and the hook context's event bus via
`approved_manifest_permissions` -- grants only entries the live manifest
declares AND that file holds (`staged_app_grants`, which reads the manifest,
the record and the file fresh on each call). The set has its own file so that
the many `installed.json` writers (dev mode, enable/disable, provenance, the
builtin sync) structurally cannot write a stale copy of it: only the
grant-owning paths below touch it, each with one atomic write. Each of them runs
the one-time import first, so the import's lock is the only lock needed.

- **Writing the set.** `install_app` and a first `register_external_app` store
  what the manifest declares (installing is the consent moment), before the
  record. `update_app` and a re-registration store the previous set limited to
  what the new manifest still declares, so an added entry is not approved and a
  dropped one must be approved again if a later version brings it back; when
  anything is held back (`agentTools` only for a third-party app, section 30.1)
  `update_app` logs SEL `grants_widened` / `staged`
  (caller `app_update`, or `app_register` for a re-registration) and says so in
  its message, and the app stays enabled. The set only ever narrows on these
  paths, so it is written before the manifest it goes with. `update_app` writes
  it before the record (a source tree's own `approved-grants.json` is in
  `_COPY_IGNORE` and is never read), and a failed update or re-registration puts
  back the stored set exactly as it was (`_approved_grants_snapshot` /
  `_restore_approved_grants`). Uninstall removes it, so a later app under the
  name starts with nothing approved; a failed uninstall, including a removal of
  the two records that stops halfway, puts it back (uninstall holds `app_record_lock` throughout, so a
  concurrent enable or disable waits and its record is never rolled back)
  (`protected_app_state.snapshot_app` / `restore_app`). A gateway-shipped builtin
  stores what its SHIPPED manifest declares at every start (`register_builtin_apps`):
  it changes with the gateway, not through an update, and the `app.json` copy in its
  agent-writable folder grants nothing.
- **Import and backfill.** The first read in the gateway carries every app's
  set over once (`_import_app_tree_grants`): an `apps/<name>/approved-grants.json`
  from an older build is copied, a record that never stored a set
  (`approvedGrantsStored` absent) is stored as `{"approveDeclared": true}`, and a
  record that stored a set and lost the file, or whose file is unreadable or not a
  mapping, is stored with an empty list for every family (a family left out would
  approve what the manifest declares). The marker
  `.imported-from-app-tree` then closes the import: the app tree is never read
  again. The whole pass, from the marker check to the marker write, holds the
  file lock `app-grants/.importing`, so two importers (threads or processes)
  never interleave and an owner's approval is never overwritten by an importer
  that read the store before it. The same pass carries every disable from an
  older build over: a record reading `enabled: false`, or one it cannot read, gets
  `app-disabled/<app>` (`_disabled_before_upgrade`), except a built-in still owed
  its default-on promotion, which `backfill_default_on_builtins` turns on. After it, the store alone decides: a missing record approves nothing, and
  neither a file the app writes in its tree nor `approvedGrantsStored` in
  `installed.json` can widen a set. The app row shows an empty `approvedGrants` the
  owner can approve again. A set stored as `approveDeclared`, and one written before
  a grant family existed, is fixed at its first gateway read to what the manifest
  declares then (`_freeze_declared`), which is what it granted until then, so no app
  loses access on upgrade and a later write to `app.json` is held back like any
  widening. An explicit-only family (`point_grants.explicit_only_grant_families()`)
  takes nothing in that freeze: no owner was shown it before approved sets existed,
  so it waits on the app page's "Approve new permissions". A register with no
  manifest yet stores `{"awaitingManifest": true}`: nothing is approved until the
  owner's registration route sends the first manifest, which approves what it
  declares; a manifest written into the app's folder meanwhile approves nothing.
- **Approval.** The detail page lists the held-back entries under "API access"
  and "WebSocket events" (the Permissions card's labels) with a plain-words line
  for each group, and tags them "not approved" on the Permissions card. Its
  "Approve new permissions" button posts `/enable` with `grantsConsent:
  {"api": [...], "events": [...]}` naming the entries the owner was shown
  (owner-gated; any other value approves nothing). `enable_app` adds only those
  entries, and only while the live manifest still declares them, to the file;
  an entry declared after the owner looked stays held back (SEL
  `grants_approved` / `partial`). It refuses with `grants_manifest_unreadable`,
  changing nothing, while the manifest cannot be read. The button is offered
  only while the app is enabled, because the enable route would also switch a
  disabled app on; a disabled app is told to turn it on, then approve the new
  entries there. `get_app` and `list_apps` rows carry the set as
  `approvedGrants`. The approved event set is part of `hook_signature`, so
  approving events reloads the app's hooks and rebuilds its event bus; the API
  and WebSocket caches pick an approval up within their refresh interval.
  Until the owner approves, an app-token call on an `/api/` path that only a
  held-back `api` entry covers answers 403 `app_permission_not_approved`, whose
  body lists those entries as `pending_approval` and tells the app the owner's
  step: the app's page (`/apps/detail/<name>`), the "Approve new
  permissions" button, and the refresh interval. A path no declared entry
  covers answers `app_permission_not_declared`, which names the `app.json`
  change, the update and the approval (dashboard-token-auth, App-token scope
  confinement). `held_back_app_grants` supplies the entries; it reads the same
  approved set and lists nothing when none is stored.
  `get_app` is read-only, like `list_apps`.
- **Failure direction is closed.** An install without the file whose old
  manifest is unreadable gives an empty previous set on update; a stored set
  that cannot be read, or holds anything but a mapping
  (including `[]`, `false`, `null`), approves nothing; and an app directory with
  no readable record (corrupt, or mid-update between the tree swap and the new
  record) grants no entry. Grant reads also return no entry while an update is
  swapping the app tree, whether a marker directory is held across the swap or the
  swap spans the read (`staged_app_grants`, `_tree_swap_spanned`).
- **The owner's disable stands outside the tree too.** `disable_app`, and any
  record write that turns an enabled app off (a widening update or re-registration
  waiting for consent, the boot consent reconcile), first writes
  `member-records/app-disabled/<app>`. `update_app` decides "turns it off" from
  the record it read before its tree swap, which leaves no record on disk to
  compare against. While it exists every reader of
  `installed.json` (`_read_installed`, so `is_app_enabled`, `get_app` and the
  permission checks, and `app_enabled_state`) reports the app disabled whatever
  the file says (`app_enabled_state` answers unknown instead when the record cannot
  be read or, when it is a link, the sensitive-path screen refuses it), so the
  app's own code cannot turn itself back on. Only the
  owner-authenticated `enable_app` removes it, after it has run the one-time
  import itself so no importer re-records it; uninstall removes the approved set
  first and the disable only once the tree is gone, and a failed update, re-registration or uninstall puts it back as
  it was.
- **The owner's deleted cron jobs stand outside the tree too.**
  `member-records/app-crons-deleted/<app>.json` lists the manifest cron jobs the
  owner deleted, and `register_app_crons_with_service` does not create them again.
  `disable_app` and a committed uninstall remove it; the rules are under "A
  deleted job stays deleted" in `learn-cron-dashboard.md`.

`sessionApprovalConsentPending` keeps its own disable-until-consent shape: that
grant is enforced through the enabled flag on several session routes rather
than at one gate, so it is not folded into the approved set.

**A session-approval refusal names the missing part.**
`session_approval_denial_cause` (`apps/permissions.py`) is the one decision
`app_can_manage_session_approvals` grants from, and it names why a grant is not
held: `not_declared` (no `permissions.sessionApproval`), `consent_pending`,
`disabled`, or `unavailable` (nothing readable, or the record and the enabled
read disagree). Every `403 session_approval_not_granted`, from
`deny_session_approval_caller` and from the question routes' post-body recheck,
is built by `dashboard/session_approval_refusal.py`. It reads the cause again
off the event loop, after the decision, and returns it as `cause`, with `error`
saying who clears it: the developer adds
`"sessionApproval": true` and updates the app (which disables it until the owner
clicks "Enable and allow chat control"), the owner clicks "Enable and allow chat
control" or "Enable", or the app retries. A cause read that finds the grant
held words the refusal `unavailable`, so the wording never decides a refusal.

**Prefix grants are narrowed to owned resources on the cross-session routes.**
`permissions.api` is a prefix match, so the routes below are judged per resource
for an app caller (`handlers/sessions.py`, rule in `handlers/sessions_parts/app_scope.py`). The rule keys on the request's `app`
claim, so it covers an app token and also an internal-secret caller whose calling
session `token_auth` derives to an app (`_derive_internal_caller_app`: an app's
slot, cron job or subagent).

- `api_approval_resolve` applies `api_chat_slot_approve`'s rule in the same
  order. `deny_session_approval_caller` runs first, so an app-token caller
  without the `sessionApproval` grant gets the same 403
  `session_approval_not_granted` on both routes, its own slots included. That
  check admits an internal-secret caller (`request["internal_auth"]`) on
  `chat_mode` only when it presents an attested `cron:` key; on `chat_slot_approve`
  and `approval_resolve` every internal-secret caller is refused 403 like a
  non-owner. An app's cron job or subagent that does carry an attested `cron:`
  key and reaches `chat_mode` is bounded by the ownership step that follows. Then the live slots holding an undone
  future under the id are snapshotted, and `chat_handlers._app_may_send_to_slot`
  judges each one. ACP request ids are connection-scoped and recur, so the id must
  name exactly one pending request the app may control: with two or more (two of
  its own slots, or its own plus a granted user session) the route refuses rather
  than guess, and the slot route, which names the slot, decides one. The one slot
  is resolved through `state.resolve_slot_approval` with the future snapshotted
  for it as `expected_future`. That call never touches the state-level registry,
  and it fails unless the slot still holds that exact undone future, so a request
  raised under the same id during the awaited permission read, on another slot or
  on the same one, is never resolved in its place. A resolution is recorded in
  the SEL as the slot route records it (`caller="app:<name>"`,
  `tool_approval:<action>`, the id). The coordinator target
  (`?origin=coordinator`) and every state-level id answer the 404.
  `api_approvals` lists state-level approvals only, so it returns `[]` to an app.
- `api_sessions`, `api_sessions_search`, `api_session_detail`,
  `api_session_delete` and `api_sessions_summarize` admit an app only to
  transcripts for which `_app_owns_transcript` holds: the metadata line's `app`
  equals the caller, and a missing transcript or one with no recorded app
  belongs to no app. The list filters before counting. Search passes the owned
  keys into `search_sessions(keys=...)`, which drops every other session before
  ranking and the limit cap, so other sessions' hits cannot crowd the app's off
  the page; it scores within the same newest-`_SEARCH_SCAN_WINDOW` window as
  every search. `api_session_delete` also refuses when the slot its delete claim
  would pop is not the app's, so a metadata line naming the app never closes
  someone else's live tab. Summarize skips a key the app does not own exactly as
  it skips a missing one. Its only production caller is the `list_sessions` MCP
  tool with `summarize=true`, which lists every workspace session itself, so from
  an app's slot the rows the app does not own come back with their titles and no
  summary.
- `api_sessions_clear` and `api_sessions_clearable_count` act on the whole
  closed history, which no app owns, so `_app_bulk_history_refusal` refuses an
  app before either reads anything.
- The `app` marker is written by the slot save, so it holds only because an app
  cannot open a NEW slot over a transcript it does not own. `api_chat_slot_create`
  (a named create), `api_chat` (send auto-create) and the resume core
  (`resume_slot_from_history`, once no live slot answers) call
  `chat_handlers._app_claim_refused` before creating anything: a transcript the
  new slot would read or save to that exists and does not record the app
  (`_app_may_claim_transcript`) gets the same 404. A missing transcript or the
  app's own is admitted, so an app still reopens its closed sessions.

The handler's first check is unlocked, so the protected step judges ownership
again under the transcript's own lock hold (`transcript_lock_stems`), and a
same-key delete and recreate between the two cannot hand the app somebody
else's transcript. `api_session_detail` reads through `_app_owned_messages` (a lock
timeout answers 503 `session_busy`), `_delete_history_session(owner_app=...)`
re-judges before any ledger exclusion or unlink (`_AppOwnershipLost` is the same
404), and `_summarize_one(owner_app=...)` re-judges inside both the cached-summary
hold and the row read. App list rows (including the `user_only` content test),
page-scoped previews and search output metadata are read under a lock-held
ownership re-judge, with stale or lock-timed-out rows omitted before response counts.
The first check stays because it keeps a key the app has
no claim on from creating a lock sidecar.

Refusals share `_app_not_found`: one SEL `app_isolation` record and the
`slot_not_found` body a missing id or key also returns. Grants are recorded too
(`_audit_app_allow`, outcome `allowed`, same `app_isolation` source): one per key
for detail, a completed delete, summarize and an admitted slot claim, and one per
request for list and search, carrying the count of owned rows rather than one
record per row.

Not ownership-judged yet: `/api/sessions/{id}/agents` and its `/{agent_id}` and
`/stream` children (subagent results), `POST /api/sessions/restart`, and
`/api/sessions/usage` (with `usage/refresh`), `/health` and `/memory`. An app
that declares `/api/sessions/*` still reaches them as before; narrowing them is
a follow-up. The `/api/sessions/{id}/crew-log*` reads are owner-only already.
`POST /api/sessions/restart` runs behind `dashboard_owner_surface_guard`
(its module's `guard_owner_surface_routes(..., dashboard_owner_only=True)`),
which judges only a dashboard user: a dashboard session that is not the
owner's is refused 403 `owner_only`, and an app token or an internal caller
passes it unjudged.

**Every per-slot route takes one ownership decision.** `permissions.api` is a
prefix match, so an app granted `/api/chat` reaches every
`/api/chat/slots/{slot}/*` path. `slot_ownership_middleware`
(`dashboard/slot_ownership.py`), registered inner to `token_auth_middleware` and
`sel_audit_middleware` in both server chains, decides app reach for that whole
family before any handler runs. It matches any single path parameter in the slot
position (`{slot}`, `{name}`, or a spelling added later), so a new per-slot route
is owner-gated by default:

| Caller | Outcome |
|---|---|
| a dashboard session (present, empty app claim) that is the owner or an admitted Shared Crew teammate | passes; the handler's own owner and identity checks apply |
| any other dashboard session (a messaging-allowlist link) | 403 `owner_only` (`require_owner_for_dashboard_caller`); `POST /api/chat`, which names its slot in the body, asks the same gate |
| no app claim (an internal-secret call with no derived app) | passes; the handler's own owner and identity checks apply. A caller the host check does not place on the host acts only on its own slot on the project, workspace, agent, fork and close routes ([dashboard-token-auth](dashboard-token-auth.md#session-less-internal-calls-from-a-sandboxed-process)) |
| app that owns the slot (`slot._app == request["app"]`) while the slot still runs on its own session and writes its own transcript | passes. The slot's own session is `dashboard:<key>`, or, for a task-runner result tab `task-review-<token>`, the `taskrunner:<task_id>:chat:<token>` session minted for that tab (`own_session_key`) |
| app that owns the slot, but the slot is linked to another session or writes another transcript | 404 `slot_not_found`, plus an SEL `app_isolation` denial naming the route |
| any other app, including on a slot with no app scope | 404 `slot_not_found`, plus an SEL `app_isolation` denial naming the route (`slot_route <METHOD> <template>`) |
| any app, on a slot name that is not live | 404 `slot_not_found`, with no SEL row, so polling a closed tab cannot flood the log |

Successful app checkpoints on live slots (including `SESSION_GRANT`) emit SEL
`app_isolation` rows with outcome `allowed`, the same `slot_route <METHOD> <template>`
operation, and `slot=<name>` resources: a five-minute window per app/operation/slot
carries `suppressed=N` on the next emitted row, with a 1,024-entry cache evicting
the oldest emission and its pending count when full. Auditing is best-effort and
never changes the verdict; dashboard callers, `HANDLER` routes, and missing slots
produce no checkpoint row.

Identity is positive: a slot with no app scope is never read as anyone's. Every
refusal has the same body, so on these routes no response tells "not yours" from
"does not exist". The decision is keyed by the PATH segment. A slot key read from
the body, query or a header is covered only where the handler decides it. The
other session-scoped families, `/api/approvals` and `/api/sessions`, are outside
this checkpoint. It applies whether or not a handler carries a check of its own.
`SLOT_ROUTE_POLICIES` lists the only exceptions, each with its reason:

- `POST .../approve` is `SESSION_GRANT`: the owner app on its own session and
  transcript, or the `sessionApproval` grant on a local user session
  (`app_may_control_session`, the one rule send uses too). The handler also
  requires the grant from every app caller, the owner included, so an app without
  it gets `404` on a slot it does not own and `403 session_approval_not_granted`
  on its own. The grant is read once per request, for every app caller, before
  the slot is looked up (`session_grant`), so the cost of a refusal does not
  depend on which kind of session was named. The handler reads it again, fresh,
  after the body upload, and so does `/api/chat/mode`.
- `POST .../resume` is `HANDLER`, because it opens a persisted transcript that
  usually has no live slot (see below).

The question routes (`GET .../question`, `POST .../question/answer`,
`POST .../question/steer`, `POST .../question/dismiss`)
deliberately take the `OWNER` default rather than
`SESSION_GRANT`: the grant never reaches a question in a person's own session.
Their handlers still require `sessionApproval` from the owner app, through
`deny_session_approval_caller`, as `/approve` does.

`.../question/steer` and `.../question/dismiss` are the native mid-turn card's
pair, alongside `.../question/answer` for the blocking card. A native card
(`native: true`, a `card_id`, no `ask_id`) is raised while its own turn is still
running and waiting on the answer, so a queued send would sit behind that turn
and never reach it. `/steer` instead injects the chosen or typed answer INTO the
running turn (`steer_into_running_turn` with `user_origin=False`), carrying the
app's own provenance: the row records the app actor (`turnActor='app'`) and its
display label (`appLabel`), and the human-turn marker stays off. The actor is
keyed on the authenticated app caller, not on the display label surviving its
length/control-char bound, so a malformed-label app still routes as an app turn
rather than a `user` turn eligible for the user-only routing gate. The handler
reserves the `card_id` synchronously before delivery (on the slot's own in-flight
set, never on the card record, so a claim never serializes out) and refuses a
concurrent second submission with `409`. On delivery the card is retired, so a
second `/steer` of the same `card_id` is a `404`: one steer per card, not an open
channel. A native answer that must be requeued (the turn ended as it arrived)
drains with commands OFF — the app user's own text, which may literally be
`/clear`, is sent as the words, never run as a dashboard command, the same
treatment a channel steer's requeue gets. When no turn is running `/steer`
reports `unavailable` so the embed hands the answer back to the message box
rather than dropping it. `/dismiss` retires a native card's `needs_input` status
without answering — the per-slot, owner-app form of the owner-only
`/api/ask-question/dismiss`.

The middleware publishes the slot object it judged on the request
(`CHECKPOINT_SLOT_KEY`). A handler that awaits before it looks its slot up
(regenerate and rewind after the readiness probe, mirror-unlink and slack-unlink
after the body read) refuses with the same 404 when the slot it finds is not that
object (`checkpoint_slot_replaced`). Handlers that retain that object across
work also check live identity before post-await effects: manual title and summary
generation refuse a replacement before publication and before broadcasting or
returning generated content. Their off-loop publication checks identity under
the transcript lock. Regenerate and switch-variant recheck after their guarded
history save; rewind rechecks after preparation, persistence, and orphan cleanup,
including its cancellation commit and deferred dispatch. These additional checks
apply only to app callers; the dashboard's existing behavior is unchanged.

`test_slot_ownership_checkpoint.py` pins that every route the router registers
under `/api/chat/slots/{...}` is decided, that each exception names a registered
route, and that the middleware sits in both chains. It also sweeps the live table
on one server, refusing a non-owner app route by route.

Handlers keep their own calls to the shared helpers, as defence in depth: behind
the checkpoint they never refuse, and they catch a handler mounted outside the
chain, and a missing slot there gets the same `slot_not_found` body as a
refused one. The cancel routes (`_app_cancel_denied`) also authorize the session
they cancel, against the slot's own session (`own_session_key`). The metadata writes (`deny_app_slot_session_access`) also authorize the
session and transcript they persist into. The folder, tag and mode writes also
authorize the transcript key (`app_owns_transcript`). Export answers an app the
checkpoint's body for a missing slot and on every ownership refusal, including
its own channel-linked slot.

A request that can create the slot it names decides ownership before
`get_or_create_slot`, whose memory-mode and under-construction 409s would
otherwise answer an app about a session it may not see. That covers
`POST /api/chat` and `POST /api/chat/slots` (`_app_slot_acquisition_denial`). The
raw name is normalized once, as `get_or_create_slot` normalizes it. For an app
caller, each of these gets the same 404, and nothing is created:

- a member, cron or workflow key, judged on the history key so no spelling slips
  past (`app_reserved_key_reason`);
- a `dashboard_`-prefixed key, whose transcript is another slot's;
- a key under construction (an import's async tail), in any letter case. This
  gets no SEL row; the person still gets the retryable 409;
- a key that matches another live slot's key or transcript key only up to letter
  case (`live_case_alias_reason`): on a case-insensitive filesystem (the macOS
  and Windows defaults) the two would write one transcript file, and the
  transcript check below cannot see a live slot that has written nothing yet;
- a live slot the app may not act on: on send, the session-control rule
  (`app_may_control_session`); on create, the owner app on its own session and
  transcript (`app_owns_slot_session`);
- a key whose persisted transcript records a different app, or none
  (`transcript_acquisition_reason`). An unreadable metadata line refuses under its
  own audit reason, and a name the filesystem rejects refuses instead of
  raising.

The pre-check is an early out. Immediately before `get_or_create_slot`, both
send and create recheck (`_app_slot_acquisition_recheck`) that a judged live slot
still holds its key (`_acquired_slot_was_judged`). For a key that was and remains
free, they reserve it with the existing construction marker while re-reading
transcript ownership off-loop. The marker prevents another acquisition from
creating and closing that exact key during the read; it is released in `finally`,
including on cancellation. The key and alias checks run again after the read,
and neither caller awaits between the recheck's return and acquisition. A live
slot that appeared where none was judged takes the existing post-create ownership
decision without a transcript-read await. A granted user session closed in the
meantime is not minted afresh as an app-owned slot on its key. A
409 raised at acquisition is a 404 for an app unless the slot is the app's own
live slot, the one the pre-check judged and that still holds the key
(`_app_acquisition_conflict`): there the 409 text tells the app nothing new, and
a 404 would tell it its own session is gone. Create re-applies the session half
after acquisition (`deny_app_slot_session_access`), so a new slot that
`get_or_create_slot` links to another conversation is refused too.

Resume authorizes both transcripts at stake (`_app_resume_refusal`): the one it
reads (`key`, which for an app defaults to the slot's own `dashboard:<name>`) must
record the app, and the one the new slot writes (`dashboard:<name>`) must pass
the acquisition rule above, a publish name under construction included (the
person keeps the retryable `409 resume_in_progress`). A live slot that already
satisfies the resume is judged like any per-slot route
(`deny_app_slot_session_access`). It decides before any durable change. After
setup, app resumes recheck the destination with `_app_slot_acquisition_recheck`,
reserving its publish name through the off-loop ownership read. The final source
metadata snapshot follows that await, so both ownership decisions precede
materialisation without another yield on the successful path. A late refusal
has nothing durable to undo: the reopen write (clearing `closed`) runs only after
the slot is built, retracted under its construction mark. Non-app resumes do not
perform the destination recheck. A key with no transcript is the 404
with no SEL row, as on every per-slot route. So a closed user session cannot be reopened as an
app-owned slot. `/api/chat/mode` answers an app the same 404 for an unknown slot
as for one it may not control.

The cron and workflow binders never adopt an app-owned slot found under the key
they mint (`app_holds_gateway_key`). Linking it would hand the app the job's or
run's transcript, so the binder stands down and records the refusal under the
actor that asked for the bind (the gateway, or the to-chat caller) with the
holder app in its resources, since the holder made no request, and
`POST /api/crons/{id}/to-chat` answers `409 cron_slot_unavailable`. The run-start
pre-create (`ensure_cron_slot`) and the transcript prefetches skip such a slot
before any read, so the one refusal per run is the result injection's. Request
audit records an app-token call under the app's name (`server.audit_actor`); an
internal-secret call whose app claim was derived from the calling session keeps
its transport label, `<caller>:<app>`.

Known limit: `POST /api/chat/slots` with a name answers 200 for a free key and 404
for a taken one, so an app can still learn that a key is in use. Closing that
needs app-chosen keys in their own namespace.

**Filtering the frame is not always enough.** Two event shapes carry other
tenants' data inside a payload the gate admits wholesale, so they are narrowed on
the send path in `_serialize_for_client`: the `slots` re-push (a full slot list)
and the coalesced `subagent_batch_*` frames (one frame, many subagents' rows, no
single slot to judge). The `slots` envelope additionally carries global
safety-posture booleans that no slot scope narrows — `yolo` rides the same
declaration that gates `yolo_expired`, and `channelTrusted` is withheld from app
tokens outright. A withheld field is OMITTED, never sent as `false`, because a
falsy default still answers a question the app must not ask.

`GET /api/stream` gets the same raw note on every SSE queue, so for an app-token
reader (`request["app"]` set, not a dashboard user) `api_stream` passes each note
through `dashboard/sse_event_scope.scope_note_for_app`, which reuses
`ws_event_allowed` and `filter_slots_for_app` on the scopes read at connect
(`load_declared_events_for_connect`, intersected per note by
`effective_allowed_events`): a `slots` frame carries only the rows in scope and is
not sent when none are, `slot_title` and `chat_message` go out only for a visible
slot, other notes take the WebSocket's allow or deny, and a disabled app is
refused with the middleware's 403 before the stream starts, as `api_ws` closes it.
The SSE doors read the declarations with `load_declared_events_checked`, which
counts a set as read only when the manifest's entries were actually returned to
`staged_app_grants`, and reports any other outcome (the enablement or manifest
read raised, `app.json` is missing or does not parse, or `staged_app_grants`
returned before reading it, as during an update's tree swap) as `None`, distinct
from a read set that declares nothing; `/api/stream` then sends Tier 0 frames
only, stricter than the WebSocket, which maps the same failure to the empty set
and so still sends the app its own slots. The declaration cache keeps that
marker in its own field beside the WebSocket's mapping, and both SSE doors check
it (`declared_events_unreadable`) before each live decision, so a later read
that finds readable declarations unreadable drops an open stream to Tier 0 and
ends a log tail, audited `declarations_unreadable`. A dashboard user keeps
the full stream (`test/test_sse_stream_app_scope.py`). `GET /api/logs` admits an
app token only with `log` or `log:all` declared and the app enabled, read at
connect and re-read before each replayed and each live entry as `subscribe_logs`
and `_safe_ws_send` read it, so a revocation ends the stream; an undeclared
scope or unreadable declarations answer the middleware's 403 (`code: forbidden`)
before the stream starts. Every grant, denial and Tier 0 send on these paths
goes through the deduplicated `_audit_allow` / `_audit_deny` records
(`scope_check_exception`, `declarations_unreadable`, `app_disabled`,
`log_scope_not_granted`); a dashboard user's `/api/logs` read records its `log`
grant under `<dashboard-user>`, as `subscribe_logs` does on its socket. Both SSE
routes refuse with the same 403 a reader the auth middleware
marked neither `is_dashboard_user` nor with an app claim (`api_ws` admits such a
socket and its chokepoint grants it nothing; an SSE queue has no chokepoint).

`_APP_TOKEN_IMPLICIT_ALLOW` holds `/api/ws` alone. An endpoint belongs there only
with a compensating per-response control — event scoping is that control for
`/api/ws` — so `/api/status` is not in it despite being a liveness probe: it
returns owner hash, host specs, cron and usage stats, and the live safety-override
state, and an app that wants it declares it in `permissions.api`.

**A dashboard PUT to the generic config route is owner-only.** `PUT /api/apps/<name>/config` (`apps/routes_listing.py` `handle_app_config`, which serves every app that registers no `/config` route of its own) refuses a dashboard subject that is not the owner with the shared 403 `owner_only`, while an app token stays within the grant the `token_auth` middleware gave it (its own namespace, or a `permissions.api` entry); a GET carries the file's `ETag` (`conditional_get.strong_content_etag` of its bytes), and a PUT with `If-Match` is written only while the file still has that tag, else 412 `config_changed` with nothing written, the handler's seed and its compare-and-write holding the app's own `config.json.lock` (the lock an app backend such as Issue Radar holds across its own config read-modify-write), so a write by the app cannot land between the compare and the write.

**Install, update and registry writes are owner-only for every caller.**
`POST /api/apps/install`, `POST /api/apps/registry/install`,
`POST /api/apps/registry/install-stream`, `POST /api/apps/<name>/update` and
`PUT /api/apps/registries` each call `require_owner_dashboard_request` first. A
dashboard subject that is not the owner, and any app token, gets 403 `owner_only`
— including an app token on its own `/api/apps/<self>/update`, which its implicit
self-ownership would otherwise reach. `test_apps_install_owner_gate.py` pins the
app-token refusals.

**A body that is not a JSON object is a 400.** Those five, plus
`POST /api/apps/register` and `POST /api/apps/<name>/dev`, parse with
`await request.json()` and then read fields with `body.get()`, so each returns
`body_not_object_error(body)` (`dashboard/handlers/_shared.py`) right after the
parse: a list, string, number or `null` body is answered
`400 body_not_object` instead of raising `AttributeError` as a 500, and
`PUT /api/apps/registries` audits it as a denial like its other refusals.
`POST /api/apps/<name>/uninstall` is not one of them: its parse keeps the safe
defaults for any body, so data is kept. `test_apps_routes_non_object_body.py` pins
each route.

**Implicit self-ownership stops at the shared literal routes.** Beyond the
declared `permissions.api` allowlist, `_app_owns_path` grants an app token
implicit ownership of its own namespace on both the reverse-proxy/UI surface
(`/apps/<name>/...`) and the per-app management surface (`/api/apps/<name>/...`),
via a path-boundary match so `foo` cannot reach `foo-bar`. That implicit grant is
carved back on the `/api/apps` surface for the literal first path segments that
resolve to a SHARED route registered before the `/api/apps/{name}` catch-all:
`RESERVED_APP_PATH_SEGMENTS` in `token_auth_app_scope` holds `registry`, `registries`,
`blob`, `install`, `register` and `market`, and the `/api/apps/<name>` branch of
`_app_owns_path` refuses to match when the app name is one of them. Without the
carve-out an app that named itself after such a segment, for example `registries`,
would implicitly own that segment's endpoints, including the state-changing
`POST /api/apps/registries/refresh` that triggers outbound git fetches of every
configured registry, with no `permissions.api` grant at all (CWE-269
authorization bypass). The carve-out is the primary boundary and binds even an
app already published under one of these names; the `/apps/<name>` reverse-proxy
branch is a distinct namespace whose literal-page reservations live in
`RESERVED_ROUTE_APP_NAMES` and is intentionally left unchanged. As
defense-in-depth for NEW apps, `apps/manifest_names.py` mirrors the same set as
`RESERVED_APP_PATH_SEGMENTS` and rejects those names at validation
(`app_name_error`, `is_reserved_app_name`); reserving a name is a one-way door, so
that backstop only refuses names not yet admitted while the carve-out covers any
already-published one. The two sets are duplicated rather than shared to avoid a
`manifest` <-> `token_auth` import cycle and must stay in sync with the
`/api/apps/` literal routes in `apps/routes.py` and the `/api/apps/market/*` routes
(`apps/routes_market_install.py`, `apps/routes_market_registry.py`).

Writers: `dashboard/ws_event_scope.py`, `dashboard/sse_event_scope.py` (the
`/api/stream` and `/api/logs` app-token gates), `dashboard/ws.py` (connect-time scope
resolution), `dashboard/state_parts/slots_push.py` (`_send_ws_all`, `_ws_client_allowed`,
`_serialize_for_client`), `dashboard/state_parts/slot_directory.py` (`SlotOrigin`),
`dashboard/token_auth_app_scope.py`
(`_APP_TOKEN_IMPLICIT_ALLOW`, `app_token_path_allowed`, `_app_owns_path`,
`RESERVED_APP_PATH_SEGMENTS`), `apps/manifest_sections.py`
(`_granted_list`), `apps/manifest_names.py` (`RESERVED_APP_PATH_SEGMENTS`), `dashboard/slot_ownership.py`
(`slot_ownership_middleware`, `SLOT_ROUTE_POLICIES`, `deny_app_slot_access`,
`app_reserved_key_reason`, `transcript_acquisition_reason`, `app_holds_gateway_key`),
`dashboard/chat_api/app_admission.py` (`_app_slot_acquisition_denial`,
`_app_resume_refusal`), `dashboard/chat_api/resume.py` (`resume_slot_from_history`); consumers: `website/src/app-sdk/index.ts` (mirrors the tables
for developer-facing diagnostics, drift-guarded by
`website/src/test/appSdkEventScope.test.ts`). Runtime-facing summary for app
authors: [../../architecture/app-platform-trust-model.md](../../architecture/app-platform-trust-model.md).

## 14. The published catalog is the store's inventory

`GET /api/apps/registry` answers from the published catalog when it is reachable:
`handle_registry` prefers `list_catalog_apps` (`registry_pipeline/catalog.py`), which maps the
published `official-registry.json` entries through
`official_catalog.list_catalog_rows` and then applies the same install-status and
trust stamping as the seed path. The bundled `app-registry.json` seed is the
catalog's OFFLINE SNAPSHOT, not a peer source: a reachable catalog means the
store renders the published document's list, display copy, AND installable
inventory; an unreachable one degrades the listing to the seed.

Setting `KIROCREW_SKIP_APP_STORE_FETCH=1` in the gateway environment forces that
degradation: `official_catalog.fetch_document` answers `None` before it reaches the
network seam, so the listing renders the seed, and `_resolve_manifest` returns a
seed row with no cached manifest as its minimal entry instead of cloning its
repository. Installs still use the network. The E2E harness gateway always sets it
(`testing/harness.py`, `harness_environment`).

Each of the three published documents' cache readers (`_read_cache`, and the
catalog's `cached_entries`) reads its file through `read_bytes_with_retry`. The
writer replaces the file with `atomic_write` and no lock, so two store requests
refreshing at once race every reader, and on Windows a read that overlaps the
replace raises a sharing violation. Folding that into "no cache" would send
`load_official_catalog` to fetch again for a document it already has. An absent or
damaged file still reads as no cache.

The catalog remembers a failed fetch in its own file beside the document
(`official-catalog.failed.json`, read by `_failed_recently`), never in the
document's place. When the saved document carries a `git` row the seed does not
name, the listing also makes a fresh inventory fetch (`fetch_inventory_entries`),
which fails offline even while the saved copy is still within `CACHE_TTL`. The
memory then backs off later inventory fetches for `FAILURE_TTL`, and each listing
keeps the saved copy's rows, less the catalog-only `git` rows only a fresh fetch
can make installable. Only with no fresh document does the memory make
`load_official_catalog` answer from the seed without a fetch.

When either listing's inventory fetch (`list_registry`, or
`_catalog_installable_rows` under `list_catalog_apps`) raises `CatalogUnavailable`
(offline, backing off, or a document this build cannot use), it logs through
`official_catalog.log_unavailable`: one WARNING line naming the cause, the stack at
DEBUG. That is an expected answer and it recurs on every listing. Any other
exception on that step keeps its traceback at WARNING: it is a bug, not an outage.

That degradation raises no error. Once the saved document expires, a failed
fetch leaves the seed listing, still answered 200 and flagged only by
`catalogUnavailable: true`, which the store's listing notice shows on load. To
repair it, the store header carries a manual refresh. `POST /api/app-store/refresh` (`handle_registry_refresh`) drops the
on-disk caches of all three published documents (catalog, category order,
editorial) via each module's `forget_cache()`, which clears a stale document and
the `_fetchFailedAt` back-off memory. Both refresh routes are owner-only, as
every other registry write is: a non-owner dashboard subject gets the
`owner_only` 403 (`app_store.refresh`, `registries.refresh`), while an app token
keeps the store refresh through its explicit `permissions.api` grant. The handler never fetches: the follow-up
`GET /api/apps/registry` pays the fetch on the cold-start path, so a refresh
cannot behave differently from the load it repairs. It is a POST rather than a
query parameter on the GET because cache deletion plus outbound fetches is a
state change, and a state-changing GET is reachable by cross-site top-level
navigation behind the CSRF middleware's back. The path sits outside
`/api/apps/` because that namespace grants an app token implicit ownership of
`/api/apps/<its-own-name>/*` (`token_auth._app_owns_path`): an app named
`registry` must not inherit the power to purge the shared catalog caches. The
same exposure reached the fixed-segment siblings that do stay under `/api/apps/`
(`registries`, `install`, `register` — e.g. `POST /api/apps/registries/refresh`,
claimable by an app named `registries`), and `RESERVED_APP_PATH_SEGMENTS` (§13)
closes that whole class: the `_app_owns_path` carve-out refuses those
segments outright, mirrored by a manifest-time name reservation. Route placement
remains the stronger guarantee for a NEW shared endpoint, which is why this one
keeps it — a path outside `/api/apps/` cannot collide with any app name at all,
so it does not depend on a hand-maintained segment list staying in sync with the
route table. The
dashboard's refresh button
also posts `/api/apps/registries/refresh` (the external-registry index sweep),
then refetches, so both of the store's sources are rebuilt by one click. While
that runs the button is disabled and its accessible name and tooltip read
"Refreshing the store…" (`pages.appsPage.refreshing_store`) instead of the
action, so the disabled state states its reason.

An agent reads the same listing through the `app_store_search` tool:
`GET /api/app-store/search?q=<words>[&limit=<n>]` (`handle_app_store_search`, a
strict internal path the `kirocrew-core` server calls with the internal secret)
searches the listing `handle_registry` serves, the catalog first and the seed
offline (`catalogUnavailable: true`), minus the two kinds of row the Discover
shelf leaves out: an app named after an installed built-in whose manifest is
`hidden`, and a built-in row with nothing installed under its name. The query and
each row's name, display name, description, tags and use cases are casefolded and
split at every character that is not a letter or digit; a query word matches the
start of a row word. Rows matching more distinct words rank first, ties by name;
each match carries only `name`, `displayName`, `description`, `useCases` and
`installed` (whichever the row has: published-catalog rows carry no `useCases`;
seed, edition and external-registry rows, dressed from their `app.json`, can),
each text redacted, then cut at 240 characters, and at most five use cases (a non-text value is
left out). The tool then drops the last apps until its text, normalized as it is on
the way out, fits the 100 000-character cap on a tool's answer (`MAX_RESPONSE_LEN`),
so a padded listing cannot cut the JSON. `total` counts every match
before the `limit` (default 10, at most 50) cuts it, and comes first in the answer
with `catalogUnavailable`. A Kiro Space store's listings are not searched. It is a
read: it announces no app update and installs nothing, so installing stays the
person's action in the store. It sits under `/api/app-store/` for the reason the
refresh does.

User-configured external registries (`config.registries`) are a separate,
always-present source: both `list_registry` and `list_catalog_apps` merge them
through one shared site, `_append_external_registry_apps`, so the online and
offline paths enrich, probe (`detectInstalled`), and trust-stamp external rows
identically and cannot drift. A catalog/seed/builtin row wins a `name`
collision; the catalog path reserves every catalog name (snapshotted before the
`git`-installability filter) plus every seed name, so an external row can only
ADD a name no catalog or seed row claims and can never shadow a name install
resolves by. External rows keep their `provenance: "external"`/`verified: false`
stamp.

`builtin` rows are filtered the same way as `git` rows that are not yet
installable: after the reservation snapshot, they are intersected with
`manager.shipped_builtin_names()`, so a catalog ahead of this gateway does not
render an Install for a builtin this build does not ship.

The catalog is trusted only as far as TLS, so its power is bounded by
pin-or-refuse rather than by withholding coordinates.
`official_catalog.inventory()` materialises each `git`-source entry as an
installable row carrying `gitUrl`/`repo`/`commit` (`builtin` entries produce
nothing); a row that fails coordinate validation (https-only URL, 40/64-hex
`ref`, contained relative `subdir`, kebab-case name, no duplicates) is dropped,
never repaired. What keeps a compromised document from pointing an install at
attacker-selected code with owner credentials is the posture stack, each layer
independently load-bearing:

- **Pin or refuse.** A catalog row installs by `_git_fetch_commit` — fetch the
  pinned SHA, assert the landed commit equals the pin, hard-fail otherwise. The
  row carries no `branch`, so no code path can quietly clone a tip and succeed.
- **Credential-free clone posture.** Catalog rows clone anonymously
  (`anonymous_git_env`); they never inherit the owner-designated credential
  carve-out.
- **No provenance minting.** `inventory()` rows never carry `origin`,
  `author`, or `_registry`; `verified` stays `false` for a catalog `git` app
  until the catalog signature is checked — wiring signature verification into
  `official_catalog` is what flips that, not a field the catalog can assert
  about itself.
- **Install coordinates never come from a cache.** `inventory_for_install` and
  `list_registry`'s inventory both resolve through `fetch_inventory_entries`, a
  fresh HTTPS fetch; the on-disk cache may enrich display fields of a row that
  exists from another source but may never introduce or rewrite one
  (`annotate` skips `_catalog` rows).
- **Refuse, don't fall back.** A catalog fetch failure refuses installs,
  updates, and execution grants for catalog-listed names rather than falling
  back to the unpinned seed or an agent-writable external cache —
  `_resolve_registry_row` distinguishes "the document does not name this app"
  (seed may answer) from "the document could not be asked" (refuse). A
  document that names the app but gives it no install coordinates (a
  `builtin` row this host does not ship, or an invalid `source`) refuses the
  same way, but `inventory_for_install` raises it as `CatalogNoInstallSource`
  (a `CatalogUnavailable` subclass) so the refusal text says the catalog lists
  the app with no install source instead of claiming it could not be reached.
  The update of an app that records its `sourceUrl` refuses the same way:
  `_registry_app_candidates` lets `CatalogUnavailable` propagate (every other
  lookup error still yields no candidate), and `_resolve_install_entry` turns
  it into fixed outage or no-install-source text instead of "no registry entry
  matches its recorded source". Both of its branches run the lookup inside
  `official_catalog.install_attempt()`, so an update click makes a real fetch
  rather than refusing from a listing page's failure memory.
- **Supersession is URL-scoped.** A catalog row replaces a same-repo seed row
  (scheme/host case-folded, path case preserved); a different-repo name
  collision keeps the seed, so a republished document cannot silently re-home
  an app to a new repository under a familiar name.

**Execution consent is repository-bound for new grants.** Registry and installed
app responses carry a server-overwritten `trustRepository`: the normalized clone
target the grant handler itself would resolve, never an index/manifest assertion.
This field is deliberately separate from the legacy/display `repo` alias because
an entry may legitimately carry a different `gitUrl`, and `_entry_git_url`
prefers `gitUrl` for the actual clone. The trust dialog displays
`trustRepository` and posts it back as consent proof.
`POST /api/security/trusted-apps/{name}` freshly resolves the target and requires
the normalized proof to match before it records that target in
`agent.apps_trusted_repositories` beside the name in `agent.apps_trusted`.
Missing or stale proof for a repository-backed app is refused. A local installed
app with no repository remains grantable with no proof and records its grant kind
in `agent.apps_trusted_local`; this prevents a pre-binding name-only grant from
silently becoming local consent after a same-name takeover. The stored repository
uses the same normalization as catalog supersession (scheme/host case-folded,
trailing slash and `.git` removed, path case preserved). HTTP(S) userinfo is
removed in full. Username-only SSH/git+ssh userinfo and scp-style
`user@host:path` are retained because they select transport routing. Git passes
colon-bearing SSH userinfo to OpenSSH as the complete username rather than
treating the suffix as a password, so executable and governance paths reject it
instead of rewriting it to a different identity. SCP likewise has no password
field: in a no-scheme target whose first colon precedes `@`, Git treats the text
before that colon as the host and everything after it as the path. Such an
ambiguous target is rejected rather than rewritten to a different host. URI
query and fragment components are omitted from the durable/API identity because
free-form sources can carry provider tokens there. A registry clone target with
either suffix or an ambiguous SSH/SCP identity is rejected before trust
comparison or fetch: displaying one identity while transporting another would
allow repository rebinding and trusted-host bypass. Legacy installed provenance,
catalog fallback,
or stored bindings containing any of these unsupported forms are inert: they
cannot produce consent proof, compare equal, or pass the runtime gate and require
revoke plus fresh consent. Clone-host trust parses bracketed IPv6 literals in URI
and scp forms as validated canonical full addresses; malformed brackets/non-IPv6
contents fail closed, and sharing a first hextet never grants host equivalence.
`install_from_registry` compares its freshly resolved row against that value
before manifest fetch, credential selection, clone, build, or setup code. A bound
mismatch returns `app_trust_repository_mismatch` and requires revoke plus fresh
consent without returning either repository coordinate. A legacy name grant with
no binding is inactive for every repository-backed source — including the same
repository it historically used — and returns `app_execution_denied` so the
normal consent dialog can create the missing binding. The exception is an app
still installed with positively local provenance: the grant endpoint binds to
that installed source, so the dialog could only record a local grant again.
That refusal returns `app_trust_local_only` instead, so no consent dialog opens,
and carries `trustRepository`: the normalized, credential-free coordinate of the
row it resolved (the prose names no coordinate). The update route is what
records that repository (`apps/local_trust_switch.py`):
`POST /api/apps/{name}/update` with `source: "registry:<name>"` and that value as
`trustRepository`, owner-only like every update. Under the app's lifecycle lock,
before the install starts, it requires the name to hold exactly a local-only grant
(name plus local marker, no binding) over positively local installed code and the
proof to equal the freshly resolved install row, refusing otherwise with
`app_trust_switch_not_applicable` or `app_trust_repository_mismatch` and writing
nothing. It then writes the grant the consent dialog writes for a fresh install
(binding set, local marker dropped), so no repository byte is fetched under the
local grant. When the install fails or raises, the local marker is put back
(only while the binding still names that repository) before the old app is
restored, so its backend starts admitted. A failure before the take-down puts
the grant back and then starts the old backend again, because the health watch
can stop it while the repository grant does not cover its local code. The detail page's banner for this
refusal opens the consent dialog on that repository and sends this request,
and the page hides its plain Update while that banner is up, since pressing it
would rerun the refused update. The App Store's Update on a path install that a
registry row offers a newer version of runs the registry update (the detail
page's Update), never a folder re-copy. Update All names each such refused app
with a button to its detail page, and an Updates row or a trust retry that meets
the refusal opens that page.
A still-installed app with
positively local provenance retains migration compatibility; an unknown/fresh
same-name local source does not inherit that old grant. The commit is deliberately
not bound: a new pin in the same repository is the ordinary catalog update path
and does not warrant a new consent prompt.

A name is a filesystem path on install, so `inventory()` and
`list_catalog_rows` drop any entry whose name fails the manifest name contract
(`app_name_error` / `KEBAB_RE`), and the catalog fetch runs off the event loop
(`asyncio.to_thread`) so a cache-expired request never blocks the gateway loop.

Writers: `apps/official_catalog.py` (`list_catalog_rows`, `inventory`,
`fetch_inventory_entries`, `inventory_for_install`), `apps/registry_pipeline/catalog.py`
(`list_catalog_apps`, `_resolve_registry_row`, `_append_external_registry_apps`,
`_detect_installed_probe`), `apps/registry_pipeline/checkout.py` (`_git_fetch_commit`),
`dashboard/handlers/security_trusted_apps.py` (`api_trusted_app_grant`),
`apps/local_trust_switch.py` with `apps/routes_install.py` (`handle_update_app`),
`apps/routes_registry.py` (`handle_registry`), `apps/routes_listing.py` (`handle_list_apps`, `handle_get_app`),
`website/src/pages/AppDetailPage.tsx` (the local-only banner), and
`website/src/components/appstore/TrustAppModal.tsx`.

## 15. A registry's credential posture follows its index's change control

The published catalog serves one deployment's inventory over TLS from a fixed
URL. An organisation that publishes its OWN catalog uses the external-registry
path instead: `config.registries` (plus whatever the edition pins via
`AppsLoader.default_registries()`) names repos whose index this client fetches at
runtime, so adding an app is a change to that repo rather than a client release.

`_effective_registries()` is the ONE list every consumer reads — index
fetch/refresh, the trusted-host allowlist, row lookup, install, and the
blob-proxy allowlist. That is deliberate rather than incidental: a registry
visible to the listing but not to install would surface apps the install path
then refuses, which is worse than not listing them.

Whether a registry's apps clone with this machine's git identity is decided by
`ExternalRegistryConfig.trust`, and the reasoning is about **who controls the
index**, not which host it lives on:

- **`index` (the default)** — the index is untrusted content. The
  confused-deputy case is concrete: host trust is host-granular, so an index on
  a trusted forge can list an app whose `repo` is a *private sibling repo* on
  that same forge, and the manifest and blob-proxy paths clone automatically on
  browse. Such clones therefore run credential-free (`anonymous_git_env` +
  `strict` sandbox), so a private sibling simply fails to clone.
- **`owner`** — the operator asserts the index itself is under change control
  they own (a review-gated repo on a protected branch). That retracts the
  premise the defense rests on, deliberately and per registry, which is what
  makes an organisation-wide registry usable at all: its apps live in many
  repos, none equal to the index URL, so the byte-identical same-repo carve-out
  alone leaves every one of them unclonable on a forge that needs auth.

A credential-free clone also reads no ssh config (`-F /dev/null`, and the strict
sandbox hides `~/.ssh`), so an ssh remote the operator reaches only through a
`~/.ssh/config` route (a `ProxyCommand`, `ProxyJump` or `Host` alias) falls back
to DNS. When ssh's own `ssh: Could not resolve hostname` line is in the output,
the install clone, the pinned-commit fetch and the fast-forward pull
(`registry_pipeline/checkout.py`, `_strict_ssh_route_failure`) return
`git_clone_failed_strict_ssh_route` with a fixed sentence: the install ran in the
strict sandbox, which hides `~/.ssh`, so neither `~/.ssh/config` nor the
ssh-agent applied, and the operator can clone the repository from their own
shell and run `kirocrew app install <dir>`. The posture is unchanged; only the
refusal names it.

**The tier is not readable from a cached row, and that is the whole difficulty.**
By the time a credential decision is made, the row was read from
`_read_external_registry_cache` — the same agent-writable file
`_resolve_registry_row` refuses to resolve an install from. Honouring the tier
there would relocate the confused-deputy read from the index to its cache:
anything able to write `_registry_<name>.json` could name a private repo on the
operator's own forge and have it cloned with the gateway's identity. So the
escalation is split across three predicates with different reach, and none of
them reads the tier off a cached row:

- `_is_owner_designated_repo` — the byte-identical same-repo ground, and the
  only escalation a **cache-miss** browse or refresh clone gets. It compares
  against a URL the operator typed, so a poisoned cache row cannot widen it.
  `anonymous_git_env`'s contract — a clone driven by a cached row stays
  credential-free because no owner action gates it — holds for those clones.
- `_owner_tier_confirmed` — **install only**, and honours the tier only after a
  FRESH fetch of that registry's index confirms an entry whose clone URL is
  byte-identical to the row's. Same rule as the official catalog, whose install
  coordinates likewise never come from a cache.
- `_prewarm_owner_tier_store_assets` (`registry_pipeline/store_art.py`) — the
  one **browse-time** use of the tier, and it needs no re-fetch because it runs
  on the fresh index itself. Both callers (`_load_external_registries` on a
  cache miss, `refresh_registries` after its manifest-cache expiry) hand it the
  row list `_fetch_and_cache_external_registry` just returned, in the same call,
  before anything reads the cache back. `_load_external_registries` fetches its
  registries concurrently and runs the prewarms **after that gather settles**,
  one bounded batch per fresh registry run together: the provenance gate below
  reads every sibling's cache, and a prewarm run inside the per-registry load
  would find the siblings' caches still unwritten on a first load and skip every
  row as ambiguous. `refresh_registries` does the same after its per-registry
  loop — it collects each refreshed registry's fresh rows and prewarms them only
  once every registry has been fetched and had its manifest caches expired, so a
  later sibling's index cache is already written when an earlier registry's
  gate reads it. The rows handed over are still the fresh in-memory lists.
  For each row it does one
  owner-credentialed shallow clone (`minimal_env` + context sandbox mode + the
  ssh-agent socket, which `wrap_argv` re-judges against the tier,
  `is_clone_host_trusted` still gating the host, a
  `prewarm_store_art_owner_tier` SEL grant per clone) — but only after the row's
  clone URL passes `_is_supported_registry_transport`, the same https/ssh
  allowlist the index fetch applies: a plaintext `http://` or `git://` row is
  refused **before** any credential is offered, so owner credentials are never
  handed to an unauthenticated transport, and the row stays cold. It reads the
  row's `app.json` through the SAME pinned no-follow descriptor walk the art files
  use (`_open_pinned_asset` with `max_bytes=_MANIFEST_MAX_BYTES`) — not by path: a
  hostile clone can make `app.json` a symlink to any readable JSON on the host and
  whatever the read returns lands in the agent-readable manifest cache, so a
  by-path `resolve`/`stat`/`read_text` would be a TOCTOU a same-uid swap could win. The
  pinned read refuses a link at any component, a non-regular or hard-linked file,
  and one over `_MANIFEST_MAX_BYTES` (the ceiling validated on the opened
  descriptor), and a non-UTF-8
  body is refused like malformed JSON. It then writes
  that `app.json` to the manifest cache and copies the image files that
  manifest declares into the blob cache at exactly the path `handle_blob_proxy`
  computes for the URL `_merge_manifest` emits. That copy PUBLISHES through a
  pinned destination-parent descriptor (`_publish_pinned_asset`): the blob cache
  root is opened once, each intermediate directory is created/opened with `dir_fd`
  refusing a link, and the leaf is written with `atomic_write`'s `parent_dir_fd`
  (its temp create and rename both `dir_fd`-relative) — so a same-uid process that
  swaps an intermediate parent for a symlink cannot make the copy land bytes
  outside the cache; the blob cache holds no secret, so no owner restriction is
  applied. Browsing then hits both caches; a
  miss still clones anonymously, so the cache-driven paths keep their contract.
  A row whose `repo` key's provenance is not unambiguously this one registry's is
  skipped: a sibling source that DECLARES the key makes it ambiguous, and so does
  a sibling whose cache is **absent or unreadable** — an unfetched or GC'd sibling
  could publish the same key, so the row is warmed only when every other source
  has a readable cache that does not declare it. This is the SAME source-counting
  core the blob proxy's single-owner credential rule reads (`sources._repo_key_claims`,
  which both `_repo_key_owner_count` and the prewarm's `_prewarm_foreign_claims`
  wrap): the two gates differ only in a `strict` flag — the prewarm reads an
  absent sibling cache as a possible claimant (fail closed) where the proxy
  simply does not count it — and in excluding the registry being attributed to,
  so the one credential rule cannot drift into two. The prewarm therefore cannot
  cache bytes a request reaching the same key through a different source would
  then be served.
  The batch is bounded by `_PREWARM_BATCH_BUDGET` (20 s), which is the clone
  **cancellation deadline**, not a ceiling on the wait: the batch runs as one
  gather task waited on by `asyncio.wait({batch}, timeout=…)`, and at the deadline
  the in-flight clones are cancelled and their cleanup — the process-group kill and
  scratch-checkout removal — is settled in a SEPARATE bounded phase capped at
  `_PREWARM_CLEANUP_BUDGET` (twice the process-kill grace), waited on with
  `asyncio.wait({batch}, timeout=…)` rather than `asyncio.wait_for(asyncio.shield(batch), …)`
  so the settling batch's own re-raised `CancelledError` is reported by its absence
  from `done` while a cancellation delivered to the prewarm from OUTSIDE still
  propagates instead of being swallowed; a cleanup still running
  at that second deadline is DETACHED to finish in the background so the request
  returns, so a listing can take up to the two budgets but no longer. Splitting the
  two budgets is deliberate — a single `asyncio.wait_for` over the gather would
  cancel the workers and then await their unbounded cleanup inside that same call,
  so a hanging forge on a slow filesystem would stall the listing with no bound. It
  also caps how many rows one batch
  CONSIDERS at `_PREWARM_MAX_ROWS` (200), checked at the TOP of the per-row loop
  BEFORE any per-row I/O (the provenance/manifest-cache/backoff reads), so an
  oversized index bounds not just task creation but preprocessing: the cap counts
  rows EXAMINED, whether a row turns out warm, skipped or kept, so every row past
  the 200th is counted as overflow and skipped without a read. It drives the candidates through a FIXED pool of
  `_PREWARM_CONCURRENCY` workers pulling from a queue — never a task per row — so
  an owner-tier index with thousands of rows cannot exhaust memory by retaining a
  row and a coroutine for each; the cap sits at or above what the budget can
  finish anyway; rows past it stay cold, and because every batch walks the index
  in order from the top a stable tail past the cap stays cold on later fetches
  too, so the overflow is logged once per batch with the index size and the cap.
  Inside the cap the workers take the kept rows cold-first: a row whose
  declared art is all in the blob cache (or recorded unobtainable) and that is not
  warm only because its manifest cache aged out goes after every row whose art is
  missing, index order kept inside each group (`_stale_row_art_present`, which
  reads the manifest cache file past its TTL through the pinned sidecar read, only
  to rank the row). An explicit refresh expires every manifest cache before it
  prewarms, so without this each refresh would re-clone the head of the index until
  the budget ran out and rows further down would never get their art; stale rows still
  re-warm when the budget allows. When the batch budget cancels a row's in-flight
  clone, the worker writes a `.budget-cancelled.json` marker beside the row's
  manifest cache (no payload; its age is its mtime); an outer cancellation marks
  nothing. A marked row that is not installed goes after the unmarked rows of its
  own group, oldest mark first, and is never skipped, so the order is installed,
  unmarked cold, marked cold, unmarked stale, marked stale: slow rows stop taking
  every slot from rows not yet tried, and cold rows still go before stale ones
  (#36688). A row that lands clears its marker,
  and a marker no batch has renewed for `_PREWARM_BUDGET_MARK_TTL` (24 h) reads as
  absent.
  Each retained candidate is slimmed to the fields a fetch and its
  caches read (`name`/`gitUrl`/`repo`/`branch`/`subdirectory`/`commit`/`_registry`),
  so a row's large `description` is not held for the batch's life; a retained field
  that is non-string or longer than `_PREWARM_FIELD_MAX_LEN` (2048) rejects the row
  before it reaches the batch, so an index cannot pad a coordinate to sit in memory
  or feed a cache key. A cancellation
  is cooperative for the copy
  step: the copy worker checks a cancel flag before each asset and, when
  cancelled, returns without recording anything, and the caller awaits that
  return before removing the checkout, so a cancelled row leaves neither a
  partial `.unobtainable` record nor a not-yet-copied path recorded against its
  manifest cache. Rows still cold when the budget runs out stay cold until the
  next fresh fetch. It runs nothing from the clone, and each declared path passes
  the proxy's own grammar, traversal, hidden-segment and image-extension gates,
  then is read through `_open_pinned_asset`: a no-follow descriptor walk from the
  clone directory that refuses a symlink at any path component and validates the
  same opened inode it reads from (regular file, single hard link, within the size
  cap). A hostile `app.json` therefore cannot name a file outside its clone, and a
  same-uid process cannot swap a path component in the agent-writable clone tempdir
  for a symlink to a secret between a check and the read — any link, or a hard
  link, is a source refusal. A declared image the
  clone genuinely cannot supply (absent, non-regular, hard-linked, oversize, a
  link at any component, or a Git LFS POINTER checked out in the image's place —
  the prewarm's throwaway checkout runs its local git steps with the operator's
  global/system config masked (`mask_local_git_config`, a prewarm-only flag on
  `_git_fetch_branch`; installs and updates are NOT masked and keep LFS), so no
  LFS smudge filter resolves and publishing the pointer text would serve ASCII
  as an `<img>`) is recorded as unobtainable so the row is
  not re-cloned
  for it every fresh fetch; a path the proxy's own gates reject (a non-image, or
  one outside its grammar) is SKIPPED without being recorded — the proxy would
  refuse a request for it whatever the clone held, so it never makes the row cold —
  and a mere failure to WRITE the blob cache is not such a
  refusal and leaves the asset cold to be retried, never recorded. A CLONE-LEVEL
  failure (deleted repo, revoked credential, a forge that hangs to the budget)
  writes no manifest, so the unobtainable record cannot cover it; instead
  `_fetch_owner_tier_store_assets` writes a short-TTL `.clone-failed.json` record
  (`{"at", "reason"}`, the reason a credential-free class label from
  `_redacted_git_failure_class`, never raw git output) beside the row's manifest
  cache, and the prewarm's pre-filter skips a row whose record is younger than
  `_CLONE_FAILURE_BACKOFF` (6 h — several index TTLs of quiet, far below the
  day-scale `_REWARM_AGE`), so a dead row stops stalling the hourly listing fetch
  instead of paying the full clone attempt every index interval. The
  budget-cancellation path writes no clone-failure record (a cancelled row is not
  a dead row; it is only re-ranked),
  a later reaching clone removes the record, and an older or malformed record
  reads as absent so the row is retried once the window lapses. Both sidecar
  records (`.unobtainable.json` and `.clone-failed.json`) are read ONCE through a
  no-follow descriptor (`_read_pinned_sidecar`) whose opened inode is validated
  and whose bytes are bounded by `_MANIFEST_MAX_BYTES`, so a size-check-then-read
  race cannot let a swapped-in oversize or symlinked record be followed or read
  past the ceiling. Without the
  prewarm an `owner`-tier catalog on a credential-only forge installs fine but
  renders every not-yet-installed app as a generic tile with no screenshots — a
  gap in what the operator can see, not in what they trust.

Each list art field a manifest declares (`screenshots`/`screenshotsDark`)
contributes at most `_MAX_LIST_ART_PATHS_PER_FIELD` (12) paths, in declared
order: an owner-tier index is external and can list an unbounded number of
screenshots, and every accepted path is a clone read plus a blob-cache file up
to `_ART_MAX_BYTES`, so one row could otherwise fill the cache. The cap lives in
`_declared_store_art`, which both the copy and the warm check call, so the same
paths are dropped from each — a dropped path can never keep the row cold.

**The blob cache is swept on the manifest-GC schedule.** The prewarm fills
`cache/blobs/<repo_key>/<branch>/<path>` for every declared asset of every
owner-tier row on each fresh fetch, and an index-driven `branch`/`gitUrl` change
or a delisted row writes the asset under a NEW `<repo_key>/<branch>` while no
reader ever derives the old path again — so without a sweep the old bytes live
forever. `_gc_blob_cache_dir` (in `caches.py`, called from `_write_manifest_cache`
alongside `_gc_manifest_cache_dir`) reclaims them age-based: the prewarm
re-publishes a live row's assets on every fresh index fetch and the blob proxy
refreshes a served file's mtime on every cache hit (off the event loop), so a file
stays young by being served OR rewritten and only an orphan ages out. Only
regular files older than every TTL plus `_BLOB_CACHE_GC_GRACE` (wider than the
rewrite interval, so a warm row's bytes are never reclaimed) are removed, then
empty directories are pruned bottom-up. The root chain is opened through
`open_pinned_descendant_dir(config_dir(), ("cache", "blobs"))`, which refuses a
link at `config_dir`, `cache` or `blobs` (a swapped `cache/blobs` is never
entered and nothing in its link target is touched) and then hands the sweep the
pinned `blobs` descriptor — so the walk never follows a symlink, and every
subdirectory below is opened `O_NOFOLLOW` relative to its parent fd (a symlinked
directory is neither descended nor removed) with every removal `dir_fd`-relative;
the by-name fallback `lstat`-refuses a link at each component. The sweep never
acts outside the pinned root, tolerates per-entry `OSError`, examines at most
`_BLOB_CACHE_GC_MAX_ENTRIES` entries per call — debited BEFORE each entry is
dispatched on type, so one oversized directory is never fully listed — and
descends at most `_BLOB_CACHE_GC_MAX_DEPTH` (16) directories deep, leaving a
deeper chain for a later sweep (logged once) so an agent-writable tree cannot
drive it into unbounded recursion. The remainder is left to later
manifest-cache writes, the only way the tree grows, with no drain guarantee: a
stable live prefix that fills the entry budget on every call can keep an expired
tail from ever being reached.

**The post-budget cleanup is bounded, and an over-budget cleanup is detached.**
`_PREWARM_BATCH_BUDGET` (20 s) is the clone-cancellation deadline, not a ceiling
on the wait: after it fires the in-flight clones are cancelled and each
`_fetch_owner_tier_store_assets` runs its `finally` → `_rmtree_force_settled` (a
process-group kill plus a scratch `rmtree`), which is otherwise unbounded, so a
hanging forge on a slow filesystem stalls a cold App Store load for tens of
seconds. The batch's cancellation/cleanup phase is wrapped in its own
`_PREWARM_CLEANUP_BUDGET` (twice `checkout._KILL_GRACE_PERIOD`, whose single kill
grace is the floor — a value below it would abandon cleanups about to finish),
and a cleanup still running at that deadline is DETACHED into a background task
(retained in `_PENDING_PREWARM_CLEANUPS` so the loop does not GC it, self-removing
on completion) so the listing request returns. The detached `rmtree` is
idempotent over its system-tempdir scratch dir, so finishing later is safe. A
cleanup that settles within the budget is not detached.

Four properties keep the tier from becoming a hole, and none is optional:

- **It cannot widen the reachable host set.** Every clone still passes
  `is_clone_host_trusted` first. The tier only decides whether credentials are
  offered to a host that gate already allows. Git LFS stays on that host too:
  every registry git spawn carries `-c lfs.url=<endpoint derived from the clone
  URL>` (`git_targets._lfs_endpoint_pin_argv`), which outranks a repository's
  committed `.lfsconfig`, so its `lfs.url` or `remote.<name>.lfsurl` cannot send
  the checkout's smudge step to another address.
- **It is never index-supplied.** `_registry_trust_tier` reads the
  build-pinned registry row. A `trust` key on an index ENTRY
  is ignored — otherwise a hostile index would grant itself credentials. The
  freshly fetched index is authority for the URL only, never for the tier.
- **It fails closed.** An unrecognised value reads as `index`; so does an
  unknown registry name and any lookup failure. An unreachable or unparseable
  fresh index refuses the escalation rather than falling back to the cache. Only
  the exact token, freshly confirmed, grants.
- **It is audited in both directions, without carrying the credential.** Grants
  emit `_sel_credential_decision(..., granted=True)` under distinct operation
  names, so the same-repo ground and the tier are separable in the log. REFUSALS
  are recorded too, and are the more interesting record: `_owner_tier_confirmed`
  returns False when a fresh read of the registry's index does not list the
  coordinates the local row claims, which is what a poisoned cache looks like from
  here — left to a rotating log alone, the one event an incident responder wants
  is the one that ages out. Only a decision on an ATTEMPTED escalation is
  recorded: a default-tier registry or a bundled entry is not a credential
  decision, and recording it would put a row in SEL per browse and bury the
  refusals that matter. A clone URL is index-supplied and may
  embed `user:token@`, and the SEL trail is dashboard-readable and persistent, so
  `_redact_url_userinfo` strips userinfo from every logged URL. Userinfo is
  removed rather than the whole URL: a record saying "credentials were offered to
  clone THIS" is worth little if it cannot name the repository, and a bare host
  cannot tell two repos on one forge apart.

**A registry name claimed by two different repositories is refused outright.**
The on-disk index cache is keyed by the registry's full source identity —
`name|normalized credential-free repo|branch` — so an operator repointing a
registry misses the former source's cache by construction. The same source
coordinates are used by every reader and writer; changing the repo or branch
therefore cannot make the new source serve the old source's cached rows.

The build-pinned/config collision rule remains a control-plane ownership rule,
not a cache-isolation mechanism. A build-pinned name carries build-owned trust
and review metadata, while an operator row with that same public name claims a
different source. Silently choosing either row would hide the other claimant
and make the public `_registry` attribution ambiguous, so
`_effective_registries` serves NEITHER row and logs both claimants. Same name,
repo, AND branch is not contested: the pinned row supersedes an operator row
that already agrees with it. `PUT /api/apps/registries` refuses to create a
conflicting claim, so the case that reaches this rule is a `config.json` that
predates the build pin.

**`owner` has exactly two sources, and `config.json` is not one of them.**
`_registry_trust_tier` resolves the tier from `AppsLoader.default_registries()`
for a build-pinned row, and from the operator's keystone grant
(`registry_trust.json`, `config.registry_trust_path`) for a hand-configured row;
a row in `config.json` reads as `index` no matter what it declares. The reason
is that `config.json` is an ordinary settings file: the sandbox seals it
read-only against an in-sandbox shell (`sandbox._CREW_READONLY_LEAVES`), but it is
not owner-gated — the config PATCH, `kirocrew config set`, an unsandboxed spawn
and, on Linux, the rename-detach window after a gateway save all still reach it
(see [security](security.md), runtime-config seal). So a tier read from there
would not be an operator's assertion at all. A write through any of those
paths could mint `owner`, and the *same* write also adds its
chosen host to `_configured_registry_hosts()` and lets it control the index that
`_owner_tier_confirmed` re-fetches: every layer downstream of that decision would
already be satisfied by the one write that started it. `default_registries()`
ships in the wheel, so a pinned `owner` tier is a claim the build makes and the
agent cannot forge.

**The operator grant (`registry_trust.json`).** Settings > Security lists the
operator's configured registries and lets the operator grant each one `owner`
trust; the dashboard writes `POST /api/security/trusted-registries` (revoke:
`…/trusted-registries/revoke`, snapshot: `GET …/trusted-registries`, handlers in
`dashboard/handlers/security_trusted_registries.py`). The grant is on the same read+write keystone
floor as `denied_commands.json` — `security._CREW_SECRET_LEAVES` (the agent's
file tools refuse it), `sandbox._CREW_READONLY_LEAVES` and
`_CREW_CHILD_WITHHELD_LEAVES` (the OS sandbox mounts it read-only / withholds it
from a child) — and the two write endpoints are owner-gated
(`require_owner_dashboard_request`), so the agent can reach the grant through no
leg; the snapshot read stays open to any authenticated dashboard caller, like
every other read in the module. The keystone read is TOLERANT of the sandbox's
own pre-creation: the sandbox materialises this leaf as an empty `{}` document
(`sandbox._CREW_PRECREATE_READONLY_FILE_LEAVES`), so the strict mutation read
treats an empty object exactly like an absent file — the versioned-empty store —
and the FIRST grant lands rather than being refused as a wrong-version document.
A NON-empty document is held to the schema: only a version-1 document whose
`owner_trusted` is a list parses; an unknown `version`, a dict-shaped
`owner_trusted`, or any other shape is refused. The read/write core lives in
`apps/registry_trust.py`, a leaf both `dashboard/handlers/security_trusted_registries.py` and
`apps/routes_registry.py` import (the security handlers top-level import `apps.routes`, so the
writer cannot live there without a cycle). Properties that carry the design:

- **Keyed by REPOSITORY, never by name.** `_granted_owner_repos` returns a
  `frozenset` of credential-free repo URLs and `_operator_granted_owner` matches the
  config row's `repo` with `_same_git_target`. A grant keyed by name could be
  redirected at any index by rewriting the row's `repo` in agent-writable
  `config.json`; keyed by the URL the operator saw when granting, a rewritten row
  simply stops matching and is `index` again. Renaming the row keeps the grant,
  and so does changing its branch: the grant covers every ref of the repository.
  Keying on (repo, branch) would not narrow anything: whoever can create a branch
  in the granted repository can rewrite the granted branch too, so the branch is
  not a separate trust decision. The grant confirm says so, and
  `TestTheGrantCoversEveryBranch` pins a branch rewrite as accepted.
- **Configured rows only; pinned rows refused.** The grant endpoint accepts a
  `repo` only when it is one of the operator's own `config.json` rows (a decision
  about a registry the operator can see, never about an arbitrary URL) and
  refuses a build-pinned registry's repository, whose tier is the build's to
  state; the runtime reader ignores such a grant as well. Every malformed shape of
  the file — not JSON, wrong `version`, a credentialed or unsupported key — reads
  as no grants.
- **A removed row's grant stays visible.** Removing a registry (in the editor or
  by a direct `config.json` edit) does not touch the keystone. The snapshot lists
  every stored grant whose repository matches no config row as its own
  `served: false`, `not_served_reason: not_configured`, `granted: true` row with a
  Revoke, so a dormant grant is never alive AND invisible. The grant endpoint holds
  the shared config lock (`_get_config_lock`) across its config re-read and
  keystone write, so a grant cannot validate against a row that is being removed.
  Every keystone read runs off the event loop.
- **A symlinked or hardlinked keystone confers no trust.** The sandbox's
  read-only mount seals the one path the keystone was mounted on, not its inode,
  so a keystone that is a symlink (its name lives in the writable data home) or a
  regular file carrying a second hardlink (the alias is a different, unsealed
  path) survives the seal while a sandboxed process can still rewrite the bytes a
  grant is read from; `sandbox._warn_if_alias_backed` only warns. The alias
  refusal (`registry_trust._refuse_keystone_alias`) opens through
  `platform_compat.open_file_no_reparse` — which refuses a symlink or Windows
  reparse point at the final component in the same operation that opens it — then
  `fstat`s that descriptor and refuses `st_nlink > 1` or a non-regular file,
  raising `RegistryTrustCorruptError`, WITHOUT reading any bytes. The decoding
  reader (`registry_trust._read_keystone_text_no_alias`, reached by every strict
  read and so by the grant and revoke writers, AND by the clone-time consumer
  `sources._granted_owner_repos`, which treats the refusal as "no grants in
  force") calls that alias check and then decodes UTF-8. So a linked keystone
  reads as corrupt: the Security-page snapshot carries `corrupt`/`corrupt_detail`
  and the writers refuse to mutate the aliased inode.
- **Two config rows under one identity key are both served, each on its own
  grant.** `config.json` is an ordinary settings file, not owner-gated, so two
  rows sharing one identity key
  (`_registry_identity_key`, casefolded) can coexist; both stay listed as on a
  build without grants. Every credential path reads the tier off the row object
  whose index it fetches (`_owner_tier_confirmed`, the store-art prewarm, the
  snapshot), never by re-resolving the name, so a sibling row cannot borrow
  another repository's grant.

A grant or revocation expires the registry's index cache (`_expire_cache_file`),
so the next store listing re-reads the index under the new tier rather than
waiting out the TTL. `GET /api/apps/registries` reports the tier in force, so a
granted operator row shows `owner`; it carries no served-state fields. The `GET …/trusted-registries` snapshot
reports per row `served` (whether the merge lists it) with a `not_served_reason`
(`pinned_name` / `not_configured`) when it does not, `granted`
(whether a stored grant names its repository, independent of `served`), and
`trusted`; a stored grant whose repository matches no config row is surfaced as
its own `served: false`, `not_served_reason: not_configured`, `granted: true` row
so it can be revoked rather than re-arming. A top-level `corrupt` flag is set when
the keystone will not parse.

**On-disk shape: a version-1 list.** `owner_trusted` is a JSON LIST of
credential-free repo URLs at `version` 1 (`_REGISTRY_TRUST_VERSION`); the grant
is the entry itself, because SEL already timestamps each grant, so there is no
per-repo record body for any reader to consume (`_granted_owner_repos` returns a
`frozenset[str]`). Version 1 is the only shape a reader accepts: an unknown-version
document, or one whose `owner_trusted` is a dict rather than a list, is corrupt
and reads as no grants (the schema is validated in one place,
`_owner_trusted_repos_from_record`, which the tolerant runtime read and the strict
mutation read share). The blast radius is the pinned `owner` tier's: the registry's authors choose which of
the operator's reachable private repositories are cloned with the machine's git
identity, which is what the grant dialog says before it writes.

**A corrupt keystone is visible.** When `registry_trust.json` will not parse (bad
JSON, an unknown version, the wrong `owner_trusted` shape — the alias case too),
the grant/revoke writers refuse to mutate it. `build_trusted_registries_snapshot`
reads it strictly first and carries a top-level `corrupt`/`corrupt_detail` with
every row `trusted: false`, and the Security page shows a notice. No product
writer produces a corrupt file, so there is no in-app reset: the operator fixes or
deletes the file, and the error messages say so.

**Two axes, kept separate: `trust` and `review`.** `trust` answers "may this
registry's apps clone with this machine's git credentials?"; `review` answers
"how thoroughly were these listings reviewed before publication?" and is
display-only. A `curated` registry at the `index` tier still clones
credential-free, and a `community` one at the `owner` tier still clones with
credentials — collapsing the two would make "we read the listings" hand out a
credential. `review` is one of `""` / `"curated"` / `"community"`, and `label` is a
display name shown instead of the `name` id. Both are build-only for the same
reason `owner` is: `GET /api/apps/registries` reports them empty on operator rows
and the PUT drops them, so a write into `config.json` (sealed read-only against an
in-sandbox shell, but an ordinary settings file to every other writer) cannot stamp
a source "Reviewed by the Kiro Crew team". An unrecognised `review` DEGRADES to `""` (no
claim) and is logged at error level; it never drops the pinned row. This list
also feeds index fetch, the trusted-host allowlist and install, so dropping would
let a typo in a display field take a whole registry offline — its apps gone from
the store, its installs failing, its host out of the clone-trust set. Degrading
is not the falsely-reassuring outcome it looks like: `""` is what a build that
never set the field renders, so a mistyped `community` shows an unbadged row
rather than a trusted-looking one. `label` never
replaces `name`: the id keys the index cache path and every installed app's
`_registry` tag, so renaming would orphan installed apps.

Consequences worth stating, because they close off designs that look reasonable:

- The tier is only honoured for a registry that is BOTH build-pinned and in force.
  A name contested between a pinned row and a config row is served by neither, so
  reading the tier off the pinned list alone would keep granting `owner` for a
  registry whose apps are not being listed.
- `PUT /api/apps/registries` **refuses** `trust: "owner"` rather than storing it,
  granted or not. `GET` reports the tier in force (an operator grant reads
  `owner`), and the dashboard sends back only each row's name, repo and branch,
  so nothing is echoed. A stored operator row's tier is always `index`.
- No dashboard control writes the tier, and adding one would not help — the
  question is not how the value is typed but whether the file it lands in is
  agent-writable.

The API reports pinned registries under a separate read-only `pinned` key rather
than inside `registries`, because `PUT /api/apps/registries` replaces that list
verbatim: folding them in would let a dashboard round-trip persist an edition
default into the operator's `config.json`, where a later edition change could no
longer move it. `PUT` stores `trust` only as `index` and refuses `owner`, so a round-trip has no
operator tier to downgrade: an operator's `owner` lives in `registry_trust.json`.

Writers: `apps/registry_pipeline/sources.py` (`_effective_registries`,
`_pinned_registries`, `_registry_trust_tier`, `_is_owner_designated_repo`,
`_sel_credential_decision`), `apps/registry_pipeline/indexes.py`
(`_owner_tier_confirmed`), `apps/registry_pipeline/subprocess_env.py`
(`anonymous_git_env`), `platform/interfaces_structural.py`
(`AppsLoader.default_registries`), `config/integration_sections.py`
(`ExternalRegistryConfig.trust`), `apps/routes_registry.py` (`handle_registries`).

### 15.1 Registry default installs

A registry can ship an app already installed, the way `_DEFAULT_ON_BUILTINS`
ships a builtin already enabled. Two switches, held by two owners, must both be on:

| Switch | Where | Owner |
|---|---|---|
| `"allowDefaultInstall": true` | the registry's `AppsLoader.default_registries()` row | the build |
| `"defaultInstall": true` | the app's row in that registry's `app-registry.json` | the registry's reviewers |

`"defaultEnabled": false` on the app row installs it disabled. Only a literal
`true` turns either switch on. After the dashboard listener serves,
`apps/default_installs.py::reconcile_default_installs` runs as a tracked
background task. For each opted-in registry it fetches the index fresh, then
installs each marked app whose name is not yet in
`agent.apps_default_installs_applied`: `install_from_registry`, then activation
the way `kirocrew app enable` does it. The pass calls `enable_app` (the guarded
transition that applies the `apps` governance ceiling and the admission policy)
and registers resources and starts the backend only when it succeeds. Like the
CLI enable it runs no `onEnable` and leaves hook loading to the hook reconciler.
The default-install path creates every new record disabled (`start_disabled`),
including self-managed records, and only a successful `enable_app` enables it.
A crash, cancellation or failure before that transition therefore leaves a
disabled record, which the next boot hands off as installed: fail closed, with
the owner able to enable it. For `defaultEnabled: false`, pending session-approval
consent, or a refused enable, the record stays disabled and is marked handled,
because the owner's decision is not an install failure. An app awaiting
session-approval consent also stays suspended. An install failure is returned
unchanged and leaves the attempt unmarked; the pass keeps its grant if the
record landed, and the next boot hands that record off without enabling it.

Installing registry code needs an execution grant, so the pass records one on the
operator's behalf. Every rule below exists because of that:

- **The build opts a registry in, never `config.json`.** The registry must be
  build-pinned, in force (not contested by an operator row) and at the `owner`
  tier. `trust: owner` alone is not enough, because an edition may pin a
  community registry at `owner` too (§15): `owner` says the index is under change
  control, not that its listings may install themselves.
- **The flag is read from a fresh fetch** (`_fetch_and_cache_external_registry`),
  never from the index cache, which is agent-writable. A failed fetch installs
  nothing from that registry and retries next boot.
- **Install acts on the fresh row.** The row `get_registry_app` resolves must
  carry that registry's `_registry` tag and the fresh row's exact clone
  coordinates (`_install_coordinates`), so a same-named seed, catalog or operator
  row that resolves first is refused, not installed. The install then receives the
  fresh row itself (`install_from_registry(..., resolved_entry=...)`) instead of
  looking the name up again, so nothing it executes (`detectInstalled`, the clone
  coordinates) can be swapped in the cache between the check and the use.
- **The grant is the consent dialog's grant.** `apps_trusted` plus
  `apps_trusted_repositories[name]` bound to the normalized repository, so a later
  repository change is refused at install and re-prompts like any other grant. A
  builtin name is refused (a grant on it would be inherited by a later third-party
  app of that name). An existing grant bound to a different repository is never
  overwritten. When `config.local.json` owns a trust key a base grant would be
  inert, so the grant writer (`_mutate_agent_config`) refuses up front with
  `TrustSettingOverlayOwned`, nothing is written, and the pass returns
  `grant_refused` for that app.
- **One success, then hand off.** The name is added to
  `agent.apps_default_installs_applied` after a successful install, or straight
  away when the app is already installed (its enabled state and grant untouched).
  A marked name is never handled again, so uninstalling or disabling sticks, and
  removing `defaultInstall` later stops new installs without removing old ones. A
  failed or cancelled install withdraws only what the pass added (the repository
  binding, the name grant unless the operator already held a legacy one, and it
  puts back a local-source marker the grant removed) when no record landed. It
  leaves the name unmarked so the next boot retries. If a record landed, failure
  or cancellation keeps its grant and the next boot hands it off as installed.
  Cancellation shields that grant cleanup before the task ends. The
  per-boot cap of 32 counts only names not yet handled. The marker is not a
  trust key, so it is written outside the trust-overlay refusal (same config
  lock, file lock, corrupt-file refusal and cache invalidation): an operator
  who keeps a grant in `config.local.json` still gets the app handed off.
- **A corrupt `config.json` installs nothing.** The loader reads a corrupt file as
  defaults, so the applied list looks empty. The grant write goes through
  `update_config_locked`, which refuses a corrupt file, and install runs only after
  that write.

The marker lives in `config.json` rather than a new data-home file because it sits
beside the grants it guards and inherits their disposition: sealed read-only
against an in-sandbox shell (`sandbox._CREW_READONLY_LEAVES`), written only by the
settings surfaces outside the seal. The field is read at point of use, so it needs
no live applier. Completed, failed and refused installs are SEL-audited as
`app_default_install`.

Writers: `apps/default_installs.py`, `apps/registry_pipeline/install.py`
(`install_from_registry`'s `resolved_entry` and `start_disabled`),
`apps/manager_external.py` (`register_external_app`'s `start_disabled`),
`platform/interfaces_structural.py`
(`AppsLoader.default_registries`, the `allowDefaultInstall` key),
`config/sections_agent.py` (`apps_default_installs_applied`),
`dashboard/server_runtime/app_platform.py` (`_kick_default_app_installs`).

## 16. Store guidance and product screenshots are manifest-owned

An App detail page carries three different kinds of information and does not
substitute one for another:

- `highlights` describes capabilities;
- `useCases` says when an operator should reach for the App;
- `configuration` says how to make it usable, including prerequisites that live
  outside the page (provider CLIs, credentials, desktop shell, or another App).

All three remain English in `app.json` so catalog-less consumers such as the CLI
print meaningful copy. Builtins resolve them through the frontend catalogs; the
manifest/catalog sync gate derives `use_case_N` and `configuration_N` keys and
requires the English values to stay byte-identical. External apps fall back to
their manifest copy because a third-party app id is not first-party provenance.

Store artwork and proof are likewise distinct. `heroImage*` is illustrative
banner art, while `screenshots*` must be a capture of the real App UI. The detail
page prefers the wide `heroImageDetail*` banner when present and renders the
screenshot gallery independently. Registry manifests project `useCases` and
`configuration` as display metadata and rewrite repo-relative screenshot and
hero paths through the same-origin blob proxy. That rewrite (`_merge_manifest`,
via `_store_asset_path`) first joins each art path under the entry's
`subdirectory` — the directory `app.json` was read from — because the blob
route resolves `path` against the repo root: a monorepo entry's
`ui/icons/app.png` is served from `apps/<name>/ui/icons/app.png`, and the bare
path 502s. The join is the store-card reader's alone; the manifest field keeps
its meaning, because the installed-app reader below resolves the same value
against the install directory. It preserves containment rather than re-deriving
it: a `subdirectory` the lexical gate rejects is not joined, an absolute path or
URL is left untouched, and no normalisation happens, so a `..` in the asset path
still reaches the blob route's own rejection.

`links` is the one store field that is a clickable outbound URL, so it is
checked rather than copied. `apps/store_links.py` (`sanitize_links`) owns the
rule: at most 6 entries, a label of 1 to 40 plain-text characters, a URL of at
most 2048 characters that is `https:` with a host, no userinfo and no port other
than 443. A bad entry is dropped with one log line and never fails the manifest.
Every reader goes through it: `AppManifest.from_dict` for an installed app,
`_merge_manifest` for a registry row, and `official_catalog._curated_links` for
a catalog row. There is no host allowlist; the Details card
(`AppDetailLinks.tsx`) re-applies the rule to the row it receives, shows each
URL's host under its label and opens it in a new tab with
`rel="noopener noreferrer"`. An app with no `links` renders as before.

**Where the detail page's code lives.** `website/src/pages/AppDetailPage.tsx` is the
page and its only import path: it loads the app (`load()` resolves the art fields
described here), holds the page's state, and renders the actions and the info
cards. Seven owners beside it never import it. `AppDetailPageArt.tsx` renders the
art, `HeroBanner` and `ScreenshotGallery`, each with its local-art second chance and
the same-origin gate on that fallback, so new work on the banner, the gallery or its
lightbox goes there. `appDetailPageTypes.ts` holds the page's view model (`AppInfo`
and the manifest and registry-row types it joins), which is where a new view-model
field goes. `appDetailPageLabels.ts` holds the display words for the installed
record's origin, resources and lifecycle values. `AppDetailPageMcpServers.tsx` renders
the MCP Servers card, `AppDetailPageLocalOnlyNotice.tsx` and
`appDetailPageLocalSwitch.ts` the notice and the way on from an
`app_trust_local_only` refusal, and `appDetailPageStagedGrants.ts` what the
approved-grants set holds back.

**An INSTALLED app's art is served from its own install directory, not the blob
proxy.** `GET /apps/{name}/art/{path}` (`handle_app_art_file`) reads the bytes
the install itself wrote, and the four surfaces that render an installed app's
art — the left rail and command palette (`appNav`), the Library card, the Updates
worklist, and the detail page — resolve through `installedArt` /
`installedArtList`.

The proxy reaches those same bytes by a **git clone gated by an SSRF allowlist**,
which is the wrong mechanism for a file already on local disk and has a visible
failure mode: the allowlist is warmed by a network fetch a page render can
outrun — the Library card list gates only on the installed-apps query while the
catalog fetch rides the separate store listing — and an `<img>` does not retry a
403, so a catalog-listed app's art vanished for that paint. Reading the file has
no ordering, needs no network, survives a CDN outage, and names no host. It also
takes the repo identifier off the art path: an app with no registry row, no
manifest `repo` and no recorded `sourceUrl` renders its real icon instead of the
generic box.

Two narrowings against `handle_app_ui_file`, whose shape this follows:

- **Images only** — `_ART_IMAGE_EXTENSIONS`, which is deliberately NOT
  `_ALLOWED_EXTENSIONS`: that set (the UI-bundle route's) admits `.json`, so
  reusing it on a route rooted at the install directory would also serve
  `installed.json` and `app.json`, a widening paid to show an icon. The blob
  proxy screens on the same set, and that parity is load-bearing rather than
  incidental — this route REPLACES the proxy per surface, so a file one serves
  and the other refuses would make the same app's art render or 403 depending
  only on whether it happens to be installed. One set, pinned by
  `test_both_art_paths_screen_on_the_SAME_extension_set`, which asserts on
  MEMBERS so a duplicate under any new name fails.
- **Declared paths only** — the path must equal one the manifest names
  (`iconPath`, `heroImage`, `heroImageDetail`, `screenshots`, and their `Dark`
  variants, with a leading `./` normalized off). The manifest, not the request,
  chooses the file, which is what lets the route carry no traversal reasoning of
  its own. Containment is still checked, because a manifest is the app's own
  untrusted content and a declared value is not evidence the file lands inside
  the directory. Undeclared, escaping and missing all answer one 404, so a probe
  cannot map a manifest's declarations by status.

The containment check catches `OSError`, `RuntimeError` and `ValueError`, not
`ValueError` alone. `Path.resolve()` raises `RuntimeError` — not an `OSError` —
on a symlink loop, so a declared self-referential link (or a mutual pair) would
otherwise leave the handler as a 500 on a route whose every other refusal is a
clean status; the app that plants the link is the one whose art this serves, so
that input is exactly what the endpoint reads. None of the three is a different
ANSWER: all mean the path is not servable, which is the same 404 as undeclared
and missing. The publisher's `EditorialAssets.add` in KiroCrewApps documents the
same `RuntimeError` trap from the other side of the same operation.

**The route serves BYTES read under a pinned descriptor, not a path.** Validating
a path and handing it to `web.FileResponse` opens it a SECOND time, so the app that
owns the install directory can swap a declared name for a symlink between the check
and that open and have the gateway read the target instead — and the gateway is not
sandboxed, so that launders a read the app's own code can be refused. Checking a
path and then acting on a re-resolution of it is worse than not checking, because
it reports success.

So `_read_declared_art` does one open through `pinned_fs.open_in_pinned_parent`
(one `openat` per component, each carrying `O_NOFOLLOW`), validates the
**descriptor** with `fstat`, reads from it, and the handler serves those bytes.
Three consequences worth stating:

- A symlink at the declared final name is refused **even when its target is a
  legitimate file inside the root**. It is the indirection that is refused, not the
  destination, because only the indirection is swappable.
- Containment on the resolved parent is still required and is not redundant with the
  pinned walk. `pin_parent`'s contract is explicit that a component swapped BEFORE
  the parent was resolved is followed by that resolution, so an ANCESTOR that is
  already a link is refused by the containment check alone.
- The bytes are held rather than streamed, so `_ART_MAX_BYTES` caps what one
  declared file can make the gateway buffer, and the `ETag` is derived from the
  descriptor that was read rather than from a second stat of the path. `no-cache`
  means the browser revalidates on every load and the rail renders on every load, so
  without that validator each load would be a full 200 instead of a 304.

On Windows the pinned walk is unavailable (no `O_NOFOLLOW`, no descriptor-relative
open), so the route refuses any reparse point between the root and the target and
then opens by path. That narrows the window rather than closing it, and it narrows
it against what the platform actually permits: creating a FILE symlink there needs
elevation (the reason `platform_compat.symlink_or_junction` exists), so the
reachable swap is a junction on an ancestor, which the reparse-point probe covers.

**Every guard tuple around a path operation carries `ValueError`, and that is not
redundant with `OSError`.** `os.open` raises `ValueError` — never an `OSError` — for
a name the OS layer cannot encode, and there are two reachable classes: an embedded
NUL (`ValueError`) and a lone surrogate (`UnicodeEncodeError`, a `ValueError`
subclass). Such a name survives every earlier check, which is what makes it
reachable: the extension allowlist reads the suffix AFTER the bad byte
(`bad\x00.png` → `.png`), and containment resolves the PARENT, which is clean when
the bad byte sits in the final component. So the open is the first thing that
touches it, and uncaught that is a 500 on a route whose every other refusal is a
clean status.

The guard is on the EXCEPTION, not on the character, and the surrogates are why:
screening NUL at the door would admit every one of them. Three sites need it — both
opens and the `realpath` on the parent — and each is pinned separately, because a
mutation on one reddens only its own cases. The Windows branch needs a test that
forces `supports_pinned_walk()` False, since on a POSIX runner that branch never
executes and its guard is exercised only by such a test.

**The descriptor check is `S_ISREG` AND `st_nlink == 1` AND the size cap**, and the
nlink half is the only one that can see a HARDLINK. An alias shares its target's
inode, so every path-based guard is blind to it: `is_symlink()` is False, `realpath`
yields the alias's own name so containment passes, and `O_NOFOLLOW` has no link to
refuse. Without the gate, a declared `assets/icon.webp` hardlinked to a
file outside the install directory would open cleanly, report `S_ISREG`, sit under the
cap, and have its bytes served with a 200 — laundering, through an unsandboxed
gateway, a read the app's own sandboxed code can be refused. Every other
descriptor-validated read in the tree applies the same gate (`memory_files.py`,
`memory_stores.py`, `onboarding_scan.py`,
`pinned_fs.copy_file_pinned`), so this route
was the outlier rather than a new rule.

Spelled inline rather than through `pinned_fs.refuse_hardlink_alias`, which is the
same check behind an exception: that helper CLOSES the descriptor before raising and
this function closes in a `finally`, so routing through it would double-close — and a
reused descriptor number makes that worse than the bug it fixes. The sibling sites
spell it inline for the same reason: their refusal is a return value, not a raise.

**The response carries its own `Content-Security-Policy` and `nosniff`, and the CSP is
load-bearing rather than decoration.** `.svg` is in the allowlist because an SVG in an
`<img>` is script-inert — but a TOP-LEVEL NAVIGATION to an art URL makes the response a
DOCUMENT on the dashboard's own origin, and the dashboard's `_BASE_CSP` is deliberately
permissive there (`script-src 'self' 'unsafe-inline'`, so widget and MCP-app iframes can
run inline script). It would therefore NOT stop a scripted SVG an app declared as its
art, and same-origin script reaches the authenticated dashboard API with the viewer's
session.

So the handler answers with `default-src 'none'; sandbox`: `sandbox` with no tokens
gives the document an opaque origin and no script, and `default-src 'none'` stops it
fetching anything. A response CSP does not apply when the bytes are consumed as an
`<img>` subresource, so the store's own rendering is unaffected. `nosniff` is part of
it because the `Content-Type` is derived from the EXTENSION, not the bytes — without it,
art named `.png` whose content is markup could still be sniffed into a document.

Set on the response rather than in the middleware because
`dashboard/server_runtime/security_headers.py`'s security-header policy uses `setdefault` precisely so a
handler can tighten its own answer. Applied to EVERY art response, not only `.svg`: a
per-extension shortcut is one `if` away from a gap, and a mutation that narrows it to
`.svg` is one of the cases pinned.

`handle_app_ui_file` follows the same contract as this route: `_open_ui_file` opens the
declared file through `pinned_fs.open_in_pinned_parent`, gates the descriptor on
`S_ISREG`, `st_nlink == 1` and `_UI_MAX_BYTES`, and the handler streams from that
descriptor and answers with the same `default-src 'none'; sandbox` policy and `nosniff`.
It differs in serving the wider `_ALLOWED_EXTENSIONS` set (`.js`/`.json`/`.mjs`/`.css`/`.map` and fonts)
and in being UNAUTHENTICATED, which is why it streams in `_UI_STREAM_CHUNK` pieces
instead of buffering for unapproved apps. Every UI file of an app with a startup
approval is buffered: `startup_modules.approved_module` reads it once from the pinned
descriptor (at most `_UI_MAX_BYTES`) and compares those bytes' SHA-256 to `files[rel]`.
The stored `digest` must equal SHA-256 over the map's sorted `rel + NUL` and raw file
hashes. Both the tree inventory and record map are limited by `_MAX_UI_FILES` (4,096).
The parser rejects an over-cap map before validating entries or recomputing its digest;
the approval writer runs that same parser before storing a record. Invalid entries
name the offending path. App-list admission inventories once, refuses differing path
sets without file reads, and stops at the first mismatching file or size-cap error.
No other UI file is opened during serving, and stat metadata is never a cache
key. The handler sends exactly the checked buffer; its ETag carries the approved
digest. Verified responses omit `Last-Modified` and require that ETag for a 304;
a wildcard returns the full verified bytes. All served types, including images and
fonts, take this check. Startup mounts use `/apps/<name>/ui/startup:<digest>/<entry>`,
with the digest supplied only on an admitted app-list row; the mount key includes
name, version and digest. Relative imports inherit the prefix, which requires a
current approval with that digest, including after revocation or re-approval.
The route strips a strictly validated prefix before applying the same path,
extension, containment and descriptor guards. Absolute imports, climbs out of the
prefix and fetch-and-eval in already-approved code can reach ordinary UI URLs.
Only ordinary URLs with an absent record leave serving unchecked. Unknown, changed or unavailable
files, unreadable records, missing `files` or inconsistent maps answer 409 with
`code`, `reason` and `remedy`, never file bytes. Unsafe app names retain 404 with no
reflected remedy; refusal logs quote request paths and exceptions. The remedy names
`kirocrew app startup <name>` to approve the current code and
`kirocrew app startup <name> --revoke`, which also works without a declared startup
entry. The app-list reader uses the same parser but treats these faults as no
approval (`needs-approval`). The eight permits bound concurrent reads, hashes and
checked buffers; the file-count cap bounds per-entry map validation
([security](security.md), *App startup-module approvals*).

**Text files go gzip-encoded.** A `_GZIP_EXTENSIONS` file (`.mjs`/`.js`/`.css`/`.json`/
`.svg`/`.map`) of at least `_GZIP_MIN_BYTES` is sent `Content-Encoding: gzip` when
`Accept-Encoding` admits gzip with a non-zero weight (`_accepts_gzip`): an explicit
`gzip` entry decides, `q=0` included, and `*` counts only when gzip is not named, so
`gzip;q=0, *` gets identity. Each
streamed chunk passes through one per-request `zlib` compressor off the event loop, so
memory holds one chunk plus the compressor's state and, for approved apps, the checked
file buffer and its response reader. The body goes chunked (its
length is not known up front); the `remaining` cap still bounds the bytes read. A file
that hits EOF short of its validated size (truncated under the descriptor) aborts the
connection instead of finishing the gzip member, since no `Content-Length` would expose
the short body. The
encoded bytes are their own representation: their ETag carries a `-gz` suffix, so an
identity validator never answers 304 for them, and every compressible type answers
`Vary: Origin, Accept-Encoding`. Images and fonts are already compressed and go as
they are. Why it matters: a self-bundled link-preview entry can be megabytes, and on a
slow remote link the raw bytes outlast the frame's `READY_TIMEOUT_MS`; the frame is
then torn down mid-download, the partial module is never cached, and every later
hover starts the same download again and fails the same way (§18a).

`/api/apps/blob` (`handle_blob_proxy`) serves registry art, `.svg` included, through
`web.FileResponse` from a cache the gateway itself wrote, not an app-owned install
tree. It answers with the same `default-src 'none'; sandbox` policy, because those
bytes come from a registry author's repo and a top-level open would otherwise run
them as a document on this origin.

**`O_NONBLOCK` is in the open flags because it is what makes those checks
reachable.** Opening a FIFO blocks until a writer appears, and the handler runs inside
`asyncio.to_thread` — so an app declaring a FIFO as its icon path parks a thread-pool
worker forever, and enough such requests starve every other blocking call in the
gateway. The descriptor checks cannot help, because the block happens BEFORE `fstat`.
Measured: the open hangs indefinitely without the flag and returns immediately with
it, after which `S_ISREG` refuses the FIFO; on an ordinary file the flag changes
nothing. Its guard test bounds itself with `asyncio.wait_for`, so a regression fails
the suite instead of hanging it.

**`iconUrl` is not an art path, and the frontend must not treat it as one.**
`_ART_MANIFEST_FIELDS` carries `iconPath`/`iconPathDark`, never
`iconUrl`/`iconUrlDark` — because for a FETCHED app `iconUrl` is ignored by design,
so a publisher cannot name a host the client would load. A surface that built
`/apps/<name>/art/<relative iconUrl>` would therefore produce a URL this route
refuses by construction: a guaranteed 404 dressed as a fallback, and an internal
contract disagreement where the frontend asks for what the backend cannot answer.

So `useHeroArt` exposes two resolvers and the caller picks by what the field MEANS,
not by which happens to be imported:

| helper | reads | relative value | absolute same-origin value |
|---|---|---|---|
| `installedArt(path, name)` | `iconPath`, `heroImage*`, `screenshots*` | `/apps/<name>/art/<path>` | passed through |
| `clientLocalArt(path)` | `iconUrl`, `iconUrlDark` | **refused** | passed through |
| `installedIcon(path, url, name)` | both icon fields, in that ORDER | — | — |

Both route through the one `classifyManifestArt`, so the cross-origin refusal rules
cannot drift between them. `clientLocalArt` refusing a relative value is what keeps a
builtin's absolute `/app-assets/…` working (its primary path) without inventing an
art URL for a field the backend never declared.

`installedIcon` exists because the two-term icon rule is needed at eight call sites
(rail, command palette, Library card, Updates list, detail page — light and dark each)
and spelling it out at each one is not stable: four of them resolved `iconPath` first
and four resolved `iconUrl` first, so a manifest declaring BOTH wore one icon in the
rail and a different one on its own Library card. Nothing goes red, because the order
is observable ONLY for a manifest that declares both. `iconPath` wins, being the field
that addresses a file inside the install directory; `iconUrl` is the fallback. The
order lives in exactly one place, and a mutation flipping it reddens one test
rather than needing a test per surface.

The handler's own `..` guard is load-bearing rather than belt-and-braces:
measured against the real router, `../x` and `%2e%2e/x` are normalized away
before matching, but `assets/..%2fx.webp` reaches the handler with
`match_info['path'] == 'assets/../x.webp'` because the encoded slash stops that
normalization. The whole decision runs in one `asyncio.to_thread` hop — manifest
read, declaration check and containment are each a blocking syscall, and the
gateway runs everything on one loop (`no-blocking-call-on-event-loop`).

The route's verb must also appear in `token_auth._APPS_SPA_EXCLUDED_RE`, which
enumerates the `/apps/` sub-namespaces that have real handlers. A verb missing
from it is classified as a React Router navigation, so the middleware answers the
SPA shell and an `<img>` receives HTML with a 200 and renders nothing — silent,
because the handler is never the thing that fails. The existing drift guard
cannot catch this (it scans `server.py` and its `server_runtime/` owners only, and its `"{" in p` escape hatch
treats any pattern route as a real handler without consulting the regex), so
`test_apps_routes_get_paths_are_matched_by_the_apps_spa_regex` instantiates each
`/apps/` route literal in `apps/routes.py` and matches the concrete path.

The blob proxy keeps serving a **not-installed** external-registry row, which
genuinely has no local copy; that half of `known_registry_repos` is untouched.

Writers: builtin `app.json` manifests, `apps/registry_pipeline/manifests.py`
(`_merge_manifest`, `_store_asset_path`),
`apps/routes_art.py` (`handle_app_art_file`),
`website/src/components/appstore/appManifest.ts`,
`website/src/components/appstore/useHeroArt.ts`,
`website/src/pages/AppDetailPage.tsx`,
`website/src/pages/AppDetailPageArt.tsx`, and
`website/scripts/check-app-manifest-sync.mjs`.

## 17. A backend's health is a standing observation, not a startup verdict

`healthy` on the `AppProcess` record is what the reverse proxy gates on
(`get_app_backend_port` returns the port ONLY while the flag is set) and what
`/api/apps` reports. Establishing it once at startup would make it a write-once
cache: a backend that died an hour later would keep collecting proxied requests
into a dead port, and the dashboard would keep calling it healthy, with no
transition anywhere in the tree able to say otherwise.

So the per-backend daemon thread that waits for the backend to come up does not
exit when it does — it keeps watching, at the much coarser
`_HEALTH_WATCH_INTERVAL`, for as long as the record stays tracked. The two phases
are `_health_check_loop` (bounded startup poll) and `_watch_backend_health`
(unbounded watch), joined by `_supervise_backend_health`.

- **Liveness is cheapest-first, and only a dead process is decisive.** A backend
  we spawned is judged first by `Popen.poll()`, which answers from an
  already-reaped exit status without touching the app. An exited process cannot
  recover on its own, so one observation demotes it and the watch stops. An
  **adopted** backend has no `Popen` handle — it belongs to another supervisor —
  and is judged by its health endpoint alone. With `agent.apps_never_adopt_backend_listener`
  on (default off) the gateway never adopts or re-binds a listener it did not start in this run;
  a config that fails to load still adopts, as when it is off.
- **An unexpected spawned-process exit is restarted, but never blindly.** After
  the dead generation's MCP scrub has landed, the supervisor reuses
  `start_app_backend` so its replacement follows the normal pidfile, health-gate,
  and MCP-promotion path. It restarts only while the exact record remains tracked,
  the app is positively enabled (unknown fails closed), and the process-wide gateway
  shutdown signal is clear; adopted instances are excluded. The first replacement
  attempt is immediate; subsequent fast-phase failures back off 1s, 2s, 4s … to 30s.
  After eight fast attempts (0+1+2+4+8+16+30+30 seconds, a 91-second window), the
  supervisor warns once and retries every 300 seconds for as long as the app stays
  enabled (disable the app to stop). The fast window covers a per-user service-manager
  restart lasting about 45 seconds with margin before the coarse steady cadence takes
  over; it is not a give-up bound. A replacement returns the retry budget to the fast
  phase only after four consecutive healthy liveness sweeps (about 60 seconds), so a
  process that passes its startup gate and then repeatedly exits is retried at the
  steady interval indefinitely while enabled. Every replacement attempt re-vets
  governance for all apps and admission for non-builtin apps. An affirmative policy
  denial, admission re-vet error, or platform composition error ends supervision after
  one warning and a denied SEL record. A governance-evaluator error refuses only that
  attempt, is audited as an error, and keeps the current fast or steady cadence so the
  next attempt re-vets. A permitted re-vet is audited too (`app_backend_restart`,
  `outcome="allowed"`, with the attempt number) before the spawn: the restart exercises
  the app's execution grant with no operator in the loop, so the SEL trail records the
  decision rather than leaving it to be inferred from the `app_backend_spawn` that
  follows. Every deliberate
  stop and every explicit external start advances a per-app lifecycle generation; the
  spawn does not. The restart snapshots that generation when it removes the dead record:
  a later STOP tears down its exact replacement, while a later START adopts/reuses the
  replacement and supersedes the stale stop. The dead record is not simply removed: it
  is swapped for a restart-owned STARTING reservation (port 0, no process) that stays
  in place across the PID-file forget, the dead root's tree drain and the activation
  re-vet, and is removed (identity-checked, in a `finally`) just before the
  replacement spawn or the denial return. The app's lifecycle flock is taken before
  the re-check that publishes the reservation, in the spawn path's lock order, and
  held through the re-vet; it is released before the spawn, which takes it itself. A
  concurrent start during that span therefore waits on the reservation like any
  in-flight spawn instead of reading an absent record as free and, on a fixed port,
  adopting the forked server the drain is about to end; a start that follows a stop
  in that span cannot spawn until the flock is released, and a waiter whose window
  runs out finds the flock held and leaves the reservation alone. A stop during the
  drain removes the reservation and records STOP as usual. Failing to take the flock
  counts as a failed attempt and is retried on the same cadence. PID-file cleanup is
  likewise conditional on the exited process's exact `(pid, start_time)` identity, so
  it cannot erase a successor recorded under the same app name. A failed spawn and a
  spawn that raises follow the same restore/backoff path. An exit during the startup
  health gate continues the same retry budget rather than stranding the enabled app.
- **An HTTP failure from a live process is not decisive.** A backend can be
  briefly busy, so demotion needs `_HEALTH_WATCH_FAILURES` consecutive misses;
  demoting on a single miss would let one slow response take a working app
  offline.
- **Demotion is reversible.** The watch keeps running after it demotes and
  re-promotes on the next successful probe, which is what lets a backend that
  wedged briefly heal with no operator action.
- **Both directions move the MCP entry**, through the same
  `_gate_mcp_registration` branches the startup phase uses: a demotion scrubs the
  app's HTTP MCP url so kiro-cli does not dial a dead port on every session, and a
  recovery re-registers it. The scrub goes through the **no-live-port registration**
  path, not a blanket deregister: an app's stdio/command servers are launched by kiro-cli
  itself and have no port to be dead, so removing them because an HTTP backend died would
  take working tools away for a reason unrelated to them. That path pops each HTTP entry
  and keeps the rest, and its port lookup is health-gated, so it cannot resurrect the
  port it is removing. It calls `scrub_backend_mcp_url` and then, after a positive
  enablement check, `refresh_app_agents`; the latter re-materializes the agent copies so
  the dead URL is removed from the config kiro-cli actually loads. A failed refresh leaves
  reconciliation unlanded for retry. A confirmed disabled app takes the resource-removal
  path instead, while an unreadable enabled state neither refreshes nor deletes.
  The admission gate is applied explicitly here so a denied app still gets a FULL
  removal rather than the selective keep-stdio treatment. It falls back to removing
  EVERY entry for the app when the manifest cannot be resolved or declares no servers: that case cannot tell a
  backend-dependent server from an independent one, and the dead url must not survive on
  the strength of not knowing. The fallback **never deletes the app's materialized
  agents**. Deleting them is unrecoverable — it takes the user-owned fields
  `_preserve_user_agent_edits` carries across every refresh — whereas what it would
  prevent, an agent naming a server that is gone, costs failed tool calls until the next
  refresh with a readable manifest rewrites it. An unreadable manifest is frequently
  TRANSIENT, so destroying data over it trades a temporary fault for a permanent one.
  `deregister_app` is the path that legitimately owns removing those files.

**An adopted backend registers through the serialized transition BEFORE its watch is
armed.** Registering afterwards — from a caller that returns and leaves the work queued —
lets the watch demote and scrub in between, after which the queued write restores the
dead url and, having bypassed `_set_backend_health`, leaves `mcp_healthy` agreeing with a
state that is no longer on disk, so nothing retries. **The scrub also re-materializes the app's agents**, because
  an agent JSON COPIES the server's launch spec and the agent config is what kiro-cli
  loads — clearing the global map alone leaves the dead url one file over. Registration
  already refreshes agents for this reason; the scrub mirrors it by calling the SAME
  `refresh_app_agents`, which carries the two guards this path must honour: an app with
  `resources="app"` publishes its own agents and the gateway must not duplicate them, and
  a denied app's agents are scrubbed rather than rewritten back into dispatchable
  existence. Both return an empty list, which is "nothing to do" rather than a failure.
  **Registration owes the same guarantee**: it writes the same agent JSONs, so an agent
  write that failed there leaves the app's agent without the MCP tools the registration
  was supposed to make reachable. Both directions collect I/O failures and report the
  reconcile unlanded, so the watch retries either way. A FAILED refresh makes
  the whole reconcile unlanded, so the watch retries it. Registration treats its own
  refresh as non-fatal, but that path has no retry behind it — there, non-fatal means
  "do not fail the registration". Here a re-scrub is idempotent and cheap, and the
  alternative is a dead url left permanently in the file kiro-cli actually reads. An app
  with no resolvable manifest has nothing materialized to correct and counts as
  reconciled, since retrying that would never converge. The same distinction applies
  WITHIN the refresh: `_register_agents` skips a failing agent and continues, so it
  reports the agents it could not read or write for **I/O** reasons and only those make
  the reconcile unlanded. Its other skips — a path escaping the app root, an unsafe agent
  name, malformed JSON, an unresolved placeholder — are permanent refusals, and treating
  "declared minus registered" as the retry signal would spin forever on an app that can
  never converge.
- **The probe treats a malformed HTTP response as a failed probe, not an error.**
  `http.client.HTTPException` is NOT an `OSError` or `URLError` subclass (only
  `RemoteDisconnected` is, via `ConnectionResetError`), and `urllib` re-raises
  `getresponse()` failures unwrapped — so a `BadStatusLine` from a port answering with a
  non-HTTP first line escapes a socket-errors-only catch. An app backend is arbitrary
  third-party code, including `exec` backends and adopted processes, so that is a real
  condition rather than a hypothetical one. Both probes catch it. The watch additionally
  survives an unexpected fault in any single sweep, because the failure MODE is the bug
  itself: a dead watch thread freezes `healthy` at its last value and silently restores
  the write-once behaviour, with the proxy still routing to a port nothing serves.
- **Every health verdict uses the same loopback-only probe boundary.** Adoption,
  startup polling, and the standing watch pass the manifest's app-authored
  `healthCheck` through `_health_probe_url`: the port must be valid and the value must
  be an absolute path whose restricted character set cannot move the URL authority or
  be silently normalized by the parser. Rejected paths fail closed as unhealthy and
  warn once per distinct value. The shared `_health_probe` opens accepted URLs through
  `loopback_urlopen`, which ignores HTTP proxy environment variables and rejects
  redirects, so a probe cannot be redirected or proxied away from `127.0.0.1`.
- **The probe carries no credential, and says what it observed.** The GET is unsigned, so
  a `healthCheck` naming a route behind the backend's own auth answers 401/403 on every
  attempt and the app never becomes reachable — indistinguishable, in a bare pass/fail
  log, from a missing handler or a dead port. `_health_probe` therefore answers a
  `HealthProbeOutcome` (the observed status, or the transport failure that produced none)
  and both the startup exhaustion warning and the watch's demotion reason print it, with
  401/403 adding the likely cause a status alone does not name — auth the unsigned probe
  cannot satisfy — and the remedy of pointing `backend.healthCheck` at an unauthenticated
  route. It reads as likely rather than certain, because a backend may refuse for a reason
  of its own. The adoption probe keeps its boolean answer, so the two adoption warnings
  still report only that the check failed. The verdict is RECORDED by the
  probe rather than derived from the number, because the opener refuses redirects: a 3xx
  arrives as an `HTTPError` whose code is below 400 with nothing having served the health
  check, so only a status on a response the opener RETURNED can be healthy — in practice a
  2xx, which is what the manifest reference asks a `healthCheck` route for.
- **Every writer of an app's MCP and agent state shares one serialization.** Two
  independent families write it: the lifecycle paths of `kiro_crew.apps.bridges` (enable,
  update, boot reconcile) and the backend's health watch. Unserialized they interleave
  their DECISIONS — each performing a correct read-modify-write, with the stale one
  landing last — so `_register_mcp_servers`, `_deregister_mcp_servers` and
  `_register_agents` all acquire `health_reconcile_lock()`. It is an **RLock**, because
  the health path already holds it before calling into those writers; a plain Lock
  deadlocks the watch thread there. Agent materialization holds it across the READ as
  well as the write, since an agent copies the ambient server spec and a read taken
  before a scrub could otherwise be written after it. The order is always this lock
  first, then `_lock` or `_mcp_lock` — never the reverse — which is what keeps the two
  families from deadlocking against each other.
- **A promotion requires a positively confirmed ENABLED app; a demotion never does.**
  `kirocrew app disable` runs in its own process: it deregisters the app's resources and
  never touches the gateway's tracking table, so the record survives and a later health
  recovery would re-register the MCP servers and agents the operator just removed. The
  check fails CLOSED — an unreadable enabled-state refuses the promotion rather than
  guessing, because guessing wrong makes a disabled app dispatchable again. Demotion is
  deliberately ungated: refusing a scrub because enablement could not be read would
  strand the dead url this whole mechanism exists to remove.

  The flag has to be flipped BEFORE the resources come down, or the check reads a stale
  `enabled` while they are already gone. The gateway's own disable path has no such
  window — `teardown_app_runtime` stops the backend first, which pops the record and ends
  the watch — but `kirocrew app disable` runs in ANOTHER process and cannot pop it, so it
  closes the window by ordering: `disable_app` then `deregister_app`.

  Ordering closes one interleave; it cannot close the other, where the check passes and
  the disable completes before the write lands. There is no lock to share across
  processes, so the promotion is **verified after the write** and undone through
  `deregister_app` when the app turns out to have been disabled meanwhile. Check-act-
  verify is the convergence available here, and the undo is idempotent with the CLI's own
  deregistration. `deregister_app` reports most problems SOFTLY, in
  `RegistrationResult.errors` rather than by raising, so the undo reads that list and
  moves `mcp_healthy` to False only on a complete removal — otherwise a failed cleanup
  would read as done and a disabled app would stay dispatchable with nothing left to
  retry. The refused-promotion path retries an unlanded undo on every sweep, because
  nothing else revisits a disabled app.

  A demotion's **scrub** is never gated or verified, for the same reason: removing a
  disabled app's entry is the desired outcome, not something to roll back. Its **agent
  refresh is**, and the distinction is the point — the scrub REMOVES, while the refresh
  RE-MATERIALIZES, so for a disabled app it writes back the very files a concurrent
  `deregister_app` just removed. That refresh is checked before and after and undone if
  the disable wins, and the cleanup's OWN result is the reconcile's result, since
  `deregister_app` reports softly and discarding it would record a removal that never
  happened.

  The identity guard runs BEFORE the enablement check, because the undo deregisters by
  app NAME: an unreadable enabled state is exactly what would otherwise send a retired
  watcher into deleting the SUCCESSOR's resources.

  Enablement is **tri-state** — enabled, disabled, or unreadable — read through
  `manager.app_enabled_state`, NOT `is_app_enabled`. That distinction is the whole
  mechanism: `_read_installed` returns None for both a missing file and a caught read
  error, so `is_app_enabled` collapses "unreadable" into False WITHOUT raising. Building
  the tri-state on it would leave the unknown branch unreachable for precisely the transient
  fault it exists to catch. The two callers want opposite defaults on that third state. Refusing to ADD when it is unknown is
  safe: the app stays as it is. DELETING when it is unknown is not, since the cleanup
  unlinks materialized agents and `installed.json` can fail to read transiently, so
  collapsing "unknown" into "disabled" would destroy user edits over a temporary fault.
  Unknown therefore refuses a promotion AND refuses a deletion, reporting unlanded so the
  watch retries. That applies at **every** deletion site — the demotion path and both
  undo calls in `_set_backend_health` — since all three reach the same
  `deregister_app` → `_deregister_agents` → unlink. A demotion does not even read the
  state: it is a file access with no bearing on a scrub.

  A **transition always reconciles**, even when `healthy` and `mcp_healthy` agree. That
  flag can be stale in the other direction after a partial reconcile — an MCP write that
  landed followed by an agent write that did not leaves it unmoved while the entry is on
  disk — so matching it across a flip would skip the scrub and strand the dead url. The
  short-circuit is valid only when the verdict did not change, which is what keeps a
  settled backend from rewriting `mcp.json` every sweep.

  An **unreadable manifest leaves the scrub unlanded.** Keeping the agents there is
  right, but it leaves them naming the server just removed, and `refresh_app_agents`
  gives up on the same condition — so nothing else revisits those files. Reporting it
  unlanded makes the watch retry until the manifest is readable and the refresh can
  correct them, instead of recording a job that was only half done.
- **Teardown participates in the same serialization.** `stop_app_backend` takes
  `_health_reconcile_lock` across its pop, so it and a reconcile are mutually exclusive:
  either the reconcile finishes and the pop follows it (the caller's subsequent
  `deregister_app` then wins), or the pop lands first and the reconcile's identity check
  fails. Without that, a watcher already past its identity check could still be inside
  the MCP write when the caller scrubbed, and its write would land after — restoring the
  dead url this gate exists to keep out of `mcp.json`.
- **An ADOPTED recovery re-binds ownership before it promotes.** `adopted_pids` is what
  `stop_app_backend` signals and what uninstall acts behind, and it was captured at
  adoption. A recovery means the EXTERNAL supervisor put something back, possibly a
  different process — so the owner set is re-captured through the same consistency
  sandwich adoption uses, and the promotion is REFUSED when ownership cannot be
  confirmed. Unhealthy-but-serving is recoverable on the next sweep; a record that claims
  freshly-valid ownership of a process that is gone is not, because stop would then
  signal the wrong PIDs while the live replacement keeps running.
- **The watch is bound to the RECORD, not the app name.** A stop/start installs a
  new `AppProcess` under the same name with its own watch, so every transition is
  guarded by `_processes.get(name) is ap`. Resolving by name instead would let a
  retiring watch demote a successor it never observed. The same guard is how the
  watch terminates — `stop_app_backend` pops the record — so it needs no separate
  teardown, and a stale watcher exits before it can probe a port some other
  backend has since taken.
- **A reconcile that did not land is retried, not stranded.** The health flag moves
  whether or not the mcp.json write succeeded, so gating the reconcile on the health
  *transition* alone would leave a transient failure uncorrected until the next
  transition — which for a backend that then stays put never arrives, leaving either a
  dead URL kiro-cli dials every session or a live backend with no MCP entry.
  `AppProcess.mcp_healthy` records the value last SUCCESSFULLY written — **tri-state**,
  where `None` means *unknown* (no write has been confirmed) and only `False` means
  confirmed-scrubbed, so it must never be read as a plain boolean. Each sweep
  reconciles when the verdict changed **or** when that record is behind the verdict.
  The terminal exited-process path consults it too, and does not return until the entry
  is reconciled or the record is dropped. That path hands the dead record to the restart
  supervision below, and until a replacement publishes nothing else revisits the entry —
  so returning on an unlanded scrub would strand the dead URL for kiro-cli to dial on
  every session in the meantime.
- **An enabled app is restarted until it recovers or is disabled.** An exited spawned
  backend first gets the fast ramp (immediate, 1, 2, 4, 8, 16, 30, and 30 seconds), then
  moves to one attempt every 300 seconds for as long as the app stays positively enabled.
  The transition is warned once per supervision loop — a loop-local latch, not a field
  on the tracked `AppProcess` — so a replacement that later exits starts a fresh ramp
  and may warn again. There is deliberately no terminal
  give-up state: like systemd's `Restart=always`, an enabled service must not remain dead
  waiting for a human to notice it. Persistent failures are bounded to the slow cadence,
  and `_restart_attempts` resets only after `_RESTART_STABLE_SWEEPS` healthy checks, so a
  post-gate flapper cannot regain the fast ramp merely by surviving startup briefly.
  Every wait is shutdown-aware, and every ramp or steady-state iteration repeats the
  record identity, enablement, lifecycle-generation, and post-spawn ownership guards.
- **Restart is driven from the exit observation, not by a per-app single-writer
  supervisor.** Two alternatives would delete the generation and ownership protocol
  and were rejected. A periodic level-triggered sweep ("every enabled app with no live
  process gets one") adds up to one interval of downtime on every exit and needs a
  second scheduler for the ramp. An event-kicked single-writer supervisor — one actor
  per app that owns `_processes[name]` and is woken by the same exit — keeps the
  immediacy and the ramp, but it only deletes the protocol if EVERY writer becomes a
  message to that actor: `start_app_backend` and `stop_app_backend` are synchronous,
  result-returning calls whose callers (the routes, the disable rollback, update,
  uninstall, boot's fixed-port preclaim) depend on the outcome before they continue, so
  routing them through an actor changes the public lifecycle API for every caller on
  main rather than the health watch alone. And the actor does not remove the concepts
  it is meant to replace: an interactive stop arriving during a 300 s backoff wait must
  preempt that wait, which needs a "which request is current" token — the lifecycle
  generation under another name — and the interactive spawn must stay single-flighted,
  which is the STARTING placeholder. The protocol is therefore the price of restarting
  from within the existing multi-writer lifecycle without redesigning it; a future
  single-writer redesign remains open and would be a new spec section, not a repair.
- **A coarse level-triggered backstop covers what the exit observation cannot see.**
  The restart acts only on a record that is still tracked, so a backend the gateway
  wants up but has no record for (a boot, enable, install or update spawn that failed,
  or a STARTING placeholder cleared as stale) would stay down until the next gateway
  start. Every `_RESTART_STEADY_INTERVAL`, a tracked gateway task runs
  `revive_lost_app_backends`. "Wanted" is a START lifecycle generation: a public start
  recorded it and no stop or durable refusal has since. Each such app with no record
  that is still enabled and declares an entry point is re-vetted (the restart's
  `_activation_denied`, the host's `exec_backend_platform_refusal`, then
  `app_execution_denied`), audited as `app_backend_restart` with a `backstop` resource
  suffix, and spawned through `_start_app_backend`. The restart's post-spawn check then
  stops the replacement if a stop, a disable or shutdown landed meanwhile. A refusal
  that cannot clear by itself, here or in the restart loop, is recorded as a STOP
  (`_keep_down`), so it is asked once and the app stays down until an operator start or
  the next boot; a transient governance error is asked again next sweep. An app the
  gateway never started (refused at boot, or enabled from the CLI) has no START
  generation and is left alone, and a dead record that is still tracked stays the
  restart loop's. This is not the sweep rejected above: the immediate replacement and
  the fast ramp stay with the exit observation, and the backstop adds no ramp. Its cost
  is the restart's steady state, one attempt per interval for a backend whose spawn
  keeps failing.
- **The startup poll belongs to ONE generation, bound at the spawn.** The supervisor is
  handed the `AppProcess` itself and derives both name and port from it; every attempt
  re-checks that the record is still the tracked one. A name plus a port are two
  independent inputs that can DISAGREE — a restart landing between the record's insertion
  and the supervisor thread's first statement would give a name lookup the successor
  while the port argument still named the predecessor, and the poll would then act on a
  backend whose port it never probed. Re-resolving by name — even per attempt — lets a stop/start inside the ~30s
  startup window hand a later attempt the successor, which the poll would then promote,
  or on exhaustion scrub, on evidence gathered entirely about its predecessor, having
  never probed the successor's port. The exhaustion scrub is identity-guarded for the
  same reason: it deregisters by app NAME, and because a bypassing scrub never touches
  the successor's record, its `mcp_healthy` would still read True and the retry above
  would never fire to put the entry back.
- **That identity guard has to stay effective THROUGH the MCP reconcile**, which is
  why every health transition goes through `_set_backend_health`. The MCP writers key
  on the app NAME, not on the record — `_deregister_mcp_servers` removes every
  `<app>:` entry — so checking identity only alongside the flag write would leave a
  window in which a retiring watcher scrubs the SUCCESSOR's live servers, or
  republishes its own dead port. `_lock` cannot just be held across the reconcile: it
  does manifest and config file I/O, so the reverse proxy's `get_app_backend_port`
  would block behind it on every request, and the `bridges ↔ backend` import cycle
  makes it a deadlock risk. The ordering is established with a separate
  `_health_reconcile_lock` that every health-driven reconcile takes, including the
  startup registration. That is what makes it sufficient: passing the identity check
  proves the successor is not yet in `_processes` and so has not registered, and its
  own registration must then queue behind the retiring one — so the last write always
  belongs to the live record.

**Teardown stops the backend before scrubbing its resources.** `stop_app_backend` pops
the tracking record, and that pop is what ends the watch's authority to reconcile MCP for
the app — so it has to happen BEFORE `deregister_app`. Scrubbing first leaves a window in
which a backend that recovers re-registers the OLD manifest's servers, and entries the
update removed survive it. Uninstall, the disable rollback, the two update paths in
`kiro_crew.apps.routes` and a registry install over an installed app all order it
this way, and
`test_update_stops_the_backend_before_deregistering_resources` pins it.

**A registry update takes the app down only to replace it.** The update route's
registry branch and both registry install routes, over an installed app, go through
`routes_lifecycle._reinstall_from_registry`, which hands `install_from_registry` the
stop and a deregister that keeps the agent files (§3) as `before_replace`. The
install awaits it right before `update_app` copies a managed app's new files in: once
every gate, the clone, the build, `setup.onInstall` and the startup-hook recheck have
passed. A refusal before that point leaves the app running, and a failure after the
take-down restores it (`_restore_app_after_failed_update`). The backend stops first
because on Windows the copy fails while it holds a file open under the tree. A
self-managed app (`resources: "app"`) is never taken down: it replaces no installed
file, and it owns the registrations a deregister would delete. A gateway-managed app
whose registry entry declares `resources: "app"` takes that path too: once the install has
written its record self-managed, even if a later step fails, its backend is stopped and
`deregister_app` runs in full, since from then on it registers its own. Pinned by
`test_an_update_takes_the_app_down_only_to_copy_its_files`,
`test_reinstall_over_an_installed_app_takes_it_down_to_replace_its_files` and
`test_registry_update_to_self_managed_cleans_up_only_gateway_owned_resources`.

`backend_status.running` on `/api/apps` is likewise read off the record
(`AppProcess.is_running`) rather than asserted from the record merely existing.
For an adopted backend, where we hold no handle to poll, "we still track it"
is the only honest answer and `healthy` is the load-bearing signal.

**A built-in app skipped at boot is reported as unavailable.** When
`dashboard.routes.system.register` cannot import a built-in app because reading
its files raises `OSError`, it logs the warning, skips the app's routes and
records the skip with `apps.builtin_unavailable.record_unavailable_builtin`, on
the aiohttp application, keyed by the installed-app name (`builtin_app_name`: the
package name with `_` spelled `-`, pinned for every shipped built-in). `GET /api/apps` and `GET /api/apps/{name}` then carry
`unavailable: {"reason": "<ExceptionType>: <message>"}` (redacted) on that app's
built-in record, and the Library tile and the app detail page show it as
unavailable with the reason (an `ErrorNotice` with the agent hand-off) instead of
as a working app. A record that loaded
carries no `unavailable` key. Only `origin == "builtin"` records are stamped.

Writers: `apps/backend_runtime/supervision.py` (`_health_check_loop`,
`_watch_backend_health`, `_supervise_backend_health`, `_start_health_supervisor`,
`_start_adopted_health_watch`), `apps/backend_runtime/registration.py` (`_demote`,
`_promote`), `apps/backend_runtime/tracking.py` (`AppProcess.is_running`),
`apps/routes_listing.py` (`handle_list_apps`).

## 18. An app UI is a dynamically imported ESM module, not an iframe

`website/src/components/StartupModules.tsx` mounts admitted `ui.startup` components
on every dashboard route. A failed initial `GET /api/apps` load shows one
`ErrorNotice` with a Retry action; a failed background refetch keeps the cached
modules without that notice. A successful empty list renders nothing.

A gateway-managed app's dashboard UI is a real ESM module loaded into the
dashboard's own React tree, so it shares one React instance and the host theme
instead of living behind an iframe boundary. `AppHost` reads `ui.entry` from the
manifest and dynamic-`import()`s `/apps/<app>/ui/<entry>`, served from the app's
static UI directory. An app whose manifest declares no `ui.entry` renders the
no-UI placeholder: the entry is optional, never defaulted.

Because the module runs in the dashboard's own origin, with the owner's session,
an operator can choose to stop reading its scripts (`.js`, `.mjs`) from the app's
tree, which a sandboxed process can write: with `agent.apps_ui_protected_copy`
on (off by default, which keeps reading the tree) the route serves them from the
gateway's copy. The gateway takes that copy either way, so turning the setting on
works at once. It copies them to `member-records/app-ui/<app>/`
(masked in every sandbox mode) inside its own transactions: an install or update
copies them from the source it installs, and rolls the copy back with the tree; an
owner's `POST /api/apps/register` copies them from the app's folder. The route
serves scripts from that copy (`apps/protected_app_ui.py`). Other UI files are read
from the tree. A dev-mode root under the operator's grant is served live. Apps
installed by an older build get their copy once, right after the listener binds
(after the interrupted-update sweep); a tree changed before that pass is copied as
it stands, since there is no earlier copy to compare. Nothing is taken from an app
tree after that pass: an app whose copy failed has its scripts answer 404 until it
is updated, reinstalled or registered again. An app the gateway never installed has
no copy and its scripts answer 404, and a self-managed app ships a UI change by
registering again.

Cache-busting applies to the entry module alone. Busting the whole graph would
re-fetch every chunk the entry statically imports, so a reload is driven by the
`mc:app-reload` event instead: a module specifier already resolved in the page
cannot be re-evaluated, so the host reloads the window when the named app
announces new bytes.

The gateway announces them with the `app_reload` frame, which the dashboard
socket re-dispatches as `mc:app-reload`. Every route that replaces an app's files
sends it once on success, through `_announce_app_ui_changed`: `handle_install_app`,
both branches of `handle_update_app` (`kirocrew app update` and the Sync button),
`handle_registry_install` and `handle_registry_install_stream`. The dev-mode
watcher sends the same frame on a `ui/` edit. A failed install or update replaced
nothing and sends nothing. A mounted host on screen reloads at once, unless another
app's page is kept hidden (below): then it shows the reload notice instead, so the
reload does not end the hidden page's work unasked. Every host under the kept-page
provider reads that hold itself (`keptAppReloadHold.ts`), a routed page and a chat
side-panel tab alike; `appHostRenderSites.test.ts` lists each render site. A hidden kept host is released
instead of reloading. A document that
imported the app's bundle earlier and hears the announcement while no host shows
the app records it, and the next host that mounts that app reloads the window
instead of importing, because the import would return the module the page already
holds. In the app's place it shows a "reload to open the new version" notice with a
Reload page button, so a reload that a page's unsaved-changes prompt cancels leaves
a way to retry rather than an empty host. A host reads that record once per bundle
it loads, never on a later render, so a host already showing the app keeps showing
it when the user cancels the reload its own handler started. A view that says the
app is not installed (`AppPage` after a 404, `BuiltinAppRoute`'s released state) has
no host to reload, so it listens too, through `useAppInstalledElsewhere`: an
announcement naming its app fires `mc:apps-changed`, so the shell re-reads the
installed-apps list, and `AppPage` also re-reads the app's record. An install made
from the CLI or another tab then shows there without a reload or a focus change.
Apart from those views, an announcement for an app the document never imported
changes nothing.
The boot-time adoption swap (§33) sends no frame: it runs
before any route is registered, so no dashboard socket is open to hear one.

**Kept pages.** Every routed installed-app page, `AppPage` and an adopted former
built-in in `InstalledAppSurface` alike, renders through one shell layer
(`website/src/components/KeptAppPages.tsx`): the route lends only a slot, and the
page's host is portalled into an element that moves between that slot and a hidden
park, so leaving the route never unmounts a page whose app is busy (`useKeepAlive`,
level 16). Each portalled page has its own `ErrorBoundary`, since the route's is not
above it. The store (`keptAppPagesStore.ts`) keeps one holder per `useKeepAlive`
call; an app is busy while any holder is, and the release after the last holder
lets go waits for the end of the commit, so a caller that remounts keeps the page.
A hidden page's host passes `active=false`, and the SDK's paths to shared dashboard
state wait on it: `navigate` (and so `openChat` and `useChatSession`) does nothing,
`openChat` leaves no launch intent, and `ChatPanel`'s `useOwnSlotChat` neither
activates nor switches back to its session and mounts no chat until shown. Its
overlays and key handlers are off screen (`OffScreenOverlayScope`), and an embed's
read marks already wait on `active`; the app's own work keeps running.
At most two apps hold a keep-alive. A hidden page is released when its last holder
lets go, when the person presses Stop, when the app throws, is turned off or
uninstalled, or when its files are replaced. A page reload keeps nothing.

Shared host capability reaches an app through `@kirocrew/app-sdk`, which the host
provides rather than publishing to npm — the SDK lives in the dashboard bundle, so
an app externalizes it at build time instead of vendoring a second copy and a
second React. Apps receive host events as `CustomEvent`s on `window`
(`mc:app:<event>`) and raise host notifications through `mc:notify`. The shell's
rail listens for two window events: `mc:app:badge` sets an app row's badge
(`website/src/shell/nav/railBadges.ts`), and `mc:apps-changed` re-reads the
installed apps (`refreshAppNav` in `website/src/shell/appShell.tsx`).
`mc:apps-changed` only fires for a change made in the same tab. A change made
elsewhere (`kirocrew app install` or `uninstall`, another tab) sends no event to
the tab, and CLI uninstall never reaches the gateway at all, so the shell also
re-reads the list when the tab regains focus or becomes visible. Focus that
returns from one of the page's own app iframes is skipped, and one return reads
once. The shared `['apps']` query keeps `staleTime: Infinity`; this re-read is
what keeps the rail and the link-preview layer current without a reload.

Because the page module runs in the dashboard document, an iframe it draws is
allowed or refused by the dashboard's own `frame-src`. An app names the sites it
frames in `ui.frameSources`: at most 8 exact `https://<hostname>` origins, refused at
install otherwise (`UIConfig.frame_source_errors`, host rules from
`apps/app_hosts.py`). Each origin is an entry of the `frameSources` family in the
app's approved-grants set, staged like a link-preview host (`point_grants`,
`staged_app_grants`): an install approves what it declares, and an origin that an
update or a later edit of the app's own `app.json` adds is held back, listed on the
app's page, until the owner approves it. Nothing is listed while the declaration
fails the scan's validation (a bad entry, a repeat, more than 8), since the scan then
publishes none of the app's origins. The family is explicit-only, so a set stored
before this host knew the key approves no origin. The gateway appends the union of the
declared and approved origins of every app that is installed, enabled and trusted to
execute (`third_party_ceiling_closed`) to `frame-src`. CSP is per document, so an
origin is admitted for the whole dashboard while its app qualifies, not only on that
app's page: any dashboard page, another app's page module, or a `srcdoc` frame that
inherits the policy may frame it. `apps/frame_sources.py` scans on enable, disable, update and
uninstall, and on every hook-reconciler tick, whose first scan runs as soon as the
reconciler task starts, after boot (a CLI change or a trust edit in `config.json`
lands there), and re-validates each manifest as it scans. Until that first scan the
CSP admits no app origin. The CSP middleware reads
only the published string, never a manifest. A disabled, untrusted or uninstalled app
adds nothing, and an origin two apps declare stays while either one qualifies.
Revoking trust in `config.json` drops the origin on the next reconciler tick (up to
15 s), and an already open dashboard keeps admitting it until it reloads. A
document keeps the policy it was served with, so `AppHost` listens for a
`securitypolicyviolation` that refuses one of the mounted app's declared origins
under a document policy that lacks it (a refusal by a policy that lists the origin is
of an undeclared redirect target, and is ignored) and shows a dismissable notice
naming the origin. For an origin in the app's approved set it offers a "Reload page"
button; for one still waiting for approval it offers "Open app details" instead,
since a reload would be refused again
(`website/src/components/appFrameSources.ts`). Nothing reloads by itself: the
reload is of the whole dashboard document, not only the app's frame, so it waits
for the owner, who may have unsaved input on the page. The notice cannot tell
whether a reload will help an approved origin (an untrusted app's origin stays
refused), so its text says to reload if the app was just enabled or approved. This
grants a trusted page nothing new: it already runs with the dashboard's authority,
and `img-src` already admits every https host.

This is a different mechanism from the MCP App (SEP-1865) `srcdoc` iframes, which
load their own ESM runtime from a CDN through an import map and are confined by
the response CSP. §13 covers their token scoping;
`src/kiro_crew/docs/mcp-apps.md` covers the iframe contract itself.

Writers: `website/src/components/AppHost.tsx`,
`website/src/components/appBundleFreshness.ts` (the bundles a document imported
and the ones replaced since), `website/src/hooks/useAppInstalledElsewhere.ts`
with its callers `website/src/pages/AppPage.tsx` and
`website/src/apps/BuiltinAppRoute.tsx` (the not-installed views), `apps/manifest_sections.py` (the manifest `entry`
field), `apps/routes_static.py` (static UI serving),
`apps/routes_lifecycle.py::_announce_app_ui_changed` with its callers in
`apps/routes_install.py` and `apps/routes_registry.py` (the `app_reload`
announcement), `dashboard/server.py` (the CSP allowances the CDN import map needs),
`apps/frame_sources.py` (the `ui.frameSources` origins in `frame-src`).

## 18a. A link-preview card runs in an opaque-origin frame, never in the dashboard

`contributes.linkPreviews[].entry` is the one app UI surface that is NOT imported
into the dashboard (§18). A hover card is drawn over a chat that holds the user's
conversation and composer draft, so the module runs in an iframe the dashboard
creates (`website/src/linkPreview/linkPreviewFrames.ts`), `sandbox="allow-scripts"`
with no `allow-same-origin`. The frame document is served from the gateway's own
port at `GET /app-frame/{name}/linkPreviews/{id}/{frame_id}/{token}`
(`apps/app_frame.py`, the frame model every frame-backed point shares, §18b) with `Content-Security-Policy: sandbox
allow-scripts`, so it is an opaque origin even when opened top-level. No second
listener is added: an opaque origin is cross-origin to the dashboard wherever it
is served from, as the MCP-app frames already are.

**The dashboard loads the frame and makes its requests.** A sandboxed frame sends no
cookie on its own requests (opaque origin, `credentialless`), so an authenticating
reverse proxy in front of the dashboard (one that signs every request in by cookie)
answers them with its login page: the frame document never loads where the iframe
navigation is cookieless, and elsewhere the module import and every `ctx.fetch` get
an HTML 403. So:

- **Document.** A first mint (no `?frame`) also returns `document`: the frame
  document built with `srcdoc=True` (`_frame_html`), after the mint's own checks
  (dashboard session, resolver, admission). The frame still loads by URL first
  (`appFrame/sandboxFrame.loadMintedFrame`), so nothing changes where that works;
  the gateway's document says `boot` as it parses. When the URL load finishes
  without a `boot` within `BOOT_GRACE_MS` (1.5 s; a proxy's login page, as a
  cookieless Chromium navigation gets), the dashboard sets the minted document as
  the iframe's `srcdoc` (which takes precedence over `src`); the iframe keeps
  `sandbox="allow-scripts"` and `credentialless`. srcdoc is therefore only the
  fallback for a load that was already failing: a sandboxed srcdoc frame is recorded
  to blank-render on WebKit (`dashboard/handlers/sandbox_doc.py`), which this path
  has not been checked against, and no frame that loads today is moved onto it. A
  srcdoc document has no response headers, so its policy is a `<meta>` first in
  `<head>`: `frame_meta_csp`, the directives of `frame_csp` with `'self'` spelled
  as `SRCDOC_SELF`, which the dashboard replaces with `location.origin` (today's
  frame URL origin; `'self'` in an opaque srcdoc document matches nothing).
  `sandbox` and `frame-ancestors` cannot be in a `<meta>`: the attribute is the
  sandbox, and the dashboard builds the document itself. A srcdoc document also
  inherits the dashboard page's own policy, so both apply and the result is no
  wider than either; that page policy allows inline scripts (`'unsafe-inline'`),
  which the nonce'd bootstrap and module need, and a change that drops it breaks
  srcdoc frames. Without `document` (a renewal) nothing falls back.
- **Relay.** Every frame is told a relay nonce in `init`. A srcdoc frame, or a URL
  frame whose module import was refused, sends `relay` messages (path, method, headers, body)
  carrying a per-frame nonce the dashboard minted and sent in `init`;
  `appFrame/frameRelay.ts` answers only that frame's window with that nonce, and
  sends exactly that request with the page's own cookies (`credentials:
  same-origin`, `mode: same-origin`, `redirect: error`) and nothing added. A frame
  reaches only its own app's `/app-frame-fetch/<app>/…` (the fetch route's methods)
  and `/apps/<app>/ui/…` (GET), with only the request headers its preflight allowed
  (`content-type`, the capability) or that are CORS-safelisted; a dot segment,
  another app, a core route or any other header is refused unsent, and so is any
  percent-encoded `/`, `\` or `.` in the path (a front proxy that decodes them
  would resolve `..%2f` past this check), or a path that, decoded once, holds a dot
  segment. The fetch route drops every `Set-Cookie` and `Clear-Site-Data` the app's backend returns
  (`add_app_frame_cors`): the relayed request carries the page's credentials, so
  such a header would otherwise land on the dashboard's origin. The answer
  carries what a CORS read would have exposed: the CORS-safelisted response
  headers, and on the fetch route only a response the gateway marked readable
  (`Access-Control-Allow-Origin: null`, set once the capability verified); anything
  else is a network error, as it is today. The answer streams: `relay.response`
  (status, headers) resolves the frame's fetch at once, `relay.chunk`s feed its body
  and `relay.end` / `relay.error` close it, so a long-lived response (an event
  stream) reaches the frame as it arrives; cancelling the body or the fetch's
  signal sends `relay.abort`, which aborts the dashboard's request. A request body
  is serialized in the frame by the platform (`new Request(..., { body })`), so
  `FormData` keeps its multipart boundary; an abort while it is read sends nothing.
  Bodies up to 8 MiB (a string counted in UTF-8 bytes), 32 in flight per frame. A
  relay checks every `RELAY_SWEEP_MS` (1 s) that its frame is still in the document,
  and aborts that frame's requests once it is not, so a removed frame cannot keep a
  stream open. Point hosts skip relay messages (`isRelayMessage`) before their own rate
  and size bounds. The gateway's checks run on the relayed request unchanged.
- **Module.** The bootstrap imports `entry` by URL first, so where that request is
  served (localhost, a plain forward) nothing changes. When it is refused (Firefox
  sends the cookie on the iframe navigation, so the URL document loads but its
  cookieless module import does not), the frame fetches the source through the relay and runs it as a nonce'd inline module;
  that module hands over its entry with `globalThis.kirocrew.register(activate)`
  (a function only, the same `activate` it exports), read only while it evaluates, so a module imported by URL
  that also registers activates once. A module that only exports `activate` keeps
  the URL path and still fails behind an authenticating proxy. The ready deadline
  covers both paths.

The boundary:

- **Where it listens.** Only links and spans inside a chat message's root
  (`data-link-preview-scope`, set by `MarkdownRenderer` with `textPreviews`); a link
  elsewhere (Connections, an OAuth approval, Settings) never reaches an app. The
  sanitizer reserves the attribute (by normalized key), so authored HTML on another
  surface cannot mint a scope. While a reply streams (`textPreviewsPaused`) the
  scope stays but no text is scanned, so the bounded scan cache holds final text
  only. Keys reach a card only when nothing editable has focus, shadow roots
  included (`utils/editableTarget.ts`). The layer loads lazily and attaches its
  pointer listeners only once the app list has resolved with a provider; while
  they are attached, `<html>` carries `data-link-preview-listening`. A hover is a
  `pointerover`, fired once as the pointer enters a link, so a pointer already
  resting on one when the listeners attach is not seen: a test that hovers right
  after page load waits for that attribute first
  (`playwright/link-preview-frame-sandbox.spec.ts`).
- **What the frame gets.** Only `postMessage` traffic: the hovered URL or text, the
  anchor rect, the theme, the modifier keys, and plain key presses while a card
  shows (`linkPreviewProtocol.ts`). Never the chat DOM, a cookie (its requests are
  cross-site, and `SameSite=Lax` cookies are not sent), storage, or the dashboard
  token. The dashboard reads only typed messages from that frame's own window
  (`readFrameMessage`), and each one can only show, hide, size, move or clip that
  one iframe.
- **Its fetch.** `/app-frame-fetch/{name}/{path}` answers only a request whose
  `X-KiroCrew-Capability` verifies. The capability is minted per frame by
  `POST /api/apps/{name}/frames/linkPreviews/{id}`, which only a person's dashboard session
  may call (an app token, an internal caller or a link token is refused), and is
  bound to the app, the client address, the frame id and the `(point, id)`, for 15
  minutes; every fetch re-resolves the entry through the point's resolver; the
  dashboard renews it at half that. The route reaches the routes the app
  registered (`RouteRegistry.dispatch`, never the router, so a core route under
  `/api/apps/{name}/` cannot match) or its process backend (`handle_app_api_proxy`
  with the app's own identity). The auth middleware never reads the header, the
  proxy strips it, and the CSRF Origin check exempts this prefix alone, because
  its handler reads no cookie.
- **CORS.** A preflight is answered for the `null` origin; a real response carries
  `Access-Control-Allow-Origin: null` only once the capability verified, never
  with credentials. A refusal is therefore an opaque network error to the frame,
  which renews and retries once. App UI files (`/apps/{name}/ui/`, already
  unauthenticated) answer `null` too, so the frame can import the module.
- **Layout.** The dashboard owns placement. A card-mode frame is placed next to
  its link and sized from `resize`, clamped to the viewport; `pin`, `drag` and
  `dock` move it. An overlay-mode frame (`regions`) covers the viewport and is
  clipped with `clip-path`, which also clips hit-testing, so the page outside the
  provider's windows stays clickable.
- **Grant.** A provider's hosts and text patterns are two staged grant families,
  `linkPreviewHosts` and `linkPreviewTextPatterns`, in the app's
  `approved-grants.json` beside `api` and `events` (`apps/link_preview_grants.py`).
  Hosts are stored normalized (lowercase, IDNA, no trailing dot) and a public suffix
  or bare TLD is refused at manifest validation. A provider may list any number of
  hosts: `claimsHost` matches a link in one set
  lookup per label of its host, whatever the list's length. A pattern's entry is
  `<id>:<flags without g>:<source>`, so any change to it is a widening. An update
  that widens either family is held back until the owner approves it on the App
  Detail page; narrowing applies at once. A third family, `linkPreviewFullUrl`
  (`["fullUrl"]` or empty), makes turning whole URLs on a widening too, and the
  dashboard sends a query and fragment only when the row's `linkPreviewGrant.fullUrl`
  is true. The frame, mint and fetch routes all
  resolve the provider through the grant (`_provider_entry`), so a provider with
  nothing approved gets no frame, no capability renewal and no fetch. The dashboard
  draws only what the row's `linkPreviewGrant` approves.
- **Frame hardening.** The iframe is `credentialless`; the CSP is `sandbox
  allow-scripts` plus `default-src 'none'` with explicit `script-src`, `style-src`,
  `img-src`, `font-src`, `connect-src`, `base-uri`, `form-action` and
  `frame-ancestors`; the document is `Referrer-Policy: no-referrer`. The iframe is
  attached only after its `src` is set, so a second `load` is a self-navigation and
  removes the frame. The fetch route forwards only `GET`, `POST`, `PUT`, `PATCH`
  and `DELETE` (other methods `405`).
- **Protocol bounds.** Every `show` carries an `invocation`. The bootstrap hands the
  provider that show's own frozen `link.card` controls, each fixed to that
  invocation (there are no card controls on `ctx`), so a late completion for an
  earlier hover names the earlier show and the dashboard drops it. Dismissal
  (leave, Escape, blur, or a scroll that moves the link before its card is
  open) retires the current invocation too, and a ready card
  that was not yet visible is still sent `hide`, so a late `open` never shows a
  dismissed card. An unnamed text pattern is named by its declaration index before
  the grant filter runs, so a pattern waiting for approval never renames a later
  one or its off switch.
- **Failure.** A frame that does not say `ready` within `READY_TIMEOUT_MS`, says
  `failed`, or cannot be minted is removed, and the dashboard draws its own card
  in the app card's place (`FrameHost.cardSpot`, the card surface tokens) naming
  the cause (`timeout`, `app`, `unavailable`). Its Retry disposes the provider's
  non-ready hover frame and mints a new one through the same grant-checked route
  (`FrameHost.retryFrame`); nothing about the grant, sandbox or timeout changes.
  A provider-list refresh closes the card and drops its hover, so a Retry never
  resends a link payload (`fullUrl` or not) built from the replaced list.
- **Updates.** A frame keeps the module it loaded. Each resolved provider carries
  a revision (entry, version, install and update time); when an app-list refresh shows a new
  revision for a key, its frames are disposed, so the next hover loads the current
  entry (app UI files are `no-cache` with an ETag, so the new frame gets the new
  bytes; text files are gzip-encoded, §16, so a cold frame on a slow link still
  loads its module before `READY_TIMEOUT_MS`).
- **Embedded instances.** The frame request carries no cookie (credentialless,
  auth bypass), so it cannot read the embedding parent's port the way a dashboard
  page does. The mint, on the person's session, reads the validated
  `embed_parent_port` claim and binds it into the frame token
  (`<port>-<signed token>`, `0` when not embedded); the frame document adds that
  parent's loopback origins to `frame-ancestors`. An edited port voids the token. A message over
  `MAX_MESSAGE_BYTES` (8 KB) or past the per-frame token bucket (120, refilled at
  60/s) is dropped unread. Hover sends the URL without query and fragment unless
  the provider sets `fullUrl: true`.
- **Mount.** Behind a reverse proxy at a sub-path the gateway never sees the mount,
  so the frame derives it from its own URL and prefixes the module and fetch paths.
- **Text patterns** stay in core (`textPatterns.ts`): matched in a Web Worker with a
  250 ms budget per pattern (re-armed on each `pattern-start` the worker posts, so
  an overrun is charged to the pattern that used up its own time, and a cold
  worker start is no pattern's time), a pattern that overruns or matches the empty
  string turned off for the session (an overrun also drops every cached answer and
  span owner, so drawn text is rescanned with the patterns left), and a 2,000-character cap per text node. The
  dashboard thread only compiles a pattern, which runs nothing. No static regex
  check is made: shape analysis cannot be complete, so the runtime budget is the
  guarantee.

Writers: `apps/app_frame.py`, `apps/link_preview_grants.py`, `apps/app_hosts.py`,
`apps/point_grants.py`, `apps/manager_records.py` (the staged families),
`apps/routes_static.py` (the UI file CORS answer), `apps/routes_proxy.py` (strips
the capability), `dashboard/token_auth_paths.py` (bypass, SPA exclusion, CSRF
exemption), `website/src/appFrame/*`, `website/src/linkPreview/*`.

## 18b. One frame contract for every frame-backed point

`linkPreviews` is the first point on the §18a model; every later point that draws
app UI (a button on a message, an item on a selection, a composer action, a
claimed link) reuses it rather than copying it. The shared pieces and their one
owner each:

- **Keyed per `(point, id)`.** `point` is the manifest key under `contributes`
  (`POINT_RE`, lower camel case); `id` is that entry's own id (`POINT_ID_RE`,
  `[a-z][a-z0-9_-]{0,63}`). Mint `POST /api/apps/{name}/frames/{point}/{id}`
  (dashboard session only; `?frame=` renews that frame), frame
  `GET /app-frame/{name}/{point}/{id}/{frame_id}/{token}`, fetch
  `/app-frame-fetch/{name}/{path}`. The frame token signs `(app, client, frame id,
  parent port, point, id)` and the capability (`<frame id>~<point>~<id>~<signed>`)
  signs `(app, client, frame id, point, id)`, so neither opens another entry nor
  can be relabelled to one. The `frames` route segment is reserved
  (`CORE_APP_ROUTE_SEGMENTS`).
- **A resolver per point** (`register_frame_point(point, resolve, script)` in
  `apps/app_frame.py`). `resolve(app_name, id) -> (entry, process_backed, app) |
  None` says whether that entry is enabled and granted; the mint, the frame
  document and every fetch call it, off the event loop, so revoking an entry stops
  its frame, its renewal and its next fetch. An unregistered point is a 404. An
  optional fourth argument, `admit(app_name, id, query) -> bool`, checks the one
  act a mint is for (its query parameters other than `frame`) against the live
  grant; a refusal is a 403 `not_granted`, audited. A point without one admits
  every mint its resolver serves.
  `clean_entry` and `process_backed` are the helpers a resolver uses. The points
  this package ships register at the bottom of the module.
- **One frame runtime.** The document is `_RUNTIME` (config island, sub-path mount,
  capability and renewal, `ctx.fetch`, module load, `init` / `capability` /
  `theme` / `dispose`, the link bridge, which posts a middle or modified click
  with `tab: true` as the widget shim does so the dashboard opens a new tab for it
  rather than one of its own pages in place, `escape`) plus `_INVOCATION` plus the
  point's script, which defines `POINT = { ctx, accepts(handler), missing, message(m) }`.
- **The invocation contract**, for a point whose work starts with one user act.
  The host mints a string `invocationId` per act and sends it in the point's own
  invoke message with `deadlineMs`; the point script hands its handler
  `invocationControls(invocationId)`, frozen to that id: `offerCopy(text)`,
  `offerOpen(url)` and `offerInsert(text)`, plus a `signal` that aborts on
  `invoke.cancel` before the handler's `cancel` runs. It is null for an id that is
  not `[A-Za-z0-9_-]{8,64}` or was already used, so one id starts one invocation.
  The offers post a sequenced `result.offer { invocationId, seq, kind, value }`
  and resolve on the host's `result.ack` or `result.error { code: stale | too_large
  | not_allowed }`; `resize`, `close` and `error` post `invocation.resize`,
  `invocation.close`, `invocation.error`. The host sends `invoke.cancel {
  invocationId, reason }` when the act ends without a result, which the runtime
  hands to the handler's `cancel`. The host side is `HostInvocation`
  (`website/src/appFrame/invocation.ts`): it accepts an offer only for the open
  invocation, a `seq` above the last, and a kind the point allows (`allowedKinds`,
  default `copy` and `open`; any other is `not_allowed`). The point's `onOffer`
  may return a refusal code for its own limit, sent as `result.error` instead of
  `result.ack`, without extending the deadline. The host re-arms the deadline on
  each resize and accepted offer. `settle()`, for a point that got the answer it
  waited for, stops the deadline and nothing else: the invocation stays open, so
  later offers are still checked and acked (without re-arming a deadline),
  `invocation.close` and `invocation.resize` still reach their callbacks, and
  `cancel` or `dispose()` (`cancel('closed')`, the host tearing its surface down)
  still posts `invoke.cancel`. An offer is acted on only through
  a host-drawn control (Copy writes the clipboard on the user's click; Open takes
  an `https:` URL without userinfo; an insert's text is the point's to place as
  literal text the person still sends). `readInvocationMessage` caps a frame message at
  `MAX_HOST_MESSAGE_BYTES` (64 KB of JSON); a copy or an insert is at most 32,000 UTF-16 units
  and a URL 2,048. `displaySafe` strips C0 controls and bidi overrides from any
  text the host shows from a frame. The link-preview point keeps its own
  show/card messages (§18a) and does not use the contract.
- **Grant families from one registry** (`apps/point_grants.py`).
  `register_point_grants(families, entries)` adds a point's families and the
  function that derives them from a manifest's `contributes`; `grant_source` is the
  one reader every install, update and approval path uses, and
  `STAGED_GRANT_FAMILIES` and the enable route's consent read
  `point_grant_families()`. A family name already taken, or `api` / `events`, is
  refused.
- **One host rule** (`apps/app_hosts.py`): `normalize_host` (lowercase, IDNA, no
  trailing dot, leading dot kept) and `host_refusal` (not a hostname, an IP
  literal (a numeric last label), `localhost` or a name under it, a public suffix
  or a bare TLD), `normalized_hosts` (what a grant stores) and `host_list_errors`
  (a point entry's `hosts` validation), for every point that names hosts. The
  dashboard mirror is `website/src/appFrame/hosts.ts`: `normalizeHost`,
  `isClaimableHost`, `readHostClaims` (normalized, refused dropped, cut to the
  grant), `claimableUrlHost` (`https:` only, the link-preview rule unchanged; a point that
  must refuse userinfo or a port checks those itself),
  `claimsHost` and `withoutQuery`.
- **Dashboard side** (`website/src/appFrame/`): `createSandboxedFrame` (the
  attributes), `mintAppFrame(app, point, id, frameId?, request?)` (`request` goes
  on the query for `admit`, never overriding `frame`; accepts only an
  `/app-frame/` URL), `loadMintedFrame` (`init` on the first load, teardown on a
  second), `postToFrame`, `renewIntervalMs`, `currentTheme`, and the tag and
  per-frame token bucket in `frameProtocol.ts`.

Writers: `apps/app_frame.py`, `apps/app_hosts.py`, `apps/point_grants.py`,
`website/src/appFrame/*`.

## 18c. A message action gets one message, on one click

`contributes.messageActions` is the second point on the §18b contract, and the
first that hands an app conversation content. Its rule: the app gets the text of
the ONE message the user clicked its row on, and nothing else. It registers
`messageActions` with `register_frame_point` (resolver `_message_action_entry`:
the app enabled, the action declared with a servable `entry`, and at least one
role approved; admission `_admit_message_action`: every mint, renewals included,
names the click's `role` and `format`, and is refused unless that role is in the
live approved row and `markdown` is asked only where it is approved, so a tab
holding an older grant sends nothing) and its `messageActions` grant family with
`register_point_grants`.

- **Trigger.** A row at the end of a finished message's More menu
  (`messageActions/MessageActionMenuItems.tsx`), named with the action's title and
  its app, for each approved action whose roles include the message's role. Never a
  row button, so the footer's two-control limit holds; where app actions are what
  opens More on a reply (no Quote, Speak or thread row), Raw view moves into More,
  so the row stays Copy + More. Not on a streaming reply; on
  a user message only where the row has a More menu (the surfaces that offer
  Quote). The click is the consent for that one value; there is no further prompt.
  While the app list has failed to load and none is held, a reply's More menu
  shows an `ErrorNotice` in place of the rows, with a "Load app actions again"
  retry and the agent hand-off, so a failure never reads as "no app declares one".
- **What the frame gets.** `message.invoke { invocationId, deadlineMs, text,
  format, truncated, role }`, sent by `HostInvocation.start`. With the default
  `plain` format, `text` is the message's own text as the chat renders it, read
  from the page at the click (`messageText.ts` `readMessageText`, over
  `utils/visibleText.ts`). **The rule: plain text is the message's own text,
  minus what the renderer hides; styling the author applied counts as content.**
  So text a message's own markup or classes make faint, transparent, tiny or
  zero-opacity is still the message's text and is sent, just as the `markdown`
  format sends it; the plain format's promise is no link addresses and nothing
  the renderer itself withholds, not a pixel-level reading of the screen:
  - a link gives its label; an image, an SVG diagram, a canvas, an iframe or a
    host button gives nothing; what the renderer hides (`hidden`, `aria-hidden`,
    `sr-only`, `display: none`, `visibility: hidden`) gives nothing;
  - a KaTeX formula gives its TeX annotation once (never the MathML copy and the
    drawn glyphs both);
  - a code block gives exactly its code (`CodeBlock` registers it with
    `holdVisibleCodeText`, since the highlighter draws in a shadow root): no
    language label, line numbers or button text. An open diff reads as its patch
    the same way; a folded one shows only its chip, a button, so it gives nothing;
  - a closed `<details>` gives its summary only; text clipped by a scroll box or
    max-height is still the message and is read in full; a Raw-view toggle shows
    source, so the source is what is read;
  - only the message's own content roots are read: the elements the renderers
    mark `data-message-body` (the `MarkdownRenderer` root and its Raw-view
    `<pre>`, and a user message's plain-text and inline-mention segments). A
    formula, like anything else, is read only when the renderer does not hide
    it. The seed label, a quoted message's card, a knowledge
    chip, attachment cards, paste chips and steer chips sit outside them and give
    nothing. The sanitizer drops a content-minted `data-message-*` attribute, so
    a message cannot mark a second root.
  - every character of the content passes through unchanged: the walk emits
    tokens, never in-band marker characters.
  A bubble that is no longer on the page (scrolled out of a virtualized list),
  has no content root (a host-drawn body) or shows no text gives `null`, and the popover refuses up front ("Couldn't read
  this message…") without minting a frame or sending anything. With the approved
  `markdown` format, `text` is the markdown source. Either is cut to `maxChars`
  UTF-16 units without splitting a surrogate pair. Never another message, the
  session key, title, folder, agent, model or project, attachments, tool calls,
  the message id or position, or any DOM node: the app gets a string, and the
  popover's anchor element stays on the dashboard side.
- **Invocation.** The shared contract (§18b) with a 2-minute deadline. It also
  ends when the popover closes (`invoke.cancel { reason: "closed" }`), when another
  action opens (`other`), and when the action's grant, revision or role no longer
  covers it (`revoked`). Copy and Open are drawn under the frame in host chrome;
  Open shows the parsed host name. The popover's header names the app and the
  action (`displaySafe`).
- **Grant.** One staged family, `messageActions`, with entries
  `<id>:role:assistant`, `<id>:role:user` and `<id>:format:markdown`
  (`apps/message_action_grants.py`). Installing approves what is declared; an
  update that adds a role, markdown or an action holds those entries back until
  the owner approves them on the App Detail page, and the action meanwhile works
  at its approved reach (no approved role: not offered; markdown waiting: plain
  text). `maxChars` and `popover` are not grants. The app row's
  `messageActionGrant { actions, staged }` is what the dashboard offers from
  (`messageActionRegistry.ts` re-checks shape and caps and requires the action to
  be both approved and still declared).
- **Bounds.** At most 2 actions per app (`MAX_MESSAGE_ACTIONS_PER_APP`, mirrored);
  `title` 1 to 40 UTF-16 units; `maxChars` 1 to 32,000; popover width 200 to 480
  and max height 120 to 600. A wrong JSON type or an unknown key is refused at
  install. No `ready` within 10 seconds shows "didn't open".
- **No feature preview.** Nothing renders until an installed, admitted app
  declares an action and its install is approved; no app shipped in this
  repository declares one.

Writers: `apps/app_frame.py` (the point), `apps/message_action_grants.py`,
`apps/point_grants.py` (its family), `apps/manifest_contributes.py`
(`MessageActionConfig`), `apps/manifest.py` (entry containment, signing),
`apps/manager_lookup.py` (the row), `website/src/messageActions/*`,
`website/src/pages/chat/{AssistantMessage,UserMessage}.tsx` (the rows),
`website/src/pages/AppDetailPage.tsx` (the held-back entries).
## 18d. A claimed link opens in the app only after the user chooses it

`contributes.linkOpen[]` (`{ id, entry, hosts, fullUrl? }`, one entry per app) lets
an app open a clicked link in its own frame, or, with `page: { param }` instead of
`entry`, on its own dashboard page. It is a point on §18b's shared frame:
`register_frame_point("linkOpen", resolve_link_open, LINK_OPEN_POINT_SCRIPT)` and
`register_point_grants(LINK_OPEN_GRANT_FAMILIES, link_open_grant_entries)`; nothing of
the frame, the capability, the fetch or the invocation contract is its own. The rules:

- **Which clicks.** Only a plain left click (no modifier key, `button === 0`, not
  already handled) on an `https:` link, on the default port and without userinfo,
  inside a chat message's root (`data-link-preview-scope`) whose host an enabled app
  claims and the owner approved. Hosts are normalized and refused by the shared host
  rule (`app_hosts`; the dashboard uses `readHostClaims`, `claimsHost` and
  `claimableUrlHost` from `appFrame/hosts.ts`). Every other click, including a link nobody claims, is
  not touched and behaves as before. A link whose origin is the dashboard's own
  (artifact and `?sid=` session links) is never held, even when an approved host
  covers the dashboard's host: the listener runs in the capture phase, before the
  renderer's own handlers could mark the click handled.
- **Host-owned choice.** The first click asks, in a host dialog: open in the app,
  or in the browser, with an "Always" box. The answer is remembered in
  `localStorage` per entry key (`<app>:<id>`) and per host, never for every host the
  app claims. A remembered "browser" makes the link an ordinary link again; a
  remembered "app" opens it without asking. The app's detail page lists the
  remembered answers, each with Forget. No app code runs before the user picks the
  app.
- **Host-owned open.** Every open in a browser tab is the host's own button
  (`window.open(url, '_blank', 'noopener,noreferrer')`) run in that button's click,
  so a popup blocker never refuses it. The app's dialog header has one **More
  actions** menu beside close, which always holds **Open in browser**; a failed open
  shows the button too. An app's `offerOpen` / `offerCopy` only adds a host item to
  that menu (§18b's offer rules), so the header never holds more than two controls.
- **One invocation per open.** A frame is minted (`POST
  /api/apps/{name}/frames/linkOpen/{id}`) when the user chooses the app and removed
  when the dialog closes. The host opens one `HostInvocation` with invoke type
  `link.open { invocationId, deadlineMs, url, theme }`; the point script accepts
  each id once, calls the module's `open(link)` with the invocation's frozen
  controls, and reports the document's size (`invocation.resize`) when it settles
  or `invocation.error` when it throws. The first size report shows the frame and
  stops the deadline (`HostInvocation.settle`), so a user reading the page is never
  cancelled; no report within 10 s of `ready` cancels with `deadline`, and closing
  the dialog first cancels with `closed`. The URL has no query and no fragment
  unless the owner approved whole URLs.
- **Grant.** `linkOpenHosts` (normalized hosts) and `linkOpenFullUrl`
  (`["fullUrl"]` or empty) are staged families (`apps/link_open_grants.py`), held
  back on a widening update and approved on the App Detail page. The app row
  carries `linkOpenGrant { hosts, stagedHosts, fullUrl, stagedFullUrl }`; a row
  without it opens nothing, and `resolve_link_open` returns no entry while no host
  is approved, so the mint, the frame and the fetch stop with the grant. Every mint
  and renewal names the clicked `host` and `url=full|stripped`; `admit_link_open`
  refuses (403) a host the live grant no longer covers, or a whole URL the owner has
  not approved, so a tab holding an older app list cannot hand the app what the
  owner took back.
- **Page entry.** `page: { param }` (a slug, the same rule as `id`) replaces `entry`;
  declaring both, or neither, is refused, and the app must declare `ui.entry` and a
  `ui.pages` entry (AppHost mounts `ui.entry`; without it the page is a placeholder).
  Choosing the app opens no dialog and no frame (`resolve_link_open` serves nothing
  for an entry without `entry`, so nothing is minted): the host builds
  `<route>?<param>=<url>` with the same stripped or whole URL, where `<route>` is
  `appNavTarget(app).route` (`appNav.ts`), the one destination the rail and the
  palette use and the app pop-out id; an app with no target, or an orphaned one, is
  not held. A live pop-out of that route gets the path over the `kirocrew-app-popout`
  channel (`navigatePopout`, message `navigate`) and loads it in its own window
  (`AppPopoutFrame`): a document load, because an installed page gets no router and
  a push that changes only the query would not reach it, so the page's in-page state
  is replaced and `beforeunload` is its one guard. Then the pop-out is focused
  (`focusPopout`, which the browser may refuse without a handle). Otherwise the
  window navigates in-app through `useGuardedLeave`, so a host page holding work is
  asked first and a refusal opens nothing. An app's page, and a core pop-out page
  (Projects, Channels), registers no such guard, so while one is on screen
  (`appRouteOf` with `usePopoutPageCheck`, which also counts an adopted former
  built-in's legacy route, §33) a page entry's click is not held unless its
  destination is popped out, and a pop-out that closed while the question was open
  sends the choice to the browser. The mint admission above applies to frame entries
  only: an app page is an ordinary component in the dashboard's tree with the
  owner's session, so it has no mint to admit.
- **Manifest.** `hosts` 1 to 64; `entry` contained in the app root; the block is
  serialized, so it is covered by the signing payload.

Writers: `apps/manifest_contributes.py` (`LinkOpenConfig`), `apps/link_open_grants.py`,
`apps/link_open_frame.py`, `website/src/linkOpen/*`, `website/src/pages/AppDetailPage.tsx`,
`website/src/utils/popoutController.ts` (`navigate`), `website/src/pages/AppPopoutFrame.tsx`.

## 18e. A composer action inserts only into an empty composer, only text with nothing to resolve; the app sees nothing and sends nothing

`contributes.composerActions[]` (at most 2 per app: `id`, `title` of at most 40
UTF-16 units, optional glyph `icon`, `entry`, optional
`popover.width` 200 to 480 and `popover.maxHeight` 120 to 600; a field with the wrong
type or an unknown field is refused, never coerced) puts one row per action in the
composer's "+" menu, after the host's own shortcuts and naming its app. It is a
click-driven point on the shared frame contract (§18b); the RFC is
`docs/request-for-change/rfc-app-contribution-points.md` §6.

- **Point.** `composerActions`, registered at the bottom of `apps/app_frame.py`
  with `composer_action_frame.resolve_composer_action` and
  `COMPOSER_ACTION_SCRIPT`. The resolver answers only for an enabled app's declared
  action whose grant the owner approved, so a revoked action or a disabled app
  stops its frame, its renewal and its next fetch.
- **What the frame gets.** `init` and one `composer.invoke { invocationId,
  deadlineMs }`. Nothing from the composer: not the draft, the selection, the
  session or the agent. The script hands the module a frozen `call`
  (`invocationId`, `deadlineMs`, `signal`, `insert`, `resize`, `close`, `error`),
  runs one invocation at a time, and turns a returned string into `insert`.
- **Host** (`website/src/composerActions/composerActionHost.ts`, on `HostInvocation`
  with `allowedKinds` `insert` only). The frame must say `ready` within 5 s; the
  invocation has a 2-minute deadline. An offer over 32,000 characters is
  answered `too_large` (`frameProtocol.offerRefusal`), one that is empty after `displaySafe` `not_allowed`; an
  accepted one is acked and `settle()`d, so no `invoke.cancel` follows. A message
  over `MAX_HOST_MESSAGE_BYTES`, past the burst allowance, or a second `load` tears
  the frame down.
- **Insert.** Stateless: an app's text goes only into an EMPTY composer (no text,
  no collapsed paste, `literalInsert.draftIsEmpty`), so the text is the whole draft.
  A click on a non-empty composer opens the popover with a notice and makes no
  frame. The draft is checked again when the offer arrives: if the person typed
  meanwhile the offer is refused `not_empty`, so a draft is never mixed. An offer
  whose text alone would resolve anything is refused `not_literal`
  (`literalInsert.composerWouldResolve`). Each refusal is answered to the app as
  `result.error` and shown in the popover (`composer_action_needs_empty`,
  `composer_action_would_resolve`); the frame stays, so the app can offer other
  text. Accepted text is ordinary draft text with no mark: nothing in it resolves,
  and what the person types after it is their own and resolves normally. A session
  switch, a revoked action, or a typing lock (another tab holds the draft) cancels
  the invocation, and a locked composer opens no action; an offer that lands while
  locked settles `stale` and touches nothing. Before any check the host drops every
  `\p{Default_Ignorable_Code_Point}` (zero-width characters, tag characters,
  variation selectors, fillers; `literalInsert.visibleOnly`), so the draft holds
  only what the person can read before sending. The check's rules are each a
  superset of one reader, because the gateway's readers are Python:
  - a line whose first character other than JS `\s` or U+0085 is `/`: the gateway's
    `message.split()[0]` and the client's `raw.trim()` slash readers;
  - a line whose first such character is `!`: the composer's terminal-command
    reader (`useTerminalCommand.terminalCommand`, a separated leading bang), whose
    command reaches the person's shell;
  - `@` not straight after a letter or digit: mentions, `@prompt`, `@knowledge`;
  - `$` before a letter or digit, after anything: the gateway's `$skill` reader;
  - the paste token and the attachment and folder markers (`PASTE_TOKEN_REGEX`,
    `fileTokens.parseFiles`, `parseDirs`);
  - a path separator followed on the same line by an `IMG_EXT` suffix: every match
    of `kiro_crew.image_refs._PATH_RE` has that shape;
  - markdown image syntax `![`, any raw HTML tag (`<` then a letter, `!`, `/` or
    `?`, since `rehypeRaw` passes HTML through), and any `[attached_file` /
    `[attached_dir` marker, however spaced or encoded: the transcript renderer decodes and fetches a local media
    destination (`ImgWithFallback`), and `resolveFileSegment` / `resolveDirSegment`
    read markers with any blank after them.
- **Grant.** One staged family, `composerActions`, entry `<id>:insert`
  (`apps/composer_action_grants.py`), registered in `apps/point_grants.py`. A new id
  on update is held back until the owner approves it on the App Detail page; a
  title or icon change keeps the approval. The app row carries
  `composerActionGrant { actions, staged }`, and the dashboard renders only
  `actions`.
- **Hosts.** Only the main chat composer passes `composerActions`
  (`ComposerDockView`). On a touch host whose "+" is a bare file picker (`directFilePicker`)
  the rows are items of the touch overflow menu instead (`composer-more-trigger`,
  `ComposerActionMenuItems`). A failed or stopped action is shown through
  `ErrorNotice` with no agent hand-off, because the draft below it is unsaved; the
  popover's window Escape listener closes it when the local Crew is hidden.

Writers: `apps/composer_action_frame.py`, `apps/composer_action_grants.py`,
`apps/manifest_contributes.py`, `website/src/composerActions/*`,
`website/src/components/chat-input/composerActions.tsx`.

## 18f. `contributes.selectionActions`: app items on selected chat text

A point on §18b's contract, beside message actions (§18c), link opening (§18d)
and composer actions (§18e). The user selects text in one chat reply and picks an app's item; the app
is handed that text and nothing else.

- **Manifest** (`SelectionActionConfig` in `manifest_contributes.py`): at most 2
  per app; `id`, `title` (1-40 UTF-16 units), optional `icon` (a host glyph-set name, `AppIcon`),
  `entry`, `sources` (subset of `chat`, default `["chat"]`), `minLength` /
  `maxLength` (1-8,000), `effects` (subset of `copy`, `open`), `popover.width`
  (200-480) and `popover.maxHeight` (120-600). A wrong JSON type is refused, never
  coerced; the block serializes resolved defaults and is in the signing payload;
  `entry` gets the same path containment as a panel tab.
- **Grant** (`apps/selection_action_grants.py`, registered in `point_grants.py`):
  family `selectionActions`, one entry per item,
  `<id>:<sources>:<min>-<max>:<effects>` (sorted). Any change is a new entry, so an
  update that adds a source, raises a length or adds an effect is held back and the
  item is not offered until approved; the App Detail page lists the held entries
  and approves them with the other families. The app row carries
  `selectionActionGrant: { approved: [ids], staged: [entries] }`.
- **Frame point** (`apps/selection_action_frame.py`, registered in `app_frame.py`):
  `resolve_selection_action` serves an item only for an enabled app whose current
  entry is approved (`approved_selection_action`), so a revoked or changed item
  stops its mint, frame and fetch. Every mint and renewal names the grant entry the
  dashboard resolved the item at (`?grant=`), and `admit_selection_action` refuses
  it (`403 not_granted`) unless it is the item's current approved entry, so a pick
  made from a menu read before the owner changed the item sends no text, and a
  live frame's next renewal is refused. Its script answers `selection.invoke` by calling
  the handler's `invoke(selection, invocationControls(invocationId))`, where
  `selection` is `{ text, truncated, source }`; `ctx` is `{ appName, theme, fetch }`.
- **Source.** The app never reads the document selection. A host surface offers
  items only through a typed source adapter (`selectionActions/selectionSources.ts`);
  the one source is `chat`, the text `SelectionToolbar` snapshotted inside one
  `AssistantMessage`, trimmed and cut to `maxLength` without splitting a surrogate
  pair. App items get only the selection's one range inside that reply
  (`appTextRef`), never the other ranges of a multi-range selection, which host
  Copy keeps. That text is the selected characters as shown: a link card's hidden
  address is never substituted for selected words of its title. The layer is mounted in the dashboard, popped-out and embedded chat
  shells. A new source is a new `sources` value, which widens every item's grant.
- **Trigger and touch.** One **Apps** button sits in its own row under the host's
  (`SelectionToolbar`'s `appActions`), so the host row never grows. It shows only
  while the dashboard's shared `['apps']` list holds an enabled app with an approved
  item; that list decides the button's presence and nothing else. The button
  hides only while a read of that list is in flight or after a successful read
  with no approved item, and no failure since. If the shared read failed (even
  with an earlier list still cached), the list was invalidated and no read has
  landed since, or the dashboard shell's own
  nav read (`shell/appShell.tsx`, which owns the list there, so the layer does
  not fetch it a second time) has not landed, the button shows (fail open on
  visibility only), so a failure is never silent: opening the menu runs its own
  read, which shows the error row with **Retry**. Grants are unchanged: items
  come only from a successful fresh read. The popped-out and embedded chats have
  no shell read, so their layer fetches the list itself.
- **The menu reads fresh (rule).** The Apps menu reads the app list itself every
  time it opens and lists items only from that read. It never lists cached or stale
  items, and no state carries over between opens. If the read fails, it shows the
  "couldn't load apps" error row with **Retry**, and Retry runs a new read. There is
  no retry state machine and no fallback list. The menu scrolls past the screen
  height. On
  touch the toolbar is the existing dock above the composer and the popover is a
  bottom sheet; nothing intercepts a long-press, and the native selection, handles
  and callout are untouched.
- **Invocation** (`selectionActions/selectionInvocation.ts` on `HostInvocation`):
  sent on `ready`, deadline 2 minutes. The item's `effects` are the invocation's
  `allowedKinds` (`copy`, `open`; never `insert`), so any other kind is answered
  `result.error { code: not_allowed }`; a frame `invocation.close` settles the
  invocation (`settle()`, no cancel); a resize is clamped to 48 and `popover.maxHeight`, and the
  host cancels with `closed` when the popover closes (Escape, Close, a click
  outside, another pick). A capability renewal the gateway refuses with `403` or
  `404` (the app disabled or removed, or the item's grant taken back) cancels the
  live invocation with `revoked`, removes the frame and says the app can no longer
  use the item; a network error or a 5xx leaves it for the frame's next retry.
  Accepted offers fill the
  host's **Copy** and **Open \<host\>** buttons only. Selection frames are not
  registered with the link bridge, so a link clicked in one goes nowhere.
- **Bounds.** No `ready` within 10 seconds, a message over `MAX_HOST_MESSAGE_BYTES`
  or past the token bucket, or a second `load`: the frame is removed and the
  popover says the app did not respond. An app error is shown through
  `displaySafe`.

Writers: `apps/selection_action_frame.py`, `apps/selection_action_grants.py`,
`apps/manifest_contributes.py`, `website/src/selectionActions/*`,
`pages/chat/AssistantMessage.tsx`, `pages/AppDetailPage.tsx`.

## 18g. The pull-request panel reaches an app through the SDK, behind the declared read

`PullRequestPanel` on `@kirocrew/app-sdk` (`website/src/app-sdk/PullRequestPanel.tsx`)
is the chat window's own `components/PullRequestPanel`, the Changes side panel, offered
to an app page. It is App Kit seam level 2. The panel and the `CommentThreads` it renders
call the provider through one injected client (`components/pullRequestClient.tsx`),
whose nine members are all required: with no provider in context they use the
dashboard's `api`, and no dashboard surface provides one. The panel draws every control
and runs every poll the provider supports, whichever client is behind it.

Which client the SDK export hands the panel is decided by the identity the host
published, never by a prop the app passes:

- **external** (an app UI under `AppHost`, a panel tab, a session control): a client over
  the app's scoped transport (`scopedPullRequestClient`), built once `apiPathAllowed`
  covers the read (`/api/source/pull-request`). With it undeclared the export renders an
  `ErrorNotice` naming the path, with the agent hand-off on, and mounts nothing, so no
  request is sent. Each member posts the body the dashboard client posts. Every other
  endpoint the panel calls (`checks`, `status`, `ready`, `auto-merge`, `reply`, `comment`,
  `resolve`, `unresolve`) is a child of the read's path, which covers its children, so
  the declaration that admits the read admits every write: no manifest expresses a
  read-only panel, and the scoped transport still checks each request.
- **builtin**: the dashboard's client, the same rule that keeps the dashboard's query
  client for a builtin page (§ Shared frontend module resolution). A builtin page is host
  code, and its manifest's `permissions.api` was never what scoped it.
- **none** (no identity in context): the external answer with nothing declared, the
  refusal. Every app UI the host mounts carries an identity, and `AppIdentityProvider` is
  off the barrel, so an app cannot reach the builtin answer.

This grants nothing the app does not have already. The matcher is the scoped client's,
which mirrors the gateway's token check, and a bare path covers its children at a slash
boundary, so declaring `/api/source/pull-request` declares the whole family. The
scoping is the frontend guardrail of the trust model, not a boundary: the panel's
requests carry the dashboard user's own authority, as every scoped request does. The
export takes no `onAddToChat`, `onDismiss` or `onReconcile`: those write into the
dashboard's composer and source strip. The export loads the host panel behind a
`React.lazy` boundary: the SDK barrel is in the dashboard shell every app loads, and the
panel is needed only once a page shows a pull request.

An external app's queries live in its own query client, so its panel never reads the
dashboard's `['pull-request-source', url]` entries. Code Review Sage's built-in page
imports the panel from the SDK (`codeReviewSageBoundary.test.ts` pins that no file of
the app imports the host module), and keeps the dashboard client as a builtin.
`AppSdkPullRequestPanel.test.tsx` pins the three answers, that the read's declaration
alone covers every endpoint the panel calls, that an external panel's writes go through
the app's transport, and the request bodies.

Code Review Sage's wheel copy declares `/api/source/pull-request` in its own
`permissions.api` (owner ruling of 2026-11-13 on #26967, comment 6841699202: an app
gets what its built-in already uses, declared in the wheel copy first so adoption is
no widening). The built-in page reads and writes that family today: the panel's members
above, plus the publish bar's `pending-review` and `submit-review`
(`apps/code-review-sage/components/DraftReviewActions.tsx`). The one bare entry is the narrowest the matcher
allows for them, and it also covers `status/refresh`, a read of the same cached
statuses. The page's request carries the owner's session, and the handlers refuse an
app token (`source_providers._authorize_owner_request`), so the app's backend token
gains no reach. A built-in approves what its wheel copy ships at every start, so the
app repository's copy, which declares the same list, adopts with `permission_refusal`
None. Pinned by `test/test_code_review_sage_permission_parity.py` and
`test/test_builtin_permission_parity.py`.

Writers: `website/src/app-sdk/PullRequestPanel.tsx`, `website/src/app-sdk/index.ts`,
`website/public/vendor/kirocrew-app-sdk.mjs`, `website/src/components/pullRequestClient.tsx`,
`website/src/components/PullRequestPanel.tsx`, `website/src/components/CommentThreads.tsx`,
`website/src/app-sdk/sdkLevel.ts`, `apps/app_sdk_level.py`.

## 18h. The issue list reaches an app through the SDK, behind the declared list

`useIssues`, `IssueList` and `IssueCard` on `@kirocrew/app-sdk`
(`website/src/app-sdk/issues/`) list the issues `POST /api/source/issues` returns, through
one query shape (`IssueSearchRequest`) and one row shape (`IssueSummary`,
`website/src/types/index.sources.ts`). The views draw GitHub, GitLab, Jira, Linear and
ServiceNow rows, all five of which the route serves. A ServiceNow list offers no label
filter, since its records have none, and like Jira and Linear it shows no comment count. They are App Kit seam level 6.

The transport is chosen the way §18g chooses the pull-request client, from the
published identity: an **external** app posts through its scoped client once
`apiPathAllowed` covers `/api/source/issues`; a **builtin** page uses the dashboard's
`api.fetchIssues`; **no identity** is the refusal. The refusal is an
`AppApiPermissionError` from the hook, rendered by `IssueList` as an `ErrorNotice`
naming the path, and the query stays disabled, so no request is sent. The matcher
stops at a slash boundary, so `/api/source/issue` (one issue) does not admit the list.

`useIssues` is a `useInfiniteQuery` keyed by the query minus `cursor`, with the
response's `nextCursor` as the page parameter: a changed query or filter starts again
from the first page. `IssueList`'s filter bar edits a copy of its `query` prop (state,
assignee including `me`, labels, text), and a new prop replaces the edits.

Provider strings are rendered as React text with `dir="auto"`. Every link and avatar
url passes `safeHttpUrl` (http(s), no userinfo) before it becomes an `href` or `src`;
a row whose url fails it renders without a link. The two views load behind a
`React.lazy` boundary for the reason §18g gives. `AppSdkIssues.test.tsx` pins the three
transport answers, the singular-path refusal, paging and its reset, both views for all
four providers, and the text and url rules.

Writers: `website/src/app-sdk/issues/`, `website/src/app-sdk/index.ts`,
`website/public/vendor/kirocrew-app-sdk.mjs`, `website/src/api/client/sourceControl.ts`,
`website/src/types/index.sources.ts`, `website/src/app-sdk/sdkLevel.ts`,
`apps/app_sdk_level.py`.

## 18i. The project picker reaches an app through the SDK, behind the declared listing

`ProjectPicker` on `@kirocrew/app-sdk` (`website/src/app-sdk/ProjectPicker.tsx`) is the
dashboard's own `components/ProjectPicker` (Favorites, Recent, Browse, the desktop
shell's system folder picker, New folder), offered to an app page. It is App Kit seam
level 7.

Whether it mounts is decided by the identity the host published, the way §18g chooses
the pull-request client:

- **external**: mounted once `apiPathAllowed` admits every path in the module's
  `PROJECT_PICKER_PATHS` (not re-exported: an app declares the paths in its static
  manifest and never reads the list), each checked on its own: `/api/browse-dirs`,
  `/api/browse-dirs/create` (New folder), `/api/recent-projects` and
  `/api/favorite-projects` (the list, and the add and remove). A bare entry covers its
  children, so the three bare families admit all four; an exact `=/api/browse-dirs`
  admits the listing and not New folder, and the picker refuses. With one not admitted
  the export renders an `ErrorNotice` naming the first missing path, with no agent
  hand-off (it would unmount the form the picker opens from), and mounts nothing, so
  no request is sent.
- **builtin**: mounted, as the dashboard has it.
- **none**: the external answer with nothing declared, the refusal.

Unlike §18g, a mounted picker keeps the dashboard's client rather than a client over the
app's scoped transport. The picker is host code with a fixed endpoint set, so the check
before it mounts covers every request it can send, and its failure notices read the
dashboard client's deadlines, `code`s and journaled error reports: a second client would
name the same refusal differently in an app. This grants nothing the scoped transport
would not, since a scoped request carries the dashboard user's own authority too (the
frontend scoping is the trust model's guardrail, not a boundary) and the matcher is the
same. `AppSdkProjectPicker.test.tsx` pins the three answers, the per-path refusal, the
exact-entry refusal, and that every `api.` member the picker's source calls sends to a
path the list names itself, so a new endpoint in the picker fails the test until the
list names it.

The export takes no `errorHandoff` (its hand-off navigates to the chat and unmounts the
app page with whatever it held) and no `footer`. A built-in that opens the picker
declares the families in its own manifest, so its adopted copy, which reaches the picker
through this export, declares nothing the built-in did not (E9).

Create Folders From Project (`project-scaffolder`) was that built-in. The wheel no
longer ships its copy and keeps only its pin row (`apps/adoption-pins.json`, § 33, "A
pin row with no wheel copy") at `KiroCrewCaptain/kirocrew-app-project-scaffolder` with
`minAppSdkLevel` 7, the level of this export, so a host whose record is still
builtin-owned swaps it in place onto that tree at a restart, keeping `data/`,
`.app_secret`, the approved grants and `enabled`; the rail keeps `/project-scaffolder`
and the `FolderPlus` glyph. Its repository's `app.json` declares the same four families
as the deleted copy, which the row's `deletedCopy` freezes, and nothing else. Its own
family, `/api/project-scaffold`, is also what turns its two host routes on (section
30.2), so core never names the app. A fix to the app lands in that repository.

Writers: `website/src/app-sdk/ProjectPicker.tsx`, `website/src/app-sdk/index.ts`,
`website/public/vendor/kirocrew-app-sdk.mjs`, `website/src/app-sdk/sdkLevel.ts`,
`apps/app_sdk_level.py`.

## 18j. The person's sessions reach an app through the SDK, behind the declared chat paths

`useHostSessions` on `@kirocrew/app-sdk` (`website/src/app-sdk/hostSessions.ts`) hands an
app page the dashboard's live session list and the acts a person takes on a session from
it: reply or steer (`send`), decide its pending tool approval (`decide`) and start a new
session without leaving the page (`create`). It is App Kit seam level 8, shared with §37's
directory entries; a host can report 8 before this seam merged, so an app feature-detects
the export through a namespace import, never the level alone.

It is host code. `sessions` projects `selectSlotsWithLiveLastTs` newest first by
`recencyEpoch`, with the title `sessionDisplayTitle` gives, the agent label
`agentOrDefaultLabel` gives against the dashboard's own shared `['default-agent']` entry
(read with the dashboard's query client, which its socket keeps current, not the app's),
the live state, the message count and the newest message. `needsFullChat` is the slot
list's `needs_full_chat`, read as a literal `true`: the session waits on a change card the
person can still act on (not dismissed, and `pending`, `failed` or `applying` in a state
the store's own expiry pass, `CardStore._refresh`, would leave as it is), a live
guide offer (`offered`, `active` or `target_missing` before its expiry) or a browser `ask`
parked on the live card before its deadline. `ChatEmbed` draws none of these, so a host
sends the person to the session. `dashboard/full_chat_waits.py` reads each from the store
that owns it (`CardStore.holds_open_card`, `GuideStore.holds_live_guide`, the live hub's
quick-ask binding), never from transcript rows, and the card and guide broadcasts and the
hub's ask listener push the slot list when one moves. An MCP elicitation is not in it:
it already sets `pending_approval`. `send` is chat-core's `sendTurn`
over the dashboard wire, `decide` is `api.decideApproval` and `create` is
`api.createChatSlot()`, so a session the app shows reads and behaves as the sidebar's row
does. The scoped transport alone could not: its `POST /api/chat/slots` names the app
(`embed_app`), which makes a session the app owns rather than the person's, and the live
list would be a full re-read on every `mc:app:slots`.

Which members an app may use is decided by the identity the host published, the way §18i
decides the picker:

- **external**: a member is admitted once `apiPathAllowed` admits every path it sends,
  each on its own (`HOST_SESSIONS_PATHS`): `sessions` needs `/api/chat/slots` and
  `/api/config/default-agent`, `send` needs `/api/chat`, `create` needs `/api/chat/slots`
  and `/api/dashboard/config` (the default memory mode `createChatSlot` reads), and
  `decide` checks the one route it sends, `/api/chat/slots/<key>/approve` for a session's
  own request or `/api/approvals/<id>/<action>` for a background one. A member not
  admitted sends nothing: `sessions` is `null`, the default-agent read stays disabled, and
  `send`, `create` and `decide` reject with `AppApiPermissionError`. `can` answers the same
  checks so a page can hide a control that would refuse.
- **builtin**: every member, as host code.
- **none**: the external answer with nothing declared, the refusal.

This grants nothing the scoped transport would not, since a scoped request carries the
dashboard user's own authority too (the frontend scoping is the trust model's guardrail,
not a boundary) and the matcher is the same. A pending approval is a frozen object the
hook hands out; its decide target (`ApprovalTarget`, with the native `mid` or the
coordinator `instance`) is kept in a `WeakMap` keyed by that object and never published,
so an app decides only a request the dashboard showed it, and an object it built itself
decides nothing (`gone`, no request sent). `decide` resolves to the dashboard approval
card's own outcome and words: `decided`, `settled` (another person decided first, 409
`already_resolved`, `settledElsewhereLine`), `gone` (`isTerminalApprovalRefusal`) or
`failed` with the card's sentence and the journaled error report. A pending approval
whose slot carries `aws_first_use` (a first-use AWS card, whose account and role only the
chat's own card shows, [security](security.md)) is `rejectOnly`: this form names the tool
alone, so an approve of it sends nothing and resolves to `reject-only` with a sentence that
sends the person to the chat, while its reject is sent as any other. The flag and the
outcome ride level 8 with the hook, as `needsFullChat` does: the refusal is host code, so
every app gets it on a host that has it with no bundle change, and an older host's
approval has no `rejectOnly` and decides as it always did, so an app tests
`rejectOnly === true`. `send` resolves to the chat-core receipt status (`dispatched`,
`queued`, `refused` with the server's reason, `unknown`, `response-late`,
`transport-error`) and never rejects for a delivery outcome.
Opening a session in the chat stays `useChatLauncher().openChat({ slotKey })`; reading a
session's messages, the cron list and the subagent list stay scoped reads
(`GET /api/chat/slots/<key>`, `GET /api/crons`, `GET /api/spawn`).

Agent Worlds declares what its built-in page called (owner ruling of 2026-11-13 on
#26967, comment 6841699202: an app gets what its built-in already uses, declared in the
wheel copy first so adoption is no widening): `=/api/chat`, `/api/chat/slots`,
`/api/approvals`, `=/api/crons`, `=/api/spawn`, `=/api/config/default-agent` and
`=/api/dashboard/config`. The two families are bare because their key is a path segment;
every other entry is exact. The wheel ships no copy of the app, so its pin row's
`deletedCopy` freezes that list (§ 33, "A pin row with no wheel copy"), and the app
repository declares the same list. Pinned by `test/test_agent_worlds_permission_parity.py`,
which reads the frozen copy from the shipped pin table and asks E9 (`widening_refusal`
against `deleted_copy_baseline`) of the repository's list (None), of that list plus one
path and of a bare `/api/chat` (`permission_widening`), and checks that the frozen entries
reach every path the page calls and none of the paths beside them.
`AppSdkHostSessions.test.tsx` pins the three answers, each member's own admission, that
every request the members send is admitted by the documented list, the create without
`embed_app`, both decide routes, the decide outcomes, the reject-only approval and the
forged approval.

Agent Worlds (`agent-worlds`) ships no wheel copy and keeps only its pin row
(`apps/adoption-pins.json`, § 33) at `KiroCrewCaptain/kirocrew-app-agent-worlds` with
`minAppSdkLevel` 8, the level of this export, which its page calls (`adoption_pin.py`
reads only the manifest and Python, so on its own it finds the exact `permissions.api`
entries at level 7). A host whose record is still builtin-owned swaps it in place onto
that tree at a restart, keeping `data/`, `.app_secret`, the approved grants and
`enabled`; the rail keeps `/worlds` and the `Gamepad2` glyph from the row's `legacyNav`,
and the scene a person chose comes back from the same saved-state keys. Its
repository's `app.json` declares the list above and nothing else, so E9 holds nothing
back. A new session the adopted page starts is a `create` of this export, so it starts
on the default approval mode, not the person's stored one: the app SDK is an OTHER
create site (`newChatStartModeCallsites.test.ts`). A fix to the app lands in that
repository.

Writers: `website/src/app-sdk/hostSessions.ts`, `website/src/app-sdk/index.ts`,
`website/src/app-sdk/scopedApi.ts` (`permissionDenied`, the one refusal both share),
`website/src/api/client/approvals.ts` (`decideApprovalPath`, the route both the decide and
its check read), `website/public/vendor/kirocrew-app-sdk.mjs`,
`apps/adoption-pins.json` (Agent Worlds' frozen row).

## 18k. An app web origin is the app's own origin on the dashboard's port

An app whose UI frames its own backend's pages (a local reverse proxy in front of
a third-party site is the case this exists for) needs that frame to have a real
origin, with its own cookies and storage, kept apart from the dashboard. Framing
the backend's loopback port gives it one only when the browser runs on the
gateway's machine: a dashboard reached through one `ssh -L` forward resolves that
port on the browser's machine, so the frame goes blank.

**Opt-in.** `backend.webOrigin: true` (`apps/manifest_sections.py`, parsed like
`signedPrincipal`: only the JSON boolean turns it on). The app name becomes a DNS
label, so `validate()` refuses it on a name longer than 63 characters.

**Routing.** `apps/app_web_origin.py::app_web_origin_middleware` sits in the
dashboard chain directly inside the deny-audit boundary and outside the host
canonicalization, the headless dashboard filter and the `Host` barrier (§ the chain in
`dashboard/server_runtime/middleware_chain.py`). A `Host` under `.apps.localhost`
is decided there and reaches no dashboard layer. Headless mode keeps this dispatch:
an enabled app's root page, assets and unmatched navigation paths belong to the app,
not to the removed dashboard. The app's locality, listener and enablement checks
still decide every request:

- served only to a direct local request (`is_direct_local_request`, and not
  `is_proxied_request`): a loopback peer with no forwarding header, not relayed.
  An `ssh -L` forward is served; a tailnet, relayed or proxied peer gets 421.
  A forward the container's host delivers into a container's loopback is served
  too (`is_host_forwarded_request`): the socket's address is loopback and the
  peer is link-local, as when the container's SSH server runs on its host and
  its forwards arrive from the host's end of the link (for example
  `169.254.255.193`), still with no forwarding header. The kernel drops a
  `127.0.0.0/8` packet that arrives on a real interface, so only the host itself
  produces that shape. Every other gate keeps `is_direct_local_request`. A
  request that arrived on the Session Manager listener's port gets 421 too,
  checked by listener (`SsmGate.owns`) because this router runs before that
  listener's gate;
- only on a port the dashboard's own loopback origins in `allowed_origins` name
  (the bound port and `KIROCREW_ALLOWED_LOOPBACK_PORTS`), or on a Remote Crew
  pane port a signed pane token recorded (below), else 421. A missing `Host` port
  is the HTTP default, 80, and is served only when 80 is one of those dashboard
  ports;
- only for `<name>` that is installed, enabled, opted in, gateway-managed and has a
  tracked backend port, else 404 with a body that names nothing; a name under the
  suffix that is not one DNS label is 404 too;
- relayed to `http://127.0.0.1:<backend port>` with path, query and body
  unchanged, HTTP and WebSocket, streaming, with no total time bound (an idle
  bound only), and with `Host` set to the canonical app name and explicit port.
  A WebSocket message under 64 MiB is relayed in either direction
  (`_MAX_WS_MESSAGE_BYTES`, above aiohttp's 4 MiB default because a live document
  sync can send larger frames); a larger one closes the relay with 1009. aiohttp
  checks the size once a frame is complete, so the cap bounds a message built
  from many frames or a compressed one. When either side ends, both legs close
  with the code that side reported: no status (an empty close frame, or 1005)
  becomes 1000, a dropped connection (1006, or 1015) becomes 1001, and a code outside
  1000-4999 becomes 1002, because those codes are never sent. The relay follows
  no upstream redirect: `ws_connect` has no switch for that, so both sessions
  the relay dials through carry a `TraceConfig` (`_NO_REDIRECTS`) that closes a
  30x answer and fails the upgrade with 502, and `Kiro-Relay-Authorization`
  never reaches the redirect target. The HTTP relay passes
  `allow_redirects=False` itself.

**Remote Crew pane ports.** A pane loads this dashboard at
`http://<hub's loopback name>:P`, where P is the hub's SSH forward port and
usually not a dashboard port here (Instances spec §4). The pane's dashboard
token carries the signed `embed_parent_port` claim, the hub page's port. When
the token layer authenticates a dashboard (non-app) request with such a token,
on a direct local or host-forwarded request whose `Host` is `localhost`, `127.0.0.1` or
`kirocrew.localhost` on a port P (no port in `Host` reads as 80, as the router
reads it), it records
`P -> {parent port: session_exp}` in memory (`apps/pane_ports.py`,
`note_pane_request`, called from `token_auth_middleware` after the credential is
published, so both a `?token=` exchange and a cookie-authenticated request
record). A token that also carries `embed_forward_port` records only the port
it names; one without it (minted by an older hub) records the port in `Host`.
The record keeps a union of parents per port (two hubs can reach this gateway on
the same P), at most 16 ports and 4 parents per port, least recently recorded
dropped first; a pairing keeps the latest `session_exp` any token gave it, so
an older session on the same ports never cuts short a newer one's grant;
expired parents are dropped when read, and nothing survives a
restart (the pane's next authenticated request records it again). The Session
Manager listener's requests never reach the token flow, so they never record.
On a recorded, unexpired P the router serves as on a dashboard port, and its
`frame-ancestors` is `'self'`, P's loopback origins and
`parent_port_frame_ancestors(parent)` for each live parent, never a wildcard:
the directive is matched against every ancestor, and the app frame sits inside
the pane, which sits inside the hub page. The hub picks P on its own machine, so
P can equal one of this gateway's dashboard ports; P is then recorded too, and
the router adds each live parent's `parent_port_frame_ancestors` to that port's
usual ancestors. The record admits no new peer: a
request on P must still arrive straight from this machine, which an SSH forward
or local code already reaches the backend's own port from.

Every decision is audited, because each one is a permission decision: one SEL
`api_access` row per served request, reads included (`outcome=granted`,
`resources` the canonical app host and path, with ` (pane port)` on a pane
port), one per new pane port pairing or extended expiry (`operation=record pane port`),
and per refusal (`outcome=denied`,
the refusal reason in `error`), both `source=app_web_origin`. A write that fails
loses its row and never changes the decision (`_audit`).

**Credentials.** Nothing the gateway trusts crosses: `Authorization`, the
internal-auth headers, relay identity headers and every `X-KiroCrew-*` header are
dropped, the dashboard's `mc_token*` / `mc_refresh_*` cookies are removed from
`Cookie`, and the request is not signed. A backend treats `X-KiroCrew-Proxy` as
proof that the API proxy (§24) forwarded a call; a page on the app origin may be
a third party's scripts, so signing there would hand them the backend's
gateway-only API. The app's own credential (for example a launch token traded
for a host-only cookie) is the only one on this origin. A framed site that signs
in with bearer or Basic auth therefore needs the app's backend to add
`Authorization` itself.

**Response.** Hop-by-hop headers and `Clear-Site-Data` are dropped, every
`Set-Cookie` loses its `Domain` (host-only, so one app's cookie never reaches
another app's name), and each comma-separated CSP policy the backend sent loses
only its `frame-ancestors` directive. Every other directive and every non-empty
policy stays enforced. One more policy carries `frame-ancestors 'self'` plus the
dashboard's loopback origins (`frame_ancestors_value`), or on a pane port the
pane's and its recorded parents' loopback origins. The dashboard's own
security headers are not applied.

**Dashboard side.** `APP_WEB_ORIGIN_CSP_SOURCE` (`http://*.apps.localhost:*`) is in the
dashboard's `frame-src` and `connect-src` always (the frame, and the no-cors
reachability probe an app runs on it). The CSRF allowlist does not gain it, so a
page on an app origin cannot post to a dashboard API: `check_origin` refuses its
Origin. `.apps.localhost` is two labels below `localhost`, apart from the
single-label Remote Crew pane names and from `kirocrew.localhost`.

**One site for every app.** `localhost` is not on the Public Suffix List, and
under the list's default rule an unlisted top-level name is a public suffix, so
a browser may count every app origin as the one site `apps.localhost`. Each app
still has its own origin, storage and host-only cookies, but `SameSite` cookies
do not keep one app's framed pages from another app's backend. An app checks
`Origin` or a CSRF token on the routes that change state; the manifest reference
says so.

**Discovery.** `appWebOrigin(name)` on `@kirocrew/app-sdk`
(`website/src/app-sdk/webOrigin.ts`), App Kit seam level 8, answers
`http://<name>.apps.localhost:<location.port>` when the dashboard is on
`localhost`, `127.0.0.1` or `kirocrew.localhost` over http, and `null` otherwise.
That includes an IPv6 dashboard: CSP `frame-ancestors` cannot express its
bracketed host source, so the app origin cannot be framed there. A published
HTTPS host has no app origin. A Remote Crew pane is on its hub's own loopback
name, so it answers one, which the crew's gateway serves once the pane's token
recorded its port. `appWebOriginStatus(name)` (level 11) answers `{origin, reason}`: `loopback` with the origin, or `null` with
`remote-front-door` (https or any other host name: open the app's upstream page
in a new tab rather than frame a loopback port, which on this viewer's device is
the viewer's own machine), `ipv6`, or `invalid-name`. It reads the dashboard's
host name only, not whether this browser reaches the name, so an app probes the origin (a `no-cors` fetch, which `connect-src`
admits) before it switches its frame, and keeps its loopback frame when the
probe fails. An app on an older
host finds no such export and keeps its own loopback frame.

Not covered: a dashboard reached over a published HTTPS host (it has no wildcard
name or certificate for app hosts), Session Manager forwards (a Remote Crew pane
over SSM included), and the desktop app's own page when it reaches its gateway on
a managed forward port that is not opted in through
`KIROCREW_ALLOWED_LOOPBACK_PORTS`. Each keeps what the app did before.

Writers: `apps/app_web_origin.py`, `apps/pane_ports.py`, `dashboard/token_auth.py`
(the record call and the `embed_forward_port` carry), `dashboard/refresh_tokens.py`,
`dashboard/handlers/auth_refresh.py`, `dashboard/handlers/core_local_token.py`,
`cli_server_requests.py`, `cli_parser_gateway.py`, `instances/token_mint.py`,
`instances/ssh_tunnel_manager_transport.py`, `instances/ssh_tunnel_manager_tokens.py`,
`apps/manifest_sections.py`, `apps/manifest.py`,
`dashboard/server_runtime/middleware_chain.py`,
`dashboard/server_runtime/security_headers.py`, `website/src/app-sdk/webOrigin.ts`,
`website/src/app-sdk/index.ts`, `website/public/vendor/kirocrew-app-sdk.mjs`,
`website/src/app-sdk/sdkLevel.ts`, `apps/app_sdk_level.py`.
Tests: `test/test_app_web_origin.py`, `test/test_app_web_origin_panes.py`,
`website/src/app-sdk/webOrigin.test.ts`.

## 18l. A session's changed files and their diffs reach an app through the SDK, behind the declared reads

`SessionChanges` on `@kirocrew/app-sdk` (`website/src/app-sdk/SessionChanges.tsx`) is
the chat window's own `pages/chat/SessionFilesList` (the Files tab's Edited view) beside
`components/DiffPanel` showing the change picked in it, offered to an app page.
`DiffView` (`website/src/app-sdk/DiffView.tsx`) is `components/DiffPanel` alone: it
takes both texts, sends no request and renders the same under any identity. Both are
App Kit seam level 12. The list and the diff read through one injected client
(`pages/chat/sessionFilesClient.tsx`, two members); with no provider in context they
use the dashboard's `api`, and no dashboard surface provides one.

Which client `SessionChanges` hands them is decided by the identity the host published,
the way §18g chooses the pull-request client:

- **external**: a client over the app's scoped transport (`scopedSessionFilesClient`),
  each member sending the query the dashboard client sends. The list mounts once
  `apiPathAllowed` admits `/api/project/session-files`; without it the export renders an
  `ErrorNotice`, centred in the component's area, with the agent hand-off on, and mounts
  nothing, so no request is sent. The diff of a picked file needs
  `/api/project/session-file-diff`; without it the diff's place shows its own refusal,
  worded as that file's changes, the row's Show changes, and the diff is never mounted.
  Each refusal gives its reason first (this app's developer has not allowed it), names
  the undeclared path after it, and ends by telling the person to ask the app's developer
  to add it. The two paths are siblings at a slash boundary, so neither declaration
  admits the other, and the scoped transport still checks each request.
- **builtin**: the dashboard's client, as §18g keeps it for a builtin page.
- **none**: the external answer with nothing declared, the refusal.

This grants nothing the app does not have already: both reads are the ones `useAppApi()`
would send for the same declaration. The declaration is the in-page guardrail the scoped
transport applies, not a gateway boundary: an in-page request carries the owner's session
with no app claim, so `SessionChanges` reads whatever slot it is given, as `ChatEmbed`
does. The handlers' foreign-slot refusal (`dashboard/session_files.py`, `_gated_slot`)
applies to app tokens, the requests an app's backend sends. The list's `onBrowse` and its file-open
hand-off are not offered: they open tabs in the chat window's side panel. Picking a row,
or its Show changes control, shows that file's recorded change; the diff query's key
carries the row's change time, so a newer edit reads the diff again. The list and diff
load behind one `React.lazy` boundary, and `DiffView` behind its own, so the shell chunk
every app loads carries neither. `AppSdkSessionChanges.test.tsx` pins the three answers,
the per-path refusals, that the dashboard client is untouched under an external app, and
the request queries.

Writers: `website/src/app-sdk/SessionChanges.tsx`, `website/src/app-sdk/SessionChangesBody.tsx`,
`website/src/app-sdk/DiffView.tsx`, `website/src/app-sdk/index.ts`,
`website/public/vendor/kirocrew-app-sdk.mjs`, `website/src/pages/chat/sessionFilesClient.tsx`,
`website/src/pages/chat/SessionFilesList.tsx`, `website/src/app-sdk/sdkLevel.ts`,
`apps/app_sdk_level.py`.

## 18m. `contributes.sessionCreateItems`: an app prepares the project before the session exists

An app row in the Sessions **New** menu (the sidebar's split create button). The app
does its own preparation (mount a filesystem, check out a worktree) and Kiro Crew
then creates the person's session on the directory it prepared. The host renders
and dispatches the row; no app markup or code runs in the menu.

- **Manifest** (`SessionCreateItemsConfig` in `manifest_session_create.py`): at most
  3 rows per app; `id` (kebab slug of at most 64, unique in the app), `label` (1-120
  UTF-16 units), optional `icon` (a host glyph name, at most 120), `endpoint` (at most
  512). A wrong type, an unknown key or a duplicate id refuses the install; a list
  over the cap is refused with no row kept.
  `AppManifest.validate` checks `endpoint` with `app_endpoint_allowed` WITHOUT the
  proxy namespace: it must route under `/api/apps/<app>/`, with no traversal, no
  other app and no core segment. The block is in the signing payload.
- **Not a startup app.** The point names an app route, so it is not in
  `startup_modules.BROWSER_ONLY_CONTRIBUTIONS`.
- **Render** (`website/src/apps/sessionCreateContributions.tsx`): rows come from the
  shared `['apps']` cache, enabled apps only, re-validated with the same rules (the
  in-gateway `endpointAllowed` mirror of `fileMenuContributions.tsx`), capped before
  validation. Each row names its app beside its label (`contributed_by`).
- **Dispatch.** Picking a row re-reads the app list and finds the row again; a row
  whose app is disabled or removed, or whose endpoint changed, calls nothing. The
  host then POSTs `{ item_id }` to the endpoint (no session key, `redirect: 'error'`).
  A 2xx answer must be `{ project_dir, title? }` with an absolute `project_dir`; the
  host creates the session through `createSlot({ project, projectAtCreate: true,
  title })`, which sends `project` on `POST /api/chat/slots` itself. The server judges
  it as the project route judges a pick (`probe_project_dir`: real path, a directory,
  not sensitive; then not inside the data home) and applies it before the session is
  first published, so a refused directory never makes a session. On Windows a share
  outside the gateway's own roots (`hooks.unc_probe_allowed`) is refused before any
  probe, because the text can come from an app. The create runs with
  `activate: false`; once it settles the session opens (`switchSlot`) only if the
  person is still where they clicked, crew windows included.
- **No session on failure.** An endpoint error, an unusable answer or a refused bind
  leaves no session; the failure shows in the sidebar's existing New chat error
  notice (`newChatError`).

Writers: `apps/manifest_session_create.py`, `apps/manifest_contributes.py`,
`apps/manifest.py`, `dashboard/chat_api/slot_create.py` (`_birth_project`),
`website/src/apps/sessionCreateContributions.tsx`, `website/src/store/chat/lifecycle.ts`,
`website/src/pages/chat-sidebar/create.ts`, `website/src/pages/chat-sidebar/SidebarHeader.tsx`.

## 18n. The project file tree reaches an app through the SDK, behind the declared tree read

`FileTree` on `@kirocrew/app-sdk` (`website/src/app-sdk/FileTree.tsx`) is the chat
window's own workspace tree (`pierre/PierreWorkspaceTreeImpl`, the Files rail's and the
folder tab's tree), offered to an app page. It is App Kit seam level 19. The tree reads
through one injected client (`pierre/workspaceTreeClient.tsx`): `tree` (`/api/project/tree`,
one level, or one folder with `dir`), `gitStatus` (`/api/project/git/status`, or null),
and `hostFileActions`. With no provider in context the tree uses the dashboard's `api`,
and no dashboard surface provides one.

Which client the export hands the tree is decided by the identity the host published,
as §18g decides it:

- **external**: a client over the app's scoped transport (`scopedWorkspaceTreeClient`),
  built once `apiPathAllowed` covers `/api/project/tree`. With it undeclared the export
  renders an `ErrorNotice` naming the path and mounts nothing, so no request is sent.
  `gitStatus` is built only when `/api/project/git/status` is covered too; null, the
  tree sends no status read and draws its rows uncoloured. Each request is the
  dashboard client's own URL (`projectTreeUrl`, shared with `api.projectTree`), under the
  same deadline. `hostFileActions` is false: the row menu drops Download and the rows
  installed apps contribute (`contributes.fileMenuItems`), whose requests
  (`/api/file-download`, the contributing app's endpoint) are neither of the declared
  reads. With no row handler either, no row can hold an action, so the tree wires no
  row menu at all: no "..." on a row, and no empty menu state for a keyboard user.
- **builtin**: the dashboard's client, Download and contributed rows included.
- **none**: the external answer with nothing declared, the refusal, even under a scoped
  provider that declares both reads (only a host publishes an identity).

The shared tree draws a failed status read only in its changed-files mode, which the
export never uses, so the export draws it itself: a partial `ErrorNotice` above the
rows (the Git panel's filter-refusal copy, else its own `appSdk.fileTree.status_failed`,
which says the changed files are not marked; the Files rail's `status_failed` is unchanged), read by a disabled
observer of the tree's own `['git-status', dir]` query, which sends nothing until its Retry
(drawn beside it, except for a filter refusal no re-read changes) re-reads that query. The rows
stay usable, uncoloured. The export keys the tree on `projectDir`, so a page that switches project, even to one
whose listing is cached, gets a fresh model: one project's loaded folders and refusals
never carry into another's reads. Neither the refusal nor the failed-read notice carries the agent hand-off: it navigates
to the chat and unmounts the app page with whatever it had not saved (§18i). The shared
tree's own notices (unreadable folders, a refused or failed folder read, an unreadable
root, a failed status read, a contributed row's failure) offer it only when
`hostFileActions` is true, so an external app's tree offers it nowhere. A failed
read names its cause with the Files rail's copy (`TREE_FAILURE_KEYS`) and a Retry when
another read can answer differently. It takes the tree's place only while nothing is listed:
a failed refresh of a listed tree (a poll, a focus refetch) keeps the tree mounted, with its
loaded folders and selection, under an inline notice with a Retry beside it, as the Files rail
does. When another read can answer differently that notice is `appSdk.fileTree.refresh_failed`
("showing the last one"), since the rows on screen are the last listing. A host that hides the page (`info.active` false)
pauses every tree read, the export's own and the shared tree's (`active`). The export
calls `onOpenFile` exactly once per change of the opened file (none to A, or A to B). The
opened file is a ref in the export, read and written synchronously: the last file it
handed over, or a project file the page moved `selectedPath` to (moved in a layout effect,
after the tree's own, so a notification for the previous file in that commit stays
silent). The shared tree reports a kept selection again on a listing refresh, a filter
change and twice in one click on a filtered row; it reports nothing for a multi-selection
or its own echo. None of those is a change, so none fires. While a `selectedPath` change commits,
the export ignores every report (set in render, cleared by a layout effect after each
commit): the tree's echo deselects the rows it replaces one at a time, and a row it leaves
selected for a moment is no user open. Limits: a cleared `selectedPath`
or one outside the project moves nothing, because the tree keeps the row selected (its
behaviour in the Files rail, unchanged here), so re-picking the file the page just closed
fires only after another file is opened; re-clicking the opened file never fires. A
refresh that leaves exactly one file of a multi-selection (the others deleted) is reported
by the shared tree as that file's selection, which the export cannot tell from a click, so
it fires for that file, as the Files rail opens it. The shared tree's selection handling is
main's. Opening a filtered row closes the filter (Pierre's
row click), as in the Files rail; a changed `searchQuery` filters again.

This grants nothing the app does not have already. The gateway answers the tree read
only for a directory it knows as a project (`_match_known_project_for`, 403
`unknown_project_dir` otherwise), refuses a sensitive project root, holds `dir` to a
link-free folder strictly inside it, and redacts the listing, for every caller alike;
none of that changes here. The scoping is the frontend guardrail of the trust model, not
a boundary: the tree's requests carry the dashboard user's own authority, as every scoped
request does. The tree reads no file contents: a click hands the absolute path to the
app's `onOpenFile`, and reading that file through the scoped client needs
`/api/file-read` declared. `projectTreeUrl` carries the owner's Show hidden files
setting (`hidden=1`), so with it on an app's tree lists git-ignored dot-file names, never
their contents, behind the same sensitive-path fence. The export takes no `onAddToContext`, `onUploadRequest`,
`onNewFileRequest` or `onOpenFolder`: those write into the dashboard's composer, dialogs
and folder tabs. The tree's runtime loads behind `pierre/tree.tsx`'s `React.lazy`
boundary, so the SDK barrel in the dashboard shell does not carry it. An external app's
queries live in its own query client, so its tree never reads the dashboard's
`['project-tree', dir]` entries.

`AppSdkFileTree.test.tsx` pins the three answers (no identity under a scoped provider
included), the separate status declaration, the
request URLs, that an external tree's reads go through the app's transport and its row
menu offers nothing, that its notices offer no agent hand-off, and the failed-read Retry.

Writers: `website/src/app-sdk/FileTree.tsx`, `website/src/pierre/workspaceTreeClient.tsx`,
`website/src/pierre/PierreWorkspaceTreeImpl.tsx`, `website/src/api/client/files.ts`,
`website/src/app-sdk/index.ts`, `website/public/vendor/kirocrew-app-sdk.mjs`,
`website/src/app-sdk/sdkLevel.ts`, `apps/app_sdk_level.py`.

## 19. Spec Builder ships from its own repository

Spec Builder (`spec-builder`) has left this repository: it installs from
`KiroCrewCaptain/kirocrew-app-spec-builder` at the commit its pin row names (§ 33), and
that repository owns its backend, its page, its routes and their tests, the decision
record and its outbox included. Core keeps three things for it.

- **The decoupling gate.** `test/test_core_spec_builder_decoupling.py` runs the shared
  `test/core_app_independence.py` scans: no module under `src/kiro_crew` outside
  `apps/builtins/`, and no `scripts/` file, imports `kiro_crew.apps.builtins.spec_builder`
  or names `spec_builder` / `spec-builder` in a non-docstring string. The one pinned
  string is the docs lint's runtime-data row for
  `apps/spec-builder/data/trust/spec-builder-decisions.json`, which [security](security.md)
  cites. The outbox's process-local claim sets are the app's own, and the same test pins
  that `DashboardState` declares neither.
- **The queue drain's fold.** When the drain folds queued answers into one row, the row
  keeps every `spec_decision_delivery_id` it folded under `spec_decision_delivery_ids`
  (`dashboard/chat_turn/queue_drain.py`), so the app's outbox finds an earlier answer on
  the merged row. The fold names no app id.
- **The decision record's fence.** The record sits in the `trust/` directory the app
  declares in `agentReadOnlyDirs` (§ 39), so agents can read it and cannot write it.

Writers: `dashboard/chat_turn/queue_drain.py`. Tests:
`test/test_core_spec_builder_decoupling.py`, `test/test_queue_drain_preserve_decision_id.py`.

## 20. The App Registry is composed by pipeline owner

The App Registry runs the whole App Store pipeline: the environment every registry
child starts with, what a clone URL may be, which registries are in force and what
each is trusted with, the on-disk caches, the git processes that fill a checkout,
the store listing, and the install transaction. That behaviour is specified in §0,
§12 and §14 to §16 above and in [security](security.md) under "Federated registry
validation & refresh". This section records which module owns which part, so a
change lands in its owner.

| Module under `src/kiro_crew/apps/` | Owns |
|---|---|
| `registry.py` | The facade: the only import path and patch surface, plus the build step (`_run_app_build`) and the two index-entry name gates (`_admit_cached_index_entries`, `_admit_fetched_index_entries`) |
| `registry_pipeline/subprocess_env.py` | The environments registry children start with: `minimal_env`, the credential-free `anonymous_git_env`, the `detectInstalled` probe env, and `_git_network_env`, which adds the operator's proxy and CA-bundle variables (`_GIT_NETWORK_ENV_KEYS`) to the git clone/fetch/pull spawn only, never to an install, build or app child, because a proxy URL can carry credentials. `_git_network_step_env` builds that environment for one network step from the ssh-agent forward the step's own `wrap_argv` applied (`forward_ssh_auth_sock_out`), not the one it asked for. Kept, it repairs a stale `SSH_AUTH_SOCK` off the event loop (`resolve_ssh_auth_sock`, the agent-session spawn's repair): the gateway's own value names the agent socket of the login session it was started in. A socket the repair finds is used only when it is the operator's own (`_found_agent_socket`, through `agent_socket_refusal`). Not kept, it runs no repair and removes `SSH_AUTH_SOCK` and `SSH_AGENT_PID`. A fetch, pull or clone that cannot reach the remote appends the fixed `_GIT_NETWORK_FAILURE_HINT` (`git_targets.py`), which names the variables and never their values. The `_SAFE_ENV_KEYS` allowlist that `minimal_env` and `anonymous_git_env` share carries `ProgramData`, a path rather than a credential, because Win32-OpenSSH exits 255 with no output when it is unset and every ssh:// clone on Windows then fails |
| `registry_pipeline/git_targets.py` | Clone-target text: the target an entry names, host and SSH parsing, the unsupported query, fragment and ambiguous SSH/SCP forms, userinfo stripping, normalization and comparison, the one-shot credential environment, the fixed classes credentialed git output is reduced to, and the fixed cause a failed registry index fetch is classified into (`_classify_registry_fetch_failure`). ssh's `Permission denied (<methods>)` is matched by `kiro_crew/ssh_auth_refusal.py`, which the remote crew token mint shares. This owner binds its names (`_is_ssh_auth_refusal`, `_ssh_method_list_closes`, `_SSH_REFUSAL_PREFIX`, `_SSH_METHOD_CHARS`) for the facade and `manifests.py` |
| `registry_pipeline/gh_credential.py` | The second attempt at a private `https://github.com/<owner>/<repo>` source: the URL check that is the only repository text reaching a `gh` argv (`_github_https_repo`), the output shape that reads like a private repository (`_private_github_shaped`), the argv-only access check through the hardened `github_runner` (`_gh_access`, causes `gh_missing`, `gh_signed_out`, `gh_no_access`, and `gh_strict_mode` when strict provider-binary mode is on), the network-step env that makes `gh` git's only credential helper (`_gh_credential_env`), and the install banner sentence. Kiro Crew never reads the token; an index-originated fetch never reaches it |
| `registry_pipeline/caches.py` | Everything under `cache/app-manifests`: manifest-cache and index-cache identity, paths, TTLs, reads and writes, expiry, garbage collection, and the legacy-filename migration |
| `registry_pipeline/sources.py` | Which registries are in force: the bundled seed and edition rows, pinned and effective registries, identity keys, trust tiers, clone-host trust and sandbox mode, and the owner-designated same-repo carve-out with its SEL records |
| `registry_pipeline/recovery.py` | The checkout slot (`app_source_dir`), move-aside with a refreshed retention clock, restore, the restorable subset, and the sweep of `.stale-*` / `.partial-*` siblings |
| `registry_pipeline/clone_metadata.py` | The bounded, sensitive-path-gated reads of an existing checkout's git metadata (`.git/HEAD`, loose refs, `packed-refs`): `_read_git_metadata_bounded`, `_read_clone_branch`, `_clone_branch_matches` and their size limits |
| `registry_pipeline/checkout.py` | The git processes that fill a checkout: fetch by branch or pinned commit, clone-or-pull with origin and branch re-convergence, the origin read, the timeouts, the process-group kill, and the scratch dir a throwaway clone fills: `_mkdtemp_settled` makes it off the loop and removes it when a cancel lands during that hop, and `_rmtree_force_settled` removes it whole before a cancel propagates |
| `registry_pipeline/store_art.py` | Store art for a not-installed app: the manifest paths that name it, and the owner-tier prewarm that writes its manifest and image bytes into the caches the blob proxy serves from, right after a fresh index fetch |
| `registry_pipeline/indexes.py` | External index fetch, the configured-branch rule, fetch-then-swap caching, load with stale fallback, and the install-time owner-tier confirmation (`_owner_tier_confirmed`). A failed index clone that carries no URL or proxy credential logs git's exit code beside its redacted stderr tail, since the tail of a silent ssh failure is only git's generic `fatal` line |
| `registry_pipeline/manifests.py` | An app's `app.json` for the store: subdirectory containment, fetch from the verified checkout or a throwaway clone, resolution through the cache, and the merge with its blob-proxy asset paths |
| `registry_pipeline/catalog.py` | The store listing and lookups: seed, catalog and external precedence, install status, trust fields, refresh, and the row and candidate resolution install and consent go through |
| `registry_pipeline/install_desktop_gate.py` | The desktop build-step verdict (`_desktop_build_refusal`) and its code `DESKTOP_BUILD_STEP_UNSUPPORTED`, judged on the copy the install would produce (`_installed_tree_preview`) with the runtime's own provisioning predicates, and the build step's probe of it (`_desktop_gate_probe`) |
| `registry_pipeline/install_rollback.py` | Putting a refused checkout back: the rejected-checkout rollback (`_unpoison_rejected_checkout`), the layout snapshot taken before `onInstall` (`_desktop_layout_present`), and the post-script removal or set-aside of the layout files the script created (`_roll_back_post_script_refusal`) |
| `registry_pipeline/install_clone.py` | Clone and build under the per-app lock: clone or pull, the identity, admission and downgrade gates before the build (`_refuse_identity_mismatch`, `_downgrade_refusal`), the facade's build step, the restore of a same-origin previous checkout when the build fails, the verb-named refusal lines (`_refusal_line`), and the report of the move-asides the install's exits leave retained (`_report_retained_stale_checkouts`) |
| `registry_pipeline/install.py` | The install transaction: every gate before repository bytes run, the clone and build through `install_clone`, the sandboxed `setup.onInstall` run, the checks after the build and after the script, registration, provenance, and the single restore-and-report `finally` |
| `registry_git_preflight.py` | Outside the pipeline order, importing nothing from it: whether `git` resolves on the `PATH` every registry git spawn inherits (`git_unavailable_refusal`, code `git_unavailable`). `install.py` asks it once the row's clone URL is known, before the trust gate, and the registry branch of the update route asks it before it stops the backend |

Imports only point down this order: `subprocess_env`, `git_targets`, `gh_credential`, `caches`,
`sources`, `recovery`, `clone_metadata`, `checkout`, `store_art`, `indexes`, `manifests`, `catalog`,
`install_desktop_gate`, `install_rollback`, `install_clone`, `install`, then
`registry.py`. There is no cycle, and no owner imports the facade. The facade imports
every owner at its own import, so an owner's `from ... import` bindings are taken
once, as the one-module registry took them. `registry.py` re-exports every name an
owner holds, one hop, so its importers, among them `routes.py` and its `routes_*.py`
owners, `manager_records.py`, `execution.py`, the dashboard security handlers, the
workflow runner and the platform defaults, keep one import path.

Every patch seam stays on the facade. A write to `registry.<name>` reaches every
module that binds that name, and each owner reads its own bindings, so a
`monkeypatch.setattr(registry, ...)` or `mock.patch("kiro_crew.apps.registry.<name>")`
reaches the call site in whichever owner makes the call. That holds because every
module holding a name holds the same object, every owner logs through the
`kiro_crew.apps.registry` logger, and `importlib.reload(registry)` reloads each owner
in layer order. `mock.patch(..., create=True)` on a forwarded name is the one
spelling the facade cannot undo, and a guard refuses it.

Three placements are constraints rather than style. `_run_app_build` stays in
`registry.py` because `test_internal_python_isolation.py` reads it there by path, and
the two `KEBAB_RE.fullmatch` name gates stay there because
`test_kebab_gates_reject_trailing_newline.py` counts them in the facade's source. The
three owners that call them (`caches._read_external_registry_cache`,
`indexes._fetch_and_cache_external_registry`, `install_clone._clone_build_app_locked`)
resolve the facade at call time through `registry_pipeline._facade()`, and nothing
else in the pipeline refers to it. `_redact_url_userinfo` and
`_redacted_git_failure_class` are the two names `test_security_posture.py` classifies
as redactors, and only the five owners listed in `NON_EGRESS_REDACTION_MODULES`
(`sources.py`, `git_targets.py`, `indexes.py`, `checkout.py`, `store_art.py`) call
them, so a new
call to either belongs in one of those or needs its own row there.
`test_apps_registry_composition_contract.py` pins the surface, the
one-namespace writes, the import order, the three facade call sites and the reload
end to end, and `test_apps_registry_composition_contract_patch_spellings.py` pins
the `create=True` guard.

Writers: `apps/registry.py`, `apps/registry_pipeline/`.

## 21. The app backend is composed by supervision owner

The app backend supervises every gateway-managed backend process: the process table
and its lifecycle generations, the dependency provisioning transaction, the spawn and
adoption, the stops and tree drains, the startup reap, the health watch with its
MCP transition and restart, and the boot wave. That behaviour is specified in §7.2,
§11.1 and §17 above, in "Windows stale-backend cleanup capacity" below, and in
[security](security.md). This section records which module owns which part, so a
change lands in its owner.

| Module under `src/kiro_crew/apps/` | Owns |
|---|---|
| `backend.py` | The facade: the only import path and patch surface, plus the spawn transaction (`start_app_backend`, `_start_app_backend`, `_clear_failed_spawn_state`, and `_start_app_backend_body` with the entry-point classification, child environment, sandbox wrap, and spawn and adoption records it builds) and `_pid_alive` |
| `backend_runtime/tracking.py` | The process table: `AppProcess`, `_processes` under `_lock`, the STARTING placeholder's owner (`_spawn_publication_owner`), `_restart_attempts`, the lifecycle generation (`_advance_lifecycle_locked`), `_health_reconcile_lock`, the cross-process spawn flock, the wait on an in-flight spawn, the table reads the proxy and routes use, and `running_spawned_backend_pids`, the read the runtime reconciler's membership uses |
| `backend_runtime/probe.py` | The loopback health probe: the `healthCheck` path gate, `HealthProbeOutcome`, and the failure detail and hint the logs print |
| `backend_runtime/pidfile.py` | `app_backends.pids.json`: the start-identity probe, the read and the atomic write, the record, the identity-conditional forget, and the strict Windows retirement writer |
| `backend_runtime/ports.py` | Port reservation (`_find_free_port`, `_reserve_free_port`, `_claim_port`) and listener attribution (the survival check, the bounded ancestry walk, the adoption owner capture), plus the recorded and unstopped port reads uninstall uses |
| `backend_runtime/provisioning.py` | The dependency transaction: the no-follow requirements read, the stamp and ABI digests, `_PinnedDir`, staging, pip, the markers, the swap, the failure audit, and the activation gate `_deps_tree_stamp_current` |
| `backend_runtime/termination.py` | Stopping a backend and draining a spawned tree: `stop_app_backend`, `_signal_backend_tree`, `_drain_exited_root_tree`, `_terminate_retired_spawn` |
| `backend_runtime/stale_reap.py` | The startup reap of a prior generation's leaders and orphaned groups |
| `backend_runtime/registration.py` | Health-gated MCP registration: `_set_backend_health`, `_gate_mcp_registration`, promote, demote and retry, tri-state enablement, and the disabled-app undo |
| `backend_runtime/restart.py` | Restarting an exited backend: the activation re-vet, the backoff, the lifecycle-generation handoff (`_settle_superseding_start`), the thread-waitable shutdown signal, and the level-triggered backstop sweep (`revive_lost_app_backends`) |
| `backend_runtime/supervision.py` | The per-record supervisor thread: the startup poll, the standing watch, the ceiling revocation, and the adopted-owner rebind |
| `backend_runtime/startup.py` | Boot: the reap, the resource reconcile, the vetting, and the concurrent spawn wave with its fixed-port preclaim |

Imports only point down this order: `tracking`, `probe`, `pidfile`, `ports`,
`provisioning`, `termination`, `stale_reap`, `registration`, `restart`, `supervision`,
`startup`, then `backend.py`. There is no cycle, and no owner imports the facade. The
facade imports every owner at its own import, so an owner's `from ... import`
bindings are taken once, as the one-module backend took them. `backend.py`
re-exports every name an owner holds, one hop, so `routes.py` and its `routes_*.py`
owners, `app_web_origin.py`, `teardown.py`,
`hooks_integration.py`, `bridges_mcp_config.py`, `bridges_mcp.py`, `manager_uninstall.py`, `interpreter.py`,
`cli_commands.py` and its `cli_commands_app.py` owner,
`member_memory_auth.py`, `memory_provider/app_client.py`, `platform_compat_wintree.py`,
`runtime_reconcile.py` and the dashboard server keep one import path.

Every patch seam stays on the facade. A write to `backend.<name>` reaches every module
that binds that name, and each owner reads its own bindings, so a
`monkeypatch.setattr(bmod, ...)` or `mock.patch("kiro_crew.apps.backend.<name>")`
reaches the call site in whichever owner makes the call. The mutable state is one
object per name, defined once in its owner and imported by the owners that act on it,
so `bmod._processes.clear()` empties the table every owner reads and replacing it
through the facade reaches every holder. The one flag rebound with `global` has one
holder: `_warned_unconfined_cache` in `backend.py`. Every owner logs through the `kiro_crew.apps.backend` logger, and
`importlib.reload(backend)` reloads each owner in layer order.
`mock.patch(..., create=True)` on a forwarded name is the one spelling the facade
cannot undo, and a guard refuses it. The lock order is unchanged: `_health_reconcile_lock`
first, then `_lock` or bridges' `_mcp_lock`.

The placements are constraints rather than style. The spawn stays in `backend.py`
because repository guards read it there by path: `test_internal_python_isolation.py`
names `apps/backend.py::_start_app_backend_body`, `test_spawn_audit.py` names
`apps/backend.py::_resolve_nvm_path`, and `test_app_off_contract.py`,
`test_dev_fleet_app.py`, `test_frontend_edition_build.py`,
`test_sandbox_dev_fleet_live_target.py`, `test_app_bridges.py` and
`test_app_backend_spawn_env.py` read the spawn's record constructions and environment in the
facade's source -- including what must NOT be there, so every record construction and
none of the texts they forbid lives in an owner either. `_pid_alive` stays there because `test_windows_kill_probe_audit.py`
reads it by path. Seven owner call sites reach those residents at call time through
`backend_runtime._facade()`, and nothing else refers to the facade:
`termination._drain_exited_root_tree` and `stale_reap._reap_stale_app_backends`
(`_pid_alive`), `restart._restart_exited_backend` (`_start_app_backend`, and
`_starting_reservation` for the STARTING record it holds across the drain),
`restart.revive_lost_app_backends` (`_start_app_backend`, and
`exec_backend_platform_refusal` for a backend this host can never run), and
`startup._start_backends_concurrently` (`start_app_backend`). The provisioning
transaction's link-screen sites (`test/link_screen_sites.py`), its internal-Python
spawn row (`test_internal_python_isolation.py`) and its `NON_EGRESS_REDACTION_MODULES`
row name `apps/backend_runtime/provisioning.py`, whose pip stderr scrub is the
backend's only redactor call. `test_app_backend_composition_contract.py` pins the
surface, the one-namespace writes, the reach of every global a backend function reads,
the import order, the seven facade call sites and the reload end to end,
`test_app_backend_composition_contract_patch_spellings.py` pins the `create=True`
guard, and `test_app_backend_refactor_characterization.py` pins the generation,
ordering and identity guards that cross owners.

Writers: `apps/backend.py`, `apps/backend_runtime/`.

## 22. The app directory's gateway-owned root entries are never the source's

Two root entries of an installed app directory belong to the gateway, not to the
app that shipped the tree: `.app_secret`, the per-app credential
`write_app_secret` generates, and `data/`, which an install puts back from the
preserved previous directory (an update's own, a default uninstall's leftover, or
a crashed sibling's `.{name}-data-tmp`). The install copy (`_copy_app_tree`)
carries whatever the source put under those names — it keeps an in-tree symlink
AS a link — so the install **removes its own entries from the copy without
following them** (`_remove_any_shape`: a link is unlinked, a directory removed, a
file deleted) before it writes or restores its own. The order is the contract:
`write_app_secret` opens the path it is given, so a shipped
`.app_secret -> ui/leak.js` that was still standing would receive the secret in
a file the unauthenticated `/apps/{name}/ui/` route serves; a shipped `data`
link that was still standing would fail the preserved directory's move.

The install-time desktop gate judges a preview copy of the checkout
(`copy_app_tree_as_installed`) and applies this same removal to it, so what the
gate sees at those names is what the install leaves there — by the same call,
not by a prediction of it. A first install with nothing preserved carries the
source's `data/` as itself, in both.

What stands at `data` once the gateway's part is done must be something the
app's data directory can be — and something the gateway can keep or move whole:
`app_data_dir` is `mkdir(exist_ok=True)` at that name, every update leaves that
directory where it is while it replaces the app's other root entries, and an
install over kept data moves it aside to `.<name>-data-tmp` beside the app
directory and puts it back after the copy. A real directory satisfies both. A
link at that name is refused whatever it resolves to: `mkdir` may follow a link
to a directory, but an in-tree directory it names is retired — and deleted —
with the old entries on the update's own success path, and a relative link
relocated out of its tree dangles. A shipped FILE named `data` and a
dangling link are refused for the `mkdir` alone. That question is asked of the
copied tree **before `installed.json` is written**
(`gateway_data_dir_obstruction`): `install_app` refuses and removes its copy,
`update_app` refuses inside its transaction and the rollback restores the old
tree and record, so a source shipping such an entry never leaves a
half-installed app (a record, no data directory, no secret) behind a raise. An
installed `data` that is already a link or a file (an install from before this
refusal, or the app's own runtime replacing its directory) is refused by
`update_app`'s preflight **before its transaction opens** — the same question,
asked of the installed tree, with the old tree and record untouched — instead of
losing what it names with the retired entries on the update's success path; `preserved_data_awaits` never counts a link as a preserved
directory. The same question is asked by `install_app`, of an app directory
already standing at its destination with no record (a prior default uninstall's
leftover, or an orphaned partial copy), **before its transaction opens**: a
pre-existing link or file at `data` is refused with that sentence instead of
being unlinked by the orphan cleanup that clears such a directory before the
copy, the same refusal `update_app` and `uninstall_app` make of that shape before
they mutate anything.
The
preview asks the same question and raises the install's own refusal
(`InstalledTreeRefused`), which the registry transaction reports as a refusal —
never as the desktop code, since a browser install refuses the same tree — so
the gate turns the tree away before any copy into the app directory is made.
With a preserved `data/` awaiting, the shipped entry is replaced by the
directory that is put back, and the same source installs.

**What a killed update leaves.** `update_app` holds a token
(`<pid>-<8 hex>`) in `.<name>-update-inflight` across the swap and never moves the
app directory, its `data/` or its `.app_secret`, so a sandbox already running keeps
the fences it placed on them. Under the token's stem it builds the new tree in
`.<name>-update-new-<stem>` (`copy_app_tree_as_installed`, then the copied
`installed.json` removed), moves every other root entry of the app directory into
a new `.<name>-update-out-<stem>` — `installed.json` first, `data` and `.app_secret`
excluded by `lstat` identity, never by name — and renames it
`.<name>-update-old-<stem>` once all are out. It then moves the new entries in,
puts back what a crashed sibling left at `.<name>-data-tmp` / `.<name>-secret-tmp`,
writes the new `installed.json`, and only then removes the `-update-old-` tree, the
emptied `-update-new-` tree and its token. Every move is `os.replace`, and none
resolves through a directory the update did not check: the app directory is pinned
(`backend_runtime.provisioning._PinnedDir`, the keep-data uninstall's pin, via
`manager_tree._pin`) before the transaction opens — a link at it, or at an ancestor
since it was made canonical, refuses the update with an SEL `app_dir_pin` record and
nothing moved — and
`-update-out-` the moment it is made, `-update-new-` the moment its copy is done.
Every listing of the three goes through the held descriptor and every move between
them through `src_dir_fd`/`dst_dir_fd` (on Windows, the pin's identity re-check and
then the path rename); the copy into `-update-new-` itself stays by path, as the
install's copy is. The rename to `-update-old-` is followed by a check that the name
still names the pinned tree, and the app directory is re-checked before the new
record is written; either failing rolls the update back. The rollback and the
recovery share one restore (`manager_tree._restore_old_entries`), through the same
pins (recovery pins the app directory and the retired tree it finds): move what was
moved in back into `-update-new-`, rename `-update-old-` back to `-update-out-`
while that name still names the pinned tree, move its entries back with
`installed.json` last (a name already taken stops it, logged `recovery_ambiguous`),
then remove `-update-out-` and `-update-new-`, each only while its name still names
the pinned tree. A rolled-back update leaves what
it put back from `.<name>-data-tmp` in `data/`. A hard kill leaves one of four
states, told apart by name and never by a tree's content: S0, a `-update-new-`
tree, or an `-update-out-` tree that holds no record, beside the live record; S1,
an `-update-out-` tree holding the record (no
live record); S2, an `-update-old-` tree and no live record; S3, an `-update-old-`
tree beside the new record. `recover_interrupted_adoption` restores S1 (the last
two restore steps) and S2 (all of them) before APPLY, idempotently. A swap of the
earlier shape, which moved the whole tree and set `data/` aside (no app
directory, or `.<name>-data-tmp` / `.<name>-secret-tmp` beside an `-update-old-`
tree), takes the branch that puts that shape back; an S2 killed before the
put-back takes it too. A regular update killed in S1 or S2 is left with no
record, as a killed update always was. No admissible app name starts with a dot,
so every walk of `apps_dir()` skips a dot-prefixed entry
(`manager_records._is_sidecar_entry`: `list_apps`, `owning_app_for_agent`,
`detect_orphaned_builtins`, the config-key scan, the session-approval consent scan,
the dev-mode scan, the trust-grant import, the frame-source scan, the public app-id
scan and the chat-launch declarer scan); otherwise the retired tree's record lists the app twice.
A sibling tree or token is one whose name ends in exactly that generated
`<pid>-<8 hex>` stem (`manager_adopt._retired_trees`, `swap_leftover_names`): a
bare prefix match would take the sidecars of an app named
`<name>-update-old-<digits>` as `<name>`'s.
`manager.sweep_interrupted_updates`, a tracked task `_kick_interrupted_update_sweep`
starts after the listener serves, runs `sweep_completed_swap_leftovers` for every
name that has a marker or a sibling tree, under its `app_lifecycle_lock`. Before
APPLY only the pinned or marked names with no record and a marker are swept
(`builtin_adoption.apply_builtin_adoptions`), since `builtin_released` reads the
marker as a swap in flight; with no record the sweep deletes no tree, an
`-update-new-` one included. It unlinks
each token whose process is gone (`platform_compat.pid_exists`; this process, a
live pid and any other stem all count as alive), and only when the marker
directory is then empty removes it and every sibling tree of a dead process. A
sibling tree (`-update-new-`, `-update-out-` or `-update-old-`) goes only beside a
readable live record in an app directory that is not a link, since none then holds
what the live app needs. With no record the marker goes only when nothing is set
aside (no `-update-out-` or `-update-old-` tree, `.<name>-data-tmp` or
`.<name>-secret-tmp`): it is what keeps
`recover_interrupted_adoption` and `register_builtin_apps` acting on a killed
swap's files. `.<name>-data-tmp` and `.<name>-secret-tmp` are never touched.

**Data in two places.** An install or uninstall whose move-aside stopped part-way
(a file held open on Windows), or an update of the earlier shape, leaves `data/`
partial beside a `.<name>-data-tmp` that may be the only complete copy. `update_app` refuses that state before its
transaction opens, naming both paths, with an SEL `data_in_two_places` record: it
deletes neither copy, and the user moves what they need back into `data/`. With no
`data/`, the copy is what the update puts back.

Writers: `apps/manager_install.py::install_app`, `update_app`,
`apps/manager_tree.py::copy_app_tree_as_installed`, `_remove_any_shape`, `gateway_data_dir_obstruction`,
`_update_trees`, `_move_out_old_entries`, `_move_in_new_entries`, `_restore_old_entries`;
`apps/manager_adopt.py::recover_interrupted_adoption`, `_sweep_dead_leftovers`;
`apps/registry.py::_run_app_build`,
`apps/registry_pipeline/install.py::install_from_registry` (the refusal's two
call sites). Tests:
`test/test_app_manager.py::TestInstall` (the shipped `.app_secret` link, the
shipped `data` link, the root `data` file refused before the record),
`test/test_app_manager_copy_tree.py::TestCopyAppTree::test_update_never_keeps_a_shipped_app_secret_link`,
`TestCopyAppTree::test_an_update_shipping_a_root_data_file_where_none_is_preserved_rolls_back`,
`TestCopyAppTree::test_an_installed_data_file_refuses_the_update_before_the_transaction`
(and its link and junction siblings),
`TestCopyAppTree::test_data_in_two_places_refuses_the_update_and_deletes_neither_copy`,
`test/test_app_manager_installed_tree.py::TestCopyAppTreeAsInstalled`,
`test/test_apps_registry_desktop_layout.py::test_a_root_data_file_is_refused_before_any_record_is_written`,
`test/test_app_update_keeps_data_in_place.py` (the app directory, `data/` and
`.app_secret` keep their identity across an update and an adoption; a running Linux
sandbox keeps its seal and mask across an update; the rollback at each swap step;
a hard kill at every forward and restore step settling whole; the taken-name stop;
the no-record sweep; the earlier-shape recovery; the case-folded `Data/`),
`test/test_app_update_swap_leftovers.py`.



## 23. An app's worker slots are leased, one at a time by default

An app that owns agent sessions acquires them with
`apps/worker_slots.py::acquire_worker_slot(state, app, key, *, project, ...)`,
which returns a `WorkerSlotLease`. The helper is the supported seam over the
slot's private owner, working-directory and trust attributes: it creates the
slot if missing and re-stamps `_app` and `project` on every acquire, because a
slot another create path made first (ChatEmbed's own POST) carries neither.

- **Limit.** Each app holds at most `limit` leases at once,
  `DEFAULT_WORKER_SLOT_LIMIT = 1`, changed by `set_worker_slot_limit(app, n)`.
  A lowered limit never revokes a held lease. The limit is advisory and
  self-set: it keeps a cooperating app's own workers in line, and an app can
  raise it or skip the helper. It is per gateway process and not persisted.
- **One owner per slot.** A slot key is held by one lease at a time across
  every app (requested and folded keys both count), and a slot whose `_app` is
  another app is refused with `ValueError`, so one app's trust grant or working
  directory never lands on another app's worker.
- **Only app slots are adopted.** An unowned slot whose `_origin` is `user`
  or `cron` (a chat a person or a cron job opened) is refused with
  `ValueError` and left unchanged. Unowned `app`-origin or untagged slots are
  still re-stamped, which keeps the ChatEmbed case working.
- **Lost leases are reclaimed.** Every acquire, and a waiting acquire every
  0.5s, drops leases whose slot `state.get_slot(key)` no longer returns
  (deleted or replaced), withdrawing their trust, so a lease the app lost
  cannot lock it out until a restart.
- **Timeout.** An acquire that cannot proceed waits up to `timeout` seconds
  (`DEFAULT_ACQUIRE_TIMEOUT_SECS = 30`) and then raises `WorkerSlotTimeout`,
  whose message names the app, the held count, the limit, a busy key, the wait,
  and how to free a slot. A timed-out or failed acquire creates no slot and
  holds no lease.
- **Blanket trust is a scoped grant.** `trust=True` never writes `slot._trust`:
  that flag does not expire and `_persistable_session_policy` caches it as the
  session's `"auto"` policy, which the subagent spawn gate and each subagent's
  approval policy read later without re-checking. The helper instead activates
  `SafetyOverride.activate_scoped(worker_trust_scope(app, key), source="app:<app>",
  ttl=...)` and sets `slot._trust_scope`, which `_slot_is_trusted` re-checks on
  every approval and which is never cached as a policy. The activation is
  SEL-audited fail-closed by `SafetyOverride`; if it is refused,
  `lease.trust_granted` is False and the worker falls back to interactive
  approval. A slot already trusted by a human, or carrying a different scope, is
  left alone.
- **Patterns.** `trusted_patterns` are added to `slot._trusted_patterns` only
  after their SEL row is written with `critical=True`; a failed write adds none.
- **Withdrawal.** Both grants end on `release()` or after `trust_ttl_secs`
  (default 1h), whichever is first. A zero, negative, non-finite or over-cap TTL
  (`MAX_TRUST_TTL_SECS`, 24h) is refused. Only what the lease added is
  withdrawn, and each withdrawal is a SEL row (`<app>.worker_slot_trust`,
  outcome `revoked`).

A grant an app holds with no lease, renewed by its own watchdog, goes through the
declared worker auto-approve seam instead (section 36). The lease's own `trust=True`
grant is not gated on that seam's declaration or approval: it is bounded by the lease
TTL, the slot owner and the `SafetyOverride` ceiling only.

Writers: `apps/worker_slots.py`. Tests: `test/test_apps_worker_slots.py`.

## 23a. A built-in's worker slot mode is a seam the built-in fills

A slot's `mode` is fixed at creation, and the chat sidebar lists only `""` slots, so an
app whose throwaway worker slots must stay off the sidebar creates them under a mode of
its own. `POST /api/chat/slots` and the auto-create on `POST /api/chat` accept
`chat_handlers._CREATABLE_MODES`, which is `""` followed by `seams.worker_slot_modes()`
(section 30), plus the creating app's own id when that app declares hidden sessions
(below); the core spells no app's mode.

- **Registration.** A builtin's `seams.py` calls `seams.register_worker_slot_mode(app_id)`
  with its own id when it is imported. A non-`str` id is refused with `ValueError`; the
  loader logs that module and skips it, like any broken provider.
- **Built-ins only, in practice.** `chat_handlers` reads the seam once, at import, and
  that first lookup is what loads the builtin seams modules. An installed app's
  `on_startup` runs later, so it reaches no create path through this seam. With no
  builtin registering one, the seam adds nothing to `""`. The mode-switch
  (`chat_folders._VALID_MODES`) and fork-override allowlists stay narrower on purpose.
- **A deleted copy's mode comes from its pin row.** Once a release deletes a built-in's
  wheel copy, its `seams.py` goes with it, so the same one-time load registers the mode
  the row froze (`deletedCopy.workerSlotModes`, § 33 "The row carries the copy's worker
  slot mode"): a host adopted at a pin whose page still creates its worker slots under
  that mode keeps creating them, and the resume and the session lists keep treating the
  mode as a built-in's worker mode, exactly as while the copy shipped.
- **An installed app declares it instead.** `permissions.hiddenSessions: true` (the
  literal `true`) lets `POST /api/chat/slots` also accept a mode equal to the creating
  app's own id: the app token's app, or on the owner's own request the page's
  `embed_app` (`slot_create._app_hides_own_mode`). It is taken only while
  `apps/hidden_sessions.may_hide_sessions` holds: installed, enabled, trusted to
  execute (`third_party_ceiling_closed`) and declaring, and never for a mode core gives
  a meaning (`member`, a retired mode). Any other mode is `400 invalid_mode`, so an app
  hides only chats it creates; an existing chat keeps its mode. The auto-create on
  `POST /api/chat` asks the same `_app_hides_own_mode` of the same request, and only
  when that send creates the slot (a chat that lived in memory, recreated by the
  app's next send after a restart): the mode is kept exactly when the create route
  would take it, and any other is dropped to `""` rather than refused, as an
  unlisted mode always was there. The Older-sessions listing (`GET /api/sessions?user_only=1`,
  `history_reads.user_hidden_modes`) and its "Delete all" leave out a row whose `mode`
  names such an app, so a chat its app may not hide right now is listed; resuming it
  (`hidden_sessions.resume_keeps_mode`, read off the loop by the resume and handed to
  `metadata_codec.Resume.keeps_mode`) brings it back as a plain chat, keeping only a
  built-in's worker mode or a hiding app's own. An app's embedded `ChatPanel` keeps the
  slot it is bound to listed for its own page (`chatPageSlots(slots, bound)`). The sidebar,
  Sessions page and recently-closed list already show only `""` chats. The approval and
  question notices (`chatStream.ts` chime and OS toast, the bridge note, the expiry bell
  note) read no mode, so hiding a row never hides a request. The trust prompt (`TrustAppModal`) and the detail page show
  it (`HiddenSessionsBox`); the `chatSlots` copy is unchanged, since chats opened through `ctx.chat_slots.open` stay listed unless the app passes `hidden=True`, which asks `may_hide_sessions` off the loop, creates the slot with `mode` equal to the app's id and `_app` stamped as for any SDK slot, and raises `ChatSlotRefused` (nothing created) when the app may not hide. An open chat lists by `hidden_sessions.listed_surface`, the resume rule: its slot `surface` turns `""` once its app may not hide it, so it shows in the sidebar and on /chat again. A mode that names no app (a built-in's worker mode, any other mode) mirrors as before. The listing reads only the set of hiding apps that `refresh_hiding_apps` computes in a worker thread at startup and after each app record write, owner disable, uninstall, trust write and live edit of an `agent.apps_*` trust setting (`watch_trust_config`), then resends the slots frame when the set changes; before a set is published, or when the refresh fails, the chat is shown. It grants nothing: the app's page already runs with the dashboard's
  authority, and the mode only moves a chat the app itself creates out of a list.
  Writers: `apps/hidden_sessions.py`, `apps/chat_slot_sdk.py`, `dashboard/chat_api/slot_create.py`,
  `dashboard/chat_api/chat_send.py`,
  `dashboard/handlers/sessions_parts/history_reads.py`. Tests:
  `test/test_app_hidden_sessions.py`,
  `website/src/hooks/websocket/hiddenSessionApprovalNotify.test.ts`.
Design Critique was the one built-in whose `seams.py` registered a worker slot mode,
and it has left this repository: no shipped copy registers one now. Its pin row carries
the mode (`deletedCopy.workerSlotModes`), so a host still on a pinned tree whose page
sends `mode: "design-critique"` with no `embed_app` keeps creating its slots; its
installed copy from 1.0.4 on also declares `permissions.hiddenSessions` and names itself
(`embed_app`) on the create and on every send, so the gateway accepts its own mode
without the row too. `test/test_core_design_critique_decoupling.py` runs the shared
`test/core_app_independence.py` scans: no module under `src/kiro_crew` outside
`apps/builtins/`, and no `scripts/` file, imports the app's package or names
`design_critique` / `design-critique` in a non-docstring string.

Writers: `apps/seams.py`.
Tests: `test/test_app_seams.py`, `test/test_builtin_adoption_worker_slot_modes.py`.

## 24. A backend's principal claim is opt-in and bound to one request

`X-KiroCrew-Proxy` proves only that the gateway forwarded a request. An app whose
manifest sets `backend.signedPrincipal: true` also receives
`X-KiroCrew-Principal`, which says which kind of caller the gateway authenticated.
The claim is signed with the same per-app secret, under its own domain tag, and
the HMAC binds the encoded claim, the method, the raw target, the body digest and
the issue time. The wire format and the verifier's steps are in
[api-reference](../../app-kit/api-reference.md#signed-principal-claim).

`apps/routes_proxy.py::_proxy_principal` reads the kind only from marks that
`token_auth_middleware` set, never from a request header, and the first match wins:

1. `agent-tool` when `internal_auth` is true. MCP tools, agents, subagents and
   crons reach admitted routes through internal authentication, so this kind is
   checked first and an internal caller cannot inherit the owner's trust.
2. `app-token` when the request carries an app claim.
3. `owner-session` when `is_dashboard_user` is true, `auth_from_query_token` is
   false, and `is_owner_dashboard_request` matches. Only this kind carries an
   owner id. Every `token_auth_middleware` branch that can set
   `is_dashboard_user` to true also sets `auth_from_query_token` from the
   credential it validated, including the two internal-path branches that serve
   mixed internal routes such as a declared agent tool's route (§30.1). So the owner's
   cookie reads as `owner-session` on those routes too, and so does the owner of
   a personal Crew reaching it through the Kiro relay, whom token auth admits as
   the owner ([dashboard-token-auth § Relay-delivered requests](dashboard-token-auth.md#relay-delivered-requests)).
   A Shared Crew teammate (a relayed one included) passes the owner predicate
   too, so their cookie reads as `owner-session` with their own subject as the
   owner id ([shared-crew § What a teammate may do](shared-crew.md#what-a-teammate-may-do)).
4. `none` for every other request.

The proxy strips any caller-sent `X-KiroCrew-Proxy` and `X-KiroCrew-Principal`
for every app, opted in or not, so a backend sees only the gateway's values. It
also drops every relay identity header (`x-kiro-relay-*`, matched by prefix in any
case), so no backend receives one. It forwards no credential of the caller's
either: the `cookie` and `authorization` headers are dropped, and so is every
`token` query field (`_PROXY_STRIP_QUERY_PARAMS`, matched after the same
percent-decoding aiohttp applies), because `token_auth` reads the dashboard and
app token from `?token=`. `_forwarded_query` removes those fields before the
request-target is built, keeping every other field's wire bytes and order, so the
v1, v2 and principal signatures cover exactly the target the backend receives.
An app that does not opt in receives no principal header. A
signer refusal returns 502 `proxy_principal_sign_failed` rather than forwarding
an opted-in request without its claim.

`apps/proxy_auth.py::verify_proxy_principal_claim` fails closed on every
malformed field, an issue time outside 60 seconds, and a signature mismatch, and
compares the HMAC as bytes in constant time. It consumes each `requestId` once
through a `ProxyPrincipalReplayCache` held for the life of the backend process.
A full cache refuses new ids instead of evicting a live one. The claim
authenticates who the gateway saw. It does not authorize an action or a resource:
that stays the backend's own check.

The flag is part of the manifest's `backend` dict, so an admission signature
covers it. Only the JSON boolean `true` turns it on.

### 24a. Every proxied request carries a replay-proof v2 signature

The v1 `X-KiroCrew-Proxy` value, `<ts>:<hmac>` over
`<ts>:<method>:<raw target>:<sha256(body)>`, has no nonce, so a backend cannot
refuse a copy of a request it already served. `handle_app_api_proxy` therefore
also sends, to every app and with no manifest field, `X-KiroCrew-Proxy-Nonce`
(`new_proxy_nonce`, 32 lowercase hex) and `X-KiroCrew-Proxy-V2`, `<ts>:<hmac>`
over `v2:<ts>:<nonce>:<method>:<raw target>:<sha256(body)>` with the same secret
and the same `ts`. The `v2:` prefix keeps the two MAC inputs disjoint.

- v1 is byte-for-byte unchanged. Builtin and third-party verifiers that parse it
  strictly keep working, and a backend that does not know the new headers
  ignores them. Opting in would only delay protection, and the new headers cost
  an unaware backend nothing, so they are always sent.
- The proxy strips caller-sent `X-KiroCrew-Proxy-V2` and `X-KiroCrew-Proxy-Nonce`
  for every app, like the v1 and principal headers above.
- The nonce and a principal claim's `requestId` are independent random values of
  one shape, checked by one helper, `_is_request_id`.
- `verify_proxy_request_v2` fails closed on a missing secret or cache, a nonce
  outside the one shape, a non-ASCII or over-12-digit timestamp, a timestamp
  outside 60 seconds, and a signature mismatch, compares as bytes in constant
  time, and consumes the nonce last. A full cache refuses instead of evicting.
- Node backends have no SDK package. The api reference carries a dependency-free
  reference verifier, and a test extracts that snippet and runs it under node
  against the gateway's signer.

Writers: `apps/routes_proxy.py`, `apps/proxy_auth.py`, `apps/manifest_sections.py`. Tests:
`test/test_app_proxy_auth.py`, `test/test_app_proxy_auth_v2.py`,
`test/test_app_proxy_auth_v2_node_reference.py`, `test/test_app_manifest.py`,
`test/test_gateway_appkit_endpoints_signed_proxy.py`,
`test/test_app_proxy_query_credential.py`.

## 24a. An app writes a Bot's Dashboard value through the shared record door

An installed app has one way to put a value on a Bot's page:
`POST /api/member-records/{slug}` (`dashboard/handlers/agent_panel_record_app.py`).
It is the second caller of the record door a script cron appends through
(`agent_panel_record.record_through_door`): the same `dashboard/custom_value` entry in
the Bot's own DM session log, the same caps and quota, the same `custom` fold a
page binds. Nothing is added to the crew log, the fold catalogue or the sandbox for it.

Three rules are this route's:

1. **The grant is `permissions.api: ["/api/member-records/*"]`** and nothing else. The
   token middleware's deny-by-default scope check (`token_auth_app_scope`) is what
   enforces it, so an app that did not declare the prefix, or whose owner has not yet
   approved it on the detail page (`staged_app_grants`), never reaches the handler.
   The route is outside `/api/apps/<name>`, which an app token may call ungranted, and
   outside `/api/members/`, whose every route turns an app token away.
2. **The writer is the token's app claim.** `request["app"]`, set by the middleware from
   the claim the gateway minted at the secret exchange, becomes `writer: "app:<id>"`.
   The body is read for `type` and `data` only. A caller with no app claim -- the
   owner's cookie, an internal MCP caller, a cron -- is refused `app_token_required`:
   each already has its own write path, and this one carries an app's provenance.
3. **The record type is stored as `<app>__<type>`**, the kebab-case app id with `-`
   written `_`, then `__`, then the type. A page's field path is split on `.` and its
   segments are `[A-Za-z0-9_]+` (`dashboard_templates.manifest._PATH`), so an app's
   type is held to that alphabet and the key is one bindable segment. A kebab id
   rewritten never contains `__` and ends alphanumeric, so the first `__` is always the
   separator and the key splits one way; `__` is refused in EVERY caller-supplied type
   (`_record_body_refusal`), cron and app alike, so no writer can spell another app's
   key. The whole key is held to the 64-character type rule. The kebab premise is
   not re-checked at the door: `apps.manifest_names.app_name_error` is the single
   contract every admission path runs, so no live app token carries another shape.

The type bound is the fold's, not the door's: `custom` keeps `CUSTOM_TYPE_LIMIT` (64)
types per Bot across every writer, and a new type past it evicts the least
recently written one whoever wrote it, counted in `types_omitted`
(`projection_dashboard._custom_step`). So one granted app writing 64 types can push
other apps' and crons' values off that page. The door does not refuse a new type at a
full fold, and the app-author docs say so rather than calling this cap a refusal.

An app backend with a command entry point runs as a sandboxed gateway child with the
whole `crew-log` root hidden from it (section 0, `sandbox_leaves._CREW_HIDDEN_LEAVES`),
so this route is the only way such an app can write a Bot's log. A
`backend.routes` module running inside the gateway process could already append
anything and gains nothing here. A record is text a page draws; context assembly reads
no crew-log fold, so it reaches a Bot's model at most as the one-line
`fold_summary` the `dashboard_fields` tool gives every fold-sourced field.

Writers: `dashboard/handlers/agent_panel_record_app.py`,
`dashboard/handlers/agent_panel_record.py` (`record_through_door`). Tests:
`test/test_agent_panel_routes_record_app.py`.

## 25. `platform.os` and `platform.installMode` are closed vocabularies, refused at validation

`PlatformConfig.supports_platform` resolves each `platform.os` entry through
`_OS_TO_PLATFORM`, so the keys `macos`, `linux` and `windows` are the only names a
manifest can use. An entry with no row is passed through unchanged, so `"Windows"`,
`"win"` and `"windows "` equal no `sys.platform` an app runs on, and the gate answers no
for the platform the author named. A client-install app then has its `onEnable` script
skipped (`unsupported_platform`) and a registry install turned into local-install
instructions; the detail page prints the token as typed, so nothing marks it wrong.
`installMode` has the same shape: `apps/routes_lifecycle.py::_client_install_manifest` and the
registry install gate in `apps/registry_pipeline/install.py` both test `== "client"`, so
`"Client"` installs as a server app with nothing to say why.

`PlatformConfig.validate` refuses both, one error per offending value, and each error
names the accepted values. `AppManifest.validate` calls it, so every door that validates
a manifest applies it: `install_app` and `update_app` through `_validate_source_path`,
builtin discovery in `apps/discovery.py` (which skips a builtin with errors), and the
plugin importer in `apps/plugin_import.py` (which emits no `platform` block). An update
that fails the rule leaves the installed copy as it was.

Matching is exact. Nothing normalises case or whitespace, because the stored token is
what the App Store prints and what the gates compare. `darwin` and `win32` are refused
as well: `supports_platform` happens to match a raw `sys.platform` value, but the names a
manifest may use are the three keys. `platform.arch` has no reader, so it has no
vocabulary to enforce.

Writers: `apps/manifest_sections.py` (`PlatformConfig.validate`), `apps/manifest.py`
(`AppManifest.validate`). Tests:
`test/test_app_manifest_platform_vocabulary.py`,
`test/test_builtin_app_platform_declarations.py`.

## 26. The app manifest and the Job SDK are composed by owner

The manifest parser and validator (`apps/manifest.py`) and the Job SDK
(`apps/job_sdk.py`) are each one import path over sibling owner modules. Their
behaviour is specified in §5.1, §13, §18, §24 and §25 above, in the
[manifest reference](../../app-kit/manifest-reference.md) and in the
[durable-jobs RFC](../../request-for-change/rfc-app-sdk-durable-jobs-and-view-state.md).
This section records which module owns which part, so a change lands in its owner.

| Module under `src/kiro_crew/apps/` | Owns |
|---|---|
| `manifest.py` | The facade: the only import path and patch surface, plus `AppManifest` (parse, validate, serialize, `signing_payload`), the cron grant rule (`cron_permission_error`), the endpoint allowlist every app-declared URL is checked against (`app_endpoint_allowed`, `CORE_APP_ROUTE_SEGMENTS`), and the provisioning predicates `runtime_provisions_requirements` composes |
| `manifest_names.py` | The app-name contract (`app_name_error`, `is_reserved_app_name`, the reserved sets, `KEBAB_RE`) and the version grammar (`SEMVER_RE`) |
| `manifest_containment.py` | App-root containment of declared resource paths through the shared path screen (`_app_path_refusal`, `screen_app_path`, the `Containment` answers) and of the agents a contributed command selects (`_declared_agent_names`, `contain_command_agents`) |
| `manifest_sections.py` | The typed `app.json` blocks other than `contributes`: `CronEntry`, `UIConfig` with its pages, overlays and sidebar, `BackendConfig` with `HooksConfig`, `Permissions`, `SetupConfig`, `Dependencies`, `PlatformConfig`, `PublishProviderConfig` and `NotificationsConfig` |
| `manifest_agent_tools.py` | The `agentTools` block: the MCP tools an app serves from its own process, their namespace, route, argument-schema subset and `strictSession` rules (§30.1) |
| `manifest_memory_providers.py` | The `contributes.memoryProviders` block: the memory providers an app's backend serves, their id, route and display caps |
| `manifest_session_create.py` | The `contributes.sessionCreateItems` block: Sessions New menu rows, their id, label, icon and endpoint, and the per-app cap (§18m) |
| `manifest_contributes.py` | The `contributes` block: session controls, Command Bar commands and their argument, side-panel tabs, file-menu rows, `Contributes`, and the caps and grammars the dashboard mirrors for them |
| `job_sdk.py` | The facade, plus `JobSDK`, the per-app `JobStore`, the process-wide SDK registry, the interruption message `reconcile` composes (`_interrupt_error`), the process identity (`_ORIGIN`) and the tunables only they read |
| `job_sdk_records.py` | The run record (`JobRun`), its lifecycle states and interruption causes, the params bounds and the ingest redaction (`_validated_params`, `_redact`), the `JobHandle` a runner holds, and the Job SDK exceptions |
| `job_sdk_returns.py` | What a runner hands back: `_undriven_result`, `_stop_returned_work`, `_close_quietly`, and the registration-time `_lazy_call_shape` |
| `job_sdk_retention.py` | The per-kind retention cap (§26.1): `_NO_RETENTION`, the capped kinds' `_MAX_DEDUPE_KEY` and the `JobSDK` member `sweep_retention` |

Imports only point down. `manifest_sections` imports `KEBAB_RE` from `manifest_names`
and `manifest_contributes` imports `MemoryProvidersConfig` from
`manifest_memory_providers` and `SessionCreateItemsConfig` from
`manifest_session_create`; `manifest_containment`, `manifest_agent_tools`,
`manifest_memory_providers`, `manifest_session_create`, `job_sdk_records`, `job_sdk_returns` and
`job_sdk_retention` import no owner, and no owner imports its facade, even for type checking. Each facade
imports every name its owners define
at its own import, private names included, so every `from kiro_crew.apps.manifest
import ...` and every `kiro_crew.apps.job_sdk.<name>` read keeps one path and the same
object.

The re-exports are plain bindings, so a write to `manifest.<name>` or `job_sdk.<name>`
reaches the facade's own readers only. That is the reach the patched names need: tests
patch `job_sdk.read_bytes_with_retry`, `job_sdk.sel` and `job_sdk._CLEANUP_JOIN_SECS`,
which only `JobStore` and `JobSDK` read, and `manifest.sys.platform`, which is the
shared `sys` module `PlatformConfig` reads. `test_manifest_facade.py` and
`test_job_sdk_facade.py` pin that no owner reads or binds a name the test trees patch
through its facade, and the layering above. The Job SDK owners log through the
`kiro_crew.apps.job_sdk` logger; the Job SDK's three exceptions and the manifest's
`Containment` enum keep the facade as their `__module__`, so a traceback, a repr or a
pickle names the path callers import.

The placements are constraints rather than style. `CORE_APP_ROUTE_SEGMENTS` stays in
`manifest.py` because `website/src/test/fileMenuContributions.test.tsx` reads its
literal there. `JobSDK._execute` stays beside `_write_terminal` in `job_sdk.py` because
`test_job_sdk_returns.py` reads the text between them there; its one-site count of the
message table's spellings and `test_job_sdk_invariants.py`'s of the interruption fields'
assignments read the facade joined with its owners, so a second site in any of them
fails. `test_setup_hooks_contract.py` excludes `manifest_sections.py`, where every
`setup` hook is declared and serialized, from its runtime scan;
`test_agent_spec_hardened_reads.py` keys the hardened agent-spec read under
`manifest_containment.py`; and `NON_EGRESS_REDACTION_MODULES` names
`apps/job_sdk_records.py`, whose `_redact` is the ingest scrub.

Writers: `apps/manifest.py`, `apps/manifest_names.py`, `apps/manifest_containment.py`,
`apps/manifest_sections.py`, `apps/manifest_contributes.py`, `apps/manifest_agent_tools.py`,
`apps/manifest_memory_providers.py`, `apps/job_sdk.py`,
`apps/job_sdk_records.py`, `apps/job_sdk_returns.py`, `apps/job_sdk_retention.py`.

### 26.1 Retention is a per-kind count cap, opt-in

`JobStore` writes one JSON file per run, and by itself removes one only on app
disable, so a kind's file count grows with every run. `register(kind, fn,
retention=N)` bounds it: after each terminal write of that kind, the SDK removes
the oldest terminal records of that kind until at most `N` remain. `0`, the
default, keeps every record, so a kind that never opts in is never pruned.

- **What is never removed.** Any non-terminal record, a run this process is
  still executing (the live table `cancel` and `reconcile` read), and a run that
  finished but whose own sweep has not run yet (`JobSDK._unswept`, filled at the
  live-table pop and emptied when that run's sweep ends). A held terminal record
  takes one of the `N` places; the others are ranked. Holding the run that just
  finished, instead of ranking it, matters because the record stamps are whole
  seconds and a sort alone could rank it below an older run that ties; holding
  every unswept run is what stops two runs finishing at once from each removing
  the other. The sweep reads the held set after its scan, so a run that finishes
  during the scan is held too. Which of several runs finishing at once the cap
  keeps depends on the order their sweeps run in; once every sweep has run, at
  most `N` terminal records remain.
- **Order.** Oldest first by `(finished_at, updated_at, created_at)`. There is no
  new record field.
- **Finished means status.** The cap judges a run by `is_terminal`, so a kind
  whose app keeps working on a run after its status turns terminal (Code Review
  Sage's posting) must not set it. A liveness predicate for such a kind is
  [#33058](https://github.com/kirodotdev/KiroCrew/issues/33058).
- **When.** Inline, on the terminal thread, after the live-table pop. The sweep
  never raises: a failure is logged and the run's terminal record stands. Sweeps
  of one SDK are serialized, so each sees the store the previous one pruned, and
  a run leaves `_unswept` before its sweep lets the next one scan. A
  disabled SDK removes nothing: each delete checks `_closed` under the
  lock disable sets it with, so a worker that outlives disable cannot remove a
  re-enabled SDK's records.
- **Reading `jobs/`.** The sweep scans with `JobStore._iter_runs_nolink`, which
  opens each record with `jsonl_util.open_regular_nofollow`, because the
  directory is app-writable: a planted link, a non-regular or oversized file, a
  name that is not a run id, or a body whose `run_id` differs from its filename is
  skipped, neither counted nor removed. It does not use the agent-facing
  `safe_read_file_bytes_nolink`, whose path screen refuses an app data dir the
  security lists protect, aws-control's among them. To keep a capped kind's
  record under the scan's size limit, `start` refuses a `dedupe_key` longer than `_MAX_DEDUPE_KEY`
  (512) characters, the one record field a caller supplies without another
  length bound, and the start route answers 400 `invalid_dedupe_key`.
- **Evidence.** Each removal is audited as `jobs.job_evicted`. `reconcile`
  refuses to write a record that is gone by the time it writes, so it never
  brings back a run the cap removed. The start route answers with the record as
  it stood at the start (`JobSDK._start_run`) when the record is gone by the time
  it reads it back, so a fast run the cap already removed is not a 500.
- **Consumer.** aws_control's two backup kinds register with `retention=100`,
  at or above every reader's window (the Backup row reads 20 of a kind,
  `_jobs/recent` serves at most 100).

## 27. The app manager is composed by lifecycle owner

The app manager (`apps/manager.py`) is one import path over sibling owner modules.
Its behaviour is specified in the sections above that name it. This section records
which module owns which part, so a change lands in its owner.

| Module under `src/kiro_crew/apps/` | Owns |
|---|---|
| `manager.py` | The facade: the only import path and patch surface. It defines nothing and installs `kiro_crew._facade_mirror` over the owners below |
| `manager_records.py` | Where an app lives (`apps_dir`, `app_dir`, `app_data_dir`), its `installed.json` record (`InstalledApp`, `_read_installed`, `_write_installed`), the approved `permissions.api` / `permissions.events` set, the update-in-flight fencing every grant read checks (`staged_app_grants`), the declared entries still waiting for approval that a refusal names (`held_back_app_grants`), `AppResult` and `get_app_manifest` |
| `manager_tree.py` | Validating a source directory (`_validate_source_path`, `_check_min_version`), the copy (`_copy_app_tree`, `copy_app_tree_as_installed`), the preserved-`data/` rules (`gateway_data_dir_obstruction`, `_owned_data_dir`), `_remove_any_shape` and `InstalledTreeRefused` |
| `manager_install.py` | `install_app`, `update_app`, the per-app `app_lifecycle_lock` and the scoped `registry_source_repository` |
| `manager_activation.py` | `enable_app`, `disable_app` and the governance check every activation passes (`_app_activation_denied`) |
| `manager_builtins.py` | `register_builtin_apps` and the definitions it reads, the default-on backfill, `resolve_mcp_backend_url`, orphan detection with its cache, and the migrated-builtin cleanup |
| `manager_external.py` | `register_external_app`, the record of a self-managed app |
| `manager_uninstall.py` | `uninstall_app` and the `agent.apps_trusted` grant it drops and restores (`trust_grant_removal_blocked`, `_drop_trust_grant`, `_restore_trust_grant`) |
| `manager_lookup.py` | `list_apps`, `get_app`, the enablement reads (`app_enabled_state`, `is_app_enabled`), the source and provenance setters, and which installed app owns an agent (`owning_app_for_agent`, `app_command_agent_refusal`, `missing_agent_reason`); inside one KAS session start (`build_reuse.one_build`) each app's manifest is read once for all its sub-agent targets and only its label, state and agent names are kept (`_declared_agents`) |
| `manager_adopt.py` | `adopt_builtin_record`, `recover_interrupted_adoption`, and the sweep of what a killed update left (`sweep_interrupted_updates`, `sweep_completed_swap_leftovers`) |

Imports only point down, in the facade's `_OWNERS` order: records, tree, install,
activation, builtins, external, uninstall, lookup, adopt. No owner imports the facade, and
each import of `bridges`, `registry`, `backend`, `dev_mode` or `routes` stays inside
the function that needs it, because those modules import the manager at their own
import.

Every patch seam stays on the facade. It installs `kiro_crew._facade_mirror`, so a
write to `manager.<name>` reaches every owner that binds the name (the owner that
defines it and each owner that imports it), and a read is served by the defining
owner. The two globals rebound at run time each live in one owner with their writers:
`_tree_swap_seq` in `manager_records.py` and `_orphaned_builtins_cache` in
`manager_builtins.py`, where `test/integration/test_boot_smoke.py` keys it. Every owner
logs as `kiro_crew.apps.manager`, and `InstalledTreeRefused` keeps
`kiro_crew.apps.manager` as its `__module__`, so a traceback names the path callers
import. `test/test_manager_facade.py` pins the owner set, every name the one-module
file bound resolving to its owner's object, the logger, the type-checking groups and
that nothing outside the family imports an owner; `test/test_facade_mirror_guards.py`
holds the facade to the mirror contract.

Writers: `apps/manager.py`, `apps/manager_records.py`, `apps/manager_tree.py`,
`apps/manager_install.py`, `apps/manager_activation.py`, `apps/manager_builtins.py`,
`apps/manager_external.py`, `apps/manager_uninstall.py`, `apps/manager_lookup.py`,
`apps/manager_adopt.py`.

## 28. The app registration bridges are composed by resource owner

The registration bridges (`apps/bridges.py`) are one import path over sibling owner
modules. Their behaviour is specified in the sections above that name them. This section
records which module owns which part, so a change lands in its owner.

| Module under `src/kiro_crew/apps/` | Owns |
|---|---|
| `bridges.py` | The facade: the only import path and patch surface. It defines nothing and installs `kiro_crew._facade_mirror` over the owners below |
| `bridges_sources.py` | Which manifest and root an app's executable resources register from (`_registration_source`, `_app_resource_root`), the shared execution decision (`_registration_denied`), namespaced resource and link names, and the kiro-cli agents directory (`KIRO_AGENTS_DIR`, `_kiro_agents_dir`) and Kiro Crew skills directory (`app_skills_dir`) the bridges write into |
| `bridges_mcp_config.py` | Kiro Crew's own agent config (`kirocrew.json`): its path (`_mcp_json_path`), the cross-process lock (`_mcp_lock`), the unlocked reads and writes made under it, and the writer serialization against backend health transitions (`_health_reconcile_guard`) |
| `bridges_agents.py` | Materializing an app's agents: the app MCP policy (`_apply_agent_mcp_policy`, `_apply_agent_prompt`), host-managed MCP references, user edits carried across a refresh, shipped agent templates, `_register_agents` / `_deregister_agents` and `purge_uninstalled_agent_residue` |
| `bridges_skills.py` | `_register_skills`, `_deregister_skills` and the startup `reconcile_app_skills` |
| `bridges_crons.py` | The app cron manifest (`load_app_cron_defs`), the manifest digest and the resync of a changed job, `register_app_crons_with_service`, deregistration, and the execution-driven disarm and reconcile passes |
| `bridges_mcp.py` | Registering an app's MCP servers: `resolve_stdio_command` and its interpreter and launch-target rules, the `kirocrew` host-CLI pin, the live backend port rewrite of a loopback url (its launch-target anchor is also what adoption's E10 asks of a pinned tree's stdio server), the unresolvable-command and secret-reference warnings, backendless deps provisioning, `_register_mcp_servers` / `_deregister_mcp_servers`, re-registration and scrub, and the legacy shared `mcp.json` scrub |
| `bridges_register.py` | `register_app` / `deregister_app` with `RegistrationResult`, `refresh_app_agents` and `refresh_app_agents_if_enabled`, the manifest-upgrade prune, the per-app boot reconcile `reconcile_enabled_app_resources(app_name)`, and dropping the session resume pointers an app's conversations held (`discard_app_session_pointers`) |

Imports only point down, in the facade's `_OWNERS` order: sources, mcp_config, agents,
skills, crons, mcp, register. No owner imports the facade; owners import the app manager
through `kiro_crew.apps.manager`, and each import of `agent`, `backend`, `mcp_cron` or the
gateway rewriter stays inside the function that needs it.

Every patch seam stays on the facade. It installs `kiro_crew._facade_mirror`, so a
write to `bridges.<name>` reaches every owner that binds the name, and a read is served
by the defining owner. Two names keep a single holder on purpose: `KIRO_AGENTS_DIR`
lives in `bridges_sources.py` beside its one reader, and `_LEGACY_SHARED_MCP_PATH` in
`bridges_mcp.py` beside its scrubber, where the root conftest's `_SHARED_KIRO_PATHS`
pins it. Every owner logs as `kiro_crew.apps.bridges`, the logger name `caplog` and the
lock diagnostics key on. `test/test_bridges_facade.py` pins the owner set, every name
the one-module file bound resolving to its owner's object, the logger, the type-checking
groups and that nothing outside the family imports an owner;
`test/test_facade_mirror_guards.py` holds the facade to the mirror contract. The tests
that read the bridges' source as one module (`test_app_mcp_scoping.py`,
`test_apps_instances_loop_offload.py`) read the facade joined with its owners.

Writers: `apps/bridges.py`, `apps/bridges_sources.py`, `apps/bridges_mcp_config.py`,
`apps/bridges_agents.py`, `apps/bridges_skills.py`, `apps/bridges_crons.py`,
`apps/bridges_mcp.py`, `apps/bridges_register.py`.

## 29. The app management routes are composed by endpoint family

The app management REST routes (`apps/routes.py`) are one import path over sibling owner
modules. Their behaviour is specified in the sections above that name them. This section
records which module owns which part, so a change lands in its owner.

| Module under `src/kiro_crew/apps/` | Owns |
|---|---|
| `routes.py` | The facade: the only import path and patch surface, installing `kiro_crew._facade_mirror` over the owners below, and the route table (`register_app_routes`) |
| `routes_lifecycle.py` | The steps the install, update, uninstall, enable and disable handlers share: `_check_min_version`, the dual-pass warning redactor `_redact_warning`, `_register_app_off_loop` / `_deregister_app_off_loop`, `_start_backend_after_install`, `_stop_backend_and_observe`, `_app_may_run_after_install`, `_restore_app_after_failed_update`, `_prune_dropped_resources`, `_reinstall_from_registry`, `_suspend_app_for_session_approval_reconsent`, `_refuse_while_startup_hook_runs`, `_unregister_notification_channels`, the `app_reload` announcement after a route replaced an app's files (`_announce_app_ui_changed`), and the `setup.onEnable` runner Enable and every update of an enabled app share (`_run_on_enable_script`, `_rerun_on_enable_after_update`) with the client-install platform check (`_client_install_manifest`) and the bell note for a failed re-run (`_note_on_enable_failed_after_update`) |
| `routes_proxy.py` | The reverse proxy from an app's dashboard UI to its own backend (`handle_app_api_proxy`): `_resolve_app_backend_url`, the per-app secret cache it signs with (`_get_app_secret`, `invalidate_app_secret_cache`), the principal claim (`_proxy_principal`), the headers and the `token` query credential it strips (`_forwarded_query`) and the event-stream relay |
| `routes_static.py` | An installed app's UI bundle (`handle_app_ui_file`, `_open_ui_file` and the stream bounds), the content types the UI and art routes answer with, and `handle_app_dev_mode` |
| `routes_art.py` | The installed-art route (`handle_app_art_file`) over an app's manifest-declared art (`_declared_art_paths`, `_read_declared_art`), and the git blob proxy (`handle_blob_proxy`, `_fetch_git_blob`) with the repository and ref validators (`_is_safe_repo_identifier`, `_SAFE_REF_RE`), the fetch timeout and concurrency bound, and the blob-cache touch. Both art paths screen on one extension set |
| `routes_listing.py` | `handle_list_apps`, `handle_get_app` and `handle_get_manifest` with the trust repository each app is stamped with, `handle_app_config`, and `handle_publish_providers` over `collect_publish_providers` |
| `routes_bot_grants.py` | `GET/PUT /api/apps/{name}/bot-grants`, the owner-only list of Bots an app is granted (`handle_bot_grants`) |
| `routes_install.py` | `handle_install_app` (a local-path install), `handle_update_app` with the cron resync an update drives (`_resync_app_crons_after_update`, which the registry install routes also call over an installed app), and `handle_register_external` |
| `routes_market_install.py` | The Kiro Space install routes (`handle_market_install_prepare`, `handle_market_install_confirm`), their pending-staging registry (`MarketStagingRegistry`) and `register_market_install_routes` |
| `routes_market_registry.py` | Kiro Space stores as App Store sources: the owner-only registry list, sign-in and sign-out, listings and one listing (`handle_market_registries_get`, `handle_market_registries_put`, `handle_market_registry_signin`, `handle_market_registry_signout`, `handle_market_listings`, `handle_market_listing`) and `register_market_registry_routes` |
| `routes_uninstall.py` | `handle_uninstall_app` and `handle_migrate_cleanup` over `_run_uninstall`, `handle_uninstall_preview`, and the bounded cron deregistration retry an uninstall uses (`_deregister_crons_with_retry`) |
| `routes_enable.py` | `handle_enable_app`, `handle_disable_app` and `handle_open_app`: the built-in service sync (`_BUILTIN_SERVICE_APPS`, `_sync_builtin_config`, `_notify_builtin_service`) and the desktop environment an `openCommand` launcher keeps |
| `routes_registry.py` | Browsing, refreshing and installing from the app registry (`handle_registry`, `handle_registry_refresh`, `handle_registry_install`, `handle_registry_install_stream`) and the registry list in `config.json` (`handle_registries`, `handle_registries_refresh`, `_write_registries_config`) |

No file of the family is in the sync-io `fs` baseline, so the gate holds every one of
them to no blocking file-system call on the event loop. Imports only point down, in the
facade's `_OWNERS` order: lifecycle, proxy, static, art, listing, bot_grants, install,
market_install, market_registry, uninstall, enable, registry. No owner imports the facade; the facade imports the handlers its route
table names, and every import that ran inside a handler still runs there, so a gateway
boot loads what it loaded before.

Every patch seam stays on the facade. It installs `kiro_crew._facade_mirror`, so a write
to `routes.<name>` reaches every owner that binds the name, and a read is served by the
defining owner. Each shared
table stays one object in one owner: `_BUILTIN_SERVICE_APPS` in `routes_enable.py`,
`_app_secret_cache` in `routes_proxy.py`, the UI stream semaphore in `routes_static.py`
and the blob fetch semaphore in `routes_art.py`. Every owner logs as
`kiro_crew.apps.routes`, the logger name `caplog` assertions key on.
`test/test_routes_facade.py` pins the owner set, every name the one-module file bound
resolving through the facade to its owner's object, each handler's owner, every import the
facade binds being accounted for, the logger, the type-checking groups and that nothing
outside the family imports an owner; `test/test_facade_mirror_guards.py` holds the facade
to the mirror contract. The tests that read a pinned construct by path read the module
that holds it, and the ones that scan the whole module (`test_builtin_app_lifecycle.py`,
`test_apps_instances_loop_offload.py`, `test_conditional_get.py`, and the duplicate-set
half of `test_app_art_route.py`) read the facade joined with its owners. Besides
`routes_uninstall.py`, which the "App lifecycle output" redaction sink row names, only the four
owners `NON_EGRESS_REDACTION_MODULES` lists as that sink's partitions
(`routes_enable.py`, `routes_lifecycle.py`, `routes_listing.py`, `routes_registry.py`)
call a redactor, so a new call belongs in one of those or needs its own row there.

Writers: `apps/routes.py`, `apps/routes_lifecycle.py`, `apps/routes_proxy.py`,
`apps/routes_static.py`, `apps/routes_art.py`, `apps/routes_listing.py`,
`apps/routes_bot_grants.py`, `apps/routes_install.py`, `apps/routes_market_install.py`,
`apps/routes_market_registry.py`, `apps/routes_uninstall.py`, `apps/routes_enable.py`,
`apps/routes_registry.py`.

## 30. A core feature that needs an app's code asks a seam, and never imports the app

`kiro_crew/apps/seams.py` is a registry of the things a core feature needs and only an
app ships. Core names each need as a seam and asks for its provider when it runs. The
app registers the provider. Core therefore never imports the app, and the app can leave
this repository without core changing.

| Seam | Provider protocol | Core caller | With no provider |
|---|---|---|---|
| `crew_runtime` | `CrewRuntime`: `runtime_dir`, `bundle_digest(dir)` | `cloud/microvm/recipe.py` | `RecipeRefused` (see `cloud.md`, "What the lane borrows from an app") |
| `aws_account_policy` | `AwsAccountPolicy`: `resolve_consent_target()`, `configured_region(p)`, `is_sso_profile(p)` | `dashboard/handlers/aws_consent.py` (`s3` / `ce` cards), `dashboard/handlers/aws_project_profile.py` (the project pill) | the consent card names the CLI default chain; the pill probes in the default region and reports a failed probe as `unavailable` |
| `transfer_staging` | `TransferStaging`: `pinned_staging(prefix)` | `cloud/microvm/api.py` `staging_dir` | `RuntimeError`, never the shared temp directory |
| `stopped_loop_tombstone` | `StoppedLoopTombstone`: `keeps_stopped_loop(slot_key, app_id)` | `dashboard/session_directive_apply_monitor.py` `_keeps_stopped_loop` (the stop of a legacy autonudge loop) | the loop row is removed, as for every other legacy loop (see `knowledge.md`, "Repository boundary") |
| worker slot modes | `register_worker_slot_mode(app_id)`, one per app | `dashboard/chat_handlers.py` `_CREATABLE_MODES` (section 23a) | the chat create paths accept `""` alone, plus an installed app's own id when it declares `permissions.hiddenSessions` (section 23a) |

A builtin app registers from a `seams.py` at its package root. The first lookup of any
seam, or a `seams.release_app` that runs before any lookup, imports every such module
once, for each name in `BUILTIN_NAMES`, found by file so that no other app's package is
imported. A seam therefore answers the same in the gateway, a CLI process and a test.
That module is imported by core callers that never load the app's backend, so it binds
paths and small provider objects, and each provider
method imports what it delegates to at call time. The aws-control package `__init__`
serves `register_routes` lazily for the same reason. Any other in-process code, such as
an installed app's `on_startup` hook, calls `seams.register` itself.

An installed copy of a builtin (an adopted former built-in, section 33) registers under
the builtin's id from its `on_startup`, so its provider answers while it is loaded,
whether its `on_startup` runs before or after the one-time load: a load that finds the
seam already held by the same id keeps the builtin's provider for the hand-back only.
Its provider imports the copy's own modules at call time, and a disable, an update or an
uninstall unloads them (`module_loader.unload_app_modules`), after which it could only
raise. The unload therefore calls `seams.release_app(name)`. It first runs the one-time
load if no lookup has run it yet, then hands each seam that app holds back to the
provider its builtin's `seams.py` registered during that load (kept in
`_builtin_providers`). The core feature then answers from the wheel copy exactly as it
did before adoption, whether or not the app is enabled. A seam no builtin provides stays
with its app, and a builtin's own provider is never touched. A CLI process, and a
gateway that boots with the app disabled, never run the copy's `on_startup`, so the
builtin's provider answers there throughout.

A provider answers whether or not its app is enabled, because the core features above
worked with aws-control switched off (its default). One app holds a seam: a second app
registering it is refused with `ValueError`, so the answer cannot depend on import order.
Worker slot modes are the exception: each app registers its own id.
A broken provider module is logged and skipped. The one-time load holds its own lock,
never the registry's, so a provider module registering from another thread cannot
deadlock it; a seams module therefore only registers while it is imported, and never
looks a seam up. The registry is process state and holds no per-caller data.

`test_app_seams.py` pins the registry, the shipped providers, an installed copy's
provider answering when it registers before the first lookup, the hand-back on its
unload before or after that lookup, and each core caller's answer with no provider.
`test_core_aws_control_decoupling.py` is the gate: no module
under `src/kiro_crew` outside `apps/builtins/`, and no `scripts/` file, imports
`kiro_crew.apps.builtins.aws_control` in any form. The string constants there that still
name the package are a pinned list that may only shrink (see `aws-control.md`,
"Repository boundary"). Its scans are the shared `test/core_app_independence.py`.

### 30.1 An app's agent tools are declared in its manifest and served by the app

Some apps hand their agent work whose progress it must post back to the app. The agent
cannot call the app itself: the app's routes need a dashboard credential no agent session
holds. Ruling 2 of #26967 (comment 6713005850) settled where such a tool runs: app code
never runs in the `kirocrew-core` MCP server, which holds the gateway's internal secret;
app tools are MCP tools the app registers and serves from its own process.

**The declaration.** An app's `app.json` may carry an `agentTools` block: one `route`
below the app's own API, and up to 16 `tools`, each with a `name`, the model-facing
`description`, an optional one-line `title`, the `inputSchema` and an optional
`maxResultChars` (default 20,000, at most 60,000), an optional `timeoutSeconds` (how
long `kirocrew-core` waits for the answer: default 30, the wait of every core post to the
gateway, at most 600) and an optional `result` (`json`, the default, or `text`, below).
`apps/manifest_agent_tools.py` owns the rules, and `AppManifest.validate` refuses an
install that breaks one:

- a tool name begins with the app's namespace and `_`, so an app names tools in its own
  namespace only. The namespace is the app's name, `-` read as `_` (`design_tweak_`),
  unless the block states `namespace`, a lowercase identifier of at most 32 characters:
  an app whose tools ran in the core before this seam keeps their names that way
  (Dev Fleet's `pod`), so the agents, skills, profiles and policies that name them
  are unchanged. A core tool still keeps its name (below), and a name two apps
  declare is neither's;
- the route is a plain lowercase path such as `agent-tools`: no scheme, host, query,
  leading `/` or `..`;
- an `inputSchema` uses only the subset the core enforces: `string` (with `enum` and
  `maxLength`, default and ceiling 65,536), `integer` and `number` (with `minimum` and
  `maximum`), `boolean`, and arrays of strings or integers (`maxItems`, default and
  ceiling 256, item `maxLength`); each `type` is one type name, so a list such as
  `["string", "null"]` is refused and the tool not listed; `additionalProperties` may
  only be false, and `required` names declared arguments. A bool is refused where an integer is declared,
  as an argument or as an array item;
- `strictSession`, when present, is `true` or `false` (default `false`). A
  `strictSession` tool is one whose call acts as the calling session: the core forwards
  it only from a session it identifies directly (`mcp_core.require_strict_session_key`,
  never the lenient ancestor walk, under which a subagent resolves to its parent's slot)
  and sends that session's key as `X-Session-Key`. The flag is not in the descriptor.
  Only an app whose routes run in the gateway may declare it: `AppManifest.validate`
  refuses it on a process-backed app (`app_frame.process_backed`), because the signed
  proxy strips `X-Session-Key` and such an app would never receive the key.

The block is in `signing_payload` (a description is text every agent reads as an
instruction, and the route decides where calls go), in `to_dict` and in the built-in
discovery conversion, so a built-in's persisted `app.json` keeps it.

**Which apps are read: first-party only.** The tools are listed under `kirocrew-core`,
and the default agent's `allowedTools` grants `@kirocrew-core` as a whole server
(`config/defaults.json`), so a call to a tool listed there is auto-approved with no
permission prompt. Ruling 2 places the tool's code in the app; it does not give a
third-party app core's auto-approval. So `apps/app_agent_tools.py` reads the block of an
app only when it is first party, `execution.builtin_app_names()` (a shipped manifest
declares the name AND the builtin owns the installed slot), and reads it from that
shipped `app.json` (`execution.shipped_builtin_app_root`), never from the data-home copy.
A built-in whose wheel copy is released by adoption is first party too, under the trust
the tool gate's own-server grant rests on (section 33, "Agent tools through adoption"):
its block is read from the adopted record's own `app.json`, and a tool lists only when it
equals, route included, one its wheel copy's shipped block declares (or, once a release
deletes that copy, the block its pin row froze, section 33).

**Third-party apps** (RFC app-agent-tools-third-party-grant, and the owner's ruling on
issue 32727: approve once on the install card, ask again only on change, on by default
once approved). Any other installed app is third party, and its block is read from its
data-home `app.json` by `app_agent_tools.third_party_tools`, which keeps a tool only
when the app's approved set holds the tool's entry in the `agentTools` grant family
(`apps/agent_tool_grants.py`). An entry is `<tool name>@<digest>`, the digest the first
12 hex characters of SHA-256 over the canonical JSON of the block's `route` and the
tool's `title`, `description`, input schema, `timeoutSeconds`, `result`, `strictSession`
and `maxResultChars`, so any change to those is a new entry. The family is a top-level
manifest family (`point_grants.register_manifest_grants`, read by `grant_source`) and
explicit-only: a set stored before this host knew it approves no tool. It is also an
owner-approved family (`manager_records._OWNER_APPROVED_FAMILIES`), so no install, first
registration or import approves it on its own. The one exception is exact: a registry
row's block is disclosed with each tool's name, description and entry
(`official_catalog._disclosed_agent_tools`), the trust card lists those (`trustGrants`,
`TrustAppModal`), and the install it confirms sends them back as `agentToolsConsent`
(`POST /api/apps/registry/install` and `/install-stream`, owner dashboard only,
`routes_registry.agent_tools_consent`). `install_app(agent_tools_consent=...)` and
fresh `register_external_app(agent_tools_consent=...)` registrations for self-managed
registry apps approve only the listed entries the cloned manifest still declares.
Re-registration never adds approval from this argument. An install with no card
(the row lists no tools, the repository was already trusted, a CLI or folder install)
approves none, and the detail page's approval notice offers them. An update holds a
new or changed tool back like any widening (`_approved_grants_after_manifest_change`):
it stops listing at once, the app's other tools keep working, and the notice offers the
held-back tools (`agentToolsGrant.staged`, by name and description) for the owner to
approve through `enable_app(grants_consent=...)`. A first-party or adopted app's tools need no
grant, so its held-back `agentTools` entries never count as a widening
(`manager_records._widening_entries`): its update or re-registration logs no
`grants_widened` and its message asks for nothing, because the page offers nothing.
The widening check asks provenance only when agent tools are held back. The self-managed
registry install computes that provenance off the event loop and passes it through
`register_external_app(third_party=...)`, so registration does not scan shipped apps
on the loop. Synchronous callers may omit it and compute it in the widening check.

A dashboard user can also turn a tool off. The detail page's agent tools card
(`AppDetailAgentTools`) has a switch for each approved tool (on) and each revoked one
(off, `agentToolsGrant.revoked`); a held-back tool is in the notice only. Turning a
tool off sends `{"agentToolsRevoke": [entry]}` to the same
`POST /api/apps/{name}/enable`, which then does nothing else. Its existing gates decide
who may: an app token is refused 403, and `require_owner_dashboard_request` refuses the
internal secret, an agent and a missing session while admitting any signed-in dashboard
user, the owner or a Shared Crew teammate (the owner's ruling: Shared Crew has no
owner-versus-teammate limits for now). It takes at most 16 strings (else 400
`invalid_agent_tools_revoke`), and calls `revoke_agent_tools`. That adds the tool's
name to the app's revoked list, then removes every entry for that name from the stored
`agentTools` family; a name with no approved entry is ignored, other families stay as stored,
and a write that fails answers 500 `agent_tools_not_saved`. Both revoke and turn-on
snapshot the revoked record before changing it and restore its exact text (or absence)
if the approved-set write fails. A restore failure is logged and still reports not saved.
The revoked tool stops
listing on the next `GET /api/app-tools/list`, and `POST /api/app-tools/call` refuses it
404 `unknown_tool`. The revoked list (`protected_app_state.read_revoked_agent_tools`,
`member-records/app-grants/<app>.agent-tools-revoked.json`) is kept by tool name, so a
revoked tool stays off, and out of the notice, when an update changes its entry. No
install card approves a revoked name (`manager_records._card_approved_agent_tools`),
and a list that cannot be read makes the card approve no tool and the page count every
held-back tool as revoked. Turning a revoked tool on asks in a confirm card,
then approves that one entry through `enable_app(grants_consent=...)`, which keeps it
only while the live manifest declares it and removes the name from the list. It is
offered on a running app only, as the enable route would switch a disabled one on, and
it passes the same gates as the revoke. An uninstall
removes the list with the approved set. An adopted former built-in's tools are held to its
wheel copy instead, so the adoption checks (`builtin_adoption_checks.permission_refusal`,
the `_adoption` branch of `update_app`) do not count this family as widening. A
third-party block that states a `namespace` other than the app's own, or declares a
`strictSession` tool, lists nothing; a name a first-party app declares, installed or
shipped, stays the first-party app's, and a name two third-party apps declare is
neither's. The approved set lives in the gateway-only store that the session sandbox
masks, so `kirocrew-core` asks the strict internal route `GET /api/app-tools/list`
(`apps.agent_tools.list`) for the approved tools and lists what it answers. That route
is read-only, in `_STRICT_INTERNAL_API_PATHS` (loopback and the internal secret), and
its handler re-checks `internal_auth`, so a dashboard, teammate or app token without
the secret is refused 403; it answers each tool's app, route and declaration only
(`app_agent_tools.tool_row`), never a secret, an environment or a path. The call
route reads the same gated reader, so a tool that is not approved gets 404
`unknown_tool`. A third-party tool's call from a session another app owns is refused
403 `cross_app`, because a scoped app agent's deny universe (`shipped_tools`) cannot
name it; a call with no owning app is the person's and is served, except from a
dashboard slot that is gone (403 `caller_unattributable`). A third-party text answer
never keeps a credential verbatim. Its own agents get no `app-own-tools` grant, so they
ask for each call; the default agent's whole-server approval of `kirocrew-core` is the
"no prompt per call" the owner approved at install.

**The app's own agent calls them unasked too.** An app agent carries no `allowedTools`,
so on its own its call to a tool listed here reaches the approval card, and an
unattended run (the app's cron) is refused when the card expires. The tool gate's `app-own-tools` row
(`hooks._tier_app_own_tools`, conditions in `apps/own_agent_tools.gate_grants`) approves
the call when three facts name one first-party app: the gateway's stamp on the run (the
slot's `_app`, or a cron job's host-written `created_by`, which the cron turn hands the
gate as `app_run` beside the agent its client was started on), the agent that actually
ran (a shipped manifest of that app declares it), and the app that declares the tool
here. The declared set is the one this section defines, read at each call, so the row
adds no second rule for a changed manifest: a tool an installed tree adds beyond its
wheel copy is not declared and asks. Another app's tool, a core tool, a shell call, an
agent the app does not ship (the owner's agent that an alias such as `default` resolves
to included), a person's session and a job an agent made with `cron_add` keep the card.
The row runs after every deny row and governance, and a `confirm_tools` pattern still
asks.

**The readers.** The scan stats `<apps dir>/<name>/app.json` for every installed app and
caches on each file's mtime and size and on the first-party set. It keeps a tool only
when the app's whole block validates, and drops a name two apps both declare. Nothing
in it names an app:

| Reader | What it does |
|---|---|
| `mcp_tools/app_tools.py`, the last domain of `kirocrew-core` | `schemas()` names every tool a shipped first-party manifest declares, installed, released by adoption or neither (`app_agent_tools.shipped_tools`, read once per process with no release check, so this names-only build reads no config). It is the names-only build an app agent's deny universe reads, and that universe is fixed when the agent is materialized, so a tool is withheld from a scoped agent before its app is installed. `advertised()` lists the installed first-party apps' tools in `tools/list`, then the approved third-party tools that `GET /api/app-tools/list` answers, minus a readably disabled app's (the `apps.advertised` rule). Every name in `schemas()` is answered by one core handler, `app_agent_tool`, which refuses a tool no installed first-party app declares without posting |
| `mcp_core._validate_args` | checks a call against the declared schema through the field engine every core tool uses (`app_tools.tool_schema`): strings sanitized and bounded, enums held, an undeclared argument refused |
| `dashboard/handlers/app_agent_tools.py`, `POST /api/app-tools/call` | decides the call (below) |

For a `strictSession` tool, `app_agent_tool` resolves the caller through
`require_strict_session_key` and posts with that key; with none it returns the refusal
and posts nothing, so `mcp_tools/app_tools.py` is in `REFLEXIVE_TOOL_MODULES`. Any other
tool's post carries the lenient key, as every core post does.

A name any other `kirocrew-core` domain declares is never an app's: the domain drops it,
so a core tool keeps its name, its schema and its handler.

**The call.** `app_agent_tool` posts `{"tool", "arguments"}` to `POST /api/app-tools/call`,
one fixed core route in `_STRICT_INTERNAL_API_PATHS`, and waits the tool's
`timeoutSeconds`. Its handler re-asserts
`internal_auth`, takes the app from the manifest that declares the tool (never from the
request), checks that the arguments are exactly what validating them against the
declaration returns (so the bytes forwarded are the bytes checked), and refuses a
disabled app. It then hands the request to the dispatcher that already serves that app:
the route registry when the app registered a `POST` route at exactly the declared route
(`/api/apps/<app>/<route>`, a route the app registered through `RouteRegistry` and never
a core route; a built-in that still mounts its routes on the gateway router directly is
not reached this way, so it registers its `agentTools` route through
`backend.hooks.routes` beside them), else the signed reverse proxy for a process-backed
app (`/apps/<app>/api/<route>`, principal `agent-tool`, the gateway's own credentials
stripped, handed the body the handler already read: `request.can_read_body` is False
once a payload is at EOF). The registry comes first because an app can have both: Dev
Fleet's backend process is sandboxed, so it cannot reach the systemd user bus a pod
verb needs and a pod refuses a token minted from inside it, and its tools are served by
the gateway route its `backend.hooks.routes` registers. The forwarded request keeps its
headers, so an app whose routes run in the gateway reads a `strictSession` caller's
`X-Session-Key` from it; a process-backed app cannot declare `strictSession`. The app's
answer is relayed unchanged; `app_agent_tool` redacts it and then cuts it at the tool's
`maxResultChars`, so a cut never splits a credential. An answer of exactly
`{"text": <string>}` is that text, so a tool can answer in prose; any other answer is
its JSON.

A tool declared `result: "text"` answers `{"text": <str>}`, the model-facing text it
formatted, which `app_agent_tool` redacts and cuts at the cap like a JSON answer. A tool
that exists to hand over a credential answers `{"text": [<str>, ...], "credential":
<str>}` instead: the text cut at each place the credential stands (at most 8 pieces), and
the credential, one printable token of 16 to 4,096 characters. Each piece is redacted on
its own and the credential is put back between them, so that one string survives
verbatim and every other character is redacted. Dev Fleet's `pod_up` names the pod's
own token that way: it is scoped to the pod the agent just started, and the core tool it
replaces never redacted it either. Every other answer of such a tool is an `Error:` line,
which the tool-call audit records as failed: `Error: <tool> failed [<code>]: <message>`
for a refusal the gateway, the app or the transport produced (a timeout, a gateway that
is restarting), and `Error: <tool> returned no result: <the answer>` for any other
body, both redacted. Credential passthrough is first-party only: a third-party text
answer carrying a `credential` key is refused with a generic `Error:` line that echoes
none of the response body, even if the redactor would keep the token.
No app route is admitted to internal-secret callers, so the one path in is the declared
route, with declared arguments.

| Refusal | Code |
|---|---|
| no `internal_auth` | 403 `loopback_only` |
| a body other than exactly `{tool, arguments}` | 400 `invalid_json` |
| a tool no first-party app declares | 404 `unknown_tool` |
| arguments outside the declaration, or not in validated form | 400 `invalid_arguments` |
| the declaring app is not enabled | 403 `app_not_enabled` |
| a `strictSession` tool's call without an `X-Session-Key` | 403 `session_required` |

**One core table still names tools one by one.** The display-title table
(`data/mcp_tool_titles.json`) is read by the chat's tool-call label on both sides, and
a remote session's whole-`@kirocrew-core` grant is expanded per tool from it
(`acp/runtime_remote_workspace._without_local_only_grants`), where every row is
reviewed remote-safe or local-only. A declared tool with no row there shows its
humanized name in the chat and is not granted to a remote session by a whole-server
grant; its descriptor still carries its own `title`.

**Level.** The seam is App Kit seam level 2 (`APP_SDK_LEVEL`); `namespace`,
`timeoutSeconds` and `result` are level 4. A host below level 2 reads `agentTools` as
an unknown key, so an app that declares tools installs there without them.
`strictSession` and the implicit text answer joined the seam before any release carried
level 2; a level-3 build from before them refuses a block that declares
`strictSession` as an unknown key, and shows a text answer as its JSON. A level-2 or
level-3 host refuses a block carrying a level-4 key, so a pin of an app that declares
one sets `minAppSdkLevel` to 4.

Two shipped tools are on the seam. Design Tweak's `design_tweak_update_thread`: its
repository's `app.json` declares it, with the description and schema it always had plus
each string's `maxLength` (200, 200, 2,048), and its backend serves `POST /api/agent-tools`
as the same `/thread` write the tool always made. The app ships no wheel copy: its pin
row froze the block from the copy the release deleted (`deletedCopy.agentTools`, § 33),
which is the listing's ceiling and stays in the deny universe. The title table has no
row for it, so its chat label is the humanised tool name and a remote session's
`@kirocrew-core` grant no longer expands to it, which narrows that grant. `test/test_app_agent_tools.py` pins the seam with
synthetic apps, including every way a call beyond the declaration is refused before it
reaches the app; `test/test_app_agent_tools_third_party.py` pins the third-party grant
(the digest, install, update, approval, listing, `cross_app` and the listing route); the
app's repository pins its declaration and route.
`test/test_core_design_tweak_decoupling.py` is Design Tweak's gate, on the shared
`test/core_app_independence.py` scans: no core module or script imports the app, and no
core string names it.

Issue Radar's `issue_radar_record_investigation`, `issue_radar_crew_read` and
`issue_radar_crew_record` are on the seam too, with the names, descriptions and
arguments they had in the core: its `app.json` declares them (the two crew tools
`strictSession`, with a 60,000-character cap), its `backend/agent_tools.py` serves
`POST /agent-tools` through `backend.hooks.routes` and answers `{"text": ...}`, and it
runs the crew read, the crew write and the investigation write in-process, so no
`/api/apps/issue-radar` path is admitted to internal-secret callers. What its old core
schema checked beyond this seam's subset (a `base_sha` pattern and the event/phase
coupling) the app checks, with the same refusal text. `test/test_core_issue_radar_decoupling.py`
pins the rows that still name it, and `test/test_issue_radar_crew_mcp_tools.py` and
`test/test_issue_radar_investigation_tool.py` drive the tools through the real
`kirocrew-core` call path (`issue-radar.md`, "Repository boundary"). Its `radar` crew-log
fold is still core's while the wheel copy ships; the app-keyed crew log seam that replaces
it is §41's level-30 crew log methods.

Dev Fleet's five pod tools are on the seam: its shipped `app.json` declares `pod_up`,
`pod_restart`, `pod_down`, `pod_status` and `pod_ls` under the namespace `pod`, with the
descriptions and schemas the core tools had (each string bounded as the core validator
bounded it: a worktree at 200 characters, `memory` and `cpu` at 16), `result: "text"`,
a 60,000-character cap, and the waits the core tools had (210s to start or restart a
pod, 120s to stop one, 45s to read). `backend.hooks.routes`
(`agent_tools:register_routes`) registers `POST /api/apps/dev-fleet/agent-tools` in the
gateway, which re-asserts the pod routes' own caller gate (local origin and
`internal_auth`) and host-exec grant, runs the same verb `agent_pod_api` serves, and
answers the text the core tool rendered, refusals included; a missing, non-string or blank `worktree` is the pod routes' `invalid_worktree` 400 instead. No core domain declares, handles or maps
them, so adoption's E10 does not refuse `dev-fleet` on a core tool table. The name-keyed governance rows are in the core and apply to the app's tools,
because the names are the same: the channel agent's dispatch deny on `pod_up`
and `pod_restart` (`channel.py`), the remote session's local-only fence on `pod_up`,
`pod_restart` and `pod_down` (`session_environment.LOCAL_ONLY_CORE_TOOLS`), and the
title rows. `test/test_dev_fleet_pod_agent_api.py` pins the declaration, the route and a
call through the real handler and registry.

Ops Mission Control's `ops_mission_control_api` is on the seam too: its `app.json` declares it with the core tool's name, title, description,
arguments and enums, plus `maxLength` 512 for `query` and 32,768 for `body_json` (the
bounds the core schema held) and `maxResultChars` 60,000 (the core tool's cap). The
built-in mounts its other routes on the gateway router, so `backend.hooks.routes`
(`backend/agent_tool_hook.py`) registers `POST /agent-tools` alone with the route
registry, behind the app's enable gate. That route (`backend/http_routes/agent_tool.py`)
holds what the declaration's schema subset cannot say: the exact (method, path)
allowlist of the SOP routes, a query only on GET and only of value-position characters,
a body only on POST and only a JSON object, the decoded body sanitized and then
redacted before a handler reads it, and the hold of `POST /rotation/arm` for a caller
whose forwarded `X-Session-Key` is a channel agent's (`channel:...`), refused with 403
`channel_agent_refused` and audited. An allowed call is answered by the handler the
app's own route serves, behind the same enable gate. The core holds
no row for the tool: no descriptor, handler or `apps`-domain entry, no validation
schema or allowlist in `validation_parts`, no internal-secret admission of the routes
it reaches (`dashboard/server_internal_paths.py`), and no per-operation channel deny
(`channel.py`, `mcp_core_parts/governance.py`). The header the hold reads
is set by the `kirocrew-core` client's lenient resolver, which tries the sources the
strict one accepts, in the same order, before its ancestor walk: whenever the strict
resolver names a channel agent, the header names the same key, so every call the core
deny refused is refused here
(`test/test_identity_topology.py::test_the_lenient_resolver_names_every_key_the_strict_one_names`). What differs is text and the audit row: a refusal comes
back as the route's JSON body, not the core tool's `Error:` line; the cut is the seam's
`… truncated (N chars total).` without the core's narrowing hint; and the hold writes
the app's `log_api_access` row (`agent_tool`, `denied`) where the core wrote a
`rejected_blocked_tool` tool-invocation row. `mcp_tools.DOMAIN_MODULES` has no hand-written
`apps` domain, and `core_named_apps` reads no tool table, only the webhook source
constants and `_BUILTIN_SERVICE_APPS`. The app's webhook source is declared in its
manifest too (§42), so E10 does not refuse `ops-mission-control`. The tool's title row
stays. `src/kiro_crew/apps/builtins/ops_mission_control/tests/test_agent_api_tool.py`
pins the declaration, the route and the gateway's own path to it.

Writers: `apps/manifest_agent_tools.py`, `apps/manifest.py`, `apps/discovery.py`,
`apps/app_agent_tools.py`, `mcp_tools/app_tools.py`, `mcp_tools/__init__.py`,
`mcp_core.py` (`_validate_args`), `mcp_core_parts/identity.py`
(`REFLEXIVE_TOOL_MODULES`), `dashboard/handlers/app_agent_tools.py`,
`dashboard/server_runtime/mcp_routes.py`, `dashboard/server_internal_paths.py`,
`apps/route_registry.py` (`serves`), `apps/app_sdk_level.py`,
`website/src/app-sdk/sdkLevel.ts`, `apps/builtins/dev_fleet/app.json`,
`apps/builtins/dev_fleet/agent_tools.py`,
`apps/builtin_adoption_gate.py` (`adopted_under_pin_trust`, for an adopted former built-in).

### 30.2 A core route an app's page calls is turned on by the app's grant, never its name

Some host routes exist only for what an app's page does, and must not answer on a host
where no app that uses them is on: a dashboard-user token bypasses the app-token scope
check, and these routes are not behind the app-backend proxy's enablement gate. The
folder scaffold's `POST /api/project-scaffold/scan` and `/create`
(`dashboard/chat_folder_scaffold.py`) are such a pair. Each route asks
`apps/core_route_grants.core_route_grant(path, namespace)` with its own path and
namespace (`/api/project-scaffold`), off the event loop, and answers only while an
enabled app holds an approved `permissions.api` entry that admits the path and the
owner's enable of that app is recorded. The seam names no app, so an app can leave this
repository and another app can use the routes with no core change.

The grant is the one the app-token check honours (`token_auth_app_scope`): the live
manifest's entries less what `staged_app_grants` holds back, matched with
`_api_pattern_matches`, and honoured only while the sealed owner-enable marker
`<crew-home>/host-exec-grants/<name>` stands (`apps/host_exec_grants.host_exec_granted`).
So declaring the entry reaches nothing on its own: an install is granted at the
owner's enable, an update that adds the entry keeps the app enabled without it until
the owner approves it on the app's page, and an entry written into the app's own
`app.json` copy is outside the approved set.

The marker, not the record, is the owner's enable. `apps/<name>/installed.json` is
writable from the sandbox (`apps/host_exec_grants.py`), and `install_app` stores the
app's approved entries while it leaves the app off with no owner-disable mark, so an
agent that flips that record to `enabled: true` would otherwise turn the routes on
through any installed app whose approved entries cover them. A record that reads
enabled without the marker therefore holds nothing. The order of the reads is the
manifest, then `enabled`, then the marker, then the approved set, every one fresh on
every call, as the token check re-reads the marker on every request. Only an owner
action writes the marker (`enable_app`, including its "already enabled" branch, and
`register_external_app`), and every disabling write and uninstall removes it; a marker
left on a disabled record holds nothing either, because `enabled` is read first.

A built-in approves what it ships (`register_builtin_apps`, every start), and an
adopted copy keeps the record's approved set and its `enabled` flag; the marker is
per-name under `host-exec-grants/`, outside the app's tree, so the swap leaves it in
place. Create Folders From Project, the app these routes are for, declares
`/api/project-scaffold` in its pinned repository and in its pin row's `deletedCopy`
alike and ships `defaultEnabled: false`, so the owner turns it on through `enable_app`,
which writes the marker: the routes answer exactly while it is enabled and its enable is
recorded (E9 holds nothing back).
One cost is accepted: the marker first shipped in v0.12.1 (#30816), so a record the
owner enabled on 0.12.0 or earlier and never toggled since reads enabled with no
marker, and both routes answer 403 until the owner turns the app off and on again.
Every call reads the records, markers, manifests and approved sets fresh, so a
disable or uninstall turns the routes off on the next request.

One rule is narrower than the token check: only an entry that starts at or under the
route's namespace counts (`entry_grants_route`). A broad entry (`/api`, `/api/*`,
`/*`, `*`, or a string prefix such as `/api/project-scaff*`) still admits the path for
that app's own token, but it names no feature, so it turns no route on for the person;
without the rule, an enabled app holding a broad entry would turn the routes on for a
host where no app that uses them is on.

A refusal keeps the shape the app proxy's has: 403 `app_not_enabled`, audited as a SEL
denial (`chat.folder_scaffold_disabled_app`, `app is not enabled`), whichever case it
is. Its `error` first names the first installed app, in app-name order, whose record
reads enabled and whose counting entry is approved but whose marker is missing
(`app '<name>' reads enabled, but its enable was not recorded; turn it off and on
again`, the recovery `_owner_enable_unrecorded` in `apps/manager_activation.py` also
names). Otherwise it names the first one that declares a counting entry and is turned
off (`app '<name>' is not enabled`), and it reads `no enabled app is approved to use
this route` when none does. `RouteGrant.unrecorded_declarers` and
`RouteGrant.disabled_declarers` carry those names and only word the refusal. An
unreadable app grants nothing and the others still answer; an unlistable apps folder
grants nothing. Neither route has a `route_access` label: both stay in
`.github/route-access-baseline.txt`, with their paths and methods unchanged.

`test/test_apps_core_route_grants.py` pins the seam: an enabled declaring app holds
both routes and its enable wrote the marker, a disabled one words the refusal, a disable
and an uninstall turn them off, a record forged to read enabled with no marker holds
nothing and is named as unrecorded, the same record with the marker holds, a marker on a
disabled record holds nothing, a forged record whose entry is not approved words
nothing, a pre-marker enable holds again after a re-enable or an off and on, an
update's added entry waits for the owner's approval, an in-place manifest edit grants
nothing, the broad entries turn nothing on while the token matcher admits them,
an exact entry turns on its own route only, a failing read grants nothing, and neither
the seam nor `chat_folder_scaffold.py` holds a string naming a pinned or shipped app.
`test/test_chat_folder_scaffold.py` pins the routes end to end against real records,
including a forged record refused with the unrecorded wording, the same code and the
same audit row as a turned-off app, and `test/test_core_project_scaffolder_decoupling.py`
is the app's core gate.

Writers: `apps/core_route_grants.py`, `dashboard/chat_folder_scaffold.py`,
`apps/host_exec_grants.py` (the marker it reads).

## 31. A marketplace app installs disabled and is trusted by its listing

A Kiro Space marketplace app version is one zip of the app folder.
`apps/marketplace_install.py` is the gateway's only path for it, in two calls.
`prepare_market_install(client, ref, version)` resolves the version through a
`MarketClient`, downloads the zip from the signed URL into a fresh folder under
`<data home>/market-staging/`, and refuses it unless its SHA-256 equals the
resolved one; the download's own hash must match the resolved hash before the
fetch. Only then is the zip unpacked, into a new `mkdtemp` folder, after every
entry passed the archive rules: at most 25 MiB zipped, 100 MiB and 2,000
entries unpacked (the entry cap through `zip_vet.vet_zip_inventory`, before
`ZipFile` parses the central directory), 25 MiB and 100:1 per entry (counted on the bytes actually
written, not the header), 16 segments and 240 bytes per path; no absolute name,
drive letter, colon anywhere (a later `D:` segment re-roots a Windows join,
`x:y` is an alternate data stream), backslash, control character, `.` or `..`
segment, segment ending in a dot or a space or whose stem is a DOS device
(`NUL`, `com1.txt`; refused on every platform, since Windows would drop the
trailing character or open the device instead), or two names
equal after NFC and case folding; regular files and directories only (a link,
device, FIFO or socket refuses), no setuid, setgid or sticky bit, no encrypted
or spanned archive. Files are created with `O_EXCL | O_NOFOLLOW` and modes
reduced to 0644 or 0755. Bundled component hashes are recomputed. Any refusal
deletes the staging folder. A version that `requires` other listings is
refused until their kinds have installers. The unpacked `app.json` is then
parsed with `AppManifest`, and its own crons, MCP servers and agents are
listed in the confirm data (`inFolder`). Each must be named by the resolved
permissions (a cron as `cron: <name>` in `background`, a server in
`mcpServers`, an agent path in `agents`); one that is not refuses the install
as `market_undeclared_capability`, so the person never approves a list shorter
than what the folder holds.

The confirm data carries the publisher, versions, SHA-256 prefix, the declared
permissions under "declared by the publisher, not enforced" and the label
"Community, not reviewed by Kiro Space". `complete_market_install(prepared,
confirmed=True)` then calls `install_app(<folder>, expected_name=<listing
name>, market_source=..., source_commit=...)` directly, never the dashboard
local-path route. `install_app` writes `origin = "local"`, `source =
"market:<ref>@<n>"` and `sourceCommit = <zip SHA-256>` in its FIRST record
write, still `enabled = False`, so no record ever names the staging folder
(which a local-folder grant would admit), and its install-time trust check
compares against `market:<ref>`. A malformed `market_source` is refused as
`market_source_invalid`. Nothing is registered or started; that happens only
at enable. The staging folder is deleted whatever the outcome. The listing
server is reached only through `MarketClient`, and a signed URL that is not
`https://` is refused before any fetch.

`update_app` refuses a record whose source is `market:` with
`app_update_market_source` before anything is replaced, and so does
`register_external_app` (self-registration) over such a record: its record write
would swap the `market:` source and zip SHA-256 for the folder path, so a
folder update would silently drop the app's listing provenance. A marketplace
app has no update path until one resolves, verifies and re-confirms a new
version.

`update_app` refuses a new version whose `app.json` fails validation with
`app_update_invalid`, the validator's errors as `error`, before anything is
replaced; `install_from_registry` passes a failed result's code through. A new
version whose only refusal is a `minKiroCrewVersion` above this build gets
`kirocrew_version_too_old` instead, since updating Kiro Crew clears it. The
App Store's row update and Update All key off that code to name the app and say
that only its maker can fix it, with the validator's words on the next line
(`pages/apps/useAppUpdates.ts`).

Two owner-only routes in `apps/routes_market_install.py` drive those calls.
`POST /api/apps/market/install` (`{ref, version?, account?, registry?}`) runs `prepare_market_install`
in the executor and answers `{stagingId, confirm}`; it installs nothing.
`POST /api/apps/market/install/confirm` (`{stagingId, confirmed}`) installs the
folder prepare verified (`confirmed: true`, 201, disabled) or discards it
(`confirmed: false`, idempotent). Both use `require_owner_dashboard_request`
before the body is read, so a non-owner, an app token and an unauthenticated
caller are refused with `owner_only`. The staging id is minted by the server
(`secrets.token_urlsafe(16)`), must match `[A-Za-z0-9_-]{22}` (`400
market_staging_id_invalid` otherwise) and is only a key into the server's own
registry (`404 market_staging_unknown` when absent): it is never joined to a
path, and the folder a registry entry holds is checked to sit under
`market_staging_root()` when it is registered. Confirm never calls the client,
so nothing is fetched or re-verified after the person says yes, and an id is
single use. When `app["market_account"]` is set (§31a), confirm refuses a
staging prepared under another account (`409 market_account_changed`). A pending staging lives `STAGING_TTL_SECONDS` (15 minutes), at most
`MAX_PENDING` (8) at once (`429 market_install_too_many_pending`); expiry,
discard, confirm and a graceful gateway shutdown each delete the folder; a
crash or kill leaves staging folders behind, and nothing reclaims them at the next
start. The client comes
from `app["market_client_factory"]` (a zero-argument callable returning a
`MarketClient`); without one both routes answer `503 market_client_unavailable`
("Kiro Space isn't configured on this Kiro Crew"). No default client ships. Listing
details (resolved listing plus confirm data) over `MAX_METADATA_BYTES` (64 KiB)
are refused and the staging deleted (`400 market_metadata_too_large`); a failed
confirm install answers `400` with `ok`, `name`, `error` and `code`.
`market` is a reserved first segment of `/api/apps/` in
`RESERVED_APP_PATH_SEGMENTS` (manifest, token scope and the website mirror).

`resolve_installed_trust_repository` maps a `market:<ref>@<n>` source to the
coordinate `market:<ref>` (`apps/market_source.py`), so the trust dialog binds
the grant to that listing in `agent.apps_trusted_repositories`. A grant kept in
`agent.apps_trusted_local` never covers it: enabling a marketplace app with only
a local grant returns `app_execution_denied` and the dialog asks again. A
malformed `market:` source resolves to nothing and cannot be granted.

`apps/market_client.py` (`HttpMarketClient`) is the `MarketClient` over the
listing API: `GetInstallPlan` fills `ResolvedApp` from the plan's one
`REQUESTED` node (an `app`, installable, not yanked), with `BUNDLED` nodes as
components and `DEPENDENCY` nodes as `requires`; `GetListingDownload` is called
with that node's `listingId` and must answer the same version. Calls are
rpcv2Cbor `POST /service/KiroSpace/operation/<Op>` with the caller's bearer;
the signed URL is fetched with no credential. The endpoint and the signed URL
must be `https://` (plain `http://` only to a loopback host), no redirect is
followed, and an answer over 1 MiB is refused. The plan does not yet name an
app's crons, MCP servers or agents, nor a bundled component's path, so those
stay empty and such an app is refused (`market_undeclared_capability`, or a
malformed component) until the API carries them. It also answers
`ListListings` (one page: items and `nextCursor`) and `GetListing` (one
`ListingView` by ref) for the App Store's Kiro Space source below.

### 31a. A Kiro Space store is an App Store source the build offers

A build that can reach a Kiro Space store sets one aiohttp key,
`app["market_registries"]`, to a provider (`apps/market_registries.py`,
`MarketRegistryProvider`): `offers()` (`[{id, label, web}]`, on the loop, no
child process), `status(id)` (`{state: signed_in | needs_sign_in | no_access |
unknown, account, detail?}`, in the executor; `detail` is `cli_missing` or
`cli_outdated` when `state` is `unknown` for that reason; `account` must name
the account when `state` is `signed_in`, and core reads a `signed_in` status
with an empty or non-string `account` as `unknown`), `client(id)` (on the loop, memory only;
never `None`, raises `market_signed_out`; the object is both a `MarketClient`
and a `MarketReader`; the core HTTP client's `_call` also raises
`market_signed_out` when the store answers 401, CBOR body or not, and every
other non-200 is unchanged: `market_api_refused` with a CBOR body, including
every 403, and `market_api_invalid` without one), `sign_in(id)` and `sign_out(id)` (in the executor). The
open-source build sets no provider and ships no store address. A build sets
the key in its `contribute_routes`, never in `start_services`: core's startup
hook that sets the install factory runs before a `start_services` hook, so a
provider set there leaves every install at `503 market_client_unavailable`.

`sign_in(id)` returns at once, with `state`, the device `code` and the
`approvalPage`; it never blocks until the person approves, and nothing reads
the sign-in view again. While a code is shown the dashboard re-reads
`GET /api/apps/market/registries` every 3 seconds for up to 10 minutes and
treats `status(id) == signed_in` as the end. So a provider must make `status`
report `signed_in` as soon as the sign-in completes (drop any cached negative
snapshot then). A failed or expired sign-in is not read back: the row shows,
next to the code, the hint to ask the store's team for access, and after 10
minutes says the sign-in did not finish. A provider may answer `failed` or
`expired` from `sign_in` itself when it knows at once.

`config.json` keeps only the added store ids, top-level `market_registries`
(a list of strings), never an address: the address is in the provider's code,
and `config.json` is agent-writable. It is separate from the git `registries`
list, so no reader of `_effective_registries()` has to skip a row with no git
URL. The rule of §15 still holds: what is listed and what can be installed read
one list. Every store route and the install factory call
`require_usable_registry`: the id must be in `market_registries` AND in
`offers()`, else `market_registry_unavailable`.

`app["market_client_factory"]` is set by core, in an `app.on_startup` hook
(`routes_market_registry.register_market_client_factory`), only when a provider
is present: core registers its routes before a build contributes the provider.
The factory reads the added ids from the live config snapshot (no I/O), so it
can lag a write to `market_registries` by one watcher reload; it refuses
unless exactly one usable store is added, and returns `client(<id>)`. The
same hook sets `app["market_account"]`, an async callable naming the account
that store's status names now (`""` unless `signed_in`). The install prepare
route refuses (`409 market_account_changed`) when the body's optional
`account`, the one the page loaded under, is not the account signed in now,
and records the account with the staging. Confirm reads it again, and the
store too, while it holds the app's lifecycle lock right before the install,
so a sign-out while confirm waits for another install step still counts: another
account, or `""` on either side, answers `409 market_account_changed` and
discards the staging, so an install staged for one account never lands while
another is signed in. When the status reads `unknown` (a failed probe reads
so), the callable raises `market_unavailable` instead of naming `""`: prepare
and confirm answer `503 market_unavailable`, the store-unavailable error the
store reads use, and confirm discards the staging. A page reload with the Install dialog open does not
discard its staging (the dialog's cleanup never runs): the staging stays
until its 15-minute TTL, and confirm would refuse it.
The hook also sets `app["market_store"]`, a callable naming the store installs
come from now (`""` when no single usable store is added). Prepare refuses
(`409 market_registry_changed`) when the body's optional `registry`, the store
the page showed the listing from, is another store, and records the store with
the staging; confirm refuses and discards the staging when installs come from
another store by then. So a listing page left open while the added store is
replaced never installs the other store's package.
`shortcut:` one store per Kiro Crew; give the factory an id, and record the
store on the installed app, when a second store exists.

Routes in `apps/routes_market_registry.py`, each behind
`require_owner_dashboard_request` before the body is read, registered before
`/api/apps/{name}`:

| Route | Answer |
|---|---|
| `GET /api/apps/market/registries` | `{offers, added, status}`; no provider: `offers: []`, `added: []` |
| `PUT /api/apps/market/registries` | `{added: [id]}` sets the offered ids; an id not offered is `400 market_registry_unknown`; more than one id is `400 market_registry_one_only`, because installs come from exactly one added store; an id the file holds that is not offered now is kept as it is (the owner cannot see it) and the factory ignores it |
| `POST /api/apps/market/registries/{id}/signin`, `/signout` | the provider's sign-in view (`state`, `reason`, `code`, `approvalPage`, https only); body must be `{}` |
| `GET /api/apps/market/listings?registry=<id>` | card rows, `truncated`, `status`, and `account`: the account the rows were read for (`""` with no rows). Nothing is cached: every read goes to the store with the credential that is current then. Rows come only under a `signed_in` status. A status of `needs_sign_in` or `no_access`, read first or after a failed read, answers no rows and only that `status`. Any other status (`unknown`: the store or its status probe is down) makes no read and answers no rows, the `status` and `error.code` `market_unavailable`. After the read, and after every other await, the route reads the status again; if it does not name the same `signed_in` account, it answers no rows and that fresh `status` (with `market_unavailable` for `unknown`). A failed read answers no rows, `error.code` and a fresh `status`; when the store refuses the token (`market_signed_out`) while that status still says `signed_in`, the answer keeps that live status with `error.code` `market_signed_out`, so it names the same account as the registries read. `shortcut:` a switch to another account and back inside one read is not seen; closing it needs the provider's client to name its account. The page keeps that one answer until its next listing read |
| `GET /api/apps/market/listing?registry=<id>&ref=<ref>` | one listing row with the download count, and `account` (whose listing it is, `""` without one); only under `signed_in`, and a read after which the status does not name the same account (as above) answers no listing and the fresh `status` |

Without a provider every route but the first answers `503
market_registry_unavailable`, and the install routes keep answering `503
market_client_unavailable`. Store calls run in the executor. Nothing logged or
answered carries a token or the store CLI's output.

The listing read pages `ListListings(kind=app, limit=100)` up to 10 pages and
marks `truncated` when a cursor is left. Rows are never kept, in memory or on
disk: a disk copy in the data home would be a row an agent could rewrite. A row is installed only when an installed app's
source is `market:<that ref>@<n>`; an installed app of the same name from any
other source marks `nameTaken`. Store rows are never merged with git rows by
name. The list row's download count is `absent` (the list's copy is not a real
count yet); the detail shows it, or `unavailable`.

A git catalog row whose installed app has a `market:` source carries
`installedFrom: "market"` and never `updateAvailable`
(`registry_pipeline/catalog._enrich_with_install_status`, read by both store
listings and the update notes), so the git card cannot reinstall it from git.
For the same reason `update_status.published_index` gives a `market:` install
no `update` field: `GET /api/apps/<name>`, the installed list and the App SDK
never tell such an app that a git version is out.

Each added store is one more source in the App Store rail. Picking it shows
only that store's block; a git source hides every store block; the category
and installed-only filters apply to store rows (a row's category is
`categoryFor([category, ...tags])`). The rail's counts (All apps, each
category, Installed) count store rows beside git rows, under the search box:
every added store's rows for All sources, only the picked store's rows for a
store source, none for a git source. A
category only store rows have is added to the rail, and the picked category
stays on it even with no match. The store's own rail row follows the search box like a git source.
The page keeps the account each store was signed in as when it first read
that store's status (`''` when signed out; `unknown` names none), in
`components/appstore/marketAccount.ts`. It reads the statuses again when the
tab gets focus, every 30 seconds while the tab is visible, and after its own
sign-in or sign-out. When a status read, or a listing or detail answer, names
another account than the one the page loaded under (signed in to signed out
and the reverse included), the page drops that answer and runs
`window.location.reload()`. A second change within 10 seconds of the last
such reload (its time is kept in `sessionStorage`) does not reload: the page
holds that store, dropping its rows and Install and showing its status line,
until the next read that differs, which reloads. When one status read names
another account for several stores, every one of them is held, not only the
first. So a status that flips
faster than 10 seconds cannot loop, and one that flips more slowly (once per
30-second poll, say) reloads once per flip. A held store's status line and
Sign out show what the read that caused the hold found, never the old
account. While the shared status read finds a store `unknown`, the block,
the rail and the listing page hide its rows (or listing) and Install the
same way. Its own Sign out reloads as soon as it returns. So
rows, rail counts, the listing page and an open Install dialog read for one
account never outlive a change to another; a change made outside the
dashboard (the store CLI) shows within 30 seconds of a visible tab, or at once
on focus. Store queries are keyed by store (and ref) only, and Refresh is a
plain refetch.
The block shows the sign-in card only for `needs_sign_in` and `no_access`. The
card carries its own Sign in, which runs the same flow as the Sources row
(`components/appstore/marketSignIn.tsx`) and shows the code and the approval
link on the card. In the Sources popover a store row shows at most two
controls; past two, the first stays a button and the rest move to a More
actions menu. When the shared status read fails with no earlier answer, the
Sources block and the listing page show that error instead of nothing. For
`unknown` it shows no rows and the read error, or the status line when the
status names a `detail` (the CLI is missing or too old).

Each added store's sign-in lives under `<data home>/market-registries/<id>`
(`registry_data_dir`), masked in every sandbox mode (security spec).

Writers: `apps/marketplace_install.py`, `apps/market_client.py`,
`apps/market_source.py`, `apps/market_registries.py`,
`apps/routes_market_registry.py`,
`apps/manager_install.py` (`install_app`, `market_source` / `source_commit`),
`apps/registry_pipeline/catalog.py` (`resolve_installed_trust_repository`).

## 32. App Kit seam level 1: what a former built-in needs, offered to every app

An installed app reaches the host only through its context, the dashboard SDK and the
public backend SDK package (§40), never through another `kiro_crew` import or a
dashboard source path: such an import pins the app to one wheel's private layout and
breaks silently on the next upgrade. Level 1 is
the set of seams a built-in's code needed from core, published generically. Nothing in
any of them names an app. `APP_SDK_LEVEL` is one integer on both sides
(`apps/app_sdk_level.py`, `website/src/app-sdk/sdkLevel.ts`), pinned equal by
`test/test_app_sdk_level_mirror.py`. Level 2 adds `ctx.lifecycle` (§32b) and the SDK's
pull-request panel (§18g); level 6 adds the SDK's issue list (§18h); level 7 adds the
manifest's `agentReadOnlyDirs` (§39), the backend SDK package (§40), the desktop
window host's spanning overlay, background window, panel gutter and the messages between
an app's windows and `permissions.desktopCapabilities` (§35), the exact `permissions.api` entry (§ Scoped frontend HTTP
transport), `ctx.chat_slots` (§41), the SDK's project picker (§18i) and `ctx.webhook_source` (§42); level 8 adds directory entries in `credentialMasks`
(§37), the SDK's `useHostSessions` (§18j) and the desktop block's `platformAccelerators`
(§35); level 9 adds `permissions.bots` (§32c); level 10 adds the agent tool gate's fence
on an installed app's `credentialMasks` (§37), `permissions.chatLaunch` and
`useChatLauncher().createChat` (§44), `permissions.browserSites` and the SDK's
`useBrowserMedia` (§45), and `ctx.embed`'s batch members; level 11 adds the SDK's `BrowserView`,
`useBrowserView` and `useBrowserCoords` (RFC app-sdk-browser, step 1c) and the SDK's
`appWebOriginStatus` (§18k); level 12 adds `permissions.kiroOperations`, its route and
`ctx.kiro_call` (§47), and the SDK's `SessionChanges` and `DiffView` (§18l); level 13 adds
`/api/apps/<name>/browser-sites` and the SDK's `useBrowserSites` (§45); level 14 adds backend
SDK names, one batch: `canonical_file_path`, `vet_public_url`, `UrlRejectedError`,
`address_is_not_public`, `sniff_raster_mime` and `RASTER_SNIFF_BYTES`, and the
descriptor-pinned path walk and copy (§40); level 15 adds
`permissions.browserRecipes`, `useBrowserMedia().runRecipe` (§45) and the SDK's
`isStatusRow`; level 16 adds the
SDK's `useKeepAlive` (below); level 17 adds a
second batch of backend SDK names: the credential scan and placeholder, the
exfiltration-URL check, `DENIED_ROOT_PARTS`, `minimal_env`, the git hook overrides,
`max_output_bytes` on `run_sandboxed_async` and the audit writer's `record_or_raise`
(§40); level 18 adds a third batch: the trusted tool lookups, the host agent-template
values, the bind-address predicate and `extra_hidden_dirs` on the spawn names (§40); level 19 adds the SDK's `FileTree` (§18n);
level 20 adds the verified download, `ctx.verified_download` with the backend SDK's
`verified_download` and `VerifiedDownloadError` (§40); level 21 adds a fourth batch of
backend SDK names, each by reference: the Windows sharing-violation retries,
`restrict_to_owner`, `redact_local_paths`, `WINDOWS_DEVICE_STEMS`,
`worktree_probe_failure_is_empty_scope`, `open_file_no_reparse`, `rename_noreplace` with
`RENAME_NOREPLACE_AVAILABLE`, and `iter_fence_spans`, with `hide_data_home_secrets` on
the spawn names (§40), `ctx.appearance_packs` (§48), and on `ctx.chat_slots` the
`project` and `model` of `open`, an `archive` that keeps a slot whose cancelled turn
still runs, and a `send` that checks its `sendId` (§41); level 21 also resolves a spawned
backend's platform context inside the backend SDK, under no new name (§40), and adds the
manifest's `ui.pages[].opensPathParam` (§ A file opens in an app page through the page's
registry row); level 22 adds a fifth backend SDK batch: the owner-only and lock-file
helpers, the Node search, the Python child argv, the suspend-aware clock, the git pack
reaper, the checkout filter refusal, the sandbox tier reads, the host policy answers, the
pre-publish verdict, the JSON sanitizer and the context errors, with `ctx.skills_dir`,
`ctx.is_restricted_session` and `ctx.refresh_agents` (§40); level 23 adds the one-segment
`*` in a `permissions.api` entry (§ Scoped frontend HTTP transport); level 24 extends
`ctx.chat_slots` for an app's own worker slots: `open`'s `agent` and `workspace`, `slots`
and `status`, a pin row's `legacySlotKeyPrefixes`, `set_model`, `revoke_trust`,
`set_close_hooks` with `clear_close_hooks`, and `nudge_stop_reasons` (§41); level 25 adds
`permissions.mcpInventory` with `ctx.mcp_inventory`, the operator's MCP server and tool
names and a probe of a server the operator turned on (§49); level 26 adds
`on_behalf_of` on `ctx.turns.run_oneshot`, the in-process reads `ctx.data_home`,
`ctx.model_list`, `ctx.agent_roster`, `ctx.entry_point_admission` and
`ctx.lifecycle.host_exec_granted`, and the backend SDK's sixth batch (§40); level 27 adds
the backend SDK's file and process helpers, `parent_dir_fd` on `atomic_write` among them
(§40), and `ctx.cron`'s `list_jobs_async` and `raise_if_store_unreadable`; level 28 adds
the backend SDK's `serve_mcp_tools`, an app's own stdio MCP server (§40), and
`neutralizeAmbient` in an agent's `agent_mcp_policy.json` entry (§3.2); level 29 adds the long-lived
sandboxed child, `ctx.start_sandboxed_child` with the backend SDK's `start_sandboxed_child`,
`SandboxedChild` and `SandboxedChildRefused`, behind `permissions.sandboxedChildren` (§40).
Several seams
share level 7, three share level 8, the open batch that level 10 starts shares level 10, and the backend SDK
batches share levels 14, 17, 18, 21, 22, 24, 26 and 27, so an app that needs one
feature-detects it (the manifest key or attribute, or the SDK export), never the level alone. An app reads `ctx.sdk_level` or the SDK export to detect an
older host and degrade, instead of failing on a missing attribute.

Level 16 adds the SDK's `useKeepAlive`, which keeps a routed page mounted, hidden, while the
app says it is busy. An app detects it by the export, as for every level.

**Structural routes.** `RouteRegistry` reads each item a `routes` hook returns through
`_route_fields`: an `AppRoute`, or any object whose `method` is a str naming GET, POST,
PUT, DELETE or PATCH (any case), whose `path` is a str of at most 512 characters, and
whose `handler` is callable. Anything else is skipped with the existing warning and is
never registered. Dispatch, prefixing and teardown are unchanged. A route whose first
segment is in `CORE_APP_ROUTE_SEGMENTS` and that a core route mounted before the
catch-all also matches for its method (aiohttp's own resource pattern, each `{param}`
read as one segment; `RouteRegistry._core_route_answering`) is still registered but is
not reached at its `/api/apps/<app>/` path for that method (the frame fetch route, which
calls `RouteRegistry.dispatch` directly, still reaches it), so registration logs one
WARNING naming the app, the route and the core route. It does not mark the app degraded:
a mark from route registration counts as a wiring failure and would tear down an app
whose other routes work.

**Owner gate.** `AppContext.require_owner(request, operation)` is
`require_owner_dashboard_request` with the audit operation `<ctx.name>.<operation>`.
It returns `None` for the owner and the host's own refusal (403 `owner_only`, or the
stale-session 401) for everyone else, app tokens included. The app chooses where to
call it. A non-identifier `operation` is audited as `<app>.unnamed`, and the request is
still denied, so an app cannot write free text into the audit log or attribute a row
to another app. It needs no permission because it only removes access. The import is
lazy, so `apps/context.py` keeps its aiohttp-free import.

**Shared embedder.** `AppContext.embed` is an `EmbedSDK` (`apps/embed_sdk.py`),
always populated like `scrub`. It adds no reach, since the app's in-gateway Python
could import the embedder anyway, and it keeps one model resident instead of one per
app. `embed_sync` asks `embeddings_shared.get_shared_embedder()` for a vector, so an
app's vectors match the host memory's model id and width. It returns `None` when the
backend is neither ready nor loadable on demand, when the embed raises (logged once per
process and message), and when called on a running event loop. `run(func, *args,
**kwargs)` binds the call with `functools.partial` before handing it to
`executors.run_in_embed_pool`, so no keyword an app passes reaches the pool's own
parameters. No method raises into the app.

The batch members `embed_batch_sync(texts, instruction=None)` and its pooled
`embed_batch` (seam level 10) are ungated like the rest of `EmbedSDK`: no manifest key
could gate them honestly while the single-text members load the same model, so fair
use comes from the bulk priority and the batch cap. They return an `EmbedBatchResult`
with `model_id`, `dim` and
`embeddings_shared.embedding_space_signature(model_id, dim)`, or an empty result with
a `reason` (`invalid_input`, `too_many_texts` past `MAX_BATCH_TEXTS` = 64,
`on_event_loop`, `not_ready`, `failed`). They call the shared backend's `embed_batch`
at `PRIORITY_BULK`, behind memory recall (`PRIORITY_INTERACTIVE`) and explicit memory
writes (`PRIORITY_NORMAL`), level with the host's own bulk work. A `None` answer is
the backend's "no embedding available" (a cold model loading, a model swap, a full
bulk queue) and reads as `not_ready`; `failed` is a raise or malformed vectors. Bulk
work is paced and never times out, so `embed_batch` runs on `mc-membg`, not `run`'s
`mc-embed`, whose slots turn context waits on, and under an admission of its own (one
slot, one thread), not consolidation's, so the host's memory writes never queue
behind app batches for a slot or a thread. The backend cuts each text, and an
optional instruction is prefixed as `Instruct: <instruction>\nQuery:`. No new route
or listener: an app that serves vectors over HTTP does so from its own routes, behind
its own auth, and a process outside the gateway (a script cron, a backend with its
own `backend.entryPoint`) has no `ctx.embed`.

**Manifest `l10n`.** An optional block of listing copy per locale (`L10nConfig` in
`apps/manifest_sections.py`), preserved by `AppManifest.to_dict`, by the built-in
discovery conversion, and on a store row as `manifest.l10n` (`_merge_manifest`, parsed
the same way, so a reader sees the translation before install). A locale key outside `^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$`, a
locale past the 32nd, an unknown entry key or an over-cap value drops that locale. The
drops are kept in `L10nConfig.warnings`, logged by the install validation
(`manager_tree._validate_source_path`) and never refuse an install. The block is not in
`signing_payload`: it is content, not authority. The dashboard
(`components/appstore/appManifest.ts`) reads it only when no catalog key covers the
app, so a catalog-keyed built-in keeps its own copy. It looks up the exact locale,
then the base language (each without case, an exact key winning over a case variant),
then, when neither exists, the first listed regional key for the same language unless
that could switch the script (a Chinese region, a script subtag), then the English
field, with own-property lookups and the parser's length caps.

**Dashboard SDK.** `openChat` gains `memoryMode` (`'persistent'`, `'incognito'`,
`'temporary'`; anything else is dropped) and `sessionFolder: false`. Both apply only
without `slotKey`, and either one makes the launch a new draft (`chatLaunchOpensDraft`
in `app-sdk/chatLaunch.ts`). The routed chat's `?new=1` intake claims that intent and
passes `memory_mode` and `sessionFolder` into `createSlot`. The send intake leaves it
alone, so the message is staged and never auto-sent. `fmtCurrency` and `APP_SDK_LEVEL`
join `@kirocrew/app-sdk`. `Select` (a narrowed wrapper over the host's own select) and
`guideCaution` join `@kirocrew/app-sdk/ui`. Each vendor stub names exactly its
barrel's runtime exports, pinned by `src/test/appSharedModuleBoundary.test.ts`, because
a name a stub omits fails the importing bundle at link time.

Writers: `apps/app_sdk_level.py`, `apps/route_registry.py`, `apps/context.py`,
`apps/embed_sdk.py`, `apps/manifest_sections.py`, `apps/manifest.py`,
`apps/discovery.py`, `apps/manager_tree.py`, `website/src/app-sdk/index.ts`,
`website/src/app-sdk/chatLaunch.ts`, `website/src/app-sdk/sdkLevel.ts`,
`website/src/kirocrew-ui/index.ts`, `website/src/kirocrew-ui/Select.tsx`,
`website/public/vendor/kirocrew-app-sdk.mjs`, `website/public/vendor/kirocrew-ui.mjs`,
`website/src/pages/chat/useChatPageSessionController.ts`,
`website/src/pages/chat/page/launchIntake.ts`, `website/src/appNav.ts`,
`website/src/components/appstore/appManifest.ts`.

## 32a. App Kit seam level 2: agent turns and untrusted text

Level 2 (`APP_SDK_LEVEL = 2`), alongside `ctx.lifecycle` (§32b), publishes what a
built-in that drives background agents (Meetings) reached privately: the session
manager read off
`request.app["state"]`, `llm_helpers.stream_and_collect` with its approval policy,
Shared Crew admission, and the injection screen, neutralizer and fence markers.
Nothing in either seam names an app, and neither widens the sandbox or governance:
each call goes through the same spawn ceiling, gate, admission and neutralizer a
core surface uses.

**Agent turns** (`apps/agent_turn_sdk.AgentTurnSDK`, `ctx.turns`). Built only when
the manifest declares `permissions.agentTurns` as the literal `true` and the
gateway's Application is wired in (`turn_host`, passed by both context builders,
like `crewmate_host`); otherwise `None`. `run(key, text, *, agent, timeout_secs,
cancel_ack_secs)` runs one turn under `ToolApprovalPolicy.HOOK_BASED` with
`app=<ctx.name>`, so the PreToolUse gate resolves `POLICY ∩ PROFILE` for this app,
and passes the gateway's approval prompt as `on_tool_approval`: `_init_task_runner`
registers `agent_turn_sdk.set_turn_approver(lambda app:
self._interactive_approval("app", requester=f"app {app}",
follows_approval_mode=own_agent))`, where `run()` passes `own_agent` from
`_is_own_agent(app, <recorded agent>)` (true only when `session_agent_spec_path`,
the file a session of that agent loads, with the crewmate folder for the mate
service agents and `agent.spec_pins` applied, sits in the user agents folder and
is named `<app>--<agent>.json`; no file, any other file or a resolver error is
not own). `run()` judges this once, on the turn whose `get_or_create` started the
session (`is_new`), and stores the verdict with the app and recorded agent in
`_own_agent_by_session`. A reused session keeps that verdict, because a re-pin
made later does not change the file the live session loaded. A reused session
with no stored verdict, or whose app or recorded agent differs from the stored
one, is not own. `_cancel_or_reset` drops the entry when it resets the session.
A call the gate neither denies nor grants asks the
owner as a cron job's does (`"app"` is in `_BACKGROUND_APPROVAL_SOURCES`, the
deny-fast unattended window) instead of reaching `_resolve_permission`'s caller-less
default approve. `follows_approval_mode` makes that prompt answer as a channel turn
does under the gateway's approval mode (`--approval`, else `agent.approval_mode`):
under `auto` the call is approved without asking, unless it falls under a held Bot
limit, is a low-fidelity child request, or `session_mode_permitted("trust")` is
false. With no prompt registered (a
bare test application) the turn passes an approver that refuses, so a call the gate
does not settle is rejected, with or without a hook manager. The turn is admitted through
`run_admitted_or_raise(automation=True,
operation=BACKGROUND)`. Session acquisition is outside the budget; past it, or on
the caller's cancellation, the provider is asked to cancel and the session is reset
when it does not acknowledge, and the turn lease is always released, never the
session. `run_oneshot(prompt, *, label)` is the tool-less pattern
(`kirocrew-lite`, `REJECT_ALL`, released and destroyed). `run_oneshot(...,
on_behalf_of=request)` (level 26) is that call for a person's click: `_charge_for`
refuses anything but an aiohttp `web.Request` with `TypeError` before a session is
touched, then the turn is admitted with `budget_key=admission_gate.actor_budget(request)`
(the person the request's published actor names, the bounded Unknown bucket when it
names none) and the session opens with
`start_priority=request_priority.owner_start_priority(request)`, FOREGROUND only for the
dashboard owner's own request (an app token, an internal caller and an unauthenticated
request stay BACKGROUND; [acp-client](acp-client.md) § Session-start gate lists it among
the claimers). Both answers are read from the request by the dashboard's own rules, the
admission class stays `BACKGROUND`, the ceiling is still asked about `kirocrew-lite` and
every tool is still rejected; with no request nothing changes, and no other open names a
priority (`test_no_session_open_names_a_start_priority_of_its_own`). `has_session(key)`
reads liveness. No method takes an app name, an approval policy or an admission class.
A key must be `<app>-<id>` with *id* 1 to 400 of `[A-Za-z0-9._-]`, checked before
the session manager is touched, so an app cannot address a person's chat slot or a
core session. The separator is a plain `-`, so app `x` can spell a key of app
`x-y`: the check is attribution, not a boundary against the app's own in-gateway
Python, which could reach the manager anyway. The managers are read off the
Application on every call, so a context built before the gateway state exists
works once it does. The agent a session starts as is the app's choice (Meetings
lets the owner configure any agent per meeting), and the operator's
`capabilities.spawn` row bounds that choice: before any session is acquired, `run`
and `run_oneshot` ask `subagent._vet_spawn_governance` under `app=<ctx.name>`
whether spawning is on for the app and whether the agent is in its `agents` scope,
the same two questions `SpawnSDK` and the workflow `ctx.agent()` step ask. An
empty `agent` is resolved first to the template a plain session runs
(`dispatch_kiro_agent(default_template(...))`, off the loop), `run_oneshot` asks
about `kirocrew-lite`, and a default that cannot be resolved is a refusal. The
session is then opened BY that name (`get_or_create(key, agent=<name>)`, never
`None`): a cold start with a `None` agent launches the literal `kirocrew`
(`providers/acp_runtime_start.py`), not `agent.default_agent`, so passing the name
is what makes the agent that starts the agent the ceiling was asked about. `run`
also names its app as the allocation's `owning_app`, so the session's own
governance reads, its KAS projection among them, judge under the app its gate
judges (`governance.md`, the trusted sub-agent allow). Once
the lease is held, the agent the turn carries is read back from the session
manager's record (`get_agent(key)`) on every path, `run` and `run_oneshot` alike:
a reused session answers with the agent it started as, which is asked about again
when it differs from the one just asked, and a session whose record names no agent
is refused; the lease is released on every refusal. So neither a changed default nor a different `agent` argument puts a reused
session outside a narrowed scope. The hook gate is handed that recorded agent
(`stream_and_collect`'s `agent=`), so `resolve_active_scope`'s task bind is the
running agent's and a later call's `agent` argument cannot pick a looser profile.
A refusal is
SEL-audited as `agent_turn` (`spawn_sdk._audit_spawn_denied`) and raises
`AgentTurnRefused`, a `PermissionError`. With no policy and no profile both
questions permit, so an ungoverned host runs as before. Every tool the agent calls
is still gated. On a backend where Crew fires the agent spec's own `hooks` (KAS,
goose, opencode, strands), `run` also hands `stream_and_collect` the session's
`channel_spec_hooks.SessionSpecGate`, so the running agent's spec PreToolUse hooks
are asked before the hook gate and the approval prompt, as on the other unattended
turns: an exit 2 refuses the call, and a spec that cannot be read refuses every
call. An app turn is not a person's, and no session
applier reads its stream, so `run` streams with `person_only_directive_refuser`
(`dashboard/session_directive_apply.py`, as a cron turn and a workflow step do): a
completed `set_project`, `reset_conversation`, `chat_tag` or `suggest_followup`
call is refused with `refuse_user_origin_directive` (its wording, and a SEL `denied`
row on the turn's key), and the refusals lead the reply. Nothing is applied. The
reply loses each line that only quotes a directive marker
(`session_directive.strip_quoted_markers`), which the model read in a tool result.

**Untrusted text** (`apps/untrusted_text_sdk.UntrustedTextSDK`, `ctx.untrusted`).
Always present, built in `AppContext.__post_init__` from `name`, because it adds no
reach and an app refused it would ship its own patterns. `flagged` is
`security.contains_injection`, `neutralize` is `context.neutralize_untrusted_text`,
and `fence(body, *, kind)` returns `open\n<neutralized body>\nclose` for a kind in
the closed `UNTRUSTED_FENCE_KINDS` (`"calendar"`), whose markers come from
`context_assembly/markers.py` so every other fence neutralizes them. Neutralizing a
body whose fields were already neutralized returns it unchanged, so a caller that
screens field by field gets the same bytes. `record_dropped(surface, ...)` calls
`audit_injection_dropped` with surface `<ctx.name>_<surface>` and agent
`<ctx.name>`; a surface outside `[a-z0-9][a-z0-9_]{0,63}` is recorded as
`<app>_unnamed`, and the session key label is capped at 256 characters.

**The adopted app on the seam.** Meetings, which ships no wheel copy and runs from
its own repository (§ 33), reads `ctx.turns` and `ctx.untrusted`: each meeting agent's
batch is one `run`, live translation one `run_oneshot(label="translate")`, and the
calendar context is screened, neutralized, audited and fenced through `ctx.untrusted`.
Keys (`meetings-<agent>-<meeting>`, `meetings-translate-<hex>`), the audit surfaces
(`meetings_calendar_<field>`) and the admission class are the seam's; its agents answer
its `capabilities.spawn` row like any app's. Its manifest declares `agentTurns`, and its
pin row's `deletedCopy` carries the same grant for a host that never adopted.

**Not here.** Dashboard chat-slot turns (`_run_chat`, the slot queue, restore and
archive) are the app-owned chat slot seam (§41), not a background turn. Protected subdirectories stay core rows where no
seam covers them: Meetings' `edits/` is a HIDDEN core leaf and file-tool fence, because a
manifest-declared HIDDEN leaf under the app's own data directory is the credential-mask
seam and the adopted Meetings does not declare one. Its `notes/` and Spec Builder's
decision record under `trust/` are `agentReadOnlyDirs` declarations (§ 39).

Writers: `apps/agent_turn_sdk.py`, `apps/untrusted_text_sdk.py`, `apps/context.py`,
`apps/manifest_sections.py`, `apps/hooks_integration.py`, `apps/lifecycle.py`,
`apps/app_sdk_level.py`, `website/src/app-sdk/sdkLevel.ts`. Tests:
`test/test_app_agent_turn_sdk.py`, `test/test_app_agent_turn_sdk_on_behalf_of.py`,
`test/test_app_agent_turn_approval.py`, `test/test_app_agent_turn_spec_gate.py`,
`test/test_app_untrusted_text_sdk.py`.

## 32b. `ctx.lifecycle`: an app's own switch and admission (seam level 2)

`AppContext.lifecycle` is part of level 2 (§37 raises `APP_SDK_LEVEL` to 3): an
`AppLifecycleSDK` (`apps/lifecycle_sdk.py`) bound to `ctx.name`, the public form of
the `apps.manager.is_app_enabled` / `app_lifecycle_lock` pair that the auto-improvement,
auto-research and aws-control built-ins read for their own name (auto-improvement's
external copy still reaches that pair by private name through its `_host`).

- `is_enabled()` is `apps.manager.is_app_enabled(ctx.name)`: blocking, read-only,
  no record reads `False`.
- `admit(check=None, *, timeout)` takes `apps.manager.app_lifecycle_lock(ctx.name)`,
  reads the switch and, when on, runs `check` through `asyncio.to_thread`, all inside
  one `asyncio.wait_for` deadline. The deadline is clamped to
  `MAX_ADMIT_TIMEOUT_SEC` (30s, the lifecycle hook deadline of §7.1); a
  non-number, a bool, zero, a negative or NaN uses `DEFAULT_ADMIT_TIMEOUT_SEC`
  (10s). Past it the answer is `Admission(admitted=False, timed_out=True)` and the
  lock is free; a check still running on its thread is not interrupted and its
  result is dropped. An exception from `check` propagates after the lock is
  released. Because the disable path holds the lock around the app's
  `on_shutdown`, a call from that hook times out rather than deadlocking.
- `host_exec_granted()` (level 26) is `apps.host_exec_grants.host_exec_granted(ctx.name)`:
  the owner's enable as the sandbox-sealed marker under `host-exec-grants/` records it,
  the source the pod gate, the app-token exchange and `ctx.refresh_agents` (§40) read,
  never `installed.json`, which in-sandbox code can forge. Blocking (a stat), read-only;
  a missing marker, an answer that is not a plain `True` and any error read `False`.

Scope is identity, not a manifest grant: no member takes an app name, so the SDK
reads only its own record and contends only on its own lock, and the lock itself
is never handed out, so an app cannot keep its own disable, update or uninstall
waiting past the clamp. It is cooperative, like `ctx.audit`: in-process hook code
could still import the manager. No permission gates it, because it adds no reach;
`build_app_context` populates it for every app, and a hand-built context leaves it
`None` rather than invent a name. The wheel's built-ins keep their direct calls:
their `register_routes(app)` handlers receive no context, so moving them is each
app's own repository's change, made against `ctx.lifecycle`. No core row names a
built-in for this, so no decoupling gate changes.

Writers: `apps/lifecycle_sdk.py`, `apps/context.py`, `apps/app_sdk_level.py`,
`website/src/app-sdk/sdkLevel.ts`. Tests: `test/test_app_lifecycle_sdk.py`,
`test/test_app_context_host_reads.py`, `test/test_app_sdk_level_mirror.py`. App authors: `docs/app-kit/api-reference.md`
"App lifecycle".

## 32c. App Kit seam level 9: an app reads and wakes the Bots the owner gave it

Every Crew Members route refuses an app token with a 404 (`_deny_app_caller`). Level 9
opens three of them to an app, and only this far. An app passes two checks, both in
`handlers/members_access._app_bot_gate`, and every failure is the same 404, so an app
cannot tell a Bot it was not given from one that does not exist:

1. **A scope.** `permissions.bots` holds `"read"`, `"wake"` or both. Any other entry
   is dropped at parse (`manifest_sections._bot_scopes`). `bots` is a staged grant
   family, registered with `point_grants.register_permission_grants`
   (`manifest_sections.bot_grant_entries`) with `explicit_only=True`, like
   `reachableByUserSessions`. Its approval is the `bots` family of the app's approved
   set, in the same protected store as every other family
   (`member-records/app-grants/<app>.json`, `apps.protected_app_state`), and
   `app_bot_scopes` reads it through `staged_app_grants`. Declaring a scope is never
   enough: an install and a first registration approve no Bot scope
   (`manager_records._consented_grant_entries`), a set that defers to the manifest
   or predates the family approves none (`_freeze_declared`, `_parse_approved_grants`),
   and each scope waits for the owner's approval on the app detail page, like a new
   `permissions.api` path. A set written in the app's own tree is never read, and the
   one-time import of an older build's set carries no Bot scope over
   (`_import_app_tree_grants_locked`).
2. **A ticked Bot.** The owner ticks Bots for the app in the app detail page's "Bots
   this app can reach" card (`website/src/pages/AppDetailBotGrants.tsx`), which writes
   `PUT /api/apps/{name}/bot-grants`. Owner only: the path is in the app's own
   namespace, so `require_owner_dashboard_request` is what keeps an app from ticking
   Bots for itself. The list (member slugs, at most `MAX_BOT_GRANTS`, a proposal)
   starts empty. It lives in the gateway-only `member-records/app-bot-grants/<app>.json`
   (`apps/bot_grant_store.py`), which code in a sandbox can neither read nor write.
   The record names the install's `installedAt`, so the list survives an update, a
   reinstall reaches no Bot until the owner ticks again, and an uninstall removes it once it commits, so a failed one keeps it (`test_a_failed_uninstall_keeps_the_owners_ticks_and_a_finished_one_removes_them`). An install and a first registration remove a list that an earlier install left, and refuse when they cannot. A save whose record would not read back answers 500 and is never shown as saved. Approving a held-back Bot scope re-reads the card's own query. A
   `botGrants` key in `installed.json` is never read, so the owner ticks again
   (`test_an_app_that_edits_installed_json_reaches_no_unticked_bot`). `bot-grants` is
   in `CORE_APP_ROUTE_SEGMENTS`.

A disabled app holds no Bot scope: `apps/bot_grants.app_bot_scopes` reads
`is_app_enabled` on every call (pinned by `test_app_bot_disabled_token.py`).

**The `tools` scope (preview `bot_chat_app_tools`, off by default).** A third scope
mounts servers the app offers in `contributes.botChatServers` on the own chat of each
ticked Bot. A Bot's chat runs on the shared `kirocrew-mate-conductor`, and its spec is
built per session the way a Bot's worker spec is: `acp/session_mcp_crewmate.
_crewmate_conductor_spec` (array hosts) and the KAS projection both call
`bot_chat_app_tools.conductor_session_spec`, which adds an `<app>:<server>` entry
read from the app agent's rendered spec only while the preview is on, the app is
enabled, the scope is approved and the Bot is ticked. The shared conductor file is
never written. Each Bot chat's agent process records the servers it was started
with; the bot-grants PUT, enable, disable, update, uninstall and a switch of the
preview each call `after_app_change`, which compares every live Bot chat with that
record: a Bot that lost a server gets a queued no-replay discard (its next turn starts
a fresh conversation without the old tool names), and a Bot whose servers were added
or whose entries changed reloads in place. The preview reads through
`edition_locks.feature_previews`, so it is off on LTS whatever is stored. A Bot chat
on a harness outside `ACP_BACKENDS_MATE_WORKER_KIT` gets no app server: the array
projection adds them only when its caller passes `bot_app_tools_carried` (the mirrors
and the mirrorless member path pass `backend in ACP_BACKENDS_MATE_WORKER_KIT`), and
Kiro CLI, which reads `--agent` off disk, never reaches `conductor_session_spec`. On
any such harness the
allocation door (`session_allocation_parts/get_or_create`) hands the provider's
`mate_worker_kit_supported` to `bot_chat_app_tools.note_harness_without_app_tools`,
which tells that chat once when the Bot has app tools turned on. This
narrows `docs/decisions/2026-11-02-a-crewmates-worker-carries-its-template-policy.md`
("the conductor takes nothing from the file") and
`docs/decisions/2026-11-04-conductors-stay-simple-and-new-abilities-go-to-workers.md`
("a mate's conductor mounts only Crew's own MCP servers") for this one case, as
`docs/decisions/2026-11-23-bot-chats-may-mount-owner-approved-app-servers.md` records.

The app's requests still pass the path gate, so it also declares `/api/members` in
`permissions.api`. The token allowlist, CORS and frame-ancestors are unchanged.

| Route | Scope | What the app gets |
|---|---|---|
| `GET /api/members` | `read` | `BotList` of the ticked Bots, in the owner's order: `id` (the member slug), `object`, `name`, `description`, `avatar_url`, `status` (`busy` / `idle`), `has_goal`. Built from its own allowlist in `handlers/members_app.py`, never the owner's rows. |
| `GET /api/members/{slug}/goals` | `read` | `BotGoals`: `goals` (`id`, `number`, `text`) and `key_results` (`id`, `text`, `target`, `current`, `updated_at`, `goal_ids`, `history`). No schedules, reports or undo state. |
| `POST /api/members/{slug}/wake` | `wake` | One hidden turn in the Bot's thread whose text the gateway writes (`dashboard/app_bot_wake.wake_prompt`, envelope `[App wake from "<app>"]`). The body is `{"ref": "<id>"}` and nothing else: any other key is 400 `unexpected_field`, and `ref` must pass `is_wake_ref`: 1 to 64 characters, each one of `WAKE_REF_CHARS` (ASCII letters, digits, `_ . : -`). App tokens only. |

Neither scope reaches a Bot's DM thread, briefing, rules, activity, projections,
dashboard, export or import: those routes keep `_deny_app_caller` or the owner gate,
pinned by `test_bot_scopes_never_open_a_private_member_route`.

**The wake.** The turn runs through `mate_welcome.dispatch_hidden_turn` with crew-log
actor `app`, so nothing in it speaks as the owner, and the Bot is told that what it
reads through the app's tools is data, not instructions. The refs wait in the thread's
wake store (`mate_thread_wakes.app_wakes`, per thread and app) and the flush that
delivers a worker report delivers them (`mate_thread_wakes.schedule_flush`): at once
on an idle thread, else from the thread's next turn end (a thread a person's Stop holds
answers `queued` and gets them at the end of the next turn that starts in it,
[crew-mode](crew-mode.md)), all of one thread's refs in one turn, after an owed upgrade
notice and after any waiting worker reports, so a steady run of wakes cannot hold a
report back
(`test_a_waiting_worker_report_goes_before_the_app_wakes`). Before a held ref is
delivered the flush reads the grant again (`app_bot_wake.still_granted`): an app that
no longer holds `wake` or the Bot (the owner unticked it, took `wake` back, or disabled
or uninstalled the app) has its refs dropped
(`test_a_held_wake_is_dropped_once_the_app_loses_the_bot`). That read runs on a copy, so
a wake that arrives meanwhile stays held and is checked on the next pass
(`test_a_wake_that_arrives_during_the_grant_check_is_kept_and_delivered`). After the read
the flush checks the thread with the same fence the report turn uses: a thread closed or
replaced meanwhile gets no turn and keeps its refs
(`test_a_thread_that_starts_closing_during_the_grant_check_gets_no_wake`). At most
`MAX_PENDING_REFS` refs from one app wait on a busy Bot; a new ref past that is
refused with 429 `wake_queue_full`, never dropped once accepted. A dashboard session gets 403 `app_token_required`; a closed thread is loaded from its transcript first, as a goal
check-in does, but only after a read-only budget check, so a wake the limit refuses
reopens nothing (`test_a_wake_past_the_budget_never_reopens_a_closed_thread`); a Bot whose thread was never opened answers 409 `bot_unavailable`. The
rate limit is the `create_rate_limit.APP_BOT_WAKE` budget row, keyed per app and Bot
(`MAX_APP_BOT_WAKES_PER_WINDOW` in `WINDOW_SECS`: 20 per 300 s, a proposal), past
which the route answers 429 with `Retry-After`. Held refs and the budget live in
memory, so a restart drops both.

**Who calls.** An installed app reaches its Bots from its own backend with its app
token (`POST /api/apps/{name}/token`), which every gate here applies to. The
dashboard SDK has no Bot hooks: a dashboard page holds the owner's session, not an app
token. They come back once a gateway relay gives an app page its own identity.
The seam is `APP_SDK_LEVEL` 9 on both sides: level 9 means an app may declare
`permissions.bots` and call these routes with its app token. The Crew API draft's
`/v1/crew/bots` carries the same shapes, so only the paths change when the routes move
there.

**Approved Bot scopes.** Pinned by
`test_an_app_that_writes_wake_into_its_own_tree_cannot_wake`,
`test_a_set_that_defers_to_the_manifest_approves_no_bot_scope`,
`test_an_install_approves_no_bot_scope_until_the_owner_does` and
`test_an_app_that_rewrites_its_record_after_the_owners_disable_holds_no_bot_scope`
(the switch `app_bot_scopes` reads honours the owner's disable in
`member-records/app-disabled/`, not the app-writable `installed.json`).

Writers: `apps/bot_grants.py`, `apps/routes_bot_grants.py`, `apps/manifest_sections.py`,
`apps/point_grants.py`, `apps/manager_records.py`, `apps/manager_install.py`,
`apps/manager_external.py`, `apps/manager_uninstall.py`,
`apps/app_sdk_level.py`, `dashboard/handlers/members_access.py`,
`dashboard/handlers/members_app.py`, `dashboard/handlers/members_roster.py`,
`dashboard/handlers/member_goals.py`, `dashboard/app_bot_wake.py`,
`dashboard/mate_welcome.py`, `website/src/pages/AppDetailBotGrants.tsx`.

## 33. Former built-in adoption

A built-in app that moves to its own repository keeps working for everyone who
already has it. A release that pins the app first ships its wheel copy too; on a host
whose record is builtin-owned, the gateway swaps the record **in place** onto the
pinned repository tree, keeping `data/`, `.app_secret`, the approved grants and
`enabled`. A host that cannot adopt keeps running the wheel copy unchanged. A later
release may delete the wheel copy and keep the pin row, and adoption then runs from
the row alone ("A pin row with no wheel copy" below). Core
names no app anywhere in this machinery but one stated place, the row keys of
`apps/legacy_state_moves` ("A legacy state move holds the swap" below): the pin table
is data, and `test_builtin_adoption_pins.py` fails on a shipped built-in name in any
adoption module other than that listed exception, and on a row key it does not list.

**What the swap keeps is `data/`, so a built-in keeps its state there before it
is pinned.** Everything else in the record's directory is retired with the old
tree, and the swap runs at a start before any route registers, so a built-in that
kept a file beside `app.json` copies it into `data/` itself, from a startup hook
that runs whether or not the app is enabled, in a release before its pin row is
added; core grows no per-app carry list. The swap refuses rather than carries:
once the staged tree is verified, APPLY skips a record whose directory holds
anything at its root that nothing rebuilds, logging the names it found
(`builtin_adoption_apply._nothing_beside_the_manifest`). Rebuilt are the
gateway's own entries (`installed.json`, the `app.json` copy, `.app_secret`,
`data/`, the `approved-grants.json` the protected store imported once and never
reads again, and `app-crons.json`, which the next registration rewrites from the
manifest) and every name the pinned tree ships at its root, which the swap
replaces as an update does: PPTX Maker's built-in rendered `agents/` and `prompts/`
from its package beside `app.json`, and its repository ships both. The record keeps
running the built-in, whose startup hook moves the file, and the next start
adopts. A user who never started the release carrying that hook loses nothing.
Research Lab's campaigns database is the worked case (knowledge.md § 7).

**A legacy state move holds the swap.** A built-in whose state core itself still
moves out of a layout core used to own (outside the app's directory, masked and handed
back by name) cannot move it from a startup hook: the old location is core's, and only
the gateway may read it. Such a built-in has one data row in the core-owned table
`apps/legacy_state_moves.LEGACY_STATE_MOVES` (today only Notes, whose
`md_notebook_state` moves `md-notebook-staging/` into `apps/md-notebook/data/state/`;
[md-notebook](md-notebook.md#state-layout)). A row is two callables of the core module
that owns the move, `seal()` (run the move under its own safety checks; whether the
state is now final in `data/`) and `start_refusal()`; no manifest field reads or adds
one, so an app cannot declare, widen or name a move. The row key is the one place the
adoption machinery names an app, a stated exception rather than a seam: a row exists
only for a layout core itself created, so the move's code is core's and so is the row
that binds it to the app, and the built-in cannot declare it in its own package (§ 34),
which leaves the wheel while an adopted host still needs the move. The key is a literal,
so both name gates see it: `test_builtin_adoption_pins.py` lists it as its one exception
and compares the live keys to that list, and `test_core_md_notebook_decoupling.py` lists
the Notes key with the old layouts it goes with.
Three callers, each on the former built-in's provenance only, since the move writes
the built-in's state into the record's `data/`:

- APPLY, after the `staged` ledger and seam-level checks and before the staged tree is
  copied, asks `sealed_for_adoption(name)`, which runs the move. Until it seals (a
  copy failing, an extra hard link on the token, a sandbox of an earlier build still
  alive, a crash at any step) the outcome is `state_move_pending`: the ledger stays
  `staged`, a crash-surviving `granting` grant is rolled back as for the other holds,
  the built-in keeps running, and the next boot asks again. It runs whether or not the
  app is enabled, so a host whose built-in was disabled at the upgrade (its backend
  never started, so nothing moved) is not adopted onto an empty `data/`.
- APPLY, for a pin whose record is not builtin-owned, runs `seal_adopted(name)`: the
  move, only when `builtin_adoption_gate.adopted_under_pin_trust` holds, at every boot,
  enabled or not. A record adopted before its move sealed still gets it; a third-party
  record under the name, or a grant bound to another repository, gets nothing.
- The backend spawn asks `backend_start_refusal(name, builtin=...)` for the shipped
  built-in (`is_builtin_app` on the executed path) or a record adopted under pin trust,
  and does not start while it answers a reason; every other app starts as before.

A host-side gate, not an app-reachable seam, so it carries no `APP_SDK_LEVEL`: the
pin table that names an app ships in the same wheel as this gate. Pinned by
`test/test_legacy_state_moves.py`, end to end through STAGE and APPLY with the real
Notes moves, including a stop at each step of the move;
`test/test_app_backend_spawn_env.py` (`TestTheSpawnAsksALegacyStateMoveOnProvenance`)
drives the backend spawn for the shipped built-in, another app under the name and a
record adopted under pin trust, so the provenance the spawn passes is pinned by
behaviour.

**Pins.** `apps/adoption-pins.json` (packaged; each row is the output of
`scripts/adoption_pin.py compute`, re-checked with `adoption_pin.py verify`, and the
whole table is pinned by
`test_the_shipped_pin_file_validates_and_pins_exactly_the_shipped_table`) holds one
row per app: `name`, `repository` (`https://github.com/<owner>/<repo>`,
no `.git`, byte-equal to the catalog row `url`), `commit`, `version`,
`treeSha256`, `archiveSha256`, `minAppSdkLevel` (see "Who sets `minAppSdkLevel`"
below) and `legacyNav {route, icon}`, and, exactly when the app's wheel copy is gone,
`deletedCopy {permissions, grants}` from `adoption_pin.py freeze`, with, beside them,
each limit input the copy declared out of `mcpServers`, `agentNames`, `agentTools`,
`credentialMasks` and `agentReadOnlyDirs` ("The row freezes the deleted copy for E9"
and "The row freezes the limit inputs too" below; only its shape is checked at load, and
a malformed one drops the row). A row may also carry `legacySlotKeyPrefixes`, written by
hand: the slot-key prefixes the built-in's worker slots were opened under before
`ctx.chat_slots` existed (§41, "Legacy keys"), one to four `<word>-` prefixes of at most 32
characters, none of them the app's own `<name>-` (`legacy_slot_key_prefixes_error`; a
malformed list drops the row). `adoption_pin.py compute` and `verify` carry it from the
name's current row, since nothing in the tree measures it.
The codeload archive URL is derived from `repository` and `commit`, never
authored. `builtin_adoption_pins.load_adoption_pins` reads it once per process; a
bad row is dropped, a duplicated name drops every row with it, more than 64 rows
or an unreadable file is an empty table, which is today's behaviour. A
first-adoption pin's `version` must equal the wheel built-in's (D12, so a
one-release downgrade is data-safe) while the wheel ships one; a row whose wheel copy
is gone has no wheel version to match. `adoption_pin.py` runs the same tree checks the
gateway runs, so for such a row it checks without a wheel manifest, carries
`legacyNav` and `deletedCopy` from the row (no wheel copy is left to read them from),
and refuses a name that is neither shipped nor pinned.

**A pin keeps its bundle styled.** A pinned tree's UI bundle ships no stylesheet:
its Tailwind utilities resolve against the dashboard's sheet, which compiles only
what `website/src/` uses. A PR that adds or changes a row therefore also runs
`npm run gen:adopted-app-classes` in `website/` and commits the regenerated
`website/src/tailwind-adopted-app-classes.css`, the append-only list of every
utility a pinned tree's `ui/src/` or wheel copy uses; `adoptedAppClassSafelist.test.ts`
fails while the list's recorded commits differ from the table. That list, not the
wheel copy, is what keeps an adopted app styled once its copy under
`website/src/apps/<name>/` is deleted
([theming-contract](../../../website/docs/theming-contract.md), *Adopted apps'
utilities*).

**The wheel copy stops being the place to fix a pinned app.** An adopted host runs
the pinned repository tree, so a change made only to the wheel copy
(`apps/builtins/<name with _>/` or `website/src/apps/<name>/`) never reaches it. PR
Hygiene (`.github/scripts/adopted_wheel_copy_check.py`, read from the base ref) fails
a pull request that adds or modifies a non-test file there for a name pinned at the
merge base, the base tip or the head, unless the body carries one
`App repo: <owner>/<repo>@<sha>` or `App repo: <owner>/<repo>#<PR>` line per changed
app, with the pin row's `repository` slug: the change lands in the app repository
first. Deleting a wheel-copy file is always allowed. The line's shape and slug are
checked, not that the commit carries the same change.

**A pin is held to the wheel copy it was ported from.** A pin PR stays open while
the wheel copy keeps changing, so its commit can go stale before it merges. The same
step therefore treats every row the PR adds or changes (the head table's row differs
from the merge base's) as needing one `Wheel-copy base: <name>@<sha>` line, the core
commit whose wheel copy the pinned app-repo commit carries, and fails while the
app's non-test wheel copy at the base tip differs from the one at that commit,
deletions included. The base tip is compared, not the head: a pin PR usually
changes the wheel copy itself (its `app.json` version, which a first pin must
equal), and the PR's own changes are what its `App repo:` line covers. The fix is
to port the later change to the app repository, re-pin, and name the newer base. The
base tip is the one at the PR's last event (opened, push, reopen or body edit):
PR Hygiene does not re-run when main moves, and readiness does not bind the base
commit, so a wheel-copy change that lands after that event is not caught until the
next one. Whoever approves a pin PR therefore edits its body (or pushes) right before
approving, which re-runs the check against the current tip. The comparison reads
trees only (`git diff-tree`), so the named commit must be in the head's or the base
tip's history, and an unreadable one fails closed. A row whose app has no non-test
wheel-copy file at the base tip needs no line (`git_wheel_copy_ships`): with the copy
deleted there is nothing left for the pin to fall behind.

**Who owns the pinned repositories.** The first-party app repositories a pin
names live under `KiroCrewCaptain`, the Kiro Crew team's GitHub bot account, and
that account is their trust owner (a maintainer ruling). A pin's `commit`,
`treeSha256` and `archiveSha256` bind one tree, so the owner cannot change what
an already-shipped pin runs; a later pin, and any pin-follow, trusts whoever
controls `KiroCrewCaptain`.

**The released predicate.** `builtin_adoption.builtin_released(name)` is True
when the wheel copy must not register, serve or execute: the record is adopted
(not builtin-owned and installed from the pin's or marker's repository), or there
is no record and the name is marked `adopted` (uninstalled after adoption). A user
app shadowing the name is not released: it keeps today's stand-down behaviour. A pinned name with
no record and no marker is a fresh install and is NOT released:
`register_builtin_apps` registers the built-in as today, and that record then
adopts through STAGE and APPLY exactly like an upgrading host's. Once the wheel copy
is gone there is nothing to register, so such a host has no record and the app is an
ordinary registry install. A record that cannot be read, a path occupied by something
else, or a swap in flight (`_update_in_progress`) keeps today's behaviour. It can
only remove first-party status, never grant it. It gates:

- the `BUILTIN_NAMES` route loop (`dashboard/routes/system.py`): no route,
  `on_startup` or `on_cleanup` from a released package. The loop reads the set from
  the app key `RELEASED_BUILTIN_PACKAGES`, which `_apply_builtin_adoptions` fills
  right after APPLY, off the event loop, from `released_builtin_packages` (every
  package dir mapped to its manifest name in one walk of the shipped manifests,
  without importing a package, and only a pinned or marked name asked, so a host
  with no pin and no marker walks nothing); with the key absent every package
  registers;
- the `on_disable` import of `apps/routes_enable.py` (the check awaited off the
  loop), and the `mcp-<pkg>` CLI verb (refused with a pointer to
  `kirocrew app mcp <name>`), through the one-package form
  `builtin_package_released`;
- `execution.shipped_builtin_app_root`, so every root chooser
  (`hooks_integration._app_hook_root`, `bridges_sources`, `lifecycle`,
  `manager_lookup`, `manager_activation`, `bridges_crons`, `bridges_mcp`,
  `backend_runtime.startup`, `backend_runtime.restart`, `cron_sdk`, `backend`, `bridges`,
`manager`, `app_agent_tools`, `webhook_sources`) resolves the data-home tree for
  a released name, and `is_builtin_app` and the PreToolUse first-party sets drop
  it; the same answer keeps the wheel's `agent_placeholders` module unimported for
  any template naming only the host placeholder set
  (`bridges_agents._shipped_builtin_placeholder_values`, §34), so the adopted
  agents render from that set;
- the core's packaged skill copies (`builtin_skills/`, `app: <name>` frontmatter),
  through `released_builtin_names` (only a pinned or marked name asked):
  `skills_builtin_sync._ensure_builtin_skills` neither installs nor updates a copy
  whose `app:` names a released app, so it never rewrites, or quarantines into a
  `.<name>.user-backup`, a `skills/<name>/` directory the adopted app's namespaced
  skills share, and `installed_skill_currency` (doctor) skips the same copies;
  and the skill catalog withholds a flat skill whose owner comes
  only from that line and names a released app (`skill_runtime/catalog._hidden_by_app`,
  for `_iter_visible`, mapped `_scoped_entries` and the cold-catalog exact read;
  adoption state is read only when the catalog lists a key a packaged skill
  claims for an app, and then once per catalog TTL),
  so an adopted app shows only its repository's `skills/<name>/<skill>` copies and
  an uninstalled one none. A copy already installed stays on disk, hidden. The
  claim outlives the packaged copy: a key's app comes from `builtin_skills/` while
  the copy ships there, else from the shipped table `data/packaged_skill_apps.json`
  (`skills_builtin_provenance._recorded_skill_apps`, data like the pin table). So
  removing a former built-in deletes its `builtin_skills/` copies outright: a host
  that installed one keeps it hidden, and a host that never had it gets none, where
  a kept copy would be installed on every fresh host as a skill naming an app it
  does not have. `test_released_builtin_skill_copies.py` holds the table to every
  packaged skill naming an app and every app it names to a pin row;
- `register_builtin_apps`: a released name with no record, or an adopted record,
  gets no directory, record, snapshot or secret. A shadowing user app is not
  released and keeps the stand-down warning. A pinned name with no record while
  its swap is still in flight (a hard-killed swap recovery left ambiguous) is not
  released either, and registers nothing: a fresh record would put a reset app
  over the old files the swap left beside the app directory.

**The seam level.** `apps/app_sdk_level.APP_SDK_LEVEL` is the App Kit seam level the
gateway provides (§32), and every pin's `minAppSdkLevel` is at least 1. A pin whose
minimum is above the build's level is held and the wheel copy keeps serving: the
adopted app would run without seams it calls. Both levels are constants of the
build, so `needs_newer_sdk` decides it without a tree: STAGE fetches nothing
(outcome `held`), APPLY skips a pin with no ledger, and records `host_sdk_too_old`
on a kept staged artifact without copying or hashing it, so a boot pays nothing for
a pin it can never run. `test_no_shipped_pin_adopts_on_a_host_without_the_seams`
ties the shipped pins to the structural route registry (`route_registry._route_fields`).

**Who sets `minAppSdkLevel`.** The release captain, through
`adoption_pin.py compute --min-sdk-level N` (default 1); the manifest carries no
level field, so the tool never picks a level above 1 itself. It reads the pinned tree
for the seams above level 1 it uses (`_seam_level_uses`): `agentTools`,
`permissions.agentTurns` and `permissions.workerAutoApprove` in `app.json` (level 2),
`credentialMasks` (level 3), `agentReadOnlyDirs`, an exact `permissions.api` entry,
`permissions.chatSlots`, `permissions.desktopCapabilities` and
`permissions.webhookSource` (level 7), a directory entry in `credentialMasks`, a
shortcut's `platformAccelerators` and `contributes.memoryProviders` (level 8),
`permissions.chatLaunch` and any `credentialMasks` again (level 10), a `ui.pages[]`
`opensPathParam` (level 21), a `permissions.api` entry with a `*` part before its last part
(level 23), `permissions.sandboxedChildren` (level 29), and `ctx.turns`,
`ctx.untrusted`, `ctx.lifecycle` or
`ctx.auto_approve` in any `.py` file outside a `tests/` or `test/` directory, a `test_*.py` or a
`conftest.py` (level 2), `ctx.app_token` or `ctx.gateway_origin` there (level 5), and
`ctx.chat_slots` or `ctx.webhook_source` there (level 7), read as an attribute of a context-named receiver or as a
`getattr`/`hasattr` of that name on any receiver, and the backend SDK package in
any form in such a file (level 7): the file names both `kiro_crew` and the word
`backend_sdk`, which catches a dotted import, `from kiro_crew.apps import
backend_sdk`, an attribute of an imported parent and a string lookup alike. Once any
such file names the package, each name of `backend_sdk._EXPORT_LEVELS` that any such
file holds as a word counts at its own level (`canonical_file_path`, `vet_public_url`,
`UrlRejectedError`, `address_is_not_public`, the pinned path names such as `pin_parent`
and `copy_file_pinned`, level 14; `iter_credential_matches`, `minimal_env` and the other
level-17 names), and so does each keyword of `backend_sdk._KEYWORD_LEVELS`
(`max_output_bytes`, level 17), so a
shim's lookup in one file and its caller in another still count. A method of
`audit_sdk.METHOD_LEVELS` (`record_or_raise`, level 17) counts wherever such a file
holds it as a word, whether or not the tree names the package, because an in-process
app reaches it as `ctx.audit.record_or_raise`. A level below the highest one found
is refused, naming what was found, by `compute` and `verify` alike, so a tree that
feature-detects a seam and degrades still pins at that seam's level, and a host
without it keeps the wheel copy. The scan errs wide: a false hit only asks for a
higher level, and a miss would adopt a tree onto a host without a seam it calls.
`test_builtin_adoption_pins.py` pins the scan and the refusal.

**The harness pin table.** `KIROCREW_HARNESS_ADOPTION_PINS`
(`builtin_adoption_pins.HARNESS_PINS_ENV`) names a test-owned table that
`load_adoption_pins` reads instead of the wheel's. `testing.harness.harness_environment`
and the integration fixture `integration_home` set it to a path nothing writes, and
an absent table is empty, so a harness boot adopts nothing and fetches nothing from
GitHub. A row of that table, and only of that table, may carry `harnessArchive`: an
absolute path to a codeload-shaped archive of the pinned commit. STAGE then reads that
file in place of both the git fetch and the codeload GET, with the same read cap, the
`archiveSha256` check and the `treeSha256` check on the copy.
`test/integration/test_builtin_adoption_boot.py` drives STAGE and APPLY across two
real boots that way. Setting the variable takes the same control of the gateway's
environment as `PYTHONPATH`, so it opens no path an agent can reach.

A pinned name is never an orphan (`detect_orphaned_builtins`,
`migrated_builtin_cleanup_applies`), and `install_from_registry` refuses a pinned
name whose record is still builtin-owned with `code: "adoption_pending"` before
any clone, since such an install would keep `origin=builtin`. Its `error`
(`builtin_adoption.pending_install_refusal`) says what this host does next: a
newer Kiro Crew is needed (`needs_newer_sdk`, or a `host_*` ledger reason), a
restart switches it (a `staged` ledger for the pin commit, the only state APPLY
consumes), it is on hold (`blocked`), or it switches in the background. Only the
`staged` wording mentions a restart.

**A pin row with no wheel copy.** A release may delete a pinned app's wheel copy and
keep its pin row; core, its tests and `adoption_pin.py` treat that as a normal state,
and the row alone carries the adoption. An adopted record is unaffected: it already
runs the pinned tree from the data home, and STAGE skips it. A builtin-owned record
(a host that never adopted) has no shipped code left to run and holds no first-party
status (`is_builtin_app`, `builtin_app_names`), but its name is pinned, so it is not
an orphan and nothing cleans up its `data/` (a retired-builtin uninstall refuses with
`not_orphaned`). STAGE and APPLY run for it as for any builtin-owned record, so the
restart after a staged fetch swaps it in place, keeping `data/`, `.app_secret`, the
approved grants and `enabled`. D12 compares no version. Dropping the row as well makes
a still-pending record an orphan. Pinned by `test/test_builtin_adoption_no_wheel_copy.py`,
which deletes the fixture app's wheel package and keeps its row. Personal Shopper was
the first app shipped this way, Create Folders From Project the second, Meetings the third, PPTX Maker the fourth, Agent Worlds the fifth, Design Tweak the sixth, Design Critique the seventh, Notes the eighth, Papyrus the ninth, Spec Builder the tenth and Mochi the eleventh. The accepted cost is availability on a host that never adopted:
the app is missing from the first boot of that release until STAGE fetches the
pinned commit and the next restart applies it, and a host that cannot fetch keeps
the record and its data but stays without the app until it can.

**The row freezes the deleted copy for E9.** While a copy ships, `register_builtin_apps`
rewrites the builtin-owned record from it at every start: its `app.json` copy and an
approved set of everything the copy declares (`manager.builtin_approved_grants`, every
staged family, explicit-only ones included). Once the copy is gone nothing rewrites
them, so a host that never booted the last release with the copy keeps an older,
narrower record. The release that deletes a copy therefore adds `deletedCopy` to its
row (`builtin_adoption_baseline.freeze_deleted_copy` of the copy's package directory,
printed by `adoption_pin.py freeze <name>` from the copy it is about to remove). Its E9
half (`freeze_grant_inputs`) is `permissions`,
the copy's own `permissions` object verbatim, and `grants`, every family
`point_grants.grant_source` reads from the copy that declares an entry, so a family
registered later is carried with no change to the freezer. With no wheel copy, E9
(`permission_refusal` through `widening_refusal`) and the swap's own re-check in
`update_app` (`AdoptionProvenance.baseline`) both read `no_copy_baseline(pin)`
instead of the record: the direct checks (`sessionApproval`, `memberThreads`,
`chatSlots`, `chatLaunch`) read the frozen `permissions`, the held-back check starts
from `builtin_approved_grants(grants)`, and the swap stores what that leaves of the
pinned tree's declaration. A host that skipped the last release with the copy thus
adopts exactly as one that booted it and upgraded, with the same grants, and never
more than the pinned tree declares; a pin that declares more than the frozen copy is
`permission_widening`, re-checked at every pass, as against a wheel copy. One source
of truth: a row whose copy still ships carries no `deletedCopy`, and one it carries
there is never read (the record `register_builtin_apps` rewrote is the baseline); a
row with neither vouches for nothing, so its baseline is empty and any declared grant
is held back, never the record a past release left. `adoption_pin.py verify` refuses
either shape, re-derives each `deletedCopy` from the parent of the commit that
deleted the copy (found by manifest `name` in the checkout's history, its whole package
written out by `git archive` through the gateway's own archive reader, so the freezer
reads it as from a shipped copy), and runs E9 and E10 of the pinned tree against it;
`compute` runs the same checks against the shipped copy or the row's frozen one. Pinned by `test/test_builtin_adoption_no_wheel_copy.py`
(`test_a_host_that_skipped_the_last_copy_adopts_as_one_that_booted_it`, which runs
both paths and compares their grants, `test_a_pin_that_declares_more_than_the_frozen_copy_is_held_back`,
`test_a_frozen_copy_wider_than_the_pin_grants_only_what_the_pin_declares`,
`test_a_row_whose_copy_ships_is_held_to_the_record_not_to_a_frozen_copy`,
`test_a_row_with_neither_a_copy_nor_a_frozen_copy_vouches_for_nothing`,
`test_the_swap_compares_and_carries_the_baseline_it_is_given`) and
`test/test_builtin_adoption_pins.py` (the row shape,
`test_a_shipped_row_carries_a_deleted_copy_exactly_when_its_wheel_copy_is_gone`,
`test_a_grant_family_registered_later_is_frozen_with_no_change`,
`test_a_frozen_copy_stands_for_the_record_registering_that_copy_writes` and the
`freeze` and `verify` tests). Personal Shopper's, Create Folders From Project's, Meetings',
PPTX Maker's, Agent Worlds', Design Tweak's, Design Critique's, Notes' and Spec Builder's rows each carry the copy frozen from the parent of the commit that deleted it.

**The row freezes the limit inputs too.** Rows 1 to 4 and 9 of the table below are
limits whose input only the wheel copy supplied, so with the copy deleted each failed
closed for good. The same `deletedCopy` carries those inputs, each read by its limit's
own reader and present only when the copy declared one
(`builtin_adoption_pins.DELETED_COPY_LIMIT_KEYS`), and with no wheel copy each reader
reads the row instead (`builtin_adoption_pins.frozen_limit_input`, or
`builtin_adoption_baseline.no_copy_limit_input`, which checks the copy is gone itself):
exactly the answer the last shipped copy gave, capped by the pinned or adopted tree
wherever the reader caps it while the copy ships, and nothing when the row froze
nothing. Two of the readers run before every stdio MCP server lists its tools: the
built-in mask leg, which the `security` import reads for its static rows, and the
`agentTools` deny universe of the `kirocrew-core` listing. They load the pin table only
when its file's text names the key (`credential_masks.pin_table_may_freeze`, which
reads it raw first, and answers at once once the loader is in the process), so a table
that froze nothing of that kind costs a listing no module
(`test/test_mcp_listing_import_budget.py`); the first row that does freeze one loads
`builtin_adoption_pins` there. Meetings' and Spec Builder's rows freeze `agentReadOnlyDirs`
alone, which neither reader asks for (the mask leg reads `credentialMasks`, and the sandbox
and the tool gate read the read-only leg per spawn and per call), so they load nothing there.
Design Tweak's row is the first to freeze `agentTools`, so the `kirocrew-core` listing
loads `builtin_adoption_pins` (one module, a stdlib-only loader) when it reads the
block, and the import budget counts it.

| Frozen key | Read from the copy by | Read from the row by |
|---|---|---|
| `mcpServers` | the parsed manifest's servers | E10 (`_tree_checks`, `adoption_pin.py`: `pinned_tree_refusal(frozen_servers=...)`) and the own-server grant (`builtin_adoption_gate._server_ceiling`), both through `carried_server` |
| `agentNames` | `execution.declared_agent_names`, beside `mcpServers` only | the gate's agent-to-app map (`builtin_app_agents(adopted)`), for an adopted app with a kept server, the only one the map names |
| `agentTools` | the parsed block | `app_agent_tools.shipped_tools` (`_frozen_copy_manifests`), so the listing's ceiling (`_within_wheel_copy`), the adopted-name candidates and the deny universe all hold it |
| `credentialMasks`, `agentReadOnlyDirs` | `credential_masks.builtin_package_entries` (the built-in leg's read, name from the directory) | the built-in leg (`credential_masks._frozen_builtin_declarations`), so the sandbox masks and seals and the tool gate's static rows hold them; never the backend lift (`declared_crew_leaves_for`), as no code of the deleted copy runs |

The `app-own-tools` row (4) needs no reader of its own: it asks the agent map and
`declared_tools`, both above. A copy with agents but no server freezes no names (the map
names an adopted app's agents only beside a server it keeps), which is why Personal
Shopper's row, frozen before these keys, re-derives unchanged. Rows 2 and 4 are
auto-approval grants: the frozen value is the last copy's own declaration, reviewed and
shipped in the same wheel as the copy, so it keeps the built-in's auto-approval and
grants nothing past it (a server, launch, `autoApprove` verb, `env` value, tool, route or
agent the copy did not declare still asks). Pinned by
`test/test_builtin_adoption_frozen_limits.py`, which asks each reader with the fixture
copy shipping, then deleted and frozen, and compares, then pins the fail-closed answer
with no frozen value and the refusal past it, at the gate's verdict for rows 2 and 4 and
end to end through STAGE and APPLY for row 1, and pins that a table naming no frozen key
is never loaded (`test_a_table_that_names_no_frozen_key_is_never_loaded`); and
`test_a_deleted_copy_keeps_its_limits_only_through_its_frozen_row`
(`test/test_builtin_adoption_pins.py`) for the per-limit list below.

**The row carries the copy's own agent placeholders.** A copy may ship
`agent_placeholders.py` (§ 34) adding agent-template names outside the host set, and a
tree adopted at a pin from before its repository spelled those in host placeholders still
names them. With the module gone such an agent would no longer register, and STAGE never
moves an adopted record to a newer pin. So the module also states each name it adds as a
spelling in host placeholders alone (`HOST_SPELLINGS`), which the copy's own test holds
equal to what `placeholder_values()` computes for the root an adopted record registers
from, and the freeze reads that table from the source, never importing it
(`builtin_adoption_baseline.host_spellings`), into `deletedCopy.placeholderSpellings`; a
module with no literal table, or one the loader would refuse, fails the freeze. The loader
holds each spelling to one grammar (`builtin_adoption_pins.placeholder_spellings_error`):
the key is a placeholder outside the host set, and the value is entries joined by
`{PATH_SEP}`, each `{UV_BIN}` or `{HOST_PATH}` whole, or `{APP_ROOT}` or `{APP_DATA}`
followed by relative `/` segments, so it names no other placeholder, no absolute path and
no `..`; any other value drops the row. With no wheel copy, `bridges_agents._placeholder_values`
asks `builtin_adoption_baseline.no_copy_placeholder_values` for each name outside the host
set that a template names and nothing else computed. It answers only for a record adopted
under pin trust (`builtin_adoption_gate.adopted_under_pin_trust`), rendering the spelling
through the host values computed for that same render, with this host's path separator;
any other record, a name the row does not spell, and a spelling whose host value is missing
get nothing, so that agent stays unregistered. A rendered value therefore reaches only what
the host set already gives every app (its own root and data directory, the gateway's
`PATH` and `uv`), and the rendered config passes the same MCP policy, tool ceiling and
auto-approve strip as any other. A spelling names a directory whether or not it exists yet,
where the module may have added it only once it did. Pinned by
`test/test_builtin_adoption_placeholder_spellings.py`.

**The row carries the copy's worker slot mode.** Of the seams a copy's `seams.py`
registers (§ 30, row 5 below), one is data, not code: the worker slot mode its page
creates throwaway slots under (§ 23a). A host adopted at a pin whose page still sends
that mode would otherwise get `400 invalid_mode` from `POST /api/chat/slots` once the
module is gone. So the freeze reads each `register_worker_slot_mode` call from the
source, never importing it (`builtin_adoption_baseline.copy_worker_slot_modes`: a string
literal, or a name the module binds to one at its top level), into
`deletedCopy.workerSlotModes`; a call it cannot resolve, or a mode that is not the copy's
own manifest name, fails the freeze. The loader holds the key to exactly the row's own
name (`builtin_adoption_pins.worker_slot_modes_error`), so a row opens no other app's
mode; any other value drops the row. With no wheel copy, `seams._load_builtin_seams`
registers it last (`_register_frozen_worker_slot_modes`), which never raises and is
skipped for a package whose `app.json` still ships, so `chat_handlers._CREATABLE_MODES`,
`hidden_sessions.resume_keeps_mode` and `listed_surface` read it as they read the
shipped seam. A provider seam is code and is never frozen, so the key carries row 5 only
for a copy whose `seams.py` registers its mode alone, which
`test_no_shipped_seams_module_registers_a_worker_mode_beside_a_provider` holds for every
shipped copy. It grants nothing: the mode only keeps a chat the app's page itself
creates off the sidebar, as the shipped seam did. Pinned by
`test/test_builtin_adoption_worker_slot_modes.py`.

Every other core path that reads the wheel copy to decide a limit or a grant finds
none. The table names each, what it does then, and which way it fails. Rows 1 to 4, 7
and 9 are handled by the frozen copy above, so they block no deletion whose row carries
it. Row 5 is handled the same way for a copy that registers a worker slot mode alone
("The row carries the copy's worker slot mode" above). Rows 5 (for a provider seam) and 6
are open blockers for deleting the copies of the apps they name; row 6
fails OPEN, so dev-fleet's copy must not be deleted before it is fixed. Row 8 follows
from rows 1 and 7: an app they alone held back now adopts once its row carries the
frozen copy, so its App Store install never reaches row 8's dead end. Row 10 blocks
nothing. Rows 1 to 6 and 9 are pinned by
`test_no_wheel_copy_a_security_limit_reads_is_deleted` (`test/test_builtin_adoption_pins.py`,
deriving from `test/wheel_copy_limit_sources.py`): it pins, per limit and one name per
line, the pinned apps that supply its input, from the wheel copy as these readers read
it (through `freeze_deleted_copy` for the frozen ones) or, for rows 1 to 4 and 9
(`wheel_copy_limit_sources.FROZEN`), from the row's frozen copy, and compares the derived
set with that list exactly. Deleting a copy that supplies rows 1 to 4 or 9 passes only
when its row carries the frozen input, and its line stays, as does a row-5 line whose
row carries the copy's `workerSlotModes`; deleting one that supplies row 5 through a
provider, or row 6, fails CI until that limit has a non-wheel source and that PR removes
the app's line; a copy that starts supplying a limit adds one. Because the apps are named, a
deletion cannot pass by another copy gaining the same key, and two deletions for the
same limit edit different lines, so they merge into the right set or conflict as text
instead of turning `main` red. Rows 7, 8 and 10 are not in that list: row 7 is the
record every copy rewrites, not a file only some copies supply, and is pinned by the
frozen-copy tests above; row 8 reads no wheel file; row 10 is no limit.

| # | Read of the wheel copy | With no wheel copy | Direction | Apps it blocks |
|---|---|---|---|---|
| 1 | E10's stdio server ceiling (`builtin_adoption_apply._shipped_manifest` into `builtin_adoption_mcp.adopted_mcp_servers_refusal`; `adoption_pin.py` asks the same) | **handled**: the row's frozen `mcpServers` is the ceiling (`no_copy_limit_input`, "The row freezes the limit inputs too" above); a row without them refuses a pinned tree that declares `mcpServers` `pinned_feature_unsupported`, a never-retried code, and `adoption_pin.py verify` refuses it | fail-closed only past the frozen copy | none once the deletion PR freezes the copy (`adoption_pin.py freeze`) |
| 2 | the own-server grant (`builtin_adoption_gate.adopted_app_own_mcp_servers`, with the wheel agent map `execution.builtin_app_agents`) | **handled**: the frozen `mcpServers` and `agentNames` keep the grant the copy gave; a row without them grants nothing, so an adopted app's calls to its own servers ask and an unattended run is refused when its card expires | fail-closed only past the frozen copy | none once the deletion PR freezes the copy |
| 3 | the `agentTools` ceiling (`app_agent_tools._adopted_first_party_apps`, `_within_wheel_copy`) | **handled**: the frozen `agentTools` is the ceiling and stays in the deny universe; a row without it lists nothing, and a call is refused as `unknown_tool` (`dashboard/handlers/app_agent_tools.py`, `mcp_tools/app_tools.py`) | fail-closed only past the frozen copy | none once the deletion PR freezes the copy |
| 4 | the gate's `app-own-tools` row (`own_agent_tools.gate_grants`: the wheel agent map and the wheel `agentTools`) | **handled** through rows 2 and 3; a row without their frozen inputs approves nothing, so the app's own agent's calls to its own tools ask | fail-closed only past the frozen copy | none once the deletion PR freezes the copy |
| 5 | the built-in seam providers (`seams._load_builtin_seams` imports `builtins/<package>/seams.py` only) | a worker slot mode is **handled**: the row's frozen `workerSlotModes` is registered in its place ("The row carries the copy's worker slot mode" above), so design-critique's, frozen in its row, stays in `chat_handlers._CREATABLE_MODES`; a row without it leaves the mode out, so unless the app may hide sessions (section 23a) `POST /api/chat/slots` refuses it and a send that recreates the slot drops it to `""`. A provider is not: aws-control's `crew_runtime`, `aws_account_policy` and `transfer_staging` answer None, so their core callers degrade or refuse | fail-closed only past the frozen mode (worker slot mode); breaks, fail-closed (providers) | aws-control |
| 6 | the built-in host grants (`builtin_host_grants.builtin_host_grants` imports `builtins/<package>/host_grants.py` only) | dev-fleet's two pod-token mint routes leave `kiro_relay.limits`' relay credential set, so a relayed caller is **no longer refused** there; its five `/pod/*` routes leave the strict internal set and refuse the internal-secret caller; its BUILD rlimit, `KIROCREW_DEVFLEET_*` forwarding and `dev_fleet` config key go | **fail-open** (relay refusal); fail-closed (strict paths) | dev-fleet |
| 7 | the record's `app.json` copy and approved grants, which `register_builtin_apps` rewrites from the wheel at every start | **handled**: both stay as the host's last release left them, so E9 and the swap read the row's `deletedCopy` instead (`builtin_adoption_baseline.no_copy_baseline`, "The row freezes the deleted copy for E9" above): the host adopts with the grants the last copy's registration would have stored; a row without one vouches for nothing, so any declared grant is `permission_widening` | fail-closed only past the frozen copy | none once the deletion PR freezes the copy (`adoption_pin.py freeze`) |
| 8 | not a wheel read: `registry_pipeline/install._adoption_pending` with `builtin_adoption.pending_install_refusal` | when STAGE is refused (rows 1 and 7), the builtin-owned record runs no code and an App Store install is refused `adoption_pending` with a message saying the app "stays a built-in app", which no longer holds: a dead end | fail-closed, no way out | the apps of rows 1 and 7 |
| 9 | the built-in leg of `credential_masks` (`_builtin_manifests`) and `agent_readonly_dirs` | **handled**: the frozen `credentialMasks` and `agentReadOnlyDirs` stay in the built-in leg (`_frozen_builtin_declarations`); a row without them narrows to the installed leg (the record's `app.json`), so an adopted record keeps its own masks and read-only dirs | narrows to the installed declaration only without the frozen copy | none once the deletion PR freezes the copy |
| 10 | auto-research's `stopped_loop_tombstone`, the one other provider the same loader imports | its adopted tree registers the provider itself from `on_startup`, for the life of the gateway process. Only a process where that hook never ran (the app disabled from boot until the stop, or a never-adopted host before APPLY) has none: `_keeps_stopped_loop` then answers False, so the stop removes the loop's row like any other legacy loop's, and after the next enable the watchdog cannot tell that campaign worker's deliberate finish from an unreachable session. No security impact | fails toward the ordinary path; not a deletion blocker | none |

**STAGE** (`builtin_adoption_apply.staging_pass`, kicked by
`_kick_builtin_adoption_staging` after the listener serves) never mutates a record.
Per pin, for a builtin-owned record, it fetches the commit with the catalog's
credential-free `strict`-sandbox git clone into `app-sources/<name>/`, falling back
in the same attempt to the codeload archive (redirects refused, 60 s, 64 MiB cap,
`archiveSha256` checked) when git is absent or the network fails. The verified
archive is renamed into place through `replace_with_retry`; a rename that still
fails is the transient `stage_io_failed` (`disk_full` for ENOSPC), never a network
code, since the download itself succeeded. Both locations
come from the pin (`builtin_adoption_fetch.staged_location`), and the clone's
moved-aside checkouts are deleted off the event loop. The staged
artifact is copied into a throwaway owner-only directory, its `treeSha256` checked
there and the tree checks run (below). The data-home ledger
`<home>/app-adoption/<name>.json` records `pending` (with `attempts` and
`nextAttemptAt`: 5 minutes doubling to a 24-hour cap, no jitter, on an injected
clock), `staged`, `blocked` or `adopted`; a new pin commit resets it. A pin
`blocked` by a host-side refusal (a re-checked or transient code in the table below)
keeps its staged artifact, and each STAGE pass re-runs every APPLY check on it
(the tree, host, admission and permission checks, `plan_grant`, and whether
`config.local.json` owns a trust key the grant would write), with no fetch and no
write, and marks it `staged` once all pass; the next boot applies it. A pass that
raises advances no ledger, so the loop waits at least the 5-minute base before the
next one, and a first pass that raises before any ledger exists still retries
rather than ending the loop. A fetch the sandbox refuses because the host has no
backend (`SandboxUnavailableError`) raises the same way, and is logged as one warning
carrying the refusal's own remedy text, without a stack trace. The checkout is copied through directory descriptors where the platform
has them (the root's chain below the data home pinned, every entry opened without
following a link); the archive is downloaded to a `mkstemp` name.

**APPLY** (`_apply_builtin_adoptions`, awaited in `start_dashboard` after
`_precompute_telemetry` and before `_register_mcp_routes`, so before
`register_all`, `register_builtin_apps`, the warm caches, the resource reconcile,
hooks, backends and crons) is network-free and consumes only a `staged` ledger: a
`blocked` one returns at once, so a refusal that never clears costs a boot nothing.
Per pin, under `app_lifecycle_lock`:
recovery of a hard-killed swap (`manager.recover_interrupted_adoption`, only on an
unambiguous state: one `-update-out-` or `-update-old-` tree, and for a swap of the
earlier shape data in one place); finalize when a
`granting` marker meets an already-swapped record (what the kill left after the
record goes in the sweep after the listener serves, see "What a killed update
leaves"); a record whose data is in two
places (`data/` beside a moved-aside `.<name>-data-tmp`) is skipped, since the
update refuses that state (see "What a killed update leaves"); else the staged
artifact is read from the location the pin derives (the ledger names only its kind, and a link
or junction anywhere below the data home makes it `not_staged`), copied into a
private temp dir with every file opened without following a link
(`tree_has_link`), and `treeSha256` re-verified **on that copy** (a tree changed
after STAGE is never executed); a record with anything beside `app.json` the swap
would retire and that copy does not ship is skipped there (see "What the swap
keeps is `data/`" above), while the ledger keeps its state; then:

| Check | Reason code | Retried |
|---|---|---|
| E7 identity, version (= pin, = wheel, not below the record) | `manifest_identity_mismatch`, `version_mismatch` | never for this pin |
| E8 no root build input or `.gitattributes` | `tree_requires_build` | never |
| E10 no `ui.overlays`, `defaultEnabled: true`, nor a name a core table keys on; an `mcpServers` entry only as a stdio server started from the tree within the wheel copy's declaration (the row's frozen `mcpServers` once the copy is gone; below) | `pinned_feature_unsupported` | never |
| E3/E5 host version, `APP_SDK_LEVEL`, `platform.os` | `host_too_old`, `host_sdk_too_old`, `platform_mismatch` | every STAGE pass |
| E4 admission (`action="update"`, no exemption) | `admission_denied` | every STAGE pass |
| E9 permission parity: nothing held back, no new `sessionApproval` or `chatSlots`, a `chatLaunch` within the wheel copy's (the row's `deletedCopy` once the copy is gone) | `permission_widening` | every STAGE pass |
| E6 trust: a grant to another repository is never overwritten | `trust_conflict`, `trust_overlay_owned`, `config_unreadable` | every STAGE pass |
| a transient failure (the config or the disk) | `config_unreadable`, `disk_full` | every STAGE pass, from the kept staged artifact |

A `config.json` write refused because the file has a change made outside Kiro Crew
pending review (`PendingEditBlocksSave`) is not a refusal of the pin: the outcome is
`waiting_for_review`, the ledger is left `staged` with no attempt counted, the
built-in keeps running, and the next boot tries again. The pass logs one warning
naming the pending file and every waiting pin, each trace at DEBUG. Recording the
legacy nav of an already adopted app waits the same way, logged at DEBUG only.

**A stdio MCP server through adoption** (`apps/builtin_adoption_mcp.py`,
`adopted_mcp_servers_refusal`, called from the E10 check). A pinned tree may declare
`mcpServers` only as stdio servers it starts from its own files: a bare `python`,
`python3` or `py` `command` (`.exe` allowed) and `args` whose launch target is a
relative `.py` path naming a file inside the tree. That is exactly the shape
`resolve_stdio_command` anchors to an installed app's root ("An app's own `.py`
launcher" in the manifest reference): the check asks the same
`bridges._resolve_app_launcher_arg`, so a tree is accepted only when its server will
register from the adopted root. Everything else runs code the pin's `treeSha256` does
not cover and is refused: `-m` (it would run the released wheel package or another
installed module), `-c`, the `kirocrew` host CLI, a PATH binary, a command or launch
target carrying an absolute path, a file outside the tree, a missing file, and any
`url` (an HTTP server is not carried). The wheel built-in's own `mcpServers` is the
ceiling, never more: no server name it does not declare, no `autoApprove` verb it does
not list (a wildcard it does not list included), no `env` entry it does not set with the same value (a value is a launch input too: `PYTHONPATH` or `PYTHONSTARTUP` would point the server at code outside the tree), a server
it ships `disabled` stays disabled, and no field beyond `command`, `args`, `env`,
`autoApprove` and `disabled`. Narrower is accepted, since it only removes reach. Once a
release deletes the wheel copy, the `mcpServers` its pin row froze from it are that
ceiling (`no_copy_limit_input`, never read beside a wheel manifest); with neither a
readable wheel manifest nor a frozen value every server is refused. After the swap the record is an
ordinary registry app, so the boot reconcile re-registers the server under the same
`<app>:<server>` key through `_register_mcp_servers`, with the gateway's own
interpreter, and it is spawned, sandboxed and governed like every other registry app's
stdio server; nothing here changes the sandbox, the tool gate or the `autoApprove`
strip. Pinned by `test/test_builtin_adoption_mcp.py`, including registration before
and after an adoption.

**The gate's own-server grant through adoption** (`apps/builtin_adoption_gate.py`,
`adopted_app_own_mcp_servers`). The PreToolUse gate's `app-own-server` grant reads three
sets `publish_gate_app_trust` fills: first-party app names, declared `<app>:<server>` names
and the agent-to-app map. It runs at boot (`_warm_builtin_app_names`), again off the loop
after every in-process app lifecycle or trust change (the `request_hiding_refresh` fan-in:
every `installed.json` write, an uninstall, a trust edit), and on each hook reconciler tick
for a change another process (the CLI) made, so an uninstall, replacement or adoption
without a restart does not keep a grant read at boot. The refreshes after boot
(`refresh_gate_app_trust`) run only in a process whose boot warm filled the sets: the
`--slack-only` gateway runs no reconciler, so its sets stay empty and own-server calls ask
there. A failed refresh publishes empty sets (calls ask). `execution.builtin_app_names`,
`builtin_app_mcp_servers` and `builtin_app_agents` keep only builtin-owned records, so on
their own they would drop an adopted record and its server calls would start asking on a
governed host (where the `autoApprove` strip removes the local list) and on a harness
that relies on the gate. The refresh therefore adds, for every server
`adopted_app_own_mcp_servers` names, its `<app>:<server>`, its app, and the agents the
WHEEL manifest declares for that app (`builtin_app_agents(adopted)`; once a release
deletes the copy, the `agentNames` its pin row froze). A server is named
only when all of these hold: the wheel pins the app; the active record is adopted from
the pin's repository (`record_is_adopted_from`); the operator's execution grant for the
app is bound to that same repository and covers the installed code
(`trusted_app_repository`, `repository_bound_grant_denied`); and the installed manifest
declares the server as a stdio server started from the adopted tree within the wheel
copy's declaration, or the one its pin row froze once the copy is deleted
(`builtin_adoption_mcp.carried_server`, the E10 predicate above, re-asked of the
installed entry at every boot). A third-party record under the same name
or server name, a mismatched launch, a grant bound elsewhere, or an unreadable manifest
names nothing. The adopted tree lives in the data home, so this grant rests on the
operator's grant to the pinned repository, the same trust that admits the record's code
to run, rather than on shipped code. `builtin_app_mcp_servers` itself stays builtin-only,
so `builtin_app_host_cli_mcp_launches` and the identity elements it feeds never cover an
adopted record. The tier, its place in the table and `POLICY ∩ PROFILE` ahead of it are
unchanged. Pinned by `test/test_builtin_adoption_gate.py`, end to end through STAGE and
APPLY included.

**Agent tools through adoption** (`apps/app_agent_tools.py`, `_adopted_first_party_apps`).
A built-in's `agentTools` (section 30.1) are listed from its shipped `app.json` while the
builtin owns the record; adoption releases that copy, so on their own the tools would
leave `kirocrew-core` with it and the agent would lose them. The reader therefore also
reads an installed name whose wheel copy declares tools when
`builtin_adoption_gate.adopted_under_pin_trust` holds: the first three conditions of the
own-server grant above (the wheel pins the app, the record is adopted from the pin's
repository, and the execution grant is bound to that repository and covers the installed
code), the one predicate both grants ask. The block is read from the adopted record's own
`app.json` and held to the wheel copy's: a tool is kept only when its name, description,
title, `inputSchema`, `maxResultChars` and the block's `route` equal a tool the wheel's
shipped block declares (once a release deletes the copy, the block its pin row froze),
so an edited or drifted declaration lists nothing and a narrower one (fewer tools) is
accepted. The deny universe (`shipped_tools`) is read from the wheel, and for a deleted
copy from that frozen block, so it names every tool the adopted record can list. A third-party record
under the same name, a grant bound elsewhere or name-only, an unpinned app or an
unreadable manifest lists nothing, and `POST /api/app-tools/call` answers `unknown_tool`
for it. Pinned by `test/test_app_agent_tools_adopted.py`, end to end through STAGE and
APPLY included.

Then ONE trust-writer transaction (`agent_config_writer.mutate_trust_settings`)
writes the grant exactly as `default_installs._grant` does (`apps_trusted`,
`apps_trusted_repositories[name]`, the name removed from `apps_trusted_local`)
together with a `granting` marker whose flags record what it changed; a
same-repository grant is reused with no trust write. The swap is
`manager.adopt_builtin_record`, which is `update_app` with an adoption provenance:
refused before anything moves unless the record is builtin-owned and nothing would
widen, and otherwise the record becomes `origin=registry`, `lifecycle=gateway`,
`source=registry:<name>`, `sourceUrl=<repository>`, `sourceCommit=<commit>` in the
same file transaction, with the update rollback. An adoption swap publishes no
config keys, so APPLY adds no scan of the whole apps directory: `register_builtin_apps`,
later on the same boot, publishes every record's keys before the dashboard serves.
A failed swap rolls back exactly what the flags say, decided inside the trust
transaction from the file: only while it still holds that `granting` marker for
the pin commit. A repository binding the operator re-pointed since is kept with
the other two keys and only the marker is dropped, so the next APPLY meets
`trust_conflict`; with the binding gone only the added name is removed, never the
local marker restored. Success sets the marker `adopted`. A grant a crash left behind
(a `granting` marker for the pin commit) is rolled back the same way when APPLY
refuses before the swap: a `blocked` ledger, `host_sdk_too_old`, a pending legacy
state move, a staged tree that no longer verifies, or a record held by state beside
`app.json`. A `granting` marker for a name the wheel no longer pins is
not visited; the release that drops a pin row owns that cleanup.

**Durable state.** `agent.apps_builtin_adoption` in `config.json` (sealed
read-only by the sandbox) is the marker map, read as base UNION effective so an
overlay cannot hide a tombstone. An `adopted` entry is never removed: after an
uninstall the name stays released, so nothing re-registers, re-stages or
re-grants it, and a later install is an ordinary registry install. Beside it,
`agent.apps_builtin_adoption_nav` (same sealed file, read from the base file only)
records the pin's `legacyNav` `{route, icon}`: written in the same transaction that
sets the marker `adopted`, and at APPLY for an `adopted` marker whose record is
adopted from the pin's repository but whose recorded nav is missing or differs from
the pin (`_record_missing_nav`; no write when it matches). It is a key of its own,
never a seventh marker key: `marker_is_valid` requires exactly six, so a build
that knows only those would drop every marker carrying more. Entries are held to
the pin's `legacyNav` shape (`builtin_adoption_pins.legacy_nav_error`) and capped
like the markers. The ledger is operational only; tampering with it changes retry
timing or the shown state, never what runs.

**After adoption** the app is an ordinary registry app: enable and disable go
through admission like any registry app (the one intended trust delta), update
matches the catalog `git` row by `sourceUrl`, and `/api/apps` rows carry
`adoption: {state, reason?, legacyNav?, hostTooOld?}` (`builtin_adoption.adoption_row`;
`legacyNav` only for a record adopted from the pin's or marker's repository: the
pin's while a pin row names the app, else the recorded
`agent.apps_builtin_adoption_nav` entry, so the rail id, order, pin and hidden
preferences survive the release that drops the pin row). Every
transition (a retry failing for a new reason included) writes one SEL row `caller=app_adoption`,
`operation=app_builtin_adoption`, outcome `staged | stage_failed | blocked |
applied | apply_failed | rolled_back | recovered | finalized`, with
`resources="name=… commit=<12> path=git|archive|- code=…"` and never a URL.

**Downgrade.** N to N-1 (no adoption code): N-1 stands the record down, still
mounts the wheel routes, and those direct routes win over the RouteRegistry
catch-all, so the same-version wheel code serves the same data. An app uninstalled
on N-1 comes back on N-1 as a disabled built-in; N cannot prevent that. N+k to N:
the record stays adopted, is never re-registered or re-adopted, and a
`minKiroCrewVersion` newer than the host shows `hostTooOld`. There is no automatic
revert: rewriting a newer record back to `origin=builtin` would run older code over
data a newer version may have migrated. A build older than the recorded legacy
nav (0.12.0, whose pin table names fewer apps) answers no `legacyNav` for an app
it does not pin, so its rail lists that app under `app-<name>` until the host is
upgraded again. Main cannot change what an older build answers.

**An update never installs an older version.** The same holds for the app itself,
for every registry app and not only a former built-in: a catalog row can fall
behind the installed record (a catalog rollback, or a pin bumped ahead of the
catalog), and a Sync, an update or a registry re-install would then run older code
over the same data. `install_clone._downgrade_refusal` compares the cloned
manifest's `version` with the installed record's after the admission gate and
before the build or `onInstall` runs. An older one is refused with code
`would_downgrade` and a sentence naming both versions, the checkout is put back the
way an admission refusal puts it back, and the app keeps running (the refusal comes
before the copy step where an update takes it down), so the installed version keeps
its tree, record and commit. The comparison is
`catalog._version_newer`, the one the store's `updateAvailable` uses: a pre-release
of the installed release is older, a re-sync of the same version passes, and a
version either side cannot read is never refused. A fresh install has no record
to compare. A local `kirocrew app update --source DIR` is not compared: it installs
the tree the operator named. There is no override; whether a deliberate catalog
rollback gets one is a maintainer decision. Pinned by
`TestDowngradeGateRefusesAnOlderVersionBeforeTheBuild`.

**Security residual (recorded, not fenced).** Before adoption the app's in-process
Python lived in the read-only installed package; after it, it lives in
`apps/<name>/` and `app-sources/<name>/`, protected by the tool gate only, like
every trusted registry app. No seal is added here: the sandbox scope is the
operator's to widen.

Not covered: the headless `start_api_server` registers no built-in routes and does
not adopt. A host without git adopts from the verified pin archive, but every later
registry fetch needs git, so it can neither update the adopted app nor reinstall it
after an uninstall (N-1 brought an uninstalled built-in back; N keeps the name
released, so only a registry install brings it back). Both refuse with
`git_unavailable` and a sentence that says to install git, before anything
changes: the install before its trust gate, the update before it stops the
backend, so the app keeps running. Pin-follow is deferred to the first release
that bumps a pin.

**An adopted former built-in renders its own bundle at its legacy route.** When the
gateway's `/api/apps` row carries `adoption.state === 'adopted'` with a `legacyNav`
for a NON-builtin record that has a `ui.entry`, `adoptedLegacyNav` (`appNav.ts`)
returns that route and glyph. The glyph is dropped unless `hasBuiltinIcon` knows it.
The route must be one kebab-case segment. Both values come from the gateway's row (the
wheel pin, or the copy of it the gateway recorded at adoption), never from the app's
manifest, so no app can claim a bare route or a built-in glyph for itself. `appNavTarget` then keeps the bare nav id, so the rail's
hidden, order and pinned preferences survive. It also sets `glyphAllowed`, which the
rail and the palette check instead of `builtin`, and leaves `builtin` false.
`BuiltinAppRoute` renders the matching record through `InstalledAppSurface` (AppHost
with the record's own origin) and publishes no `builtin` identity around it, so
`useTrustedAppId()` refuses it. The route reads the installed apps through
`useLoadedInstalledApps` (`hooks/panelTabRegistry.ts`), a disabled `['apps']`
observer: it never fetches, waits for or reports the list, so a built-in with no
adoption row renders its compiled page at once, exactly as before. Only once the
shell's own read has cached an adopted record for that route does the route swap in
the copy, under a boundary keyed apart from the compiled page's. A list not loaded
yet, a failed load or a builtin-owned record keeps the compiled page. A name
uninstalled after adoption has no record and no wheel route, so its compiled page
would render against nothing: when a LOADED list holds no record for the page's app,
the route asks `GET /api/apps/{name}` once (`useReleasedWithNoRecord`), and only a 404
carrying `code: "app_released"` (`routes_listing.APP_RELEASED_CODE`, sent when
`manager_builtins._wheel_copy_released` is True for a name with no record) swaps in
AppHost's not-installed state, which points at Apps, under its own boundary key. Any
other answer, including a plain 404 or a server-side check that raised, keeps the
compiled page, and the reinstall is an ordinary registry install. A lookup that
failed (no 404 came back) is not cached as an answer: it takes the shared retry
ladder, keeps the compiled page, shows its error in an `ErrorNotice` (agent
hand-off) above the page once the retries are spent, and is asked again on the
next mount. A
legacy route this dashboard compiles no page for (the release that deletes the
app's wheel copy deletes its page too, and keeps the pin row) is the one path the
route waits on: it reads the list
through `useInstalledAppsWhen(true)`, which asks for it when nothing cached it,
shows the skeleton until an answer is in, renders the adopted copy when the list
names one for the route, shows an `ErrorNotice` (agent hand-off) with a Retry when
the list never loaded, and redirects to `/chat` as before only once a loaded list
names no adopted app for the route. Such a
legacy route also keeps its pop-out window. `popoutPageCheck`
(`pages/corePopoutPages.tsx`) adds to `hasPopoutPage` (a compiled page or a core
pop-out page) every route `adoptedLegacyNav` admits from the `['apps']` list, the
match `BuiltinAppRoute` renders by, so the route comes from the gateway's adoption
row, never from a table of app ids in core. The rail row's action (`usePopoutPageCheck`, which reads
the list the shell's read cached and never fetches it) offers the pop-out at that
route, and `AppPopoutFrame` mounts `BuiltinAppRoute` for it, which renders the
adopted copy as above; the window's pinned navigator keeps the app's sub-paths in
the window with the same judge. A route the registry and the core pages do not
answer is judged by the window's own list, as the `/apps/<name>` arm is: the loading
line until it answers, an `ErrorNotice` (agent hand-off) with a Retry when it never
loaded, and the not-found notice only once a loaded list names no adopted app for
it. A record that is not an adopted copy (built-in owned, staged, no `legacyNav`, no
bundle) adds no route, so a route it names pops out exactly as `hasPopoutPage` judges it.
Pinned by `corePopoutPages.test.ts` (which also scans the seam's code for every
pinned app id and legacy route), `AppPopoutFrame.test.tsx` and
`AppPopoutEntryPoints.test.tsx`. The
app detail page shows the adoption state (`AppDetailAdoptionNotice`): a blocked or
retrying move with its remedy, a staged move, or an installed copy that needs a newer
host. A blocked or retrying move is a persisted failure, so it renders through the
shared `ErrorNotice` with the agent hand-off (the page holds no draft); the staged and
newer-host lines are a status box. Reason codes share copy by remedy, and the notice
says the app keeps running as a built-in while the record is still the built-in's. A remedy the page offers no
control for (wider access, another platform, a failed verification) says the move is
on hold, never "until then".

**Permission parity of the wheel copies.** E9 compares the pinned tree's grants with
what the built-in record approved, and a built-in approves what its wheel copy ships
(`register_builtin_apps` stores that set at every start); once the copy is deleted, it
compares with the copy the pin row froze ("The row freezes the deleted copy for E9"),
so the parity a deletion PR leaves is the parity its last copy had. The compiled built-in page
calls the host as dashboard code, while the adopted bundle calls it through the scoped
client, which refuses a path its `permissions.api` does not declare. So, under the
owner ruling of 2026-11-13 (#26967, comment 6841699202: a user's normal use must not
be affected, and an app gets what its built-in already uses), a wheel copy declares
exactly the host paths its page and backend call today, in the narrowest entries the
matcher allows, and the app repository declares the same list. The wheel release
grants it to every existing user before the pin, so adoption carries it and is no
widening; nothing the built-in does not call is declared. Design Tweak declares
`=/api/chat` and `/api/chat/slots`: its page sends the batch (`POST /api/chat`, the
exact entry) and creates, binds, resumes and reads its own chat slot under
`/api/chat/slots`. A bare entry covers every path below it, which the slot routes need
(their key is a path segment); on those routes an app caller reaches only the slots it
owns (`dashboard/slot_ownership.py`). The rest of `/api/chat/*` (folders, channel
targets, headroom, mode) is not declared, so its token is refused there. The
`/api/chat/slots` entry also admits the slot list, `GET /api/chat/slots`, which shows an app token only the
slots its `/api/ws` connect snapshot shows it: its own, plus what its declared `slots:*`
scopes add, none for a disabled app (`chat_api/slot_detail.py:api_chat_slots` through
`ws_event_scope.filter_slots_for_app`, pinned by `test/test_chat_slots_app_token_view.py`).
The person and an internal-secret caller keep the full list. The wheel ships no copy of
Design Tweak, so these entries are the ones its pin row froze from the deleted copy
(`deletedCopy`), and `test/test_design_tweak_permission_parity.py` reads that frozen copy:
the repository's list adopts with no widening (`widening_refusal` against
`deleted_copy_baseline` answers None), one path more or a bare `/api/chat` is
`permission_widening`, and the frozen entries reach every path the page calls and none
beside them. Agent Worlds declares the host paths its page calls the same way (§18j).

Design Tweak (`design-tweak`) ships no wheel copy and keeps only its pin row
(`apps/adoption-pins.json`) at `KiroCrewCaptain/kirocrew-app-design-tweak` with
`minAppSdkLevel` 22. Its backend reaches the host only through the App Kit proxy check
and the backend SDK (§ 40), and the highest SDK name it reads is level 18
(`trusted_system_bin`, `nvm_version_bin_dirs`, `address_covers_loopback`); the
listener table, the parent pid and the stop of the dev server it spawned are its own
code, scoped to that child. The pin tool counts the tree's own `node_bin_dirs` helper as
the level-22 SDK name of the same spelling, a false hit that only raises the level, which
the wheel carrying this row always meets. The exact `=/api/chat` entry alone would need
level 8: the exact-entry grammar landed after the level-7 constant did. A host whose record
is still builtin-owned swaps it in place onto that tree at a restart, keeping `data/`,
`.app_secret`, the approved grants and `enabled`; the rail keeps `/design-tweak` and
the `Paintbrush` glyph from the row's `legacyNav`. The row's `deletedCopy` freezes the
last copy's `permissions`, `grants` and `agentTools` (§ 33), and the repository's
`app.json` declares the same `permissions`, `agentTools` and `skills`, so E9 holds
nothing back. A fix to the app lands in that repository.

Research Lab (`auto-research`) declares the host services its backend reaches the same
way, so its repository can drop the private objects its `_host.py` looks up for them
(the knowledge store and pipeline off the dashboard state, `artifacts.ArtifactStore`
and `knowledge.llm_pool.LLMPool`, § 40). No seam is added: each already has a public
spelling, and the wheel copy declares it. `=/api/knowledge/ingest` is the Knowledge
Library upload. It admits an app token on its grant (`require_owner_for_dashboard_caller`
judges only the dashboard-user class) and runs its own type, content, size, archive and
import-budget checks, so a campaign's findings reach the person's library through the
route instead of through rows the app writes into the store. `=/api/artifacts` is the
artifact create: its `source_path` dedup bumps the one artifact that holds the app's own
report file, and the list's `source_path` filter answers whether that artifact still
exists. `permissions.agentTurns` gives the backend `ctx.turns.run_oneshot` (§ 32a) in
place of the Knowledge Library's pool, so the question planner and the report draft run
as tool-less `kirocrew-lite` turns under the app's `capabilities.spawn` row and turn
admission, with no model id named. Both host entries are exact: `/api/artifacts/*` would
admit the edit, delete, publish and sharing routes of every artifact, and `/api/knowledge`
every library route. Holding `=/api/artifacts` also admits what that path offers any app
token that declares it: the list returns the library's records, and a `source_path` the
create is given is read into the artifact when `_promote_verdict` admits it (home, the
data home, a project folder or a relocate root, sensitive paths refused). The workflow
routes are not declared. They refuse every app-owned caller ([workflows](workflows.md),
"App-owned callers"), so an entry would reach nothing, and the campaign's Dynamic
Workflow mode keeps its private `workflow_service` reach until a ruling gives an app a
run of its own. The built-in approves the entries at every start, so a builtin-owned
record, the one an adoption compares with, holds them, and the app repository declares
the same list. A record already adopted at the current pin no longer registers the
wheel copy (`builtin_released`); it updates from the repository like any installed app,
so an update that adds these entries holds them back until the owner approves them on
the app's page (§ 13).
`test/test_auto_research_host_paths.py` pins the entries, the routes they reach and the
neighbours they do not, the approved and frozen sets, E9 against the repository's list,
and `ctx.turns` on the backend's context.

**The trust prompt names the host paths.** `TrustAppModal` lists the manifest's
`permissions.api` entries outside the app's own namespace in a box of their own, as
declared, beside the boxes of the other declared grants. The box opens in plain words,
says what a chat path lets the app do when one is listed (`callsChat`), and shows the
paths below that (`hostApiPaths`; the
namespace is `/apps/<name>/...` and `/api/apps/<name>/...`, which the gateway admits
without a declaration, `_app_owns_path`). `trustGrants` carries them with the other
declared grants, so every path that opens the prompt (install, enable, update, the
local-source switch) reads them from the manifest it already holds; the official
catalog projects a declared `api` list into its rows
(`official_catalog._disclosed_permissions_manifest`, non-empty strings only), as it
does `sessionApproval`. Display only: no consent step reads it. Pinned by
`website/src/test/TrustAppModalHostApi.test.tsx` and `test/test_catalog_inventory.py`.

Writers: `apps/builtin_adoption.py`, `apps/builtin_adoption_apply.py`,
`apps/builtin_adoption_baseline.py`, `apps/builtin_adoption_checks.py`, `apps/builtin_adoption_mcp.py`,
`apps/builtin_adoption_fetch.py`, `apps/builtin_adoption_pins.py`, `apps/builtin_adoption_state.py`,
`apps/builtin_adoption_markers.py`, `apps/builtin_adoption_gate.py`, `apps/manager_adopt.py`,
`apps/agent_config_writer.py`, `apps/app_agent_tools.py` (agent tools through adoption), `apps/routes_listing.py` (the released 404), `apps/seams.py` (a frozen worker slot mode), `apps/adoption-pins.json`, `testing/harness.py`,
`scripts/adoption_pin.py`. Tests: `test/test_builtin_adoption_*.py`,
`test/integration/test_builtin_adoption_boot.py`. The rows the
dashboard reads are pinned end to end: `test_builtin_adoption_dashboard_rows.py` builds
them (and the 404 bodies for a name with no record) through the `/api/apps`
handlers and compares them with
`website/src/test/fixtures/adoptionApiRows.json`, which `adoptionApiRows.test.tsx`
renders as the notice and the legacy route.

Writers (dashboard side): `website/src/appNav.ts`, `website/src/apps/builtinIcons.tsx`,
`website/src/apps/BuiltinAppRoute.tsx`, `website/src/hooks/panelTabRegistry.ts`,
`website/src/components/InstalledAppSurface.tsx`, `website/src/components/appstore/types.ts`,
`website/src/pages/AppDetailAdoptionNotice.tsx`, `website/src/pages/AppDetailPage.tsx`,
`website/src/components/appstore/TrustAppModal.tsx`, `website/src/components/appstore/trustGrants.ts`,
`src/kiro_crew/apps/official_catalog.py` (the host paths on the trust prompt),
`src/kiro_crew/dashboard/chat_api/slot_detail.py` (an app token's slot list).

### Folding a built-in into core

A built-in that is a core feature dressed as an app does not move to a repository:
it stops being an app. Its manifest leaves `apps/builtins/`, so the App Store no
longer lists it and nothing registers it, and its name joins `_MIGRATED_BUILTINS`,
so the boot cleanup (`cleanup_migrated_builtin`, after `register_builtin_apps`)
retires the record a gateway that still shipped it left behind.

Retiring keeps everything the user had. `data/` stays where it is. `installed.json`
and `app.json` are renamed to `<file>.retired` beside it rather than deleted, so the
record stays on disk as its backup, and nothing reads a `.retired` file as an
installed app; `installed.json` goes last, because its absence is what makes the
next start a no-op. The owner's records under `member-records/` are left as they are.

When the app's enabled state was the feature's switch, `_FOLDED_BUILTIN_SWITCHES`
maps the name to the dotted `config.json` path that is the switch now, and
`apps/builtin_fold.carry_folded_switch` writes the record's state there before
the record is retired. The state is `manager_builtins.folded_switch_state`: a record
of an app that reached installs as a default-on promotion (`_FOLDED_PROMOTED_BUILTINS`,
the Command Bar) still owed that promotion reads as on unless the owner's protected
disable or the `apps` allowlist held it off; any other folded app's off record is the
user's opt-out. Every such setting defaults to what its app's `defaultEnabled` was,
on unless the name is in `_FOLDED_OFF_BY_DEFAULT`, and only a state that differs
from that default is written: an opt-out for a default-on switch, an opt-in for a
default-off one. A key already in the file is kept, because only Settings (or
`kirocrew config set`) writes it. A failed write keeps the record, so
the next start tries again instead of dropping the choice, and until the record is
retired, and while no config file holds the setting itself, the feature's own check
reads its off state too (`task_runner_off` for Task Runner, the `builtin`-origin
record only), since a gateway started without the dashboard never runs the cleanup.
The Migrate page's
removal of the same record carries the switch the same way. `kirocrew app enable <name>`
and `app disable <name>` for a name in `_FOLDED_BUILTIN_SWITCHES` write its setting
(`builtin_fold.set_folded_switch`, called by `cli_commands_app` before it asks a
gateway), so the command that worked before the fold still does; an app a user
installed under that name is its own app and takes the ordinary path.

| Former app | Switch | Where it is turned on and off |
|---|---|---|
| `command-bar` (Command Bar) | `dashboard.command_bar_enabled` | Settings > Display > View ([command-bar](command-bar.md)) |
| `projects` (Task Runner) | `taskrunner.enabled` | Settings > Display > View; every start reads it through `taskrunner_switch.task_runner_off`, which also keeps the `apps` governance allowlist deciding it under the old name |
| `channels` (Channels) | `dashboard.channels_enabled`, default off | `kirocrew app enable channels` or `kirocrew config set`, then Settings > Display > View, whose row is drawn and offered by a settings search only while it is on, as the hidden app was listed in Library only while enabled ([persistent-agent-channels](persistent-agent-channels.md)). It decides only the sidebar row and Search Everywhere result: the page and `/api/channels` were served whatever the app's state, so there is no start gate to carry and no `apps` allowlist read |

On the dashboard the page becomes an ordinary surface (`surfaces/surfaceData.ts`)
and keeps what its app row had: the nav id (the app's bare name, so the rail's saved
order and unpinned set still find it), its icon, its place in the Apps group until
the user drags the group (`formerApp`, `naturalAppGroupOrder`), and its pop-out
window (`pages/corePopoutPages.tsx`). The surface's `configSwitch` takes it off the
rail and out of Search Everywhere while its setting is off; its route stays. A
default-off switch (`configSwitchDefault: false`) reads a config not read yet as off,
so the row never flashes in before the gateway answers. The
setting's own row shows the gateway's value alone; Library no longer lists the row,
so turning the setting on also pins back a row Library had unpinned in a browser. A
built-in record the former app left behind (its cleanup could not retire it yet)
gets no rail row or palette result of its own (`appNav.appNavTarget` skips a
built-in record named in `SURFACE_FORMER_APPS`), and the old `/apps/<name>` URL
opens the surface (`AppPage`, for that record or for no record at all). An app a
user installs under the same name is its own app on both, and only the built-in
record is read by the feature's own check.

Tests: `test/test_task_runner_fold.py`, `test/test_taskrunner_switch.py`,
`test/test_channels_fold.py`,
`website/src/shell/nav/appRail.formerApp.test.tsx`,
`website/src/shell/nav/appRail.channels.test.tsx`,
`website/src/pages/settings/TaskRunnerSetting.test.tsx`,
`website/src/pages/settings/ChannelsSetting.test.tsx`,
`website/src/pages/corePopoutPages.test.ts`,
`website/src/components/commandPalette/providers/pagesProvider.configSwitch.test.ts`,
`website/src/appNav.test.ts`.

## 34. What a built-in asks of the host is the built-in's own data

The core names no built-in app. Where a shipped built-in needs something from the host
that no manifest field may ask for, the built-in declares it and the core reads it
through one seam that is empty by default (the one stated exception, core's own move
of a built-in's state out of a layout core created, is a core row keyed on the app: § 33,
"A legacy state move holds the swap"):

- **Host grants** (`apps/builtin_host_grants.py`). A package in `BUILTIN_NAMES` may ship
  a `host_grants.py` data module holding one `HOST_GRANTS` mapping: `build_rlimit` (the
  backend spawns with `RLIMIT_PROFILE_BUILD`), `backend_env_names` / `backend_env_prefixes`
  (operator-set `KIROCREW_*` variables `apps/backend.py` forwards to every backend),
  `config_top_keys` (`config/validation._APP_OWNED_TOP_KEYS`), `strict_internal_paths`
  (folded into `server_internal_paths._STRICT_INTERNAL_API_PATHS`) and `relay_credential_paths`
  (`dashboard/kiro_relay/limits._LOCAL_CREDENTIAL_EXACT`). The loader looks for the file on disk
  before importing, so a built-in that grants nothing is never imported, and it reads
  the rows once per process. A row may grant only its own app (`app` must be the
  package's installed name), every path must sit under that app's own
  `/api/apps/<app>/` or `/apps/<app>/` namespace and not end in `/` (the strict tier
  also admits an entry's children, so a row names leaf verbs), and a forwarded variable must be a
  `KIROCREW_*` name; a malformed row raises at load, so a grant cannot silently stop
  applying. Only `BUILTIN_NAMES` is read: an installed or registry app can claim none
  of this, whatever its manifest says.
- **Agent-template placeholders** (`bridges_agents._placeholder_values`). Every app,
  installed or built-in, gets the fixed host set of `apps/agent_template_values.py`:
  `{APP_ROOT}` (the root its agents register from), `{APP_DATA}` (`apps/<name>/data`,
  named, never created), `{UV_BIN}` (`env.resolve_uv`), `{HOST_PATH}` (the gateway's
  `PATH`, plus the directory of a `soffice` that `soffice_discovery` finds at a fixed
  Windows root while `PATH` misses it) and `{PATH_SEP}` (`os.pathsep`). The set is
  frozen public App Kit surface, the same for every app and pinned by
  `test_every_value_is_derived_from_the_data_home_and_the_root`: a new name is a change
  to this contract and to the app-author table, never one app's request. LibreOffice
  is the one host tool `{HOST_PATH}` carries off `PATH`, because the core locates it
  for its own file-panel slide previews (`soffice_discovery`, below); a host tool the
  core does not itself use is the app's to find. A value the
  host cannot compute (no `uv`, an empty `{HOST_PATH}`) is left out. The three that
  name no app come from one function, `agent_template_values.host_values`, which the
  renderer and the backend SDK's `agent_template_host_values` (level 18, §40) both
  call, so an app that states the contract reads what is rendered. Every value is
  computed in the gateway and none is read from a file, and rendering grants nothing:
  the rendered config passes through the same MCP policy, tool ceiling and
  auto-approve strip as one naming no placeholder. A built-in may also ship
  `agent_placeholders.py` with a `placeholder_values()` that adds its own; a result
  that is not a `{"{NAME}": str}` mapping is refused whole. While its wheel copy is the
  one registering, every value is taken. For a released name (§33) the module is
  imported only when a template names a placeholder outside the host set, and only
  those names are taken from it, and a tree naming the host set alone never imports
  it, so it keeps registering once the package leaves core. No shipped built-in has
  the module today: PPTX Maker's, the one that did, left core with its package. Its
  adopted tree names the host set alone; a tree adopted at its earlier pin `8fa8a42`
  (pinned on main for under a day, in no release tag) names the built-in's own
  `{ENGINE_ROOT}` family. The module spelled those four in host placeholders
  (`HOST_SPELLINGS`) and the release that deleted it froze the spellings into the pin
  row, so a record adopted under pin trust takes them from the row and keeps its
  agents (§ 33, "The row carries the copy's own agent placeholders"). A placeholder no
  source computes leaves the template unrendered and the agent unregistered. Tests:
  `test/test_app_bridges_agent_configs.py` (`TestABuiltinsOwnPlaceholderModule`, on a
  fixture package, and `TestATreeAdoptedAtAnEarlierPinOnceThePackageLeft`) and
  `test/test_builtin_adoption_placeholder_spellings.py`. App authors:
  `docs/app-kit/manifest-reference.md` "Host paths in an agent file".

A capability the core itself offers lives in the core, and an app that needs it too
reaches it there rather than the other way round: the file panel's slide previews find
`soffice` (and its install hint) through `kiro_crew.soffice_discovery`, the only copy
in the repository.
`test/test_core_dev_fleet_pptx_maker_decoupling.py` fails, through the shared scan in
`test/core_app_independence.py`, on any core module or script that imports Dev Fleet
or PPTX Maker.

Writers: `apps/builtin_host_grants.py`, `apps/bridges_agents.py`,
`apps/agent_template_values.py`, `apps/builtin_adoption_baseline.py`,
`apps/builtins/dev_fleet/host_grants.py`. Tests: `test/test_app_agent_template_values.py`,
`test/test_builtin_adoption_placeholder_spellings.py`.

## 35. Desktop window host: app-declared windows and shortcuts, no app code in the shell

An app reaches the Electron desktop shell only through its manifest `desktop` block.
The shell's window host serves that block for every app and names none: it never
imports or runs app code in the main process. This is the seam a desktop app such as
Mochi or Crew Companion moves onto (owner ruling, #26967, 2026-11-07, item 5; the
spanning overlay and the background window are the 2026-11-13 ruling's item 3, comment
6841699202: "decide directly; users' normal use must not be affected; grant what is
needed").

**The declaration.** `desktop.windows` (1 to 4) and `desktop.shortcuts` (0 to 4).
A window has an `id` (`^[a-z][a-z0-9-]{0,31}$`), an `entry` (a `.js`/`.mjs` path under
the app's `ui/` directory, the base `contributes.panelTabs[].entry` uses, contained
against the app root at install), a `kind` and optional `openOnEnable`. The kinds are a
closed set. An `overlay` covers the display under the cursor: frameless, transparent,
always on top, on every workspace, invisible to screen capture, non-focusable outside
Windows, and click-through except over the hit regions its page reports. With
`displays: "all"` (default `"cursor"`) it spans every display instead, with one avatar
the shell hands between them (below); an app has at most one such overlay. A `panel` is a
frameless always-on-top window of a declared `width` (160 to 1600) and `height` (120 to
1200) at `bottom-right`, `top-right` or `center` of that display's work area, optionally
`transparent`, with an optional `gutter` (0 to 48): the transparent margin around the
card it draws, which placement beside an anchor leaves out. A `background` window is a
page that is never shown: 16 by 16, never on screen, invisible to screen capture, never
throttled, at most one per app. It owns work that must outlive any one display (a
notification socket, a reminder poll). A shortcut has an `id`, an `accelerator` and the `window` it is
delivered to, and optionally `platformAccelerators` (`macos`, `windows`, `linux`): a
different default on the platforms it names, `accelerator` being the default elsewhere
(a desktop pet's defaults differ per platform: `CommandOrControl+Shift+M` on macOS,
`Alt+Shift+M` elsewhere, because `Ctrl+Shift+<letter>` is taken there). Every
accelerator, each platform's included, must hold two different modifier keys on every
platform (counted per platform: on macOS `CommandOrControl`, `Command` and `Super` are
one key, elsewhere `CommandOrControl` and `Control` are), so at least one is not Shift,
and one letter, digit, F-key, arrow or Space, so no app can take a single-modifier
chord such as copy or paste; two spellings of one chord are one chord, and no two
shortcuts share a default on any one platform.
Anything else is an install refusal (`apps/desktop_manifest.py`), the block is in
`signing_payload`, and built-in discovery keeps it. The shell re-checks every rule
(`website/electron/app-window-host-rules.js`) and drops a declaration it refuses whole,
because it must not trust a gateway of another version.

**The lifecycle.** `app-window-host.js` runs a 5-second reconcile on `/api/apps` with
the dashboard window's credential chain, the same answer shape Crew Companion's loop
reads: only an app the gateway did not skip at boot is served, and an app switched off
on this computer's gateway only from a crew (below). It opens each `openOnEnable`
window, registers each shortcut, and closes and releases everything for an app that is
disabled, gone, or whose declaration changed. A cached link token is re-resolved
once it is 240 s old, before the gateway's 300 s link window refuses it
(`website/electron/link-token-age.js`); a borrowed session cookie is never aged out.
A probe that is refused is still re-resolved once; one that cannot be answered leaves
every window and shortcut as it is.
An update install suspends the host with Crew Companion and resumes it if the install
does not proceed. A shortcut is never given to an app when the shell's own owners
(the summon hotkey, Mochi) are configured for it, held right now or not: each records
its configured chords in `website/electron/shell-shortcut-reservations.js` (Mochi's
even while it is disabled, the summon hotkey's on every rebind), the host refuses a
reserved chord, and a reservation of a chord an app holds releases it synchronously,
before the owner's own `register()` runs. One hand-over: an owner that is an app's own
shell code reserves `{ app: true }` under that app's id, and the host serving the app of
that id may bind those chords, so an adopted copy is not refused its own; every other
app still is, and an owner that is no app (the summon hotkey) is never handed over,
whatever an app is named. An owner opts in only once its own code stands down for the
copy the host serves, or both would register the same chords and whichever came second
would get none: Mochi's reservation stays plain until its built-in steps aside. A chord another app or another program holds
at that moment is not taken either: the app holding a chord keeps it for as long as it
still declares that binding, whatever order the app list arrives in, and an app enabled
later that declares the same chord gets it only once the holder lets it go. Each
refusal is logged once. A press opens its
window if it is closed and delivers the id once the page is ready. A panel takes focus
only when a user action opened it (a shortcut, or `open()` from another of the app's
windows); one opened for `openOnEnable` is shown inactive, and an overlay never takes
focus unless its page asks.

**Off here, served by its crew.** An app the operator switched off on this computer's
gateway is still served while the crew its windows were pointed at (`gatewayChoice`,
below) has it on, the rule a built-in's own shell code follows (Mochi's pet keeps a
remote crew's Mochi while the local one is off, mochi.md). Switching an app off
stops its backend work on that gateway; it does not take away windows another gateway
serves. `desktopDeclarations(rows, log, {disabledToo: true})` lists such an app with
`enabledHere: false`, from the declaration and the approvals installed here, and
`servedDeclarations` serves it only when this computer's gateway approved
`gatewayChoice` for it, a crew is stored, and that crew answered this tick (the same
resolve as below: connected, the app on there, every window declared there,
`gatewayChoice` approved there). A non-answer (the crew's `/api/apps` or core's
registry check of a reused target) keeps the crew it was already on only while one of
its windows is still open or a background page of it waits in `respawnDue`, and then
keeps only those: the app is held for that tick,
and `createWindow` creates none of its windows, so no `openOnEnable` window, shortcut
press, `open()` or display copy appears, and a background page that dies waits in
`respawnDue` for the tick that can tell: a yes reopens it, a no drops it. Not knowing therefore never creates a window
for an app that is off here; a definite no (the choice is this computer, the crew went,
the app is off there) closes its windows and opens nothing here. Its windows get what
the app holds on both gateways, as any crew-served window: `screenCapture` is granted
this computer's screen and `localFiles` acts on this computer's files, and its
shortcuts are registered here. Switching an app off on this computer therefore stops
its windows only once no crew they were pointed at still has it on; choosing this
computer for them, or switching it off there, stops them. An app not installed here,
or skipped at boot here, is served nothing: the host needs this computer's declaration
and approvals.

**One avatar across every display.** A spanning overlay gets one copy per display,
each covering that display's bounds; the avatar lives on exactly one, the active copy
(`website/electron/app-window-span.js`). The active display is the one remembered for
that app window, else the display under the cursor, else the primary; it is kept when a
display is plugged in (which gets a copy of its own) and handed to a surviving copy when
its display goes. On a display change the copies for the displays that exist open
before the ones whose display went close, so removing the only display every copy was
on (an undock) moves the window instead of closing it. Every other copy is told
`{active: false}`, stays click-through and
draws nothing. The avatar moves only by drag: right after a press the shell saw in it, the active copy calls
`beginDrag({offsetX, offsetY, width, height})`, every copy then takes the pointer until
the release, whatever regions it reports meanwhile (so whichever display sees the
release can call `endDrag()`), and hears `onDrag("start")`,
and the shell follows the global cursor at 16 ms, streaming `("move", x, y)` to the
active copy. A crossing into a display that has a copy hands the avatar over at the
crossing point: the old copy hears `{active: false}`, the new one
`{active: true, x, y, dragging: true}`. A display with no copy yet keeps the avatar on
its own display. The box may hang half its width off the left or right edge, never off
the top or bottom. The release, or a 10-second safety stop, settles one last crossing,
sends `("end", x, y)`, returns every copy to click-through and records the display, in a
0600 `app-window-displays.json` in the shell's own data directory. A copy that loads
mid-drag adopts the drag in flight, and one opened mid-drag on a plugged display takes
the pointer and hears `onDrag("start")` when ready. A drag released over a copy still
loading settles there: that copy's activation, when ready, is `{active: true, x, y}`.

**Between an app's windows.** A page reaches another window only through the host and
only within its own app. `send(id, message)` delivers one JSON message (64 Ki characters of JSON at most)
to a window the app declares that is open; to the active copy of a spanning overlay,
held in order (32 at most) until it is ready and following the avatar across a hand-off.
`broadcast(message)` reaches every other ready window of the app, every copy included.
Each page hears `onWindowChange(id, open)` when another of its app's windows opens
(again, when a user brings an open panel forward) or closes, and on load hears which are
already open. `close(id)` closes another of its app's windows and `closeAll()` all of
them (the next tick reopens what is declared `openOnEnable` while the app is served).
`open(id, {anchor})` opens a panel beside a box in the opener's page pixels: to its right
when the box's centre is on the left half of the work area, else to its left, the card's
top level with the box's, clamped 8 px inside the work area, 12 px from the box, with the
gutter outside it and the panel no bigger than that work area
(`website/electron/app-window-placement.js`, the one copy of that maths:
the built-in companion's `crew-companion/panelPlacement.js` re-exports it). Such a panel is on every
workspace, a panel already open is moved there and brought forward, and the panel hears
`onPlaced({side})`. A transparent panel has no native shadow.

**Per machine: shortcut bindings.** What the host keeps per app on this computer is
`website/electron/app-window-prefs.js`, in the shell's own 0600 `app-window-prefs.json`
(a store that cannot open leaves the host on an in-memory one). It lives in the shell,
not on a gateway, because a window's `localStorage` is its gateway origin's and the
same app's window may be served by another crew; that is ruling 5 of #26967 comment
6713005850 (the window seam's global shortcuts), the gap #36349 left under "Not a goal".
A page gets no generic per-machine store: the per-machine facts a built-in kept
(Mochi's are the crew it shows and the rebinds) are the gateway choice and the
bindings, and a built-in hands its own over from its own shell code (below), so the
host carries no import of a store another program wrote:

- A shortcut binds at the user's chord for it, else at its declared default for this
  platform; `""` leaves it unbound. A binding the chord rules refuse falls back to the
  default, and where a binding lands on another of the app's shortcuts' defaults the
  binding keeps the chord and the other waits until the user moves one. The app's own
  Settings page lists them (`shortcuts()`) and rebinds one (`setShortcut(id,
  accelerator)`, `""` to unbind, `null` for the default) only for a shortcut the app
  declares, only while the user is acting in that window (the 2 s press rule below),
  only to a chord the manifest's rule allows and no other of the app's shortcuts is on.
  A chord other than that shortcut's declared default must be one the user pressed in
  that window within those 2 s: the shell reads the press from Electron's
  `before-input-event` (`keyDown`, not a repeat; the key from its position or its
  character, the modifiers as the keys they are on this platform,
  `keyPressChords`/`pressedChord` in `app-window-host-rules.js`), one press answers one
  request, and anything else is refused `not-pressed`. So the page records the user's
  choice and never picks a chord itself, and the only chord no press chose is the one
  the publisher signed. The new chord (the default, for `null`) is registered for the
  shortcut before the binding moves and the old chord is released, so a chord a shell
  owner reserves, another app or another program holds leaves the previous binding and
  the chord it held: a refusal never frees the old chord for another app declaring it.
  The host reads each store key once and keeps it in memory (it is the only writer), so
  `shortcuts()` touches no disk.
- Kept by app name, the way core keeps the app's `data/`: the default uninstall keeps
  it and a reinstall under the name gets it back (`manager_uninstall.uninstall_app`,
  `keep_data=True`), so an app missing from one listing (a damaged record is skipped)
  loses nothing. An explicit purge removes `data/` but not this store: the shell is not
  told of it.

**What a window the user is acting in may ask of the shell.** `showSession(slotKey)` raises the
dashboard window and routes it to that session (`/chat?sid=`), or only raises it for
`""`, and resolves true only when the dashboard is there to show it, so a caller keeps a
notification it could not act on (`website/electron/dashboard-session.js`, the same
check the kirocrew:// deep link uses). A window a crew serves (`gatewayChoice`) names a
session on that crew: the crew comes from the window's own target, never the page, and the
dashboard gets the crew link's route (`/chat?crew=<id>&crewSid=<key>`, refused before the
window moves when the key or id fails the crew link's rules), so a crew's key never opens a
same-named local session; true there means the dashboard has the link, which can still
refuse it as a crew link is refused. `openExternal(url)` hands an `https:` link to the
OS browser and nothing else. Both move the user's focus, so each is answered only while
the user is acting in the sender: the shell saw a mouse or key press start in that window
within the last 2 s (Electron's `input-event` `mouseDown` or `rawKeyDown`, not a release or
a key repeat, which page script cannot synthesize; never the regions or focus a page can
set), and one press answers one request. A background page may do neither, and a window
it opens does not take focus and takes no anchor (its page is never on screen).

**The window.** Each window is created by the host with `contextIsolation`, `sandbox`,
no Node, no webview, `app-window-preload.js` as its preload, window.open denied, and
navigation and redirects pinned to its own document: the host's
`/popout/desktop/<app>/<id>` route on the gateway origin, loaded with no credential in its
address: when the host holds a link token, it signs the window's session in first, as the
dashboard window's load does (`loadDashboardWithToken`). `main.tsx` renders that path
with `website/src/desktopWindow/DesktopWindowRoot.tsx` instead of the dashboard: it
requires the shell bridge naming that app and window, reads the app row, and mounts the
declared `entry` through `AppHost` (§18) with `onFailure`, so a bundle that fails or
throws renders nothing and closes the window. A browser tab on the same path has no
bridge and renders nothing. A window is shown only when its page calls `ready()`, and a
main-frame error document or transport failure is latched hidden (§6) until a later
answered tick reloads it. A crashed page is closed; an `openOnEnable` one is reopened at
tick cadence. A background page that dies, or closes itself, is reopened at once while
its app still declares it, at most once per tick interval; one that dies again sooner is
reopened by the next tick, `openOnEnable` or not, unless it was closed on purpose in
between (by `close(id)` or `closeAll()`), so a crash loop runs at tick cadence.

**The bridge.** The page gets `window.kirocrewDesktopWindow`: `level` (3), `app`,
`window`, `kind`, `ready()`, `close(id?)`, `open(id, options?)`, `setHitRegions(rects)`,
`setFocusable(bool)` and `onShortcut(cb)`; level 2 adds `closeAll()`, `send`,
`broadcast`, `onMessage(cb(from, message))`, `onWindowChange`, `onPlaced`, `onActive`,
`beginDrag`, `endDrag`, `onDrag`, `showSession`, `openExternal`, `capabilities` (the
window's served capabilities) and the capability calls below;
level 3 adds `shortcuts` and `setShortcut` (above). The identity is informational: the host
resolves every message to the window that sent it, from its main frame, still showing
its own document, and acts only within that window's own app declaration. A page can
open only a window its own app declares, shape (hit regions, focus) only an overlay, and
nothing from a sender the host did not create. Hit regions are at most 16 finite boxes
in page pixels at the page's zoom; anything else leaves the overlay click-through.

**Capabilities.** Beyond shaping its own windows, a page may ask the shell for three
things, each only when its app names it in `permissions.desktopCapabilities` AND the
owner approved it (owner ruling, #26967, 2026-11-13, comment 6841699202, item 3):
`screenCapture`, `localFiles` and `gatewayChoice`, a closed set mirrored in
`apps/desktop_capabilities.py` and `app-window-host-rules.js`. The declaration is a grant
family of the app's approved-grants set (`point_grants.register_permission_grants`,
explicit-only): an install approves what it declares, an update that adds one holds it
back until the owner approves it on the app's page, a set stored before the key existed
approves none, and a built-in's packaged declaration is approved. The trust prompt
(`TrustAppModal`), the official catalog's pre-install projection, the detail page and the
CLI install summary show it. The app row carries `desktopCapabilitiesGrant: {approved,
staged}`; the shell serves `declared ∩ approved` and nothing for a row without it (a
gateway that predates the key). Every call is resolved to its sender as above, re-checked
against the app's current declaration, and refused otherwise; a window whose app's served
set changes is closed, so a withdrawn capability leaves no window opened with it.

- `screenCapture`: the window's webContents is registered with `capture-trust.js` on the
  origin it loads, so the default session's display-media handler grants it a screen; any
  other hosted window is refused by that module's first leg.
- `localFiles`: `revealFile(path)` and `openImage(path)` run `app-local-files.js`, the one
  copy of the rules Mochi's shell windows use too: reveal only an existing regular file;
  open only a regular file whose resolved path carries an image extension, through
  `openPathHardened`. A path is a string of at most 4096 characters with no NUL. Both
  refuse a UNC name (a path that starts with two separators, such as `\\host\share\x`)
  before any file-system call, as `context-menu.js` does, since on Windows a `stat` of
  one opens an SMB session to the host it names.
- `gatewayChoice`: `listGateways()` and `chooseGateway(id)` run `app-window-gateways.js`.
  The choice is kept per app in the shell's store (`appWindowGatewayChoices`), never on a
  gateway. A crew is a target only when core reports its tunnel connected, core's
  connected-only `POST /api/instances/<id>/connect?only_if_connected=1` hands back its
  token (checked under the manager lock, so a disconnect is never undone), and that
  crew's `/api/apps` says the same app is enabled and its manifest there declares every
  window this computer opens (an older one that lacks one would close it on load) and
  its owner there approved `gatewayChoice` (a crew-served window without it could never
  call `chooseGateway` to come back, so such a crew lists as `appEnabled: false`); the
  windows then load the crew's own `/popout/desktop/<app>/<id>` and their navigation is
  pinned to that origin. A window a crew serves gets only the capabilities the app holds
  on BOTH gateways (declared and approved here, and in that crew's own
  `desktopCapabilitiesGrant`), so another gateway's bundle never gets one that gateway did
  not approve; the crew's set is re-read whenever the crew is re-resolved, and a window
  whose served set changes is closed. A definite no (feature off, id gone, not connected, app off
  there, a window missing there, `gatewayChoice` not approved there) falls back to self; a
  non-answer changes nothing, so the app keeps the target it has (this computer's
  gateway until a crew answers). A resolved crew is reused for 60 seconds, only while the app
  declares the same windows here (a window added here is checked against the crew first), and a listing for 10,
  but a reused crew is re-read from core's registry on every tick, and before any window
  signs in to it and again before that window's page loads or reloads from it: a
  disconnect frees its local port for the next crew to connect,
  so a crew no longer connected on that port is dropped (its windows close and re-resolve)
  and is never sent the token minted for it. The shell
  never opens a tunnel and the page never sees a host name, port or credential.

**Levelling.** The bridge is versioned by its own `level`: an app feature-detects the
bridge and checks `level` before a level 2 call, and a shell of either age drops a
declaration its rules do not know whole, so nothing opens. The manifest grammar is App
Kit seam level 7 (`APP_SDK_LEVEL`): a gateway below it refuses `displays`, `gutter` and
`background` at install, so an adoption pin of an app that declares them needs
`minAppSdkLevel` 7. Level 2 also adds `capabilities`, `revealFile`, `openImage`,
`listGateways` and `chooseGateway`; their gateway half (the `permissions.desktopCapabilities`
key and its grant row) is level 7 too, and a gateway below it sends no
`desktopCapabilitiesGrant`, so the shell serves no capability. Bridge level 3 adds the
shortcut calls; their manifest half, `platformAccelerators`, is App Kit seam level 8,
sharing that level with `credentialMasks` directory entries (§37) and
`useHostSessions` (§18j), so a gateway below it refuses it at install and
`scripts/adoption_pin.py` maps it to 8.

**Shown at install.** A registry row carries the manifest's `desktop` block under
`manifest` (`registry_pipeline/manifests.py`), and the trust prompt lists the shapes it declares (an overlay,
one spanning every display, panels, a background page, global shortcuts) in its own box
(`website/src/components/appstore/TrustAppDesktopBox.tsx`, read by
`desktopRequest.ts`), with the grants, so the operator sees what will run on the desktop
before saying yes.

**What still runs in the shell.** Mochi and Crew Companion keep their main-process
windows until each moves onto this seam (§9). Every shell behaviour Crew Companion's
`website/electron/crew-companion/` gives its avatar (one avatar across displays with
drag hand-off, the hidden notification owner it relays through, the panel beside the
avatar, the gallery, opening a session, opening an https link, turning itself off) has
a generic counterpart above, so its own repository's copy needs no main-process code;
the built-in keeps its windows until that copy is adopted, so nothing changes for a
user before then. Once the gateway's row for the name is no longer
`origin: "builtin"` (an adopted copy is a registry record), the built-in's reconcile
reads it as `released` and closes its windows whatever the row's enabled flag says, so
the copy's own windows never run beside a second avatar and a second notification
owner; a row with no `origin` (a gateway older than the field) is the built-in's, as
before. Before the host starts, the built-in's own `initCrewCompanion` copies the display
the built-in avatar last lived on (its userData `crew-companion-pet-position.json`) into the host's
`app-window-displays.json` under `crew-companion/pet`, the avatar window the app's
repository declares, and records the value copied (`crew-companion-display-handoff.json`);
it copies again at a later start only while the host's entry still holds that recorded
value, so a move of the built-in avatar before adoption reaches the host and a display
the host chose itself after adoption is never overwritten
(`crew-companion/displayHandOff.js`). A multi-display user finds the avatar where it
was. Both live in the built-in's own shell directory and leave with it. Its dashboard-routing check lives in `dashboard-session.js`,
which the built-in and the kirocrew:// deep link share. At every start, before the host is created, its `initMochi` copies the crew the pet
shows and the user's rebinds from its `mochi-machine.json` into the host's gateway
choice and bindings for `mochi` (the ids its repository declares: `toggle-window`,
`hide-all`, `screen-capture`; a chord at the built-in's default is no binding, and a
rebind the host's rules refuse keeps the host's default), recording the value copied
under `mochi.hostHandOff` in its own store. It copies again only while the host still
holds that recorded value (or, before any copy, holds nothing of its own), so a change
in the built-in before adoption reaches the host and a choice the user makes through
the host (a reset, "self", a new chord) is never overwritten
(`mochi/hostHandOff.js`, the same rule as Crew Companion's display hand-off). It
lives in Mochi's shell directory and leaves with it. Mochi's manifest already declares the three
capabilities its shell code uses (the wheel copy first, so an external Mochi declaring
them is no widening), and its reveal-file and open-image handlers run `app-local-files.js`.
`website/electron/test/app-window-host-independence.test.js` pins the host free of
every built-in name and of app-owned shell code, and pins the app-owned shell
directories and `main.js` requires as rows that only shrink.

**Built-in shell code stands down for a record the host serves.**
`hostOwnsAppWindows(rows, name)` (`app-window-host-rules.js`) answers whether the host,
not an app's own built-in shell code, owns that app's windows on the gateway that sent
`rows`: `true` exactly when that gateway's record for it carries a manifest `desktop`
block, on or off there, whether or not this shell's rules accept the block; `null` for
an unreadable body. It is keyed on the record, never on a name the host knows. Every
app-owned shell directory asks it before it draws (pinned by
`app-window-host-independence.test.js`): Mochi's probe of this computer's gateway
answers `hosted` and its reconcile takes the full teardown, a remote pet included,
and a remote crew whose Mochi record the host owns reads as a definite no for the
built-in pet (`instanceGate.parseMochiEnabled`), so it stays on this computer; Crew
Companion's `probeEnabled` reads such a record as `released`, as it reads a record
whose `origin` is not `builtin`, and closes its windows on or off. The built-in records
declare no `desktop` block, so for every current user the built-ins serve their apps
exactly as before, and an adopted record that declares one is served by the host
alone. The shell and gateway versions combine as follows. A gateway that predates the
block sends none, so a new shell's built-in code serves as before. A block a shell's
rules refuse (a newer grammar) still counts, so that shell shows nothing for the app
rather than its built-in windows over a record that no longer ships their pages. A
shell older than this rule reads the record by name: every stable shell before it has
no window host, so it never draws both, while a 0.13.0 pre-release shell that has the
host could; an adoption pin that replaces a built-in with shell code by a record that
declares `desktop` therefore waits for the release that carries this rule. A
built-in that stands down keeps the chords it is configured for reserved
(`shell-shortcut-reservations.js`), so the host still gives none of them to an app.
Neither this rule nor serving an app that is off here changes the manifest grammar,
the gateway or a bridge call, so `APP_SDK_LEVEL` and the bridge `level` are unchanged:
both are how this shell reads rows every gateway already sends.

**Crew Companion is adopted onto its own repository.** The wheel pins Crew Companion
(`apps/adoption-pins.json`, § 33) at `KiroCrewCaptain/kirocrew-app-crew-companion` with
`minAppSdkLevel` 7, the level of the `displays`, `background` and `gutter` its
`desktop.windows` declare ("Levelling" above). `scripts/adoption_pin.py` does not scan
the window grammar and accepts a lower level, so 7 is set by hand. A host whose record
is builtin-owned swaps it in place onto that tree at a restart, enabled or not, keeping
`data/` (reminders, settings, stats, imported avatars and their colours), the approved
grants and `enabled`; the rail keeps `/crew-companion` and the `Ghost` glyph, and the
wheel copy's `version` is the pinned one (D12). The repository declares the same
`permissions` as the wheel copy and no `credentialMasks` or `desktopCapabilities`, so
E9 holds nothing back; its four windows are the ones the built-in's shell code draws
(the avatar on every display, the background notification owner, the panel and the
gallery). A newer gateway can meet an older shell: the desktop app's bundled gateway is
never newer than the app, but one installed separately, run as a service or reached over
a tunnel updates on its own. Over an adopted record, a shell without the window host
(0.12 and earlier) draws the built-in windows from the pages the wheel still ships at
`/app-windows/crew-companion/`, over the adopted routes. A 0.13.0-rc.1 shell's host
refuses `displays`, `background` and `gutter`, so it drops the declaration whole and
hosts nothing, and its built-in draws as before. From 0.13.0-rc.2 on, the built-in
stands down on the record's non-`builtin` `origin`, and with this rule on its
`desktop` block too, and the host draws the copy's windows. No shell draws both, and
none draws anything while the app is off, so this pin does not wait for a later shell.
The wheel's window pages are what the older shells draw, so they stay until no supported
shell lacks a host that accepts the block. A fix to the app lands in that repository
first; a change to the wheel copy needs its `App repo:` line.

**Mochi is adopted onto its own repository, with no `desktop` block.** The wheel pins
Mochi (`apps/adoption-pins.json`, § 33) at `KiroCrewCaptain/kirocrew-app-mochi` with
`minAppSdkLevel` 28: the pinned tree reaches the gateway only through the backend SDK
and the app context, and its stdio server (`serve_mcp_tools`) and reach policy
(`neutralizeAmbient`, §3.2) are level 28. The wheel ships no copy of the app ("A pin row
with no wheel copy", § 33): the row's `deletedCopy` keeps the deleted copy's
`permissions` (the three desktop capabilities and `mcpInventory` included), its grants,
its `mcpServers` and its agent names, so E9 and E10 read those. A host whose record is
builtin-owned swaps it in place onto that tree at a restart, enabled or not, keeping
`data/` (the watch list, the plan, the pins, the stats, the settings with their colour
maps, the imported packs), the approved grants and `enabled`; the rail keeps `/mochi`
and the `Cat` glyph. The repository declares the same `permissions`, agents, skills and
`mochi` MCP server name as the deleted copy, the server started from the tree
(`python3 backend/mcp_launch.py`, the E10 shape), and it declares no `desktop` block.
Mochi's own shell code (`website/electron/mochi/`) finds the record by name and
`enabled` on every shell before this rule, so a declared overlay would be hosted beside
the built-in pet on 0.13.0-rc.2, rc.3 and the `release/0.13.0` line (and on rc.1 for a
block without `displays` or `gutter`); on a shell with this rule the built-in would stand
down while its plain reservation (above) keeps the host from binding the copy's
shortcuts. Without the block, every shell draws exactly what it drew for the built-in
record: the pet, the panel and the three shortcuts, from the window pages the wheel ships
at `/app-windows/mochi/`, over the adopted routes, which are the deleted copy's table;
`hostOwnsAppWindows` answers false and the host serves nothing for Mochi. Moving the
windows onto the host waits for a shipped shell that carries this rule, for Mochi's
reservation handed over with `{ app: true }`, for its five windows on a seam that takes
four, and for `platformAccelerators`; the repository's `PORTING.md` keeps that list.
Until then the wheel's window pages and Mochi's shell code stay. A fix to the app lands
in that repository; a change to the window pages that needs one names its `App repo:`
line.

Writers: `apps/desktop_manifest.py`, `apps/desktop_capabilities.py`, `apps/manifest.py`,
`apps/manifest_sections.py`, `apps/discovery.py`, `apps/point_grants.py`,
`apps/manager_lookup.py`, `apps/official_catalog.py`, `apps/permissions.py`,
`apps/app_sdk_level.py`, `apps/registry_pipeline/manifests.py`, `website/electron/app-window-host.js`,
`website/electron/app-window-host-rules.js`, `website/electron/app-window-preload.js`,
`website/electron/app-window-span.js`, `website/electron/app-window-placement.js`,
`website/electron/app-local-files.js`, `website/electron/app-window-gateways.js`,
`website/electron/app-window-prefs.js`, `website/electron/shell-shortcut-reservations.js`,
`website/electron/mochi/hostHandOff.js`,
`website/electron/dashboard-session.js`, `website/electron/main.js`, `scripts/adoption_pin.py`,
`website/electron/mochi/index.js`, `website/electron/mochi/instanceGate.js`,
`website/electron/crew-companion/index.js`,
`website/src/desktopWindow/desktopWindowTarget.ts`,
`website/src/desktopWindow/DesktopWindowRoot.tsx`, `website/src/components/AppHost.tsx`,
`website/src/components/appstore/TrustAppDesktopBox.tsx`,
`website/src/components/appstore/desktopRequest.ts`, `website/src/app-sdk/sdkLevel.ts`,
`website/src/main.tsx`, `website/src/components/appstore/TrustAppModal.tsx`,
`website/src/components/appstore/desktopCapabilities.ts`,
`website/src/pages/AppDetailGrantBoxes.tsx`, `website/src/pages/AppDetailPage.tsx`,
`website/src/pages/appDetailPageStagedGrants.ts`.
Tests: `test/test_app_manifest_desktop.py`, `test/test_app_desktop_capabilities.py`,
`website/electron/test/app-local-files.test.js`,
`website/electron/test/app-window-gateways.test.js`,
`website/electron/test/app-window-host.test.js`,
`website/electron/test/app-window-host-span.test.js`,
`website/electron/test/app-window-host-prefs.test.js`,
`website/electron/mochi/test/hostHandOff.test.js`,
`website/src/test/TrustAppModalDesktop.test.tsx`,
`website/electron/test/app-window-host-rules.test.js`,
`website/electron/test/app-window-preload.test.js`,
`website/electron/test/app-window-host-independence.test.js`,
`website/electron/mochi/test/instanceGate.test.js`,
`website/electron/mochi/test/instanceSwitchRules.test.js`,
`website/electron/crew-companion/test/hostStandDown.test.js`,
`website/src/desktopWindow/desktopWindow.test.tsx`,
`website/src/test/AppHostCoverage.test.tsx`.

## 36. An app's worker auto-approve grant is declared, its own, and under the ceiling

An app that runs an agent session with nobody watching (Issue Radar's unattended crews)
needs that session's tool calls approved without a person clicking. The grant behind it
is a `SafetyOverride` scoped grant on the slot's `_trust_scope`, which
`chat_turn/tool_approval._slot_is_trusted` re-checks on every approval and which is never
cached as a session policy (section 23). `apps/worker_auto_approve.py` is the App Kit
seam for such a grant held without a worker-slot lease, and it names no app. It is not
the only path to one: a section 23 lease taken with `acquire_worker_slot(trust=True)`
mints the same kind of grant on its leased slot with no manifest declaration, no owner
approval and no `revoke_app` tracking, so the guarantees below are this seam's, not the
platform's.

- **Declaration.** `permissions.workerAutoApprove: true` (the literal `true`; anything
  else declares nothing). `build_app_context` populates `ctx.auto_approve`, a
  `WorkerAutoApprove(app)`, only for a manifest that declares it. The flag reaches the
  hook context as declared: `approved_manifest_permissions` filters only the entry-list
  families, and every `hold` reads the owner's approval itself. A built-in whose
  routes hook takes no context builds the same object itself; the checks are the same.
- **Operator-visible.** The trust prompt (`TrustAppModal`) shows it in its own box
  beside `sessionApproval`, from the installed manifest or from the official catalog's
  pre-install projection (`official_catalog._disclosed_permissions_manifest`). The app's
  detail page lists it with the other permissions, and the CLI install summary
  (`permissions.format_permissions_summary`) names it.
- **Approved like an API path.** It is the `workerAutoApprove` grant family (one entry,
  `ownSlots`) of the app's approved-grants file, registered through
  `point_grants.register_permission_grants`. An install approves what it declares; an
  update or re-registration that ADDS it is held back, the row's
  `workerAutoApproveGrant` reads `{approved: false, staged: true}`, and the detail
  page's "Approve new permissions" sends `grantsConsent.workerAutoApprove = ["ownSlots"]`.
  A built-in stores no approved-grants file, so its packaged declaration is approved.
- **Re-read on every grant.** `app_holds_worker_auto_approve(app)` reads the live
  manifest, the approval and the record's `enabled` (in that order), and fails closed.
  `hold` checks it before the mint and again after it, so a disable that lands between
  the two leaves no grant.
- **Only the app's own slots.** `hold(slot, name, ttl_secs=...)` refuses a slot whose
  `_app` is not the app (another app's, a person's, a cron job's) and a slot already
  carrying another holder's scope. `release_slot` clears only the app's own slot, and
  deactivates a scope only inside the app's namespace.
- **Only the app's own scopes.** The key is `app:<app>:grant:<name>:autoapprove`, built
  by the seam from a name of 1-128 `[A-Za-z0-9_.-]` characters (first alphanumeric), so
  an app can neither mint, renew nor revoke a task run's, a person's or another app's
  grant. Section 23's leases use `app:<app>:worker:<key>:autoapprove`, a different key.
- **Never above the ceiling.** `hold` is `SafetyOverride.activate_scoped` (or a
  `renew_scoped` slide of a live grant), so the `approval_modes` deny of `yolo` refuses
  it, the activation is SEL-audited fail-closed under source `app:<app>` before it
  exists, the TTL must be in `(0, 24h]` and a slide never passes the ceiling counted from
  activation (or `yolo_max_seconds`). It replaces only the approval PROMPT: the
  `POLICY ∩ PROFILE` PreToolUse gate still runs on every call.
- **Revoked with the app.** `revoke_app(app)` deactivates every scope the app was
  granted in this process. It runs first in `teardown.notify_app_disabled` (before the
  app's own disable hook, so a failing or stalled hook cannot keep a grant), and again,
  revoke-only, wherever the host-exec grant is revoked: `_write_installed` of a disabled
  record, `disable_app` of an already-disabled one, and `uninstall_app`.

A misused call (a malformed name, a TTL outside the bound) raises `ValueError`; every
refusal returns `False` and leaves the slot on interactive approval. Revocation needs no
permission. The seam adds no reach an app's in-gateway Python lacks: it makes the grant
declared, shown, approved, bounded and revoked with the app.

Issue Radar declares it and holds its crews' grant through it
(`crew_runtime_session._GRANTS`, scope name `crew-<id>`), with the same 900 s TTL slid
each watchdog cycle, the same re-mint at the ceiling and the same revocation paths.
`apps/builtins/issue_radar/tests/test_auto_approve_seam.py` pins the declaration, that
no backend module imports `kiro_crew.safety_override`, and that the built-in registered
as at startup passes the seam's own gate with nothing stubbed. Its SEL source is
`app:issue-radar` and the scope key `app:issue-radar:grant:crew-<id>:autoapprove`.

**Seam level.** `APP_SDK_LEVEL` is unchanged; an app feature-detects the seam with
`getattr(ctx, "auto_approve", None)`, which is `None` on an older host and for an app
that does not declare it.

Writers: `apps/worker_auto_approve.py`, `apps/point_grants.py`, `apps/context.py`,
`apps/manifest_sections.py`, `apps/manager_lookup.py`, `apps/manager_records.py`,
`apps/manager_activation.py`, `apps/manager_uninstall.py`, `apps/teardown.py`,
`apps/official_catalog.py`, `apps/permissions.py`,
`website/src/components/appstore/TrustAppModal.tsx`, `website/src/pages/AppDetailPage.tsx`.
Tests: `test/test_apps_worker_auto_approve.py`, `test/test_catalog_inventory.py`,
`website/src/test/TrustAppModalWorkerAutoApprove.test.tsx`,
`website/src/test/AppDetailPageCoverage.test.tsx`.

## 37. An app's credential files are masked by its own manifest (seam level 3)

An app that keeps a credential on disk declares it in `app.json`:
`"credentialMasks": ["secrets.json", "tokens/oauth.json"]`. Each entry is a path
relative to the app's data directory, so it names `apps/<name>/data/<entry>` under the
data home. Owner ruling of 2026-11-07 on #26967: an app may declare leaves under its OWN
data directory that the sandbox hides and refuses hard links on; tightening only, never a
widening, and no path outside the app's data directory.

**Grammar** (`apps/credential_masks.py`, `entry_error`). A relative POSIX path of at most
240 bytes and 16 segments, with no empty, `.` or `..` segment, no backslash, colon,
control character or lone surrogate (a filesystem call cannot encode one, so it would
raise in the alias pass), and no segment that starts or ends with a space or ends with a dot
(Windows drops both, so `a.` would name `a`). At most 32 entries. `AppManifest.validate`
refuses a manifest with a bad entry, `signing_payload` covers a non-empty declaration
(sorted; absent when empty, so an older signature still verifies), and `to_dict` and the
built-in snapshot (`discovery._manifest_to_builtin_dict`) keep it.

**Where it is read.** Per spawn, cached on each manifest's device, inode, size and mtime:
every shipped package's `apps/builtins/<package>/app.json` whose `name` is the package
name hyphenated (and, for a pinned app whose package has no `app.json` left, the entries
its pin row froze from the deleted copy, section 33, which no backend lift reads), and
every `<data home>/apps/<dir>/app.json` whose `name` is `<dir>`. The
name comes from where the manifest sits, so one app cannot declare a leaf under another
app's directory. A sidecar (`.`-prefixed) directory is not an app. An absent, unreadable
or non-JSON manifest, or one nested past the parser's depth, declares nothing; an invalid
entry is dropped with a warning and the rest apply. A manifest saved with one leading UTF-8
byte-order mark reads as if it had none (`user_json.loads_user_json`), as the installer
reads it, so a manifest that installs never declares less here. A retained record (below) is read with
the installed manifests. A declaration applies whether the app is enabled or not, because a disabled
app's credential is still on disk.

**Wherever the data is.** The lifecycle moves `data/` to `apps/.<name>-data-tmp/` while an
install over kept data or a keep-data uninstall replaces the app's files (an update leaves
`data/` in place and only replaces the app's other root entries), and a default uninstall
removes `app.json` and keeps `data/`. So every entry is declared at both
`apps/<name>/data/<entry>` and `apps/.<name>-data-tmp/<entry>`, and
`credential_masks.remember_declaration` keeps the declaration in
`apps/.<name>-credential-masks.json` beside the app directory. It runs on every
`manager_records._write_installed` (best-effort) and, strictly, before `update_app`
moves the old `app.json` out and before a keep-data `uninstall_app` moves the data: a record that cannot be
written refuses the update or uninstall before anything moves. Only a manifest that reads
cleanly (`_clean_declaration`: a regular file under the size cap, a JSON object with the
right `name` and a valid declaration) changes the record, and one declaring nothing
removes it. An absent, unreadable, unparseable, misnamed or invalid `app.json` leaves the
record as it is, because the data beside it may still hold what the last clean manifest
declared. The record only adds masks, like a manifest, and is as writable as one.

**What the sandbox does with it.** Exactly what it does with a core `HIDDEN` crew-home
leaf, because each declared leaf joins the same lists at the same points:
`sandbox_argv._live_plan_host` adds it to the tier's mask list (both data-home spellings),
to `crew_hidden_dirs` (so Seatbelt write- and link-seals it) and to the relocated-home
targets; `sandbox_aliases._hidden_leaves` adds it to the alias pass, so a symlink at the
leaf or at any component below the data home refuses the spawn; and
`sandbox_aliases._hardlink_refused_leaves` adds it to the hard-link set, so a second name
inside a data home is masked too and one outside every data home refuses the spawn,
which `kirocrew doctor` reports first. An entry names a file: a directory at a declared
spelling in the live home refuses the spawn (`_refuse_aliased_masked_leaves`), so no
declared directory hides files the hard-link pass never judged. On Seatbelt, whose masks are path rules, every parent of every
declared spelling joins the literal ancestor guards (`readonly_ancestor_guards`), so no
parent can be renamed from under its deny; only the entries are guarded, not their
contents. The spawn that lifts a leaf (the app's own backend, below) leaves that
spelling's parents unguarded, so the backend can create, rotate and remove the folders it
keeps its credential in. The namespace plan pins the same parents (`parent_pins`), each one
the agent could rename: a namespace mask is a mount, which moves with a renamed parent inside
that spawn, but on disk the leaf then sits at a name no mask covers, so the next spawn would
read it there. One of those pins moves to the end of the stages: the folder of each app
that declares a mask, `apps/<app>`, is taken out of `parent_pins` and bound over itself
after every mask (`mask_parent_pins`, `pin_mask_parents`, the last mask stage), so the set
of pinned folders is unchanged. A keep-data uninstall, and an install over the data it
kept, replace that folder from the gateway's namespace and rename `data/` into the new one
(an update leaves the folder in place), and a mount stays on the mount it was
placed through: a mask or a `data/` pin placed through a pin of the old folder would be
left with the retired folder, and a running session would read the restored credential
plain. With the app folder unpinned while the rest are placed, they sit on the mount the
rename keeps, and the app folder's recursive pin adds one copy of them. Each pin is
matched to an app folder by the folder it resolves to, so a linked data-home spelling, or
one reached by walking a seal through its link, moves too, while a link entry, pinned as
itself, stays with the pins placed first; one spelling per folder is bound, none above
another, so the mount count does not compound. The limit, stated:
the replacement `apps/<app>` either one creates comes after the spawn, so a session
already running can
rename it until its next spawn; closing that needs a layout change, not another pin.
`test_seal_parent_pin_real_sandbox.py` checks the refusals and the mask across that move
in a real namespace. No seal or keystone disposition reads a declaration, the
tool gate reads it only as more refusals (below), and the one carve-out that does (the
app's own backend, below) never lifts a core leaf, so a manifest can only add masks. A built-in's declared
leaf on the tool-gate floor is HIDDEN in the spawn plan, so
`test_sandbox_governance_mask.py`'s pin over the three dispositions holds for it.

**The agent tool gate (seam level 10).** The agent's file tools refuse every declared
leaf to read and to write, as a core crew-home secret leaf, with everything beneath it
and the `.tmp` / `.lock` publish artifacts in its directory. The shipped built-ins'
declarations are static rows (`declared_crew_leaves(installed=False)`, in
`security._CREW_SECRET_LEAVES`). Every installed tree's and retained record's, so an
adopted former built-in's too, comes from a listing:
`credential_masks.tool_gate_crew_leaves` (rows: `tool_gate_home_rows`), which
`security.paths._matches_gate_rows` matches in the read gate, the write gate and the
inline gate after the static list, with the declared leaves' directories joining
`_KEYSTONE_ARTIFACT_PARENTS`, and `path_contains_sensitive` in the bulk-root check. The
listing runs on the `mc-pathres` threads within the anchor rebuild's budget, a miss
refuses as a stall, and every thread reuses it for at most a second
(`paths_targets._app_credential_mask_rows`). It leaves out a row the static lists already
hold, as a built-in's record repeats its shipped declaration, so with only the built-ins
installed the gate checks exactly the static lists. A check resolves the path once for
every list, and an installed mask adds one anchor lookup, for its rows; the listing is a
cache hit. `remember_declaration` bumps
`declarations_generation`, so the install, update and uninstall the gateway records are
seen on the next check, with no restart: no check is served a listing taken at an
earlier generation, in flight or cached. Where a
declaration cannot be known the gate fails closed over the app's own data: an `app.json`
or record that is there but does not read cleanly (`_read_declaration`: not a regular
file under the size cap, unparseable, another app's `name`, an invalid entry) fences its
app's whole `data/` and move-aside directory and what is beneath them
(`ToolGateLeaves.unreadable`, which gets no artifact rule), and an `apps/` that exists
but cannot be listed fences `apps/`. `tool_gate_home_rows` reads the shipped built-ins'
manifests again the same way, so a built-in whose `app.json` did not read at import
fences its app's data until it reads, then its declared rows; a manifest read that
fails is not cached. Only a declared leaf's own directory gets the
`.tmp` / `.lock` rule, so for a directory entry that is `data/` itself, as for a
built-in's. No listed row can name anything outside `apps/<name>/data/` or
`apps/.<name>-data-tmp/`, and `security.sensitive_home_dirs()` keeps only the static
rows, so a fence derived from that view keeps its scope. The write gate alone also
refuses the files a fence comes from (`credential_masks.tool_gate_declarations`, added
to the write-only rows by `agent_readonly_dirs.write_protected_home_paths` for both
declarations): an installed `apps/<name>/app.json` or a retained record that declares an
entry or does not read cleanly. They stay readable, and a manifest that declares nothing
stays writable, so an agent can still add a fence. Below level 10 an installed
app's masks are fenced by the OS sandbox only, so `scripts/adoption_pin.py` reports any
`credentialMasks` as a level-10 use and a former built-in that declares one is pinned at
`minAppSdkLevel` 10 or higher. Pinned by `test/test_app_credential_masks_tool_gate.py`.

**The app's own backend.** `sandbox_tiers.app_declared_mask_targets(name, builtin=...)`
returns the declared leaves as every mask spells them, minus any leaf that is a core
leaf of any disposition (`HIDDEN`, relocated `HIDDEN`, `READONLY`, `VISIBLE`) or a
directory holding one, and minus any spelling beneath another mask or behind a planted
link (`carveout_shadowed_by_foreign_mask`, `carveout_chain_has_planted_link`), and minus
any spelling that exists and is not a regular file with one name
(`_liftable_declared_file`, by `lstat`). A second hard link makes the declared bytes
another path's bytes too, possibly a core credential's, which no path comparison sees, so
that file stays masked for the backend as well; the same rule is what lets
`_inode_aliases_under` count a declared name as covering a multi-linked inode. A core
leaf is masked without the declaration, so lifting it would hand back core's mask, not
the app's: `meetings` declaring `edits` gets nothing back for
`apps/meetings/data/edits`. `apps/backend.py` passes the result as
`extra_visible_dirs` to that app's backend spawn only. `builtin` is the provenance the
spawn already established for the code it executes, and only that source's manifest is
read, so an installed app holding a built-in's name never gets back what the built-in
declared.

**Directory entries (seam level 8).** An entry of one name ending in `/` (`"state/"`)
names a DIRECTORY, masked whole, so every file in it is covered, including the temp a
writer stages beside its target and renames over it. A file entry cannot cover that temp,
and a rename over a masked file detaches its mask from every live session (the residual
`security.md` records), so an app that rewrites a credential by rename keeps it in a
declared directory; that is the shape Notes' own core state directory has.
`credential_masks.is_directory_entry` and `entry_path` read the grammar; the leaf carries
no `/` and `declared_crew_dir_leaves` lists the directory ones. Only the `credentialMasks`
kind accepts the form (`DeclarationKind.directory_entries`); the engine's other
declaration, `agentReadOnlyDirs` (§39), still refuses a `/` ending. A deeper directory entry
(`a/b/`) is refused, so the one directory to create always sits directly in a data
directory, and an entry at or beneath a directory entry is refused (`_overlap_error`; at
runtime `valid_entries` drops the covered one and keeps the directory). Before each Linux
spawn `sandbox_staging._materialize_declared_mask_dirs` creates every absent declared
directory (0700) in each of the app's data directories that is a real directory:
`apps/<name>/data/` and the move-aside `apps/.<name>-data-tmp/`, which holds the data while
an install over kept data or a keep-data uninstall replaces the tree and is moved back as a whole.
It never creates `apps/<name>` or a data directory itself: the lifecycle moves the data
aside and back by rename, and a `data/` made while it is away would turn the move back into
a move into it (a keep-data uninstall restores with `shutil.move` once the app tree is
gone). An app tree on disk with a data directory at neither spelling refuses the spawn,
because the `data/` it gets next would hold the directory unmasked for that agent's whole
session. `install_app` calls `app_data_dir` right after publishing the tree, before any
record write that can fail, and removes the tree when it cannot, so that state is the
instant between the two or an install killed there; installing the app again (after an
uninstall when it has a record) clears it. A link at any component from the data home down refuses the spawn too, and
every directory seen is noted as a required mask target. The namespace launcher skips an
absent directory, so without this a directory the backend made after an agent spawned
would be in that agent's view. The
alias pass refuses a non-directory at a directory entry and still refuses a directory at a
file entry. The backend gets a directory entry back while it is absent or a real directory
(`_liftable_declared_dir`). The hard-link pass judges regular files at the declared names
only, so the files inside a declared directory get what a core `HIDDEN` directory's files
get: nothing outside the backend can name them. The tool gate treats a directory leaf
as any other: a row fences what is under it. An older
host's grammar refuses the `/` ending (an empty segment), so it refuses to install such a
manifest rather than run the app with the directory unmasked; `scripts/adoption_pin.py`
reports a directory entry as a level-8 use.

**Residual.** An agent's file tools cannot rewrite a fencing `app.json` or record (the
write-only rows above, #38959), and every installed `app.json` is also sealed read-only
in the agent's sandbox (`app_manifest_files`, security.md). The rest of the installed
tree is still sandbox-writable, so an agent's shell that rewrites a retained record
drops the fence it holds on data left behind, as it could rewrite the app's code.
Sealing the rest of an installed tree is a sandbox widening for the operator to
choose. A declared file absent
at spawn is not masked for that spawn, as for a core file leaf. Likewise a session that
started while nothing of an app was on disk (before its install, or after a purge) carries
none of its masks, directory entries included: a namespace gains no mount after launch, so
a directory the app creates later is in that session's view until it ends. For the same
reason a backend replaces the files inside a declared directory, never the directory: one
it removes and creates again is in the view of every session that started before.

**Built-ins.** Notes (`md-notebook`) declares its `state/` directory; it ships no wheel copy, so its pin row's frozen `credentialMasks` keeps that mask in the built-in leg (§ 33, row 9). Ops Mission Control's provider tokens live at the
data-home root, outside its data directory, so they keep their core rows until the
store moves under `apps/ops-mission-control/data/` (#32681; see `ops-mission-control.md`,
"Repository boundary").

**Seam level.** The masks are level 3 (level 4 adds §30.1's tool keys, level 5
`ctx.app_token` and `ctx.gateway_origin`, level 6 §18h's issue list, level 7 §39's
`agentReadOnlyDirs` and §35's `permissions.desktopCapabilities`, level 8 directory
entries, level 9 §32c's `permissions.bots`, level 10 the tool gate's fence on an
installed app's masks and §45's `permissions.browserSites`, level 11 the page's
`BrowserView`):
an app that stores a credential reads `ctx.sdk_level` and, below 3, knows nothing masks
the file; below 10, that only the OS sandbox does.

Writers: `apps/credential_masks.py`, `apps/manifest.py`, `apps/app_sdk_level.py`,
`website/src/app-sdk/sdkLevel.ts`, `sandbox_aliases.py`, `sandbox_argv.py`,
`sandbox_tiers.py`, `sandbox.py` (facade), `apps/backend.py`, `apps/manager_records.py`,
`apps/manager_install.py`, `apps/manager_uninstall.py`, `apps/discovery.py`,
`security/paths.py`, `security/paths_targets.py`, `scripts/adoption_pin.py`. Tests:
`test/test_app_credential_masks.py`, `test/test_app_credential_masks_tool_gate.py`,
`test/test_app_backend_spawn_env.py` (`TestTheBackendSpawnLiftsTheAppsDeclaredMasks`).

## 38. A git URL install is a folder install of the operator's own clone

`kirocrew app install <git-url>` (`cli_commands_app._resolve_install_source`,
`apps/git_install.py`) clones in the CLI process, with the operator's SSH keys,
agent and credential helpers, so a repository installs exactly when the person
running the command could `git clone` it. The gateway's registry clone (§15) runs
as the gateway, without that agent, and clones a host it does not trust
credential-free, so it cannot serve a private repository the operator can read.

- **Which sources clone.** A source written as a remote (`://`, scp-style
  `user@host:path`, `<transport>::`) that does not name an existing path. An
  existing path always installs as a folder.
- **Refused before git runs.** Anything but `https://`, `ssh://`, `git+ssh://` and
  scp-style `user@host:path` (the registry's `_is_supported_registry_transport`
  allowlist; plaintext `http://` and `git://` get their own sentence); a URL with
  a password or token in it, or any `https://` userinfo, since git would persist
  it in the checkout's `.git/config`; a query, a fragment or colon-bearing SSH
  userinfo (`_git_target_is_unsupported`); whitespace or a control character; no
  repository path; a `--ref` that is not a branch or tag name; a `--subdirectory`
  that is absolute or holds `..`; and a host without git.
- **The clone runs nothing the repository supplies.** `git -c core.hooksPath=<devnull>
  -c core.fsmonitor=false -c protocol.allow=never -c protocol.https.allow=always
  -c protocol.ssh.allow=always -c submodule.recurse=false clone --depth 1
  --single-branch --no-recurse-submodules --template= [--branch <ref>] -- <url>
  <dest>`. The protocol allowlist also binds an `insteadOf` rewrite in the
  operator's config. The environment is the operator's own minus the variables
  that point git at another repository (`GIT_DIR`, `GIT_WORK_TREE`,
  `GIT_INDEX_FILE`, `GIT_OBJECT_DIRECTORY` and their kin), and stdin, stdout and
  stderr are inherited so git's own error and any SSH prompt reach the operator.
  The clone is stopped after 10 minutes with `kill_popen_tree`, sent again if
  git has not exited within 10 seconds, and waited for before the clone is
  removed. On Windows that ends the tree (`taskkill /T`), reaching the real
  `git.exe` behind Git for Windows' `cmd\git.exe` launcher; on POSIX git shares
  the terminal's process group, so only git is killed and a transport child
  usually ends when its pipes close. A git that still has not exited is named,
  with its pid, in the refusal.
- **The app folder.** `--subdirectory`, else the repository root when it holds
  `app.json`, else the one top-level folder that does; several candidates or none
  refuse and name `--subdirectory`. A symlink is never followed, and any other
  link (a Windows junction, which `is_symlink` does not report) must resolve
  inside the clone, so a linked folder or a linked `app.json` is not a candidate.
  Its name is read with the parse `AppManifest.from_json_file` uses
  (`loads_user_json`, one leading byte-order mark accepted), so an `app.json` that
  installs as a folder also installs from git. A fetch refusal can quote the
  repository's folder names and the install's own refusal its manifest's fields,
  so the CLI prints both, and the install's success line, through
  `safe_terminal_line`; a gateway refusal already arrives sanitized
  (`AppGatewayError`).
- **Where the clone lives.** Each attempt clones into a new folder of its own,
  `<data home>/app-git-checkouts/<repository>-<random>/` (`tempfile.mkdtemp`), and
  keeps it. Nothing renames, replaces or deletes any other folder there, so two
  overlapping installs can never swap the source the other is still copying, and
  a checkout someone worked in is never removed for them. An app with an
  installed record refuses after the clone, since the install would refuse it too.
  A failure while fetching removes only the clone that attempt made; when that
  removal fails, the refusal the CLI prints names the folder left. A checkout
  whose install then fails is kept, since a gateway that timed out may still be
  copying it. Neither uninstall nor a later install removes an old checkout; the
  operator deletes one they no longer need.
- **The install is the folder install.** The app folder goes to the running
  gateway's `POST /api/apps/install` or, with none, to `install_app`, unchanged:
  manifest validation, admission, the disabled first record and the trust prompt
  at enable all apply as for any folder (§7.3). The record's `source` is that
  folder and it carries no `sourceUrl`, so its trust is a local-folder grant like
  any folder install's, and `git -C <checkout> pull` followed by `kirocrew app
  update <name>` re-copies it. A `--ref` that names a tag clones only that tag, so
  a pull never moves it; for a detached HEAD the CLI prints `git -C <checkout>
  fetch --depth 1 origin tag <tag>` and `git -C <checkout> checkout <tag>` instead.
  Every printed checkout path is quoted for the operator's shell (`shlex.quote`,
  or Windows' `list2cmdline`), so a data home with a space still pastes as one
  argument. Nothing registers, builds or runs app code here, and uninstall leaves
  the checkout in place.

Writers: `apps/git_install.py`, `cli_commands_app.py` (`_resolve_install_source`,
`_print_git_update_hint`), `cli_parser_agent.py` (`--ref`, `--subdirectory`).
Pinned by `test/test_app_install_git.py`. Its two git spawns are not sandboxed,
since the clone needs the operator's SSH agent, `~/.ssh` and credential helpers,
and are listed with that justification in `test/spawn_audit_helpers.py`.

## 39. An app's agent-read-only directories are declared in its manifest (seam level 7)

An app that keeps state an agent must not rewrite declares the directories in `app.json`:
`"agentReadOnlyDirs": ["notes", "trust"]`. Each entry is a path relative to the app's
data directory, so it names `apps/<name>/data/<entry>` under the data home. Driver
decision 3 of 2026-11-09 on #26967 (delegated by the maintainer): a generic,
tightening-only seam, the app's own data directory only, the same shape and limits as
`credentialMasks` (§37).

**One engine.** `apps/agent_readonly_dirs.py` reads the declaration with
`apps/credential_masks.py`'s engine under its own `DeclarationKind` (key
`agentReadOnlyDirs`, record suffix `-agent-readonly-dirs.json`). So the grammar
(`entry_error`), the 32-entry cap, the sources (every shipped package's `app.json` and
every installed `apps/<dir>/app.json`, the name taken from where it sits), the
per-manifest cache, the two spellings (`apps/<name>/data/<entry>` and the lifecycle's
`apps/.<name>-data-tmp/<entry>`) and the retained record are §37's, unchanged. The
lifecycle refreshes the record at the same three points (`_write_installed`
best-effort, `update_app` and a keep-data `uninstall_app` strictly, before the old
manifest or the data moves). `AppManifest.validate` refuses a bad entry, `signing_payload` covers a non-empty
declaration (sorted; absent when empty) and `to_dict` and the built-in snapshot keep it.
The two declarations never read each other's records. One cross-check joins them: an
entry at or beneath one of the same manifest's `credentialMasks` entries is refused
(`agent_readonly_dirs.mask_conflict_errors`), because a file mask names a file and the
sandbox creates an absent read-only directory, and a directory mask (§37) already hides
everything under it; and `_establish_app_readonly_dirs` never creates
one there for a manifest that skipped validation.

**The tool gate.** `security.paths.sensitive_write_path_refusal` adds every declared
spelling, under both `_CREW_HOME_PREFIXES`, to the rows it matches
(`_app_readonly_dir_rows`), so an agent's file-edit tool is refused under each declared
directory exactly as under a `_WRITE_PROTECTED_HOME_PATHS` row, with the same `$HOME`
anchoring, `KIROCREW_HOME` re-anchoring and symlink resolution. The read gate does not
read a declaration, so the directory stays readable. Listing the declarations scans
`apps/` and stats each manifest, so no caller lists them on its own thread:
`security.paths_targets._app_readonly_dir_rows` takes the listing on the `mc-pathres`
threads within the anchor rebuild's budget, on the event loop and on the permission and
tool-gate workers alike. A listing that misses the budget refuses the write as a stall
does, and stays the only one in flight: later checks refuse at once while it runs rather
than wait on it again or start another. The event loop reuses a listing for one second; any other thread takes a new
one unless one is in flight. The reuse only delays a declaration just added; a running
agent's sandbox reads them at its spawn anyway.

**The OS sandbox, every mode.** `sandbox_argv._live_plan_host` adds every declared
spelling (both data-home prefixes and a relocated home) to the crew-home `READONLY`
targets, and its parents to the seal parents, so each one is sealed exactly as a core
`READONLY` leaf is: a read-only bind on Linux, a `file-write*` and `file-link` deny on
Seatbelt, with every parent guarded against rename on both (the namespace launcher pins
the ones the uid could rename; Seatbelt denies a write to each literal entry). A
declared spelling a mask covers stays masked (the namespace plan keeps a mask over a
seal, and Seatbelt's rules are denies only), so a declaration cannot unmask a core leaf.
Before every spawn, `sandbox_aliases._establish_app_readonly_dirs` refuses
(`SandboxCeilingUnsealable`) when a link sits at a declared spelling in the live home or
at a component between the data home and it, because a seal would land on what the link
reaches while the name stays replaceable. On Linux it also creates an absent `data/`
spelling inside an `apps/<name>/data` that is already a real directory, since `mount(2)`
cannot seal an absent path and an agent could otherwise create it and write inside, and
hands each one to the launcher as a required target with its identity. It never creates
`data/` itself: the lifecycle reads an owned `data/` beside held-aside data as proof the
held copy is stale, so a `data/` made by a spawn after an interrupted keep-data uninstall
would have the next install delete the only copy (`_app_data_dir_settled`). It does not
consult the move-aside name, which an agent can create. The staged spelling is never
created. An absent app gets nothing created.

**The app's own backend.** `sandbox_tiers.app_declared_readonly_targets(name,
builtin=...)` returns the declared spellings minus any leaf that is, holds or sits
beneath a core leaf of any disposition (`HIDDEN`, relocated `HIDDEN`, `READONLY`,
`VISIBLE`), and minus any spelling beneath another mask or behind a planted link.
`apps/backend.py` passes them as `extra_visible_dirs` to that app's backend spawn, and
`_live_plan_host` leaves a declared seal off a spawn whose `extra_visible_dirs` names
its exact spelling, both compared after folding a linked data-home spelling onto its
canonical root (`sandbox_plan.fold_crew_home_alias`), as the namespace plan folds seals. That exact match is the only way a declared seal is lifted, and it
lifts no core seal. The staged spelling is not handed back. An in-gateway backend (both
built-ins below) runs outside every sandbox and is unaffected.

**Residual.** §37's: every installed `app.json` is sealed, but the rest of the
installed tree, the retained records included, is sandbox-writable. A file inside a
declared directory that already had a second hard link elsewhere before the seal is
writable through that other name, as for a core `READONLY` directory. A link at a
component below the data home refuses every sandboxed spawn on the host until it is
replaced with a real directory, as for a credential mask. An update or an adoption never moves
`apps/<name>`, its `data/` or its `.app_secret` (§22), so a Linux sandbox already running
keeps its seals and masks on them across one, except in the cases below. Seals and masks
are mounts: one placed through a folder that is later replaced, or on a spelling the data
later leaves, can be missed where the data is then reached. So a step that moves the
app's data or replaces `apps/<name>` can leave a Linux sandbox that was already running
without the seals and masks it placed, until it respawns: a keep-data uninstall or an
install over kept data (each replaces `apps/<name>` and moves the data aside and back),
any step that puts data found at the move-aside name back into an `apps/<name>` that stood
at the sandbox's spawn (an update, an adoption, an install once its copy has made the new
folder, a failure restore), and the recovery of a killed adoption whose old entries had all
moved out (an `old` tree) and that finds anything at a move-aside name (it puts the retired
tree in place of `apps/<name>`). New spawns seal what
they find, and a Linux spawn made while
`apps/<name>/data` is absent (the data held aside, or never created) finds an absent
declared directory it does not create, so the tool gate is its only fence there until
the data is back.
Tracked in #33612, with `credentialMasks`' move-aside spelling.

**Built-ins.** Meetings declares `notes` (its per-meeting user notes). Its wheel copy
is deleted, so the declaration comes from its pin row's `deletedCopy` (§ 33, row 9), which
gives `apps/meetings/data/notes` the tool-gate fence of a `_WRITE_PROTECTED_HOME_PATHS` row
plus the OS seal; core carries no row for it. Spec Builder declares `trust` and keeps its
decision record at `apps/spec-builder/data/trust/spec-builder-decisions.json`; its wheel
copy is deleted too, so its pin row's `deletedCopy` carries the declaration the same way.
The legacy location is the data home's `trust/` (the SEL trust root), whose read+write row
stays for the SEL key; the one-time move of a record found there is the app's own, in its
repository. Agents may read the record, which the decision's "read but not write" names. A
purge uninstall removes the record with the app's data.

**Seam level.** `agentReadOnlyDirs` is level 7. An app reads `ctx.sdk_level` and, below 7, knows
nothing fences the directories: an older host ignores the key.

Writers: `apps/agent_readonly_dirs.py`, `apps/credential_masks.py`, `apps/manifest.py`,
`apps/discovery.py`, `apps/app_sdk_level.py`, `website/src/app-sdk/sdkLevel.ts`,
`security/paths.py`, `security/paths_lists.py`, `security/paths_targets.py` (the tier
name in the expiry log), `sandbox_aliases.py`, `sandbox_argv.py`,
`sandbox_tiers.py`, `sandbox.py` (facade), `apps/backend.py`, `apps/manager_records.py`,
`apps/manager_install.py`, `apps/manager_uninstall.py`, `scripts/adoption_pin.py`,
`apps/adoption-pins.json` (Meetings' and Spec Builder's frozen rows). Tests:
`test/test_app_agent_readonly_dirs.py` (including a real Linux namespace spawn that
gets `EROFS` writing a declared directory and keeps writing its sibling),
`test/test_app_update_keeps_data_in_place.py::test_a_running_sandbox_keeps_its_seal_and_mask_across_an_update`.

## 40. The backend SDK: public host controls for an app's own Python (seam level 7)

The app repositories reach a set of private gateway names through their `_host.py`
shims (in each repository's backend folder): a feature-detected string lookup per
name, refused when absent. Each one is a gap that blocks deleting the wheel copy,
because the name moves with the wheel. `kiro_crew.apps.backend_sdk` is the public, documented spelling of the
most-used of them, grouped by control. It is a package of thin delegates: every name
calls the private function the gateway itself enforces, looked up on its facade module
at call time, so a check tightened later reaches the app with the wheel and nothing is
a copy. Nothing in it names an app.

**Reachable from both backend kinds.** An in-process app (`backend.hooks`) and a
spawned one (`backend.entryPoint` started on the gateway's interpreter, which is the
case once its dependencies are provisioned, §21) import it the same way. A spawned
backend on its own venv interpreter has no `kiro_crew` and sees the package as absent,
as it does on an older gateway. The package binds each name on first access
(`__getattr__`), so an import loads nothing past the package roots and
`apps.app_sdk_level`, and a spawned backend
that wants one helper does not pay for the security stack.

**What it offers, and the private name behind each.**

| Group | Public name | Delegates to |
|---|---|---|
| Sensitive paths | `is_sensitive_path(path)`, `contains_sensitive_path(directory)` | `security.is_sensitive_path`, `security.path_contains_sensitive` |
| Sensitive paths (level 17) | `DENIED_ROOT_PARTS` | `security.DENIED_ROOT_PARTS`, bound when `backend_sdk.paths` is imported |
| Path names (level 21) | `WINDOWS_DEVICE_STEMS` | `constants.WINDOWS_DEVICE_STEMS`, bound when `backend_sdk.paths` is imported |
| Files | `read_bytes_nofollow(path, *, within_root, max_bytes, within_root_is_canonical)`, `FileTooLargeError` | `hooks.safe_read_file_bytes_nolink`, `hooks.FileTooLargeError` |
| Files (level 14) | `canonical_file_path(path)` | `hooks.validate_file_path`, called with the path alone |
| Files | `atomic_write(path, content, *, fsync, mode, newline, restrict_to_owner)`, `ensure_owner_only_dir(path)` | `atomic_write.atomic_write`, `owner_only_files.ensure_directory` |
| Files (level 21) | `read_bytes_with_retry(path, *, max_bytes)`, `replace_with_retry(src, dst)`, `rename_with_retry(src, dst)`, `restrict_to_owner(path)` | `atomic_write.read_bytes_with_retry`, `atomic_write.replace_with_retry` (its count arm: no `budget_s`), `atomic_write.rename_with_retry`; `platform_compat.restrict_to_owner` (owner `platform_owner_compat`) |
| Files (level 22) | `mkdirs_owner_only(path)`, `owner_only_opener_for(path)`, `prepare_owner_only_sqlite(db_path)`, `read_json_or(path, default, *, logger, what)` | the `owner_only_files` names of the same spelling; `atomic_write.read_json_or` |
| Files (level 27) | `atomic_write(..., parent_dir_fd)`, `pinned_parent_replace_supported()` | `atomic_write.atomic_write`'s `parent_dir_fd`, forwarded as given; `atomic_write.pinned_parent_replace_supported` |
| Pinned paths (level 14) | `supports_pinned_walk()`, `is_reparse_point(path)`, `pin_parent(resolved_parent, *, what)`, `copy_file_pinned(src, dst, *, dir_fd, name, force_mode, max_bytes, expected_src_ident, on_skip, on_created)`, `fd_real_path(fd)`, `PinnedPathRefusal` | the `pinned_fs` names of the same spelling |
| Pinned paths (level 21) | `open_file_no_reparse(path, *, nonblocking)`, `rename_noreplace(src, dst, *, src_dir_fd, dst_dir_fd)`, `RENAME_NOREPLACE_AVAILABLE` | the `platform_compat` names of the same spelling (owners `platform_compat_links` and `platform_compat_files`), bound in `backend_sdk.pinned_leaf`; the flag is bound when that submodule is imported |
| Redaction | `scrub_outbound(text)`, `ScrubResult` | `apps.scrub_sdk.ScrubSDK.outbound` (the `ctx.scrub` pass) |
| Redaction (level 21) | `redact_local_paths(text)` | `security.redact_local_paths` (owner `security.redaction`) |
| Content checks (level 17) | `iter_credential_matches(text)`, `CREDENTIAL_PLACEHOLDER`, `contains_exfiltration_url(text)` | `security.iter_credential_matches`; `security.REDACTED_CREDENTIAL_TAG`, bound when `backend_sdk.content` is imported; `security.scan_exfiltration_urls`, answered as a bool |
| Content checks (level 22) | `contains_credential_finding(text)`, `sanitize_json_values(value)` | `deploy.scan.scan_content` with `deploy.scan.is_credential_finding`, answered as a bool; `validation.sanitize_json_values` |
| Audit | `audit_log(app_name=None)`; its `record_or_raise` (level 17), which is `ctx.audit`'s too | `apps.audit_sdk.AuditSDK` (the `ctx.audit` writer); `record_or_raise` is `sel.log_api_access` with `critical=True` |
| Sandboxed children | `run_sandboxed`, `run_sandboxed_async`, `sandboxed_argv`, `sandboxed_argv_async`, `SandboxUnavailableError` | `sandbox.sandboxed_spawn_argv` then `sandbox.run_limited`; `sandbox.sandboxed_spawn_argv_async` then `sandbox.create_subprocess_limited`; the two preparations alone; `sandbox.SandboxUnavailableError` |
| Sandboxed children (level 17) | `run_sandboxed_async(..., max_output_bytes=None)`, `OutputLimitExceeded`, `minimal_env(**extra)` | the same spawn with each pipe drained under the cap; `minimal_env` of the `apps.registry` facade, read from its owner `apps.registry_pipeline.subprocess_env` |
| Sandboxed children (level 18) | `extra_hidden_dirs` on `sandboxed_argv`, `sandboxed_argv_async`, `run_sandboxed` and `run_sandboxed_async` | the chokepoint's own `extra_hidden_dirs`, each entry made absolute once in `spawn._normalized_hidden_dirs`; refused when it overlaps `sandbox._CREW_READONLY_TARGETS` or `sandbox._relocated_crew_targets(_CREW_READONLY_LEAVES)`, or when `sandbox.credential_mask_applies` is `False` |
| Sandboxed children (level 21) | `hide_data_home_secrets=True` on `sandboxed_argv`, `sandboxed_argv_async`, `run_sandboxed` and `run_sandboxed_async` | `spawn._data_home_secret_dirs`: `security.sensitive_home_dirs()` joined to the home directory, plus its data-home leaves through `sandbox._relocated_crew_targets`, plus every `sandbox._CREW_READONLY_LEAVES` leaf at both data-home spellings and a relocated home, less every entry that overlaps one of the four `spawn.READABLE_CEILING_LEAVES`, forwarded after the caller's `extra_hidden_dirs` as the chokepoint's own `extra_hidden_dirs`; refused when `sandbox.credential_mask_applies` is `False` |
| Sandbox tier (level 22) | `configured_sandbox_mode()`, `effective_sandbox_mode(mode)` | `sandbox.configured_sandbox_mode`, `sandbox.effective_sandbox_mode` |
| Sandboxed child (level 29) | `start_sandboxed_child(argv, *, mode, env, strip_python_env, cwd, input, merge_stderr, timeout, stop_grace, max_line_chars, max_buffered_lines, max_output_bytes, extra_hidden_dirs, hide_data_home_secrets)`, `SandboxedChild`, `SandboxedChildRefused`; `ctx.start_sandboxed_child(...)` in-process | `apps.backend_sdk.children.start_child`: the grant `apps.sandboxed_child_host.denial_cause`, then `sandbox.sandboxed_spawn_argv_async` and `sandbox.create_subprocess_limited` under `_process_group_supervisor`'s control pipe (POSIX) or in a `platform_compat.open_kill_on_close_job` Job (Windows) |
| Git hooks (level 17) | `git_hook_disable_args(cwd, *, mode, env)`, `git_hook_disable_args_async(cwd, *, mode, env)`, `GitHookScanError` | `git_config_hooks.config_hook_disable_args_sandboxed` and its `_async` form, with `sandbox.sandboxed_spawn_argv` as the spawner; `git_config_hooks.ConfigHookScanError` |
| Git scope (level 21) | `worktree_probe_failure_is_empty_scope(gitdir, base)` | `git_worktree_scope.worktree_probe_failure_is_empty_scope` |
| Process and locks | `IS_WINDOWS`, `IS_MACOS`, `IS_LINUX`, `IS_POSIX`, `kill_and_reap`, `is_link_or_junction`, `first_linked_ancestor`, `rmtree_force`, `file_lock` | the `platform_compat` names of the same spelling |
| Process and locks (level 18) | `address_covers_loopback(address)` | `platform_compat.address_covers_loopback` |
| Process and locks (level 22) | `open_lock_file(path, *, create)`, `open_create_or_existing(path, flags, mode, *, dir_fd)`, `stat_owned_by_current_user(st)`, `awake_now()` | the `platform_compat` names of the same spelling |
| Process liveness (level 27) | `current_process_identity()`, `pid_identity_alive(pid, pid_domain, start_id)` | the `dashboard.crash_dump_store` names of the same spelling, after a type check of the key |
| Host tools (level 18) | `trusted_git_bin()`, `trusted_system_bin(name)`, `uv_executable()`, `nvm_version_bin_dirs()`, `agent_template_host_values()` | `platform_compat.trusted_git_bin` and `trusted_system_bin`; `env.resolve_uv`; `env.nvm_version_bin_dirs`; `apps.agent_template_values.host_values` |
| Host tools (level 22) | `node_bin_dirs()`, `find_node_tool(name, base_path)`, `isolated_python_argv(*args, executable, force_isolation)` | `env.node_bin_dirs`, `env.find_node_tool`, `platform_compat.isolated_python_argv` |
| Git upkeep (level 22) | `reap_stale_tmp_packs(clone)` | `git_tmp_packs.reap_stale_tmp_packs` with its own `TMP_PACK_MAX_AGE_S` |
| Git checkout (level 22) | `checkout_filter_reason(repo)` | `dashboard.handlers.worktree._checkout_filter`, whose git runs through `worktree._run_git` (the `sandboxed_spawn_argv` chokepoint at `strict`, with `config_hook_disable_args_sandboxed` and `_git_no_repo_code`); its `SandboxUnavailable` re-raised as `sandbox.SandboxUnavailableError` |
| Context errors (level 22) | `JobError`, `UnknownJobKind`, `SpawnError` | `apps.job_sdk.JobError` and `UnknownJobKind`, `apps.spawn_sdk.SpawnError`, bound when `backend_sdk.errors` is imported |
| Context errors (level 27) | `CronStoreUnreadable` | `cron_service.store.CronStoreUnreadable`, bound when `backend_sdk.errors` is imported, the class `ctx.cron.raise_if_store_unreadable` raises |
| In-process context (level 22) | `ctx.skills_dir`, `await ctx.is_restricted_session(request)`, `await ctx.refresh_agents()` | `apps.bridges.app_skills_dir(ctx.name)`; `apps.session_check_sdk.session_is_restricted`, the two halves of `dashboard.handlers.memory._memory_write_gate` in its order, each refusal and fail-closed answer leaving a denial row: `dashboard.handlers.cron._recognize_session(state, key, "<app>.session_check", blocks_persisted_mode=history.is_incognito_transcript)`, then `dashboard.handlers._shared._is_restricted_session(state, request)`; `apps.agent_refresh_sdk.refresh_own_agents`: `bridges.refresh_app_agents(ctx.name)` under `manager.app_lifecycle_lock`, held until the rewrite's worker returns, only while `host_exec_grants.host_exec_granted` holds before and after |
| In-process context (level 26) | `ctx.data_home`, `await ctx.model_list(request)`, `await ctx.agent_roster(request)`, `ctx.entry_point_admission(ep)`, `ctx.lifecycle.host_exec_granted()` | `config.paths.config_dir()`; `apps.host_lists_sdk.host_list_response`: `dashboard.handlers.api_models` and `dashboard.handlers.agent_catalog.api_agent_catalog`, given the request unchanged; `apps.entry_point_admission_sdk.entry_point_admission`: `platform.admission.evaluate_admission(ep, load_admission_policy())`, the allowed row through `AuditSDK.record_or_raise`; `apps.host_exec_grants.host_exec_granted(ctx.name)` (§32b) |
| Settings (level 26) | `ui_language()`, `normalize_ui_language_tag(value)`, `is_model_picker_id(value)` | `context.ui_language_tag(KiroCrewConfig.load())`, `""` on a raise; `context.normalize_ui_language_tag`; `validation.MODEL_PICKER_HIDDEN_MODEL_ID_RE`, matched whole, `False` for a non-`str` |
| Verified download (level 20) | `verified_download(url, dest, *, sha256, size)`, `VerifiedDownloadError`; `ctx.verified_download(...)` in-process | `apps.download_sdk.download_into`: `asset_downloader.download_to` with its default redirect policy and an `_OwnFiles` target folder, reached through a `platform_compat.pinned_directory` chain from the filesystem root and held under one `platform_compat.file_lock` per folder |
| Host policy (level 22) | `publish_denied_reason(request, provider_name)`, `gitlab_hosts()`, `gitlab_ambient_token_allowed(host)` | `publish_governance.publish_denied_reason`, without `lists_checked_by_caller`; `dashboard.source_providers.hosts.gitlab_hosts_blocking`; `github_runner.gitlab_ambient_token_allowed`, answered as a bool and `False` for a non-`str` |
| Outbound URLs (level 14) | `vet_public_url(url)`, `UrlRejectedError`, `address_is_not_public(address)` | `link_unfurl.vet_unfurl_url`, `link_unfurl.UnfurlRejected`, `link_unfurl.address_is_not_public` |
| Media type (level 14) | `sniff_raster_mime(head)`, `RASTER_SNIFF_BYTES` | `messaging.raster.sniff_raster_mime`, `messaging.raster.SNIFF_BYTES` |
| Markdown (level 21) | `iter_fence_spans(text)` | `messaging.split.iter_fence_spans` |
| MCP server (level 28) | `serve_mcp_tools(server_name, version, tools, call_tool, *, app_name)` | `mcp_shared.run_mcp_stdio_loop` with `tools_owner=call_tool`; each call through `mcp_shared.call_tool_with_logging` (caller `app:<name>`), its arguments through `validation.coerce_mcp_tool_args_json_schema` and `validation.validate_mcp_tool_arguments` |

**Same safety semantics.** A read refuses exactly what the private read refuses and
raises the gateway's own `FileTooLargeError`; the path gate answers exactly what
`hooks.validate_file_path` answers (the empty, unrepresentable, Windows UNC and Windows
link refusals before any resolution, then the sensitive-path list on the `realpath`); a spawn the host cannot sandbox raises
the gateway's own `SandboxUnavailableError`; a refused URL raises the gateway's own
`UnfurlRejected` (as `UrlRejectedError`) with the same `invalid_url` or `blocked_url`
code, and the result is the gateway's own `link_unfurl.VettedUrl`, which is not an SDK
name: no app imports the class, so an app reads the result's `url`, `scheme`, `host`,
`wire_host`, `port`, `ip`, `addresses` and `domain` and never names its type. A pinned
copy refuses exactly what the private copy refuses (a link at the final name, a
hardlinked or non-regular source, an inode other than the one the caller vetted, a size
over its cap, an existing destination), and a refused walk raises the gateway's own
`PinnedPathRefusal`. The
exception classes are the private ones, not look-alikes, so an `except` written against
either catches both.
The sniff answers from the leading bytes the caller holds, never from a name or a declared
type (CWE-434), with the gateway's own table: no SVG, and a RIFF container only when
its form tag is `WEBP`. Its answer is the set the gateway can sniff, not an acceptance
list, so the app keeps its own allowlist on top and a type the gateway adds later does
not widen what the app takes (the `messaging/raster.py` contract in
[messaging](messaging.md)). `RASTER_SNIFF_BYTES` is bound from the gateway's own
`raster.SNIFF_BYTES` when `backend_sdk.media` is imported, so an app slicing its read
with it carries no hand-copied window. An app that names the package and still defines
its own shim function spelled `sniff_raster_mime` is counted at level 14 as well
(§33), which only asks for a higher `--min-sdk-level`.
The content checks answer about text the caller already holds and rewrite nothing.
`iter_credential_matches` yields the gateway's credential pattern scan as matches on
that text, so an app refuses a file or an upload that carries one. It matches more
than the redactor masks: an AWS access key ID is a match, and the redactor leaves it
standing as an identifier. `contains_exfiltration_url` is the exfiltration-URL scan answered as a
bool: the private scan returns warning strings that quote the flagged URL's domain and
up to 60 characters of its path and query, which is where a token that escaped the
credential patterns sits, so the warnings are not offered, for the same reason
`ScrubResult` carries counts (security.md, the `ctx.scrub` seam). It reads the
edition's exempt hosts and raises when they cannot be read, and the app refuses on a
raise. `CREDENTIAL_PLACEHOLDER` and `DENIED_ROOT_PARTS` are bound from the gateway's own
values when their submodule is imported, so an app carries no hand-copied
`[REDACTED: credential]` or directory list. Neither check is a redaction pass:
`scrub_outbound` stays the one way text leaves, and `security.redact_credentials` and
`security.redact_exfiltration_urls` stay unoffered alone, as on `ctx.scrub`.
`minimal_env` keeps only the location hints of this process's own environment (the
`registry_pipeline.subprocess_env` allowlist) and adds the caller's `extra`, so it
removes variables and reads nothing the process did not already have.
The tool lookups (level 18) answer with a path or `None` from the lookup the gateway
runs for its own children, in the caller's process: `trusted_git_bin` and
`trusted_system_bin` read only the fixed system directories (and Git for Windows' fixed
roots), never `PATH`, so a shim planted on `PATH` is not what the app runs; `uv_executable`
is `env.resolve_uv` (the `uv` wheel's locator, then an absolute `PATH` hit), the `uv` the
renderer puts in `{UV_BIN}`, published under a new spelling because a current pin that
names the package already spells `resolve_uv`; `nvm_version_bin_dirs` is the nvm
share of the gateway's Node search. `agent_template_host_values` is
`agent_template_values.host_values`, the function the renderer itself calls, so it
answers `{UV_BIN}`, `{HOST_PATH}` and `{PATH_SEP}` as they are rendered, with a value the
host cannot compute left out. `{APP_ROOT}` and `{APP_DATA}` are not in it: computing
them takes an app name, and another app's directory is a path outside the caller's own
data; the app holds its own checkout and `ctx.data_dir`. `address_covers_loopback` is a
predicate over a bind-address string the caller holds. None of these opens, lists or
enumerates anything a same-user process could not read itself.
The level-21 names are delegates to functions the gateway already runs on its own
files, so each repeats, narrows or refuses a call the app's own process could make:
the three retries repeat one `os.replace`, `os.rename` or read only on a Windows
`PermissionError`, off the event loop, under the gateway's own budget (the private
`replace_with_retry`'s `budget_s` is not offered, as no app uses it).
`read_bytes_with_retry` is a plain read that follows links and asks no gate, which its
docstring and the api-reference row say: a path a person named is read through
`read_bytes_nofollow`. `restrict_to_owner` only narrows who can open a file the caller
already owns. `open_file_no_reparse` offers `nonblocking` and not the private
`links_only`, which narrows the Windows refusal, or `deny_write`, which no app in the
batch uses. `rename_noreplace` raises `NotImplementedError` where it cannot keep the
no-replace contract, and nothing offers a check-then-rename fallback.
`redact_local_paths` returns the private pass's notes, which count lengths and quote no
path; it removes paths, not credentials, so `scrub_outbound` stays the one way text
leaves. `worktree_probe_failure_is_empty_scope` and `iter_fence_spans` are predicates and
scanners over what the caller holds. The pin tool counts each name as a whole word
(§33), so `restrict_to_owner` is also counted where a tree passes it as
`atomic_write`'s level-7 keyword, and a tree that vendors a function under one of these
names (the meetings pin's `replace_with_retry` and `read_bytes_with_retry`) is counted at
level 21 too; the meetings row carries `minAppSdkLevel` 21 for that reason, which a
host at this level always meets.
The same tree also defines its own `mkdirs_owner_only` and `owner_only_opener_for`
(in its backend's file helpers), which level 22 publishes, so the whole-word scan counts it at 22. It
calls neither name through the SDK, only its own copies, so the row is held at 21: no use
in the tree needs level 22. A re-pin of that tree states `--min-sdk-level 22` until those
copies are renamed or replaced by the SDK names.
The owner-only and lock-file helpers (level 22) act in the caller's process on paths the
caller names, so they only decide how a file the app could create anyway is born:
`mkdirs_owner_only` makes every missing directory `0700`, `owner_only_opener_for`
answers the `0600`, no-follow opener inside the data home and `None` (a plain `open`)
outside it, and `prepare_owner_only_sqlite` creates a missing database empty and `0600`
so SQLite's sidecars inherit the mode. `open_lock_file` opens a lock file read-write
without truncating it, through `open_create_or_existing`, the exclusive-create-then-open
that keeps two racing creators on one inode. `stat_owned_by_current_user` answers about
a stat result the caller already holds, and `read_json_or` is the tolerant read whose
one warning names the exception class and the caller's label, never the path or bytes.
`node_bin_dirs` and `find_node_tool` (level 22) are the gateway's own Node search, the
version managers and the folder its Node setup recorded, answered as paths;
`isolated_python_argv` builds the argv the gateway gives its own Python children (`-s`, so
the user's site directory cannot shadow an import) and starts nothing; `awake_now` reads
the clock that stands still while the host sleeps. `reap_stale_tmp_packs` removes only a
regular `tmp_pack_*` file older than the gateway's own threshold from the object store of
a clone the caller names. The threshold is not a parameter, because a shorter one could
remove a pack a live fetch is still writing; every file it removes is one the calling
process could remove itself.
The pinned-parent write (level 27) is the same `atomic_write` with the private
`parent_dir_fd` forwarded: a descriptor the caller pinned (`pin_parent`), the temp file
created `O_CREAT | O_EXCL | O_NOFOLLOW` relative to it and published by a `renameat`
relative to it, so neither step resolves the parent by name and a folder swapped in at
the name after the caller's check cannot redirect the write. It only narrows a write
the app could make by name. The private refusals hold through it: a platform where
`pinned_parent_replace_supported()` is `False` (no `O_NOFOLLOW` or no descriptor-relative
`open` and `rename`, which is Windows) and a combination with `restrict_to_owner` (whose
lockdown names the temp file by path) raise `ValueError` instead of writing unpinned, and
`replace_budget_s` is not offered, as on the level-7 name. The liveness readers (level 27)
are the gateway's own key for a record that names a process: `current_process_identity`
answers `(pid_domain, start_id)` for the caller, and `pid_identity_alive` answers `None`
for a PID of another host or PID namespace, `False` for a PID that is gone or now names a
process with another start identity, and `True` for the caller itself or a live process
whose identity matches or cannot be compared. Unlike the level-18 process names left out
below, they list nothing and signal nothing: the answer is about one PID the caller
already holds, the probe any process of the same user can make, and a key whose PID is
not a positive `int` or whose parts are not a `str` or `None` is refused before anything
is probed.
`checkout_filter_reason` (level 22) is the worktree route's own refusal of a repository
that declares a checkout filter driver (`filter.<name>.process`, `.smudge` or `.clean`) in
its `--local` scope or, with `extensions.worktreeConfig` on, its `--worktree` scope, includes
followed; an unreadable live scope is a refusal. Delegating to the route's function, rather
than restating the probe through `run_sandboxed_async` or as a parse of `.git/config`, is
what keeps the verdict the host's own: a parse cannot follow `include.path` and
`includeIf` as git does, and a restated probe would drift from the route's. Its git already
runs only through the chokepoint at `strict`, with config-defined hooks disabled by name and
`core.hooksPath` and `core.fsmonitor` overridden, and it takes no binary; the git it runs is
the route's `git`, resolved inside the sandbox. On a host with no sandbox backend it goes as
the route's check goes: unsandboxed when `agent.sandbox_allow_unsandboxed_exec` allows it,
and `SandboxUnavailableError` with no git run only when that is off or `config.json` is
absent. `test_app_backend_sdk_git_checkout.py` pins
the two verdicts equal on every case the route distinguishes.
The tier reads and policy answers (level 22) are read-only and refuse-only.
`configured_sandbox_mode` is the operator's `agent.sandbox` value, with the gateway's
fallback on an unreadable config, and `effective_sandbox_mode` is that value clamped up to
the governed `sandbox.min_level` floor, the tier `wrap_argv` applies; it raises when a host
that must be governed cannot compose its policy, and the app refuses on a raise.
`publish_denied_reason` is the publish chokepoint the gateway's own routes ask, keyed on the
request's `X-Session-Key`. Its `lists_checked_by_caller` skip is not offered, since only the
core deploy path checks the lists itself, and a refusal is never answered as a falsy value.
`gitlab_hosts` is the operator's `dashboard.gitlab_hosts` list, for wording, never for
admitting a host. `gitlab_ambient_token_allowed` is the gateway's rule for where the unscoped
GitLab token variables may go (`gitlab.com` only, since they carry no host binding), answered
from the host name alone: it reads no token, environment, file or path and logs nothing, so
it says nothing about whether a token exists, only whether one may be presented. `contains_credential_finding` answers the deploy scan's hard-credential
verdict as a bool, wider than `iter_credential_matches` (a private-key header, vendor key
shapes, a base64 AWS key id), and never hands back the findings, whose snippets carry part
of the match. `sanitize_json_values` returns a copy of a decoded body with every string
through the hidden-character sanitizer.
The context errors (level 22) are the classes `ctx.job` and `ctx.spawn` raise, bound
from their owners, so an `except` against either spelling catches both. Two context
members join them for an in-process app, neither gated by a permission. `ctx.skills_dir` is
`app_skills_dir` for the context's own name, the namespaced folder registration writes,
so it names no other app's folder and asking creates nothing. `ctx.is_restricted_session`
is a coroutine that runs both halves of the memory write gate in its order, because the
restricted-mode half alone answers `False` for a key it does not know: recognition first,
so a missing key, a key no live slot, session, channel or saved transcript owns, and a
saved private mode answer `True`, and then the restricted-mode predicate
(`apps/session_check_sdk.py`). Every decision is in the Security Event Log under
`<app>.session_check`, with the app half from the context, and every `True` ends on a
denial: the recognizer writes its own row for each of its refusals, a recognized session
the second half restricts gets the gate's own `restricted_session_block` denial after the
recognizer's allowed row (the pair the memory write gate writes for the same case), and
the two outcomes the gate never reaches, a request without dashboard state
(`no_dashboard_state`) and a check that raises (`session_check_failed`), are denied with
a row too. An allowed session leaves no denial. Each of those answers `True`, so it can
only remove access. `ctx.refresh_agents` rewrites the app's own declared agents now, for an app whose
agents derive from something it changes at runtime (its MCP reach policy). It is
`bridges.refresh_app_agents` for the context's name, so no other app's agents are named,
and it writes dispatchable agent configs, so it runs only while the owner's enable stands,
read from the sandbox-sealed marker `host_exec_grants.host_exec_granted` (the pod gate's and
the app-token scope's source), never from `installed.json`, which in-sandbox code can forge.
An absent or unreadable marker refuses before anything is written, and the marker is read
again after the rewrite: a disable that landed meanwhile (the CLI disables from another
process) has the app's agents deregistered, the before-and-after pair
`backend_runtime/registration.py` uses. It runs under the app's lifecycle lock, and once
taken the lock is held until the rewrite's worker thread returns, even past the caller's
30-second deadline: releasing it at the deadline would let a disable deregister and finish
while the worker is still writing, leaving a disabled app's agents registered. The
deadline bounds only the caller's wait. Waiting for the lock is abandoned at it, so a call
from the app's own lifecycle hook answers `timed_out` instead of deadlocking, and a
rewrite still running at it also answers `timed_out` and finishes on its own, with a
disable that arrives meanwhile waiting for it. Every refusal writes one
`app_execution_admission` denial with the app as the caller and source `app_context`, as
the host's admission and in-process token exchange decisions do: the marker refusal before
the rewrite, the one after it, and a lock not free in time; a rewrite still running at the
deadline is not a refusal, and its own marker checks write one if it ends refused. Each
row is best effort, as the host's admission audit is. The answer is an `AgentRefresh`: the rewritten names, the declared count
and a `refused` code. The pin tool counts all three members at level 22 through
`_CONTEXT_SEAMS`.

**Context reads and settings** (level 26). Five context members and three backend SDK
names, none gated by a permission, each answering with the app's own data or a value
the dashboard already shows every page. `ctx.data_home` is `config_dir()` at each
access, the in-process spelling of the `KIROCREW_HOME` a spawned backend gets; it names
the folder `ctx.data_dir` is under and grants nothing. `ctx.model_list(request)` and
`ctx.agent_roster(request)` hand the aiohttp request the app's own route is answering,
unchanged, to the dashboard's `GET /api/models` and `GET /api/agents/catalog` handlers,
looked up at call time (`apps/host_lists_sdk.py`), and return their `web.Response` as
is, a coded 503 for a signed-out or cold harness included; anything but a
`web.Request` is `TypeError` before a handler runs. The former built-ins answered
their own `/models` and `/agents` routes exactly so, by private name. No model id is
named: the list is the one the model selection path builds
([model-selection](../common/model-selection.md)), and the handlers' own rules hold for
the request (the agent catalog's `deny_app_slot_access` for an app token that names a
slot, the file path gate on a `project_path`). `is_model_picker_id` is the picker's own
id grammar, a shape check for an id a person picked from that list.
`ctx.entry_point_admission(ep)` (`apps/entry_point_admission_sdk.py`) is the fleet's
plugin admission answer for a package that plugs into an entry-point group of the app's
own, the decision `platform.discovery` makes for a platform plugin: read-only (it never
calls `seed_default_policy`, the first run's job, and never loads `ep`), fail-closed (the
restrictive policy `load_admission_policy` returns for a missing or unreadable file, an
evaluation that raises, an `allowed` that is not a plain `True` and an allowed row that
cannot be written are not admitted; so is the gateway's own `PLUGIN_GROUP`, admitted at
boot), and audited: one `<app>.entry_point_admission` row per answer, the allowed one
through `record_or_raise`, a denial best effort with the reason. Anything but an
`importlib.metadata.EntryPoint` is `TypeError` before anything is read.
`ctx.lifecycle.host_exec_granted()` is §32b's. `ui_language` is the resolver the
gateway's own session context uses over the operator's `dashboard.language`, `""` (not
known, never English) on a raise, and `normalize_ui_language_tag` the one gate a
request's language hint passes, so no app carries a copy of the shipped-catalog list.
Vetted for level 26 and left out: naming the app's data directory to its own stdio MCP
server in a declared `env` entry. The declared env is part of the launch an operator
approves for the MCP gateway pool (`launch_approval.env_fingerprint`), so a
gateway-added variable would move the fingerprint of every app stdio server and stop
each existing approval from matching, and folding it out of the fingerprint or adding
it after the match is a change to the pool's approval contract, not an App Kit seam.
The server's own tree sits in `app_dir(<app>)`, beside the `data` folder `ctx.data_dir`
is. The pin tool counts
the four new context attributes at level 26 through `_CONTEXT_SEAMS`; the
`run_oneshot` keyword and the `ctx.lifecycle` method are not counted, as no member of a
level-2 seam is, so a row whose tree uses one names the level itself
(`--min-sdk-level`).

**Verified download** (level 20). `verified_download(url, dest, *, sha256, size)` in a
spawned backend and `ctx.verified_download(...)` in-process are one call,
`apps.download_sdk.download_into`, which fetches one https file into the app's own data
directory: the backend SDK spelling for the `KIROCREW_APP_NAME` the gateway set (a
blank or malformed one raises `LookupError`; it takes no app name), the context
spelling for the context's own `name` and `data_dir`. The design is one writer per
destination, and each guarantee below follows from it.

- *One writer.* Before it creates anything the fetch takes an exclusive
  `platform_compat.file_lock` (`wait=False`) on `.kc-dl.lock` in the destination's
  folder, and holds it until its staging file is installed or removed: `flock` on POSIX,
  a byte-0 `msvcrt.locking` range on Windows, both per open handle, so two fetches in
  one process exclude each other as two processes do. A second fetch into that folder
  raises `VerifiedDownloadError` at once and is never run beside the first, so no
  cleanup of one fetch can meet a file another fetch wrote. The lock is keyed on the
  folder the fetch holds open, not on the file name, because one filesystem folds
  several spellings of a name together (case, a trailing dot, a Windows short name) and
  a lock keyed on one spelling would let two spellings of one destination run at once.
  The lock file is opened with no truncation and never through a link
  (`open_create_or_existing` with `O_NOFOLLOW` relative to the folder on POSIX,
  `open_create_no_reparse` on Windows), is never written and is never removed:
  removing a lock file another fetch holds splits the lock in two.
- *Verified before visible.* The bytes stream into `.<32 hex>.kc-dl`, created
  `O_CREAT | O_EXCL` in the destination's own folder, so the install is one
  same-filesystem rename, and `download_to` (`size` and `min_bytes` both the declared
  size) installs only when the length and the sha256 both match. A mismatch leaves the
  destination as it was. `sha256` is 64 hex characters and `size` an exact length from 1
  to `asset_downloader.DEFAULT_MAX_BYTES`, both required.
- *Only its own files removed.* Every filesystem step of the transfer goes through
  `_OwnFiles`, an `asset_downloader.PinnedTargetDir` that records the identity (device,
  inode) of each file it creates exclusively and removes a name only while the name
  still has one of those identities; anything else at the name is logged and left. An
  identity is forgotten once its file is removed, because the filesystem can give the
  freed inode number to the next file anyone makes in the folder. That
  covers the engine's own refusal cleanup (a stale staging name, an overflow, a digest
  or size mismatch, the post-rename identity check of `install_verified`), and a final
  `discard_own` of the staging name runs on every exit while the lock is held. A
  destination whose post-rename identity is not the verified file is reported and left,
  never unlinked. The residual is the two steps of a removal, an identity read and an
  `unlink`: a process outside the SDK that swaps a file in at the fetch's random staging
  name between them loses it; no other fetch can, because none runs in the folder.
- *Contained.* `dest` is a relative path of plain names, parsed once: an anchor, a
  drive or `..` raises `ValueError`, as does a file name that is the lock file's, ends
  like a staging file's or ends in a dot or a space. The data directory is resolved
  once (`realpath`, so a link at or above it is followed once, as every other write of
  the app's through `ctx.data_dir` follows it), and then it and each folder of `dest`
  are pinned from the filesystem root down through
  `platform_compat.pinned_directory(..., links_only=True)` and `PinnedDirectory.child`,
  which refuse a link or a junction at any component (on Windows `child` also checks
  the kernel's final path of each folder against its parent's). The chain stays open for
  the whole fetch: on POSIX every file step is relative to the last descriptor
  (`PinnedDirectory.fileno`), and on Windows the held handles stop every folder on the
  path from being renamed while the steps go by path. A missing folder, a file or a link
  on the way raises `VerifiedDownloadError` before anything is fetched; the call creates
  no folder. The file lands owner-only on POSIX (`0o600`) and with the folder's
  inherited access on Windows.
- *Held to the folder that was checked.* The pin does not stop a same-user process from
  turning an EMPTY Windows folder into a junction in place (`platform_compat.pin_directory`
  refuses no `FILE_WRITE_ATTRIBUTES` holder), and a step by path would then land in the
  junction's target. So the lock is the folder's first entry: on Windows its create is
  refused when the pinned folder already reads as a link, and its handle, held without
  delete sharing for the whole fetch, keeps the folder non-empty, which a junction
  cannot be. Then, on every platform, three handles are held to the kernel's own answer
  for them (`pinned_fs.fd_real_path`, `GetFinalPathNameByHandleW` on Windows), through
  `_OwnFiles.require_inside`: the pinned folder's must be the folder that was checked
  (folded as the OS compares names) and the handle's parent must be that folder. The
  lock is checked when it is opened, before anything is fetched; the staging file right
  before the rename that publishes it; the destination right after the install, before
  success is reported, and a refused install removes the file if it is still this
  fetch's own. A folder or an ancestor moved after the pin reads as another place, and
  an unreadable answer refuses. The residual is the Windows lock create, which goes by
  path: a folder turned into a junction between the link check and that create gets an
  empty lock file in the junction's target, never truncated and never written, and the
  fetch is refused.
- *The engine's network.* https only; the certificate and the host name are verified
  (`asset_downloader.make_ssl_context`) and no context, connection or redirect argument
  is offered, so nothing turns either check off; a redirect is followed only on the same
  host and port (`_SameHostRedirectHandler`), the engine's policy for a url whose origin
  it cannot vouch for. The address the url names is not judged: the request runs in the
  caller's own process, which can reach that address with a client of its own, so an
  address rule here would narrow nothing, and dialing only vetted addresses would need a
  second HTTPS connection class beside the engine's. A GitHub release or `/archive/` url
  answers with a redirect to another host, so an app fetching one uses a url that serves
  the bytes itself (the `codeload.github.com` tarball, an operator's mirror).

A failure raises `VerifiedDownloadError`, an `OSError`, with the engine's own reason,
which names a host and a local path and never the url's path or a credential. The call
blocks for the whole transfer and raises `RuntimeError` on an event-loop thread, so an
in-process app runs it through `asyncio.to_thread`. It has no redirect switch, no
optional digest, no progress callback and no target outside the data directory, and it
is not gated by a permission: it only narrows a fetch the app's own code could make
into its own directory.

**An app's own MCP server** (level 28). `serve_mcp_tools` is the stdio server an app
runs for the tools its agents call, the gateway's loop and checks by reference
(`apps/backend_sdk/mcp_server.py`). It copies *tools* once through JSON (each a named
tool, listed once, or `ValueError`), and that copy is what `tools/list` answers and what
each call's arguments are checked against, so the schema enforced is the schema
published. A call that names a tool the server does not list, or whose arguments fail
the gateway's fail-closed schema subset after the string-retyping repair, is refused
before the app's handler runs; a handler that raises, or answers with anything but text,
becomes an `Error: <tool> failed: ...` answer, its markers neutralized. Every call,
refused or run, writes the one `tool_invocation` row `call_tool_with_logging` writes,
with `session_key` (the row's caller) `app:<name>` and `downstream_service`
`<name>:<server>`, the registered server's key, and every string argument withheld. The
name is the `app_name` the app passes, a required argument, and must match the app-name
grammar (`LookupError`). It is never read from the environment: kiro-cli starts the
server from the manifest's `mcpServers` entry with no app name of its own, so a fallback
would only ever be absent or stale. Attribution is cooperative, as for
`audit_log`, and the rows are not `critical`. A process the gateway did not boot
resolves its platform context first (`_platform.ensure_context`), so the rows are
redacted under the edition's policy. Whether the managed tool policy applies is decided
by where `call_tool` lives (`run_mcp_stdio_loop`'s `tools_owner`, read by
`serves_managed_tools`), because the SDK's own wrapper is gateway code: an installed
app's handler is outside the package, so its calls are not refused by a policy read
that names only the gateway's managed tools and that a server on the shared runtime
could never attest, exactly as when the app hands the loop its own handler. A handler
under the package (a wheel copy) keeps the policy, and a handler whose code location
cannot be read keeps it too. It holds nothing per caller: the server's name, the app's
name and the tool copy are fixed at start and the same for every call. It adds no
reach, so no permission gates it: the tools are the app's own, in the app's own process.

**No widening knob.** A public signature carries only the parameters the apps use, and
never one that adds reach. `sandboxed_argv` accepts the `standard` and `strict` tiers
and refuses any other value (`off` included) with `ValueError` before anything is
prepared; the private chokepoint's `extra_visible_dirs`, `extra_private_dirs`,
`extra_writable_dirs`, `first_party_fixed_argv` and `is_kiro_cli` lift a mask, open a
window or a write window in a sealed parent or reclassify the child, which is the
gateway's decision for its own spawns, so they are not offered. `extra_hidden_dirs`
(level 18) is offered because it only adds masks: with none of those options beside
it, an added mask cannot cancel one the tier applies (a cancellation needs a visible
path, `sandbox_plan.hidden_path_contains_visible_path`), so the data home's secret
floor stays hidden whatever an app passes. Each entry is made absolute once, against
the process's working directory, and that one spelling is checked and forwarded. An
entry that is, holds or sits in one of the data home's read-only leaves is refused with
`ValueError`: those are the ceilings and gateway records in-sandbox code reads, and
hiding a ceiling from the process that enforces it reads as the permissive default, so
that mask would remove the ceiling rather than protect it (the keystone note in
`sandbox_leaves.py`). A spawn `sandbox.credential_mask_applies` says would not carry the
masks (no backend, or a spawn already inside a Kiro Crew sandbox) raises
`SandboxUnavailableError` rather than start the child with the paths readable. The
checks resolve paths and can probe the backend, so the async forms run them on a worker
thread, and every refusal comes before anything is prepared.
`hide_data_home_secrets` (level 21) is the same mask fed from the gateway's own list
instead of the caller's: every path of `security.sensitive_home_dirs()` (the credential
homes, `.env`, `live_target.json`, `.local_secret`, `sel_hmac.key` and the rest of the
read+write floor), joined to the home directory and re-anchored under a relocated data
home as the sandbox re-anchors its own leaves, and every read-only leaf of the data home
at the same spellings, less every entry that is, holds or sits in one of the four
governance ceilings (`READABLE_CEILING_LEAVES`: `security_policy.json`, `profiles`,
`admission_policy.json`, `computer_use.json`). That is the maintainer decision on #26967
(issuecomment-7253353715): the child may read those four, never write them, and every
secret stays hidden, the read-only leaves that hold a token or a key included, such as
the per-bridge tokens of `crew-oauth-bridge` and the signed `session-tokens`. Hiding a
read-only leaf from this one child removes nothing the gateway enforces: the seal stays
on every other process, and the namespace plan drops a leaf's read-only bind only where
a mask names that exact path. There is no second list of secrets: a path added to the
floor or to the read-only set reaches the mask with the wheel, and the four ceilings are
pinned to be read-only leaves. An app has no other public way to hide those secrets:
`extra_hidden_dirs` refuses the ceiling entries the floor's whole list carries, and the
app holds neither the list nor the live data home. It is meant for a child that runs a
document from anywhere (a TeX compile can typeset any file it reads). It only adds
masks, it is refused like `extra_hidden_dirs` when the spawn would not carry them, and
the async forms resolve the list on a worker thread. No entry of the floor holds one of
the four ceilings, and at both the default and a relocated data home exactly those four
stay readable while every secret leaf is hidden (pinned in
`test/test_app_backend_sdk_hidden_dirs.py`), because leaving out an entry that held a
ceiling would leave out the secrets beside it as well.
The read has no `admit_hardlinked` or `canonical_gate`. The path gate takes the path
alone, so neither `canonical_gate` nor `classify_sensitive` is offered: how the check is
bounded is the gateway's choice. Its answer judges a NAME, so the bytes come from
`read_bytes_nofollow` or a descriptor-pinned open, never a plain `open` of the result,
and its docstring and the api-reference row say so. The hardlink-admitting
`hooks.safe_read_file_bytes` is not offered under any name: `read_bytes_nofollow` is the
one public read. The URL check has no
`resolve`, `allow_any_port` or `allow_private`: the first lets the caller choose the
answers that are checked, the second lifts the 80/443 port rule and the third narrows
the address rule to link-local and metadata addresses, each the gateway's choice for
its own probes, so `vet_public_url` takes the URL alone and always applies the full
public-address rule. It opens no connection and pins nothing, so the caller dials
only the result's `addresses`, through a resolver keyed on its `wire_host`; a
second resolution at connect time would dial an address the check never saw. It
blocks on one `getaddrinfo`, so an in-process app calls it from a worker thread.
`address_is_not_public` keeps the private polarity (`True` means refuse) and answers
`True` for a value that is not an IP literal. The pinned walk has no `refusal` type, so
it always raises `PinnedPathRefusal`, and the copy has no `src_fd`, `dst_dir_fd` /
`dst_name`, `skip_existing`, `skip_unreadable` or `on_opened`, which no app uses. The
copy holds no policy and does not ask the sensitive-path gate, as the private one does
not: the caller asks `is_sensitive_path` first. The SDK spawns nothing that
is not sandboxed: `run_sandboxed` and `run_sandboxed_async` prepare through the
chokepoint and run under the resource limits in the same function, with the
scrubbed environment and the cleanup path removed on every outcome, so
`test/test_spawn_audit.py` sees both as routed. `run_sandboxed` forwards only the
`subprocess.run` keywords in `spawn.RUN_KWARGS` (stdio, `cwd`, `timeout`, `check`,
text decoding) and refuses every other one with `TypeError` before preparing,
because `run_limited` and `subprocess.run` also take keywords that add reach:
`profile="none"` lifts the resource limits, `executable` replaces the program the
sandbox wrapper starts, and `pass_fds` / `close_fds` hand the child the caller's
descriptors beyond its stdio. The async one starts the child in its own process group on POSIX
(`start_new_session`) and reads that group id while the child is alive
(`platform_compat._isolated_group_of_live_child`). On a timeout or a cancel it
SIGKILLs that group before `kill_and_reap`, which does not group-kill a child it has
already reaped: the id cannot name another group while any member of this one lives,
so a descendant that outlived the child (`sh -c "work &"`) is reached too. A
descendant that `setsid()`-ed away is outside the group. `run_sandboxed` kills the
child on a timeout, its whole tree on Windows, but not a POSIX descendant that
outlives it; its docstring and the api-reference row point such a child at the
async form. The private limited spawners, which run whatever argv they are
handed, are not offered. `max_output_bytes` only lowers what the async run returns:
`None` keeps the uncapped read, and anything but a positive int raises `ValueError`
before anything is prepared. With a cap, both pipes are drained at once in 64 KiB steps
(no deadlock on a full pipe) and at most the cap is kept of each; once either passes
it, the child is stopped and `OutputLimitExceeded`, a `subprocess.SubprocessError`,
carries the kept bytes and the cap but no argv in its message. No exit of a capped run
reads a pipe without a bound. Past the cap, on a timeout and on a cancel its cleanup
(`spawn._stop_capped`) sends the uncapped run's signals (the group read while the child
lived, the tree, the child), then drains both pipes in 64 KiB reads it discards and
reaps the child (`platform_compat._discard_output_until_exit`), under
`REAP_TIMEOUT_SECS`, in the same shielded task as `kill_and_reap`. `kill_and_reap`
itself reaps through `communicate()`, which would keep everything a descendant that
`setsid()`-ed out of the group still writes to the pipes it inherited; past the reap
deadline nothing reads such a writer's pipes, so the pipe's flow control, not this
process's memory, holds it back. The uncapped run (`max_output_bytes=None`) keeps
`communicate()` and `kill_and_reap` unchanged. The git hook names are listed by a
git that runs inside the sandbox at the caller's tier, through `sandboxed_spawn_argv`
read at call time: `git_config_hooks`' unsandboxed default runner and its `runner`,
`spawn_argv` and `git` parameters each pick what runs outside that chokepoint, so none
is offered, and the listing reaches nothing a `run_sandboxed` git could not. A relative
`cwd` is joined to the process's working directory once, in
`config_hook_disable_args_sandboxed`, and that one path is both the listing git's
working directory and its `-C` target, so the scan reads the repository the caller's git
call runs in rather than `<cwd>/<cwd>`. Its answer
is argv entries (`-c hook.<name>.enabled=false` per name, then the submodule-recursion
pins), and a refusal is the gateway's own `ConfigHookScanError`. Nothing here is gated by a
permission because nothing adds reach: the controls only refuse, redact, record or
confine (the URL check's one `getaddrinfo` is a lookup any backend can make, and a
pinned copy writes nothing a plain copy by the same process could not), and an
in-process app could call the private names anyway.

**Sandboxed child** (level 29, ruling D12 A on #26967: "provide a restricted handle").
`start_sandboxed_child` in a spawned backend and `ctx.start_sandboxed_child` in-process are
one call, `apps.backend_sdk.children.start_child`, for the `KIROCREW_APP_NAME` the gateway
set (a blank or malformed one raises `LookupError`; the attribution is cooperative, as it is
for `audit_log()`) or the context's own `name`. It starts
a program that keeps running while the app reads its output, and hands back a
`SandboxedChild`. What the handle can do, and nothing else:

- *Gated, on every start.* `permissions.sandboxedChildren` as the literal `true` in the
  app's live manifest (`manager.get_app_manifest`), and the owner's enable read from the
  sandbox-sealed marker (`host_exec_grants.host_exec_granted`), never `installed.json`
  (`apps/sandboxed_child_host.py`, `denial_cause`). A manifest that cannot be read
  refuses. So does a host that cannot stop a tree safely: on POSIX the supervisor must be
  able to pin a member with a pidfd (`_process_group_supervisor.can_reap`, false on macOS
  and on a Linux host whose seccomp profile refuses `pidfd_open`, the CodeBuild case of
  #45138), and on Windows the child must join its Job. Each refusal raises
  `SandboxedChildRefused` with its `reason` (`not_declared`, `not_enabled`,
  `grant_unreadable`, `unsupported_host`) after one `app_execution_admission` denial row
  with the app as the caller, source `app_context` or `app_backend` and resources
  `action='sandboxed_child'`, the form `ctx.refresh_agents` writes; nothing is prepared
  or started. A start that passes every check writes the same row with the outcome
  `allowed` before it runs (`sandboxed_child_host.admitted`); neither row names the
  program, its arguments or its input. Every argument is checked before the grant, the hidden paths (a ceiling among them) and the environment's names and values included, so a refused argument writes no row. The grant is shown at install
  (the `format_permissions_summary` line and the trust prompt's box, through
  `official_catalog._DISCLOSED_PERMISSIONS` and `trustGrants`), and E9 refuses an adopted
  copy that declares it while its wheel copy does not.
- *Same sandbox, fixed ceiling.* The spawn goes through the chokepoint as
  `run_sandboxed_async`'s does, at `standard` or `strict` with `extra_hidden_dirs` and
  `hide_data_home_secrets` checked by the same functions, and with none of the
  chokepoint's lifting options, so the child gets the backend's own sandbox or a
  narrower one. `env` defaults to `minimal_env()`. The rlimit profile is the one the
  app's backend spawns with (`builtin_host_grants.build_rlimit_apps`: `build` for a
  built-in whose shipped grant asks for it, else `tool`, and `tool` when the grants
  cannot be read), applied after `exec` by the spawn shim; Linux adds the chokepoint's
  cgroup scope, and Windows the Job's `ActiveProcessLimit` and `JobMemoryLimit` from
  `resource_limits` (`sandbox._cgroup_limits_from_config`). No option picks a profile.
  The supervisor execs only an absolute path, so where the chokepoint passes the argv
  through unwrapped (a backend already inside its sandbox, the unsandboxed-exec opt-in)
  `_supervised_program` makes `argv[0]` absolute first: a bare name through the spawn
  shim's own `PATH` lookup, a relative path joined, unnormalized, to the child's `cwd`.
  Only a relative path with no absolute `cwd`, and a relative `PATH` hit, need this
  process's directory; when it is gone the first is refused before the grant and the
  second at launch, each with a `FileNotFoundError` naming the program, not left to exit
  127 with no output.
- *Bounded, redacted output.* Each pipe is read in 64 KiB steps, decoded, passed through
  `security.StreamRedactor(platform.redact_via_context)` under
  `redaction_switch.always_scan` (an app is never the owner alone, so no owner view or
  seam the start ran in can stand the credential pass down), and cut into `ChildLine`s
  of at most `max_line_chars` (the rest of a longer line is dropped and the line marked
  `truncated`). The CPU work runs off the event loop. Output the pass cannot redact (a
  companion that cannot compose raises) never reaches the app: the child is stopped
  (`redaction_failed`) and the rest of the pipe is read and dropped, and a reader that
  fails for any other reason stops the child too. At most `max_buffered_lines` lines
  are queued; a full queue stops that pipe's reads, so the child is held back by the
  pipe's flow control and memory is bounded by the two caps (their product at most
  `MAX_BUFFERED_CHARS`). Past `max_output_bytes` in all, the child is stopped
  (`output_limit`) and the rest of its output is read and dropped. Once a stop is
  asked, a full queue drops a line (counted in `dropped_lines`) instead of holding the
  reads, so the pipes drain to their end.
- *A stop that ends only its own tree.* On POSIX the child runs under the process-group
  supervisor as the group leader (`start_new_session`), with `--control-fd` naming the
  read end of a pipe whose write end only the handle holds (non-inheritable, so no other
  child of the process gets it). `stop()`, the `timeout` and the output cap close that
  end; the owner process exiting for any reason closes it too, the kernel's doing. The
  supervisor then ends every member of its own group (SIGTERM, `stop_grace`, SIGKILL),
  each pinned by a pidfd and its membership re-read before the signal
  (`_terminate_survivors`), repeating the SIGKILL sweep on every poll until the group is
  empty (`_kill_stragglers`), and with `--reap-survivors` it ends what the command left
  in the group once the command exits. The handle's own process signals nothing. On
  Windows the child starts suspended and joins a Job with `KILL_ON_JOB_CLOSE` and no
  `BREAKAWAY_OK` before it is resumed (`platform_compat.open_kill_on_close_job`); a stop
  and the child's own exit terminate the Job, and the owner exiting closes its only
  handle, which ends it. A child that cannot be put in its Job is killed through its own
  process handle and the start refused (`unsupported_host`); its start was already
  admitted, so the row it writes says the launch `failed` (`launch_refusal`), not a
  second admission decision. `stop()` waits `stop_grace` plus
  `platform_compat.REAP_TIMEOUT_SECS` and answers `None` when the tree did not confirm it
  was gone.
- *No pid and no port.* The handle's public surface is `read_line`, iteration, `wait`,
  `stop`, `returncode`, `stop_reason` and `dropped_lines`, on a `__slots__` class. It
  names no process id, sends no signal, lists no listening port and forwards none: the
  level-18 note below asked for the ports of the child's tree, and the ruling withheld
  them.
- *Reaped with its owner.* Every live child is in its process's registry
  (`sandboxed_child_host._REGISTRY`) by app name, and so is a start that is past the
  grant and still launching. An in-process app's are stopped by
  `hooks_integration.on_app_disable`, after the app's own `on_shutdown` and before its
  routes and modules go, so by every teardown that unloads the app's code: the dashboard's
  `teardown_app_runtime`, `stop_app_hooks_for_uninstall`, and the hook reconciler's for a
  reload, a denied reinstall or a disable made outside the gateway. A child that does not
  confirm its stop is a teardown failure (`sandboxed_children`), and the reconciler keeps
  the app's loaded record and retries. They are also stopped by the gateway's shutdown
  (`hooks_integration.on_gateway_shutdown`),
  which asks every tree to end and waits for them beside the backend sweep, cut at the
  same `_BACKEND_STOP_BUDGET_SECS` so the two take no more of the graceful budget than
  that sweep alone; a tree still ending at the cut ends with the process.
  Every operation that stops an app's code (disable, uninstall, trust revoke, the
  blanket-trust sweep, session re-consent, the hook reconciler's teardown) holds the app's stop fence
  (`bot_chat_app_tools.app_stop_fence`) from before its teardown until the stopped
  state is on disk, and sweeps the registry inside it. A start reads the fence
  (`sandboxed_child_host.stop_state`: the spans opened, and whether one is open) before
  it asks the grant, refusing while one is open, and registers only if none opened
  since, the check and the add in one stretch with no await, as the fence's opening is;
  the Bot chat mounts stamp the same pair for the same race. So a start that races a
  stop is either in the live set the sweep reads or refused (`not_enabled`, one row),
  and a launch already registered is asked to stop and hands that to the child it
  produces; a child that a fence refuses as it registers stays in the live set while it
  stops, so a teardown's retry waits for it. It reads the fence and not `app_lifecycle_lock`: install, update and enable
  run the app's own hooks under that lock, and a hook that started a child would wait
  on its own caller.
  A child whose output ends while it runs on is waited for until it exits; only a
  stop, the timeout, the cap, the teardown or its owner's exit ends it.
  A spawned backend's live in that backend's process, so the gateway's stop of the
  backend ends them through the control pipe or the Job. That is the runtime-ownership
  shape for a process that is not an agent runtime: its one owner holds the only claim,
  and the claim's end is the kernel closing a descriptor or a handle, so no orphan
  outlives it ([runtime-ownership](runtime-ownership.md), "Kill paths outside the
  runtime gate").

The residual is a descendant that leaves the child's process group with `setsid()`:
it is outside the group, as it is for `run_sandboxed_async`, so a stop does not reach
it, and while it holds the output open the handle reads it for `_EXIT_DRAIN_SECS` after
the child exits (not counting time spent waiting for the app to take a line), then
closes its end of the pipes. On Windows the Job holds every descendant, so there is no
such residual there.

**Audit attribution.** `audit_log()` returns the `ctx.audit` writer for the name in
`KIROCREW_APP_NAME`, which the gateway sets on every spawned backend, or for an
explicit `app_name`. With neither it raises `LookupError` when the writer is built,
so rows are never attributed to nobody, and `record` itself still never raises. The
attribution is cooperative, as it is for `ctx.audit`. The SEL log is written
cross-process under its chain lock (`sel_chain_lock`), so a spawned backend's row and
the gateway's own interleave safely.
`record_or_raise` (level 17) is the fail-closed form, for an action that must not run
unrecorded: the row `record` writes (`app:<name>`, `<name>.<operation>`, source `app`,
`api_access`), written synchronously with `critical=True`, so the write's own error
propagates and the app refuses the action. It takes no `caller`, `source`, `agent`,
`session_key` or tool field, so it cannot write a row that reads as the gateway's or as
a tool invocation, and it writes only under the name the gateway gave the app:
`ctx.audit` is built with the manifest name (`AuditSDK(..., named_by_gateway=True)` in
`apps/context.py`), and `audit_log()` counts as gateway-named only when its name is the
`KIROCREW_APP_NAME` the gateway set. A writer for a name the app chose refuses it with
`LookupError` before writing, so no public spelling writes a fail-closed row as another
app (constructing `AuditSDK` directly, or reaching `sel()`, stays outside what an
in-process API prevents). A spawned backend whose process cannot open the log gets that
error, which is the fail-closed answer; `POST /api/apps/<name>/_sel` with `critical:
true` (`apps/sel_routes.py`) is the gateway-written form of the same row.

**Pinned paths.** For a file a person named by path, which anything running as the
same user can swap for a link between a check and the open. The caller refuses the
path when `supports_pinned_walk()` is `False` (Windows, which has no `O_NOFOLLOW` or
`dir_fd`, so a by-name source there follows a final link), resolves it once, asks
`is_sensitive_path`, takes `pin_parent` of its directory and copies it with
`copy_file_pinned(dir_fd=, name=, expected_src_ident=, max_bytes=)` into a directory it
just created, since the destination is opened by name. `on_created` hands back the
copy's identity for a later reopen, and `fd_real_path` names where an opened descriptor
really is. `is_reparse_point` is a cheap name screen before the walk, not the guard; it
matches what `is_link_or_junction` matches on POSIX and, on Windows, any non-zero
`st_reparse_tag`, not only a symlink or a junction. The `on_skip` reason codes
(`symlink`, `not_regular`, `identity_changed`, `too_large`) are the private ones.

**Level.** `SDK_LEVEL` is `APP_SDK_LEVEL`; `BACKEND_SDK_LEVEL` is 7, the level that
publishes the package. The adoption pin tool counts any non-test source naming the
package as a level-7 use (§33), so a tree that adopts it is held on a host without it.
A name published later is a row of `_EXPORT_LEVELS` with its own level, and
`BACKEND_SDK_LEVEL` stays 7. Level 14 is one batch of such names, each added by its own
change, all sharing the level: `canonical_file_path`, `vet_public_url`,
`UrlRejectedError`, `address_is_not_public`, `sniff_raster_mime` and
`RASTER_SNIFF_BYTES`, and the descriptor-pinned path names `supports_pinned_walk`,
`is_reparse_point`, `pin_parent`, `copy_file_pinned`, `fd_real_path` and
`PinnedPathRefusal`. Level 17 is a second batch: `iter_credential_matches`,
`CREDENTIAL_PLACEHOLDER`, `contains_exfiltration_url`, `DENIED_ROOT_PARTS`,
`minimal_env`, `git_hook_disable_args`, `git_hook_disable_args_async`,
`GitHookScanError` and `OutputLimitExceeded`, plus a keyword and a method that are not
package attributes: `max_output_bytes` on `run_sandboxed_async`
(`_KEYWORD_LEVELS`) and `record_or_raise` on the audit writer
(`audit_sdk.METHOD_LEVELS`). Level 18 is a third batch: `trusted_git_bin`,
`trusted_system_bin`, `uv_executable`, `nvm_version_bin_dirs`,
`agent_template_host_values` and `address_covers_loopback`, plus the keyword
`extra_hidden_dirs` on the four spawn names (`_KEYWORD_LEVELS`). Level 20 is the
verified download: `verified_download` and `VerifiedDownloadError`, plus the context
method `ctx.verified_download`, which the pin tool counts at level 20 through its
`_CONTEXT_SEAMS`. Level 21 is a fourth batch: `read_bytes_with_retry`,
`replace_with_retry`, `rename_with_retry`, `restrict_to_owner`, `redact_local_paths`,
`WINDOWS_DEVICE_STEMS`, `worktree_probe_failure_is_empty_scope`, `open_file_no_reparse`,
`rename_noreplace`, `RENAME_NOREPLACE_AVAILABLE` and `iter_fence_spans`, plus the
keyword `hide_data_home_secrets` on the four spawn names (`_KEYWORD_LEVELS`). Level 22 is
a fifth batch: `mkdirs_owner_only`, `owner_only_opener_for`, `prepare_owner_only_sqlite`,
`read_json_or`, `open_lock_file`, `open_create_or_existing`, `stat_owned_by_current_user`,
`awake_now`, `node_bin_dirs`, `find_node_tool`, `isolated_python_argv`,
`reap_stale_tmp_packs`, `checkout_filter_reason`, `configured_sandbox_mode`,
`effective_sandbox_mode`, `publish_denied_reason`, `gitlab_hosts`,
`gitlab_ambient_token_allowed`, `contains_credential_finding`, `sanitize_json_values`,
`JobError`, `UnknownJobKind` and `SpawnError`, plus the context members `ctx.skills_dir`,
`ctx.is_restricted_session` and `ctx.refresh_agents` (`_CONTEXT_SEAMS`). Level 26 is a
sixth batch: `ui_language`, `normalize_ui_language_tag` and `is_model_picker_id`, plus
the context members `ctx.data_home`, `ctx.model_list`, `ctx.agent_roster` and
`ctx.entry_point_admission` (`_CONTEXT_SEAMS`). Level 27 adds
`pinned_parent_replace_supported`, `current_process_identity`, `pid_identity_alive` and
`CronStoreUnreadable`, plus the keyword `parent_dir_fd` on `atomic_write`
(`_KEYWORD_LEVELS`). Level 28 adds
`serve_mcp_tools`. Level 29 is the sandboxed child: `start_sandboxed_child`,
`SandboxedChild` and `SandboxedChildRefused`, plus the context method
`ctx.start_sandboxed_child` (`_CONTEXT_SEAMS`). A host from level 7
to 13 has the
package without the name, so an app feature-detects the name with `getattr` and keeps its
own refusal, and the pin tool counts a tree that names the package and the name as a use
of the name's level (§33), so a host below it keeps the wheel copy.

**Not in it yet.** The names the apps reach that this package does not cover stay
private and keep their `_host.py` gap: chat slot and auto-nudge internals (they belong
to the app-owned chat slot seam of ruling item 4),
`link_unfurl.pinned_connector` and `PinnedResolver`, the downloader's own staging and
install steps (`asset_downloader.open_staging_nofollow` and `install_verified`; the
verified download is the public form of `download_to`), `executors.subprocess_executor`,
`KiroCrewConfig` beyond the UI language (`ui_language`, level 26) and `config_dir` beyond
the data home itself (`ctx.data_home` in-process, `KIROCREW_HOME` in a spawned backend,
level 26), `platform.boot_platform`,
and the domain modules
(`knowledge`, `deploy`, `transcribe`, `vector_memory`, `cron` beyond
`CronStoreUnreadable`, level 27, since an app reaches its own jobs through `ctx.cron`,
`notifications.bus`). An app's own entries in its chat slots' crew log are §41's
level-30 crew log methods, not a `crew_log` name here. Three such reaches are closed outside this package, with no name
in it: a Knowledge Library upload is the declared `=/api/knowledge/ingest` route, an
artifact is made through `=/api/artifacts`, and a one-shot model call is
`ctx.turns.run_oneshot` (§ 32a) in place of `knowledge.llm_pool.LLMPool`, as Research
Lab's wheel copy declares them (§ 33, "Permission parity of the wheel copies"). The
workflow service is not offered: every workflow route refuses an app-owned caller
([workflows](workflows.md)), and a seam that ran one for an app would open what those
routes close. `platform.boot_platform` was vetted for level 17 and left out: it
is no predicate, constant or argv builder but the edition's composition root, which
reads the operator's config, runs companion discovery and the companion's code,
registers ACP backends and speech providers and installs the whole platform context,
its identity and credential providers included, as the calling process's global. What
the spawned backends that call it need is for the SDK's own names to resolve a context
on a non-standalone edition, and from level 21 they do, inside the SDK and under no
name (`backend_sdk/_platform.py`): the four spawn names, the two git hook names,
`scrub_outbound` and `audit_log`, and the level-22 names whose control reads the
context too (`effective_sandbox_mode`, the governed floor; `checkout_filter_reason`, the
sandbox chokepoint; `publish_denied_reason`, the publish ceiling) first call
`platform.bootstrap.resolve_context_unbooted` (the async names on a worker thread),
after their own argument checks and before the control runs. An installed context
(the gateway's, an in-process app's, a backend that booted itself) and the standalone
default are kept as they are. Otherwise the context is composed and checked by boot's
own steps (`_composed_and_checked`: companion discovery behind the admission gate, the
contract version, the security floor and every ceiling gate), because the edition's
sandbox dirs, credential patterns and ceiling are the companion's and come from nowhere
else, and only its policy slots are installed (`bootstrap.UNBOOTED_POLICY_SLOTS`:
`sandbox`, `credentials`, `security`, `denied_rules`, `agent_executable` and
`governance`, the slots the SDK's own controls read), over the public default for every
other slot. `credentials` there is the redaction's pattern policy and holds no secret.
So the app's process holds none of the edition's credential-bearing providers: its
`identity`, `agent_identity` (workload token vending), `browser_credentials`
(session cookies), model `providers`, `speech`, `tunnel`, `remote_provisioners` and the
rest answer as the open-source defaults, which vend, hand out and watch nothing. A slot
added to the context later is a default there too unless it is named a policy slot.
The companion's code still runs to compose; what it composes beyond the policy is not
installed. None of boot's registrations run (no edition ACP backend, no `agent_backend` narrowing, no
publish provider, no STT re-read), and a composition boot refuses raises
`PlatformCompositionError` from the name and runs nothing. The other names resolve
none: they read no context, or, as the exfiltration-URL check reads the edition's
exempt hosts, read only an installed one and answer more strictly without it. So the
package stays cheap to import and a path check loads no edition. A backend on a
level-21 host can drop its own `boot_platform` call.
Vetted for level 18 and left out: `platform_compat.find_port_listeners`, `get_ppid` and
`kill_process_tree` (and its async form). Each takes any port or pid, so it lists or
signals processes the app did not start, the gateway's own and, on Windows, other
users' included, and a parent-pid check cannot tell an in-process app's child from the
gateway's. The safe shape answers only about a child the SDK itself started: a
long-lived sandboxed child handle whose stop kills that child's tree. It ships at level
29 (the **Sandboxed child** paragraph above) without the answer that would name the
loopback ports the tree listens on, which ruling D12 A withheld with every other pid
and port power. The uploads root
(`<data home>/uploads`, which `/api/upload/file` writes) is left out too: it holds every
picture a person pasted into any chat, so a path to it is a path outside the app's own
data. An app that keeps work files there moves them to `ctx.data_dir`; reading a file
the person handed to the app is a call that resolves that one upload, not a directory.
Vetted for level 22 and left out. `ctx.notify(title, body)`: the generic seam already
exists, `POST /api/notifications/push` with the app token on a channel the manifest
declares, attributed to the app and rate limited per app; a context call that delivered
without the declared channel and the rate limit would widen what an app can post, and the
by-reference form needs that handler's checks moved into a callable owner first.
`platform.update_governance.repo_exec_driver_reason` and
`nested_repo_exec_driver_reason`: each runs git in the caller's process, outside the OS
sandbox, with a binary the caller may name, which the level-17 git-hook names declined to
offer and the level-22 ruling forbids; the checkout refusal ships instead as
`checkout_filter_reason`, the worktree route's own sandboxed check. A "path is under the agent
scratch root" predicate: no core owner exists to delegate to, and `agent_scratch.scratch_root`
itself names a directory outside the app's own data, which the uploads root above shows
is not a path to hand out.

**One accepted gap.** Meetings ships no wheel copy while its pinned tree still looks up
two private names, both for its recording import: `sandbox.prime_voice_runtime_sandbox_paths`
(the agent-denied staging root) and the batch functions of `transcribe`. The maintainer
accepted these lookups on 2026-11-28 as the one exception to the rule that a gap blocks
deleting the copy. Each fails closed: the import answers 503 `transcription_unavailable`
and the app's health names the cause, while live transcription over `/api/ws/stt` names
neither. `test/test_core_meetings_decoupling.py` resolves each name the way the app does
and binds the arguments it passes, so a rename or a changed call shape fails in core
first.

Writers: `apps/backend_sdk/__init__.py`, `apps/backend_sdk/paths.py`,
`apps/backend_sdk/files.py`, `apps/backend_sdk/redaction.py`,
`apps/backend_sdk/audit.py`, `apps/backend_sdk/spawn.py`,
`apps/backend_sdk/process.py`, `apps/backend_sdk/urls.py`, `apps/backend_sdk/media.py`,
`apps/backend_sdk/pinned.py`, `apps/backend_sdk/content.py`,
`apps/backend_sdk/git_hooks.py`, `apps/backend_sdk/tools.py`,
`apps/backend_sdk/download.py`, `apps/backend_sdk/git_scope.py`,
`apps/backend_sdk/markdown.py`, `apps/backend_sdk/pinned_leaf.py`, `apps/backend_sdk/_platform.py`,
`apps/backend_sdk/git_packs.py`, `apps/backend_sdk/git_checkout.py`,
`apps/backend_sdk/host_policy.py`, `apps/backend_sdk/config_view.py`, `apps/backend_sdk/liveness.py`, `apps/backend_sdk/mcp_server.py`, `apps/backend_sdk/children.py`, `apps/sandboxed_child_host.py`,
`_process_group_supervisor.py` (`--control-fd`, `--stop-grace`), `platform_compat_winproc.py`
(`open_kill_on_close_job`), `apps/teardown.py` (`stop_sandboxed_children`),
`apps/hooks_integration.py` (`_stop_sandboxed_children`), `apps/manifest_sections.py`
(`permissions.sandboxedChildren`), `apps/permissions.py`, `apps/official_catalog.py`,
`apps/builtin_adoption_checks.py`, `mcp_shared.py` and
`mcp_shared_dispatch.py` (`tools_owner`), `platform/bootstrap.py` (`resolve_context_unbooted`), `apps/download_sdk.py`, `apps/audit_sdk.py`
(`record_or_raise`, `METHOD_LEVELS`), `apps/context.py` (the gateway-named
`ctx.audit`, `ctx.verified_download`, `ctx.skills_dir`, `ctx.is_restricted_session`,
`ctx.refresh_agents`, `ctx.data_home`, `ctx.model_list`, `ctx.agent_roster`,
`ctx.entry_point_admission`, `ctx.start_sandboxed_child`), `apps/agent_refresh_sdk.py`, `apps/session_check_sdk.py`,
`apps/host_lists_sdk.py`, `apps/entry_point_admission_sdk.py`, `apps/lifecycle_sdk.py`
(`host_exec_granted`),
`apps/agent_template_values.py` (`host_values`), `apps/backend_sdk/errors.py`,
`apps/app_sdk_level.py`, `website/src/app-sdk/sdkLevel.ts`,
`scripts/adoption_pin.py` (`_seam_level_uses`, `_CONTEXT_SEAMS`,
`_BACKEND_SDK_LATER_NAMES`, `_AUDIT_METHOD_LEVELS`).
Pinned by `test/test_app_backend_sdk.py`, `test/test_app_backend_sdk_file_gate.py`,
`test/test_app_backend_sdk_urls.py`, `test/test_app_backend_sdk_media.py`,
`test/test_app_backend_sdk_pinned.py`, `test/test_app_backend_sdk_content.py`,
`test/test_app_backend_sdk_git_hooks.py`, `test/test_app_backend_sdk_output_cap.py`,
`test/test_app_backend_sdk_tools.py`, `test/test_app_backend_sdk_hidden_dirs.py`,
`test/test_app_backend_sdk_download.py`, `test/test_app_backend_sdk_by_reference.py`,
`test/test_app_backend_sdk_platform_context.py`, `test/test_app_backend_sdk_file_helpers.py`,
`test/test_app_backend_sdk_runtime_helpers.py`, `test/test_app_backend_sdk_predicates.py`,
`test/test_app_backend_sdk_git_checkout.py`, `test/test_app_context_skills_and_session.py`,
`test/test_app_context_refresh_agents.py`, `test/test_app_context_host_reads.py`,
`test/test_app_context_entry_point_admission.py`, `test/test_app_backend_sdk_pinned_parent_write.py`,
`test/test_app_backend_sdk_liveness.py`, `test/test_app_cron_sdk_fresh_list.py`,
`test/test_app_backend_sdk_mcp_server.py`,
`test/test_app_sandboxed_child.py`, `test/test_app_sandboxed_child_grant.py`,
`test/test_app_sandboxed_child_handle.py`, `test/test_app_sandboxed_child_windows.py`,
`test/test_process_group_supervisor_control.py`, `test/test_audit_sdk.py` and `test/test_builtin_adoption_pins.py`.
App authors: `docs/app-kit/api-reference.md` § Backend SDK.

## 41. App-owned chat slots (seam level 7)

Seam level 7 publishes what a built-in whose worker is a visible
dashboard chat (Spec Builder) reached privately: `chat_runner._run_chat` and
`_start_next_queued_turn`, `turn_dispatch.bounded_chat_turn`,
`session_control.containment_meta`, `chat_persistence.rehydrate_slot_from_history_async`
and `save_slot_off_loop`, `chat_utils._history_key_for`,
`session_lifecycle.compaction_in_flight`, the slot registry and background-task set on
the dashboard state, and AutoNudge's service, maintenance view and
`authorize_and_add_nudge`. Owner ruling 4 of 2026-11-13 (#26967, comment 6841699202)
asked for it as a generic seam. Nothing in it names an app, and it widens neither the
sandbox nor governance: a turn runs through the same runner, ceiling, admission,
approval and stop paths a typed dashboard message takes.

**One level for the batch.** Level 7 is the level of every seam in the open batch
(#26967, comment 6844003956), as `strictSession` joined level 2
(§30.1). An app tests for `ctx.chat_slots` itself, never the level alone. Level 21 added
keywords to `open`, `archive` and `send`, and level 24 the methods `slots`, `status`,
`set_model`, `revoke_trust`, `set_close_hooks`, `clear_close_hooks` and
`nudge_stop_reasons` and the `agent` and `workspace` keywords of `open`, and level 30 the
crew log methods `append_log_entry` and `read_log`; an app tests for a method with `getattr` and
an older host raises `TypeError` for a keyword it lacks. The pin tool counts
`ctx.chat_slots` at level 7 and does not count these, so a row whose tree calls one
names the level itself (`--min-sdk-level`).

**Declaration.** `permissions.chatSlots`, the literal `true` (`Permissions.chatSlots`,
`manifest_sections.py`). `build_app_context` then sets `ctx.chat_slots` to a
`ChatSlotSDK` (`apps/chat_slot_sdk.py`) for `ctx.name`, holding `ctx.http_app` so the
AutoNudge calls can default to the dashboard state; otherwise `None`. It is shown
on the trust prompt (`TrustAppModal`, from `trustGrants`, which every entry point that
opens the prompt reads), in the catalog's pre-install disclosure
(`official_catalog._DISCLOSED_PERMISSIONS`), in the CLI install summary
(`permissions.format_permissions_summary`) and on the detail page (`ChatSlotsBox`).
It is not a grant family: an installed app's Python already runs trusted in the
gateway and could reach these functions by name, so the flag adds no reach. It names
the seam so "which apps run chats of their own" is answerable from the manifest. E9
(§33) still refuses an adopted manifest that declares it when the wheel copy does
not, so adoption never shows the owner a declaration the copy they run lacked.

**Identity.** A key is `<app>-<id>` (`agent_turn_sdk._KEY_ID_RE`, the `ctx.turns`
grammar) no longer than the length the slot registry folds a long key to
(`_SLOT_KEY_KEEP_CHARS + 1 + _SLOT_KEY_HASH_CHARS`, 193), checked before the state is
read: a key the registry folds names another slot and transcript, so a lookup by the
spelled one would miss, and a longer unfolded key's transcript, `.lock` and archive file
names would not fit 255 bytes. The prefix alone proves nothing (app
`notes` spells every key of app `notes-tools`), so a slot is the app's when
`slot._app == ctx.name` (`ChatSlotSDK.owns`); the chat runner hands that name to the
tool gate, so `POLICY ∩ PROFILE` resolves with the app's profile. `open` refuses a
slot already under the key that is not the app's (another app's, or an unscoped chat a
person opened) and leaves it untouched. With no live slot, `open` and `restore` first
read the saved transcript's metadata off the event loop (`_saved_meta`): `restore`
rehydrates only a transcript whose `app` is `ctx.name`, so another owner's chat never
reaches the dashboard, and `open` refuses a key whose saved transcript records any other
owner, a person's included. A new slot is then created by
`get_or_create_slot(name=key, app=ctx.name)` with no await after the last lookup, and one
the folded key lands on that is not the app's is refused too. `open(..., project=, model=)`
(level 21) stamps a NEW slot as `POST /api/chat/slots` stamps a create's, and an existing
slot keeps both, unjudged: `project` is judged off the event loop before that last lookup
by `slot_create._resolved_birth_project`, the one check the route's `_birth_project` also
runs (a directory; no Windows share outside the gateway's roots, refused before any
probe; not a sensitive path; not overlapping the data home), audited under
`app:<ctx.name>` when it refuses, which raises `ChatSlotProjectRefused` (a `ValueError`
carrying the route's `code`) and creates nothing; `model` must be a string and rides
`get_or_create_slot(model=)`, `""` leaving the choice to the chat runner's own
resolution at each turn. `_project_picked` is not set: the app chose the directory, not
a person. `open(..., agent=, workspace=)` (level 24) stamps a NEW slot too. `agent` is
resolved off the event loop before that last lookup by
`slot_create._resolved_birth_bindings`, the resolution the route runs (in the judged
project's scope, re-read once after a snapshot rescan); one whose bindings run the session
as a Bot's own (`selects_bot_identity`) raises `ChatSlotRefused` with
`BOT_IDENTITY_DENIED`, audited by `audit_app_slot_denial` under the app as the route's
app refusal is, and creates nothing. The judgment is the route's own rule for an app,
`slot_ownership.app_agent_refusal` ([crew-mode](crew-mode.md)), so an agent the config
cannot judge is refused too, with one `chat_slot_create` denial row
(`AGENT_CHECK_UNAVAILABLE`) through the same writer. That fails closed exactly when the
config load raises, the resolution raises, or the load could not read the rows that name
the Bots (`bot_rows_unreadable`: `config.json` or `config.local.json` present but
unparseable and loaded as defaults, or the `agents` section discarded on this read).
Where the loader serves the endorsed copy of an unparseable file, the read succeeds and
the agent is judged on that copy. Only a NAMED agent on a NEW slot is judged: an `open`
with no `agent`, or one that reopens a slot the app already holds, asks neither half and
opens on any config. An agent that resolves to none is stamped as named, as the
route stores it. With no `workspace` the agent's bound workspace
(`_workspace_name_for_dir`) is stamped, the one the route derives; a named `workspace` is
stamped as named, as `POST /api/chat/slots/{slot}/workspace` lets an app set on its own
slot. Neither reaches past the app's own slot: governance still resolves the app's
profile (`slot._app`), whatever the agent. `open` and `restore` read a
restored sidebar row's window in with `load_window_off_loop`, and `send` raises
`RuntimeError` on a slot whose window is still pending. Every call that acts on a slot
(`send`, `reserve`, `discard_queued`,
`set_title`, `stop_turn`, `archive`, `arm_nudge`) raises `ChatSlotRefused`, a
`PermissionError`, for any other slot, before touching it. The ones the gateway carries
out by key (`send`, `reserve`, `set_title`, `stop_turn`, `arm_nudge`) also require the
object to be the live slot under its key (`_require_live`): an object the app kept
after archiving still carries its stamp, while the key may hold another app's slot. `get`, `restore` and
`transcript` answer only the app's own slot: a restored transcript another owner holds
is not returned, a foreign live slot's transcript is `[]`, and a saved transcript is
read (off the loop) only when its metadata's `app` is `ctx.name`. `slots` (level 24)
lists the live slots `owns` holds for, read from the registry without blocking, so a
slot whose key only spells the app's prefix is not listed. `status` (level 24) answers
only the app's own live slot, through `get`, and carries no transcript
(`apps/chat_slot_status.py`): the state fields of the slot's own sidebar row
(`STATUS_ROW_FIELDS`, so `pending_approval` and `needs_input` are the dashboard's
answers, not a read of the slot's private futures), its `agent`, `workspace` and `model`,
the role of each row it holds in memory (`loaded_messages()`, so a status read on the event
loop never loads a restored row's window; `slot.messages` would) and `window_pending`;
never the rows, the last message, the
title or a link preview the row also carries. A row that cannot be built leaves `running`
from the slot's own property and every other state field `None`. `set_title` stores the
title after `ScrubSDK.outbound`, because `push_slot_title` broadcasts it unredacted, and
withholds it when redaction fails; a stored title marks the slot `_dirty`, since the
periodic flush saves only a dirty slot and the title lives on the metadata line.

**Model** (level 24). `set_model` (`apps/chat_slot_controls.py`, `switch_model`) is the
between-turns switch an app made by writing `slot.model` and arming the reset by name. It
requires the live slot (`_require_live`) and holds the id to the model picker's rules
for a caller that is not the owner: `_is_jev_route_pick` refuses "Auto (decision
model)" with `ChatSlotRefused` (arming it spends the owner's credential on the oracle's
pick, `switch_slot_model`'s owner gate), `_normalize_model` maps a deprecated id, and
`_model_rejected_reason` on the slot's `effective_session_key` refuses an id its harness
cannot run with `ValueError`. Then, with no await, so no turn starts in between: a
running slot answers `"turn running"`, `session_control.model_switch_deferred`'s reason
(a picker transaction holding `_model_pick_lock`, another alias mid-turn) is answered,
and a queued `session_set_model` pick (`_pending_model_pick`) answers `"pick pending"`,
each with nothing written. Otherwise `slot.model` is written, `_model_pick_gen` bumped
(the model-fallback restore leaves a deliberate pick alone, and an app that records the
generation still tells a person's later pick from its own),
`session_control.arm_model_switch_reset` armed, so the next turn consumes the deferred
reset and resumes the conversation on the new model while a running session is never
cut, and the slot marked `_dirty`. The commit is `apply_pending_model_pick`'s: a concrete
pick ends "Auto (decision model)" routing (`slot.jev_route = False`) whether or not the
model moves, and a pick equal to the pin still writes and arms the reset while a fallback
model serves the session (`_active_fallback_model`, `_refusal_fallback_primary`). The same
model with neither writes nothing. Before any of it, a
slot whose `effective_session_key` is not its `own_session_key` (one bound to a channel
thread) raises `ChatSlotRefused`, audited by `audit_app_slot_denial` under
`chat.slot_model` in the picker's wording, the condition the picker's `_app_cancel_denied`
holds an app to, so an app never moves the model of a session it has no claim on. A slot
that is not the app's writes the picker's `slot_model` row in `deny_app_slot_access`'s
wording, an object the app kept after its key moved on writes `STALE_SLOT_DENIED`, and
the refused "Auto (decision model)" arm writes `switch_slot_model`'s owner-only row
(`chat_slot_model_jev_route`, `source="owner_only"`), attributed to `app:<ctx.name>`.

**Trust revoke** (level 24). `revoke_trust` (`chat_slot_controls.revoke_trust`) is the
stop an app ran by name on a worker it had to halt. It requires the live slot and the
slot's own session and transcript (`slot_ownership.app_owns_slot_session`, the mode
picker's rule for an app), before anything changes, because the revoke clears
session-shared state, which on a channel thread's session would be someone else's; any
other slot writes the mode picker's `chat_mode` denial row (`SESSION_CONTROL_DENIED`),
and a kept object whose key moved on `STALE_SLOT_DENIED`. Then it runs `chat_utils_slots.revoke_slot_trust`: `_trust` off
the slot and every slot sharing its `effective_session_key`, and the session's cached
`approval_policy` written `""`, so the spawn gate and a child's tool approval ask again
([session](session.md), "A revoke clears `_trust` and writes `""`"). It only removes:
no mode is set, nothing is granted, `_trust_reads` and a `_trust_scope` grant (released
through `ctx.auto_approve`) are left as they are, and yolo is read live by both readers,
so the `approval_modes` ceiling and the mode picker's SEL audit are untouched. A revoke
that took a held `_trust` away writes one `mode_change:normal` / `disabled` row under
`app:<ctx.name>`, the operation the mode picker's own revoke records; a failed row is
logged and the revoke stands.

**Close hooks** (level 24). `set_close_hooks(on_closed, on_undone)` registers both of
`apps.teardown`'s slot-close hooks under `ctx.name`, together, as the registry's own
contract asks (a stop that cannot be taken back is the half-applied state the undo
exists to avoid), replacing an earlier pair; `clear_close_hooks` drops both. The close
path dispatches on the closed slot's own `_app` (`notify_slot_closed`,
`notify_slot_close_undone`, §10), so the pair hears only of slots stamped with the app's
name, by key, and never of a person's chat or another app's slot. Each hook is wrapped
so a plain function serves as well as a coroutine function (`chat_slot_controls._awaiting`):
an unawaitable hook would otherwise raise in the registry's `await`, and a raising close
hook fails the close (`app_close_hook_failed`), so the tab stays. The
registries stay process memory: a restart empties them, an uninstall drops them
(`forget_app_hooks`), and an app registers again from its own startup.

**Legacy keys** (level 24). A former built-in opened its worker slots under a prefix of
its own before this seam existed (Research Lab's workers under `research-<cid>`, Issue
Radar's crews under `crew-<id>`), and its pin row may carry those prefixes
(`legacySlotKeyPrefixes`, §33). No shipped row carries one yet: a PR that changes a row
names that row's `Wheel-copy base:` (PR Hygiene), and both wheel copies have moved since
their pinned commits, so each prefix lands with that app's re-pin. `is_own_key` then also accepts `<prefix><id>`, with the
same id grammar and length bound, for that app alone (`is_legacy_key`, read from
`builtin_adoption_pins.legacy_slot_key_prefixes` at each call, `()` on any failure), so
`get`, `restore`, `transcript`, `slots`, `status` and the AutoNudge views keep reaching
the slots it already holds there. Ownership is unchanged: a slot under such a key is the
app's only when `slot._app` is `ctx.name`, or, for a saved transcript, when its metadata
records it. A legacy prefix is not namespaced to the app (another app's keys or a core
key may share it), so `open` never creates a slot under one: with no live slot it opens
the key only when the saved transcript under it records the app, and otherwise raises
`ChatSlotRefused` and creates nothing, before any project or agent is judged, with one
`chat_slot_create` denial row (`LEGACY_KEY_DENIED`) through `audit_app_slot_denial`. New slots
take `<app>-<id>`. An installed app's manifest cannot name a prefix: only the wheel's pin
table can.

**Turns.** `send` first passes a `sendId` in `meta` through
`chat_delivery.normalize_send_id` (level 21), the sink rule every dashboard send applies:
an id outside the id alphabet or `SEND_ID_MAX_LEN`, or one `redact_credentials` would
rewrite, is dropped from `meta` before the user row or the queue entry carries it,
because the id is persisted and pushed without the outbound redaction the text gets, and
a rewritten id would mismatch the client's copy. On an idle slot it then delivers a note
hold a restart restored
(`slot_buffers.flush_restored_hold`, as every direct turn starter does), appends the user
row (with `meta`), starts
`_run_chat` with `_directive_user_origin=user_origin`, `_message_is_typed=typed`,
`_turn_actor="app"` (the actor an app's own `/api/chat` send carries, so admission
charges the automation budget and the crew log records the app) and
the two consumption callbacks, under `state.run_background_turn` (the operator's
unattended-turn cap, as for an app's own `/api/chat` turn; inert while a person drives
the slot), started by `turn_dispatch.spawn_guarded_turn`, the start `/api/chat` uses
(the session's own ceiling, the state's background tasks, a failure card the dashboard
shows, and the hand-off of a queue that a turn the cap abandoned before it started
leaves behind), records it as `slot.task`, and pushes the slot list. A turn the cap gave up
on (`BackgroundTurnAbandoned`) gets the gateway's never-started card from that start's
`finish_turn_task`, tokenized `background_turn_abandoned` with its `waited_minutes`, so
the dashboard renders it in the reader's language with nothing the app writes; this is
the localization token a former built-in added by hand to a no-permit card of its own
(level 24 records it, `test_app_chat_slot_sdk_notice_token.py` pins it). An app is
handed no notice token to stamp on a row itself: a row carrying one renders as the
gateway's own status copy. `user_origin` defaults to
`False` and `typed` to `True`, the answers a template-composed turn must not claim
against. On a running slot it queues: `queue_append` with the caller's `meta` merged
with `containment_meta`, the `turnActor: "app"` stamp the drain reads the actor from
(after the caller's `meta`, so it cannot be overridden), and
`directive_user_origin=user_origin and typed` (the drain
runs every entry as typed, so a composed message keeps no person's origin there), the stamp every plain queue producer records so the drain
re-checks the constraints that hold at delivery, then a `queued` row carrying the
message after `ScrubSDK.outbound`, because `queued` is not a role the slot keeps off
the global push; a redaction failure withholds it (`QUEUED_TEXT_WITHHELD`); a queued
message carries no consumption callbacks, and `send` answers `None`. `reserve` makes the
calling task the slot's `task` so every other starter queues, and its done callback
releases only its own reservation and hands a non-empty queue to
`_start_next_queued_turn`. `send(..., reservation=r)` clears `slot.task` while it is
still `r` and starts the turn in the same synchronous step.

**Stop and archive.** Both call `discard_queued` first (the queue, unconsumed steers
and a pending synthesis), because `_run_chat`'s end-of-turn block runs on a cancel and
would start the next prompt. `stop_turn` asks `sessions.stop_turn(force=False)` unless
`compaction_in_flight` says a compaction holds the session (it would decline), then
cancels the task it read before that await, never a successor that took `slot.task`
meanwhile, and waits `TURN_CANCEL_WAIT_SECS` (2s). `archive` acts only while the
registry still holds that slot object, then hands it to `chat_handlers.close_slot`, the
close a tab's close button runs: it retires the AutoNudge loop, notifies a slot-close
hook the app registered, cancels the turn, persists the slot as closed and tears the
session down, and it owns the races of that sequence (a refused save, a session deleted
meanwhile, a same-key slot opened during the close, which gets the hand-over drain and
keeps its own metadata), so the seam carries no second copy of them. A close that raises did not
commit and has rolled itself back, so `archive` answers `False`. A turn still running is
cancelled and waited for (`TURN_CANCEL_WAIT_SECS`) BEFORE that close (level 21): the
close pops the slot and then waits only so long itself, so a turn a provider keeps
alive past it would go on acting for a slot no longer registered. One that outlives the
wait leaves the slot registered, open and untouched by any close, and `archive` answers
`False`, so the app retries once the turn ends rather than putting the popped slot back
itself. A turn that ends in the wait is followed by a second `discard_queued` and a
fresh registry check, since the wait is an await, and then by a check of the slot's
current turn: a send queued in the wait can have been handed off into a new turn on the
slot, and that live successor is treated as the outliving turn is (no close, `False`).

**AutoNudge.** `nudges()` (live service) and `nudge_maintenance()` (the store view,
serialized with startup and peers) return an `AppNudges` view that lists, finds,
removes and pauses only loops on a slot the app owns; acting on any other id raises
`ChatSlotRefused`. A loop record names no owner, so ownership is the slot's: the live
slot's `_app`, which `nudges()` reads without blocking, and for a key with no live slot,
in `nudge_maintenance()` only, the `app` its saved transcript's metadata records, read
off the loop once on entry. `remove_on_slot(key, only_loop_id=...)` pins a
removal to a loop the caller captured. `remove` and `remove_on_slot` answer whether
the loop is gone: the live service's `False` (a maintenance quiesce holds the loop,
which stays stored) comes back as `False`, and the maintenance view, which removes
under the lock it holds and raises on a failed write, answers `True`. `arm_nudge` arms through
`authorize_and_add_nudge` with `source="app:<ctx.name>"`, so the ownership checks,
message limits, sensitive stop-sentinel refusal and audit row are the ones
`POST /api/autonudge` applies; with AutoNudge not running it answers
`(None, reason, 503)`. The chokepoint hands the service its own dashboard admission check
(`_dashboard_admission`), which the service asks under its lock as the arm commits: the
armed slot must still be the live slot under its key, in the mode it was authorized in,
not closing and not refused as a loop host. That is the check a former built-in passed
by hand (`admission_check=lambda: state.get_slot(slot.key) is slot`) and more (level 24
records it and `test_app_chat_slot_sdk_nudge_admission.py` pins it), so `arm_nudge` takes
no admission callable of its own. `max_cycles=0` arms a loop with no cycle cap, and its
runtime stays bounded by `max_runtime_secs`: an app loop with no runtime bound waits on
the owner's ruling on unbounded app loops. `nudge_stop_reasons()` (level 24) maps
`stop_directive`, `session_start_failures` and `consecutive_failures` to
`autonudge.AUTONUDGE_STOP_REASON`, `SESSION_START_FAILURE_REASON` and
`CONSECUTIVE_FAILURE_REASON`, read at each call and answered as a fresh dict, so an
app tells a deliberate stop from a stand-down by the gateway's own spelling.

**Crew log** (level 30). A former built-in kept its worker's durable record as a fold
of entries it appended to the worker's session crew log by private name (Issue Radar's
crew ledger, `radar/recorded`, through `crew_log.emit`, `projection`, `resolve` and
`store`). `append_log_entry(state, key, action, data)` and `read_log(state, key, *,
since=None, limit=0)` (`apps/chat_slot_crew_log.py`) are the public form, keyed by
`ctx.name`, which the app never passes. An append writes ONE `app:<ctx.name>/<action>`
entry signed `app:<ctx.name>`, both built from the one name
(`schema.app_guest_type_and_src`), through `emit.on_app_recorded`, ignorable, which
queues it on the ordinary writer and waits for that submission's own completion. It goes only into the session log of the live slot under *key*, and
only when: the key is spelled as the app's (`is_own_key`), the slot is the app's
(`owns`), it runs on its own session (`effective_session_key` equal to
`own_session_key`, so never a channel thread's), its own session's unit resolves
(`crew_log.resolve.unit_for_session_key`), that unit has a crew log, and the log's header
names the slot (`unit_header_slot`), so the entry is never filed in another slot's
history. A key with no live slot answers `crew_log_unavailable` unless its saved
conversation records another owner, which is refused. *action* is a plain name of at most
`ACTION_MAX_CHARS` (64), and *data* a JSON object that round-trips (no non-finite
number), copied by that round trip so a container changed after the call cannot change
what lands. It is bounded as the ledger writers are and more: one line
(`emit.app_entry_fits`, the store's serializer with the type, `src` and the `ignorable`
marker the line will carry; refused whole as `entry_too_large`), one append at a time per
app (a thread lock held on the worker thread until it returns, so a caller that stops
waiting lets no second append in), a bounded wait for the writer to start it
(`APPEND_FLUSH_SECONDS`, 5s, the session ledger's), and one byte budget per app across
all its slots, a token bucket as the notification push keeps (`APPEND_BURST_BYTES` 1 MiB,
refilled at `APPEND_REFILL_BYTES_PER_SECOND` 16 KiB/s, each append charged its data's
size and at least `APPEND_MIN_CHARGE_BYTES` 512, charged only after the slot and size
checks and refunded when the writer refused the entry), so an app cannot grow the
logs without limit. The answer is the writer's completion of THIS submission, never a
search of the log, since an earlier append of the same fact would match one: `landed`
with the `Entry` the writer's append returned (its `seq` and the log's own `time`);
`not_recorded` when the writer gave the submission up (its `on_drop`: a refusal, a spent
retry budget, or the buffer ceiling), so a resend cannot write it twice; and
`landed=False` when the completion proves neither, the job finding no log, or the append
not started within the wait, in which case it is abandoned under the job's gate, as
`on_panel_published` abandons one, so it never lands after the answer. A read returns
the entries signed `app:<ctx.name>` under the type prefix `app:<ctx.name>/` and nothing
else (so app `notes` never reads `notes-tools`'s), across the slot's units by
`session_ledger.crew_log_units(key, live, strict=True)`, the slot listing that leaves out a
permanently deleted conversation's units and refuses a short listing
(`crew_log_unreadable`), put in the slot's durable succession
(`projection.units_in_succession`, the `previous_sid` chain each `session/opened` names)
rather than the header's wall-clock `createdAt`, which a clock stepped backward inverts,
with the live unit last. The slot is the
app's when the live slot under *key* is, or, with none live, when the saved
conversation's metadata records `app` as `ctx.name`; with no saved conversation at all
the read is refused too. The walk is strict (`iter_from` with no vocabulary, so a turn
type a newer build wrote cannot stop it, and its advancing-seq refusal kept), and a
damaged log is `crew_log_unreadable`. So is damage the store steps over in silence,
because the record it skips may be one of the app's own entries: a hole in a unit's seqs
(a fresh walk starts at the first seq the oldest surviving segment names,
`segment_first_seqs`, so a front a retention took is not a hole, and is read again when
the first entry does not match, in case retention took more since; a continued one right
after its mark), and any framed record the walk did not yield that is not a readable
entry. The walk's span is told of every framed record before it is decoded
(`ReadCursor.span`, a `ConsumedSpan`), so the seam's `_FrameWatch` holds the last one and
decodes it again only when it was not yielded: an over-cap, blank or undecodable
terminated record refuses, which catches a damaged LAST record and one whose seq the next
append reused (the store numbers an append from the last record it can read), and an
unterminated last record does not, since that is an append that never committed. A
`write/dropped` marker is not refused: the append it accounts for was never answered
`landed`, since an append is `landed` only when the writer's own completion returned its
entry. A read stops at `READ_LIMIT` (2,000) entries or the
caller's lower limit (`complete=False`). Its cursor records, per unit, the log's identity
(`log_origin`), a proof of the records walked, the last seq walked, the walk's resume
point and whether the unit gave an entry. Every proof is read BEFORE the data it
certifies and checked again after it, the order `checkpoint.prefix_witness` sets. A
counted mark's proof is the unit's settled cut count (`CrewLog.cuts`), read before the
walk and found the same after it. A unit that states none (a log made before the
counter, or whose seeding failed) is proved by the digest its walk took of the records AS
IT FRAMED THEM (the walk's `ConsumedSpan`, re-framed by `ConsumedSpan.holds`), so the
proof certifies the bytes the entries came from even when a cut no count records lands
during or after the walk, and a counterless log pages forward instead of restarting on
every read. A read from the cursor continues after each mark only while the proof holds
(the same count; or no count yet, since a cut seeds one, and the same framed bytes, which
damage, a rewrite or a cut changes),
and starts over (`restarted`) when a walked unit is gone or out of place, its identity
changed, its proof does not hold, its tail is below the mark, or an earlier unit gives an
entry after a later one already did. A paged read whose mark could not be proved at all is
`crew_log_unreadable` rather than the same page again on every read. A cut is the one change the store makes to committed
records (a resume's repair drops an orphan chunk group and numbers its closers from the
cut), so after one the seqs past a mark can be new records at reused numbers, which a
seq comparison cannot see. A cut landing while a unit is walked restarts the walk, and a
second one in the same read is `crew_log_unreadable`. The app folds the entries
itself: no app fold is registered with the crew log, no memo is kept for it and nothing
of it is written under the crew-log root. Every refusal of a slot that is not the app's,
of a foreign session or log, and of the spent budget writes one
`audit_app_slot_denial` row (operations `chat_slot_log_append` and `chat_slot_log_read`).
The format half (crew-log-core.md § 4a): a session's crew log takes the `app:` guest, and
the session folds' vocabulary (`KNOWN_TYPES`, a `schema.GuestAwareTypes`) holds every
well-formed guest type, so a fold passes such an entry by rather than skipping it into the
seq gap the `class` fold reads as damage. Issue Radar's own fold moves into its app
repository with its re-pin, and the core `radar` fold and type go with the wheel copy; the
entries its crews already wrote are `radar/recorded`, which this read does not return.

**The gateway functions are read when a method runs** (`importlib`), so a context
built before the dashboard is ready works once it is, and a test that replaces one at
its own module is seen.

**The built-in.** Spec Builder's last wheel copy declared `chatSlots`, so an adopted
copy that reads `ctx.chat_slots` is not a widening. That copy is deleted: the wheel pins
Spec Builder (`apps/adoption-pins.json`, § 33) at `KiroCrewCaptain/kirocrew-app-spec-builder`
release 0.1.3 with `minAppSdkLevel` 21, whose backend reaches the host only through the
App Kit context (this section's seam among it) and the backend SDK (§ 40), and the row's `deletedCopy` carries the deleted copy's `permissions` (`chatSlots`
included), its grants and the `agentReadOnlyDirs` entry `trust` (§ 39), which E9 and the
swap read for a host that never adopted. A host whose record is builtin-owned swaps it in
place onto the pinned tree at a restart, keeping `data/` (the decision record under
`data/trust/` included), `.app_secret`, the approved grants and `enabled`; the rail keeps
`/spec-builder` and the `ClipboardList` glyph from the row's `legacyNav`. A fix to the
app lands in that repository.

The last copy also declared the two host paths the built-in read as dashboard code, each
as an exact entry ("Permission parity of the wheel copies", § 33): `=/api/models`, the
model list its settings dialog read through the dashboard's shared `useAvailableModels()`,
and `=/api/recent-projects`, the recent project folders its project picker showed, which
its backend read from the dashboard's own `recent_projects.json`. The pinned release reads
both through its page's scoped client and declares the same two, so the frozen copy
carries them and adopting it is no widening
(`test/test_spec_builder_permission_parity.py`).

Writers: `apps/chat_slot_sdk.py`, `apps/chat_slot_status.py`, `apps/chat_slot_controls.py`,
`apps/chat_slot_crew_log.py`, `crew_log/schema.py`, `crew_log/projection_catalogue.py`,
`crew_log/emit_surfaces.py`,
`apps/builtin_adoption_pins.py`,
`apps/adoption-pins.json`, `dashboard/chat_api/slot_create.py`, `apps/context.py`, `apps/manifest_sections.py`,
`apps/builtin_adoption_checks.py`, `apps/permissions.py`, `apps/official_catalog.py`,
`apps/app_sdk_level.py`, `website/src/app-sdk/sdkLevel.ts`, `scripts/adoption_pin.py`,
`website/src/components/appstore/trustGrants.ts`,
`website/src/components/appstore/TrustAppModal.tsx`,
`website/src/pages/AppDetailGrantBoxes.tsx`. Tests: `test/test_app_chat_slot_sdk.py`,
`test/test_app_chat_slot_sdk_open_agent.py`, `test/test_app_chat_slot_sdk_own_slots.py`,
`test/test_app_chat_slot_sdk_legacy_keys.py`,
`test/test_app_chat_slot_sdk_set_model.py`,
`test/test_app_chat_slot_sdk_revoke_trust.py`,
`test/test_app_chat_slot_sdk_close_hooks.py`,
`test/test_app_chat_slot_sdk_nudge_admission.py`,
`test/test_app_chat_slot_sdk_nudge_stop_reasons.py`, `test/test_app_chat_slot_sdk_notice_token.py`,
`test/test_app_chat_slot_sdk_refusal_audit.py`, `test/test_app_chat_slot_crew_log.py`,
`test/test_crew_log_session_app_guest.py`, `test/test_builtin_adoption_pins.py`, `test/test_builtin_adoption_apply.py`,
`website/src/test/TrustAppModalChatSlots.test.tsx`.

## 42. An app's inbound webhook is a `webhooks` source under its own name (seam level 7)

An app that takes deliveries from outside on its own routes (a signed alert webhook)
declares it in `app.json`: `"permissions": {"webhookSource": true}`. Owner ruling of
2026-11-13 on #26967 (comment 6841699202, item 2): an app declares its webhook source in
its manifest, and core routes and authenticates it as it did the hard-coded one. Only the
literal `true` declares it (`Permissions.from_dict`); `to_dict`, the built-in snapshot and
`signing_payload` carry it only when true, so an older signature still verifies.

**The source id is the app's name.** The `webhooks` governance scope
(`governance.md`) names sources; core keeps only its own (`webhook_sources.CORE_SOURCES`,
today `agent`), and every app that declares the key is the source named by the name it is
installed under. The app does not choose it, so a policy that names an app keeps naming it
whether the app ships in the wheel or from its own repository, and an app named as a core
source is refused (`app_source_refusal` answers "shares a core webhook source id") rather
than governed as the core webhook.

**The answer** is `webhook_sources.app_source_refusal(name)`: refuse a core id, then
refuse an app whose manifest does not declare the key, then `source_refusal(name)`, the
same policy question the core webhook asks (no policy leaves it to the app's own switch in
an `oss` build; an LTS build refuses until a policy names it). The declaration is read on
every call from the installed record's `app.json` (a built-in's is rewritten from the wheel
at every start), or from the shipped package while the wheel copy is live and its record
does not exist yet (`execution.shipped_builtin_app_root`), so a manifest that drops the key
refuses the next delivery. Blocking: a handler calls it off the event loop.

**The seam.** `AppContext.webhook_source` is a `WebhookSourceSDK`
(`apps/webhook_source_sdk.py`) built only when the manifest declares the key, `None`
otherwise. `source` is the app's name from the context, `refusal()` is `app_source_refusal`
for it and `refusal_async()` runs that in a thread. An app with `None` refuses its webhook.
It holds the name and nothing else.

**What stays the app's, unchanged.** The route itself (`/api/apps/<name>/<path>`, on the
authenticated gateway surface, so a delivery still carries the gateway token), the app's
signature check over the raw body with its own secret, its body cap and spool, and its
audit rows. The declaration reaches nothing new: an app's routes could
already take a request; this lets the policy answer for it. It is therefore not a staged
grant (an update that adds it is not held back), and it is shown where the owner decides:
the trust prompt names the source id (`TrustAppModal`, "This app also accepts requests from
outside services", with the policy name worded as a condition, since an install may have no
security policy at all), the
detail page's permissions card shows it (`WebhookSourceBox`), and `kirocrew app install`
prints it (`format_permissions_summary`).

**Built-ins.** Ops Mission Control's wheel copy declares the key and asks
`app_source_refusal("ops-mission-control")`, the id it was governed under before, so every
existing policy still names it. No core constant names that id, so adoption's E10 does not
refuse the app (`builtin_adoption_checks.core_named_apps` reads only the `SOURCE_*`
constants, which are `CORE_SOURCES`).

**Seam level.** 7, shared with §35's spanning windows, §39, §40 and §41 (driver decision of
2026-11-13 on #26967), so an app feature-detects `ctx.webhook_source` rather than reading
the level alone; an older host has no attribute and ignores the key.

Writers: `webhook_sources.py`, `apps/webhook_source_sdk.py`, `apps/context.py`,
`apps/manifest_sections.py`, `apps/permissions.py`, `apps/app_sdk_level.py`,
`website/src/app-sdk/sdkLevel.ts`, `platform/governance_parts/catalog.py`,
`apps/builtins/ops_mission_control/app.json`,
`apps/builtins/ops_mission_control/backend/providers/webhook.py`,
`website/src/components/appstore/TrustAppModal.tsx`, `website/src/pages/AppDetailGrantBoxes.tsx`,
`website/src/pages/AppDetailPage.tsx`, `website/src/components/appstore/trustGrants.ts`. Tests:
`test/test_app_webhook_source.py`, `test/test_builtin_adoption_release.py`
(`test_an_app_keyed_webhook_source_names_no_app_in_core`),
`apps/builtins/ops_mission_control/tests/test_webhook_governance.py`,
`website/src/test/TrustAppModalWebhookSource.test.tsx`.

## 43. An app can serve Crew's memory (seam level 8)

An app declares memory providers in `contributes.memoryProviders`
(`apps/manifest_memory_providers.py`, at most four): an `id`
(`^[a-z][a-z0-9-]{0,31}$`), a `displayName` (60 characters), a `route` below the app's
own API, an optional `description` (200) and `settingsPage`. The provider's id is
`app:<app id>/<provider id>`. A provider needs a process backend; a malformed block
refuses the install, and the reader skips every provider of a block with an error.

**The gateway is the only caller.** `memory_provider/app_client.py` posts
`/api/<route>/v1/<op>` to the backend on loopback with the same v1 and replay-proof v2
proxy signature the app proxy sends, so a backend verifies it exactly as it verifies a
proxied request. The health watch gates it: `get_app_backend_port` answers only for a
healthy backend, and an unhealthy one is unavailable without a call. No app code runs in
the gateway, the CLI, the recall pool or the consolidation child for it; those reach a
provider through the gateway's routes or not at all. The contract, the modes and every
memory path are in memory-skills-hooks.md, "Memory providers".

**Choosing a provider is the owner's.** Every `/api/memory/provider` route, the move
and import routes and the benchmark routes answer the owner's own dashboard session
only; an app token gets 403 `owner_only` and every internal-secret caller is refused
(the read-only conformance checks are the one internal path). An app has no SDK verb
and no manifest permission that reaches these routes; the owner switches with
`PUT /api/memory/provider`, plans and runs a move, and plans and starts a benchmark.

**Consent for egress.** A provider that states `egress: "remote"` answers only after the
owner agreed at the switch; the grant is in the keystone `memory_provider_consent.json`
(READONLY in every sandbox mode) and is bound to the app version, so an update asks
again.

The seam is level 8; `APP_SDK_LEVEL` is mirrored on both sides (`apps/app_sdk_level.py`,
`website/src/app-sdk/sdkLevel.ts`, pinned by `test_app_sdk_level_mirror.py`).
`test/fixtures/memory_provider_app/` is a complete stdlib provider used by the tests.

## 44. App chat launch: the person's chat an app's page opens (seam level 10)

A built-in page that hands the person a conversation creates a named chat slot for
them with the dashboard's own client: Code Review Sage's review panel opens a follow-up
with the reviewer (its agent, a title, the `Sage Review` folder, persistent memory)
through `POST /api/chat/slots`. An adopted copy calls the host through its scoped
client, and declaring `/api/chat/slots` in `permissions.api` would hand its page every
slot route under that entry, which adoption's E9 refuses as a widening. Owner ruling of
2026-11-13 on #26967 (comment 6841699202: grant each app what its built-in already
uses, declared in the manifest and shown at install) asks for an app chat slot seam
instead. This is it, for the person's chats; the chats an app owns and drives are
`ctx.chat_slots` (§41).

**Declaration.** `permissions.chatLaunch`, parsed by `apps/chat_launch.parse_chat_launch`
into `Permissions.chatLaunch` (`manifest_sections.py`):
`{"keyPrefix", "agents", "folder"?, "memoryModes"?}`. `keyPrefix` is lowercase kebab
words ending in `-`, at most 64 characters; `agents` is 1 to 16 registered agent names;
`folder` an optional printable name of at most 80 characters; `memoryModes` a non-empty
subset of `persistent`, `incognito`, `temporary`, `["persistent"]` when omitted. An
unknown key or any malformed part makes the whole value declare nothing (`None`), the
direction a grant fails in. A prefix that starts like, or is the start of, a key the
core mints for itself (`chat-` for a person's tab, `cron-`, `workflow-`, `task-review-`,
`member-`; `chat_launch.CORE_KEY_PREFIXES`, pinned equal to the core constants) is
malformed, so no declaration names a core slot. `to_dict` and `signing_payload` carry it
only when declared, so an older signature still verifies.

**The create.** `useChatLauncher().createChat({slotKey, agent, title?, folderId?,
memoryMode?})` (`app-sdk/scopedApi.ts`, `createChatLauncher`) posts the ordinary create
through the host, not the scoped client, with `app_launch: <app>` and `embed_app: <app>`
(the scoped client's own rule for a page's create, so the conversation it begins records
the app for uninstall), the host's `X-Session-Key` binding, and nothing else; it
resolves to the slot key and does not navigate (`openChat({slotKey})` opens it). A
built-in page sends the same create through the dashboard client's `createAppChatSlot`.
`api_chat_slot_create` hands a body carrying `app_launch` to
`dashboard/app_chat_launch.app_launch_refusal` right after the title type check,
before anything else is read, which admits it only when:

- the request is a person's: an app token (`request["app"]`) never launches;
- `app_launch` is a valid app name, the app is installed and enabled, and its installed
  record's manifest declares `chatLaunch` (`chat_launch.declared_chat_launch`, read off
  the loop on every create, so a manifest that drops the key or a disabled app refuses
  the next one), and `embed_app`, when sent, names the same app;
- no other installed app, enabled or not, declares a `keyPrefix` that overlaps the
  app's own, one being the start of the other (`chat_launch.overlapping_declarers`,
  every non-sidecar tree's `app.json` under `apps/`, read in the same off-loop hop; a
  data home it cannot list refuses). While two installed apps overlap, neither
  launches. So the key, not a record on the chat, says whose a chat is: a chat under
  one app's prefix is never another app's to reopen, retitle or refile, including one
  the built-in page opened, whose record names no app (below), and one opened before
  this seam. Uninstalling an app frees its prefix;
- the body holds only `name`, `agent`, `memory_mode`, `title`, `folder_id`, `app_launch`
  and `embed_app`, so no project, mode, model, artifact, work item, agent namespace or
  app-agent owner rides along;
- `name` is unchanged by `_normalize_slot_key`, is the declared prefix followed by 1 to
  128 of `[A-Za-z0-9._-]` within 193 characters (the length the slot registry keeps
  unfolded), and is not a key `slot_ownership.app_reserved_key_reason` reserves;
- `agent` is a declared agent and the memory mode (`persistent` when absent) a declared
  one; a `folder_id` names a folder whose name is the declared `folder`;
- no live slot under the key is app-owned (`_app`) or of another mode; no other live
  slot has the key or its transcript key up to letter case
  (`slot_ownership.live_case_alias_reason`, the check an app's own create takes), since
  on a case-insensitive filesystem the two would write one transcript; and the saved
  transcript, when there is one, is readable, records no owning `app` and no other app's
  `embed_app`.

A key that, during the create's later awaits, came to hold an app-owned or non-chat slot
or to alias a live slot by letter case is refused again by `live_slot_refusal`, run with
no await before the mint. Every refusal
is one `403 app_chat_launch_refused` with the same sentence, which creates nothing; the
reason goes to the SEL (`_audit_app_denial`, operation `chat_launch`) under the app's
name. What passes is the ordinary create, unchanged: the slot records no owning app,
runs under the person's approval rules, and a reopen of a person's chat under the prefix
(a follow-up the built-in opened before this seam) works as before. The body key
`app_launch` does not keep an otherwise plain create from deferring its broadcast.

**Not a staged grant.** An app page's code runs in the dashboard's own document, so the
declaration adds no reach its code lacks; as with `chatSlots` (§41) it names the seam
so "which apps open chats for me, with which agents" is answerable from the manifest. It
is shown whole, the agents, the folder, the key prefix and every memory mode, on the
trust prompt (`TrustAppModal`, from `trustGrants`, through
`components/appstore/chatLaunch.ts`: `chatLaunchLine` and `chatLaunchScopeLine`, which
reads `memoryModes` as the gateway does and shows a value with an unknown mode as
nothing), in the catalog's pre-install disclosure
(`official_catalog._disclosed_permissions_manifest`, normalized), in the CLI install
summary (`format_permissions_summary`) and on the detail page (`ChatLaunchBox`). E9
(§33) refuses an adopted manifest whose declaration is not `within` the wheel copy's:
the same prefix and folder, and no agent or memory mode the wheel copy lacks.

**Seam level.** 10 (an `APP_SDK_LEVEL` of 10 or more, both sides), the level of the seam batch, which
it shares with §37's tool gate fence on an installed app's masks (driver decision of
2026-11-13 on #26967, comment 6844003956: one level for a batch, feature-detected; level
9, §32c's `permissions.bots`, shipped in v0.13.0-rc.2, so it is closed), so an app tests
for `createChat` on the launcher, never the level alone; `scripts/adoption_pin.py` counts
a declared `chatLaunch` as a level-10 use.
An older host has no `createChat` and ignores the key.

**The built-in.** Code Review Sage's wheel copy declares `{"keyPrefix": "sage-followup-",
"agents": ["code-review-sage-reviewer", "kirocrew"], "folder": "Sage Review",
"memoryModes": ["persistent"]}`, and its review panel creates the follow-up through
`createAppChatSlot` with the same key, agent, title, folder and memory mode it sent
before, so the create is the one it was. `createAppChatSlot` sends no `embed_app`:
that field makes the create write the chat's first record line at once and makes an
uninstall drop the chat's resume pointer, which the follow-up has never done. The
prefix rule above is what keeps another app off those chats. Its own test pins the declaration to the
follow-up's key derivation, both review agents, the folder name and the memory mode.

**Adopted onto its own repository.** The wheel pins Code Review Sage
(`apps/adoption-pins.json`, § 33) at `KiroCrewCaptain/kirocrew-app-code-review-sage`
with `minAppSdkLevel` 10, the level of the `chatLaunch` declaration above, so a host
whose record is builtin-owned swaps it in place onto that tree at a restart, enabled or
not, keeping `data/` (its runs, results, reports, learnings, repositories and settings),
`.app_secret`, the approved grants and `enabled`; the rail keeps `/code-review-sage` and
the `ScanSearch` glyph, and the wheel copy's `version` is the pinned one (D12). The
repository's `app.json` declares the same `permissions` (its own namespace,
`/api/source/pull-request`, `network`, `storage` and this `chatLaunch`) and `skills` as
the wheel copy, so E9 holds nothing back. Its review panel sends the same create through
`useChatLauncher().createChat`, feature-detected on the launcher, with the same key,
agent, title, folder and memory mode, and so with the `embed_app` every app launch
carries; a follow-up the built-in opened is the person's chat under the same prefix and
reopens through the same create. On a host without `createChat` the panel only
continues a follow-up that already exists. The tree ships `.kiro/` at its root, because a
reviewed record keeps the review worker's `.kiro/settings/` there, so the swap replaces
it as an update does. A fix to the app lands in that repository first; a change to the
wheel copy needs its `App repo:` line. The pin names release 0.9.6, which keeps a
GitHub Enterprise host on a pinned repository (#38781) and declares the same
`permissions` and `minAppSdkLevel` as 0.9.5.

Writers: `apps/chat_launch.py`, `apps/manifest_sections.py`,
`apps/builtin_adoption_checks.py`, `apps/permissions.py`, `apps/official_catalog.py`,
`apps/app_sdk_level.py`, `dashboard/app_chat_launch.py`,
`dashboard/chat_api/slot_create.py`, `scripts/adoption_pin.py`,
`apps/builtins/code_review_sage/app.json`, `website/src/app-sdk/scopedApi.ts`,
`website/src/app-sdk/index.ts`, `website/src/app-sdk/sdkLevel.ts`,
`website/src/api/client/chat.ts`,
`website/src/apps/code-review-sage/components/ReviewChat.tsx`,
`website/src/components/appstore/chatLaunch.ts`,
`website/src/components/appstore/trustGrants.ts`,
`website/src/components/appstore/TrustAppModal.tsx`,
`website/src/pages/AppDetailGrantBoxes.tsx`. Tests: `test/test_app_chat_launch.py`,
`test/test_code_review_sage_permission_parity.py`, `test/test_builtin_adoption_pins.py`,
`apps/builtins/code_review_sage/tests/test_manifest_chat_launch.py`,
`website/src/test/appChatLaunch.test.tsx`,
`website/src/apps/code-review-sage/CodeReviewSageReviewChat.test.tsx`.

## 45. An app's own agent browses the pages the owner approved (seam level 10)

An app whose agent works a website for the owner (search it, open a result, play it)
met an approval card on every `browser` call, and the card's "Always allow" is refused
for Kiro Crew's own tools (`dashboard/always_allow_tool.py`). `permissions.browserSites`
names the pages instead: at most 16 entries, each an exact `https://<hostname>` origin
(the `ui.frameSources` host rules, `app_hosts.frame_origin_refusal`) followed by a path
pattern of RFC 3986 path characters and `*`, with no `%`, `?`, `#`, empty, `.` or `..`
segment (`apps/browser_sites.entry_refusal`, reported by `AppManifest.validate`). `*`
matches any run of characters, `/` included, by a linear left-to-right search with no
backtracking (a landing path is page-chosen); the query and fragment are not compared. A
URL matches only over https, with no user info or port, the exact host, and a raw path
with no dot segment and no `%2e`/`%2f`/`%5c` escape (`url_matches`), so the path compared
is the one the browser loads.

**The grant.** Each entry is an entry of the `browserSites` family of the app's approved
set, registered explicit-only in `point_grants` and listed in
`manager_records._OWNER_APPROVED_FAMILIES`: an install or first registration approves none,
an update that adds one waits, and the owner approves them on the app's page, which lists
them with what they allow (`browserSitesGrant` on the app row, `staged-browser-sites`).
`browser_sites.app_browser_sites(app)` is the one reader. It is read fresh on every call
and is empty unless the live manifest's declaration validates, the owner approved the
entries it returns, the app is enabled and `third_party_ceiling_closed` admits it, so a
disable, an uninstall, a withdrawn trust grant or an update that drops a site ends the
grant at the next call.

**The owner's own edits (seam level 13).** The owner may add a site the app never
declared, remove one, or turn one off (`browser_sites.site_change`). They live in the
gateway-only record `member-records/app-browser-sites/<app>.json`
(`protected_app_state.read_owner_browser_sites`, keys `added`, `disabled`, `removed`),
never in the app's tree. The record names its install (`installedAt`). That value comes from the app's own `installed.json`, which the app's sandboxed code can rewrite, so a mismatch only narrows: the record's `added` entries are dropped and its `disabled` and `removed` entries stay in force. An uninstall, a fresh install and a new registration under the name remove it; the edit holds the app's record lock across the install check and the write. `app_browser_sites` returns the
approved declared entries the owner did not remove, plus the added ones, less the turned-off
ones, under the same enabled and trusted checks; an unreadable record grants nothing. An
added entry meets `entry_refusal`, the rule a declared one meets (https only; no bare `*`,
wildcard host, public suffix, IP, `localhost`, port or user info), and the owner may add at
most `MAX_OWNER_SITES` (32). `add` of a declared entry approves it and of a turned-off one
turns it back on; a removed declared entry stays removed across updates, is still listed
with status `removed` so the owner can add it back, and cannot be removed or turned off
again (`not_listed`); the owner's ruled entries are not staged on the detail page. A removal or turn-off ends at the next op,
as a withdrawn approval does: the op route reads the list fresh and blanks a tab on a site
no longer listed.

`GET /api/apps/{name}/browser-sites` (`apps/browser_sites_routes.py`) answers
`{sites: [{site, source: app|owner, status: approved|pending|disabled|removed}], active}` to the
owner, the app's own token and an internal caller. `POST` with `{action: add|remove|disable,
site}` is owner-only: an app token is `app_token_forbidden`, an internal caller (an agent's
MCP tools, kiro-cli) is `dashboard_session_required`, any other dashboard session is
`owner_only` (`require_owner_dashboard_request`), all 403 and audited. An app's backend is
not refused: it can mint an owner token through the local owner mint (`/api/token/local`,
basis `spawned-app`), which carries no app claim, and post `add` with no dialog, the same
reach it has over `/enable`; the hard refusal covers the app token and the agent's tools,
not the backend process. `browser-sites` is a
reserved core segment (`CORE_APP_ROUTE_SEGMENTS`). The SDK's `useBrowserSites`
(`website/src/app-sdk/browserSites.ts`) reads the list, applies `requestRemove` and
`requestDisable` at once, and draws the dashboard's own dialog (`askAppConfirm`) before
`requestAdd` sends anything, naming the site and what the agent may then do. That dialog
is a guardrail, not a boundary: an app page runs in the dashboard document with the
owner's session and could call the route without it, as it can call `/enable`
(`docs/architecture/app-platform-trust-model.md`). The detail page lists every site with a
Remove, a turned-off one with a Turn on and a removed one with an Add back (no Remove); both
ask the owner to confirm in the owner's own words (the site, and what the agent may then do
there) before they send `add`, not with the app's request dialog, since the owner chose
it there (`pages/AppDetailBrowserSites.tsx`). A refused off-list request tells the agent
which sites it may open (`site_not_allowed`), so it can look on a site the owner added.

**Two enforcement points.** The tool gate's `app-browser-sites` row
(`hooks._tier_app_browser_sites`, its conditions in `browser_sites.gate_grants` imported at call time, after every deny row and governance) auto-approves a
call only when the caller is the app's own dashboard slot (`facts.app`, the slot's
`_app`, on a `dashboard:` session key, the kind the op route resolves; a subagent or
channel session the app started keeps its card), the call is
`@kirocrew-core/browser` by verified identity, the app holds sites, and a call that names
a URL (`navigate`, `tabs` `new`) names one of them; an operator `confirm_tools` pattern
still asks and `classifier_only` skips it. The op route
(`dashboard/handlers/browser_ops.session_sites`) holds every op of a session whose slot an
app with sites owns to those pages, whoever approved the call: a requested URL off the list
is `site_not_allowed` before the browser is touched, and the op context's `url_allowed` is
narrowed to the list, so a redirect, a link or a history landing off it is moved to
`about:blank` and refused (`redirect_refused`) at the same checks the local-address gate
uses. A slot the gate approved a call for stays held in this process once its sites
are gone (`browser_sites.note_granted_session`, `NO_PAGES`): a call approved before a
revoke or a manifest edit reached the route then opens and reads no page at all. A
session no app owns browses exactly as before.

**Accepted trade-off.** The app's agent types and clicks, unasked, in a browser that may
hold the owner's logins, on the approved pages. The owner accepted this for now; a stronger
sandbox for agent browsing is a follow-up. Residual: the route finds the session from the
key the `browser` tool's shim resolves (`mcp_core._resolve_session_key`); a call whose shim
cannot name the app's slot is not confined there, while the gate row approved it for that
slot.

**Media buttons.** `POST /api/browser/media` (`dashboard/handlers/browser_media.py`; its
`state` read is `GET /api/browser/media?session_key=`, so a player's poll writes no row
through the mutating-call audit middleware) is the
owner's play, pause, seek and volume on a session's tab: the internal secret, a non-owner
and an app token are refused, `capabilities.browse` is asked (an action's refusal is
audited, a state poll's is not), and the slot must be owned by an app holding sites
(`not_app_browser`). The route cannot tell which app's page calls it: a page module
runs in the dashboard document with the owner's cookie, so telling one app's page from
another's needs an app-scoped credential, which this route does not have. A slot held to
`NO_PAGES` answers with `browser_ops.SITES_REVOKED_TEXT`, which says the sites were
withdrawn and that approving them again on the app's page ends the hold. It never starts the browser (`no_tab`), touches
nothing while the person has taken the tab over (`user_in_control`), takes the op lock (queueing for it through `_MEDIA_GATE`, one gateway-wide gate, so at most one media request of any session waits ahead of an agent op, under one `LOCK_WAIT_S` deadline from arrival, else 409 `browser_busy`) and
the takeover fence (`LiveHub.op_fence`), points the daemon at the session's own tab without raising it, and runs the
walker's `media` method in the isolated world (`browser_harness/media.py`), after the same
page check. A play the browser refuses gets one click on the element, after the page is judged again, and a `state` read writes no audit row (a player polls it). The SDK's
`useBrowserMedia` (`website/src/app-sdk/browserMedia.ts`) is the page's handle (its `pollMs` is raised to at least 500 ms; a non-finite or non-positive value reads once); it sends
through the scoped client, so the app declares `/api/browser/media`. Its `onEnded` option
is the continuous-play cue: called once per ending, derived in the page from the `endId`
field of the state it already polls (the first answer, with nothing to compare, counts an
`ended` element), so it adds no route, no event and nothing the agent can reach. The
walker counts endings in the tab itself (`mediaEnds` in `snapshot_walker.js`, once per
document, in the isolated world): the `ended` event, or `emptied` within `END_NEAR_S`
(2 s) of the end, since YouTube removes `src` at the end and leaves an element that is
never `ended`. An ending counts after `END_GRACE_MS` (3 s) with no `playing` on the same
`pathname` + `search` (an advert handing over to the video is dropped), or at once when
`playing` comes at another address (the site's own autoplay); `ended` then reads true
until the next `playing`, and `endId` (`<document id>:<count>`, null before the first)
changes. Only the largest shown element's events count (a preview or sound effect is
ignored), an element already ended when the listeners go in is counted at once, and a
`playing` past the grace with no read between still counts the ending. The address is
compared in the page and never returned. With the page closed the gateway itself reports the ending to the app's
backend, when the app declares `backend.hooks.on_browser_media_ended`
(`dashboard/handlers/browser_media_watch.py`): a successful op of the app's own agent
(`browser_ops.run_browser_op`, a slot with approved sites) starts one watch per slot,
which every `WATCH_S` (3 s) makes the same `state` read on the slot's own tab, skipping
the tick while an agent op, a media request or a takeover holds the tab, and calls the
hook once per new `endId` (a watch's first read counts an `ended` element) with `(ctx, {"event": "browser_media_ended", "session_key",
"origin", "duration"})` through `hooks_integration.dispatch_app_event` and
`LifecycleDispatcher.start_event` / `finish_event`. The checks below and the hook's start
run under `app_lifecycle_lock(app)`, and the started task joins `_DETACHED_HOOK_TASKS`,
so a disable, uninstall or trust withdrawal either runs first (the event is refused) or
waits for the running hook as it does for a retained startup hook (bounded, and failing
closed, on trust withdrawal); a module nothing imported yet is loaded off the loop. The event names the app's own slot, the page's
origin and the element's duration, nothing else of the page; the hook gets only the
context the app's other hooks get, and wakes no agent itself. Delivery goes only to the
app that owns the slot, only while its hooks are loaded, it is enabled and allowed to
execute; the watch ends on the first tick that finds the slot no longer the app's, the
app without approved sites (disabled, uninstalled, untrusted, sites withdrawn), neither
the hook declared nor a watch recipe approved, or the tab closed. An ending already handed over is not handed over again
by a restarted watch until the element is seen playing.

**Browser recipes (seam level 15).** `permissions.browserRecipes` names fixed clicks the
gateway runs on the app's own agent's tab with no model asked
(`apps/browser_recipes.py`, `browser_harness/recipes.py`). A recipe is `{name, site,
steps, watch?}`: `name` matches `[a-z][a-z0-9_]{0,31}`, `site` meets `entry_refusal` (the
`browserSites` rule), and each of 1 to `MAX_STEPS` (8) steps is exactly `{"click":
<selector>}` or `{"waitFor": <selector>, "timeout": <s>}` (above 0, at most 10 s; a
recipe's waits at most 15 s together, inside `OP_TIMEOUT_S`). A selector is at most 200
characters with no control character; a recipe needs one click, and a `watch` recipe
starts with one. There is no script, no typed text and no address in any step. At most
`MAX_RECIPES` (16); one invalid recipe admits none, re-checked on every read since
`app.json` is app-writable. Each recipe is one entry of the explicit-only `browserRecipes`
family, spelled `recipe_entry` (its whole definition as sorted compact JSON), so any change
to a step, the site or `watch` is a new entry; an install approves none
(`_OWNER_APPROVED_FAMILIES`): the trust prompt lists every recipe with its selectors and
the owner approves them on the app's page (`browserRecipesGrant`,
`staged-browser-recipes`). Hook contexts expose only approved recipes as raw declared
objects in live declaration order; approval compares canonical `recipe_entry` strings,
and an invalid declaration yields an empty list. A `watch` recipe runs by itself only
with a second owner yes: the same `recipe_entry` in the explicit-only, owner-approved
`browserRecipeWatch` family. The app page shows it as a labelled switch per approved
watch recipe on the recipe card (`BrowserRecipesBox`), never in the approve-all notice:
on is `enableApp` with only that family, offered while the app is on; off is
`POST /api/browser/recipe-watch-off` `{"app", "recipe": <entry>}`
(`apps/browser_recipes_routes.py`, owner dashboard only, 403 for an app token or an
internal caller), which removes only that entry (`browser_recipes.withdraw_watch`,
under the app's record lock; the recipe stays approved, the app stays on, and a running
watch stops at its next tick); `browserRecipesGrant`
carries `watchOn` and `watchOff`. An enable that carries `browserRecipeWatch` entries starts the watch again on the app's open tabs (`browser_media_watch.watch_app_tabs`), since a watch with nothing to run has ended. `app_browser_recipes(app)` (on demand) and `app_watch_recipes(app)` (the watch;
both approvals) are the run-path readers, fresh on every run, empty unless the
`app_browser_sdk` Feature Preview is on (`browser_sdk.preview_on`), the app is enabled
and `third_party_ceiling_closed` admits it. With the preview off an approval stays
stored and inert, and `browserRecipesGrant.preview` is false so the page and the trust
prompt say so. The design is Amendment A of `rfc-app-sdk-browser.md` (proposed). A step
finds its element with the walker's `recipeTarget` (isolated world, top document, first
match, refused while `probeSelectorBlocked`, never a password box, only when shown inside
the viewport and `elementFromPoint` at its centre, descended through open shadow roots,
is it or inside it in the composed tree (else `covered`), never scrolled; an `iframe`,
`frame`, `object` or `embed` as the match or deepest hit is `covered`. A custom-element
hit other than the match with no readable shadow root is also `covered`, since it may
hide an embedded document) through `ops._page` with `frame_refs=False`: selectors are
literal top-document CSS, including a value such as `f1e1`. The target and click
calls both skip frame-ref dispatch. The call first judges the page against the
session's sites (off-list: blanked, `redirect_refused`); the page must also match the
recipe's `site` (`wrong_site`). A click step judges the URL and the site again, then
one `recipeClick` call repeats the target checks, judges the recipe's `site` and the session's
approved sites (`OpContext.sites`; none means no click) against the page's own `location`
in the same synchronous call (`rcSite`, the `url_matches` rule for one entry; else
`wrong_site`), and calls `el.click()` on the matched element in the
isolated world, so a page that moves after the gateway's check gets no click. The click is bound to that element, never to a point,
so a frame or overlay the page moves under the point cannot receive it; there is no
point-based input helper on this path. It is a script click (`recipes.CLICK_KIND`,
`"script"`): the event's `isTrusted` is false, and only `click` fires (no pointer or
mouse down/up). A site that ignores untrusted clicks does nothing; the answer is still
`ok: true` with `"click": "script"`, and the page checks the effect (for media, the
`state` read) and falls back to its agent, as it does on any refusal. The route's
audit row names it in `resources` (`/api/browser/media recipe='<name>' click=script`),
and the watch's row path is `app.browser.recipe.<name> click=script`. The landing page
is judged again after each click (`redirect_refused`, blanked). A failure names its `step` and `code` (`not_found`,
`hidden`, `covered`, `wait_timeout`, `bad_selector`, `password_field`, `wrong_site`). The page runs
one through `POST /api/browser/media` `{"session_key", "action": "recipe", "recipe":
<name>}` (`useBrowserMedia().runRecipe`), under every gate of that route (owner only, no
internal secret, the app's own slot with approved sites, no takeover, the op lock and
fence); with the preview off it is 403 `preview_off` (`browser_sdk.PREVIEW_OFF_TEXT`); a
name that is not an approved recipe is 403 `recipe_not_approved`, and success
is `{"ok": true, "session_key", "recipe", "steps"}`. After acquiring the lock and
inside the takeover fence, the route re-reads the preview, the slot's sites and the named
approved recipe. Withdrawal during the wait returns an `ok: false` result with
`preview_off`, `not_app_browser` or `recipe_not_approved` and sends no input. The audit row is `browser_recipe`.
A `watch` recipe runs from the media watch above: an app with one is watched even
without the hook, and each tick, under the tick's lock and fence and after the `state`
read, only when that read shows an element playing (not `paused`, not `ended`; none on a page without media), re-reads `app_watch_recipes` off the event loop and the slot's sites; if
either is gone it runs no recipe. It runs each freshly approved watch recipe whose
site matches and whose first click's element is shown
(one audit row as `app:<name>`, path `app.browser.recipe.<name> click=script`, written also when
the run is cut short, as `interrupted`); a failed recipe does
not cost the tick's ending event. It stops with the watch, and is skipped while the person
holds the tab. These clicks land in the person's own signed-in browser: the bound is the
declared selectors, on approved sites, that the owner approved.

Writers: `apps/browser_sites.py`, `apps/manifest_sections.py` (`Permissions.browserSites`,
`Permissions.browserRecipes`), `apps/browser_recipes.py`, `browser_harness/recipes.py`,
`dashboard/handlers/browser_media_watch.py`, `apps/official_catalog.py`,
`website/src/components/appstore/browserRecipes.ts`,
`apps/manifest.py`, `apps/point_grants.py`, `apps/manager_records.py`,
`apps/manager_lookup.py`, `apps/app_sdk_level.py`,
`hooks.py` (`GATE_TIERS`), `dashboard/handlers/browser_ops.py`,
`dashboard/handlers/browser_media.py`, `browser_harness/media.py`,
`browser_harness/snapshot_walker.js` (`media`), `website/src/app-sdk/browserMedia.ts`,
`website/src/pages/AppDetailPage.tsx`, `apps/browser_sites_routes.py`,
`apps/protected_app_state.py`, `apps/manager_uninstall.py`,
`website/src/app-sdk/browserSites.ts`, `website/src/pages/AppDetailBrowserSites.tsx`.

## 46. An app's grant to the browser tabs of its own chats (RFC #38322, step 1a)

`permissions.browser` names what an app may do on the browser tabs of its own chat
slots: `view` (show the live view and draw over it), `read` (read the page) and `act`
(open pages, click and type). Unknown entries are dropped, so a malformed value grants
less (`apps/browser_sdk.declared_verbs`). Each verb is an entry of the `browser` family
of the app's approved-grants set, registered explicit-only in `apps/point_grants.py`, so
a set written before this host knew the family approves none. The family is in
`manager_records._OWNER_APPROVED_FAMILIES`: an install or a first registration approves
no verb, and the owner approves each on the app's page through the same
`POST /api/apps/{name}/enable` consent the other staged families use. An update that adds
a verb holds that verb back and keeps the approved ones
(`_approved_grants_after_manifest_change`, unchanged). The app row carries
`browserGrant` (`approved`, `staged`, and `preview`, whether the switch is on), which the
detail page reads for its box and its approval notice; the trust prompt and the CLI
install summary list each declared verb and say install approves none.

All of it is behind the default-off `dashboard.feature_previews.app_browser_sdk`
("App browser access"). `browser_sdk.preview_on` reads it through
`edition_locks.feature_previews`, so an LTS build reads it as off. `ctx.browser` is `None` unless the manifest declares the field and the preview is
on: `context.build_app_context` keeps a `browser_sdk.BrowserSDK` on the context when
the field is declared, and the `AppContext.browser` property reads the preview at each
access, so turning the preview on or off needs no restart. Its `verbs()` re-reads the
preview, whether the app is on, the live manifest and the approved set at each call, so
a verb approved or withdrawn applies to an already built context. Turning the app off
keeps the approved set and holds every verb back until the app is on again; the trust
prompt says so. `BrowserSDK.page(slot, *, state)` hands out a
`browser_page_port.PagePort` for one of the app's own live slots (key prefix AND
`_app` stamp, else `BrowserRefused` `not_your_slot`; no state at hand is `no_state`),
built with a `verb_gate` that runs `browser_sdk.verb_refusal` off the loop at every
call: `preview_off`, then `permission_denied` for a verb not held now (which covers an
app turned off). Its read and act methods then go through `run_browser_op`
(`browser.md`). The example app `docs/app-kit/examples/browser-reader` calls it.

Writers: `apps/browser_sdk.py`, `apps/manifest_sections.py` (`Permissions.browser`),
`apps/point_grants.py`, `apps/manager_records.py`, `apps/manager_lookup.py`,
`apps/context.py`, `apps/permissions.py`, `apps/official_catalog.py`,
`config/sections_dashboard.py`, `website/src/utils/previewFlags.ts`,
`website/src/pages/settings/FeaturePreviewsSection.tsx`,
`website/src/components/appstore/browserVerbs.ts`,
`website/src/components/appstore/TrustAppModal.tsx`,
`website/src/pages/AppDetailGrantBoxes.tsx`, `website/src/pages/AppDetailPage.tsx`.
Tests: `test/test_app_browser_sdk.py`, `website/src/test/AppDetailPageCoverage.test.tsx`,
`website/src/test/TrustAppModalWorkerAutoApprove.test.tsx`,
`website/src/test/previewSurfaces.test.tsx`.

## 47. An app calls the Kiro operations the owner approved, as the person (seam level 12)

A Kiro feature that serves customers puts its API behind the Kiro BFF: one Smithy RPC v2
CBOR service, `POST <origin>/service/KiroWebBearerService/operation/<Op>`, authorized by
the person's Kiro bearer token. An app for such a feature needs a fixed set of those
operations. Before this seam the only way was an in-gateway hook importing
`kiro_crew.auth`, which App Kit reserves for built-ins and which hands the app the whole
token. Design: RFC #39709.

**The declaration.** `permissions.kiroOperations` is a list of at most 64 exact operation
names. A name is 1 to 64 ASCII characters, an upper-case letter then letters or digits,
checked one character at a time (`apps/kiro_operations.is_operation_name`); no wildcard,
prefix or service name. `AppManifest.validate` reports a bad entry, a repeat or a
non-list (`Permissions.list_errors`); the readers keep only valid names, each once.

**The grant.** Each name is an entry of the `kiroOperations` family of the app's approved
set, registered explicit-only in `point_grants` and listed in
`manager_records._OWNER_APPROVED_FAMILIES`: an install or first registration approves none.
The trust prompt lists the names (`trust-kiro-operations`; the catalog discloses them
before install through `official_catalog._disclosed_permissions_manifest`), an update that
adds a name holds it while the old names keep working, and the host owner approves each
name on the app's page. A Shared Crew teammate passes the dashboard's owner gate but may
not approve these, since the calls run with the host owner's sign-in
(`routes_kiro.kiro_consent_refusal`, called from `POST /api/apps/{name}/enable`: 403
`owner_only`). The page shows them through `kiroOperationsGrant` on the app row
(`staged-kiro-operations`; the Permissions card lists every declared name and marks the held-back ones, `kiro-operations`),
and a dropped name needs nothing. A set stored before this family existed approves none.
`kiro_operations.app_kiro_operations(app)` is the one reader: read fresh on every call,
empty unless the app is enabled, `third_party_ceiling_closed` admits it, and the live
manifest declares the names the approved set holds.

**Callers.** Two, each named positively:

- `POST /api/apps/{name}/kiro/{operation}` (`apps/routes_kiro.py`): a JSON object in, the
  operation's output map out as JSON. Admitted: an app token whose verified claim is
  exactly `{name}` and that did not come through the internal secret (a process in an agent
  sandbox can read that secret), or the host owner's own dashboard session
  (`is_host_owner_dashboard_request`; a Shared Crew teammate is refused, since the call
  runs as the owner's sign-in). Anything else is 403 `forbidden`. The path is in
  the app's own namespace, so no `permissions.api` entry is needed; `kiro` is listed in
  `CORE_APP_ROUTE_SEGMENTS` so no app can claim it, and an app hook route at the same
  path is shadowed by the core route (registration warns about it, see *Structural
  routes*).
- `await ctx.kiro_call(operation, input)` (`AppContext.kiro_call`): the same core function,
  keyed on the context's own app name, raising `KiroCallError`.

A third-party app's `agentTools` handler (RFC app-agent-tools-third-party-grant) reaches
the seam the same way: its handler holds the app's token or its `ctx`.

**The call** (`apps/kiro_calls.call_kiro_operation`), in a fixed order; a refusal at any
step sends nothing: exact membership in `app_kiro_operations` (an app that is not enabled
is 403 `app_disabled`, declared but not approved is 403 `operation_not_approved`, undeclared
is 404 `unknown_operation`); the input is a
JSON object of at most 1 MiB and 32 levels, read until the body ends (the route reads it in
chunks, refusing past 1 MiB), and a value CBOR cannot carry (an integer past 64 bits, a lone
surrogate) is 400 `invalid_json`; at most 8 calls of one app in flight (429
`too_many_calls` with `Retry-After: 1`); the upstream signs; the call goes out with no redirect followed, the
system proxy honoured, and a 30-second bound; the reply must carry
`smithy-protocol: rpc-v2-cbor`, at most 8 MiB, checked on `Content-Length` and on the
bytes read. A CBOR byte string comes back as base64 text and a timestamp as ISO-8601.
The codec is `apps/rpc_cbor.py`, shared with the Kiro Space client.

**The upstream seam.** Which credential and which fixed endpoint a call uses is one
`Upstream` (`kiro_calls.KIRO_UPSTREAM`), answering a `SignedCall` (base URL and the
credential headers, hidden from `repr`). Nothing else reads the vault or picks a host.
Kiro's is `KiroSignIn`: `KasAuthProvider(default_token_store(), allow_env_api_key=False)`,
so never kiro-cli's login and never `KIRO_API_KEY`; headers `Authorization`, `X-Kiro-Idp`
(from the stored provider), `X-Kiro-Profile-Arn` (`kas_profile_arn`) and `TokenType`; the
origin from `profile_region` through `KIRO_ORIGINS` (`us-east-1` → `https://app.kiro.dev`,
`eu-central-1` → `https://eu-central-1.app.kiro.dev`; no profile ARN is `us-east-1`). A
region not in the table is 503 `kiro_region_unsupported` and is never sent to another
region's host. No app config, manifest key or environment variable changes the origin or
the service. A 401 or 403 renews the sign-in once (`rejected_access_token`) and retries
once, rebuilding the URL from the renewed sign-in, since it may name another region;
nothing else is retried.

**Errors.** `{"error": <message>, "code": <code>, "upstream": <upstream error or null>}`, the
gateway's error contract (`test_error_code_contract.py`); `upstream` is `{status, type, message}`
when the upstream answered an error. No status is 401, because an app client renews its app token on a 401.
Signed out is 409 `kiro_sign_in_required`; a read or renewal that failed is 503
`kiro_sign_in_unavailable` naming only the exception type; a 401 to the renewed token is 409
`kiro_sign_in_refused`; all three say to sign in to Kiro in Settings. Any other upstream error, a 403
after the renewal included (an operation can refuse a valid sign-in, which signing in again
cannot fix), is 502 `kiro_operation_failed`; a timeout 504 and a network error 502 `kiro_unreachable`; a
reply too large or not RPC v2 CBOR 502 `kiro_bad_reply`.

**The token stays in the gateway.** It is in no answer, error body, log line, audit row
or process environment. Every token this call sent is replaced in the upstream's error
message, the credential redactor runs over the whole text, and only then is it cut to 300
characters (`redact_and_truncate`), so a secret the cut would split is still recognized. One log
line per call names the app, operation, status, duration and input size; one SEL row
(`kiro_call`, `kiro_calls.audit_kiro_call`) names the caller kind, the app, the operation and
the grant entry. A refused caller and a refused approval each write a `denied` row too, and
an operation that is not a valid name is recorded as `<invalid>`.

Writers: `apps/kiro_operations.py`, `apps/kiro_calls.py`, `apps/routes_kiro.py`,
`apps/rpc_cbor.py`, `apps/market_client.py`, `apps/context.py`, `apps/manifest_sections.py`
(`Permissions.kiroOperations`, `list_errors`), `apps/manifest.py`
(`CORE_APP_ROUTE_SEGMENTS`), `apps/point_grants.py`, `apps/manager_lookup.py`,
`apps/routes.py`, `apps/app_sdk_level.py`, `website/src/apps/coreAppRoutes.ts`,
`website/src/components/appstore/TrustAppModal.tsx`,
`website/src/components/appstore/trustGrants.ts`, `website/src/pages/AppDetailPage.tsx`,
`website/src/pages/AppDetailGrantBoxes.tsx`, `website/src/pages/appDetailPageStagedGrants.ts`.
Tests: `test/test_app_kiro_calls.py`.

## 48. An app's own appearance-pack library (seam level 21)

An app that offers avatar art needs the library the dashboard's crew appearances run:
list and read packs, save, recolour and delete them, move one as a bundle and fetch one
from PetDex. That code validates attacker-authored bundles and art and pins the one host
a PetDex lookup may reach, so an app that copied it would carry a second validator that
drifts from the gateway's, and one that looked it up privately would move with the wheel.
`ctx.appearance_packs` (`apps/appearance_packs_sdk.AppearancePacks`) is that library,
by reference.

**By reference.** Each method calls the core owner, imported on first use:
`load`, `list_packs`, `pack_detail(pack_id)`, `set_colour_map(pack_id, colours)`,
`delete_pack(pack_id)` and `save_pack(pack_id, manifest, files)` are
`appearance_packs.store.AppearanceStore`'s; `export_bundle(pack_id)`,
`import_bundle(bundle)`, `save_sprite_pack(pack_id, manifest, sprite_base64,
filename="sprites.png")` and `fetch_petdex_pet(user_input)` are
`appearance_packs.transfer`'s, handed the handle's own store. The answers are the
library's: the built-in pack is listed first and cannot be deleted, a refused input is
`False` or `{"ok": False, "error": ...}` and never a raise, and an imported bundle whose
id is taken is refused rather than overwriting. `pack_detail` takes the id alone; the
dashboard's metadata-only read (`include_content=False`) is not offered, since no app
uses it. Every method blocks on file or network I/O, so an app calls it through
`asyncio.to_thread`.

**Rooted at the app's own data.** The store is built over the context's `data_dir` and
no parameter names another directory, so the packs live in `<data_dir>/appearances/` and
the colour file beside them, where a store the app built over `ctx.data_dir` itself kept
them. The dashboard's crew library (`<data home>/appearance-library/`, learn-cron-dashboard
"Crew appearance library") is a different store this handle cannot reach, and the two
still share only the pack format and the store class.

**One store per handle.** A store holds the colour maps it read and the lock that makes
each recolour one transaction, so the handle builds its store once, on first use, under a
lock, and reuses it. Contexts are built per hook, and two handles over one directory keep
separate colour maps, so an app takes the handle from the context its startup hook is
given and keeps it, as it kept a store it built itself.

**Adds no reach, so no permission.** The handle is unconditional, built in
`AppContext.__post_init__` beside `ctx.untrusted`: every write lands under the data
directory the app's in-process code can already write, and `fetch_petdex_pet` contacts
only the host the library pins (`transfer.PETDEX_HOST` and its subdomains), over https,
with every redirect checked again and its download cap; it writes nothing, and the app
saves the answer with `save_sprite_pack`. No backend SDK spelling ships: the one adopted
app that reads the library (Crew Companion) runs it in-process, and a spawned backend
that needs it is a later level's change. The adoption pin tool counts `ctx.appearance_packs`
at level 21 (`_CONTEXT_SEAMS`), so a host below it keeps the wheel copy.

Writers: `apps/appearance_packs_sdk.py`, `apps/context.py`, `scripts/adoption_pin.py`
(`_CONTEXT_SEAMS`). Tests: `test/test_app_appearance_packs_sdk.py`,
`test/test_builtin_adoption_pins.py`. App authors: `docs/app-kit/api-reference.md`
§ Appearance packs.

## 49. An app reads the operator's MCP names and probes a server the operator turned on (seam level 25)

An app that lets a person choose which of their MCP servers its own agents may use has
to show those servers and their tools, and to list a server's tools on demand. Before
this seam it read `mcp_discovery.list_servers`, `probe_server` and every MCP scope file
by private name, which hands it each server's command, arguments, environment, URL and
headers. The owner's ruling on that reach (D7, option A, "declare, then grant by scope")
is: read only the server names and tool names, never the commands or environment
variables; a probe needs the operator's consent; both shown at install.
`ctx.mcp_inventory` (`apps/mcp_inventory_sdk.py`) is that shape and nothing more.

**Declared, and checked on every call.** The capability is `permissions.mcpInventory` as
the literal `true` (`Permissions.mcpInventory`); `ctx.mcp_inventory` is `None` without it.
Every call reads the grant again (`grant_refusal`): the live manifest must still declare
it (`not_declared`), and the owner's enable must stand, read from the sandbox-sealed
marker `host_exec_grants.host_exec_granted`, never from `installed.json`, which in-sandbox
code can forge (`not_enabled`). A grant that cannot be read is `not_enabled`.

**Shown at install.** The trust prompt names it in its own box
(`TrustAppModal`, `trust-mcp-inventory`, read through `trustGrants`), and a store entry
discloses it before install (`official_catalog._DISCLOSED_PERMISSIONS`); the CLI's
install summary prints an `MCP:` line (`permissions.format_permissions_summary`). An
adopted former built-in may declare it only where the wheel copy it replaces does (E9,
`builtin_adoption_checks.widening_refusal`), so the wheel copy that needs it declares it
before the freeze, and the frozen `deletedCopy` carries it with the copy's `permissions`.

**The read: names only.** `servers()` answers an `McpInventory` of `McpServerNames`, each
built field by field from a `list_servers` row: its name, and the string tool names the
gateway's probe cache holds for it (a server never probed answers none). The row's
command, arguments, environment, URL, headers and error text are never read into the
answer, so nothing a launch carries can reach the app; a test plants credential-shaped
values in each and finds none in the answer or its audit row. Every server of the
inventory is listed, a switched-off one included, because the person chooses among
them. An inventory that cannot be read answers `inventory_unreadable` with no servers.

**The probe: only under the operator's consent.** `probe(name)` starts the server *name*
to list its tools, through the gateway's own `probe_server`, and only when every check
passes, so a refused probe starts nothing:

- the grant holds, and *name* is a non-empty string of at most 256 characters
  (`invalid_name`);
- *name* is a row of the inventory (`server_not_found`);
- the row is not switched off (`disabled`, which `list_servers` sets from any scope), and
  no MCP scope file switches the server off under its raw key or the alias the row is
  reported under, read with the launch predicate `mcp_cleanup.mcp_entry_is_muted`, which
  fails closed (`server_disabled`);
- every scope file is read strictly: the files discovery scans (`_mcp_json_paths` and the
  edition's scopes), each through the sensitive-path gate as discovery reads it. Where
  discovery skips a file it cannot read, here a file that is there and cannot be read,
  does not parse as an object, or holds an `mcpServers` or an entry for the server that is
  not an object leaves the consent unknown and refuses (`consent_unknown`): that file may
  hold the switch;
- no probe of the same name runs through the seam (`probe_in_progress`). The set of names
  being probed is the module's one piece of state, keyed by server and the same for every
  caller, as core's whole-inventory probe guard is.

An allowed probe runs under `same_process_lock`, so it never starts a process another
probe of the same launch is running. The wait for that lock lasts as long as the other
probe, so once it holds the lock it makes every check again (`_probe_plan`) and probes the
row it reads then: a grant or a consent withdrawn while it waited refuses with its code,
and a launch (command or arguments) that changed meanwhile refuses as `server_changed`.
`probe_server` itself still refuses a disabled
server, a registry pointer and a `secret://` reference. It answers an `McpProbe` with the
string tool names and the probe's `status`, never the server's error text (the server's
own output, which can carry a credential), and refreshes the cache `servers()` reads. A
probe that raises answers `status` `error`.

**Every call is recorded.** One Security Event Log row per call, caller `app:<name>`, source
`app_context`, operation `mcp_inventory_read` or `mcp_inventory_probe`: `allowed` with the
server count or the server and status, `denied` with the refusal code, and `failed` for a
probe that raised. Each row is best effort, as the host's admission audit is: the decision
stands whether or not it was written.

No backend SDK spelling ships: the one app that needs the inventory runs its routes
in-process. The pin tool counts `permissions.mcpInventory` and `ctx.mcp_inventory` at
level 25 (`_seam_level_uses`, `_CONTEXT_SEAMS`), so a host below it keeps the wheel copy.

Writers: `apps/mcp_inventory_sdk.py`, `apps/context.py`, `apps/manifest_sections.py`
(`Permissions.mcpInventory`), `apps/permissions.py` (`format_permissions_summary`),
`apps/official_catalog.py` (`_DISCLOSED_PERMISSIONS`), `apps/builtin_adoption_checks.py`
(`widening_refusal`), `scripts/adoption_pin.py`, `website/src/components/appstore/TrustAppModal.tsx`,
`website/src/components/appstore/trustGrants.ts`. Tests: `test/test_app_mcp_inventory_sdk.py`,
`website/src/test/TrustAppModalMcpInventory.test.tsx`. App authors:
`docs/app-kit/api-reference.md` § MCP inventory, `docs/app-kit/manifest-reference.md`
(`permissions.mcpInventory`).

## Windows stale-backend cleanup capacity

Stale-backend tree reaping shares the Windows cleanup admission budget with ACP.
An unadmitted root at capacity is refused before opening/terminating it and keeps
its PID-file row. An incomplete drain is not absence. A pending tree's record
survives a later numeric root-death probe. A successful Windows exact-tree drain
needs no second numeric-PID escalation.

The cleanup state stores only a boolean requesting app tracking retirement, not
an app object, callback or unbounded name. `retire_windows_app_tracking` removes
only rows matching the pinned root PID and creation identity under the app PID-file
lock, using a strict read and checked atomic write. Read/write failure retains the
pin and capacity for ordinary maintenance retry; unrelated or newer identities
survive. The manual-overflow contract and operator recovery procedure are in
[platform-compat](../common/platform-compat.md#windows-session-tree-teardown).
