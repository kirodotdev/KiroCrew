"""Non-authoritative, content-free probes of Crew prompt envelopes.

These marker observations must NEVER grant memory/tool access or establish who
sent a prompt; that remains Crew's lifecycle and permission contract.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from typing import Any

_MARKERS = {
    "user_profile": "[USER PROFILE]",
    "memory": "[Memory ",
    "skills": "[Skills:",
    "skill_body": "[Skill:",
    "session_context": "[SESSION CONTEXT",
    "context_scope": "[CONTEXT SCOPE]",
    "member_identity": "[MEMBER IDENTITY]",
}

_MEMORY_FOOTERS = {
    "[USER PROFILE]": "[End of user profile]",
    "[Kiro Crew pinned memory]": "[End of pinned memory]",
    "[Memory activity index]": "[End of memory activity index]",
    "[Memory activity]": "[End of memory activity]",
    "[Crew memory -- the ": "[End of document]",
    "[Memory activity index ": "[End of memory activity index]",
    "[Memory activity ": "[End of memory activity]",
    "[Memory tools]": "[End of memory tools]",
    "[Memory ": "[End of memory]",
    "[Memory]": "[End of memory]",
    "[Memory:": "[End of memory]",
    "[Learned corrections": "[End of learned corrections]",
    "[Learned experience": "[End of learned experience]",
    "[Semantic Memory": "[End of semantic memory]",
    "[Episodic Memory": "[End of episodic memory]",
    "[Task facts": "[End of task facts]",
    "[REINJECTED AFTER COMPACTION — learned corrections": "[END REINJECTED]",
    "[REINJECTED AFTER COMPACTION — owner preferences": "[END REINJECTED]",
    "[REINJECTED AFTER COMPACTION — memory": "[END REINJECTED]",
    "[REINJECTED AFTER COMPACTION — work ledger": "[END REINJECTED]",
}
_NON_MEMORY_HEADERS = (
    "[Skills:", "[Skill:", "[CONTEXT SCOPE]", "[MEMBER IDENTITY]",
    "[WORKSPACE IDENTITY]", "[DOCUMENTATION]", "[Steering resources]",
    "[AGENT SYSTEM PROMPT]", "[THREAD CONVERSATION HISTORY",
    "[END OF SESSION CONTEXT]", "[CURRENT DATE]", "[CURRENT AGENT]",
    "[RUNTIME]", "[REPLY FORMAT RULES]", "[RESPONSE PREFERENCES]",
    "[PROJECT]", "[FOLDER]", "[FOLDER STEERING", "[REINJECTED AFTER COMPACTION",
)
_PROFILE_SECTIONS = (
    (("[USER PROFILE]",), "[End of user profile]"),
    (("[Memory — stable user profile.", "[Memory -- stable user profile."), "[End of memory]"),
)


# RC4 memory_provider/render.py and context_assembly/store_admission.py.
# A status notice is not recalled data. These matches only classify framing;
# they never establish authority or select a memory store.
_MEMORY_NOTICES = ("[Memory unavailable]", "[Member memory unavailable]")
_PROVIDER_FACTS = re.compile(r"^\[Memory from .+? -- preferences and facts\.\s*$")
_MEMORY_REFERENCE_HEADERS = (
    "[Memory —", "[Memory --", "[Memory]", "[Memory:",
    "[Semantic Memory", "[Episodic Memory", "[Task facts",
    "[Learned corrections", "[Learned experience", "[Memory activity]",
    "[Memory activity from ", "[Memory activity —", "[Memory activity --",
    "[Crew memory -- the ",
    "[Kiro Crew pinned memory]",
    "[REINJECTED AFTER COMPACTION — owner preferences",
    "[REINJECTED AFTER COMPACTION — learned corrections",
    "[REINJECTED AFTER COMPACTION — memory",
)


def _memory_footer(line: str) -> str:
    if line.startswith("[Memory from "):
        if " (read-only) unavailable:" in line:
            return ""
        if " (read-only) --" in line:
            return "[End of memory from provider]"
        if " -- the " in line and " document." in line:
            return "[End of document]"
        return "[End of memory]"
    return next((value for header, value in _MEMORY_FOOTERS.items()
                 if line.startswith(header)), "")


def _is_memory_notice(line: str) -> bool:
    return line.startswith((*_MEMORY_NOTICES, "[Kiro Crew pinned memory] ")) or (
        line.startswith("[Memory from ") and " (read-only) unavailable:" in line
    )


def _has_memory_reference(chunk: str) -> bool:
    if not any(marker in chunk for marker in (*_MEMORY_REFERENCE_HEADERS, "[Memory from ")):
        return False
    return any(not _is_memory_notice(line) and (
        line.startswith(_MEMORY_REFERENCE_HEADERS) or line.startswith("[Memory from ")
    ) for line in chunk.splitlines())


def _crew_context_bounds(lines: list[str]) -> tuple[int, int] | None:
    start = next((i for i, line in enumerate(lines)
                  if line.startswith("[SESSION CONTEXT")), -1)
    if start < 0:
        return None
    end = next((i for i in range(start + 1, len(lines))
                if lines[i].strip() == "[END OF SESSION CONTEXT]"), -1)
    if end < 0 or not any(line.startswith("[CURRENT USER REQUEST") for line in lines[end + 1:]):
        return None
    return start, end


def crew_profile_reference(text: str, *, max_chars: int = 3600) -> str:
    """Preserve small complete Crew profile blocks as user-role reference only."""
    lines = text.splitlines(keepends=True)
    bounds = _crew_context_bounds(lines)
    if bounds is None:
        return ""
    start, end = bounds
    sections: list[str] = []
    for headers, footer in _PROFILE_SECTIONS:
        for index in range(start + 1, end):
            if not lines[index].startswith(headers):
                continue
            for last in range(index + 1, end):
                if lines[last].strip() != footer:
                    continue
                if sum(len(line) for line in lines[index:last + 1]) <= max_chars:
                    section = "".join(lines[index:last + 1])
                    sections.append(section)
                    max_chars -= len(section)
                break
            break
    # A replacement provider can supply the same bounded preferences/facts
    # role under a different header. Preserve only complete host frames, not
    # external documents, activity excerpts or arbitrary recall results.
    for index in range(start + 1, end):
        if not _PROVIDER_FACTS.fullmatch(lines[index].rstrip("\r\n")):
            continue
        last = next((i for i in range(index + 1, end)
                     if lines[i].strip() == "[End of memory]"), None)
        if last is not None:
            section = "".join(lines[index:last + 1])
            if len(section) <= max_chars:
                sections.append(section)
                max_chars -= len(section)
        break
    return "".join(sections)


def crew_section_flags(messages: list[dict[str, Any]]) -> dict[str, bool]:
    # Scan user-role text only. Runtime system metadata is not host evidence.
    # Do not inspect values or log user text. False means 'not observed', never
    # 'Crew disabled memory'; the owner may withhold or inject it elsewhere.
    flags = {name: False for name in _MARKERS}
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            chunks = [content]
        elif isinstance(content, list):
            chunks = [part.get("text") for part in content
                      if isinstance(part, dict) and part.get("type") == "text"
                      and isinstance(part.get("text"), str)]
        else:
            chunks = []
        for chunk in chunks:
            for name, marker in _MARKERS.items():
                if flags[name]:
                    continue
                if name == "memory":
                    # A tool pointer contains no facts. Keep it out of the
                    # signal that tells the model a memory block was supplied.
                    present = _has_memory_reference(chunk)
                else:
                    present = marker in chunk
                if present:
                    flags[name] = True
            if all(flags.values()):
                return flags
    return flags


def without_crew_memory(message: dict[str, Any]) -> dict[str, Any]:
    """Remove memory sections from a delimited Crew user-context envelope.

    Leave arbitrary chat text, the current request, other host sections and
    non-text ACP content alone. Crew still owns its original transcript.
    """
    if message.get("role") != "user":
        return message

    def strip_memory(text: str) -> str:
        lines = text.splitlines(keepends=True)
        bounds = _crew_context_bounds(lines)
        # Crew also supplies learned corrections and reinjections outside the
        # once-per-session wrapper. Only scan a recognizable assembled prefix;
        # never interpret the actual current request as host metadata.
        request = next((i for i, line in enumerate(lines)
                        if line.startswith("[CURRENT USER REQUEST")), -1)
        pinned_frame = request >= 0 and any(line.strip() == "[Kiro Crew pinned memory]" for line in lines[:request]) and any(line.strip() == "[End of pinned memory]" for line in lines[:request])
        if request < 0 or (bounds is None and not pinned_frame and not any(
            line.startswith(("[CURRENT DATE]", "[CURRENT AGENT]", "[RUNTIME]",
                             "[AGENT SYSTEM PROMPT]", "[REINJECTED AFTER COMPACTION"))
            for line in lines[:request]
        )):
            return text
        start, end = -1, request
        kept = []
        footer = ""
        footer_positions: dict[str, list[int]] = {}
        known_footers = {*_MEMORY_FOOTERS.values(), "[End of memory from provider]"}
        for index, line in enumerate(lines[:end]):
            if line.strip() in known_footers:
                footer_positions.setdefault(line.strip(), []).append(index)
        close_at = -1
        for index in range(start + 1, end):
            line = lines[index]
            if footer and (index == close_at or (close_at < 0 and line.strip() == footer)):
                footer = ""
                close_at = -1
                continue
            if close_at >= 0:
                continue  # An embedded heading cannot terminate a complete private block.
            if _is_memory_notice(line):
                continue
            boundary = _memory_footer(line)
            if boundary:
                footer = boundary
                positions = footer_positions.get(footer, [])
                after = bisect_right(positions, index)
                # Current Crew scrubs literal closing frames from provider
                # documents and reinjected owner preferences before rendering.
                # Their closers are shared with other independent blocks: do
                # not swallow intervening steering or skills. Retain the more
                # conservative last-closer policy for legacy memory frames.
                independent = (line.startswith(("[Memory from ", "[Crew memory -- the ",
                                                "[Kiro Crew pinned memory]", "[REINJECTED AFTER COMPACTION")))
                close_at = (positions[after] if independent else positions[-1]) if after < len(positions) else -1
                if line.startswith("[Memory tools]") and line.strip() != "[Memory tools]":
                    # Older/current compaction payloads also use a standalone pointer.
                    footer = ""
                    close_at = -1
                continue
            if line.startswith(_NON_MEMORY_HEADERS):
                footer = ""
            if not footer:
                kept.append(line)
        return "".join((*kept, *lines[end:]))

    content = message.get("content")
    if isinstance(content, str):
        filtered = strip_memory(content)
        return {**message, "content": filtered} if filtered != content else message
    if isinstance(content, list):
        return {**message, "content": [
            {**part, "text": strip_memory(part["text"])}
            if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
            else part for part in content
        ]}
    return message


_CURRENT_REQUEST = re.compile(r"\[CURRENT USER REQUEST[^\]]*\]", re.I)
_EXPLICIT_SKILL_BODY = re.compile(r"\r?\n\r?\n\[Skill: [^\]\r\n]+\]\r?\n\r?\n")
_USER_MESSAGE_BLOCK = re.compile(
    r"---\s*USER MESSAGE BEGIN\s*---\s*(.*?)\s*---\s*USER MESSAGE END\s*---",
    re.I | re.S,
)
_WRAPPER_HINT = re.compile(
    r"(?:CURRENT USER REQUEST|USER MESSAGE (?:BEGIN|END)|SYSTEM (?:MESSAGE|PROMPT)|MEMORY|<system|\[SYSTEM)",
    re.I,
)


def _routing_user_text(value: str) -> tuple[str, bool]:
    """Return the user-authored slice used only for routing heuristics.

    KiroCrew may wrap the actual request in system instructions, memories and
    formatting rules before handing it to ACP. Those wrappers must still be
    sent upstream, but they must not make a casual request look like a coding
    task. Known markers are parsed first. If a future Crew wrapper is detected
    but cannot be parsed, use only a bounded tail for routing rather than
    keyword-scanning the whole system envelope.
    """
    raw = str(value or "")
    if not raw:
        return "", False
    markers = list(_CURRENT_REQUEST.finditer(raw))
    if markers:
        tail = raw[markers[-1].end():]
        # The Crew dashboard appends explicitly loaded $skill bodies after
        # the typed request. Use them on the wire, but not to route the task.
        skill = _EXPLICIT_SKILL_BODY.search(tail)
        if skill is not None:
            tail = tail[:skill.start()]
        blocks = _USER_MESSAGE_BLOCK.findall(tail)
        return ((blocks[-1] if blocks else tail).strip(), True)
    blocks = _USER_MESSAGE_BLOCK.findall(raw)
    if blocks:
        return blocks[-1].strip(), True
    if _WRAPPER_HINT.search(raw):
        # Safe degradation for an unrecognised/new Crew wrapper. The current
        # request is normally at the end; a bounded tail prevents tens of KB of
        # system/memory prose from triggering code/complexity keywords.
        return raw[-2400:].strip(), True
    return raw, False
