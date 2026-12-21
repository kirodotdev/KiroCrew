"""`kirocrew doctor`'s node row does not pass a Node that cannot run.

On a host whose glibc is older than an official Node build needs (glibc 2.26
against a nodejs.org or ``nvm install`` Node >= 18, see
``constants._OFFICIAL_NODE_GLIBC_FLOOR``) the binary sits on PATH but fails to
load ("GLIBC_2.28 not found"): ``node -v`` exits 1 with nothing on stdout. The
start-up probe ``cli._node_ok`` reads that as no usable Node, and so does the
doctor row: it is a ``⚠️`` naming the failure, as it is for a ``node -v`` that
hangs past its timeout or cannot be launched. The row uses the kiro-cli row's
wording for those failures but stays advisory.

Kinds left as they are: a ``node -v`` that exits 0 with a version, and one that
exits 0 with output that does not parse (the documented bare ✅).
"""

from __future__ import annotations

import io
import subprocess
from contextlib import redirect_stdout

import pytest

from kiro_crew import cli as kc_cli
from kiro_crew import cli_doctor

_NODE = "/usr/bin/node"
_GLIBC = (
    "node: /lib64/libm.so.6: version `GLIBC_2.27' not found (required by node)\n"
    "node: /lib64/libc.so.6: version `GLIBC_2.28' not found (required by node)\n"
)


def _pin_node(monkeypatch, answer) -> None:
    for module in (cli_doctor, kc_cli):
        monkeypatch.setattr(
            module.shutil, "which", lambda name, **_kw: _NODE if name == "node" else None
        )

    def fake_run(argv, **_kw):
        if isinstance(answer, BaseException):
            raise answer
        return answer

    for module in (cli_doctor, kc_cli):
        monkeypatch.setattr(module.subprocess, "run", fake_run)


def _row(issues: list[str], **kwargs) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        cli_doctor._report_node(issues, **kwargs)
    return buf.getvalue()


_FAILURES = pytest.mark.parametrize(
    ("answer", "says"),
    [
        (
            subprocess.CompletedProcess([_NODE, "-v"], 1, stdout="", stderr=_GLIBC),
            "exits with error",
        ),
        (subprocess.TimeoutExpired([_NODE, "-v"], 5), "did not answer in 5s"),
        (PermissionError(13, "Permission denied"), "cannot be launched (Permission denied)"),
    ],
    ids=["glibc-load-failure", "hangs", "not-executable"],
)


@_FAILURES
def test_a_node_that_cannot_run_is_not_a_pass(monkeypatch, answer, says) -> None:
    _pin_node(monkeypatch, answer)
    # The start-up probe already reads this Node as unusable.
    assert kc_cli._node_ok() is False

    issues: list[str] = []
    out = _row(issues)

    assert "✅" not in out, out
    assert f"  node:        ⚠️  {_NODE} {says}\n" in out, out
    # Advisory like the not-found row: the exit status is unchanged.
    assert issues == []


@_FAILURES
def test_on_the_bundle_route_the_row_names_the_bundles_node(monkeypatch, answer, says) -> None:
    _pin_node(monkeypatch, answer)
    issues: list[str] = []
    out = _row(issues, bundle_route=True, bundle_node_version="22.23.3")

    assert "✅" not in out, out
    assert f"{_NODE} {says}" in out
    assert "KAS runs its engine bundle's own Node 22.23.3" in out
    assert issues == []


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        ("v22.14.0\n", f"  node:        ✅ {_NODE} (v22.14.0)\n"),
        ("not-a-version\n", f"  node:        ✅ {_NODE}\n"),
    ],
    ids=["version", "unreadable-version"],
)
def test_a_node_that_answers_keeps_its_row(monkeypatch, stdout, expected) -> None:
    _pin_node(monkeypatch, subprocess.CompletedProcess([_NODE, "-v"], 0, stdout=stdout, stderr=""))
    issues: list[str] = []
    out = _row(issues)
    assert out == expected
    assert issues == []
