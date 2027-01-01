---
title: Computer Use -- screenshots the model can see, when the call asks for one
summary: "Accepted 2026-12-18 by maintainer bolichen97 in [the approving review of #24210](https://github.com/kirodotdev/KiroCrew/pull/24210#pullrequestreview-6416691213): yes to 10.1, with item 3 answered no, recorded in [this decision entry](../decisions/2026-12-18-computer-use-get-state-returns-its-screenshot-image-only-when-asked-inline.md). Nothing built. Verified at `68b1410817`: the browser `screenshot` op already returns an image when a call passes `inline: true` (`mcp_tools/browser.py`, through `validation.TextWithImage`), under the 2026-11-23 decision that says no other tool returns one, while every Computer Use reply is text with the screenshot only as a spooled path (`render._render_image_note`). A recorded probe shows kiro-cli 2.34.0's v3 engine (KAS) passes a real screenshot to the model as an MCP tool-result image block; the v2 engine does not. Extends that decision to `computer_get_state`: an optional `inline` argument returns the in-memory screenshot as a `TextWithImage` only when the transport attested the calling session on macOS, its live runtime runs a harness in `ACP_BACKENDS_TOOL_RESULT_IMAGES` (starting with KAS) and advertised image support, the capture floors pass and governance permits a file read of the spooled JPEG for the agent and app the gate used for the call, with no new setting. Section 10.1 was the one decision it asked for; other harnesses, other platforms, truncated trees and a per-session image cap are left out of that sign-off. A draft prototype of an earlier revision is [#24316](https://github.com/kirodotdev/KiroCrew/pull/24316). Batched actions (`computer_batch`), proposed in earlier revisions, were taken out and are to return as their own RFC. Tracks [#24212](https://github.com/kirodotdev/KiroCrew/issues/24212)."
status: accepted
author: inariku, with Kiro Crew
created: 2026-10-26
last-audited: 2026-11-30
audited-at: 68b141081799d3831b563c776b58cb029e3c3d21
doc-pr: 24210
implementation-prs: [24316]
tracking-issues: [24212]
supersedes: []
superseded-by: []
---

# RFC: Computer Use -- screenshots the model can see, when the call asks for one

