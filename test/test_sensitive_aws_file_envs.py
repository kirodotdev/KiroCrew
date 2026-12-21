"""The file an AWS variable names is fenced as ``~/.aws`` is.

``AWS_SHARED_CREDENTIALS_FILE``, ``AWS_CONFIG_FILE`` and the two token-file variables
name a credential file anywhere on disk. The file-tool gate reads them from the
gateway's own environment and refuses the named file on the read and the write gate,
as it refuses the home copy. Every file here is a made-up marker under ``tmp_path``.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew import security
from kiro_crew.hooks import TOOL_DENY, HookManager, validate_file_path
from kiro_crew.security import paths as security_paths

_ENVS = (
    "AWS_SHARED_CREDENTIALS_FILE",
    "AWS_CONFIG_FILE",
    "AWS_WEB_IDENTITY_TOKEN_FILE",
    "AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE",
)


@pytest.fixture(autouse=True)
def _no_aws_file_variables(_floor_monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every variable unset, and no target set kept from another test or for the next."""
    for env in _ENVS:
        _floor_monkeypatch.delenv(env, raising=False)
    security._home_targets_cache.clear()
    yield
    security._home_targets_cache.clear()


def _marker(folder: Path, name: str = "moved-credentials") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / name
    marker.write_text("marker, not a credential\n", encoding="utf-8")
    return marker


def _refused(path: str) -> bool:
    """Both gates agree, and the answer is theirs."""
    read, write = security.is_sensitive_path(path), security.is_sensitive_write_path(path)
    assert read == write, path
    return read


def test_the_declared_variables_take_the_fence_of_the_aws_home() -> None:
    assert security_paths._AWS_FILE_ENVS == _ENVS
    assert ".aws" in security_paths._SENSITIVE_HOME_DIRS


def test_unset_fences_nothing_outside_the_home(tmp_path: Path) -> None:
    """Also the case of a variable set for an agent only: the gateway's is the one read."""
    marker = _marker(tmp_path / "moved")
    assert not _refused(str(marker))
    assert _refused(os.path.join(os.path.expanduser("~"), ".aws", "credentials"))


