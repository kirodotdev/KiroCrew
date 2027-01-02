r"""The Windows harness mask's launcher and a folder named through a loopback admin share.

``\\localhost\C$\x`` (and ``\\127.0.0.1\C$\x``, ``\\?\UNC\localhost\C$\x`` and the other
loopback spellings) opens the local ``C:\x`` for a local administrator, and a drive letter
mapped to that share resolves to it. The launcher judges such a folder as the drive folder
it opens, with a standard-library copy of the sensitive-path checks' fold; these tests run
its pure functions under Windows path rules on any host and pin the copy to the original.
"""

from __future__ import annotations

import json
import ntpath
from types import SimpleNamespace

import pytest

from kiro_crew import sandbox_windows
from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew.security import paths_resolver

_NT_OS = SimpleNamespace(path=ntpath, sep="\\")
#: Stand-ins for this machine's own names and addresses (``paths_resolver._own_share_hosts``).
_OWN = ("MYHOST", "myhost", "10.1.2.3", "fd00::5", "fd00--5.ipv6-literal.net", "DUNCAN-PC")
_OWN += ("\u0414\u041e\u041c-PC", "fe80::5", "fe80::5%7")  # non-ASCII letters; a link-local one


@pytest.mark.parametrize(
    ("project", "reason"),
    [
        (r"\\localhost\C$\Users\alice", "your user folder"),
        (r"\\localhost\C$\Users", "your user folder"),
        (r"\\127.0.0.1\c$\Users\alice", "your user folder"),
        (r"\\?\UNC\localhost\C$\Users\alice", "your user folder"),
        (r"\\[::1]\C$\Users\alice", "your user folder"),
        (r"\\;LanmanRedirector\localhost\C$\Users\alice", "your user folder"),
        (r"\\localhost\C$\Users\alice\.kiro\crew", "the Kiro Crew data folder"),
        (r"\\localhost\C$\kc\checkout", "the Kiro Crew program"),
        (r"\\localhost\C$", "a drive root"),
        (r"\\localhost\C$\Users\alice\work", ""),
        (r"\\fileserver\C$\Users\alice", ""),
        (r"\\;LanmanRedirector\fileserver\C$\Users\alice", ""),
        (r"\\localhost\share\Users\alice", ""),
        (r"T:\Users\alice", ""),
    ],
)
def test_a_loopback_admin_share_is_judged_as_the_drive_folder_it_opens(
    monkeypatch, project, reason
) -> None:
    r"""A drive letter mapped to ``\\localhost\C$\Users`` resolves to that share, which
    opens ``C:\Users``: the user folder reached that way is still the user folder. A
    share on another host, another share and another drive are other folders."""
    monkeypatch.setattr(launcher, "os", _NT_OS)
    home = r"C:\Users\alice"
    program = [r"C:\kc\checkout\src\kiro_crew"]
    got = launcher.project_refusal(project, home, home + r"\.kiro\crew", program=program)
    assert (reason in got) if reason else got == "", got


def test_either_side_of_the_containment_check_may_be_a_loopback_share(monkeypatch) -> None:
    """The credential-mask, program and other-state checks compare two folders that each
    may come through the share."""
    monkeypatch.setattr(launcher, "os", _NT_OS)
    assert launcher.is_under(r"\\localhost\C$\Users\alice\.aws", r"C:\Users\alice")
    assert launcher.is_under(r"C:\Users\alice\.aws", r"\\?\UNC\localhost\C$\Users\alice")
    assert not launcher.is_under(r"\\fileserver\C$\Users\alice\.aws", r"C:\Users\alice")
    program = [r"\\localhost\C$\kc\checkout\src\kiro_crew"]
    got = launcher.project_refusal(
        r"C:\kc\checkout", r"C:\Users\alice", r"C:\Users\a\d", program=program
    )
    assert "the Kiro Crew program" in got, got


def test_another_harness_s_state_folder_through_the_share(monkeypatch) -> None:
    """Another harness's Low state folder named through the share is left as it is, as
    its drive spelling is; this harness's own folder named that way stays its own, so
    the sign-in file in it is still hidden."""
    monkeypatch.setattr(launcher, "os", _NT_OS)
    plan = {
        "home": r"C:\Users\alice",
        "hide": [],
        "state": [{"env": "KC_OWN", "leaf": ""}],
        "other_state": [{"env": "KC_OWN_AGAIN", "leaf": ""}, {"env": "KC_OTHER", "leaf": ""}],
    }
    environ = {
        "KC_OWN": r"C:\Users\alice\.own",
        "KC_OWN_AGAIN": r"\\localhost\C$\Users\alice\.own",
        "KC_OTHER": r"\\localhost\C$\Users\alice\.other",
    }
    # Each variable as already resolved: resolving a share name for real would open it.
    monkeypatch.setattr(
        launcher, "state_folders", lambda recipes, env, _home: [env[r["env"]] for r in recipes]
    )
    mask = launcher.Mask(plan, None, None, environ)
    monkeypatch.setattr(mask, "_label_of", lambda _path: (*launcher.WRITABLE, 0))
    assert not mask._in_other_low_state(r"C:\Users\alice\.own\auth.json")
    assert mask._in_other_low_state(r"C:\Users\alice\.other\auth.json")
    # A name that differs only in letter case is another folder in a case-sensitive
    # directory, so it stays another harness's, as on main.
    environ["KC_OTHER"] = r"C:\Users\alice\.OWN"
    assert launcher.Mask(plan, None, None, environ)._other_state == [r"C:\Users\alice\.OWN"]


