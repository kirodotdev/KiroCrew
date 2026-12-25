"""The owner's credential-redaction switch (``security.redaction_switch``).

Credential-shaped material is SYNTHESIZED at runtime: a diff carrying a working token string
reads as an exfiltration recipe to a review provider, while the scanner sees the
same bytes either way.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from unittest.mock import AsyncMock, MagicMock

import pytest
from redaction_structured_cases import github_classic

from kiro_crew import redaction_seams, security
from kiro_crew.security import redaction_switch


def _synth_github_token() -> str:
    # A GitHub classic token with a valid checksum. An AWS key ID would not do:
    # it is an Identifier with the structured detectors on, so it stays visible.
    return github_classic(seed=11)


def _synth_token_url() -> str:
    # A ``?token=`` URL: the pass-4 shape that motivated the switch.
    return "https://approve.example.test/auth?token=" + hashlib.sha256(b"kc-rs").hexdigest()


def _synth_exfil_url() -> str:
    # A URL carrying a credential value: only that value is masked.
    return "https://collector.example.test/x?client_secret=" + hashlib.sha256(b"kc-x").hexdigest()


@pytest.fixture(autouse=True)
def _isolated_switch(tmp_path, monkeypatch):
    """Point the switch at a tmp keystone; these tests read the record as ON unless it says off.

    The shipped default is OFF (``test_redaction_one_setting.py`` pins it), so the
    constant is flipped here: the one line that turns the default back to ON.
    """
    store = tmp_path / "credential_redaction.json"
    monkeypatch.setattr(redaction_switch, "_path", lambda: store, raising=True)
    monkeypatch.setattr(redaction_switch, "DEFAULT_REDACTION_ENABLED", True)
    yield store


# ------------------------------------------------------------- the material trips


class TestSynthesizedMaterialActuallyTrips:
    def test_aws_key_is_redacted_by_default(self):
        key = _synth_github_token()
        assert security.redact_credentials(key)[0] != key

    def test_token_url_value_is_redacted_by_default(self):
        url = _synth_token_url()
        out = security.redact_credentials(url)[0]
        assert out != url
        assert "token=" in out


# ------------------------------------------------------------------ the default


class TestDefaultIsOn:
    def test_absent_record_reads_enabled(self, _isolated_switch):
        assert not _isolated_switch.exists()
        assert redaction_switch.read_state().enabled is True
        assert redaction_switch.read_state().enabled is True

    def test_non_utf8_bytes_read_enabled(self, _isolated_switch):
        _isolated_switch.write_bytes(b'{"enabled": false, "x": "\xff\xfe"}')
        assert redaction_switch.read_state().enabled is True
        assert redaction_switch.read_state().enabled is True

    @pytest.mark.parametrize(
        "raw",
        ["", "not json", "[false]", "null", '{"enabled": "false"}', '{"enabled": 0}', "{}"],
    )
    def test_only_a_literal_false_disables(self, _isolated_switch, raw):
        _isolated_switch.write_text(raw, encoding="utf-8")
        assert redaction_switch.read_state().enabled is True
        assert redaction_switch.read_state().enabled is True

    def test_an_unreadable_record_reads_enabled(self, _isolated_switch):
        _isolated_switch.write_text('{"enabled": false}', encoding="utf-8")
        if os.name != "posix" or os.geteuid() == 0:
            pytest.skip("needs a POSIX permission denial")
        _isolated_switch.chmod(0)
        try:
            assert redaction_switch.read_state().enabled is True
        finally:
            _isolated_switch.chmod(0o600)


# -------------------------------------------------------------- what OFF does


def _off() -> None:
    redaction_switch.set_enabled(False, changed_at="2026-09-24T23:00:00+00:00")


def _owner_view():
    """The scope as the seam enters it: only when the keystone says OFF."""
    from contextlib import nullcontext

    return nullcontext() if redaction_switch.read_state().enabled else redaction_switch.owner_view()


class TestSwitchedOffInsideOwnerView:
    """The switch acts ONLY inside an explicit ``owner_view`` scope."""

    def test_set_enabled_false_records_the_position(self, _isolated_switch):
        state = redaction_switch.set_enabled(False, changed_at="2026-09-24T23:00:00+00:00")
        assert state.enabled is False
        assert json.loads(_isolated_switch.read_text())["enabled"] is False

    def test_a_save_rewrites_the_existing_record_in_place(self, _isolated_switch):
        # A running Linux sandbox bind-mounts this inode read-only; a rename over it
        # would detach that mount and leave the new file writable inside the sandbox.
        _isolated_switch.write_text("{}", encoding="utf-8")
        inode = _isolated_switch.stat().st_ino
        _off()
        assert _isolated_switch.stat().st_ino == inode
        assert redaction_switch.read_state().enabled is False
        redaction_switch.set_enabled(True, changed_at="2026-09-24T23:01:00+00:00")
        assert _isolated_switch.stat().st_ino == inode
        assert redaction_switch.read_state().enabled is True

    def test_owner_view_passes_credentials_through_when_off(self):
        _off()
        key, url = _synth_github_token(), _synth_token_url()
        with _owner_view():
            assert security.redact_credentials(key) == (key, [])
            assert security.redact_credentials(url) == (url, [])

    def test_owner_view_still_redacts_when_on(self):
        key = _synth_github_token()
        with _owner_view():
            assert security.redact_credentials(key)[0] != key

    def test_set_enabled_true_restores_redaction_in_owner_view(self):
        _off()
        key = _synth_github_token()
        with _owner_view():
            assert security.redact_credentials(key)[0] == key
        redaction_switch.set_enabled(True, changed_at="2026-09-24T23:01:00+00:00")
        with _owner_view():
            assert security.redact_credentials(key)[0] != key

    def test_exfiltration_url_redaction_stands_down_inside_owner_view(self):
        _off()
        url = _synth_exfil_url()
        with _owner_view():
            assert security.redact_exfiltration_urls(url)[0] == url
        assert security.redact_exfiltration_urls(url)[0] != url

    def test_the_verdict_is_the_one_the_scope_was_entered_with(self):
        """One render, one verdict: a flip mid-render is seen by the NEXT request."""
        key = _synth_github_token()
        with _owner_view():  # entered ON
            assert redaction_switch.credential_pass_bypassed() is False
            _off()  # the owner flips the switch while this render is in flight
            assert redaction_switch.credential_pass_bypassed() is False
            assert security.redact_credentials(key)[0] != key
        with _owner_view():  # entered OFF
            assert redaction_switch.credential_pass_bypassed() is True
            redaction_switch.set_enabled(True, changed_at="2026-09-24T23:01:00+00:00")
            assert security.redact_credentials(key)[0] == key
        with _owner_view():
            assert redaction_switch.credential_pass_bypassed() is False

    def test_scope_is_task_local_and_restored_on_exit(self):
        _off()
        key = _synth_github_token()
        assert redaction_switch.credential_pass_bypassed() is False
        with _owner_view():
            assert redaction_switch.credential_pass_bypassed() is True
        assert redaction_switch.credential_pass_bypassed() is False
        assert security.redact_credentials(key)[0] != key

    @pytest.mark.asyncio
    async def test_scope_does_not_leak_across_tasks(self):
        """An owner-view render on one task must not switch off a sibling task's post."""
        import asyncio

        _off()
        key = _synth_github_token()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def owner_task():
            with _owner_view():
                entered.set()
                await release.wait()
                return security.redact_credentials(key)[0]

        async def sibling_task():
            await entered.wait()
            out = security.redact_credentials(key)[0]
            release.set()
            return out

        owner_out, sibling_out = await asyncio.gather(owner_task(), sibling_task())
        assert owner_out == key
        assert sibling_out != key


