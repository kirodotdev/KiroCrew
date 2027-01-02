"""The corpus pass's work budgets, pinned by count on synthetic files: the name
questions it asks each file, and which files it parses and when. The pass is in
``facade_mirror_corpus.py`` and its guards are in ``test_facade_mirror_guards.py``. This
module does not import the guards: importing them runs their facade discovery, and these
tests read only synthetic tables."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Mapping
from pathlib import Path

import facade_mirror_corpus as corpus
import facade_mirror_scan
import pytest
from facade_mirror_scan import PatchSite


def test_the_corpus_pass_asks_each_leaf_and_each_name_once_per_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A work budget, pinned by count: reading a file the way the corpus pass does asks
    the word index about each distinct leaf of its tables once, and asks about each name
    whose leaf some word of the file begins with once, however many tables ask (every
    family member, the spellings, the owners) and however many names share a leaf; a name
    of a leaf the file never writes costs one leaf check and no name check; and the
    router reads the file once. Each table asking every leaf and name again is what puts
    the pass over its timeout on a slow runner."""
    spellings = {f"pkg.facade{i}": f"pkg.facade{i}" for i in range(70)}
    spellings.update(
        {f"pkg.mod{j}.facade{i}": f"pkg.facade{i}" for i in range(70) for j in range(3)}
    )
    owners = {f"pkg.parts{i}.owner{i}": f"pkg.facade{i}" for i in range(70)}
    text = (
        "from unittest import mock\nfrom pkg import facade0, facade1\nimport pkg.facade2 as f2\n"
        "from pkg.parts0 import owner0\n"
        "def test_x(monkeypatch):\n"
        "    monkeypatch.setattr(facade0, 'a', 1)\n"
        "    f2.b = 2\n"
        "    vars(facade1)['c'] = 3\n"
        "    mock.patch.object(owner0, 'd', create=True)\n"
    )
    (tmp_path / "test_case.py").write_text(text, encoding="utf-8")
    leaves_asked: list[str] = []
    names_asked: list[str] = []
    routed: list[str] = []
    real_plain, real_router = facade_mirror_scan._plain_mentions, facade_mirror_scan._syntax_only

    class _CountedWords(facade_mirror_scan._TextWords):
        __slots__ = ()

        def started(self, leaves: frozenset[str], in_order: Iterable[str]) -> set[str]:
            leaves_asked.extend(leaves - self._checked)
            return super().started(leaves, in_order)

    def plain(text: str, leaf: str, names: Iterable[str], *rest: object) -> list[bool]:
        names = tuple(names)
        names_asked.extend(names)
        return real_plain(text, leaf, names, *rest)  # type: ignore[arg-type]

    def router(text: str) -> bool:
        routed.append(text)
        return real_router(text)

    monkeypatch.setattr(facade_mirror_scan, "_TextWords", _CountedWords)
    monkeypatch.setattr(facade_mirror_scan, "_plain_mentions", plain)
    monkeypatch.setattr(facade_mirror_scan, "_syntax_only", router)
    for absent in (0, 1000):
        spellings.update({f"pkg.gone{k}.facade_gone{k}": "pkg.facade0" for k in range(absent)})
        owners.update({f"pkg.gone{k}.owner_gone{k}": "pkg.facade0" for k in range(absent)})
        tables = corpus.CorpusTables(spellings, owners)
        for asked in (leaves_asked, names_asked, routed):
            asked.clear()
        facade_mirror_scan.clear_text_caches()
        records = corpus.corpus_records([tmp_path / "test_case.py"], tmp_path, tables)
        assert [record.path for record in records] == ["test_case.py"] and records[0].routed
        table = [*spellings, *owners]
        leaves = {name.rpartition(".")[2] for name in table}
        words = set(re.findall(r"\w+", text))
        written = {leaf for leaf in leaves if any(word.startswith(leaf) for word in words)}
        assert sorted(leaves_asked) == sorted(leaves), "a leaf was asked about twice or never"
        assert sorted(names_asked) == sorted(
            name for name in table if name.rpartition(".")[2] in written
        ), "a name was asked about twice, or a name of a leaf the file never writes"
        assert len(routed) == 1, "the router read the file more than once"


def test_the_corpus_pass_parses_only_what_the_create_true_census_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A work budget, pinned by count: the pass every corpus guard waits on parses only
    the files the create=True census reads; each other routed file is parsed once, later,
    for the scans that read its tree; a file the regular expressions fully read is never
    parsed; and every file reads as :func:`routed_patched_names` reads it."""
    spellings = {"pkg.facade": "pkg.facade"}
    owners = {"pkg.parts.low": "pkg.facade"}
    sources = {
        "test_create.py": "from unittest import mock\nmock.patch('pkg.facade.f', create=True)\n",
        "test_tree.py": "import pkg.facade\npkg.facade.a = 1\n",
        "test_owner.py": "import pkg.parts.low as lo\nlo.LIMIT = 1\n",
        "test_namespace.py": "import pkg.facade as fa\nvars(fa)['b'] = 2\n",
        "test_read.py": "import pkg.facade as fa\nfa.c = 3\n",
        "test_other.py": "x = 1\n",
    }
    for name, source in sources.items():
        (tmp_path / name).write_text(source, encoding="utf-8")
    tables = corpus.CorpusTables(spellings, owners)
    table = {**spellings, **{owner: owner for owner in owners}}
    parsed: list[str] = []
    real = corpus.patch_events

    def counted(source: str | ast.Module, facades: Mapping[str, str]) -> list[PatchSite]:
        parsed.append(str(source))
        return real(source, facades)

    monkeypatch.setattr(corpus, "patch_events", counted)
    records = corpus.corpus_records(sorted(tmp_path.glob("*.py")), tmp_path, tables)
    assert sorted(record.path for record in records) == sorted(set(sources) - {"test_other.py"})
    assert parsed == [sources["test_create.py"]], "the pass parsed more than the census reads"
    parsed.clear()
    later = corpus.read_later(records, tmp_path, tables)
    assert sorted(parsed) == sorted(
        sources[name] for name in ("test_tree.py", "test_owner.py", "test_namespace.py")
    ), "a routed file was parsed twice or not at all, or an unrouted one was parsed"
    for record in records:
        text = sources[record.path]
        if record.routed:
            assert corpus.file_events(record, later) == tuple(real(text, table)), record.path
        whole = corpus.routed_patched_names(
            [(record.path, text)], spellings, lambda _p, t: real(t, table)
        )
        assert corpus.record_patched_names(record, later, tables) == whole, record.path
