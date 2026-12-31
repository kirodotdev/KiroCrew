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


def _moved_stores():
    # Imported on use, so a tree without the module still collects this file and its
    # tests fail one by one.
    from kiro_crew import sandbox_moved_stores

    return sandbox_moved_stores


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


#: A governance policy the plan can read, for a file at the live data home's policy name.
_POLICY = '{"version": 1, "boot": {}}'


def _write(path: str, text: str = "stand-in") -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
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
            # gh opens GH_CONFIG_DIR, set here too, so the XDG folder is not its store.
            expected = var in _HIDDEN_BY_TIER[tier] and var != "XDG_CONFIG_HOME"
            assert (path in hidden) == expected, (backend, tier, var, path)
            # On Seatbelt a rename of the folder above would carry the store out of its rule.
            if backend == sandbox_plan.BACKEND_SEATBELT:
                guarded = os.path.dirname(path) in plan.runtime_ancestor_guards
                assert guarded == expected, (backend, tier, var, path)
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
def test_an_enforced_harness_mask_alone_hides_no_moved_store_at_standard(
    backend, _home, tmp_path, monkeypatch
) -> None:
    stores = _move_every_store(tmp_path.resolve() / "moved", monkeypatch)
    aws = os.path.join(_home, ".aws")
    kube = os.path.join(_home, ".kube", "config")
    moved = {*stores["AWS_CONFIG_FILE"], *stores["AWS_SHARED_CREDENTIALS_FILE"]}
    moved |= set(stores["KUBECONFIG"])
    # The standard tier hides neither default; an enforced harness's own mask on them
    # leaves the moved stores as readable as the tier alone does.
    assert not moved & _hidden(sandbox._spawn_plan(backend, "standard"))
    masked = sandbox._spawn_plan(backend, "standard", extra_hidden_dirs=(aws, kube))
    assert not moved & _hidden(masked)
    assert not moved & set(masked.files)


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("tier", ["standard", "strict"])
def test_a_caller_window_does_not_reopen_a_moved_store(
    backend, tier, _home, tmp_path, monkeypatch
) -> None:
    vault = tmp_path.resolve() / "vault"
    shared = vault / "shared"
    aws = _write(str(shared / "config"))
    docker = str(shared / "docker")
    os.makedirs(docker)
    monkeypatch.setenv("AWS_CONFIG_FILE", aws)
    monkeypatch.setenv("DOCKER_CONFIG", docker)
    plan = sandbox._spawn_plan(
        backend,
        tier,
        extra_hidden_dirs=(str(vault),),
        extra_readonly_windows=(str(shared),),
    )
    # Each store the tier hides keeps its own mask inside the caller's, so the window over
    # them is refused.
    hidden = _hidden(plan)
    assert docker in hidden
    assert (aws in hidden) == (tier == "strict")
    assert str(shared) not in set(plan.readonly_windows)


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_store_inside_another_default_the_spawn_lifts_is_masked_on_its_own(
    backend, _home, monkeypatch
) -> None:
    azure = os.path.realpath(os.path.join(_home, ".azure"))
    store = os.path.join(azure, "docker")
    os.makedirs(store)
    monkeypatch.setenv("DOCKER_CONFIG", store)
    # The Azure mask holds it, so it is not listed again.
    assert store not in _hidden(sandbox._spawn_plan(backend, "standard"))
    # An Azure tool's spawn lifts that mask; the Docker store stays hidden.
    lifted = sandbox._spawn_plan(backend, "standard", extra_visible_dirs=(azure,))
    assert store in _hidden(lifted)
    assert (azure in lifted.runtime_ancestor_guards) == (backend == sandbox_plan.BACKEND_SEATBELT)


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_store_in_a_private_window_inside_a_default_keeps_its_own_mask(
    backend, _home, monkeypatch
) -> None:
    window = os.path.join(_home, ".kiro", "crew", "scratch", "0123abcd")  # a session's own
    kube = _write(os.path.join(window, "kubeconfig"))
    docker = os.path.join(window, "docker")
    os.makedirs(docker)
    monkeypatch.setenv("KUBECONFIG", kube)
    monkeypatch.setenv("DOCKER_CONFIG", docker)
    plan = sandbox._spawn_plan(backend, "strict", extra_private_dirs=(window,))
    assert {kube, docker} <= _hidden(plan)
    # Linux re-masks a folder inside the window it binds; Seatbelt refuses that window.
    assert (window in plan.windows) == (backend == sandbox_plan.BACKEND_NAMESPACE)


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
def test_gh_s_xdg_folder_is_masked_only_while_its_own_setting_is_empty(
    backend, tmp_path, monkeypatch
) -> None:
    xdg_store = str(tmp_path.resolve() / "xdgcfg" / "gh")
    gh_store = str(tmp_path.resolve() / "ghp" / "gh")
    for path in (xdg_store, gh_store):
        os.makedirs(path)
    monkeypatch.setenv("XDG_CONFIG_HOME", os.path.dirname(xdg_store))
    monkeypatch.setenv("GH_CONFIG_DIR", "")
    assert xdg_store in _hidden(sandbox._spawn_plan(backend, "strict"))
    monkeypatch.setenv("GH_CONFIG_DIR", gh_store)
    hidden = _hidden(sandbox._spawn_plan(backend, "strict"))
    assert gh_store in hidden
    assert xdg_store not in hidden


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_store_on_the_data_home_or_holding_it_plans_as_unset(
    backend, _home, tmp_path, monkeypatch
) -> None:
    shared = tmp_path.resolve() / "shared"
    crew = shared / "crew"
    profiles = crew / "profiles"
    profiles.mkdir(parents=True)
    policy = _write(str(crew / "security_policy.json"), _POLICY)
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    unset = sandbox._spawn_plan(backend, "strict")
    links = tmp_path.resolve() / "links"
    links.mkdir()
    (links / "docker").symlink_to(profiles)
    (links / "kube").symlink_to(policy)
    monkeypatch.setenv("DOCKER_CONFIG", str(links / "docker"))
    monkeypatch.setenv("KUBECONFIG", str(links / "kube"))
    # A shared folder that holds the relocated data home.
    monkeypatch.setenv("CLOUDSDK_CONFIG", str(shared))
    assert sandbox._spawn_plan(backend, "strict") == unset


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_spawn_folder_inside_a_moved_store_leaves_it_masked(
    backend, tmp_path, monkeypatch
) -> None:
    store = tmp_path.resolve() / "ghp" / "gh"
    (store / "sub").mkdir(parents=True)
    monkeypatch.setenv("GH_CONFIG_DIR", str(store))
    plan = sandbox._spawn_plan(backend, "strict", project_folder=str(store / "sub"))
    assert str(store) in _hidden(plan)


