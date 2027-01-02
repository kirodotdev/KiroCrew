"""How a harness switches model and reasoning effort, and which registry namespace its
model ids live in.

The wire channels for a model or effort change, each harness's spelling of the
effort option and its levels, whether the advertised list or Crew's registry
decides, the per-session ``settings.local.json`` that pins a model and the
permission mode it is seeded with, and the model-registry namespace per backend.

One of the owners of the harness vocabulary in :mod:`kiro_crew.agent_sdk.backends`,
which re-exports every name defined here and is the import path callers use. Like that
module it is a leaf: nothing here imports ``kiro_crew.acp``, ``kiro_crew.config`` or
``kiro_crew.platform`` at module scope. ``scripts/check_harness_parity.py`` lists this file
in ``VOCABULARY_PATHS``, which is what lets its ``ACP_BACKEND*`` names be defined here.
"""

from __future__ import annotations

import logging
import os
from typing import FrozenSet, Mapping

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

# Records from this owner go to the facade's logger, so a filter or a capture keyed on
# ``kiro_crew.agent_sdk.backends`` keeps seeing them.
logger = logging.getLogger("kiro_crew.agent_sdk.backends")

# Backends that switch models through ``session/set_config_option("model", ...)``
# rather than the kiro-native ``session/set_model`` request. Opt-in for the same
# reason as every capability set: a switch sent down a channel the adapter does not
# implement is answered with method-not-found, and the session keeps serving turns
# on the model the operator thought they had just left.
#
# ``ACP_BACKEND_OPENCODE`` is a member on captured evidence: its ``session/new``
# result advertises a ``model`` select whose ``currentValue`` is the configured
# ``provider/model`` id, and that select is the channel a switch travels down.
#
# ``ACP_BACKEND_PI`` is a member on the same kind of evidence: pi-acp's
# ``session/new`` result advertises a ``model`` select whose ``currentValue`` is the
# ``provider/model`` id pi resolved from its own ``models.json``
# (``test/fixtures/acp_frames/pi/session-live.jsonl``).
#
# ``ACP_BACKEND_MIMOCODE`` is a member on the same evidence as opencode, whose ACP
# server it forks: its ``session/new`` result advertises a ``model`` select whose
# ``currentValue`` is the ``provider/model`` id named in ``MIMOCODE_CONFIG_CONTENT``
# (``test/fixtures/acp_frames/mimocode/session-live.jsonl``).
#
# ``ACP_BACKEND_DEEPSEEK`` is a member on the same kind of evidence, with one shape
# to respect: its ``model`` select carries OPAQUE values. Each is a JSON-encoded
# ``[provider, model]`` pair -- ``["deepseek-official", "deepseek-v4-flash"]`` -- so
# the value is passed through exactly as advertised rather than parsed. That is what
# ``ACP_BACKENDS_ADVERTISED_MODEL_SELECTION`` membership is for.
#
# ``ACP_BACKEND_COPILOT`` is a member on the Copilot CLI 1.0.107 capture
# (``test/fixtures/acp_frames/copilot/model-effort.jsonl``), taken on an
# account whose plan offers model choice: ``session/new`` advertises a ``model``
# select (category ``model``) whose ``currentValue`` matches ``models.currentModelId``,
# and a ``model`` write answers with the switched select. Its ``-32602`` reads as a
# value refusal (``handshake-live.jsonl``: a refused ``allow_all`` value), and an
# unknown option id answers "Unknown config option", so a session on a plan with
# only ``auto`` -- whose ``session/new`` advertises no ``model`` select, as every
# 1.0.100 capture beside it shows -- keeps its default when a pin is inherited.
ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION = frozenset(
    {
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_OPENCODE,
        ACP_BACKEND_PI,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_MIMOCODE,
        ACP_BACKEND_COPILOT,
        ACP_BACKEND_ANTIGRAVITY,
    }
)

#: How a member of the model channel above says it refused a model VALUE, when the
#: JSON-RPC code alone does not say so. pi-acp answers a ``provider/model`` id that
#: pi cannot select -- one absent from the operator's ``models.json``, or whose
#: provider has no key -- with a bare ``-32603 Internal error`` whose details start
#: with this text: its ``setSessionModel`` wraps pi's own ``set_model`` failure.
#: Measured on pi-acp 0.0.34 driving pi 0.87.1. Unread, the refusal is taken for a
#: protocol fault and a stale pin fails the whole session at startup, where every
#: other member stays on its default.
_MODEL_REFUSAL_PHRASE_BY_BACKEND: Mapping[str, str] = {
    ACP_BACKEND_PI: "pi set_model failed:",
}


def model_refusal_phrase(backend: str) -> str:
    """The text *backend* puts in a refused model write, or ``""`` when it has none.

    Read only for the ``model`` option: the phrase names the adapter's model write,
    so it cannot describe a refused effort or any other option.
    """
    return _MODEL_REFUSAL_PHRASE_BY_BACKEND.get(backend, "")


#: How a member of the effort channel below says the CURRENT MODEL takes no effort
#: level, where the session advertises the option anyway. Copilot CLI 1.0.107 serves
#: its ``reasoning_effort`` select on every session but answers a write on a model
#: without that setting with ``-32603`` "Request session.model.setReasoningEffort
#: failed with message: This model does not support reasoning_effort configuration."
#: (``test/fixtures/acp_frames/copilot/model-effort.jsonl``). That is neither an
#: unknown option nor a refused value, so no lower level can succeed either.
_EFFORT_MODEL_REFUSAL_PHRASE_BY_BACKEND: Mapping[str, str] = {
    ACP_BACKEND_COPILOT: "does not support reasoning_effort configuration",
}


def effort_refused_by_model(backend: str, exc: BaseException) -> bool:
    """True when *exc* is *backend* saying its current model has no effort setting.

    ``change_effort`` reads it as "this model has no effort setting": the stored
    level and overlay roll back, and the change raises ``AcpCommandRefused``.
    """
    phrase = _EFFORT_MODEL_REFUSAL_PHRASE_BY_BACKEND.get(backend, "")
    return bool(phrase) and phrase in str(exc).lower()


