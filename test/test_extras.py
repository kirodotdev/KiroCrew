"""The optional-extra install advice must never name this project.

Kiro Crew is not on PyPI, and a different project holds the ``kirocrew`` name
there, so advice to install ``kirocrew[feishu]`` by name can fetch that project.
These tests pin the properties that keep the advice runnable: it names the extra's real
distributions, and every copy of a pin -- the Python map and the specifiers
embedded in the locale catalogs -- stays equal to what ``setup.cfg`` declares.
"""

from __future__ import annotations

import configparser
import json
import re
from pathlib import Path

import pytest
import source_corpus

from kiro_crew import extras

_REPO_ROOT = Path(__file__).resolve().parents[1]
SETUP_CFG = _REPO_ROOT / "setup.cfg"
LOCALES = _REPO_ROOT / "website" / "src" / "i18n" / "locales"

#: Extras a running gateway advises installing. ``dev`` is test tooling, which
#: no user-facing surface ever offers.
USER_FACING = ("otlp", "perf", "memory-index", "teams", "whatsapp", "feishu", "voice-aws", "voice")

#: Where a user copies a ``pip install`` line from: the guides and skills the
#: package ships, and the repository docs.
DOC_TREES = ("src/kiro_crew/docs/", "src/kiro_crew/builtin_skills/", "docs/")


def _declared_extras() -> dict[str, list[str]]:
    """``setup.cfg``'s ``[options.extras_require]``, one list per extra."""
    parser = configparser.ConfigParser()
    parser.read(SETUP_CFG, encoding="utf-8")
    return {
        name: [ln.strip() for ln in raw.splitlines() if ln.strip()]
        for name, raw in parser["options.extras_require"].items()
    }


def _expand(
    name: str, declared: dict[str, list[str]], seen: frozenset[str] = frozenset()
) -> list[str]:
    """Resolve *name* to distributions, expanding self-referential extras."""
    if name in seen:
        return []
    seen = seen | {name}
    out: list[str] = []
    for req in declared[name]:
        nested = re.match(r"^kirocrew\s*\[([^\]]+)\]$", req, re.IGNORECASE)
        if nested is not None:
            for inner in nested.group(1).split(","):
                for spec in _expand(inner.strip(), declared, seen):
                    if spec not in out:
                        out.append(spec)
            continue
        if req not in out:
            out.append(req)
    return out


# ── The property that matters ──


@pytest.mark.parametrize("extra", USER_FACING)
def test_no_surface_ever_names_this_project(extra: str) -> None:
    """Nothing the user is asked to run may mention ``kirocrew[...]``.

    Covers both renderings, because each reaches a different surface: the short
    hint used in logs and CLI output, and the copy-to-clipboard command in the
    dashboard. A regression in either hands the user a command that can fetch a
    different project. The interpreter path itself may legitimately contain
    "kirocrew" (a venv inside a checkout), so the assertion targets the extras
    form -- what pip can resolve to that other project.
    """
    reqs = extras.requirements_for_extra(extra)
    assert reqs, f"{extra} resolved to nothing"
    rendered = " ".join(reqs) + extras.install_hint(extra) + extras.pip_install_command(extra)
    assert "kirocrew[" not in rendered.lower()


@pytest.mark.parametrize("extra", USER_FACING)
def test_requirements_match_setup_cfg(extra: str) -> None:
    """The map cannot drift from the declared extras.

    It is the single source the gateway reads, so a stale entry ships a wrong
    pin to real users -- the failure mode this whole module exists to remove.
    """
    assert extras.REQUIREMENTS[extra] == tuple(_expand(extra, _declared_extras()))


def test_every_declared_extra_is_covered() -> None:
    """A new extra in setup.cfg must be added to the map.

    Without this, adding one yields an empty requirement tuple, which renders as
    "no install command" -- a silently unhelpful panel rather than a loud error.
    """
    missing = set(_declared_extras()) - set(extras.REQUIREMENTS) - {"dev"}
    assert (
        not missing
    ), f"extras declared in setup.cfg but absent from REQUIREMENTS: {sorted(missing)}"


# ── No pin embedded in the UI catalogs ──
#
# Every optional-SDK channel takes its install step from the gateway's card
# (the command naming the gateway's interpreter, or the desktop app's Install
# button). A pin spelled out in catalog prose would be a second, stale copy.


def _embedded_specs(text: str, package: str) -> set[str]:
    """Every pinned specifier for *package* in *text*.

    Anchored on a version operator or an extras bracket immediately after the
    name, so a bare prose mention of the package is not read as an unpinned
    spec. Stops at a JSON string escape or a closing tag.
    """
    # The tail is spelled as an allow-list of specifier characters rather than
    # "anything up to a quote": a pin legitimately CONTAINS `<` (as in
    # `<2`), so excluding `<` truncates the spec, while allowing everything up
    # to the next quote runs past a `</mono>` tag into the prose.
    pattern = re.escape(package) + r"(?=[<>=\[])" + r"([A-Za-z0-9_.,\[\]<>=!~^*+-]*)"
    return {package + m.group(1).rstrip("<>=,") for m in re.finditer(pattern, text)}