def _logged(caplog, words: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if words in r.getMessage()]


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_hidden_moved_store_is_logged_once_per_tier_by_its_setting_s_name_alone(
    backend, tmp_path, monkeypatch, caplog
) -> None:
    store = tmp_path.resolve() / "moved-docker"
    store.mkdir()
    monkeypatch.setenv("DOCKER_CONFIG", str(store))
    monkeypatch.setenv("CLOUDSDK_CONFIG", str(tmp_path.resolve() / "not-there"))
    # Two kubeconfigs, one of them in the project: the tool still works with that one.
    repo = tmp_path.resolve() / "moved-repo"
    kube = [_write(str(repo / "kubeconfig")), _write(str(tmp_path.resolve() / "moved-kube"))]
    monkeypatch.setenv("KUBECONFIG", os.pathsep.join(kube))

    def lines(tier: str) -> list[str]:
        caplog.clear()
        assert str(store) in _hidden(sandbox._spawn_plan(backend, tier, project_folder=str(repo)))
        assert not _logged(caplog, "cannot see its project")
        return _logged(caplog, "If a tool looks signed out there")

    # The standard tier keeps the kubeconfig readable, so its one line names Docker's.
    (standard,) = lines("standard")
    assert "At the standard sandbox level" in standard and "DOCKER_CONFIG" in standard
    strict = lines("strict")
    assert all("At the strict sandbox level" in line for line in strict), strict
    assert [[n for n in _MOVED if n in x] for x in strict] == [["DOCKER_CONFIG"], ["KUBECONFIG"]]
    assert not [line for line in (standard, *strict) if str(tmp_path) in line or "moved-" in line]
    assert lines("standard") == lines("strict") == []


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_project_inside_a_hidden_moved_store_is_logged_once_and_lifts_nothing(
    backend, tmp_path, monkeypatch, caplog
) -> None:
    store = tmp_path.resolve() / "moved" / "docker"
    project = store / "sub" / "app"
    project.mkdir(parents=True)
    beside = tmp_path.resolve() / "moved" / "docker-2" / "app"  # the store's name as a prefix
    beside.mkdir(parents=True)
    kube = _write(str(tmp_path.resolve() / "moved" / "kube" / "config"))
    monkeypatch.setenv("DOCKER_CONFIG", str(store))
    monkeypatch.setenv("KUBECONFIG", kube)

    def lines(folder: str) -> list[str]:
        caplog.clear()
        assert str(store) in _hidden(sandbox._spawn_plan(backend, "strict", project_folder=folder))
        return _logged(caplog, "cannot see its project")

    for elsewhere in ("", str(beside), os.path.dirname(kube)):
        assert lines(elsewhere) == [], elsewhere
    # A spawn that is to see the project hides no store around it, so it names no setting for
    # that store and leaves the line to a later one that does.
    caplog.clear()
    _moved_stores()._NOTED.clear()
    plan = sandbox._spawn_plan(
        backend, "strict", project_folder=str(project), extra_visible_dirs=(str(project),)
    )
    assert str(store) not in _hidden(plan) and not _logged(caplog, "DOCKER_CONFIG")
    (line,) = lines(str(project))
    assert "DOCKER_CONFIG" in line and "strict" in line
    assert str(tmp_path) not in line and "moved" not in line
    assert lines(str(project)) == []
    # Reached through a link, the project is as hidden.
    _moved_stores()._NOTED.clear()
    (tmp_path / "linked").symlink_to(project)
    assert len(lines(str(tmp_path / "linked"))) == 1


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_store_inside_the_spawn_s_project_folder_plans_as_unset_unless_a_link_leads_there(
    backend, tmp_path, monkeypatch, _home
) -> None:
    # git there would see masked files deleted; a link in a folder the user can write could
    # be the agent's, and a folder holding $HOME would lift every store under it.
    repo = tmp_path.resolve() / "repo"
    docker = str(repo / "deploy" / "docker")
    _write(os.path.join(docker, "config.json"))
    kube = _write(str(repo / "deploy" / "kubeconfig"))
    unset = sandbox._spawn_plan(backend, "strict", project_folder=str(repo))
    monkeypatch.setenv("DOCKER_CONFIG", docker)
    monkeypatch.setenv("KUBECONFIG", kube)
    assert sandbox._spawn_plan(backend, "strict", project_folder=str(repo)) == unset
    (tmp_path / "linked").symlink_to(repo)
    plan = sandbox._spawn_plan(backend, "strict", project_folder=str(tmp_path / "linked"))
    assert {docker, kube} <= _hidden(plan)
    (tmp_path.resolve() / "via").symlink_to(repo / "deploy")
    monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path.resolve() / "via" / "docker"))
    assert docker in _hidden(sandbox._spawn_plan(backend, "strict", project_folder=str(repo)))
    store = _write(os.path.join(_home, "work", "kubeconfig"))
    monkeypatch.setenv("KUBECONFIG", store)
    for folder in (_home, str(tmp_path)):
        plan = sandbox._spawn_plan(backend, "strict", project_folder=folder)
        assert os.path.realpath(store) in _hidden(plan), folder


@pytest.fixture
def casefold(monkeypatch: pytest.MonkeyPatch) -> None:
    """A case-insensitive filesystem's one folder under two spellings, on any filesystem.

    Each step the real read reaches stands in keyed by its folded name. A name that is not
    there, or a link, still reads as nothing, and a file with a second name as no file.
    """
    sandbox_moved_stores = _moved_stores()
    real_identities = sandbox_moved_stores._identities
    folded: dict[str, int] = {}

    def identities(path: str) -> tuple[tuple[int, int] | None, ...] | None:
        found = real_identities(path)
        if found is None:
            return None
        names = [name for name in path.split(os.sep) if name and name != os.curdir]
        steps = [os.sep, *(os.sep + os.sep.join(names[: i + 1]) for i in range(len(names)))]
        assert len(steps) == len(found), (path, found)
        keys = (os.path.normpath(step).casefold() for step in steps)
        return tuple(
            None if step is None else (0, folded.setdefault(key, len(folded)))
            for step, key in zip(found, keys)
        )

    monkeypatch.setattr(sandbox_moved_stores, "_identities", identities)


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_store_in_the_project_folder_under_another_spelling_of_it_plans_as_unset(
    backend, tmp_path, monkeypatch, _home, casefold
) -> None:
    root = tmp_path.resolve()
    opened = root / "Repo"
    opened.mkdir()
    docker = str(root / "repo" / "deploy" / "docker")
    _write(os.path.join(docker, "config.json"))
    kube = _write(str(root / "repo" / "deploy" / "kubeconfig"))
    unset = sandbox._spawn_plan(backend, "strict", project_folder=str(opened))
    monkeypatch.setenv("DOCKER_CONFIG", docker)
    monkeypatch.setenv("KUBECONFIG", kube)
    assert sandbox._spawn_plan(backend, "strict", project_folder=str(opened)) == unset
    if backend == sandbox_plan.BACKEND_SEATBELT:
        missing = str(root / "repo" / "deploy" / "other")
        monkeypatch.setenv("DOCKER_CONFIG", missing)
        plan = sandbox._spawn_plan(backend, "strict", project_folder=str(opened))
        assert missing in _hidden(plan)
    # $HOME under another spelling is still a folder holding $HOME: no lift. (On a
    # case-insensitive filesystem, such as macOS's, that name is $HOME itself.)
    (root / "HOME").mkdir(exist_ok=True)
    store = _write(os.path.join(_home, "work", "kubeconfig"))
    monkeypatch.setenv("KUBECONFIG", store)
    plan = sandbox._spawn_plan(backend, "strict", project_folder=str(root / "HOME"))
    assert os.path.realpath(store) in _hidden(plan)


