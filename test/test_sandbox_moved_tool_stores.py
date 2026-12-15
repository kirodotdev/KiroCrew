"""A tool store its own variable moves is hidden wherever the tier hides its default.

Every live case plans against a tmp home with stand-in stores under a tmp root outside
it; nothing is read from the real home and no sandbox is launched. The planner cases
build their host from literals.
"""

from __future__ import annotations

import os
import sys

import pytest

from kiro_crew import sandbox, sandbox_plan

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX sandbox backends only")

_BACKENDS = (sandbox_plan.BACKEND_NAMESPACE, sandbox_plan.BACKEND_SEATBELT)

#: Each variable, the stores it names (relative to the tmp root, each variable's in a folder
#: of its own) and whether they are files.
_MOVED = {
    "GH_CONFIG_DIR": (("ghp/gh",), False),
    "XDG_CONFIG_HOME": (("xdgcfg/gh",), False),
    "AWS_CONFIG_FILE": (("awsalt/config",), True),
    "AWS_SHARED_CREDENTIALS_FILE": (("awsalt/credentials",), True),
    "KUBECONFIG": (("kubealt/config", "kubealt/other"), True),
    "DOCKER_CONFIG": (("dockerp/docker",), False),
    "CLOUDSDK_CONFIG": (("gcloudp/gcloud",), False),
}

#: The variables whose moved store each tier hides: those whose default it hides, but the
#: AWS pair under cc, which keeps ``~/.aws/config`` readable for its credential process.
_HIDDEN_BY_TIER = {
    "strict": set(_MOVED),
    "cc": {"KUBECONFIG", "DOCKER_CONFIG", "CLOUDSDK_CONFIG"},
    "standard": {"DOCKER_CONFIG", "CLOUDSDK_CONFIG"},
}


@pytest.fixture(autouse=True)
def _home(tmp_path, _floor_monkeypatch: pytest.MonkeyPatch) -> str:
    _floor_monkeypatch.setattr(sandbox, "_ssh_supports_accept_new", lambda: True)
    home = tmp_path / "home"
    home.mkdir()
    _floor_monkeypatch.setenv("HOME", str(home))
    for name in ("KIROCREW_POD", "KIROCREW_HOME", *_MOVED):
        _floor_monkeypatch.delenv(name, raising=False)
    # The config home stays a tmp folder (the floor's reason), at its default under home.
    _floor_monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    return str(home)


def _write(path: str) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("stand-in")
    return path