@pytest.mark.parametrize("package", ["PyJWT", "neonize", "lark-oapi"])
def test_locale_catalogs_embed_no_pin_for_card_channels(package: str) -> None:
    """Feishu, Teams and WhatsApp take their install command from the gateway's
    optional-SDK card, which names the gateway's interpreter. A pin spelled out
    in catalog prose would be a bare ``pip install`` beside it."""
    for path in sorted(LOCALES.glob("*.json")):
        found = _embedded_specs(path.read_text(encoding="utf-8"), package)
        assert not found, f"{path.name} embeds {sorted(found)}"


def test_locale_catalogs_are_valid_json() -> None:
    """The pin substitution above edits raw catalog text, so parse them all."""
    for path in sorted(LOCALES.glob("*.json")):
        json.loads(path.read_text(encoding="utf-8"))


# ── Rendering ──


def test_an_unknown_extra_yields_no_command() -> None:
    """Better to render no command than one that installs nothing."""
    assert extras.requirements_for_extra("not-an-extra") == ()
    assert extras.install_hint("not-an-extra") == ""
    assert extras.pip_install_command("not-an-extra") == ""


def test_the_command_names_this_interpreter() -> None:
    """Installing into a different environment than the importer is the bug
    this string exists to prevent."""
    import sys

    assert sys.executable in extras.pip_install_command("feishu")


def test_a_non_extra_package_also_names_this_interpreter() -> None:
    """An optional accelerator is not a declared extra, so it cannot be advised
    through ``pip_install_command`` -- and it needs the interpreter named for
    exactly the same reason, because it is imported by this process."""
    import sys

    command = extras.pip_install_command_for("faiss-cpu")

    assert sys.executable in command
    # Quoted through ``quote_spec`` rather than compared to the bare name: on
    # Windows every spec is double-quoted, so a literal tail would assert the
    # POSIX form on a runner that correctly emits the Windows one.
    assert command.endswith(f"-m pip install {extras.quote_spec('faiss-cpu')}")


def test_no_specs_yields_no_command() -> None:
    """Same contract as an unknown extra: render nothing rather than a command
    that installs nothing."""
    assert extras.pip_install_command_for() == ""


def test_a_non_extra_spec_is_quoted_for_the_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    """The renderer is shared with :func:`pip_install_command`, so a bounded pin
    passed here has to survive the shell on either platform too."""
    monkeypatch.setattr(extras.os, "name", "posix")
    assert "'faiss-cpu>=1.7,<2'" in extras.pip_install_command_for("faiss-cpu>=1.7,<2")

    monkeypatch.setattr(extras.os, "name", "nt")
    windows = extras.pip_install_command_for("faiss-cpu>=1.7,<2")
    assert '"faiss-cpu>=1.7,<2"' in windows
    assert windows.startswith("& '")


@pytest.mark.parametrize("quote", ["'", "\u2018", "\u2019", "\u201a", "\u201b"])
def test_every_pasted_powershell_command_doubles_each_single_quote(
    monkeypatch: pytest.MonkeyPatch, quote: str
) -> None:
    """PowerShell ends a single-quoted string on U+2018..U+201B as well as on ASCII
    ', so each command a user pastes doubles all five or stops at the path."""
    from kiro_crew import kiro_cli_bundle, lts_sign_in
    from kiro_crew.platform import update_layout

    folder = f"/home/O{quote}Brien"
    monkeypatch.setattr(extras.os, "name", "nt")
    monkeypatch.setattr(extras.sys, "executable", f"{folder}/python.exe")
    login, _sso, bundled = kiro_cli_bundle.login_commands(
        f"{folder}/kiro-cli.exe", {kiro_cli_bundle.BUNDLED_KIRO_DIR_ENV: folder}, windows=True
    )
    commands = {
        "pip install": extras.pip_install_command_for("faiss-cpu"),
        "update": update_layout._running_interpreter_pip_prefix(),
        "lts sign-in": lts_sign_in.render_command([f"{folder}/kirocrew.exe"], platform="win32"),
        "kiro-cli sign-in": login,
    }

    assert bundled
    literal = f"& '/home/O{quote * 2}Brien/"
    for name, command in commands.items():
        assert literal in command, f"{name}: {command}"


# ── Install channel ──