#: Each existing path check, laid out with one folder under two spellings.
_ONE_FOLDER_TWO_SPELLINGS = (
    "project-file-named-twice",
    "private-window",
    "readonly-window",
    "readonly-window-in-store",
    "policy-in-store",
    "policy-link-in-store",
    "store-is-policy",
)


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("site", _ONE_FOLDER_TWO_SPELLINGS)
def test_one_folder_under_two_spellings_counts_as_itself_at_every_existing_path_check(
    backend, site, _home, tmp_path, monkeypatch, casefold
) -> None:
    root = tmp_path.resolve()
    os.makedirs(os.path.join(_home, ".kiro", "crew"), exist_ok=True)
    if site == "project-file-named-twice":
        # A tracked file with a backup's second name still lies in the folders above it.
        repo = root / "Repo"
        repo.mkdir()
        kube = _write(str(root / "repo" / "deploy" / "kubeconfig"))
        (root / "backup").mkdir()
        os.link(kube, root / "backup" / "kubeconfig")
        unset = sandbox._spawn_plan(backend, "strict", project_folder=str(repo))
        monkeypatch.setenv("KUBECONFIG", kube)
        assert sandbox._spawn_plan(backend, "strict", project_folder=str(repo)) == unset
    elif site == "private-window":
        # Linux re-hides a mask inside a window it binds by the window's spelling.
        scratch = os.path.join(_home, ".kiro", "crew", "scratch")
        window = os.path.join(scratch, "AbCd")
        os.makedirs(window)
        docker = os.path.join(scratch, "abcd", "docker")
        os.makedirs(docker, exist_ok=True)
        monkeypatch.setenv("DOCKER_CONFIG", docker)
        monkeypatch.setenv("KUBECONFIG", _write(os.path.join(scratch, "abcd", "kubeconfig")))
        plan = sandbox._spawn_plan(backend, "strict", extra_private_dirs=(window,))
        spelled = {
            os.path.join(os.path.realpath(window), leaf) for leaf in ("docker", "kubeconfig")
        }
        assert spelled <= _hidden(plan)
        assert (window in plan.windows) == (backend == sandbox_plan.BACKEND_NAMESPACE)
    elif site == "readonly-window":
        # A caller's read-only window over a moved store folder is refused under any
        # spelling; a file store in it is masked on top, under the window's spelling.
        vault = root / "vault"
        window = str(vault / "Shared")
        os.makedirs(window)
        docker = str(vault / "shared" / "docker")
        os.makedirs(docker, exist_ok=True)
        aws = _write(str(vault / "shared" / "config"))
        monkeypatch.setenv("DOCKER_CONFIG", docker)
        monkeypatch.setenv("AWS_CONFIG_FILE", aws)
        plan = sandbox._spawn_plan(
            backend,
            "strict",
            extra_hidden_dirs=(str(vault),),
            extra_readonly_windows=(window,),
        )
        assert window not in set(plan.readonly_windows)
        assert {os.path.join(window, leaf) for leaf in ("docker", "config")} <= _hidden(plan)
    elif site == "readonly-window-in-store":
        # ... also one inside a moved store folder: it would reopen part of that store.
        vault = root / "vault"
        window = str(vault / "Shared" / "docker" / "contexts")
        os.makedirs(window)
        docker = str(vault / "shared" / "docker")
        os.makedirs(docker, exist_ok=True)
        monkeypatch.setenv("DOCKER_CONFIG", docker)
        plan = sandbox._spawn_plan(
            backend,
            "strict",
            extra_hidden_dirs=(str(vault),),
            extra_readonly_windows=(window,),
        )
        assert window not in set(plan.readonly_windows)
        assert str(vault / "Shared" / "docker") in _hidden(plan)
    elif site in ("policy-in-store", "policy-link-in-store"):
        # The plan keeps a carve-out only under the store's own spelling, so the policy's
        # file, or its link, is carved out under that spelling.
        store = str(root / "Config")
        os.makedirs(store, exist_ok=True)
        if site == "policy-in-store":
            variable, policy = "KIROCREW_SECURITY_POLICY", str(root / "config" / "policy.json")
            _write(policy, _POLICY)
        else:
            variable, policy = "KIROCREW_ADMISSION_POLICY", str(root / "config" / "adm.json")
            os.makedirs(os.path.dirname(policy), exist_ok=True)
            os.symlink(_write(str(root / "outside" / "adm.json"), _POLICY), policy)
        monkeypatch.setenv(variable, policy)
        monkeypatch.setenv("DOCKER_CONFIG", store)
        plan = sandbox._spawn_plan(backend, "strict")
        if backend == sandbox_plan.BACKEND_SEATBELT:
            assert store in plan.sensitive_dirs
            spelled = os.path.join(store, os.path.basename(policy))
            assert _policy_kept_readable(plan, backend, store, spelled)
        else:
            assert _policy_kept_readable(plan, backend, store, policy)
    else:
        monkeypatch.setenv("KIROCREW_SECURITY_POLICY", _write(str(root / "policy.json"), _POLICY))
        kube = _write(str(root / "Policy.json"), _POLICY)
        unset = sandbox._spawn_plan(backend, "strict")
        monkeypatch.setenv("KUBECONFIG", kube)
        assert sandbox._spawn_plan(backend, "strict") == unset


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_project_folder_swapped_for_a_link_after_its_walk_leaves_an_outside_store_masked(
    backend, tmp_path, monkeypatch
) -> None:
    sandbox_moved_stores = _moved_stores()
    # The agent makes a folder in its project, starts a sub-agent there and swaps that
    # folder for a link onto a store outside the project right after the plan walked it:
    # a later read through the link would take the store for the project folder.
    root = tmp_path.resolve()
    sub = root / "project" / "sub"
    sub.mkdir(parents=True)
    store = root / "creds" / "docker"
    _write(str(store / "config.json"))
    monkeypatch.setenv("DOCKER_CONFIG", str(store))
    plan_targets = sandbox_moved_stores._moved_store_targets
    swapped: list[str] = []

    def swap_after_the_project_walk(*args, walk, **kwargs):
        def walk_then_swap(value: str) -> tuple[list[str], bool, str | None]:
            walked = walk(value)
            if value == str(sub) and not swapped:
                swapped.append(value)
                sub.rename(root / "project" / "away")  # rename-ok: the agent's swap racing the plan
                sub.symlink_to(store)
            return walked

        return plan_targets(*args, walk=walk_then_swap, **kwargs)

    monkeypatch.setattr(sandbox_moved_stores, "_moved_store_targets", swap_after_the_project_walk)
    plan = sandbox._spawn_plan(backend, "strict", project_folder=str(sub))
    assert swapped
    assert os.path.realpath(store) in _hidden(plan)


def test_an_identity_is_read_only_through_folders_and_one_named_file(tmp_path) -> None:
    sandbox_moved_stores = _moved_stores()
    # A link on the way, or a file with a second name, would let two places read as one;
    # that file still lies in the folders above it.
    root = tmp_path.resolve()
    one = _write(str(root / "a" / "one"))
    assert sandbox_moved_stores._identities(one) is not None
    folder = sandbox_moved_stores._identities(str(root / "a"))
    assert folder is not None
    (root / "link").symlink_to(root / "a")
    assert sandbox_moved_stores._identities(str(root / "link" / "one")) is None
    assert sandbox_moved_stores._identities(str(root / "link")) is None
    os.link(one, str(root / "two"))
    named_twice = sandbox_moved_stores._identities(one)
    assert named_twice is not None and named_twice[-1] is None and named_twice[:-1] == folder
    assert sandbox_moved_stores._identities(str(root / "missing")) is None


def test_an_identity_is_read_through_a_folder_one_may_only_search(tmp_path) -> None:
    sandbox_moved_stores = _moved_stores()
    # The kernel's own walk needs only search permission on a folder on the way.
    if not hasattr(os, "O_PATH") or os.geteuid() == 0:
        pytest.skip("needs O_PATH, and root reads a folder whatever its mode")
    root = tmp_path.resolve()
    _write(str(root / "a" / "one"))
    os.chmod(root / "a", 0o100)
    try:
        assert sandbox_moved_stores._identities(str(root / "a" / "one")) is not None
    finally:
        # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
        os.chmod(root / "a", 0o700)


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_store_inside_the_data_home_that_holds_no_seal_is_still_masked(
    backend, tmp_path, monkeypatch
) -> None:
    # As a pod's own code-hosting folder sits in its data home.
    crew = tmp_path.resolve() / "podcrew"
    store = crew / ".config" / "gh"
    store.mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.setenv("GH_CONFIG_DIR", str(store))
    assert str(store) in _hidden(sandbox._spawn_plan(backend, "strict"))


