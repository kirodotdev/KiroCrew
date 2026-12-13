"""Shared error interpretation must not turn upstream failures into successful tools."""
from kiro_byo.providers import anthropic_messages, gemini_interactions, responses_api
from kiro_byo.providers.http_sse import payload_error_message


def test_providers_share_one_error_reader():
    assert anthropic_messages._error is payload_error_message
    assert gemini_interactions._error is payload_error_message
    assert responses_api._error is payload_error_message


def test_error_reader_supports_message_and_string_forms():
    assert payload_error_message({"error": {"message": "invalid input"}}) == "invalid input"
    assert payload_error_message({"error": "rate limit"}) == "rate limit"
    for payload in (None, [], "error", {}, {"error": None}, {"error": {"message": 42}}):
        assert payload_error_message(payload) == ""
