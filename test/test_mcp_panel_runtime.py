"""Runtime behaviour of the ``kirocrew-panel`` MCP server.

``test_mcp_panel_registration.py`` covers the registry wiring without running the
module. This file runs it: the identity gate that refuses a subagent instead of
resolving it to its parent's crew, the redaction behind the ``NON_EGRESS``
classification in ``security_posture``, and the refusal paths.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from kiro_crew.mcp_panel import (
    ADVERTISE_CALLER_IDENTITY,
    SERVER_NAME,
    _call_tool,
    _call_tool_inner,
    _list_tools,
    _render_fields,
    _validate_args,
    run_mcp_server,
)
from kiro_crew.testing.synthetic_credentials import github_classic

#: A verified caller. Every test that is not ABOUT the identity gate needs one,
#: or it exercises the refusal instead of the behaviour under test.
GOOD_KEY = "dashboard:chat-1-100"


def _gateway_serving(key: str, reply: dict[str, Any]) -> Any:
    """A gateway double that answers only the session it was told about.

    Any other key gets the refusal a real gateway gives an unknown caller, so the
    tool's reply text shows which key actually reached the gateway.
    """

    def _serve(_path: str, *_a: Any, session_key: str = "", **_k: Any) -> dict[str, Any]:
        if session_key != key:
            return {"error": f"unknown session {session_key!r}"}
        return reply

    return _serve


@pytest.fixture(autouse=True)
def _verified_caller() -> Any:
    """Resolve the caller strictly, the way a real parent session would.

    Module-wide because every tool here is behind the gate; the identity-gate
    tests patch this to empty themselves and the inner patch wins.
    """
    with patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value=GOOD_KEY):
        yield


# identity gate


class TestTheStrictIdentityGate:
    """Why the strict resolver is used instead of the lenient one.

    The lenient resolver walks ``/proc`` ancestors and resolves a SUBAGENT to its
    parent's slot. For this server that is not a cosmetic difference: the panel is
    keyed by the resolved crew, so a subagent would publish over its parent
    crew's webview -- and the parent never asked for it.
    """

    def test_a_caller_the_gateway_cannot_name_is_refused_not_resolved(self) -> None:
        with (
            patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value=""),
            patch("kiro_crew.mcp_panel._post") as mock_post,
        ):
            out = _call_tool_inner("panel_publish", {"data": {"cycle": 1}})

        assert out.startswith("Error:")
        # The refusal has to be ACTIONABLE: a subagent is told where to publish
        # from, rather than being told only that it failed.
        assert "subagent" in out.lower()
        # And nothing reached the gateway -- refused here, not sent with an
        # authority nobody can name.
        mock_post.assert_not_called()

    def test_the_read_tool_is_behind_the_same_gate(self) -> None:
        """Both tools, not just the write.

        The template list is not sensitive, but an ungated read would still be a
        second door into the server with a different identity story, and the next
        tool added would copy whichever one it saw first.
        """
        with (
            patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value=""),
            patch("kiro_crew.mcp_panel._get") as mock_get,
        ):
            out = _call_tool_inner("panel_templates", {})

        assert out.startswith("Error:")
        mock_get.assert_not_called()

    def test_the_verified_key_reaches_the_gateway_unchanged(self) -> None:
        """Re-resolving downstream would send a different authority than was checked."""
        with patch(
            "kiro_crew.mcp_panel._post", side_effect=_gateway_serving(GOOD_KEY, {"panel": {}})
        ) as mock_post:
            out = _call_tool_inner("panel_publish", {"data": {"cycle": 1}})

        assert mock_post.call_args.kwargs["session_key"] == GOOD_KEY
        assert out.startswith("Published using the `default` template")

    def test_the_publishing_crew_is_never_taken_from_the_arguments(self) -> None:
        """Ownership comes from the vetted session, never from the caller's payload.

        A ``crew`` argument that reached the gateway would let any caller publish
        as any crew, making the whole strict gate above decorative.
        """
        with patch("kiro_crew.mcp_panel._post", return_value={"panel": {}}) as mock_post:
            _call_tool_inner(
                "panel_publish",
                {"data": {"cycle": 1}, "crew": "some-other-crew", "slug": "other"},
            )

        sent = mock_post.call_args[0][1]
        assert "crew" not in sent and "slug" not in sent, f"caller-controlled identity in {sent}"


# redaction


class TestRefusalProseIsRedacted:
    """The module's ``NON_EGRESS`` output-boundary classification, under test.

    Refusal prose goes back to the agent verbatim and is built from an upstream
    error string, so anything credential-shaped in it must be redacted first.
    """

    # Assembled at runtime so the source holds no string a secret scanner matches
    # (GitHub push protection rejects the Slack-shaped one). Do not turn these into
    # literals. One per detector, so one pattern regressing still fails the test.
    CREDENTIALS = [
        "-".join(["xoxb", "123456789012", "1234567890123", "abcdefghijklmnopqrstuvwx"]),
        github_classic(seed=89),
        "aws_secret_access_key=" + "".join(["Qh4Tm2Vx9KpRc/Z8Nw3Hd", "/Jf1Lb5Gs0Ye9Ua2WkE"]),
    ]

    @pytest.mark.parametrize("secret", CREDENTIALS)
    def test_a_publish_refusal_carrying_a_credential_comes_back_scrubbed(self, secret: str) -> None:
        with patch(
            "kiro_crew.mcp_panel._post",
            return_value={"error": f"bad_template: could not read {secret}"},
        ):
            out = _call_tool_inner("panel_publish", {"data": {"cycle": 1}})

        assert secret not in out, "a credential in refusal prose reached the tool result"
        assert "REDACTED" in out

    @pytest.mark.parametrize("secret", CREDENTIALS)
    def test_a_templates_refusal_is_scrubbed_too(self, secret: str) -> None:
        """The read path has its own redactor call; both are claimed, both tested."""
        with patch("kiro_crew.mcp_panel._get", return_value={"error": f"boom {secret}"}):
            out = _call_tool_inner("panel_templates", {})

        assert secret not in out
        assert "REDACTED" in out

    def test_ordinary_refusal_prose_survives_intact(self) -> None:
        """Redaction must not eat the actionable part.

        The refusal codes are the whole reason the prose is returned rather than a
        generic failure: a caller that cannot read "no such template" cannot fix
        its next call. A redactor that scrubbed everything would pass the tests
        above and destroy the feature.
        """
        with patch(
            "kiro_crew.mcp_panel._post",
            return_value={"error": "unknown_template: no such template 'nope'"},
        ):
            out = _call_tool_inner("panel_publish", {"data": {"cycle": 1}})

        assert "unknown_template" in out
        assert "no such template" in out
        assert "REDACTED" not in out


# publish tool


class TestPanelPublish:
    def test_a_successful_publish_reports_what_it_did(self) -> None:
        with patch(
            "kiro_crew.mcp_panel._post",
            return_value={"panel": {"template": "oncall"}},
        ):
            out = _call_tool_inner("panel_publish", {"data": {"a": 1, "b": 2}})

        assert "oncall" in out
        assert "2 top-level fields" in out
        # The caller has to know publishing REPLACES rather than merges, or it
        # will publish one field at a time and lose the rest.
        assert "replaced" in out.lower()

    def test_one_field_is_not_reported_as_plural(self) -> None:
        with patch("kiro_crew.mcp_panel._post", return_value={"panel": {}}):
            out = _call_tool_inner("panel_publish", {"data": {"only": 1}})
        assert "1 top-level field)" in out
        assert "1 top-level fields" not in out

    def test_a_publish_with_no_template_reports_the_default(self) -> None:
        with patch("kiro_crew.mcp_panel._post", return_value={"panel": {}}):
            out = _call_tool_inner("panel_publish", {"data": {"a": 1}})
        assert "default" in out

    @pytest.mark.parametrize("bad", [None, "a string", 42, ["a", "list"], True])
    def test_data_that_is_not_an_object_is_refused_before_the_gateway(self, bad: Any) -> None:
        """A shape refusal is answerable locally, so it costs no round trip."""
        with patch("kiro_crew.mcp_panel._post") as mock_post:
            out = _call_tool_inner("panel_publish", {"data": bad})

        assert out.startswith("Error:")
        assert "JSON object" in out
        mock_post.assert_not_called()

    def test_template_and_title_are_forwarded_when_given(self) -> None:
        with patch("kiro_crew.mcp_panel._post", return_value={"panel": {}}) as mock_post:
            _call_tool_inner(
                "panel_publish",
                {"data": {"a": 1}, "template": "oncall", "title": "Oncall"},
            )

        sent = mock_post.call_args[0][1]
        assert sent["template"] == "oncall"
        assert sent["title"] == "Oncall"

    def test_absent_optional_fields_are_omitted_rather_than_sent_as_null(self) -> None:
        """A null template would override the server's default with nothing."""
        with patch("kiro_crew.mcp_panel._post", return_value={"panel": {}}) as mock_post:
            out = _call_tool_inner("panel_publish", {"data": {"a": 1}, "template": None})

        assert "template" not in mock_post.call_args[0][1]
        assert out.startswith("Published using the `default` template (1 top-level field).")


