"""Build gate + behaviour tests for the single Slack render pipeline.

``to_slack_mrkdwn`` is not a safe thing to call directly. It strips ANSI escapes
and self-truncates at ``SLACK_MAX_TEXT`` before converting, and each of those
defeats credential redaction from a different side:

- **redact then convert** -- the ANSI strip *reassembles* a credential the
  escapes had broken up, so ``AKIA<esc>IOSF...`` reaches Slack whole.
- **convert then redact** -- the 39,000-char self-truncation cuts a credential in
  half before the regex runs, leaving an unmatchable prefix on the wire.

STRUCTURAL tier: :func:`test_no_module_converts_slack_markdown_directly` asserts
``slack/format.py`` is the ONLY module that calls ``to_slack_mrkdwn``. It polices the
conversion, not the Slack API calls: a raw ``post_message`` is not covered here
(``test_slack_post_message_call_sites.py`` pins those counts to a baseline).

BEHAVIOURAL tier: the ordering tests prove :func:`render_for_slack` and
:func:`render_one_for_slack` close both hazards.

A justified direct call may carry a trailing ``# render-ok: <reason>`` comment.
"""

from __future__ import annotations

import ast
import io
import json
import pathlib
import re
import string
import tokenize

import pytest
from redaction_structured_cases import ALNUM, session_token, synth
from source_corpus import parsed_candidates

from kiro_crew.messaging.display_safety import slack_mrkdwn_reading
from kiro_crew.security import redact_credentials
from kiro_crew.slack import format as slack_format
from kiro_crew.slack.format import (
    CONTINUATION,
    SLACK_MAX_TEXT,
    SLACK_MSG_LIMIT,
    build_options_blocks,
    build_options_selected_blocks,
    ends_inside_code_fence,
    render_for_slack,
    render_one_for_slack,
)
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET

# The conversion primitive nobody outside format.py may call.
_BANNED_FUNC = "to_slack_mrkdwn"
_OWNER_MODULE = "kiro_crew/slack/format.py"

# Trailing-comment marker that suppresses a single flagged call.
_SUPPRESS = "render-ok"

# A synthetic 40-character Slack bot token: matched by the credential redactor by its
# published format, free of markup characters, and long enough that a straddling cut
# leaves a recognisable prefix behind. (A bare 40-character run stays visible by
# design, and a GitHub token's ``_`` is markup.)
_SECRET = (
    "xoxb-"
    + synth(10, string.digits, 31)
    + "-"
    + synth(10, string.digits, 32)
    + "-"
    + synth(13, ALNUM, 33)
)
# A second secret that shares the first one's tail: the same token as a user token.
_SECOND_SECRET = "xoxp" + _SECRET[4:]


def _fake_redactor(text: str) -> str:
    """Stand-in for the platform redactor: exact, injected, no context needed.

    The real ``redact_via_context`` needs a composed PlatformContext, which would
    make these ordering tests depend on platform composition rather than on the
    pipeline. Injecting a redactor keeps the assertions about ORDER.
    """
    return text.replace(_SECRET, "[REDACTED]")


# ── STRUCTURAL tier ───────────────────────────────────────────────────────────


def _src_root() -> pathlib.Path:
    """Locate the kiro_crew source tree (import-first, repo-path fallback)."""
    try:
        import kiro_crew  # noqa: PLC0415

        return pathlib.Path(kiro_crew.__file__).resolve().parent
    except Exception:
        return pathlib.Path(__file__).resolve().parent.parent / "src" / "kiro_crew"


def _aliases(tree: ast.Module) -> tuple[set[str], set[str]]:
    """Resolve how a module might name the banned function.

    Returns ``(bare_names, module_names)``: names bound by ``from ... import
    to_slack_mrkdwn`` (``as`` renames included) and names bound to the ``slack.format``
    MODULE. Without both, one aliased import would defeat the gate.
    """
    bare: set[str] = set()
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.endswith("slack.format"):
                    modules.add(alias.asname or alias.name.split(".")[-1])
        elif isinstance(node, ast.ImportFrom):
            if not (node.module or "").endswith("slack.format"):
                continue
            for alias in node.names:
                if alias.name == _BANNED_FUNC:
                    bare.add(alias.asname or alias.name)
    return bare, modules


def _suppressed_lines(source: str) -> set[int]:
    """Lines carrying a genuine ``# render-ok`` COMMENT, not a substring.

    Tokenizing rather than substring-scanning means a ``render-ok`` inside a
    string literal does NOT suppress, while a real trailing comment does.
    """
    out: set[int] = set()
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.COMMENT and _SUPPRESS in tok.string:
                out.add(tok.start[0])
    except (tokenize.TokenError, IndentationError):
        pass
    return out