#: A name the agent can create, made a link to a store its own variable names directly:
#: ``(name under home, variable, store is a file)``.
_PLANTED = {
    # A shell start file, sealed read-only at strict once it exists.
    "start-file": (".bash_login", "GH_CONFIG_DIR", False),
    # The data-home spelling not in use, while the live one is ``~/.kiro/crew``.
    "unused-home": (".kirocrew", "GH_CONFIG_DIR", False),
    # A governance file nothing created ahead of time.
    "missing-ceiling": (".kiro/crew/security_policy.json", "AWS_SHARED_CREDENTIALS_FILE", True),
    # kiro-cli's folder, absent while the data home lives elsewhere.
    "absent-kiro": (".kiro", "GH_CONFIG_DIR", False),
}


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("planted", sorted(_PLANTED))
def test_a_name_the_agent_plants_as_a_link_leaves_a_named_store_masked(
    backend, planted, _home, tmp_path, monkeypatch
) -> None:
    rel, var, is_file = _PLANTED[planted]
    store = tmp_path.resolve() / "stores" / "store"
    if is_file:
        _write(str(store), _POLICY)  # read as the policy through the planted link
    else:
        store.mkdir(parents=True)
    if rel == ".kiro":
        (tmp_path / "crew").mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path.resolve() / "crew"))
    else:
        os.makedirs(os.path.join(_home, ".kiro", "crew"), exist_ok=True)
    link = os.path.join(_home, rel)
    os.makedirs(os.path.dirname(link), exist_ok=True)
    os.symlink(store, link)
    monkeypatch.setenv(var, str(store))
    assert str(store) in _hidden(sandbox._spawn_plan(backend, "strict"))


#: An absent ceiling the agent creates as a link: ``(its name under the home, what the
#: link reaches)``, relative to the store's real folder, or ``None`` for ``/``.
_PLANTED_CEILINGS = {
    "dangling": (".kiro/crew/security_policy.json", "gh/x"),
    # Neither precreated nor sealed while absent, so the name is the agent's to create.
    "to-the-store": (".kiro/crew/crons.json", "gh"),
    "to-the-root": (".kiro/crew/crons.json", None),
    # kiro-cli's registry is a ceiling as named and as resolved, the link's target.
    "registry-to-the-store": (".kiro/settings/mcp.json", "gh"),
    "registry-to-the-root": (".kiro/settings/mcp.json", None),
    # The kernel stops at the missing name; realpath steps its ``..`` onto the real folder.
    "hooks-past-a-missing-name": (".kiro/hooks", "nonexistent/.."),
    "registry-past-a-missing-name": (".kiro/settings/mcp.json", "nonexistent/.."),
}


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("planted", sorted(_PLANTED_CEILINGS))
def test_an_absent_ceiling_planted_as_a_link_leaves_a_linked_store_masked(
    backend, planted, _home, tmp_path, monkeypatch
) -> None:
    # The setting reaches the store through the person's own link, so ceilings are checked.
    real = tmp_path.resolve() / "sync-real"
    (real / "gh").mkdir(parents=True)
    (tmp_path.resolve() / "sync").symlink_to(real)
    os.makedirs(os.path.join(_home, ".kiro", "crew"), exist_ok=True)
    name, target = _PLANTED_CEILINGS[planted]
    os.makedirs(os.path.dirname(os.path.join(_home, name)), exist_ok=True)
    os.symlink(os.sep if target is None else real / target, os.path.join(_home, name))
    monkeypatch.setenv("GH_CONFIG_DIR", str(tmp_path.resolve() / "sync" / "gh"))
    plan = sandbox._spawn_plan(backend, "strict")
    hidden = str(real / "gh") in _hidden(plan)
    if backend == sandbox_plan.BACKEND_SEATBELT and planted.startswith("registry-to-"):
        # Seatbelt write-denies the registry's name and what a link there reaches, so
        # no writer that profile confines can make that link: it is trusted.
        assert os.path.join(_home, name) in plan.readonly
        assert os.path.realpath(os.path.join(_home, name)) in plan.readonly
        assert not hidden
    else:
        assert hidden


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("leaf", ("crons.json", "app_admission.json"))
def test_an_absent_crew_leaf_planted_under_a_linked_kiro_folder_leaves_a_linked_store_masked(
    backend, leaf, _home, tmp_path, monkeypatch
) -> None:
    # The person's dotfiles hold kiro-cli's folder; Seatbelt write-denies a crew-home leaf
    # only as ``~/.kiro/crew`` spells it, so the agent can create it through the link.
    dotfiles = tmp_path.resolve() / "dotfiles" / "kiro"
    (dotfiles / "crew").mkdir(parents=True)
    os.symlink(dotfiles, os.path.join(_home, ".kiro"))
    real = tmp_path.resolve() / "sync-real"
    (real / "gh").mkdir(parents=True)
    (tmp_path.resolve() / "sync").symlink_to(real)
    os.symlink(os.sep, os.path.join(_home, ".kiro", "crew", leaf))
    monkeypatch.setenv("GH_CONFIG_DIR", str(tmp_path.resolve() / "sync" / "gh"))
    plan = sandbox._spawn_plan(backend, "strict")
    assert str(real / "gh") in _hidden(plan)
    if backend == sandbox_plan.BACKEND_SEATBELT:
        assert os.path.join(_home, ".kiro", "crew", leaf) in plan.readonly
        assert str(dotfiles / "crew" / leaf) not in plan.readonly


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("planted", ("crew/crons.json", "agents"))
def test_a_link_onto_another_name_s_resolved_seal_its_walk_misses_leaves_a_store_masked(
    backend, planted, _home, tmp_path, monkeypatch
) -> None:
    # A crew-home leaf, or kiro-cli's agents tree sealed as ``~/.kiro/agents`` alone: the
    # agent creates either through the person's linked ``~/.kiro``.
    dotfiles = tmp_path.resolve() / "dotfiles" / "kiro"
    (dotfiles / "crew").mkdir(parents=True)
    os.symlink(dotfiles, os.path.join(_home, ".kiro"))
    real = tmp_path.resolve() / "sync-real"
    (real / "gh").mkdir(parents=True)
    (tmp_path.resolve() / "sync").symlink_to(real)
    # The person's hooks link: the kernel stops at the missing name, while realpath steps
    # its ``..`` onto the real folder, so the hooks seal's resolved copy is that folder.
    os.symlink(real / "nonexistent" / "..", dotfiles / "hooks")
    os.symlink(real, dotfiles / planted)
    monkeypatch.setenv("GH_CONFIG_DIR", str(tmp_path.resolve() / "sync" / "gh"))
    plan = sandbox._spawn_plan(backend, "strict")
    assert str(real / "gh") in _hidden(plan)
    if backend == sandbox_plan.BACKEND_SEATBELT:
        assert str(real) in plan.readonly


