"""With the runtime fabric on, the path tier judges a KAS built-in's relative spelling
where main judges it, and again at the session's folder.

KAS titles its file tools with a generic label (``Read File``, ``List Directory``) and the
path tier judges the title as a path. With the switch on main's tier runs first, against
the process directory, and keeps its refusal; the session's own folder (``spec_write_cwd``)
is a second anchor that can only add one. So a gateway started inside a fenced folder
refuses a generic title on as on main (the first half pins on equal to main there). With
the switch off the tier gives main's answer.

The second half pins that nothing the tier refused before is admitted: absolute fenced
paths, relative spellings that climb into a fence from the session folder, a session
folder that is itself fenced, and a symlinked job folder that points into a fence.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiro_crew import security
from kiro_crew.hooks import TOOL_DENY, HookManager
from kiro_crew.testing.links import make_dir_link

# The session-folder anchor is the runtime fabric's (``ToolCall.path_base_dir``).
pytestmark = [
    pytest.mark.xdist_group("hooks_path_tier_session_dir"),
    pytest.mark.usefixtures("runtime_fabric_on"),
]

_GENERIC_TITLES = ("Read File", "List Directory", "Replace in File", "Write File")


def _crew_home() -> Path:
    return Path(os.environ["KIROCREW_HOME"]).resolve()


@pytest.fixture
def gateway_in_ledger(monkeypatch):
    """The gateway's working directory is ``<crew home>/work-ledger``."""
    ledger = _crew_home() / "work-ledger"
    ledger.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(ledger)
    return ledger


@pytest.fixture
def job_dir(tmp_path):
    job = tmp_path / "fl-proj" / "n1000d" / "c1" / "w7"
    job.mkdir(parents=True)
    (job / "calc.py").write_text("x = 1\n", encoding="utf-8")
    return job


def _read(
    title: str, path: str, cwd: str, *, server: str = "", trusted: bool = True, kas: bool = True
):
    """A KAS built-in file call by default: ``kas_builtin_ids`` (the KAS wire), a trusted
    identity (the preceding tool_call frame's cache hit) and no MCP server."""
    return HookManager().on_tool_call(
        title,
        agent="kirocrew-worker",
        tool_kind="read",
        raw_params={"path": path},
        spec_write_cwd=cwd,
        mcp_server_name=server,
        mcp_tool_name="read" if server else "",
        mcp_identity_trusted=trusted,
        kas_builtin_ids=kas,
    )


def _as_on_main(*args, **kwargs):
    """``_read`` with the switch on, and the same call with it off (main's answer)."""
    from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV

    on = _read(*args, **kwargs)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv(RUNTIME_FABRIC_ENV, "0")
        main = _read(*args, **kwargs)
    return (on.action, on.reason, on.tier), (main.action, main.reason, main.tier)


def _refused_as_sensitive(result) -> bool:
    return result.action == TOOL_DENY and "sensitive path" in (result.reason or "")


@pytest.mark.parametrize("title", _GENERIC_TITLES)
def test_generic_title_in_own_job_folder_is_judged_as_on_main(gateway_in_ledger, job_dir, title):
    # Main resolves the title from the fenced process directory and refuses it; on keeps
    # that refusal (the session folder is an added anchor, never a replacement).
    on, main = _as_on_main(title, str(job_dir / "calc.py"), str(job_dir))
    assert on == main and main[0] == TOOL_DENY, on


def test_two_sessions_share_one_folder_as_on_main(gateway_in_ledger, job_dir):
    for _ in range(2):
        on, main = _as_on_main("Read File", str(job_dir / "calc.py"), str(job_dir))
        assert on == main, on


def test_relative_argument_is_judged_as_on_main(gateway_in_ledger, job_dir):
    on, main = _as_on_main("Read File", "calc.py", str(job_dir))
    assert on == main, on


def test_no_session_folder_keeps_the_process_directory(gateway_in_ledger, job_dir):
    # Unchanged from before: with no absolute session folder the process directory is
    # the only anchor there is, so the fenced working directory still refuses.
    assert _refused_as_sensitive(_read("Read File", str(job_dir / "calc.py"), ""))
    assert _refused_as_sensitive(_read("Read File", str(job_dir / "calc.py"), "rel/dir"))


