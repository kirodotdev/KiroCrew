"""A guard that finds something unlisted prints the row to add and its file.

Each test plants one unlisted thing, takes the row out of what the guard prints, pastes it
where the guard says and runs the guard again. A row whose reason is a person's to write
stays red until it is written: pasting is not reviewing. No guard's verdict changes.
"""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
MAIN_MODULE = "kiro_crew.edition_locks"

PLANTED = """
from kiro_crew.edition_locks import runtime_fabric_on


def f(a):
    if runtime_fabric_on():
        return None
    return a + 1
"""


def _script(name: str) -> ModuleType:
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
        assert spec is not None and spec.loader is not None
        sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sys.modules[name])
    return sys.modules[name]


g = _script("rf_switch_guards")
rows = _script("rf_switch_guards_rows")
DATA = g.load_data()


def _printed(text: str, where: str) -> list[str]:
    """The lines *text* says to add to *where*."""
    lines = text.splitlines()
    at = next(i for i, line in enumerate(lines) if line.startswith("  add") and where in line)
    out = []
    for line in lines[at + 1 :]:
        if line.startswith("  ") and not line.startswith("    "):
            break
        out.append(line)
    return out


def _scan(seams: frozenset[tuple[str, str]]) -> list:
    return g.scan_switch_reads("src/kiro_crew/planted.py", PLANTED, seams, lambda module: False)


def test_the_printed_seam_pasted_clears_guard_1() -> None:
    (red,) = _scan(frozenset())

    (entry,) = _printed(str(red), "test/runtime_fabric_guard_data.py, SWITCH_SEAMS")
    assert _scan(frozenset(ast.literal_eval(f"[{entry}]"))) == []


def test_a_long_seam_is_printed_the_way_black_splits_it() -> None:
    entry = rows.seam("kiro_crew." + "m" * 60, "C." + "f" * 40)

    assert max(map(len, entry.splitlines())) <= 100
    assert ast.literal_eval(f"[{entry}]") == [("kiro_crew." + "m" * 60, "C." + "f" * 40)]


def _need_main_base() -> None:
    if g._gm._commit(REPO, DATA.MAIN_BASE) is None:
        pytest.skip(f"MAIN_BASE {DATA.MAIN_BASE} is not in this clone")
    if (why := g._gm.files_missing(REPO, DATA.MAIN_BASE)) is not None:
        pytest.skip(why)


def _g4(key: tuple[str, str], held: dict, root: Path = REPO) -> list:
    return g.check_projection({key}, held, DATA, root, DATA.MAIN_BASE)


def _paste(tmp_path: Path, line: str) -> dict:
    path = tmp_path / "rows.tsv"
    path.write_text("\t".join(g.ROW_FIELDS) + "\n" + line + "\n", encoding="utf-8")
    return g.read_rows(path)


def test_the_printed_guard_4_row_pasted_clears_a_seam_that_is_mains(tmp_path: Path) -> None:
    """The planted case is a real seam whose row is taken away: the printed line is, byte
    for byte, the one the table holds, and the guard is green with it."""
    _need_main_base()
    key, held = next(
        (k, r)
        for k, r in sorted(g.read_rows().items())
        if r.kind == "main" and r.lane != "?" and r.main_at == f"{r.module}:{r.function}"
    )
    (red,) = _g4(key, {})
    assert red.rule == "G4-unpinned"

    (line,) = _printed(str(red), "test/runtime_fabric_guard4_rows.tsv")
    pasted = _paste(tmp_path, line)
    assert pasted == {key: held}
    assert _g4(key, pasted) == []


def test_a_printed_shaped_row_asks_for_its_reason_and_is_green_with_one(tmp_path: Path) -> None:
    _need_main_base()
    module = tmp_path / "src" / "kiro_crew" / "planted.py"
    module.parent.mkdir(parents=True)
    module.write_text(PLANTED.replace("def f(", "def planted_seam_of_no_main("), encoding="utf-8")
    key = ("kiro_crew.planted", "planted_seam_of_no_main")
    (red,) = _g4(key, {}, tmp_path)

    (line,) = _printed(str(red), "test/runtime_fabric_guard4_rows.tsv")
    assert "then write the reason in place of TODO" in str(red)
    pasted = _paste(tmp_path, line)
    assert [f.rule for f in _g4(key, pasted, tmp_path)] == ["G4-no-reason"]
    pasted[key].reason = "read against main: our own function"
    assert _g4(key, pasted, tmp_path) == []


def test_an_edited_main_function_gets_the_ungated_row_it_lacks() -> None:
    _need_main_base()
    key, held = next(
        (k, r) for k, r in sorted(g.read_rows().items()) if r.kind == "ungated" and r.lane != "?"
    )

    (line,) = _printed(g._rows.guard4_hint(g, DATA, *key, REPO, "ungated"), rows.GUARD4_FILE)
    held.reason = g.TODO_REASON
    assert line == "\t".join(getattr(held, field) for field in g.ROW_FIELDS)