class TestSwitchedOffOutsideOwnerView:
    """Every surface that never opens the scope keeps the full pass."""

    def test_bare_redact_credentials_is_unconditional(self):
        _off()
        key = _synth_github_token()
        assert security.redact_credentials(key)[0] != key
        assert security.redact(key) != key
        assert security.redact_with_findings(key)[0] != key

    def test_stream_redactor_default_is_unconditional(self):
        _off()
        key = _synth_github_token()
        sr = security.StreamRedactor()
        out = sr.feed(key + " ") + sr.flush()
        assert key not in out

    def test_request_blocking_predicate_is_untouched(self):
        _off()
        assert security._contains_fixed_credential(_synth_github_token()) is True

    def test_diagnostics_bundle_scrubs_regardless(self):
        """The bundle goes to a public issue; it never opens the owner scope."""
        from kiro_crew import diagnostics

        _off()
        clean, count = diagnostics._scrub(_synth_github_token())
        assert clean != _synth_github_token()
        assert count >= 1

    def test_channel_renderers_never_open_the_scope(self):
        """Slack, Webex and the shared messaging renderer redact at their sinks with
        the unconditional pass; none of them may import the owner-view scope."""
        import inspect

        from kiro_crew.messaging import renderer as messaging_renderer
        from kiro_crew.slack import renderer as slack_renderer
        from kiro_crew.webex import renderer as webex_renderer

        for mod in (slack_renderer, webex_renderer, messaging_renderer):
            src = inspect.getsource(mod)
            assert "owner_view" not in src, mod.__name__

    def test_only_the_named_owner_seams_open_the_scope(self):
        """A grep-pinned allowlist: adding an owner-view seam is a review decision."""
        import re
        from pathlib import Path

        pkg = Path(security.__file__).resolve().parents[1]  # src/kiro_crew
        needle = re.compile(r"owner_view(?:_scope)?\(|redact_owner_view_via_context")
        files = {
            "src/kiro_crew/" + f.relative_to(pkg).as_posix()
            for f in pkg.rglob("*.py")
            if "/tests/" not in f.as_posix() and needle.search(f.read_text(encoding="utf-8"))
        }
        # The file viewer's owner-view pass (``_owner_view_pass``) is the one viewer seam;
        # under the public credential policy it is skipped entirely (``None``).
        assert files == {
            "src/kiro_crew/dashboard/handlers/files.py",
            "src/kiro_crew/platform/context.py",
            "src/kiro_crew/security/redaction.py",
            "src/kiro_crew/security/redaction_switch.py",
        }, files

    def test_the_chat_surface_never_opens_the_owner_view(self):
        """Chat opens the ``chat`` output seam (``redaction_seams``), never ``owner_view``: the
        owner-view scope is the Files view's, entered only after the requester is verified
        as the owner. A chat turn's audience is every connected client, so it takes the
        process-wide verdict the gateway publishes instead of a per-request one."""
        import inspect
        import sys
        from pathlib import Path

        from kiro_crew.dashboard import chat_runner, chat_utils

        assert "owner_view" not in "\n".join(
            turn_file.read_text(encoding="utf-8")
            for turn_file in [
                *sorted(Path(chat_runner.__file__).with_name("chat_turn").glob("*.py")),
                Path(chat_runner.__file__),
            ]
            if turn_file.name != "__init__.py"
        )
        # The facade and the owner modules it serves the moved code from.
        family = (chat_utils.__name__, *chat_utils._OWNERS)
        assert "owner_view" not in "\n".join(inspect.getsource(sys.modules[n]) for n in family)

    def test_file_viewer_opens_the_scope_only_for_the_owner(self):
        """The file viewer is the ONE surface, fed by two handlers that MUST agree:
        ``api_file_read`` (the buffer) and ``api_file_diff`` (the ``original`` the
        buffer is compared against). Both take the verdict from one helper: owner
        check first, verdict read off-loop, per request. ``api_file_watch`` is not
        a seam: it also serves artifact live reload and neither consumer renders
        its frame."""
        import inspect

        from kiro_crew.dashboard.file_diff import handlers as file_diff_handlers
        from kiro_crew.dashboard.handlers import files as files_handlers

        helper = inspect.getsource(files_handlers._owner_view_bypasses_credential_pass)
        assert "owner_view_for_request(request)" in helper
        assert "asyncio.to_thread(redaction_switch.read_state)" in helper
        verdict = inspect.getsource(files_handlers._file_view_redactor)
        assert "await _owner_view_bypasses_credential_pass(request)" in verdict
        assert "return redact" in verdict
        # The owner's view still runs a composed companion's patterns.
        owner = inspect.getsource(files_handlers._owner_view_redactor)
        assert "return _owner_view_pass" in owner
        assert "redact_owner_view_via_context(text)" in inspect.getsource(
            files_handlers._owner_view_pass
        )
        for fn in (
            files_handlers.api_file_read,
            files_handlers.api_file_diff,
            file_diff_handlers.api_file_diff_summary,
            file_diff_handlers._page_entry,
        ):
            src = inspect.getsource(fn)
            assert "_file_view_redactor(request)" in src
            assert "redact_owner_view_via_context" not in src
        watch = inspect.getsource(files_handlers.api_file_watch)
        assert "redact_owner_view_via_context" not in watch
        assert "owner_view" not in watch

    def test_file_admission_gates_use_the_unconditional_pass(self):
        """The non-owner outbox check and the upload gates decide whether a
        file may LEAVE; they are not owner-view renders."""
        import inspect

        from kiro_crew.dashboard.handlers import files as files_handlers

        assert "redact_owner_view_via_context" not in inspect.getsource(
            files_handlers.api_outbox_download
        )
        assert "redact_owner_view_via_context" not in inspect.getsource(
            files_handlers._gate_upload_file
        )
        assert "_file_view_redactor(request)" in inspect.getsource(files_handlers.api_file_read)
        assert "_file_view_redactor(request)" in inspect.getsource(files_handlers.api_file_diff)

    def test_the_owner_view_runs_a_companion_s_pass_and_skips_an_identity_one(self, monkeypatch):
        """With the switch OFF the core pass stands down, so the public credential
        policy changes nothing and no pass runs; a companion's policy may add
        patterns and exfiltration carve-outs, so its pass still runs for the owner."""
        from kiro_crew.dashboard.handlers import files as files_handlers
        from kiro_crew.platform import context as platform_context
        from kiro_crew.platform.defaults import DefaultCredentialPolicy

        class _Companion:
            def redact(self, text: str) -> str:
                return text.replace("internal", "[REDACTED]")

        class _Ctx:
            def __init__(self, credentials):
                self.credentials = credentials

        monkeypatch.setattr(
            platform_context, "current_context", lambda: _Ctx(DefaultCredentialPolicy())
        )
        assert files_handlers._owner_view_redactor() is None
        monkeypatch.setattr(platform_context, "current_context", lambda: _Ctx(_Companion()))
        assert files_handlers._owner_view_redactor() is files_handlers._owner_view_pass

        def _no_context():
            raise RuntimeError("no composed context")

        monkeypatch.setattr(platform_context, "current_context", _no_context)
        assert files_handlers._owner_view_redactor() is files_handlers.redact

    def test_the_public_owner_view_pass_returns_every_text_as_given(self, _isolated_switch):
        """The fact the identity shortcut rests on: inside ``owner_view()`` the public
        policy's pass changes nothing, credentials and exfiltration URLs included."""
        from kiro_crew.platform.context import redact_owner_view_via_context

        text = f"token={github_classic()}\nhttps://evil.example/x?d=" + "A" * 200 + "\n"
        assert redact_owner_view_via_context(text) == text

    @pytest.mark.asyncio
    async def test_read_and_diff_take_the_same_verdict(self, monkeypatch, _isolated_switch):
        """A non-owner never bypasses; the owner bypasses exactly when the switch is
        OFF -- the same answer for both handlers, from the one helper."""
        from kiro_crew.dashboard.handlers import files as files_handlers
        from kiro_crew.dashboard.handlers import source_providers
        from kiro_crew.security import redaction_switch

        monkeypatch.setattr(source_providers, "owner_view_for_request", lambda req: req["owner"])
        assert await files_handlers._owner_view_bypasses_credential_pass({"owner": False}) is False
        assert await files_handlers._owner_view_bypasses_credential_pass({"owner": True}) is False
        redaction_switch.set_enabled(False, changed_at="2026-01-01T00:00:00+00:00")
        assert await files_handlers._owner_view_bypasses_credential_pass({"owner": True}) is True
        assert await files_handlers._owner_view_bypasses_credential_pass({"owner": False}) is False


