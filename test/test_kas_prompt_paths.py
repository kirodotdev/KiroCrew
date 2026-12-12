"""The KAS ``file://`` prompt fence: relative and absolute refs meet one check.

``resolve_prompt`` reads a ``file://`` prompt and ships the text over the wire, so
the RESOLVED path (symlinks followed) is what is judged. A relative ref may climb
out of the agents directory with ``..``, as on kiro-cli; it gains nothing an
absolute ref does not have, and both are refused at the same locations.

``HOME`` points at *tmp_path* so a relative ref can climb to a credential
location under it. Most credential files are never created: the refusal is on
the path, before any read. A test that needs the file to exist plants it.
"""

from __future__ import annotations

import sys
import threading

import pytest

import kiro_crew.security.paths as security_paths
from kiro_crew.acp.kas_agents import (
    KasAgentTranslationError,
    KasPromptFileUnreadable,
    resolve_prompt,
)
from kiro_crew.acp.kas_prompt_paths import is_unsafe_prompt_path
from kiro_crew.subprocess_pool import SubprocessPoolExecutor, SubprocessPoolTimeout

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX home layout")

_HOME_CREDENTIALS = [".ssh/id_rsa", ".aws/credentials", ".config/gh/hosts.yml", ".netrc"]

#: The two ways a resolution misses its budget: a child took the request and did not
#: answer in time, or no child was free to take it for the whole budget.
_MISSES = {
    "child-missed-deadline": lambda: SubprocessPoolTimeout(
        "child did not answer within the budget", child_syscall=None
    ),
    "no-child-free": TimeoutError,
}


@pytest.fixture
def agents(tmp_path, monkeypatch):
    home = tmp_path / "home"
    agents = home / ".kiro" / "agents"
    agents.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    return agents


@pytest.fixture(params=sorted(_MISSES))
def every_resolution_misses(request, monkeypatch) -> list[int]:
    """Make every resolver request miss its budget; return the ops this thread sent."""
    caller = threading.get_ident()
    sent: list[int] = []
    miss = _MISSES[request.param]

    def missed(self, op, payload, timeout=None):
        if threading.get_ident() == caller:
            sent.append(op)
        raise miss()

    monkeypatch.setattr(SubprocessPoolExecutor, "call_op", missed)
    monkeypatch.setattr(security_paths, "_home_targets_cache", {})
    return sent


def _resolve(ref, agents):
    return resolve_prompt({"prompt": ref}, agent_id="a", agents_dir=agents)


@pytest.mark.parametrize("rel", _HOME_CREDENTIALS)
def test_a_relative_climb_to_a_credential_is_refused(agents, rel):
    with pytest.raises(KasAgentTranslationError, match="not an allowed location"):
        _resolve(f"file://../../{rel}", agents)


@pytest.mark.parametrize("rel", _HOME_CREDENTIALS)
def test_the_same_credential_named_absolutely_is_refused(agents, rel):
    home = agents.parent.parent
    for ref in (f"file://~/{rel}", f"file://{home / rel}"):
        with pytest.raises(KasAgentTranslationError, match="not an allowed location"):
            _resolve(ref, agents)


def test_the_gh_token_store_is_fenced(agents):
    home = agents.parent.parent
    assert is_unsafe_prompt_path((home / ".config" / "gh" / "hosts.yml").resolve())
    assert not is_unsafe_prompt_path((home / ".config" / "ghostty" / "p.md").resolve())


def test_the_app_receipt_key_is_refused(agents):
    from kiro_crew.apps.install_receipt import _SECRET_FILE
    from kiro_crew.config.paths import config_dir

    home = agents.parent.parent
    for data_home in (config_dir(), home / ".kiro" / "crew"):
        with pytest.raises(KasAgentTranslationError, match="not an allowed location"):
            _resolve(f"file://{data_home / _SECRET_FILE}", agents)
    with pytest.raises(KasAgentTranslationError, match="not an allowed location"):
        _resolve(f"file://../crew/{_SECRET_FILE}", agents)


def test_a_session_token_mapping_is_refused(agents):
    from kiro_crew.config.paths import config_dir
    from kiro_crew.session_token_sig import _sig_path

    home = agents.parent.parent
    for data_home in (config_dir(), home / ".kiro" / "crew"):
        name = _sig_path("tok", data_home).name
        with pytest.raises(KasAgentTranslationError, match="not an allowed location"):
            _resolve(f"file://{data_home / name}", agents)
    assert not is_unsafe_prompt_path((home / "notes" / name).resolve())


def test_a_record_in_the_session_record_directory_is_refused(agents):
    from kiro_crew.config.paths import config_dir

    home = agents.parent.parent
    name = f"session_token_{'a' * 64}.sig"
    for data_home in (config_dir(), home / ".kiro" / "crew"):
        with pytest.raises(KasAgentTranslationError, match="not an allowed location"):
            _resolve(f"file://{data_home / 'session-tokens' / name}", agents)
    assert not is_unsafe_prompt_path((home / "notes" / "session-tokens" / name).resolve())


