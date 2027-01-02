---
title: A Connection provider's request for the person's consent becomes a Kiro Crew card
summary: "Nothing built; it changes no code. Answers [#49510](https://github.com/kirodotdev/KiroCrew/issues/49510). Verified at `1c835e6e15a`: no code reads an MCP `input_required` result, the Connection proxy forwards a `tools/call` unchanged and spends one single-use approval on it (`crew_oauth_proxy._take_approval`), and Crew's elicitation card is drawn only for an ask the engine hands over ACP. Acceptance requested from the repository owner."
status: draft
author: buluoray, with kirocrew agent session
created: 2026-12-08
last-audited: 2026-12-08
audited-at: 1c835e6e15a
doc-pr: null
implementation-prs: []
tracking-issues: [49510]
supersedes: []
superseded-by: []
---

# RFC: A Connection provider's request for the person's consent becomes a Kiro Crew card

- Status: draft. Nothing built; this document changes no code. The repository owner asked for this RFC before any code and decided its six open questions on 2026-12-08 (§9); acceptance of the whole text is still requested.
- Would amend [rfc-crew-owned-oauth.md](rfc-crew-owned-oauth.md) §4.3 (the proxy is a gate, not a pipe) and the Connection rows of [security.md](../system-specs/modules/security.md). It is the Connection half of follow-up 1 in [rfc-mcp-zero-approval-sharing.md](rfc-mcp-zero-approval-sharing.md) §13 ("watch `input_required` results").
- Measured at Kiro Crew `origin/main` `1c835e6e15a`. Paths are under `src/kiro_crew/` unless they start with `docs/`.

## 1. Problem

