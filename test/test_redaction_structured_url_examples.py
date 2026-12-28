"""What a document writes where a URL's credential goes (``YOUR_CLIENT_SECRET``,
``{webhook.token}``, ``xxxx``, ``true``, ``1``, ``$VAR``) under the URL reader's spelled
keys, ``auth_token`` and the versioned Discord, Slack interaction and Feishu or Lark
webhook routes: it stays as written and no refusal gate refuses it. A real-shaped value
there is masked and refused, and under the other keys and routes any value is.
"""

from __future__ import annotations

import pytest
from redaction_structured_cases import ALNUM, B64URL, assert_linear_work, synth

from kiro_crew.log_redaction import SecretRedactionFilter
from kiro_crew.messaging.display_safety import redact_for_display
from kiro_crew.security import redact as gate_redact
from kiro_crew.security import redact_credentials, redact_exfiltration_urls, refuses
from kiro_crew.security.redaction_structured import TABLE, TAG, StreamRedactor, redact

#: Generated-looking values, each with a digit as a generated value has.
REAL = synth(29, ALNUM, 31) + "7"
TOKEN = synth(67, B64URL, 32) + "4"
UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"
#: A generated-looking value that happens to hold no digit.
LETTERS = "".join(ch for ch in synth(120, ALNUM, 33) if not ch.isdigit())[:24]

#: Keys the URL reader takes by their spelling, and ``auth_token`` in its own spellings.
_KEYS = (
    "auth_token AUTH_TOKEN authToken auth-token accessToken access-token access%2Dtoken "
    "clientSecret refreshToken idToken api-key privateToken"
).split()
#: What a document writes in a query value's place.
_EXAMPLES = (
    "1 abc true example changeme xxxx **** YOUR_CLIENT_SECRET your-api-key YOURTOKEN "
    "$VAR $ACCESS_TOKEN %TOKEN%"
).split()
#: Where a parameter sits in a URL: first, in the middle, last, and first in a fragment.
_POSITIONS = [
    "https://h.example.test/cb?{key}={v}",
    "https://h.example.test/cb?{key}={v}&a=1",
    "https://h.example.test/cb?a=1&{key}={v}&b=2",
    "https://h.example.test/cb?a=1&{key}={v}",
    "https://h.example.test/cb#{key}={v}",
    "curl -s 'https://h.example.test/cb?{key}={v}'",
    "Set the callback URL to https://h.example.test/cb?{key}={v} in the console.",
]

#: The webhook routes whose secret segment may be a documented example. ``{v}`` is it.
_ROUTES = [
    "open.feishu.cn/open-apis/bot/v2/hook/{v}",
    "open.larksuite.com/open-apis/bot/v2/hook/{v}",
    "hooks.slack.com/actions/T00000000/1234567890123/{v}",
    "hooks.slack-gov.com/actions/T00000000/1234567890123/{v}",
    "discord.com/api/v10/webhooks/123456789012345678/{v}",
    "discordapp.com/api/v6/webhooks/123456789012345678/{v}",
]
#: What a document writes in the secret segment's place.
_SEGMENTS = (
    "{webhook.token} {token} ${HOOK} xxxxxxxxxxxxxxxxx xxxx **** YOUR_HOOK_ID $DISCORD_TOKEN abc"
).split()
#: Where a webhook URL sits in a text. ``{u}`` is the URL after its scheme.
_PLACES = [
    "https://{u}",
    "https://{u}?x=1",
    "https://{u}/messages/@original",
    "see https://{u}. Then",
    "curl -s -X POST -d @msg.json 'https://{u}'",
    "The webhook URL has the form https://{u} (copy yours from the bot settings).",
]


def _alert(text: str) -> str:
    """The cron alert's three passes, in the order ``cron_failure._scrubbed`` runs them."""
    out = gate_redact(text, escaped_quotes=True)
    out, _ = redact_exfiltration_urls(out)
    return redact_credentials(out)[0].strip()


def _as_drawn(text: str) -> str:
    """*text* as a channel's display pass leaves it: read as written and as drawn."""
    return redact_for_display(
        text, lambda t: redact_credentials(redact_exfiltration_urls(t)[0])[0]
    )[0]


def _stays(text: str) -> None:
    assert redact(text)[0] == text, text
    assert redact_credentials(text) == (text, []), text
    assert SecretRedactionFilter([]).redact(text) == text, text
    assert _alert(text) == text, text
    assert _as_drawn(text) == text, text
    assert not refuses(text, gate_redact), text