def test_kiro_cli_s_internal_settings_linked_onto_a_store_file_leaves_the_store_masked(
    _home, tmp_path, monkeypatch
) -> None:
    # A person's folder at that name is not sealed, so the agent may swap it for this link;
    # the file it reaches is then sealed as resolved, which earns it no trust.
    dotfiles = tmp_path.resolve() / "dotfiles" / "kiro"
    (dotfiles / "settings").mkdir(parents=True)
    os.symlink(dotfiles, os.path.join(_home, ".kiro"))
    real = tmp_path.resolve() / "sync-real"
    (tmp_path.resolve() / "sync").symlink_to(real)
    os.symlink(
        _write(str(real / "gh" / "hosts.yml")), dotfiles / "settings" / "amazon-internal.json"
    )
    monkeypatch.setenv("GH_CONFIG_DIR", str(tmp_path.resolve() / "sync" / "gh"))
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_SEATBELT, "strict")
    assert str(real / "gh" / "hosts.yml") in plan.readonly
    assert str(real / "gh") in _hidden(plan)


#: kiro-cli's files under the person's linked ``~/.kiro``: ``(name under it, variable set
#: to a link onto it, whether Seatbelt seals what the name reaches)``.
_LINKED_KIRO_CEILINGS = {
    "agents": ("agents", "DOCKER_CONFIG", False),
    "hooks": ("hooks", "DOCKER_CONFIG", True),
    "registry": ("settings/mcp.json", "KUBECONFIG", True),
}


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("ceiling", sorted(_LINKED_KIRO_CEILINGS))
def test_a_store_link_onto_kiro_cli_s_file_under_a_linked_kiro_folder_is_trusted_where_sealed(
    backend, ceiling, _home, tmp_path, monkeypatch
) -> None:
    dotfiles = tmp_path.resolve() / "dotfiles" / "kiro"
    (dotfiles / "crew").mkdir(parents=True)
    os.symlink(dotfiles, os.path.join(_home, ".kiro"))
    rel, var, resolved_sealed = _LINKED_KIRO_CEILINGS[ceiling]
    target = str(dotfiles / rel)
    if var == "KUBECONFIG":
        _write(target, '{"mcpServers": {}}')
    else:
        os.makedirs(target)
    links = tmp_path.resolve() / "links"
    links.mkdir()
    (links / "store").symlink_to(os.path.join(_home, ".kiro", rel))
    monkeypatch.setenv(var, str(links / "store"))
    plan = sandbox._spawn_plan(backend, "strict")
    # Trusted through the person's link only where Seatbelt write-denies what it reaches;
    # the agents tree is sealed as ``~/.kiro/agents`` alone.
    trusted = backend == sandbox_plan.BACKEND_SEATBELT and resolved_sealed
    assert (target in _hidden(plan)) == (not trusted)
    if backend == sandbox_plan.BACKEND_SEATBELT:
        assert (target in plan.readonly) == resolved_sealed


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_ceiling_swapped_for_a_link_between_two_reads_leaves_a_linked_store_masked(
    backend, _home, tmp_path, monkeypatch
) -> None:
    real = tmp_path.resolve() / "sync-real"
    (real / "gh").mkdir(parents=True)
    (tmp_path.resolve() / "sync").symlink_to(real)
    os.makedirs(os.path.join(_home, ".kiro", "crew"), exist_ok=True)
    ceiling = _write(str(tmp_path.resolve() / "policies" / "policy.json"), _POLICY)
    monkeypatch.setenv("KIROCREW_SECURITY_POLICY", ceiling)
    readlink = os.readlink
    swapped: list[str] = []

    def swap_after_the_first_read(path, *args, **kwargs):
        # The plan's first read of the name sees it as it was, not a link; the agent's
        # swap lands right after, so any later read of any kind sees a link to the store.
        if os.fspath(path) != ceiling or swapped:
            return readlink(path, *args, **kwargs)
        swapped.append(ceiling)
        try:
            return readlink(path, *args, **kwargs)
        finally:
            os.unlink(ceiling)
            os.symlink(real / "gh", ceiling)

    monkeypatch.setattr(os, "readlink", swap_after_the_first_read)
    monkeypatch.setenv("GH_CONFIG_DIR", str(tmp_path.resolve() / "sync" / "gh"))
    assert str(real / "gh") in _hidden(sandbox._spawn_plan(backend, "strict"))
    assert swapped


