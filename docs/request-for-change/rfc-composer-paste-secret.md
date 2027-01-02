---
title: Catch a pasted API key in the chat composer and keep it in the vault
summary: "Nothing built; it changes no code. Proposes a paste-only, in-browser check for fixed credential shapes that holds the value, offers to store it through `POST /api/secrets` with a new never-overwrite `free_name` flag, and sends `secret://NAME` instead; Paste as text keeps today's behaviour."
status: draft
author: CTTY, with Kiro Crew
created: 2026-12-22
last-audited: 2027-01-02
audited-at: 19cb1d73af
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Catch a pasted API key in the chat composer

**Status:** draft. Nothing is built. Every symbol below was read at main
`19cb1d73af` on 2027-01-02: the parts added that day to answer a maintainer's
review, and the earlier parts again. Acceptance is requested from a maintainer,
in particular on the questions in section 10. Where this document and the code
differ, the code wins.

## 1. Summary

When a person pastes something into the chat composer that has the exact shape of
a known credential (an `sk-ant-` key, a `ghp_` token, a PEM private key), the
composer holds the value in the page, asks once, and on a yes stores it in the
secrets vault through the owner-only `POST /api/secrets`. The message then
carries only `secret://NAME`. On a no, the paste lands exactly as it does today.
The check runs on paste only, in the browser, and the value does not reach the
gateway or any browser store until the person picks one of the two choices.

## 2. Motivation

### 2.1 Current state

