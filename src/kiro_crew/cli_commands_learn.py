"""``kirocrew learn``: save, list and remove learned corrections (lessons).

``_learn`` writes and reads the lesson store without loading the embedding model, so
what it prints says when a saved lesson's vector is filled in later
(``_LEARN_EMBED_NOTE``, ``_LEARN_DEDUP_NOTE``); ``_lesson_scope_suffix`` renders a
lesson's repo scope.

An owner of the mirror facade ``kiro_crew.cli_commands``: callers and tests reach every
name here as ``kiro_crew.cli_commands.<name>``, and a patch through the facade reaches
this module. This module never imports the facade.
"""

from __future__ import annotations

import argparse
import sys
from sqlite3 import Error as StdlibSQLiteError

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.learn import LessonStore
from kiro_crew.project_scope import scope_is_admissible, scope_selector_is_inadmissible
from kiro_crew.security import redact
from kiro_crew.terminal_safe import _TERMINAL_CTRL_RE
from kiro_crew.validation import normalize_lesson_category
from kiro_crew.vector_memory import (
    LessonWriteOutcome,
    VectorMemoryStore,
    _lesson_display_text,
    _lesson_scope,
    _lesson_scope_unusable,
)

# Appended to every `learn add` output that wrote something. This command builds
# its store with no embed_fn (loading the embedding model would add its startup
# cost to every CLI invocation), so an insert lands with a NULL vector and an
# enrichment CLEARS the stored one (the upsert keeps a vector only when the value
# is unchanged). Either way the row is repaired by the gateway's boot-time
# re-embed sweep, not by this process — an unqualified success message would
# overstate what happened, and a user searching semantically before the next
# gateway start would not find the lesson they were just told was saved.
# "once its embedding backend is ready" is the sweep's own guarantee, not
# hedging: _wait_then_backfill defers the sweep to a later boot when the
# embedding model has not landed, so "on its next start" would over-promise.
_LEARN_EMBED_NOTE = (
    "  Stored and keyword-searchable now; the embedding vector is filled by the\n"
    "  gateway's re-embed sweep after it next starts, once its embedding backend\n"
    "  is ready."
)


# INSERTED only. An enrichment resolves against the ONE existing row it rewrites
# (write_lesson pass 1 sets ``matched`` and pass 2's generic scan runs over
# ``[] if matched else lesson_rows``), so the substring/topic-overlap claim is
# true only for an insert — printing it on ENRICHED would report checks that
# never ran.
_LEARN_DEDUP_NOTE = (
    "  (Semantic dedup did not run at write time; substring/topic-overlap dedup\n" "  still did.)"
)


def _lesson_scope_suffix(scope: str | None) -> str:
    """Render a lesson's ``repo_scope`` so same-rule rows in two scopes read apart.

    A lesson's identity is ``(rule, repo_scope)`` and ``learn remove --repo-scope``
    selects by it, so a listing that hid the scope showed two distinct lessons as
    one duplicated line and gave the user nothing to pass. ``""`` is the global
    row and renders bare (the common case); a fragment names that scope; ``None``
    marks a stored scope the store cannot use, which only an unselective remove
    reaches -- worth saying where the user decides which flag to pass. A stored
    fragment the credential redactor would alter is printed as unusable too,
    like the dashboard list: the selector has to round-trip byte-exact, so it
    cannot be printed redacted, and printing it raw is not an option.
    """
    if scope is None:
        return " (scope: unusable)"
    if not scope:
        return ""
    # Judge the scope as stored AND as printed. Stripping terminal controls can join
    # what they separated, so the printed text is judged; it can also leave a control
    # code's printable characters behind, so the stored text is judged too.
    from kiro_crew.security import refuses

    printable = _TERMINAL_CTRL_RE.sub("", scope)
    if not printable or refuses(scope, redact) or refuses(printable, redact):
        return " (scope: unusable)"
    return f" (scope: {printable})"