# Backends that take a reasoning-effort change through
# ``session/set_config_option("effort", ...)``. A SEPARATE set from the model
# channel above despite identical membership today: the two config options are
# advertised independently, and ``AcpClient.supports_config_option`` exists
# precisely because adapter builds ship one without the other. Collapsing them
# would make an adapter that gained model-switching inherit an effort channel it
# never advertised.
#
# opencode is NOT a member, which is exactly the split this separate set exists
# for: the same ``session/new`` result that advertises its ``model`` select
# advertises a ``mode`` select beside it and no ``effort`` option at all.
#
# goose IS a member, under its own spelling ``thinking_effort``, and the option is
# PER MODEL. ``test/fixtures/acp_frames/goose/effort-live.jsonl`` carries both halves
# off one live session. On a model goose treats as thinking-capable the select offers
# off, low, medium, high and max, and a write of ``high`` reads back as ``high``. On a
# model with no extended thinking the same select offers ``off`` alone, and a write of
# ``high`` is accepted without error and reads back as ``off``. goose re-advertises the
# select in a ``config_option_update`` after every write and every model switch, so the
# client's stored copy follows the model. The levels it shares with Crew are spelled
# identically; ``xhigh`` has no counterpart and is hidden, as on deepseek. Its
# ``-32602`` was checked on the same build: a value it cannot parse, a request missing
# ``configId`` and an unknown option id all answer ``-32602``. Crew's request shape is
# fixed and the id is gated on ``supports_config_option``, so only the first can reach
# ``_is_config_value_rejection``, which reads it correctly as a value refusal.
#
# pi IS a member, and joins under its OWN spelling rather than the default one: the
# option beside its ``model`` select is ``thought_level``, offering off, minimal,
# low, medium and high, plus xhigh and max where the model maps them, and describing
# itself as "Set the reasoning effort for this session".
# ``test/fixtures/acp_frames/pi/session-live.jsonl`` carries that select off a live
# ``session/new`` result, which is the evidence this membership rests on, and
# ``pi/effort-live.jsonl`` the per-model half: max offered and read back on a model
# that maps it, absent on one that does not. A DIFFERENT id is not an absent channel -- resolving the id per harness
# is what ``EFFORT_CONFIG_OPTION_IDS`` below already exists for, and reading the
# difference as absence is what left this harness reporting no effort control at
# all. Its vocabulary differs too, and that half is answered by
# ``EFFORT_CONFIG_OPTION_ABSENT_FOLDS``: membership says the channel exists, one table
# says what to call the OPTION and the other what to write for ``max`` on a model
# that stops at ``xhigh``.
#
# deepseek IS a member: the same ``session/new`` result carries both selects, the
# effort one offering off, low, high and max. It advertises that option under its own
# id, ``reasoning_effort``, which ``EFFORT_CONFIG_OPTION_IDS`` below records --
# membership says the channel exists, the table says what to call it.
#
# kas IS a member, under its own id ``effortLevel`` (category ``thought_level``).
# KAS serves that select once the session has a concrete model -- it is absent on
# ``auto`` and appears in the ``session/set_config_option model=...`` result -- and
# offers the model's own levels (low through max on the Claude 5.x family). It
# reads none of the cli.json ``chat.modelDefaults`` overlay the kiro family spawns
# with, so without this channel a KAS session always ran at the model's built-in
# default. A value KAS does not offer is answered with success and left unchanged
# (probed against kiro-cli 2.28.0), so the step-down ladder never fires on it.
#
# opencode IS a member, under the default ``effort`` id (category ``thought_level``).
# ``opencode acp`` builds that select per model from the model's own variants and
# omits it on a model that has none; a write sets the session's variant, which its
# ``session/prompt`` hands to the model as the request's reasoning effort. A value
# the model does not offer is answered ``-32602`` "effort not found: <value>", so
# the bare code is a value refusal there too. A ``model`` write resets the variant
# to the new model's first one, which is why the live switch re-applies the level.
# ``test/fixtures/acp_frames/opencode/effort-live.jsonl`` is the evidence.
#
# mimocode is NOT a member, though its parent is. On 0.1.15 the ``session/new`` result
# carries a ``model`` select and a ``mode`` select and no effort option: a model's
# reasoning variants are advertised as model ids of their own,
# ``<provider>/<model>/<variant>`` (``acp/agent.ts:1686-1692``; seen live as
# ``xiaomi/mimo-v2.6-flash/low`` beside ``xiaomi/mimo-v2.6-flash``), so the level is
# chosen with the model and there is no separate option for this channel to write.
# copilot IS a member, under ``reasoning_effort`` (category ``thought_level``),
# offering low, medium, high, xhigh and max, on the Copilot CLI 1.0.107 capture
# (``test/fixtures/acp_frames/copilot/model-effort.jsonl``). The
# select is advertised on every session, but the setting is PER MODEL: on the
# starting model a write answers ``-32603`` "This model does not support
# reasoning_effort configuration" (``effort_refused_by_model``), and after a model
# switch a write of ``high`` reads back as ``high``. A session on a plan with only
# ``auto`` advertises no such select (the 1.0.100 captures), so it writes nothing.
ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION = frozenset(
    {
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_COPILOT,
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_KAS,
        ACP_BACKEND_OPENCODE,
        ACP_BACKEND_PI,
        ACP_BACKEND_ANTIGRAVITY,
    }
)

# Backends whose ADVERTISED model ids are ``<model>[<effort>]`` pairs that the
# ``model`` config option does not accept whole. codex-acp is the member: its
# ``models.availableModels`` is one entry per model x reasoning effort (the
# legacy ``session/set_model`` vocabulary, and what the picker shows), while its
# ``model`` select takes only the bare model and the effort travels down the
# separate ``reasoning_effort`` option. A member's exhausted spelling ladder falls
# through to that two-write split; a non-member's refused bracketed id stays
# refused. Opt-in (harness-parity H13): claude-agent-acp's ``[1m]`` suffix is a
# context window and must reach the wire intact, and opencode's ``provider/model``
# ids carry no suffix at all -- neither may inherit a split it never advertised.
ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS = frozenset({ACP_BACKEND_CODEX})

