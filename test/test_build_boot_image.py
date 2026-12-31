"""packaging/build_boot_image.py: the boot image a desktop build ships."""

from __future__ import annotations

import importlib.util
import marshal
import os
import re
from pathlib import Path

import pytest
from own_thread_patch_helpers import patch_on_this_thread

from kiro_crew.testing.wait import default_timeout

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def builder(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "build_boot_image", ROOT / "packaging" / "build_boot_image.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_START_TIMEOUT_SECS", default_timeout())
    return module


def _child(tmp_path: Path, builder, monkeypatch, body: str) -> Path:
    """Stand *body* in for the traced gateway; returns the temporary home."""
    script = tmp_path / "child.py"
    script.write_text(body, encoding="utf-8")
    monkeypatch.setattr(builder, "__file__", str(script))
    home = tmp_path / "home"
    home.mkdir()
    return home


def test_the_trace_returns_what_the_start_needed(builder, tmp_path, monkeypatch) -> None:
    request = {"modules": [("kiro_crew.cli", "/x/cli.py", False)]}
    # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- the request this test made
    blob = marshal.dumps(request)
    body = (
        "import os, sys, threading\n"
        "answer = sys.argv[sys.argv.index('--trace') + 1]\n"
        f"open(answer + '.p', 'wb').write({blob!r})\n"
        "os.replace(answer + '.p', answer)\n"
        "threading.Event().wait()\n"  # a gateway runs until it is stopped
    )
    assert builder._trace(_child(tmp_path, builder, monkeypatch, body)) == request


def test_a_gateway_that_does_not_start_fails_the_build(builder, tmp_path, monkeypatch) -> None:
    home = _child(tmp_path, builder, monkeypatch, "raise SystemExit('no module named x')\n")
    with pytest.raises(SystemExit, match="did not start:\n.*no module named x"):
        builder._trace(home)


def test_the_traced_gateway_sees_no_home_or_path_of_the_builder(builder, tmp_path, monkeypatch):
    for name in ("KIROCREW_PORT", "KIRO_API_KEY", "PYTHONPATH", "PYTHONPYCACHEPREFIX"):
        monkeypatch.setenv(name, "x")
    env = builder._environment(tmp_path)
    kiro = {k: v for k, v in env.items() if k.upper().startswith("KIRO")}
    assert kiro["KIROCREW_HOME"] == str(tmp_path / "crew")
    assert kiro["KIRO_HOME"] == str(tmp_path / "kiro")
    assert "KIROCREW_PORT" not in kiro and "KIRO_API_KEY" not in kiro
    assert "PYTHONPATH" not in env and "PYTHONPYCACHEPREFIX" not in env
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"