def _masked(text: str, secret: str) -> None:
    assert redact(text)[0] == text.replace(secret, TAG), text
    assert secret not in redact_credentials(text)[0], text
    assert secret not in SecretRedactionFilter([]).redact(text), text
    assert secret not in _alert(text), text
    assert secret not in _as_drawn(text), text
    assert refuses(text, gate_redact), text


@pytest.mark.parametrize("key", _KEYS)
def test_an_example_under_a_spelled_key_or_auth_token_stays_as_written(key: str) -> None:
    for value in _EXAMPLES:
        for shape in _POSITIONS:
            _stays(shape.format(key=key, v=value))


@pytest.mark.parametrize("route", _ROUTES)
def test_an_example_on_an_added_webhook_route_stays_as_written(route: str) -> None:
    for segment in _SEGMENTS:
        for place in _PLACES:
            _stays(place.format(u=route.format(v=segment)))


@pytest.mark.parametrize("key", _KEYS)
@pytest.mark.parametrize("value", [REAL, TOKEN, UUID, LETTERS])
def test_a_real_shaped_value_under_a_spelled_key_is_masked_and_refused(
    key: str, value: str
) -> None:
    for shape in _POSITIONS:
        _masked(shape.format(key=key, v=value), value)


@pytest.mark.parametrize("route", _ROUTES)
@pytest.mark.parametrize("value", [REAL, TOKEN, UUID, LETTERS])
def test_a_real_shaped_value_on_an_added_webhook_route_is_masked_and_refused(
    route: str, value: str
) -> None:
    for place in _PLACES:
        _masked(place.format(u=route.format(v=value)), value)


#: A value with a digit written the way an example is: it is no example.
_DRESSED = "your_{v} your-{v} {v}EXAMPLE {v}xxxxxxxx {v}-here {v}-xxx ${v} %{v}%".split()


@pytest.mark.parametrize("dress", _DRESSED)
@pytest.mark.parametrize("value", [REAL, UUID])
def test_a_value_with_a_digit_is_no_example_however_it_is_dressed(dress: str, value: str) -> None:
    dressed = dress.replace("{v}", value)
    _masked(f"https://h.example.test/cb?accessToken={dressed}&a=1", dressed)
    _masked(f"https://open.feishu.cn/open-apis/bot/v2/hook/{dressed}", dressed)
    _masked(f"https://discord.com/api/v10/webhooks/123456789012345678/{dressed}?x=1", dressed)


@pytest.mark.parametrize("value", [REAL, UUID])
def test_a_value_with_a_digit_in_braces_is_masked(value: str) -> None:
    for route in _ROUTES:
        text = "https://" + route.format(v="{" + value + "}") + "?x=1"
        out = redact(text)[0]
        assert value not in out, text
        assert refuses(text, gate_redact), text


def _last(text: str) -> str:
    """The query value or path segment *text* ends with."""
    return text.rsplit("=", 1)[-1].rsplit("/", 1)[-1]


#: Short words and values with a digit: none is an example.
_NO_EXAMPLE = (
    "https://h.example.test/cb?accessToken=demo https://h.example.test/cb?clientSecret=test "
    "https://h.example.test/cb?accessToken=TOKEN https://h.example.test/cb?authToken=abc123 "
    "https://open.feishu.cn/open-apis/bot/v2/hook/abc123 "
    "https://discord.com/api/v10/webhooks/123456789012345678/TOKEN "
    "https://h.example.test/cb?auth_token=12345 https://h.example.test/cb?accessToken=YOUR_API_KEY_2"
).split()


@pytest.mark.parametrize("text", _NO_EXAMPLE)
def test_a_short_word_or_a_value_with_a_digit_is_no_example(text: str) -> None:
    assert redact(text)[0] == text[: -len(_last(text))] + TAG
    assert refuses(text, gate_redact)


#: Slack's documented webhook placeholder. Its last part is filled in at run time, as
#: ``_CONTROL`` in ``test_redaction_structured_webhooks.py`` is: a push check reads the
#: whole placeholder as a real webhook address.
_SLACK_DOCS = "https://hooks.slack.com/services/T00000000/B00000000/{v}".format(v="X" * 24)
#: An example under a key or on a route the reader masks any value of.
_OTHER = (
    "https://h.example.test/cb?access_token=YOUR_ACCESS_TOKEN "
    "https://h.example.test/cb?client_secret=YOUR_CLIENT_SECRET "
    "https://h.example.test/cb?a=1&access_token=YOUR_ACCESS_TOKEN "
    "https://h.example.test/cb?access_token=true https://h.example.test/cb?token=1 "
    "https://h.example.test/cb?token=$TOKEN https://h.example.test/cb?apiKey=$API_KEY "
    "https://h.example.test/cb?Signature=abc https://h.example.test/cb?password=changeme "
    "https://h.example.test/cb?X-Amz-Signature=xxxx "
    f"{_SLACK_DOCS} "
    "https://hooks.slack-gov.com/services/T00000000/B00000000/XXXXXXXXXXXXXXXXXXXXXXXX "
    "https://discord.com/api/webhooks/123456789012345678/YOUR_WEBHOOK_TOKEN "
    "https://discord.com/api/webhooks/{webhook.id}/{webhook.token}"
).split()


