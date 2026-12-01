"""The ``case`` statement reading for the ssh-to-self frame walk: which ``)``-ending
pattern words a plainly written ``case`` has, so they are not read as verbs. Split out of
:mod:`argv_floor_ssh` to keep it under the line cap; it imports these back, so callers still
reach them there.
"""

from __future__ import annotations

from . import argv_rules as _argv_rules
from . import shell_normalizer as _shell_normalizer

# The case-body keyword set lives in ``argv_floor_self``; import it so the reader here and that
# module bind the same object (the facade mirror requires one object).
from .argv_floor_self import _CASE_BODY_KEYWORDS  # noqa: E402


def _plain_case_word(word: str) -> bool:
    """True if *word* is only letters, digits and ``@ / . - _ * ? |``, as written."""
    return bool(word) and all((c.isascii() and c.isalnum()) or c in "@/.-_*?|" for c in word)


def _plain_case_patterns(written: "list[str]") -> "list[str] | None":
    """The ``)``-ending pattern words of each ``case`` in *written*, or ``None``.

    *written* is the frame's words as the user wrote them, quotes, backslashes
    and letter case kept. Every word that reads as ``case`` must be the keyword
    written plainly at the start of a command, followed by a plain word or
    ``"$NAME"``, then ``in``, then arms of a pattern, simple words and ``;;``,
    then ``esac`` or ``esac;`` alone. Anything else is ``None``.
    """
    found: list[str] = []
    i, n = 0, len(written)
    while i < n:
        word = written[i]
        if _shell_normalizer._dequote_token(word).lower() != "case":
            i += 1
            continue
        prev = written[i - 1] if i else ";"
        opens = prev in ("&&", "||", "then", "do", "else", "{") or prev.endswith(";")
        subject = written[i + 1] if i + 1 < n else ""
        # ``"$NAME"``: a double-quoted simple variable.
        var = subject[2:-1] if subject.startswith('"$') and subject.endswith('"') else ""
        named = var[:1] not in ("", *"0123456789") and all(
            (c.isascii() and c.isalnum()) or c == "_" for c in var
        )
        if not (
            word == "case"
            and opens
            and i + 2 < n
            and written[i + 2] == "in"
            and (_plain_case_word(subject) or named)
        ):
            return None
        i += 3
        while True:
            # A newline arrives as a ``;`` word; bash allows one between arms.
            while i < n and written[i] == ";":
                i += 1
            if i >= n:
                return None
            if written[i] in ("esac", "esac;"):
                i += 1
                break
            # The pattern list: ``a | b)`` or ``a|b)``, one ``)`` at its end only.
            start = i
            while i < n and not written[i].endswith(")"):
                i += 1
            if i >= n:
                return None
            pattern = "".join(written[start : i + 1])[:-1]
            if pattern.startswith("("):
                pattern = pattern[1:]
            if not _plain_case_word(pattern) or written[start] in ("esac", "esac;"):
                return None
            found.append(written[i].lower())
            i += 1
            # The arm body: simple words up to the ``;;`` that ends the arm, or an
            # ``esac`` right after the last arm's body.
            while True:
                if i >= n:
                    return None
                word = written[i]
                if word in ("esac", "esac;"):
                    break
                i += 1
                if word == ";;":
                    break
                if word == ";":
                    continue  # a newline inside the arm body
                closes = word.endswith(";;")
                word = word[:-2] if closes else word
                if word in _CASE_BODY_KEYWORDS or any(c in word for c in "()`$<>|&;\\'\""):
                    return None
                if closes:
                    break
    return found


def _plain_case_pattern_indices(tokens: "list[str]", written: "str | None") -> "set[int]":
    """The closing pattern words (``*)``) of each ``case`` in *tokens*, or nothing.

    The set is returned only when *written*, the frame's source as the user wrote
    it, is a plainly written case (:func:`_plain_case_patterns`) whose pattern
    words are exactly the ``)``-ending ones that
    :func:`_argv_rules._case_arm_pattern_indices` finds in *tokens*. Without the
    written source, or on any other shape, it returns an empty set, so every word
    keeps its verb reading.
    """
    reader = {
        i for i in _argv_rules._case_arm_pattern_indices(tokens)[0] if tokens[i].endswith(")")
    }
    if not reader or written is None:
        return set()
    # A newline ends a command, as in the frame's own tokens.
    spaced = "".join(
        " ; " if step.active and step.char == "\n" else step.text
        for step in _shell_normalizer._iter_shell_chars(written)
    )
    patterns = _plain_case_patterns(_shell_normalizer._split_shell_words(spaced))
    return reader if patterns == [tokens[i] for i in sorted(reader)] else set()
