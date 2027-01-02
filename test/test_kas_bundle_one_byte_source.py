"""The KAS engine's source is stored as one-byte text, but only for a known file.

One character above U+00FF makes V8 hold the whole 18 M-character ``acp-server.js``
two bytes per character (about 18 MB more per engine). ``_store_source_one_byte``
escapes each such character as ``\\uXXXX``, but only in a file whose sha256 is
pinned, only when the result has the pinned sha256 and passes ``node --check``.
These tests pin that every other file, including the shapes where the escape would
change or break the code, is left byte for byte as shipped, that a failure never
stops the install, that the pinned engine release has a pair, and that the regex
literals 0.66.157, 0.66.173, 0.66.177, 0.66.178 and 0.66.179 carry match exactly what they matched
before.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from node_vm_child import require_node

from kiro_crew.acp import kas_bundle
from kiro_crew.acp.kas_pin import KAS_PIN_ENGINE_RELEASE
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

posix_only = pytest.mark.skipif(os.name == "nt", reason="a shell-script node and POSIX modes")

#: The regex literals of KAS 0.66.157's, 0.66.173's, 0.66.177's, 0.66.178's and 0.66.179's
#: ``acp-server.js`` that hold a character above U+00FF (the same 10 in all five): all 42 such characters
#: sit in these.
_ENGINE_REGEXES = [
    r"/^(ad(vertising|vertisement)?|pub(licité)?|werb(ung)?|广告|Реклама|Anuncio)$/iu",
    r"/^((loading|正在加载|Загрузка|chargement|cargando)(…|\.\.\.)?)$/iu",
    r"/^[-*•]\s+(.+)$/",
    r"/←\s*$/",
    r"/^[\s>*\-•\u2022]+/",
    r"/^(?:[-*•\u2022>]+|\d+[.)])\s*/",
    r"""/^["'`“”‘’]+|["'`“”‘’]+$/g""",
    r"""/[`*_"'“”‘’]/g""",
    r"""/"[^"]*"|“[^”]*”|`[^`]*`|(?<!\w)'[^']*'(?!\w)/g""",
    r"/\b(?:actually|don['’]?t|do\s+not|instead|never\s*mind|cancel|scratch\s+that)\b/i",
]

_SAMPLES = [
    "",
    "a",
    "广告",
    "Реклама",
    "ANUNCIO",
    "publicité",
    "正在加载…",
    "Загрузка...",
    "• item",
    "- item",
    "1) x",
    "fn(a ←  ",
    "“quoted”",
    "‘q’",
    '"x" and “y”',
    "don’t",
    "don't",
    "Actually no",
    "‘’“”",
    "x ← y",
    "•\u2022•",
]

#: Shapes where a blind ``\uXXXX`` changes what the code does or stops it parsing.
#: None of them is a pinned file.
_UNSAFE_SHAPES = {
    "String.raw template": "module.exports=String.raw`“q”`;\n",
    "tagged template reading raw": "const t=(s)=>s.raw[0];module.exports=t`→ go`;\n",
    "RegExp.source": "module.exports=/←/.source;\n",
    "Function.toString": "module.exports=(function(){return '•'}).toString().length;\n",
    "U+2028 in a line comment": "var a=1;// x\u2028a=2;\nmodule.exports=a;\n",
    "U+3000 between tokens": "var\u3000a=3;module.exports=a;\n",
    "U+FEFF between tokens": "var a=\ufeff4;module.exports=a;\n",
    "wide char after an odd backslash": "module.exports=/\\•/;\n",
    "astral char": "module.exports='😀';\n",
}


def _source(tmp_path: Path, text: str, mode: int = 0o755) -> Path:
    path = tmp_path / "acp-server.js"
    path.write_bytes(text.encode("utf-8"))
    path.chmod(mode)
    return path


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _escaped(text: str) -> bytes:
    return "".join(c if ord(c) <= 0xFF else f"\\u{ord(c):04x}" for c in text).encode("utf-8")


def _engine_like() -> str:
    return "module.exports=[\n" + ",\n".join(_ENGINE_REGEXES) + "\n];\n"


def _node(tmp_path: Path, exit_code: int = 0) -> Path:
    """A stand-in node whose ``--check`` exits *exit_code*."""
    path = tmp_path / "bin" / "node"
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!/bin/sh\nexit {exit_code}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _pin(monkeypatch, text: str, *, result: bytes | None = None) -> None:
    shipped = text.encode("utf-8")
    want = _sha(result if result is not None else _escaped(text))
    monkeypatch.setattr(kas_bundle, "_ONE_BYTE_SOURCES", {_sha(shipped): want})


