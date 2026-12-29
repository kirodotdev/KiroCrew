# Claim-push: event-driven caller identity for pooled MCP stubs

The claim push is the primary identity-repair path; the recaller poll remains as a
fallback, so both designs below are live behaviour.

## Problem

gatewayd stamps a caller identity (`_meta.kirocrew.caller`) on every MCP call
it forwards, so pooled backends know which session is calling. That identity
comes from one place: the `register` frame each stub sends when it connects.
No `session_key` on the register means every call from that connection is
anonymous.

Warm-pool runtimes register before any session owns them, so their key is
empty. The recaller repaired this by polling for
`session_pid_<pid>.txt` — but only for 180 s. Pool runtimes routinely idle
longer than that before being claimed; after the budget expired, the
connection stayed anonymous for life. Observed blast radius of an empty
caller:

- `spawn_run` records `parent_session=""` → subagent completion events fall
  back to notification-only (main agent never wakes),
- the FE "N agents running" indicator cannot attribute the subagent to its
  owning session (and historically ghost-attributed it to whatever session
  was active),
- pooled state-mutating tools (`learn_add`, memory writes) are refused.

A second, documented limitation: the recaller only handles the key's *first*
appearance. Re-claiming a pool runtime for a different session left the
caller stale.

## Design

The claim event — "session S now owns runtime PID P" — is born in the main
gateway process at warm-pool `rekey()` time, with both the session key and
the PID in hand. Claim-push makes the knower push instead of having the
downstream stub poll:

```
Pull (old): gateway rekey() ──write──> session_pid_<pid>.txt <──poll×180s── stub ──recaller──> gatewayd
Push (new): gateway rekey() ─────────────────── claim frame ───────────────────────────────> gatewayd
```

1. **Register carries `ancestor_pids` and, for gateway-injected entries,
   `stub_session_token`** (`stub_register.py`). The ancestor chain is nearest first. It
   matters because the PID recorded for a runtime can sit several layers above
   the stub's immediate parent. The token names one ACP session on a runtime
   that may host several; without it a shared-session sub-agent is
   indistinguishable from its parent by process ancestry alone.
2. **gatewayd indexes each connection under every usable ancestor PID**
   (`_CONN_INDEX: pid → {_StubConn}`; `daemon/identity.py`). It merges the stub's
   register-time chain with the host chain derived from the kernel-attested peer
   PID, so PID namespaces cannot make every claim miss. `_StubConn` stores the
   caller, per-PID start tokens, and the optional session token; the forward
   loop re-reads the caller per frame.
3. **The gateway pushes a claim on rekey** (`claim.py`, hooked into
   `AcpClient.rekey` and `AcpSessionProvider.rekey` in
   `acp/session_provider.py`): a one-shot connection sends
   `{"type": "claim", "pid": P, "pid_start_id": T, "stub_session_token": U,
   "caller": {...}}` and reads one ack. `pid_start_id` is the runtime's process
   start token (`platform_compat.get_process_start_id`; `None` where
   unavailable). The session token is omitted for legacy/tokenless runtimes.
   The token read, and an agent binding's token and confinement-tier reads, run
   off the loop on their own pool (`claim_pool.claim_executor`, `mc-claim`), not
   the teardown pool, so wedged teardown work cannot spend a claim's budget.
   The first claim or binding builds that pool on a worker thread
   (`claim_pool.warm_claim_pool`), so the build's thread starts never run on
   the loop. When that pool cannot run the work (the host refuses it a
   thread, `RuntimeError` or `MemoryError`, or it refuses new work after
   shutdown at exit), the claim logs at WARNING and returns `False`, as an
   unanswered claim does, and the next claim retries it. A binding's
   confinement-tier read then runs again on the loop's default executor, and
   a tier neither pool can read counts as confined.
   Started from sync `rekey()` (`schedule_claim`), bounded at 5 s, no-ops
   cleanly when preconditions are missing. `rekey()` returns the claim task and
   the signed-mapping publication, and the warm-pool claim in `get_or_create`
   awaits both (`await_rekey_handoff`, bounded at twice the claim budget)
   before it hands the session out: until the claim lands, gatewayd stamps the
   runtime's previous session on the token's stubs, so a write in that window
   would be recorded against it. The per-turn `reclaim()` is not awaited. The
   ack is one of three: `claimed` returns `True` and logs at INFO when it
   retargeted a connection (`updated` above 0), at DEBUG when it retargeted
   nothing (`updated` 0: every connection already carried the claimed
   identity, the usual answer to the per-turn `reclaim()`, or gatewayd skipped
   it and logged that itself); `claim-noop` (accepted,
   binding recorded, no connection indexed under the PID yet, which is the
   usual first answer because the claim is pushed before the session's stubs
   register) returns `False` but logs at INFO, because it is the expected
   ordering; `claim-rejected`, an empty reply or a malformed one return
   `False` and log at WARNING. A pid-index wedge is not
   a per-claim signal but an aggregate one: every claim on the host answering
   `claim-noop` with no `claimed` ever following.
