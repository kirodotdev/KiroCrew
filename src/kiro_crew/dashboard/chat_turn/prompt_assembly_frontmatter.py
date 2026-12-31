"""Strip a prompt file's YAML frontmatter before a dashboard turn inlines its body.

An ``@`` mention inlines a prompt file into the turn (``_resolve_prompt_mention`` in
``prompt_assembly``). The frontmatter block above the body is display metadata for the
prompt library, so only the body reaches the model.
"""

from __future__ import annotations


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
