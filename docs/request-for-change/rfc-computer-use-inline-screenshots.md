---
title: Computer Use -- screenshots the model can see, when the call asks for one
status: draft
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

- Status: `draft`. Nothing here is on main; #24316 is a draft prototype (section 6).
  Measured against main `68b1410817` (`68b141081799d3831b563c776b58cb029e3c3d21`);
  appendix A gives the `file:line` of each symbol the prose cites, re-pinned at main
  `f40f637b09`. A path with no top directory is under `src/kiro_crew/`.
- Builds on the decision
  [a browser screenshot returns its image only when asked inline](../decisions/2026-11-23-a-browser-screenshot-returns-its-image-only-when-asked-inline.md)
  (bolichen97, 2026-11-23), which says "No other tool returns an image". Accepting
  this document needs a superseding entry written by or quoting a maintainer (10.1).
- History: proposed 2026-10-26 as `rfc-computer-use-vision-and-batch`. Its
  batched-actions part (`computer_batch`) was taken out on 2026-11-20 at the author's
  request (section 4), and on 2026-11-29 the design was rebuilt on main's
  `TextWithImage` and the browser op's `inline` argument.
- Related: [`rfc-jev-task-executor`](rfc-jev-task-executor.md) (`partial`, no longer
  a prerequisite, 5.2); [`rfc-remote-computer-use`](rfc-remote-computer-use.md)
  (draft), whose wire carries the same bytes; window targeting in
  [#24203](https://github.com/kirodotdev/KiroCrew/pull/24203) for
  [#18543](https://github.com/kirodotdev/KiroCrew/issues/18543), assumed, not
  required; the decision
  [a Kiro CLI choice runs on KAS](../decisions/2026-10-28-a-kiro-cli-choice-runs-on-kas.md)
  (5.5).

## 1. Summary

**The decision asked (section 10.1).** Extend the 2026-11-23 browser decision to
`computer_get_state`: a call that passes `inline: true` gets its screenshot back as an
image, within the same size budget, when 5.3's conditions hold: an attested session
on macOS whose live runtime runs a measured harness (only KAS to start) with image
support, and governance permitting a read of the spooled file for the agent and app
the gate used. A yes also accepts the superseding decision entry (10.1 item 1), the
section 8 controls that stop the separate file read but not the image (which opens a
path wherever one of them is what stops that read today), and the image with no
prompt where the approver answers without a person (5.4), such as a cron job with
`approval_mode: auto`. Other harnesses, other platforms, truncated trees and a
per-session image cap are left out (10.2).

The browser `screenshot` op already does this through `validation.TextWithImage`
([#41699](https://github.com/kirodotdev/KiroCrew/pull/41699)); Computer Use returns a
text tree and at most a JPEG path the model must read with a second tool call (2.2).
A call without `inline` keeps today's reply byte for byte, and no key, scope or
default is added.

## 2. Motivation

### 2.1 Current state

- **Text only, by Computer Use's own choice.** `TextWithImage` is a `str` subclass
  that only `validation.build_tool_response` (`validation_parts/wire_envelopes.py`)
  unpacks into an image block; the stdio exit every managed server shares
  (`mcp_shared_dispatch._run_stdio_dispatch_loop`, `_tool_response`) passes it
  through. The one producer is `_with_shot_image` in `mcp_tools/browser.py`.
  Computer Use is text at three links: `computer_use.tools.dispatch_tool` returns a
  `str`, `dashboard/handlers/computer_use.py` `api_computer_use_invoke` answers
  `{"text": text}`, and the shim's `mcp_computer._call_tool_inner` returns that
  member, as `computer-use.md` ("Result shape: text only, by construction") says.
- **The screenshot is a path.** `service._persist_image` writes the JPEG under
  `<tmp>/kirocrew-computer-shots` (`service._shot_dir`). The note
  `render._render_image_note` appends (`types.SCREENSHOT_NOTE`) ends "Read the file
  with the fs_read tool only if the tree is insufficient", and the tool description
  (`mcp_computer._tool_definitions`), the server instructions (`mcp_instructions.py`)
  and the `computer-use` skill say the same.
- **Capture is the caller's choice.** The call's `screenshot` argument decides, and
  `computer_use.attach_screenshot` is only its default (`TOOL_GET_STATE` in
  `validation_parts/computer_use_schemas.py`, and `service.snapshot_request`). No
  setting stops a screenshot a call asks for.
- **A truncated tree is never photographed.** `capture_snapshot_image`
  (`capture_macos.py`, `capture_windows.py`) returns no image when `snap.truncated
  or snap.depth_truncated` (`floors.screenshot_withheld_reason`). On macOS `snapshot_macos._walk` sets `truncated` at
  `max_tree_nodes` (default 1200, `DEFAULT_MAX_TREE_NODES`) and when the secure scan
  stops early (`MAX_TREE_NODES_LIMIT` 5000, `MAX_WALK_SECS`, a node with
  `MAX_CHILDREN_PER_NODE` 512 children), which a `Snapshot` cannot tell apart.
- **One recorded decision covers the browser only.** The 2026-11-23 entry makes the
  image opt-in per call within the inline-image budget, and changes only through a
  new entry (`docs/decisions/README.md`, rules 3 and 4).

### 2.2 What the model can read today

The model can see a screenshot by reading the spooled JPEG with its file-read tool.
Checked on 2026-11-20:

| Configuration | Reads the spooled JPEG? | How it was checked |
|---|---|---|
| macOS, KAS (`kiro-cli acp --agent-engine v3`), Kiro Crew's sandbox off | Yes, as an image | A KAS session's `read_file` of a synthetic 256x256 JPEG reached the model as an image |
| macOS, Kiro Crew's sandbox in `standard` (`auto`), `cc` and `strict` | Yes, at the file level | `sandbox_exec_argv`'s seatbelt profile (`sandbox_argv.py`), called directly, let a child read the JPEG in all three modes while `strict` refused `~/.ssh`; the masks (`sandbox_plan.py` `_mask_sources`) are relative to `$HOME` and the crew home |
| macOS, confinement delegated to kiro-cli (`agent_sdk/backends.py` `spawn_delegates_to_internal_sandbox`) | Unknown | Per `security.md`, kiro-cli refuses reads outside the workspace of files older than the session and allows files the session created; the gateway writes the screenshot after the session starts, so which rule applies is unknown (kiro-cli's profile is not in this repository) |
| Windows, any harness | Not run | Kiro Crew has no OS sandbox there, and the one a Kiro CLI (v2) session delegates to was not checked |

`docs/system-specs/modules/security.md` records the readable directory as an accepted
residual ("the screenshot directory stays agent-readable").

### 2.3 What this costs

The model drives a GUI from a text outline it cannot check against the pixels. Where
the outline is wrong or thin (Electron stubs, unlabeled buttons, canvases), seeing
the window costs a tool call, and works only where 2.2 says.

### 2.4 Probe: which harnesses pass a tool-result image to the model

The synthetic and real-screenshot runs used kiro-cli 2.34.0 on macOS; later releases
were not probed.

**Synthetic image, 2026-10-26.** A stdio MCP server's one tool returned only
`{"type": "image", "data": <base64 PNG>, "mimeType": "image/png"}`, a PNG of six
random capital letters found nowhere in text. `kiro-cli chat --no-interactive
--agent <probe> --trust-tools=<the tool>`, with an agent loading only that server,
was asked for the word on the image, or NONE. Two runs without `--agent-engine`
(`LWZIVA`, `BKGISO`; that date's default engine, most likely v2, not recorded) and
one with `--agent-engine v3`, KAS's engine (`JNWMMK`), all answered exactly.

**Real screenshot, on an earlier revision of the prototype
[#24316](https://github.com/kirodotdev/KiroCrew/pull/24316).** Preview showed a white
circle, triangle or square on a random colour. The branch's dispatcher fitted the
capture into a text-plus-image frame, the answer absent from the text, which a
stdio MCP server returned to `kiro-cli chat --agent-engine <v2|v3>` (not Kiro Crew's
KAS launch or the shim's HTTP hop). v3 (KAS) named colour and shape every time (run
count not recorded) and answered `NONE` with no image. v2 (Kiro) never named both in
nine runs, across JPEG and PNG, 480 to 1280 px, with and without the text block. So
admitting a harness takes a real screenshot, not a text-free PNG.

The 2026-11-20 file read is in 2.2. No harness outside kiro-cli has been probed.
Kiro Crew's ACP parser skips an image block beside the text
(`acp/_dispatch_parts/tool_result_events.py` `_mcp_content_text`), so the transcript
holds no base64.

### 2.5 Comparison with Codex

OpenAI's Codex ships Computer Use for the same job
([use-case page](https://developers.openai.com/codex/use-cases/use-your-computer-with-codex)),
and third-party analyses of its plugin
([codex-computer-use-cli](https://github.com/paralym/codex-computer-use-cli),
[opencode-codex-computer-use](https://github.com/malhashemi/opencode-codex-computer-use))
report that an observation returns the tree and the screenshot as an image. This
document closes that gap on measured harnesses and platforms (5.3).

## 3. Goals

- G1. A call that asks gets the image with the tree in one reply, on a measured
  harness and platform.
- G2. A call that does not ask gets today's reply. One that asks where a condition
  fails gets today's `screenshot: true` text plus a warning line naming the reason.
- G3. The browser op's shape: the `inline` argument and the budget in `imaging.py`
  (`MAX_IMAGE_EDGE_PX`, `MAX_IMAGE_B64_BYTES`).
- G4. Pixels leave only when every condition in 5.3 holds, and none leave where one
  cannot be established.
- G5. No floor moves: secure-field windows and truncated trees are still never
  photographed.
- G6. No keystone key, `config.json` key, `computer_use.*` scope, capability row or
  changed default.

## 4. Non-goals

- Several actions in one call (`computer_batch`), which returns as its own RFC once
  this one is decided and call counts on a fixed task set are measured. Model-written
  code ([OpenAI's guide](https://developers.openai.com/api/docs/guides/tools-computer-use);
  Codex's `cua_repl`, [openai/codex#42454](https://github.com/openai/codex/issues/42454))
  would run inside the gateway process that holds desktop access, past the per-call
  chokepoint and audit.
- Photographing a truncated tree. A Chrome or Electron window at the default
  `max_tree_nodes` still gets no image, so the Chrome case in
  [#31198](https://github.com/kirodotdev/KiroCrew/issues/31198) stays open; that
  rule change is its own RFC.
- An image the call did not ask for (section 9), or one from a mutating tool.
- A harness other than KAS, a platform other than macOS, and a per-session image
  cap (sections 8 and 10.2).
- Browser tab control, gated on its own driver design (`rfc-jev-task-executor`
  section 3.6) and requested in
  [#23095](https://github.com/kirodotdev/KiroCrew/issues/23095) and
  [#10974](https://github.com/kirodotdev/KiroCrew/issues/10974).
- The Jev executor, its consent model and its "no pixels to Jev" rule, which
  concerns the Jev loop.
- Multi-display selection.

## 5. Design

### 5.1 The request: `inline` on `computer_get_state`

- `computer_get_state` gains `inline`, a boolean with no default (absent means
  `false`): `FieldSpec("inline", bool)` in `TOOL_GET_STATE` and in the advertised
  `inputSchema` (`mcp_computer._tool_definitions`), kept in step by
  `test_advertised_schema_matches_the_validated_fields` in
  `test/test_mcp_computer.py`. The name is the browser op's, and no Computer Use
  field has it at `68b1410817`.
- `inline: true` captures as `screenshot: true` does. With `screenshot: false` it is
  refused as contradictory, as `computer_click` refuses an index with coordinates.
- Absent or `false`, the reply is today's byte for byte, which
  `test_no_result_ever_carries_an_image_content_block` and
  `test_get_state_relays_a_path_not_bytes` keep pinning.
- It is advertised on every harness, since one server's tool list is shared. Its
  description says to ask only when the pixels are needed, and that the reply says
  whether the image was attached.

### 5.2 How the image travels

```mermaid
flowchart LR
    A["_dispatch: TextWithImage"] --> B["invoke reply: text + image"]
    B --> C["shim: TextWithImage again"]
    C --> D["build_tool_response: text block + image block"]
```

- **Built last.** `computer_use.tools._dispatch` renders today's text, runs the
  decision (5.3), and on a yes returns `TextWithImage(text, (base64, mime))`. It comes
  last because any string operation drops the image (the class docstring), and
  `dispatch_tool` returns `_dispatch`'s value unchanged.
- **From memory.** The image is `Snapshot.image_jpeg`, already past the floors,
  fitted by `imaging.downscale_image_block` to `MAX_IMAGE_EDGE_PX` (2000) and
  `MAX_IMAGE_B64_BYTES` (5 MiB); one the budget cannot fit is left out with a
  warning line. The spool file is never read back, since the agent can write to the
  spool directory (the browser path pins a no-link read of its own saved file,
  `hooks.safe_read_file_bytes_nolink`).
- **One wire change.** JSON cannot carry the `str` subclass, so
  `api_computer_use_invoke` adds `"image": {"data": ..., "mimeType": ...}` beside
  `"text"` for a `TextWithImage`.
- **Rebuilt in the shim.** `mcp_computer._call_tool_inner` returns
  `TextWithImage(text, (data, mimeType))` for a well-formed `image` member (strings,
  `mimeType` `image/jpeg` or `image/png`), and plain text otherwise.
  `mcp_shared_calls.call_tool_with_logging` returns it unchanged and audits it as
  text, and `_tool_response` hands it to `build_tool_response`, which appends the
  image block.
- **Nothing else changes.** `build_tool_response`, `_tool_response`, the `Error:`
  outcome and text-only results stay as they are, and `rfc-jev-task-executor`
  section 3.5's structured split is not needed. The text still names the spooled
  path and says the image is attached. A brokered server's relay applies the budget
  again (`mcp_gateway/image_budget.py`). Mutating tools stay `want_image=False`.

### 5.3 When the image is attached

The executor attaches the image only when all of these hold. Otherwise the reply is
today's `screenshot: true` text plus ``Warning: `inline` left out: <reason>``, the
browser op's wording.

1. The call set `inline: true`.
2. Image bytes survive the capture floors (no secure field, no truncated tree) and
   `gate.permitted_observation_channels`, which withholds nothing on main.
3. **The transport attested the session.** The declared `X-Session-Key` equals the
   body's `session_key`, and `member_memory_auth.session_key_is_attested(request,
   key)` holds: `request["peer_verified"]`, which the auth middleware
   (`dashboard/token_auth_callers.py` `_verify_unix_peer` and its shared-runtime
   token arms) sets after checking the key against the AF_UNIX peer's process, or an
   `X-Session-Token` that `session_token_sig.verify_session_token` maps to the key.
   The shim sends that token with a declared key whenever it holds one
   (`mcp_computer._invoke`, `mcp_core` `_session_token_header`), so pooled MCP
   backends, warm-pool runtimes and cron scripts, whose tenancy the middleware cannot
   resolve, qualify by the token. An `unresolved:` placeholder (no header), neither
   proof, or a header unlike the body gives no image. The handler runs the helper off
   the event loop, as `dashboard/handlers/ask_question.py` does.
4. **A measured platform and harness.** The host is macOS
   (`platform_compat.IS_MACOS`), else `platform`, and the session manager holds a
   live runtime for that key (`sessions.get_provider`, as
   `dashboard/kiro_readiness.live_turn_backend` reads it) whose
   `AcpRuntime.acp_backend` is in `ACP_BACKENDS_TOOL_RESULT_IMAGES` (5.5), else
   `harness`. A shared `spawn_run` subagent's session lives on its parent's provider
   and is never registered with the session manager (`token_auth_callers.py`), so it
   gets `harness`.
5. **The agent accepts images.** That runtime's `AcpRuntime.supports_image_prompt`,
   what the agent advertised at `initialize` (`promptCapabilities.image`), is true;
   it fails closed before the handshake.
6. **Governance permits reading the spooled file, for the gate's identity.**
   `governance_parts.evaluator.gate_decision` permits `Reading <spool path>`, which
   `classify_tool_title` maps to `("filesystem.read", <path>)`, under the ceiling and
   the profile `governance_profiles.resolve_active_scope` gives for the key and the
   agent and app the PreToolUse gate used for this call (Inputs), and nothing else:
   it asks the question the gate's own governance check asks, under the same names,
   so a Bot's turn is judged under the member alias its gate call carried, as its
   file read is. A missing identity record, a capture that was not spooled, or any
   evaluation error gives no image. An empty agent or app in a record is a value
   (a cron job's gate call carries no app), not a missing record.
7. `imaging.downscale_image_block` fits the bytes to the budget.

**Inputs.** None comes from the invoke body alone: the handler's docstring calls its
identity fields "the AUDIT identity ... not a permit", and the shim's `_invoke` sends
`agent` and `app` empty.

| Input | Source |
|---|---|
| Harness, image support | The session manager's live runtime for the attested key (condition 4), never `agent.acp_backend`, the shim or the agent spec |
| Agent and app | What the surface passed to the gate (`_resolve_permission` or `hooks.on_tool_call`) this turn: `slot.agent` and `slot._app` in a dashboard chat (`dashboard/chat_turn/tool_approval.py`), `info.agent` and `info.app` in a subagent (`subagent_manager/run_turn.py`), `cap.gate_agent` and no app in a cron job. Never `sessions.get_agent` (cron captures `cap.gate_agent` before a crewmate's worker swap), `effective_request_app` or the body. A dashboard chat's slot holds it (`slot_registry.find_slot_by_session`), and a subagent's persisted `SubagentInfo.agent` and `.app` hold it (`subagent_parts/run_record.py`); the other surfaces hold it only as call arguments. Phase 1 adds one gateway-side record per gate call, written where the surface calls the gate and read only for that call, with an absent record told apart from an empty field. The dashboard chat is the only surface phase 1 must cover; every other surface gets `governance` until it writes a record, subagents included (their persisted fields are not read as the record) and every other caller of `hooks.on_tool_call` (Slack, Telegram, messaging, webhooks, the task runner and planner, the CLI chat, `permission_floor`, the auto-improvement runner) |
| Ceiling | The platform context's, as the PreToolUse gate reads it (`hook_runtime/governance_gate._governance_denial`) |
| Profile | `resolve_active_scope` for key, agent and app: deny-all for a sentinel key (`_bg`, `_hb`, `_consolidate`) on an unattended surface and while the store is unloaded; none for a real key with no bound profile (a cron job, a subagent), so the ceiling alone decides |

The handler passes the request facts (conditions 3 to 5, the gate's identity) to
`dispatch_tool` as one value, and the executor decides. A caller without that value,
such as the CLI's `call` harness or the async `tools.dispatch`, gets no image.

**Why the conditions beyond the browser path.** Conditions 1 and 7 are its own, and 2
is Computer Use's floor.

- 3: conditions 4 to 6 are facts about one session, and the body does not prove
  which.
- 4: v2 did not read a real screenshot in nine runs (2.4). Where the block is
  dropped or garbled, the pixels leave for nothing, and the next click on the
  operator's desktop rests on a picture the model never saw. Every probe ran on
  macOS (2.2, 2.4). On native Windows, which has no `AF_UNIX` (`loopback_http.py`),
  condition 3 would rest on the token alone, and neither the token path nor the
  harness was checked there; a recorded probe admits it (10.2).
- 5: an agent that did not advertise image prompts may reject the block, and an
  image in native history that the model cannot process fails every later turn until
  a new conversation (`_RE_IMAGE_FORMAT_UNSUPPORTED` in `acp/transport_errors_classification.py`).
  The flag covers prompt images, not tool results, so it does not replace 4.
- 6: today these pixels reach the model only through a governed file read, and a
  policy that confines reads (an allow-mode `filesystem.read`, or a deny on the
  spool directory) keeps that effect; unlike the browser op's page, a Computer Use
  screenshot shows another app's window, such as mail or chat. The read's approval
  is not re-asked, since the call itself is approved (5.4; section 9). The identity
  is the gate's because `resolve_active_scope` checks app and agent binds before the
  surface's, so another identity can fall to a looser profile.

**Audit.** `computer_use.tools._audit_allowed` records `inline=attached` or
`inline=withheld:<reason>` (`floor`, `session`, `platform`, `harness`,
`image_support`, `spool`, `governance`, `budget`) in place of the separate file
read's record. The shim's `call_tool_with_logging` row already logs `inline`.

**Placement.** In band in the executor, like the other Computer Use refusals
(AGENTS.md: "in band on `tools._dispatch`"), never at the fail-open `hooks` gate, so
a pre-authorized call cannot skip it.

### 5.4 How the call itself is approved

`inline` does not change how `computer_get_state` is approved.

- With the shipped spec every call reaches the PreToolUse gate on kiro-cli and KAS:
  `@kirocrew-computer` is in `tools`, not `allowedTools`, and its server spec has no
  `autoApprove` (`computer-use.md`, "Why a separate MCP server rather than folding
  into `kirocrew-core`"); a user spec that lists it there is the table's
  `allowedTools` row.
- The read-only tier (`hook_runtime/gate_tiers._tier_read_only`) does not approve it
  on today's harnesses. kiro-cli stamps no `kind` on an MCP call (the comment above
  the Reads-mode branch) and the kind-absent fallback `_is_read_only_tool` rejects
  every `mcp__kirocrew-computer__*` title; KAS's `"kind": "other"`
  (`test/fixtures/acp_frames/kas/saved-spec-live.jsonl`) falls through to approval.
  A `read` or `fetch` kind (`hooks._READ_ONLY_TOOL_KINDS`) would be approved before
  `tool_identity._cu_read_only_auto_approve` decides, so admitting a harness shows it
  sends neither (10.2). Reads mode (`trust_reads`) approves only
  `hooks._FIRST_PARTY_READ_ONLY_MCP_TOOLS`, which lacks this tool.

| Surface and policy | A call with `inline: true` |
|---|---|
| Attended, Normal or Reads | Asks the person |
| Attended, Trust or YOLO | Approved by the mode |
| A gate that honours grants, with an operator grant on the tool | Approved by an `auto_approve_tools` pattern or the card's "Always allow this tool" (`auto_approve_tool_identities`, both in `_tier_operator_grants`), unless a `hooks.confirm_tools` entry names the tool |
| Unattended `ToolApprovalPolicy.AUTO_APPROVE`: a cron job with `approval_mode: auto` (`slack/gateway_runtime/cron_turn.py`, `slack/gateway_runtime/cron_turn_sequence.py`), a workflow step (`workflows/agent_pool.py`, `workflows/agent_exec.py`) | Approved with no prompt once the permission floor (`permission_floor.refusal_for`: deny rules, governance) passes; an `auto` job whose mode is withdrawn mid-turn asks on its card (`cron_service/fields.auto_job_approver`) |
| Unattended `ToolApprovalPolicy.HOOK_BASED`: a cron job without `approval_mode: auto` | The hook gate runs (a grant approves, the read-only tier does not), else the job's card asks a person on the dashboard or in Slack (`turn_approvals._interactive_approval`) |
| `ToolApprovalPolicy.READ_ONLY`, no approver (the side chat; `classifier_only`) | Refused: no MCP-served tool is provably read-only there |
| Heartbeat | Refused by `slack/gateway_runtime/tool_policy._is_heartbeat_safe_tool`, which approves no `kirocrew-computer` tool unless an edition pins one |
| A user agent spec whose `allowedTools` names the tool, `@kirocrew-computer` or `*` (trust every tool) | Approved by the harness before any hook runs: no prompt, and 5.3's in-band conditions are the only check |
| Any surface | A governance `mcp` deny of the tool, or the deny floor, refuses the call first |

**Unattended auto-approve.** Under `AUTO_APPROVE` the call runs with no prompt, and
its image attaches under the same conditions as anywhere. Where governance is the
only control on that job's file read of the spooled JPEG, the image adds no path,
since condition 6 asks governance the same question. Where a section 8 control stops
the read and governance does not (deny rules, which `permission_floor.refusal_for`
also runs under `AUTO_APPROVE`; an agent spec with no file-read tool; kiro-cli's
sandbox), the image opens a path with no person in it. Any approver that answers
without a person is this case: also a `HOOK_BASED` card answered on its own
(`hooks.auto_approve_sources` naming `cron`, `--approval yolo`, the YOLO override, a
trusted parent slot; `turn_approvals._interactive_approval`), a subagent inheriting
its parent's Trust or YOLO or a spawn's `approval_mode: auto`
(`subagent_manager/turn_session.py`), and a taskrunner turn (`stream_and_collect`
defaults to `AUTO_APPROVE`). Not all can attach: a shared `spawn_run` subagent finds
no runtime (condition 4), and most lack an identity record until phase 1 writes one
(5.3), so phase 1's probes say which do (section 6). A call the `AUTO_APPROVE`
approver holds (a Bot limit, a web ask rule) goes to a person as before.

### 5.5 The harness set

- `ACP_BACKENDS_TOOL_RESULT_IMAGES` is a positive set beside the other
  `ACP_BACKENDS_*` sets in `agent_sdk/backends_turns.py` (such as
  `ACP_BACKENDS_STEER` and `ACP_BACKENDS_COMPACT`), never inferred from another
  harness's absence. It starts as `{ACP_BACKEND_KAS}`, provisional until phase 1's
  probe (section 6); the phase 1 PR replaces "provisional" here with a link to the
  probe's recorded verdict.
- **The live runtime decides.** `AcpRuntime.acp_backend` is what the process speaks
  after `members_parts.member_sessions.select_provider_backend` (spawn or session
  backend, crewmate pin, member route, configured default) and, for a stored Kiro CLI
  pick, `agent_sdk.backends.kiro_cli_pick_backend`, which returns KAS only after
  kiro-cli accepted a v3 start and while KAS is selectable (the 2026-10-28 remap). A
  pick that kept v2 reports `ACP_BACKEND_KIRO` (`""`) and gets no image. The
  configured `agent.acp_backend`, which an earlier prototype revision read, misses
  per-member and per-spawn overrides.
- Of the twelve `ACP_BACKEND_*` ids at `68b1410817` (`agent_sdk/backends.py`), only
  `kas` starts in the set.

## 6. Migration plan

The draft prototype [#24316](https://github.com/kirodotdev/KiroCrew/pull/24316), in
`implementation-prs`, implements an earlier revision of this design, before
condition 6 took the gate's identity and condition 4 the platform. It does not merge
before this document is accepted, and then follows it.

0. **Decision entry**, written by or quoting a maintainer, superseding "No other tool
   returns an image" for `computer_get_state` with the 5.3 conditions, in its own
   pull request (`docs/decisions/README.md`, rules 3 and 4). Blocked on 10.1.
1. **Image on request** (5.1 to 5.5), one PR, blocked on step 0. Exit:
   - without `inline`, every harness gets main's reply;
   - an attested member session with image support that passes governance gets a
     text block naming the path and an image block of the downscaled in-memory
     capture, unchanged if the spool file is replaced after capture;
   - both proofs of condition 3 attach: `peer_verified`, and without it an
     `X-Session-Token` that verifies to the declared key;
   - each of these gives no image, the warning line and an SEL `withheld` record with
     its reason: an `unresolved:` key with no header, neither proof, a token for
     another key without `peer_verified`, a header unlike the body key, a host other
     than macOS, no live runtime (a shared `spawn_run` subagent's key), fake runtimes
     reporting `ACP_BACKEND_KIRO` and `ACP_BACKEND_CLAUDE`, `supports_image_prompt`
     false, a governance `filesystem.read` deny on the spool directory, an allow-mode
     `filesystem.read` that does not cover it, an unspooled capture, a secure field,
     and a truncated walk;
   - under condition 6, a sentinel key (`_bg`, `_hb`, `_consolidate`) on an
     unattended surface gets deny-all and no image, and a real cron key with no bound
     profile follows the host ceiling (attached with no policy, withheld under a
     ceiling `filesystem.read` deny on the spool directory);
   - condition 6 takes the gate's identity: a spool-read deny profile bound to an app
     (a dashboard chat's `slot._app`) or to an agent by task (a cron job's
     `cap.gate_agent`, which for a Bot is the member alias, or a subagent's
     `info.agent`) withholds for a call with that identity and attaches for one
     without, whatever `sessions.get_agent` or the body says; a surface with no
     identity record withholds (`governance`), and an empty app in a record does not;
   - an oversized fake image is downscaled, and one the budget cannot fit is left out
     with the warning line;
   - `screenshot: false` with `inline: true` is refused;
   - `tools.dispatch` and the CLI's `call` never return an image;
   - an attached image writes an SEL `attached` record, and the transcript stores no
     base64;
   - everything in 7.1 changes in the same PR.

   A real-machine probe through Kiro Crew's own KAS launch, on the relay route
   (`kiro-cli acp --agent-engine v3`) and the bundle route (`agent.kas_bundle`),
   names content shown only in a real window and shows a dashboard KAS session's call
   arriving attested with its live runtime and the gate's agent and app. For one
   cron `approval_mode: auto` call and one subagent call it records whether each
   attached and, if not, which condition failed, and it records whether KAS echoes
   an attached image in `rawOutput.imageBase64Urls` (section 8). The verdict, manual
   evidence, goes in the phase 1 PR's description, linked from 5.5's "provisional"
   note. If either route fails for the dashboard session, the set ships empty and
   this document goes back to the maintainers; a cron or subagent call that does not
   attach keeps today's text.

## 7. Backward compatibility

Compatible. A call that omits `inline` gets a byte-identical reply on every harness,
the argument is new and optional, `build_tool_response` does not change, and nothing
in the keystone or `config.json` changes.

### 7.1 What else phase 1 changes

The implementation PR changes these with the code:

- `docs/system-specs/modules/computer-use.md`: "Result shape: text only, by
  construction" becomes the 5.3 rule, naming `computer_get_state` with `inline: true`
  the second `TextWithImage` producer, and the spool paragraph ("Only the **path** is
  ever relayed; the bytes never enter a result") lists section 8's off switches.
- `docs/system-specs/modules/security.md`, "Accepted residual -- the screenshot
  directory stays agent-readable": adds the inline path and section 8's off switches
  with their limits (a shell read stays this residual).
- The gate's identity record (5.3, Inputs), one per gate call, written by the
  dashboard chat's gate call. The other callers of `hooks.on_tool_call` keep
  withholding until each writes one; phase 1 does not require them.
- Docstrings that say the transport cannot express an image (`computer_use/tools.py`
  "Every result is TEXT ONLY", `capture_macos.py`, `render.py`,
  `service._persist_image`, the comment above `ERROR_PREFIX` in `types.py`; appendix
  A).
- `mcp_computer._tool_definitions`, the `COMPUTER` instructions in
  `mcp_instructions.py` ("you get a **file path**, not an image") and
  `builtin_skills/computer-use/SKILL.md`: ask with `inline: true` only when the pixels
  are needed, and read the path when no image is attached. The skill's "Request a
  screenshot on the first snapshot of each turn" stays about `screenshot`, so the
  live view keeps its frame without sending an image.
- The two `test/test_mcp_computer.py` tests in 5.1 keep their assertions, and their
  docstrings say why.
- `api_computer_use_invoke` (the `image` member, the request facts) and
  `mcp_computer._call_tool_inner` (the rebuilt `TextWithImage`).
- `scripts/check_harness_parity.py` classifies the new set (`check_coverage` fails on
  an unclassified `ACP_BACKENDS_*` set), with the per-set decision
  `docs/system-specs/modules/harness-parity.md` asks for.
- Unchanged, with no new key: `_SECURITY_KEYS` (`config/loosening_provenance.py`),
  `SECURITY_RULES` (`website/src/pages/settings/SecurityPanelConfigPending.tsx`),
  `validation_parts/wire_envelopes.py`, `mcp_shared_dispatch.py` and
  `test/test_validation.py` `test_content_is_list_of_one_text`.

## 8. Security considerations

- **When pixels reach the provider.** Only when every condition in 5.3 holds; today,
  when the model reads the spooled file. Approval is unchanged (5.4).
- **What does not carry over from today's file read.** These still stop the file read
  but not the inline image. Wherever one of them is what stops a session's read
  today, the image opens a path the read did not have (with no person in it on an
  unattended session, 5.4), and a yes on 10.1 accepts each:
  - the read's own approval and a `hooks.confirm_tools` entry naming the file-read
    tool (naming `computer_get_state` there makes the image call ask despite a
    grant);
  - deny rules on the read's title or command (`hooks.auto_deny_tools`, the keystone
    `denied_commands.json` user patterns, `_tier_deny_rules`), which match tool calls,
    not pixels, with in-session waivers (`GateFacts.deny_waivers`) the executor lacks;
  - a governance `tools` deny of the harness's file-read tool (condition 6's path
    rule is carried instead);
  - an agent spec with no file-read tool, which sees the window when it asks, as with
    the browser op;
  - kiro-cli's own sandbox where Kiro Crew delegates confinement (its effect on the
    read is unknown, 2.2).
- **What an operator can turn off,** which phase 1 documents in `computer-use.md`
  and `security.md`:
  - the feature, the only complete switch: the keystone opt-in or
    `capabilities.computer_use`;
  - the tool: a governance `mcp` deny of `@kirocrew-computer/computer_get_state`;
  - the image and the file-read tool, keeping the tree: a governance
    `filesystem.read` deny on `<tmp>/kirocrew-computer-shots` (`service._shot_dir`).
    It misses a shell read: a call with a `command` is judged under `commands` only
    (`classify_tool_args`), the read-only tier can approve `cat`, a copy elsewhere
    escapes the rule, and the withheld reply names the path, so shell reads stay
    `security.md`'s accepted residual. Matching is lexical
    (`platform/governance_parts/matching.py`): spell the directory as the reply does, under
    the gateway's `tempfile.gettempdir()`, and on macOS deny both `/var/...` and
    `/private/var/...` (the file-read tool can use either, or a symlink). Whether
    this rule may be documented as the way to keep pixels out while Computer Use
    stays on is the maintainer's question (10.1 item 3);
  - capture itself: no setting stops a screenshot a call asks for (2.1), and this
    document leaves that as is.
- **No redaction.** The tree passes `policy.redact_result` and an image cannot, as
  with the spooled file today; the secure-field floor keeps a password box out.
- **Retention.** The ring trim (`SCREENSHOT_KEEP = 200`) and the `0o600` mode cover
  the spooled JPEG only. The harness resends an attached image every later turn until
  a compaction or a new conversation, as with an image read from the file today (its
  disk storage was not measured), and every switch above acts only going forward, so
  an image already in history is resent after a governance change or a provider
  switch. Kiro Crew's transcript holds no base64 (2.4), but the opt-in frame recorder
  (`acp/_frame_record.py`, `KIROCREW_ACP_RECORD_FRAMES`) writes incoming frames as
  replay-corpus material redaction cannot scrub of pixels, and a KAS result's
  `rawOutput` has an `imageBase64Urls` member
  (`test/fixtures/acp_frames/kas/saved-spec-live.jsonl`) that phase 1's probe checks
  (section 6).
- **Images build up.** The budget bounds one image, not how many a session holds.
  Each is replayed every later turn, about 8K tokens at the 1280px / q55 defaults
  (`computer-use.md`, "Screenshot pipeline"), up to the provider's input limit
  ("This chat is too big ...", `acp/transport_errors.py`); its many-image pixel cap
  (`acp/image_dimension_wedge.is_many_image_dimension`) is why `MAX_IMAGE_EDGE_PX` is
  2000. The per-call opt-in and the instruction to ask only when the outline cannot
  answer limit this; there is no per-session cap (10.2).
- **No new Computer Use row.** AGENTS.md governs Computer Use by one on/off row, the
  keystone `computer_use.json` opt-in ANDed with `capabilities.computer_use`
  ([`rfc-crew-lts-edition`](rfc-crew-lts-edition.md), appendix "Desktop control"),
  and forbids finer `computer_use.*` scopes, more capability rows, approval ordinals
  and pointer permits. This design adds none of these: condition 6 asks the generic
  `filesystem.read` scope, and `ACP_BACKENDS_TOOL_RESULT_IMAGES` states what a
  harness carries, like the other `ACP_BACKENDS_*` sets. Section 9 rejects a keystone
  key partly as a possible second row, so 10.1 item 3 asks the same of documenting
  the path rule.
- **Sensitive paths.** The keystone, `computer_use.json`, `computer_use/gate.py`,
  `hooks.py` and `hook_runtime/` are untouched; the identity record is written at
  the surfaces (7.1).

## 9. Alternatives considered

- **The browser path's conditions alone** (`inline: true` and the budget). This is
  the smallest change and the exact precedent, but a governed host's read
  confinement would no longer keep desktop pixels out, and v2 did not read a real
  screenshot (conditions 4 and 6).
- **Require that a file read of the spooled path would run without a prompt,** so the
  read's approval carries to the image. The answer depends on facts the executor
  does not hold for a call the harness never made: the approval mode, `trust_reads`,
  `classifier_only`, deny waivers and the host-stamped `identity_trusted` that
  `_tier_read_only` requires. The design approves the `computer_get_state` call
  instead (5.4) and evaluates governance for the gate's identity, failing closed;
  section 8 lists what that leaves behind.
- **A keystone key, `inline_screenshots`, attaching every screenshot** (an earlier
  prototype revision's shape). Every capture is then sent and replayed whether needed
  or not, and the key adds a second operator boolean beside `enabled`, a Settings
  write path and an `_SECURITY_KEYS` entry, which may be a second Computer Use row
  under AGENTS.md.
- **No argument: attach whenever Computer Use is on and the harness is a member.**
  This changes the default for every KAS user, including a Kiro CLI pick on KAS
  (2026-10-28 decision), and replays every image. The 2026-11-23 decision rejected
  this default for the browser.
- **Reuse `computer_use.attach_screenshot`,** which would change a documented key's
  meaning, or **a new value of `screenshot`**, which would make that `bool` (whose
  omission defers to `attach_screenshot`) a union type in the validator and schema.
- **Keep the path and prompt the model to read it.** Already the instruction: one
  extra call per look, and no look where the read fails (2.2).
- **Base64 in the text.** The model gets several thousand characters, not an image.
- **Images on every mutating tool.** Each is replayed every later turn; a model that
  wants an action's result asks on the next `computer_get_state`.
- **A per-session cap.** The browser decision has none, and the cost of images that
  build up has not been measured on a real task (10.2).

## 10. Open questions

### 10.1 The decision asked

May `computer_get_state` return its screenshot as an image when the call sets
`inline: true`, under the conditions in section 5.3?

A yes means all of these:

1. The decision entry of section 6, step 0, supersedes the 2026-11-23 sentence "No
   other tool returns an image" for `computer_get_state`.
2. `ACP_BACKENDS_TOOL_RESULT_IMAGES` starts as `{ACP_BACKEND_KAS}`, and images
   attach on macOS only (condition 4).
3. The controls in section 8's "What does not carry over from today's file read" stop
   only the separate file read. The maintainer also answers: may a governance
   `filesystem.read` deny on the spool directory be documented as the way to keep
   pixels out while Computer Use stays on? It stops the image and the file-read tool
   but not a shell read (section 8); only turning Computer Use off is complete. On a
   no, phase 1 still documents the rule in section 8 and 7.1's places, but as
   stopping the image and the file-read tool, and names only turning Computer Use
   off as keeping pixels out.
4. Any approver that answers without a person (5.4) approves the call, and its
   session gets the image with no prompt under the same conditions. Where a control
   in section 8 is what stops that session's file read today, this is a new path.

The yes holds only if phase 1's probe shows a dashboard KAS session's call resolving
conditions 3 to 6 from real session facts, the gate's identity included; otherwise
phase 1 attaches no images and the document goes back to the maintainers. The same
probe records whether a cron `auto` call and a subagent call attach (section 6).

Author's recommendation: yes to the question above; none on item 3's question.

### 10.2 Not part of this sign-off

- **Other harnesses**, including Kiro on a later kiro-cli (moot once kiro-cli drops
  v2, at the end of November 2026 per the 2026-10-28 decision). Each addition to the
  set is its own pull request, reviewed by a maintainer, with a real-screenshot probe
  through Kiro Crew's own launch for that harness and evidence that it sends no
  `read` or `fetch` kind on a `kirocrew-computer` call (5.4).
- **Other platforms.** Native Windows attaches only after a recorded probe there
  shows its sessions arrive attested (by the token, with no `AF_UNIX` peer check)
  and the harness passes the image to the model, in its own pull request.
- **Truncated trees** (section 4). Photographing a window whose secure scan finished
  while the report was truncated needs `Snapshot` to tell the two apart, in its own
  RFC.
- **A per-session image cap**, if one is needed, after phase 1 with measurements
  (section 8).
- **Batched actions.** Section 4.

## Appendix A. Citations at `f40f637b09`

The prose cites symbols, because `scripts/docs-lint.sh` refuses a `file.py:NNN`
citation in prose. This list gives the `file:line` of each at
`f40f637b09950f9efd837366da37539abf8f9bbb`, as `docs/request-for-change/README.md`
("Writing a new RFC") asks. Paths are relative to the repository root.

```text
Image path on main
  src/kiro_crew/validation_parts/wire_envelopes.py:108-122   TextWithImage (str ops drop the image: 111-115)
  src/kiro_crew/validation_parts/wire_envelopes.py:125-148   build_tool_response (image block: 140-145)
  src/kiro_crew/mcp_shared_dispatch.py:332-335               _tool_response
  src/kiro_crew/mcp_shared_dispatch.py:401                   _run_tool hands the result to _tool_response
  src/kiro_crew/mcp_shared_calls.py:559-639                  call_tool_with_logging (args logged: 612-616, Error: check: 619)
  src/kiro_crew/mcp_tools/browser.py:375-409                 _with_shot_image (no-link read: 397-405, warning: 406-408)
  src/kiro_crew/acp/_dispatch_parts/tool_result_events.py:54-70   _mcp_content_text skips image blocks
  src/kiro_crew/mcp_gateway/image_budget.py:1-30             relay budget for brokered servers
  src/kiro_crew/imaging.py:42                                MAX_IMAGE_EDGE_PX
  src/kiro_crew/imaging.py:67                                MAX_IMAGE_B64_BYTES
  src/kiro_crew/imaging.py:343                               downscale_image_block

Computer Use today
  src/kiro_crew/computer_use/tools.py:323-389                dispatch_tool (returns _dispatch's value: 359-367)
  src/kiro_crew/computer_use/tools.py:392                    dispatch (async wrapper)
  src/kiro_crew/computer_use/tools.py:436                    _dispatch
  src/kiro_crew/computer_use/tools.py:1518                   _audit_allowed
  src/kiro_crew/dashboard/handlers/computer_use.py:977       api_computer_use_invoke
  src/kiro_crew/dashboard/handlers/computer_use.py:1007-1017 "the AUDIT identity ... not a permit"
  src/kiro_crew/dashboard/handlers/computer_use.py:1138      {"text": text} reply
  src/kiro_crew/mcp_computer.py:294                          _tool_definitions
  src/kiro_crew/mcp_computer.py:745-800                      _call_tool_inner (text relay: 788-790)
  src/kiro_crew/mcp_computer.py:823-825                      _invoke body: agent "" and app ""
  src/kiro_crew/validation_parts/computer_use_schemas.py:110-121   TOOL_GET_STATE (screenshot: 117-120)
  src/kiro_crew/computer_use/types.py:361-362                DEFAULT_MAX_TREE_NODES, MAX_TREE_NODES_LIMIT
  src/kiro_crew/computer_use/types.py:415                    SCREENSHOT_KEEP
  src/kiro_crew/computer_use/types.py:548                    SCREENSHOT_NOTE
  src/kiro_crew/computer_use/types.py:1258                   Snapshot.image_jpeg
  src/kiro_crew/computer_use/service.py:508                  _persist_image
  src/kiro_crew/computer_use/service.py:580                  _shot_dir (tempfile.gettempdir(): 582)
  src/kiro_crew/computer_use/service.py:618                  snapshot_request
  src/kiro_crew/computer_use/render.py:278                   _render_image_note
  src/kiro_crew/computer_use/gate.py:164-173                 permitted_observation_channels
  src/kiro_crew/computer_use/floors.py:87                    screenshot_withheld_reason (truncated-tree check: 91)
  src/kiro_crew/computer_use/capture_macos.py:142            floors.screenshot_permitted, before capture
  src/kiro_crew/computer_use/capture_windows.py:812          floors.screenshot_permitted, before capture
  src/kiro_crew/computer_use/snapshot_macos.py:159           MAX_CHILDREN_PER_NODE
  src/kiro_crew/computer_use/snapshot_macos.py:174           MAX_WALK_SECS
  src/kiro_crew/computer_use/snapshot_macos.py:734           _walk
  docs/system-specs/modules/computer-use.md:323              "Why a separate MCP server ..."
  docs/system-specs/modules/computer-use.md:497-511          "Result shape: text only, by construction"
  docs/system-specs/modules/computer-use.md:2372             "Only the **path** is ever relayed"
  docs/system-specs/modules/security.md:6631                 accepted residual, readable screenshot directory

Stale docstrings and agent-facing text (section 7.1)
  src/kiro_crew/computer_use/tools.py:100-103
  src/kiro_crew/computer_use/service.py:511-513
  src/kiro_crew/computer_use/capture_macos.py:11-16
  src/kiro_crew/computer_use/render.py:3-7
  src/kiro_crew/computer_use/types.py:655-656
  src/kiro_crew/mcp_instructions.py:124-126
  src/kiro_crew/builtin_skills/computer-use/SKILL.md:101, 103, 354
  test/test_mcp_computer.py:195, 786, 806
  test/test_validation.py:576

Session identity and harness
  src/kiro_crew/member_memory_auth.py:164-188                session_key_is_attested (token arm: 185-188)
  src/kiro_crew/session_token_sig.py:403                     verify_session_token
  src/kiro_crew/session_token_sig.py:459                     session_token_header (environment fallback)
  src/kiro_crew/mcp_core_parts/gateway.py:436                _session_token_header (caller block first)
  src/kiro_crew/mcp_computer.py:839                          token sent with the declared key
  src/kiro_crew/dashboard/token_auth_callers.py:170          _verify_unix_peer
  src/kiro_crew/dashboard/token_auth_callers.py:205-208      unknown tenancy proceeds without peer_verified
  src/kiro_crew/dashboard/token_auth_callers.py:389, 452, 545   request["peer_verified"] = True
  src/kiro_crew/dashboard/handlers/ask_question.py:706       session_key_is_attested off the event loop
  src/kiro_crew/loopback_http.py:314-316                     native Windows has no AF_UNIX
  src/kiro_crew/dashboard/token_auth_callers.py:91-95, 464   shared spawn_run subagent never registered
  src/kiro_crew/platform_compat_native.py:30                 IS_MACOS (re-exported by platform_compat)
  src/kiro_crew/session_allocation.py:552                    get_provider
  src/kiro_crew/dashboard/kiro_readiness.py:326              live_turn_backend
  src/kiro_crew/acp/runtime_class.py:1065-1073               AcpRuntime.acp_backend
  src/kiro_crew/acp/runtime_class.py:1128-1135               AcpRuntime.supports_image_prompt
  src/kiro_crew/agent_sdk/backends.py:466-559                ACP_BACKEND_* ids
  src/kiro_crew/agent_sdk/backends.py:1252                   spawn_delegates_to_internal_sandbox
  src/kiro_crew/agent_sdk/backends.py:1339-1359              kiro_cli_pick_backend
  src/kiro_crew/agent_sdk/backends_turns.py:88               ACP_BACKENDS_STEER
  src/kiro_crew/agent_sdk/backends_turns.py:368              ACP_BACKENDS_COMPACT
  src/kiro_crew/members_parts/member_sessions.py:230         select_provider_backend
  scripts/check_harness_parity.py:842                        check_coverage

Governance
  src/kiro_crew/platform/governance_parts/evaluator.py:269   gate_decision
  src/kiro_crew/platform/governance_parts/tool_calls.py:156  classify_tool_title ("Reading <rest>": 172)
  src/kiro_crew/platform/governance_parts/matching.py:141    lexical-only path matching, no realpath
  src/kiro_crew/platform/governance_parts/tool_calls.py:343  classify_tool_args (a command: no filesystem.read pair: 490, 501)
  src/kiro_crew/platform/governance_profiles.py:1581         resolve_active_scope (docstring: 1597-1600, app/task/agent before surface: 1633-1650, sentinel keys: 1662-1664)
  src/kiro_crew/hook_runtime/governance_gate.py:21           _governance_denial (ceiling: 89)

The gate's identity (section 5.3, Inputs)
  src/kiro_crew/llm_helpers_parts/tool_approval.py:660       _resolve_permission(session_key, agent, app)
  src/kiro_crew/dashboard/chat_turn/tool_approval.py:850-851 dashboard chat: slot.agent, slot._app
  src/kiro_crew/dashboard/slot_registry.py:1395              find_slot_by_session
  src/kiro_crew/subagent_manager/run_turn.py:608-609         subagent: info.agent, info.app
  src/kiro_crew/subagent_parts/run_record.py:162-172         SubagentInfo.agent and .app, persisted for the child's gate
  src/kiro_crew/slack/gateway_runtime/cron_turn.py:472-478   cron: cap.gate_agent, captured before a crewmate's worker swap
  src/kiro_crew/slack/gateway_runtime/cron_fire.py:619-644   the gate's agent: a Bot's member alias, read before the worker swap

Approval of the call (section 5.4)
  src/kiro_crew/hooks.py:624                                 _READ_ONLY_TOOL_KINDS
  src/kiro_crew/hooks.py:691-699                             _FIRST_PARTY_READ_ONLY_MCP_TOOLS
  src/kiro_crew/hook_runtime/tool_identity.py:750            _cu_read_only_auto_approve
  src/kiro_crew/hook_runtime/gate_tiers.py:770               _tier_deny_rules (waivers: 780-788)
  src/kiro_crew/hook_runtime/gate_tiers.py:1176-1206         _tier_operator_grants
  src/kiro_crew/hook_runtime/gate_tiers.py:1726              _tier_read_only
  src/kiro_crew/hook_runtime/gate_tiers.py:1797              read-only bash (such as cat) auto-approves
  src/kiro_crew/hook_runtime/gate_tiers.py:1806-1807         kiro-cli stamps no kind on an MCP call
  src/kiro_crew/hook_runtime/gate_tiers.py:1813-1816         Reads mode first-party proof
  src/kiro_crew/hook_runtime/gate_tiers.py:1819-1853         classifier_only (identity_trusted: 1840-1848)
  src/kiro_crew/hook_runtime/gate_tiers.py:1902-1903         read/fetch kind auto-approve
  src/kiro_crew/hook_runtime/gate_tiers.py:1927-1928         Computer Use branch, unreachable
  src/kiro_crew/hook_runtime/gate_tiers.py:1932-1933         other kinds fall through
  src/kiro_crew/hook_runtime/gate_tiers.py:1934-1940         kind-absent fallback
  src/kiro_crew/llm_helpers_parts/tool_approval.py:94-103    ToolApprovalPolicy.READ_ONLY
  src/kiro_crew/llm_helpers_parts/tool_approval.py:1027-1029 AUTO_APPROVE runs permission_floor.refusal_for
  src/kiro_crew/llm_helpers_parts/tool_approval.py:1095      classifier_only = READ_ONLY
  src/kiro_crew/slack/gateway_runtime/cron_turn_sequence.py:511-515   cron AUTO_APPROVE or HOOK_BASED (a sequence step)
  src/kiro_crew/slack/gateway_runtime/cron_turn.py:481-485   cron AUTO_APPROVE or HOOK_BASED (a single job)
  src/kiro_crew/cron_service/fields.py:988                   auto_job_approver
  src/kiro_crew/slack/gateway_runtime/turn_approvals.py:90   _interactive_approval
  src/kiro_crew/workflows/agent_pool.py:137                  workflow step AUTO_APPROVE
  src/kiro_crew/workflows/agent_exec.py:688                  workflow step AUTO_APPROVE
  src/kiro_crew/dashboard/handlers/side.py:681               side chat READ_ONLY
  src/kiro_crew/slack/gateway_runtime/tool_policy.py:186     _is_heartbeat_safe_tool
  test/fixtures/acp_frames/kas/saved-spec-live.jsonl:13      KAS "kind": "other"
  docs/system-specs/modules/computer-use.md:325-331          allowedTools / autoApprove skip the hooks

Images that build up
  src/kiro_crew/acp/transport_errors.py:1120-1124            "This chat is too big ..."
  src/kiro_crew/acp/transport_errors.py:1126-1130            many-image pixel cap
  src/kiro_crew/acp/transport_errors.py:1140-1146            "could not process an image ..."
  src/kiro_crew/acp/image_dimension_wedge.py:38              is_many_image_dimension

Retention
  src/kiro_crew/acp/_frame_record.py:3                       opt-in frame recorder (KIROCREW_ACP_RECORD_FRAMES)
  test/fixtures/acp_frames/kas/saved-spec-live.jsonl:15      KAS rawOutput "imageBase64Urls"

Process
  docs/decisions/README.md:30                                rule 3, a change of mind is a new entry
  docs/decisions/README.md:37                                rule 4, an agent records a maintainer's decision
  src/kiro_crew/sandbox_argv.py:1307                         sandbox_exec_argv
  src/kiro_crew/sandbox_plan.py:1155                         _mask_sources
```