# templates tool


class TestPanelTemplates:
    def test_it_lists_the_installed_templates_and_names_the_default(self) -> None:
        with patch(
            "kiro_crew.mcp_panel._get",
            return_value={"templates": ["default", "oncall"], "default": "oncall"},
        ):
            out = _call_tool_inner("panel_templates", {})

        assert "default" in out and "oncall" in out

    def test_an_empty_install_says_so_rather_than_listing_nothing(self) -> None:
        with patch("kiro_crew.mcp_panel._get", return_value={"templates": []}):
            out = _call_tool_inner("panel_templates", {})
        assert "No panel templates" in out


# dashboard read tool


class TestDashboardFields:
    """The read that makes a crewmate's first dashboard write usually correct.

    It reports which fields exist, which of them are the caller's to write, and
    which of the caller's own past writes were refused. Each of those is state
    about one crewmate, which is why the tool is behind the same strict gate as
    the publish.
    """

    def test_a_caller_the_gateway_cannot_name_is_refused_before_the_read(self) -> None:
        with (
            patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value=""),
            patch("kiro_crew.mcp_panel._get") as mock_get,
        ):
            out = _call_tool_inner("dashboard_fields", {})

        assert out.startswith("Error:")
        assert "subagent" in out.lower()
        mock_get.assert_not_called()

    def test_the_verified_key_reaches_the_gateway_unchanged(self) -> None:
        """The field list is keyed by crew, so re-resolving downstream would answer
        for a different crewmate than the one the gate vetted."""
        with patch(
            "kiro_crew.mcp_panel._get", side_effect=_gateway_serving(GOOD_KEY, {"template": None})
        ) as mock_get:
            out = _call_tool_inner("dashboard_fields", {})

        assert mock_get.call_args.kwargs["session_key"] == GOOD_KEY
        assert out.startswith("You have no dashboard page yet")

    def test_the_fields_come_back_as_prose_the_agent_can_act_on(self) -> None:
        """The payload is rendered rather than returned raw.

        The reader spends context on this, and the JSON's shape is not the
        message: which field is writable, and under what name, is.
        """
        with patch(
            "kiro_crew.mcp_panel._get",
            return_value={
                "template": {"id": "oncall", "version": 3},
                "instance_version": 7,
                "fields": [{"field": "open_items", "type": "number", "source": "agentic"}],
                "mistakes": [],
            },
        ):
            out = _call_tool_inner("dashboard_fields", {})

        assert "oncall" in out
        assert "open_items" in out
        assert "YOURS to write" in out

    def test_a_field_list_carrying_a_credential_comes_back_scrubbed(self) -> None:
        """The prose is built from gateway state this module does not author, so
        the whole rendered answer goes through the redactor, not just a refusal."""
        secret = github_classic(seed=89)
        with patch(
            "kiro_crew.mcp_panel._get",
            return_value={
                "template": {"id": "oncall", "version": 3},
                "instance_version": 1,
                "fields": [{"field": secret, "type": "string", "source": "agentic"}],
            },
        ):
            out = _call_tool_inner("dashboard_fields", {})

        assert secret not in out
        assert "REDACTED" in out


