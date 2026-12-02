"""Strict-identity diagnostics: the refusal names its cause, and doctor reports it.

Two surfaces are under test, and they exist for two different readers:

1. :func:`kiro_crew.mcp_core.strict_identity_diagnosis` — the reader who just
   had a tool refused. Every strict refusal already said WHAT was refused; none
   said why THIS install cannot answer "which session is calling", so there was
   no next step. The diagnosis is appended to the refusal text.
2. ``cli_doctor._doctor_strict_identity`` — the reader doing a checkup before
   hitting the wall.

Both are REPORTS. ``mcp_gateway.stub_servers`` is empty by default on purpose
(routing starts a broker plus a stub per server), so neither surface repairs
anything.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew import cli_doctor, mcp_core


class TestStrictIdentityDiagnosis:
    """The machine-specific reason strict identity is unavailable."""

    def test_empty_when_identity_resolves(self, monkeypatch) -> None:
        """A caller appends this unconditionally, so a resolvable identity must
        produce nothing rather than a misleading explanation."""
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:chat-7")
        assert mcp_core.strict_identity_diagnosis() == ""

    def test_names_the_routing_gap_and_the_fix(self, monkeypatch) -> None:
        """The no-channel case: no env identity and no gateway caller. The text
        must name the server, the config key, and why the backend cannot supply
        an env identity — that last part is what stops a reader concluding their
        session is broken."""
        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        monkeypatch.delenv("KIROCREW_HOST_PID", raising=False)
        with patch.object(mcp_core, "current_caller", return_value=None):
            out = mcp_core.strict_identity_diagnosis("kirocrew-dashboard")
        assert "kirocrew-dashboard" in out
        assert "mcp_gateway.stub_servers" in out
        assert "session-unbound" in out
        assert "doctor" in out

    @pytest.mark.parametrize(
        "inherited",
        [
            pytest.param({}, id="daemon-environment"),
            pytest.param({"KIROCREW_HOST_PID": "4242"}, id="with-a-host-pid"),
            pytest.param({"KIROCREW_STUB_SESSION_TOKEN": "a" * 64}, id="with-a-session-token"),
        ],
    )
    def test_a_pooled_backend_names_the_missing_claim_not_routing(
        self, monkeypatch, inherited
    ) -> None:
        """A backend the MCP gateway daemon spawned is routed already, so it must
        not be told to add itself to ``mcp_gateway.stub_servers``.

        Its environment is the daemon's, with no session token and no launcher
        pid, which is the shape the unrouted branch reads. The pool marker is what
        tells the two apart, and it is read before the token and host-pid branches,
        so a value a pooled backend happens to carry does not turn the text back
        into theirs. The text has to name what a pooled backend lacks, a caller the
        daemon verified, without naming one cause: the daemon withholds a caller
        for more than one connection state, and the backend cannot tell which.
        """
        from kiro_crew import mcp_shared
        from kiro_crew.install_liveness import POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE

        monkeypatch.setenv(POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE)
        for name in ("KIROCREW_STUB_SESSION_TOKEN", "KIROCREW_HOST_PID", "KIROCREW_SESSION_KEY"):
            monkeypatch.delenv(name, raising=False)
        for name, value in inherited.items():
            monkeypatch.setenv(name, value)
        with (
            patch.object(mcp_core, "current_caller", return_value=None),
            patch.object(mcp_core, "_resolve_session_key_strict", return_value=""),
        ):
            out = mcp_core.strict_identity_diagnosis("kirocrew-cron")
            ledger_refusal = mcp_core.require_strict_session_key("Error: refused.")[1]
        assert "kirocrew-cron runs as a backend of the MCP gateway daemon" in out
        assert "identity claim" in out and "when each turn starts" in out
        assert "unclaimed session token" not in out and "identity deferred" not in out
        assert "already routed through the gateway" in out
        assert "is not in mcp_gateway.stub_servers" not in out
        assert "session-unbound" not in out
        assert "did not verify" not in out
        assert mcp_shared.external_client_identity_note("kirocrew-cron") not in out
        # The strict gate appends the same text, naming kirocrew-core by default.
        assert ledger_refusal.startswith("Error: refused. No calling session on this call")
        assert "kirocrew-core runs as a backend of the MCP gateway daemon" in ledger_refusal
        assert "is not in mcp_gateway.stub_servers" not in ledger_refusal

    def test_a_declared_host_pid_points_at_signing_not_routing(self, monkeypatch) -> None:
        """When the launcher DID declare a host pid the channel exists and the
        sidecar is what failed, so advising the operator to route the server
        would send them to the wrong place."""
        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        monkeypatch.setenv("KIROCREW_HOST_PID", "4242")
        with (
            patch.object(mcp_core, "current_caller", return_value=None),
            patch.object(mcp_core, "_resolve_session_key_strict", return_value=""),
        ):
            out = mcp_core.strict_identity_diagnosis()
        assert "did not verify" in out
        assert "trust root" in out
        assert "mcp_gateway.stub_servers" not in out

    def test_signing_refusal_names_the_searched_mapping_path(self, monkeypatch, tmp_path) -> None:
        """The refusal must say WHERE the verifier looked.

        When an agent spec pins a foreign ``KIROCREW_HOME`` into the stub's
        environment, the mapping is searched in a home the real gateway never
        writes. Without the resolved path in the message, the operator is sent
        to ``kirocrew doctor`` on the real gateway — which reports a healthy
        trust root and points nowhere near the poisoned home.
        """
        from kiro_crew.config import paths as config_paths

        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        monkeypatch.setenv("KIROCREW_HOST_PID", "4242")
        poisoned = tmp_path / "poisoned-home"
        monkeypatch.setenv("KIROCREW_HOME", str(poisoned))
        mapping = poisoned.resolve() / "session_pid_4242.txt"
        with (
            patch.object(mcp_core, "current_caller", return_value=None),
            patch.object(mcp_core, "_resolve_session_key_strict", return_value=""),
        ):
            out = mcp_core.strict_identity_diagnosis()
            assert f"mapping searched: {mapping}" in out

            # The wording is existence-independent: a mapping that exists (but
            # fails the HMAC check) produces the identical suffix, still naming
            # the path.
            config_paths.config_dir().mkdir(parents=True, exist_ok=True)
            mapping.write_text("dashboard:chat-1\n", encoding="utf-8")
            out_present = mcp_core.strict_identity_diagnosis()
            assert f"mapping searched: {mapping}" in out_present
            assert out_present == out

    def test_signing_refusal_wording_is_not_an_existence_oracle(
        self, monkeypatch, tmp_path
    ) -> None:
        """The wording must not vary with what is at the mapping path.

        The mapping directory is same-uid agent-writable, so an agent can plant
        a symlink at the mapping path aimed at a guessed sensitive target. Any
        wording that differs between present/absent/planted would leak
        existence through the refusal text; the suffix only names the path the
        verifier searched.
        """
        from kiro_crew.config import paths as config_paths

        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        monkeypatch.setenv("KIROCREW_HOST_PID", "4242")
        home = tmp_path / "home"
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        mapping = home.resolve() / "session_pid_4242.txt"
        with (
            patch.object(mcp_core, "current_caller", return_value=None),
            patch.object(mcp_core, "_resolve_session_key_strict", return_value=""),
        ):
            absent = mcp_core.strict_identity_diagnosis()
            config_paths.config_dir().mkdir(parents=True, exist_ok=True)
            # Dangling symlink at the mapping path, aimed at a guessed target.
            mapping.symlink_to(tmp_path / "guessed-secret-that-does-not-exist")
            planted = mcp_core.strict_identity_diagnosis()
        assert f"mapping searched: {mapping}" in absent
        assert planted == absent, "wording varied with filesystem state: existence oracle"

    def test_the_diagnostic_never_creates_the_home_directory(self, monkeypatch, tmp_path) -> None:
        """Naming a path must not materialize it.

        ``config_dir()`` mkdirs as start-of-process maintenance; a diagnostic
        that inherited that side effect would raise on an uncreatable home —
        replacing the denial it decorates with a crash — and would create
        directories from a message-formatting path.
        """
        from kiro_crew.session_pid_sig import session_pid_mapping_path

        home = tmp_path / "never-created"
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        mapping = session_pid_mapping_path("4242")
        assert mapping == home.resolve() / "session_pid_4242.txt"
        assert not home.exists(), "the diagnostic resolver must not mkdir the home"

    @pytest.mark.parametrize(
        "exc",
        [OSError("uncreatable home"), RuntimeError("no home directory"), ValueError("garbage")],
        ids=["oserror", "runtimeerror", "valueerror"],
    )
    def test_an_unresolvable_home_keeps_the_generic_denial(self, monkeypatch, exc) -> None:
        """A path-resolution error downgrades the message, never the denial.

        Strict tools append this diagnosis to their refusal; if resolving the
        mapping path raises, the tool would error instead of returning its
        denial. ``Path.home()`` raises RuntimeError (not OSError) when neither
        HOME nor USERPROFILE resolves, so every arm the except clause names is
        exercised. The generic wording is the fallback.
        """
        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        monkeypatch.setenv("KIROCREW_HOST_PID", "4242")
        with (
            patch.object(mcp_core, "current_caller", return_value=None),
            patch.object(mcp_core, "_resolve_session_key_strict", return_value=""),
            patch.object(
                mcp_core,
                "session_pid_mapping_path",
                side_effect=exc,
            ),
        ):
            out = mcp_core.strict_identity_diagnosis()
        assert "did not verify" in out
        assert "trust root" in out
        assert "mapping" not in out.split("did not verify")[1].split(".")[0]


class TestExternalClientNote:
    """Three refusals, one missing identity, one sentence set.

    A ``kirocrew-core`` an editor spawns from its own MCP config has no identity
    channel and never will. With ``KIROCREW_SESSION_KEY`` copied into that config
    the tool-policy gate refuses every call (``identity_unattested``); without it
    ``memory_recall`` refuses through the strict diagnosis and ``learn_add`` hands
    back the gateway's bare ``missing X-Session-Key``. Each refusal keeps its own
    decision and its own leading text; what these tests pin is that all three
    append the SAME explanation, and that a server the gateway did start does
    not get it.
    """

    @staticmethod
    def _unspawned(monkeypatch) -> None:
        monkeypatch.delenv("KIROCREW_STUB_SESSION_TOKEN", raising=False)
        monkeypatch.delenv("KIROCREW_HOST_PID", raising=False)

    def test_the_note_is_actionable_and_names_no_machine(self) -> None:
        from kiro_crew import mcp_shared

        note = mcp_shared.external_client_identity_note()
        # What the reader must learn, in the words they will search for.
        assert "not started by a Kiro Crew session" in note
        assert "not supported" in note
        assert "KIROCREW_SESSION_KEY" in note and "not a credential" in note
        assert "identity_unattested" in note
        assert "learn_list" in note and "local_knowledge_search" in note
        assert "dashboard" in note
        assert "connect INTO a Kiro Crew session" in note
        assert "~/.kiro/settings/mcp.json" in note
        assert "docs/architecture/mcp.md" in note
        # The server name is substituted, so kirocrew-dashboard's refusal
        # does not blame kirocrew-core.
        assert "kirocrew-dashboard" in mcp_shared.external_client_identity_note(
            "kirocrew-dashboard"
        )
        # No absolute path or host name: this text is echoed to the model and
        # to Slack. The two tilde paths are documentation locations.
        for token in note.replace("~/.kiro/settings/mcp.json", "").split():
            assert not token.startswith("/"), token

    def test_strict_diagnosis_appends_it_when_nothing_spawned_this_server(
        self, monkeypatch
    ) -> None:
        """Path 2: ``memory_recall`` (no env var). The existing no-channel text is
        kept verbatim as the prefix; the note follows it."""
        from kiro_crew import mcp_shared

        self._unspawned(monkeypatch)
        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        with patch.object(mcp_core, "current_caller", return_value=None):
            out = mcp_core.strict_identity_diagnosis()
        assert "No identity channel on this install" in out
        assert "mcp_gateway.stub_servers" in out
        assert out.endswith(mcp_shared.external_client_identity_note())

    def test_strict_diagnosis_keeps_its_wording_for_a_gateway_spawned_server(
        self, monkeypatch
    ) -> None:
        """A token on the element means the gateway spawned this server and the
        trust root is what failed; the external-client note would point away from
        it, so the existing text stays byte-identical."""
        from kiro_crew import mcp_shared

        monkeypatch.setenv("KIROCREW_STUB_SESSION_TOKEN", "tok")
        monkeypatch.delenv("KIROCREW_HOST_PID", raising=False)
        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        with (
            patch.object(mcp_core, "current_caller", return_value=None),
            patch.object(mcp_core, "_resolve_session_key_strict", return_value=""),
        ):
            out = mcp_core.strict_identity_diagnosis()
        assert "signed mapping did not verify" in out
        assert mcp_shared.external_client_identity_note() not in out

        monkeypatch.delenv("KIROCREW_STUB_SESSION_TOKEN", raising=False)
        monkeypatch.setenv("KIROCREW_HOST_PID", "4242")
        with (
            patch.object(mcp_core, "current_caller", return_value=None),
            patch.object(mcp_core, "_resolve_session_key_strict", return_value=""),
        ):
            out = mcp_core.strict_identity_diagnosis()
        assert "signed pid mapping" in out
        assert mcp_shared.external_client_identity_note() not in out

    def test_memory_recall_refusal_carries_the_note(self, monkeypatch) -> None:
        from kiro_crew import mcp_shared
        from kiro_crew.mcp_tools import learn

        self._unspawned(monkeypatch)
        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        with patch.object(mcp_core, "current_caller", return_value=None):
            out = learn.memory_recall("memory_recall", {"query": "anything"})
        assert out.startswith("Error: memory recall requires an established session")
        assert out.endswith(mcp_shared.external_client_identity_note())

    def test_learn_add_maps_the_bare_missing_header_to_the_same_note(self, monkeypatch) -> None:
        """Path 3: the gateway's 400 ``missing_session_key`` is the same missing
        identity as the other two, so ``learn_add`` answers with the same text
        instead of the HTTP body's ``missing X-Session-Key``."""
        from kiro_crew import mcp_shared
        from kiro_crew.mcp_tools import learn

        self._unspawned(monkeypatch)
        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        posted: list = []

        def fake_post(path, body=None, **kw):
            posted.append((path, body))
            return {"error": "missing X-Session-Key", "code": "missing_session_key"}

        monkeypatch.setattr(mcp_core, "_post", fake_post)
        monkeypatch.setattr(mcp_core, "_vet_memory_writes_governance", lambda *_a: None)
        with patch.object(mcp_core, "current_caller", return_value=None):
            out = learn.learn_add("learn_add", {"rule": "r", "category": "knowledge"})
        # The write was still attempted exactly as before: the mapping is on
        # the ANSWER, not on the decision to post.
        assert posted and posted[0][0] == "/api/lessons"
        assert out.startswith("Error: lesson was NOT saved")
        assert "requires an established session" in out
        assert "missing X-Session-Key" not in out
        assert out.endswith(mcp_shared.external_client_identity_note())

    def test_learn_add_leaves_every_other_error_as_it_was(self, monkeypatch) -> None:
        """Only the missing-identity code is mapped; a different backend error --
        and the same wording under a different code -- pass through unchanged."""
        from kiro_crew.mcp_tools import learn

        monkeypatch.setattr(mcp_core, "_vet_memory_writes_governance", lambda *_a: None)
        for body in (
            {"error": "store refused", "code": "store_refused"},
            {"error": "missing X-Session-Key", "code": "some_other_code"},
            {"error": "plain failure"},
        ):
            monkeypatch.setattr(mcp_core, "_post", lambda *_a, _b=body, **_k: _b)
            out = learn.learn_add("learn_add", {"rule": "r", "category": "knowledge"})
            assert out == f"Error: {body['error']}"

    def test_learn_remove_maps_the_same_code_and_says_nothing_was_removed(
        self, monkeypatch
    ) -> None:
        """The DELETE route answers the same ``missing_session_key`` 400, so the
        sibling tool answers with the same refusal -- and, being a destructive
        verb, keeps saying that nothing was removed."""
        from kiro_crew import mcp_shared
        from kiro_crew.mcp_tools import learn

        self._unspawned(monkeypatch)
        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        monkeypatch.setattr(
            mcp_core,
            "_delete",
            lambda *_a, **_k: {"error": "missing X-Session-Key", "code": "missing_session_key"},
        )
        with patch.object(mcp_core, "current_caller", return_value=None):
            out = learn.learn_remove("learn_remove", {"query": "port"})
        assert out.startswith(
            "No lessons were removed: learn_remove requires an established session"
        )
        assert "missing X-Session-Key" not in out
        assert out.endswith(mcp_shared.external_client_identity_note())
        # Every other delete error is still passed through as it was.
        monkeypatch.setattr(
            mcp_core, "_delete", lambda *_a, **_k: {"error": "boom", "code": "store_refused"}
        )
        assert learn.learn_remove("learn_remove", {"query": "port"}) == "Error: boom"

    def test_the_note_names_only_the_refusing_server(self) -> None:
        """The remediation names THAT server, not kirocrew-core; the "leftover"
        clause appears only for the names Kiro Crew itself once wrote into the
        shared config, since an opt-in server found there is the user's own
        wiring; the read-only tools listed are kirocrew-core's alone; and shipped
        text names no pull request, because a plan is not a step."""
        from kiro_crew import mcp_shared
        from kiro_crew.mcp_cleanup import OPT_IN_BIN_MCP_SERVERS, STALE_MANAGED_MCP_SERVERS

        for server in STALE_MANAGED_MCP_SERVERS:
            note = mcp_shared.external_client_identity_note(server)
            assert f"not to spawn {server} itself" in note
            assert f"a {server} entry in ~/.kiro/settings/mcp.json is leftover" in note
        for server in OPT_IN_BIN_MCP_SERVERS:
            note = mcp_shared.external_client_identity_note(server)
            assert f"not to spawn {server} itself" in note
            assert "leftover" not in note, server
            assert "a kirocrew-core entry" not in note, server
            assert "learn_list" not in note, server
        core = mcp_shared.external_client_identity_note()
        assert "learn_list" in core and "local_knowledge_search" in core
        assert "PR #" not in core and "#7415" not in core

    def test_all_three_refusals_share_one_string(self, monkeypatch) -> None:
        """The point of the change: one explanation, not three."""
        from kiro_crew import mcp_shared
        from kiro_crew.mcp_tools import learn

        self._unspawned(monkeypatch)
        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        monkeypatch.setattr(
            mcp_core,
            "_post",
            lambda *_a, **_k: {"error": "missing X-Session-Key", "code": "missing_session_key"},
        )
        monkeypatch.setattr(mcp_core, "_vet_memory_writes_governance", lambda *_a: None)
        note = mcp_shared.external_client_identity_note()
        with patch.object(mcp_core, "current_caller", return_value=None):
            recall = learn.memory_recall("memory_recall", {"query": "q"})
            add = learn.learn_add("learn_add", {"rule": "r"})
            diag = mcp_core.strict_identity_diagnosis()
        assert note and all(note in text for text in (recall, add, diag))


