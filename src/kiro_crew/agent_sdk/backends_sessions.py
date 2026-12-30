"""Which process serves a harness's sessions, and whether a session is shared, evicted,
restored or forked.

The shared runtime and the direct client path, subagent session sharing, teardown
that evicts, starts answered one at a time, and the restore verbs: harness-owned
records, a load result without modes, ``session/resume``, and a fork point.

One of the owners of the harness vocabulary in :mod:`kiro_crew.agent_sdk.backends`,
which re-exports every name defined here and is the import path callers use. Like that
module it is a leaf: nothing here imports ``kiro_crew.acp``, ``kiro_crew.config`` or
``kiro_crew.platform`` at module scope. ``scripts/check_harness_parity.py`` lists this file
in ``VOCABULARY_PATHS``, which is what lets its ``ACP_BACKEND*`` names be defined here.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKEND_STRANDS,
)

# Backends whose single process can host N concurrent ACP sessions (AcpRuntime
# demux) AND whose shared subagent session can be CONTINUED after the conversation
# that spawned it ends. claude-agent-acp runs through AcpClient (one process per
# session) and is not a member.
#
# What survives is the PERSISTED THREAD, never a resident session. Teardown closes:
# a subagent session left alive on the shared process after its parent ends is a
# memory leak, and on codex an expensive one -- each resident session carries the MCP
# fleet ``codex`` starts from its own config, measured at roughly 44 processes and
# 2751 MB for one session. So a member's teardown disposes the in-memory session, and
# ``spawn_continue`` re-reaches the conversation by loading the record the host kept.
# Membership therefore asks one question: after this backend's teardown verb, can a
# restore (``session/load``, or ``session/resume`` for a member of
# ``ACP_BACKENDS_RESUME_WITHOUT_LOAD``) still bring the thread back?
#
# kiro-cli answers yes with a transcript Crew holds under ``<kiro home>/sessions/cli``
# that ``_kiro.dev/session/terminate`` leaves on disk.
#
# codex-acp answers yes with a thread ``codex`` persists under ``CODEX_HOME``, and
# the answer is MEASURED rather than argued -- measured on codex-acp 1.11.0 against codex
# 0.154.0, one real adapter (the load half re-measured on 2.2.2, below):
#
#   * ``session/close`` (a request) evicts: the sessionId stops answering. That is
#     the same fact ``ACP_BACKENDS_SESSION_EVICTION`` records, and it is unchanged.
#   * ``session/load`` on that closed id SUCCEEDS, replays the conversation, and the
#     session then answers a question about the first turn.
#   * the same load succeeds from a RESTARTED adapter process over the same
#     ``CODEX_HOME`` -- the shape a continuation actually takes, since the runtime
#     that served the subagent is usually gone by then. Token accounting confirms
#     the context came from the thread rather than the prompt: the recall turn spent
#     330 input tokens against 9786 cached-read.
#   * ``session/delete`` archives the thread and a load then refuses, so release has
#     a verb that genuinely disposes.
#
# ``ACP_BACKENDS_HARNESS_OWNED_SESSIONS`` is what carries that restore: codex
# resolves a load from the sessionId alone, with no Crew-side transcript to check.
# What is measured where, because the halves have different reach.
# ``test_real_codex_acp_session_close_evicts`` carries the ``real_adapter`` marker, so
# the contract lane runs it on a pinned adapter and an adapter bump that stops
# ``session/close`` evicting goes red there. The RESTORE half is in the lane too:
# ``test_real_codex_acp_closed_session_loads_again`` runs real turns against a
# loopback model, closes, and restores with ``session/resume`` (the verb Crew sends
# codex) in the same and in a restarted adapter, and the next turn's model request
# carries the first turn. ``session/delete`` and the recall
# ANSWER stay with the opt-in ``test_real_codex_acp_load_after_close_restores``.
#
# KAS answers yes with the record its engine keeps after ``session/close``. Its
# teardown verb is ``_kiro/session/delete``, which removes the record, so a shared
# sub-agent's teardown never sends it: ``AcpSessionProvider.shutdown`` destroys the
# handle inside ``keep_record_on_teardown`` whenever the transcript is kept and the
# runtime ``can_release()``, so the session leaves with ``session/close`` (the verb
# a shared KAS chat's teardown already sends), and the tombstone pruner deletes the
# record once no other run folder holds it back. Measured on the kiro-cli 3.6.2 relay (engine
# ``@kiro/agent`` 0.66.127) by ``test_kas_subagent_sharing_real.py``: sessions on
# one process each reach their own same-named per-session MCP server; a close stops
# only the closed session's server; the same process and a restarted one load the
# closed session, and the next turn recalls the first. Membership is necessary,
# not sufficient: the process in hand must qualify as well
# (``acp.kas_subagent_sharing.runtime_hosts_subagents``: close advertised, engine at
# or above the chat-sharing floor, no machine mode, no chat lease), or its
# sub-agents keep the dedicated path.
#
# opencode is not a member: one binary serves one session over its own stdio pipe,
# so there is no second session to share.
# pi is not a member: Crew spawns one ``pi-acp`` process per session over its own
# stdio pipe, so there is no second session to share.
# goose is not a member: it is not served by ``AcpRuntime`` (see
# ``ACP_BACKENDS_ACP_RUNTIME``), so Crew opens one goose process per session and
# there is no second session to share.
#
# deepseek is not a member, and here the limit is CREW's driver rather than the
# harness. The harness multiplexes: one connection carries several independent
# sessions, ``session/close`` disposes only the addressed one, and a closed session
# stays listable and resumable. What it is not served by is ``AcpRuntime``, the only
# demux Crew has -- see ``ACP_BACKENDS_ACP_RUNTIME`` -- so Crew opens one process per
# session and there is no shared session to persist. A harness capability Crew cannot
# reach is recorded here rather than claimed.
ACP_BACKENDS_SESSION_SHARING = frozenset({ACP_BACKEND_KIRO, ACP_BACKEND_CODEX, ACP_BACKEND_KAS})

# Backends a top-level DASHBOARD CHAT slot may share a runtime on, behind the
# off-by-default ``runtime_fabric`` feature preview. Deliberately SEPARATE
# from ``ACP_BACKENDS_SESSION_SHARING`` above (harness-parity H6): serving several
# SUBAGENT sessions on one process does not establish that a top-level chat may
# share one, because the two teardowns differ and it is the CHAT teardown whose
# safety this set asserts. A chat leaving a shared process must evict only its own
# session and keep its resume record.
#
# KAS: the shared teardown evicts with ``session/close``, which keeps the stored
# record (``AcpRuntime.evict_session``); the delete verb is never sent for a shared
# chat. Membership here is necessary, not sufficient: a KAS start may share only
# when the engine its route runs is at or above ``KAS_CHAT_SHARING_MIN_ENGINE``
# (``@kiro/agent`` 0.66.104), which admits one turn per session itself, runs
# turns of different sessions in parallel, and names the session on every
# ``session/update`` (``acp.chat_runtime_sharing.kas_chat_sharing_ready``).
#
# codex: the shared teardown ends the session with the harness's own teardown
# verb, ``session/close``, which evicts the thread and keeps its rollout under
# ``CODEX_HOME``; a shared chat's rollout is never deleted by Crew
# (``delete_disposable_record`` runs for incognito and temporary sessions, which
# never share, and for Crew's own background one-liners). codex-acp keeps one thread per session on its one
# ``app-server`` and runs their turns in parallel, so a chat waits for no other
# chat. The lane covers both, through the verb Crew sends:
# ``test_codex_chat_runtime_sharing_real.py``.
#
# claude: one claude-agent-acp process serves each shared session with its own
# ``claude`` child, and runs their turns in parallel; ``session/close`` ends one
# session and keeps its transcript, which ``session/load`` replays. claude is not
# served by ``AcpRuntime`` otherwise, so a claude chat moves onto it ONLY when it
# shares (``ACP_BACKENDS_SHARED_RUNTIME_ONLY_FOR_CHATS`` below), and its own setup
# -- the settings seed, the starting-mode pin, the session's identity -- is done
# per session by ``ClaudeHarness``.
#
# goose: one ``goose acp`` process keeps an agent per session and runs their turns
# in parallel (goose 1.57.0: a 60 s command in one session, the other answering in
# 0.02 s); ``session/close`` drops one session and keeps its record, which
# ``session/load`` restores on the same process. Like claude it is served by
# ``AcpRuntime`` only for a chat that shares, and ``GooseHarness`` reads each
# session's mode back and holds it there. A goose Side Chat never shares: its goose
# home is a process-wide setting.
#
# deepseek: one ``dsh --profile acp`` process keeps a record per session, runs their
# turns in parallel (dsh 0.2.2-rc.5: a 50 s command in one session, the other
# answering in 0.12 s) and mounts each session's MCP servers on that session alone;
# ``session/close`` keeps the record, which ``session/resume`` restores on the same
# process. Like claude and goose it is served by ``AcpRuntime`` only for a chat
# that shares; Crew's gate is composed into the process once, and
# ``DeepseekHarness`` keeps each session's tripwire ledger. A deepseek Side Chat
# never shares: its read-only proof is a process-wide reading.
#
# kiro-cli is NOT a member although it shares subagent sessions: some of its
# session-control frames (compaction, ``/clear``, an agent switch) name no
# session, so chats sharing one kiro-cli process would have to take turns to keep
# each frame's owner unambiguous, and a shared chat must never wait for another
# chat. Every other backend is out because it is not served by ``AcpRuntime``
# (one process per session).
#
# The members are the keys of ``CHAT_RUNTIME_SHARING_HARNESSES`` just below, so
# letting a harness share chats is one row there.
ACP_BACKENDS_CHAT_RUNTIME_SHARING = frozenset(
    {
        ACP_BACKEND_KAS,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_DEEPSEEK,
    }
)

# Members of ``ACP_BACKENDS_CHAT_RUNTIME_SHARING`` that ``AcpRuntime`` serves only
# for a chat that shares: every other session of theirs keeps its own process on
# ``AcpClient``. A chat start asks the placement first and takes the shared runtime
# only when it got one (``providers.acp_lifecycle.start``).
ACP_BACKENDS_SHARED_RUNTIME_ONLY_FOR_CHATS = frozenset(
    {ACP_BACKEND_CLAUDE, ACP_BACKEND_GOOSE, ACP_BACKEND_DEEPSEEK}
)

# One row per member of ``ACP_BACKENDS_CHAT_RUNTIME_SHARING``: the backend and the
# default of its own switch under the preview (``agent.chat_runtime_sharing_harnesses``,
# Settings > Developer > Feature previews > Runtime Fabric). KAS defaults on:
# it shared before the per-harness switches existed, so an upgrade keeps it
# sharing. codex, claude, goose and deepseek default off: they are new to chat
# sharing, so an operator turns each on deliberately. ``test_chat_runtime_sharing``
# pins that the keys equal the set.
CHAT_RUNTIME_SHARING_HARNESSES: Mapping[str, bool] = MappingProxyType(
    {
        ACP_BACKEND_KAS: True,
        ACP_BACKEND_CODEX: False,
        ACP_BACKEND_CLAUDE: False,
        ACP_BACKEND_GOOSE: False,
        ACP_BACKEND_DEEPSEEK: False,
    }
)

# ── What the runtime fabric asks of a harness (read only with the fabric on) ──
#
# A row in ``CHAT_RUNTIME_SHARING_HARNESSES`` lets a harness share dashboard chats
# with the fabric off. With it on, the harness also needs what was RECORDED for it
# below, and one without a recording keeps an engine per session with a refusal code
# that names what is missing (``acp.chat_runtime_sharing_fabric``). So a new row above
# works as it is; there is no list of exceptions to edit.

# Harnesses whose ONE process keeps two sessions' MCP servers of the SAME name apart.
# Crew mounts its servers under the same names in every session, each with that
# session's own token, so a harness that kept one server per name would answer one chat
# through another chat's server.
#
# Recorded with two sessions on one process, each mounting a server of one name with
# its own argv and environment: every call, one at a time and both at once, reached the
# calling session's own server process, and so did a call after one session was closed
# and restored. claude-agent-acp 0.94.0 and 0.115.0, codex-acp 2.3.0 and 2.15.0, goose
# 1.57.0 and 1.63.0, dsh 0.2.0-rc.2 and 0.2.2-rc.5; the Real Adapter Contract lane repeats
# it on its pins (``test_real_adapter_harness_probe.py``). KAS 0.66.127, not kiro-cli:
# ``test_kas_subagent_sharing_real.py``.
ACP_BACKENDS_SAME_NAME_MCP_PER_SESSION = frozenset(
    {
        ACP_BACKEND_KAS,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_DEEPSEEK,
    }
)

# Harnesses whose cron runs, app turns and workflow steps may share a process, as chats
# do. A harness outside it shares dashboard chats only, as with the fabric off.
#
# Recorded through a gateway with the fabric on. Two cron runs on one process: the first
# to finish left while the other's tool call was running. That call and the next one were
# answered, the leaver's own MCP server ended with it, the last to leave ended the
# process, and the chats open on another process were not touched. Eight workflow steps,
# two or three to a process: each step's calls reached its own server, and the processes
# ended with the run. KAS 0.66.117, goose 1.63.0, claude-agent-acp 0.115.0,
# codex-acp 2.15.0 and dsh 0.2.2-rc.5. Two codex facts: a session's MCP servers outlive its
# ``session/close``, so a codex process takes nobody new once one session has left
# (``chat_closes_on_departure``), and a start waits while a neighbour calls a server both
# declare alike, so each session's launches are made its own (``acp.codex_session_fabric``).
# One goose fact: it never reads the spec's shell and write allowlists, so two cron runs
# on one goose 1.63.0 process were recorded with a listed and an unlisted command and
# write each, also with the user's ``permission.yaml`` allowing both tools: what the spec
# does not list was refused, as on a process each (``acp.goose_session_fabric``).
# kiro-cli shares no chats, so it is in none of these sets.
ACP_BACKENDS_SHARED_UNATTENDED_SESSIONS = frozenset(
    {
        ACP_BACKEND_KAS,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_DEEPSEEK,
    }
)

# The oldest release of each harness that was recorded sharing a process. An engine that
# reports an older one, or none, serves the session that started it and no other. KAS is
# not here: its floor is the engine its route runs, judged before the spawn
# (``chat_runtime_sharing_fabric.KAS_CHAT_SHARING_MIN_ENGINE``).
CHAT_SHARING_MIN_VERSIONS: Mapping[str, tuple[int, int, int]] = MappingProxyType(
    {
        ACP_BACKEND_CODEX: (2, 3, 0),
        ACP_BACKEND_CLAUDE: (0, 94, 0),
        ACP_BACKEND_GOOSE: (1, 57, 0),
        ACP_BACKEND_DEEPSEEK: (0, 2, 0),
    }
)

# Harnesses that take per-session names for their stdio MCP servers and start each one
# at its first use (``acp.kas_mcp_session_scope``, ``acp.kas_mcp_list_ask``). KAS keys a
# server it shares between sessions by its launch, so an equal launch is made unequal.
# Every other harness, kiro-cli included, mounts per session already.
ACP_BACKENDS_SCOPED_LAZY_MCP = frozenset({ACP_BACKEND_KAS})

# Harnesses whose idle session leaves its process before the idle timeout and is loaded
# back by its next turn (``session_idle_clock.hibernate_limit``). KAS keeps a closed
# session's record and restores it with ``session/load``. kiro-cli ends its own idle
# sessions.
ACP_BACKENDS_IDLE_HIBERNATION = frozenset({ACP_BACKEND_KAS})

# Harnesses whose emptied shared process is kept for the next chat
# (``runtime_spare.keep``). A KAS start signs in and loads its engine, the wait a spare
# saves; it holds no session of the chats that left. No kiro-cli chat shares a process.
ACP_BACKENDS_WARM_SPARE = frozenset({ACP_BACKEND_KAS})

# Harnesses whose processes Bots share: everything a Bot is reaches the process per
# session. On KAS each ``session/new`` carries the session's own agent
# (``customAgents``), MCP array and stub token (so its memory stub, App tools and member
# dispatch are its own) and its own ``member_context`` projection, permission requests
# route back by ``sessionId``, and ``resolve_spawn`` reads no member input. A mirrored
# host (codex and the rest) confirms a member projection against the PROCESS's member
# flag, so it keeps the Bot in the sharing key. A kiro-cli chat shares no process.
ACP_BACKENDS_BOT_SHARED_RUNTIME = frozenset({ACP_BACKEND_KAS})

# Backends served by AcpRuntime + AcpSessionHandle — the kiro-agent family
# (kiro-cli and KAS) whose single process hosts N sessions via demux.
# claude-agent-acp runs one AcpClient per session and is NOT a
# member. Membership drives the shared runtime start path and the kiro-family
# spawn conventions: members read the cli.json effort/tool-search overlay and
# receive effort at spawn, whereas claude applies it via a live push after the
# session is ready. Stated as opt-in membership (harness-parity H5/H6) so the
# four sites that mean "kiro or kas" say so positively rather than as
# ``not is_claude_backend`` — an inference that silently captures every harness
# added later. This is a SUPERSET of ACP_BACKENDS_SESSION_SHARING: running on
# AcpRuntime is necessary for session sharing but not sufficient (KAS runs here
# yet is excluded from sharing until keep-aware teardown lands).
# opencode is not a member: it is spawned per session and reads none of the
# kiro-family cli.json overlay, so it takes the AcpClient path.
# pi is not a member for the same reason: one ``pi-acp`` process per session, no
# cli.json overlay, the AcpClient path.
#
# deepseek is not a member, and it is the first harness excluded here whose own
# protocol would support membership: one of its connections carries several
# independent sessions. ``AcpRuntime`` is not a general multiplexer, though -- it
# carries the kiro-family spawn argv, the cli.json effort and Tool Search overlay,
# and the ``_kiro/*`` auth and delete verbs -- so serving this harness from it means
# a demux that is not kiro-shaped, which is its own work. It takes the AcpClient
# path, one process per session, until that exists.
#
# ``ACP_BACKEND_CODEX`` IS a member, and it is the first one that is not
# kiro-shaped. It earns membership on the two facts a shared process needs, both
# captured off a live ``codex-acp`` 1.11.0 against a real ``codex`` build:
#
# * one adapter process serves N sessions and keeps them apart. Two
#   ``session/new`` calls on one connection return distinct ids, and across a
#   prompt on one of them every ``session/update`` notification carries that
#   session's id -- none leaks to the other.
# * the adapter itself does not grow with sessions: 103 MB at zero sessions and
#   85 MB at eight. The growth is in ``codex app-server``, and it is gentle
#   (+14 MB per session on a minimal config, +37 MB with a host MCP registry).
#
# These two facts are not re-measured on the Real Adapter Contract lane's pin
# (``test/real_adapters/package.json``).
#
# What it does NOT bring is the kiro-family spawn convention: it reads no
# cli.json overlay and takes effort through ``session/set_config_option``. That
# is why membership here is a statement about the TRANSPORT and nothing else --
# every kiro-family convention is its own set, and codex is absent from each.
ACP_BACKENDS_ACP_RUNTIME = frozenset({ACP_BACKEND_KIRO, ACP_BACKEND_KAS, ACP_BACKEND_CODEX})

# Backends ``AcpClient._spawn`` can construct a session for directly: kiro (the
# resolve-and-exec branch a backend with no process adapter falls through to)
# plus the five with an entry in ``kiro_crew.acp.harness._PROCESS_ADAPTERS``.
# A POSITIVE allowlist, not "every backend except kas/codex": a future backend
# added to ``BASELINE_SELECTABLE_BACKENDS`` with no arm here must fail closed
# (report not-spawnable) rather than silently fall to the kiro-cli branch under
# its own identity the way kas and codex do today -- the exact bug this fact
# exists to let a caller avoid.
# mimocode is a member: ``MimoCodeLaunch`` is its entry in ``_PROCESS_ADAPTERS``.
ACP_BACKENDS_ACP_CLIENT_SPAWNABLE = frozenset(
    {
        ACP_BACKEND_KIRO,
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_OPENCODE,
        ACP_BACKEND_MIMOCODE,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_PI,
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_COPILOT,
        ACP_BACKEND_STRANDS,
        ACP_BACKEND_ANTIGRAVITY,
    }
)

# Backends whose teardown verb actually EVICTS the session from the adapter's own
# session map, freeing what it held.
#
# Running on a shared process (``ACP_BACKENDS_ACP_RUNTIME``) is not that claim. A harness can
# multiplex perfectly and still have no verb that disposes one session, and the
# difference only shows on a process that outlives many sessions: every
# non-evicting teardown leaves its session addressable and its context resident,
# so the adapter grows without bound at whatever rate sessions are created.
#
# kiro-cli and KAS are members: their teardown verbs (``_kiro.dev/session/terminate``
# and ``_kiro/session/delete``) remove the session from the process.
#
# codex is a member on captured evidence. Crew's teardown verb for it is the
# standard ``session/close``, sent as a request; measured live against codex-acp
# 1.11.0, the adapter answers it with ``{}`` and afterwards the same sessionId
# stops answering ``session/set_config_option`` -- the session is gone from the
# process, while the Codex thread's own record survives (evict, not delete). The
# contrast on the same wire is ``session/cancel``: after it the same oracle keeps
# answering and a further ``session/prompt``'s ``cachedReadTokens`` shows the
# context resident, so ``cancel`` interrupts a turn and is not a teardown, and a
# harness sending it as one is correctly excluded here. The harness docstring on
# ``CodexHarness.teardown`` carries the full measurement, and a gated live test
# repeats it on every install that has the adapter.
#
# Read by every path that creates and destroys sessions on a shared process, and
# that is why membership is one fact rather than one gate per caller:
# :func:`kiro_crew.session._bg_runtime_backends` (background handles -- title
# generation, suggestions, folders, nav -- each taking an ephemeral sessionId many
# times per conversation), ``AcpSessionProvider.new_conversation`` (warm pooled
# reuse, resetting at the rate a workflow's steps run), and the entitlement probe
# in ``AcpRuntime`` (a throwaway session per unavailable-model pick). A harness
# whose teardown does not evict leaks one session on every one of those paths, at
# rates the operator never controls; a harness in this set frees it on each.
#
# An opt-in set rather than a subtraction at any call site, for the reason every
# capability set is opt-in (harness-parity H6/H7): a harness added later and
# spelled as "not <some host>" would inherit an eviction guarantee it has never
# demonstrated, and the operator who never opted into it is the one who finds the
# adapter growing. Membership is earned by a measured teardown, not by default.
#
# Each member cites a live capture whose replay snapshot shows the same id live
# before the teardown and 'not found' after it, at the releases kiro-cli 2.35.1
# installs: kiro-cli 2.35.1 ``test/fixtures/acp_frames/kiro/session-evict-live.jsonl``
# (set_mode, then ``_kiro.dev/session/terminate``, then set_mode -> -32603 Session
# not found); KAS 0.66.70 ``test/fixtures/acp_frames/kas/session-evict-live.jsonl``
# (set_mode, then ``_kiro/session/delete`` -> success, then set_mode -> -32000 not
# found); codex-acp 2.15.0 ``test/fixtures/acp_frames/codex/session-evict-live.jsonl``
# (set_config_option, then ``session/close`` -> {}, then set_config_option -> Session
# not found). The real-adapter lane's live test is the anti-drift guard; these
# captures are the replayed record.
ACP_BACKENDS_SESSION_EVICTION = frozenset({ACP_BACKEND_KIRO, ACP_BACKEND_KAS, ACP_BACKEND_CODEX})

# Backends on their own ``AcpClient`` whose process starts a fresh conversation in
# place: ``AcpClient.new_conversation`` opens a new session on the same process and
# ends the old one with the harness's teardown verb (``session/close`` on claude,
# ``_kiro.dev/session/terminate`` on kiro), instead of a kill and respawn. Read only
# by that method, which a reused workflow-pool worker, a consolidation pass and the
# shared background session reach through ``AcpProvider.new_conversation`` and the
# knowledge pool's ``AcpWorker`` calls directly. A non-member raises: the background
# session then keeps its conversation, and every other caller takes its
# kill-and-respawn fallback.
# ``ClaudeAcpClient`` runs claude's own session setup and the base client runs the
# cold start's setup without ``initialize``, so a further member brings its harness's
# setup steps with its capture. KAS is not a member: it never runs on its own
# ``AcpClient``, and ``AcpSessionProvider.new_conversation`` resets it on the shared
# runtime.
#
# Each member is in on a live capture of two ``session/new`` on one process, then
# "not found" for the ended id while the second still answers: claude-agent-acp
# 0.115.0 ``test/fixtures/acp_frames/claude/new-conversation-live.jsonl``
# (``session/close`` -> {}, then set_mode -> -32002 Resource not found, and the
# first session's Claude Code process had exited); kiro-cli 2.36.0
# ``test/fixtures/acp_frames/kiro/new-conversation-live.jsonl``
# (``_kiro.dev/session/terminate`` -> {}, then set_mode -> -32603 Session not found).
ACP_BACKENDS_CLIENT_NEW_CONVERSATION = frozenset({ACP_BACKEND_CLAUDE, ACP_BACKEND_KIRO})

# Backends whose process answers ``session/new``, ``session/load`` and
# ``session/set_mode`` one at a time, so a session start sent while one of those is
# unanswered spends its budget waiting for it. Membership decides only whether a
# timed-out start's error names the requests it was sent behind
# (``AcpRuntime._one_at_a_time_ahead``); nothing is sent differently.
#
# kiro-cli is a member on measurement: on 2.26.1, four ``session/new`` sent at once
# on one process, each injecting a server that never answers ``initialize``,
# returned at 31 / 61 / 91 / 121 s, and a ``session/new`` sent during a slow
# ``set_mode`` returned only when the ``set_mode`` did. Its ACP handlers await those
# requests inside the connection's dispatch loop.
#
# KAS and codex are NOT members: neither has been measured, so a start that
# overlaps another on them is not claimed to have waited for it.
ACP_BACKENDS_SERIAL_SESSION_STARTS = frozenset({ACP_BACKEND_KIRO})

# Backends that keep their OWN session records and resolve a resume from the
# ``sessionId`` alone. For a member there is no Crew-side transcript to check
# before ``session/load`` and no ``_kiro.dev/session_file`` to send with it; a
# non-member is the kiro family, whose transcript Crew holds under
# ``<kiro home>/sessions/cli`` and pre-checks so a missing file falls back to a
# fresh session rather than a failed load. A SET rather than a chain of identity
# tests on the resume path: that path is shared with kiro-cli, and harness-parity
# H13 keeps it free of conditionals added in service of an adapter -- a harness
# added later is one member here, not one more ``elif`` there.
#
# codex's restore is asserted in the Real Adapter Contract lane; see
# ``ACP_BACKENDS_SESSION_SHARING``.
#
# pi is a member: pi-acp advertises ``loadSession`` and resolves a ``session/load``
# from the id alone through its own session map, replaying the conversation as
# ``user_message_chunk`` / ``agent_message_chunk`` updates before answering
# (``test/fixtures/acp_frames/pi/session-load-live.jsonl``).
#
# copilot is a member: Copilot CLI 1.0.100 advertises ``loadSession`` and, in a
# SECOND process, resolved a ``session/load`` from the id alone, replaying the
# conversation as ``user_message_chunk`` / ``tool_call`` updates before answering
# with ``configOptions`` and ``modes``; the next prompt answered out of the restored
# history (``test/fixtures/acp_frames/copilot/session-load-live.jsonl``). The
# restored session came back with ``allow_all`` as it was LEFT -- ``on`` after a
# ``/allow-all on`` -- which is why the routing write runs after a load too. It is
# NOT in ``ACP_BACKENDS_LOAD_WITHOUT_MODES``: that same load answer carries ``modes``.
# mimocode is a member on a capture: a second ``mimo acp`` process answered
# ``session/load`` for the first one's id from the id alone, replayed the
# conversation, and answered a question only that history held
# (``test/fixtures/acp_frames/mimocode/session-load-live.jsonl``). Its load result
# carries ``modes``, so it is NOT in ``ACP_BACKENDS_LOAD_WITHOUT_MODES``.
ACP_BACKENDS_HARNESS_OWNED_SESSIONS = frozenset(
    {
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_OPENCODE,
        ACP_BACKEND_MIMOCODE,
        ACP_BACKEND_PI,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_COPILOT,
        # strands persists each session under the directory Crew names (its gate
        # module's ``session`` option) and restores it on ``session/load`` by id:
        # ``test/fixtures/acp_frames/strands/session-load-live.jsonl``.
        ACP_BACKEND_STRANDS,
        ACP_BACKEND_ANTIGRAVITY,
    }
)

# Backends where a FINISHED subagent run is shown to go on with its context: the
# set behind the card's "A subagent chat can be picked up later" line. Crew keeps a
# finished run and ``spawn_continue`` restores it on the dedicated arm with
# ``session/load`` (``session/resume`` for ``ACP_BACKENDS_RESUME_WITHOUT_LOAD``):
# from Crew's transcript for the kiro family, from the harness's own records for
# ``ACP_BACKENDS_HARNESS_OWNED_SESSIONS``. So every member is one of those two, and a
# member is admitted only on a run that showed the restore working.
#
# Deliberately not ``ACP_BACKENDS_SESSION_SHARING``: that set says which harnesses
# host several subagents on one process, which says nothing about whether a
# finished one goes on.
#
# kiro, kas and codex: the shared-arm continuation is driven end to end with the
# runtime process dead (``subagent_manager.run_turn``), and codex's restore after
# close is ``test_real_codex_acp_load_after_close_restores``.
# claude: the real claude-agent-acp adapter restored a finished session by id in a
# second process, against a stand-in model.
# copilot, mimocode, opencode, pi, strands: a second process restored the first
# one's session by id
# (``test/fixtures/acp_frames/<harness>/session-load-live.jsonl``).
# antigravity: a second process answered ``session/load`` for the same session after
# replaying its completed turns (``antigravity/handshake-live-1.5.2.jsonl``).
#
# deepseek and goose are not members for want of evidence, not of capability: Crew
# sends them the restore (deepseek advertises ``sessionCapabilities.resume``, goose
# ``loadSession``), but there is no driven capture of either bringing a finished
# conversation back. goose's ``session-load-live.jsonl`` restores a session's mode
# and sends no prompt, so it shows no conversation surviving. The card shows them as
# not measured. Once both are measured and join, every harness is a member and the
# line can be dropped.
ACP_BACKENDS_SUBAGENT_CONTINUATION = frozenset(
    {
        ACP_BACKEND_KIRO,
        ACP_BACKEND_KAS,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_COPILOT,
        ACP_BACKEND_ANTIGRAVITY,
        ACP_BACKEND_MIMOCODE,
        ACP_BACKEND_OPENCODE,
        ACP_BACKEND_PI,
        ACP_BACKEND_STRANDS,
    }
)

# Backends whose SUCCESSFUL ``session/load`` result carries no ``modes`` block.
# The kiro family and claude return one, and its absence on those harnesses is how
# a load that did not really take is told apart from one that did. OpenCode's
# successful ``session/load`` result carries ``configOptions`` and no ``modes`` --
# OBSERVED, in ``test/fixtures/acp_frames/opencode/session-load-live.jsonl``, where a
# second process loaded a session the first had created and the harness replayed the
# conversation before answering. For a member a response that is not an error IS the
# successful load. Without membership a reopened session would load, fail the
# ``modes`` check, fall through to ``session/new`` and discard the conversation the
# harness had just restored.
# pi is NOT a member: its successful ``session/load`` result carries a ``modes``
# block (pi-acp maps its thinking levels onto ACP modes), observed in the same
# capture, so the ordinary gate applies.
#
# deepseek is a member on its schema rather than on a capture of a populated block:
# the response to the verb it DOES serve declares ``modes`` optional, and the harness
# rejects modes across its whole surface, so it can never return one. Membership is
# what keeps a restored conversation from being discarded by a check for a block this
# harness has nothing to put in.
#
# strands is a member on a capture: its project-mode ``session/load`` answers ``{}``
# after replaying the restored history
# (``test/fixtures/acp_frames/strands/session-load-live.jsonl``).
ACP_BACKENDS_LOAD_WITHOUT_MODES = frozenset(
    {ACP_BACKEND_OPENCODE, ACP_BACKEND_DEEPSEEK, ACP_BACKEND_STRANDS}
)

# Backends that restore a session with ``session/resume`` instead of
# ``session/load``, and advertise it under ``sessionCapabilities.resume`` instead of
# the ``loadSession`` flag.
#
# Both are STANDARD ACP v1. The schema says so of the verb this set names: it
# "resumes an existing session without returning previous messages (unlike
# ``session/load``)", and is "useful for agents that can resume sessions but don't
# implement full session loading". So a member is not a harness with a quirk to
# accommodate -- it is a harness serving the optional method the specification
# provides for exactly this case.
#
# A SET plus a method constant rather than a driver method, because the two calls
# have the same contract: ``ResumeSessionRequest`` carries the same fields as
# ``LoadSessionRequest`` (session id, cwd, MCP servers, additional directories,
# ``_meta``), and ``ResumeSessionResponse`` carries the same fields as
# ``LoadSessionResponse`` (optional modes, optional config options, ``_meta``). Only
# two reads differ -- which capability advertises the verb, and which verb is sent --
# so a per-harness method would be a function whose one difference is a string, and
# harness-parity H13 keeps the shared restore path free of a conditional added in
# service of one adapter.
#
# Membership decides BOTH reads together on purpose. A harness that advertises the
# capability under one key and serves the other verb does not exist, and splitting
# them into two sets would invite an entry in one and not the other -- which reads as
# "cannot restore" and silently starts every reopened session fresh.
#
# The REJECTED alternative, named so it is not proposed as a simplification: sniffing
# the handshake instead of declaring membership -- read ``sessionCapabilities.resume``,
# and if it is there send ``session/resume``. It looks like it removes this set, and it
# removes the DECISION instead. A harness may advertise a capability it serves badly,
# or advertise both and mean one; sniffing hands the choice to whatever the agent said
# on the day, with no record of what Crew verified and no place to write down why. The
# set is the record, and adding a harness to it is a deliberate edit with a capture
# behind it (harness-parity H6, the same reason every capability here is opt-in).
#
# codex is a member although it serves ``session/load`` too: of the two restore
# requests, codex-acp holds only a ``session/resume`` reply for
# ``_meta.mcpStartupAwaitTimeoutMs`` (``CodexHarness.session_request``), as it holds a
# ``session/new`` reply, so a chat re-opened with ``session/load`` starts
# its first turn before a slow server is up and that turn has none of its tools.
# Measured on 2.3.0 and 2.12.0: ``session/resume`` with the key waited for a 4 s
# server, offered its tool on the first prompt, and kept the conversation; the same
# request as ``session/load`` answered in 0.1 s. Membership means a codex-acp that
# advertised ``loadSession`` without ``sessionCapabilities.resume`` would not restore
# (a re-open would start fresh with the transcript replayed); the six releases
# checked, 1.0.0 to 2.12.0, advertise both, as the capture does
# (``test/fixtures/acp_frames/codex/session-live.jsonl``).
ACP_BACKENDS_RESUME_WITHOUT_LOAD = frozenset({ACP_BACKEND_DEEPSEEK, ACP_BACKEND_CODEX})


def can_restore_session(backend: str, agent_capabilities: Mapping[str, Any]) -> bool:
    """Whether a host that answered ``initialize`` with *agent_capabilities* restores
    a saved session. The one reading both ACP drivers use (``AcpClient`` and
    ``AcpRuntime``).

    Both spellings are standard ACP v1: ``loadSession`` is the flag for
    ``session/load``, and ``sessionCapabilities.resume`` is the object -- an empty
    one means supported -- for ``session/resume``. Keyed on
    ``ACP_BACKENDS_RESUME_WITHOUT_LOAD`` rather than probing both, so a harness
    cannot be read as restorable through a capability it never advertised and then
    sent a verb it does not serve.
    """
    if backend in ACP_BACKENDS_RESUME_WITHOUT_LOAD:
        session_capabilities = agent_capabilities.get("sessionCapabilities")
        return isinstance(session_capabilities, dict) and isinstance(
            session_capabilities.get("resume"), dict
        )
    return bool(agent_capabilities.get("loadSession", False))


# Harnesses that keep a saved session on the directory it was created in, so it is
# restored only in that directory. opencode 1.x runs one instance per directory and
# a session stays with the instance it was created by: a ``session/load`` naming
# another ``cwd`` answers from the new instance while the session's permission asks
# keep coming from the old one, so every approval reply is dropped, and the MCP
# servers sent with the load are mounted on the instance the model is not using.
# For a member, a chat whose folder changed since its session was saved starts a
# fresh session in the new folder and gets its conversation replayed as text
# (``session_allocation_parts.get_or_create``). kiro-cli takes the cwd from each
# load, so it is not a member and a moved chat keeps its native history.
ACP_BACKENDS_CWD_BOUND_SESSIONS = frozenset({ACP_BACKEND_OPENCODE})

# Harnesses whose ``session/fork`` copies a stored session only up to a given
# assistant message, which is what lets a rewind keep the native history it
# retains. Advertising ``sessionCapabilities.fork`` is not enough: a fork that
# ignores the fork point copies the whole session, including the suffix the
# rewind discards. claude-agent-acp reads the point from
# ``_meta.jetbrains.air.fork.messageId`` (from 0.71.0; see
# ``CLAUDE_ACP_FORK_POINT_MIN_VERSION``).
ACP_BACKENDS_FORK_AT_MESSAGE = frozenset({ACP_BACKEND_CLAUDE})

# Harnesses whose sessions Crew names itself: each ``session/new`` carries a name (a
# fresh conversation included), and ``session/set_title`` renames the running session with
# its chat. A session Crew restored or forked keeps its title at the start, which may be
# one the operator gave it in the harness. claude-agent-acp titles an unnamed session from
# its first prompt with a model request (``generate_session_title``, repeated at every
# prompt while it yields no title), and it generates nothing over a title it was given.
# The name is what Crew calls the session (``session_names``), because the harness lists
# and addresses its sessions by it. A member is sent a name only where its handshake
# advertises ``sessionCapabilities.title`` (``acp/client_claude_session_name.py``,
# ``acp/harness/claude.py``).
ACP_BACKENDS_CREW_NAMES_SESSION = frozenset({ACP_BACKEND_CLAUDE})

# Harnesses that can dispose ONE session's backend inside a process that stays up,
# after which every ``session/prompt`` on that id answers the same error. The
# process is no use to that session any more, but its saved session is: a fresh
# process ``session/load``s it. For a member, :mod:`kiro_crew.acp.disposed_session`
# names the error text the harness writes when it disposes a backend, and
# ``AcpClient`` answers it: a cancelled turn ends as cancelled, any other turn
# surfaces the error once, and the next ``ensure_ready`` replaces the process and
# loads the same id before the next prompt goes out. A request for approval that
# arrives after Crew sent ``session/cancel`` is answered ``cancelled`` at once,
# because the harness holds its turn open on that answer and the cancel cannot
# finish while it waits.
#
# strands is a member: the Strands CLI kills its Python worker when a cancel does
# not stop it within 3s, then answers that prompt, and every later one on the same
# id, with ``-32603`` and ``data.details`` "The Python agent did not stop after
# cancellation. Reload it to continue." A second process loaded the same id, replayed
# the conversation and answered the next prompt
# (``test/fixtures/acp_frames/strands/cancel-dispose-live.jsonl``, then
# ``test/fixtures/acp_frames/strands/cancel-dispose-reload-live.jsonl``).
#
# antigravity is NOT a member: membership needs a capture of the disposal error and
# of a ``session/load`` in a second process, and Antigravity ACP 1.4.4 has neither
# (no cancelled turn was captured, ``test/fixtures/acp_frames/antigravity/``), so its
# prompt errors stay ordinary turn failures.
ACP_BACKENDS_RELOAD_DISPOSED_SESSION = frozenset({ACP_BACKEND_STRANDS})