class TestDashboardFieldsNames:
    """``names`` narrows the read to the fields a crewmate is about to write."""

    PAGE = {
        "template": {"id": "oncall", "version": 3},
        "instance_version": 7,
        "fields": [
            {"field": "alpha", "type": "number", "source": "agentic"},
            {"field": "beta", "type": "string", "source": "agentic"},
            {"field": "gamma", "type": "number", "source": "fold", "fold": "usage", "path": "n"},
        ],
        "mistakes": [
            {"code": "wrong_type", "field": "alpha", "count": 2, "reason": "wants a number"},
            {"code": "unknown_field", "field": "alfa", "count": 1, "use_instead": "alpha"},
            {"code": "wrong_type", "field": "beta", "count": 3, "reason": "wants a string"},
        ],
    }

    def _read(self, args: dict[str, Any]) -> str:
        with patch("kiro_crew.mcp_panel._get", return_value=self.PAGE):
            return _call_tool_inner("dashboard_fields", _validate_args("dashboard_fields", args))

    def test_only_the_named_field_and_its_mistakes_come_back(self) -> None:
        out = self._read({"names": ["alpha"]})

        assert "alpha (number) -- YOURS to write" in out
        assert "beta" not in out and "gamma" not in out
        assert "2 times: wrong_type on `alpha`" in out
        assert "once: unknown_field on `alfa` -- use `alpha` instead" in out

    def test_an_unknown_name_is_named_with_the_fields_the_page_has(self) -> None:
        out = self._read({"names": ["alpha", "delta"]})

        assert "Not a field on your page: `delta`. Its fields are: alpha, beta, gamma." in out

    def test_a_named_field_outside_the_shown_mistakes_is_not_called_unrefused(self) -> None:
        # The route sends only the most-repeated mistake groups, so a field with none
        # of them may still have refusals further down the book.
        out = self._read({"names": ["gamma"]})

        assert "None of your most-repeated refused writes is to these fields." in out
        assert "has been refused" not in out

    def test_without_names_every_field_and_mistake_is_listed(self) -> None:
        out = self._read({})

        assert out == _render_fields(self.PAGE)
        assert all(name in out for name in ("alpha", "beta", "gamma", "alfa"))
        assert "Not a field on your page" not in out