| Part | Where | What it does today |
|---|---|---|
| Textarea paste | `usePasteTokens().handlePaste`, `website/src/chat-core/composer/pasteEditor.ts` | Drops a keyboard repaste, strips trailing blank lines, may fence code, collapses a long paste into a `[ Paste #N ]` chip whose `PasteBlock.content` is the raw text, else inserts it. No credential check. The same hook serves `website/src/app-sdk/ChatEmbed.tsx`. |
| Lexical paste | `PASTE_COMMAND` handler, `website/src/components/LexicalComposerInput.tsx` | The same steps for the rich composer. No credential check. |
| Draft storage | `website/src/utils/chatDrafts.ts` (text) and `website/src/utils/chatPasteDrafts.ts` (paste blocks) | Keep the draft in `localStorage` so it survives a crash. |
| Send | `src/kiro_crew/dashboard/chat_api/chat_send.py` | A person's message is stripped and kept as typed. `redact_credentials` runs only when the sender is an agent (`_agent_origin`). |
| Output redaction | `redact_credentials`, `src/kiro_crew/security/redaction.py`; the owner's switch, `src/kiro_crew/security/redaction_switch.py` | Off by default since 2026-11-15 (`DEFAULT_REDACTION_ENABLED = False`; [decision](../decisions/2026-11-15-credential-redaction-off-by-default.md), shipped in [#37408](https://github.com/kirodotdev/KiroCrew/pull/37408), merged 2026-11-16). With the switch off, a credential stays as written in what the owner alone sees: the owner's dashboard chat and Files view, the saved transcript, the model input, and the owner's 1:1 DM with the bot. What a non-owner can see, safety decisions and the security event log stay redacted. On or off, it does not touch the person's own row. |
| Credential shapes | `VENDOR_TOKEN_PATTERNS` and `AWS_KEY_ID` in `src/kiro_crew/credential_patterns.py`; the GitHub, Slack and PEM regexes in the fixed alternation of `src/kiro_crew/security/redaction_patterns.py` | The Python side of what counts as a credential. |
| Vault write | `api_secrets_set`, `src/kiro_crew/dashboard/handlers/secrets.py` | Owner-only (`_owner_only`). Stores a plain secret or a typed item and returns `{ok, name, type, revision}`. Overwrites an entry of the same name. Refuses `#` in a name (400 `invalid_name`) and names owned by managed integrations (409, `_managed_name_owned`) or, for a non-local caller, by channels (409 `managed_by_channels`). |
| Free-name write | `SecretVault.add_item_under_free_name`, `src/kiro_crew/secrets/vault.py` | Stores a new item under `base`, else `base (2)`, `base (3)`, chosen inside the store lock; never overwrites. Returns the name used, not a revision. Its one caller is `save_login` in `browser_harness/vault_fill.py`, which `dashboard/handlers/browser_ask.py` reaches; not reachable from `POST /api/secrets`. |
| Vault delete | `api_secrets_delete`, same file | `DELETE /api/secrets/{name}?if_revision=` deletes only the entry that write stored, else 409 `changed`. |
| Agent asks for a secret | `KIND_SECRET_SAVE` (`secret.save`), `src/kiro_crew/change_card_catalog_kinds.py`; its plan in `src/kiro_crew/change_card_catalog_plans.py`; raised by the agent's `propose_change` tool (`src/kiro_crew/mcp_guide_tool_list.py`) | The agent gives only a name; the kind has no `value` field. The card (`website/src/cards/ChangeCard.tsx`) shows one password field (`UserInputs`, `website/src/cards/kindBodies.tsx`), and Apply is the browser's own `POST /api/secrets` with that name, so the agent never sees the value. It overwrites an entry of that name and then offers no Undo (`overwrites_existing`); for a new name, Undo is `DELETE /api/secrets/{name}?if_revision=`. In a messaging channel the card has no Apply and links to a one-field dashboard page (`SECRET_PAGE_PATH`, `website/src/pages/CardSecretPage.tsx`). The card exists only when an agent proposes it. A paste into the composer does not raise it. |
| Use a key without showing it | `call_api_with_secret`, `src/kiro_crew/mcp_secrets.py`; host side `src/kiro_crew/secrets_mediation/dispatch.py` and `policy.py` | Sends one HTTPS write with a vault secret added on the host. The agent passes the secret's name and never gets the value. Its limits are listed in 2.3. |
| Relay | `LOCAL_CREDENTIAL` in `src/kiro_crew/dashboard/kiro_relay/limits.py` | Refuses every `/api/secrets` route over the relay with `relay_local_credential`. |
| References | `SECRET_URI_PREFIX`, `src/kiro_crew/mcp_gateway/secret_uri.py` | `secret://NAME[#FIELD]` is resolved by `resolve_secret_uris` in the MCP gateway (`mcp_gateway/gatewayd.py`), the channel host (`channel_host/boot.py`) and some harnesses. `agent_materialization/mcp_sources.py` withholds an unrouted server that carries one. Nothing resolves a reference inside chat text. |
| Browser patterns | `SENSITIVE_PATTERNS`, `website/src/pages/chat/share/shareSupport.ts` | AWS key id, GitHub and Slack tokens, `Bearer`, PEM, local paths and internal URLs, used to warn before sharing a chat as an image. Its GitHub and Slack shapes differ from the Python ones. |

### 2.2 The gap

[rfc-redaction-explain-and-reveal](rfc-redaction-explain-and-reveal.md) keeps the
rule that a person's own message is saved exactly as typed, and its coach ends
with "Never paste secrets into chat". That rule is correct, but a warning after
the fact does not stop the paste. Today a pasted key is:

1. written to `localStorage` with the draft;
2. sent to the gateway and stored in the session transcript as typed;
3. sent to the model provider as part of the turn input;
4. kept in backups, and in any copy that carries the person's own row. That
   row is saved as typed whatever the redaction switch says
   (`src/kiro_crew/dashboard/slot_persistence/message_entries.py` redacts
   non-user content only), and sharing a message as an image only warns
   (`scanSensitive`).

Since 2026-11-15 there is no later mask to lean on either. Credential redaction
is off by default (2.1), so a pasted key that the agent repeats in a reply, or
that is replayed into the next prompt, stays as written in the owner's chat, the
transcript and the model input. A non-owner still sees the agent's repeat
masked (2.1); that does not cover the person's own row in item 4. The composer
is the only place to catch the key before it is stored.

The person usually pastes the key because the agent needs it to configure
something, most often an MCP server. The right home for that key already exists
(the vault, plus a `secret://` reference the gateway resolves), but getting there
means leaving the chat for Settings -> Secrets, picking a name, and coming back to
type the reference. Kiro Crew has every part except the detector and the prompt.

