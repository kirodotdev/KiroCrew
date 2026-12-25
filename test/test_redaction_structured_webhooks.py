"""Webhook URLs whose path holds their secret: the rule table's rows for a Feishu or Lark
custom bot, a Slack interaction's ``response_url`` and Discord's versioned webhook route.

Each row answers as the Slack incoming-webhook row does for the same place of a URL in a
text, in a log line and in a cron alert; any other URL is left as written; and our own
Slack and Discord replies still post to the address they were given, byte for byte.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from redaction_structured_cases import ALNUM, B64URL, synth

from kiro_crew.discord import client as dc
from kiro_crew.discord.client import DiscordClient, SendPermission
from kiro_crew.log_redaction import SecretRedactionFilter
from kiro_crew.security import redact as owner_redact
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.security.redaction_structured import TAG, StreamRedactor, redact, redact_hits
from kiro_crew.slack import interactions as ix

#: A made-up UUID, as a Feishu hook id is: no generic row reads one.
UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"
TOKEN = synth(40, B64URL, 21)
#: The control: a Slack incoming webhook, which the table masked before these rows.
_CONTROL = "hooks.slack.com/services/T00000000/B00000000/{v}"
_FEISHU = "open.feishu.cn/open-apis/bot/v2/hook/{v}"
_SLACK = "hooks.slack.com/actions/T00000000/1234567890123/{v}"
_DISCORD = "discord.com/api/v10/webhooks/123456789012345678/{v}"

#: (row id, URL after its scheme): one per shape the table reads.
_SHAPES = [
    ("feishu.webhook_url", _FEISHU),
    ("feishu.webhook_url", "open.larksuite.com/open-apis/bot/v2/hook/{v}"),
    ("slack.response_url", _SLACK),
    ("slack.response_url", _SLACK.replace("slack.com", "slack-gov.com")),
    ("slack.webhook_url", _CONTROL.replace("slack.com", "slack-gov.com")),
    *(
        (f"discord.webhook_url.v{n}", f"discordapp.com/api/v{n}/webhooks/1/{{v}}")
        for n in range(6, 11)
    ),
    ("discord.webhook_url.v10", _DISCORD),
]

#: Where a URL sits in a text. ``{u}`` is the URL after its scheme, with its secret.
_PLACES = [
    "https://{u}",
    "http://{u}/",
    "https://{u}?x=1",
    "https://{u}#top",
    "see https://{u}. Then",
    'curl -X POST "https://{u}" -d x',
    '{{"url": "https://{u}"}}',
    "https://a.example/cb?next=https://{u}",
    "https://web.archive.example/web/20200101000000/https://{u}",
    "404 Client Error: Not Found for url: https://{u}",
]


def _alert(text: str) -> str:
    """The cron alert's three passes, in the order ``cron_failure._scrubbed`` runs them."""
    out = owner_redact(text, escaped_quotes=True)
    out, _ = redact_exfiltration_urls(out)
    return redact_credentials(out)[0].strip()


def _answers(place: str, shape: str, secret: str) -> tuple[bool, bool, bool]:
    """Whether *secret* is gone from the text in the table, a log line and a cron alert."""
    text = place.format(u=shape.format(v=secret))
    outs = (redact(text)[0], SecretRedactionFilter([]).redact(text), _alert(text))
    return tuple(secret not in out for out in outs)  # type: ignore[return-value]


@pytest.mark.parametrize(("row", "shape"), _SHAPES)
@pytest.mark.parametrize("secret", [UUID, TOKEN, synth(32, ALNUM, 22)])
def test_a_webhook_row_answers_as_the_slack_incoming_webhook_row_does(
    row: str, shape: str, secret: str
) -> None:
    text = "https://" + shape.format(v=secret)
    out, hits = redact_hits(text)
    assert out == "https://" + shape.format(v=TAG)
    assert [(text[h.start : h.end], h.rule_id) for h in hits if h.tier == "secret"] == [
        (secret, row)
    ]
    assert redact(out)[0] == out  # a masked URL is not read again
    assert redact_credentials("warm")[0] == "warm"  # the credential plan is loaded
    for place in _PLACES:
        assert _answers(place, shape, secret) == _answers(place, _CONTROL, secret), place
    host, _, path = shape.partition("/")
    upper = f"{host.upper()}:443/{path}"
    assert _answers("https://{u}", upper, secret) == (True, True, True)


