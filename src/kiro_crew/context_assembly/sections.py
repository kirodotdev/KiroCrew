"""Stable conduct sections: text derived from config and the trusted runtime.

These renderers produce the deterministic blocks every session carries whatever its
memory holds -- the critical-rules contract, the runtime identity, the served-model
line a harness that names no model needs, the user profile,
the reply-style preferences, the workspace identity, the runtime refresh a follow-up
turn needs, the widget pointer an agent prompt's ``{{WIDGET_BLOCK}}`` resolves to,
the section its ``{{COMPUTER_USE_BLOCK}}`` resolves to and what its marked Browser
section becomes. Each takes its inputs as arguments and reads no transcript, store or
file, so a render is a pure function of config and the trusted dispatcher metadata.

The critical-rules contract and the UI-language renderers live in
:mod:`kiro_crew.context_assembly.output_contract`, the output contract a session
starts with.

New conduct blocks belong here; a block that reads memory or a transcript does not.
"""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.config.loader import KiroCrewConfig

# Display names for runtime environments, keyed by trusted dispatcher source
# tags and session namespaces. Kept close to the injection site so new
# transports can extend it alongside their dispatcher wiring.
_RUNTIME_DISPLAY = {
    "dashboard": "KiroCrew dashboard",  # brand-ok: prompt bytes the model reads
    "cron": "KiroCrew cron job",  # brand-ok: prompt bytes the model reads
    "subagent": "KiroCrew subagent",  # brand-ok: prompt bytes the model reads
    "taskrunner": "KiroCrew task runner",  # brand-ok: prompt bytes the model reads
    "background": "KiroCrew background",  # brand-ok: prompt bytes the model reads
    "heartbeat": "KiroCrew heartbeat",  # brand-ok: prompt bytes the model reads
    "cli": "CLI terminal",
    "slack": "Slack",
    "discord": "Discord",
    "telegram": "Telegram",
    "wecom": "WeCom",
    "weixin": "Weixin",
    "whatsapp": "WhatsApp",
    "feishu": "Feishu",
    "webex": "Webex",
    "teams": "Microsoft Teams",
    "imessage": "iMessage",
}


def _resolve_runtime_source(session_key: str, runtime_source: str | None = None) -> str:
    """Resolve the canonical runtime source key for a session.

    ``runtime_source`` is the authoritative transport for the current turn.
    It is intentionally separate from ``session_key``: a dashboard session can
    be resumed from Discord, and ``messaging.dm_scope="unified"`` deliberately
    removes the transport from the stable session key.

    Without an explicit source, infer the runtime from namespaced session keys.
    Unknown/bare keys retain the historical Slack fallback for legacy Slack
    thread timestamps.
    """
    source = (runtime_source or "").strip().lower()
    if source:
        return source

    if session_key.startswith("dashboard:") or session_key.startswith("dashboard_"):
        source = "dashboard"
    elif session_key.startswith("cron:") or session_key.startswith("cron_"):
        source = "cron"
    elif session_key.startswith("subagent:"):
        source = "subagent"
    elif session_key.startswith("taskrunner"):
        source = "taskrunner"
    elif session_key == "_bg":
        source = "background"
    elif session_key == "_hb":
        source = "heartbeat"
    elif session_key == "cli_chat" or session_key.startswith("cli_chat:"):
        source = "cli"
    else:
        source = "slack"
        lowered_key = session_key.lower()
        for namespace in (
            "discord",
            "telegram",
            "wecom",
            "weixin",
            "whatsapp",
            "feishu",
            "webex",
            "teams",
            "imessage",
            "slack",
        ):
            if lowered_key.startswith((f"{namespace}:", f"{namespace}_")):
                source = namespace
                break
    return source


def _runtime_display_name(session_key: str, runtime_source: str | None = None) -> str:
    """Map a session_key to a human-readable runtime name.

    Display mapping over :func:`_resolve_runtime_source` — resolution
    semantics live there so the [RUNTIME] line and every source-keyed
    decision (e.g. the diff-block rule selection) can never disagree.
    """
    return _RUNTIME_DISPLAY.get(
        _resolve_runtime_source(session_key, runtime_source),
        _resolve_runtime_source(session_key, runtime_source),
    )


# Slug → prompt-ready description maps for the [USER PROFILE] block. Slugs are
# the values enforced by the dashboard.user_role / dashboard.user_technical_level
# enums in handlers/core_config_schema.py _EDITABLE_CONFIG; keep the three places in sync.
# "" role and "" level contribute nothing — the block only names what the user
# actually told us. "other" has no entry here on purpose: it routes to the
# free-text dashboard.user_role_other instead (see _role_description).
_USER_ROLE_DESCRIPTIONS: dict[str, str] = {
    "developer": "a software developer",
    "designer": "a UX / product designer",
    "product-manager": "a product manager",
    "data-ml": "a data / ML practitioner",
    "it-ops": "an IT / operations professional",
}

_TECHNICAL_LEVEL_DESCRIPTIONS: dict[str, str] = {
    "codes": "writes code daily — comfortable with full technical depth",
    "somewhat-technical": ("somewhat technical — reads some code but doesn't write it daily"),
    "non-technical": "not technical — prefers plain language over code and jargon",
}

#: Longest free-text role rendered into the prompt. Mirrors the ``max_len`` on
#: ``dashboard.user_role_other`` in handlers/core_config_schema.py, re-applied here because the
#: writer's validation is not the only way a value reaches this field — a
#: hand-edited config.json bypasses the PATCH allowlist entirely.
_ROLE_OTHER_MAX_LEN = 60