def test_a_build_keeps_its_home_and_its_credentials_to_itself(builder, tmp_path, monkeypatch):
    """A build host is used again, and a build step can hold what signs the app."""
    kept = {"PATH": os.environ["PATH"], "SystemRoot": "C:\\Windows", "LANG": "C.UTF-8"}
    held = ("AWS_ACCESS_KEY_ID", "AWS_PROFILE", "GH_TOKEN", "CSC_KEY_PASSWORD", "sign_api_key")
    for name, value in {**kept, **dict.fromkeys(held, "x"), "XDG_CONFIG_HOME": "/builder"}.items():
        monkeypatch.setenv(name, value)
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        monkeypatch.setenv(name, "/builder")
    env = {name.upper(): value for name, value in builder._environment(tmp_path).items()}
    assert {name: env[name.upper()] for name in kept} == kept
    assert not {name.upper() for name in held} & set(env)
    assert "/builder" not in env.values()
    homes = {env[name] for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA")}
    assert all(Path(folder).is_dir() and folder.startswith(str(tmp_path)) for folder in homes)


def test_the_traced_gateway_downloads_and_reports_nothing(builder, tmp_path) -> None:
    """Every switch the harness gateway is started with, so a build needs no network."""
    from kiro_crew.dashboard.handlers.browser_harness_status import _auto_skipped
    from kiro_crew.testing.harness import harness_environment

    env = builder._environment(tmp_path)
    harness = harness_environment(tmp_path, tmp_path)
    switches = {k for k in harness if "_SKIP_" in k or k.endswith(("_PINS", "_NO_CHECKOUT_ROOT"))}
    assert len(switches) >= 6 and switches <= set(env)
    assert _auto_skipped(env) and env["DO_NOT_TRACK"] == "1"
    assert env["TMPDIR"].startswith(str(tmp_path))


def test_only_a_desktop_tree_gets_a_sealed_image(builder) -> None:
    with pytest.raises(SystemExit, match="built desktop backend tree"):
        builder.main([])


def test_every_desktop_build_ships_the_image_after_its_tree_is_final() -> None:
    script = (ROOT / "packaging" / "build-desktop.sh").read_text(encoding="utf-8")
    posix = script[
        script.index("\nbuild_backend() {") : script.index("\nbuild_backend_windows() {")
    ]
    windows = script[script.index("\nbuild_backend_windows() {") :]
    # The steps on an installed Windows tree are one function, which build.yml runs too.
    steps = (ROOT / "packaging" / "desktop-bytecode.sh").read_text(encoding="utf-8")
    finish = steps[steps.index("\nfinish_windows_backend() {") :]
    windows = windows.replace('  finish_windows_backend "$out"\n', finish)
    for body, before in ((posix, "bytecode_coverage_gate"), (windows, "precompile_windows.py")):
        calls = [m.start() for m in re.finditer(r"^\s+build_boot_image ", body, re.M)]
        assert calls and min(calls) > body.index("Pruning")
        assert min(calls) > body.index("stamp-distribution.sh")
        assert min(calls) > body.index(before)
    # Whole on every system: what an image lacks, each start loads file by file.
    assert 'build_boot_image "$out/bin/python3.12"\n' in posix
    # The path budget measures the image too.
    assert windows.index("build_boot_image ") < windows.index("check_windows_path_budget.py")


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_a_windows_build_writes_the_list_its_start_reads_ahead(
    builder, tmp_path, monkeypatch, platform
) -> None:
    """The bundled interpreter never writes the list itself, so a build without it ships
    an app whose first start waits for every file one at a time."""
    from kiro_crew import boot_prefetch, platform_compat

    parent = tmp_path / "site"
    package = parent / "kiro_crew"
    (package / "__pycache__").mkdir(parents=True)
    source, probed = package / "a.json", package / "entry_points.txt"
    source.write_text("{}", encoding="utf-8")
    reads = Path(boot_prefetch.list_path()).name
    left_over = package / "__pycache__" / reads
    left_over.write_text("kiro_crew/old\n", encoding="utf-8")
    image = left_over.with_suffix(".image")
    monkeypatch.setattr(boot_prefetch, "_PACKAGE_PARENT", str(parent))
    monkeypatch.setattr(platform_compat, "is_bundled_interpreter", lambda: True)
    monkeypatch.setattr(
        builder.importlib.util,
        "find_spec",
        lambda name: importlib.util.spec_from_file_location(name, package / "__init__.py"),
    )

    def traced(_home: Path) -> dict[str, object]:
        assert not left_over.exists()  # the traced start reads nothing ahead
        request: dict[str, object] = {"modules": [], "codegen": {b"start": 1}}
        if platform == "win32":
            request["reads"] = [str(image), str(source), str(probed)]
        return request

    def fill(_command, **kwargs) -> None:
        # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- the request this test made
        asked = marshal.loads(kwargs["input"])
        assert asked == {"modules": [], "codegen": {b"start": 1, b"tables": 2}}
        image.write_bytes(b"image")

    monkeypatch.setattr(builder, "_trace", traced)
    monkeypatch.setattr(builder, "_shipped_codegen", lambda _home: {b"tables": 2})
    with patch_on_this_thread("subprocess.run", side_effect=fill):
        assert builder.main([]) == 0
    listed = boot_prefetch._listed()
    assert listed == ([str(image), str(source)] if platform == "win32" else [])
    assert left_over.exists() is (platform == "win32")


def test_the_patterns_of_the_shipped_tables_are_recorded_too(builder, tmp_path, monkeypatch):
    """The traced gateway has an empty adoption table; this child has the tree's own."""
    monkeypatch.setenv("KIROCREW_HARNESS_ADOPTION_PINS", "x")
    body = (
        "import marshal, os, sys\n"
        "assert 'KIROCREW_HARNESS_ADOPTION_PINS' not in os.environ\n"
        "assert os.environ['KIROCREW_HOME']\n"
        "answer = sys.argv[sys.argv.index('--codegen') + 1]\n"
        "open(answer, 'wb').write(marshal.dumps({b'key': 1}))\n"
    )
    assert builder._shipped_codegen(_child(tmp_path, builder, monkeypatch, body)) == {b"key": 1}


def test_a_child_that_ends_by_itself_does_not_fail_the_stop(builder, monkeypatch) -> None:
    """On Windows ``taskkill`` fails when one process of the tree has just ended."""
    from kiro_crew import platform_compat

    waited: list[float] = []

    class Child:
        pid = 1

        def poll(self) -> None:
            return None

        def wait(self, seconds: float) -> None:
            waited.append(seconds)

    def refused(_pid: int) -> None:
        raise OSError("There is no running instance of the task.")

    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(platform_compat, "kill_process_tree", refused)
    builder._stop(Child())
    assert waited == [60]
