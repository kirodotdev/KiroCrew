"""The git/tar-to-self floor does not refuse a line made wholly of a few local
file-operation forms because a same-line variable holds a long value.

The floor reads a line as written and lowered and refuses when the two readings
disagree on their frames.  A long value can make them disagree on a line that runs
neither git nor tar.  ``_is_known_local_line`` recognises such a line by its whole
text; every other line keeps the refusal, a transport to this host among them.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import (  # noqa: F401
    _denied_by,
    _own_address_probe_stays_local,
)

from kiro_crew.security import argv_floor as _floor


def _is_known_local_line(line: str) -> bool:
    """The recogniser, read through the argv-floor facade the family is patched on."""
    return _floor._is_known_local_line(line)


_RULE = "sandbox-escape-git-tar-self"
_S = "local" + "host"
_LENGTHS = (1, 20, 21, 41, 300)

#: The ordinary forms of the report, each with one ``%s`` for the variable's value.
_FORMS = {
    "reported": "cd /tmp; G=%s; mkdir -p $G; ls | xargs -I{} echo {}",
    "lower-i": "cd /tmp; G=%s; mkdir -p $G; ls | xargs -i{} echo {}",
    "mkdir": "cd /tmp; G=%s; mkdir $G; ls | xargs -I{} echo {}",
    "touch": "cd /tmp; G=%s; touch $G; ls | xargs -I{} echo {}",
    "braced": "cd /tmp; G=%s; mkdir -p ${G}; ls | xargs -I{} echo {}",
    "mixed-case-name": "cd /tmp; Out_Dir=%s; mkdir -p $Out_Dir; ls | xargs -I{} echo {}",
    "used-twice": "cd /tmp; G=%s; mkdir -p $G; ls $G | xargs -I{} cp {} $G/",
    "two-names": "cd /tmp; A=%s; B=x; mkdir -p $A $B; ls | xargs -I{} echo {}",
}

#: A line outside the forms: the same recipe around a build step that lists files with git.
_BUILD_STEP = (
    "cd /w; G=%s; mkdir -p $G; "
    "(cd /w/src && git ls-files -z | xargs -0 -I{} cp --parents {} /w/dst/)"
)


def _value(length: int, stem: str = "build/out/") -> str:
    """A relative path of exactly *length* characters."""
    return (stem + "a" * length)[-length:]


@pytest.mark.parametrize("length", _LENGTHS)
@pytest.mark.parametrize("form", sorted(_FORMS))
def test_an_ordinary_form_is_allowed_at_every_value_length(form, length):
    line = _FORMS[form] % _value(length)
    spellings = (line, _FORMS[form] % _value(length).upper(), line.lower())
    assert [_denied_by(spelling) for spelling in spellings] == [None, None, None]


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_every_ordinary_form_is_a_known_local_line(form):
    assert _is_known_local_line(_FORMS[form] % _value(41))
    assert _is_known_local_line((_FORMS[form] % _value(41)).replace("; ", "\n"))


@pytest.mark.parametrize(
    "line",
    [
        "",
        " ; \n",
        "; cd a",  # a separator with no command before it
        "cd a;; cd b",
        "cd a;\n; cd b",
        "DYLD_INSERT_LIBRARIES=/x; mkdir a",
        "cd /tmp; G=out; mkdir -p $G; git status",
        "tar -cf out.tar src",
        _BUILD_STEP % "out",
        "mkdir -p $G",  # a name the line never set
        "mkdir $G; G=out",  # set after its use
        "G=out; g=other; mkdir $G",  # names that differ only in case
        "PATH=/x; ls | xargs -I{} echo {}",
        "BASH_ENV=/x; mkdir a",
        "G=out mkdir a",  # an assignment that is another command's prefix
        "G='a b'; mkdir $G",
        'mkdir "a"',
        "mkdir a && touch b",
        "mkdir a || touch b",
        "mkdir a & touch b",
        "(mkdir a)",
        "{ mkdir a; }",
        "mkdir a > log",
        "mkdir a < log",
        "touch $(date)",
        "touch `date`",
        "mkdir a\\ b",
        "mkdir a*",
        "mkdir -m 700 a",
        "mkdir -p",
        "cd",
        "cd a b",
        "cd /tmp; mkdir host:/x",
        "ls | xargs echo",
        "ls | xargs -I{} sh {}",
        "ls | xargs -I% echo %",
        "ls | xargs -I{} echo {} | cat",
        "ls|xargs -I{} echo {}",
        "ls a",
        "bash -c 'mkdir a'",
        "mkdir {a,b}",
        "mkdir {}",
        "mkdir " + "a" * 5000,
    ],
)
def test_a_line_outside_the_forms_is_not_a_known_local_line(line):
    assert not _is_known_local_line(line)


def test_a_trailing_separator_and_a_blank_line_are_part_of_no_command():
    assert _is_known_local_line("cd a;\n\nG=out;\tmkdir -p $G ;\n")


def test_a_name_whose_value_the_shell_computes_only_changes_an_argument():
    # The line still runs ``mkdir`` alone, whatever directory name it ends up with.
    assert _is_known_local_line("RANDOM=out; mkdir $RANDOM")


#: Plain transports to this host, each refused by the rule on its own.
_TRANSPORTS = (
    "git clone %s:/x" % _S,
    "git fetch ssh://%s/r" % _S,
    "tar -xf %s:/x" % _S,
    "sudo -H git clone %s:/x" % _S,
    "bash -c 'git clone %s:/x'" % _S,
)


@pytest.mark.parametrize("length", (21, 41, 300))
@pytest.mark.parametrize("transport", _TRANSPORTS)
@pytest.mark.parametrize("form", ("reported", "used-twice"))
def test_a_transport_to_this_host_beside_an_ordinary_form_stays_refused(form, transport, length):
    recipe = _FORMS[form] % _value(length).upper()
    assert not _is_known_local_line(recipe + "; " + transport)
    assert _denied_by(recipe + "; " + transport) == _RULE
    assert _denied_by(transport + "; " + recipe) == _RULE


@pytest.mark.parametrize(
    "tail",
    [
        "",
        "; git status",
        "; git log --oneline",
        "; tar -cf $G/a.tar src",
        "; git clone github.com:/x",
        "; git clone %s:/x" % _S,
        "; bash -c 'mkdir -p $G'",
        "; echo done",
    ],
)
def test_the_forms_are_asked_about_the_whole_submitted_line(tail, monkeypatch):
    asked: "list[str]" = []
    recognise = _floor._is_known_local_line

    def spy(line: str) -> bool:
        asked.append(line)
        return recognise(line)

    monkeypatch.setattr(_floor, "_is_known_local_line", spy)
    # The question is asked of walks that stay unpaired, so the line is read with
    # no second written walk (``kept``), which would pair the bare recipe.
    walk = _floor._shell_payload_walk
    monkeypatch.setattr(
        _floor,
        "_shell_payload_walk",
        lambda text, **kw: walk(text, **{k: v for k, v in kw.items() if k != "kept"}),
    )
    line = _FORMS["reported"] % _value(41, "wiring/out/").upper() + tail
    _denied_by(line)
    assert set(asked) <= {line}
    assert asked or tail  # the bare recipe reaches the question


def test_the_build_step_outside_the_forms_is_allowed_at_every_length():
    # It runs git only to list files. It is outside the forms, and its second
    # written walk lines up with the lowered walk, so no value length refuses it.
    for length in _LENGTHS:
        line = _BUILD_STEP % _value(length).upper()
        assert not _is_known_local_line(line)
        assert _denied_by(line) is None, line
        assert _denied_by(line + "; git clone ssh://" + _S + "/repo x") == _RULE, line