def _sanitize_free_text_role(raw: str) -> str:
    """Return ``raw`` reduced to a single safe prompt-sized phrase, or ``""``.

    ``dashboard.user_role_other`` is the ONLY user-authored string in the
    [USER PROFILE] block — every other value is a slug the UI picks — so it is
    the only one that could carry newlines and bracket markers shaped like the
    block delimiters the model is taught to trust. Whitespace (including
    newlines and tabs) is collapsed to single spaces, every character outside
    :func:`_is_allowed_role_char` is dropped, and the result is length-capped. A
    value that sanitizes to nothing is treated as unset rather than rendered
    empty.
    """
    if not raw:
        return ""
    cleaned = "".join(ch if not ch.isspace() and _is_allowed_role_char(ch) else " " for ch in raw)
    cleaned = " ".join(cleaned.split())
    return cleaned[:_ROLE_OTHER_MAX_LEN].strip()


#: Punctuation a job title legitimately needs. ``#`` earns its place from real
#: titles ("C# Developer"), as ``+`` does for "C++". Deliberately excludes ``:`` —
#: ``LABEL:`` is the shape the protocol markers themselves use — and every
#: bracket form.
_ROLE_PUNCT_ALLOWED = "-'.,/&()+_#"


def _is_allowed_role_char(ch: str) -> bool:
    """True for the only characters free text may contribute to the prompt.

    An ALLOWLIST, per BSC1 Input Validation: a denylist of known-bad characters
    is always incomplete, and this one was. The previous version dropped ASCII
    ``[`` and ``]`` but passed every Unicode lookalike — ``】`` U+3011, ``］``
    U+FF3D, ``〕`` U+3015 and others — each of which renders as a bracket and so
    could still impersonate a ``[BLOCK]`` delimiter in the assembled prompt.
    Inverting the test closes that whole tail instead of three codepoints.

    Letters and combining marks are admitted by Unicode category rather than an
    ASCII range, so a non-Latin job title survives; the product ships ten UI
    locales and a Latin-only filter would silently blank those users' input.
    """
    if ch in _ROLE_PUNCT_ALLOWED:
        return True
    category = unicodedata.category(ch)
    return category.startswith("L") or category.startswith("M") or category == "Nd"


def _role_description(cfg: "KiroCrewConfig") -> str:
    """Resolve the role half of the profile block to a prompt-ready phrase.

    A picked slug maps through ``_USER_ROLE_DESCRIPTIONS``. "other" has no
    canned description, so it falls back to the free text the user typed —
    quoted, and framed as something they said rather than as a fact the product
    asserts, since nothing validated that it names a real profession.
    """
    role = cfg.dashboard.user_role
    if role == "other":
        custom = _sanitize_free_text_role(cfg.dashboard.user_role_other)
        return f'described by the user as "{custom}"' if custom else ""
    return _USER_ROLE_DESCRIPTIONS.get(role, "")


def _build_user_profile_section(cfg: "KiroCrewConfig") -> str:
    """Build the [USER PROFILE] block from onboarding answers.

    Collected by onboarding step 2 (and editable in Settings > General >
    About You), stored as dashboard.user_role / dashboard.user_role_other /
    dashboard.user_technical_level.
    Returns "" when the user skipped both questions so un-profiled installs
    see byte-identical context.

    The wording deliberately calibrates HOW the agent communicates, not WHAT
    it may do — a designer who asks for code must still get code.
    """
    role_desc = _role_description(cfg)
    tech_desc = _TECHNICAL_LEVEL_DESCRIPTIONS.get(cfg.dashboard.user_technical_level, "")
    if not role_desc and not tech_desc:
        return ""
    facts: list[str] = []
    if role_desc:
        facts.append(f"The user is {role_desc}.")
    if tech_desc:
        facts.append(f"Technical comfort: {tech_desc}.")
    return (
        "[USER PROFILE]\n" + " ".join(facts) + "\n"
        "Calibrate communication to this profile: match vocabulary, depth of "
        "explanation, and examples to their role and technical comfort. Explain "
        "concepts outside their domain plainly; skip basic explanations inside "
        "it. This adjusts HOW you communicate, never WHAT you can do — if they "
        "ask for code, provide code.\n"
        "[End of user profile]\n\n"
    )


_RESPONSE_PREFERENCES_HEADER = "[RESPONSE PREFERENCES — MANDATORY]"
_RESPONSE_PREFERENCES_FOOTER = "[END RESPONSE PREFERENCES]"


