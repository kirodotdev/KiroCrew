"""The dashboard skill catalog is read without a resolver round trip per skill.

``GET /api/skills`` gives each package row whose leaf name another file shares the
key the agent catalog offers for its file. It walked every package root for that,
making two sensitive-path decisions per skill folder (each a round trip to the
``mc-pathres`` pool), so a host with a few hundred package skills paid thousands of
round trips per call. Pinned here:

* every entry and every ``SKILL.md`` is still decided, by the canonical path the
  walk already resolved, inline with no pool submission; only a link or junction
  is also sent to the pool by its listed spelling, before it is resolved;
* the listing gives the same rows and keys as main's walk, which sends every entry's
  listed spelling and every ``SKILL.md`` target to the pool;
* rows alone under their leaf name are not looked up at all.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from conftest import make_dir_link, requires_symlinks
from kiro_crew import security
from kiro_crew.dashboard.handlers import _shared
from kiro_crew.dashboard.handlers import _shared_skill_catalog as catalog_module
from kiro_crew.platform.defaults import DefaultMcpToolingProvider


@pytest.fixture(autouse=True)
def _isolate(tmp_path, _floor_monkeypatch):
    from kiro_crew.platform.context import current_context

    current_context()
    data_home = tmp_path / "kirocrew_skills"
    data_home.mkdir()
    _floor_monkeypatch.setattr(_shared, "skills_dir", lambda: data_home)
    _floor_monkeypatch.setattr(_shared.Path, "home", lambda: tmp_path)
    with patch.object(_shared.KiroCrewConfig, "load", side_effect=FileNotFoundError):
        yield


@pytest.fixture
def pool_submissions(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every path handed to the ``mc-pathres`` pool, passed through to it."""
    calls: list[str] = []
    real = security.paths._run_resolution_bounded

    def counting(expanded, *args, **kwargs):
        calls.append(expanded)
        return real(expanded, *args, **kwargs)

    monkeypatch.setattr(security.paths, "_run_resolution_bounded", counting)
    return calls