def _move_every_store(root, monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    stores: dict[str, list[str]] = {}
    for var, (rels, are_files) in _MOVED.items():
        paths = [str(root / rel) for rel in rels]
        for path in paths:
            if are_files:
                _write(path)
            else:
                os.makedirs(path, exist_ok=True)
        stores[var] = paths
        value = os.path.dirname(paths[0]) if var == "XDG_CONFIG_HOME" else os.pathsep.join(paths)
        monkeypatch.setenv(var, value)
    return stores


def _hidden(plan: sandbox_plan.ConfinementPlan) -> set[str]:
    return set(plan.sensitive_files)


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("tier", sorted(_HIDDEN_BY_TIER))
def test_a_moved_store_is_hidden_where_the_tier_hides_its_default(
    backend, tier, tmp_path, monkeypatch
) -> None:
    stores = _move_every_store(tmp_path.resolve() / "moved", monkeypatch)
    plan = sandbox._spawn_plan(backend, tier)
    hidden = _hidden(plan)
    for var, paths in stores.items():
        for path in paths:
            expected = var in _HIDDEN_BY_TIER[tier]
            assert (path in hidden) == expected, (backend, tier, var, path)
            if backend == sandbox_plan.BACKEND_SEATBELT:
                # A path rule: the folder above the store is guarded against rename.
                guarded = os.path.dirname(path) in plan.runtime_ancestor_guards
                assert guarded == expected, (tier, var, path)
    files = set(plan.files)
    for path in (*stores["AWS_CONFIG_FILE"], *stores["KUBECONFIG"]):
        assert (path in files) == (path in hidden), path
    # The variables stay in the child's environment: the tool still finds its store.
    for var in ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE", "KUBECONFIG"):
        assert not any(var.startswith(prefix) for prefix in plan.env_scrub_prefixes), var


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_spawn_that_reads_the_default_store_keeps_the_moved_one(
    backend, _home, tmp_path, monkeypatch
) -> None:
    stores = _move_every_store(tmp_path.resolve() / "moved", monkeypatch)
    aws_config = os.path.join(_home, ".aws", "config")
    docker = os.path.join(_home, ".docker")
    plan = sandbox._spawn_plan(
        backend, "strict", extra_expose_files=(aws_config,), extra_visible_dirs=(docker,)
    )
    hidden = _hidden(plan)
    for var in ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE", "DOCKER_CONFIG"):
        assert not set(stores[var]) & hidden, var
    for var in ("GH_CONFIG_DIR", "KUBECONFIG", "CLOUDSDK_CONFIG"):
        assert set(stores[var]) <= hidden, var


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("tier", sorted(_HIDDEN_BY_TIER))
def test_a_store_at_its_default_or_a_folder_holding_home_plans_as_unset(
    backend, tier, _home, tmp_path, monkeypatch
) -> None:
    aws_config = _write(os.path.join(_home, ".aws", "config"))
    # A real store named inside another row's hidden default.
    in_docker = _write(os.path.join(_home, ".docker", "kubeconfig"))
    unset = sandbox._spawn_plan(backend, tier)
    monkeypatch.setenv("GH_CONFIG_DIR", os.path.join(_home, ".config", "gh"))
    monkeypatch.setenv("XDG_CONFIG_HOME", os.path.join(_home, ".config"))
    monkeypatch.setenv("AWS_CONFIG_FILE", aws_config)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.path.join(_home, ".aws", "credentials"))
    kubeconfig = os.path.join(_home, ".kube", "config")
    monkeypatch.setenv("KUBECONFIG", os.pathsep.join((kubeconfig, in_docker)))
    monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path))
    monkeypatch.setenv("CLOUDSDK_CONFIG", os.sep)
    assert sandbox._spawn_plan(backend, tier) == unset


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("tier", sorted(_HIDDEN_BY_TIER))
def test_a_folder_store_linked_to_home_or_above_plans_as_unset(
    backend, tier, tmp_path, monkeypatch
) -> None:
    # $HOME as written is itself a link to the real home folder elsewhere.
    root = tmp_path.resolve()
    real_home = root / "b" / "home"
    real_home.mkdir(parents=True)
    (root / "a").mkdir()
    home = root / "a" / "home"
    home.symlink_to(real_home)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    unset = sandbox._spawn_plan(backend, tier)
    links = root / "links"
    links.mkdir()
    (links / "gh").symlink_to(home)
    (links / "docker").symlink_to(root)
    # Holds $HOME as written but not the folder it resolves to.
    (links / "gcloud").symlink_to(root / "a")
    monkeypatch.setenv("GH_CONFIG_DIR", str(links / "gh"))
    monkeypatch.setenv("DOCKER_CONFIG", str(links / "docker"))
    monkeypatch.setenv("CLOUDSDK_CONFIG", str(links / "gcloud"))
    assert sandbox._spawn_plan(backend, tier) == unset


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_special_file_or_the_wrong_kind_is_never_masked(backend, tmp_path, monkeypatch) -> None:
    folder = tmp_path / "a-folder"
    folder.mkdir()
    a_file = _write(str(tmp_path / "a-file"))
    unset = sandbox._spawn_plan(backend, "strict")
    monkeypatch.setenv("AWS_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.devnull)
    monkeypatch.setenv("KUBECONFIG", os.pathsep.join((os.devnull, str(folder))))
    monkeypatch.setenv("DOCKER_CONFIG", a_file)
    monkeypatch.setenv("GH_CONFIG_DIR", "relative/gh")
    plan = sandbox._spawn_plan(backend, "strict")
    assert plan == unset
    assert os.path.dirname(os.devnull) not in plan.runtime_ancestor_guards


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_store_not_there_yet_is_masked_by_seatbelt_only(backend, tmp_path, monkeypatch) -> None:
    unset = sandbox._spawn_plan(backend, "strict")
    absent = str(tmp_path.resolve() / "not-yet" / "gh")
    monkeypatch.setenv("GH_CONFIG_DIR", absent)
    plan = sandbox._spawn_plan(backend, "strict")
    if backend == sandbox_plan.BACKEND_NAMESPACE:
        assert plan == unset
    else:
        assert absent in plan.sensitive_dirs
        # A folder that does not exist is not guarded: the child may still create it.
        assert os.path.dirname(absent) not in plan.runtime_ancestor_guards


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_store_reached_through_a_link_is_masked_where_it_lives(
    backend, tmp_path, monkeypatch
) -> None:
    root = tmp_path.resolve()
    target = _write(str(root / "secrets" / "kubeconfig"))
    link = root / "mounted" / "config"
    link.parent.mkdir()
    link.symlink_to(target)
    monkeypatch.setenv("KUBECONFIG", str(link))
    monkeypatch.setenv("AWS_CONFIG_FILE", target)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", target)
    files = list(sandbox._spawn_plan(backend, "strict").files)
    assert files.count(target) == 1
    # Seatbelt matches a rule by path, so it names the link as well.
    assert (str(link) in files) == (backend == sandbox_plan.BACKEND_SEATBELT)


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_setting_that_climbs_out_of_a_link_is_masked_where_it_lands(
    backend, tmp_path, monkeypatch
) -> None:
    root = tmp_path.resolve()
    target = _write(str(root / "vault" / "credentials"))
    (root / "vault" / "session").mkdir()
    (root / "cfg").mkdir()
    (root / "cfg" / "current").symlink_to(root / "vault" / "session")
    # The kernel resolves the link before the ``..``, so this opens vault/credentials.
    climbing = str(root / "cfg" / "current" / os.pardir / "credentials")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", climbing)
    files = list(sandbox._spawn_plan(backend, "strict").files)
    assert files.count(target) == 1
    assert str(root / "cfg" / "credentials") not in files


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("tier", sorted(_HIDDEN_BY_TIER))
def test_a_store_named_inside_another_hidden_default_is_masked_where_it_lives(
    backend, tier, _home, tmp_path, monkeypatch
) -> None:
    outside = tmp_path.resolve() / "outside"
    (outside / "docker-store").mkdir(parents=True)
    # Each variable: the link it names inside another row's default, the store it reaches.
    links = {
        "DOCKER_CONFIG": (
            os.path.join(_home, ".config", "gcloud", "docker"),
            str(outside / "docker-store"),
        ),
        "KUBECONFIG": (
            os.path.join(_home, ".docker", "kubeconfig"),
            _write(str(outside / "kubeconfig")),
        ),
        # Not there yet: only Seatbelt holds a rule for it.
        "GH_CONFIG_DIR": (os.path.join(_home, ".docker", "gh"), str(outside / "gh-store")),
    }
    for var, (link, target) in links.items():
        os.makedirs(os.path.dirname(link), exist_ok=True)
        os.symlink(target, link)
        monkeypatch.setenv(var, link)
    hidden = _hidden(sandbox._spawn_plan(backend, tier))
    seatbelt = backend == sandbox_plan.BACKEND_SEATBELT
    for var, (link, target) in links.items():
        expected = var in _HIDDEN_BY_TIER[tier] and (seatbelt or var != "GH_CONFIG_DIR")
        assert (target in hidden) == expected, (backend, tier, var)
        # The link's own name sits under a default's mask already: no second rule for it.
        assert link not in hidden, (backend, tier, var)


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_store_a_linked_default_reaches_is_hidden_by_seatbelt_too(
    backend, _home, tmp_path, monkeypatch
) -> None:
    store = tmp_path.resolve() / "docker-store"
    store.mkdir()
    os.symlink(store, os.path.join(_home, ".docker"))
    unset = sandbox._spawn_plan(backend, "strict")
    monkeypatch.setenv("DOCKER_CONFIG", str(store))
    plan = sandbox._spawn_plan(backend, "strict")
    if backend == sandbox_plan.BACKEND_NAMESPACE:
        # The tier's mount over the link masks the folder it reaches already.
        assert plan == unset
    else:
        # A Seatbelt rule holds the entry as named, not the folder its link reaches.
        assert str(store) in plan.sensitive_dirs


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("spelling", ("file", "missing", "locked", "link"))
def test_a_setting_the_kernel_cannot_walk_masks_nothing(
    backend, spelling, request, tmp_path, monkeypatch
) -> None:
    root = tmp_path.resolve()
    landing = _write(str(root / "config"))
    # realpath steps a ``..`` past a file (ENOTDIR), a missing name (ENOENT) or a folder
    # it may not search (EACCES), the value's own or a link target's; the open fails.
    value = str(root / spelling / os.pardir / "config")
    if spelling == "file":
        _write(str(root / "file"))
    elif spelling == "locked":
        if os.geteuid() == 0:
            pytest.skip("root searches a mode-000 folder")
        (root / "locked").mkdir()
        os.chmod(root / "locked", 0)
        request.addfinalizer(lambda: os.chmod(root / "locked", 0o700))
    elif spelling == "link":
        (root / "kube").symlink_to(os.path.join("retired", os.pardir, "config"))
        value = str(root / "kube")
    unset = sandbox._spawn_plan(backend, "strict")
    monkeypatch.setenv("KUBECONFIG", value)
    plan = sandbox._spawn_plan(backend, "strict")
    assert plan == unset
    assert landing not in plan.files
    assert landing not in plan.runtime_ancestor_guards


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_slash_after_a_file_masks_nothing_and_after_a_folder_still_hides_it(
    backend, tmp_path, monkeypatch
) -> None:
    root = tmp_path.resolve()
    a_file = _write(str(root / "kubeconfig"))
    unset = sandbox._spawn_plan(backend, "strict")
    # The tool's own open fails with ENOTDIR on both, though normpath drops a trailing ``/``.
    for value in (a_file + os.sep, os.path.join(a_file, "child")):
        monkeypatch.setenv("KUBECONFIG", value)
        plan = sandbox._spawn_plan(backend, "strict")
        assert plan == unset, value
        assert a_file not in plan.runtime_ancestor_guards, value
    folder = root / "gcloud"
    folder.mkdir()
    monkeypatch.setenv("CLOUDSDK_CONFIG", str(folder) + os.sep)
    assert str(folder) in _hidden(sandbox._spawn_plan(backend, "strict"))


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_go_tool_s_setting_is_masked_where_its_text_cleaning_lands(
    backend, tmp_path, monkeypatch
) -> None:
    root = tmp_path.resolve()
    (root / "vault" / "session").mkdir(parents=True)
    (root / "vault" / "docker-store").mkdir()
    (root / "cfg" / "docker-store").mkdir(parents=True)
    (root / "cfg" / "current").symlink_to(root / "vault" / "session")
    # Docker cleans ``current/..`` away as text, so this opens cfg/docker-store.
    climbing = str(root / "cfg" / "current" / os.pardir / "docker-store")
    monkeypatch.setenv("DOCKER_CONFIG", climbing)
    hidden = _hidden(sandbox._spawn_plan(backend, "strict"))
    assert str(root / "cfg" / "docker-store") in hidden
    assert str(root / "vault" / "docker-store") not in hidden


def test_seatbelt_guards_an_existing_moved_store_itself_against_rename(
    tmp_path, monkeypatch
) -> None:
    root = tmp_path.resolve()
    kubeconfig = _write(str(root / "kube" / "config"))
    docker = root / "docker"
    docker.mkdir()
    absent = root / "ghp" / "gh"
    absent.parent.mkdir()
    monkeypatch.setenv("KUBECONFIG", kubeconfig)
    monkeypatch.setenv("DOCKER_CONFIG", str(docker))
    monkeypatch.setenv("GH_CONFIG_DIR", str(absent))
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_SEATBELT, "strict")
    guards = plan.runtime_ancestor_guards
    assert kubeconfig in guards and str(docker) in guards
    # A deny on the absent name would stop the tool creating its store.
    assert str(absent) in plan.sensitive_dirs and str(absent) not in guards
    assert str(absent.parent) in guards