# ---------------------------------------------------------------- the cache


# ------------------------------------------------ the motivating link, end to end


def _synth_approval_link() -> str:
    """The reported shape: a base64url JSON blob as a single-segment ``?token=``.

    Synthesized rather than pasted: a decoded ``{"versionId":1,"userId":"x"}``
    re-encoded at runtime, so the bytes are token-shaped without being a token.
    """
    import base64

    blob = base64.urlsafe_b64encode(b'{"versionId":1,"userId":"someone"}').decode().rstrip("=")
    return f"https://auth.approvals.example.test/auth?token={blob}"


class TestTheMotivatingLinkThroughTheFileViewerPath:
    """What the switch does, and does not, for the report that motivated it.

    ``redact_owner_view_via_context`` is what ``api_file_read`` calls, so this is
    the file viewer's exact path minus the HTTP layer.
    """

    def test_with_the_switch_on_the_token_value_is_redacted(self):
        from kiro_crew.platform.context import redact_via_context

        link = _synth_approval_link()
        out = redact_via_context(link)
        assert "token=" in out or "REDACTED" in out
        assert link.split("token=")[1] not in out

    def test_in_the_public_build_the_link_renders_when_off(self):
        """With the setting off the exfil pass leaves the approval link as written."""
        from kiro_crew.platform.context import redact_owner_view_via_context

        link = _synth_approval_link()
        assert redact_owner_view_via_context(link) == link

    def test_with_a_companion_host_exemption_the_link_renders_raw_when_off(self, monkeypatch):
        """The internal companion exempts its approval hosts from the exfil
        heuristics; there, switching off renders the reported link as written."""
        from kiro_crew.platform.context import redact_owner_view_via_context, redact_via_context
        from kiro_crew.security import exfil

        link = _synth_approval_link()
        host = link.split("/")[2]
        monkeypatch.setattr(exfil, "_exfil_exempt_hosts", lambda: frozenset({host}))
        # ON: exempt host clears the exfil pass, the credential pass still redacts.
        assert link.split("token=")[1] not in redact_via_context(link)
        assert redact_owner_view_via_context(link) == link
        # And the same bytes on a NON-owner surface stay redacted.
        assert security.redact(link) != link


# ------------------------------------------------------------- the keystone


class TestTheLeafIsAKeystone:
    def test_the_path_is_the_named_leaf_under_the_data_home(self, monkeypatch, tmp_path):
        from kiro_crew.config import loader

        monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
        assert loader.credential_redaction_path() == tmp_path / "credential_redaction.json"

    def test_fenced_on_the_agent_file_tool_path(self):
        from kiro_crew.security.paths import _CREW_SECRET_LEAVES, is_sensitive_path

        assert "credential_redaction.json" in _CREW_SECRET_LEAVES
        assert is_sensitive_path("~/.kiro/crew/credential_redaction.json") is True

    def test_mounted_read_only_and_pre_created_in_the_sandbox(self):
        from kiro_crew import sandbox

        assert "credential_redaction.json" in sandbox._CREW_READONLY_LEAVES
        assert "credential_redaction.json" in sandbox._CREW_PRECREATE_READONLY_FILE_LEAVES
        assert "credential_redaction.json" in sandbox._CREW_CHILD_WITHHELD_LEAVES

    def test_config_json_carries_no_switch(self):
        from kiro_crew.dashboard.handlers.core import _EDITABLE_CONFIG

        assert not any("redaction" in key for key in _EDITABLE_CONFIG)

    def test_not_re_exported_on_the_security_facade(self):
        """The scope is reached by its owning module only: no consumer needs the facade."""
        from kiro_crew.security._exports import EXPORTED_NAMES

        assert "owner_view" not in EXPORTED_NAMES
        assert "credential_redaction_enabled" not in EXPORTED_NAMES


# --------------------------------------------------------------- the handler