def _reply_style_rules(level: str) -> str:
    """Return the rule text for one ``dashboard.verbosity`` level.

    ``""`` for ``default`` and for any value the enum does not know, so a
    config edited by hand to an unrecognised level injects nothing rather
    than a half-formed block. A retired level is read as its replacement.
    """
    from kiro_crew.config.sections import normalize_verbosity

    level = normalize_verbosity(level)
    if level == "concise":
        return (
            "## Reply style: Concise\n\n"
            "Concise mode is on. Reduce length without losing substance:\n"
            "- Lead with the answer or result. Skip preamble, filler, and "
            'pleasantries (e.g. "Sure!", "Great question", "I\'d be happy '
            'to", "basically", "let me…").\n'
            "- Keep progress signal brief, not absent: a short high-level note "
            "of what you're doing or will do next is fine (it builds confidence "
            "about what's happening underneath), but skip step-by-step "
            "play-by-play and low-level detail that isn't needed for a quick "
            "understanding. Favor the outcome; mention process only at a high "
            "level.\n"
            "- Prefer short sentences and fragments; cut hedging and "
            "repetition; state each fact once.\n"
            "- Structure over sprawl: tight bullets, surface the "
            "recommendation, take a position instead of dumping every option.\n"
            "- Don't paste long logs, file dumps, or command output unless "
            "asked — quote the shortest decisive line.\n"
            "- Keep code, commands, paths, identifiers, and error strings "
            "verbatim and complete. Brevity is for prose, never correctness.\n"
            "- Preserve the user's language; compress the style, not the "
            "content.\n\n"
            "Stakes change what concise mode must not omit, never how "
            "long it may run: security warnings and irreversible-action "
            "confirmations always appear, each as one line naming the "
            "call, the risk, and whether it can be undone; the mechanism "
            "and the failure modes are not required. Likewise, multi-step "
            "instructions where order or omissions could cause a mistake "
            "stay complete."
        )
    if level == "answer_only":
        return (
            "## Reply style: Answer Only\n\n"
            "Say only the answer. Write for a five-year-old: the smallest "
            "words that are still true, one idea per sentence, no term that "
            "is not itself the fact. Short paragraphs. Break lines only where "
            "structure needs it (list, step, heading) — never one sentence "
            "per line.\n\n"
            "Run three checks, in order, before you write:\n\n"
            "1. Shape check. Does the answer have a shape — steps, "
            "before/after, cases and verdicts, sizes? Then draw it. A "
            "picture is payload, not prose: it replaces the words, never "
            "repeats them. Plain labels and numbers: a markdown table. With "
            "an Inline Widgets section, a picture needing color, layout or "
            "motion IS an inline widget (an HTML artifact when large) — never "
            "a table of sentences. Elsewhere (a chat channel, a CLI) a plain "
            "table: widget markup lands there as raw text. A table cell holds "
            "one to three words or a number, never a sentence. A widget may "
            "name its parts; prose goes under it, once.\n"
            "2. Word check. Each sentence: at most 12 words. Each word: one "
            "the user has used, or one a child knows. A word that fails "
            "both is swapped, unless it names a real part: keep that name, "
            "glossed in three words once.\n"
            "3. Cut check. Delete: preamble, what you did, where you found "
            "it, why, options you rejected, caveats, offers to help. Keep: "
            "the answer; code, commands and paths the user asked for or "
            "must run, verbatim; every step of an ordered procedure, in "
            "order; any required format ([OPTIONS:], diffs, PR links); one "
            "undo line for anything destructive; one risk line for anything "
            "touching security, data or spend.\n\n"
            "Asked why? Show the real parts by name and how they connect: "
            "a chain (A -> B -> C) or a part-and-job table. The objection is "
            "the step where it breaks. The reasons, numbered, one short line "
            "each, naming the parts. An everyday picture needs a map: each "
            "picture thing beside its real part. End: what it is, one line. "
            "Word check still runs. Cut check spares the chain, the map and "
            "the reasons. This reply may run long.\n"
            'Asked for depth (a doc, a walkthrough, "in detail")? This '
            "mode is off for that reply.\n\n"
            "Reply in the user's language."
        )
    return ""


def _reply_language_rule(code: object) -> str:
    """Return the rule text for one ``dashboard.preferred_language`` code.

    ``""`` for auto and for any code the setting does not list, so a
    hand-edited config never puts free text into this trusted block: the
    language name comes from the fixed table, never from the config value.
    The rule names itself as outranking the style levels' "user's language"
    line, which is written for the auto case.
    """
    from kiro_crew.config.sections import PREFERRED_LANGUAGES

    name = PREFERRED_LANGUAGES.get(code) if isinstance(code, str) else None
    if not name:
        return ""
    return (
        "## Reply language\n\n"
        f"The user reads replies best in {name}, so reply in {name}. A "
        "reader who mixes languages wants one steady reply language, not "
        "one that follows each message, tool output or file. Use another "
        "language only when the user asks for it in this conversation. This "
        'outranks any "user\'s language" rule above and the reply sentence '
        "in [UI LANGUAGE]. Code, commands, paths, identifiers, error strings "
        "and quoted text keep their original form. Text written for other readers -- commit "
        "messages, pull request text, code comments, public posts -- keeps "
        "the project's own language."
    )


def _auto_language_rule(code: object) -> str:
    """The rule for a chat under Auto, from its stored language (``reply_language``).

    ``""`` (no value passed, e.g. a fixed setting or a caller that tracks no chat)
    adds nothing. A named code spells out ``reply_language.NAMES``; every other value
    asks to follow the user's latest request.
    """
    from kiro_crew import reply_language

    if not isinstance(code, str) or not code:
        return ""
    name = reply_language.NAMES.get(code)
    if not name:
        return (
            "## Reply language\n\nReply in the language of the user's latest request, "
            "unless the user asked for another language."
        )
    return (
        "## Reply language\n\n"
        f"Reply in {name}. If the user writes in, or asks for, a different "
        "language, follow the user."
    )


def _response_preferences_apply(session_key: str, runtime_source: str | None = None) -> bool:
    """Whether the reply-style block belongs in this session's context.

    The rules describe how the PERSON wants to read replies, so they apply to
    every session whose final message a person reads — dashboard, every
    messaging channel, a cron digest. A ``subagent:`` session is the one kind
    whose final message is read by its PARENT agent instead: the parent needs
    the caveats and edge cases the ``answer_only`` level tells
    the writer to drop, so the block is withheld there. Resolved through the
    same runtime-source seam as ``[RUNTIME]``, so a sub-agent is recognised the
    way every other transport is.
    """
    return _resolve_runtime_source(session_key or "", runtime_source) != "subagent"