# Backends whose ``model`` config option takes ANY string. The push ladder reads a
# harness's refusal of a value outside its own select as its signal to stay on the
# backend's default; whether every other member of
# ``ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION`` refuses such a value was not measured here.
# A member here answers success instead: MiMo Code 0.1.15's
# ``setSessionConfigOption`` parses the value into ``provider/model`` and stores it
# without looking it up. Measured live: an inherited ``claude-opus-5.5`` pin was
# accepted, and every prompt after it failed inside the harness with
# ``ProviderModelNotFoundError`` while the ACP turn ended ``end_turn`` with no
# content, so the session looked like a model that answers nothing. On a member
# the client therefore judges the value against the advertised select itself
# before it writes, and a value the select does not carry is handled as refused.
ACP_BACKENDS_MODEL_SELECT_UNCHECKED = frozenset({ACP_BACKEND_MIMOCODE})

# The ``configId`` each backend spells its reasoning-effort option with. One home
# for a fact that is per-harness vocabulary, not a constant: claude-agent-acp
# advertises ``effort``, codex-acp and Copilot CLI advertise ``reasoning_effort``, KAS advertises
# ``effortLevel``, pi-acp advertises ``thought_level`` and goose advertises
# ``thinking_effort`` (opencode takes the default ``effort``), and a session that
# writes another one's spelling is answered with "unknown config option" and
# silently keeps whatever effort it already had.
#
# Opt-in by exception (harness-parity H13): the default is the ``effort`` spelling
# every existing member of ``ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION`` runs through,
# and a backend only appears here to name a different one.
#
# The table and the default are read ONLY by :func:`effort_config_option_id`, and
# no consumer imports either: a consumer indexing the mapping gets a ``KeyError`` for
# every backend without a row, which is the whole failure the resolver exists to
# prevent. The function is the export.
EFFORT_CONFIG_OPTION_IDS: Mapping[str, str] = {
    ACP_BACKEND_CODEX: "reasoning_effort",
    ACP_BACKEND_COPILOT: "reasoning_effort",
    ACP_BACKEND_DEEPSEEK: "reasoning_effort",
    ACP_BACKEND_GOOSE: "thinking_effort",
    ACP_BACKEND_KAS: "effortLevel",
    ACP_BACKEND_PI: "thought_level",
    ACP_BACKEND_ANTIGRAVITY: "thinking_level",
}

#: The spelling used by every backend without a row in
#: ``EFFORT_CONFIG_OPTION_IDS``.
DEFAULT_EFFORT_CONFIG_OPTION_ID = "effort"

# Backends whose ADVERTISED effort option answers two questions Crew's model
# registry answers everywhere else: whether this session takes an effort level at
# all, and which levels may be written. A member advertises the option itself --
# per session, or per model where the harness rebuilds it (goose) -- so the option
# it last served is the authority and the registry cannot speak for it.
#
# Membership is what makes the channel above REACHABLE, and the two are separate
# claims rather than one: ``ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION`` says a change
# travels as ``session/set_config_option``, and this set says who decides there is
# a level to send. A harness in the first and not the second is asked
# ``model_supports_effort``, which is a NAME test -- it answers True for the
# Claude and GPT families and False for everything it does not recognise, so on a
# harness serving the operator's own model ids it answers False for every ordinary
# session and the effort control never appears.
#
# pi is a member: its ids are ``provider/model`` pairs out of the operator's own
# ``models.json`` (``ollama/llama3.2:3b`` in
# ``test/fixtures/acp_frames/pi/session-live.jsonl``), which no registry entry and
# no name heuristic carries, while the ``thought_level`` select sits on the same
# ``session/new`` result for all of them.
#
# deepseek is a member for the same reason: its model ids are equally foreign to
# the registry, and its own ``reasoning_effort`` select sits on every
# ``session/new`` result. Its vocabulary omits two of Crew's levels -- it offers
# off, low, high and max, so ``medium`` and ``xhigh`` have no counterpart -- and
# those two are HIDDEN rather than folded: the dropdown is filled from what the
# session advertised, so it never offers them, the dashboard refuses either one
# before it reaches the session (``AcpProvider.accepts_effort_level``), and the
# push's step-down skips any rung the session did not advertise. Folding them
# onto a neighbour would apply a level the user did not pick while the UI reports
# the one they did; offering them unmapped would write a value the harness never
# advertised. The levels it does share with Crew are spelled identically, so
# ``EFFORT_CONFIG_OPTION_VALUES`` carries no deepseek row.
#
# goose is a member because its select is the only thing that knows which of its
# models think: goose decides that itself, per model, and serves the operator's own
# provider ids. A select offering ``off`` alone is goose saying the current model
# takes no level, and ``AcpProvider.supports_effort`` reads it that way rather than
# offering a control whose every write reads back as ``off``. Like deepseek it omits
# ``xhigh``, which is hidden the same way, so it needs no values row either.
#
# opencode is a member for goose's reason: it serves the operator's own
# ``provider/model`` ids and decides per model which ones take a level, offering
# only that model's variants (``low``, ``medium`` and ``high`` on an
# OpenAI-compatible reasoning model) and no select at all on a model without them.
# A level the model does not offer is hidden; its shared levels are spelled as
# Crew spells them, so it needs no values row.
#
# The kiro family and claude are NOT members, and that is the split this set
# exists for: there the level rides the MODEL. kiro-cli refuses effort with
# "Effort configuration is currently not available on <model>", and
# claude-agent-acp rebuilds its effort options per model from
# ``supportedEffortLevels`` -- so the registry, which knows which model families
# take a level, is the right authority for a concrete model id. A claude session
# on no concrete id (``ACP_BACKENDS_DEFAULT_PSEUDO_MODEL``), or on an id no
# registry row or family name knows, is the case the registry cannot name, and
# there the option the adapter built for that model answers instead.
#
# mimocode is NOT a member: membership presumes the effort channel above, which it is
# outside. Its levels are model ids, so no advertised effort option exists to read.
ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION = frozenset(
    {
        ACP_BACKEND_ANTIGRAVITY,
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_OPENCODE,
        ACP_BACKEND_PI,
    }
)