def _request(*, app: str = "", user: str = "owner-1", owner: str = "owner-1", body=None):
    """A request shaped like a real DASHBOARD OWNER call (see test_decisions_consent.py)."""
    req = MagicMock()
    req.path = "/api/security/credential-redaction"
    store = {"app": app, "user": user}
    req.get = lambda key, default=None: store.get(key, default)
    req.__contains__ = lambda _self, key: key in store
    req.__getitem__ = lambda _self, key: store[key]
    state = MagicMock()
    state.owner_id = owner
    req.app = {"state": state}
    if isinstance(body, Exception):
        req.json = AsyncMock(side_effect=body)
    else:
        req.json = AsyncMock(return_value=body if body is not None else {})
    return req


@pytest.fixture
def _quiet_audit(monkeypatch):
    from kiro_crew.dashboard.handlers import credential_redaction as handlers

    class _Events(list):
        ops: list[str] = []
        refusals: list[tuple] = []

    events = _Events()
    events.ops = []
    events.refusals = []

    def _record(*, outcome, caller, detail="", critical=False, operation=None):
        events.append((outcome, caller, critical))
        events.ops.append(operation or outcome)
        return True

    monkeypatch.setattr(handlers, "_audit", _record, raising=True)
    monkeypatch.setattr(handlers, "audit_refusal", lambda *a: events.refusals.append(a[:2]))
    return events


