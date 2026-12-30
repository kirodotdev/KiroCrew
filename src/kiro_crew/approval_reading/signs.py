"""A meaning for each shell sign the card shows: ``|``, ``2>&1``, ``$@``, ``*``.

One pass over shell source that tracks quoting, so a sign gets a meaning only where
the shell reads it as one. Grouping marks stay plain. A sign already inside a part
that has its own meaning or preview is left to that part.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from .functions import PassThrough
from .source import Part

#: How many calls of a helper one tooltip names, and how long each may be.
_USES = 4
_USE_LENGTH = 80

_REDIRECT = re.compile(r"&>>?|\d?(?:>>|>\||>&|<&|<>|<<<|>|<<-?|<)")
_HERE_TAG = re.compile(r"[ \t]*\\?(['\"]?)([A-Za-z_][\w-]*)\1")
_SINK = re.compile(r"[ \t]*/dev/null(?![\w./-])")
_FD = re.compile(r"\d|-")
_NAME = re.compile(r"[A-Za-z_]\w*")
_DEFAULT = re.compile(r"\$\{([A-Za-z_]\w*|\d):?-([^{}$`]*)\}")
_BRACED = re.compile(r"\$\{[#!]?([A-Za-z_]\w*|\d|[@*#?$!])[^{}]*\}")
_GLOB_SET = re.compile(r"\[[!^]?[^][\s;&|'\"$`]+\]")
_CLOSES = re.compile(r"[ \t\n]*(?:$|[})]|(?:then|do|fi|done|esac)(?![\w-]))")
_LENGTH = re.compile(r"\$\{#([A-Za-z_]\w*)\}")
_TEST = re.compile(r"\[\[?(?=[ \t])")
_BRACE_LIST = re.compile(r"\{[^{}\s'\"$`]*(?:,|\.\.)[^{}\s'\"$`]*\}")
_SPECIAL = {
    "#": "g.argc",
    "?": "g.status",
    "!": "g.background_id",
    "$": "g.shell_id",
    "0": "g.own_name",
}
_SEPARATORS = {
    "&&": "g.and",
    "||": "g.or",
    "|&": "g.pipe_both",
    "|": "g.pipe",
    ";": "g.then",
    "&": "g.background",
}


def _shortened(uses: Sequence[str]) -> str:
    shown = [u if len(u) <= _USE_LENGTH else u[: _USE_LENGTH - 1] + "…" for u in uses[:_USES]]
    return "\n".join(shown + (["…"] if len(uses) > _USES else []))


class _Scan:
    def __init__(
        self,
        source: str,
        values: Mapping[str, str],
        helpers: Mapping[str, PassThrough],
        calls: Mapping[str, Sequence[list[str]]],
    ) -> None:
        self.source = source
        self.values = values
        self.helpers = helpers
        self.calls = calls
        self.found: list[Part] = []

    def add(self, start: int, end: int, tip: str, cls: str = "op", **args: str) -> None:
        self.found.append(Part(start, end, cls, tip, args or None))

    def helper_at(self, at: int) -> str:
        return next((n for n, f in self.helpers.items() if f.start <= at < f.end), "")

    def dollar(self, at: int) -> int:
        """Read the expansion that starts at *at*; return where to go on."""
        source = self.source
        nxt = source[at + 1 : at + 2]
        if source.startswith("$((", at):
            self.add(at, at + 3, "g.sum")
            return at + 1
        if nxt == "(":
            self.add(at, at + 2, "g.substitute")
            return at + 1
        if nxt in ("@", "*") or nxt.isdigit() and nxt != "0":
            self.arguments(at, at + 2, nxt)
            return at + 2
        if nxt in _SPECIAL:
            self.add(at, at + 2, _SPECIAL[nxt], "")
            return at + 2
        if nxt == "{":
            if match := _LENGTH.match(source, at):
                self.add(at, match.end(), "g.length", "", name=match[1])
                return match.end()
            if match := _DEFAULT.match(source, at):
                self.add(at, match.end(), "g.fallback", "", name=match[1], other=match[2])
                return match.end()
            if match := _BRACED.match(source, at):
                if match.group() == "${" + match[1] + "}":
                    self.variable(at, match.end(), match[1])
                else:
                    self.add(at, match.end(), "g.changed_value", "", name=match[1])
                return match.end()
            return at + 1
        if match := _NAME.match(source, at + 1):
            self.variable(at, match.end(), match.group())
            return match.end()
        return at + 1

    def variable(self, start: int, end: int, name: str) -> None:
        if name in ("@", "*") or name.isdigit() and name != "0":
            self.arguments(start, end, name)
        elif name in _SPECIAL:
            self.add(start, end, _SPECIAL[name], "")
        elif name in self.values:
            self.add(start, end, "g.value_here", "", name=name, value=self.values[name])
        else:
            self.add(start, end, "g.value", "", name=name)

    def arguments(self, start: int, end: int, which: str) -> None:
        """``$@`` and ``$1``: inside a helper, with what each call really passes."""
        name = self.helper_at(start)
        every = which in ("@", "*")
        if not name:
            if every:
                self.add(start, end, "g.all_arguments", "")
            else:
                self.add(start, end, "g.argument", "", n=which)
            return
        uses = []
        for words in self.calls.get(name, ()):
            chosen = " ".join(words) if every else "".join(words[int(which) - 1 : int(which)])
            if chosen:
                uses.append(chosen)
        args = {"name": name} if every else {"name": name, "n": which}
        key = "g.helper_arguments" if every else "g.helper_argument"
        if uses:
            key, args["values"] = key + "_here", _shortened(uses)
        self.add(start, end, key, "", **args)

    def redirect(self, match: re.Match[str], dropped: bool) -> tuple[int, bool]:
        """Read one redirection; return where to go on and whether output is now dropped."""
        source = self.source
        start, end = match.span()
        op = match.group()
        stream = op[0] if op[0].isdigit() else ""
        bare = op[len(stream) :]
        if bare.startswith("<<") and bare != "<<<":
            tag = _HERE_TAG.match(source, end)
            if tag:
                self.add(start, tag.end(), "g.here_document", tag=tag[2])
                return tag.end(), dropped
            return end, dropped
        if bare in (">&", "<&"):
            target = _FD.match(source, end)
            if not target:
                self.add(start, end, "g.save_all")
                return end, dropped
            moved = (stream or "1", target.group())
            if moved == ("2", "1"):
                self.add(start, target.end(), "g.errors_too" if dropped else "g.errors_join")
            elif moved == ("1", "2"):
                self.add(start, target.end(), "g.output_to_errors")
            else:
                self.add(start, target.end(), "g.stream_copy")
            return target.end(), dropped
        if bare == "<<<":
            self.add(start, end, "g.input_text")
        elif bare in ("<", "<>"):
            self.add(start, end, "g.input_file")
        elif sink := _SINK.match(source, end):
            which = (
                "g.drop_all"
                if op.startswith("&")
                else "g.drop_errors" if stream == "2" else "g.drop_output"
            )
            self.add(start, sink.end(), which)
            return sink.end(), which != "g.drop_errors"
        elif op.startswith("&"):
            self.add(start, end, "g.save_all")
        elif stream == "2":
            self.add(start, end, "g.save_errors")
        else:
            self.add(start, end, "g.append" if ">>" in bare else "g.save")
        return end, dropped and stream == "2"

    def run(self, skip: Sequence[tuple[int, int]]) -> None:
        source = self.source
        jumps = dict(skip)
        quotes = [""]  # one per open ``(``, ``$(`` or backtick: the quote it is in
        dropped = test = False
        command_start = True
        at = 0
        while at < len(source):
            if at in jumps and jumps[at] > at:
                at = jumps[at]
                continue
            char, quote = source[at], quotes[-1]
            if char == "\\" and quote != "'":
                at += 2
                command_start = False
                continue
            if quote == "'":
                if char == "'":
                    quotes[-1] = ""
                at += 1
                continue
            if char == "$":
                if source.startswith("$'", at) and not quote:
                    quotes[-1] = "'"
                    at += 2
                    continue
                after = self.dollar(at)
                if source.startswith("$(", at):
                    quotes.append("")
                    after = at + 2
                    command_start = True
                else:
                    command_start = False
                at = after
                continue
            if char == "`":
                if len(quotes) > 1 and quotes[-1] == "`":
                    quotes.pop()
                else:
                    self.add(at, at + 1, "g.substitute")
                    quotes.append("`")
                at += 1
                continue
            if quote == '"':
                if char == '"':
                    quotes[-1] = ""
                at += 1
                continue
            if char in "'\"":
                quotes[-1] = char
                command_start = False
                at += 1
                continue
            if char in " \t":
                at += 1
                continue
            if char in "\n":
                dropped, command_start = False, True
                at += 1
                continue
            if char == "(":
                quotes.append("")
                command_start = True
                at += 1
                continue
            if char == ")":
                if len(quotes) > 1:
                    quotes.pop()
                command_start = True
                at += 1
                continue
            word_start = at == 0 or source[at - 1] in " \t\n;&|()="
            if word_start and (match := _TEST.match(source, at)):
                self.add(at, match.end(), "g.test")
                test = True
                command_start = False
                at = match.end()
                continue
            if test:
                # Inside a test, ``&&`` and ``<`` compare; they join no commands.
                if char == "]":
                    test = False
                at += 1
                continue
            if match := _REDIRECT.match(source, at):
                if match.group()[0].isdigit() and not word_start:
                    at += 1
                    continue
                at, dropped = self.redirect(match, dropped)
                command_start = False
                continue
            pair = source[at : at + 2]
            sign = pair if pair in _SEPARATORS else char if char in _SEPARATORS else ""
            if sign:
                # A ``;`` that only closes a part (``; then``, ``; }``) joins nothing.
                if source[at : at + 2] != ";;" and not (
                    sign == ";" and _CLOSES.match(source, at + 1)
                ):
                    self.add(at, at + len(sign), _SEPARATORS[sign])
                dropped, command_start = False, True
                at += len(sign)
                continue
            if char == "!" and command_start and source[at + 1 : at + 2] in (" ", "\t"):
                self.add(at, at + 1, "g.not")
                at += 1
                continue
            if char == "~" and word_start:
                self.add(at, at + 1, "g.home", "")
            elif char == "*":
                self.add(at, at + 1, "g.any_text", "")
            elif char == "?":
                self.add(at, at + 1, "g.any_character", "")
            elif char == "[" and (match := _GLOB_SET.match(source, at)):
                self.add(at, match.end(), "g.one_of", "")
                at = match.end()
                continue
            elif char == "{" and (match := _BRACE_LIST.match(source, at)):
                self.add(at, match.end(), "g.each_of", "")
                at = match.end()
                continue
            command_start = char == "{" and source[at + 1 : at + 2] in (" ", "\t", "\n")
            at += 1


def scan_signs(
    source: str,
    skip: Sequence[tuple[int, int]],
    values: Mapping[str, str],
    helpers: Mapping[str, PassThrough],
    calls: Mapping[str, Sequence[list[str]]],
    names: Sequence[tuple[int, str]],
) -> list[Part]:
    """The parts that explain every shell sign of *source*, in order.

    *skip* spans are not read as shell. *calls* holds the words each call of a
    helper passes, *names* where each helper's name is written.
    """
    scan = _Scan(source, values, helpers, calls)
    scan.run(skip)
    for at, name in names:
        scan.add(at, at + len(name), "g.shortcut_" + (helpers[name].hides or "none"), "kw")
    return sorted(scan.found)


def with_signs(taken: list[Part], signs: list[Part]) -> list[Part]:
    """*taken* with each of *signs* that none of them explains.

    A part with no meaning and no preview (the colour of a quoted string) is cut
    around a sign inside it.
    """
    explained = sorted((p.start, p.end) for p in taken if p.tip or p.path)
    added: list[Part] = []
    at = 0
    for sign in signs:
        while at < len(explained) and explained[at][1] <= sign.start:
            at += 1
        if at == len(explained) or explained[at][0] >= sign.end:
            added.append(sign)
    kept: list[Part] = []
    first = 0
    for part in sorted(taken):
        if part.tip or part.path:
            kept.append(part)
            continue
        while first < len(added) and added[first].end <= part.start:
            first += 1
        cursor, index = part.start, first
        while index < len(added) and added[index].start < part.end:
            if added[index].start > cursor:
                kept.append(part._replace(start=cursor, end=added[index].start))
            cursor = max(cursor, added[index].end)
            index += 1
        if cursor < part.end:
            kept.append(part._replace(start=cursor))
    return kept + added