#: kiro-cli's files in place: ``(name under home, variable set to a link onto it)``.
_KIRO_CEILINGS = {
    "agents": (".kiro/agents", "DOCKER_CONFIG"),
    "hooks": (".kiro/hooks", "DOCKER_CONFIG"),
    "registry": (".kiro/settings/mcp.json", "KUBECONFIG"),
}


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("ceiling", sorted(_KIRO_CEILINGS))
def test_a_store_link_onto_kiro_cli_s_file_in_place_leaves_it_unmasked(
    backend, ceiling, _home, tmp_path, monkeypatch
) -> None:
    rel, var = _KIRO_CEILINGS[ceiling]
    target = os.path.join(_home, rel)
    if var == "KUBECONFIG":
        _write(target, '{"mcpServers": {}}')
    else:
        os.makedirs(target)
    # A ceiling the agent may create, planted onto the file too, trusts nothing of it.
    crew = os.path.join(_home, ".kiro", "crew")
    os.makedirs(crew)
    os.symlink(target, os.path.join(crew, "crons.json"))
    links = tmp_path.resolve() / "links"
    links.mkdir()
    (links / "store").symlink_to(target)
    monkeypatch.setenv(var, str(links / "store"))
    assert os.path.realpath(target) not in _hidden(sandbox._spawn_plan(backend, "strict"))


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_store_link_onto_kiro_cli_s_permission_rules_leaves_their_seal_in_place(
    backend, _home, tmp_path, monkeypatch
) -> None:
    from kiro_crew.security.paths_lists import _KIRO_PERMISSION_RULE_LEAVES

    # The agent re-points a store it can write onto a rule folder and a rule file.
    roots = os.path.join(_home, ".kiro", "workspace-roots")
    os.makedirs(roots)
    rules = _write(os.path.join(_home, ".kiro", "settings", "permissions.yaml"), "rules: []\n")
    links = tmp_path.resolve() / "links"
    links.mkdir()
    (links / "docker").symlink_to(roots)
    (links / "kube").symlink_to(rules)
    monkeypatch.setenv("DOCKER_CONFIG", str(links / "docker"))
    monkeypatch.setenv("KUBECONFIG", str(links / "kube"))
    plan = sandbox._spawn_plan(
        backend, "strict", permission_rule_leaves=_KIRO_PERMISSION_RULE_LEAVES
    )
    for path in (roots, rules):
        assert not {path, os.path.realpath(path)} & _hidden(plan)
        assert path in plan.readonly


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_store_inside_what_a_linked_permission_rule_name_reaches_is_masked(
    backend, _home, tmp_path, monkeypatch
) -> None:
    from kiro_crew.security.paths_lists import _KIRO_PERMISSION_RULE_LEAVES

    # Made while the switch was off: the rule folder's name is a link onto a folder
    # outside ``~/.kiro`` that holds a store, which a store link the agent owns reaches.
    outside = tmp_path.resolve() / "outside"
    (outside / "docker").mkdir(parents=True)
    os.makedirs(os.path.join(_home, ".kiro"))
    os.symlink(outside, os.path.join(_home, ".kiro", "workspace-roots"))
    links = tmp_path.resolve() / "links"
    links.mkdir()
    (links / "docker").symlink_to(outside / "docker")
    monkeypatch.setenv("DOCKER_CONFIG", str(links / "docker"))
    plan = sandbox._spawn_plan(
        backend, "strict", permission_rule_leaves=_KIRO_PERMISSION_RULE_LEAVES
    )
    assert str(outside / "docker") in _hidden(plan)


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_ceiling_linked_out_of_the_data_home_is_masked_through_a_store_link(
    backend, _home, tmp_path, monkeypatch
) -> None:
    crew = os.path.join(_home, ".kiro", "crew")
    os.makedirs(crew, exist_ok=True)
    synced = tmp_path.resolve() / "synced"
    (synced / "profiles").mkdir(parents=True)
    policy = _write(str(synced / "security_policy.json"), _POLICY)
    os.symlink(synced / "profiles", os.path.join(crew, "profiles"))
    os.symlink(policy, os.path.join(crew, "security_policy.json"))
    unset = sandbox._spawn_plan(backend, "strict")
    links = tmp_path.resolve() / "links"
    links.mkdir()
    (links / "docker").symlink_to(synced / "profiles")
    (links / "kube").symlink_to(policy)
    monkeypatch.setenv("DOCKER_CONFIG", str(links / "docker"))
    monkeypatch.setenv("KUBECONFIG", str(links / "kube"))
    stores = {str(synced / "profiles"), policy}
    assert not stores & _hidden(unset)
    plan = sandbox._spawn_plan(backend, "strict")
    # What a ceiling's link reaches is the agent's to replace, so it unmasks no store.
    assert stores <= _hidden(plan)
    if backend == sandbox_plan.BACKEND_SEATBELT:
        # Seatbelt write-denies the ceilings' names, never what their links reach.
        assert {os.path.join(crew, "profiles"), os.path.join(crew, "security_policy.json")} <= set(
            plan.readonly
        )
        assert not stores & set(plan.readonly)


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("variable", ("KIROCREW_SECURITY_POLICY", "KIROCREW_ADMISSION_POLICY"))
@pytest.mark.parametrize("through_link", (False, True))
def test_a_store_link_the_agent_may_have_made_onto_a_policy_file_is_masked_on_seatbelt_alone(
    backend, variable, through_link, _home, tmp_path, monkeypatch
) -> None:
    os.makedirs(os.path.join(_home, ".kiro", "crew"), exist_ok=True)
    policy = _write(str(tmp_path.resolve() / "policies" / "policy.json"), _POLICY)
    named = policy
    if through_link:
        # Named through a replaceable link, it still counts: the first plan reached it.
        (tmp_path.resolve() / "named").symlink_to(tmp_path.resolve() / "policies")
        named = str(tmp_path.resolve() / "named" / "policy.json")
    monkeypatch.setenv(variable, named)
    links = tmp_path.resolve() / "links"
    links.mkdir()
    # The store's setting names a path not there yet; the agent links it onto the file, so
    # a later write of the tool's credentials through that name would land in the policy.
    # Linux leaves that file to its own seal.
    (links / "kube").symlink_to(policy)
    monkeypatch.setenv("KUBECONFIG", str(links / "kube"))
    plan = sandbox._spawn_plan(backend, "strict")
    if backend == sandbox_plan.BACKEND_SEATBELT:
        assert policy in _hidden(plan)
    else:
        assert policy not in _hidden(plan) and policy in plan.readonly


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("through_the_setting", (False, True))
def test_a_store_link_onto_the_folder_that_holds_a_policy_file_keeps_that_file_readable(
    backend, through_the_setting, _home, tmp_path, monkeypatch
) -> None:
    os.makedirs(os.path.join(_home, ".kiro", "crew"), exist_ok=True)
    folder = tmp_path.resolve() / "work"
    _write(str(folder / "config.json"))
    policy = _write(str(folder / "policy.json"), _POLICY)
    links = tmp_path.resolve() / "links"
    links.mkdir()
    (links / "docker").symlink_to(folder)
    # Named through the setting's own link, Seatbelt also carves it out of the mask on
    # that link's name, so the loader may read the link it walks.
    named = str(links / "docker" / "policy.json") if through_the_setting else policy
    monkeypatch.setenv("KIROCREW_SECURITY_POLICY", named)
    monkeypatch.setenv("DOCKER_CONFIG", str(links / "docker"))
    plan = sandbox._spawn_plan(backend, "strict")
    assert _policy_kept_readable(plan, backend, str(folder), policy)
    if through_the_setting and backend == sandbox_plan.BACKEND_SEATBELT:
        masks = [m for m in plan.masks if m.path == str(links / "docker")]
        assert masks and {m.exposed for m in masks} == {(named,)}


def _policy_kept_readable(
    plan: sandbox_plan.ConfinementPlan, backend: str, store: str, policy: str
) -> bool:
    """Whether *policy* stays readable: carved alone out of the masked *store* on Seatbelt,
    and in a *store* left unmasked, sealed where it lies, on the namespace backend."""
    masks = [m for m in plan.masks if m.path == store]
    if backend == sandbox_plan.BACKEND_SEATBELT:
        return bool(masks) and {m.exposed for m in masks} == {(policy,)}
    return store not in plan.sensitive_dirs and policy in plan.readonly


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("variable", ("KIROCREW_SECURITY_POLICY", "KIROCREW_ADMISSION_POLICY"))
def test_a_store_named_directly_that_holds_a_policy_file_leaves_that_file_readable(
    backend, variable, _home, tmp_path, monkeypatch
) -> None:
    # The app backend that loads the policy reads it inside the store: Seatbelt carves that
    # one file out of the store's read deny, and the namespace plan leaves the store alone.
    os.makedirs(os.path.join(_home, ".kiro", "crew"), exist_ok=True)
    store = tmp_path.resolve() / "dockerp" / "docker"
    _write(str(store / "config.json"))
    policy = _write(str(store / "policy.json"), _POLICY)
    monkeypatch.setenv(variable, policy)
    monkeypatch.setenv("DOCKER_CONFIG", str(store))
    plan = sandbox._spawn_plan(backend, "strict")
    assert _policy_kept_readable(plan, backend, str(store), policy)


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_policy_file_deeper_in_a_store_is_carved_out_on_seatbelt_and_left_alone_on_linux(
    backend, _home, tmp_path, monkeypatch
) -> None:
    os.makedirs(os.path.join(_home, ".kiro", "crew"), exist_ok=True)
    store = tmp_path.resolve() / "dockerp" / "docker"
    _write(str(store / "config.json"))
    policy = _write(str(store / "sub" / "policy.json"), _POLICY)
    monkeypatch.setenv("KIROCREW_SECURITY_POLICY", policy)
    monkeypatch.setenv("DOCKER_CONFIG", str(store))
    plan = sandbox._spawn_plan(backend, "strict")
    assert _policy_kept_readable(plan, backend, str(store), policy)
    if backend == sandbox_plan.BACKEND_SEATBELT:
        masks = [m for m in plan.masks if m.path == str(store)]
        assert all(str(store / "sub") in m.exposed_ancestors for m in masks)


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_policy_file_made_at_its_missing_name_in_a_store_is_kept_readable_once_it_exists(
    backend, _home, tmp_path, monkeypatch
) -> None:
    # A missing admission policy fails closed, so spawns go on while the agent may create
    # it: Seatbelt lets it create a file in a masked folder and then keeps only that file
    # readable; a file made there on Linux leaves the store alone.
    os.makedirs(os.path.join(_home, ".kiro", "crew"), exist_ok=True)
    store = tmp_path.resolve() / "dockerp" / "docker"
    _write(str(store / "config.json"))
    policy = str(store / "admission.json")
    monkeypatch.setenv("KIROCREW_ADMISSION_POLICY", policy)
    monkeypatch.setenv("DOCKER_CONFIG", str(store))
    plan = sandbox._spawn_plan(backend, "strict")
    assert str(store) in plan.sensitive_dirs
    assert not any(m.exposed for m in plan.masks if m.path == str(store))
    assert not any(src == policy for src, _ in plan.expose)
    _write(policy, _POLICY)
    plan = sandbox._spawn_plan(backend, "strict")
    assert _policy_kept_readable(plan, backend, str(store), policy)