@pytest.mark.parametrize("text", _OTHER)
def test_under_the_other_keys_and_routes_any_value_is_masked(text: str) -> None:
    text += "?x=1" if text.endswith("}") else ""  # the end of a URL would cut the brace
    value = _last(text.removesuffix("?x=1"))
    assert redact(text)[0] == text.replace(value, TAG)
    assert refuses(text, gate_redact)


def test_only_the_named_rows_keep_an_example() -> None:
    assert {row.id for row in TABLE.url_params if row.examples} == {"url.secret_param.auth_token"}
    assert {row.id for row in TABLE.path_secrets if row.examples} == {
        "feishu.webhook_url",
        "slack.response_url",
        *(f"discord.webhook_url.v{n}" for n in range(6, 11)),
    }


def test_an_example_reads_the_same_as_slack_draws_it() -> None:
    """A channel also reads a text with its emphasis marks taken away, so ``YOUR_HOOK_ID``
    is judged as ``YOURHOOKID`` too; a value with a digit is masked under either reading."""
    for text in (
        "Post to https://open.larksuite.com/open-apis/bot/v2/hook/YOUR_HOOK_ID from the job.",
        "Set https://h.example.test/cb?clientSecret=YOUR_CLIENT_SECRET in the console.",
        "Use https://discord.com/api/v10/webhooks/{webhook.id}/{webhook.token} as the docs say.",
    ):
        assert _as_drawn(text) == text
    dressed = f"your_{REAL}"
    assert dressed not in _as_drawn(f"Set https://h.example.test/cb?accessToken={dressed} now.")


def _stream(chunks: list[str]) -> tuple[str, list[tuple[int, int, str, str]]]:
    s = StreamRedactor()
    out = "".join(s.feed(c) for c in chunks) + s.flush()
    return out, s.spans


def test_an_example_cut_across_chunks_reads_as_whole() -> None:
    """A value is judged once its URL has ended, not chunk by chunk: an example whose
    first half is no example (``exam``, ``chang``) stays, and a value whose first half is
    one (``xxxxxxxx``, ``your_``) is masked whole."""
    opens_as_example = "xxxxxxxx" + REAL
    text = (
        "a https://h.example.test/cb?accessToken=example&b=1 and "
        "https://h.example.test/cb?auth_token=changeme then "
        "https://h.example.test/cb#idToken=YOUR_ID_TOKEN, "
        "https://open.feishu.cn/open-apis/bot/v2/hook/{token} and "
        "https://discord.com/api/v10/webhooks/1/xxxxxxxxxxxx/messages/@original with "
        f"https://h.example.test/cb?authToken={opens_as_example}&c=1 and "
        f"https://h.example.test/cb?access-token=your_{REAL} then "
        f"https://open.larksuite.com/open-apis/bot/v2/hook/{UUID} end "
        f"https://hooks.slack.com/actions/T0/1/{TOKEN}"
    )
    whole = redact(text)
    assert whole[0] == (
        text.replace(opens_as_example, TAG)
        .replace(f"your_{REAL}", TAG)
        .replace(UUID, TAG)
        .replace(TOKEN, TAG)
    )
    for cut in range(len(text) + 1):
        assert _stream([text[:cut], text[cut:]]) == whole, cut
    assert _stream(list(text)) == whole


@pytest.mark.parametrize(
    "unit",
    [
        "&accessToken=YOUR_ACCESS_TOKEN",
        "https://open.feishu.cn/open-apis/bot/v2/hook/{token} ",
        "https://h.example.test/x?auth_token=xxxxxxxxxxxxxxxx ",
    ],
)
def test_a_long_run_of_examples_costs_linear_work(unit: str) -> None:
    def build(n: int) -> str:
        return ("https://h.example.test/x?" + unit * (n // len(unit) + 1))[:n]

    assert_linear_work(build, redact)