def _learn(args: argparse.Namespace) -> None:
    """Save, list, or remove learned corrections."""
    from kiro_crew.config.memory_sections import memory_writes_off_key

    jsonl_store = LessonStore()
    cfg = KiroCrewConfig.load()
    action = getattr(args, "learn_action", None)
    # A blank argument (an unset "$VAR") is refused before the vector store is
    # opened and before any lesson is read or written, with the same words as
    # POST/DELETE /api/lessons. Every rule contains the empty string, so a blank
    # `remove` selector would delete every lesson, and a blank `add` would save
    # a lesson with no rule.
    if action == "add" and not str(args.rule).strip():
        print("rule is required", file=sys.stderr)
        sys.exit(2)
    if action == "remove" and not str(args.query).strip():
        print("rule substring required", file=sys.stderr)
        sys.exit(2)
    # Validate add's fields through the same LEARN_ADD_SCHEMA that POST
    # /api/lessons and the learn_add MCP tool run, so the three surfaces share
    # one rule/negative cap (MAX_SHORT_STRING) and one refusal message. Checked
    # before the vector store is opened so a rejected write creates nothing;
    # scoped to add because only add carries a rule. The refusal goes to stderr
    # with a non-zero exit, like the blank-argument refusal above, so a script
    # driving this command sees the failure.
    #
    # The cleaned dict is kept and used for the write below: validate_tool_args
    # runs sanitize_string and caps the SANITIZED length, so the stored rule has
    # to be that cleaned value too -- otherwise a rule whose cleaned form fits
    # (e.g. one that collapses under NFC) passes the check but is stored raw,
    # over the cap, which is the one place the CLI could still diverge from the
    # length and text POST /api/lessons persists.
    cleaned_add: dict[str, str] = {}
    if action == "add":
        from kiro_crew.validation import (
            LEARN_ADD_SCHEMA,
            ValidationError,
            validate_tool_args,
        )

        _to_check = {"rule": args.rule, "category": args.category}
        _negative = getattr(args, "negative", None)
        if _negative is not None:
            _to_check["negative"] = _negative
        # Sent only when stated, as the learn_add MCP tool sends it: an omitted
        # tier leaves the row unstated rather than asserting one.
        _applies = getattr(args, "applies", None)
        if _applies:
            _to_check["applies"] = _applies
        try:
            cleaned_add = validate_tool_args(_to_check, LEARN_ADD_SCHEMA)
        except ValidationError as exc:
            print(str(exc), file=sys.stderr)
            sys.exit(2)
    # remove's query goes through LEARN_REMOVE_SCHEMA, as the learn_remove MCP
    # tool's does. A stored rule is the sanitized form (trimmed, NFC, invisible
    # characters dropped), so a raw query -- a trailing space, an NFD accent --
    # missed the lesson the MCP tool would remove, and the CLI said "No lessons
    # match" with the lesson still in force.
    remove_query = ""
    if action == "remove":
        from kiro_crew.validation import (
            LEARN_REMOVE_SCHEMA,
            ValidationError,
            validate_tool_args,
        )

        try:
            remove_query = validate_tool_args({"query": args.query}, LEARN_REMOVE_SCHEMA)["query"]
        except ValidationError as exc:
            print(str(exc), file=sys.stderr)
            sys.exit(2)
    # Global persistence switch (memory.persistence_enabled): the CLI writes to
    # the store directly (no HTTP), so it carries its own check mirroring the
    # POST /api/lessons refusal. Refused ahead of the vector store because
    # constructing and init-ing it creates or migrates memory.db, which a
    # refused write must not do; list and remove still need that store, so the
    # check is scoped to the add action. memory.writes_enabled is refused the
    # same way. Nothing was saved, so it goes to stderr with a non-zero exit,
    # like the store's own refusal below: a script driving this command sees
    # the failure instead of a success.
    writes_off = memory_writes_off_key(cfg.memory)
    if action == "add" and writes_off is not None:
        print(
            "Lesson NOT saved: persistent memory writes are disabled "
            f"({writes_off} is false). Re-enable with: "
            f"kirocrew config set {writes_off} true",
            file=sys.stderr,
        )
        sys.exit(1)
    # A memory provider that replaces Crew's memory is reached only through the
    # gateway, so the lesson verbs go through its /api/lessons routes.
    from kiro_crew import cli_memory_provider

    if action in ("add", "list", "remove") and cli_memory_provider.provider_replaces():
        if action == "add":
            # The same origin gate the builtin branch below runs: a call from a shell
            # inside an agent session is a learn_add no person triggered, whichever
            # memory takes the lesson.
            from kiro_crew.config.memory_sections import lesson_origin_gate_mode_from

            origin_mode = lesson_origin_gate_mode_from(
                getattr(cfg.memory, "lesson_origin_gate", None)
            )
            if origin_mode != "off":
                from kiro_crew.cloud.aws import _in_agent_session
                from kiro_crew.memory_origin_gate import (
                    PATH_CLI_LEARN_ADD,
                    TURN_AUTOMATIC,
                    gate_learn_add_turn,
                )

                if _in_agent_session():
                    gated = gate_learn_add_turn(
                        cleaned_add.get("applies") or None,
                        TURN_AUTOMATIC,
                        origin_mode,
                        rule=cleaned_add["rule"],
                        path=PATH_CLI_LEARN_ADD,
                    )
                    cleaned_add = dict(cleaned_add)
                    if gated.applies:
                        cleaned_add["applies"] = gated.applies
                    if gated.drop_negative:
                        cleaned_add.pop("negative", None)
        cli_memory_provider.learn(
            action,
            cleaned_add,
            remove_query,
            getattr(args, "port", None),
            getattr(args, "repo_scope", None),
        )
        return
    # No verb: print the usage line before the vector store below is built, since
    # init() creates memory.db on a fresh data home.
    if action not in ("add", "list", "remove"):
        print("Usage: kirocrew learn {add|list|remove}")
        return
    vs = VectorMemoryStore(embedding_dim=cfg.memory.embedding_dim, config=cfg)
    try:
        vs.init()
        if action == "add":
            # The sanitized values the schema validated and capped, not the raw
            # args: the store must hold the same cleaned text POST /api/lessons
            # persists, so a rule whose cleaned form fits is not saved over the
            # cap in its raw form. ``negative`` is in the cleaned dict only when
            # it was given; absent leaves it None.
            rule = cleaned_add["rule"]
            category = args.category
            negative = cleaned_add.get("negative")
            # The lesson origin gate. A call from a shell inside an agent session
            # has no chat turn to read, so it is gated as a learn_add no person
            # triggered; a call from a person's own terminal carries none of the
            # agent markers and is the person. ``off`` reads nothing.
            from kiro_crew.config.memory_sections import lesson_origin_gate_mode_from

            origin = None
            source = "user_explicit"
            # The stated tier, through the same origin gate POST /api/lessons
            # runs it through; absent stays None (unstated).
            applies = cleaned_add.get("applies") or None
            origin_mode = lesson_origin_gate_mode_from(
                getattr(cfg.memory, "lesson_origin_gate", None)
            )
            if origin_mode != "off":
                from kiro_crew.cloud.aws import _in_agent_session
                from kiro_crew.memory_origin_gate import (
                    PATH_CLI_LEARN_ADD,
                    TURN_AUTOMATIC,
                    gate_learn_add_turn,
                )

                if _in_agent_session():
                    origin = gate_learn_add_turn(
                        applies, TURN_AUTOMATIC, origin_mode, rule=rule, path=PATH_CLI_LEARN_ADD
                    )
                    applies, source = origin.applies, origin.source
                    if origin.drop_negative:
                        negative = None
            # The reporting form, not the bool. Most falsy returns mean the lesson
            # is already stored exactly as submitted, so reading one as "the vector
            # store did not take it" and writing a second record into lessons.jsonl
            # would leave a redundant record for a lesson that was fine, and print
            # "Saved:" when nothing needed saving.
            #
            # The one return that really does mean "nothing was stored" is a REFUSAL,
            # and routing that into the JSONL store would be worse than redundant:
            # that store runs only the volatile-text and blocked-pattern screens, not
            # the vector store's full validation, and the context builder reads
            # lessons.jsonl whenever the vector store holds no lessons.
            #
            # So there is no fallback here, not a narrowed one. There is no "vector
            # store unavailable" state to fall back from: ``vs`` is constructed and
            # ``init()``-ed unconditionally above.
            if origin is None:
                result = vs.write_lesson(rule, category, negative, applies=applies)
            else:
                result = vs.write_lesson(rule, category, negative, source, applies=applies)
                if origin.gate.loggable:
                    from kiro_crew.memory_origin_gate import record_origin_gate

                    record_origin_gate(vs, origin.gate)
            neg = f" ({negative})" if negative else ""
            # What the save COST. The store's dedup rules tombstone a stored lesson
            # the submitted rule contains or heavily overlaps, and printing "Saved:"
            # plus the dedup NOTE below without ever naming the removed rule would
            # hide that adding a conditional rule retires the general rule inside it,
            # leaving a row with is_deleted=1 as the only trace. Printed in
            # full for every outcome that can carry it, because the row is a
            # tombstone: `learn list` cannot show it and this is the last readable
            # copy.
            lost = lines = ""
            # A declined write removes nothing: there the answer names the lesson in its way.
            named = result.superseded or ((result.winner,) if result.winner else ())
            if named:
                # Redact, strip terminal controls, then redact again. The first pass
                # reads the rule with its control codes in place, which is where a code's
                # own printable characters can still be told from the rule's. The
                # stripping can JOIN what a control separated, so the text that is
                # printed is redacted once more. Stripping first and redacting once is
                # the other order, and each order can mask a value the other shows part
                # of, so a rule on which the two disagree is printed as the tag alone.
                #
                # Both treatments are needed: an OSC payload stored in a rule
                # would otherwise be interpreted by the terminal, and a credential
                # in a lesson would otherwise be printed. This block prints a rule the user did NOT ask
                # to see, on the one path guaranteed to surface it.
                #
                # Redacting at all, rather than control-stripping only, is
                # deliberate. `learn list` prints every stored lesson with
                # control-stripping alone, and that looks like the convention to
                # match -- but it is an EXPLICIT request to see the store, while this
                # block surfaces a lesson the user is about to lose. The right
                # comparison is the route, which delivers the SAME field and does
                # redact, so controls-only would make one feature's two delivery paths
                # disagree about whether a superseded rule may carry a secret. A lesson
                # written by history consolidation also holds model output the user
                # never typed, so "their own store" is not "their own knowledge".
                from kiro_crew.external_text import redact_url_secret_params, scrub_untrusted_text
                from kiro_crew.security import redact_exfiltration_urls_then_credentials
                from kiro_crew.security.redaction import REDACTED_CREDENTIAL_TAG

                # The terminal strip runs here rather than as the ``strip`` step of
                # ``scrub_untrusted_text``. Like that step, it leads to a second
                # redaction only when it removed something; the default step then has
                # no control character left to remove.
                def _safe(text: str) -> str:
                    redacted = redact_exfiltration_urls_then_credentials(text)
                    redacted = redact_url_secret_params(redacted)
                    printed = _TERMINAL_CTRL_RE.sub("", redacted)
                    first = printed if printed != redacted else text
                    shown = scrub_untrusted_text(first, url_secret_params=True)
                    text = _TERMINAL_CTRL_RE.sub("", text)
                    if shown != scrub_untrusted_text(text, url_secret_params=True):
                        return REDACTED_CREDENTIAL_TAG
                    # A quote inside a value ends its match early and leaves the rest in
                    # sight, so the rule must read the same with its quotes taken out.
                    # This also hides a rule with punctuation behind a closing quote
                    # ('auth=basic'.). Deliberate: nothing tells that punctuation from the end
                    # of a real value, and an exception could leave part of a secret in sight.
                    quotes = str.maketrans("", "", "\"'")
                    bare = scrub_untrusted_text(text.translate(quotes), url_secret_params=True)
                    if shown.translate(quotes) != bare:
                        return REDACTED_CREDENTIAL_TAG
                    return shown

                # Later lines are indented too, so none reads as this command's own answer.
                lines = "".join("\n    - " + _safe(s).replace("\n", "\n      ") for s in named)
            if result.superseded:
                # Inside an agent session a re-add of a removed lesson is refused
                # too, so the restore path is the owner's own terminal.
                # The restore deletes this rule's own row on the Memory page: that
                # Delete names one row, where `learn remove` matches a substring and
                # would also take a longer lesson that contains this rule.
                restore = (
                    "and a re-add from an agent session is refused, so only the owner "
                    "can restore one: they delete this rule's own row on the Memory "
                    "page (that Delete removes only that row), then `learn add` that "
                    "one from their own terminal."
                    if origin is not None and origin.source != "user_explicit"
                    else "so to restore one exactly, first delete this rule's own row "
                    "on the Memory page (that Delete removes only that row; `learn "
                    "remove` matches a substring and can take other lessons too); "
                    "wording that shares few significant words with it can coexist."
                )
                lost = (
                    f"\n  REMOVED {len(result.superseded)} stored "
                    f"lesson{'s' if len(result.superseded) != 1 else ''} this rule "
                    f"contains or overlaps:{lines}\n"
                    "  Those are no longer in effect. A verbatim re-add is DECLINED "
                    f"while this rule is stored, {restore}"
                )
            # The category is echoed ONLY where the store adopted the submitted one.
            # It is write-once (write_lesson's exact-rule pass, `resolve_exact_rule` in
            # vector_memory_runtime/lessons.py, builds an enrichment with the STORED
            # category, falling back to the submitted one only when the row has none),
            # so an insert is the single outcome where what was typed is what is held.
            # Anything else printing it would show a value the store may not have.
            # `learn list` is where stored values belong.
            if result.outcome is LessonWriteOutcome.INSERTED:
                demoted = (
                    "\n  Stored as an on_topic finding, not a standing rule: this ran inside an\n"
                    "  agent session and memory.lesson_origin_gate is enforce."
                    if origin is not None and origin.source != "user_explicit"
                    else ""
                )
                print(
                    f"Saved: {rule}{neg} [{category}]\n{_LEARN_EMBED_NOTE}\n"
                    f"{_LEARN_DEDUP_NOTE}{lost}{demoted}"
                )
            elif result.outcome is LessonWriteOutcome.ENRICHED:
                # No _LEARN_DEDUP_NOTE here: an enrichment matched its existing row in
                # pass 1, which SKIPS the generic dedup scan. Instead say what the
                # rewrite cost — the upsert cleared the vector the row already had.
                print(
                    f"Updated the stored lesson with this clause: {rule}{neg}\n"
                    "  The stored category is kept; `learn list` shows it.\n"
                    "  This rewrite cleared the row's existing embedding vector.\n"
                    + _LEARN_EMBED_NOTE
                )
            elif result.outcome is LessonWriteOutcome.UNCHANGED:
                # Nothing was written, and the store keeps the stored category and
                # NOT-clause rather than rewriting them on a re-submit.
                print(
                    f"Already stored, nothing written: {rule}\n"
                    "  A re-submit keeps the stored category and NOT-clause; "
                    "changing one means `learn remove` then `learn add`."
                )
            elif result.outcome is LessonWriteOutcome.DEDUPED:
                if result.reason == "higher_authority_overlap":
                    # A keyword match can say the opposite of the submission: the
                    # stored lesson was kept, it does not cover it.
                    covered = (
                        "Not saved: a stored lesson with higher authority overlaps this "
                        "one and was kept:"
                    )
                elif result.reason == "stored_clause_kept":
                    covered = (
                        "Not saved: a stored lesson with a NOT-clause overlaps this one and "
                        "was kept:"
                    )
                else:
                    covered = "Not saved: an existing lesson already covers this:"
                print(f"{covered}{lines}")
            elif result.proposal_id is not None:
                # The store kept the write as a review proposal: name it and who can
                # act on it, so the refusal is not read as a wording problem.
                if result.proposal_restores:
                    why = (
                        "this lesson was removed earlier, and only the owner can "
                        "restore a removed lesson"
                    )
                    act = (
                        "To restore it, the owner runs `kirocrew learn add` with this "
                        "rule from their own terminal, outside any agent session."
                    )
                else:
                    why = "only the owner can change this stored lesson"
                    act = "The owner can accept it on the Memory page."
                print(
                    f"NOT saved: {why} ({result.reason}).\n"
                    f"  The memory store kept this write as review proposal "
                    f"{result.proposal_id} instead. {act}{lost}",
                    file=sys.stderr,
                )
                sys.exit(1)
            else:
                # REFUSED -- and any outcome a later change adds, which is deliberate:
                # every branch above names ONE outcome, so a new one lands here and
                # exits non-zero rather than being silently reported as a success. A
                # non-zero exit so a script driving this command sees the failure.
                reason = f" ({result.reason})" if result.reason else ""
                print(
                    f"NOT saved: the memory store refused this lesson{reason}{lost}",
                    file=sys.stderr,
                )
                sys.exit(1)

        elif action == "list":
            # A row whose stored JSON does not decode is skipped and named, as
            # the GET /api/lessons list skips it, so one damaged row does not
            # hide every other lesson. When no vector row decodes, the JSONL
            # file is listed instead, as that route does. The exit status still
            # reports the skipped rows.
            from kiro_crew.lesson_value_decode import UNREADABLE, decode_lesson_value

            readable: list = []
            unreadable = 0
            for e in vs.get_lessons():
                decoded = decode_lesson_value(e["value_json"])
                if decoded is not UNREADABLE:
                    readable.append(decoded)
                else:
                    unreadable += 1
                    print(
                        "  skipped unreadable lesson row "
                        f"{_TERMINAL_CTRL_RE.sub('', str(e['key']))}: stored JSON does not decode",
                        file=sys.stderr,
                    )
            if readable:
                for val in readable:
                    # Rendered text for either storage shape: mapping-shaped rows
                    # (write_lesson's format and the onboarding import's) would
                    # otherwise print as a Python dict repr.
                    #
                    # The label reads the row's own category so this surface agrees
                    # with the dashboard's lessons panel; a legacy string row
                    # carries none, and the shared helper supplies the store's
                    # own "knowledge" default (display policy, strict=False).
                    category = normalize_lesson_category(
                        val.get("category") if isinstance(val, dict) else None,
                        strict=False,
                    )
                    text = _TERMINAL_CTRL_RE.sub("", _lesson_display_text(val) or str(val))
                    # The store's own readers decide the row's scope, so this
                    # surface and ``remove --repo-scope`` agree on what it is.
                    scope = _lesson_scope_suffix(
                        None if _lesson_scope_unusable(val) else (_lesson_scope(val) or ""),
                    )
                    print(f"  [{_TERMINAL_CTRL_RE.sub('', category)}] {text}{scope}")
            else:
                lessons = jsonl_store.load_all()
                if not lessons and not unreadable:
                    print("No lessons.")
                for le in lessons:
                    neg = f" — {_TERMINAL_CTRL_RE.sub('', str(le.negative))}" if le.negative else ""
                    # Same display policy as the vector-store branch above and
                    # the dashboard's JSONL path: a blank/legacy category gets
                    # the store's own "knowledge" default instead of printing [].
                    category = normalize_lesson_category(le.category, strict=False)
                    # Same classification the JSONL store's scope-selective remove
                    # applies: None is global, anything else is judged admissible.
                    stored_scope: str | None
                    if le.repo_scope is None:
                        stored_scope = ""
                    elif scope_is_admissible(le.repo_scope):
                        stored_scope = le.repo_scope
                    else:
                        stored_scope = None
                    scope = _lesson_scope_suffix(stored_scope)
                    print(
                        f"  [{_TERMINAL_CTRL_RE.sub('', category)}] {_TERMINAL_CTRL_RE.sub('', str(le.rule))}{neg}{scope}"
                    )

            if unreadable:
                print(
                    f"{unreadable} lesson row(s) could not be read and were skipped",
                    file=sys.stderr,
                )
                sys.exit(1)

        elif action == "remove":
            # A lesson's identity is (rule, repo_scope), so a scoped and a
            # global lesson can share rule text. ``--repo-scope`` (None when
            # absent) restricts the delete to one scope; omitted, it matches
            # every scope. Passed to whichever store is live so both callers
            # -- this CLI and the agent-facing MCP path -- carry the same
            # discriminator. A selector the write surface would refuse (a
            # bare "/", an absolute path, a dot segment) is refused up front:
            # no admissibly stored row carries it, so canonical folding would
            # land the delete on rows the caller never named.
            repo_scope = getattr(args, "repo_scope", None)
            if repo_scope is not None and scope_selector_is_inadmissible(repo_scope):
                print(
                    f"--repo-scope does not name a usable scope: {repo_scope!r}",
                    file=sys.stderr,
                )
                sys.exit(1)

            def _remove(query: str) -> bool:
                if vs.get_lessons() and vs.delete_lesson(query, repo_scope):
                    return True
                return jsonl_store.remove(query, repo_scope)

            # The cleaned query, as learn_remove matches. Consolidation can store
            # a rule it never sanitized (an NFD accent), which only the raw query
            # matches, so when the two differ both are run: a cleaned match must
            # not leave a raw-only match in force.
            removed = _remove(remove_query)
            if args.query != remove_query:
                removed = _remove(args.query) or removed
            if removed:
                print(f"Removed lessons matching: {remove_query}")
            else:
                print(f"No lessons match: {remove_query}", file=sys.stderr)
                sys.exit(1)
    except (sqlite3.Error, StdlibSQLiteError) as exc:
        # The boundary `kirocrew memory` has: SQLite raises its own error on a damaged
        # memory.db, from init() or any read above, and a traceback names no file.
        from kiro_crew.memory_startup import damaged_database_remedy

        print(f"Error: {_TERMINAL_CTRL_RE.sub('', str(exc))}", file=sys.stderr)
        remedy = damaged_database_remedy(vs._db_path, exc)
        if remedy:
            print(remedy, file=sys.stderr)
        sys.exit(1)
    finally:
        vs.close()