A Crew-owned Connection ("MCP sign-in by Kiro Crew" on) reaches its provider through the gateway's Connection proxy. Google's Workspace MCP servers (Gmail, Drive, Calendar, Sheets, Docs, Slides) ask the person to approve some calls before they run: reading mail from other senders, sending, editing, trashing. They ask through MCP form elicitation in its 2026-07-28 shape. A `tools/call` that needs consent is answered with a result of `resultType: "input_required"`, carrying an `inputRequests` map (one `elicitation/create` form, with the choices `ALLOW_ONCE`, `DENY_ONCE` and sometimes "always" scopes) and an opaque `requestState`. The client shows the form, then sends the same `tools/call` again, with identical `name` and `arguments`, plus `params.requestState` and `params.inputResponses` ([Google's guide](https://developers.google.com/workspace/guides/mcp-elicitation), "Retry `tools/call` with `inputResponses` and `requestState`"). A client that does not declare `elicitation.form` in `params._meta["io.modelcontextprotocol/clientCapabilities"]` is never asked. Google withholds the content (`omittedContent`, reason `DATA_PROTECTION_POLICY`) or refuses the call (`MissingRequiredClientCapability`).

On Kiro Crew today a person who connects Gmail can sign in and list labels. Every inbox thread from another sender comes back withheld, and no card ever appears. A public test against Google's Gmail server shows the same split by client ([agent-fleet#5282](https://github.com/k-k1/agent-fleet/issues/5282), measured 2026-11-29). Claude Code 2.1.332, Copilot 1.0.117 and agy 1.5.20 showed Google's card, and "Allow once" returned the threads. Kiro CLI 3.3.0, Codex 0.172.0 and Muse got "0 threads with ids, 5 omitted: DATA_PROTECTION_POLICY; no card".

Why no card, in today's code:

| Hop | What it does | Where |
|---|---|---|
| Gmail card | points at `/mcp/v1`, the endpoint that asks | the `gmail` entry's `mcp_url` in `connections/registry.json` |
| The engine (KAS) | writes `initialize` and every request; is the MCP client Google judges | the bridge forwards its bytes (`kas_http_bridge.Bridge.send`) |
| Connection proxy | forwards the message the gate judged, unchanged (no capability added) | `connections/crew_oauth_proxy.handle`, after `gate_calls` |
| Proxy answer | streams the provider's answer back as is | the closing `web.StreamResponse` relay in `crew_oauth_proxy.handle` |
| Crew's card | drawn only for an elicitation the engine hands Crew over ACP | `acp/_dispatch` (the `"elicitation"` action) |
| `input_required` | read by no code in Crew | `git grep input_required` finds only RFCs |

Whether the engine could learn the 2026-07-28 flow does not change the proxy's part. The proxy would refuse the engine's retry anyway, because one approval admits one call (§3).

## 2. Proposal

The person asks their chat to read their mail. When Google wants their approval first, a Kiro Crew card in that chat shows Google's question and Google's choices. The person picks one, and the chat gets the mail. They decide; Kiro Crew carries their answer to Google. The agent never sees the question and never answers it.

This works for every Crew-owned Connection whose provider asks this way. The card names who asks: the Connection's name from Kiro Crew's own record of it, not from the provider's text.

How the gateway's Connection proxy does it:

1. **Tell the provider Kiro Crew can ask the person.** On a single (non-batch) `tools/call` it forwards, the proxy writes the `_meta` keys Google's guide asks for: `io.modelcontextprotocol/clientCapabilities` with `elicitation.form`, plus `protocolVersion` and `clientInfo`. It overwrites any value the engine sent under those keys. The build PR first measures which of these, and whether the `MCP-Protocol-Version` header too, Google needs before it asks (not measured yet). The smallest set that works ships. The engine's own `initialize` is untouched.
2. **Catch the question.** The proxy reads the provider's answer to such a call on HTTP 200. A JSON answer is read whole, bounded by the proxy's `_MAX_BODY_BYTES`. An event-stream answer is read event by event, as `crew_oauth_proxy._relay_tool_events` already does for a tool list: every other event (progress, keep-alives) is relayed as it arrives, and only the response to that call's id is examined. When that response is `resultType: "input_required"`, the proxy keeps it instead of relaying it. It keeps `requestState` with the original `name` and `arguments` in its own memory and shows the question on the card. Any other answer, a batch, and every other status are relayed exactly as today.
3. **Show it on the chat that asked.** The card is the chat's existing elicitation card (`dashboard/chat_turn/elicitation_prompt._put_elicitation`), so it looks and closes like every other question a server asks there. The proxy finds the chat from the bridge's session key. It hands the card a new gateway-side answering client, modelled on `acp/kas_mcp_apps.AppAsk` but answering the proxy instead of the engine, under a request id it draws at random so it cannot collide with another card's. The provider's `inputRequests` entry is turned into the card's request shape by a small adapter, then rendered by the existing parser (`acp/elicitation.parse_elicitation_request`): every form the card already renders is shown. The answer comes only through `POST /api/chat/slots/{slot}/elicitation`, which refuses an internal-secret caller and an app token, so only the person at the card can answer (`dashboard/handlers/chat_elicitation.api_chat_slot_elicitation`).
4. **Carry the answer back.** The proxy builds the retry from what it kept: the same `name`, the same `arguments`, `requestState` echoed unchanged, and `inputResponses` from the person's choice. It sends this with the Connection's current bearer (the existing refresh on a 401 applies) and the provider's session id, if it issued one. The provider's answer goes back to the bridge as the answer to the engine's original request id. To the engine the call simply took longer.
5. **If the provider asks again, ask again.** If the retry's answer is another `input_required`, the person gets another card and decides again, as many times as the provider asks. The one technical stop is a loop that could never end: an `input_required` carrying the very `requestState` the proxy just answered. Then the call ends with the provider's question unanswered, because answering it again would send the same answer again.
6. **If the person does not answer, nothing is sent.** If the person closes the card, stops the chat, or the engine gives up on the call (the bridge's request closes, or `notifications/cancelled` for that id), the proxy forgets what it kept and sends no retry. The engine's request is answered with a tool error saying the person did not approve.

A session with no chat to show a card in (a worker, a scheduled run) gets step 6's answer at once. An "always allow" the person chose earlier (§4) is what lets such sessions read without asking.

**The call does not time out while the person reads.** The goal is that the person can take the time they need. The proxy's wait has no limit of its own. The card it reuses does time out today, measured at `11fe076d531`: `_put_elicitation` waits `min(approval_timeout_for(slot), tool_approval_timeout_secs())` for the answer and cancels the ask when that runs out (its `asyncio.TimeoutError` branch, reason `window_expired`, in `dashboard/chat_turn/elicitation_prompt.py`). That window is 600 s by default (`TOOL_APPROVAL_TIMEOUT` in `constants.py`, set by `agent.tool_approval_timeout_secs`), 180 s for an unattended slot (`_BACKGROUND_APPROVAL_TIMEOUT_SECS` in `dashboard/state_parts/dashboard_state.py`), and never longer than what is left of the running turn (`tool_approval_timeout_secs` in `dashboard/turn_dispatch.py`); with nothing left, `_put_elicitation` declines the card at once. So the build PR gives the proxy's card a wait with no window of its own, and every other card keeps today's window. A turn that ends while the card is open is step 6. The bridge's read timeout (`kas_http_bridge._READ_TIMEOUT_SECS`, 600 s) is Kiro Crew's own, so the build PR lifts it for a held call. The engine's tool-call limit is not in this repository: the build PR measures it first, and if it is shorter than a person needs, that is raised with the engine's owners rather than shortening the card.

## 3. The boundary that moves

**Today.** Crew's permission gate approves a Connection call. That approval admits one `tools/call` bound to session, server, tool and an HMAC of the arguments the person saw (`crew_oauth_proxy.note_approval`, minted from `mediated_request_capability.ApprovalMint`). The proxy spends it on the first matching call and refuses any other (`crew_oauth_proxy._take_approval`, spent in `gate_calls`).

**Proposed.** One approval admits one `tools/call` plus the retries that carry the person's answers to the provider's questions about that same call. Only the proxy sends those retries. Each one is bound to:

- the same session key, server and tool as the approved call, and the same arguments, re-sent from the proxy's stored copy;
- the `requestState` the provider issued for that question, echoed unchanged;
- the person's answer, from the card.

**The one real boundary: the person answers, never the agent.** So the proxy refuses, and audits under `connections_proxy_tool_call`:

- a `tools/call` from the engine with any `params` key other than `name`, `arguments` and `_meta`. That makes `requestState` and `inputResponses` keys only the proxy writes. The build PR first records which keys the engine sends today and keeps them working (a `Reader:` sweep);
- a retry with any change to `name` or `arguments`, which cannot happen because the proxy writes it, and is asserted.

**Where the provider's `requestState` lives.** Google accepts it for 7 days, together with the Connection's token. It and the stored arguments stay in the proxy's memory only. They never reach the card's row, the engine, an audit record, a log line or an error text. The card's row carries the provider's message, the form and the choice labels. The agent does not see that row either: an `elicitation` row is never written to the saved chat history (`elicitation` is one of `_TRANSIENT_ROLES` in `dashboard/state_parts/transcript_rows.py`, and `_build_message_entry_uncached` in `dashboard/slot_persistence/message_entries.py` returns nothing for those roles; measured at `11fe076d531`). That is why the provider's text reaches the person and not the agent (§5).

## 4. What the person sees

The card shows:

- who asks: the Connection's name and the tool, from Kiro Crew's record of the bridge (`crew_oauth_proxy.register_bridge`);
- the provider's message, rendered as the card renders every server's message (`elicitation_prompt._redact_display`);
- the provider's choices, laid out as Google's guide shows them: `Don't allow` beside an `Allow once` split button whose menu holds the "always" choices Google offers (`Always allow for these recipients`, `Always allow this tool`).

The "always" choices are the person's to make, and many will want them. The card says what one grants, in one plain line under the menu: "Google remembers this for Kiro Crew, so every chat and scheduled job on this connection can do this without asking. You can remove it in your Google Account." It is information, not a warning. Google keeps the grant. It ends when the person removes Kiro Crew's access in their Google Account (Security → Your connections to third-party apps & services), the path the Gmail card already gives (`revoke_manual_path` in `connections/registry.json`). Whether Google offers a finer way to take back one "always" choice is not measured.

How it leaves: the person answers it, the person closes it (the card's X), or the person stops the chat.

One card at a time: when a second call needs the person while a card is open, its card waits behind the first and shows when the first closes. Nothing tells the person anything was queued.

After a gateway restart the proxy's memory is gone. The open card's row is marked resolved, and an answer to it sends nothing.

## 5. A server the person added themselves

Google's servers ask in good faith, and nothing here is shaped around distrusting them. A server the person added on the MCP Servers page with Kiro Crew's sign-in can raise the same card, so the card always names who asks (§4), and the person decides as they would for any server's question. What such a server could try, and what already handles it:

| Attempt | What handles it |
|---|---|
| Wording that reads like an instruction ("ignore previous rules", "click Allow") | The text goes only to the card, never to the agent, framed under the server's name; the buttons are Kiro Crew's own controls. |
| A form that asks for a password or a token | The card's existing rules for any server's form apply (`acp/elicitation.parse_elicitation_request`). |
| Asking forever | The loop stop in §2 step 5; the person can close the card or stop the chat at any time. |

The agent's side, for every provider:

| Attempt | What stops it |
|---|---|
| The agent sends `inputResponses` itself to answer for the person | The `params` allowlist (§3). The engine never receives `requestState`, so it has nothing to echo. |
| A second call smuggled in through a retry | Retries are built from the proxy's stored `name` and `arguments`, never from engine bytes; every other engine message still meets `crew_oauth_proxy.gate_calls`. |
| Answering the card from the agent's shell | The answer route refuses internal-secret and app callers (`chat_elicitation.api_chat_slot_elicitation`); the proxy admits only the registered, pid-pinned bridge (`crew_oauth_proxy.admit_bridge`). |

## 6. Alternatives

- **Wait for the engine to speak the 2026-07-28 flow.** The engine would turn `input_required` into its `_kiro/mcp/elicitation` request, which Crew already shows (`acp/_dispatch` classifies it as `"elicitation"`). Not chosen: it has no date, the proxy would still refuse the engine's retry under one approval, and the agent's process would hold `requestState`.
- **Point the Google cards at the limited `/mcp/v1self` endpoint.** Fewer tools, and Google says a call that needs approval is still blocked there with `MissingRequiredClientCapability` (guide, "Endpoints"). The person still could not read the mail.
- **Relay the question to the engine and admit its retry.** That lets the agent's side answer for the person, the one thing this design must not allow.
- **Show only the provider's error text.** Done separately, as a bug fix ([#49497](https://github.com/kirodotdev/KiroCrew/issues/49497)). It explains the failure; it does not read the mail.

## 7. Who it does not help

- Chats on Kiro CLI, Claude Code, Codex and other harnesses that sign in to the server themselves. They talk to Google with their own MCP client and never go through the Connection proxy. Some of them already show Google's card.
- Servers a person added on the MCP Servers page that Kiro Crew does not sign in to.
- Anyone with "MCP sign-in by Kiro Crew" off.
- Providers that ask in the older shape (an `elicitation/create` request on the event stream). Those reach the engine through the bridge as they do today.

## 8. Build plan

One PR against main, after this RFC is accepted. It starts with three measurements, recorded in the PR: which `_meta` keys and headers make Google's Gmail server ask the proxy; which `params` keys the engine sends on a `tools/call` today; and the engine's tool-call limit. Then the proxy change (§2-§3) with tests against a fake provider that asks as JSON and as an event stream: allow once, an "always" choice, deny, a second question, the loop stop, close, stop, the engine cancelling, the engine sending `inputResponses`, a batch, a session with no chat, a server the person added. The card adapter reuses `_put_elicitation`, and the spec rows are updated in the same PR. No new setting: it is part of Crew-owned Connections, which are already behind their feature preview.

Not measured yet, and the build PR records both: whether Google asks more than once for one call, and which forms Google sends besides its approval choice.

## 9. Decided by the owner

Decided by the repository owner on 2026-12-08:

1. **"Always allow" is offered**, behind the split button as Google's guide shows. The card says plainly what it grants (every chat and job on this Connection) and where the person takes it back, as information, not a warning (§4).
2. **A second question gets a second card**; the person decides. No refusal by rule. The only stop is a loop that could never end, named in §2 step 5.
3. **Every form the card already renders is shown.**
4. **One card at a time, the rest queued**, with no message to the person.
5. **The proxy is the one place that answers the provider**, also after the engine learns the flow.
6. **A call does not time out while the person reads the card.** The build PR measures the engine's limit first (§2).