@posix_only
def test_a_pinned_file_is_rewritten_to_the_pinned_sha(tmp_path, monkeypatch):
    text = _engine_like()
    _pin(monkeypatch, text)
    path = _source(tmp_path, text)

    assert kas_bundle._store_source_one_byte(path, _node(tmp_path)) is True
    out = path.read_bytes()
    assert _sha(out) == _sha(_escaped(text))
    assert max(out.decode("utf-8"), key=ord) <= "\xff"
    assert "\\u5e7f\\u544a" in out.decode("utf-8") and "licité" in out.decode("utf-8")
    assert stat.S_IMODE(path.stat().st_mode) == 0o755
    assert [p.name for p in tmp_path.iterdir() if p.is_file()] == ["acp-server.js"]


#: Engine release -> (shipped, rewritten) sha256 of its ``acp-server.js``. Each pair
#: was checked by a full acorn parse of both files: same token stream, all 42 changes
#: inside regex tokens (0.66.157: 5,232,419 tokens; 0.66.173: 5,369,921 tokens;
#: 0.66.177: 5,381,915 tokens; 0.66.178: 5,384,666 tokens; 0.66.179: 5,390,947 tokens).
_CHECKED_PAIRS = {
    "0.66.157": (
        "e7ada0b49f8baf068a6d692fd624d05fa26a7aad2778fdf7f41a524bf18d2bec",
        "62da5fa948489a8a435f67989588e0eab41d47d09786d89d1df225d23cb1ed09",
    ),
    "0.66.173": (
        "f43a5387a370ff80791000e6375bc2334de898acccb631afa73f7c235e74d042",
        "3b2f4b8d6a532516050d1307b60ec7373d9911d1a0cc14e11176cc2e602ef54e",
    ),
    "0.66.177": (
        "f065e71566332534af10579c8dcea190f3699c391b6bca76099ebfa344038773",
        "e520202d9bacc182c8973068428563962a998a59de6604187168d5ce60a28b5e",
    ),
    "0.66.178": (
        "409e646fe2c7f53b930be076bf8111f323f27ae57f18c5f3ade6dc483cc54720",
        "23c792d1021b7b34bdb847f553a9e885598450c81410e4ac625669f5f30e1316",
    ),
    "0.66.179": (
        "e1cf43edeb7051697c1d645ff358a0bf03b389be9828a75070196d8812b69d73",
        "4e7c9301be99c7ab5208a1ea53bf28c1fd5f08234f91f6c688af2594da23bd48",
    ),
}


def test_the_pins_are_the_checked_pairs():
    assert kas_bundle._ONE_BYTE_SOURCES == dict(_CHECKED_PAIRS.values())


#: Engine release -> sha256 of an ``acp-server.js`` it ships with no character above
#: U+00FF, so the escape is a no-op and no pair exists. 0.66.191, 0.66.194, 0.66.197,
#: 0.66.200, 0.66.202 and 0.66.205: every tarball of both pins ships one such file; a scan found 0 such
#: characters (each already holds over 118,000 ``\uXXXX`` escapes). The installer needs no entry for
#: such a file: ``_store_source_one_byte`` leaves any digest not in
#: ``_ONE_BYTE_SOURCES`` as shipped, so this map is the only record.
_SHIPPED_ONE_BYTE_RELEASES = {
    "0.66.191": "29d0d93162c1ba00f3ceea8e82418f36c611ecb69c0902387190495c18c403cc",
    "0.66.194": "1507fd180740e29d790d4ea27692d1cbedd99ac37d134035a820d2ae081225e5",
    "0.66.197": "045ed882b356a87f33c2a3b11085e649fa139ea13361201d85e993ef5a8fe324",
    "0.66.200": "7fa1aa704f78801901a3b0bf722bff8bfefe4b44f19633ce6133c5b07df7239f",
    "0.66.202": "f10e0164000e1832e60db65fbd92a2d578877676646991fe36a6792531af8091",
    "0.66.205": "fc21d002d8052176c7041bc702a2e8dbfe155b5e2c58faf5dfac61bbe8ecfe04",
}


def test_a_shipped_one_byte_release_has_no_pair():
    # A file is either rewritten or already one-byte, never both.
    assert not set(_SHIPPED_ONE_BYTE_RELEASES.values()) & set(kas_bundle._ONE_BYTE_SOURCES)
    assert not set(_SHIPPED_ONE_BYTE_RELEASES) & set(_CHECKED_PAIRS)


def test_a_one_byte_source_is_left_as_shipped(tmp_path):
    text = _engine_like().encode("ascii", "backslashreplace").decode("ascii")
    assert not kas_bundle._WIDE_CHAR_RE.search(text)
    assert _escaped(text) == text.encode("utf-8")  # the escape is a no-op
    path = _source(tmp_path, text)
    before = path.stat()
    assert kas_bundle._store_source_one_byte(path, tmp_path / "no-node") is False
    assert path.read_bytes() == text.encode("utf-8")
    assert path.stat().st_ino == before.st_ino


