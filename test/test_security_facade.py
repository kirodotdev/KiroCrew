"""Guards for the ``kiro_crew.security`` facade.

The security controls are split by responsibility across submodules of the
``security`` package while ``kiro_crew.security`` stays the only import path.
Roughly forty modules import from it, the platform layer registers a seam site
on it by dotted name, and tests reach private helpers as attributes of it and
patch them by dotted string. "The split changed nothing for a caller" is
therefore a claim about two properties, and this module is what makes it a
tested claim rather than a remembered one:

* every name in the frozen manifest resolves on the facade, answering with the
  SAME object the submodule that owns it holds; and
* an attribute written on the facade reaches that owning submodule, because code
  inside the submodule resolves the name through its own globals and would
  otherwise keep running the unpatched object -- a patch that passes while
  testing nothing.

The failure both guards exist to catch is silent. A missing re-export surfaces
as an unrelated test's ``AttributeError`` several commits after the move that
dropped it, and an unmirrored patch surfaces as a test that stops exercising
what its name says.

The storage rule behind the first property -- that the value lives in the owner's
namespace and nowhere else, and that the owner is looked up in ``sys.modules``
rather than remembered -- is held in ``test_security_single_storage.py``.
"""

from __future__ import annotations

import ast
import importlib
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

import kiro_crew.security as facade
from kiro_crew.security import _exports
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _is_type_checking(test: ast.expr) -> bool:
    """True for both spellings of the guard: ``TYPE_CHECKING`` and ``typing.TYPE_CHECKING``."""
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _owner(name: str) -> ModuleType:
    return importlib.import_module(f"kiro_crew.security.{facade._EXPORTS[name]}")


class TestExportManifest:
    def test_the_manifest_is_not_empty(self) -> None:
        """A truncated manifest makes every assertion below vacuously true."""
        assert len(_exports.EXPORTED_NAMES) > 400

    def test_the_manifest_has_no_duplicate_or_dunder_entries(self) -> None:
        names = _exports.EXPORTED_NAMES
        assert len(set(names)) == len(names)
        assert [n for n in names if n.startswith("__") and n.endswith("__")] == []

    def test_every_manifest_name_resolves_on_the_facade(self) -> None:
        missing = [name for name in _exports.EXPORTED_NAMES if not hasattr(facade, name)]
        assert missing == [], (
            "these names left the facade, so every caller and patch site reaching "
            f"them by attribute is broken: {missing}"
        )

    def test_a_facade_name_is_the_owning_submodules_object(self) -> None:
        """Re-export by resolution, not by copy.

        A submodule's own callers resolve the name through its globals, so a
        facade answering with a DIFFERENT object of the same name means two live
        versions of one control.
        """
        divergent = [
            name
            for name in facade._EXPORTS
            if getattr(facade, name) is not getattr(_owner(name), name)
        ]
        assert divergent == [], divergent

    def test_every_owned_name_is_in_the_manifest(self) -> None:
        """A submodule cannot introduce a name the manifest does not record."""
        unrecorded = sorted(set(facade._EXPORTS) - set(_exports.EXPORTED_NAMES))
        assert unrecorded == [], (
            "a submodule owns these re-exported names but the frozen manifest does "
            f"not list them: {unrecorded}"
        )

    def test_owners_are_submodules_of_this_package(self) -> None:
        for name in facade._EXPORTS:
            owner = _owner(name)
            assert isinstance(owner, ModuleType), name
            assert owner.__name__.startswith("kiro_crew.security."), name

    def test_the_type_checking_block_names_every_owned_name(self) -> None:
        """The third copy of the name list has to agree with the owner table.

        Resolving re-exports through ``__getattr__`` makes them invisible to a type
        checker and to an IDE, so the facade restates them in an ``if TYPE_CHECKING:``
        block. That block never executes, which is exactly why nothing at runtime can
        notice it drifting: a name added to the owner table and forgotten here still
        resolves for every caller, and the only symptom is that static analysis
        silently stops knowing the name. It is read from the source, because the
        statement it has to agree with is a statement no import performs.

        Extra names in the block are allowed -- it also carries the typing-only imports
        the annotations in this module need, which no submodule of the package owns.
        """
        source = Path(facade.__file__).read_text(encoding="utf-8")
        annotated: dict[str, str] = {}
        for node in ast.parse(source).body:
            if not (isinstance(node, ast.If) and _is_type_checking(node.test)):
                continue
            for statement in node.body:
                if isinstance(statement, ast.ImportFrom) and statement.module:
                    owner = statement.module.rsplit(".", 1)[-1]
                    for alias in statement.names:
                        annotated[alias.name] = owner

        assert len(annotated) > 400, (
            "the TYPE_CHECKING block parsed to almost nothing, so the comparison "
            f"below would pass against an empty set: found {sorted(annotated)}"
        )

        unannotated = sorted(set(facade._EXPORTS) - set(annotated))
        assert unannotated == [], (
            "the owner table re-exports these names but the TYPE_CHECKING block does "
            f"not restate them, so a type checker cannot see them: {unannotated}"
        )

        misattributed = {
            name: (facade._EXPORTS[name], annotated[name])
            for name in facade._EXPORTS
            if annotated[name] != facade._EXPORTS[name]
        }
        assert misattributed == {}, (
            "the TYPE_CHECKING block imports these names from a module other than the "
            f"one the owner table resolves them through -- {{name: (table, block)}}: "
            f"{misattributed}"
        )