The agent can also ask first: a `secret.save` card takes the value in its own
field (2.1). That covers the case where the agent knows it needs a key and the
person answers in the card. It does not cover a key pasted into the composer,
which is the case here. Section 5.7 says what the two cards share.

### 2.3 Where a stored key can be used today

The card only helps when the saved key can be used afterwards. This table is what
the code does today with a key stored under `NAME`. It answers open question 6,
and Phase 2 and later rest on it (section 6).

| Case | With `secret://NAME` | Where |
|---|---|---|
| MCP server (stdio) routed through the MCP gateway | Works. The reference goes in the server's `env`. The gateway reads the value from the vault, in memory, when it starts the server, once the launch is approved. | `resolve_secret_uris`, called in `src/kiro_crew/mcp_gateway/daemon/spawn.py` |
| MCP server (stdio) not routed | The server is not started, and a warning names the env key. The fix is to turn on routing in MCP Management, approve the launch and restart. | `_unrouted_secret_reference`, `src/kiro_crew/agent_materialization/mcp_sources.py`; `unresolved_reference_remedy` |
| MCP server under registry mode (`agent.mcp_registry_mode`) | Not resolved for the person's own servers, routed or not. | `unresolved_reference_remedy` |
| Remote (HTTP) MCP server header | Not resolved. The header reaches the server as the literal text, and Kiro Crew reports the header's name. On the kiro-cli backend `${env:NAME}` works instead. | `header_secret_refs`, `REMOTE_HEADER_ALTERNATIVE`, `src/kiro_crew/mcp_gateway/secret_uri.py` |
| Channel (Slack and others) | Works in the `env` of a hand-written `channel_servers.servers` entry: the channel host resolves it when it starts the server. The Bots page does not take a reference. Its form takes the token itself and stores it under a name of its own. | `resolve_env`, `src/kiro_crew/channel_host/boot.py`; `src/kiro_crew/dashboard/handlers/bot_channels.py` |
| Shell command | Does not work. Nothing replaces a reference in a command line or in the command's environment, and the vault folder is hidden from the agent's sandbox. The command gets the text `secret://NAME`. | No resolver on this path; `src/kiro_crew/sandbox_tiers.py` |
| Direct API call | Not with the reference. `call_api_with_secret` takes the name `NAME` and sends the request with the key added on the host, within the limits below. | `src/kiro_crew/mcp_secrets.py` |
| Chat text | Not resolved. The agent reads the reference as text. | No resolver on this path |

Limits of `call_api_with_secret`:

- The agent has the tool only when its spec grants `@kirocrew-secrets`
  (`opt_in` in `_MANAGED_MCP_SERVERS`, `src/kiro_crew/agent.py`), and it works
  only in a Bot's session (`member_request_scope`,
  `src/kiro_crew/dashboard/handlers/mediated_secrets.py`).
- The owner must first run `kirocrew secrets authorize NAME ORIGIN` in a
  terminal. It binds the secret to one exact `https` origin and one place in the
  request: `Authorization: Bearer`, or one named header with `--header`. The
  policy file is signed, so an agent cannot write it. The Secrets page shows the
  command; no page or card runs it.
- Every call needs its own approval. The server has no `autoApprove`, and the
  approval makes a single-use grant.
- Write methods only: `POST`, `PUT`, `PATCH`, `DELETE`. There is no `GET`.
- The response is never returned: no body, headers, status or length. The result
  is the same whether the request worked or not, so the agent cannot read data
  with it or confirm that a write landed.
- The body is JSON only. The host refuses a body over 256,000 bytes
  (`_MAX_REQUEST_BODY_BYTES`, `dispatch.py`). The tool's own check is looser: it
  lets through up to 1,048,576 bytes for the body, headers and query together
  (`MAX_REQUEST_PAYLOAD_BYTES`, `src/kiro_crew/mediated_request_capability.py`).
  A body between the two passes the tool and is refused on the host, and the
  agent cannot tell, because the result is the same either way.
