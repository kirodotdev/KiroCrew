"""Tell a turn how to rewrite a shell command KAS refused because it could not parse it.

KAS (the kiro-cli agent) checks each shell command against the permission rules with
its own shell parser. When any shell ``deny`` rule is in force, a command that parser
cannot read is refused unrun, with a tool result that says so and names the position
(``policy-engine.ts`` ``unparseable``). Kiro Crew keeps such rules on purpose (the
``UNPARSEABLE_SHELL_GUARD`` deny, carried ``deniedCommands``), so the refusal stays.
The parser reads bash, so zsh-only forms and long heredoc bodies are the usual cause,
and an agent may rewrite the command several times before it guesses why.

KAS writes that tool result and hands it to the model itself; Crew's copy is for the
transcript only, so changing it would reach no model. The hint is steered into the
same turn instead, like the repeat-loop notice, at most once per turn. Advice only:
nothing is refused or allowed here. The hint never suggests moving the command into a
script and running that: the permission check would then see only the script's name.

A leaf: stdlib only, so every surface that runs a turn can hold one per turn.
"""

from __future__ import annotations

#: How KAS's refusal (``formatShellParseErrorReason``) begins. Only this header is
#: matched, never the position line, which varies.
KAS_SHELL_PARSE_REFUSAL = "Tool call denied: Kiro could not parse this shell command"

#: The label a shell result's text may start with before KAS's own words.
_OUTPUT_LABEL = "Output:"

#: What the turn is told, once.
SHELL_PARSE_HINT = (
    "[Kiro Crew host notice] Kiro's permission check could not parse that shell "
    "command, so it did not run. The check reads bash syntax: zsh-only forms such as "
    "${(P)name}, ${(k)map} and ${(s:,:)var} fail. Fix the part at the position the "
    "error names, or split the command into simpler bash commands. To create a file, "
    "use the file tool instead of a heredoc. If it still cannot be checked, tell the "
    "user."
)


def is_shell_parse_refusal(output: str | None) -> bool:
    """Whether *output* is KAS's parse refusal: it starts with the refusal header,
    after an optional ``Output:`` label. Text that only quotes the header is not."""
    text = (output or "").lstrip()
    if text.startswith(_OUTPUT_LABEL):
        text = text[len(_OUTPUT_LABEL) :].lstrip()
    return text.startswith(KAS_SHELL_PARSE_REFUSAL)


class ShellParseHint:
    """Per-turn: the hint for a shell call KAS refused as unparseable, until one is sent."""

    def __init__(self) -> None:
        self._sent = False

    def hint_for(self, output: str | None, *, is_shell: bool) -> str:
        """:data:`SHELL_PARSE_HINT` when *output* is a shell call's parse refusal and
        no hint was sent this turn, else ``""``."""
        if self._sent or not is_shell or not is_shell_parse_refusal(output):
            return ""
        return SHELL_PARSE_HINT

    def mark_sent(self) -> None:
        """The hint reached the turn; later refusals in it draw none."""
        self._sent = True