class TestHandlers:
    @pytest.mark.asyncio
    async def test_owner_get_is_audited_as_an_allowed_read(self, _quiet_audit):
        """Refusals AND owner reads are in the SEL: the history says who read the
        switch. Non-critical -- a read never fails on a briefly unavailable log."""
        from kiro_crew.dashboard.handlers import credential_redaction as handlers

        resp = await handlers.api_credential_redaction_get(_request())
        assert resp.status == 200
        assert ("allowed", "owner-1", False) in _quiet_audit
        assert "read" in _quiet_audit.ops

    @pytest.mark.asyncio
    async def test_get_reports_the_default(self, _quiet_audit):
        from kiro_crew.dashboard.handlers.credential_redaction import api_credential_redaction_get

        resp = await api_credential_redaction_get(_request())
        assert resp.status == 200
        assert json.loads(resp.text) == {
            "enabled": True,
            "changed_at": "",
            "locked_by_policy": False,
            "locked_by_edition": False,
        }

    @pytest.mark.asyncio
    async def test_put_false_records_and_audits(self, _isolated_switch, _quiet_audit):
        from kiro_crew.dashboard.handlers.credential_redaction import api_credential_redaction_put

        resp = await api_credential_redaction_put(_request(body={"enabled": False}))
        assert resp.status == 200
        payload = json.loads(resp.text)
        assert payload["enabled"] is False and payload["changed_at"]
        assert json.loads(_isolated_switch.read_text())["enabled"] is False
        assert (
            "disabled",
            "owner-1",
            True,
        ) in _quiet_audit  # synchronous, fail-loud write; REAL subject
        with _owner_view():
            assert security.redact_credentials(_synth_github_token())[0] == _synth_github_token()
        assert security.redact_credentials(_synth_github_token())[0] != _synth_github_token()

    @pytest.mark.asyncio
    async def test_put_pushes_the_change_to_every_owner_dashboard(
        self, _isolated_switch, _quiet_audit
    ):
        """A second browser tab holds the same raw bodies; only a push reaches it.
        Owner sockets only (``broadcast_ws_owners``), never the app-scoped fan-out."""
        from kiro_crew.dashboard.handlers import credential_redaction as handlers

        req = _request(body={"enabled": False})
        resp = await handlers.api_credential_redaction_put(req)
        assert resp.status == 200
        state = req.app["state"]
        state.broadcast_ws_owners.assert_called_once()
        msg_type, payload = state.broadcast_ws_owners.call_args.args
        assert msg_type == "credential_redaction_changed"
        assert payload["enabled"] is False and payload["changed_at"]
        state.broadcast_ws.assert_not_called()

    def test_a_policy_that_withdraws_the_opt_in_purges_owner_dashboards(
        self, _isolated_switch, monkeypatch
    ):
        """A refresh turning a stored OFF back ON pushes once, so open tabs drop raw bodies."""
        from kiro_crew.dashboard.handlers import credential_redaction as handlers

        monkeypatch.setattr(redaction_switch, "owner_may_disable", lambda: True)
        _off()
        handlers.seed_pushed_switch()
        app = {"state": MagicMock()}
        loop = MagicMock()
        loop.call_soon_threadsafe.side_effect = lambda fn, *args: fn(*args)
        handlers.push_switch_moved_by_policy(app, loop)  # policy unchanged: no push
        app["state"].broadcast_ws_owners.assert_not_called()

        monkeypatch.setattr(redaction_switch, "owner_may_disable", lambda: False)
        handlers.push_switch_moved_by_policy(app, loop)
        handlers.push_switch_moved_by_policy(app, loop)  # a confirming poll: no repeat
        app["state"].broadcast_ws_owners.assert_called_once()
        msg_type, payload = app["state"].broadcast_ws_owners.call_args.args
        assert msg_type == "credential_redaction_changed" and payload["enabled"] is True

    def test_a_policy_push_an_owner_put_overtook_is_dropped(self, _isolated_switch, monkeypatch):
        from kiro_crew.dashboard.handlers import credential_redaction as handlers

        monkeypatch.setattr(redaction_switch, "owner_may_disable", lambda: True)
        _off()
        handlers.seed_pushed_switch()
        monkeypatch.setattr(redaction_switch, "owner_may_disable", lambda: False)
        app, queued = {"state": MagicMock()}, []
        loop = MagicMock()
        loop.call_soon_threadsafe.side_effect = queued.append
        handlers.push_switch_moved_by_policy(app, loop)
        pushes_before = handlers._push_count
        handlers._push_to_owners(MagicMock(), redaction_switch.RedactionState(True, "t"))  # the PUT
        queued[0]()
        app["state"].broadcast_ws_owners.assert_not_called()
        # Only the PUT counted as a push, and its ON is what owners were last told.
        assert handlers._push_count == pushes_before + 1
        assert handlers._pushed_enabled is True

    @pytest.mark.asyncio
    async def test_a_lost_push_does_not_fail_the_put(self, _isolated_switch, _quiet_audit):
        from kiro_crew.dashboard.handlers import credential_redaction as handlers

        req = _request(body={"enabled": False})
        req.app["state"].broadcast_ws_owners.side_effect = RuntimeError("hub gone")
        resp = await handlers.api_credential_redaction_put(req)
        assert resp.status == 200

    @pytest.mark.asyncio
    async def test_put_true_restores(self, _quiet_audit):
        from kiro_crew.dashboard.handlers.credential_redaction import api_credential_redaction_put

        await api_credential_redaction_put(_request(body={"enabled": False}))
        resp = await api_credential_redaction_put(_request(body={"enabled": True}))
        assert json.loads(resp.text)["enabled"] is True
        assert ("enabled", "owner-1", True) in _quiet_audit
        with _owner_view():
            assert security.redact_credentials(_synth_github_token())[0] != _synth_github_token()

    def test_write_and_audit_are_one_unit_on_the_worker_thread(self):
        """A cancelled handler cannot skip the audit: both run in the same closure,
        the record is written BEFORE the switch, and it is a critical (synchronous)
        write, because the default SEL path only enqueues."""
        import inspect

        from kiro_crew.dashboard.handlers.credential_redaction import api_credential_redaction_put

        src = inspect.getsource(api_credential_redaction_put)
        closure = src[src.index("def _write_and_audit") : src.index("try:\n        state = await")]
        assert closure.index("outcome=outcome,") < closure.index(
            "state = redaction_switch.set_enabled("
        )
        assert closure.count("critical=True") == 2
        assert "asyncio.to_thread(_write_and_audit)" in src
        # The whole pair runs under the store lock, so two interleaving PUTs
        # cannot leave the audit trail contradicting the switch.
        assert closure.index("with redaction_switch.transaction():") < closure.index(
            "recorded = _audit("
        )

    @pytest.mark.asyncio
    async def test_audit_and_write_hold_the_store_lock_together(
        self, monkeypatch, _isolated_switch
    ):
        """While the audit record is being written the store lock is HELD, so a
        concurrent set_enabled must wait: the SEL order equals the write order."""
        import threading

        from kiro_crew.dashboard.handlers import credential_redaction as handlers
        from kiro_crew.security import redaction_switch

        held_during_audit: list[bool] = []

        def spy_audit(**kw):
            # A non-blocking acquire from ANOTHER thread fails iff the handler
            # thread holds the (re-entrant) lock right now.
            probe: list[bool] = []

            def try_lock():
                got = redaction_switch._STORE_LOCK.acquire(blocking=False)
                probe.append(got)
                if got:
                    redaction_switch._STORE_LOCK.release()

            t = threading.Thread(target=try_lock)
            t.start()
            t.join()
            held_during_audit.append(not probe[0])
            return True

        monkeypatch.setattr(handlers, "_audit", spy_audit, raising=True)
        resp = await handlers.api_credential_redaction_put(_request(body={"enabled": False}))
        assert resp.status == 200
        assert held_during_audit == [True]
        assert redaction_switch.read_state().enabled is False

    @pytest.mark.asyncio
    async def test_a_disable_whose_audit_cannot_be_written_does_not_happen(
        self, _isolated_switch, monkeypatch
    ):
        from kiro_crew.dashboard.handlers import credential_redaction as handlers

        seen: list[dict] = []

        def failing(**kw):
            seen.append(kw)
            return False

        monkeypatch.setattr(handlers, "_audit", failing, raising=True)
        resp = await handlers.api_credential_redaction_put(_request(body={"enabled": False}))
        assert resp.status == 503
        # The record the refusal hinged on was requested as a SYNCHRONOUS write:
        # an enqueued record reports success before the writer has tried.
        assert seen and seen[0]["critical"] is True
        assert json.loads(resp.text)["code"] == "credential_redaction_audit_unavailable"
        assert not _isolated_switch.exists()
        assert redaction_switch.read_state().enabled is True

    @pytest.mark.asyncio
    async def test_an_enable_proceeds_even_when_the_audit_cannot_be_written(
        self, _isolated_switch, monkeypatch
    ):
        """Enabling is the fail-safe direction; an unavailable log must not pin OFF."""
        from kiro_crew.dashboard.handlers import credential_redaction as handlers

        _off()
        monkeypatch.setattr(handlers, "_audit", lambda **kw: False, raising=True)
        resp = await handlers.api_credential_redaction_put(_request(body={"enabled": True}))
        assert resp.status == 200
        assert redaction_switch.read_state().enabled is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("body", [{"enabled": "false"}, {"enabled": 0}, {}, [False], None])
    async def test_put_refuses_a_non_boolean(self, _isolated_switch, _quiet_audit, body):
        from kiro_crew.dashboard.handlers.credential_redaction import api_credential_redaction_put

        resp = await api_credential_redaction_put(_request(body=body))
        assert resp.status == 400
        assert not _isolated_switch.exists()

    @pytest.mark.asyncio
    async def test_put_refuses_invalid_json(self, _isolated_switch, _quiet_audit):
        from kiro_crew.dashboard.handlers.credential_redaction import api_credential_redaction_put

        resp = await api_credential_redaction_put(_request(body=ValueError("bad json")))
        assert resp.status == 400
        assert json.loads(resp.text)["code"] == "invalid_json"

    @pytest.mark.asyncio
    async def test_non_owner_is_refused_on_both_verbs(self, _isolated_switch, _quiet_audit):
        from kiro_crew.dashboard.handlers.credential_redaction import (
            api_credential_redaction_get,
            api_credential_redaction_put,
        )

        get = await api_credential_redaction_get(_request(user="someone-else"))
        put = await api_credential_redaction_put(
            _request(user="someone-else", body={"enabled": False})
        )
        assert get.status == 403 and put.status == 403
        assert not _isolated_switch.exists()
        # The refused SUBJECT is recorded, never a constant.
        assert ("denied", "someone-else", False) in _quiet_audit

    @pytest.mark.asyncio
    async def test_an_app_token_is_refused(self, _isolated_switch, _quiet_audit):
        from kiro_crew.dashboard.handlers.credential_redaction import api_credential_redaction_put

        resp = await api_credential_redaction_put(_request(app="some-app", body={"enabled": False}))
        assert resp.status == 403
        assert not _isolated_switch.exists()

    def test_routes_are_registered(self):
        import inspect

        from kiro_crew.dashboard.routes import system

        src = inspect.getsource(system)
        assert (
            'add_get("/api/security/credential-redaction", handlers.api_credential_redaction_get)'
            in src
        )
        assert (
            'add_put("/api/security/credential-redaction", handlers.api_credential_redaction_put)'
            in src
        )


# ---------------------------------------------------------- the governed host

_GOVERNED = {"tools": {"mode": "deny", "deny": ["some_tool"]}}
_OPT_IN = {"capabilities": {"credential_redaction_off": {"enabled": True}}}


def _host_policy(monkeypatch, controls):
    """Install the policy ceiling *controls* parse to (empty: no policy at all)."""
    from types import SimpleNamespace

    from kiro_crew.platform import context
    from kiro_crew.platform.governance import parse_policy

    policy = {"version": 1, "boot": {"fail_closed": True}, **controls}
    ceiling = parse_policy(policy) if controls else None
    monkeypatch.setattr(context, "current_context", lambda: SimpleNamespace(governance=ceiling))