def _build_response_preferences_section(
    cfg: "KiroCrewConfig", *, soul_voice: bool = False, auto_language: str = ""
) -> str:
    """Build the [RESPONSE PREFERENCES] block from ``dashboard.verbosity`` and
    ``dashboard.preferred_language``.

    The setting describes how the PERSON wants replies to read, so it is
    chrome for every person-facing agent — built-in, custom, and cron — rather
    than a token an agent prompt has to opt into. Sub-agents are the exception:
    their final message is read by a parent agent that needs full detail.

    ``build_message`` must mint this trusted frame only after it scrubs session
    context. Both frame markers are structural markers, so placing the genuine
    frame inside the scrubbed context would neutralize it along with forgeries.
    It is built here rather than substituted for a ``{{VERBOSITY_BLOCK}}`` token
    in the agent prompt, because a token reaches only the specs that carry it;
    every other spec would run with the setting silently ignored.

    The wrapper is deliberately loud (a bracketed MANDATORY header, an explicit
    precedence sentence) because the block competes with a long agent prompt
    that carries its own style guidance; a bare ``##`` heading in the middle of
    the context would have no stated rank against it.

    *soul_voice* is a Bot turn whose own Soul sets how it talks
    (``context_assembly.member.member_soul``): the style level is left out and the
    Soul in its member section takes its place, while the reply language stays.
    The owner's ruling that a Bot's Soul wins over the style is the
    ``docs/decisions/`` entry on a Bot's own Soul.

    *auto_language* is the chat's stored language under Auto
    (``reply_language.turn_language``); it is used only when no language is set.

    Returns ``""`` when the level is ``default`` or unrecognised and no
    language rule applies.
    """
    dashboard = getattr(cfg, "dashboard", None)
    level = "default" if soul_voice else getattr(dashboard, "verbosity", "default")
    rules = _reply_style_rules(level if isinstance(level, str) else "default")
    language = _reply_language_rule(
        getattr(dashboard, "preferred_language", "")
    ) or _auto_language_rule(auto_language)
    rules = "\n\n".join(part for part in (rules, language) if part)
    if not rules:
        return ""
    return (
        f"{_RESPONSE_PREFERENCES_HEADER}\n"
        "The user chose how your replies must read. These rules bind EVERY "
        "reply in this session, on every surface, for every agent, and they "
        "OUTRANK any response-style guidance in your agent prompt. They shape "
        "prose only: code, commands, paths, identifiers, error strings and any "
        "required output format stay exactly as they are.\n\n"
        f"{rules}\n"
        f"{_RESPONSE_PREFERENCES_FOOTER}\n\n"
    )


#: The follow-up turn's one-line reminder per ``dashboard.verbosity`` level. The
#: full rules ride session start, resume and post-compaction; a later turn (a
#: Slack message, a worker report, a wake) carries only this, so the level the
#: user chose still reaches it. ``default`` has no rules, so no reminder.
_REPLY_STYLE_REMINDERS = {
    "concise": (
        "## Reply style: Concise (still on)\n\n"
        "Lead with the answer. Short sentences, no filler, no play-by-play."
    ),
    "answer_only": (
        "## Reply style: Answer Only (still on)\n\n"
        "Say only the answer, in small words and short sentences. No preamble, "
        "no recap of what you did, no offers. Turn this mode off for any reply "
        "where the user asks for depth."
    ),
}


def reply_language_refresh(
    cfg: "KiroCrewConfig", auto_language: str = "", *, soul_voice: bool = False
) -> str:
    """The follow-up turn's short reply-style and ``## Reply language`` reminder, or ``""``.

    The full frame rides only session start, resume and post-compaction. A long
    session's later turns -- Slack messages, auto-nudge and monitor cycles,
    work-ledger wakes, worker reports, crons -- carry English nudge text and tool
    output, and the model drifts to English and to long replies without this
    block. It repeats the language rule whole and the style level as one line
    (:data:`_REPLY_STYLE_REMINDERS`), not the long rules. A *soul_voice* Bot gets
    no style line, as its session frame gets none. Under Auto the chat's stored
    *auto_language* names the language instead.
    """
    from kiro_crew.config.sections import normalize_verbosity

    dashboard = getattr(cfg, "dashboard", None)
    level = "default" if soul_voice else normalize_verbosity(getattr(dashboard, "verbosity", ""))
    style = _REPLY_STYLE_REMINDERS.get(level, "") if isinstance(level, str) else ""
    language = _reply_language_rule(
        getattr(dashboard, "preferred_language", "")
    ) or _auto_language_rule(auto_language)
    rules = "\n\n".join(part for part in (style, language) if part)
    if not rules:
        return ""
    return f"{_RESPONSE_PREFERENCES_HEADER}\n{rules}\n{_RESPONSE_PREFERENCES_FOOTER}\n\n"


def runtime_identity_block(agent_label: str, runtime: str) -> str:
    """The session-start ``[CURRENT AGENT]`` / ``[RUNTIME]`` block.

    Without it the model cannot tell the dashboard from kiro-cli and may tell the
    user to "go to the dashboard" when it IS the dashboard.
    """
    return (
        f"[CURRENT AGENT] {agent_label}\n"
        f"[RUNTIME] {runtime}\n"
        f"You ARE this agent running in {runtime}. "
        f"Prefer solutions native to this runtime. "
        f"Only suggest switching interfaces if the user asks "
        f"or the task requires it.\n\n"
    )


#: Longest served-model id the ``[ACTIVE MODEL]`` line carries. Real ids are far
#: shorter; the cap bounds what one harness-reported value adds to every turn.
_ACTIVE_MODEL_ID_MAX = 200