def test_relative_session_folder_is_not_an_anchor(gateway_in_ledger, job_dir):
    # ``..`` from the fenced working directory is the crew home, which is not fenced:
    # a relative session folder anchoring the title would let it through.
    assert _refused_as_sensitive(_read("Read File", str(job_dir / "calc.py"), ".."))


def test_mcp_and_untrusted_calls_keep_the_process_directory(gateway_in_ledger, job_dir):
    # An MCP server opens a relative path from its own directory, not the session's,
    # and an unproven identity may be one: both keep the process directory.
    assert _refused_as_sensitive(_read("Read File", "items", str(job_dir), server="fs"))
    assert _refused_as_sensitive(_read("Read File", "items", str(job_dir), trusted=False))


@pytest.mark.parametrize("title", [*_GENERIC_TITLES, "items"])
def test_a_call_off_the_kas_wire_keeps_the_process_directory(gateway_in_ledger, job_dir, title):
    # Trusted with no server name is also an MCP call on a harness that names no
    # server (opencode, a claude user server): only the KAS flag selects the anchor.
    assert _refused_as_sensitive(_read(title, "items", str(job_dir), kas=False))


def _fenced_paths() -> list[str]:
    """Every read+write fence row, under ``$HOME`` and, for a crew-home row, under the
    test's own ``KIROCREW_HOME`` too."""
    home, crew = Path.home(), _crew_home()
    paths = []
    for row in security.sensitive_home_dirs():
        paths.append(str(home.joinpath(*row.split("/"))))
        for prefix in security.crew_home_prefixes():
            if row == prefix or row.startswith(prefix + "/"):
                paths.append(str(crew.joinpath(*row[len(prefix) :].lstrip("/").split("/"))))
    return paths


@pytest.mark.parametrize("cwd_kind", ["job", "ledger", "none"])
def test_every_fenced_path_is_still_refused(gateway_in_ledger, job_dir, cwd_kind):
    cwd = {"job": str(job_dir), "ledger": str(gateway_in_ledger), "none": ""}[cwd_kind]
    for path in _fenced_paths():
        assert _refused_as_sensitive(_read("Read File", path, cwd)), path
        assert _refused_as_sensitive(_read(path, path, cwd)), path


def test_relative_climb_into_a_fence_is_refused(job_dir):
    crew = _crew_home()
    climb = os.path.relpath(crew / "security_policy.json", job_dir)
    assert _refused_as_sensitive(_read("Read File", climb, str(job_dir)))
    assert _refused_as_sensitive(_read(climb, climb, str(job_dir)))


def test_session_folder_inside_a_fence_refuses_relative_spellings(job_dir):
    ledger = _crew_home() / "work-ledger"
    ledger.mkdir(parents=True, exist_ok=True)
    assert _refused_as_sensitive(_read("Read File", "items", str(ledger)))


def test_symlinked_job_folder_into_a_fence_is_refused(tmp_path):
    ledger = _crew_home() / "work-ledger"
    ledger.mkdir(parents=True, exist_ok=True)
    link = tmp_path / "w-link"
    make_dir_link(link, ledger)
    assert _refused_as_sensitive(_read("Read File", "items", str(link)))
    assert _refused_as_sensitive(_read("Read File", str(link / "items"), str(link)))


def test_symlinked_plain_job_folder_is_judged_as_on_main(gateway_in_ledger, job_dir, tmp_path):
    link = tmp_path / "w-link"
    make_dir_link(link, job_dir)
    on, main = _as_on_main("Read File", str(link / "calc.py"), str(link))
    assert on == main, on


def test_with_the_fabric_off_the_process_directory_anchors_as_on_main(monkeypatch, job_dir):
    """With the switch off the tier gives main's answer."""
    from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV

    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    gateway = _crew_home() / "work-ledger"
    gateway.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(gateway)
    assert _refused_as_sensitive(_read("Read File", "calc.py", str(job_dir)))