# dashboard write tool


class TestDashboardWrite:
    """One type-checked value into the caller's own dashboard cell."""

    def test_a_missing_field_name_is_refused_before_the_gateway(self) -> None:
        with patch("kiro_crew.mcp_panel._post") as mock_post:
            out = _call_tool_inner("dashboard_write", {"value": 3})

        assert out.startswith("Error:")
        assert "field" in out
        mock_post.assert_not_called()

    @pytest.mark.parametrize("bad", ["", "   ", None, 42])
    def test_a_field_name_that_names_nothing_is_refused(self, bad: Any) -> None:
        with patch("kiro_crew.mcp_panel._post") as mock_post:
            out = _call_tool_inner("dashboard_write", {"field": bad, "value": 3})

        assert out.startswith("Error:")
        mock_post.assert_not_called()

    def test_an_absent_value_is_refused_rather_than_sent_as_null(self) -> None:
        """A write with no value and a write of ``None`` are different intents.

        Defaulting the absent one to ``None`` would send a null the manifest's
        type check then refuses, spending a round trip on a mistake that is
        answerable here.
        """
        with patch("kiro_crew.mcp_panel._post") as mock_post:
            out = _call_tool_inner("dashboard_write", {"field": "open_items"})

        assert out.startswith("Error:")
        assert "`value` is required" in out
        mock_post.assert_not_called()

    def test_an_explicit_null_reaches_the_gateway(self) -> None:
        """``None`` is a value the caller chose, so the manifest decides it."""
        with patch("kiro_crew.mcp_panel._post", return_value={"written": {}}) as mock_post:
            _call_tool_inner("dashboard_write", {"field": "risk_note", "value": None})

        sent = mock_post.call_args[0][1]
        assert sent == {"field": "risk_note", "value": None}

    def test_a_caller_the_gateway_cannot_name_is_refused_before_the_write(self) -> None:
        """The refusal matters more here than on the read: a write lands in the
        crewmate's own crew log, so a caller resolved to its parent's slot would
        fill a cell on a dashboard its parent never asked it to touch."""
        with (
            patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value=""),
            patch("kiro_crew.mcp_panel._post") as mock_post,
        ):
            out = _call_tool_inner("dashboard_write", {"field": "open_items", "value": 3})

        assert out.startswith("Error:")
        assert "subagent" in out.lower()
        mock_post.assert_not_called()

    def test_the_verified_key_reaches_the_gateway_unchanged(self) -> None:
        with patch(
            "kiro_crew.mcp_panel._post", side_effect=_gateway_serving(GOOD_KEY, {"written": {}})
        ) as mock_post:
            out = _call_tool_inner("dashboard_write", {"field": "open_items", "value": 3})

        assert mock_post.call_args.kwargs["session_key"] == GOOD_KEY
        assert out == "Wrote `open_items` (value) to your dashboard."

    def test_the_target_dashboard_is_never_taken_from_the_arguments(self) -> None:
        """Ownership comes from the vetted session, as it does for a publish."""
        with patch("kiro_crew.mcp_panel._post", return_value={"written": {}}) as mock_post:
            _call_tool_inner(
                "dashboard_write",
                {"field": "open_items", "value": 3, "crew": "someone-else", "slug": "other"},
            )

        sent = mock_post.call_args[0][1]
        assert set(sent) == {"field", "value"}, f"caller-controlled identity in {sent}"

    def test_a_refusal_comes_back_whole(self) -> None:
        """The refusal sentence is the feature.

        It names the valid fields, the type that was wanted, and how many times
        this mistake has been made before. A caller handed a generic failure
        instead guesses again, which is the cycle the mistake book ends.
        """
        refusal = (
            "unknown_field: 'open' is not a field of template 'oncall' (version 3). "
            "Writable fields: open_items, risk_note. You have made this mistake 3 times."
        )
        with patch("kiro_crew.mcp_panel._post", return_value={"error": refusal}):
            out = _call_tool_inner("dashboard_write", {"field": "open", "value": 3})

        assert "unknown_field" in out
        assert "open_items, risk_note" in out
        assert "3 times" in out
        assert "REDACTED" not in out

    def test_a_refusal_carrying_a_credential_is_scrubbed(self) -> None:
        secret = "".join(["Qh4Tm2Vx9KpRc/Z8Nw3Hd", "/Jf1Lb5Gs0Ye9Ua2WkE"])
        with patch(
            "kiro_crew.mcp_panel._post",
            return_value={
                "error": f"wrong_type: 'risk_note' wants string, got aws_secret_access_key={secret}"
            },
        ):
            out = _call_tool_inner("dashboard_write", {"field": "risk_note", "value": 1})

        assert secret not in out
        assert "REDACTED" in out

    def test_a_successful_write_reports_the_field_and_type_that_landed(self) -> None:
        """The gateway's own answer, not an echo of the request.

        The manifest decides the stored type, so reporting the argument back
        would hide a value that landed as something other than what was sent.
        """
        with patch(
            "kiro_crew.mcp_panel._post",
            return_value={"ok": True, "written": {"field": "open_items", "type": "number"}},
        ):
            out = _call_tool_inner("dashboard_write", {"field": "open_items", "value": 3})

        assert "open_items" in out
        assert "number" in out
        assert not out.startswith("Error:")

    def test_a_write_that_answers_an_earlier_refusal_says_so(self) -> None:
        """The correction is what tells a crewmate its mistake book shrank."""
        with patch(
            "kiro_crew.mcp_panel._post",
            return_value={
                "ok": True,
                "written": {"field": "open_items", "type": "number"},
                "corrected": True,
            },
        ):
            out = _call_tool_inner("dashboard_write", {"field": "open_items", "value": 3})

        assert "corrected an earlier refused write" in out

    def test_an_ordinary_write_claims_no_correction(self) -> None:
        with patch(
            "kiro_crew.mcp_panel._post",
            return_value={"ok": True, "written": {"field": "open_items", "type": "number"}},
        ):
            out = _call_tool_inner("dashboard_write", {"field": "open_items", "value": 3})

        assert "corrected" not in out

    def test_a_gateway_answer_with_no_written_block_still_names_the_field(self) -> None:
        """The request's own field is the fallback, so a thin answer still tells
        the caller which cell it filled rather than reporting a blank."""
        with patch("kiro_crew.mcp_panel._post", return_value={"ok": True}):
            out = _call_tool_inner("dashboard_write", {"field": "open_items", "value": 3})

        assert "open_items" in out