def test_a_policy_named_through_a_parent_step_leaves_its_store_alone_on_linux(
    _home, tmp_path, monkeypatch
) -> None:
    # The loader's walk climbs back into the store, so the policy is counted where it lies.
    os.makedirs(os.path.join(_home, ".kiro", "crew"), exist_ok=True)
    store = tmp_path.resolve() / "dockerp" / "docker"
    _write(str(store / "sub" / "config.json"))
    policy = _write(str(store / "policy.json"), _POLICY)
    monkeypatch.setenv("KIROCREW_SECURITY_POLICY", str(store / "sub" / ".." / "policy.json"))
    monkeypatch.setenv("DOCKER_CONFIG", str(store))
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, "strict")
    assert _policy_kept_readable(plan, sandbox_plan.BACKEND_NAMESPACE, str(store), policy)


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("shape", ("folder", "second-name", "link", "re-pointed"))
def test_a_policy_name_on_a_folder_or_made_onto_a_store_file_after_the_first_plan_exempts_nothing(
    backend, shape, _home, tmp_path, monkeypatch
) -> None:
    # A folder is no file the policy's loader reads as its own (admission fails closed),
    # and a second name or a link made at a name missing at the first plan, or a link
    # pointed elsewhere after it, may be the agent's onto a file of the store.
    os.makedirs(os.path.join(_home, ".kiro", "crew"), exist_ok=True)
    store = tmp_path.resolve() / "dockerp" / "docker"
    secret = _write(str(store / "config.json"), _POLICY)
    policy = str(store / "admission.json")
    monkeypatch.setenv("KIROCREW_ADMISSION_POLICY", policy)
    monkeypatch.setenv("DOCKER_CONFIG", str(store))
    if shape == "folder":
        os.makedirs(policy)
    else:
        if shape == "re-pointed":
            os.symlink(_write(str(store / "loaded.json"), _POLICY), policy)
        sandbox._spawn_plan(backend, "strict")
        if shape == "re-pointed":
            os.unlink(policy)
        (os.link if shape == "second-name" else os.symlink)(secret, policy)
    plan = sandbox._spawn_plan(backend, "strict")
    assert str(store) in plan.sensitive_dirs
    assert not any(m.exposed for m in plan.masks if m.path == str(store))
    assert not any(src == policy for src, _ in plan.expose)


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("variable", ("KIROCREW_SECURITY_POLICY", "KIROCREW_ADMISSION_POLICY"))
def test_a_policy_named_through_a_replaceable_link_into_a_store_is_kept_readable(
    backend, variable, _home, tmp_path, monkeypatch
) -> None:
    # The file that name reached at the first plan is the one the gateway loaded.
    os.makedirs(os.path.join(_home, ".kiro", "crew"), exist_ok=True)
    store = tmp_path.resolve() / "dockerp" / "docker"
    _write(str(store / "config.json"))
    policy = _write(str(store / "policy.json"), _POLICY)
    (tmp_path.resolve() / "named").symlink_to(store)
    monkeypatch.setenv(variable, str(tmp_path.resolve() / "named" / "policy.json"))
    monkeypatch.setenv("DOCKER_CONFIG", str(store))
    plan = sandbox._spawn_plan(backend, "strict")
    assert _policy_kept_readable(plan, backend, str(store), policy)


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_policy_file_in_a_store_with_another_name_is_kept_readable(
    backend, _home, tmp_path, monkeypatch
) -> None:
    # A backup's hard link outside the store, there at the first plan.
    os.makedirs(os.path.join(_home, ".kiro", "crew"), exist_ok=True)
    store = tmp_path.resolve() / "dockerp" / "docker"
    _write(str(store / "config.json"))
    policy = _write(str(store / "policy.json"), _POLICY)
    (tmp_path.resolve() / "backup").mkdir()
    os.link(policy, tmp_path.resolve() / "backup" / "policy.json")
    monkeypatch.setenv("KIROCREW_SECURITY_POLICY", policy)
    monkeypatch.setenv("DOCKER_CONFIG", str(store))
    plan = sandbox._spawn_plan(backend, "strict")
    assert _policy_kept_readable(plan, backend, str(store), policy)


def _way_kept_readable(
    plan: sandbox_plan.ConfinementPlan, backend: str, store: str, link: str
) -> bool:
    """Whether the policy's walk still passes *link* in *store*: carved alone out of the
    masked *store* on Seatbelt, and the *store* left unmasked on the namespace backend."""
    masks = [m for m in plan.masks if m.path == store]
    if backend == sandbox_plan.BACKEND_SEATBELT:
        return bool(masks) and {m.exposed for m in masks} == {(link,)}
    return store not in plan.sensitive_dirs


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("variable", ("KIROCREW_SECURITY_POLICY", "KIROCREW_ADMISSION_POLICY"))
@pytest.mark.parametrize("hop", ("name", "middle"))
def test_a_policy_whose_way_passes_a_link_in_a_store_keeps_that_link_readable(
    backend, variable, hop, _home, tmp_path, monkeypatch
) -> None:
    # The policy file lies outside the store, but its loader opens a name or follows a
    # link inside it, so a mask on the store would stop that walk.
    os.makedirs(os.path.join(_home, ".kiro", "crew"), exist_ok=True)
    store = tmp_path.resolve() / "dockerp" / "docker"
    _write(str(store / "config.json"))
    policy = _write(str(tmp_path.resolve() / "policies" / "policy.json"), _POLICY)
    link = store / ("policy.json" if hop == "name" else "hop.json")
    link.symlink_to(policy)
    named = link
    if hop == "middle":
        named = tmp_path.resolve() / "named.json"
        named.symlink_to(link)
    monkeypatch.setenv(variable, str(named))
    monkeypatch.setenv("DOCKER_CONFIG", str(store))
    plan = sandbox._spawn_plan(backend, "strict")
    assert _way_kept_readable(plan, backend, str(store), str(link))


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("variable", ("KIROCREW_SECURITY_POLICY", "KIROCREW_ADMISSION_POLICY"))
@pytest.mark.parametrize("route", ("parent-step", "store-link"))
def test_a_policy_link_re_pointed_through_a_store_onto_the_same_file_exempts_nothing(
    backend, variable, route, _home, tmp_path, monkeypatch
) -> None:
    # The first plan vouches for the whole way, not only the file: a link the agent may
    # have re-pointed to step on a store and climb back out, or to pass a link it made in
    # the store, reaches the same file.
    os.makedirs(os.path.join(_home, ".kiro", "crew"), exist_ok=True)
    store = tmp_path.resolve() / "dockerp" / "docker"
    _write(str(store / "config.json"))
    policy = _write(str(tmp_path.resolve() / "policies" / "policy.json"), _POLICY)
    named = tmp_path.resolve() / "named.json"
    named.symlink_to(policy)
    monkeypatch.setenv(variable, str(named))
    monkeypatch.setenv("DOCKER_CONFIG", str(store))
    sandbox._spawn_plan(backend, "strict")
    named.unlink()
    if route == "store-link":
        (store / "x.json").symlink_to(policy)
        named.symlink_to(store / "x.json")
    else:
        named.symlink_to(os.path.join(store, os.pardir, os.pardir, "policies", "policy.json"))
    plan = sandbox._spawn_plan(backend, "strict")
    assert str(store) in plan.sensitive_dirs
    assert not any(m.exposed for m in plan.masks if m.path == str(store))


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("relative", (False, True))
def test_kiro_cli_s_registry_is_a_ceiling_as_kiro_home_names_it(
    backend, relative, _home, tmp_path, monkeypatch
) -> None:
    os.makedirs(os.path.join(_home, ".kiro", "crew"), exist_ok=True)
    real = tmp_path.resolve() / "real-kiro-home"
    registry = _write(str(real / "settings" / "mcp.json"), '{"mcpServers": {}}')
    os.symlink(real, os.path.join(_home, "kh"))
    monkeypatch.chdir(_home)
    monkeypatch.setenv("KIRO_HOME", "kh" if relative else os.path.join(_home, "kh"))
    links = tmp_path.resolve() / "links"
    links.mkdir()
    (links / "kube").symlink_to(registry)
    monkeypatch.setenv("KUBECONFIG", str(links / "kube"))
    plan = sandbox._spawn_plan(backend, "strict")
    # Walked from the name the variable gives (a relative one from the working folder),
    # through its link: trusted on Seatbelt only, which write-denies what it reaches.
    assert (registry in _hidden(plan)) == (backend == sandbox_plan.BACKEND_NAMESPACE)
    if backend == sandbox_plan.BACKEND_SEATBELT:
        assert registry in plan.readonly


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_store_that_opens_but_whose_walk_reaches_nothing_masks_nothing(
    backend, _home, tmp_path, monkeypatch
) -> None:
    store = tmp_path.resolve() / "docker"
    store.mkdir()
    walk = sandbox._resolution_entries

    def changed_on_the_way(path, links=None, reached=None, **kwargs):
        # A name on the store's way changed during the build: the walk reaches nothing.
        return walk(path, links, None if path == str(store) else reached, **kwargs)

    monkeypatch.setattr(sandbox, "_resolution_entries", changed_on_the_way)
    monkeypatch.setenv("DOCKER_CONFIG", str(store))
    assert str(store) not in _hidden(sandbox._spawn_plan(backend, "strict"))