def _probe(path: str) -> sandbox_plan.CarveoutProbe:
    return sandbox_plan.CarveoutProbe(raw=path, lexical=path, canonical=path, is_dir=True)


#: An operator's write exception around a moved store: its folder, the store, inside it.
_EXCEPTIONS = ("/w/p", "/w/p/gh", "/w/p/gh/x")


@pytest.mark.parametrize("exception", _EXCEPTIONS)
def test_an_operator_exception_holding_a_moved_store_keeps_it_masked(exception: str) -> None:
    host = sandbox_plan.PlanHost(
        home="/home/u",
        moved_store_dirs=("/w/p/gh",),
        moved_store_files=("/w/p/credentials",),
        operator_readonly_probes=(_probe("/w"),),
        operator_exception_probes=(_probe(exception),),
    )
    plan = sandbox_plan.plan_confinement(sandbox_plan.SandboxRequest(tier="strict"), host)
    assert plan.operator_writable == (exception,)
    assert [r for r in plan.refusals if r.kind == "operator"] == []
    assert "/w/p/gh" in plan.sensitive_dirs
    assert "/w/p/credentials" in plan.files


@pytest.mark.parametrize("exception", _EXCEPTIONS)
def test_an_operator_exception_holding_a_moved_store_seatbelt_denies_after_it(
    exception: str,
) -> None:
    from kiro_crew.sandbox_seatbelt import render_seatbelt_profile

    host = sandbox_plan.PlanHost(
        home="/home/u",
        moved_store_dirs=("/w/p/gh",),
        moved_store_files=("/w/p/credentials",),
        operator_readonly_probes=(_probe("/w"),),
        operator_exception_probes=(_probe(exception),),
    )
    request = sandbox_plan.SandboxRequest(tier="strict", backend=sandbox_plan.BACKEND_SEATBELT)
    plan = sandbox_plan.plan_confinement(request, host)
    assert plan.operator_writable == (exception,)
    assert [r for r in plan.refusals if r.kind == "operator"] == []
    profile = render_seatbelt_profile(plan)
    allowed = profile.index(f'(allow file-write* (subpath "{exception}"))')
    assert profile.index('(deny file-read* (subpath "/w/p/gh"))') > allowed
    assert profile.index('(deny file-read* (literal "/w/p/credentials"))') > allowed
