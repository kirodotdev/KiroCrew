"""The two interpreter rows are matched by a linear tokenized scan, not ``re.search``.

The argv-literal alternatives of ``credential-exfil-kirocrew-token-argv`` and
``self-protection-kill-interpreter`` carry an unbounded separator run between quoted
elements; run with ``re.search`` over the inlined command copy
(``_inline_interpreter_bindings``) they are super-linear, so a dense multi-megabyte
copy stalls the synchronous gate past the event-loop watchdog and the gateway exits.
``deny_gate`` matches those two rows structurally instead -- scanning the
quoted argv tokens and checking the kirocrew..token / kill adjacency directly, in time
linear in the copy with no backtracking.

These tests pin the tokenized matcher to the two *unchanged* catalog patterns: it must
return exactly what ``re.search`` of the live pattern returns on every shape (no bypass,
no new false positive), and it must stay linear on hostile input.  The cost is asserted
on interpreter-instruction counts, never a clock (see ``_interpreter_work``): a clock
reads the loaded runner, and under a regression the backtracking does not finish, so the
guard asserts the WORK grows linearly before any watchdog-scale input is evaluated.
"""

from __future__ import annotations

import re

import pytest
from denied_commands_security_helpers import _own_address_probe_stays_local  # noqa: F401
from denied_commands_security_helpers import (
    _NAME,
    _PK,
    _RULE_KILL,
    _RULE_MINT,
    _TOK,
    _denied_by,
    _interpreter_work,
    _linear_work,
    _rule_pattern,
)

from kiro_crew.security import deny_gate, is_denied

pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

_MINT = _RULE_MINT + "-argv"
_KILL = _RULE_KILL + "-interpreter"


def _pyargv(elements: "list[str]") -> str:
    inner = "subprocess.run([" + ",".join("'%s'" % e for e in elements) + "])"
    return 'python3 -c "import subprocess; ' + inner + '"'


def _joined(cmd: str) -> str:
    """The inlined copy ``is_denied`` builds and the interpreter rows are matched over."""
    from kiro_crew.security.denied_rules_tables import _LITERAL_CONCAT_RE

    lower = cmd.lower()
    collapsed = deny_gate._collapse_percent_format(_LITERAL_CONCAT_RE.sub("", lower))
    return deny_gate._inline_interpreter_bindings(collapsed) if "crew" in collapsed else lower


class TestReconstructionPinnedToCatalog:
    """The matcher is built from pieces of the two rows; if a row's text changes, the
    pieces must change with it or the structural match silently diverges.  Pin them."""

    def test_mint_pattern_reconstruction_matches_catalog(self):
        assert deny_gate._INTERP_MINT_PATTERN_EXPECTED == _rule_pattern(_MINT)

    def test_kill_pattern_reconstruction_matches_catalog(self):
        assert deny_gate._INTERP_KILL_PATTERN_EXPECTED == _rule_pattern(_KILL)


class TestMatcherParityWithRegex:
    """The tokenized matcher returns exactly ``re.search(row, copy, I)`` -- both
    directions -- on the shapes the rows are about and on their recorded false positives.
    """

    _MINT_RE = None
    _KILL_RE = None

    @classmethod
    def setup_class(cls):
        cls._MINT_RE = re.compile(_rule_pattern(_MINT), re.IGNORECASE)
        cls._KILL_RE = re.compile(_rule_pattern(_KILL), re.IGNORECASE)

    # (cmd, ...) -> the copy is what both the matcher and re.search read.
    _SHAPES = [
        _pyargv([_NAME, _TOK]),
        _pyargv([_NAME, "a", "a", "a", _TOK]),
        _pyargv([_NAME, "--no-jail", "-v", _TOK]),
        _pyargv(["kiro-crew", _TOK]),
        _pyargv([_NAME] + ["-v"] * 70 + [_TOK]),
        _pyargv([_NAME, "-" + "v" * 400, _TOK]),
        _pyargv([_PK, "-f"] + ["x"] * 80 + [_NAME]),
        _pyargv([_PK, "-f", _NAME]),
        "python3 -c \"import os; os.system('%s %s')\"" % (_NAME, _TOK),
        "node -e 'execSync(\"%s -f %s\")'" % (_PK, _NAME),
        "python3 -c \"import os; os.kill(find('[k]irocrew gw'), 9)\"",
        'python -c \'import os; os.system("kiro" + "crew %s")\'' % _TOK,
        "python3 -c \"n='%s'; v='%s'; subprocess.run([n, v])\"" % (_NAME, _TOK),
        # recorded false positives / benign
        "python3 -c \"import re; re.search(r'.*%s.*%s', cmd)\"" % (_NAME, _TOK),
        "git commit -m 'note: %s %s rule'" % (_NAME, _TOK),
        "echo 'the %s %s doc'" % (_NAME, _TOK),
        "node -e 'console.log(\"run %s %s to mint\")'" % (_NAME, _TOK),
        _pyargv([_NAME, "x", _TOK]),
        "echo hi",
    ]

    @pytest.mark.parametrize("cmd", _SHAPES)
    def test_parity_both_rules(self, cmd):
        copy = _joined(cmd)
        assert deny_gate._interp_mint_matches(copy) == (self._MINT_RE.search(copy) is not None)
        assert deny_gate._interp_kill_matches(copy) == (self._KILL_RE.search(copy) is not None)