- Status: `accepted` 2026-12-18 by maintainer bolichen97 in
  [the approving review of #24210](https://github.com/kirodotdev/KiroCrew/pull/24210#pullrequestreview-6416691213):
  yes to 10.1, with item 3 answered no, recorded in
  [this decision entry](../decisions/2026-12-18-computer-use-get-state-returns-its-screenshot-image-only-when-asked-inline.md).
  Nothing is built; #24316 is a draft prototype (section 6). Measured at main
  `68b1410817`, and the screenshot facts (2.1, 5.2, 5.3, 8) at `e7ad049701`, after
  #51917 and #53569. Symbols are cited by name; [a comment on this RFC's pull
  request](https://github.com/kirodotdev/KiroCrew/pull/24210#issuecomment-7831864016) gives their `file:line` at `f40f637b09` and `e7ad049701`. A
  path with no top directory is under `src/kiro_crew/`.
- Builds on the decision
  [a browser screenshot returns its image only when asked inline](../decisions/2026-11-23-a-browser-screenshot-returns-its-image-only-when-asked-inline.md)
  (bolichen97, 2026-11-23), which says "No other tool returns an image". Accepting
  this document needs a superseding entry written by or quoting a maintainer (10.1).
- Related: [`rfc-jev-task-executor`](rfc-jev-task-executor.md) (no longer a
  prerequisite), [`rfc-remote-computer-use`](rfc-remote-computer-use.md) (same bytes on
  its wire), window targeting in [#24203](https://github.com/kirodotdev/KiroCrew/pull/24203).

## 1. Summary

Computer Use returns a text tree and at most a JPEG path the model must read with a
second tool call; the browser `screenshot` op returns its image through
`validation.TextWithImage` when asked with `inline: true`
([#41699](https://github.com/kirodotdev/KiroCrew/pull/41699)). This document gives
`computer_get_state` the same `inline`, attached only under 5.3's conditions: an attested
macOS session on a measured harness (KAS to start) with image support, and governance
permitting a read of the spooled file for the gate's agent and app. Without `inline` the
reply is unchanged, and no key, scope or default is added. The decision asked is 10.1.

## 2. Motivation

### 2.1 Current state

- **Text only.** Only `validation.build_tool_response` unpacks a `TextWithImage` into an
  image block, and the browser op is its one producer. Computer Use is text at
  `computer_use.tools.dispatch_tool`, `api_computer_use_invoke` (`{"text": text}`) and
  the shim's `mcp_computer._call_tool_inner` (`computer-use.md`, "Result shape").
- **The screenshot is a path** under `<tmp>/kirocrew-computer-shots`
  (`service._shot_dir`). On macOS and Windows a frame holds at most
  `SCREENSHOT_PIXEL_BUDGET` (1,150,000) pixels, 1280 px on the long edge by default
  (`capture_macos.budget_long_edge`). The note (`types.SCREENSHOT_NOTE`) prints the
  frame's scale for coordinates, and the instructions say to open the path: one more
  call per look where the outline is thin (Electron stubs, canvases), if it works (2.2).
- **Capture is the caller's choice**: the `screenshot` argument, defaulting to
  `computer_use.attach_screenshot`. Only the keystone `desktop_agent_screenshots` leaf
  stops it: unless it is `true`, `gate.permitted_observation_channels` withholds the
  screenshot from a desktop agent caller (#53569); while a desktop turn is live, any key
  the Unix-socket peer check did not attest counts as one.
- **A truncated tree is never photographed** (`floors.screenshot_withheld_reason`), and
  a node-budget cut looks the same as an early stop of the secure scan.

### 2.2 What the model can read today

On 2026-11-20 the file-read tool read a spooled JPEG as an image on macOS with KAS and
Kiro Crew's sandbox off, and at the file level in each sandbox mode (`strict` still
refused `~/.ssh`). With confinement delegated to kiro-cli it is unknown (kiro-cli's
profile is not in this repository, and the file is written after the session starts);
Windows was not run. `security.md` records the readable directory as a residual.

### 2.3 Probe: which harnesses pass a tool-result image to the model

On kiro-cli 2.34.0 on macOS, an MCP tool returning only a PNG of six random capitals
was read exactly by two runs on that date's default engine (most likely v2, not
recorded) and one on v3 (2026-10-26). A real Preview screenshot of a white shape on a
random colour, returned by an earlier revision of
[#24316](https://github.com/kirodotdev/KiroCrew/pull/24316) with the answer absent from
the text, split them: v3 (KAS) named colour and shape every time (run count not
recorded), and v2 (Kiro) never named both in nine runs across JPEG and PNG, 480 to 1280
px. So admitting a harness takes a real screenshot. No run used Kiro Crew's own launch.

OpenAI's Codex returns the tree and the screenshot as an image per observation
([use-case page](https://developers.openai.com/codex/use-cases/use-your-computer-with-codex)).

## 3. Goals

- G1. A call that asks gets the image with the tree in one reply, on a measured harness
  and platform. G2. Any other call gets today's reply, with a warning line naming the
  reason if it asked. G3. The browser op's `inline` and `imaging.py`'s caps, never
  re-encoding. G4. Pixels leave only when 5.3 holds. G5. No floor moves. G6. No keystone
  key, `config.json` key, `computer_use.*` scope, capability row or changed default.

## 4. Non-goals

- Several actions in one call (`computer_batch`): its own RFC once call counts are
  measured. Model-written code ([OpenAI's guide](https://developers.openai.com/api/docs/guides/tools-computer-use),
  [openai/codex#42454](https://github.com/openai/codex/issues/42454)) would run in the
  gateway process that holds desktop access, past the per-call chokepoint and audit.
- Photographing a truncated tree ([#31198](https://github.com/kirodotdev/KiroCrew/issues/31198)
  stays open); an image the call did not ask for or from a mutating tool; browser tab
  control (`rfc-jev-task-executor` 3.6); the Jev executor's "no pixels to Jev" rule;
  multi-display selection; and what 10.2 lists.

## 5. Design

### 5.1 The request

`computer_get_state` gains `inline`, a boolean whose `false` equals omission, in the
`TOOL_GET_STATE` schema and the advertised one. It is advertised on every harness, since
one tool list is shared, and its description says to ask only when the pixels are
needed. `inline: true` captures as `screenshot: true` does; with `screenshot: false` it
is refused as contradictory. Without it the reply is today's byte for byte, which the
existing "no image block" and "a path, not bytes" tests keep pinning.

### 5.2 How the image travels

- **Built last.** `computer_use.tools._dispatch` renders today's text, decides (5.3) and
  returns `TextWithImage(text, (base64, mime))`, last, since a later string operation
  drops the image.
- **From memory, as captured.** The image is `Snapshot.image_jpeg`, sent byte for byte so
  the note's scale stays true. Capture keeps it within the pixel budget (2.1); a frame
  over `MAX_IMAGE_EDGE_PX` (2000) or `MAX_IMAGE_B64_BYTES` (5 MiB) is left out with a
  warning line. The spool file is never read back, since the agent can write to it.
- **One wire change.** `api_computer_use_invoke` adds `"image": {"data", "mimeType"}`
  beside `"text"`, and `_call_tool_inner` rebuilds the `TextWithImage` from a well-formed
  member (`image/jpeg` or `image/png`), else returns the text.
- **Nothing else changes**: `build_tool_response`, the `Error:` outcome, text-only
  results, mutating tools (`want_image=False`), and the text, which still names the path.
  A brokered server's relay applies the budget again (`mcp_gateway/image_budget.py`).

### 5.3 When the image is attached

All of these must hold. Otherwise the reply is today's `screenshot: true` text plus
``Warning: `inline` left out: <reason>``, the browser op's wording.

1. The call set `inline: true`.
2. Image bytes survive the capture floors (no secure field, no truncated tree) and
   `gate.permitted_observation_channels` (2.1).
3. **The transport attested the session**: the declared `X-Session-Key` equals the
   body's key, and `member_memory_auth.session_key_is_attested` holds by the Unix-socket
   peer check (`peer_verified`) or by an `X-Session-Token` the shim sends with a declared
   key, so pooled MCP backends, warm-pool runtimes and cron scripts qualify. An
   `unresolved:` placeholder or neither proof gives no image; main's route refuses a
   header unlike the body (403 `session_key_mismatch`). A token-only key is unattested
   to the desktop agent, so condition 2 withholds its image while a desktop turn is live.
   The handler runs the check off the event loop, since its token branch reads a file.
4. **A measured platform and harness**: the host is macOS (else `platform`), and the
   session manager holds a live runtime for the key whose `acp_backend` is in
   `ACP_BACKENDS_TOOL_RESULT_IMAGES` (5.5), else `harness` (as for a shared `spawn_run`
   subagent, which runs on its parent's provider and is never registered).
5. **The agent accepts images**: the runtime's `supports_image_prompt`
   (`promptCapabilities.image` at `initialize`) is true, and false before the handshake.
6. **Governance permits reading the spooled file, for the gate's identity**:
   `gate_decision` permits `Reading <spool path>` (a `filesystem.read`) under the ceiling
   and the profile `resolve_active_scope` gives for the key and the agent and app the
   PreToolUse gate used for this call, so a Bot's turn is judged under its member alias.
   A missing identity record, an unspooled capture or an evaluation error gives no image;
   an empty agent or app in a record (a cron job has no app) is a value.
7. The bytes fit the budgets unchanged (5.2).

**Inputs** come from the gateway, never from the invoke body (the shim sends `agent` and
`app` empty).

- Harness and image support: the live runtime, never `agent.acp_backend` or the spec;
  a caller that passes no facts (the CLI's `call`, the async `tools.dispatch`) gets none.
- Agent and app: what the surface passed to the gate this turn (`slot.agent` and
  `slot._app` in a chat, `info.agent` and `info.app` in a subagent, `cap.gate_agent` in
  a cron job), never `sessions.get_agent` (cron takes `cap.gate_agent` before a
  crewmate's worker swap) or `effective_request_app`. Phase 1 adds a gateway-side record
  per gate call, telling an absent record from an empty field, written only by the
  dashboard chat; every other caller of `hooks.on_tool_call` (subagents, whose persisted
  fields are not the record, Slack, Telegram, messaging, webhooks, the task runner and
  planner, the CLI chat, `permission_floor`, the auto-improvement runner) gets
  `governance` until it writes one.
- Ceiling and profile: the platform context's ceiling, as the PreToolUse gate reads it.
  `resolve_active_scope` gives deny-all to any key while the store is unloaded and to an
  unbound sentinel key (`_bg`, `_hb`, `_consolidate`) on an unattended surface, and no
  profile to a real key with none bound (a cron job, a subagent): the ceiling decides.

**Why beyond the browser path** (1 and 7 are its own, 2 is Computer Use's floor):

- 3: conditions 4 to 6 are facts about one session, and the body does not prove which.
- 4: v2 did not read a real screenshot (2.3), and a dropped image leaves the next click
  resting on a picture the model never saw. Every probe ran on macOS, and native Windows
  has no `AF_UNIX`, so condition 3 would rest there on the unchecked token path.
- 5: an image the model cannot process fails every later turn until a new conversation
  (`_RE_IMAGE_FORMAT_UNSUPPORTED`); the flag covers prompt images, not tool results.
- 6: today these pixels reach the model only through a governed file read, and a policy
  that confines reads keeps that effect; a Computer Use screenshot shows another app's
  window, such as mail. The read's approval is not asked again, since the call is
  approved (5.4). The identity is the gate's because `resolve_active_scope` checks app
  and agent binds before the surface's, so another identity can fall to a looser profile.

**Audit and placement.** `_audit_allowed` records `inline=attached` or
`inline=withheld:<reason>` (`floor`, `session`, `platform`, `harness`, `image_support`,
`spool`, `governance`, `budget`) in place of the file read's record. The decision runs in
band in the executor (AGENTS.md), never at the fail-open `hooks` gate, so a
pre-authorized call cannot skip it.

### 5.4 How the call itself is approved

`inline` does not change approval. With the shipped spec every call reaches the
PreToolUse gate (no `allowedTools` entry, no `autoApprove`), and the read-only tier
does not approve it: kiro-cli stamps no `kind` and `_is_read_only_tool` rejects its
`mcp__kirocrew-computer__*` titles, KAS sends `"kind": "other"`, and Reads mode's
first-party list lacks it. A harness that sent
`read` or `fetch` would be auto-approved, so admitting one checks it sends neither.

| Surface and policy | A call with `inline: true` |
|---|---|
| Attended, Normal or Reads | Asks the person |
| Attended, Trust or YOLO | Approved by the mode |
| A gate that honours grants, with an operator grant (`auto_approve_tools`, "Always allow this tool") | Approved, unless `hooks.confirm_tools` names the tool |
| `AUTO_APPROVE`: a cron job with `approval_mode: auto`, a workflow step | Approved with no prompt once `permission_floor.refusal_for` (deny rules, governance) passes; asks on its card if the mode is withdrawn mid-turn |
| `HOOK_BASED`: a cron job without `approval_mode: auto` | The hook gate runs, else the job's card asks a person |
| `READ_ONLY` (the side chat) | Refused |
| Heartbeat | Refused, unless an edition pins the tool (`heartbeat_safe_tools`) |
| A user spec whose `allowedTools` names the tool, `@kirocrew-computer` or `*` | Approved before any hook; 5.3's conditions are the only check |
| Any surface | A governance `mcp` deny or the deny floor refuses it first |

**No person.** When an approver answers alone (also a `HOOK_BASED` card answered through
`hooks.auto_approve_sources`, `--approval yolo` or a trusted parent slot, a subagent
inheriting Trust, YOLO or `approval_mode: auto`, a taskrunner turn, an edition-pinned
heartbeat tool), the image attaches under the same conditions; section 8 lists where
that opens a path. Phase 1's probe says which of these can attach. A call the approver
holds goes to a person.

### 5.5 The harness set

`ACP_BACKENDS_TOOL_RESULT_IMAGES` is a positive set beside the other `ACP_BACKENDS_*`
sets, never inferred from another harness's absence. It starts as `{ACP_BACKEND_KAS}`,
provisional until phase 1's probe, whose verdict the phase 1 PR links here. The live
runtime's `acp_backend` decides, since it reflects spawn backends, crewmate pins and
member routes, and a Kiro CLI pick reports KAS only after kiro-cli accepted a v3 start; a
pick that kept v2 reports `ACP_BACKEND_KIRO` and gets no image.

## 6. Migration plan

The draft prototype [#24316](https://github.com/kirodotdev/KiroCrew/pull/24316) reads
the gate's identity from the chat slot, not a per-gate-call record; it merges only
after acceptance, reworked to follow this document.

0. **Decision entry**, written by or quoting a maintainer, superseding "No other tool
   returns an image" for `computer_get_state` with the 5.3 conditions, in its own pull
   request (`docs/decisions/README.md`, rules 3 and 4). Blocked on 10.1.
1. **Image on request** (5.1 to 5.5), one PR, blocked on step 0. Exit:
   - without `inline`, every harness gets main's reply; `screenshot: false` with
     `inline: true` is refused; `tools.dispatch` and the CLI's `call` return no image;
   - an attested session with image support that passes governance gets the path text
     and an image block of `Snapshot.image_jpeg` byte for byte, also when the spool file
     is replaced after capture, an `inline=attached` record and no base64 in the
     transcript;
   - both proofs of condition 3 attach: `peer_verified`, and without it a token that
     verifies to the declared key;
   - each of these gives no image, the warning line and an `inline=withheld:<reason>`
     record: an `unresolved:` key, neither proof, a token for another key without
     `peer_verified`, a host other than macOS, no live runtime (a shared `spawn_run`
     subagent), fake runtimes reporting `ACP_BACKEND_KIRO` and `ACP_BACKEND_CLAUDE`,
     `supports_image_prompt` false, a `filesystem.read` deny on the spool directory, an
     allow-mode read that does not cover it, an unspooled capture, a secure field, a
     truncated walk, a desktop agent caller with the leaf not `true`, and a frame over
     the pixel or inline budget;
   - an unbound sentinel key on an unattended surface gets deny-all and no image; given
     an identity record, a real cron key with no bound profile follows the host ceiling
     (attached with no policy, withheld under a ceiling deny on the spool directory);
   - a spool-read deny profile bound to an app (a chat's `slot._app`) or to an agent by
     task (a cron job's `cap.gate_agent`, for a Bot the member alias, or a subagent's
     `info.agent`) withholds for a call with that identity and, given a record, attaches
     for one without,
     whatever `sessions.get_agent` or the body says. A surface with no identity record
     withholds (`governance`), and an empty app in a record does not;
   - everything section 7 lists changes in the same PR.

   A real-machine probe through Kiro Crew's own KAS launch, on the relay route
   (`kiro-cli acp --agent-engine v3`) and the bundle route (`agent.kas_bundle`), names
   content shown only in a real window and shows a dashboard KAS session's call arriving
   attested with its live runtime and the gate's agent and app. It records, for one cron
   `approval_mode: auto` call and one subagent call, whether each attached or which
   condition failed, and whether KAS echoes an image in `rawOutput.imageBase64Urls`. Its
   verdict goes in the phase 1 PR, linked from 5.5. If either route fails for the
   dashboard session, the set ships empty and this document returns to the maintainers;
   a cron or subagent call that does not attach keeps today's text.

## 7. Backward compatibility

Compatible: without `inline` the reply is byte-identical on every harness, and nothing
in the keystone or `config.json` changes. Phase 1 also changes `computer-use.md` ("Result
shape", the spool paragraph) and `security.md` (the readable-directory residual) to the
5.3 rule and section 8's off switches; the gate's identity record for the dashboard chat;
the docstrings that say the transport cannot carry an image; the tool description, the
`COMPUTER` instructions and the skill (ask with `inline: true` only when the pixels are
needed, and keep the first-snapshot `screenshot` rule so the live view keeps its frame);
the invoke handler, the shim, and `scripts/check_harness_parity.py` for the new set.
`_SECURITY_KEYS`, `wire_envelopes.py` and `mcp_shared_dispatch.py` stay unchanged.

## 8. Security considerations

- **When pixels reach the provider.** Only when every condition in 5.3 holds; today,
  when the model reads the spooled file. Approval is unchanged (5.4).
- **What does not carry over from today's file read.** These stop the read but not the
  image. Where governance is the only control on a session's read, the image adds no
  path (condition 6 asks the same question). Wherever one of these is what stops it,
  the image opens a path, with no person in it when unattended, and a yes on 10.1
  accepts each:
  - the read's own approval, and a `hooks.confirm_tools` entry naming the file-read tool
    (naming `computer_get_state` there makes the image call ask despite a grant);
  - deny rules on the read's title or command (`hooks.auto_deny_tools`, the keystone
    `denied_commands.json` user patterns), which match tool calls, not pixels;
  - a governance `tools` deny of the file-read tool (condition 6 carries the path rule
    instead);
  - an agent spec with no file-read tool, which sees the window when it asks;
  - kiro-cli's own sandbox where Kiro Crew delegates confinement (2.2).
- **What an operator can turn off**, which phase 1 documents:
  - the feature, the only complete switch: the keystone opt-in or
    `capabilities.computer_use`;
  - the tool: a governance `mcp` deny of `@kirocrew-computer/computer_get_state`;
  - the image and the file-read tool, keeping the tree: a governance `filesystem.read`
    deny on `<tmp>/kirocrew-computer-shots/**` (a bare directory pattern matches no file
    in it). Matching is lexical, so spell the directory as the reply does, and on macOS
    deny both `/var/...` and `/private/var/...` (a read can use either, or a symlink).
    It misses a shell read (a `command` is judged under `commands` only, the read-only
    tier can approve `cat`, a copy escapes the rule, and the withheld reply names the
    path), which stays `security.md`'s accepted residual. Whether this rule may be
    documented as the way to keep pixels out while Computer Use stays on is 10.1 item 3;
  - capture itself: only the `desktop_agent_screenshots` leaf, for desktop agent
    callers (2.1); this document adds no switch.
- **No redaction.** An image cannot pass `policy.redact_result`, as the spooled file
  does not today; the secure-field floor keeps a password box out.
- **Retention.** The ring trim and `0o600` cover the spooled JPEG only. The harness
  resends an attached image every later turn until a compaction or a new conversation
  (its disk storage was not measured), and switches act only going forward, so an image
  already in history is resent after a governance or provider change. The transcript
  holds no base64 (the ACP parser skips an image beside text), but the opt-in frame
  recorder (`KIROCREW_ACP_RECORD_FRAMES`) writes frames redaction cannot scrub, and the
  probe checks KAS's `rawOutput.imageBase64Urls`.
- **Images build up.** The budget bounds one image, not a session's count; each is
  replayed every later turn (about 1,000 to 2,000 tokens) up to the provider's input
  limit. The per-call opt-in limits this; there is no per-session cap.
- **No new Computer Use row.** AGENTS.md allows one on/off row and forbids finer
  scopes, capability rows, approval ordinals and pointer permits. This design adds none:
  condition 6 asks the generic `filesystem.read` scope, and the harness set, like the
  other `ACP_BACKENDS_*` sets, states what a harness carries. 10.1 item 3 asks the same
  of the path rule.
- **Sensitive paths.** The keystone, `computer_use/gate.py`, `hooks.py` and
  `hook_runtime/` are untouched; the identity record is written at the surfaces.

## 9. Alternatives considered

- **The browser path's conditions alone**: read confinement would no longer keep desktop
  pixels out, and v2 did not read a real screenshot.
- **Require that a file read of the spooled path would run without a prompt**: the
  executor does not hold the facts for a call the harness never made (approval mode,
  `trust_reads`, deny waivers, `identity_trusted`), so the call is approved instead.
- **A keystone key, `inline_screenshots`, attaching every screenshot**: every capture is
  replayed, and the key is possibly a second Computer Use row. **No argument, attach on
  every member harness**: changes every KAS user's default, which the 2026-11-23
  decision rejected for the browser.
- **Reuse `attach_screenshot`** or **a new `screenshot` value** (a key's meaning or a
  `bool`'s type changes), **prompting a read of the path** (one more call per look),
  **base64 in text** (characters, not an image), **images on mutating tools** (each
  replayed every turn), **a per-session cap** (unmeasured; the browser has none).

## 10. Open questions

### 10.1 The decision asked

May `computer_get_state` return its screenshot as an image when the call sets
`inline: true`, under the conditions in 5.3? A yes means all of these:

1. The decision entry of section 6, step 0, supersedes the 2026-11-23 sentence "No
   other tool returns an image" for `computer_get_state`.
2. `ACP_BACKENDS_TOOL_RESULT_IMAGES` starts as `{ACP_BACKEND_KAS}`, and images attach
   on macOS only (condition 4).
3. The controls in section 8's "What does not carry over from today's file read" stop
   only the separate file read. The maintainer also answers: may a governance
   `filesystem.read` deny on the spool directory be documented as the way to keep pixels
   out while Computer Use stays on? It does not stop a shell read. On a no, phase 1
   documents it as stopping the image and the file-read tool, and names only turning
   Computer Use off as keeping pixels out.
4. Any approver that answers without a person (5.4) approves the call, and its session
   gets the image with no prompt; where a section 8 control stops its read, that is new.

The yes holds only if phase 1's probe shows a dashboard KAS session's call resolving
conditions 3 to 6 from real session facts, the gate's identity included; otherwise phase
1 attaches no images and the document returns to the maintainers (section 6).

Author's recommendation: yes to the question above; none on item 3's question.

**Answered** 2026-12-18 by maintainer bolichen97 in
[the approving review of #24210](https://github.com/kirodotdev/KiroCrew/pull/24210#pullrequestreview-6416691213):
yes to the question, with item 3 answered no.

1. Yes. The decision entry
   [`2026-12-18-computer-use-get-state-returns-its-screenshot-image-only-when-asked-inline`](../decisions/2026-12-18-computer-use-get-state-returns-its-screenshot-image-only-when-asked-inline.md)
   supersedes "No other tool returns an image" for `computer_get_state` only, under
   the 5.3 conditions.
2. Yes. `ACP_BACKENDS_TOOL_RESULT_IMAGES` starts as `{ACP_BACKEND_KAS}`, and images
   attach on macOS only; each other harness or platform is its own pull request with
   its own probe (10.2).
3. No. The governance `filesystem.read` deny on the spool directory is not documented
   as the way to keep pixels out while Computer Use stays on, because a shell read
   still reaches the file (section 8). Phase 1 documents that rule as stopping the
   image and the file-read tool, and names only turning Computer Use off (the keystone
   opt-in or `capabilities.computer_use`) as keeping pixels out. Condition 6 is a check
   that the image matches the file read, not a pixel boundary.
4. Yes. A call an approver answers without a person gets the image under the same
   conditions: that approved call already sends the window's text tree to the
   provider, so the image adds pixels to an observation the approver already allowed.

### 10.2 Not part of this sign-off

- **Other harnesses**, including Kiro on a later kiro-cli: each is its own pull request,
  reviewed by a maintainer, with a real-screenshot probe through Kiro Crew's own launch
  for it and evidence that it sends no `read` or `fetch` kind on a Computer Use call.
- **Other platforms**: native Windows, after a recorded probe shows its sessions arrive
  attested by the token alone and the harness passes the image, in its own pull request.
- **Truncated trees** (2.1), **a per-session image cap** (after phase 1 measures) and
  **batched actions**, each in its own RFC or pull request.