def test_the_dashboard_guard_delegates_to_this_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """The predicate lives here because this module also renders the command it
    governs. Two copies of "can pip install here" would drift apart, and the
    dashboard card and ``doctor`` would then disagree about the same command.

    The three environments it refuses are covered against the dashboard entry
    point in ``test_dashboard_handlers_core_coverage.py``; this pins the seam
    those tests now reach through.
    """
    from kiro_crew.dashboard.handlers import _shared

    monkeypatch.setattr(extras, "pip_install_channel_available", lambda: False)
    assert _shared._pip_install_channel_available() is False

    monkeypatch.setattr(extras, "pip_install_channel_available", lambda: True)
    assert _shared._pip_install_channel_available() is True


def test_posix_quotes_specifiers_with_single_quotes(monkeypatch: pytest.MonkeyPatch) -> None:
    """``<`` and ``>`` in a pin are redirection operators unless quoted.

    ``os.name`` is pinned rather than inherited, because the quoting is
    platform-dependent and CI runs this suite on Windows too -- read off the
    host, this test asserted the POSIX form on a runner that correctly emits
    the Windows one. The Windows form has its own test; between them both
    branches are pinned on every runner.
    """
    monkeypatch.setattr(extras.os, "name", "posix")
    assert "'lark-oapi>=1.4,<2'" in extras.pip_install_command("feishu")
    assert "'lark-oapi>=1.4,<2'" in extras.install_hint("feishu")


def test_windows_quotes_specifiers_for_cmd_as_well_as_powershell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hint carries no interpreter prefix, so it is read as an ordinary
    command in whatever shell the user has -- and on Windows that may be cmd,
    which does NOT treat ``'`` as a quote. POSIX quoting there leaves the ``<``
    of a bounded pin live, so cmd reads from a file instead of passing the bound
    to pip. Double quotes are the one form cmd and PowerShell both strip."""
    monkeypatch.setattr(extras.os, "name", "nt")
    hint = extras.install_hint("feishu")
    assert hint == 'pip install "lark-oapi>=1.4,<2"'
    assert "'" not in hint


def test_windows_quotes_every_specifier_in_a_multi_package_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One unquoted bound is enough to break the command, so the guard has to
    hold for each specifier rather than just the first."""
    monkeypatch.setattr(extras.os, "name", "nt")
    hint = extras.install_hint("voice")
    for req in extras.REQUIREMENTS["voice"]:
        assert f'"{req}"' in hint
    assert "'" not in hint


@pytest.mark.parametrize("extra", USER_FACING)
def test_specifiers_hold_no_powershell_metacharacters(extra: str) -> None:
    """The precondition that makes double quotes safe on Windows.

    PowerShell expands ``$name`` and honours backticks INSIDE double quotes, so
    the Windows form is only correct while no specifier contains one. Today none
    can -- a PEP 508 requirement is a name, extras, and version operators -- but
    a URL or marker in this map would change that silently, and the command
    would corrupt rather than fail. Fail here instead."""
    for req in extras.REQUIREMENTS[extra]:
        assert "$" not in req
        assert "`" not in req
        assert '"' not in req


def test_docs_never_single_quote_a_pip_specifier() -> None:
    """A copied ``pip install`` line has to work in the reader's shell, unknown here.

    cmd does not treat ``'`` as a quote, so a single-quoted pin reaches pip with
    its quotes, or redirects on the ``<`` of a bound and pip never runs. The docs
    use the double-quoted form :func:`extras.quote_spec` gives Windows, which
    bash, zsh, cmd and PowerShell all accept.
    """
    root = source_corpus.repo_root()
    offenders = [
        f"{rel}:{number}"
        for path in source_corpus.repo_files()
        if path.suffix == ".md" and (rel := path.relative_to(root).as_posix()).startswith(DOC_TREES)
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if "pip install '" in line
    ]
    assert offenders == []


def test_windows_uses_powershell_literal_quoting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Single quotes are PowerShell's literal form; a bare or double-quoted
    path silently expands ``$name`` and backticks, both legal path characters."""
    monkeypatch.setattr(extras.os, "name", "nt")
    monkeypatch.setattr(extras.sys, "executable", r"C:\tools\$py\python.exe")
    command = extras.pip_install_command("feishu")
    # The INTERPRETER keeps PowerShell-literal single quotes (its path can hold
    # `$` and spaces); the SPECIFIER uses the cross-shell double-quoted form.
    expected = "& 'C:\\tools\\$py\\python.exe' -m pip install \"lark-oapi>=1.4,<2\""
    assert command == expected


def test_windows_doubles_a_quote_in_the_interpreter_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """A literal single quote is a legal Windows path character; doubling is
    PowerShell's own escape, so the path reaches pip byte-for-byte."""
    monkeypatch.setattr(extras.os, "name", "nt")
    monkeypatch.setattr(extras.sys, "executable", r"C:\tools\o'brien.exe")
    assert extras.pip_install_command("feishu").startswith(
        r"& 'C:\tools\o''brien.exe' -m pip install "
    )