def _skills(root: Path, names: list[str]) -> None:
    for name in names:
        (root / name).mkdir(parents=True, exist_ok=True)
        (root / name / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")


def _package_roots(monkeypatch: pytest.MonkeyPatch, *roots: Path) -> list[Path]:
    for root in roots:
        root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(DefaultMcpToolingProvider, "extra_skills", lambda self: list(roots))
    return list(roots)


def _asked_about_inside(root: Path, submissions: list[str]) -> list[str]:
    """Submissions naming a path below *root*, under either of its spellings."""
    spellings = {str(root), os.path.realpath(root)}
    return [
        path
        for path in submissions
        if any(path.startswith(spelling + os.sep) for spelling in spellings)
    ]


def _walked_files() -> dict[Path, str]:
    """``{canonical SKILL.md: first key}`` from the full walk, as the listing keys rows."""
    files: dict[Path, str] = {}
    for key, skill_md in _shared.package_skill_catalog().items():
        files.setdefault(Path(os.path.realpath(skill_md)), key)
    return files


def test_the_walk_sends_no_plain_skill_folder_to_the_resolver_pool(
    tmp_path, monkeypatch, pool_submissions
):
    (root,) = _package_roots(monkeypatch, tmp_path / "edition" / "skills")
    _skills(root, [f"skill-{i}" for i in range(6)])
    _skills(root / "testing", ["one", "two"])

    catalog = _shared.package_skill_catalog()

    assert sorted(catalog) == sorted(
        [f"package/skill-{i}" for i in range(6)] + ["package/testing/one", "package/testing/two"]
    )
    assert _asked_about_inside(root, pool_submissions) == []


def test_a_folder_linked_inside_the_root_is_asked_about_on_its_own(
    tmp_path, monkeypatch, pool_submissions
):
    (root,) = _package_roots(monkeypatch, tmp_path / "edition" / "skills")
    _skills(root, ["real"])
    make_dir_link(root / "alias", root / "real")

    catalog = _shared.package_skill_catalog()

    assert {"package/real", "package/alias"} <= set(catalog)
    assert str(root / "alias") in _asked_about_inside(root, pool_submissions)


@requires_symlinks
def test_a_skill_md_linked_to_a_crew_secret_is_still_left_out(
    tmp_path, monkeypatch, pool_submissions
):
    (root,) = _package_roots(monkeypatch, tmp_path / "edition" / "skills")
    _skills(root, ["plain"])
    crew_home = Path(os.environ["KIROCREW_HOME"])
    crew_home.mkdir(parents=True, exist_ok=True)
    secret = crew_home / ".env"
    secret.write_text("TOKEN=leaked\n", encoding="utf-8")
    (root / "leak").mkdir()
    (root / "leak" / "SKILL.md").symlink_to(secret)

    catalog = _shared.package_skill_catalog()

    assert "package/leak" not in catalog
    assert "package/plain" in catalog


def _row(root: Path, rel: str) -> dict[str, str]:
    return {
        "key": f"package/{rel}",
        "name": rel.rsplit("/", 1)[-1],
        "source": "package",
        "path": str(root / rel / "SKILL.md"),
    }


def test_colliding_rows_take_the_walks_keys(tmp_path, monkeypatch):
    roots = _package_roots(monkeypatch, tmp_path / "p1" / "skills", tmp_path / "p2" / "skills")
    for root in roots:
        _skills(root, ["shared-skill"])
    expected = _walked_files()
    loader = SimpleNamespace(list_skills=lambda: [], catalog_project_skills=lambda _p: [])
    monkeypatch.setattr(_shared, "list_kiro_skills", lambda: [])

    listed = _shared.collect_skills_blocking(
        loader, [_row(root, "shared-skill") for root in roots], project_dir=None
    )

    package_rows = [r for r in listed if r["source"] == "package"]
    assert len({r["key"] for r in package_rows}) == 2
    for row in package_rows:
        assert row["key"] == expected[Path(os.path.realpath(row["path"]))]


def test_rows_alone_under_their_leaf_are_not_looked_up(tmp_path, monkeypatch):
    roots = _package_roots(monkeypatch, tmp_path / "p1" / "skills", tmp_path / "p2" / "skills")
    _skills(roots[0], ["one"])
    _skills(roots[1], ["two"])
    loader = SimpleNamespace(list_skills=lambda: [], catalog_project_skills=lambda _p: [])
    monkeypatch.setattr(_shared, "list_kiro_skills", lambda: [])

    def no_walk(*_a, **_k):
        raise AssertionError("the package roots were walked")

    def no_resolve(*_a, **_k):
        raise AssertionError("a row alone under its leaf was resolved")

    monkeypatch.setattr(_shared, "package_skill_catalog", no_walk)
    monkeypatch.setattr(_shared, "resolved_skill_file", no_resolve)
    listed = _shared.collect_skills_blocking(
        loader, [_row(roots[0], "one"), _row(roots[1], "two")], project_dir=None
    )

    assert sorted(r["key"] for r in listed if r["source"] == "package") == [
        "package/one",
        "package/two",
    ]


# ── The listing equals the full checked walk for every tree shape ──
#
# The reference is main's walk: every entry treated as a link, so its listed
# spelling goes to the pool, and every resolved path decided by ``is_sensitive_path``
# on the pool rather than inline. Each shape is listed both ways from the same rows,
# and the two listings and package catalogs must be equal.


def _shape_plain(tmp_path, monkeypatch):
    (root,) = _package_roots(monkeypatch, tmp_path / "edition" / "skills")
    _skills(root, ["alpha", "beta", "cat/one", "cat/two", "d1/d2/leaf"])
    _skills(root, ["d1/d2/d3/too-deep"])
    (root / "not-a-skill").mkdir()
    _skills(root, [".hidden/inside"])


def _shape_same_path_in_two_roots(tmp_path, monkeypatch):
    roots = _package_roots(monkeypatch, tmp_path / "p1" / "skills", tmp_path / "p2" / "skills")
    for root in roots:
        _skills(root, ["shared", "Pkg/nested", "d1/d2/d3/too-deep", ".hidden/inside"])
    _skills(roots[0], ["only-first"])
    _skills(roots[1], ["only-second"])


def _shape_same_leaf_under_other_folders(tmp_path, monkeypatch):
    roots = _package_roots(
        monkeypatch, tmp_path / "p1" / "skills", tmp_path / "p2" / "skills", tmp_path / "p3"
    )
    _skills(roots[0], ["a/leaf", "solo"])
    _skills(roots[1], ["b/leaf", "leaf"])
    _skills(roots[2], ["leaf", "c/d/leaf"])


def _shape_a_root_that_is_missing(tmp_path, monkeypatch):
    roots = _package_roots(monkeypatch, tmp_path / "p1" / "skills", tmp_path / "p2" / "skills")
    _skills(roots[0], ["shared"])
    _skills(roots[1], ["shared"])
    gone = tmp_path / "gone" / "skills"
    monkeypatch.setattr(DefaultMcpToolingProvider, "extra_skills", lambda self: [*roots, gone])


def _shape_a_skill_md_that_is_a_folder(tmp_path, monkeypatch):
    roots = _package_roots(monkeypatch, tmp_path / "p1" / "skills", tmp_path / "p2" / "skills")
    _skills(roots[0], ["shared"])
    _skills(roots[1], ["shared"])
    (roots[1] / "odd" / "SKILL.md").mkdir(parents=True)
    _skills(roots[0], ["odd"])


def _shape_hardlinked_copies(tmp_path, monkeypatch):
    roots = _package_roots(monkeypatch, tmp_path / "p1" / "skills", tmp_path / "p2" / "skills")
    _skills(roots[0], ["shared"])
    (roots[1] / "shared").mkdir()
    try:
        os.link(roots[0] / "shared" / "SKILL.md", roots[1] / "shared" / "SKILL.md")
    except OSError:
        pytest.skip("no hard links on this filesystem")


def _shape_tmp_name(tmp_path, monkeypatch):
    roots = _package_roots(monkeypatch, tmp_path / "p1" / "skills", tmp_path / "p2" / "skills")
    _skills(roots[0], ["shared", "build.tmp/shared", "Upper.TMP"])
    _skills(roots[1], ["shared"])


def _shape_a_name_the_gate_expands(tmp_path, monkeypatch):
    roots = _package_roots(monkeypatch, tmp_path / "p1" / "skills", tmp_path / "p2" / "skills")
    os_home = tmp_path / "oshome"
    monkeypatch.setenv("KIROCREW_OS_HOME", str(os_home))
    _skills(os_home / ".ssh", ["keys"])
    # The gate reads "$PERF15_AWAY" as the path its value names, inside ~/.ssh.
    monkeypatch.setenv("PERF15_AWAY", "../../oshome/.ssh/keys")
    _skills(roots[0], ["shared", "$PERF15_AWAY", "100%PERF15_AWAY%"])
    _skills(roots[1], ["shared"])


def _shape_a_root_holding_a_secret(tmp_path, monkeypatch):
    roots = _package_roots(monkeypatch, tmp_path / "p1" / "skills", tmp_path / "p2" / "skills")
    (roots[0] / "oshome").mkdir()
    monkeypatch.setenv("KIROCREW_OS_HOME", str(roots[0] / "oshome"))
    _skills(roots[0], ["shared", "one"])
    _skills(roots[1], ["shared"])


def _shape_a_root_inside_another(tmp_path, monkeypatch):
    outer = tmp_path / "edition" / "skills"
    roots = _package_roots(monkeypatch, outer, outer / "inner")
    _skills(roots[0], ["shared"])
    _skills(roots[1], ["shared", "nested"])


def _shape_a_core_root_with_a_package_folder(tmp_path, monkeypatch):
    roots = _package_roots(monkeypatch, tmp_path / "p1" / "skills", tmp_path / "p2" / "skills")
    _skills(roots[0], ["shared", "solo"])
    _skills(roots[1], ["shared"])
    # The core root claims a key one package root holds alone, and a shared one.
    _skills(_shared.skills_dir() / "package", ["shared", "solo"])


def _shape_a_root_inside_a_secret(tmp_path, monkeypatch):
    os_home = tmp_path / "oshome"
    monkeypatch.setenv("KIROCREW_OS_HOME", str(os_home))
    roots = _package_roots(monkeypatch, os_home / ".ssh" / "skills", tmp_path / "p2" / "skills")
    _skills(roots[0], ["shared"])
    _skills(roots[1], ["shared"])


def _shape_a_linked_folder(tmp_path, monkeypatch):
    roots = _package_roots(monkeypatch, tmp_path / "p1" / "skills", tmp_path / "p2" / "skills")
    _skills(roots[0], ["shared"])
    _skills(tmp_path / "elsewhere", ["shared"])
    make_dir_link(roots[1] / "shared", tmp_path / "elsewhere" / "shared")
    make_dir_link(roots[0] / "alias", roots[0] / "shared")


def _shape_a_linked_skill_md(tmp_path, monkeypatch):
    roots = _package_roots(monkeypatch, tmp_path / "p1" / "skills", tmp_path / "p2" / "skills")
    _skills(roots[0], ["shared"])
    _skills(tmp_path / "outside", ["shared"])
    (roots[1] / "shared").mkdir()
    (roots[1] / "shared" / "SKILL.md").symlink_to(tmp_path / "outside" / "shared" / "SKILL.md")


def _shape_a_skill_md_linked_to_a_secret(tmp_path, monkeypatch):
    roots = _package_roots(monkeypatch, tmp_path / "p1" / "skills", tmp_path / "p2" / "skills")
    _skills(roots[0], ["shared"])
    _skills(roots[1], ["shared"])
    crew_home = Path(os.environ["KIROCREW_HOME"])
    crew_home.mkdir(parents=True, exist_ok=True)
    (crew_home / ".env").write_text("TOKEN=leaked\n", encoding="utf-8")
    (roots[1] / "leak").mkdir()
    (roots[1] / "leak" / "SKILL.md").symlink_to(crew_home / ".env")
    _skills(roots[0], ["leak"])


def _shape_a_linked_root(tmp_path, monkeypatch):
    real = tmp_path / "real-root"
    _skills(real, ["shared", "cat/leaf"])
    make_dir_link(tmp_path / "linked", real)
    roots = _package_roots(monkeypatch, tmp_path / "linked", tmp_path / "p2" / "skills")
    _skills(roots[1], ["shared", "leaf"])


def _shape_a_root_and_its_alias(tmp_path, monkeypatch):
    real = tmp_path / "real-root"
    _skills(real, ["shared"])
    make_dir_link(tmp_path / "alias-root", real)
    roots = _package_roots(monkeypatch, real, tmp_path / "alias-root", tmp_path / "p3")
    _skills(roots[2], ["shared"])


SHAPES = [
    pytest.param(_shape_plain, id="plain"),
    pytest.param(_shape_same_path_in_two_roots, id="same-path-two-roots"),
    pytest.param(_shape_same_leaf_under_other_folders, id="same-leaf-other-folders"),
    pytest.param(_shape_a_root_that_is_missing, id="missing-root"),
    pytest.param(_shape_a_skill_md_that_is_a_folder, id="skill-md-folder"),
    pytest.param(_shape_hardlinked_copies, id="hardlinked-copies"),
    pytest.param(_shape_tmp_name, id="tmp-name"),
    pytest.param(_shape_a_name_the_gate_expands, id="expanded-name"),
    pytest.param(_shape_a_root_holding_a_secret, id="root-holds-secret"),
    pytest.param(_shape_a_root_inside_another, id="nested-roots"),
    pytest.param(_shape_a_core_root_with_a_package_folder, id="core-package-folder"),
    pytest.param(_shape_a_root_inside_a_secret, id="root-inside-secret"),
    pytest.param(_shape_a_linked_folder, id="linked-folder"),
    pytest.param(_shape_a_linked_skill_md, id="linked-skill-md", marks=requires_symlinks),
    pytest.param(
        _shape_a_skill_md_linked_to_a_secret, id="secret-skill-md", marks=requires_symlinks
    ),
    pytest.param(_shape_a_linked_root, id="linked-root"),
    pytest.param(_shape_a_root_and_its_alias, id="root-and-alias"),
]


def _package_rows() -> list[dict[str, str]]:
    """One ``package/<rel>`` row per ``SKILL.md`` file under each package root."""
    rows: list[dict[str, str]] = []
    for root in DefaultMcpToolingProvider().extra_skills():
        for current, dirs, files in os.walk(root, followlinks=True):
            rel = Path(current).relative_to(root)
            dirs[:] = sorted(d for d in dirs if not d.startswith(".")) if len(rel.parts) < 4 else []
            if "SKILL.md" in files and rel.parts:
                rows.append(
                    {
                        "key": f"package/{rel.as_posix()}",
                        "name": rel.name,
                        "source": "package",
                        "path": str(Path(current) / "SKILL.md"),
                    }
                )
    return rows


def _listed(rows: list[dict[str, str]]) -> tuple[list[dict], dict[str, Path]]:
    loader = SimpleNamespace(list_skills=lambda: [], catalog_project_skills=lambda _p: [])
    listing = _shared.collect_skills_blocking(loader, copy.deepcopy(rows), project_dir=None)
    return listing, _shared.package_skill_catalog()


@pytest.mark.parametrize("build", SHAPES)
def test_the_listing_equals_the_checked_walk(tmp_path, monkeypatch, build):
    monkeypatch.setattr(_shared, "list_kiro_skills", lambda: [])
    build(tmp_path, monkeypatch)
    rows = _package_rows()
    assert rows, "the shape built no package rows"

    listing, catalog = _listed(rows)
    with monkeypatch.context() as checked:
        checked.setattr(_shared, "is_link_or_junction", lambda _entry: True)
        checked.setattr(_shared, "is_sensitive_canonical_path", security.is_sensitive_path)
        reference_listing, reference_catalog = _listed(rows)

    assert listing == reference_listing
    assert catalog == reference_catalog


def test_colliding_copies_are_rekeyed_in_the_listing(tmp_path, monkeypatch):
    # Positive control for the comparison above: the colliding rows really are
    # rekeyed, so equality is not two untouched listings.
    monkeypatch.setattr(_shared, "list_kiro_skills", lambda: [])
    _shape_same_path_in_two_roots(tmp_path, monkeypatch)

    listing, _catalog = _listed(_package_rows())

    keys = [row["key"] for row in listing if row["source"] == "package"]
    assert sum(":" in key for key in keys) == 4


# ── Links the walk's own lstat did not see ──


@requires_symlinks
def test_a_link_the_lstat_missed_is_still_asked_about_once_resolved(tmp_path, monkeypatch):
    # A folder swapped for a link after its lstat reaches the walk as no link. The
    # canonical path it resolves to is decided, so it is refused there.
    os_home = tmp_path / "oshome"
    monkeypatch.setenv("KIROCREW_OS_HOME", str(os_home))
    # The folder is the only sensitive part: its SKILL.md links to a plain file, so
    # only the folder's own decision keeps it out.
    (tmp_path / "plain.md").write_text("# plain\n", encoding="utf-8")
    (os_home / ".ssh" / "evil").mkdir(parents=True)
    (os_home / ".ssh" / "evil" / "SKILL.md").symlink_to(tmp_path / "plain.md")
    user_root = tmp_path / ".kiro" / "skills"
    _skills(user_root, ["ok"])
    (user_root / "leak").symlink_to(os_home / ".ssh" / "evil", target_is_directory=True)
    monkeypatch.setattr(catalog_module, "is_link_or_junction", lambda _entry: False)

    found: dict[str, Path] = {}
    _shared._walk_skill_root("kiro-user/", user_root, found, {})

    assert "kiro-user/ok" in found
    assert "kiro-user/leak" not in found


def test_a_name_the_gate_expands_into_a_secret_is_left_out(tmp_path, monkeypatch):
    _shape_a_name_the_gate_expands(tmp_path, monkeypatch)

    catalog = _shared.package_skill_catalog()

    assert "package/$PERF15_AWAY" not in catalog
    assert sum(key.endswith(":shared") for key in catalog) == 2


# ── A listed file is gated again when it is read ──


def test_a_listed_skill_file_named_a_secret_later_is_refused_when_read(tmp_path, monkeypatch):
    # The listing only names files; serving one asks the live gate again, so a file
    # that becomes a target after it was listed is not read.
    from kiro_crew.agent_sdk import kas_machine

    skill = tmp_path / "edition" / "skills" / "leak"
    _skills(skill.parent, ["leak"])
    monkeypatch.setattr(kas_machine, "fenced_token_path", lambda: "")
    content, _err = _shared.read_skill_file(skill, "SKILL.md")
    assert "# leak" in content

    monkeypatch.setattr(kas_machine, "fenced_token_path", lambda: str(skill / "SKILL.md"))
    content, err = _shared.read_skill_file(skill, "SKILL.md")

    assert err == "access denied"
    assert "# leak" not in content


# ── The machine token file is refused in every skill root ──


class _Slot:
    def __init__(self, project: Path | None):
        self.project = str(project) if project else ""
        self.total_messages = 1
        self.workspace = "default"


class _State:
    """Minimal DashboardState stand-in with one chat slot on *project*."""

    def __init__(self, project: Path | None = None):
        self._slots = {"chat-1": _Slot(project)}


def _user_root(tmp_path, _monkeypatch) -> tuple[Path, str]:
    return tmp_path / ".kiro" / "skills", "kiro-user/"


def _workspace_root(tmp_path, _monkeypatch) -> tuple[Path, str]:
    return tmp_path / "proj" / ".kiro" / "skills", "kiro-workspace/"


def _package_root(tmp_path, monkeypatch) -> tuple[Path, str]:
    (root,) = _package_roots(monkeypatch, tmp_path / "edition" / "skills")
    return root, "package/"


SKILL_ROOTS = [
    pytest.param(_user_root, id="user-root"),
    pytest.param(_workspace_root, id="workspace-root"),
    pytest.param(_package_root, id="package-root"),
]


@pytest.mark.parametrize("make_root", SKILL_ROOTS)
def test_a_skill_md_named_as_the_token_file_is_refused(tmp_path, monkeypatch, make_root):
    from kiro_crew.agent_sdk import kas_machine

    root, prefix = make_root(tmp_path, monkeypatch)
    _skills(root, ["plain", "leak"])
    monkeypatch.setattr(kas_machine, "fenced_token_path", lambda: str(root / "leak" / "SKILL.md"))
    state = _State(tmp_path / "proj")
    agent = tmp_path / ".kiro" / "agents" / "a.json"

    catalog = _shared.enumerate_skill_catalog(state, "chat-1")
    _applied, unknown, _uris, _snapshot = _shared.apply_skill_mapping(
        {"resources": []}, agent, state, [f"{prefix}leak"], "chat-1"
    )

    assert f"{prefix}plain" in catalog
    assert f"{prefix}leak" not in catalog
    assert unknown == [f"{prefix}leak"]


@requires_symlinks
@pytest.mark.parametrize("make_root", SKILL_ROOTS)
def test_a_skill_md_linked_to_the_token_file_is_refused(tmp_path, monkeypatch, make_root):
    from kiro_crew.agent_sdk import kas_machine

    root, prefix = make_root(tmp_path, monkeypatch)
    _skills(root, ["plain"])
    token = tmp_path / "secure" / "token"
    token.parent.mkdir(parents=True)
    token.write_text("machine-token\n", encoding="utf-8")
    (root / "leak").mkdir()
    (root / "leak" / "SKILL.md").symlink_to(token)
    monkeypatch.setattr(kas_machine, "fenced_token_path", lambda: str(token))

    catalog = _shared.enumerate_skill_catalog(_State(tmp_path / "proj"), "chat-1")

    assert f"{prefix}plain" in catalog
    assert f"{prefix}leak" not in catalog


@pytest.mark.parametrize("token_configured", [False, True], ids=["no-token", "token"])
def test_no_skill_md_goes_to_the_resolver_pool(
    tmp_path, monkeypatch, pool_submissions, token_configured
):
    from kiro_crew.agent_sdk import kas_machine

    (root,) = _package_roots(monkeypatch, tmp_path / "edition" / "skills")
    _skills(root, ["one", "cat/two"])
    token = str(tmp_path / "secure" / "t") if token_configured else ""
    monkeypatch.setattr(kas_machine, "fenced_token_path", lambda: token)

    catalog = _shared.package_skill_catalog()

    assert {"package/one", "package/cat/two"} <= set(catalog)
    assert _asked_about_inside(root, pool_submissions) == []


# ── A spelling the gate expands is resolved by the gate, as on main ──


def _secret_home(tmp_path, monkeypatch, home: Path) -> Path:
    """Make *home* the OS home the gate fences, with an ``.ssh/inner`` folder in it."""
    (home / ".ssh" / "inner").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("KIROCREW_OS_HOME", str(home))
    return home / ".ssh"


def test_a_variable_folder_name_that_climbs_through_a_link_is_refused(tmp_path, monkeypatch):
    # The expansion reaches ~/.ssh only through the hop link, which only resolving the
    # expanded spelling follows.
    ssh = _secret_home(tmp_path, monkeypatch, tmp_path / "oshome")
    (root,) = _package_roots(monkeypatch, tmp_path / "edition" / "skills")
    make_dir_link(tmp_path / "edition" / "hop", ssh)
    monkeypatch.setenv("PERF15_HOP", os.path.join("..", "hop", "inner"))
    _skills(root, ["plain", "$PERF15_HOP"])

    catalog = _shared.package_skill_catalog()

    assert "package/plain" in catalog
    assert "package/$PERF15_HOP" not in catalog


@requires_symlinks
def test_a_skill_md_linked_into_a_variable_folder_that_climbs_through_a_link_is_refused(
    tmp_path, monkeypatch
):
    ssh = _secret_home(tmp_path, monkeypatch, tmp_path / "oshome")
    (root,) = _package_roots(monkeypatch, tmp_path / "edition" / "skills")
    make_dir_link(tmp_path / "hop", ssh)
    monkeypatch.setenv("PERF15_HOP", os.path.join("..", "hop", "inner"))
    _skills(tmp_path / "elsewhere", ["$PERF15_HOP"])
    _skills(root, ["kept"])
    (root / "plain").mkdir()
    (root / "plain" / "SKILL.md").symlink_to(tmp_path / "elsewhere" / "$PERF15_HOP" / "SKILL.md")

    catalog = _shared.package_skill_catalog()

    assert "package/kept" in catalog
    assert "package/plain" not in catalog


def test_a_variable_folder_name_under_a_linked_root_is_judged_by_its_listed_spelling(
    tmp_path, monkeypatch
):
    # The root is spelled through a link whose depth differs from its real path, as a
    # symlinked home is. The same climb lands on ~/.ssh from the listed spelling and
    # somewhere harmless from the real one; main judges the listed spelling.
    real_home = tmp_path / "deep" / "er" / "home"
    real_home.mkdir(parents=True)
    home = tmp_path / "h"
    make_dir_link(home, real_home)
    ssh = home / ".ssh"
    (ssh / "inner").mkdir(parents=True)
    # The gate anchors the logical home's own spelling, as a symlinked $HOME is spelled.
    monkeypatch.setattr(_shared.Path, "home", lambda: home)
    (root,) = _package_roots(monkeypatch, home / "skills")
    # Climb to the drive root from the listed spelling, then name ~/.ssh from there.
    climb = os.path.join(*([".."] * (len(root.parts) - 1)))
    monkeypatch.setenv("PERF15_PROBE", os.path.join(climb, os.path.relpath(ssh, root.anchor)))
    _skills(root, ["plain", "$PERF15_PROBE"])

    catalog = _shared.package_skill_catalog()

    assert "package/plain" in catalog
    assert "package/$PERF15_PROBE" not in catalog


def test_the_gate_names_the_spellings_it_expands(monkeypatch):
    monkeypatch.setenv("PERF15_SET", "value")
    assert security.gate_expands_spelling(os.path.join("a", "$PERF15_SET"))
    assert security.gate_expands_spelling(os.path.join("~", "a"))
    assert not security.gate_expands_spelling(os.path.join("a", "plain"))
