"""The end of a cut answer, for the prompt that hands it back to the model.

A model told to go on from where its answer stopped needs the end of it: given the first
part alone, it writes the last part a second time. So of an answer longer than the prompt
has room for the end stays, with a short start that says what the answer set out to do, and
between the two stands how much is left out. Where the owner has redaction on, a row is
masked as it is stored, before this cut, so no edge of it splits a secret. Fabric-only.
"""

from __future__ import annotations

from kiro_crew.system_notice_kinds import is_system_notice

#: What the note between the two parts takes at most, with the row break beside it.
_NOTE_ROOM = 50

#: "If": whether the answer was complete is not known, as an engine says nothing between an
#: answer's last words and the end of its turn. And "nothing is left to do": the words before
#: a cut command can be a whole sentence.
_ALREADY_SHOWN = (
    "The response below is already on the user's screen, including any part left out here. "
    "Do not write any of it again: continue from where it ends. If it is complete and nothing "
    "is left to do, say only that, in one short line."
)


def already_shown(rows: list[dict]) -> list[str]:
    """The lines before the answer in *rows* that say who has it; none when it has no words."""
    return ["", _ALREADY_SHOWN] if any(map(_own_text, rows)) else []


def keep_end(text: str, cap: int) -> str:
    """*text* in at most *cap* characters, by the rule of :func:`keep_end_of_turn`."""
    return keep_end_of_turn([{"role": "assistant", "content": text.strip()}], cap)[0]["content"]


def keep_end_of_turn(rows: list[dict], cap: int) -> list[dict]:
    """*rows* of one turn, with the model's own text in them cut to *cap* characters.

    The text is measured and cut as if its rows were joined by line breaks. A steer and a
    notice stay as they are and spend none of it.
    """
    own = [(i, text) for i, row in enumerate(rows) if (text := _own_text(row))]
    total = sum(len(text) + 1 for _, text in own) - 1
    if total <= cap:
        return rows
    left_out = total - (cap - _NOTE_ROOM)
    start = (total - left_out) // 8
    end = start + left_out
    note = f"… [{left_out:,} characters left out here] …"
    out, at = list(rows), 0
    for i, text in own:
        if at + len(text) > start and at < end:
            kept = text[: max(0, start - at)] + note + text[max(0, end - at) :]
            out[i] = {**rows[i], "content": kept}
            note = ""  # said where the gap begins
        at += len(text) + 1
    return out


def _own_text(row: dict) -> str:
    """What the model wrote in *row*: nothing in a steer, nor in a notice the gateway wrote."""
    meta = row.get("meta")
    # A hand-edited kind of another type cannot be looked up, and names no notice.
    kind = meta.get("kind") if isinstance(meta, dict) else None
    if row.get("role") != "assistant" or (
        isinstance(kind, str) and is_system_notice("assistant", meta)
    ):
        return ""
    return str(row.get("content") or "").strip()