- The timeout is 20 s by default and 60 s at most. At most 3 redirects are
  followed, each to the same origin.
- It takes the secret's name, not a `secret://` reference.

So a key saved by the card is usable today in a routed stdio MCP server and in a
hand-written channel entry, and for blind API writes after the owner authorizes
it in a terminal. It is not usable in a shell command, a remote server's header,
a registry-mode install, or an API read. In those cases the person picks Paste
as text, as today, and the card has cost one click. The card's hint (5.4) says
which case works before the person saves.

## 3. Goals

- A credential pasted into the composer can reach the vault in one click, and
  the message carries only the reference.
- The check costs nothing while typing: it runs on a paste event only.
- Before the person chooses, the value is in component state only: not in any
  composer store (`chatDrafts`, `chatPasteDrafts`, send recovery, prompt stash),
  not on the gateway, not with the model.
- A false positive costs one click and changes nothing else.
- No new setting.

## 4. Non-goals

- Server-side blocking or redaction of a person's message. The "kept as typed"
  rule from rfc-redaction-explain-and-reveal stays.
- Credentials typed by hand, dictated, or attached as a file.
- Pastes over 1 MiB: they are not checked (5.1).
- Messaging channels (Slack, Feishu and others). Their composers are not ours.
- Resolving `secret://` inside chat text. The agent gets a name it can put in a
  routed MCP server's env or a channel entry; it never gets the value.
- Generic entropy detection. Only fixed-prefix shapes are matched.

## 5. Design

### 5.1 When the detector runs

In both paste handlers, after `cleaned` is computed (and, in the textarea handler,
after the keyboard-repaste drop, `isKeyboardRepaste`), before the fence, chip and insert branches. Only on a
paste event, never per keystroke, never on draft restore. One pass of a fixed
regex list. A paste over 1 MiB is not checked; that limit is stated in the
non-goals so it is not a silent gap.

[#56787](https://github.com/kirodotdev/KiroCrew/pull/56787) (open at the time
of writing) adds link handling to the same two handlers: after the fence
decision, `keepPastedLinksInDraft` rewrites the cleaned text with the link URLs
from the clipboard's `text/html` copy. The order is the key check first, then
link handling. The reason: the check has to see the paste before any step
rewrites or inserts it, and link handling has to work on the text the person
chose (with references, or as pasted). It follows that:

- The handler keeps the `text/html` copy with the held paste, because clipboard
  data cannot be read once the paste event has returned.
- Link handling can write a URL that is only in the HTML copy, which the key
  check has not seen. Each URL it would write goes through the same detector,
  and a link whose URL matches is left as plain text.

A link whose text held a saved value no longer matches the HTML copy and stays
plain text, by #56787's own rule for a link text it cannot find. Whichever of
the two changes lands second puts the calls in this order and adds the test for
the URL check. Phase 3 (Phase 4 for the Lexical handler) holds the `text/html`
copy in either case: if #56787 is
on main, Phase 3 also moves the check in front of `keepPastedLinksInDraft` and
adds the URL check; if it is not, #56787 reads the held copy after the card's
answer and adds the URL check itself.

The raw-paste chord (Cmd/Ctrl+Shift+V) does not skip the check. It means "no
formatting", not "no safety prompt", and the card has its own "Paste as text".

The check is a hook option (`detectSecrets`), on for the chat page composers and
off for `ChatEmbed.tsx` until phase 4, because an app token gets 403
`owner_only` from every `/api/secrets` route.

### 5.2 What it matches

| Group | Shapes | Python source today |
|---|---|---|
| Vendor keys | `sk-ant-`, `sk-proj-`, `sk-` (20+), `github_pat_`, `glpat-`, `npm_`, `pypi-` | `VENDOR_TOKEN_PATTERNS` |
| GitHub tokens | `gh[opsur]_` + 30-255 | `redaction_patterns.py` alternation |
| Slack tokens | `xox[bpas]-` + 10 | `redaction_patterns.py` alternation |
| Private keys | a full `-----BEGIN ... PRIVATE KEY-----` block | `redaction_patterns.py` alternation (`pem_scan`) |
| AWS | a 40-char secret only when it follows `aws_secret_access_key` | the labelled `aws_secret_access_key` rule |

