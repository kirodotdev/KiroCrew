# Kiro BYO Known Issues and Limitations

Updated: 2026-12-14. This document records the two main known issues of Kiro BYO as they stand today. Every statement below was verified against real source code or archived notes; anything that could not be verified is explicitly marked "unverified" — nothing is guessed.

---

## Issue 1: Long tasks stop halfway and require the user to continue manually

### Current behavior (verified against source)

1. **Per-turn request budget stops the turn when exhausted.** BYO sets two budgets per user turn (one `session/prompt`):
   - `MAX_PROVIDER_ROUNDS = 64` (at most 64 model requests per turn);
   - `MAX_TOOL_CALLS = 256` (at most 256 tool calls per turn).

   Location: `Core/src/kiro_byo/runtime/turn_loop_types.py:21-22`.

2. **The turn terminates when a budget runs out.** Either budget being exhausted raises `TurnRequestLimitExceeded` (`category = "request_budget"`, `turn_loop_types.py:17-18`), which `runtime/provider_loop_terminal.py:394-395` maps to the ACP termination signal **`stopReason: "max_turn_requests"`** handed back to the host. The token hard limit terminates through the same path (`runtime/turn_runner.py:1314-1318`).

3. **The host never retries automatically.** When KiroCrew receives `max_turn_requests` it classifies the turn as failed and never retries it automatically; the user must click continue or send another message.

4. **BYO has no "auto-compact + auto-continue within the same prompt".** The existing context compaction (`_kiro/session/compact`) can only be triggered manually by the host or the user — no threshold, no automation. When a budget ceiling is hit there is no mechanism that opens a new segment and keeps going.

### Per-turn token hard limit: 32,000,000 (32M)

Location: `Core/src/kiro_byo/runtime/turn_token_budget.py:16-17`.

| Threshold | Current value | Behavior when reached |
|---|---|---|
| Soft limit `DEFAULT_SOFT_LIMIT` | 256,000 | Injects a one-shot convergence notice into the model prompt (`turn_token_budget.py:97-104`); no interruption |
| Hard limit `DEFAULT_HARD_LIMIT` | **32,000,000** | Terminates the turn immediately (`turn_runner.py:1314-1318`) |

Purpose: **a runaway-prevention backstop, not a working budget.** It stops one turn from burning tokens without end; normal tasks should never touch it. It is adjustable via `preferences.turn_token_soft_limit` / `preferences.turn_token_hard_limit` in `config.json`; an explicit `null`, `0` or negative value disables that threshold (`turn_token_budget.py:24-38`).

### Impact

- Long tasks (large refactors, multi-file changes, long research chains) often cannot finish within 64 model requests. The turn stops halfway and the user must send "continue" manually; each continuation counts as a new turn.
- Hitting the 32M hard line terminates the turn — that is the last line of defense and works as intended.

### Existing mitigations

- **The step ceiling is visible and tunable.** The "per-turn step limit" the host reports originates in BYO's own `MAX_PROVIDER_ROUNDS` / `MAX_TOOL_CALLS` constants — not a black box imposed by the host; they can be raised when needed.
- **The 32M backstop.** The per-turn token hard brake was raised from 8M to 32M, reducing false positives.
- **Soft-limit convergence notice.** From 256k the model is told to converge early, lowering the odds of hitting the hard limit.

### Planned direction (archived, not implemented)

Feasibility conclusions and the full design are archived in `D:\APP\KiroCrewData\scratch\auto_continue_design.md` (2026-12-14; implementation paused by the user's decision):

1. **Auto-continue segments within the same prompt:** when `MAX_PROVIDER_ROUNDS` / `MAX_TOOL_CALLS` is hit, open a new segment inside the same `session/prompt` and keep going instead of terminating with `max_turn_requests`; the 32M token hard limit stays a hard stop and is never continued past (cost guard).
2. **Auto-compaction threshold** (default 80%) with automatic continuation after compaction.
3. **429 exponential backoff with in-place retry**, only for rounds that have not streamed any text.
4. **Near-limit notices** about context usage in advance.

Protocol ceiling (why full automation is impossible): ACP has no server-initiated prompt channel, so a true "auto-continue across turns" requires KiroCrew to send the next prompt — BYO cannot start one itself; in-prompt continuation is also bound by the host's 4-hour turn timeout. A ceiling will still be handed back as `max_turn_requests`.

Industry comparison (`D:\APP\KiroCrewData\scratch\agent_limit_practices.md`, researched 2026-12): OpenAI Codex uses threshold reminders (`rollout_budget` warns at a reminder line instead of cutting off); Anthropic Claude Code's `autoContinueAtUsageLimit` automatically waits and resumes interrupted tasks, and auto-compacts near the limit without stopping; official Kiro auto-compacts at an 80% threshold and continues with no interruption. The industry generally does not set a per-turn cumulative token wall. Official docs for Cursor and Gemini CLI were **not found** (Cursor's docs have been folded into the Grok Build docs site) — marked as such, not guessed.

---

## Issue 2: KiroCrew dialog guidance and queuing are lacking

### Current behavior (verified against source)

1. **steer / follow-up messages queue behind the running turn.** Messages sent while a turn is running enter a queue (`Core/src/kiro_byo/acp/acp_client_requests.py:131` `_queue_steer` → `queue_steer` in `session/steering.py`) and are injected into the model transcript only at the next provider-round boundary. The `steering_injected` receipt only means the message was inserted into the transcript — not that the model finished acting on the correction (comment at `acp_client_requests.py:144-147`). While the turn is busy, other follow-up messages can only be queued or wait for the turn to end (`acp/acp_collaboration_dispatch.py:108`: "session is busy; queue a message or wait for the parent turn"). The user experiences a wait, or is asked to continue manually.

2. **Guidance copy is insufficient; the button goes to the wrong place.** The button on the Overview page's "③ Enable Agent Harness" step only navigates to BYO's own integration page (`Core/ui/overview_page.mjs:179` `onNavigate('integration')`, landing on the Crew section of BYO's settings page, `Core/ui/index.mjs:555`) — it **cannot jump to KiroCrew host's "Agent Harness" settings page**. The copy is just one hint: "Select kiro-byo in Crew's Agent Harness settings." (`locales/en.json`, key `setup.harness_select`); the user must find the host setting themselves.

3. **The SDK has no host navigation capability.** BYO's Crew panel UI only uses `useTheme` from CrewSdk (`Core/ui/index.mjs:21`); the whole integration contains no host-settings navigation call. The button's inability to reach the host settings page is an SDK capability limit, not an oversight. (The SDK's full capability list is whatever the KiroCrew host ships; BYO cannot verify every host interface — marked unverified where it applies.)

### Impact

- New users following the three-step setup (Provider, Integration, Agent Harness) get stuck at step three: the button cannot reach the host settings page.
- Mid-conversation messages and corrections must queue until the turn ends; stacked on top of Issue 1, the overall experience is "stop-and-go".

### Planned direction (not implemented)

- Better guidance copy: spell out the full host settings path (KiroCrew Settings → Agent Harness → kiro-byo), or provide copyable instructions; one-click navigation would need host navigation capability or a host-side change.
- Queue visibility: show clearly in the dialog that "a message is queued and will be handled after the current turn", with an option to interrupt and handle it immediately.

---

## Related archives

- `D:\APP\KiroCrewData\scratch\auto_continue_design.md`: feasibility conclusions and the "auto-continue within the same prompt" design (paused, not implemented).
- `D:\APP\KiroCrewData\scratch\agent_limit_practices.md`: comparison of per-turn limits and auto-continue practices across OpenAI / Anthropic / Google / Cursor / xAI / Kiro.