# Backends whose unpinned session serves a pseudo-model rather than a concrete
# id: the head of the advertised model list, which claude-agent-acp names
# ``default`` and reports when no model setting applies, or no id at all where a
# build reports the ``model`` option's current value as ``""``. The registry and
# its name heuristic recognise neither, so asking them would hide the effort
# control on every such session and drop a configured level at start. The adapter
# still rebuilds its effort select for the model it actually serves, so for a
# member on the pseudo-model that select answers whether a level applies
# (``AcpProvider.supports_effort``). It answers too for a concrete id nothing in
# Crew knows (``effort.model_effort_known``), such as an operator's own model; a
# concrete id the registry or a family name knows keeps that answer.
ACP_BACKENDS_DEFAULT_PSEUDO_MODEL = frozenset({ACP_BACKEND_CLAUDE})

# Backends whose session offers the ``ultracode`` switch to the dashboard: it changes
# how Claude Code plans work, not which tools run or how they are approved. Opt-in
# (harness-parity H6); see claude-code-provider.md, "The ultracode switch".
ACP_BACKENDS_ULTRACODE_CONFIG_OPTION = frozenset({ACP_BACKEND_CLAUDE})

#: The ``configId`` of that switch.
ULTRACODE_CONFIG_OPTION_ID = "ultracode"

# Backends whose session offers the ``fast`` switch (Fast mode) to the dashboard: it
# changes how fast the model answers and what a turn costs, not which tools run or how
# they are approved. Opt-in (harness-parity H6); see claude-code-provider.md, "The Fast
# mode switch".
ACP_BACKENDS_FAST_MODE_CONFIG_OPTION = frozenset({ACP_BACKEND_CLAUDE})

# Backends whose session offers the ``approveForMe`` option Crew sets: the engine
# approves tool calls on its own (``acp/kas_approve_for_me.py``). Not kiro-cli's own
# engine: it declares no such option to Crew, so Crew holds the switch off there.
# KAS 0.66.111 (kiro-cli 3.4.0's relay): spawned with the classifier switch off,
# session/new lists no option and a shell call asks
# (acp_frames/kas/approve-for-me-off-live.jsonl); with it enforced the option is
# listed, written on, and the call runs unasked with
# ``_meta.kiro.trustClassifierApproved`` (acp_frames/kas/approve-for-me-on-live.jsonl).
ACP_BACKENDS_APPROVE_FOR_ME = frozenset({ACP_BACKEND_KAS})

#: The ``configId`` of that switch.
FAST_MODE_CONFIG_OPTION_ID = "fast"


def effort_config_option_id(backend: str) -> str:
    """The ``configId`` *backend* exposes its reasoning effort under.

    Every effort site -- the dashboard's live change, the startup application of
    a persisted slot level, the knowledge pool's apply, the level reader that
    fills the dropdown, and the effort half of a ``<model>[<effort>]`` pick --
    resolves the id here. Two spellings of the same option in one tree diverge
    silently: a write to the wrong id draws "unknown config option", which every
    one of those callers treats as "this adapter has no effort selector" and
    skips, so the session runs an effort the UI does not report.
    """
    return EFFORT_CONFIG_OPTION_IDS.get(backend, DEFAULT_EFFORT_CONFIG_OPTION_ID)


# What each backend calls a LEVEL, where its own vocabulary omits one of Crew's.
# The sibling of ``EFFORT_CONFIG_OPTION_IDS`` and kept beside it: that table answers
# what to call the OPTION, this one what to call the value written into it, and both
# are per-harness vocabulary rather than a constant.
#
# Asked only where the two vocabularies genuinely differ, so most harnesses have no
# row, and today none does. pi had one, folding ``max`` onto ``xhigh`` while its
# capture topped out at ``xhigh``; pi 1.3.0 offers ``max`` itself on a model that
# maps it (``test/fixtures/acp_frames/pi/effort-live.jsonl``), and the fold sent
# ``xhigh`` there when the user picked ``max``. pi spells every level it shares with
# Crew identically, so it needs no row here; the one level it folds, and only where
# the model lacks it, is in ``EFFORT_CONFIG_OPTION_ABSENT_FOLDS`` below. Either way
# the push writes only an advertised value, so no refusal shape has to be read.
EFFORT_CONFIG_OPTION_VALUES: Mapping[str, Mapping[str, str]] = {}

# A fold taken only when the session's advertised list LACKS the level and HAS the
# fold's target. pi's models before 1.3.0, and a 1.3.0 model that maps ``xhigh`` but
# not ``max``, top out at ``xhigh``; a ``max`` saved for such a model ran at ``xhigh``
# and must keep doing so, rather than being hidden and leaving the session on pi's
# default while the slot still records ``max``. Every other missing level stays
# hidden, and where ``max`` is advertised it is written as ``max``.
EFFORT_CONFIG_OPTION_ABSENT_FOLDS: Mapping[str, Mapping[str, str]] = {
    ACP_BACKEND_PI: {"max": "xhigh"},
}


def effort_config_option_value(
    backend: str, level: str, advertised: list[str] | None = None
) -> str:
    """The value *backend*'s effort option spells Crew's *level* with.

    The value-side twin of :func:`effort_config_option_id`, read by the same sites
    for the same reason: the dashboard's live change, the startup application of a
    persisted slot level, the knowledge pool's apply, and the effort half of a
    ``<model>[<effort>]`` pick. One site resolving the level while another writes it
    raw is the same silent divergence two spellings of the option id produce -- the
    session runs a level the UI does not report, or the write is refused and read as
    "this adapter has no effort selector".

    A backend without a row, and a level a backend already spells the same way, come
    back unchanged, so a harness whose vocabulary matches Crew's is untouched.

    *advertised* is the session's own list of values, where the caller has one. A
    value it lacks takes the backend's ``EFFORT_CONFIG_OPTION_ABSENT_FOLDS`` row when
    that row's target IS advertised; otherwise the value comes back as spelled.
    """
    value = EFFORT_CONFIG_OPTION_VALUES.get(backend, {}).get(level, level)
    if advertised and value not in advertised:
        fold = EFFORT_CONFIG_OPTION_ABSENT_FOLDS.get(backend, {}).get(value)
        if fold is not None and fold in advertised:
            return fold
    return value