The browser uses the Python spellings, not the looser ones in `shareSupport.ts`.
Phase 1 first moves the GitHub, Slack and PEM regexes out of the alternation into
named constants in `credential_patterns.py`, with no change in what they match.
A parity test then reads those constants and fails when the TypeScript table
lacks a group or spells it differently.

An `AKIA`/`ASIA` key id alone is not matched: it is the searchable half of a key,
not the secret. When it sits next to a matched AWS secret, the secret is stored and
the id stays as text, so the message still says which key is meant. JWTs and
`Bearer` headers are left out of phase 1: a JWT pasted to debug it is a common,
legitimate paste.

Example values never match. The browser list is derived from `EXAMPLE_WORDS`
(`security/redaction_structured/checks.py`) with the same parity test, plus the
`EXAMPLE` suffix check the AWS rule already applies, so docs and fixtures pasted
for help do not prompt.

`shareSupport.ts` imports the shared credential groups and keeps its own `Bearer`,
`local_path` and `internal_url` entries, so the share warning loses nothing.

### 5.3 What the person sees

When the paste holds one or more matches, the handler calls `preventDefault()`,
records the target range, and inserts nothing yet. While the card is open the
composer is read-only and Send is disabled, so the person cannot type over the
range or send a message that is missing the paste. A card opens above the
composer:

| Element | Content |
|---|---|
| Title | "This looks like a key" |
| One row per distinct value | Kind ("Anthropic API key", or the PEM key type from its BEGIN line), the last 4 characters, a name field, and a Skip toggle |
| Name field | Prefilled from the kind, for example `anthropic-api-key` |
| Save to vault | Stores every row not skipped, then inserts the paste with those values replaced by references |
| Paste as text | Inserts the paste as it would be today |
| Escape / close | Drops the paste and inserts nothing; pasting by default would let the value through by inaction |

The same value matched twice is one row and one entry. Text around the matches is
kept as pasted. After the card is answered, the substituted text (or the original,
for Paste as text) enters the normal fence, chip and insert steps at the recorded
range, and the caret or Lexical selection is restored there.

Save is shown only when the card's `GET /api/secrets` (also used to show which
names are taken) succeeds. While it is pending, Save is disabled. On a 403 the
card follows `useSecretsOwnerOnly`:

| Viewer | Card |
|---|---|
| Owner, local dashboard | Full card |
| Teammate (`useViewerIsNotOwner`) | No Save. Says the key would be readable by others in this chat; offers Paste as text or close |
| Owner over the relay (`relay_local_credential`) | Same as teammate, with the relay reason |
| List read fails for another reason | Same as teammate, with the error |

### 5.4 The vault write and what is sent instead

`POST /api/secrets` gets one new optional body flag, `free_name: true`. With it the
handler stores through `add_item_under_free_name` with `reserved_name_check`, so
the write never overwrites and the free name is picked inside the store lock. The
response is the same shape and carries the name actually used and its revision.
`add_item_under_free_name` returns only the name today, so phase 2 adds a variant
that also returns the revision Undo needs. `reserved_name_check` makes the
free-name write skip a reserved name rather than refuse it, so the handler keeps
its existing checks on the requested name before that write; they are what return
`invalid_name` and the `managed_by_*` 409s below.
Without the flag the route behaves as today. The card always sends the flag, so a
race, or a name the person edited to one that exists, gives `anthropic-api-key (2)`
rather than replacing an entry.

Errors map by `code`: `invalid_name` and the `managed_by_*` 409s show on that row's
name field; `vault_write_failed` and `vault_folder_symlinked` show on the card, and
nothing is inserted.

The inserted text is the paste with each saved value replaced by the reference in
backticks, so a name with a space stays one token:

```text
Use this key for the server: `secret://anthropic-api-key`
```

The agent can put that reference in the env of an MCP server routed through the
MCP gateway, where `resolve_secret_uris` resolves it at launch, or in a channel
entry. A hint under the card says so, reusing the wording of
`unresolved_reference_remedy`: the server must be routed and its launch approved,
under MCP registry mode no reference is resolved for the person's own servers, and
a tool that needs the literal key in a shell command will not get it. Section
2.3 lists each case and is the source for the hint's text.

### 5.5 False positives and undo

| Case | Result |
|---|---|
| Not a key (a hash, a sample) | Paste as text, or Skip on that row: one click |
| Saved by mistake, message not sent | A toast with Undo deletes each entry with `DELETE /api/secrets/{name}?if_revision=<revision>` and reopens the card with the value held, not inserted |
| Undo answered 409 `changed` | The entry is kept; the toast says it changed since it was saved |
| Message already sent | No Undo; the toast becomes a link to Settings -> Secrets |
| The same value pasted again in this tab | No second card after Paste as text; the choice is remembered for that value until the tab closes, kept as a hash |

### 5.6 Composers not covered

The app embed (`ChatEmbed.tsx`, behind `detectSecrets`), the queued-message edit
box in `QueueStack.tsx`, and other textareas let a paste through unchecked until
phase 4.

### 5.7 The `secret.save` card

An agent can already ask for a secret by name with a `secret.save` card (2.1).
The paste card is still needed because the two start from different ends:

- `secret.save` exists only when an agent proposes it. Nothing raises it when a
  person pastes a key that nobody asked for, or pastes it into the composer
  after the agent asked for it in plain words.
- `secret.save` gives the person a safe field. It does not stop the same key
  from going into the composer next to it, and the composer is where the key is
  stored, sent to the model and shared.

Both end in the same vault write. They share that write, its undo, and the
icon, label and wording. They do not share a component or a gateway record:

| Part | Shared |
|---|---|
| Vault write | Yes: `POST /api/secrets`. The paste card adds `free_name`; `secret.save` keeps the exact name the agent asked for. |
| Undo | Yes: `DELETE /api/secrets/{name}?if_revision=`, which `build_undo` (`src/kiro_crew/change_card_catalog.py`) already plans for `secret.save`. |
| Icon, label and wording | Yes: the paste card uses the `secret.save` icon and kind label (`website/src/cards/cardRegistry.ts`) and the same words for a stored secret, so a person reads both as "store this secret". |
| Card frame | No: `ChangeCard` (`website/src/cards/ChangeCard.tsx`) takes a gateway `Card` record and its `store` (`ChangeCardProps`), and the paste card has no such record. The paste card is its own small component; no frame is split out of `ChangeCard`. |
| Value row | No: `secret.save` has a password field to type into. The paste card already holds the value and shows its kind and last 4 characters, one row per value. |
| Gateway record | No, for the reasons below. |

So the answer to "can both share one card" is: the same write, the same undo
and the same icon, label and wording, but two components and no shared gateway
card. A `secret.save` card is a record the gateway makes and stores. It is shown in
every tab that has the chat open and in the owner's channel thread
(`card_raised`, `src/kiro_crew/dashboard/change_card_channel.py`), and it takes
one name. Raising that record for a paste would:

1. send a request and leave a record for every false positive, where section 3
   says a false positive changes nothing else;
2. show a card with an empty field in the other tabs and in the channel, which
   do not hold the paste;
3. need one card per value in the paste;
4. have no place for Skip and Paste as text, or for holding the composer
   read-only at the paste range.

## 6. Migration plan

| Phase | Scope | Exit criteria |
|---|---|---|
| 1 | Named constants in `credential_patterns.py` for the GitHub, Slack and PEM regexes (no behaviour change); the TypeScript table; parity tests for shapes and example words; `shareSupport.ts` on the shared groups | Redaction tests unchanged; parity tests pass; unit tests per group; `scanSensitive` returns the same kinds as before for its existing cases |
| 2 | `free_name` flag on `POST /api/secrets`; a free-name write that also returns the revision | Tests: never overwrites; reserved names skipped; a requested managed name still answers its 409; returns name and revision; owner-only unchanged; the value never in a response or log (planted synthetic key) |
| 3 | Card and save in the textarea composer (`pasteEditor.ts`) | Tests: no `onChange` and no write to any composer store before an answer; Save inserts references at the recorded range; Paste as text inserts the original through the fence and chip steps; Skip per row; read-only while open; teammate and relay views have no Save; `ChatEmbed` unchanged; the `text/html` copy is held with the paste and reaches the steps after the answer; when link handling (#56787) is on main, it runs after the answer and a link whose URL matches the detector stays plain text |
| 4 | Lexical composer, then the app embed and `QueueStack` | The phase-3 tests run against each |

Each phase is one PR under about 300 lines.

Phases 2 to 4 rest on section 2.3, which answers open question 6. Phase 2 changes
`POST /api/secrets`, and that change is worth making only for the cases where
2.3 says the stored key can be used. The table is part of what a maintainer
accepts with this RFC, so Phase 2 starts with the question settled. If a
resolver changes before Phase 2, the PR for Phase 2 updates the table first.

## 7. Backward compatibility

A paste with no match behaves exactly as today. `POST /api/secrets` without the
new flag behaves as today. The vault format and `secret://` resolution do not
change. Existing transcripts are not touched.