class TestRefusalsCarryTheDiagnosis:
    """The tool-layer refusals that own strict-identity text append it.

    Asserted per call site rather than by grep: a refusal that silently loses
    the diagnosis is the regression this pins.
    """

    _MARKER = " [why: no identity channel]"

    def test_ledger_refusal_carries_it(self, monkeypatch) -> None:
        from kiro_crew.mcp_tools import ledger

        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "")
        monkeypatch.setattr(mcp_core, "strict_identity_diagnosis", lambda *a: self._MARKER)
        _sk, err = ledger._strict_session_key()
        assert err.startswith("Error:") and self._MARKER in err

    def test_strict_app_tool_refusal_carries_it(self, monkeypatch) -> None:
        from kiro_crew.mcp_tools import app_tools

        strict = SimpleNamespace(decl=SimpleNamespace(strict_session=True))
        monkeypatch.setattr(app_tools, "declared", lambda name: strict)
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "")
        monkeypatch.setattr(mcp_core, "strict_identity_diagnosis", lambda *a: self._MARKER)
        err = app_tools.app_agent_tool("any_strict_tool", {})
        assert err.startswith("Error:") and self._MARKER in err

    def test_every_strict_refusal_string_carries_it(self) -> None:
        """Source-level completeness check across the modules that own strict
        refusal text. A sibling refusal added later without the diagnosis is the
        exact regression that made this change necessary in the first place —
        five sites had it, four did not, and the four were invisible.
        """
        import re

        # For modules migrated to the shared reflexive-tool gate the
        # diagnosis is appended INSIDE mcp_core.require_strict_session_key, so
        # the marker to count is the gate call itself; mcp_cron composes its
        # refusal (and diagnosis) separately and keeps the direct token.
        roots = {
            "mcp_tools/ledger.py": "require_strict_session_key(",
            "mcp_tools/app_tools.py": "require_strict_session_key(",
            "mcp_tools/messaging.py": "require_strict_session_key(",
            "mcp_dashboard.py": "require_strict_session_key(",
            "mcp_cron.py": "strict_identity_diagnosis(",
        }
        src_root = Path(mcp_core.__file__).parent
        # Refusal text that means "I could not tell which session is calling".
        pattern = re.compile(
            r"cannot verify (which session|caller identity)"
            r"|could not be verified strictly"
            r"|cannot determine which session"
            r"|cannot be identified well enough"
            r"|needs a directly-identified dashboard session"
        )
        for rel, marker in roots.items():
            # The dashboard server's refusals live in its facade and its sibling owners.
            family = sorted(src_root.glob("mcp_dashboard*.py")) if rel == "mcp_dashboard.py" else []
            text = "".join(p.read_text(encoding="utf-8") for p in family or [src_root / rel])
            refusals = len(pattern.findall(text))
            wired = text.count(marker)
            assert refusals > 0, f"{rel}: expected strict refusal text"
            assert wired >= refusals, (
                f"{rel}: {refusals} strict refusal(s) but only {wired} carry the "
                f"diagnosis — a refusal without it leaves the reader no next step"
            )