class TestDashboardWriteClear:
    """``clear: true`` empties an array or object field, through the server's whole entry.

    An MCP client can drop ``value: []`` or ``value: {}`` from the arguments, but a
    boolean arrives intact. The empty value to write comes from the ``dashboard_fields``
    field list. Cases go through ``_call_tool`` because the schema answers an empty call.
    """

    WRITTEN_ARRAY = {"ok": True, "written": {"field": "for_you", "type": "array"}}
    WRITTEN_OBJECT = {"ok": True, "written": {"field": "asks", "type": "object"}}

    _ARRAY_FIELDS = {"fields": [{"field": "for_you", "type": "array", "source": "agentic"}]}
    _OBJECT_FIELDS = {"fields": [{"field": "asks", "type": "object", "source": "agentic"}]}

    def test_clear_posts_an_empty_list_for_an_array_field(self) -> None:
        with (
            patch("kiro_crew.mcp_panel._get", return_value=self._ARRAY_FIELDS),
            patch("kiro_crew.mcp_panel._post", return_value=self.WRITTEN_ARRAY) as mock_post,
        ):
            out = _call_tool("dashboard_write", {"field": "for_you", "clear": True})

        assert not out.startswith("Error:"), out
        assert mock_post.call_args[0][0] == "/api/agent-panel/dashboard/write"
        assert mock_post.call_args[0][1] == {"field": "for_you", "value": []}

    def test_clear_beside_an_empty_list_is_the_same_write(self) -> None:
        """A client that does deliver ``value: []`` next to the flag says one thing."""
        with (
            patch("kiro_crew.mcp_panel._get", return_value=self._ARRAY_FIELDS),
            patch("kiro_crew.mcp_panel._post", return_value=self.WRITTEN_ARRAY) as mock_post,
        ):
            out = _call_tool("dashboard_write", {"field": "for_you", "clear": True, "value": []})

        assert out == "Wrote `for_you` (array) to your dashboard.", out
        assert mock_post.call_args[0][1] == {"field": "for_you", "value": []}

    def test_clear_posts_an_empty_object_for_an_object_field(self) -> None:
        with (
            patch("kiro_crew.mcp_panel._get", return_value=self._OBJECT_FIELDS),
            patch("kiro_crew.mcp_panel._post", return_value=self.WRITTEN_OBJECT) as mock_post,
        ):
            out = _call_tool("dashboard_write", {"field": "asks", "clear": True})

        assert not out.startswith("Error:"), out
        assert mock_post.call_args[0][1] == {"field": "asks", "value": {}}

    def test_clear_beside_an_empty_object_is_the_same_write(self) -> None:
        """A client that does deliver ``value: {}`` next to the flag says one thing."""
        with (
            patch("kiro_crew.mcp_panel._get", return_value=self._OBJECT_FIELDS),
            patch("kiro_crew.mcp_panel._post", return_value=self.WRITTEN_OBJECT) as mock_post,
        ):
            out = _call_tool("dashboard_write", {"field": "asks", "clear": True, "value": {}})

        assert out == "Wrote `asks` (object) to your dashboard.", out
        assert mock_post.call_args[0][1] == {"field": "asks", "value": {}}

    def test_clear_on_a_scalar_field_falls_through_to_the_gateway(self) -> None:
        """A scalar field gets ``[]`` and the gateway's own refusal, not an early one.

        The gateway records the ``wrong_type`` refusal in the mistake book; an early
        refusal here would duplicate it and bypass the book. Fold-sourced fields follow
        the same path and receive ``field_not_agentic`` from the route.
        """
        string_fields = {"fields": [{"field": "headline", "type": "string", "source": "agentic"}]}
        gateway_reply = {"error": "headline wants string, and this value is array."}
        with (
            patch("kiro_crew.mcp_panel._get", return_value=string_fields),
            patch("kiro_crew.mcp_panel._post", return_value=gateway_reply) as mock_post,
        ):
            out = _call_tool("dashboard_write", {"field": "headline", "clear": True})

        assert out.startswith("Error:") and "wants string" in out, out
        assert mock_post.call_args[0][1] == {"field": "headline", "value": []}, mock_post.call_args

    def test_clear_on_an_unknown_field_posts_an_empty_list_for_the_route_to_refuse(
        self,
    ) -> None:
        """A field not in the list gets ``[]``, so the write route gives its own answer."""
        no_match = {"fields": [{"field": "other", "type": "array", "source": "agentic"}]}
        with (
            patch("kiro_crew.mcp_panel._get", return_value=no_match),
            patch("kiro_crew.mcp_panel._post", return_value=self.WRITTEN_ARRAY) as mock_post,
        ):
            out = _call_tool("dashboard_write", {"field": "unknown_field", "clear": True})

        assert not out.startswith("Error:"), out
        assert mock_post.call_args[0][1] == {"field": "unknown_field", "value": []}

    @pytest.mark.parametrize(
        "listed",
        [
            {"error": "dashboard fields failed"},
            {"error": "Kiro Crew gateway not reachable on 127.0.0.1:1", "refused": True},
            {},
            {"fields": "not a list"},
        ],
        ids=["route-error", "refused", "no-fields-key", "fields-not-a-list"],
    )
    def test_clear_posts_an_empty_list_when_the_field_list_cannot_be_read(
        self, listed: dict[str, Any]
    ) -> None:
        """No field list still clears an array field: the write gets ``[]``.

        Emptying an array field must not depend on the fields route answering, so the
        clear goes on to the write route, which type-checks whatever arrives.
        """
        with (
            patch("kiro_crew.mcp_panel._get", return_value=listed) as mock_get,
            patch("kiro_crew.mcp_panel._post", return_value=self.WRITTEN_ARRAY) as mock_post,
        ):
            out = _call_tool("dashboard_write", {"field": "for_you", "clear": True})

        assert mock_get.call_args[0][0] == "/api/agent-panel/dashboard/fields"
        assert not out.startswith("Error:"), out
        assert mock_post.call_args[0][0] == "/api/agent-panel/dashboard/write"
        assert mock_post.call_args[0][1] == {"field": "for_you", "value": []}

    @pytest.mark.parametrize("value", [[1], {"a": 1}, "x", 0, False])
    def test_clear_beside_another_value_is_refused_before_the_gateway(self, value: Any) -> None:
        with patch("kiro_crew.mcp_panel._post") as mock_post:
            out = _call_tool("dashboard_write", {"field": "for_you", "clear": True, "value": value})

        assert (
            out == "Error: clear: true writes the field's empty value, so pass it without a value"
        ), out
        mock_post.assert_not_called()

    @pytest.mark.parametrize(
        "args",
        [
            {"field": "for_you"},
            {"field": "for_you", "value": None},
            {"field": "for_you", "clear": False},
        ],
    )
    def test_nothing_to_write_is_refused_and_names_clear(self, args: dict[str, Any]) -> None:
        """What a dropped ``value: []`` looks like on arrival, answered with the remedy.

        The refusal leads with ``value: required``, the text a caller matches on.
        """
        with patch("kiro_crew.mcp_panel._post") as mock_post:
            out = _call_tool("dashboard_write", args)

        assert out.startswith("Error: value: required"), out
        assert "clear: true" in out
        mock_post.assert_not_called()

    def test_an_empty_string_is_refused_word_for_word_as_before(self) -> None:
        """``value`` is optional only so ``clear`` can stand in for it; a string that
        sanitizes to nothing gets the refusal a required field gives it."""
        with patch("kiro_crew.mcp_panel._post") as mock_post:
            out = _call_tool("dashboard_write", {"field": "risk_note", "value": ""})

        assert out == "Error: value: required (empty after sanitization)", out
        mock_post.assert_not_called()

    def test_clear_false_leaves_an_ordinary_write_alone(self) -> None:
        with patch("kiro_crew.mcp_panel._post", return_value=self.WRITTEN_ARRAY) as mock_post:
            out = _call_tool("dashboard_write", {"field": "open_items", "clear": False, "value": 3})

        assert not out.startswith("Error:"), out
        assert mock_post.call_args[0][1] == {"field": "open_items", "value": 3}

    def test_a_clear_that_is_not_a_boolean_is_refused(self) -> None:
        with patch("kiro_crew.mcp_panel._post") as mock_post:
            out = _call_tool("dashboard_write", {"field": "for_you", "clear": "yes"})

        assert out.startswith("Error: clear:"), out
        mock_post.assert_not_called()

    @pytest.mark.parametrize("value", [3, [{"text": "x"}], [], {}, False, "phrase"])
    def test_a_write_with_a_value_posts_it_unchanged(self, value: Any) -> None:
        """A call that passes a value posts that value unchanged."""
        with patch("kiro_crew.mcp_panel._post", return_value=self.WRITTEN_ARRAY) as mock_post:
            out = _call_tool("dashboard_write", {"field": "open_items", "value": value})

        assert not out.startswith("Error:"), out
        assert mock_post.call_args[0][1] == {"field": "open_items", "value": value}

    def test_the_tool_advertises_clear_and_requires_only_the_field(self) -> None:
        tool = next(t for t in _list_tools() if t["name"] == "dashboard_write")
        schema = tool["inputSchema"]

        assert schema["required"] == ["field"]
        assert schema["properties"]["clear"]["type"] == "boolean"
        assert "clear" in tool["description"]


