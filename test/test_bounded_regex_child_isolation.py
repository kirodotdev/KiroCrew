"""The bounded regex children start with no ``site`` and little of the gateway's environment.

``python -I`` alone still imports ``site``, which runs every ``.pth`` line and
``sitecustomize`` in site-packages, and a spawn with no ``env=`` hands the child every
variable the gateway holds. The two children that bound a regex match
(``validation_parts.json_schema_args._bounded_pattern_search`` and
``dashboard.grep_lines.grep_line_indexes``) import only ``json``, ``re`` and ``sys``, so
they start ``-I -S`` with the few variables an interpreter may need to start.

A child that cannot start gives no verdict, and a hook matcher reads no verdict as no
match. So the real-child test asks each site for a real match and a real miss first, on
every platform the suite runs on, and only then asks what the child was started with.
The other test reads the spawn each site asks for and starts nothing.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, NamedTuple

import pytest

from kiro_crew.dashboard import grep_lines
from kiro_crew.testing.wait import default_timeout
from kiro_crew.validation_parts import json_schema_args as jsa

#: The names a host may lack, each with an inert value to plant where it does. A value
#: the host already holds is left alone. ``PATH`` is always planted by the test.
_MAY_BE_UNSET = {
    "LANG": "C",
    "LC_ALL": "C",
    "LC_CTYPE": "C",
    "SYSTEMROOT": r"C:\kept",
    "LD_LIBRARY_PATH": "/kept/ld",
    "DYLD_LIBRARY_PATH": "/kept/dyld",
    "DYLD_FALLBACK_LIBRARY_PATH": "/kept/dyld-fallback",
}

#: Everything a child may keep. Both sites must hold to this one set.
_KEPT = ("PATH", *_MAY_BE_UNSET)

#: A variable only the parent may hold. The name and value are invented and inert.
_PARENT_ONLY = "KIROCREW_TEST_PARENT_ONLY"

#: What a child that started as asked reports: ``site`` was never imported, and the
#: parent's variable did not reach it.
_CLEAN = f"('site' not in sys.modules and {_PARENT_ONLY!r} not in os.environ)"


class _Site(NamedTuple):
    module: Any
    source_name: str
    timeout_name: str
    #: Asks the site whether a pattern matches the text ``abc``.
    ask: Callable[[str], object]
    #: A child source that answers ``matched`` only when it started clean.
    probe: str
    matched: object
    missed: object


_SITES = [
    pytest.param(
        _Site(
            jsa,
            "_PATTERN_CHILD_SRC",
            "_PATTERN_TIMEOUT_SECS",
            lambda pattern: jsa._bounded_pattern_search(pattern, "abc"),
            f"import os,sys\nsys.exit(0 if {_CLEAN} else 4)\n",
            True,
            False,
        ),
        id="schema-pattern",
    ),
    pytest.param(
        _Site(
            grep_lines,
            "_CHILD_SRC",
            "GREP_TIMEOUT_SECS",
            lambda pattern: grep_lines.grep_line_indexes(pattern, ["abc", "xyz"]),
            f"import os,sys\nsys.stdout.write('[0]' if {_CLEAN} else '[]')\n",
            ([0], ""),
            ([], ""),
        ),
        id="spawn-status-grep",
    ),
]


@pytest.mark.parametrize("site", _SITES)
@pytest.mark.parametrize("all_set", [True, False], ids=["every-name-set", "only-path-set"])
def test_the_spawn_skips_site_and_keeps_only_start_up_variables(
    monkeypatch: pytest.MonkeyPatch, site: _Site, all_set: bool
) -> None:
    asked: list[tuple[list[str], dict[str, Any]]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        asked.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout=b"[0]")

    # No child starts here, so a planted value finds and loads nothing.
    monkeypatch.setattr(site.module.subprocess, "run", fake_run)
    monkeypatch.setenv(_PARENT_ONLY, "inert-not-a-secret")
    monkeypatch.setenv("PATH", os.pathsep.join(["/kept/bin", "/kept/sbin"]))
    for name, value in _MAY_BE_UNSET.items():
        if all_set:
            if name not in os.environ:
                monkeypatch.setenv(name, value)
        elif name != "SYSTEMROOT":  # Windows needs its own, even for this short while
            monkeypatch.delenv(name, raising=False)

    assert site.ask("b") == site.matched

    [(argv, kwargs)] = asked
    assert argv == [sys.executable, "-I", "-S", "-c", getattr(site.module, site.source_name)]
    env = kwargs["env"]
    assert env == {name: os.environ[name] for name in _KEPT if name in os.environ}
    assert "PATH" in env
    if all_set:
        assert set(env) == set(_KEPT)
    else:
        assert set(env) <= {"PATH", "SYSTEMROOT"}


@pytest.mark.xdist_group("bounded_regex_real_child")
@pytest.mark.parametrize("site", _SITES)
def test_the_real_child_still_answers_and_starts_with_no_site_and_no_parent_variable(
    monkeypatch: pytest.MonkeyPatch, site: _Site
) -> None:
    monkeypatch.setenv(_PARENT_ONLY, "inert-not-a-secret")
    # The product's own bound is each child's deadline: half this test's timeout, so a
    # slow start on a loaded runner is not read as a child that did not answer.
    monkeypatch.setattr(site.module, site.timeout_name, default_timeout())

    assert site.ask("b") == site.matched
    assert site.ask("q") == site.missed

    monkeypatch.setattr(site.module, site.source_name, site.probe)
    answer = site.ask("b")
    assert answer != site.missed, "the child imported site or held the parent's variable"
    assert answer == site.matched