def test_the_pinned_engine_release_has_a_checked_pair():
    # Without a pair the pinned engine installs as shipped and every chat's engine
    # holds its source two bytes per character: about 18 MB more, with no error.
    # A release that ships its source one-byte already needs none.
    if KAS_PIN_ENGINE_RELEASE in _SHIPPED_ONE_BYTE_RELEASES:
        return
    assert KAS_PIN_ENGINE_RELEASE in _CHECKED_PAIRS, (
        f"KAS {KAS_PIN_ENGINE_RELEASE} has no one-byte pair: install it, take the "
        "sha256 of its acp-server.js before and after _store_source_one_byte's escape, "
        "check both with a full acorn parse (equal token streams, every change in a "
        "regex token), then add the pair to kas_bundle._ONE_BYTE_SOURCES and here."
    )


@pytest.mark.parametrize("shape", sorted(_UNSAFE_SHAPES))
def test_an_unknown_file_is_left_exactly_as_shipped(tmp_path, shape):
    text = _UNSAFE_SHAPES[shape]
    path = _source(tmp_path, text)
    before = path.stat()

    assert kas_bundle._store_source_one_byte(path, tmp_path / "no-node") is False
    assert path.read_bytes() == text.encode("utf-8")
    assert path.stat().st_ino == before.st_ino


def test_an_unknown_engine_shaped_file_is_left_as_shipped(tmp_path):
    text = _engine_like()
    path = _source(tmp_path, text)
    assert kas_bundle._store_source_one_byte(path, tmp_path / "no-node") is False
    assert path.read_bytes() == text.encode("utf-8")


@posix_only
def test_a_rewrite_that_is_not_the_pinned_one_is_dropped(tmp_path, monkeypatch, caplog):
    text = _engine_like()
    _pin(monkeypatch, text, result=b"something else")
    path = _source(tmp_path, text)
    assert kas_bundle._store_source_one_byte(path, _node(tmp_path)) is False
    assert path.read_bytes() == text.encode("utf-8")
    assert "left as shipped" in caplog.text


@posix_only
def test_a_rewrite_node_rejects_is_dropped_with_no_temp_file(tmp_path, monkeypatch):
    text = _engine_like()
    _pin(monkeypatch, text)
    path = _source(tmp_path, text)
    assert kas_bundle._store_source_one_byte(path, _node(tmp_path, exit_code=1)) is False
    assert path.read_bytes() == text.encode("utf-8")
    assert [p.name for p in tmp_path.iterdir() if p.is_file()] == ["acp-server.js"]


@posix_only
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores modes")
def test_a_read_only_folder_leaves_the_file_and_does_not_raise(tmp_path, monkeypatch):
    text = _engine_like()
    _pin(monkeypatch, text)
    node = _node(tmp_path)
    folder = tmp_path / "server"
    folder.mkdir()
    path = _source(folder, text)
    folder.chmod(0o555)
    try:
        assert kas_bundle._store_source_one_byte(path, node) is False
    finally:
        folder.chmod(0o755)
    assert path.read_bytes() == text.encode("utf-8")
    assert [p.name for p in folder.iterdir()] == ["acp-server.js"]


@posix_only
def test_a_failed_rename_keeps_the_original_and_no_temp_file(tmp_path, monkeypatch):
    text = _engine_like()
    _pin(monkeypatch, text)
    path = _source(tmp_path, text)

    def refuse(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", refuse)
    assert kas_bundle._store_source_one_byte(path, _node(tmp_path)) is False
    assert path.read_bytes() == text.encode("utf-8")
    assert [p.name for p in tmp_path.iterdir() if p.is_file()] == ["acp-server.js"]


def test_each_engine_regex_matches_the_same_inputs(tmp_path, monkeypatch):
    node = require_node()
    text = _engine_like()
    _pin(monkeypatch, text)
    old = _source(tmp_path, text)
    new = tmp_path / "new" / "acp-server.js"
    new.parent.mkdir()
    shutil.copy2(old, new)
    assert kas_bundle._store_source_one_byte(new, Path(node)) is True

    probe = (
        "const [a,b]=process.argv.slice(1).map(p=>require(p));"
        f"const samples={json.dumps(_SAMPLES)};"
        "const run=r=>samples.map(t=>{r.lastIndex=0;return JSON.stringify(r.exec(t))+"
        "JSON.stringify(t.replace(r,'#'))});"
        "console.log(JSON.stringify(a.map((r,i)=>[r.flags===b[i].flags,"
        "JSON.stringify(run(r))===JSON.stringify(run(b[i])),run(r).some(x=>!x.startsWith('null'))])))"
    )
    done = subprocess.run(
        [node, "-e", probe, str(old), str(new)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert done.returncode == 0, done.stderr
    verdicts = json.loads(done.stdout)
    assert len(verdicts) == len(_ENGINE_REGEXES)
    assert all(same_flags and same for same_flags, same, _ in verdicts)
    assert all(matched for _, _, matched in verdicts)  # the samples do exercise each one
