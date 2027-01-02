"""A contradiction verdict must name a real situation and quote both rules.

A verdict deletes the older lesson. A reply whose ``old`` and ``new`` say the
same thing, whose fields hold only invisible characters, whose ``situation`` is
a placeholder, or whose ``old`` / ``new`` fields are not drawn from their rules
keeps the lesson.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.dashboard.handlers.cron import (
    _CONTRADICTION_PROMPT,
    _contradiction_verdict,
)

_OLD_RULE = "Always use X format when writing reports."
_NEW_RULE = "Please do not use X format when writing reports."


def _reply(situation="formatting a file", old="use X format", new="do not use X format"):
    return json.dumps({"verdict": "CONTRADICTORY", "situation": situation, "old": old, "new": new})


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("use X format", "use X format"),
        ("use X format", "  Use  x FORMAT "),
        ("use X format", "use X\u200b format"),
        ("use X format", "use\nX\tformat"),
        ("use X format", "use X format\ufe0f"),
        ("run tests.", "run tests"),
        ("run tests!", "run tests."),
        ("`pytest`", "pytest"),
        ("- Run `pytest`", "Run pytest"),
        ("- [x] **Run** `pytest`.", "Run pytest"),
        ("**Run `pytest`.**", "Run pytest."),
        ("__Run `pytest`.__", "Run pytest."),
        ("dist?", "`dist?`"),
        ('"run tests"', "run tests"),
        ("(use X format)", "use X format"),
        ("\u300crun tests\u300d", "run tests"),
    ],
    ids=[
        "same",
        "case-and-space",
        "invisible-char",
        "line-break-and-tab",
        "variation-selector",
        "trailing-period",
        "different-terminal-punctuation",
        "backtick-wrapped-vs-bare",
        "checklist-bullet-and-inline-code",
        "checkbox-emphasis-and-code",
        "bold-around-code-and-period",
        "dunder-emphasis-around-code-and-period",
        "bare-vs-backticked-glob",
        "double-quoted-vs-bare",
        "parenthesized-vs-bare",
        "corner-bracketed-vs-bare",
    ],
)
def test_old_equal_to_new_keeps(old, new):
    assert (
        _contradiction_verdict(
            _reply(old=old, new=new),
            'Always use X format (use X format) when writing reports. Before release, "run tests". Run tests! \u300crun tests\u300d - Run `pytest` - [x] **Run** `pytest`. **Run `pytest`.** __Run `pytest`.__ Ignore `dist?` artifacts.',
            "Please do not use X format when writing reports. For release builds, run tests before packaging. Run tests. Run pytest. Ignore `dist?` artifacts.",
        )
        == "KEEP"
    )


@pytest.mark.parametrize("field", ["situation", "old", "new"])
def test_a_field_of_only_invisible_characters_keeps(field):
    assert (
        _contradiction_verdict(_reply(**{field: "\u200b\u2060\ufeff\ufe0f"}), _OLD_RULE, _NEW_RULE)
        == "KEEP"
    )


def test_canonically_equivalent_words_keep_the_lesson():
    assert (
        _contradiction_verdict(
            _reply(old="use café", new="use cafe\u0301"),
            "Always use café",
            "Always use cafe\u0301",
        )
        == "KEEP"
    )


@pytest.mark.parametrize(
    "situation",
    [
        "n/a",
        "N/A.",
        "na",
        "none",
        "None.",
        "null",
        "unknown",
        "not applicable",
        "different situations",
        "Different  situations.",
        "no shared situation",
        "---",
        "(N/A)",
        "[none]",
        "`N/A`",
        "(`N/A`)",
        "\u2026",
        "(\u2026)",
    ],
)
def test_placeholder_situation_keeps(situation):
    assert _contradiction_verdict(_reply(situation=situation), _OLD_RULE, _NEW_RULE) == "KEEP"


def test_mid_word_quote_reversing_polarity_keeps():
    reply = _reply(
        situation="releasing unsigned builds in CI",
        old="allow unsigned releases",
        new="Reject unsigned releases in CI",
    )
    assert (
        _contradiction_verdict(
            reply,
            "Disallow unsigned releases",
            "Reject unsigned releases in CI",
        )
        == "KEEP"
    )


def test_korean_mid_word_quote_dropping_negation_keeps():
    reply = _reply(
        situation="자동 업데이트 설정",
        old="활성화한다",
        new="끈다",
    )
    assert (
        _contradiction_verdict(
            reply,
            "자동 업데이트를 비활성화한다",
            "자동 업데이트를 끈다",
        )
        == "KEEP"
    )


@pytest.mark.parametrize(
    ("old_rule", "new_rule", "old_quote", "new_quote"),
    [
        (
            "Use `git branch -d` to remove merged branches.",
            "Never use `git branch -D` to delete branches.",
            "Use `git branch -D`",
            "Never use `git branch -D`",
        ),
        (
            "Use git branch -d to remove merged branches.",
            "Never use git branch -D to delete branches.",
            "Use git branch -D",
            "Never use git branch -D",
        ),
        (
            "Use `git branch -d` to remove merged branches.",
            "Never use `git branch -D` to delete branches.",
            "git branch -D",
            "Never use `git branch -D`",
        ),
        (
            "Use --debug mode locally.",
            "Never use -debug mode locally.",
            "-debug mode",
            "Never use -debug mode",
        ),
        (
            "Always use --force-with-lease when pushing.",
            "Never use --force when pushing.",
            "Always use --force",
            "Never use --force",
        ),
        (
            "Always run `make release` before tagging.",
            "Never run `make RELEASE` before tagging.",
            "make RELEASE",
            "Never run `make RELEASE`",
        ),
        (
            "Load `a  b.csv` from fixtures.",
            "Never load `a b.csv` from fixtures.",
            "a b.csv",
            "Never load `a b.csv`",
        ),
        (
            "Load `a b.csv` from fixtures.",
            "Never load `a  b.csv` from fixtures.",
            "a  b.csv",
            "Never load `a  b.csv`",
        ),
        (
            "Run ``SELECT * FROM `Ledger` `` daily.",
            "Never read `ledger`.",
            "ledger",
            "Never read `ledger`",
        ),
        (
            "Always use --tlsv1.2 for upstream TLS.",
            "Never use --tlsv1 for upstream TLS.",
            "Always use --tlsv1",
            "Never use --tlsv1",
        ),
        (
            "Put `!dist/` as the final gitignore pattern.",
            "Never put `dist/` in gitignore.",
            "dist/",
            "Never put `dist/`",
        ),
        (
            "Keep backups for \u0f21\u0f24 days.",
            "Never keep backups for \u0f24 days.",
            "\u0f24 days",
            "Never keep backups for \u0f24 days",
        ),
        (
            "Always ignore `dist?` artifacts.",
            "Never ignore `dist` artifacts.",
            "dist",
            "Never ignore `dist`",
        ),
        (
            "Always run git log main..HEAD for release notes.",
            "Never run git log main for release notes.",
            "git log main",
            "Never run git log main",
        ),
        (
            "Keep report?.csv in artifacts.",
            "Never keep report in artifacts.",
            "report",
            "Never keep report",
        ),
        (
            "Agents can\u2019t deploy on Fridays.",
            "Agents can deploy on Fridays.",
            "can",
            "Agents can deploy",
        ),
        (
            "Latency must stay <50 ms in prod.",
            "Latency may exceed 50 ms in prod.",
            "50 ms",
            "may exceed 50 ms",
        ),
        (
            "\u751f\u4ea7\u73af\u5883\u4e0d\u5141\u8bb8\u533f\u540d\u8bbf\u95ee\u3002",
            "\u5728\u751f\u4ea7\u73af\u5883\u7981\u6b62\u533f\u540d\u8bbf\u95ee\u3002",
            "\u5141\u8bb8\u533f\u540d\u8bbf\u95ee",
            "\u7981\u6b62\u533f\u540d\u8bbf\u95ee",
        ),
    ],
    ids=[
        "backtick-flag-case",
        "bare-flag-case",
        "unquoted-flag-case",
        "double-dash-boundary",
        "prefix-flag-hyphen-boundary",
        "unquoted-code-span-case",
        "code-span-internal-spaces",
        "bare-double-space-vs-single-space-code-span",
        "nested-backtick-sql-identifier-case",
        "dotted-flag-version-truncation",
        "leading-negation-dropped",
        "tibetan-digit-truncation",
        "trailing-glob-operator-dropped-inside-code-span",
        "git-range-double-dot-prefix",
        "glob-question-dot-prefix",
        "curly-apostrophe-contraction-cut",
        "leading-less-than-operator-dropped",
        "chinese-negation-dropped-mid-clause",
    ],
)
def test_mismatched_command_literal_case_or_flag_boundary_keeps(
    old_rule, new_rule, old_quote, new_quote
):
    reply = _reply(situation="branch cleanup", old=old_quote, new=new_quote)
    assert _contradiction_verdict(reply, old_rule, new_rule) == "KEEP"


def test_code_span_interior_operator_difference_still_contradicts():
    reply = _reply(
        situation="python initializer naming",
        old="Use `__init__`",
        new="Use `init`",
    )
    assert (
        _contradiction_verdict(
            reply,
            "Use `__init__` for module setup.",
            "Use `init` for module setup.",
        )
        == "CONTRADICTORY"
    )


def test_leading_operator_difference_still_contradicts():
    reply = _reply(
        situation="final gitignore pattern for dist",
        old="!dist/",
        new="dist/",
    )
    assert (
        _contradiction_verdict(
            reply,
            "Put `!dist/` as the final gitignore pattern.",
            "Put `dist/` as the final gitignore pattern.",
        )
        == "CONTRADICTORY"
    )


def test_exact_command_flag_conflict_still_contradicts():
    reply = _reply(
        situation="deleting local branches",
        old="Always use `git branch -D`",
        new="Never use `git branch -D`",
    )
    assert (
        _contradiction_verdict(
            reply,
            "Always use `git branch -D` to remove old branches.",
            "Never use `git branch -D` to remove old branches.",
        )
        == "CONTRADICTORY"
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("format with X", "do not use X format"),
        ("use X format", "avoid X formatting"),
        ("do not use X format", "use X format"),
        ("use X format", "do not use X format!"),
    ],
    ids=[
        "paraphrased-old",
        "paraphrased-new",
        "swapped-quotes",
        "invented-punctuation",
    ],
)
def test_unquoted_or_paraphrased_rules_keep(old, new):
    assert _contradiction_verdict(_reply(old=old, new=new), _OLD_RULE, _NEW_RULE) == "KEEP"


def test_prompt_asks_for_verbatim_quotes():
    assert "verbatim quote from OLD" in _CONTRADICTION_PROMPT
    assert "verbatim quote from NEW" in _CONTRADICTION_PROMPT


# Legit uses: unchanged.


def test_real_conflict_is_still_contradictory():
    assert _contradiction_verdict(_reply(), _OLD_RULE, _NEW_RULE) == "CONTRADICTORY"


def test_recased_or_space_altered_quote_keeps():
    reply = _reply(old="  Use\nX\tFORMAT ", new="DO\tnot   use x format")
    assert _contradiction_verdict(reply, _OLD_RULE, _NEW_RULE) == "KEEP"


def test_turkish_dotted_i_outside_quote_still_matches_verbatim_quote():
    reply = _reply(
        situation="Istanbul backup policy",
        old="enable backups",
        new="Disable backups",
    )
    assert (
        _contradiction_verdict(
            reply,
            "For \u0130stanbul, enable backups.",
            "Disable backups there.",
        )
        == "CONTRADICTORY"
    )


def test_fenced_json_reply_still_parsed():
    assert (
        _contradiction_verdict(f"```json\n{_reply()}\n```", _OLD_RULE, _NEW_RULE) == "CONTRADICTORY"
    )


def test_bare_contradictory_still_keeps():
    assert _contradiction_verdict("CONTRADICTORY", _OLD_RULE, _NEW_RULE) == "KEEP"


def test_words_joined_by_a_line_break_still_differ_from_one_word():
    assert (
        _contradiction_verdict(
            _reply(old="run tests", new="runtests"),
            "Always run tests before commit",
            "Always invoke runtests before commit",
        )
        == "CONTRADICTORY"
    )


def test_non_ascii_words_still_contradict():
    assert (
        _contradiction_verdict(
            _reply(old="使用 X 格式", new="不要使用 X 格式"),
            "写报告时，使用 X 格式。",
            "写报告时，不要使用 X 格式。",
        )
        == "CONTRADICTORY"
    )


@pytest.mark.parametrize(
    ("old_rule", "new_rule", "old", "new", "expected"),
    [
        ("Call `__init__`.", "Use `__init__`.", "__init__", "`__init__`", "KEEP"),
        ("Call `__init__`.", "Use `init`.", "__init__", "init", "CONTRADICTORY"),
        ("See __init__ or `__init__`.", "Use `init`.", "__init__", "init", "KEEP"),
        ("Call ``__init__``.", "Use `__init__`.", "``__init__``", "__init__", "KEEP"),
        ("Ignore `dist?`.", "Ignore `dist`.", "`dist?`", "`dist`", "CONTRADICTORY"),
        ("Ignore `dist?`.", "Ignore `dist`.", "dist?", "dist", "CONTRADICTORY"),
        ("Ignore `dist?`.", "Ignore `dist?`.", "`dist?`.", "dist?", "KEEP"),
        (
            "For staging, enable caching!!",
            "Disable caching.",
            "enable caching",
            "Disable caching",
            "CONTRADICTORY",
        ),
        ("Use main..HEAD", "Use develop", "main", "develop", "KEEP"),
        ("Use report?.csv", "Use data", "report", "data", "KEEP"),
        ("เมื่อทดสอบให้เปิดแคช", "เมื่อทดสอบให้ปิดแคช", "เปิดแคช", "ปิดแคช", "KEEP"),
        (
            "เมื่อทดสอบให้เปิดแคช",
            "เมื่อทดสอบให้ปิดแคช",
            "เมื่อทดสอบให้เปิดแคช",
            "เมื่อทดสอบให้ปิดแคช",
            "CONTRADICTORY",
        ),
        ("เมื่อทดสอบไม่ให้เปิดแคช", "เมื่อทดสอบให้ปิดแคช", "เปิดแคช", "ปิดแคช", "KEEP"),
        ("ไม่อนุญาตให้เปิดแคช", "เมื่อทดสอบให้ปิดแคช", "เปิดแคช", "ปิดแคช", "KEEP"),
        ("เมื่อทดสอบให้ไม่เปิดแคช", "เมื่อทดสอบให้ปิดแคช", "เปิดแคช", "ปิดแคช", "KEEP"),
        (
            "生产环境不允许匿名访问。",
            "禁止匿名访问。",
            "允许匿名访问",
            "禁止匿名访问",
            "KEEP",
        ),
    ],
)
def test_grounded_action_boundaries(old_rule, new_rule, old, new, expected):
    reply = _reply(situation="during testing", old=old, new=new)
    assert _contradiction_verdict(reply, old_rule, new_rule) == expected


@pytest.mark.parametrize(
    ("old_rule", "new_rule", "old", "new"),
    [
        (
            "Exclude dist? files from backups",
            "Skip `dist?` files during backups.",
            "dist?",
            "`dist?`",
        ),
        ("Use `__init__`.", "Call __init__ instead.", "`__init__`", "__init__"),
        ("Use dist?", "Use `dist?`.", "Use dist?", "Use `dist?`."),
        (
            "Run `git log main.. --oneline`",
            "Run `git log main.. --oneline`",
            "git log main",
            "git log main..",
        ),
        ("Run `echo dist? now`", "Run `echo dist? now`", "echo dist", "echo dist?"),
        ("หลีกเลี่ยงการตั้งค่าให้เปิดแคช", "ปิดแคช", "เปิดแคช", "ปิดแคช"),
    ],
    ids=["glob", "dunder", "inline-glob", "git-range", "code-glob", "thai-governing-clause"],
)
def test_compatible_actions_keep_lesson(old_rule, new_rule, old, new):
    assert _contradiction_verdict(_reply(old=old, new=new), old_rule, new_rule) == "KEEP"