def test_the_write_walk_leaves_a_hidden_file_named_through_the_share(monkeypatch) -> None:
    """The walk names what it finds through the write folder's own spelling; a sign-in
    file in it is still a hidden path, left to the hide pass and never labelled Low."""
    monkeypatch.setattr(launcher, "os", _NT_OS)
    plan = {"home": r"C:\Users\alice", "hide": [r"C:\Users\alice\.own\auth.json"]}
    mask = launcher.Mask(plan, None, None, {})
    share = r"\\localhost\C$\Users\alice\.own"
    assert mask._write_label(share + r"\auth.json", False) is None
    assert mask._write_label(share + r"\config.toml", False) == launcher.WRITABLE
    other_host = r"\\fileserver\C$\Users\alice\.own\auth.json"
    assert mask._write_label(other_host, False) == launcher.WRITABLE


@pytest.mark.parametrize(
    "path",
    [
        r"\\localhost\C$\x",
        r"\\127.0.0.1\c$\x",
        r"\\::1\C$\x",
        r"\\0--1.ipv6-literal.net\C$\x",
        r"\\?\UNC\localhost\C$\x",
        r"\\.\UNC\LOCALHOST\C$\x",
        "\\??\\UNC\\localhost\\C$\\x",
        "//localhost/C$/x",
        r"\\localhost\C$",
        r"\\localhost\C$\x\..\work\f",
        r"\\.\UNC\localhost\C$\..\C$\x",
        r"\\.\UNC\localhost\C$\..\..\..\UNC\localhost\C$\x",
        r"\\.\UNC\localhost.\C$\x",
        r"\\.\UNC\localhost\C$\..\D$\x",
        r"\\?\UNC\localhost\C$\..\C$\x",
        r"\\?\UNC\localhost\C$\x\..\y",
        r"\\.\UNC\..\localhost\C$\x",
        r"\\fileserver\C$\x",
        r"\\localhost\share\x",
        r"\\localhost.evil.example\C$\x",
        "\\\\localhost\\\u017f$\\x",
        "\\\\localhost\\\u212a$\\x",
        r"C:\x",
        r"\\MYHOST\C$\x",
        r"\\myhost\c$\x",
        r"\\10.1.2.3\C$\x",
        r"\\fd00::5\C$\x",
        r"\\fd00--5.ipv6-literal.net\C$\x",
        r"\\?\UNC\MyHost\C$\x\..\y",
        r"\\.\UNC\myhost.\C$\x",
        "//myhost/C$/x",
        r"\\myhost.evil.example\C$\x",
        r"\\myhostx\C$\x",
        r"\\10.1.2.30\C$\x",
        r"\\DUNCAN-PC\C$\..\x",
        r"\\?\UNC\duncan-pc\C$\..\x",
        r"\\;LanmanRedirector\localhost\C$\x",
        r"\\.\UNC\;LanmanRedirector\;Z:0000000000012345\127.0.0.1\C$\x",
        r"\\;LanmanRedirector\fileserver\C$\x",
        r"\\[::1]\C$\x",
        r"\\?\UNC\[::1]\C$\x",
        r"\\0:0:0:0:0:0:0:1\C$\x",
        r"\\--1.IPV6-LITERAL.NET\C$\x",
        r"\\0-0-0-0-0-0-0-1.ipv6-literal.net\C$\x",
        r"\\::ffff:127.0.0.1\C$\x",
        r"\\127.1\C$\x",
        r"\\0x7f000001\C$\x",
        r"\\localhost.\C$\x",
        r"\\[localhost]\C$\x",
        r"\\[2001:db8::1]\C$\x",
        r"\\10.1.515\C$\x",
        r"\\[fd00:0:0:0:0:0:0:5]\C$\x",
        r"\\fd00-0-0-0-0-0-0-5.ipv6-literal.net\C$\x",
        r"\\box.ipv6-literal.net\C$\x",
        r"\\127.000.000.001\C$\x",
        r"\\010.001.002.003\C$\x",
        r"\\::1%1\C$\x",
        r"\\--1s1.ipv6-literal.net\C$\x",
        r"\\;WebDavRedirector\localhost\C$\x",
        r"\\;lanmanredirector\localhost\C$.\x",
        r"\\;LanmanRedirector\\localhost\C$\x",
        r"\\;LanmanRedirector\;A\;B\localhost\C$\x",
        r"\\::1.\C$\x",
        r"\\[::1].\C$\x",
        r"\\--1.ipv6-literal.net.\C$\x",
        r"\\fd00::5%3\C$\x",
        r"\\fd00--5s3.ipv6-literal.net\C$\x",
        r"\\fe80--5s7.ipv6-literal.net\C$\x",
        r"\\fe80--5s12.ipv6-literal.net\C$\x",
        r"\\fe80::5\C$\x",
        r"\\fe80::5%07\C$\x",
        r"\\fe80--5s00.ipv6-literal.net\C$\x",
        r"\\::1%0\C$\x",
        r"\\--1s1.ipv6-literal.net\C$\x",
        r"\\;LanmanRedirector\localhost\D$\..\C$\x",
        r"\\;LanmanRedirector\localhost\C$\..\..\x",
        r"//;A/;B/localhost/C$/../D$./x",
        "\\\\\u0414\u041e\u041c-pc\\C$\\x",
        "\\\\\u0434\u043e\u043c-pc\\C$\\x",
    ],
)
def test_the_launcher_folds_a_loopback_share_as_the_sensitive_path_checks_do(
    monkeypatch, path
) -> None:
    """The launcher imports nothing of Kiro Crew, so it keeps its own copy of the fold,
    given this machine's own names and addresses through its plan."""
    ours, theirs = launcher._ADMIN_SHARE, paths_resolver._ADMIN_SHARE_RE
    assert (ours.pattern, ours.flags) == (theirs.pattern, theirs.flags)
    monkeypatch.setattr(paths_resolver, "_ON_WINDOWS", True)
    for hosts in ((), _OWN):
        monkeypatch.setattr(paths_resolver, "_own_share_hosts", lambda h=hosts: frozenset(h))
        monkeypatch.setattr(launcher, "_OWN_HOSTS", hosts)
        assert launcher._fold_loopback_admin_share(path) == (
            paths_resolver._fold_loopback_admin_share(path)
        )