def test_no_row_is_guessed_where_main_is_not_in_the_clone() -> None:
    data = SimpleNamespace(MAIN_BASE="0" * 12, FILE_LANE={})

    said = rows.guard4_hint(g, data, "kiro_crew.a", "f", REPO)
    assert "  add " not in said and "off-projection --paths src/kiro_crew/a.py" in said


def test_pin_twins_prints_the_row_of_a_function_no_row_lists() -> None:
    gt = _script("rf_switch_guards_twins")
    held, why = g._gm.main_in_tree(REPO, DATA.MAIN_BASE)
    if held is None:
        pytest.skip(why)
    with pytest.raises(RuntimeError, match="no row for") as main_side:
        gt.pin_twins(g, g._gm, REPO, DATA.MAIN_BASE, [f"{MAIN_MODULE}:reset_logged"], {})
    with pytest.raises(RuntimeError, match="no row for") as own_side:
        gt.pin_twins(
            g, g._gm, REPO, DATA.MAIN_BASE, [f"{MAIN_MODULE}:adopt_stored_runtime_fabric"], {}
        )

    (line,) = _printed(str(main_side.value), gt.MAIN_TABLE)
    fields = dict(zip(gt.MAIN_FIELDS, line.split("\t"), strict=True))
    row = gt.TwinRow(fields["main"], fields["main_digest"], (), fields["reconciled"])
    how = gt.shape(g._gm, REPO, DATA.MAIN_BASE)
    assert gt.judge(g, g._gm, REPO, row, how, frozenset()).ok
    (line,) = _printed(str(own_side.value), gt.OWN_TABLE)
    source, digest, _twins = line.split("\t")
    own = gt.TwinRow(source, digest, (), own=True)
    assert gt.judge(g, g._gm, REPO, own, how, frozenset()).ok


def test_a_module_loaded_off_prints_its_allowlist_entry_and_exception_row() -> None:
    (red,) = g.judge_off_start({"kiro_crew.extra"}, lambda module: False, set())

    (entry,) = _printed(str(red), "OFF_BOOT_EXCEPTIONS")
    allowed = frozenset(ast.literal_eval("{" + entry + "}"))
    assert g.judge_off_start({"kiro_crew.extra"}, lambda module: False, set(), allowed) == []
    _next_exception_row(str(red))


def _next_exception_row(text: str) -> None:
    table = (REPO / rows.EXCEPTIONS_FILE).read_text(encoding="utf-8").splitlines()
    (line,) = _printed(text, rows.EXCEPTIONS_FILE)
    assert line.split("\t")[0] == str(len(table)) and len(line.split("\t")) == 4


def test_a_setting_served_off_prints_its_entry_and_exception_row() -> None:
    gs = _script("rf_switch_guards_settings")
    lines = gs.judge_off_settings({"a.b", "a.new"}, {"a.b"}, frozenset())

    said = rows.off_settings_hint(REPO, lines)
    (entry,) = _printed(said, "OFF_SETTINGS_EXTRA")
    extra = frozenset(ast.literal_eval(f"[{entry}]"))
    assert gs.judge_off_settings({"a.b", "a.new"}, {"a.b"}, extra) == []
    _next_exception_row(said)
    # A path main serves and we do not is a defect: no row clears it.
    assert rows.off_settings_hint(REPO, gs.judge_off_settings(set(), {"a.b"}, frozenset())) == ""


def test_a_red_with_the_switch_on_prints_its_ledger_line(tmp_path: Path) -> None:
    lane = _script("ci_runtime_fabric_on_lane")
    red, held = "test/test_a.py::test_x[1]", "test/test_denied_commands_security.py::test_y"
    empty: dict = dict.fromkeys(("stale", "absent", "probe_errors", "not_run", "skip_runs"), [])
    verdict = lane.Verdict(
        unexplained=[red],
        never_ledger=[held],
        reds=2,
        ledgered=0,
        ran=2,
        errored=0,
        skipped=0,
        **empty,
    )

    text = lane.render(verdict)
    line = _printed(text, rows.LEDGER_FILE)[0]
    path = tmp_path / "ledger.tsv"
    path.write_text("\t".join(lane.LEDGER_HEADER) + "\n" + line + "\n", encoding="utf-8")
    (pasted,) = lane.load_ledger(path)
    assert pasted.test_id == red and pasted.cls in lane.CLASSES
    # The row is a person's choice, so the pasted line is red until one is named.
    assert pasted.row not in {row[0] for row in lane.load_rows()}
    assert f"{held}\t" not in text


def test_a_new_guard_3_id_prints_its_row_and_a_known_or_uncollected_one_none() -> None:
    new = [
        "test/test_a.py::test_x",
        "test/test_b.py",
        "test/test_c.py::e [COPY-NAME, failure text differs: 'KeyError']",
    ]

    (line,) = _printed(rows.guard3_hint(new), rows.GUARD3_FILE)
    assert line.split("\t")[0] == new[0] and len(line.split("\t")) == 4
    assert rows.guard3_hint(new[1:]) == ""
