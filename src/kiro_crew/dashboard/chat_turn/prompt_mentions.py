"""The prompt mentions a dashboard message expands: a ``@prompt`` mention read from the
slot's project or the shared prompts, and the chip it leaves on the slot.

An owner composed by :mod:`kiro_crew.dashboard.chat_runner`: its functions run on the
runner's module globals, so a test patches them, and every name they read, there.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew.dashboard.handlers import _prompt_read_within_root
from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes_nolink
from kiro_crew.prompt_segments import SOURCE_INJECTED, SOURCE_USER, SegmentedPrompt, segments_of
from kiro_crew.user_json import wide_bom_reason

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        MAX_PROMPT_BYTES,
        DashboardState,
        _ChatSlot,
        _find_prompt,
        _share_as_drive,
        is_sensitive_path,
        logger,
        validate_file_path,
    )


def _strip_yaml_frontmatter(content: str) -> str:
    """Strip a leading YAML frontmatter block from prompt/SOP *content*.

    Frontmatter carries display metadata (title, description) for the prompt
    library UI; only the body is meant to reach the model, so injecting the
    block would leak that metadata into the agent turn. Recognized only when
    the first line is exactly ``---`` (an optional UTF-8 BOM is tolerated) and
    removed through the next line that starts with ``---`` or is exactly
    ``...``, plus any blank lines that follow the terminator. Deliberately
    line-based — no YAML parser — so untrusted prompt files are never parsed,
    and fail-open: with no terminator the whole file is treated as body and
    returned unchanged rather than silently dropping content on malformed
    frontmatter.

    A fence LOCATOR, not a field parser — deliberately outside
    ``kiro_crew.frontmatter`` (same stance as ``SkillsLoader.strip_frontmatter``).
    The grammar that DECIDES what the prompt library shows as frontmatter is
    ``frontmatter._COLUMN0_BLOCK_RE`` (the ``column0_fence`` extraction, reached
    via ``_extract_sop_description`` → ``SkillsLoader._parse_frontmatter``),
    whose closer only has to start with ``---`` — so this closer test mirrors
    that, or a ``--- `` / ``---junk`` closer would display as metadata yet be
    injected verbatim, reintroducing the leak. Editing either grammar means
    revisiting the other. This locator strips a superset on purpose (BOM/CRLF
    openers, a ``...`` closer): where the two disagree, erring toward stripping
    withholds display metadata from the model, never body the UI treats as
    content.
    """
    text = content.removeprefix("\ufeff")
    lines = text.split("\n")
    if not lines or lines[0].rstrip("\r") != "---":
        return content
    for idx in range(1, len(lines)):
        probe = lines[idx].rstrip("\r").rstrip()
        if probe.startswith("---") or probe == "...":
            body_start = idx + 1
            while body_start < len(lines) and not lines[body_start].strip():
                body_start += 1
            return "\n".join(lines[body_start:])
    return content


def _resolve_prompt_mention(
    message: str,
    project_dir: Path | None,
) -> tuple[str, str, str]:
    """Resolve and READ ``@prompt-name rest``, touching no shared state.

    Returns ``(expanded_message, "ok", chip)`` if a prompt was resolved,
    ``(original_message, "blocked", "")`` if blocked by sensitive-path check,
    ``(original_message, "too_large", "")`` if file exceeds size limit,
    ``(original_message, "wrong_encoding", chip)`` if the file is saved as UTF-16
    or UTF-32, or ``(original_message, "not_found", "")`` if no match. *chip* is
    the user-visible line the caller is expected to surface: "Loaded prompt" for
    ``ok``, the refusal naming the encoding for ``wrong_encoding``, else empty.

    A package's prompt body is context, not the person's words, so its expansion
    is a :class:`SegmentedPrompt` whose only user segment is the text typed beside
    the mention. A project's ``.kiro/prompts`` and the owner's own saved prompts
    expand to plain text, which stands as the person's request.

    Returning the chip rather than appending it is what makes this function safe
    to run in ``asyncio.to_thread``: ``slot.append`` sets an ``asyncio.Event``,
    whose ``set()`` resolves loop-owned futures through the loop's
    non-thread-safe ``call_soon``, and ``push_slots_update`` broadcasts. Neither
    belongs on a worker thread, so the split is by which THREAD may do the work
    rather than by taste: everything here is filesystem and CPU work over a
    caller-supplied path, and it can see neither the slot nor the state. Its two
    callers — :func:`_expand_prompt_mention` on the loop's own thread and
    :func:`_expand_prompt_mention_off_loop` from a worker — surface the chip
    themselves, both on the loop.
    """
    if not message.startswith("@"):
        return message, "not_found", ""

    # Parse @name from start of message — name ends at first whitespace or EOL
    body = message[1:]  # strip leading @
    parts = body.split(None, 1)
    mention = parts[0] if parts else body
    user_text = parts[1].strip() if len(parts) > 1 else ""

    try:
        match = _find_prompt(mention, project_dir)
    except Exception:
        return message, "not_found", ""
    if not match:
        return message, "not_found", ""

    if is_sensitive_path(match["path"]):
        return message, "blocked", ""

    # Read the path the resolver CANONICALIZED, and re-check it there. The check
    # above tests the name as addressed, which for a link is not the file a read
    # by that name would return — so a project shipping
    # ``.kiro/prompts/creds.md -> ~/.aws/credentials`` would pass a check on the
    # link and have its target injected into the turn.
    resolved = validate_file_path(_share_as_drive(match["path"]))
    if resolved is None:
        return message, "blocked", ""

    # Read through the same hardlink-rejecting gate as the scoped HTTP read
    # rather than by name: validating a path and then opening that name leaves a
    # window in which the final component is swapped for a link, so the bytes
    # injected into the turn are not the bytes any check ran against. The gate
    # opens FIRST with ``O_NOFOLLOW`` and validates the descriptor it actually
    # read — a leaf swapped for a symlink cannot be opened at all, and
    # ``st_nlink > 1`` or a non-regular inode is refused — so the inode checked
    # is the inode injected. Every entry reaching here was minted by the listing
    # gate, which refuses a link outright, so this closes the swap window rather
    # than a standing hole.
    #
    # ``within_root`` comes from the shared `_prompt_read_within_root`, which both
    # HTTP detail branches also use — the root that pins an entry is a property of
    # the entry, so deriving it per reader is how two readers of one directory come
    # to disagree. For a user-scope entry it re-runs that scope's own root gate, so
    # the read confines itself to a root something has checked since the entry was
    # minted rather than to one assembled here; ``None`` there means the root is no
    # longer serveable and the read is REFUSED rather than pinned inside the
    # directory a swap named. See that function for the residual window that a
    # path-based ``within_root`` cannot close, and for why a package SOP gets the
    # canonical path's own parent instead.
    read_root = _prompt_read_within_root(match, project_dir, resolved)
    if read_root is None:
        return message, "not_found", ""
    try:
        raw = safe_read_file_bytes_nolink(
            _share_as_drive(resolved),
            within_root=read_root,
            max_bytes=MAX_PROMPT_BYTES,
        )
    except FileTooLargeError:
        logger.warning(
            "Prompt %s exceeds max size (%d bytes)",
            mention,
            MAX_PROMPT_BYTES,
        )
        return message, "too_large", ""
    if raw is None:
        # The gate refuses and reads through one descriptor, so it cannot say
        # which of the two happened — and both are a prompt this turn does not
        # get. Reported as the miss the plain read already reported for an
        # unreadable file, so a refusal reveals nothing a link's target could be
        # probed with.
        return message, "not_found", ""
    reason = wide_bom_reason(raw)
    if reason is not None:
        # A saved prompt is UTF-8, as a skill or a steering file is: a UTF-16 or
        # UTF-32 one is refused with the shared re-save reason, never decoded into
        # the turn as NUL-filled text.
        return message, "wrong_encoding", f"Prompt **@{match['fullName']}** blocked — {reason}."
    content = raw.decode("utf-8", errors="replace")
    # Strip display-metadata frontmatter BEFORE redaction and the char count,
    # so both the redaction pass and the user-visible "Loaded prompt … chars"
    # line operate on exactly what the agent receives.
    content = _strip_yaml_frontmatter(content)

    from kiro_crew.security import redact

    content = redact(content)

    # Inject SOP as instructions the agent must follow
    instructions = f"Execute the following instructions:\n\n{content}"
    if user_text:
        instructions += "\n\n---\nAdditional context from user: "
    expanded = instructions + user_text
    # Only a PACKAGE prompt's body is context. A project's own ``.kiro/prompts``
    # and the owner's ``~/.kiro/prompts`` are the person's own library, so a
    # picture their body names attaches just as one they type does; a package's
    # SOP, which the person did not write, is the one that goes out as context.
    if match.get("source") == "package":
        expanded = SegmentedPrompt([(SOURCE_INJECTED, instructions), (SOURCE_USER, user_text)])

    # Show the user what happened — handed back for the caller to surface on the
    # loop, since this may be running on a worker thread.
    return expanded, "ok", f"Loaded prompt **@{match['fullName']}** ({len(content):,} chars)"


def _typed_words_as_sent(typed: str, sender_tags: bool = False) -> str:
    """*typed* in the exact form ``build_message`` leaves it where it sits in the turn.

    The typed words follow the mention's "Additional context from user: " label, so
    they are MID-LINE. ``build_message`` is the only code that sees every transform it
    applies to a turn's user text; over the typed words those are structural-marker
    neutralization, a ``[from: ...]`` sender-tag neutralization on a Crew others can
    write in (*sender_tags*), and the ``_MULTIBYTE_TABLE`` punctuation fold. The suffix
    match in :func:`_context_but_typed_words` compares against the typed words in that
    same form, so every one of those transforms runs HERE, in ONE place: a transform
    newly applied to a turn's user text must be added here too, or it splits the typed
    words off the match again. Redaction, where the retry drain applies it to the
    replayed text, is applied to these words there as well
    (``queue_drain._start_next_queued_turn``), before this.

    Each scrub that anchors to a line start -- a primary boundary marker such as
    ``[TOOL NAMES]``, a sender tag -- must see a non-line-start before the words, as it
    does after the label: ``build_message`` leaves one the person typed at the very
    start of their words and neutralizes only one that follows a newline. A non-space,
    non-newline sentinel stands in for the label's last character and is stripped off.
    """
    from kiro_crew.context import (  # circular: context -> dashboard.chat
        _MULTIBYTE_TABLE,
        _neutralize_structural_markers,
    )
    from kiro_crew.context_assembly.markers import neutralize_sender_tag

    sent = _neutralize_structural_markers("x" + typed)[1:]
    if sender_tags:
        sent = neutralize_sender_tag("x" + sent)[1:]
    return sent.translate(_MULTIBYTE_TABLE)


def _context_but_typed_words(prompt: str, typed: str, sender_tags: bool = False) -> SegmentedPrompt:
    """*prompt* as context throughout, except *typed*, the words typed beside an @mention.

    ``build_message`` sends a mention's expansion as one user segment that ends
    with the typed words in the form the rest of the turn takes: marker-neutralized,
    punctuation-folded, and, on a Crew others can write in (*sender_tags*), with a
    ``[from: ...]`` sender tag the person typed neutralized. The typed words sit
    after the expansion's "Additional context from user: " label, so they are not
    at a line start: a marker or tag at their very start stays theirs, one after a
    newline is neutralized. Only a user segment that still ends with the typed words
    in that form keeps them as the person's; anything else goes out as context, so a
    picture the person typed beside the mention keeps attaching. :func:`_typed_words_as_sent`
    puts the typed words in that form, in one place, so no transform can split them.
    """
    # Why this re-derives the span from the text AS SENT rather than reusing the
    # bounds build_message already reported: a ``hooks.transforms`` prefix or suffix
    # rewrites the whole turn (HOOK_MODIFY), and build_message then attributes the
    # entire rewritten turn to the person, prompt body and all. Only a pass over the
    # post-hook text can find where the typed words landed and keep the body as
    # context. Reporting the typed span from ``user_text_span`` alone and dropping
    # this would reattach a body's picture under any transform, which
    # test_prompt_mention_pictures pins red on a single-span refactor. Do not delete.
    sent = _typed_words_as_sent(typed, sender_tags)
    segments: list[tuple[str, str]] = []
    for source, text in segments_of(prompt):
        if source == SOURCE_USER and sent and text.endswith(sent):
            segments += [(SOURCE_INJECTED, text[: -len(sent)]), (SOURCE_USER, sent)]
        else:
            segments.append((SOURCE_INJECTED, text))
    return SegmentedPrompt(segments)


def _slot_prompt_project(slot: _ChatSlot, project: str | None = None) -> Path | None:
    """The project *slot*'s ``local`` prompts resolve against, or ``None``.

    Read on the loop by both entry points below and passed into the resolver, so
    the on-loop and off-loop expansions can never drift on where "local" is for a
    given chat — the property the HTTP prompt surface is documented to match.
    An explicit *project* (a running turn's start-of-turn snapshot, ``""`` for
    none) wins over the live ``slot.project``, which a pick made mid-reply may
    already have moved.
    """
    root = slot.project if project is None else project
    return Path(root) if root else None


def _surface_prompt_chip(state: DashboardState, slot: _ChatSlot, chip: str) -> None:
    """Append *chip* to the slot and broadcast, on the event loop's own thread.

    Both sinks are loop-owned: ``slot.append`` ends in ``slot.event.set()``, an
    ``asyncio.Event`` whose waiters are resolved through the loop's
    ``call_soon`` — not its threadsafe variant — so a foreign-thread caller
    queues a callback the loop is never woken for, and raises outright under
    ``asyncio`` debug mode. Every caller therefore runs this after its own
    ``await``, never inside the worker.
    """
    if not chip:
        return
    slot.append("system", chip, "msg msg-info")
    state.push_slots_update()


def _expand_prompt_mention(
    message: str,
    state: DashboardState,
    slot: _ChatSlot,
) -> tuple[str, str]:
    """Expand ``@prompt-name rest`` into SOP content + user instructions.

    Returns ``(expanded_message, "ok")`` if a prompt was resolved,
    ``(original_message, "blocked")`` if blocked by sensitive-path check,
    ``(original_message, "too_large")`` if file exceeds size limit,
    ``(original_message, "wrong_encoding")`` if the file is saved as UTF-16 or
    UTF-32 (its refusal line is surfaced here), or
    ``(original_message, "not_found")`` if no match.

    Local prompts resolve against THIS chat slot's project (per-slot), the same
    directory the slot's agent runs in, so an ``@mention`` of a local prompt
    matches the caller's checkout rather than a gateway-global dir. A slot with
    no project resolves to ``None`` -> local prompts simply are not matched
    (fail-closed), the same as when there is no gateway project. It reads
    ``slot.project`` directly (this slot, no cross-slot fallback) — the SAME
    question the HTTP prompt surface asks via ``requesting_slot_project`` — so
    the chat and HTTP surfaces agree on where "local" is for a given chat.

    This is the ON-LOOP entry point, kept for callers that are already on a
    thread allowed to touch the slot. A coroutine must use
    :func:`_expand_prompt_mention_off_loop` instead: the resolve-and-read half
    is filesystem work under a directory the gateway does not own.
    """
    expanded, status, chip = _resolve_prompt_mention(message, _slot_prompt_project(slot))
    _surface_prompt_chip(state, slot, chip)
    return expanded, status
