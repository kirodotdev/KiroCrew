"""How much of a command is read in a card's time, and where a long one is cut."""

from __future__ import annotations

from kiro_crew.security.shell_commands import read_commands

#: Past either bound only the start of a command is read, up to ``MAX_SHELL``, and
#: the rest is said to be unexplained: reading it all takes over 50 ms. Here-document
#: bodies cost little, so they count only toward ``MAX_COMMAND``.
MAX_SHELL = 2_500
MAX_COMMAND = 32_000


def too_long(command: str) -> bool:
    """Whether *command* is past what is read in a card's time."""
    if len(command) <= MAX_SHELL:
        return False
    # Without a here-document every character is shell text: no need to read it.
    if len(command) > MAX_COMMAND or "<<" not in command:
        return True
    parts = read_commands(command, heredocs=True, nested=False)
    bodies = sum(len(doc.body) for part in parts for doc in part.heredocs)
    return len(command) - bodies > MAX_SHELL


#: Words that open a block, wherever they stand: counting one too many only cuts less.
_OPENS = frozenset({"if", "for", "while", "until", "case", "select", "{"})
_CLOSES = frozenset({"fi", "done", "esac", "}"})
#: Words a closing word may stand after and still close.
_LEADS = frozenset({"then", "do", "else", "elif", "!", "time"})


def head_of(command: str) -> str:
    """The whole top-level commands of *command* that end inside ``MAX_SHELL``; ""
    when there is none."""
    parts = list(read_commands(command[:MAX_SHELL], heredocs=True, nested=False))
    head = blocks = parens = ticks = tests = body = 0
    # The last part may be cut short, so no cut is made at its end.
    for part in parts[:-1]:
        raws = [word.raw for word in part.argv]
        blocks += sum(raw in _OPENS for raw in raws)
        for raw in raws:
            if raw in _CLOSES:
                blocks -= 1
            elif raw not in _LEADS:
                break
        tests += raws.count("[[") - raws.count("]]")
        parens += (part.separator == "(") - (part.separator == ")")
        ticks += part.separator == "`"
        for doc in part.heredocs:
            # A body nothing closed reaches past every cut.
            body = max(body, doc.tail if doc.tail > doc.end else MAX_SHELL + 1)
        if not part.steps or part.separator not in (";", "\n", "&&", "||"):
            continue
        end = part.steps[-1].end
        if not (blocks or parens or tests or ticks % 2) and end >= body:
            head = end
    return command[:head]
