"""Pins for how the glued-separator guard reads a shell carrier's payload (``sh -c``,
``bash -c``, ``eval``, a payload piped to ``sh``, a carrier inside ``$( )``).

Every read that lets a glued command skip the twins (the entry, the scope drop and the
benign-value shortcut, under the cap and past it) asks one question of one view: the payloads
the single payload walk hands main's floors, each also continuation-folded, as the payload's
own shell reads them. A continuation the outer single quotes keep, or a quote boundary between
the separator and the assignment, hides a glued assignment from the outer text but not from
that view (local Opus 5.5 review and the design review on it).

The over-refusal pins at the end are the cost: past the twin-read cap, a hidden spelling is
answered as its plain spelling already was, which is the past-cap fail-closed class.
"""

from __future__ import annotations

import pytest

from kiro_crew.security import is_denied, shell_normalizer

P = "kiro" + "crew"
PAD = "cat " + " ".join(f"f{i}" for i in range(260)) + ";"
BENIGN = "cd /tmp;A=$(pwd); "
MINT = f"T=token;{P} $T"


class TestACarrierPayloadIsReadAsItsShellReadsIt:
    # The outer single quotes keep a ``\`` + newline that the carrier's own shell removes, so
    # the payload holds a glued ``;T=`` only once folded.
    @pytest.mark.parametrize(
        "command",
        [
            f"sh -c 'true;\\\n{MINT}'",
            f"bash -c 'true;\\\n{MINT}'",
            f"bash -lc 'true;\\\n{MINT}'",
            f"eval 'true;\\\n{MINT}'",
            f'eval "true;\\\\\nT=token;{P} \\$T"',
            f"sh -c 'true&&\\\nT=token&&{P} $T'",
        ],
        ids=["sh", "bash", "bash-login", "eval", "eval-double-quoted", "sh-and"],
    )
    @pytest.mark.parametrize("past_cap", [False, True], ids=["short", "past-cap"])
    def test_a_continuation_after_a_glued_separator_is_refused(self, command, past_cap):
        assert is_denied((PAD if past_cap else "") + command) is not None

    @pytest.mark.parametrize("carrier", ["sh -c", "bash -c", "eval"])
    def test_a_harmless_payload_with_a_continuation_stays_allowed(self, carrier):
        assert is_denied(f"{carrier} 'true;\\\nT=hello;echo $T'") is None


class TestABenignPrefixDoesNotSkipTheCarrierView:
    # A benign glued value outside the carrier let the shortcut allow before the carrier's own
    # glued assignment was read.
    @pytest.mark.parametrize(
        "body",
        [
            f"sh -c 'true;\\\n{MINT}'",
            f"bash -c 'true;\\\n{MINT}'",
            f"echo 'true;\\\n{MINT}' | sh",
        ],
        ids=["sh", "bash", "pipe-sh"],
    )
    @pytest.mark.parametrize("past_cap", [False, True], ids=["short", "past-cap"])
    def test_a_continuation_hidden_payload_is_refused(self, body, past_cap):
        assert is_denied((PAD if past_cap else "") + BENIGN + body) is not None

    def test_the_same_with_and_is_refused(self):
        assert is_denied(f"cd /tmp&&A=$(pwd)&& sh -c 'true;\\\n{MINT}'") is not None

    @pytest.mark.parametrize("past_cap", [False, True], ids=["short", "past-cap"])
    def test_a_benign_value_then_a_hidden_assignment_in_one_payload_is_refused(self, past_cap):
        body = f"sh -c 'true;\\\nT=$(pwd);\\\nT=token; {P} $T'"
        assert is_denied((PAD if past_cap else "") + BENIGN + body) is not None

    def test_a_double_quoted_continuation_is_refused(self):
        assert is_denied(BENIGN + f'sh -c "true;\\\\\nT=token;{P} \\$T"') is not None


_CONCAT = {
    "sh-dq-sq": f"sh -c \"true;\"'{MINT}'",
    "sh-empty": f"sh -c 'true;''{MINT}'",
    "bash-dq-sq": f"bash -c \"true;\"'{MINT}'",
    "bash-empty": f"bash -c 'true;''{MINT}'",
    "eval": f"eval 'true;'\"T=token;{P} \\$T\"",
    "pipe-sh": f"echo \"true;\"'{MINT}' | sh",
    "subst": f"x=$(sh -c 'true;''{MINT}')",
}


