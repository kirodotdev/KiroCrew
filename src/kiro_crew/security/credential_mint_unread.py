"""The credential-mint floor's second read, beside :mod:`shell_normalizer`.

A separate read on its own copy of each frame, so the tokens every other check reads
are exactly :func:`shell_normalizer._self_tokens`'s; the floor refuses when either
read refuses. Kept in its own module so :mod:`shell_normalizer` stays under the
file-line cap."""

from __future__ import annotations

from . import shell_normalizer as _sn


def _is_quoted_self_program(token: str) -> bool:
    """True if *token* holds quoting and names the CLI with that quoting off, as bash
    runs it: a lone quote can leave a word's quoting on (``kiro\\crew``, ``"kiro"crew``).
    A word that ends in a quote, once its operators are off, is a value's close."""
    word = token.rstrip(";&|")
    bare = word.translate(_sn._QUOTING_OFF)
    return bare != word and word[-1:] not in "\"'" and _sn._is_self_program(bare)


def _reader_readings(view: str) -> "list[list[str]]":
    """One more reading of *view* for the credential-mint floor, when it differs.

    The flat quote machine does not nest a quote inside ``"$(...)"``, so a lone quote
    there can hide a live newline from it and join two commands into one argv. The
    shared command reader nests them as bash does: its newlines, written as `` ; ``,
    give this reading, which the floor judges beside its others."""
    if "\n" not in view:
        return []
    joined = _sn._self_command(view, separate_lines=False)
    by_reader = _sn._reader_separated_lines(joined)
    if by_reader in (joined, _sn._self_command(view)):
        return []
    return [_sn._self_tokens(by_reader)]


# shortcut: bodies nested deeper than this are left to main's reading, which keeps the
# read linear; raise it if a deeper shell-in-heredoc chain is ever seen in practice.
_HEREDOC_BODY_DEPTH = 3


def _self_unread_mint(text_lower: str, opener: str = "", _depth: int = 0) -> bool:
    """Whether *text_lower* uses a variable whose binding to a protected name the
    tokens read from past its substitution's body, with a verb word after it. A separate read on its own copy of the tokens, so the tokens every other
    check reads are exactly :func:`_sn._self_tokens`'s.

    *opener* is the substitution opener the payload walk cut this text after, if any.
    The walk hands on the whole remainder when it cannot prove a body's close (a
    ``$(`` inside a double-quoted value), so the text is read only up to the close the
    span reader proves in the fresh quoting context bash gives a body. What follows
    that close belongs to the enclosing frame, which is read as well.

    A text holding ``<<`` is read under ``_sn._HEREDOC_RESET``, where a quote in a
    here-document body does not stay open, and then each body is read on its own.
    """
    try:
        if opener:
            end, proven = (
                _sn._matching_close_backtick(text_lower, 0)
                if opener == "`"
                else _sn._matching_close_paren(text_lower, 0, (0, False))
            )
            if proven:
                text_lower = text_lower[: end - 1]
        # A text holding ``<<`` is read with its here-document bodies quote-literal
        # only: read as written, an apostrophe in a body holds a quote open over the
        # rest. The first reading reads both ways, and this read only adds to it.
        marker = _sn._HEREDOC_RESET.set(True) if "<<" in text_lower else None
        try:
            command = _sn._self_command(text_lower)
            written = _sn._self_command(text_lower, separate_lines=False)
        finally:
            if marker is not None:
                _sn._HEREDOC_RESET.reset(marker)
        if _sn._read_local_assignments(_sn.normalize_shell_command(command), written)[1]:
            return True
        if marker is None or _depth >= _HEREDOC_BODY_DEPTH:
            return False
        # The reset reading takes each body out; a body fed to a shell (``bash <<EOF``)
        # is a command too, so each body the shared reader finds is read on its own.
        from .shell_commands import _heredocs  # the reader imports this module

        return any(
            _self_unread_mint(doc.body, _depth=_depth + 1)
            for doc in _heredocs(text_lower)
            if not doc.arith_held
        )
    except Exception:
        return False


def _unread_mint_in(view: str, sources: "list[str]") -> bool:
    """:func:`_self_unread_mint` over each distinct frame text of *view*, naming the
    substitution opener a frame's text follows in *view*, if it follows one."""
    for source in dict.fromkeys(sources):
        opener = ""
        if source != view:
            opener = next((o for o in ("$(", "`", "<(", ">(") if o + source in view), "")
        if _self_unread_mint(source, opener):
            return True
    return False
