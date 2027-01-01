---
title: Catch a pasted API key in the chat composer and keep it in the vault
summary: "Nothing built; it changes no code. Proposes a paste-only, in-browser check for fixed credential shapes that holds the value, offers to store it through `POST /api/secrets` with a new never-overwrite `free_name` flag, and sends `secret://NAME` instead; Paste as text keeps today's behaviour."
status: draft
author: CTTY, with Kiro Crew
created: 2026-12-22
last-audited: 2026-12-22
audited-at: c37c697eb1
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Catch a pasted API key in the chat composer

**Status:** draft. Nothing is built. Every symbol below was read at main
`c37c697eb1`. Acceptance is requested from a maintainer, in particular on the
questions in section 10. Where this document and the code differ, the code wins.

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
| Output redaction | `redact_credentials`, `src/kiro_crew/security/redaction.py` | Masks credentials in agent replies, logs and channels. It does not touch the person's own row. |
| Credential shapes | `VENDOR_TOKEN_PATTERNS` and `AWS_KEY_ID` in `src/kiro_crew/credential_patterns.py`; the GitHub, Slack and PEM regexes in the fixed alternation of `src/kiro_crew/security/redaction_patterns.py` | The Python side of what counts as a credential. |
| Vault write | `api_secrets_set`, `src/kiro_crew/dashboard/handlers/secrets.py` | Owner-only (`_owner_only`). Stores a plain secret or a typed item and returns `{ok, name, type, revision}`. Overwrites an entry of the same name. Refuses `#` in a name (400 `invalid_name`) and names owned by managed integrations (409, `_managed_name_owned`) or, for a non-local caller, by channels (409 `managed_by_channels`). |
| Free-name write | `SecretVault.add_item_under_free_name`, `src/kiro_crew/secrets/vault.py` | Stores a new item under `base`, else `base (2)`, `base (3)`, chosen inside the store lock; never overwrites. Returns the name used, not a revision. Its one caller is `save_login` in `browser_harness/vault_fill.py`, which `dashboard/handlers/browser_ask.py` reaches; not reachable from `POST /api/secrets`. |
| Vault delete | `api_secrets_delete`, same file | `DELETE /api/secrets/{name}?if_revision=` deletes only the entry that write stored, else 409 `changed`. |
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
4. visible to anyone the chat is shared with, and kept in backups.

The person usually pastes the key because the agent needs it to configure
something, most often an MCP server. The right home for that key already exists
(the vault, plus a `secret://` reference the gateway resolves), but getting there
means leaving the chat for Settings -> Secrets, picking a name, and coming back to
type the reference. Kiro Crew has every part except the detector and the prompt.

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
a tool that needs the literal key in a shell command will not get it.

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

## 6. Migration plan

| Phase | Scope | Exit criteria |
|---|---|---|
| 1 | Named constants in `credential_patterns.py` for the GitHub, Slack and PEM regexes (no behaviour change); the TypeScript table; parity tests for shapes and example words; `shareSupport.ts` on the shared groups | Redaction tests unchanged; parity tests pass; unit tests per group; `scanSensitive` returns the same kinds as before for its existing cases |
| 2 | `free_name` flag on `POST /api/secrets`; a free-name write that also returns the revision | Tests: never overwrites; reserved names skipped; a requested managed name still answers its 409; returns name and revision; owner-only unchanged; the value never in a response or log (planted synthetic key) |
| 3 | Card and save in the textarea composer (`pasteEditor.ts`) | Tests: no `onChange` and no write to any composer store before an answer; Save inserts references at the recorded range; Paste as text inserts the original through the fence and chip steps; Skip per row; read-only while open; teammate and relay views have no Save; `ChatEmbed` unchanged |
| 4 | Lexical composer, then the app embed and `QueueStack` | The phase-3 tests run against each |

Each phase is one PR under about 300 lines.

## 7. Backward compatibility

A paste with no match behaves exactly as today. `POST /api/secrets` without the
new flag behaves as today. The vault format and `secret://` resolution do not
change. Existing transcripts are not touched.

## 8. Security considerations

- The detector is client-side and advisory. It narrows the common case; it does
  not claim that no credential can reach a transcript.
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
6. How often does a pasted key end up somewhere that resolves `secret://`? Chat
   text, registry-mode servers and shell tools do not. Before phase 3, ask maintainers
   and early users where they paste keys, since the card only pays off where the
   reference works. Nothing is logged or sent for this.