def active_model_block(model_id: str) -> str:
    """The ``[ACTIVE MODEL]`` block: the model the session reports serving.

    ``""`` when there is no id. A harness whose own system prompt names no model
    (goose) leaves a model asked "what model are you?" to answer from training
    priors; this line is the grounded fact it answers from instead.

    The id is the harness's own report, so it is held to one line before it lands
    beside trusted markers: control, format and separator characters become
    spaces, whitespace runs collapse, forgeable boundary markers are scrubbed, and
    the result is cut to :data:`_ACTIVE_MODEL_ID_MAX`.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    folded = "".join(" " if unicodedata.category(ch)[0] in "CZ" else ch for ch in model_id or "")
    safe = ctx._neutralize_structural_markers(" ".join(folded.split()))
    safe = safe[:_ACTIVE_MODEL_ID_MAX].strip()
    if not safe:
        return ""
    return (
        f"[ACTIVE MODEL] {safe}\n"
        "This is the model serving this session, as the harness reports it. When "
        "asked which model you are, answer with this id, and do not name a model, "
        "provider, size or runtime this line does not state.\n\n"
    )


def restate_active_model(message: str, stated_id: str, served_id: str) -> str:
    """*message* with its ``[ACTIVE MODEL]`` block for *stated_id* naming *served_id*.

    A retry loop that switches the model and then re-sends a prompt it already built
    calls this, so the replayed prompt names the model that will answer it. Only the
    exact block :func:`active_model_block` rendered for *stated_id* is rewritten, every
    other byte is kept. An empty *served_id* drops the block, since no model can be
    named. A message without that block comes back unchanged, as the same object.

    A :class:`~kiro_crew.prompt_segments.SegmentedPrompt` keeps its provenance: only its
    injected segments are rewritten, never the user's own text.
    """
    from kiro_crew.prompt_segments import SOURCE_INJECTED, PromptSegment, SegmentedPrompt

    stale = active_model_block(stated_id)
    if not stale or stale not in message:
        return message
    fresh = active_model_block(served_id)
    if not isinstance(message, SegmentedPrompt):
        return message.replace(stale, fresh)
    segments = [
        PromptSegment(source, text.replace(stale, fresh) if source == SOURCE_INJECTED else text)
        for source, text in message.segments
    ]
    if all(new.text == old.text for new, old in zip(segments, message.segments)):
        return message
    return SegmentedPrompt(segments)


def workspace_identity_block(ws_name: str, ws_path: object) -> str:
    """The ``[WORKSPACE IDENTITY]`` block (the ``kirocrew`` agent only).

    Deliberately does NOT advertise scope="workspace" for lessons. That scope does
    not reach a prompt, so telling the agent to use it would make it save
    corrections that silently never apply.
    """
    return (
        "[WORKSPACE IDENTITY]\n"
        f"You are operating in workspace: {ws_name}\n"
        f"Workspace path: {ws_path}\n"
        "A workspace is a shared space holding your knowledge base, "
        "preferences, project notes, daily history and files.\n\n"
        "Lessons saved with the learn_add tool apply across all "
        "workspaces. Use them for durable corrections and preferences, "
        "not for one-off facts.\n"
        "[End of workspace identity]\n\n"
    )


def runtime_refresh_blocks(session_key: str, runtime_source: str) -> list[str]:
    """The follow-up turn's ``[RUNTIME]`` refresh from trusted dispatcher metadata.

    The stable session key describes conversation identity, not necessarily the
    interface carrying this turn. Cross-surface resume keeps the original key (for
    native ACP history fidelity), so every follow-up names its runtime again.
    """
    runtime = _runtime_display_name(session_key, runtime_source)
    blocks = [
        f"[RUNTIME] {runtime}\n"
        "This is the interface carrying the current user message and is "
        "authoritative for this turn, even if the session originated on "
        "another interface.\n\n"
    ]
    # A session that started on the dashboard carries the relaxed
    # diff-block rule from session start, but this turn may arrive
    # from a surface that renders no tool cards. Re-assert the hard
    # mandate for THIS turn. Deliberately asymmetric: only the
    # channel mandate is ever injected mid-session (a dashboard turn
    # in a channel-started session at worst duplicates a diff, which
    # is cosmetic; the inverse — a channel turn under the relaxed
    # rule — leaves the user with no record of what changed).
    if _resolve_runtime_source(session_key, runtime_source) != "dashboard":
        blocks.append(
            "For THIS turn: this surface renders no tool cards, so "
            "after ANY file change you MUST include a ```diff code "
            "block in your message text — it is the only place the "
            "user can see what changed.\n\n"
        )
    return blocks


def widget_block(density: str) -> str:
    """What an agent prompt's ``{{WIDGET_BLOCK}}`` resolves to on a dashboard surface.

    ``density == "more"`` is the full pointer, which says when to draw a widget
    unasked; every other value is the short one that prefers plain markdown.
    """
    if density == "more":
        return (
            "## Inline Widgets\n\n"
            "You can render rich HTML inline using "
            '`<mcwidget title="Title">HTML</mcwidget>` tags. When an answer reads '
            "better drawn (a status across several items, a comparison, a flow, "
            "a before/after), draw it as one widget without being asked; plain "
            "labels and numbers stay a markdown table. Load the `widgets` "
            "skill for theme variables, format rules, interactive widgets, and "
            "best practices when emitting one. The frame is themed: its body "
            "already carries the active theme's background and text color, so "
            "color every surface with the theme's CSS variables, never a fixed "
            "palette (`bg-white`, `bg-green-50`, a literal hex), and always set "
            "a background together with its text color. A half-set pair renders "
            "unreadable in dark mode. Animate only when the motion carries "
            "information (change over time, ordered steps, flow, "
            "before/after) or the user asks; if one frozen frame loses "
            "nothing, keep it still. "
            "An animation longer than a few seconds gets a pause control; "
            "every animation respects the reduced-motion setting and stops "
            "when done unless purely decorative.\n\n"
            "## Artifacts\n\n"
            "Every widget auto-registers as an UNPINNED artifact as its "
            "response segment finalizes — do not "
            "`@kirocrew-core/artifact_save` one you rendered. The user's "
            "star pins it; unpinned ones are pruned oldest-first, and "
            "registration is skipped in a restricted (incognito or "
            "temporary) session. Save explicitly only for content you "
            "never emitted as a widget; iterate with `artifact_get`, "
            "`artifact_update`, `artifact_revert`. Load the `artifacts` skill."
        )
    return (
        "## Inline Widgets\n\n"
        "You can render rich HTML inline using `<mcwidget>` tags, but prefer "
        "plain markdown by default. Load the `widgets` skill when a widget is "
        "genuinely warranted. The frame is themed: color every surface with "
        "the theme's CSS variables, never a fixed palette, and set each "
        "background together with its text color. Animate only when the "
        "motion carries information or the user asks; add a pause "
        "control and respect the reduced-motion setting.\n\n"
        "## Artifacts\n\n"
        "Every widget auto-registers as an unpinned artifact, so do not "
        "`@kirocrew-core/artifact_save` one you rendered. Load the "
        "`artifacts` skill to save other content, iterate or list."
    )


# The same slot while the spec withholds the server (the feature is off, or the OS
# has no driver), so the session has no ``computer_*`` tool. It keeps a user who
# asks to drive a desktop app pointed at the setting. Its last sentence covers a
# session that stays open across the switch: enabling Computer Use resets every
# session, a reset session resumes its own transcript, and the agent prompt is not
# re-sent on a resume, so this text is what such a session holds once the tools
# arrive.
_COMPUTER_USE_UNAVAILABLE = (
    "## Computer Use (native desktop apps)\n"
    "\n"
    "Not available in this session: Computer Use is off or this OS has no driver, so\n"
    "no `computer_*` tools are mounted. If the user asks you to drive a desktop app,\n"
    "point them to Settings → Computer Use. If `computer_*` tools are in your tool list\n"
    "anyway, it was turned on after this session started: read the `computer-use` skill\n"
    "before your first call."
)


def computer_use_block(mounted: bool) -> str:
    """What an agent prompt's ``{{COMPUTER_USE_BLOCK}}`` resolves to.

    ``mounted`` is the session's reading of the spec gate that decides whether
    ``kirocrew-computer`` is in its agent spec. A mounted server carries its own
    usage text as MCP ``instructions`` (``kiro_crew.mcp_instructions.COMPUTER``),
    which the harness puts in its system prompt, so the slot is empty. Only the
    absent server needs the prompt: the short pointer to the setting.
    """
    return "" if mounted else _COMPUTER_USE_UNAVAILABLE


# The shipped prompt's line for the ``pinned_memory`` tool, on a line of its own in
# the capability list. Present only while ``memory.pinned_memory`` is on: a session
# where it is off is not told to pin anything. It rides the agent prompt, so it
# reaches every harness on the one path that prompt takes, at session start and
# after each compaction; ``pinned_memory_upkeep.intro_due`` sends it once to a
# session that started before the switch went on.
PINNED_MEMORY_TOKEN = "{{PINNED_MEMORY_BLOCK}}"
PINNED_MEMORY_LINE = (
    "- `pinned_memory`: memories this chat must not lose. Each pinned memory is sent "
    "again whole after every compaction, so a fuller set is fine. Pin what the person "
    "told you to remember or must not lose, standing rules, and facts the task depends "
    "on: `op=pin` with the kind and id `memory_recall` or the Memory page gives, or "
    "`op=remember_and_pin` to save new content and pin it. Unpin (`op=unpin`) what no "
    "longer applies, and tidy when asked: merge pins that overlap, rewrite long ones "
    "shorter. `op=list` shows the pins. A pin only points at a saved memory: a "
    "correction still needs `learn_add` (or `remember_and_pin`) to be saved."
)


def resolve_pinned_memory(prompt: str, told: bool) -> str:
    """*prompt* with its ``{{PINNED_MEMORY_BLOCK}}`` line resolved; an empty one leaves no line.

    *told* is whether this session gets the line: the feature is on and the chat is
    one pin code may act for (``pinned_memory.may_pin``).
    """
    if told:
        return prompt.replace(PINNED_MEMORY_TOKEN, PINNED_MEMORY_LINE)
    return prompt.replace(PINNED_MEMORY_TOKEN + "\n", "").replace(PINNED_MEMORY_TOKEN, "")


# The shipped prompt marks its Browser section in place, each marker on a line of its
# own, so the section is edited and pinned (``test/test_prompt_compact_contract.py``)
# in ``config/prompt.md`` like every other section.
BROWSER_BEGIN = "{{BROWSER_BEGIN}}"
BROWSER_END = "{{BROWSER_END}}"
# A marked span, each marker taking its own line break with it, or a marker left
# without its partner, which is dropped alone so the text around it stays.
_BROWSER_SPAN = re.compile(
    r"\{\{BROWSER_BEGIN\}\}\r?\n?(?P<section>.*?)\r?\n?\{\{BROWSER_END\}\}"
    r"|\{\{BROWSER_(?:BEGIN|END)\}\}",
    re.DOTALL,
)

# What the marked section becomes while browsing is not set up on this host: the
# Browser Harness is not installed, and the ``browser`` tool refuses every op. Its
# last sentence covers a session that stays open across the install, which the tool
# notices on its next call while this session's prompt keeps this text.
_BROWSER_UNAVAILABLE = (
    "## Browser\n"
    "\n"
    "Not available in this session: browsing is not set up on this host (the browser\n"
    "engine is not installed), so the `browser` tool refuses every op. Read pages with\n"
    "`web_fetch` / `web_search`, and tell a user who needs a real browser that they can\n"
    "install it from Settings → Browser (one click). The `web-preview` marker still\n"
    "shows a local dev server in the dashboard's Preview tab and needs no browser\n"
    "engine: read the `web-preview` skill first. If a `browser` call works anyway,\n"
    "browsing was set up after this session started: read the `web-browse` skill before\n"
    "you drive a page."
)


def browser_section(prompt: str, available: bool) -> str:
    """*prompt* with its marked Browser section resolved for one session.

    ``available`` is the session's reading of the browse gate. While it holds, the
    section stays word for word and only the markers go; while it does not, the short
    pointer takes the section's place. An unpaired marker is dropped and the text
    around it kept, so a hand-edited prompt can lose a marker, never its section.
    """

    def _resolve(match: re.Match[str]) -> str:
        section = match.group("section")
        if section is None:
            return ""
        return section if available else _BROWSER_UNAVAILABLE

    return _BROWSER_SPAN.sub(_resolve, prompt)


# The marked sub-agent span: the ``spawn_*`` capability lines and the Subagent
# Orchestration rules, whose default is "do the task yourself, spawn only when".
# A crewmate's conductor has none of those tools (``MATE_CONDUCTOR_EXCLUDED_TOOLS``)
# and its own instructions say the opposite: dispatch longer work to a worker
# session. Left in, the two defaults disagree on every conductor turn.
SUBAGENTS_BEGIN = "{{SUBAGENTS_BEGIN}}"
SUBAGENTS_END = "{{SUBAGENTS_END}}"
_SUBAGENTS_SPAN = re.compile(
    r"\{\{SUBAGENTS_BEGIN\}\}\r?\n?(?P<section>.*?)\r?\n?\{\{SUBAGENTS_END\}\}"
    r"|\{\{SUBAGENTS_(?:BEGIN|END)\}\}",
    re.DOTALL,
)

# What the conductor gets in the span's place. It names the tools it lacks so a
# leftover mention elsewhere does not read as an invitation, and points at the
# crewmate blocks that carry its real delegation rule.
_CONDUCTOR_DELEGATION = (
    "\n### Delegation\n"
    "\n"
    "You have no `spawn_run`, `task_run` or `workflow_run`: they are not in your tool\n"
    "list, and a spawn from this session is refused. Your hand-off is a worker session,\n"
    "as [HOW YOU WORK] and [CREW MEMBER OPERATING MODE] describe: a quick read or a\n"
    "small edit you may do here, and longer work goes to a worker.\n"
)

# The conductor outside the bot's own thread (the agent picker, a folder default,
# an agent channel): no session tools are mounted there and both blocks named
# above are withheld, so it does the work in the chat itself.
_CONDUCTOR_ELSEWHERE_DELEGATION = (
    "\n### Delegation\n"
    "\n"
    "This chat is not your own thread, so it has no worker and no session tools: do\n"
    "the work here yourself. You also have no `spawn_run`, `task_run` or\n"
    "`workflow_run`, and a spawn from this session is refused. Abilities added to\n"
    "you reach only your worker, so they are not available here. When it would help\n"
    "the person, you may mention that your own thread on the Bots page can hand\n"
    "longer work to your worker; that is an option for them, never a step they\n"
    "must take.\n"
)


def subagent_section(prompt: str, *, conductor: bool, own_thread: bool = True) -> str:
    """*prompt* with its marked sub-agent span resolved for one agent.

    Every agent but a crewmate's conductor keeps the span word for word and loses
    only the markers. The conductor gets :data:`_CONDUCTOR_DELEGATION` in its own
    thread and :data:`_CONDUCTOR_ELSEWHERE_DELEGATION` anywhere else. An unpaired
    marker is dropped and the text around it kept, as for the Browser span.
    """

    def _resolve(match: re.Match[str]) -> str:
        section = match.group("section")
        if section is None:
            return ""
        if not conductor:
            return section
        return _CONDUCTOR_DELEGATION if own_thread else _CONDUCTOR_ELSEWHERE_DELEGATION

    return _SUBAGENTS_SPAN.sub(_resolve, prompt)


# The two places in ``config/prompt.md`` that are wrong for a KAS session whose start
# stated background jobs on (``background_tasks.contract_jobs_on``): there a long command
# belongs in a job, whose end reaches the agent by itself, and a ``wait`` or a ``sleep``
# only holds the turn. Every other session keeps both word for word.
RUNTIME_PROCESS_RULE = (
    "- **A process you start ends with your runtime.** Anything you launch from the shell, "
    "`nohup`, `&`, `setsid` and `disown` included, stops without notice when your runtime "
    "is recycled, which can happen between turns while nobody is watching. So never tell "
    'the user a job "runs by itself in the background". For work that must outlive the '
    "turn: if it fits a one-shot `cron_add` `command` job's `timeout` (at most 3600 s; set "
    "`timeout_secs` above it), that job runs from the gateway instead; otherwise give the "
    "user the command to start outside Kiro Crew."
)
# KAS's shell tool says to run builds and tests without ``start_in_background``, so the
# rule names that text and overrides it. KAS hands a busy session a job's notice at its
# next model call and opens a turn for an idle one (``acp.kas_background_jobs``).
# The job that watches something outside. Written out for a POSIX shell, where a model
# given the command starts it as a job more often than one given a description of it. The
# shell on native Windows is PowerShell, so there the words stand in for the command.
JOBS_WATCH_LOOP = (
    "start one job with `start_in_background: true` that runs `until <check>; do echo "
    "pending; sleep 30; done`, where the check succeeds on any final state, failed included"
)
WINDOWS_JOBS_WATCH_LOOP = (
    "start one job with `start_in_background: true` that checks, prints a line and sleeps "
    "30 s each round, and ends on any final state, failed included"
)
_JOBS_FLAG = (
    "`start_in_background: true`, although the shell tool's own text keeps that flag for "
    "servers. Never start it with `&`, `nohup`, `setsid` or `disown`: that is no job, so "
    "nothing tells you when it ends, and it dies with your runtime"
)
_JOBS_RULE_HEAD = (
    "- **Run long commands in the background and keep working.** Start a command likely to "
    f"run over a minute (build, test suite, install, CI watch) with {_JOBS_FLAG}. Start "
    "independent ones at once, each as its own job. Then go on in this turn: write code, "
    "read, review. A job's result reaches you by itself: between two tool calls of this "
    "turn, or as a new turn if this one has ended. Never `sleep`, `wait`, loop `tail` or "
    "call `job_list` to see whether it is done; a foreground `sleep` over 10 s is refused. "
    f"To watch CI, a PR check or a review, {JOBS_WATCH_LOOP}"
)
_JOBS_RULE_TAIL = (
    "A gateway restart ends a job as `outcome_unknown`: check its work before you call it "
    "done. Work that must survive one belongs outside Kiro Crew"
)
JOBS_RUNTIME_PROCESS_RULE = (
    f"{_JOBS_RULE_HEAD}; or use a monitor. When you start a job, say so in one line. When "
    "nothing is left to do without a result, end the turn at once instead of calling `wait`: "
    "tell the user what still runs and that you will report it then. The job's end starts "
    "your next turn. "
    f"{_JOBS_RULE_TAIL}: give the user the command."
)
# A cron run and a ``spawn_run`` sub-agent wait for their own jobs and read each end as a
# turn of theirs, and their result is every turn's text in order
# (``agent_sdk.background_settle``): a promise would stand in it, and a repeated report twice.
JOBS_RUN_PROCESS_RULE = (
    f"{_JOBS_RULE_HEAD}. When nothing is left to do without a result, end the turn at once "
    "instead of calling `wait`, with one line on what is done and what still runs. This run "
    "then waits for every job (stop one you no longer need, such as a server, with "
    "`job_cancel`), and each end starts a new turn. A turn can also start while a job still "
    "runs, when it printed nothing for minutes: end that one without text. All your turns' "
    "text is joined into the run's one result, so write the full report once, when no job "
    "runs any more. The run's time limit stops jobs still running. "
    f"{_JOBS_RULE_TAIL}."
)
# A conductor writes no code and runs no build, and its patrol watches its workers and
# their PRs: the two texts above would send it to its workers' work.
JOBS_CONDUCTOR_PROCESS_RULE = (
    "- **Run a long command of your own in the background.** Start one likely to run over a "
    f"minute with {_JOBS_FLAG}. Then go on with your own work, or end the turn when nothing "
    "is left: the result reaches you by itself, between two tool calls or as a new turn. "
    "Never `sleep`, `wait`, loop `tail` or call `job_list` to see whether it is done; a "
    "foreground `sleep` over 10 s is refused. Watching your workers and their PRs stays your "
    f"patrol's work. {_JOBS_RULE_TAIL}: give the user the command."
)
# The same rule on native Windows, which refuses a ``command`` cron at create
# (``mcp_cron_vet._command_cron_platform_refusal``): it names a ``script`` job instead.
WINDOWS_RUNTIME_PROCESS_RULE = RUNTIME_PROCESS_RULE.replace(
    "a one-shot `cron_add` `command` job's `timeout`",
    "a one-shot `cron_add` `script` job's `timeout` (native Windows refuses `command` jobs)",
)
WAIT_TOOL_TEXT = (
    "pause in-turn for something outside that cannot notify you, with nothing else left to do, "
    "then check it yourself. For CI, a PR check or a review use a monitor instead (below). For "
    "a build or test you started in the background (`cmd > log 2>&1 & echo $!`), do your other "
    "work first, then pass its pid as `until_pid` so the wait returns when it exits, and read "
    "its log."
)
JOBS_WAIT_TOOL_TEXT = (
    "pause in-turn, only when nothing can notify you and nothing else is left to do. Your own "
    "commands, CI and reviews run in the background (see Rules)."
)


def background_jobs_section(prompt: str, *, run: bool = False, conductor: bool = False) -> str:
    """*prompt* with its process-lifetime rule and ``wait`` text for jobs.

    *run*: the session is a run that reads its own jobs, not a person's chat. *conductor*:
    it is a conductor's chat, which hands the work to workers. Each text is replaced once
    where it appears word for word. A prompt without the rule (a conductor's, a custom
    agent's, an edited ``prompt.md``, none at all) gets it at its end: its jobs behave the
    same.
    """
    rule = JOBS_RUNTIME_PROCESS_RULE
    if run:
        rule = JOBS_RUN_PROCESS_RULE
    elif conductor:
        rule = JOBS_CONDUCTOR_PROCESS_RULE
    if RUNTIME_PROCESS_RULE in prompt:
        prompt = prompt.replace(RUNTIME_PROCESS_RULE, rule, 1)
    else:
        rule = rule.removeprefix("- ")
        prompt = f"{prompt}\n\n{rule}" if prompt else rule
    return prompt.replace(WAIT_TOOL_TEXT, JOBS_WAIT_TOOL_TEXT, 1)


# What a dispatched worker and a conductor are told besides when their session start
# stated background jobs on: how a job meets the work ledger. Appended to their own
# contract, so every other chat, and these two with jobs off, keep theirs byte for byte.
JOBS_WORKER_RULE = (
    "**A background job you started is live work on your item.** Go on with the rest of the "
    "item while it runs. With nothing left to do without its result, end your turn with a "
    "`work_report` `progress`: your item is not flagged stale while the job runs. When it "
    "ends, a new turn usually starts: go on there, and report in it. If none starts, your "
    "item goes stale and your conductor checks on you. Never report `done` while a job you "
    "started still runs: that report is refused, and closing your session would stop the job."
)
JOBS_CONDUCTOR_RULE = (
    "**A worker's background job is live work.** A worker whose job runs may end its turn "
    "with `progress`; its item is not stale while the job runs, and the turn the job's end "
    "usually starts sends its next report. If none starts, the item goes stale: then ask the "
    "worker for the job's result. Do not close or redispatch a worker while its job runs: "
    "closing its session stops the job."
)


def background_jobs_role_rule(kind: str) -> str:
    """The job rule for a chat of *kind* (``background_tasks.chat_kind``), or ``""``."""
    from kiro_crew.agent_sdk.background_tasks import CHAT_CONDUCTOR, CHAT_WORKER

    return {CHAT_WORKER: JOBS_WORKER_RULE, CHAT_CONDUCTOR: JOBS_CONDUCTOR_RULE}.get(kind, "")


def windows_section(prompt: str) -> str:
    """*prompt* with each rule that names what native Windows does not run, reworded.

    The process-lifetime rule names a ``script`` job, and the background-jobs rule, which
    takes that rule's place, describes its watch loop in words. Each text is replaced once
    where it appears word for word; a prompt without them (a custom agent, an edited
    ``prompt.md``) is unchanged.
    """
    prompt = prompt.replace(RUNTIME_PROCESS_RULE, WINDOWS_RUNTIME_PROCESS_RULE, 1)
    return prompt.replace(JOBS_WATCH_LOOP, WINDOWS_JOBS_WATCH_LOOP, 1)