class TestAQuoteBoundaryDoesNotHideAGluedAssignment:
    # ``"true;"'T=...'`` and ``'true;''T=...'`` join into one payload word, so the payload's
    # shell sees ``true;T=token``; the outer text never shows ``;T=``.
    @pytest.mark.parametrize("name", list(_CONCAT))
    @pytest.mark.parametrize("past_cap", [False, True], ids=["short", "past-cap"])
    def test_refused(self, name, past_cap):
        assert is_denied((PAD if past_cap else "") + _CONCAT[name]) is not None

    @pytest.mark.parametrize("name", list(_CONCAT))
    @pytest.mark.parametrize("where", ["prefix", "suffix"])
    def test_refused_beside_a_benign_value(self, name, where):
        if where == "prefix":
            command = BENIGN + _CONCAT[name]
        else:
            command = _CONCAT[name] + ";B=$(pwd)"
        assert is_denied(command) is not None

    @pytest.mark.parametrize(
        "command",
        [
            f"bash -c \"sh -c 'true;''T=token;{P} \\$T'\"",
            f"sh -c \"sh -c 'true;''T=token;{P} \\$T'\"",
            f"eval \"sh -c 'true;''T=token;{P} \\$T'\"",
        ],
        ids=["bash-outer", "sh-outer", "eval-outer"],
    )
    def test_a_nested_carrier_is_refused(self, command):
        assert is_denied(command) is not None


def _hidden(hide: str, sep: str, verb: str) -> str:
    return {
        "plain": f"'true{sep}T=token{sep}{verb}'",
        "continuation": f"'true{sep}\\\nT=token{sep}{verb}'",
        "dq-sq": f"\"true{sep}\"'T=token{sep}{verb}'",
        "empty-quote": f"'true{sep}''T=token{sep}{verb}'",
    }[hide]


_GLUED_CARRIERS = {
    "pipe-sh": "echo {} | sh",
    "pipe-bash": "echo {} | bash",
    "sh-c": "sh -c {}",
    "bash-c": "bash -c {}",
    "eval": "eval {}",
    "subst": "x=$(sh -c {})",
}


class TestACarrierGluedToTheNextSeparatorIsRead:
    # A carrier word glued to the next separator (``| sh;X=1``) reads as one word in the text
    # as written, so the carrier view is also built from the spaced spelling.
    @pytest.mark.parametrize("carrier", list(_GLUED_CARRIERS))
    @pytest.mark.parametrize("hide", ["plain", "continuation", "dq-sq", "empty-quote"])
    @pytest.mark.parametrize("sep", [";", "&&"])
    @pytest.mark.parametrize("value", ["$(pwd)", "1"], ids=["benign", "literal"])
    @pytest.mark.parametrize("past_cap", [False, True], ids=["short", "past-cap"])
    def test_a_mint_is_refused(self, carrier, hide, sep, value, past_cap):
        body = _GLUED_CARRIERS[carrier].format(_hidden(hide, sep, f"{P} $T"))
        assert is_denied((PAD if past_cap else "") + body + f"{sep}X={value}") is not None

    @pytest.mark.parametrize("carrier", list(_GLUED_CARRIERS))
    @pytest.mark.parametrize("hide", ["plain", "continuation", "dq-sq", "empty-quote"])
    @pytest.mark.parametrize("sep", [";", "&&"])
    def test_a_harmless_payload_under_the_cap_stays_allowed(self, carrier, hide, sep):
        body = _GLUED_CARRIERS[carrier].format(_hidden(hide, sep, "echo $T"))
        assert is_denied(body + f"{sep}X=$(pwd)") is None