4. **gatewayd applies the claim** (`_apply_claim`). It records the token binding
   even when no stub has registered yet. Among connections indexed under P, a
   token-bearing claim retargets a connection with the same token, and a
   tokenless one only while P hosts a single live session; on a runtime serving
   several sessions a tokenless connection cannot be attributed on PID alone, so
   its identity is cleared and its subscriptions evicted (audited as denied) until
   a claim carrying its own token names it. A connection positively naming
   another session is left alone. A
   tokenless claim retains the legacy PID-wide behavior. Definite process-start
   token mismatches are skipped and audited. Each caller change is SEL-audited
   (`mcp-gateway.caller-claim`), and idempotent re-claims are silent.

## Trust model

- The stub-initiated `recaller` stays **deny-by-default**: it may only move a
  key-less connection to a valid identity — a compromised stub must not pivot
  an existing identity.
- The gateway-initiated `claim` may **replace** an existing identity, but a
  session token narrows replacement to that session's connections (plus legacy
  tokenless connections on a runtime that hosts a single live session). The
  local transport's positive same-principal check comes first: Linux
  `SO_PEERCRED`, macOS `LOCAL_PEERCRED`, or the Windows named-pipe
  owning-process SID. POSIX mode bits and the Windows owner-only DACL are
  defense in depth. Same user is not enough on its own: gatewayd accepts a
  `claim` (and an `abort`) only from its owning gateway or its exec successor,
  or from a sender whose frame carries a valid `control_proof`, an HMAC over
  the frame under a subkey of `token_signing.key` that the Linux namespace
  and macOS Seatbelt backends hide from agent processes at every tier (`daemon/control.py::_control_sender_refusal`,
  `mcp_gateway/control_proof.py`). Any other claim gets `claim-rejected` and
  is audited as denied. A daemon started without `--owner-pid`, or a platform
  with no peer-pid mechanism, keeps the same-uid gate alone.
- Malformed claims (non-int pid, pid ≤ 1, empty/missing session key) update
  nothing and are audited as denied.
- A claim naming a **recycled PID** never lands on the pre-recycle
  connection: the per-connection start-token check above is the guard. This
  is a correctness/attribution boundary, not a principal boundary.

## Fallback

The recaller poll is retained for claim-frame loss and gatewayd restarts
(a restart empties `_CONN_INDEX`; stubs reconnect and re-register, and a
still-key-less register restarts the poll). Only a stub whose register carries
no `stub_session_token` runs it: gatewayd refuses every recaller on a
token-carrying connection, which claim-push alone names. The poll's 180 s
deadline is replaced by unbounded polling with interval backoff
(1.5 s → 30 s cap), so it can never
permanently strand a connection while costing a long-idle pool stub one
identity probe per 30 s.

## Interaction with transparent respawn

A backend death re-binds the stub connection to a fresh backend
(`_respawn_backend_for_stub`). The caller lives on the *stub connection*
(`_StubConn`), which survives the rebind — identity is preserved without any
claim-path involvement.

## Files

- `src/kiro_crew/mcp_gateway/claim.py` — frame builder + sender (stdlib-only)
- `src/kiro_crew/mcp_gateway/daemon/identity.py` — `_StubConn`, `_CONN_INDEX`;
  `daemon/control.py` — `_apply_claim`, claim first-frame dispatch;
  `daemon/connection.py` — per-frame caller pickup
- `src/kiro_crew/mcp_gateway/stub_register.py` — `ancestor_pids` on register;
  `src/kiro_crew/mcp_gateway/stub.py` — unbounded backoff recaller
- `src/kiro_crew/acp/client_lifecycle.py`, `src/kiro_crew/acp/session_provider.py` —
  `rekey()` claim hooks
- `test/test_mcp_gateway_claim.py` — functional + unit coverage