def test_a_symlinked_gh_config_dir_is_still_fenced(agents, tmp_path):
    # A dotfile manager links ~/.config/gh elsewhere; gh writes hosts.yml through
    # the link, so the resolved token file is outside the lexical anchor.
    home = agents.parent.parent
    dotfiles = tmp_path / "dotfiles" / "gh"
    dotfiles.mkdir(parents=True)
    (dotfiles / "hosts.yml").write_text("oauth_token: x", encoding="utf-8")
    (home / ".config").mkdir()
    (home / ".config" / "gh").symlink_to(dotfiles)
    with pytest.raises(KasAgentTranslationError, match="not an allowed location"):
        _resolve("file://../../.config/gh/hosts.yml", agents)


def test_a_symlink_to_a_credential_is_refused(agents):
    home = agents.parent.parent
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_rsa").write_text("PRIVATE", encoding="utf-8")
    (agents / "prompt.md").symlink_to(home / ".ssh" / "id_rsa")
    for ref in ("file://./prompt.md", f"file://{agents / 'prompt.md'}"):
        with pytest.raises(KasAgentTranslationError, match="not an allowed location"):
            _resolve(ref, agents)


def test_a_relative_climb_to_an_ordinary_file_loads(agents):
    shared = agents.parent / "prompts"
    shared.mkdir()
    (shared / "wizard.md").write_text("shared prompt", encoding="utf-8")
    assert _resolve("file://../prompts/wizard.md", agents) == "shared prompt"


def test_an_absolute_prompt_outside_home_still_loads(agents, tmp_path):
    p = tmp_path / "elsewhere" / "p.md"
    p.parent.mkdir()
    p.write_text("absolute", encoding="utf-8")
    assert _resolve(f"file://{p}", agents) == "absolute"


def _one_line(exc: BaseException) -> str:
    text = str(exc)
    assert "\n" not in text, text
    return text


def test_a_refused_prompt_path_with_a_newline_is_quoted_in_the_error(agents):
    """The spec writes the path, and the error text becomes a logged session-start
    error, so a newline in it is escaped rather than starting a new line."""
    with pytest.raises(KasAgentTranslationError, match="not an allowed location") as raised:
        _resolve("file://../../.ssh/id\nWARNING forged", agents)
    assert "\\n" in _one_line(raised.value)


@pytest.mark.parametrize("content", [None, ""], ids=["missing", "empty"])
def test_an_unread_prompt_file_with_a_newline_is_quoted_in_the_error(agents, content):
    if content is not None:
        (agents / "p\nWARNING forged.md").write_text(content, encoding="utf-8")
    with pytest.raises(KasPromptFileUnreadable) as raised:
        _resolve("file://./p\nWARNING forged.md", agents)
    assert "\\n" in _one_line(raised.value)


def test_a_prompt_loads_while_every_resolution_misses_its_budget(agents, every_resolution_misses):
    (agents / "prompt.md").write_text("persona", encoding="utf-8")
    assert _resolve("file://./prompt.md", agents) == "persona"
    assert every_resolution_misses == []


def test_a_credential_is_still_refused_while_every_resolution_misses(
    agents, every_resolution_misses
):
    # The file exists, so its strict resolution completes and the inline gate answers;
    # a path that does not resolve strictly goes to the re-resolving gate instead.
    home = agents.parent.parent
    (home / ".aws").mkdir()
    (home / ".aws" / "credentials").write_text("SECRET", encoding="utf-8")
    with pytest.raises(KasAgentTranslationError, match="not an allowed location"):
        _resolve("file://../../.aws/credentials", agents)
    assert every_resolution_misses == []


def _plant_a_loop_before_a_credential_link(agents):
    """``loop`` links to itself and ``linked`` to the home's ``.aws``: a non-strict
    resolve of ``loop/../linked/credentials`` stops at the loop on Python 3.12 and can
    return ``linked/credentials`` with ``linked`` never followed."""
    home = agents.parent.parent
    (home / ".aws").mkdir()
    (home / ".aws" / "credentials").write_text("SECRET", encoding="utf-8")
    (agents / "loop").symlink_to("loop")
    (agents / "linked").symlink_to(home / ".aws")


def test_a_credential_behind_a_link_loop_is_refused(agents):
    _plant_a_loop_before_a_credential_link(agents)
    with pytest.raises(KasAgentTranslationError, match="not an allowed location"):
        _resolve("file://./loop/../linked/credentials", agents)


def test_a_credential_behind_a_link_loop_is_refused_while_every_resolution_misses(
    agents, every_resolution_misses
):
    _plant_a_loop_before_a_credential_link(agents)
    with pytest.raises(KasAgentTranslationError, match="not an allowed location"):
        _resolve("file://./loop/../linked/credentials", agents)