# Values a backend's effort select offers that mean "no override", not a level.
# opencode 1.19 appends ``default`` to every reasoning model's variants
# (``test/fixtures/acp_frames/opencode/effort-live.jsonl``); Crew's own no-override
# state is the cleared slot level (``clear_effort``), so the value is dropped from
# the advertised levels rather than offered, accepted or stepped down onto.
# claude-agent-acp also offers ``default``, but outside
# ``ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION`` the registry, not the advertised
# list, decides what it may be sent, so it needs no row here. Its ``default`` is
# what a live clear writes, which ``EFFORT_CONFIG_OPTION_CLEAR_VALUES`` below
# records; a value hidden here never reaches that check, so no backend has both.
EFFORT_CONFIG_OPTION_NO_OVERRIDE_VALUES: Mapping[str, frozenset[str]] = {
    ACP_BACKEND_OPENCODE: frozenset({"default"}),
}


def effort_config_option_levels(backend: str, values: list[str]) -> list[str]:
    """*values* advertised by *backend*'s effort option, minus its no-override values."""
    hidden = EFFORT_CONFIG_OPTION_NO_OVERRIDE_VALUES.get(backend, frozenset())
    return [value for value in values if value not in hidden]


# The value a backend's effort option takes to DROP a level live, for a backend
# measured doing so. claude-agent-acp's ``default`` clears the adapter's flag layer
# and hands effort back to the CLI's own per-model resolution, which is what a cold
# start with no slot level runs: ``test/fixtures/acp_frames/claude/effort-clear-live.jsonl``
# writes ``high`` and then ``default`` on one session and reads each back.
# ``clear_effort`` writes this value instead of asking for a session reset. A backend
# without a row keeps the reset. Opt-in (harness-parity H6): opencode offers a
# ``default`` too, but no capture shows what writing it does there, so it has no row.
#
# Read ONLY through :func:`effort_config_option_clear_value`, for the reason
# ``EFFORT_CONFIG_OPTION_IDS`` gives.
EFFORT_CONFIG_OPTION_CLEAR_VALUES: Mapping[str, str] = {
    ACP_BACKEND_CLAUDE: "default",
}


def effort_config_option_clear_value(backend: str) -> str | None:
    """The value that clears *backend*'s effort level live, or None when only a reset does."""
    return EFFORT_CONFIG_OPTION_CLEAR_VALUES.get(backend)


# Backends that resolve the WIRE model id from the provider's OWN advertised list
# (captured from ``session/new`` and cached across sessions) rather than trusting
# the stored id verbatim. Needed where the spelling a backend SERVES differs from
# the one Crew stored: claude-agent-acp advertises versioned ``…[1m]`` ids whose
# bare form collapses to the base (200K) context window. A member both FEEDS the
# advertised-model cache on capture and FOLDS the id onto it — at spawn and on a
# warm-pool ``set_model`` — so a switched model lands on the served spelling.
# Opt-in (harness-parity H6): a future adapter with the same spelling gap joins
# here; one whose wire ids are already exact (kiro-cli serves its ids verbatim and
# gets windows from the ``--list-models`` cache) never needs to.
#
# ``ACP_BACKEND_CODEX`` is a member for the OTHER half of what membership buys:
# the capture. codex-acp advertises its model list only as a ``configOptions``
# ``model`` select on ``session/new``, and that list is the ONLY source of ids
# ``session/set_config_option("model", ...)`` accepts -- the static registry has no
# codex namespace, and kiro-cli's ``--list-models`` catalog names models codex
# refuses with a bare ``-32602``. Without membership the capture skipped the
# select, the picker showed kiro's catalog, and a pick from it killed the session
# at startup. Its spelling fold is a no-op (codex serves its ids verbatim), which
# is fine: the cache it feeds is what the picker reads back.
#
# ``ACP_BACKEND_OPENCODE`` is a member for the capture half as well. Its ids are
# ``provider/model`` pairs it resolves from its own config -- ``ollama/qwen3:8b``
# for a local model, ``opencode/…`` for its hosted ones -- so the advertised select
# is the only vocabulary its ``session/set_config_option`` accepts, and the static
# registry names none of them.
#
# ``ACP_BACKEND_MIMOCODE`` is a member for the capture half for opencode's reason: its
# ids are ``provider/model`` pairs from its own provider list, and a model's
# reasoning variants are advertised as further rows of the same select
# (``xiaomi/mimo-v2.6-pro/high``) rather than as a separate effort option, so the
# advertised select is the only vocabulary its ``session/set_config_option``
# accepts.
#
# ``ACP_BACKEND_PI`` is a member for the capture half too, and its ids come from
# the same place opencode's do: ``provider/model`` pairs out of the operator's own
# ``models.json`` (``ollama/llama3.2:3b`` for a local model), which no static
# registry names.
#
# ``ACP_BACKEND_DEEPSEEK`` is a member for the capture half, and its ids make the
# capture the ONLY workable source rather than merely the best one: the select's
# values are JSON-encoded ``[provider, model]`` pairs drawn from the harness's live
# service catalog. Nothing can spell one of those from a stored bare model name, so
# a pick that did not come from the capture is a pick the session refuses.
#
# ``ACP_BACKEND_COPILOT`` is a member for the capture half, and for what membership
# keeps OFF its picker. Copilot CLI 1.0.100 advertises no model select and no
# ``models`` block on ``session/new``; ``/model list`` answered "only Auto mode is
# available on your plan" on the recording account. A non-member's picker is read
# from kiro-cli's ``--list-models`` catalog, which names models this harness does not
# serve, so membership is what makes ``GET /api/models`` answer from copilot's own
# namespace -- ``auto`` alone until a session advertises more, which a session on a
# plan with model choice does: on Copilot CLI 1.0.107 ``session/new`` carries a
# ``models`` block and a ``model`` select (``copilot/model-effort.jsonl``).
# The capture also gains a ``[1m]`` sibling per model there
# (``ACP_BACKENDS_CONTEXT_TIER_AT_LAUNCH``): the long-context tier is a launch
# argument the advertised ids cannot name.
ACP_BACKENDS_ADVERTISED_MODEL_SELECTION = frozenset(
    {
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_OPENCODE,
        ACP_BACKEND_PI,
        ACP_BACKEND_GOOSE,
        ACP_BACKEND_DEEPSEEK,
        ACP_BACKEND_COPILOT,
        ACP_BACKEND_MIMOCODE,
        ACP_BACKEND_ANTIGRAVITY,
    }
)