class TestDoctorStrictIdentity:
    """``kirocrew doctor`` answers the question without waiting for a refusal."""

    class _Cfg:
        class _GW:
            def __init__(self, routed):
                self.stub_servers = routed

        def __init__(self, routed):
            self.mcp_gateway = self._GW(routed)

    def _darwin(self, monkeypatch) -> None:
        monkeypatch.setattr(cli_doctor._plat, "system", lambda: "Darwin")

    def test_all_routed_reports_configuration_only(self, monkeypatch, capsys) -> None:
        self._darwin(monkeypatch)
        cli_doctor._doctor_strict_identity(self._Cfg(list(cli_doctor._STRICT_IDENTITY_SERVERS)))
        out = capsys.readouterr().out
        assert "routing configured" in out and "live session identity not verified" in out
        assert "per-call caller" in out and "✅" not in out

    def test_unrouted_names_the_servers_and_the_affected_tools(self, monkeypatch, capsys) -> None:
        self._darwin(monkeypatch)
        cli_doctor._doctor_strict_identity(self._Cfg(["aws-mcp"]))
        out = capsys.readouterr().out
        assert "not routed through the gateway" in out
        assert "kirocrew-core" in out and "kirocrew-dashboard" in out
        assert "monitor_start" in out and "session_ledger" in out

    def test_unrouted_is_not_reported_as_a_missing_identity_channel(
        self, monkeypatch, capsys
    ) -> None:
        """An unrouted server is the stock topology, not a refusal cause.

        Each session's managed MCP element carries a signed per-session token
        that the strict resolver reads with no gateway, so "no identity channel"
        / "are refused while a server is unrouted" sent a reader to blame routing
        for a cron_add refusal. The note must say routing is optional, point at
        the refusal's own diagnosis, and stop asserting a refusal it cannot see.
        """
        self._darwin(monkeypatch)
        cli_doctor._doctor_strict_identity(self._Cfg([]))
        out = capsys.readouterr().out
        lowered = " ".join(out.lower().split())
        assert "no identity channel" not in lowered
        assert "are refused while" not in lowered
        assert "needs no change" in lowered
        assert "per-session token" in lowered
        assert "cron_add" in out

    def test_it_never_makes_doctor_exit_nonzero(self, monkeypatch, capsys) -> None:
        """The line is a NOTE, not a problem. ``stub_servers`` is empty by
        default, so appending to doctor's ``issues`` would make a stock install
        exit 1 and break ``kirocrew doctor && kirocrew gateway`` — the failure
        the speech-to-text section is written to avoid. Signature-enforced: the
        function takes no ``issues`` list at all, so it structurally cannot.
        """
        import inspect

        params = inspect.signature(cli_doctor._doctor_strict_identity).parameters
        assert list(params) == ["cfg"], "no issues list may be threaded in"
        self._darwin(monkeypatch)
        cli_doctor._doctor_strict_identity(self._Cfg([]))
        out = capsys.readouterr().out
        # Neutral marker, not a warning glyph: doctor's ⚠ lines read as work to do.
        assert "⚠" not in out

    def test_it_reports_rather_than_prescribes(self, monkeypatch, capsys) -> None:
        """Routing is an opt-in topology change (a broker plus a stub per
        server), so the note must say that leaving it unrouted is valid —
        otherwise doctor reads as demanding a change the design made optional."""
        self._darwin(monkeypatch)
        cli_doctor._doctor_strict_identity(self._Cfg([]))
        out = capsys.readouterr().out
        assert "valid choice" in out
        assert "broker" in out

    def test_skipped_where_the_env_channel_exists(self, monkeypatch, capsys) -> None:
        """On Linux the sandbox launcher exports ``KIROCREW_HOST_PID``, so
        routing is not what decides whether strict identity resolves — warning
        there would be false."""
        monkeypatch.setattr(cli_doctor._plat, "system", lambda: "Linux")
        cli_doctor._doctor_strict_identity(self._Cfg([]))
        assert capsys.readouterr().out == ""

    def test_a_malformed_config_does_not_raise(self, monkeypatch, capsys) -> None:
        """Doctor never fails on the object it was handed."""

        class _Broken:
            @property
            def mcp_gateway(self):  # pragma: no cover - raising getter is the point
                raise RuntimeError("no gateway block")

        self._darwin(monkeypatch)
        cli_doctor._doctor_strict_identity(_Broken())
        assert "not routed through the gateway" in capsys.readouterr().out


def test_no_new_dependency_on_a_running_gateway() -> None:
    """The diagnosis is pure inspection of this process's own state: it must not
    reach the gateway, because it runs on the failure path of a tool that could
    not even identify its session."""
    src = (Path(mcp_core.__file__).parent / "mcp_core_parts" / "identity.py").read_text(
        encoding="utf-8"
    )
    body = src.split("def strict_identity_diagnosis(")[1].split("\ndef ")[0]
    for forbidden in ("_api_urlopen", "_get(", "_post(", "urlopen", "requests."):
        assert forbidden not in body, f"diagnosis must not call {forbidden}"