def test_a_dotdot_after_a_link_guards_the_folders_it_climbs_through_on_seatbelt(
    _home, tmp_path, monkeypatch
) -> None:
    root = tmp_path.resolve()
    (root / "real" / "a" / "b").mkdir(parents=True)
    credentials = _write(str(root / "real" / "a" / "credentials"))
    (root / "links").mkdir()
    (root / "links" / "sub").symlink_to(root / "real" / "a" / "b")
    # The kernel follows the link, then climbs from its target: the store is real/a's.
    monkeypatch.setenv(
        "AWS_SHARED_CREDENTIALS_FILE", str(root / "links" / "sub" / ".." / "credentials")
    )
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_SEATBELT, "strict")
    assert credentials in _hidden(plan)
    guards = set(plan.runtime_ancestor_guards)
    climbed = {str(root / "real" / "a"), str(root / "real" / "a" / "b")}
    assert {*climbed, str(root / "links" / "sub"), credentials} <= guards


@pytest.mark.parametrize("backend", _BACKENDS)
def test_a_dotdot_past_a_store_link_onto_a_linked_ceiling_masks_it(
    backend, _home, tmp_path, monkeypatch
) -> None:
    crew = os.path.join(_home, ".kiro", "crew")
    os.makedirs(crew, exist_ok=True)
    synced = tmp_path.resolve() / "synced"
    (synced / "profiles").mkdir(parents=True)
    policy = _write(str(synced / "security_policy.json"), _POLICY)
    os.symlink(policy, os.path.join(crew, "security_policy.json"))
    unset = sandbox._spawn_plan(backend, "strict")
    links = tmp_path.resolve() / "links"
    links.mkdir()
    (links / "sub").symlink_to(synced / "profiles")
    # The ``..`` climbs out of the link's target, so this opens the linked-out ceiling.
    monkeypatch.setenv("KUBECONFIG", str(links / "sub" / os.pardir / "security_policy.json"))
    assert policy not in _hidden(unset)
    plan = sandbox._spawn_plan(backend, "strict")
    assert policy in _hidden(plan)
    if backend == sandbox_plan.BACKEND_SEATBELT:
        assert policy not in plan.readonly  # sealed as ``~/.kiro/crew`` spells it alone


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
    # gh's own setting is set in both plans, so the XDG folder is its store in neither;
    # a relative value plans nothing.
    monkeypatch.setenv("GH_CONFIG_DIR", "relative/gh")
    # The first plan makes ``apps/.kirocrew-update`` (``sandbox_app_seal``), which adds
    # canonical spellings to the guards; plan once so both plans see the same disk.
    sandbox._spawn_plan(backend, tier)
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
def test_an_aws_setting_its_tools_expand_is_masked_where_they_open_it(
    backend, _home, tmp_path, monkeypatch
) -> None:
    # The AWS tools expand variables, then a leading ``~``, before they open the file.
    unset_cc = sandbox._spawn_plan(backend, "cc")
    credentials = _write(os.path.join(_home, "keys", "credentials"))
    config = _write(str(tmp_path / "awsvar" / "config"))
    monkeypatch.setenv("KC_TEST_AWS_DIR", str(tmp_path / "awsvar"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", "~/keys/credentials")
    monkeypatch.setenv("AWS_CONFIG_FILE", "$KC_TEST_AWS_DIR/config")
    plan = sandbox._spawn_plan(backend, "strict")
    assert {os.path.realpath(credentials), os.path.realpath(config)} <= _hidden(plan)
    # The cc tier keeps the default AWS config readable, so it keeps these readable too.
    assert sandbox._spawn_plan(backend, "cc") == unset_cc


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


#: A default name linked onto a moved store, as the agent can make it while the name is
#: absent: ``(the links under home, in the order made, each onto the next or the store)``.
_LINKED_DEFAULTS = {
    "direct": (".docker",),
    # Through another default's folder, whose own mask the launcher mounts first.
    "through-another-default": (".gpg/x", ".docker"),
}


@pytest.mark.parametrize("backend", _BACKENDS)
@pytest.mark.parametrize("chain", sorted(_LINKED_DEFAULTS))
def test_a_store_a_linked_default_reaches_is_masked_on_its_own(
    backend, chain, _home, tmp_path, monkeypatch
) -> None:
    work = tmp_path.resolve() / "work"
    store = work / "docker"
    store.mkdir(parents=True)
    target = str(store)
    for rel in _LINKED_DEFAULTS[chain]:
        link = os.path.join(_home, rel)
        os.makedirs(os.path.dirname(link), exist_ok=True)
        os.symlink(target, link)
        target = link
    monkeypatch.setenv("DOCKER_CONFIG", str(store))
    plan = sandbox._spawn_plan(backend, "strict")
    # A default name the agent may link exempts nothing: the store keeps its own mask,
    # and on Seatbelt the folder above it stays guarded, so a rename cannot carry it out.
    assert str(store) in plan.sensitive_dirs
    seatbelt = backend == sandbox_plan.BACKEND_SEATBELT
    assert (str(work) in plan.runtime_ancestor_guards) == seatbelt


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
        # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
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
    from kiro_crew.sandbox_seatbelt import render_seatbelt_profile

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
    # Held at their paths, as at the default: an entry moved out would be readable.
    profile = render_seatbelt_profile(plan)
    assert f'(deny file-write-unlink (subpath "{docker}"))' in profile
    assert f'(deny file-write-unlink (literal "{kubeconfig}"))' in profile
    assert f'(deny file-read* (subpath "{absent}"))' in profile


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
