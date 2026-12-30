"""A call of a pass-through function reads as the command it is given."""

import pytest

from kiro_crew.approval_reading.analyzer import Script, analyze

# Words inside the commands being read.
TMP = "/tmp"

QUIET = 'quiet() { "$@" >/dev/null 2>&1; }\n'


def _titles(reading):
    return [step["title"] for step in reading["steps"]]


def test_a_definition_says_what_it_does_and_comes_last():
    steps = analyze(QUIET + "quiet ls /tmp/demo/build")["steps"]

    assert steps[0]["title"] == {"k": "d.list", "a": {"path": f"{TMP}/demo/build"}, "q": "all"}
    assert steps[1]["title"] == {"k": "s.function_all"}
    assert not any(step.get("warn") or step.get("notes") for step in steps)


@pytest.mark.parametrize(
    ("redirects", "key"),
    [
        ("", "s.function_same"),
        (" >/dev/null", "s.function_output"),
        (" 2>/dev/null", "s.function_errors"),
        (" 2>&1 >/dev/null", "s.function_output"),
        (" &>/dev/null", "s.function_all"),
    ],
)
def test_the_title_names_what_is_hidden(redirects, key):
    reading = analyze(f'q() {{ "$@"{redirects}; }}\nq ls')
    assert reading["steps"][-1]["title"]["k"] == key


def test_a_delete_through_a_function_is_a_delete():
    reading = analyze(QUIET + "quiet ls a; quiet rm -rf /tmp/x")

    assert reading["steps"][-2]["bad"] is True
    assert reading["steps"][-2]["title"] == {"k": "s.delete_tree", "a": {"path": f"{TMP}/x"}}
    assert [loss["noun"] for loss in reading["losses"]] == ["files"]


def test_a_delete_inside_a_substitution_is_still_a_delete():
    reading = analyze(QUIET + "echo $(quiet rm -rf /tmp/x)")
    assert [loss["noun"] for loss in reading["losses"]] == ["files"]


def test_a_script_file_reads_the_same_way():
    script = {"/w/c.sh": Script("#!/bin/bash\nset -e\n" + QUIET + "quiet ls /a\n")}
    blocks = analyze("bash /w/c.sh", script)["steps"][0]["scripts"][0]["blocks"]

    assert blocks[-1]["title"] == {"k": "s.function_all"}
    assert blocks[-2]["title"] == {"k": "d.list", "a": {"path": "/a"}, "q": "all"}
    assert not any(b.get("warn") for b in blocks)


def test_a_call_that_redirects_claims_nothing_hidden():
    reading = analyze(QUIET + "quiet cat f > out")
    assert "q" not in reading["steps"][0]["title"]


def test_a_redirect_of_the_call_still_counts():
    step = analyze('q() { "$@"; }\nq >out.txt ls')["steps"][0]
    assert "s.save_result" in [m["k"] for m in [step["title"], *step.get("notes", [])]]


def test_an_unused_function_says_so():
    assert analyze(QUIET)["steps"][0]["title"] == {"k": "s.function_unused"}


@pytest.mark.parametrize(
    "command",
    [
        'quiet() { shift; "$@"; }\nquiet ls a',
        'quiet() { "$@" --force; }\nquiet ls',
        'quiet() { "$@" >out.txt; }\nquiet ls',
        "quiet() { $@; }\nquiet ls",
        QUIET + "quiet() { rm -rf /x; }\nquiet ls",
        QUIET + "function quiet { rm -rf /x; }\nquiet ls",
        QUIET + "echo quiet\nquiet ls",
        QUIET + "unset -f quiet\nquiet ls",
        QUIET + 'eval "$X"\nquiet ls',
        QUIET + ". ./more.sh\nquiet ls",
        QUIET + 'bash -c "quiet ls"',
        'true || quiet() { "$@"; }\nquiet ls',
        'if false; then\nquiet() { "$@"; }\nfi\nquiet ls',
        'quiet() { "$@"; } | cat\nquiet ls',
        'quiet() { "$@"; } &\nquiet ls',
        'quiet ls\nquiet() { "$@"; }',
        'q() { "$@"; }; q r () { find "$@" -delete; }; q cat /srv/data',
        'q() { "$@"; }; function r q { rm -rf /x; }; q ls',
        'q() { "$@"; }; builtin source ./x.sh; q ls',
        'q() { "$@"; }\nq builtin source ./x.sh; q ls',
        'q() { "$@"; }; hash -p /bin/rm ls; q ls',
    ],
)
def test_anything_else_is_not_read_through(command):
    reading = analyze(command)

    assert not any(
        step["title"]["k"].startswith("s.function_") or "q" in step["title"]
        for step in reading["steps"]
    )
    assert reading["unchecked"] or any(step.get("warn") for step in reading["steps"])


@pytest.mark.parametrize("call", ["quiet $CMD x", "quiet X=1 rm a", "quiet if x"])
def test_an_unreadable_call_is_amber(call):
    assert analyze(QUIET + call)["steps"][0]["warn"] is True
