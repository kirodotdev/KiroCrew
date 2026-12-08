"""Mermaid flowcharts: a link whose text is written inline keeps its source node.

``A -- Yes --> B`` is mermaid's second spelling of ``A -->|Yes| B``, and the one a
decision flowchart is most often written in. Both spellings must flatten to the
same edge on every channel that reads diagrams (the shared reading, Slack's
``_convert_mermaid`` and the WhatsApp renderer): one shown edge per link, from
the link's source to its target, with the text as the edge label. The pinned
reading drops the source node and shows the label as if it were a node.
"""

from __future__ import annotations

import pytest

from kiro_crew.messaging.markup import flatten_mermaid_body
from kiro_crew.slack import format as slack_format
from kiro_crew.whatsapp.renderer import to_whatsapp_text

_WHATSAPP_HEADING = "*Diagram*"


def _shared(body: str) -> str:
    return flatten_mermaid_body(body)


def _slack(body: str) -> str:
    return slack_format._convert_mermaid(f"```mermaid\n{body}\n```")


def _whatsapp(body: str) -> str:
    out = to_whatsapp_text(f"```mermaid\n{body}\n```")
    assert out.startswith(_WHATSAPP_HEADING + "\n"), out
    return out[len(_WHATSAPP_HEADING) + 1 :]


RENDERERS = [
    pytest.param(_shared, id="shared"),
    pytest.param(_slack, id="slack"),
    pytest.param(_whatsapp, id="whatsapp"),
]

_DECISION = (
    "graph TD\n"
    "  A[Order placed] --> B{Paid?}\n"
    "  B -- Yes --> C[Ship]\n"
    "  B -- No --> D[Cancel]"
)


@pytest.mark.parametrize("render", RENDERERS)
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            _DECISION,
            "  Order placed → Paid?\n  Paid? → (Yes) Ship\n  Paid? → (No) Cancel",
            id="a_decision_keeps_its_question_on_every_branch",
        ),
        pytest.param(
            "graph LR\n  A -- retry --> B -- give up --> C",
            "  A → (retry) B\n  B → (give up) C",
            id="a_chain_of_inline_text_links",
        ),
        pytest.param(
            "flowchart LR\n  A == fast path ==> B",
            "  A → (fast path) B",
            id="a_thick_link_with_inline_text",
        ),
        pytest.param(
            "flowchart LR\n  A -. on error .-> B",
            "  A → (on error) B",
            id="a_dotted_link_with_inline_text",
        ),
        pytest.param(
            "flowchart LR\n  A -- re-try v1.2 --- B",
            "  A → (re-try v1.2) B",
            id="inline_text_holding_a_hyphen_and_a_dot",
        ),
        pytest.param(
            "flowchart TD\n  subgraph S; A -- yes --> B; end\n  C --> D",
            "  A → (yes) B\n  C → D",
            id="an_inline_text_link_after_an_unread_statement",
        ),
    ],
)
def test_an_inline_text_link_reads_as_its_piped_twin(render, body, expected):
    assert render(body) == expected


@pytest.mark.parametrize("render", RENDERERS)
def test_both_spellings_of_one_link_flatten_alike(render):
    piped = render("graph TD\n  B{Paid?} -->|Yes| C[Ship]")
    inline = render("graph TD\n  B{Paid?} -- Yes --> C[Ship]")
    assert inline == piped == "  Paid? → (Yes) Ship"


@pytest.mark.parametrize("render", RENDERERS)
def test_every_link_is_one_edge_from_its_own_source(render):
    """Count: one shown edge per link, and each names the node the link leaves."""
    lines = render(_DECISION).split("\n")
    assert len(lines) == 3
    sources = [line.strip().split(" → ", 1)[0] for line in lines]
    assert sources == ["Order placed", "Paid?", "Paid?"]


_ONE_EDGE = "graph TD\n  P --> Q\n  "


@pytest.mark.parametrize(
    "build_pump",
    [
        pytest.param(
            lambda n: _ONE_EDGE + "A -- " + " " * n + "x", id="a_blank_run_after_an_opener"
        ),
        pytest.param(
            lambda n: _ONE_EDGE + "A -- a" + " \t" * n + "b", id="mixed_blanks_inside_link_text"
        ),
        pytest.param(lambda n: _ONE_EDGE + "A -- " + "x " * n, id="words_after_an_unclosed_opener"),
        pytest.param(lambda n: _ONE_EDGE + "a -- b == c -. " * n, id="a_line_of_unclosed_openers"),
        pytest.param(lambda n: _ONE_EDGE + "a -. " * n, id="a_line_of_unclosed_dotted_openers"),
        pytest.param(lambda n: _ONE_EDGE + "A -- " + "x -. " * n, id="dotted_openers_in_link_text"),
    ],
)
def test_an_unclosed_inline_link_is_read_in_linear_time(build_pump):
    """Each pump is a line with no closer that a quadratic or cubic reading stalls on.

    Blank runs catch link text whose words and blanks can share a character, which
    splits one run many ways. Lines of openers catch link text that may hold an
    opener, which makes every opener's search run to the end of the line.
    """
    from conftest import assert_rejected_without_backtracking

    def reject(text: str) -> None:
        assert flatten_mermaid_body(text) == "  P → Q"

    assert_rejected_without_backtracking(reject, build_pump)