class TestAHarmlessCarrierStaysAllowed:
    @pytest.mark.parametrize("body", ["sh -c 'echo $HOME'", "bash -c 'ls -la'"])
    @pytest.mark.parametrize("past_cap", [False, True], ids=["short", "past-cap"])
    def test_a_carrier_with_no_glued_assignment_beside_a_benign_value(self, body, past_cap):
        # A carrier that cannot hold a glued assignment is not refused for being a carrier.
        assert is_denied((PAD if past_cap else "") + BENIGN + body) is None

    @pytest.mark.parametrize(
        "command",
        [
            f"sh -c 'true;\\\nV=$(date); {P} status $V'",
            f"sh -c 'true;''V=$(date); {P} status $V'",
        ],
        ids=["continuation", "quote-boundary"],
    )
    def test_a_hidden_benign_value_under_the_cap(self, command):
        assert is_denied(command) is None


class TestKnownOverRefusals:
    @pytest.mark.parametrize(
        "body",
        [f"sh -c 'true;\\\nV=$(pwd); {P} $V'", f"sh -c 'true;''V=$(date); {P} status $V'"],
        ids=["continuation", "quote-boundary"],
    )
    def test_a_hidden_glued_payload_past_the_cap(self, body):
        # KNOWN OVER-REFUSAL (752 generated carrier rows and 22 benign-to-product rows, all past
        # the cap): past the cap a carrier handed a ``$`` fails closed, and a hidden spelling is
        # now answered as its plain spelling already was. Split the command, or keep it under
        # the cap, where the twins are read.
        assert is_denied(PAD + body) is not None
        assert is_denied(body) is None

    def test_a_quoted_lead_then_an_expansion_before_a_glued_separator(self):
        # KNOWN OVER-REFUSAL: a ``${T1%x}`` before a later glued separator in a command that
        # could reach the product, so the twins cannot stand for the spaced spelling. The
        # spelling with a space after each separator is allowed.
        glued = (
            f'# don\'t\nlocal "T0=$(: x;printf hel)lo";{P} $T0;echo done;'
            f"T1=$(date);{P} ${{T1%x}};: $(echo done)"
        )
        spaced = (
            f'# don\'t\nlocal "T0=$(: x; printf hel)lo"; {P} $T0; echo done; '
            f"T1=$(date); {P} ${{T1%x}}; : $(echo done)"
        )
        assert is_denied(glued) is not None
        assert is_denied(spaced) is None

    def test_a_child_scope_binding_inside_an_expansion(self):
        # KNOWN OVER-REFUSAL: the glued assignment sits in a child the parent never reads, but
        # after a ``${``, so the glued command is refused (main refuses its spaced spelling too).
        # Running the default and the chat call as two commands is allowed.
        command = f"ACTION=chat; echo ${{x:-$(true;ACTION=token; echo ok)}}; {P} $ACTION -m hello"
        assert is_denied(command) is not None
        assert is_denied("echo ${x:-$(true; ACTION=token; echo ok)}") is None
        assert is_denied(f"ACTION=chat; {P} $ACTION -m hello") is None


class TestTheCarrierViewIsOneWalk:
    # A per-frame re-walk made a long nested ``$(echo ...`` chain cost one payload walk per
    # frame once a trailing continuation reached it (about 13x the base). Asserted on the walk
    # count, not a clock.

    def _walks(self, monkeypatch, command):
        calls = []
        real = shell_normalizer._shell_payload_walk_uncached

        def spy(*args, **kwargs):
            calls.append(args[0])
            return real(*args, **kwargs)

        monkeypatch.setattr(shell_normalizer, "_shell_payload_walk_uncached", spy)
        assert is_denied(command) is None
        return len(calls)

    @staticmethod
    def _chain(depth):
        return "A='" + "$(echo " * depth + "x" + ")" * depth + "'; echo $A"

    def test_a_trailing_continuation_adds_no_walk_per_frame(self, monkeypatch):
        # What a continuation adds must not grow with the chain's depth. A fixed count would
        # also count readings that do not depend on the view, such as the Windows ssh-self
        # floor's own reading of a command whose line ends in a continuation.
        added = []
        for depth in (5, 30):
            plain = self._walks(monkeypatch, self._chain(depth))
            continued = self._walks(monkeypatch, self._chain(depth) + " \\\n")
            added.append(continued - plain)
        assert added[0] == added[1], added
        # Main's own gate adds three walks for the continuation on Linux (this change adds none
        # to them), and the Windows ssh-self reading adds one more there.
        assert added[1] <= 4, added
