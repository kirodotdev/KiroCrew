"""A line-start fence of four or more backticks or tildes closes only on a run at least as long.

The forge draws a four-backtick block that holds a three-backtick one as one code
block. ``plain_prose`` removes it whole, so a phrase cited in the inner block
never reaches the closure check as the author's own words.
"""

from __future__ import annotations

import pytest
from named_cases_helpers import named_cases
from pipeline_conductor_claim_preflight_helpers import mod_fixture  # noqa: F401
from pipeline_conductor_claim_preflight_helpers import an_issue

from conftest import assert_rejected_without_backtracking

CITED = "This is resolved, happy to have it closed."
INNER = f"```text\n{CITED}\n```"


def _prose(mod, body: str) -> str:
    return " ".join(mod.plain_prose(body).split())


def test_a_template_cited_in_a_four_backtick_block_is_removed_whole(mod):
    body = f"Here is the template I mean:\n\n````markdown\n## Done\n{INNER}\n````\n"
    assert mod.plain_prose(body) == "Here is the template I mean: "
    assert mod.scan_prose(an_issue(body=body), None, "us")["closure_requested"] is False


_LONG_FENCES = named_cases(
    "test_a_long_fence_is_removed_whole",
    ("body", "prose"),
    [
        pytest.param(f"~~~~md\n~~~text\n{CITED}\n~~~\n~~~~\nafter", "after", id="tildes"),
        pytest.param(f"````md\n{INNER}\n``````\nafter", "after", id="longer-closer"),
        pytest.param(
            f"````md\n````text\n{CITED}\n````\nafter", "after", id="info-after-a-long-run"
        ),
        pytest.param(f" ````md\n{INNER}\n ````\nafter", "after", id="one-space-indent"),
        pytest.param(f"   ````md\n{INNER}\n   ````\nafter", "after", id="three-space-indent"),
        pytest.param("````\n````\nafter", "after", id="empty"),
        pytest.param(
            f"````md\n{INNER}\n````\nmiddle\n````md\n{INNER}\n````\nafter",
            "middle after",
            id="two-blocks",
        ),
        pytest.param(
            f"lead\r\n````md\r\n```text\r\n{CITED}\r\n```\r\n````\r\nafter", "lead after", id="crlf"
        ),
        # A run followed by a no-break or ideographic space closes nothing on the
        # forge; one followed by a tab closes.
        pytest.param(
            f"````md\ninside\n````\u00a0\n{CITED}\n````\nafter",
            "after",
            id="no-break-space-after-a-run",
        ),
        pytest.param(
            f"~~~~md\ninside\n~~~~\u3000\n{CITED}\n~~~~\nafter",
            "after",
            id="ideographic-space-after-a-run",
        ),
        pytest.param(f"````md\n{CITED}\n````\t\nafter", "after", id="tab-after-the-closer"),
        # Every span the three-backtick rule removes goes too, here from an unpaired
        # ``` before the fence to one after it, and the fence goes whole with it.
        pytest.param(
            f"Cite it with ``` like the template does.\n\n"
            f"````markdown\n## Done\n{CITED}\n```text\nlog\n```\n````\n"
            "then close it with ```.",
            "Cite it with .",
            id="unpaired-runs-around-a-long-fence",
        ),
        # A long fence that never closes runs to the end, as the forge draws it, one
        # opened on the last line too.
        pytest.param(f"lead\n````md\n{INNER}\n", "lead", id="never-closes"),
        pytest.param(f"lead\n~~~~md\n{CITED}\n", "lead", id="tildes-never-close"),
        pytest.param(f"lead\n````{CITED}", "lead", id="opened-on-the-last-line"),
        pytest.param(f"lead\n~~~~{CITED}", "lead", id="tildes-opened-on-the-last-line"),
    ],
)


# These read as before: three-backtick and three-tilde fences, those that never
# close included, a long run inside or closing a three-backtick fence, runs inside
# a line, and a run after four spaces or a tab, in a list item too (the shortcut
# on ``_long_fences``).
_OTHER_RUNS = named_cases(
    "test_other_runs_read_as_before",
    ("body", "prose"),
    [
        pytest.param(f"lead\n{INNER}\nafter", "lead after", id="three-backtick-block"),
        pytest.param(f"lead\n~~~\n{CITED}\n~~~\nafter", "lead after", id="three-tilde-block"),
        pytest.param(f"lead\n```text\n{CITED}\n", f"lead `text {CITED}", id="three-never-closes"),
        pytest.param(
            f"lead\n~~~md\n{CITED}\n", f"lead ~~~md {CITED}", id="three-tildes-never-close"
        ),
        pytest.param(f"lead\n```\n{CITED}\n````\nafter", "lead ` after", id="three-closed-by-four"),
        pytest.param(
            f"lead\n```\n````md\n{CITED}\n````\nafter", "lead ` after", id="four-inside-three"
        ),
        pytest.param(
            "wrap it in ```` so the inner ``` stays", "wrap it in stays", id="runs-in-a-line"
        ),
        pytest.param(
            f"    ````md\n{INNER}\n    ````\nafter", f"text {CITED} ` after", id="four-space-indent"
        ),
        pytest.param(f"\t````md\n{INNER}\n\t````\nafter", f"text {CITED} ` after", id="tab"),
        pytest.param(
            f"1. Use this:\n\n    ````md\n    ```text\n    {CITED}\n    ```\n    ````\nafter",
            f"1. Use this: text {CITED} ` after",
            id="in-a-list-item",
        ),
    ],
)


@pytest.mark.parametrize(("body", "prose"), [*_LONG_FENCES, *_OTHER_RUNS])
def test_a_long_fence_is_removed_whole_and_other_runs_read_as_before(mod, body, prose):
    assert _prose(mod, body) == prose


def test_long_fences_that_never_close_strip_in_linear_time(mod):
    # A long fence that nothing closes ends at the end of the text, holding every
    # later opener, so the text is read once, not again from each opener.
    def reject(text: str) -> None:
        assert CITED not in mod.plain_prose(text)

    assert_rejected_without_backtracking(reject, lambda n: "````x\n" * n + CITED)


def test_a_long_tilde_run_on_the_last_line_strips_in_linear_time(mod):
    # A run of tildes on the last line opens a fence that runs to the end, read
    # once, not again for each shorter run in it. Six to a unit, so the
    # three-tilde rule would leave none of the run either.
    def reject(text: str) -> None:
        assert mod.plain_prose(text).strip() == CITED

    assert_rejected_without_backtracking(reject, lambda n: f"{CITED}\n" + "~~~~~~" * n)