# Advertised-selection backends whose list, read by the shared-runtime feed
# (``AcpSessionHandle._feed_advertised_model_cache``), replaces the saved
# cross-session model list at once even when it drops ids, instead of being held
# until a second read confirms it (``refresh_advertised_models(confirm_shrink=...)``).
# Codex is the member: the hold keeps its picker offering models the account's list
# has dropped (the accepted cost is in docs/system-specs/common/model-selection.md).
ACP_BACKENDS_ADVERTISED_SHRINK_AT_ONCE = frozenset({ACP_BACKEND_CODEX})

# Backends whose ``configOptions`` ``model`` select is the canonical model
# vocabulary even when the same session response also carries a ``models``
# object. Most advertised-selection hosts advertise one list or the other; this
# set exists for a host that advertises both with different values.
#
# Antigravity ACP 1.4.4 advertises ``models.availableModels`` as model+thinking
# pairs (``gemini-3.8-flash-high``) while its ``model`` select accepts the bare
# model id and its ``thinking_level`` select carries the effort. A write of the
# pair returns success but leaves ``currentValue`` unchanged, so treating the
# pair list as the picker vocabulary makes a model switch silently do nothing.
# The select is therefore the authority for this host.
ACP_BACKENDS_CONFIG_MODEL_SELECT_IS_CANONICAL = frozenset({ACP_BACKEND_ANTIGRAVITY})

# Backends that seed a per-session settings file — claude-agent-acp's
# ``settings.local.json`` — to lock the model + permission surface. The file is
# written once at spawn, but a warm-pool claim switches model on a process that
# has ALREADY read it, so a member must RE-SEED it on ``set_model``: the
# spawn-time write alone leaves a stale allowlist/model behind, which is what let
# a switched model collapse to its base window on a claimed pool runtime. Opt-in
# for the same reason as every set here — a harness with no such file is not a
# member and takes no re-seed.
#
# opencode is NOT a member, and the reason is not that nothing is supplied to it:
# this set drives the RE-SEED on ``set_model``, because claude's
# ``settings.local.json`` pins the model. What opencode is handed is inline config in
# its own environment carrying ``permission`` (plus, on a conductor's or a Bot's own
# chat and a sub-agent, an ``mcp`` switch-off of opencode's own servers) and never a
# model: its model travels as a config option, so a claim that switches model leaves
# nothing stale to re-seed -- and there is no file of Crew's in the work dir at all.
#
# deepseek is NOT a member, and for it the answer is simpler than for either
# harness above: Crew writes no file for it at all. What it supplies to the child is
# one pinned environment variable, and its model travels as a config option, so a
# warm-pool claim that switches model leaves nothing anywhere to re-seed.
ACP_BACKENDS_SEED_LOCAL_SETTINGS = frozenset({ACP_BACKEND_CLAUDE})

#: Operator lever for the permission mode a seeded session runs under, read by
#: :func:`resolve_cc_permission_mode`. One name and one resolver, so a per-session
#: lever and an operator-wide one cannot disagree about the same session.
CC_PERMISSION_MODE_ENV = "KIROCREW_CC_PERMISSION_MODE"


def resolve_cc_permission_mode(explicit: str | None, backend: str) -> str | None:
    """The ``permissions.defaultMode`` a session seeds, or ``None`` to seed nothing.

    Two opt-ins, one answer: the caller's own per-session request (the dashboard
    slot's Auto intent) first, then :data:`CC_PERMISSION_MODE_ENV` for an operator
    who wants every session on the backend's classifier. On ``None`` the seeded
    ``settings.local.json`` names ``defaultMode: default`` unless another settings
    file picks the mode; then it names none and the session starts in that file's
    mode. With
    :data:`CC_PIN_INHERITED_MODE_ENV` on, ``AcpClient._pin_claude_starting_mode``
    then moves an ``auto`` or ``bypassPermissions`` start of a session that
    carries Crew's tools to ``default``, at or above the adapter's version floor.

    Fail-closed in both axes. A backend that seeds no per-session settings file
    gets ``None``, asked of :data:`ACP_BACKENDS_SEED_LOCAL_SETTINGS` rather than of
    the backend id, so a future seeding adapter joins the set instead of editing
    this. And ``auto`` EXACTLY is the only value that resolves: a typo, a stray
    space, a stale value or an inherited ``bypassPermissions`` resolves to ``None``
    rather than to a wider surface than the one it names.

    An unrecognised value is not silently dropped, because that is the failure this
    whole path was reported for: a lever an operator believes is set, doing nothing,
    with every other signal reading healthy. It warns and names what it read.
    """
    # Function-scope import, not module-scope: this module is on the load path of
    # ``KiroCrewConfig.load()`` and stays free of ``kiro_crew.acp`` there (see the
    # import-light note in ``kiro_crew.acp_backends``; ``test_acp_capability_sets_leaf``
    # pins it in a subprocess).
    from kiro_crew.acp.types import CC_PERMISSION_MODE_AUTO

    if backend not in ACP_BACKENDS_SEED_LOCAL_SETTINGS:
        return None
    requested = explicit or os.environ.get(CC_PERMISSION_MODE_ENV) or ""
    if requested == CC_PERMISSION_MODE_AUTO:
        return CC_PERMISSION_MODE_AUTO
    if requested:
        logger.warning(
            "permission mode %r is not recognised (only %r is); this session runs as "
            "if no mode was requested",
            requested,
            CC_PERMISSION_MODE_AUTO,
        )
    return None


#: Operator lever, off by default, read by :func:`resolve_cc_pin_inherited_mode`.
CC_PIN_INHERITED_MODE_ENV = "KIROCREW_CC_PIN_INHERITED_MODE"