def test_the_plan_carries_this_machines_own_hosts_to_the_launcher(monkeypatch, tmp_path) -> None:
    r"""A drive letter mapped to ``\\MYHOST\C$\Users`` resolves to that share, which opens
    ``C:\Users``. The gateway writes this machine's own names to the plan, and with them
    the user folder reached that way is still the user folder; another host stays apart."""
    monkeypatch.setattr(paths_resolver, "_own_share_hosts", lambda: frozenset({"MYHOST"}))
    monkeypatch.setattr(sandbox_windows, "_ensure_run_dir", lambda: str(tmp_path))
    monkeypatch.setattr(sandbox_windows, "config_dir", lambda: tmp_path / "data")
    _argv, written = sandbox_windows.mask_argv(
        ["codex"], mode="auto", hidden=[str(tmp_path / ".aws")], state=()
    )
    with open(written, encoding="utf-8") as handle:
        assert json.load(handle)["own_hosts"] == ["MYHOST"]
    monkeypatch.setattr(launcher, "os", _NT_OS)
    monkeypatch.setattr(launcher, "_OWN_HOSTS", ())
    home = r"C:\Users\alice"
    body = {"version": launcher.PLAN_VERSION, "hide": [home + r"\.aws"], "home": home}
    body["data_home"] = home + r"\.kiro\crew"
    project = r"\\myhost\C$\Users\alice"
    assert launcher.project_refusal(project, home, body["data_home"]) == ""
    plan_path = tmp_path / "plan.json"
    for bad in ("MYHOST", [""], [1]):
        plan_path.write_text(json.dumps({**body, "own_hosts": bad}), encoding="utf-8")
        with pytest.raises(launcher.Refusal):
            launcher.load_plan(str(plan_path))
    plan_path.write_text(json.dumps({**body, "own_hosts": ["MYHOST"]}), encoding="utf-8")
    plan = launcher.load_plan(str(plan_path))
    assert launcher.project_refusal(project, plan["home"], plan["data_home"]) == ""
    launcher.fold_own_hosts(plan)
    got = launcher.project_refusal(project, plan["home"], plan["data_home"])
    assert "your user folder" in got, got
    assert launcher.project_refusal(r"\\otherhost\C$\Users\alice", home, home + r"\d") == ""


def test_the_launcher_run_folds_the_plans_own_hosts_before_any_folder_rule(
    monkeypatch, tmp_path
) -> None:
    r"""``_run`` hands the plan's ``own_hosts`` to the fold before it loads Windows, so
    ``\\MYHOST\C$\Users\alice`` is the user folder for every rule the mask then applies."""
    monkeypatch.setattr(launcher, "os", _NT_OS)
    # Saved as it is, so teardown restores it.
    monkeypatch.setattr(launcher, "_OWN_HOSTS", launcher._OWN_HOSTS)

    def no_windows():
        raise OSError(5, "stopped before any Win32 call")

    monkeypatch.setattr(launcher, "_win", no_windows)
    home = r"C:\Users\alice"
    data_home = home + r"\.kiro\crew"
    body = {"version": launcher.PLAN_VERSION, "hide": [home + r"\.aws"], "home": home}
    body.update(data_home=data_home, own_hosts=["MYHOST"])
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(body), encoding="utf-8")
    assert launcher._run([str(plan_path), "codex"]) == launcher.EXIT_REFUSED
    got = launcher.project_refusal(r"\\myhost\C$\Users\alice", home, data_home)
    assert "your user folder" in got, got
