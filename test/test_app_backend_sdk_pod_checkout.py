"""The backend SDK's pod checkout build checks (seam level 100).

What is pinned: both names are exported at level 100 from ``pod_checkout``, the venv
check taking ``checkout`` then the keyword ``require_stamp`` (default ``True``) and the
dist check ``checkout`` alone, with no pod name, unit, token or other knob; each is its
private owner in ``kiro_crew.pod.provision``, looked up at call time, given the checkout
as a ``Path`` and nothing else; a ``str`` and a path name the same checkout; a value that
is not a path, an empty path, a path holding NUL or a ``require_stamp`` that is not a
``bool`` is refused before the owner runs; an owner's error reaches the caller; on a real
checkout each answer is the owner's at every build state; and binding either name loads
no part of ``kiro_crew.pod``.
"""

from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew import platform_compat
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import pod_checkout
from kiro_crew.pod import provision
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_SRC = Path(__file__).resolve().parents[1] / "src"
_NAMES = ("pod_checkout_has_dist", "pod_checkout_has_venv")
_LEVEL = 100


class _BytesPath:
    """A path object whose ``__fspath__`` answers bytes."""

    def __fspath__(self) -> bytes:
        return b"/repo"


def _recorder(answer: Any, calls: list[tuple[tuple[Any, ...], dict[str, Any]]]) -> Any:
    def owner(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        return answer

    return owner


# ── the names and their level ───────────────────────────────────────────────


@pytest.mark.parametrize("name", _NAMES)
def test_the_names_are_published_at_their_level(name: str) -> None:
    assert name in sdk.__all__ and name in dir(sdk)
    assert sdk._LAZY_EXPORTS[name] == "pod_checkout"
    assert sdk._EXPORT_LEVELS[name] == _LEVEL <= sdk.SDK_LEVEL
    assert name not in sdk._KEYWORD_LEVELS
    assert getattr(sdk, name) is getattr(pod_checkout, name)


def test_the_module_routes_exactly_its_own_names() -> None:
    routed = {name for name, module in sdk._LAZY_EXPORTS.items() if module == "pod_checkout"}
    assert routed == set(_NAMES) == set(pod_checkout.__all__)


def test_the_signatures_carry_no_other_knob() -> None:
    venv = inspect.signature(sdk.pod_checkout_has_venv).parameters
    assert list(venv) == ["checkout", "require_stamp"]
    assert venv["checkout"].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert venv["require_stamp"].kind is inspect.Parameter.KEYWORD_ONLY
    assert venv["require_stamp"].default is True

    dist = inspect.signature(sdk.pod_checkout_has_dist).parameters
    assert list(dist) == ["checkout"]
    assert dist["checkout"].default is inspect.Parameter.empty


# ── each name is the owner, looked up at call time ──────────────────────────


@pytest.mark.parametrize("answer", [True, False])
def test_each_name_is_the_owner_looked_up_at_call_time(
    answer: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    venv_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    dist_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    monkeypatch.setattr(provision, "has_venv", _recorder(answer, venv_calls))
    monkeypatch.setattr(provision, "has_dist", _recorder(answer, dist_calls))

    assert sdk.pod_checkout_has_venv(tmp_path) is answer
    assert sdk.pod_checkout_has_venv(tmp_path, require_stamp=False) is answer
    assert sdk.pod_checkout_has_dist(tmp_path) is answer

    assert venv_calls == [
        ((tmp_path,), {"require_stamp": True}),
        ((tmp_path,), {"require_stamp": False}),
    ]
    assert dist_calls == [((tmp_path,), {})]
    assert all(type(args[0]) is type(tmp_path) for args, _ in venv_calls + dist_calls)


def test_a_str_and_a_path_name_the_same_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Path] = []
    monkeypatch.setattr(
        provision, "has_venv", lambda checkout, *, require_stamp: seen.append(checkout) or True
    )
    monkeypatch.setattr(provision, "has_dist", lambda checkout: seen.append(checkout) or True)

    sdk.pod_checkout_has_venv(str(tmp_path))
    sdk.pod_checkout_has_venv(tmp_path)
    sdk.pod_checkout_has_dist(str(tmp_path))
    sdk.pod_checkout_has_dist(tmp_path)
    assert seen == [Path(str(tmp_path))] * 4
    assert all(isinstance(path, Path) for path in seen)


@pytest.mark.parametrize(
    ("checkout", "error"),
    [
        (None, TypeError),
        (7, TypeError),
        (b"/repo", TypeError),
        (["/repo"], TypeError),
        (_BytesPath(), TypeError),
        ("", ValueError),
        ("/repo\x00/x", ValueError),
    ],
)
def test_a_value_that_is_not_a_path_is_refused_before_any_probe(
    checkout: Any, error: type[Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the owner ran on a refused value")

    monkeypatch.setattr(provision, "has_venv", never)
    monkeypatch.setattr(provision, "has_dist", never)
    with pytest.raises(error):
        sdk.pod_checkout_has_venv(checkout)
    with pytest.raises(error):
        sdk.pod_checkout_has_dist(checkout)


@pytest.mark.parametrize("require_stamp", [None, 0, 1, "yes"])
def test_a_require_stamp_that_is_not_a_bool_is_refused(
    require_stamp: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the owner ran on a refused value")

    monkeypatch.setattr(provision, "has_venv", never)
    with pytest.raises(TypeError):
        sdk.pod_checkout_has_venv(tmp_path, require_stamp=require_stamp)


def test_an_owner_error_reaches_the_caller(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(*_args: Any, **_kwargs: Any) -> bool:
        raise PermissionError("denied")

    monkeypatch.setattr(provision, "has_venv", denied)
    monkeypatch.setattr(provision, "has_dist", denied)
    with pytest.raises(PermissionError):
        sdk.pod_checkout_has_venv(tmp_path)
    with pytest.raises(PermissionError):
        sdk.pod_checkout_has_dist(tmp_path)


# ── on a real checkout the answer is the owner's ────────────────────────────


def _git(repo: Path, *args: str) -> str:
    """Run one setup git in *repo* with no host config and a fixed identity."""
    git = platform_compat.trusted_git_bin() or "git"
    env = dict(os.environ)
    env.update(
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@e",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@e",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
    )
    env.update(git_maintenance_off_entries(env))
    out = subprocess.run(
        [git, "-C", str(repo), *args],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    return out.stdout.strip()


def _commit(checkout: Path, rel: str, text: str) -> None:
    (checkout / rel).parent.mkdir(parents=True, exist_ok=True)
    (checkout / rel).write_text(text, encoding="utf-8")
    _git(checkout, "add", "--", rel)
    _git(checkout, "commit", "-qm", f"touch {rel}")


def _answers(checkout: Path) -> tuple[bool, bool, bool]:
    sdk_answers = (
        sdk.pod_checkout_has_venv(checkout),
        sdk.pod_checkout_has_venv(str(checkout), require_stamp=False),
        sdk.pod_checkout_has_dist(checkout),
    )
    owner_answers = (
        provision.has_venv(checkout),
        provision.has_venv(checkout, require_stamp=False),
        provision.has_dist(checkout),
    )
    assert sdk_answers == owner_answers
    return sdk_answers


@pytest.mark.skipif(
    platform_compat.trusted_git_bin() is None, reason="the build stamps need a trusted git"
)
def test_a_real_checkout_answers_as_the_owner_does(tmp_path: Path) -> None:
    checkout = tmp_path / "wt"
    checkout.mkdir()
    _git(checkout, "init", "-q", "-b", "main")
    (checkout / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (checkout / "setup.cfg").write_text("[options]\ninstall_requires =\n", encoding="utf-8")
    (checkout / "website").mkdir()
    (checkout / "website" / "package.json").write_text("{}", encoding="utf-8")
    _git(checkout, "add", "-A")
    _git(checkout, "commit", "-qm", "one")

    assert _answers(checkout) == (False, False, False), "nothing is built yet"

    venv = provision.venv_bin(checkout)
    venv.parent.mkdir(parents=True)
    venv.write_text("#!/bin/sh\n", encoding="utf-8")
    venv.chmod(0o755)
    assert _answers(checkout) == (False, True, False), "a venv with no stamp"

    want = provision._resolve_inputs(checkout, provision._ART_INPUTS[provision._ART_VENV])
    provision._stamp_artifact(checkout, provision._ART_VENV, want)
    dist = provision.dist_dir(checkout)
    dist.mkdir(parents=True)
    tree = provision._resolve_oid(checkout, "website")
    (dist / "build-id.json").write_text(
        json.dumps({"buildId": "test", "websiteTree": tree}), encoding="utf-8"
    )
    assert _answers(checkout) == (True, True, True), "both built from the current inputs"

    _commit(checkout, "setup.cfg", "[options]\ninstall_requires =\n    requests\n")
    _commit(checkout, "website/src.ts", "export const x = 1\n")
    assert _answers(checkout) == (False, True, False), "both inputs moved since the build"


# ── importing the package stays cheap ───────────────────────────────────────


def test_binding_the_names_loads_no_part_of_the_pod_package(tmp_path: Path) -> None:
    probe = (
        "import sys\n"
        "import kiro_crew.apps.backend_sdk as sdk\n"
        "sdk.pod_checkout_has_venv, sdk.pod_checkout_has_dist\n"
        "print(any(m == 'kiro_crew.pod' or m.startswith('kiro_crew.pod.') for m in sys.modules))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(_SRC)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "False"