class TestPatchMirroring:
    """A write on the facade has to land in the namespace the owner reads."""

    def test_the_facade_is_the_re_export_module_type(self) -> None:
        assert type(facade).__name__ == "_ReExportModule"

    @staticmethod
    def _one_owned_name() -> tuple[str, ModuleType]:
        if not facade._EXPORTS:
            pytest.skip("no name has moved out of the facade yet")
        name = sorted(facade._EXPORTS)[0]
        return name, _owner(name)

    def test_setattr_reaches_the_owning_submodule(self) -> None:
        name, owner = self._one_owned_name()
        original = getattr(owner, name)
        sentinel = object()
        setattr(facade, name, sentinel)
        try:
            assert getattr(owner, name) is sentinel
            assert getattr(facade, name) is sentinel
        finally:
            setattr(facade, name, original)
        assert getattr(owner, name) is original

    def test_delattr_reaches_the_owning_submodule(self) -> None:
        name, owner = self._one_owned_name()
        original = getattr(owner, name)
        try:
            delattr(facade, name)
            assert not hasattr(owner, name)
            assert not hasattr(facade, name)
        finally:
            setattr(facade, name, original)
        assert getattr(owner, name) is original
        assert getattr(facade, name) is original

    def test_a_name_no_submodule_owns_is_set_on_the_facade_only(self) -> None:
        """The forwarding is not a broadcast: an unowned name stays local."""
        unowned = "_facade_probe_name_not_owned_by_any_submodule"
        assert unowned not in facade._EXPORTS
        setattr(facade, unowned, 1)
        try:
            assert getattr(facade, unowned) == 1
            for module in sorted(set(facade._EXPORTS.values())):
                submodule = importlib.import_module(f"kiro_crew.security.{module}")
                assert not hasattr(submodule, unowned)
        finally:
            delattr(facade, unowned)


#: Runs in a fresh interpreter, where no gate submodule has loaded yet: eight threads
#: read ``security.argv_floor`` and run a gate that needs it, all at once.
_FIRST_USE_PROBE = """
import json, sys, threading
import kiro_crew.security as security

before = "kiro_crew.security.argv_floor" in sys.modules
start = threading.Barrier(8)
seen, reasons = [], []

def first_use():
    start.wait()
    seen.append(security.argv_floor)
    reasons.append(security.is_denied("git push origin main"))

threads = [threading.Thread(target=first_use) for _ in range(8)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
print(json.dumps({
    "before": before,
    "one_module": all(m is sys.modules["kiro_crew.security.argv_floor"] for m in seen),
    "count": len(seen),
    "denied": [bool(r) for r in reasons],
    "bound": "argv_floor" in vars(security),
}))
"""

#: The same fresh interpreter, with the submodule made unimportable before its first use.
_UNIMPORTABLE_PROBE = """
import json, sys
import kiro_crew.security as security

sys.modules["kiro_crew.security.argv_floor"] = None  # the import system raises on this
outcome = {}
for label, read in (
    ("attribute", lambda: security.argv_floor),
    ("defaulted", lambda: getattr(security, "argv_floor", None)),
    ("gate", lambda: security.is_denied("git push origin main")),
):
    try:
        outcome[label] = repr(read())
    except ImportError:
        outcome[label] = "ImportError"
print(json.dumps(outcome))
"""


def _run_fresh(code: str) -> dict:
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
        **UTF8_TEXT,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.mark.xdist_group(name="security_facade_cold_start")
class TestSubmodulesOnFirstUse:
    """A gate submodule is imported on its first read, and the read never fails open."""

    def test_every_submodule_on_first_use_is_a_submodule_and_declared(self) -> None:
        for name in facade._ON_FIRST_USE:
            module = getattr(facade, name)
            assert module is sys.modules[f"kiro_crew.security.{name}"], name
            assert name in facade.__all__ and name in dir(facade), name

    def test_a_name_on_first_use_is_not_also_a_re_export(self) -> None:
        assert sorted(facade._ON_FIRST_USE & set(facade._EXPORTS)) == []

    def test_concurrent_first_use_gets_one_module_and_a_denial(self) -> None:
        after = _run_fresh(_FIRST_USE_PROBE)
        assert after["before"] is False, "argv_floor loaded at import: the check is blind"
        assert after["one_module"] and after["count"] == 8
        assert after["denied"] == [True] * 8
        assert after["bound"], "the import system did not bind the submodule on the package"

    def test_an_unimportable_submodule_raises_and_the_gate_does_not_pass(self) -> None:
        """A gate whose owner cannot load raises; it never answers ``None`` (allowed)."""
        assert _run_fresh(_UNIMPORTABLE_PROBE) == {
            "attribute": "ImportError",
            "defaulted": "ImportError",
            "gate": "ImportError",
        }
