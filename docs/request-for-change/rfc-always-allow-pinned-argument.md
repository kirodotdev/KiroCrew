---
title: Always allow one MCP tool for the argument values the card showed ("when channel = #x")
summary: "Nothing built; it changes no code. Answers [#54536](https://github.com/kirodotdev/KiroCrew/issues/54536); acceptance requested from a maintainer. Verified at `154813024a`: `always_allow_tool` grants one `@server/tool` identity, matched in `_tier_operator_grants` after the deny tiers; no argument-scoped grant exists."
status: draft
author: vedantcj, with Kiro CLI
created: 2026-12-17
last-audited: 2026-12-17
audited-at: 154813024a
doc-pr: 54647
implementation-prs: []
tracking-issues: [54536]
supersedes: []
superseded-by: []
---

# RFC: Always allow one MCP tool for the argument values the card showed

**Status:** draft. Nothing is built; this document changes no code. Every code citation was checked on main at `154813024a` (2026-12-17). Answers [#54536](https://github.com/kirodotdev/KiroCrew/issues/54536) (`tier:T3`), where a maintainer asked for a design sign-off before any code. Acceptance requested from a maintainer.

## Summary

"Always allow this tool" approves every later call of a third-party MCP tool, whatever its arguments, so for a tool whose arguments pick who it reaches (a channel, a recipient) it is all or nothing. This RFC adds one opt-in row to the same Trust menu, "Always allow when `<arg>` = `<value>` …". Every argument the card showed stays fixed unless the person ticks it to vary. A later call is approved only when each fixed argument equals what the card showed and the call carries no argument the card did not show, only in the person's own dashboard chat turns, for 14 days by default. With no entries, every gate decision is the same as on main.

**Decision asked of the maintainer:** accept sections 4 to 7 with the defaults in section 12, so PR 1 (backend, offers nothing yet) can start.

## 1. Motivation

### Current state on main

- `always_allow_tool` (`src/kiro_crew/dashboard/always_allow_tool.py`): the card's grant writes `@server/tool` to `hooks.auto_approve_tool_identities` through the locked config writer, with the server's launch ids in `hooks.auto_approve_tool_identity_launches`. `card_fields` stamps the grantable flag on the pending card; `grant_from_card` grants only what that card carries. MCP Servers lists and removes the grant (`api_tool_grants_list`, `api_tool_grant_remove`; `src/kiro_crew/docs/tool-approvals.md`, "Always allow one tool").
- `_tier_operator_grants` (`hook_runtime/gate_tiers.py`) approves through that list only for a verified identity, after every deny tier and governance. `_operator_confirms` (`hooks.confirm_tools`) outranks it; `identity_grant_approves` enforces the launch binding: a grant holds only for the server command or URL it was made under.
- `server_is_crew_owned`: Kiro Crew's own servers, an app's own server and Connection bridges never take a standing grant.
- File and browser grants already have a middle setting (`path_trust_key` for one file, `HOST_TRUST_KEY_PREFIX` for one host). MCP tools have none.

### The problem

To stop approving posts to one channel, a person must allow posts to every channel. So people keep the grant off and approve the same destination by hand, many times a week. In one user's approval log from a different tool (2026-11-06 to 2026-12-16), 86 of 187 approved Slack sends (46%) went to one destination and 116 (62%) to three. That is a single-user upper bound, not a measure of adoption.

## 2. Goals and non-goals

| Goal | Meaning |
|---|---|
| G1 | Fewer repeat cards for the same tool and target. |
| G2 | An entry never approves a call the person did not mean: a value, tool or argument other than what the card showed and the person left fixed. |
| G3 | Authority, storage and removal at least as strict as the per-tool grant; no change when no entry exists. |

Non-goals: changing "Always allow this tool"; Kiro Crew's own tools; guessing which argument matters (the person picks); patterns, prefixes, case folding or matching inside arrays and objects; limiting what a call sends (T6); a rule language.

## 3. Prior art and related work

- Claude Code allows MCP tools by name only: an argument rule "doesn't match any call", because "an allow rule for one parameter value wouldn't establish that the call is safe overall" (https://code.claude.com/docs/en/permissions). This RFC answers that with a closed world (section 4.3).
- Gemini CLI matches a regex over the arguments' JSON, so an argument the pattern does not name cannot fail it (https://github.com/google-gemini/gemini-cli/blob/main/docs/reference/policy-engine.md). We use exact per-argument equality.
- #53212 (an owner list of exact commands a card turn may run) is complementary. #47047 is `spawn_run`, a Kiro Crew tool, out of scope. `rfc-destructive-mcp-confirmation.md` may later withhold grants for destructive tools; a pinned entry follows it (Q5). `rfc-peer-steer-policy.md` §9.2 weighs per-argument rules on the deny side for Kiro Crew's own tools; no conflict.

## 4. Design

### 4.1 The offer

When `card_fields` marks the per-tool grant grantable, the card also offers "Always allow when …", listing every top-level argument of the call.

- **Present / absent.** An argument is present when its top-level key is in the call's trusted arguments (section 6), `null` included. `null`, `""` and absent are three different states.
- **Pinnable.** A string of at most 200 characters, `null`, a boolean, an integer within ±2^53 written without a fraction or exponent, or an array of at most 10 such scalars.
- **Free.** A present argument the person ticked "let it vary (may hold anything, including recipients or settings the server reads from it)". Free is never a default, and no value is free because of its length or type.

Each box starts unticked. A pinnable argument left unticked is pinned to the value shown. A string over 200 characters can never be pinned: it shows "cannot pin; tick to let it vary", and while it is unticked the row cannot be granted. For `post_message(channel, text)` with a long `text`, `channel` stays pinned and the person ticks `text`; for `send_email(to, cc, body)`, `to` and `cc` stay pinned and the person ticks only `body`. At least one argument must stay pinned. There is no "free all" action.

No row is offered when a present argument is an object, a float or an array over 10 items; when a string over 200 characters parses as a JSON object or array; when the call has more than 6 top-level arguments; when a value is redacted on the card or would be changed by `redact_credentials` or `redact_exfiltration_urls`; when the tool annotates `destructiveHint: true` (Q5); when the per-tool grant is refused; or when the arguments are not trusted. The row also waits until the person has approved this tool with these pinned values by hand once in the last 7 days (Q6).

The server freezes the values in the pending card's server-side metadata, keyed by `request_id`, with a digest of the text the card renders. The card shows each pinned value in full, never truncated, with invisible, control and bidirectional characters as visible escapes and non-ASCII flagged with its code points. Past 400 rendered characters, no row. One backend function renders and digests.

### 4.2 The grant

A new approve action, `always_allow_tool_arg`, carries the card's `request_id`, the names the person ticked free and the render digest; every other argument is pinned. The route accepts it only from the owner's dashboard browser session (`is_owner_dashboard_request`). An `internal_auth` caller (an agent, MCP tool or cron) or a shared-crew teammate (`is_shared_crew_teammate`) is refused and audited. The route reads the frozen values from that pending card and grants nothing when the card is resolved, replaced or missing, the digest differs, a name was not on the card, or a long string is not among the free names. The client never sends a value. One entry is written, in the same locked write and with the same launch record as the per-tool grant, recording the agent that served the call:

```json
{ "hooks": { "auto_approve_tool_arguments": [
  { "tool": "@mail/send_email",
    "pinned": { "to": "lead@example.org", "cc": [] },
    "free": ["body"],
    "created": "2026-12-17T00:00:00Z", "expires": "2026-12-31T00:00:00Z",
    "agent": "kirocrew", "uses": [] }
] } }
```

### 4.3 The match

In `_tier_operator_grants`, after the per-tool identity check and behind the same `_operator_confirms` early return, an entry approves a call only when all of these hold:

- the surface set the new gate fact `arg_grants_apply` (section 5);
- `mcp_identity_trusted` and `raw_params_trusted` are true and `tool_call_id_reused` is false;
- `entry.tool` equals the call's identity ref and the launch binding holds;
- the entry has not expired, and the call's `resolved_agent` is the entry's `agent`;
- the entry approved fewer than 20 calls in the last hour (Q6);
- every pinned argument is present in the arguments read through `mcp_call_arguments` and equal with the same JSON type: strings by `==` with no normalisation; `1` never equals `1.0`, `true` or `"1"`; arrays element by element, in order;
- every top-level argument of the call is pinned or in `entry.free` (closed world). A free argument may be absent or hold any value.

Entries are evaluated alone, never combined. A pinned argument that is absent never matches. An argument the card did not show, for example one a server starts sending after an update, makes the call ask. A value that cannot be encoded as UTF-8 never matches. The loader ignores, and reports, an entry with an empty `pinned` set, overlapping sets, or `expires` more than 30 days after `created`.

### 4.4 See, remove, expire

MCP Servers lists each entry under its tool, with its pinned values, expiry, last use, use count and a remove switch. When a broader grant (the per-tool switch, session Trust or YOLO) covers the same calls, the entry says so. Removing the server removes its entries in the same write. Expired entries stop approving at once and are purged on load; renewing needs the full card. When a later call asks only because one argument is new or differs, the card names that argument; a new argument is never pre-ticked free. Revocation takes effect at the next gate decision after the config watcher applies it, as for the per-tool grant.

### 4.5 Audit

An approval through an entry is recorded in the security event log (SEL) with reason `arg_trust`, the tool ref, the entry id, the pinned argument names and an HMAC-SHA256 of each value under a random per-install key, never a value or a plain hash (channel ids and emails are easy to guess). A config reload that changes entries is counted in the grant-change audit `HookManager._on_config_change` already runs.

## 5. Where it applies

A new `GateFacts` field, `arg_grants_apply`, defaults to false, so every surface that does not set it keeps asking. Only the dashboard chat path sets it, for the person's own turns, the same pattern as `trust_reads` and `pre_tool_hooks_fire`. Any other surface needs its own RFC.

| Surface or place on main | Per-tool grant today | Pinned entry |
|---|---|---|
| Dashboard chat, the person's own turn | Approves | Approves (section 4.3) |
| Subagents, forks, cron, task runner, background turns | By the per-tool rules | Asks: fact not set |
| Slack, other chat channels, Telegram, CLI chat, webhooks | By the per-tool rules | Asks |
| Heartbeat (`slack/gateway_runtime/tool_policy.py`) | Its config drops the per-tool list | Drops the new key too |
| YOLO and session Trust | Approve on their own rungs | Unchanged |
| `_CONFIG_SECURITY_KEYS` (`config/loosening_provenance.py`), `SECURITY_RULES` (`SecurityPanelConfigPending.tsx`) | Listed: an agent's edit waits for the owner | Added to both |
| `_INTERNAL_HOOK_KEYS` (`agent_materialization/kiro_hooks.py`) | Kept out of generated kiro-cli specs | Added |
| Static `allowedTools` writers and the KAS projection | Not written | Never written: a static rule cannot see arguments |

## 6. Trusted arguments and data

- The offer and the match read the same trusted arguments of the same call id. `raw_params_trusted` (`acp/types.py`) means they came from the harness's own `tool_call` frame, not the permission payload's copy, which the agent wrote. `mcp_call_arguments` opens a deferred or Codex envelope only when it names the same tool.
- This is the contract file grants already stand on: `path_scope_trusted` (`acp/types.py`) lets `trust_patterns.path_trust_target` key a standing grant on a path argument only under the same flags. An entry relies on nothing a file grant does not.
- `_refuse_reused_call_id` (`acp/client_permissions.py`) refuses a reused call id before any tier; the match checks `tool_call_id_reused` again.
- Not verified, for file grants and for this: whether a harness and Kiro Crew can parse one arguments object differently (duplicate keys). Default deny: entries approve only for harnesses on an allowlist in code, and a harness joins it only with a PR 1 test that the judged arguments are the ones executed. With the allowlist empty, entries approve nothing.
- Pinned values are often personal data (emails, channel ids). They live only in `config.json` beside the per-tool grants; the SEL never holds them. Not verified: whether an export or support bundle copies `hooks`; PR 1 checks and, if so, leaves this key out.

## 7. Threat model

| # | Threat | Mitigation | Proven by |
|---|---|---|---|
| T1 | A server spoofs another's name or tool | Verified identity, launch binding | I4, I5 |
| T2 | Argument smuggling: envelope, nesting, reordered array, duplicate key | Top-level trusted arguments only; whole-value typed equality; duplicates per section 6 | I1, I4, I13 |
| T3 | Lookalike value: case, confusable, zero-width, bidi, NFC/NFD | `==` with no normalisation; hidden characters shown as escapes | I1, card snapshot |
| T4 | Stale grant: the server changes | Launch binding; expiry 7, 14 (default) or 30 days; removal with the server | I5, I10 |
| T5 | The agent writes its own entry into `config.json` | Config security key: held for the owner | I6, I8, I9 |
| T6 | A hijacked turn sends private data to the pinned target | Not prevented: the entry limits where, not what. Narrowed by dashboard-only, expiry and the rate cap; the card and docs say so (section 12) | I3 |
| T7 | Multi-target bypass: a second target left free (`cc`), a target inside a free argument, a long `to` | Nothing is free without the person's tick; a long value is never pinned and never free by length; long JSON strings, objects and 50-item arrays mean no row. Residual: a target the server parses out of free prose; the warning names it | I11, I13, I14 |
| T8 | Schema drift: a new argument, a missing pinned one, a changed meaning within one launch | Closed world and absent-never-matches; launch binding. Changed meaning within one launch is residual (Q7) | I11, I12, I5 |
| T9 | What the person sees differs from what is stored | Full value, escapes, code points, 400-character cap, one render-and-digest function | Card snapshot |
| T10 | A person reads the row as safer than it is | "only when to is exactly …"; distinct row style | Card snapshot |
| T11 | The agent calls the approve route itself | Owner browser session only | I15 |
| T12 | A hijacked loop floods a pinned target, or floods cards until the row is clicked | 20 approvals per entry per hour; prior hand approval required | I16 |
| T13 | Same value, new meaning (a reused channel id) | Expiry, last use shown, full card to renew. Residual | I10 |
| T14 | Another user or agent uses the owner's entry | Owner-only creation; recorded agent only; owner's dashboard turns only | I3, I15, I17 |
| T15 | A credential is pinned and stored | No row for values the redactors change | I18 |

## 8. Invariants and tests

Each invariant is a PR 1 test. Proposed test names are given so review can trace goal to test.

| Goal | Threats | Invariant | Test |
|---|---|---|---|
| G2 | T2, T3 | I1. A call whose pinned argument differs from the stored value is not approved. | `test_arg_grant_exact_value` (committed corpus: case, NFC/NFD, UTS #39 confusables, zero-width, bidi, trailing space, lone surrogate; plus 10,000 seeded one-character mutations) |
| G3 | all | I2. Every tier before `_tier_operator_grants`, governance and `confirm_tools` still decides first. | `test_arg_grant_never_outranks` |
| G2 | T6, T14 | I3. An entry approves only where `arg_grants_apply` is set. | `test_arg_grant_surfaces` (every gate caller that does not set it asks) |
| G2 | T1, T2 | I4. No row or approval without both trust flags, or with a reused call id. | `test_arg_grant_trust_flags` |
| G2 | T1, T4, T8 | I5. An entry approves only its granted launches. | `test_arg_grant_launch_binding` |
| G3 | T5 | I6. No row or approval for `server_is_crew_owned` servers. | `test_arg_grant_crew_owned` |
| G3 | T5 | I7. No static writer or projection carries an entry. | `test_arg_grant_not_projected` |
| G2 | T5, T9 | I8. The approve route grants only the values frozen on that card. | `test_arg_grant_route_forgery` (forged value, unknown name, other `request_id`, wrong digest, resolved card) |
| G3 | T5 | I9. An agent's direct config write of an entry is held for the owner. | `test_arg_grant_config_pending` |
| G3 | T4, T13 | I10. Expired entries and entries of a removed server do not approve. | `test_arg_grant_expiry_and_removal` |
| G2 | T7, T8 | I11. A call with an argument neither pinned nor free does not match; only the person's tick frees an argument; a string over 200 characters is never pinned. | `test_arg_grant_closed_world`, `test_arg_grant_long_value_needs_tick` (201-character `to` unticked: refused; ticked: others pinned; long `text` ticked matches a later 5,000-character `text`) |
| G2 | T8 | I12. Absent, `null` and `""` are distinct; an absent pinned argument never matches. | `test_arg_grant_absent_null_empty` |
| G2 | T2, T7 | I13. Non-strings match only by type and value, arrays in order; objects, floats and long arrays mean no row. | `test_arg_grant_typed_equality` |
| G2 | T7 | I14. Nothing is free without a tick; a long JSON string means no row; malformed entries are ignored and reported. | `test_arg_grant_free_needs_tick`, `test_arg_grant_loader` |
| G2 | T11, T14 | I15. Only the owner's dashboard session creates an entry. | `test_arg_grant_owner_only` |
| G1, G2 | T12 | I16. At most 20 approvals per entry per hour; the row needs a prior hand approval. | `test_arg_grant_rate_and_prior` |
| G2 | T14 | I17. An entry approves only calls served by its recorded agent. | `test_arg_grant_agent_bound` |
| G2 | T15 | I18. No row for values the redactors change or for `destructiveHint: true` tools. | `test_arg_grant_redacted_and_destructive` |
| G2 | T7, T8 | I1, I11, I12 together, exhaustively at small scope | `test_arg_grant_approved_implies_intended` (every card, tick set and call over tools t1/t2, arguments `to`/`cc`/`body` plus one unseen, values absent/`null`/`""`/two short/one long: every approved call is one the person meant) |

An executable sketch of the match rule and the last test, with a hand mutation check, is posted as a comment on the pull request; PR 1 grows its tests from it.

## 9. Alternatives

| Option | Safety | Repeat cards removed | Effort |
|---|---|---|---|
| A. Keep per-tool only | Same as today | None | None |
| B1. Pin one argument, others free | Leaves `cc` free: T7 | Most | Low |
| B2. Pin several, unnamed arguments free (open world) | An argument the server adds later is free: T8 | Most | Medium |
| **B3. Pin several, frees named on the card (closed world; this RFC)** | Nothing unseen is free | Most; free text stays free | Two PRs |
| C. Pin every argument | Narrowest | Almost none | Low |
| E. A KAS `permissions.yaml` pattern | Wider: names, not values; skips Kiro Crew's checks | Large | Low |

## 10. Rollout and back-out

No entry exists until a person picks the row, so with the list empty every gate decision is the same as on main. Remove one grant with its switch or by deleting the entry. Revert PR 2 to hide the row, PR 1 to stop entries approving. Older builds keep unknown `hooks` keys when saving (`restore_extra_section_keys`), so a downgrade neither applies nor deletes entries.

## 11. Measure

- G1: one user's log from a different approval tool (section 1) is the only data, and it is a projection. Kiro Crew's own logs on that install do not record which calls showed a card, so they cannot measure it.
- Counter metric: approvals for a value other than the stored one. Target 0, proven in CI by I1, I8 and the small-scope test; the SEL row lets a person check a real install.
- Not measured: how many people pick the row, renewal after expiry, and whether people approve other cards less carefully.

## 12. Open questions, with proposed defaults

Each can be answered yes to accept the default.

1. Limits: pinnable as in section 4.1, long strings free only by tick, no row for more than 6 arguments, objects, floats, long arrays, long JSON strings, renders past 400 characters or redacted values? (Six covers the messaging and mail tools in the issue; larger calls are where a free argument is likeliest to hide a target.)
2. Storage: `hooks.auto_approve_tool_arguments`, beside the per-tool list?
3. Closed world (section 4.3), not open world for arguments absent at grant time?
4. Dashboard chat, the person's own turns only, for 14 days by default (7 or 30 on the card)?
5. No row for `destructiveHint: true` tools, and follow `rfc-destructive-mcp-confirmation.md` once built?
6. Abuse limits: the row only after one hand approval of the same values in 7 days (counted from the card resolutions the dashboard already keeps; PR 1 confirms where), and 20 approvals per entry per hour?
7. Schema drift within one launch: bind a hash of the tool's input schema if the MCP probe records it, otherwise keep T8's residual documented? Not verified whether the probe keeps schemas today.
8. An install-wide off switch in Settings that hides the row and stops entries?

Not in v1, by design: content checks on free arguments (a rewording passes them; T6) and any surface other than dashboard chat.

## 13. PR plan

1. **Backend, offers nothing.** Parse and store, `arg_grants_apply`, the match, the approve action, the security and internal key lists, the heartbeat drop, the audit, removal and expiry. Exit: I1 to I18 pass, and with no entries the existing gate tests pass unchanged. `Part of #54536`.
2. **Card and list.** The Trust menu row, the MCP Servers list and remove, `src/kiro_crew/docs/tool-approvals.md`. Exit: a card snapshot with escapes and the free-argument line, and a real-machine before and after run. `Closes #54536`.