# field rendering


class TestTheFieldRendering:
    """The prose an agent reads before it writes.

    Exercised directly because each branch is a sentence a reader acts on: a
    missing dashboard sends it to the human, a fold-sourced field tells it not to
    write that one, and the mistake rows tell it what to write instead.
    """

    def test_a_crewmate_with_no_dashboard_is_sent_to_build_its_own(self) -> None:
        out = _render_fields({"template": None, "fields": []})

        assert "no dashboard page yet" in out
        # A crewmate's page is one it writes, so it is pointed at writing one rather
        # than at asking the human to adopt a template.
        assert "dashboard_save it, then dashboard_apply it" in out
        assert "Ask the human" not in out
        # No mistake-book line: there is no dashboard for a write to have been
        # refused against, so claiming an empty book would invent a state.
        assert "mistake book" not in out

    @pytest.mark.parametrize("bad", [None, "oncall", 42, ["oncall"]])
    def test_a_template_that_is_not_an_object_reads_as_no_dashboard(self, bad: Any) -> None:
        assert "no dashboard page yet" in _render_fields({"template": bad})

    def test_the_header_names_the_template_and_both_versions(self) -> None:
        """The instance version is the crewmate's own copy, which can trail the
        template's -- a reader that saw only one number could not tell."""
        out = _render_fields(
            {"template": {"id": "oncall", "version": 3}, "instance_version": 7, "fields": []}
        )

        assert "oncall" in out
        assert "version 3" in out
        assert "7" in out

    def test_an_agentic_field_is_marked_as_the_callers_to_write(self) -> None:
        out = _render_fields(
            {
                "template": {"id": "oncall", "version": 3},
                "instance_version": 1,
                "fields": [{"field": "open_items", "type": "number", "source": "agentic"}],
            }
        )

        assert "open_items (number) -- YOURS to write" in out

    def test_a_fold_sourced_field_names_its_fold_and_path(self) -> None:
        """Listed rather than hidden, and with its source.

        A crewmate that cannot see the field has no way to know the number is
        already recorded, and will either try to write it or duplicate it under
        an agentic name so the page draws the same quantity twice.
        """
        out = _render_fields(
            {
                "template": {"id": "oncall", "version": 3},
                "instance_version": 1,
                "fields": [
                    {
                        "field": "entries",
                        "type": "number",
                        "source": "fold",
                        "fold": "work",
                        "path": "count",
                    }
                ],
            }
        )

        assert "entries (number)" in out
        assert "work fold at count" in out
        assert "YOURS to write" not in out

    def test_a_malformed_field_row_is_skipped_rather_than_crashing_the_read(self) -> None:
        """The payload comes from the gateway, so one bad row must not cost the
        caller the rows beside it."""
        out = _render_fields(
            {
                "template": {"id": "oncall", "version": 3},
                "instance_version": 1,
                "fields": [
                    "not a row",
                    {"field": "open_items", "type": "number", "source": "agentic"},
                ],
            }
        )

        assert "open_items" in out

    def test_an_empty_field_list_renders_no_field_section(self) -> None:
        out = _render_fields(
            {"template": {"id": "oncall", "version": 3}, "instance_version": 1, "fields": []}
        )

        assert "Fields:" not in out

    def test_a_single_refusal_reads_as_once_rather_than_a_count(self) -> None:
        out = _render_fields(
            {
                "template": {"id": "oncall", "version": 3},
                "instance_version": 1,
                "fields": [],
                "mistakes": [
                    {
                        "count": 1,
                        "code": "unknown_field",
                        "field": "open",
                        "use_instead": "open_items",
                    }
                ],
            }
        )

        assert "once: unknown_field on `open` -- use `open_items` instead" in out
        assert "1 times" not in out

    def test_a_repeated_refusal_leads_with_how_often_it_happened(self) -> None:
        """The count leads so the mistake made five times is the one read first."""
        out = _render_fields(
            {
                "template": {"id": "oncall", "version": 3},
                "instance_version": 1,
                "fields": [],
                "mistakes": [
                    {
                        "count": 5,
                        "code": "wrong_type",
                        "field": "risk_note",
                        "reason": "wants a string",
                    }
                ],
            }
        )

        assert "5 times: wrong_type on `risk_note` -- wants a string" in out

    def test_a_malformed_mistake_row_is_skipped(self) -> None:
        out = _render_fields(
            {
                "template": {"id": "oncall", "version": 3},
                "instance_version": 1,
                "fields": [],
                "mistakes": [None, {"count": 1, "code": "wrong_type", "field": "risk_note"}],
            }
        )

        assert "once: wrong_type on `risk_note`" in out

    def test_an_empty_mistake_book_is_reported_rather_than_left_silent(self) -> None:
        """Silence reads as "the book did not load". Saying it is empty tells the
        caller its past writes were accepted."""
        out = _render_fields(
            {
                "template": {"id": "oncall", "version": 3},
                "instance_version": 1,
                "fields": [],
                "mistakes": [],
            }
        )

        assert "mistake book is empty" in out

    def test_the_retry_budget_tells_the_caller_when_to_stop_guessing(self) -> None:
        out = _render_fields(
            {
                "template": {"id": "oncall", "version": 3},
                "instance_version": 1,
                "fields": [],
                "retry_budget": 3,
            }
        )

        assert "after 3 tries, ask the human" in out

    def test_no_budget_leaves_out_the_retry_advice(self) -> None:
        out = _render_fields({"template": None, "retry_budget": 0})

        assert "dashboard_save it" in out, "the no-dashboard advice stands on its own"
        assert "tries" not in out