def test_a_multi_package_extra_quotes_every_specifier() -> None:
    """`voice` installs three distributions; each carries its own bounds."""
    command = extras.pip_install_command("voice")
    for req in extras.REQUIREMENTS["voice"]:
        assert extras.quote_spec(req) in command


def test_a_distribution_named_in_several_places_carries_one_specifier() -> None:
    """The managed-venv update installs the new wheel with every extra the running
    install has, so a pin that differs between ``install_requires`` and an extra (or
    between two extras) would be a resolution conflict on every such update."""
    parser = configparser.ConfigParser()
    parser.read(SETUP_CFG, encoding="utf-8")
    places = {"install_requires": parser["options"]["install_requires"]}
    # Only the extras an update carries: `dev` is never one (see REQUIREMENTS).
    places.update(
        (k, v) for k, v in parser["options.extras_require"].items() if k in extras.REQUIREMENTS
    )
    specifiers: dict[str, dict[str, str]] = {}
    for place, raw in places.items():
        for line in raw.splitlines():
            req = line.split("#", 1)[0].strip()
            if not req or re.match(r"^kirocrew\s*\[", req, re.IGNORECASE):
                continue
            name = re.match(r"^[A-Za-z0-9._-]+", req)
            assert name is not None, req
            key = re.sub(r"[-_.]+", "-", name.group(0)).lower()
            spec = re.sub(r"^\[[^\]]*\]", "", req[name.end() :].strip()).replace(" ", "")
            specifiers.setdefault(key, {})[place] = spec
    shared = {k: v for k, v in specifiers.items() if len(v) > 1}
    assert shared, "no distribution is named in two places; the guard checks nothing"
    differing = {k: v for k, v in shared.items() if len(set(v.values())) > 1}
    assert not differing, f"one distribution, several specifiers: {differing}"


# The note naming what a rebuilt managed-venv tree did not carry


def _dist(site: Path, name: str, *requires: str, direct: bool = False) -> None:
    """An installed distribution *name* in *site*, requiring *requires*."""
    info = site / f"{name.replace('-', '_')}-1.0.dist-info"
    info.mkdir(parents=True)
    lines = "".join(f"Requires-Dist: {r}\n" for r in requires)
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n{lines}", encoding="utf-8"
    )
    if direct:
        (info / "direct_url.json").write_text(
            '{"url": "file:///src/app", "dir_info": {}}', encoding="utf-8"
        )


def _uncarried(previous: Path, new: Path) -> tuple[list[str], list[str]]:
    assert hasattr(extras, "uncarried"), "kiro_crew.extras names no uncarried packages"
    return extras.uncarried([previous], [new])


def _note(previous: Path, new: Path, python: str) -> str:
    assert hasattr(extras, "uncarried_note"), "kiro_crew.extras writes no uncarried note"
    return extras.uncarried_note([previous], [new], python)


def test_a_dependency_of_another_installed_package_is_not_named(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    _dist(old, "faiss-cpu", "numpy>=1.25; python_version >= '3.10'")
    _dist(old, "numpy")
    new.mkdir()

    from_index, direct = _uncarried(old, new)

    assert from_index == ["faiss-cpu"]
    assert direct == []


def test_kiro_crew_and_the_packaging_tools_are_never_named(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    for name in ("kirocrew", "kirocrew-lts", "pip", "setuptools", "wheel"):
        _dist(old, name)
    new.mkdir()

    assert _uncarried(old, new) == ([], [])
    assert _note(old, new, "/venv/bin/python") == ""


def test_a_package_kiro_crew_requires_only_under_an_extra_is_named(tmp_path: Path) -> None:
    """A base requirement is a dependency like any other; an ``extra`` one is not,
    so a dropped extra's package is named when the new tree lacks it."""
    old, new = tmp_path / "old", tmp_path / "new"
    _dist(old, "kirocrew", "httpx>=0.27", 'lark-oapi<2,>=1.4; extra == "feishu"')
    _dist(old, "httpx")
    _dist(old, "lark-oapi")
    _dist(new, "httpx")

    note = _note(old, new, "/venv/bin/python")

    assert _uncarried(old, new) == (["lark-oapi"], [])
    assert note.startswith("Note: ")
    command = extras.pip_install_command_for("lark-oapi", python="/venv/bin/python")
    assert note.endswith(f"Add lark-oapi back with: {command}")


def test_a_package_installed_from_a_path_is_named_without_a_command(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    _dist(old, "my-app", direct=True)
    new.mkdir()

    note = _note(old, new, "/venv/bin/python")

    assert _uncarried(old, new) == ([], ["my-app"])
    assert "my-app" in note
    assert "reinstall it from where it came from" in note
    assert "pip install" not in note