def resolve_cc_pin_inherited_mode() -> bool:
    """Whether a claude session that carries Crew's tools has its starting mode pinned.

    Off by default: such a session keeps the mode the user's own settings or its
    resumed transcript start it in, ``auto`` included. On, an ``auto`` or
    ``bypassPermissions`` start that Crew did not request is moved to ``default``
    before the first prompt (``AcpClient._pin_claude_starting_mode``). A truthy
    value (``1``, ``true``, ``yes``, ``on``) turns it on. Any other value leaves it
    off, and one that is not a falsy spelling warns, since a lever an operator
    believes is set should not do nothing in silence.
    """
    # Function-scope import: an owner module imports only the standard library and
    # the facade at module scope (``test_backends_vocabulary_family``).
    from kiro_crew.constants import ENV_FALSY, ENV_TRUTHY

    raw = os.environ.get(CC_PIN_INHERITED_MODE_ENV, "")
    value = raw.strip().lower()
    if value in ENV_TRUTHY:
        return True
    if value and value not in ENV_FALSY:
        logger.warning(
            "%s=%r is not recognised (set it to 1 to turn it on); the starting-mode "
            "pin stays off",
            CC_PIN_INHERITED_MODE_ENV,
            raw,
        )
    return False


# Which model-registry NAMESPACE a backend's ids live in. This is a registry index
# key, NOT a provider-identity check (see agent_sdk.provider_identity, note 3): a
# context window is a property of the MODEL, so the same model reached via two
# backends shares one namespace. Two consumers read it, which is why every known
# backend is mapped rather than only the members of one set: the wire-id fold for an
# ``ACP_BACKENDS_ADVERTISED_MODEL_SELECTION`` member picks its registry index here,
# and :func:`kiro_crew.agent_sdk.capabilities.capabilities_for` reads it for EVERY
# backend to fill ``SessionCapabilities.model_id_namespace``. Defaults to the
# ``acp`` (kiro) namespace, where
# every non-claude id the registry carries lives today. The literals are the
# model_registry's own provider keys, spelled here rather than imported to keep
# this load-path leaf free of a ``kiro_crew.model_registry`` dependency.
#
# ``ACP_BACKEND_CODEX`` gets its OWN key. The same key also selects the bucket of
# the cross-session advertised-model cache (``model_registry.advertised_models``),
# and codex's served ids (``gpt-5.4``, ``gpt-5.4-codex``, ...) are a different
# vocabulary from the kiro ids that live under ``acp``. Sharing the bucket would
# let a codex session overwrite what the picker offers for a kiro-family harness.
# The static registry has no ``codex`` provider, so the translation into this
# namespace is a passthrough -- which is exactly right for ids the backend itself
# advertised.
_MODEL_REGISTRY_NAMESPACE_BY_BACKEND: dict = {
    ACP_BACKEND_CLAUDE: "claude_code",
    ACP_BACKEND_KIRO: "acp",
    ACP_BACKEND_KAS: "acp",
    ACP_BACKEND_CODEX: "codex",
    # opencode gets its own key for the same reason codex does: its ids are
    # ``provider/model`` pairs drawn from the operator's own provider list, so
    # sharing the ``acp`` bucket would let one harness overwrite what the picker
    # offers for another.
    ACP_BACKEND_OPENCODE: "opencode",
    # pi likewise: ``provider/model`` pairs from the operator's own models.json.
    ACP_BACKEND_PI: "pi",
    # MiMo Code likewise, and not opencode's bucket even though it forks opencode:
    # its provider list is its own (``xiaomi/…``, ``mimo/…``), so a shared bucket
    # would let one harness's advertised ids replace what the picker offers for the
    # other.
    ACP_BACKEND_MIMOCODE: "mimocode",
    # goose likewise, and it is the sharpest case: its ``session/new`` advertises the
    # whole provider catalog it could reach, so sharing the ``acp`` bucket would not
    # merely mix two harnesses' ids -- it would replace kiro-cli's advertised catalog
    # with a list of every provider goose knows about.
    ACP_BACKEND_GOOSE: "goose",
    # deepseek gets its own key on the strongest form of the same reason: its ids are
    # JSON-encoded ``[provider, model]`` pairs from its own catalog, a vocabulary no
    # other harness spells, so a shared bucket would offer the picker ids that only
    # one backend can accept.
    ACP_BACKEND_DEEPSEEK: "deepseek",
    # copilot gets its own key: its ids are the Copilot service's catalog
    # (``auto``, ``claude-sonnet-4.5``, ``gpt-5.4`` ...) as that account is entitled
    # to them, so sharing the ``acp`` bucket would let a Copilot session replace the
    # list the picker offers for kiro-cli with models kiro-cli cannot serve.
    ACP_BACKEND_COPILOT: "copilot",
    # strands gets its own key: its ids are ``provider/model`` strings (or bare
    # Bedrock ids) the Strands CLI resolves, a vocabulary no other harness serves.
    ACP_BACKEND_STRANDS: "strands",
    ACP_BACKEND_ANTIGRAVITY: "antigravity",
}


#: Backends that take their model as a LAUNCH argument and have no model channel on
#: the ACP wire. The Strands CLI's Python-project mode reads ``--model`` when it
#: starts and answers no ``session/set_model`` or model config option, so a member's
#: startup apply sends nothing (the spawn already passed the pin). A switch on an idle
#: session replaces the process with one launched on the new model, and that process
#: ``session/load``s the same session id, so the harness replays its own history
#: (``acp.launch_tuning``). Strands' own TUI switches the same way: it restarts its
#: worker on the new model. Such a harness advertises no model list either, so its
#: picker offers ``auto`` and the model Kiro Crew's settings name for it, and an id
#: another harness's catalog owns is refused rather than relaunched on.
ACP_BACKENDS_MODEL_AT_LAUNCH: FrozenSet[str] = frozenset({ACP_BACKEND_STRANDS})

