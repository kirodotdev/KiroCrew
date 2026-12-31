"""``kiro_crew.cli`` loads the chat, doctor and setup command modules on first use.

``cli.py`` serves ``_run_chat`` (``cli_chat``), ``_doctor`` (``cli_doctor``) and ``_setup``,
``_manifest`` and ``_fix_shell_profiles`` (``cli_setup``) through its module-level
``__getattr__``. A fresh ``import kiro_crew.cli`` lists all five in ``dir()`` and loads none
of the three modules; a read of one name loads its own module alone and returns that
module's object; an unknown name and a name the mirror serves answer as before. In this
process, a patch set through ``kiro_crew.cli`` is what a read returns, stays on
``kiro_crew.cli`` (no owner of the mirror gains the name) and is undone to the function.
``test_cli_lazy_imports.py`` ratchets the import itself, and ``test_cli_main_entry.py``
and ``test_cli_split_dispatch.py`` pin that the dispatch runs a patched function.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest import mock

import pytest

from kiro_crew import cli
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: One worker for the file, so the module-scoped fresh-interpreter child starts once per
#: run rather than once per xdist worker.
pytestmark = pytest.mark.xdist_group(name="cli_lazy_command_modules_child")

#: Each command function ``kiro_crew.cli`` serves -> the module that defines it.
_COMMANDS = {
    "_run_chat": "kiro_crew.cli_chat",
    "_doctor": "kiro_crew.cli_doctor",
    "_setup": "kiro_crew.cli_setup",
    "_manifest": "kiro_crew.cli_setup",
    "_fix_shell_profiles": "kiro_crew.cli_setup",
}
_MODULES = ("kiro_crew.cli_chat", "kiro_crew.cli_doctor", "kiro_crew.cli_setup")

_FRESH_CLI_PROBE = textwrap.dedent(f"""
    import json, sys
    import kiro_crew.cli as cli
    modules = {_MODULES!r}
    report = {{"file": cli.__file__}}
    report["listed"] = sorted(set(dir(cli)) & set({sorted(_COMMANDS)!r}))
    report["loaded_after_dir"] = [m for m in modules if m in sys.modules]
    cli._doctor
    report["loaded_after_doctor"] = [m for m in modules if m in sys.modules]
    report["same_object"] = sorted(
        name for name, module in {_COMMANDS!r}.items()
        if getattr(cli, name) is getattr(sys.modules[module], name)
    )
    try:
        cli._no_such_command
    except AttributeError as exc:
        report["unknown"] = str(exc)
    report["mirror_read"] = cli._knowledge is sys.modules["kiro_crew.cli_knowledge"]._knowledge
    print(json.dumps(report))
    """)


@pytest.fixture(scope="module")
def fresh_cli(tmp_path_factory: pytest.TempPathFactory) -> dict[str, object]:
    """One fresh interpreter's report on ``kiro_crew.cli``, imported from the tree under test.

    ``PYTHONPATH`` names the folder holding the ``kiro_crew`` this process imported: the
    child's ``sys.modules`` starts empty, and it reads this tree, not an installed copy.
    """
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", _FRESH_CLI_PROBE],
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        cwd=tmp_path_factory.mktemp("fresh-cli"),
        env={**os.environ, "PYTHONPATH": str(Path(cli.__file__).resolve().parents[1])},
        **UTF8_TEXT,
    )
    assert result.returncode == 0, result.stderr
    report: dict[str, object] = json.loads(result.stdout.strip().splitlines()[-1])
    return report


def _owners_binding(name: str) -> list[str]:
    """The loaded owners of the ``kiro_crew.cli`` mirror whose namespace binds *name*."""
    return [o for o in cli._OWNERS if o in sys.modules and name in vars(sys.modules[o])]


def test_the_child_imports_the_tree_under_test(fresh_cli: dict[str, object]) -> None:
    assert Path(str(fresh_cli["file"])).resolve() == Path(cli.__file__).resolve()


def test_dir_lists_every_command_function_and_loads_none_of_their_modules(
    fresh_cli: dict[str, object],
) -> None:
    assert fresh_cli["listed"] == sorted(_COMMANDS)
    assert fresh_cli["loaded_after_dir"] == []


def test_a_read_of_doctor_loads_the_doctor_module_alone(fresh_cli: dict[str, object]) -> None:
    assert fresh_cli["loaded_after_doctor"] == ["kiro_crew.cli_doctor"]


def test_each_command_name_is_the_object_its_module_binds(fresh_cli: dict[str, object]) -> None:
    assert fresh_cli["same_object"] == sorted(_COMMANDS)


def test_an_unknown_name_and_a_mirrored_name_answer_as_before(
    fresh_cli: dict[str, object],
) -> None:
    assert fresh_cli["unknown"] == "module 'kiro_crew.cli' has no attribute '_no_such_command'"
    assert fresh_cli["mirror_read"] is True


def test_a_mock_patch_is_what_reads_return_and_its_exit_restores_the_function() -> None:
    doctor = importlib.import_module("kiro_crew.cli_doctor")._doctor
    fake = mock.MagicMock(name="doctor")
    with mock.patch("kiro_crew.cli._doctor", fake):
        assert cli._doctor is fake
        assert _owners_binding("_doctor") == []
    assert cli._doctor is doctor
    assert vars(cli)["_doctor"] is doctor
    assert _owners_binding("_doctor") == []


def test_a_monkeypatch_round_trip_stays_on_kiro_crew_cli() -> None:
    setup = importlib.import_module("kiro_crew.cli_setup")._setup
    fake = mock.MagicMock(name="setup")
    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(cli, "_setup", fake)
        assert cli._setup is fake
        assert _owners_binding("_setup") == []
    assert cli._setup is setup
    assert _owners_binding("_setup") == []