# module plumbing


class TestTheDispatchSurface:
    def test_an_unknown_tool_is_refused(self) -> None:
        assert _call_tool_inner("panel_nope", {}).startswith("Error: unknown tool")

    def test_every_advertised_tool_is_actually_dispatchable(self) -> None:
        """A tool in ``tools/list`` that falls through to "unknown" is a dead entry.

        Derived from ``_list_tools`` so a newly advertised tool must be wired up
        rather than merely declared.
        """
        names = [t["name"] for t in _list_tools()]
        assert names, "no tools advertised -- this test would be vacuous"
        for name in names:
            assert "unknown tool" not in _call_tool_inner(
                name, {}
            ), f"{name} is advertised but not dispatched"

    def test_validation_passes_unknown_tools_through_untouched(self) -> None:
        """No schema is not an error here; the dispatcher reports the unknown name."""
        args = {"anything": 1}
        assert _validate_args("panel_nope", args) == args

    def test_a_schema_violation_is_reported_through_the_guarded_entry_point(self) -> None:
        """``_call_tool`` is the real entry point: validation and SEL audit wrap it."""
        out = _call_tool("panel_publish", {"data": "not an object"})
        assert "Error" in out

    def test_the_server_advertises_caller_identity_when_it_starts(self) -> None:
        """The flag is what puts this server in the shareable set; assert it is PASSED.

        A module-level constant that never reaches ``run_mcp_stdio_loop`` would
        leave the discovery classification claiming a property the running server
        does not have.
        """
        with patch("kiro_crew.mcp_panel.run_mcp_stdio_loop") as loop:
            run_mcp_server()

        assert loop.call_args.kwargs["advertise_caller_identity"] is ADVERTISE_CALLER_IDENTITY
        assert ADVERTISE_CALLER_IDENTITY is True
        assert loop.call_args[0][0] == SERVER_NAME