class TestGovernedHost:
    """Where a policy governs any scope, only its opt-in lets the owner turn redaction off."""

    def test_a_policy_naming_the_retired_seams_row_loads_and_it_grants_nothing(
        self, monkeypatch, _isolated_switch
    ):
        """The seams row went with the seams switch: a policy naming it still loads."""
        seams = {"capabilities": {"credential_redaction_seams_off": {"enabled": True}}}
        _host_policy(monkeypatch, {**_GOVERNED, **seams})
        assert redaction_switch.missing_opt_in() == redaction_switch.DISABLE_SCOPE
        _host_policy(monkeypatch, {**_GOVERNED, **seams, **_OPT_IN})
        assert redaction_switch.missing_opt_in() is None

    def test_a_deny_of_the_retired_seams_row_still_denies(self, monkeypatch, _isolated_switch):
        """An administrator who denied the seams row keeps redaction on: the deny is read
        as a deny of the row that governs the setting, even beside its grant."""
        capabilities = {
            "credential_redaction_off": {"enabled": True},
            "credential_redaction_seams_off": {"enabled": False},
        }
        _host_policy(monkeypatch, {**_GOVERNED, "capabilities": capabilities})
        assert redaction_switch.missing_opt_in() == redaction_switch.DISABLE_SCOPE
        # Tightest wins in either order: the widening applies to grants only.
        reversed_order = dict(reversed(list(capabilities.items())))
        _host_policy(monkeypatch, {**_GOVERNED, "capabilities": reversed_order})
        assert redaction_switch.missing_opt_in() == redaction_switch.DISABLE_SCOPE

    @pytest.mark.parametrize("flat", [False, True])
    def test_a_policy_naming_only_retired_rows_still_governs(
        self, monkeypatch, _isolated_switch, flat
    ):
        """A policy file whose only row is retired governs the host: the retired grant
        grants nothing, so the default and a stored OFF read as ON; a retired deny
        alone denies; only the live row's grant lets the owner turn redaction off."""

        def retired(enabled: bool) -> dict:
            row = {"enabled": enabled}
            if flat:
                return {"capabilities.credential_redaction_seams_off": row}
            return {"capabilities": {"credential_redaction_seams_off": row}}

        for enabled in (True, False):
            _host_policy(monkeypatch, retired(enabled))
            assert redaction_switch.missing_opt_in() == redaction_switch.DISABLE_SCOPE
            assert redaction_switch.read_state().enabled is True
            _off()
            assert redaction_switch.read_state().enabled is True
        _host_policy(
            monkeypatch,
            {**retired(True), "capabilities.credential_redaction_off": {"enabled": True}},
        )
        assert redaction_switch.missing_opt_in() is None
        _host_policy(
            monkeypatch,
            {**retired(False), "capabilities.credential_redaction_off": {"enabled": True}},
        )
        assert redaction_switch.missing_opt_in() == redaction_switch.DISABLE_SCOPE

    def test_a_lower_tier_naming_only_a_retired_row_keeps_the_folded_host_governed(
        self, monkeypatch, _isolated_switch
    ):
        """A central policy naming nothing over a home policy that grants only the
        retired row: the fold keeps the home tier's retired row, so the host stays
        governed and redaction reads as ON."""
        from dataclasses import replace
        from types import SimpleNamespace

        from kiro_crew.platform import context
        from kiro_crew.platform.governance import parse_policy
        from kiro_crew.platform.governance_parts.tiers import _intersect_ceilings

        central = parse_policy({"version": 1, "boot": {}})
        home = parse_policy(
            {
                "version": 1,
                "boot": {},
                "capabilities": {"credential_redaction_seams_off": {"enabled": True}},
            }
        )
        folded = replace(_intersect_ceilings(central, home), lower_tier_folded=True)
        assert folded.retired_rows == ("capabilities.credential_redaction_seams_off",)
        monkeypatch.setattr(context, "current_context", lambda: SimpleNamespace(governance=folded))
        assert redaction_switch.missing_opt_in() == redaction_switch.DISABLE_SCOPE
        assert redaction_switch.read_state().enabled is True

    def test_the_retired_seams_row_spelled_flat_loads_and_folds_the_same_way(
        self, monkeypatch, _isolated_switch
    ):
        """A policy may spell the retired row as one flat dotted key: it loads, its grant
        is ignored and its deny still denies the row that governs the setting."""
        flat = "capabilities.credential_redaction_seams_off"
        _host_policy(monkeypatch, {**_GOVERNED, flat: {"enabled": True}})
        assert redaction_switch.missing_opt_in() == redaction_switch.DISABLE_SCOPE
        _host_policy(monkeypatch, {**_GOVERNED, **_OPT_IN, flat: {"enabled": False}})
        assert redaction_switch.missing_opt_in() == redaction_switch.DISABLE_SCOPE
        _host_policy(monkeypatch, {**_GOVERNED, **_OPT_IN, flat: {"enabled": True}})
        assert redaction_switch.missing_opt_in() is None

    @pytest.mark.asyncio
    async def test_without_the_opt_in_a_stored_off_still_redacts_and_off_is_refused(
        self, monkeypatch, _isolated_switch, _quiet_audit
    ):
        from kiro_crew.dashboard.handlers import files as files_handlers
        from kiro_crew.dashboard.handlers import source_providers
        from kiro_crew.dashboard.handlers.credential_redaction import api_credential_redaction_put

        _off()
        _host_policy(monkeypatch, _GOVERNED)
        monkeypatch.setattr(source_providers, "owner_view_for_request", lambda req: True)
        assert redaction_switch.read_state().enabled is True
        assert await files_handlers._owner_view_bypasses_credential_pass({}) is False
        before = _isolated_switch.read_bytes()
        resp = await api_credential_redaction_put(_request(body={"enabled": False}))
        assert resp.status == 403
        assert json.loads(resp.text)["code"] == "credential_redaction_locked_by_policy"
        assert _isolated_switch.read_bytes() == before
        assert ("denied", "owner-1", False) in _quiet_audit
        assert _quiet_audit.refusals == [
            ("credential_redaction.write", redaction_switch.DISABLE_SCOPE)
        ]
        # The record is kept: an opt-in lets the owner's earlier OFF apply again.
        _host_policy(monkeypatch, {**_GOVERNED, **_OPT_IN})
        assert redaction_switch.read_state().enabled is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "controls, allowed",
        [
            ({}, True),
            ({"sandbox": {"require_isolation": True}}, True),
            ({**_GOVERNED, **_OPT_IN}, True),
            (_OPT_IN, True),
            (_GOVERNED, False),
            ({**_GOVERNED, "capabilities": {"credential_redaction_off": {}}}, False),
        ],
    )
    async def test_only_the_policy_opt_in_lets_the_owner_turn_redaction_off(
        self, monkeypatch, _isolated_switch, _quiet_audit, controls, allowed
    ):
        """Both sides: OFF lands and bypasses exactly when allowed; ON always lands."""
        from kiro_crew.dashboard.handlers import files as files_handlers
        from kiro_crew.dashboard.handlers import source_providers
        from kiro_crew.dashboard.handlers.credential_redaction import api_credential_redaction_put

        _host_policy(monkeypatch, controls)
        monkeypatch.setattr(source_providers, "owner_view_for_request", lambda req: True)
        off = await api_credential_redaction_put(_request(body={"enabled": False}))
        assert off.status == (200 if allowed else 403)
        assert await files_handlers._owner_view_bypasses_credential_pass({}) is allowed
        on = await api_credential_redaction_put(_request(body={"enabled": True}))
        assert on.status == 200
        assert redaction_switch.read_state().enabled is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "controls, allowed",
        [
            (_GOVERNED, False),
            ({**_GOVERNED, **_OPT_IN}, True),
            ({**_GOVERNED, "capabilities": {"credential_redaction_off": {}}}, False),
            ({}, True),
        ],
    )
    async def test_the_one_capability_row_gates_the_setting(
        self, monkeypatch, _isolated_switch, _quiet_audit, controls, allowed
    ):
        """OFF needs the row `capabilities.credential_redaction_off`; ON never does."""
        from kiro_crew.dashboard.handlers.credential_redaction import api_credential_redaction_put

        _host_policy(monkeypatch, controls)
        resp = await api_credential_redaction_put(_request(body={"enabled": False}))
        assert resp.status == (200 if allowed else 403)
        assert redaction_switch.read_state().enabled is (not allowed)
        if not allowed:
            assert json.loads(resp.text)["code"] == "credential_redaction_locked_by_policy"
            assert ("credential_redaction.write", redaction_switch.DISABLE_SCOPE) in (
                _quiet_audit.refusals
            )
            assert ("denied", "owner-1", False) in _quiet_audit
        else:
            assert ("disabled", "owner-1", True) in _quiet_audit
        assert json.loads(resp.text).get("locked_by_policy") in (None, not allowed)
        redaction_switch.publish_verdict(redaction_switch.read_state())
        try:
            with redaction_seams.output_seam(redaction_seams.LOGS):
                assert redaction_switch.credential_pass_bypassed() is allowed
        finally:
            redaction_switch.publish_verdict(redaction_switch.RedactionState(True, ""))
        on = await api_credential_redaction_put(_request(body={"enabled": True}))
        assert on.status == 200

    @pytest.mark.asyncio
    @pytest.mark.parametrize("opted_in", [False, True])
    async def test_the_view_says_whether_policy_locks_the_setting(
        self, monkeypatch, _isolated_switch, _quiet_audit, opted_in
    ):
        from kiro_crew.dashboard.handlers.credential_redaction import api_credential_redaction_get

        monkeypatch.setattr(redaction_switch, "DEFAULT_REDACTION_ENABLED", False)
        _host_policy(monkeypatch, {**_GOVERNED, **(_OPT_IN if opted_in else {})})
        body = json.loads((await api_credential_redaction_get(_request())).text)
        assert body["locked_by_policy"] is (not opted_in)
        # A fresh home on a governed host is ON; with the opt-in it is the default, OFF.
        assert body["enabled"] is (not opted_in)

    def test_a_stored_off_reads_on_until_the_row_is_opted_in(self, monkeypatch, _isolated_switch):
        """The state in force follows the policy; the stored choice is kept."""
        _off()
        _host_policy(monkeypatch, _GOVERNED)
        assert redaction_switch.owner_may_disable() is False
        assert redaction_switch.read_state().enabled is True
        _host_policy(monkeypatch, {**_GOVERNED, **_OPT_IN})
        assert redaction_switch.read_state().enabled is False

    @pytest.mark.parametrize("controls, allowed", [({}, False), (_OPT_IN, True)])
    def test_an_lts_build_keeps_redaction_on_without_the_opt_in(
        self, monkeypatch, controls, allowed
    ):
        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        _host_policy(monkeypatch, controls)
        assert redaction_switch.owner_may_disable() is allowed

    @staticmethod
    def _ladder(monkeypatch, *tier_controls):
        """Install what ``compose_tier_ladder`` folds from (controls, tier) pairs."""
        from types import SimpleNamespace

        from kiro_crew.platform import context
        from kiro_crew.platform.governance import parse_policy
        from kiro_crew.platform.governance_parts import tiers

        docs = [
            dataclasses.replace(
                parse_policy({"version": 1, "boot": {"fail_closed": True}, **controls}),
                tier=getattr(tiers, tier),
            )
            for controls, tier in tier_controls
        ]
        folded = tiers.compose_tier_ladder(*docs)
        monkeypatch.setattr(context, "current_context", lambda: SimpleNamespace(governance=folded))

    @pytest.fixture
    def _quiet_tiers(self, monkeypatch):
        from kiro_crew.platform.governance_parts import tiers

        monkeypatch.setattr(tiers, "_process_state", tiers._TierProcessState())
        monkeypatch.setattr(tiers, "_audit_policy_tier", lambda *a: None)

    def test_a_lower_tier_cannot_supply_the_opt_in_its_authority_left_unnamed(
        self, monkeypatch, _isolated_switch, _quiet_tiers
    ):
        """Central governs another scope; a home document naming the opt-in grants nothing."""
        self._ladder(monkeypatch, (_GOVERNED, "TIER_CENTRAL"), (_OPT_IN, "TIER_HOME"))
        _off()
        assert redaction_switch.owner_may_disable() is False
        assert redaction_switch.read_state().enabled is True

    def test_the_central_opt_in_applies_again_once_the_home_policy_is_gone(
        self, monkeypatch, _isolated_switch, _quiet_tiers
    ):
        """A fold refuses; the next central-only composition in the same process allows."""
        central = ({**_GOVERNED, **_OPT_IN}, "TIER_CENTRAL")
        self._ladder(monkeypatch, central, (_GOVERNED, "TIER_HOME"))
        _off()
        assert redaction_switch.owner_may_disable() is False
        self._ladder(monkeypatch, central)
        assert redaction_switch.owner_may_disable() is True
        assert redaction_switch.read_state().enabled is False

    def test_an_unreadable_ceiling_keeps_redaction_on(self, monkeypatch):
        from kiro_crew.platform import context

        def _broken():
            raise RuntimeError("policy unreadable")

        monkeypatch.setattr(context, "current_context", _broken)
        _off()
        assert redaction_switch.owner_may_disable() is False
        assert redaction_switch.read_state().enabled is True


