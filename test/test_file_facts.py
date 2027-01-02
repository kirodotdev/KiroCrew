"""``file_facts.per_text``: what is kept, when it is computed again, and what is refused."""

from __future__ import annotations

import builtins
import functools
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from types import ModuleType

import file_facts
import pytest

LIMIT = 3
HERE = Path(__file__)


@file_facts.per_text
def long_words(text: str, least: int = 0) -> list[str]:
    was_called(text)  # type: ignore[name-defined]  # noqa: F821
    return [word for word in text.split() if len(word) > max(LIMIT, least)]


COMMON = {"words": ["three"]}


@file_facts.per_text
def seldom(text: str) -> list[str]:
    return [word for word in text.split() if word not in COMMON["words"]]


@pytest.fixture(autouse=True)
def calls(_floor_monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The texts `long_words` was really called for. A global of this module would be part
    of its key, a builtin is not."""
    texts: list[str] = []
    _floor_monkeypatch.setattr(builtins, "was_called", texts.append, raising=False)
    _floor_monkeypatch.delenv("KIROCREW_FILE_FACTS", raising=False)
    _floor_monkeypatch.setattr(file_facts, "_answers", {})
    return texts


@pytest.fixture
def kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "facts"
    monkeypatch.setenv("KIROCREW_FILE_FACTS", str(directory))
    return directory


def test_a_text_is_answered_once(calls: list[str]) -> None:
    assert long_words("one three") == ["three"]
    assert long_words("one three") == ["three"]
    assert long_words("seven") == ["seven"]
    assert calls == ["one three", "seven"]


def test_other_arguments_get_their_own_answer() -> None:
    assert long_words("three eleven", 5) == ["eleven"]
    assert long_words("three eleven", 4) == ["three", "eleven"]


def test_a_caller_cannot_change_what_is_kept() -> None:
    long_words("three").append("more")
    assert long_words("three") == ["three"]


def test_answers_outlive_the_process_only_in_the_named_directory(
    kept: Path, calls: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    long_words("three")
    long_words("three \ud83d")
    file_facts.save()
    assert [path.suffix for path in kept.iterdir()] == [".json"]
    assert long_words("three") == ["three"]
    assert calls == ["three", "three \ud83d"]

    monkeypatch.delenv("KIROCREW_FILE_FACTS")
    file_facts.save()
    assert long_words("three") == ["three"]
    assert calls[2:] == ["three"]


def test_two_runs_add_to_the_same_answers(kept: Path, calls: list[str]) -> None:
    long_words("three")
    first = dict(file_facts._answers)
    file_facts._answers.clear()
    long_words("seven")
    file_facts.save()
    for answers in first.values():
        answers.save()
    calls.clear()
    assert (long_words("three"), long_words("seven"), calls) == (["three"], ["seven"], [])


def test_two_runs_that_save_at_once_lose_no_answer(
    kept: Path, calls: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each reads what is kept before the other has written."""
    long_words("three")
    [first] = file_facts._answers.values()
    file_facts._answers.clear()
    long_words("seven")
    [second] = file_facts._answers.values()
    read = second._stored

    def read_then_wait() -> tuple[dict[str, object], list[Path]]:
        found = read()
        first.save()
        return found

    monkeypatch.setattr(second, "_stored", read_then_wait)
    file_facts.save()
    assert len(list(kept.iterdir())) == 2
    calls.clear()
    assert (long_words("three"), long_words("seven"), calls) == (["three"], ["seven"], [])
    long_words("eleven")
    file_facts.save()
    assert len(list(kept.iterdir())) == 1
    calls.clear()
    assert [long_words(word) for word in ("three", "seven", "eleven")] and calls == []


@pytest.mark.parametrize("damage", ["", "{", '{"[": "KEY"}', "[]", '{"[]": "KEY", "[": "KEY"}'])
def test_a_damaged_file_is_no_answer(kept: Path, calls: list[str], damage: str) -> None:
    """Not even the part of it that can be read."""
    long_words("three")
    file_facts.save()
    [file] = kept.iterdir()
    [key] = json.loads(file.read_text()).values()
    file.write_text(damage.replace("KEY", key))
    assert long_words("three") == ["three"]
    assert calls == ["three", "three"]


def test_a_replaced_global_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    assert long_words("three eleven") == ["three", "eleven"]
    with monkeypatch.context() as other:
        other.setattr(sys.modules[__name__], "LIMIT", 5)
        assert long_words("three eleven") == ["eleven"]
    assert long_words("three eleven") == ["three", "eleven"]


def test_a_global_changed_in_place_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    """It is the same object throughout, and so are the lists in it."""
    assert seldom("three eleven") == ["eleven"]
    with monkeypatch.context() as other:
        other.setitem(COMMON, "words", ["eleven"])
        assert seldom("three eleven") == ["three"]
    assert seldom("three eleven") == ["eleven"]
    COMMON["words"].append("eleven")
    try:
        assert seldom("three eleven") == []
    finally:
        COMMON["words"].pop()
    assert seldom("three eleven") == ["eleven"]


def test_answers_of_older_code_are_removed_after_a_while(kept: Path) -> None:
    long_words("three")
    file_facts.save()
    [file] = kept.iterdir()
    key = file.name.partition("-")[2].partition(".")[0]
    old, recent = (kept / file.name.replace(key, f"older{n}") for n in (1, 2))
    other = kept / "another-1.json"
    for path in (old, recent, other):
        path.write_text("{}")
    long_ago = time.time() - file_facts.KEPT_SECONDS - 60
    os.utime(old, (long_ago, long_ago))
    os.utime(other, (long_ago, long_ago))
    long_words("seven")
    file_facts.save()
    left = {path.name for path in kept.iterdir()}
    assert left >= {recent.name, other.name} and len(left) == 3
    assert not {old.name, file.name} & left


def test_a_file_another_process_reads_is_removed_by_a_later_run(
    kept: Path, calls: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows refuses to remove it meanwhile."""
    long_words("three")
    file_facts.save()

    def refuse(path: Path, *_: object) -> None:
        raise PermissionError(13, "in use", str(path))

    with monkeypatch.context() as windows:
        windows.setattr(Path, "unlink", refuse)
        long_words("seven")
        file_facts.save()
    assert len(list(kept.iterdir())) == 2
    calls.clear()
    assert (long_words("three"), long_words("seven"), calls) == (["three"], ["seven"], [])
    long_words("eleven")
    file_facts.save()
    assert len(list(kept.iterdir())) == 1


def test_a_file_another_process_removes_first_is_no_error(
    kept: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two runs save at once: what one of them has listed, the other has removed."""
    long_words("three")
    file_facts.save()
    [file] = kept.iterdir()
    gone = kept / file.name.replace(".json", "1.json")
    listed = Path.glob
    monkeypatch.setattr(Path, "glob", lambda self, pattern: [gone, *listed(self, pattern)])
    long_words("seven")
    file_facts.save()
    assert len(list(listed(kept, "*"))) == 1


def test_a_disk_that_takes_no_answers_fails_no_run(
    kept: Path,
    calls: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    real = Path.write_text

    def fill_up(path: Path, text: str, *rest: str) -> None:
        real(path, text[:3], *rest)
        raise OSError(28, "No space left on device", str(path))

    long_words("three")
    with monkeypatch.context() as full:
        full.setattr(Path, "write_text", fill_up)
        file_facts.save()
    told = capsys.readouterr().err
    assert "long_words are not kept: " in told and "No space left on device" in told
    assert list(kept.iterdir()) == []
    assert long_words("three") == ["three"] and calls == ["three", "three"]


# -- what counts as the code ------------------------------------------------------------

GUARD = """
import re
import file_facts
import {helper}

WORD = re.compile("[a-z]+")

class Reader:
    size = 2

    def read(self, text):
        return [w for w in WORD.findall(text) if len(w) > self.size]

@file_facts.per_text
def words(text):
    return {helper}.picked(Reader().read(text))
"""
HELPER = """
SKIPPED = {"the"}

def kept(words):
    return [w for w in words if w not in SKIPPED]

def kept_if_any(words):
    return [w for w in words if w and w not in SKIPPED]

class First:
    spare = ()

class OtherFirst:
    spare = ()

class Last:
    pass

class Picker(First, Last):
    def pick(self, words):
        return [*kept(words), *First.spare, *OtherFirst.spare]

class OtherPicker:
    def pick(self, words):
        return kept(words)

def picked(words, first=SKIPPED, last=()):
    return Picker().pick(words)
"""


def _load(name: str, file: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, file)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Load a guard and its helper from these texts; returns the key of the code."""
    monkeypatch.setattr(file_facts, "OWN", (str(tmp_path) + os.sep,))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    guard, helper = "file_facts_case_guard", "file_facts_case_helper"

    def load(guard_text: str = GUARD, helper_text: str = HELPER, then=lambda guard: None) -> str:
        (tmp_path / "helper.py").write_text(helper_text)
        (tmp_path / "guard.py").write_text(guard_text.replace("{helper}", helper))
        _load(helper, tmp_path / "helper.py", monkeypatch)
        module = _load(guard, tmp_path / "guard.py", monkeypatch)
        then(module)
        file_facts._answers.clear()
        assert module.words("read the text") == ["read", "text"]
        [answers] = file_facts._answers.values()
        return answers.code.key

    return load


def test_the_same_code_has_the_same_key(key) -> None:
    assert key() == key()


@pytest.mark.parametrize(
    ("old", "new"),
    [("size = 2", "size = 2 + 0"), ("[a-z]+", "[a-z]{1,}"), ("WORD.findall", "WORD .findall")],
)
def test_a_changed_guard_starts_anew(key, old: str, new: str) -> None:
    assert key() != key(GUARD.replace(old, new))


def test_a_changed_helper_starts_anew(key) -> None:
    assert key() != key(helper_text=HELPER.replace('"the"', '"the", "a"'))


def test_a_value_that_is_computed_elsewhere_counts(key) -> None:
    def widen(guard: ModuleType) -> None:
        guard.WORD = file_facts.re.compile("[a-z]+", file_facts.re.ASCII)

    assert key() != key(then=widen)
    assert key() != key(then=lambda guard: setattr(guard.Reader, "size", 3))


@pytest.mark.parametrize(
    "swap",
    [
        # Each is code of the same file, so its text says nothing of it.
        lambda helper: setattr(helper, "kept", helper.kept_if_any),
        lambda helper: setattr(helper, "Picker", helper.OtherPicker),
        lambda helper: setattr(helper.Picker, "__bases__", (helper.OtherFirst, helper.Last)),
        lambda helper: setattr(helper.picked, "__defaults__", ({"a"}, ())),
        lambda helper: setattr(helper.picked, "__defaults__", (helper.SKIPPED, ("a",))),
    ],
    ids=["function", "class", "first base", "first default", "last default"],
)
def test_another_one_in_its_place_starts_anew(key, swap) -> None:
    assert key() != key(then=lambda guard: swap(sys.modules["file_facts_case_helper"]))


def test_a_callable_without_a_name_counts_by_what_it_wraps(key) -> None:
    def wrapping(name: str):
        def put(_guard: ModuleType) -> None:
            helper = sys.modules["file_facts_case_helper"]
            wrapper = functools.partial(getattr(helper, name))
            wrapper.__wrapped__ = getattr(helper, name)
            helper.kept = wrapper

        return put

    assert key(then=wrapping("kept")) != key(then=wrapping("kept_if_any"))


def test_a_replaced_attribute_of_a_class_is_noticed(
    key, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key()
    guard = sys.modules["file_facts_case_guard"]
    with monkeypatch.context() as other:
        other.setattr(guard.Reader, "size", 4)
        assert guard.words("read the letters") == ["letters"]
    assert guard.words("read the letters") == ["read", "letters"]


@file_facts.per_text
def _reads_a_path(text: str) -> bool:
    return HERE.exists()


@file_facts.per_text
def _asks_the_product(text: str) -> str:
    return product.is_model_id(text)  # type: ignore[name-defined]  # noqa: F821


@file_facts.per_text
def _answers_a_frozen_set(text: str) -> frozenset[str]:
    return frozenset({text})


def test_what_cannot_be_part_of_the_key_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(file_facts.NotPlain, match="_reads_a_path cannot be per_text.*HERE"):
        _reads_a_path("x")
    with pytest.raises(file_facts.NotPlain, match="not plain data"):
        _answers_a_frozen_set("x")
    with pytest.raises(file_facts.NotPlain, match="not plain data"):
        long_words("x", object())  # type: ignore[arg-type]

    import kiro_crew.decision_model_id

    monkeypatch.setattr(
        sys.modules[__name__], "product", kiro_crew.decision_model_id, raising=False
    )
    with pytest.raises(file_facts.NotPlain, match="product"):
        _asks_the_product("x")


def test_the_test_files_that_keep_answers_are_found(tmp_path: Path) -> None:
    for name, text in {
        "test_direct.py": "import file_facts\n",
        "deep/test_helped.py": "from source_scan import (\n    words,\n)\n",
        "deep/source_scan.py": "def words():\n    from more_scan import words\n",
        "more_scan.py": "import os, file_facts\n",
        "test_other.py": "# import file_facts\nimport more\n",
    }.items():
        path = tmp_path / "test" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    found = file_facts.test_files(tmp_path / "test")
    assert found == ["test/deep/test_helped.py", "test/test_direct.py"]
    assert "test/test_file_facts.py" in file_facts.test_files()