## 8. Security considerations

- The detector is client-side and advisory. It narrows the common case; it does
  not claim that no credential can reach a transcript.
- Credential redaction is off by default (2.1), so nothing later masks a key
  the detector misses in the owner's view or the model input.
- The value goes to the gateway only on Save (to the vault, owner-only) or on
  Paste as text (as today).
- The held value is never written to `localStorage`, logs, telemetry or any
  composer store. The remembered "not a key" set holds a hash only.
- The card shows only the kind and the last 4 characters.
- The card's write can never overwrite an existing entry, and Undo deletes only
  the revision it wrote.
- A vault entry saved here is a normal entry: it shows in Settings -> Secrets and
  can be rotated or deleted there.

## 9. Alternatives considered

1. **Redact a person's message on the server.** Rejected: it breaks the "kept as
   typed" rule, and the value has already left the browser.
2. **Detect per keystroke.** Rejected: cost on every key, and a typed key is rare.
3. **Warn only (no vault save).** Rejected: the person still has to leave the
   chat, which is why the key was pasted in the first place.
4. **Entropy-based detection.** Rejected for now: too many false positives on
   hashes, ids and base64 in technical chat; a prompt that cries wolf gets ignored.
5. **Pick a free name in the browser and keep `POST /api/secrets` as is.**
   Rejected: the read and the write race, and an edited name could overwrite an
   entry that Undo could not bring back.
6. **A setting to turn it off.** Not added: Paste as text is one click, and the
   per-tab memory stops repeats. Revisit if review asks.
7. **Rely on the `secret.save` card alone.** Rejected as the only path: it
   exists only when an agent proposes it, and it does not stop a key pasted into
   the composer (5.7). It stays the right path when the agent asks first.
8. **Raise a `secret.save` card from the paste, so there is one gateway card.**
   Rejected: a gateway record for every false positive, an empty card on other
   tabs and in the channel, one card per value, and no place for Skip or Paste
   as text (5.7). The two cards share the write, the undo, and the icon, label
   and wording instead.

## 10. Open questions

1. Should close (Escape) drop the paste, as proposed, or paste as text?
2. Should the gateway also warn the owner, once, when a person's own message
   matches a credential after send (a backstop for composers this does not cover)?
3. Should `free_name` use the vault's `base (2)` names, as proposed, or a
   space-free `base-2` that reads better in a reference?
4. Should Save offer typed items (`login` with a user name) when the paste looks
   like `user:password`?
5. Should a reference inserted this way show as a chip in the sent message, so
   readers see it is a vault reference and not a broken key?
6. Answered in section 2.3, before Phase 2: where `secret://NAME` works today
   and where it does not. What stays unknown is how often people paste a key for
   a case where it does not work. Nothing is logged or sent to find out.
7. When a `secret.save` card is pending in the chat and the person pastes a key
   into the composer instead of the card, should the paste card offer to fill
   that card (its name, its Apply) instead of saving a second entry?