#: URLs no webhook row reads: another host or another route of the same host.
_STAY = [
    "https://maps.example/x?key=abc",
    "https://open.feishu.cn/open-apis/im/v1/messages/{v}",
    "https://open.feishu.cn/open-apis/bot/v3/info",
    "https://open.feishu.cn/open-apis/bot/v2/hook/",
    "https://www.feishu.cn/open-apis/bot/v2/hook/{v}",
    "https://open.feishu.cn.example.test/open-apis/bot/v2/hook/{v}",
    "https://hooks.slack.com/actions/T1/fake",
    "https://hooks.slack.com/docs/actions/T00000000/1234567890123/{v}",
    "https://slack.com/actions/T00000000/1234567890123/{v}",
    "https://discord.com/api/v10/channels/123456789012345678/messages",
    "https://discord.com/api/v10/webhooks/123456789012345678",
    "https://discord.com/api/v5/webhooks/123456789012345678/{v}",
    "https://discord.example.test/api/v10/webhooks/123456789012345678/{v}",
]


@pytest.mark.parametrize("shape", _STAY)
def test_a_url_no_webhook_row_reads_is_left_as_written(shape: str) -> None:
    text = f"404 Client Error: Not Found for url: {shape.format(v=UUID)}"
    assert redact(text)[0] == text
    assert SecretRedactionFilter([]).redact(text) == text
    assert _alert(text) == text


def test_webhook_urls_stream_like_whole_text() -> None:
    text = (
        f"a https://{_FEISHU.format(v=UUID)} and https://{_SLACK.format(v=TOKEN)}?x=1 then "
        f"https://{_DISCORD.format(v=TOKEN)}/messages/@original end https://maps.example/x?key=1"
    )
    whole = redact(text)
    assert whole[0] == text.replace(UUID, TAG).replace(TOKEN, TAG)
    for cut in range(len(text) + 1):
        stream = StreamRedactor()
        out = stream.feed(text[:cut]) + stream.feed(text[cut:]) + stream.flush()
        assert (out, stream.spans) == whole, cut


class _Http:
    """Stands in for an ``aiohttp`` session: records each call's target, never connects."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(self, **_kwargs: Any) -> _Http:
        return self

    async def __aenter__(self) -> Any:
        async def body(content_type: Any = None) -> dict[str, str]:
            return {"id": "42"}

        return SimpleNamespace(status=200, headers={}, json=body, post=self.post)

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def post(self, url: str, **_kwargs: Any) -> None:
        self.calls.append(("POST", url))

    def request(self, method: str, url: str, **_kwargs: Any) -> _Http:
        self.calls.append((method, url))
        return self


@pytest.mark.asyncio
async def test_a_slack_interaction_reply_posts_to_the_response_url_as_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://" + _SLACK.format(v=TOKEN)
    assert redact(url)[0] == "https://" + _SLACK.format(v=TAG)  # the row is loaded
    http = _Http()
    monkeypatch.setattr(ix, "aiohttp", SimpleNamespace(ClientSession=http))
    await ix._post_review_auth_error(url)
    assert http.calls == [("POST", url)]


@pytest.mark.asyncio
async def test_a_discord_interaction_reply_goes_to_the_webhook_route_as_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://" + _DISCORD.format(v=TOKEN)
    assert redact(url)[0] == "https://" + _DISCORD.format(v=TAG)  # the row is loaded
    client = DiscordClient(token="bot-secret")
    client.application_id = "123456789012345678"
    client.still_permitted = lambda _channel: SendPermission.allow()
    http = _Http()

    async def ensure() -> _Http:
        return http

    async def ceiling(_channel_type: str) -> bool:
        return True

    monkeypatch.setattr(client, "_ensure_session", ensure)
    monkeypatch.setattr(dc, "channel_outbound_permitted", ceiling)
    assert await client.send_interaction_followup(TOKEN, "hi", destination="9111222333") == "42"
    assert await client.edit_interaction_original(TOKEN, "hi", destination="9111222333") == "42"
    assert http.calls == [("POST", url), ("PATCH", url + "/messages/@original")]