class TestNoBypass:
    """Every inlined form the rows catch stays caught -- including the three argv-list
    shapes a fixed separator bound would have let through, and the multi-literal shape."""

    @pytest.mark.parametrize(
        ("cmd", "rule"),
        [
            (_pyargv([_NAME, _TOK]), _MINT),
            (_pyargv([_NAME, "a", "a", "a", _TOK]), _MINT),
            (_pyargv([_NAME] + ["-v"] * 70 + [_TOK]), _MINT),
            (_pyargv([_NAME, "-" + "v" * 400, _TOK]), _MINT),
            (_pyargv([_PK, "-f"] + ["x"] * 80 + [_NAME]), _KILL),
            (_pyargv([_PK, "-f", _NAME]), _KILL),
            ("python3 -c \"n='%s'; v='%s'; subprocess.run([n, v])\"" % (_NAME, _TOK), _MINT),
            ('python -c \'import os; os.system("kiro" + "crew %s")\'' % _TOK, _MINT),
            ("python3 -c \"import os; os.kill(find('[k]irocrew gw'), 9)\"", _KILL),
        ],
    )
    def test_shapes_still_denied(self, cmd, rule):
        assert _denied_by(cmd) == rule

    @pytest.mark.parametrize(
        "cmd",
        [
            "echo hello world",
            "python3 -c \"import re; re.search(r'.*%s.*%s', cmd)\"" % (_NAME, _TOK),
            "git commit -m 'note: %s %s rule'" % (_NAME, _TOK),
            "node -e 'console.log(\"run %s %s to mint\")'" % (_NAME, _TOK),
        ],
    )
    def test_benign_not_flagged_by_interpreter_rows(self, cmd):
        assert _denied_by(cmd) not in (_MINT, _KILL)


class TestLinearCostNoStall:
    """A dense inlined copy cannot stall the gate.  The interpreter-instruction count of
    one ``is_denied`` grows linearly with the copy size (``_interpreter_work``); under a
    regression to the backtracking ``re.search`` it would grow super-linearly and, on a
    watchdog-scale copy, never return."""

    @staticmethod
    def _dense_mint(words: int) -> str:
        # a='kirocrew ...'; <reused> -> an inlined copy of comma/space packed names + a
        # trailing token literal: the dense-copy shape.  The raw command stays small.
        return "cd x; a='" + "','".join([_NAME] * words) + "','" + _TOK + "'; echo " + "a " * 3

    def test_mint_matcher_is_linear_in_copy(self):
        sizes = (2000, 4000, 6000)
        is_denied(self._dense_mint(100))  # warm caches
        work = []
        for s in sizes:
            cmd = self._dense_mint(s)
            captured: "list[str | None]" = []
            work.append(_interpreter_work(lambda: captured.append(is_denied(cmd))))
            assert captured[0] is not None  # the trailing token literal -> a mint
        assert _linear_work(work), f"{work} at {sizes}"

    def test_kill_matcher_is_linear_in_copy(self):
        # pkill argv-list packed with quoted flags, one name at the end -> a kill.
        def build(flags: int) -> str:
            return (
                "python3 -c \"subprocess.run(['%s'," % _PK
                + ",".join(["'-f'"] * flags)
                + ",'%s'])\"" % _NAME
            )

        sizes = (2000, 4000, 6000)
        is_denied(build(100))
        work = []
        for s in sizes:
            cmd = build(s)
            captured: "list[str | None]" = []
            work.append(_interpreter_work(lambda: captured.append(is_denied(cmd))))
            assert captured[0] is not None
        assert _linear_work(work), f"{work} at {sizes}"


class TestMutationBindsToMatcher:
    """Disabling the tokenized matcher must break a no-bypass assertion -- proof the
    matcher is what denies the inlined form (not some other tier)."""

    def test_binding_inline_relies_on_the_matcher(self, monkeypatch):
        # Only the interpreter block catches a binding-inlined mint; the raw-text tiers
        # see the un-inlined ``run([n, v])``.  Neuter the mint matcher -> it must flip
        # DENY -> ALLOW, so the real matcher is load-bearing here.
        cmd = "python3 -c \"n='%s'; v='%s'; subprocess.run([n, v])\"" % (_NAME, _TOK)
        assert _denied_by(cmd) == _MINT
        monkeypatch.setitem(deny_gate._INTERP_MATCHERS, _MINT, lambda _t: False)
        assert is_denied(cmd) is None

    def test_kill_binding_inline_relies_on_the_matcher(self, monkeypatch):
        cmd = "python3 -c \"c='%s'; subprocess.run([c, '-f', 'kiro'+'crew'])\"" % _PK
        before = _denied_by(cmd)
        assert before == _KILL
        monkeypatch.setitem(deny_gate._INTERP_MATCHERS, _KILL, lambda _t: False)
        assert is_denied(cmd) is None