def find_violations(source: str, path: str = "<source>") -> list[tuple[str, int, str]]:
    """Return ``(path, lineno, name)`` for direct ``to_slack_mrkdwn`` calls."""
    tree = ast.parse(source)
    bare, modules = _aliases(tree)
    suppressed = _suppressed_lines(source)
    out: list[tuple[str, int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name: str | None = None
        if isinstance(func, ast.Name) and func.id in bare:
            name = func.id
        elif (
            isinstance(func, ast.Attribute)
            and func.attr == _BANNED_FUNC
            and isinstance(func.value, ast.Name)
            and func.value.id in modules
        ):
            name = f"{func.value.id}.{func.attr}"
        if name is None:
            continue
        span = range(node.lineno, (node.end_lineno or node.lineno) + 1)
        if any(ln in suppressed for ln in span):
            continue
        out.append((path, node.lineno, name))
    return out


def collect_repo_violations() -> list[tuple[str, int, str]]:
    """Scan every ``kiro_crew/**/*.py`` except the owning module."""
    base = _src_root().parent
    out: list[tuple[str, int, str]] = []
    # A direct call to to_slack_mrkdwn -- bare-imported or reached as
    # ``<module>.to_slack_mrkdwn`` -- can only exist in a file whose TEXT holds the
    # literal ``to_slack_mrkdwn`` (the import that binds the alias, or the attribute
    # call itself), so the shared corpus parses just those files rather than
    # re-walking the whole package for this one gate. Narrowing on the literal
    # drops non-matches only (proved lossless in the PR body).
    for py, text, _tree in parsed_candidates(require_all=(_BANNED_FUNC,)):
        try:
            rel = str(py.relative_to(base))
        except ValueError:  # pragma: no cover - defensive
            rel = str(py)
        if rel.replace("\\", "/").endswith(_OWNER_MODULE):
            continue
        try:
            out.extend(find_violations(text, rel))
        except SyntaxError:  # pragma: no cover - defensive
            continue
    return out


def test_no_module_converts_slack_markdown_directly() -> None:
    """Only slack/format.py may call to_slack_mrkdwn.

    This is the omission detector. A new Slack egress path that renders its own
    way -- and therefore picks one of the two unsafe orderings -- fails here
    instead of shipping a silent credential-disclosure path.
    """
    violations = collect_repo_violations()
    if violations:
        detail = "\n".join(f"  {path}:{lineno}  {name}(...)" for path, lineno, name in violations)
        raise AssertionError(
            "to_slack_mrkdwn called outside kiro_crew/slack/format.py.\n\n"
            "Neither redact-then-convert nor convert-then-redact is safe on its "
            "own (the ANSI strip reassembles split credentials; the 39,000-char "
            "self-truncation cuts them in half). Use render_for_slack() for a "
            "parts list, or render_one_for_slack() for a single-string sink.\n"
            "If a direct call is genuinely correct, add a trailing "
            "'# render-ok: <reason>' comment.\n\n"
            f"{detail}"
        )


# ── Meta-tests: prove the detector both fires and stays quiet ─────────────────


@pytest.mark.parametrize(
    "src",
    [
        pytest.param(
            (
                "from kiro_crew.slack.format import to_slack_mrkdwn as tsm\n"
                "def f(t):\n"
                "    return tsm(t)\n"
            ),
            id="test_detector_flags_a_bare_aliased_call",
        ),
        pytest.param(
            (
                "import kiro_crew.slack.format as fmt\n"
                "def f(t):\n"
                "    return fmt.to_slack_mrkdwn(t)\n"
            ),
            id="test_detector_flags_a_module_attribute_call",
        ),
        pytest.param(
            (
                "from kiro_crew.slack.format import to_slack_mrkdwn\n"
                "def f():\n"
                '    return to_slack_mrkdwn("render-ok")\n'
            ),
            id="test_render_ok_inside_a_string_does_not_suppress",
        ),
    ],
)
def test_detector_flags_the_call(src: str) -> None:
    assert [v[1] for v in find_violations(src)] == [3]


@pytest.mark.parametrize(
    "src",
    [
        # A method that merely shares the name must not trip the gate.
        pytest.param(
            "def f(renderer, t):\n    return renderer.to_slack_mrkdwn(t)\n",
            id="test_detector_ignores_same_named_method_on_other_objects",
        ),
        pytest.param(
            (
                "from kiro_crew.slack.format import render_for_slack\n"
                "def f(t):\n"
                "    return render_for_slack(t)\n"
            ),
            id="test_detector_ignores_the_shared_helpers",
        ),
        pytest.param(
            (
                "from kiro_crew.slack.format import to_slack_mrkdwn\n"
                "def f(t):\n"
                "    return to_slack_mrkdwn(t)  # render-ok: no egress, formats a local preview\n"
            ),
            id="test_render_ok_comment_suppresses",
        ),
    ],
)
def test_detector_passes_the_source(src: str) -> None:
    assert find_violations(src) == []


# ── BEHAVIOURAL tier: the pipeline closes both hazards ───────────────────────


class TestRenderForSlackOrdering:
    """render_for_slack: the multi-part form."""

    @staticmethod
    def _credential_redactor(text: str) -> str:
        return redact_credentials(text)[0]

    def test_ansi_split_credential_is_not_reassembled(self) -> None:
        """redact-then-convert hazard: the ANSI strip must not rebuild a secret.

        The escape makes the key invisible to the regex, and ``to_slack_mrkdwn``
        removes it -- so a pipeline that redacts before normalising hands Slack
        the whole key. Normalising FIRST is what closes this.
        """
        obfuscated = _SECRET[:4] + "\x1b[0m" + _SECRET[4:]
        body = "\n".join(render_for_slack(f"key is {obfuscated}", redactor=_fake_redactor))
        assert _SECRET not in body
        assert "[REDACTED]" in body

    def test_credential_at_the_conversion_ceiling_is_not_halved(self) -> None:
        """convert-then-redact hazard: the 39k self-truncation must not cut it.

        The filler is newline-free so ``rfind`` cannot move the cut, and the secret
        starts 10 chars before the ceiling. A secret wholly past it would just be
        deleted and prove nothing.
        """
        filler = "x" * (SLACK_MAX_TEXT - 10)
        assert "\n" not in filler
        body = "\n".join(render_for_slack(filler + _SECRET, redactor=_fake_redactor))
        assert _SECRET not in body
        assert _SECRET[:8] not in body, "a truncated credential prefix reached Slack"

    def test_credential_straddling_the_presplit_boundary_is_redacted(self) -> None:
        """The hard case: obfuscated AND cut across two posts.

        Redacting per block after the strip is not equivalent -- each block would
        hold an unmatchable fragment, both would redact clean individually, and
        the two adjacent posts would hand the reader the whole key.
        """
        obfuscated = _SECRET[:6] + "\x1b[0m" + _SECRET[6:]
        cut = SLACK_MAX_TEXT // 2 - len(CONTINUATION)
        filler = "q" * (cut - 12)
        content = filler + obfuscated + ("z" * 200)
        assert (
            len(filler) < cut < len(filler) + len(obfuscated)
        ), "the credential must straddle the cut for this test to mean anything"
        body = "".join(render_for_slack(content, redactor=_fake_redactor))
        assert _SECRET not in body
        assert _SECRET[:8] not in body

    def test_tail_past_the_conversion_ceiling_survives(self) -> None:
        """Pre-splitting is what stops conversion silently dropping the tail."""
        marker = "TAILMARKER"
        content = ("y" * (SLACK_MAX_TEXT + 5_000)) + marker
        body = "".join(render_for_slack(content, redactor=_fake_redactor))
        assert marker in body

    def test_every_part_fits_the_limit_including_the_prefix(self) -> None:
        """The prefix is charged against the limit, not bolted on afterwards.

        Decorating a maximally-sized part after the split is what pushed the
        backfill's icon-prefixed messages past SLACK_MSG_LIMIT.
        """
        parts = render_for_slack("z" * (SLACK_MSG_LIMIT * 3), prefix="🤖 ", redactor=_fake_redactor)
        assert len(parts) > 1
        assert all(p.startswith("🤖 ") for p in parts)
        assert all(len(p) <= SLACK_MSG_LIMIT for p in parts)

    @pytest.mark.parametrize(
        "key_offset", [3, -10, -25, -60], ids=["before", "inside", "after", "past_the_link"]
    )
    def test_final_native_link_split_cannot_reveal_a_key(self, key_offset: int) -> None:
        """Every posted part and adjacent screen reading stays credential-free.

        The final cut lands *key_offset* characters before the marked key: inside
        the url ahead of it, inside it, after it but inside the label, and past the
        link's closing ``>``. The last is the control: the part holding the whole
        link collapses to its label, and the key is never shown.
        """
        marked_key = f"{_SECRET[:4]}*{_SECRET[4:]}*"
        chunk_limit = SLACK_MSG_LIMIT - len(CONTINUATION)
        native_link_prefix = "<https://x/"
        filler_length = chunk_limit + key_offset - len(native_link_prefix)
        # A ``/`` before the key: glued to a letter it is no token.
        payload = (
            native_link_prefix
            + ("q" * (filler_length - 1))
            + "/"
            + marked_key
            + "|label>"
            + ("t" * 200)
        )

        parts = render_for_slack(payload, redactor=self._credential_redactor)

        assert len(parts) == 2
        assert all(len(part) <= SLACK_MSG_LIMIT for part in parts)
        for part in parts:
            assert _SECRET not in part
            assert _SECRET not in slack_mrkdwn_reading(part)
        for left, right in zip(parts, parts[1:]):
            literal_pair = left.strip() + right.strip()
            displayed_pair = (
                slack_mrkdwn_reading(left).strip() + slack_mrkdwn_reading(right).strip()
            )
            assert _SECRET not in literal_pair
            assert _SECRET not in displayed_pair
        if key_offset < -len(marked_key) - len("|label>"):
            converted = slack_format.to_slack_mrkdwn(payload)
            assert parts == slack_format.split_message(converted, limit=SLACK_MSG_LIMIT)

    def test_final_native_link_split_fenced_code_cannot_reveal_a_key(self) -> None:
        marked_key = f"{_SECRET[:4]}```{_SECRET[4:]}````"
        payload = "[doc](https://example.com/" + ("q" * 49) + "/" + marked_key + ")"
        limit = 70
        unsafe_parts = slack_format.split_message(slack_format.to_slack_mrkdwn(payload), limit)
        assert any(_SECRET in part.replace("```", "") for part in unsafe_parts)

        parts = render_for_slack(payload, limit=limit, redactor=self._credential_redactor)

        assert parts == ["doc"]
        assert all(len(part) <= limit for part in parts)
        assert all(_SECRET not in part.replace("```", "") for part in parts)
        assert all(_SECRET not in slack_mrkdwn_reading(part) for part in parts)

    @pytest.mark.parametrize(
        "mrkdwn", ["`<https://example.com|x>`", "```<https://example.com|x>```"]
    )
    def test_slack_mrkdwn_reading_keeps_native_links_inside_code(self, mrkdwn: str) -> None:
        assert slack_mrkdwn_reading(mrkdwn) == "<https://example.com|x>"

    def test_keyless_final_split_is_byte_identical(self) -> None:
        payload = "<https://x/" + ("q" * (SLACK_MSG_LIMIT + 200)) + "|label>tail"
        converted = slack_format.to_slack_mrkdwn(payload)
        expected = slack_format.split_message(converted, limit=SLACK_MSG_LIMIT)

        assert render_for_slack(payload, redactor=self._credential_redactor) == expected

    def test_final_truncation_of_a_native_link_cannot_reveal_a_key(self) -> None:
        """The collapsed form's overflow cut is settled like a split part.

        The cut keeps the url and the marked key and drops the link's closing
        ``>``, so the kept text is no link and its ``*...*`` reads as bold.
        """
        limit = 400
        marked_key = f"{_SECRET[:4]}*{_SECRET[4:]}*"
        payload = "<https://x/" + ("q" * 309) + "/" + marked_key + "|label>" + ("t" * 200)

        rendered = render_one_for_slack(payload, limit=limit, redactor=self._credential_redactor)

        assert "|label>" not in rendered.text
        assert len(rendered.text) <= limit
        assert _SECRET not in rendered.text
        assert _SECRET not in slack_mrkdwn_reading(rendered.text)
        assert rendered.redacted is True

    def test_keyless_final_truncation_is_byte_identical(self) -> None:
        limit = 400
        payload = "<https://x/" + ("q" * 300) + "|label>" + ("t" * 200)
        converted = slack_format.to_slack_mrkdwn(payload)

        rendered = render_one_for_slack(payload, limit=limit, redactor=self._credential_redactor)

        assert rendered.text == slack_format._truncated(converted, limit)[0]
        assert rendered.redacted is False

    def test_a_settle_that_grows_the_cut_text_announces_the_overflow_once(self) -> None:
        """The kept prefix is settled after the cut, and a tag can outgrow the key.

        The re-cut that brings the grown text back under the limit is the same
        overflow cut, so a notice measured on the text it is handed names the
        settled piece's length. One notice, and its total is the reply's.
        """

        def widening_redactor(text: str) -> str:
            return text.replace(_SECRET, "[REDACTED: credential of the example account]")

        limit = 400
        payload = (
            "<https://example.com/"
            + ("q" * 300)
            + f"{_SECRET[:4]}*{_SECRET[4:]}*|label>"
            + ("t" * 200)
        )
        converted = slack_format.to_slack_mrkdwn(payload)
        cut_once = slack_format._truncated(converted, limit)[0]
        assert len(cut_once) <= limit
        assert (
            len(slack_format._settled_slack_emission(cut_once, widening_redactor)) > limit
        ), "the settle growing the cut text past the limit is the premise"

        rendered = render_one_for_slack(payload, limit=limit, redactor=widening_redactor)

        assert len(rendered.text) <= limit
        assert rendered.text.count("truncated (") == 1, rendered.text
        assert f"({len(converted)} chars total)" in rendered.text
        assert _SECRET not in slack_mrkdwn_reading(rendered.text)
        assert rendered.redacted is True

    def test_blank_input_yields_no_parts(self) -> None:
        """Callers can post unconditionally: nothing to say means nothing posted."""
        assert render_for_slack("", redactor=_fake_redactor) == []
        assert render_for_slack("   \n\t ", redactor=_fake_redactor) == []

    def test_tables_convert_when_the_message_is_whole(self) -> None:
        table = "| a | b |\n| - | - |\n| 1 | 2 |"
        body = "\n".join(render_for_slack(table, redactor=_fake_redactor))
        assert "• *1:* 2" in body, "a single-block message should get the mobile rendering"

    def test_tables_stay_raw_when_a_split_occurred(self) -> None:
        """A block starting mid-table would adopt a DATA row as its header."""
        rows = "\n".join(f"| r{i} | v{i} |" for i in range(4_000))
        table = f"| a | b |\n| - | - |\n{rows}"
        assert len(table) > SLACK_MAX_TEXT // 2, "this test needs an actual split"
        body = "".join(render_for_slack(table, redactor=_fake_redactor))
        assert "| r3999 | v3999 |" in body, "rows must survive as raw pipes"


class TestConvertedSlackDisplayRedaction:
    """The converted mrkdwn must be safe under Slack's display semantics."""

    _HEAD = _SECRET[:4]
    _TAIL = _SECRET[4:]
    _REVEALING_SHAPES = [
        ("bold-conversion", f"{_HEAD}**{_TAIL}*"),
        ("italic", f"{_HEAD}_{_TAIL}_"),
        ("strike-conversion", f"{_HEAD}~~{_TAIL}~~"),
        ("inline-code", f"{_HEAD}`{_TAIL}`"),
        ("native-link", f"{_HEAD[:2]}<u|{_HEAD[2:]}>{_TAIL}"),
    ]
    _CONTEXTS = [
        ("plain", "{}"),
        ("refused-link", "[l](https://x/{}|)"),
    ]

    @staticmethod
    def _credential_redactor(text: str) -> str:
        return redact_credentials(text)[0]

    @staticmethod
    def _narrow_generic_screen(monkeypatch: pytest.MonkeyPatch) -> None:
        """Leave the historical generic readings so Slack defenses stay observable."""
        from kiro_crew.messaging import display_safety, split

        further_readings = (display_safety._plain_reading,)
        monkeypatch.setattr(display_safety, "FURTHER_READINGS", further_readings)
        monkeypatch.setattr(
            split,
            "_RENDERINGS",
            (display_safety.canonicalize_display, *further_readings),
        )

    @pytest.mark.parametrize(
        ("shape_name", "shape"),
        _REVEALING_SHAPES,
        ids=[case[0] for case in _REVEALING_SHAPES],
    )
    @pytest.mark.parametrize(
        ("context_name", "context"),
        _CONTEXTS,
        ids=[case[0] for case in _CONTEXTS],
    )
    def test_a_key_revealed_by_converted_mrkdwn_is_redacted(
        self, shape_name: str, shape: str, context_name: str, context: str
    ) -> None:
        payload = context.format(shape)
        rendered = render_one_for_slack(payload, redactor=self._credential_redactor)
        assert _SECRET not in slack_mrkdwn_reading(rendered.text), (
            shape_name,
            context_name,
            rendered.text,
        )
        assert rendered.redacted is True

    def test_the_reported_input_is_safe_in_the_multipart_pipeline(self) -> None:
        second_secret = _SECOND_SECRET
        payload = (
            f"[l](https://x/{self._HEAD}**{self._TAIL}*"
            f"/{second_secret[0]}``{second_secret[1:]}``|)"
        )
        parts = render_for_slack(payload, redactor=self._credential_redactor)
        assert parts
        joined = "".join(parts)
        for emitted in (*parts, joined):
            shown = slack_mrkdwn_reading(emitted)
            assert _SECRET not in shown
            assert second_secret not in shown
            assert self._credential_redactor(emitted) == emitted
            assert self._credential_redactor(shown) == shown
        single = render_one_for_slack(payload, redactor=self._credential_redactor)
        assert single.redacted is True
        assert _SECRET not in single.text
        assert second_secret not in single.text
        assert _SECRET not in slack_mrkdwn_reading(single.text)
        assert second_secret not in slack_mrkdwn_reading(single.text)

    @pytest.mark.parametrize(
        ("conversion_name", "conversion_shape"),
        [
            ("bold", "{head}**{tail}*"),
            ("underscore", "{head}__{tail}__"),
            ("strike", "{head}~~{tail}~~"),
        ],
    )
    @pytest.mark.parametrize(
        ("display_name", "display_shape"),
        [
            ("inline-code", "{head2}`{tail}`"),
            ("bold", "{head2}*{tail}*"),
            ("italic", "{head2}_{tail}_"),
            ("strike", "{head2}~{tail}~"),
            ("native-link", "{head2_first}<u|{head2_rest}{tail}>"),
        ],
    )
    def test_every_converted_and_displayed_pair_settles(
        self,
        conversion_name: str,
        conversion_shape: str,
        display_name: str,
        display_shape: str,
    ) -> None:
        payload = "[l](https://x/{}/{}|)".format(
            conversion_shape.format(head=self._HEAD, tail=self._TAIL),
            display_shape.format(
                head2=_SECOND_SECRET[:4],
                head2_first=_SECOND_SECRET[0],
                head2_rest=_SECOND_SECRET[1:4],
                tail=self._TAIL,
            ),
        )
        rendered = render_one_for_slack(payload, redactor=self._credential_redactor)
        assert rendered.redacted is True, (conversion_name, display_name)
        assert slack_mrkdwn_reading(rendered.text) == rendered.text, (
            conversion_name,
            display_name,
            rendered.text,
        )
        assert self._credential_redactor(rendered.text) == rendered.text

    @pytest.mark.parametrize(
        "payload",
        [
            "[l](https://x/AKIA**rest*/ASIA`rest`|)",
            "[l](https://x/AKIA__rest__/ASIA_rest_|)",
            "[l](https://x/AKIA~~rest~~/A<u|SIArest>|)",
        ],
    )
    def test_settling_keeps_keyless_conversion_output_byte_identical(self, payload: str) -> None:
        expected = slack_format.to_slack_mrkdwn(payload)
        assert render_one_for_slack(payload, redactor=self._credential_redactor) == (
            expected,
            False,
        )

    def test_the_rejoined_single_message_is_scanned_as_one_display(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            slack_format,
            "_render_blocks",
            lambda *args, **kwargs: ([self._HEAD, self._TAIL], False),
        )
        rendered = render_one_for_slack("ignored", redactor=self._credential_redactor)
        assert _SECRET not in slack_mrkdwn_reading(rendered.text)
        assert rendered.redacted is True

    def test_removing_the_settling_pass_reopens_the_reported_leak(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._narrow_generic_screen(monkeypatch)
        second_secret = _SECOND_SECRET
        # ``.`` between the secrets: ``-`` is in a Slack token's alphabet, so the first
        # redaction would take the second secret's first character with it and the
        # leak this test reopens would be hidden.
        payload = (
            f"[l](https://x/{self._HEAD}**{self._TAIL}*"
            f".{second_secret[0]}``{second_secret[1:]}``|)"
        )
        protected = render_for_slack(payload, redactor=self._credential_redactor)
        assert second_secret not in slack_mrkdwn_reading("".join(protected))

        monkeypatch.setattr(
            slack_format,
            "settled_display_form",
            lambda text, redactor, **kwargs: text,
        )
        unprotected = render_for_slack(payload, redactor=self._credential_redactor)
        assert second_secret in slack_mrkdwn_reading("".join(unprotected))

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            ("AKIA**rest*", "AKIA*rest*"),
            ("[l](https://x/AKIA**rest*|)", "[l](https://x/AKIA*rest*|)"),
            ("AKIA__rest_", "AKIA__rest_"),
            ("[l](https://x/AKIA__rest_|)", "[l](https://x/AKIA__rest_|)"),
            ("AKIA_rest_", "AKIA_rest_"),
            ("[l](https://x/AKIA_rest_|)", "[l](https://x/AKIA_rest_|)"),
            ("AKIA~~rest~~", "AKIA~rest~"),
            ("[l](https://x/AKIA~~rest~~|)", "[l](https://x/AKIA~rest~|)"),
            ("AKIA~rest~", "AKIA~rest~"),
            ("[l](https://x/AKIA~rest~|)", "[l](https://x/AKIA~rest~|)"),
            ("AKIA`rest`", "AKIA`rest`"),
            ("[l](https://x/AKIA`rest`|)", "[l](https://x/AKIA`rest`|)"),
            ("AK<u|IA>rest", "AK<u|IA>rest"),
            ("[l](https://x/AK<u|IA>rest|)", "[l](https://x/AK<u|IA>rest|)"),
        ],
    )
    def test_keyless_markup_stays_byte_identical_to_the_head_output(
        self, payload: str, expected: str
    ) -> None:
        rendered = render_one_for_slack(payload, redactor=self._credential_redactor)
        assert rendered == (expected, False)

    def test_disabling_the_converted_display_scan_reopens_the_reported_leak(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._narrow_generic_screen(monkeypatch)
        payload = f"[l](https://x/{self._HEAD}**{self._TAIL}*|)"
        protected = render_one_for_slack(payload, redactor=self._credential_redactor)
        assert _SECRET not in slack_mrkdwn_reading(protected.text)
        assert protected.redacted is True

        monkeypatch.setattr(slack_format, "_slack_client_display", lambda text: text)
        unprotected = render_one_for_slack(payload, redactor=self._credential_redactor)
        assert _SECRET in slack_mrkdwn_reading(unprotected.text)
        assert unprotected.redacted is False


class TestLiteralOnlyRedactionKeepsTheBlockMarkup:
    """A converted block dirty only as written keeps its links and emphasis.

    ``_convert_tables`` writes ``*<header>:* <cell>``, the ``:`` a named-credential
    pattern needs after a ``SecretAccessKey`` header. Slack's reading scans clean, so
    the markup stays; only a key the Slack reading joins costs the block its markup.
    """

    _SECRET_VALUE = SAMPLE_AWS_SECRET
    _URL = "https://wiki.example.com/bin/view/Runbook"
    _PAYLOAD = (
        "Findings **so far**:\n\n"
        "| Profile | SecretAccessKey |\n"
        "|---|---|\n"
        f"| prod | {_SECRET_VALUE} |\n\n"
        f"See **runbook** at [the wiki]({_URL}) and _ping_ me.\n"
    )

    @staticmethod
    def _credential_redactor(text: str) -> str:
        return redact_credentials(text)[0]

    def _assert_key_gone_and_markup_kept(self, text: str) -> None:
        assert self._SECRET_VALUE not in text
        assert self._SECRET_VALUE not in slack_mrkdwn_reading(text)
        # The structured detectors keep the header label and redact only its value.
        assert "*SecretAccessKey:* [REDACTED: credential]" in text
        assert f"<{self._URL}|the wiki>" in text
        assert "*so far*" in text
        assert "*runbook*" in text
        assert "_ping_" in text

    def test_the_literal_only_match_is_the_block_as_posted(self) -> None:
        expected = self._credential_redactor(slack_format.to_slack_mrkdwn(self._PAYLOAD))
        parts = render_for_slack(self._PAYLOAD, redactor=self._credential_redactor)
        assert parts == [expected]
        self._assert_key_gone_and_markup_kept(parts[0])

    def test_the_rejoined_single_message_keeps_its_markup(self) -> None:
        rendered = render_one_for_slack(self._PAYLOAD, redactor=self._credential_redactor)
        assert rendered.redacted is True
        self._assert_key_gone_and_markup_kept(rendered.text)

    def test_a_key_the_slack_reading_joins_still_costs_the_markup(self) -> None:
        payload = f"{_SECRET[:4]}**{_SECRET[4:]}* and [the wiki]({self._URL})"
        rendered = render_one_for_slack(payload, redactor=self._credential_redactor)
        assert _SECRET not in slack_mrkdwn_reading(rendered.text)
        assert rendered.redacted is True
        assert "<" not in rendered.text

    def test_keyless_table_with_a_link_stays_byte_identical(self) -> None:
        payload = self._PAYLOAD.replace("SecretAccessKey", "Region").replace(
            self._SECRET_VALUE, "eu-west-1"
        )
        assert render_one_for_slack(payload, redactor=self._credential_redactor) == (
            slack_format.to_slack_mrkdwn(payload),
            False,
        )


class TestATableTheRedactorWouldChangeKeepsEveryCellLabelled:
    """The header beside a cell is what a named-credential pattern matches on.

    So only a table clean in that form gets the header-once form.
    """

    _KEY_TABLE = f"| Profile | SecretAccessKey |\n|---|---|\n| prod | {SAMPLE_AWS_SECRET} |"
    _PLAIN_TABLE = "| Region | Zone |\n|---|---|\n| eu-west-1 | a |"

    def test_the_choice_is_made_for_each_table(self) -> None:
        rendered = render_one_for_slack(
            f"{self._KEY_TABLE}\n\nand\n\n{self._PLAIN_TABLE}",
            redactor=lambda text: redact_credentials(text)[0],
        )
        assert rendered.redacted is True
        assert SAMPLE_AWS_SECRET not in rendered.text
        assert rendered.text == (
            "• *Profile:* prod | *SecretAccessKey:* [REDACTED: credential]\n\n"
            "and\n\n"
            "*Region | Zone*\n• *eu-west-1:* a"
        )

    def test_the_redactor_given_to_the_render_is_the_one_asked(self) -> None:
        table = "| Name | Pin |\n|---|---|\n| door | 4321 |"

        def _pin_redactor(text: str) -> str:
            return text.replace("*Pin:* 4321", "*Pin:* [REDACTED]")

        assert render_for_slack(table, redactor=_pin_redactor) == [
            "• *Name:* door | *Pin:* [REDACTED]"
        ]
        assert render_for_slack(table, redactor=lambda text: text) == [
            "*Name | Pin*\n• *door:* 4321"
        ]

    def test_a_caption_sits_above_the_header_line(self) -> None:
        parts = render_for_slack(
            self._PLAIN_TABLE, header="⏰ *Cron: nightly*\n\n", redactor=_fake_redactor
        )
        assert parts == ["⏰ *Cron: nightly*\n\n*Region | Zone*\n• *eu-west-1:* a"]


class TestMarkdownTableParts:
    """A reply with a table goes out as Markdown for a ``markdown`` block, or not at all.

    ``[]`` means the caller posts the text ``render_for_slack`` gives, as before.
    """

    _PLAIN_TABLE = "| Region | Zone |\n|---|---|\n| eu-west-1 | a |"
    _CELLS_TABLE = (
        "| File | Call | Note |\n|---|---|---|\n"
        "| `src/a.py` | `run()` | see [docs](https://example.com/docs) |\n"
        '| `src/b.py` | `stop(now=True)` | **bold** and "quoted" |'
    )
    _KEY_TABLE = f"| Profile | SecretAccessKey |\n|---|---|\n| prod | {SAMPLE_AWS_SECRET} |"

    @staticmethod
    def _credential_redactor(text: str) -> str:
        return redact_credentials(text)[0]

    @pytest.mark.parametrize(
        "reply",
        [
            pytest.param(f"List:\n\n{_PLAIN_TABLE}\n\nDone.", id="one_table"),
            pytest.param(f"{_PLAIN_TABLE}\n\nand\n\n{_CELLS_TABLE}", id="two_tables"),
            pytest.param(f"Files:\n\n{_CELLS_TABLE}", id="code_link_and_bold_cells"),
            pytest.param(f"Run:\n\n```\necho hi | cat\n```\n\n{_PLAIN_TABLE}", id="after_a_fence"),
        ],
    )
    def test_a_reply_with_a_table_is_one_part_as_written(self, reply: str) -> None:
        assert slack_format.markdown_table_parts(reply, redactor=_fake_redactor) == [reply]

    @pytest.mark.parametrize(
        "reply",
        [
            pytest.param("Just a line.\n\n- one\n- two", id="no_table"),
            pytest.param("Legend:\n| a | b |\nend", id="lone_pipe_line"),
            pytest.param(f"```\n{_PLAIN_TABLE}\n```", id="table_inside_a_fence"),
            pytest.param("", id="blank"),
        ],
    )
    def test_a_reply_without_a_table_yields_no_parts(self, reply: str) -> None:
        assert slack_format.markdown_table_parts(reply, redactor=_fake_redactor) == []

    def test_a_secret_named_column_keeps_the_labelled_text(self) -> None:
        # Raw, the value has no column name beside it and the redactor passes it.
        assert SAMPLE_AWS_SECRET in self._credential_redactor(self._KEY_TABLE)
        for reply in (self._KEY_TABLE, f"{self._KEY_TABLE}\n\nand\n\n{self._PLAIN_TABLE}"):
            assert (
                slack_format.markdown_table_parts(reply, redactor=self._credential_redactor) == []
            )
            posted = "\n".join(render_for_slack(reply, redactor=self._credential_redactor))
            assert SAMPLE_AWS_SECRET not in posted
            assert "*SecretAccessKey:* [REDACTED: credential]" in posted

    @pytest.mark.parametrize(
        ("table", "secret"),
        [
            pytest.param(
                "| Setting | Value |\n|---|---|\n| SecretAccessKey | {} |",
                SAMPLE_AWS_SECRET,
                id="first_cell_names_the_secret",
            ),
            pytest.param(
                "| Setting | Value |\n|---|---|\n| SessionToken | {} |",
                session_token(),
                id="first_cell_names_a_session_token",
            ),
            pytest.param(
                "| Setting | Value | Note |\n|---|---|---|\n| SecretAccessKey | {} | rotate |",
                SAMPLE_AWS_SECRET,
                id="first_cell_names_the_secret_in_three_columns",
            ),
            pytest.param(
                "|  |  |\n|---|---|\n| SecretAccessKey | {} |",
                SAMPLE_AWS_SECRET,
                id="first_cell_names_the_secret_under_an_empty_header",
            ),
            pytest.param(
                "| Profile | SecretAccessKey | Region |\n|---|---|---|\n| prod | {} | eu |",
                SAMPLE_AWS_SECRET,
                id="middle_column_names_the_secret",
            ),
        ],
    )
    def test_a_table_the_text_form_redacts_yields_no_parts(self, table: str, secret: str) -> None:
        # The bullet text writes a name beside the value, as the header's label or
        # as the row's leading cell; raw, the table has neither.
        table = table.format(secret)
        assert secret in self._credential_redactor(table)
        for reply in (
            table,
            f"{table}\n\nand\n\n{self._PLAIN_TABLE}",
            f"{self._PLAIN_TABLE}\n\nand\n\n{table}",
        ):
            parts = slack_format.markdown_table_parts(reply, redactor=self._credential_redactor)
            assert parts == []
            posted = "\n".join(render_for_slack(reply, redactor=self._credential_redactor))
            assert secret not in posted
            assert "[REDACTED: credential]" in posted

    def test_the_cut_is_graded_by_the_redactor_given(self, monkeypatch) -> None:
        asked: list[str] = []

        def _spy(text: str) -> str:
            asked.append(text)
            return text

        def _cut(text: str, capabilities: object, *, redactor) -> list[str]:
            asked.clear()
            redactor("a seam")
            return [text]

        monkeypatch.setattr(slack_format, "chunk_for_transport", _cut)
        assert slack_format.markdown_table_parts(self._PLAIN_TABLE, redactor=_spy)
        assert asked[0] == "a seam"

    def test_a_cut_the_redactor_changes_yields_no_parts(self, monkeypatch) -> None:
        def _cut(text: str, capabilities: object, *, redactor) -> list[str]:
            redactor(_SECRET)
            return [text]

        monkeypatch.setattr(slack_format, "chunk_for_transport", _cut)
        assert slack_format.markdown_table_parts(self._PLAIN_TABLE, redactor=_fake_redactor) == []

    def test_a_value_only_a_text_cut_exposes_to_the_redactor_yields_no_parts(self) -> None:
        # The text render settles each post as cut. Here its cut starts a post
        # with the assignment, where a line-anchored rule matches it.
        def _line_start_redactor(text: str) -> str:
            return re.sub(r"(?m)^password: \S+", "password: [REDACTED]", text)

        reply = ("x " * 1942) + f"password: H7p9Q2\n\n{self._PLAIN_TABLE}"
        assert _line_start_redactor(reply) == reply
        posted = "\n".join(render_for_slack(reply, redactor=_line_start_redactor))
        assert "H7p9Q2" not in posted
        assert slack_format.markdown_table_parts(reply, redactor=_line_start_redactor) == []

    def test_the_redactor_given_is_the_one_asked(self) -> None:
        table = "| Name | Pin |\n|---|---|\n| door | 4321 |"

        def _pin_redactor(text: str) -> str:
            return text.replace("*Pin:* 4321", "*Pin:* [REDACTED]")

        assert slack_format.markdown_table_parts(table, redactor=_pin_redactor) == []
        assert slack_format.markdown_table_parts(table, redactor=lambda text: text) == [table]

    @pytest.mark.parametrize(
        "written",
        [
            pytest.param(_SECRET[:4] + "\x1b[0m" + _SECRET[4:], id="ansi_split"),
            pytest.param(f"{_SECRET[:4]}**{_SECRET[4:]}**", id="emphasis_split"),
            pytest.param(_SECRET, id="plain"),
        ],
    )
    def test_a_key_beside_the_table_yields_no_parts(self, written: str) -> None:
        reply = f"key is {written}\n\n{self._PLAIN_TABLE}"
        assert slack_format.markdown_table_parts(reply, redactor=self._credential_redactor) == []
        posted = "\n".join(render_for_slack(reply, redactor=self._credential_redactor))
        assert _SECRET not in posted.replace("*", "")

    def test_ansi_escapes_are_stripped_from_the_parts(self) -> None:
        reply = f"\x1b[1mList\x1b[0m\n\n{self._PLAIN_TABLE}"
        assert slack_format.markdown_table_parts(reply, redactor=_fake_redactor) == [
            f"List\n\n{self._PLAIN_TABLE}"
        ]

    def test_a_long_reply_is_cut_into_posts_with_the_table_whole(self) -> None:
        prose = "\n\n".join(f"Paragraph {i}. " + "word " * 120 for i in range(34))
        parts = slack_format.markdown_table_parts(
            f"{prose}\n\n{self._CELLS_TABLE}\n\nEnd.", redactor=_fake_redactor
        )
        assert len(parts) > 1
        assert all(len(part) <= SLACK_MSG_LIMIT for part in parts)
        assert [self._CELLS_TABLE in part for part in parts].count(True) == 1

    @pytest.mark.parametrize(
        "rows",
        [
            pytest.param("\n".join(f"| row {i} | {'cell ' * 12}|" for i in range(80)), id="rows"),
            pytest.param("| row | " + "word " * 1000 + "|", id="inside_one_row"),
        ],
    )
    def test_a_table_cut_across_two_posts_yields_no_parts(self, rows: str) -> None:
        reply = f"| Name | Note |\n|---|---|\n{rows}"
        assert len(reply) > SLACK_MSG_LIMIT
        assert slack_format.markdown_table_parts(reply, redactor=_fake_redactor) == []

    def test_a_cut_inside_a_code_block_keeps_the_table_parts(self) -> None:
        code = "```\n" + "\n".join(f"line {i} | " + "x" * 60 for i in range(80)) + "\n```"
        parts = slack_format.markdown_table_parts(
            f"{code}\n\n{self._PLAIN_TABLE}", redactor=_fake_redactor
        )
        assert len(parts) > 1
        assert self._PLAIN_TABLE in parts[-1]


class TestHeaderCaptionsAreRedactedAtTheSeam:
    """A caption skips conversion, so it needs its own redaction pass.

    Captions like ``⏰ *Cron: <name>*`` are already mrkdwn and skip ``to_slack_mrkdwn``,
    yet carry LLM-authored data (a cron's name comes from ``cron_add``).
    """

    def test_a_credential_in_the_caption_is_redacted(self) -> None:
        parts = render_for_slack(
            "body", header=f"⏰ *Cron: {_SECRET}*\n\n", redactor=_fake_redactor
        )
        assert _SECRET not in "".join(parts)
        assert "[REDACTED]" in parts[0]

    def test_the_caption_is_not_converted(self) -> None:
        """Conversion would re-interpret the caption's own *bold*."""
        parts = render_for_slack("body", header="⏰ *Cron: nightly*\n\n", redactor=_fake_redactor)
        assert parts[0].startswith("⏰ *Cron: nightly*")

    def test_the_caption_lands_on_the_first_part_only(self) -> None:
        parts = render_for_slack(
            "z" * (SLACK_MSG_LIMIT * 3), header="CAP\n\n", redactor=_fake_redactor
        )
        assert len(parts) > 1
        assert parts[0].startswith("CAP")
        assert not any(p.startswith("CAP") for p in parts[1:])

    def test_the_caption_is_charged_against_the_limit(self) -> None:
        """Attaching it after splitting is what overflowed the limit before."""
        header = "H" * 200 + "\n\n"
        parts = render_for_slack(
            "z" * (SLACK_MSG_LIMIT * 3),
            limit=SLACK_MSG_LIMIT,
            header=header,
            redactor=_fake_redactor,
        )
        assert all(
            len(p) <= SLACK_MSG_LIMIT for p in parts
        ), "a caption pushed a part past the limit"

    def test_an_empty_body_still_yields_the_caption(self) -> None:
        """The cron path attaches an ack button to the first part."""
        assert render_for_slack("", header="CAP", redactor=_fake_redactor) == ["CAP"]

    def test_no_caption_still_yields_nothing_for_empty_text(self) -> None:
        assert render_for_slack("", redactor=_fake_redactor) == []


class TestFencedCodeSurvivesThePreSplit:
    """A ``` block longer than the pre-split window must not be rewritten.

    Fence state is per-conversion-call, so a block opening mid-fence would be read as
    prose and ``_convert_inline`` would turn `**x**` in the code into Slack bold. No cut
    point avoids it, since a fence can outgrow any block size.
    """

    def _long_fence(self) -> str:
        """A fenced block that is guaranteed to straddle the pre-split."""
        marker = "**not_bold_in_code**"
        filler = "\n".join(f"line {i} {marker}" for i in range(1_200))
        assert len(filler) > SLACK_MAX_TEXT // 2, "the fence must straddle a block boundary"
        return f"```python\n{filler}\n```"

    def test_code_inside_a_straddling_fence_is_not_converted(self) -> None:
        out = render_one_for_slack(
            self._long_fence(), keep_tables=True, redactor=_fake_redactor
        ).text
        assert "truncated" not in out, "this fixture must fit in one message"
        assert "**not_bold_in_code**" in out, "inline conversion rewrote fenced code"
        assert "*not_bold_in_code*" not in out.replace("**not_bold_in_code**", "")

    def test_the_multipart_form_carries_fence_state_too(self) -> None:
        """Counted, not merely present.

        The FIRST block opens the fence itself, so it converts correctly with or
        without the carry -- an `in body` assertion is satisfied by block 1 alone
        and passes against the bug. Counting every line proves the LATER blocks
        were also treated as code.
        """
        body = "".join(render_for_slack(self._long_fence(), redactor=_fake_redactor))
        assert (
            body.count("**not_bold_in_code**") == 1_200
        ), "later blocks lost fence state and had their code rewritten"

    def test_the_fence_tracker_agrees_with_the_converter(self) -> None:
        assert ends_inside_code_fence("```py\nx = 1") is True
        assert ends_inside_code_fence("```py\nx = 1\n```") is False
        assert ends_inside_code_fence("plain text") is False
        # Carries a start state in, so blocks can be chained.
        assert ends_inside_code_fence("still in code", start=True) is True
        assert ends_inside_code_fence("```", start=True) is False


class TestRenderOneForSlackOrdering:
    """render_one_for_slack: the collapsed form used by the streaming sinks."""

    def test_ansi_split_credential_is_not_reassembled(self) -> None:
        obfuscated = _SECRET[:4] + "\x1b[0m" + _SECRET[4:]
        out = render_one_for_slack(f"key is {obfuscated}", redactor=_fake_redactor).text
        assert _SECRET not in out
        assert "[REDACTED]" in out

    def test_credential_at_the_conversion_ceiling_is_not_halved(self) -> None:
        filler = "x" * (SLACK_MAX_TEXT - 10)
        out = render_one_for_slack(filler + _SECRET, redactor=_fake_redactor).text
        assert _SECRET not in out
        assert _SECRET[:8] not in out

    def test_it_reports_that_redaction_fired(self) -> None:
        """The streaming caller REPLACES an already-posted message on this flag.

        The per-chunk stream redactor does not strip ANSI, and the post-render scan sees
        already-cleaned text, so this flag is the only signal to replace the stream.
        """
        obfuscated = _SECRET[:4] + "\x1b[0m" + _SECRET[4:]
        assert render_one_for_slack(f"key {obfuscated}", redactor=_fake_redactor).redacted

    @pytest.mark.parametrize(
        "text",
        [
            # Otherwise the flag would fire every turn and the overwrite is pointless.
            pytest.param(
                "just an ordinary answer", id="test_it_reports_no_redaction_for_clean_text"
            ),
            # Normalisation is not a disclosure that was caught.
            pytest.param(
                "plain \x1b[0m text", id="test_stripping_ansi_alone_is_not_reported_as_redaction"
            ),
        ],
    )
    def test_no_redaction_reported(self, text: str) -> None:
        assert not render_one_for_slack(text, redactor=_fake_redactor).redacted

    def test_overflow_is_announced_not_silently_dropped(self) -> None:
        out = render_one_for_slack("y" * (SLACK_MAX_TEXT * 2), redactor=_fake_redactor).text
        assert len(out) <= SLACK_MAX_TEXT
        assert "truncated" in out, "a single-message sink must SAY it lost the tail"

    def test_keep_tables_can_be_forced_by_the_caller(self) -> None:
        """The streaming sink renders tables itself, so it forces raw pipes."""
        table = "| a | b |\n| - | - |\n| 1 | 2 |"
        assert (
            "| a | b |"
            in render_one_for_slack(table, keep_tables=True, redactor=_fake_redactor).text
        )
        assert (
            "• *1:* 2"
            in render_one_for_slack(table, keep_tables=False, redactor=_fake_redactor).text
        )

    def test_keep_tables_can_only_add_rawness_never_remove_it(self) -> None:
        """An explicit False must NOT defeat the straddle guard.

        The caller passes ``keep_tables=actually_streamed``, False when start_stream
        returned None. A block starting on a table DATA row would make _convert_tables
        adopt it as headers, and _flush_table drops it when no rows follow.
        """
        rows = "\n".join(f"| r{i} | v{i} |" for i in range(1_500))
        table = f"| a | b |\n| - | - |\n{rows}"
        # Sized deliberately between the two ceilings: past the pre-split
        # boundary (so more than one block is converted) but under the
        # single-message limit (so nothing is lost to truncation instead, which
        # would make the assertion below prove the wrong thing).
        assert SLACK_MAX_TEXT // 2 < len(table) < SLACK_MAX_TEXT
        out = render_one_for_slack(table, keep_tables=False, redactor=_fake_redactor).text
        assert "truncated" not in out, "the fixture outgrew the single-message limit"
        assert "| r1499 | v1499 |" in out, "an explicit False lost table rows to the split"
        assert "*a:*" not in out, "tables were converted across a split boundary"

    def test_a_long_unbroken_line_gains_no_invented_newline(self) -> None:
        """The internal pre-split must be invisible in the result.

        A response with no newline in it at all still exceeds the pre-split
        window, so it is cut mid-line. Rejoining those blocks with "\\n" would
        insert a line break the model never wrote -- corrupting the text at
        character 19,484 of a 19,501-character response.
        """
        text = "z" * (SLACK_MAX_TEXT // 2 + 1)
        assert "\n" not in text
        out = render_one_for_slack(text, redactor=_fake_redactor).text
        assert "truncated" not in out, "this fixture must fit in one message"
        assert "\n" not in out, "the pre-split invented a newline"
        assert out == text, "the pre-split was not lossless"

    def test_newlines_at_a_block_boundary_survive_exactly(self) -> None:
        """The converse: a boundary newline must not be swallowed either.

        split_message lstrips newlines at its cut, so joining ITS blocks with ""
        would silently delete one. The internal splitter keeps the newline on the
        left block instead, so both directions hold.
        """
        line = "a" * 100
        text = "\n".join([line] * (SLACK_MAX_TEXT // 2 // 101 + 60))
        assert len(text) > SLACK_MAX_TEXT // 2, "must pre-split"
        out = render_one_for_slack(text, keep_tables=True, redactor=_fake_redactor).text
        assert "truncated" not in out, "this fixture must fit in one message"
        assert out.count("\n") == text.count("\n"), "a boundary newline was lost or added"

    def test_internal_split_markers_do_not_reach_the_message(self) -> None:
        """The pre-split is internal; its CONTINUATION must not survive the join.

        Blocks are joined back into ONE message here, so a leftover marker renders
        a visible "(continued…)" where nothing was continued.
        """
        text = "y" * (SLACK_MAX_TEXT // 2 + 5_000)
        out = render_one_for_slack(text, redactor=_fake_redactor).text
        assert CONTINUATION.strip() not in out
        assert "continued" not in out

    def test_a_response_just_under_the_limit_keeps_its_tail(self) -> None:
        """Marker padding must not tip a fits-exactly response into truncation.

        The pre-split adds a CONTINUATION per block. Joined, that padding pushes a
        38,990-char response past 39,000, and the tail is then replaced by the
        truncation notice -- losing valid content to an internal bookkeeping
        artefact rather than to the real size limit.
        """
        marker = "TAILMARKER"
        text = ("z" * (SLACK_MAX_TEXT - 10 - len(marker))) + marker
        assert len(text) < SLACK_MAX_TEXT
        assert len(text) > SLACK_MAX_TEXT // 2, "must pre-split for this to mean anything"
        out = render_one_for_slack(text, redactor=_fake_redactor).text
        assert "truncated" not in out, "a response that fits was truncated anyway"
        assert marker in out, "the tail was lost"

    def test_blank_input_yields_empty_string(self) -> None:
        assert render_one_for_slack("", redactor=_fake_redactor).text == ""
        assert render_one_for_slack("  \n ", redactor=_fake_redactor).text == ""


class TestOptionsChoicesAreRedacted:
    """OPTIONS choice labels are Slack egress too, and Block Kit covers nobody.

    The tag is extracted from RAW text on purpose -- conversion self-truncates at
    39,000 characters and would eat the tag -- so the choices arrive unscanned and
    must be redacted at the sink that renders them.
    """

    def test_checkbox_labels_and_values_are_redacted(self) -> None:
        blocks = build_options_blocks([f"Retry with {_SECRET}", "Abort"], redactor=_fake_redactor)
        payload = json.dumps(blocks)
        assert _SECRET not in payload
        assert "[REDACTED]" in payload

    def test_the_button_value_is_redacted_before_it_is_sliced(self) -> None:
        """The value is echoed back into the session on click.

        ``value`` is ``choice[:OPTIONS_VALUE_LIMIT]``. Slicing first can cut a
        credential into a prefix the regex does not match, so redaction has to
        precede the slice -- the same ordering hazard as the conversion ceiling.
        """
        from kiro_crew.slack.format import OPTIONS_VALUE_LIMIT

        pad = "p" * (OPTIONS_VALUE_LIMIT - 10)
        blocks = build_options_blocks([pad + _SECRET], redactor=_fake_redactor)
        value = blocks[0]["elements"][0]["value"]
        assert _SECRET[:8] not in value, "a credential fragment survived into the value"

    def test_an_ansi_split_credential_in_a_choice_is_redacted(self) -> None:
        obfuscated = _SECRET[:4] + "\x1b[0m" + _SECRET[4:]
        payload = json.dumps(build_options_blocks([obfuscated], redactor=_fake_redactor))
        assert _SECRET not in payload

    def test_the_selected_view_is_redacted_too(self) -> None:
        payload = json.dumps(
            build_options_selected_blocks(
                [f"Retry with {_SECRET}", "Abort"], [0], redactor=_fake_redactor
            )
        )
        assert _SECRET not in payload

    def test_ordinary_choices_are_unchanged(self) -> None:
        """Redaction must be identity for text that holds no secret."""
        blocks = build_options_blocks(["Merge it now", "Show me the diff"])
        labels = [
            el["text"]["text"]
            for el in blocks[0]["elements"]
            if el["action_id"].startswith(slack_format.OPTIONS_ACTION_PREFIX)
        ]
        assert labels == ["Merge it now", "Show me the diff"]


def test_default_redactor_is_the_platform_shim() -> None:
    """Left to itself, the pipeline must use the fail-closed context redactor.

    An injectable redactor is only safe if the DEFAULT is the canonical one --
    otherwise a caller that omits it silently gets no redaction at all.
    """
    import kiro_crew.slack.format as fmt

    src = pathlib.Path(fmt.__file__).read_text(encoding="utf-8")
    assert (
        src.count("redact_via_context") >= 2
    ), "both render helpers must default to redact_via_context"


@pytest.mark.parametrize("limit", [1, 5, len(CONTINUATION), len(CONTINUATION) + 1])
def test_pathological_limits_terminate(limit: int) -> None:
    """A limit at or below the continuation marker must not spin forever."""
    parts = render_for_slack("a\nb\nc\n" * 50, limit=limit, redactor=_fake_redactor)
    assert parts


_LONG_CODE = (
    "Here is the log:\n```\n"
    + "".join(f"line {i:04d} = compute(value_{i})\n" for i in range(250))
    + "```\nDone."
)


def test_a_cut_inside_a_code_block_closes_it_and_reopens_it_in_the_next_post() -> None:
    """Each post shows the code as code: no post leaves a block open or starts mid-block."""
    parts = slack_format.split_message(_LONG_CODE, limit=SLACK_MSG_LIMIT)
    assert len(parts) == 2
    assert all(len(part) <= SLACK_MSG_LIMIT for part in parts)
    assert parts[0].endswith("\n```" + CONTINUATION)
    assert parts[1].startswith("```\nline 0")
    assert [part.count("```") for part in parts] == [2, 2]
    rendered = render_for_slack(_LONG_CODE, redactor=_fake_redactor)
    assert [part.count("```") for part in rendered] == [2, 2]


def test_a_cut_after_a_closed_code_block_adds_no_fence() -> None:
    text = "```\nshort\n```\n" + "prose line\n" * 600
    parts = slack_format.split_message(text, limit=SLACK_MSG_LIMIT)
    assert parts[0].count("```") == 2
    assert all("```" not in part for part in parts[1:])


_LINKED_PARAGRAPH = " ".join(
    f"See <https://example.com/docs/design/section-{i}|the design doc> for item {i}."
    for i in range(80)
)


def test_a_long_line_is_never_cut_inside_a_slack_link() -> None:
    """Each post holds whole ``<url|label>`` tokens, so every link stays a link."""
    parts = slack_format.split_message(_LINKED_PARAGRAPH, limit=SLACK_MSG_LIMIT)
    assert len(parts) > 1
    assert all(len(part) <= SLACK_MSG_LIMIT for part in parts)
    for part in parts:
        body = part.removesuffix(CONTINUATION)
        assert body.count("<") == body.count(">"), body[-60:]
    assert all(not part.startswith(("|", "sign/", "section-")) for part in parts[1:])


def test_a_token_longer_than_a_post_is_cut_at_the_limit_with_no_stub_post() -> None:
    text = "see <https://" + "a" * 8000 + "|x> end"
    parts = slack_format.split_message(text, limit=SLACK_MSG_LIMIT)
    assert len(parts[0]) == SLACK_MSG_LIMIT


@pytest.mark.parametrize(
    "unit",
    [
        "\U0001f1fa\U0001f1f8",
        "\U0001f468\u200d\U0001f469\u200d\U0001f467",
        "e\u0301",
        "1\ufe0f\u20e3",
    ],
    ids=["flag", "zwj", "combining", "keycap"],
)
@pytest.mark.parametrize("lead", range(3870, 3880))
def test_a_hard_cut_never_splits_a_visible_character(unit: str, lead: int) -> None:
    text = "x" * lead + unit * 60
    parts = slack_format.split_message(text, limit=SLACK_MSG_LIMIT)
    bodies = [part.removesuffix(CONTINUATION) for part in parts]
    assert "".join(bodies) == text
    offset = 0
    for body in bodies[:-1]:
        offset += len(body)
        assert offset <= lead or (offset - lead) % len(unit) == 0, f"cut at {offset}"


@pytest.mark.parametrize(
    "run",
    ["a" + "\u0301" * 10000, "\U0001f468\u200d" * 3000],
    ids=["combining-run", "zwj-run"],
)
def test_a_line_of_joining_marks_longer_than_a_post_is_cut_at_the_limit(run: str) -> None:
    """With no boundary in reach the cut falls at the limit, never one mark per post."""
    parts = slack_format.split_message(run, limit=SLACK_MSG_LIMIT)
    assert len(parts) <= len(run) // (SLACK_MSG_LIMIT - len(CONTINUATION)) + 1
    assert "".join(part.removesuffix(CONTINUATION) for part in parts) == run


@pytest.mark.parametrize("width", range(3860, 3900, 3))
def test_a_link_line_after_a_reopened_block_never_leaves_a_bare_opener_post(
    width: int,
) -> None:
    """A link line too long for one post right after a reopened opener is cut and sealed."""
    text = (
        "```\n"
        + "".join(f"short line {i:03d}\n" for i in range(130))
        + "<https://example.com/"
        + "a" * (width - 40)
        + "|label>"
        + "\n```\nafter the block\n"
        + "prose line\n" * 400
    )
    parts = slack_format.split_message(text, limit=SLACK_MSG_LIMIT)
    assert all(len(part) <= SLACK_MSG_LIMIT for part in parts)
    assert all(part.count("```") % 2 == 0 for part in parts)
    assert all(part.removesuffix(CONTINUATION).strip() != "```" for part in parts)


@pytest.mark.parametrize("width", range(3860, 3900, 3))
def test_a_line_too_long_for_one_post_after_its_reopened_block_is_cut_inside_it(
    width: int,
) -> None:
    """No post is a bare reopened opener; every post but the last has its block shut."""
    text = (
        "```json\n"
        + "".join(f"short line {i:03d}\n" for i in range(130))
        + "x" * width
        + "\n```\nafter the block\n"
        + "prose line\n" * 400
    )
    parts = slack_format.split_message(text, limit=SLACK_MSG_LIMIT)
    assert all(len(part) <= SLACK_MSG_LIMIT for part in parts)
    assert all(part.count("```") % 2 == 0 for part in parts)
    assert all(part.strip() not in {"```json" + CONTINUATION.strip(), "```json"} for part in parts)


class TestEmphasisDelimiterRedaction:
    """Emphasis delimiters must not smuggle a credential past redaction.

    Same shape as the ANSI vector this module exists for: a transformation applied
    AFTER the scan reassembles what the scanner saw as broken. Here the
    transformation is Slack's own renderer, which consumes ``*`` / ``_`` / ``~`` /
    backticks and shows the reader the joined text.
    """

    KEY = _SECRET

    def _reader_sees(self, wire: str) -> str:
        """Approximate what Slack DISPLAYS: links show their label, delimiters go."""
        out = re.sub(r"\[([^\]\n]*)\]\([^)\n]*\)", r"\1", wire)
        out = re.sub(r"<(?:[^>|\n]*)\|([^>\n]*)>", r"\1", out)
        for delim in ("**", "*", "__", "_", "~~", "~", "`"):
            out = out.replace(delim, "")
        return out

    @pytest.mark.parametrize(
        "payload",
        [
            f"{_SECRET[:4]}**{_SECRET[4:]}**",
            f"{_SECRET[:8]}**{_SECRET[8:12]}**{_SECRET[12:]}",
            f"{_SECRET[:8]}_{_SECRET[8:12]}_{_SECRET[12:]}",
            f"{_SECRET[:8]}~~{_SECRET[8:12]}~~{_SECRET[12:]}",
            f"{_SECRET[:8]}`{_SECRET[8:12]}`{_SECRET[12:]}",
        ],
        ids=["bold-head", "bold-middle", "italic", "strike", "inline-code"],
    )
    def test_delimiter_split_key_never_reaches_a_reader(self, payload):
        rendered = render_one_for_slack(f"credential: {payload}")
        assert self.KEY not in self._reader_sees(rendered.text)
        # The flag is load-bearing: the streaming path uses it to overwrite text it
        # already published, so a silent redaction would leave the key on screen.
        assert rendered.redacted is True

    def test_plain_key_still_redacted(self):
        """Control -- keeps the suite honest if the redactor stops firing at all."""
        rendered = render_one_for_slack(f"credential: {self.KEY}")
        assert self.KEY not in rendered.text
        assert rendered.redacted is True

    def test_ordinary_emphasis_survives_when_nothing_is_secret(self):
        """The downgrade is one-directional: no credential, no formatting loss."""
        rendered = render_one_for_slack("this is **bold** and _italic_ text")
        assert "*bold*" in rendered.text
        assert "_italic_" in rendered.text
        assert rendered.redacted is False

    def test_header_is_canonicalised_too(self):
        """A caption is redacted but NOT converted, so it needs the same guard."""
        parts = render_for_slack("body", header=f"key {_SECRET[:4]}**{_SECRET[4:]}** ")
        assert self.KEY not in self._reader_sees("".join(parts))

    @pytest.mark.parametrize(
        "payload",
        [
            f"[{_SECRET[:4]}](https://example.com){_SECRET[4:]}",
            f"{_SECRET[:8]}[{_SECRET[8:12]}](https://example.com){_SECRET[12:]}",
            f"<https://example.com|{_SECRET[:4]}>{_SECRET[4:]}",
            # A balanced pair in the url: Slack links the whole destination, so
            # the screen has to collapse the same link or the halves join unseen.
            f"[{_SECRET[:4]}](https://example.com/a_(b)){_SECRET[4:]}",
        ],
        ids=["md-link-head", "md-link-middle", "native-link-head", "md-link-balanced-url"],
    )
    def test_link_markup_cannot_smuggle_a_key(self, payload):
        """A link DISPLAYS only its label, so the url is an invisible splitter."""
        rendered = render_one_for_slack(f"credential: {payload}")
        assert self.KEY not in self._reader_sees(rendered.text)
        assert rendered.redacted is True

    def test_ordinary_link_survives(self):
        """Links are only collapsed for the SCAN -- real links must still work."""
        rendered = render_one_for_slack("see [docs](https://example.com) please")
        # Exact form, not a substring check: asserting a host appears *somewhere*
        # would also pass if the url had been mangled into the wrong position.
        assert rendered.text == "see <https://example.com|docs> please"
        assert rendered.redacted is False

    def test_ordinary_parenthesised_link_survives(self):
        """Collapsing a balanced-pair link for the scan must not disturb its render."""
        url = "https://en.wikipedia.org/wiki/Python_(programming_language)"
        rendered = render_one_for_slack(f"see [Python]({url}) please")
        assert rendered.text == f"see <{url}|Python> please"
        assert rendered.redacted is False

    @pytest.mark.parametrize(
        "choice",
        [
            f"use {_SECRET[:8]}`{_SECRET[8:12]}`{_SECRET[12:]}",
            f"use {_SECRET[:4]}**{_SECRET[4:]}**",
            f"use [{_SECRET[:4]}](https://example.com){_SECRET[4:]}",
        ],
        ids=["inline-code", "bold", "md-link"],
    )
    def test_options_choices_get_the_display_guard(self, choice):
        """A selected choice is echoed back as mrkdwn, so it has the same vector."""
        blocks = json.dumps(build_options_blocks([choice]))
        assert self.KEY not in self._reader_sees(blocks)

    @pytest.mark.parametrize(
        "pattern_name, required",
        [
            # Each negated class must exclude the delimiters that bound it: the
            # Markdown label and both nested-opener labels sit in [...], while the
            # URL character, escapee and balanced-group character sit in (...).
            (
                "_MD_LINK",
                [
                    ("\\[", "\\]"),
                    ("(", ")"),
                    ("\\[", "\\]"),
                    ("(", ")"),
                    ("(", ")"),
                    ("\\[", "\\]"),
                    ("(", ")"),
                ],
            ),
            ("_SLACK_LINK", [("<", ">"), ("<", ">")]),
        ],
    )
    def test_link_patterns_exclude_their_own_delimiters(self, pattern_name, required):
        """Structural guard against re-introducing polynomial backtracking.

        Asserted on the pattern source, since a timing test flakes on a loaded runner.
        A negated class that admits its own delimiter makes ``[[[[[[...`` quadratic
        (CodeQL ``py/polynomial-redos``). The patterns live in ``messaging.display_safety``.
        """
        from kiro_crew.messaging import display_safety as fmt

        classes = re.findall(r"\[\^((?:\\.|[^\]\\])*)\]", getattr(fmt, pattern_name).pattern)
        assert len(classes) == len(required), (
            f"{pattern_name} has {len(classes)} negated classes, expected "
            f"{len(required)} -- update this test alongside the pattern"
        )
        for cls, delims in zip(classes, required):
            for delim in delims:
                assert delim in cls, (
                    f"{pattern_name} negated class [^{cls}] admits {delim!r}, "
                    f"which reintroduces polynomial backtracking"
                )