@pytest.mark.parametrize("env", _ENVS)
def test_the_named_file_is_refused_as_the_home_copy_is(
    env: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker = _marker(tmp_path / "moved")
    neighbour = _marker(tmp_path / "moved", "notes.md")
    home_copy = os.path.join(os.path.expanduser("~"), ".aws", "credentials")
    monkeypatch.setenv(env, str(marker))

    hooks = HookManager()
    for path in (str(marker), home_copy):
        assert _refused(path), path
        assert validate_file_path(path) is None, path
        assert hooks.on_tool_call(path).action == TOOL_DENY, path
    assert not _refused(str(neighbour))
    assert not _refused(str(marker.parent))
    assert validate_file_path(str(neighbour)) is not None


def test_a_changed_value_moves_the_fence_at_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The named file keys the target cache, so no expiry stands between two values."""
    first, second = _marker(tmp_path / "one"), _marker(tmp_path / "two")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(first))
    assert _refused(str(first)) and not _refused(str(second))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(second))
    assert _refused(str(second)) and not _refused(str(first))
    monkeypatch.delenv("AWS_SHARED_CREDENTIALS_FILE")
    assert not _refused(str(first)) and not _refused(str(second))


def test_a_relative_value_names_the_file_under_the_gateway_working_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker = _marker(tmp_path / "cwd" / "keys")
    monkeypatch.chdir(tmp_path / "cwd")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.path.join("keys", marker.name))
    assert _refused(str(marker))
    # Asked for by the same relative spelling from another folder, it is another file.
    other = tmp_path / "workspace"
    other.mkdir()
    assert not security.is_sensitive_path(os.path.join("keys", marker.name), str(other))
    assert security.is_sensitive_path(os.path.join("keys", marker.name), str(tmp_path / "cwd"))


def test_a_value_is_expanded_as_botocore_expands_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Variables first, then a leading ``~``."""
    home = tmp_path / "home"
    marker = _marker(home / "keys")
    config = _marker(tmp_path / "elsewhere", "config")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("KC_TEST_AWS_FOLDER", str(config.parent))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", f"~/keys/{marker.name}")
    monkeypatch.setenv("AWS_CONFIG_FILE", "$KC_TEST_AWS_FOLDER/config")
    assert _refused(str(marker))
    assert _refused(str(config))
    assert _refused(f"~/keys/{marker.name}")


@pytest.fixture
def account_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The home of a made-up account, ``kc-account``, the only one the database knows.

    The resolver's requests are answered in this interpreter, as they are where no child
    can start, so its file walk reads this account database and not the host's.
    """
    pwd = pytest.importorskip("pwd", reason="the account database is POSIX's")
    home = tmp_path / "account-home"
    home.mkdir()

    def lookup(name: str) -> object:
        if name != "kc-account":
            raise KeyError(name)
        return pwd.struct_passwd((name, "x", 1, 1, "", str(home), "/bin/sh"))

    monkeypatch.setattr(pwd, "getpwnam", lookup)
    monkeypatch.setattr(security_paths, "_child_batch", lambda _op, paths, inline: inline(paths))
    return home


def test_a_file_under_an_account_home_is_refused(
    account_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = _marker(account_home / "keys")
    neighbour = _marker(account_home / "keys", "notes.md")
    monkeypatch.setenv(_ENVS[0], f"~kc-account/keys/{marker.name}")
    assert _refused(str(marker))
    assert _refused(f"~kc-account/keys/{marker.name}")
    assert not _refused(str(neighbour))


@requires_symlinks
def test_an_account_home_name_stays_refused_when_its_link_moves(
    account_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The resolver answers the name the account's home gives the value, beside its target."""
    old = _marker(account_home / "gen1", "token")
    (account_home / "current").symlink_to(old.parent)
    monkeypatch.setenv(_ENVS[2], "~kc-account/current/token")
    named = str(account_home / "current" / "token")
    fenced = security._resolve_root_anchors(str(Path.home())).aws_files
    assert set(fenced) == {os.path.realpath(old), named}
    assert _refused(named)


def test_an_account_not_found_fences_nothing(
    account_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = _marker(account_home / "keys")
    monkeypatch.setenv(_ENVS[0], f"~kc-no-such-account/keys/{marker.name}")
    assert security._resolve_root_anchors(str(Path.home())).aws_files == ()
    assert not _refused(str(marker))


def test_the_asking_process_makes_no_account_lookup(
    account_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The account spelling goes to the resolver as written; only its file walk looks it up."""
    import pwd

    sent: list[str] = []

    def no_lookup(name: str) -> None:
        raise AssertionError(f"looked up the account {name!r} outside the resolver")

    def resolver(paths: list[str]) -> list[str | None]:
        sent.extend(paths)
        return [None] * len(paths)

    monkeypatch.setattr(pwd, "getpwnam", no_lookup)
    monkeypatch.setattr(security_paths, "_realpaths_of_files_in_folders", resolver)
    monkeypatch.setenv(_ENVS[0], "~kc-account/keys/credentials")
    assert security._resolve_root_anchors(str(Path.home())).aws_files == ()
    assert "~kc-account/keys/credentials" in sent


def test_the_file_walk_answers_a_relative_path_as_the_kernel_walks_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A Windows drive-relative value reaches the walk unanchored, and is still answered."""
    from kiro_crew.security import _child_realpath

    marker = _marker(tmp_path / "moved")
    monkeypatch.chdir(tmp_path)
    spellings = [os.path.join("moved", marker.name)]
    if os.name == "nt":
        spellings.append(os.path.splitdrive(os.getcwd())[0] + spellings[0])
    answers = _child_realpath.realpaths_of_files_in_folders(spellings)
    assert answers == [os.path.realpath(marker)] * len(spellings)


def test_a_value_with_a_parent_step_names_the_file_the_kernel_walks_to(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker = _marker(tmp_path / "moved")
    monkeypatch.setenv(_ENVS[0], os.path.join(str(marker.parent), os.pardir, "moved", marker.name))
    assert _refused(str(marker))


@requires_symlinks
@pytest.mark.skipif(os.name == "nt", reason="a link to the POSIX null device")
def test_a_link_to_the_null_device_fences_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A file switched off through a link must not make the null device a credential file."""
    link = tmp_path / "switched-off"
    link.symlink_to(os.devnull)
    for env in _ENVS:
        monkeypatch.setenv(env, str(link))
    assert security._resolve_root_anchors(str(Path.home())).aws_files == ()
    assert not _refused(os.devnull)
    assert not _refused(str(link))


def test_a_windows_alias_is_fenced_by_its_plain_spelling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The value's lexical alias fold (``\\\\?\\C:\\x`` -> ``C:\\x`` on Windows) joins the set."""
    marker = _marker(tmp_path / "moved")
    alias = str(tmp_path / "alias-prefix") + str(marker)

    def fold(path: str) -> str:
        return path.replace(str(tmp_path / "alias-prefix"), "", 1)

    monkeypatch.setattr(security_paths, "_fold_same_file_alias", fold)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", alias)
    assert _refused(str(marker))


@pytest.mark.skipif(os.name != "nt", reason="the extended-length prefix is Windows'")
def test_an_extended_length_value_fences_the_plain_drive_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker = _marker(tmp_path / "Moved", "Credentials")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", "\\\\?\\" + str(marker))
    for spelling in (str(marker), str(marker).replace("\\", "/"), str(marker).lower()):
        assert _refused(spelling), spelling


def test_the_sandbox_mask_builder_probes_no_aws_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No mask is built from one, so a slow disk under it cannot hold a spawn up."""
    unset = security.sandbox_credential_targets()
    marker = _marker(tmp_path / "moved")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(marker))
    probed: list[str] = []
    real = security_paths._realpaths_of_files_in_folders

    def recording(paths: list[str]) -> list[str | None]:
        probed.extend(paths)
        return real(paths)

    monkeypatch.setattr(security_paths, "_realpaths_of_files_in_folders", recording)
    assert security.sandbox_credential_targets() == unset
    assert security.write_protected_home_targets()
    assert probed == []
    assert _refused(str(marker))
    assert set(probed) == {str(marker)}


def test_another_case_of_the_named_file_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Folded on both sides, as for a home entry: one file on a case-blind disk."""
    marker = _marker(tmp_path / "Moved", "Credentials")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(marker))
    for spelling in (str(marker).upper(), str(marker).lower(), str(marker).swapcase()):
        assert _refused(spelling), spelling


@pytest.mark.skipif(os.name != "nt", reason="a backslash is a separator on Windows only")
def test_either_separator_and_case_names_the_file_on_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker = _marker(tmp_path / "Moved", "Credentials")
    forward, backward = str(marker).replace("\\", "/"), str(marker).replace("/", "\\")
    mixed = forward.replace("/", "\\", 1)
    for value in (forward.upper(), backward.lower(), mixed):
        monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", value)
        for spelling in (forward, backward, mixed.swapcase()):
            assert _refused(spelling), (value, spelling)


@requires_symlinks
def test_a_link_to_the_named_file_is_refused_with_its_target(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The value may be the link, and a link made later may point at the file."""
    real = _marker(tmp_path / "store")
    named = tmp_path / "named-link"
    named.symlink_to(real)
    planted = tmp_path / "workspace" / "innocent.txt"
    planted.parent.mkdir()
    planted.symlink_to(real)
    assert not _refused(str(planted))

    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(named))
    for spelling in (str(named), str(real), str(planted)):
        assert _refused(spelling), spelling
        assert validate_file_path(spelling) is None, spelling


@requires_symlinks
def test_the_name_as_set_stays_refused_when_its_link_moves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A rotated token: the path was resolved before the link moved, the fence after."""
    old, new = _marker(tmp_path / "gen1", "token"), _marker(tmp_path / "gen2", "token")
    current = tmp_path / "current"
    current.symlink_to(old.parent)
    named = str(current / "token")
    monkeypatch.setenv("AWS_WEB_IDENTITY_TOKEN_FILE", named)
    monkeypatch.setattr(
        security_paths, "_realpaths_of_files_in_folders", lambda paths: [str(new)] * len(paths)
    )
    assert _refused(named)
    assert _refused(str(new))


@pytest.mark.parametrize(
    "value", ["folder", "devnull", "missing-folder", "trailing-separator", "empty"]
)
def test_a_value_that_names_no_file_fences_nothing(
    value: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A folder would refuse every file in it, and the null device switches a file off."""
    folder = tmp_path / "project"
    inside = _marker(folder, "notes.md")
    named = {
        "folder": str(folder),
        "devnull": os.devnull,
        "missing-folder": str(tmp_path / "gone" / "credentials"),
        "trailing-separator": str(inside) + os.sep,
        "empty": "",
    }[value]
    for env in _ENVS:
        monkeypatch.setenv(env, named)
    assert not _refused(str(inside))
    assert not _refused(str(folder))
    assert not _refused(os.devnull)


def test_a_file_not_written_yet_is_fenced_where_its_folder_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """As ``~/.aws/credentials`` is refused before the first sign-in writes it."""
    folder = tmp_path / "store"
    folder.mkdir()
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(folder / "credentials"))
    assert _refused(str(folder / "credentials"))
    assert not _refused(str(folder / "other"))
