"""A lazy owner of a mirrored facade: declared at install, imported on first use.

``kiro_crew._facade_mirror.install`` takes *lazy*, owner -> every name it binds, for an
owner only a few commands need. The first half builds a small family in ``tmp_path`` and
pins the mechanism: the owner stays unloaded through the install, its names are indexed
with it as a holder, a read imports it, a write through the facade imports it before it
lands (so the owner's code sees the patch), ``mock.patch`` and ``monkeypatch`` undo
cleanly, and the refusals of ``install`` hold for a declaration that differs and for an
owner that is not declared lazy. The second half pins ``kiro_crew.cli``, whose
``cli_knowledge`` owner is lazy: ``import kiro_crew.cli`` in a fresh interpreter leaves it
and its history, session and memory imports unloaded, and a read or a patch through the
facade still reaches its own bindings.
"""

from __future__ import annotations

import itertools
import json
import subprocess
import sys
import textwrap
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from unittest import mock

import pytest

from kiro_crew import _facade_mirror
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.module_table import patched_sys_modules
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_EAGER = """
import json


def eager_dumps() -> str:
    return json.dumps(1)
"""

_LAZY = """
import json

LIMIT = 3


def lazy_reads() -> int:
    return LIMIT


def lazy_dumps() -> str:
    return json.dumps({{"n": LIMIT}})
"""

_FACADE = """
import importlib as _importlib
import json
import sys as _sys

from kiro_crew import _facade_mirror

_OWNERS = ("{pkg}.eager", "{pkg}.lazy_part")
_LAZY_OWNERS = {{"{pkg}.lazy_part": ("LIMIT", "json", "lazy_dumps", "lazy_reads")}}
_importlib.import_module("{pkg}.eager")
_EXPORTS: dict[str, str] = {{}}
_EXPORTS.update(
    _facade_mirror.install(_sys.modules[__name__], _OWNERS, lazy=_LAZY_OWNERS).served
)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
"""

_CASE_IDS = itertools.count()


@dataclass(frozen=True)
class LazyFamily:
    facade: ModuleType
    eager: ModuleType
    lazy_name: str

    @property
    def index(self) -> _facade_mirror.MirrorIndex:
        return vars(self.facade)[_facade_mirror.INDEX_ATTRIBUTE]

    def lazy(self) -> ModuleType | None:
        return sys.modules.get(self.lazy_name)