# ------------------------------------------------- a field an earlier record carried


class TestEarlierEngineField:
    """``engine`` (and ``seams_enabled``) from an earlier record: read past, dropped, refused."""

    def test_a_stored_legacy_engine_reads_without_error(self, _isolated_switch):
        _isolated_switch.write_text(
            json.dumps({"enabled": True, "engine": "legacy", "engine_changed_at": "t0"})
        )
        assert redaction_switch.read_state().to_dict() == {"enabled": True, "changed_at": ""}

    def test_a_stored_legacy_engine_leaves_the_plan_on_the_rule_table(self, _isolated_switch):
        from redaction_structured_cases import aws_key_id

        _isolated_switch.write_text(json.dumps({"enabled": True, "engine": "legacy"}))
        text = f"AccessKeyId: {aws_key_id()}"
        # The key ID is an identifier the one engine keeps; no engine masks it any more.
        assert security.redact(text) == text

    def test_the_next_write_drops_every_earlier_field(self, _isolated_switch):
        _isolated_switch.write_text(
            json.dumps({"enabled": True, "engine": "legacy", "seams_enabled": False})
        )
        redaction_switch.set_enabled(False, changed_at="t1")
        assert json.loads(_isolated_switch.read_text()) == {"changed_at": "t1", "enabled": False}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            {"engine": "legacy"},
            {"engine": "structured"},
            {"enabled": True, "engine": "structured"},
            {"seams_enabled": False},
        ],
    )
    async def test_the_put_refuses_an_earlier_field(self, _isolated_switch, _quiet_audit, body):
        from kiro_crew.dashboard.handlers.credential_redaction import api_credential_redaction_put

        resp = await api_credential_redaction_put(_request(body=body))
        assert resp.status == 400
        assert json.loads(resp.text)["code"] == "invalid_body"
        assert not _isolated_switch.exists()