#: Backends on which ONE process can run each of its sessions on its own model,
#: because the model request names the session it is for. A sub-agent given a
#: session on its parent's process can then be put on its own pin there
#: (``apply_configured_model``); on a non-member a pin needs a process of its own,
#: which is what the sub-agent start gives it.
#:
#: Opt-in, like every capability set, and a SEPARATE claim from the two channel
#: sets above: those say which request switches a model, this says the switch
#: reaches one session of a process that hosts several. kiro-cli is a member on
#: ``session/set_model`` and codex on ``session/set_config_option``: both requests
#: carry the ``sessionId`` (``AcpSessionHandle.set_model``), and both harnesses
#: host a parent and its sub-agents on one process (``ACP_BACKENDS_SESSION_SHARING``).
#: KAS is a member: the engine writes a model to the addressed session's own state,
#: so two sessions of one process run on two models (measured on ``@kiro/agent``
#: 0.66.127, one session switched to another model while its sibling kept its
#: own). It is read only for a parent whose process may host sub-agents
#: (``ACP_BACKENDS_SESSION_SHARING`` plus ``acp.kas_subagent_sharing``).
ACP_BACKENDS_MODEL_PER_SESSION: FrozenSet[str] = frozenset(
    {ACP_BACKEND_KIRO, ACP_BACKEND_CODEX, ACP_BACKEND_KAS}
)

#: Backends that take their reasoning effort as a LAUNCH argument, by the same
#: mechanism: the Strands CLI reads ``--effort`` when it starts, so a level is
#: applied at spawn and a change relaunches the process and reloads the session. A
#: separate set from the model one because the two flags are separate facts of the
#: CLI, and a harness can take one at launch and the other on the wire.
#:
#: antigravity is NOT a member of either launch set: Antigravity ACP 1.4.4
#: advertises ``model`` and ``thinking_level`` select options on ``session/new``
#: and ``session/load`` (``test/fixtures/acp_frames/antigravity/handshake-live.jsonl``)
#: and is launched with no model or effort argument, so both change on the live
#: session (:data:`ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION`,
#: :data:`ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION`).
ACP_BACKENDS_EFFORT_AT_LAUNCH: FrozenSet[str] = frozenset({ACP_BACKEND_STRANDS})

#: The levels each member of :data:`ACP_BACKENDS_EFFORT_AT_LAUNCH` takes on its argv.
#: Strands: ``EFFORT_LEVELS`` in ``@strands-agents/harness``, read by
#: ``cli/arguments.js`` in the pinned release; each of Crew's own levels is spelled the
#: same there.
EFFORT_LEVELS_AT_LAUNCH_BY_BACKEND: Mapping[str, FrozenSet[str]] = {
    ACP_BACKEND_STRANDS: frozenset(
        {"auto", "off", "minimal", "low", "medium", "high", "xhigh", "max"}
    ),
}


def launch_effort_supported(backend: str, level: str) -> bool:
    """Whether a launch-effort harness's CLI takes *level* on its argv.

    The one vocabulary a live change, every cold start and the launch argv judge a
    level by, so a level the switch accepted is the level the next start launches
    with. ``False`` for any backend outside the table.
    """
    return bool(level) and level in EFFORT_LEVELS_AT_LAUNCH_BY_BACKEND.get(backend, ())


#: Backends whose context-window TIER is a launch argument while the model itself
#: travels on the wire. Copilot CLI serves a long-context tier (~1M tokens on the
#: models priced for it) only through ``--context long_context`` or its persisted
#: ``contextTier`` setting: its ``session/new`` advertises plain ids, no context
#: option and no per-model eligibility. The tier holds for the process across a
#: ``model`` config-option switch. So a member's picker offers a
#: :data:`LONG_CONTEXT_MODEL_SUFFIX` sibling of every advertised model, the launch
#: passes the flag when the pin carries the suffix, the wire gets the bare id, and a
#: switch that changes the tier relaunches the process and reloads the session.
ACP_BACKENDS_CONTEXT_TIER_AT_LAUNCH: FrozenSet[str] = frozenset({ACP_BACKEND_COPILOT})

#: The suffix that names a long-context pick, spelled like claude-agent-acp's window
#: ids so every existing window-suffix reader (the effort split, the wire-key fold,
#: the cold-cache spelling ladder) already treats it as a window rather than an effort.
LONG_CONTEXT_MODEL_SUFFIX = "[1m]"


def long_context_pick(backend: str, model_id: str) -> tuple[str, bool]:
    """``(wire_id, long)`` for a model pick on *backend*.

    A member's ``<id>[1m]`` pick is the bare ``<id>`` on the wire with the long tier
    at launch. Any other pick, or any pick on another backend, is returned unchanged
    with ``False``, so a harness that serves ``[1m]`` ids itself keeps them.
    """
    if backend not in ACP_BACKENDS_CONTEXT_TIER_AT_LAUNCH or not model_id:
        return model_id, False
    if model_id.lower().endswith(LONG_CONTEXT_MODEL_SUFFIX):
        base = model_id[: -len(LONG_CONTEXT_MODEL_SUFFIX)]
        if base:
            return base, True
    return model_id, False


def launch_context_tier(backend: str, model_id: str) -> bool | None:
    """The context tier a pick launches *backend* on: True long, False default.

    None for no pick or ``auto``: the launch names no tier and the CLI's own saved
    setting decides, so the running tier is unknown and any concrete pick differs.
    """
    if not model_id or model_id.strip().lower() == "auto":
        return None
    return long_context_pick(backend, model_id)[1]


def with_long_context_variants(backend: str, rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """*rows* followed by a long-context sibling of each advertised model, for a member.

    The siblings come after every advertised row, in the same order, so a channel
    picker that keeps only its first rows (Discord and Telegram stop at 24) still
    offers every model it would without them. ``auto`` gets none: the service picks
    its model, so no tier can be chosen for it. A sibling the list already carries is
    not added twice. Non-members get *rows*.
    """
    if backend not in ACP_BACKENDS_CONTEXT_TIER_AT_LAUNCH:
        return rows
    present = {str(row.get("modelId") or "") for row in rows}
    out: list[dict[str, str]] = list(rows)
    for row in rows:
        mid = str(row.get("modelId") or "")
        if not mid or mid == "auto" or long_context_pick(backend, mid)[1]:
            continue
        variant = mid + LONG_CONTEXT_MODEL_SUFFIX
        if variant in present:
            continue
        present.add(variant)
        name = str(row.get("name") or mid)
        out.append({**row, "modelId": variant, "name": f"{name} (long context)"})
    return out


def model_registry_namespace(backend: str) -> str:
    """The model-registry namespace key for *backend* (default ``acp``)."""
    return _MODEL_REGISTRY_NAMESPACE_BY_BACKEND.get(backend, "acp")