@pytest.fixture
def family(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LazyFamily]:
    pkg = f"lazy_mirror_case_{next(_CASE_IDS)}"
    root = tmp_path / pkg
    root.mkdir()
    (root / "__init__.py").write_text("", encoding="utf-8")
    (root / "eager.py").write_text(_EAGER, encoding="utf-8")
    (root / "lazy_part.py").write_text(_LAZY.format(), encoding="utf-8")
    (root / "facade.py").write_text(_FACADE.format(pkg=pkg), encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    with patched_sys_modules():  # every module of the case leaves the table on exit
        facade = __import__(f"{pkg}.facade", fromlist=["_OWNERS"])
        yield LazyFamily(facade, sys.modules[f"{pkg}.eager"], f"{pkg}.lazy_part")


def test_the_install_leaves_a_lazy_owner_unloaded_and_indexes_its_names(
    family: LazyFamily,
) -> None:
    index = family.index
    assert family.lazy() is None
    assert index.lazy == frozenset({family.lazy_name})
    assert index.holders["json"] == (family.eager.__name__, family.lazy_name)
    assert index.exports["LIMIT"] == family.lazy_name
    assert {"LIMIT", "lazy_reads"} <= set(dir(family.facade))
    assert family.lazy() is None
    assert index.divergent() == ()


def test_a_read_imports_the_lazy_owner_and_returns_its_own_object(family: LazyFamily) -> None:
    reads = family.facade.lazy_reads
    lazy = family.lazy()
    assert lazy is not None
    assert reads is lazy.lazy_reads
    assert family.facade.LIMIT == 3
    assert family.index.divergent() == ()


def test_a_write_of_a_shared_name_imports_the_lazy_owner_before_it_lands(
    family: LazyFamily,
) -> None:
    fake = mock.Mock(dumps=mock.Mock(return_value="fake"))
    with mock.patch.object(family.facade, "json", fake):
        lazy = family.lazy()
        assert lazy is not None
        assert lazy.lazy_dumps() == "fake"
        assert family.eager.eager_dumps() == "fake"
    assert lazy.json is json and family.eager.json is json and family.facade.json is json
    assert family.index.divergent() == ()


def test_a_string_patch_of_an_exported_name_reaches_the_owner_and_undoes(
    family: LazyFamily,
) -> None:
    with mock.patch(f"{family.facade.__name__}.LIMIT", 9):
        lazy = family.lazy()
        assert lazy is not None and lazy.lazy_reads() == 9
    assert lazy.lazy_reads() == 3
    assert "LIMIT" not in vars(family.facade)
    assert family.index.divergent() == ()


def test_a_monkeypatch_of_an_exported_name_reaches_the_owner_and_undoes(
    family: LazyFamily,
) -> None:
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(family.facade, "LIMIT", 7)
        lazy = family.lazy()
        assert lazy is not None and lazy.lazy_reads() == 7
    assert lazy.lazy_reads() == 3
    assert "LIMIT" not in vars(family.facade)


def test_install_refuses_a_declaration_that_differs_from_the_loaded_owner(
    family: LazyFamily,
) -> None:
    family.facade.LIMIT  # imports the lazy owner
    blank = ModuleType("lazy_mirror_blank_facade")
    with pytest.raises(RuntimeError, match="lazy owner .* binds"):
        _facade_mirror.install(blank, (family.lazy_name,), lazy={family.lazy_name: ("LIMIT",)})
    assert _facade_mirror.INDEX_ATTRIBUTE not in vars(blank)


def test_install_refuses_a_lazy_owner_it_is_not_given() -> None:
    blank = ModuleType("lazy_mirror_blank_facade")
    with pytest.raises(ValueError, match="not among its owners"):
        _facade_mirror.install(blank, ("json",), lazy={"lazy_mirror_absent": ()})


def test_install_still_refuses_an_unloaded_owner_that_is_not_lazy() -> None:
    blank = ModuleType("lazy_mirror_blank_facade")
    with pytest.raises(RuntimeError, match="import every owner"):
        _facade_mirror.install(blank, ("lazy_mirror_absent",), lazy={})


# kiro_crew.cli and its lazy cli_knowledge owner


#: Modules only ``knowledge`` and ``consolidate`` need: none loads with ``kiro_crew.cli``.
_KNOWLEDGE_ONLY = ("kiro_crew.cli_knowledge", "kiro_crew.history", "kiro_crew.session")

_FRESH_CLI_PROBE = textwrap.dedent(f"""
    import json, sys
    from unittest import mock
    import kiro_crew.cli as cli
    report = {{"after_import": [m for m in {_KNOWLEDGE_ONLY!r} if m in sys.modules]}}
    with mock.patch("kiro_crew.cli.KiroCrewConfig") as fake:
        owner = sys.modules.get("kiro_crew.cli_knowledge")
        report["patch_reached_owner"] = owner is not None and owner.KiroCrewConfig is fake
    import kiro_crew.config
    report["patch_undone"] = owner.KiroCrewConfig is kiro_crew.config.KiroCrewConfig
    report["read_is_owner_object"] = cli._consolidate_cmd is owner._consolidate_cmd
    import kiro_crew.session
    report["session_manager"] = cli.SessionManager is kiro_crew.session.SessionManager
    print(json.dumps(report))
    """)


def test_a_fresh_cli_import_leaves_the_knowledge_owner_unloaded(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", _FRESH_CLI_PROBE],
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        cwd=tmp_path,
        **UTF8_TEXT,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert report == {
        "after_import": [],
        "patch_reached_owner": True,
        "patch_undone": True,
        "read_is_owner_object": True,
        "session_manager": True,
    }


def test_the_cli_declaration_names_every_binding_of_the_knowledge_owner() -> None:
    from kiro_crew import cli, cli_knowledge

    bound = {
        name
        for name, value in vars(cli_knowledge).items()
        if _facade_mirror._indexable(name, value)
    }
    assert set(cli._LAZY_OWNERS["kiro_crew.cli_knowledge"]) == bound