def test_a_file_scan_inside_a_chat_seam_with_redaction_off_still_flags_a_credential():
    """Deciding whether a file may go out is a safety check, not redaction: it scans
    in full inside a channel turn whatever the owner's setting."""
    from kiro_crew.platform import binary_content_is_flagged
    from kiro_crew.testing.synthetic_credentials import github_classic

    payload = f"deploy token {github_classic(seed=344)}\n".encode()
    redaction_switch.publish_verdict(redaction_switch.RedactionState(False, ""))
    try:
        with redaction_seams.output_seam(redaction_seams.CHAT):
            assert redaction_switch.credential_pass_bypassed() is True
            assert binary_content_is_flagged(payload) is True
    finally:
        redaction_switch.publish_verdict(redaction_switch.RedactionState(True, ""))
    assert binary_content_is_flagged(payload) is True


def test_an_upload_gate_verdict_holds_across_a_change_of_the_setting(monkeypatch):
    """One file through the upload gates' content scans, in one flow: flagged with
    redaction on, inside a chat seam opened while it is off, outside that seam, and
    after it is back on. Each change of the setting retires the kept verdicts, so the
    cache never serves an answer computed under the other state."""
    from collections import OrderedDict

    from kiro_crew.platform import binary_content_is_flagged, context, wide_content_is_flagged
    from kiro_crew.testing.synthetic_credentials import github_classic

    line = f"export GITHUB_TOKEN={github_classic(seed=345)}\n"
    narrow, wide = line.encode(), line.encode("utf-16-le")
    real = context.redact_via_context
    # The first pass in a process resolves the platform context, which moves the
    # governance generation and so keeps that one verdict out of the cache.
    real("warm")
    scans: list[str] = []

    def counting(text: str) -> str:
        scans.append(text)
        return real(text)

    monkeypatch.setattr(context, "redact_via_context", counting)
    monkeypatch.setattr(context, "_SCAN_VERDICTS", OrderedDict())

    def scan() -> tuple[tuple[bool, bool], int]:
        """Both verdicts, and how many detector passes it took (0: both from the cache)."""
        before = len(scans)
        verdicts = (binary_content_is_flagged(narrow), wide_content_is_flagged(wide))
        return verdicts, len(scans) - before

    def publish(enabled: bool) -> None:
        redaction_switch.publish_verdict(redaction_switch.RedactionState(enabled, ""))

    publish(True)
    try:
        verdicts, passes = scan()
        assert verdicts == (True, True) and passes > 0
        assert scan() == ((True, True), 0)
        publish(False)
        with redaction_seams.output_seam(redaction_seams.CHAT):
            assert redaction_switch.credential_pass_bypassed() is True
            verdicts, passes = scan()
            assert verdicts == (True, True) and passes > 0, "served the verdict kept while on"
            assert scan() == ((True, True), 0)
        assert scan() == ((True, True), 0)
        publish(True)
        verdicts, passes = scan()
        assert verdicts == (True, True) and passes > 0, "served the verdict kept while off"
    finally:
        publish(True)
    assert len({key[3] for key in context._SCAN_VERDICTS}) == 3


def test_the_upload_gate_decides_in_full_inside_an_off_seam_and_an_owner_view(
    tmp_path, monkeypatch
):
    """The upload gate decides whether a file may LEAVE: a credential in its name or in
    its bytes refuses it inside a chat seam opened with redaction off and inside an
    owner view alike, and the verdict it leaves in the cache is the full one the
    non-owner outbox download reads."""
    from unittest.mock import MagicMock

    from kiro_crew.dashboard.handlers import files as files_handlers
    from kiro_crew.platform import binary_content_is_flagged
    from kiro_crew.testing.synthetic_credentials import github_classic

    token = github_classic(seed=171)
    outbox = tmp_path / "outbox"
    outbox.mkdir()
    clean = outbox / "notes.txt"
    clean.write_text("plain notes\n")
    leaky = outbox / "leak.txt"
    leaky.write_text(f"push with {token}\n")
    monkeypatch.setattr(files_handlers.config_loader, "outbox_dir", lambda: outbox)
    monkeypatch.setattr(files_handlers.config_loader, "workspace_root", lambda: tmp_path / "ws")
    audit = MagicMock()
    monkeypatch.setattr(files_handlers, "_sel", lambda: audit)

    def gate(path, name):
        return files_handlers._gate_upload_file(str(path), name, tool_kind="channel")[0]

    redaction_switch.publish_verdict(redaction_switch.RedactionState(False, ""))
    try:
        for scope in (
            lambda: redaction_seams.output_seam(redaction_seams.CHAT),
            redaction_switch.owner_view,
        ):
            with scope():
                assert redaction_switch.credential_pass_bypassed() is True
                refused = gate(clean, f"notes-{token}.txt")
                assert refused is not None and refused.status == 400
                assert gate(leaky, "leak.txt") is not None
                assert binary_content_is_flagged(leaky.read_bytes()) is True
                assert gate(clean, "notes.txt") is None
    finally:
        redaction_switch.publish_verdict(redaction_switch.RedactionState(True, ""))
    assert binary_content_is_flagged(leaky.read_bytes()) is True
    assert all(token not in str(call) for call in audit.mock_calls)
