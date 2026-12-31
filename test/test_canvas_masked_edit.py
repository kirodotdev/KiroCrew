"""A canvas owner can edit a canvas whose detail read masks some of its text.

The detail read masks every credential value (``_serialize``), so the editor holds
placeholders where the store holds the values and its autosave sends the whole
document back. ``restore_masked_values`` puts each value back under the placeholder
the save still carries, and refuses a save whose result would show a value the
read masks. Readers keep getting the masked copy whoever they are.
"""

from __future__ import annotations

import json
import re

import artifacts_handlers_helpers
import pytest
from artifacts_handlers_helpers import (  # noqa: F401 -- fixtures are requested by name
    _json_body,
    isolated_store_fixture,
    patch_restricted_fixture,
)
from redaction_structured_cases import github_classic

from kiro_crew.artifact_store.model import ArtifactValidationError
from kiro_crew.dashboard.artifact_masked_merge import MaskedMergeError
from kiro_crew.dashboard.artifact_masked_merge import restore_masked_values as _restore
from kiro_crew.dashboard.handlers import artifacts as art_handlers
from kiro_crew.dashboard.handlers.artifacts import api_artifact_detail, api_artifact_update
from kiro_crew.dashboard.handlers.artifacts_parts import route_plumbing
from kiro_crew.dashboard.handlers.artifacts_parts.record_serialization import _redact_text


def _request(*, app: str = "", **kwargs):
    """The shared request mock, as the owner's dashboard call (an empty ``app`` claim) unless *app* names a token."""
    req = artifacts_handlers_helpers._request(**kwargs)
    req.get = lambda key, default=None: app if key == "app" else default
    return req


@pytest.fixture(autouse=True)
def _owner_admitted(_floor_monkeypatch):
    """Both owner gates are not under test: admit the call, so only the ``app`` claim differs."""

    async def admit(_request, _operation):
        return None

    _floor_monkeypatch.setattr(route_plumbing, "require_owner_dashboard_request", admit)
    # Several artifact owners bind the read gate, so it is patched through the facade.
    _floor_monkeypatch.setattr(art_handlers, "require_owner_for_dashboard_caller", admit)


def restore_masked_values(stored: str, incoming: str) -> str:
    return _restore(stored, incoming, _redact_text)


TAG = "[REDACTED: credential]"
ONE = github_classic(seed=36836)
TWO = github_classic(seed=36837)
THREE = github_classic(seed=36838)


def _node(node_id: str, text: str, x: int = 0) -> dict:
    return {
        "id": node_id,
        "type": "text",
        "x": x,
        "y": 0,
        "width": 200,
        "height": 120,
        "text": text,
    }


def _doc(*nodes: dict) -> str:
    return json.dumps({"kirocanvas": 1, "nodes": list(nodes), "edges": []}, indent=1)


def _texts(raw: str) -> dict[str, str]:
    return {n["id"]: n["text"] for n in json.loads(raw)["nodes"]}


def _edit(masked: str, **texts: str | None) -> str:
    """The page's save: *masked* with each named node's text replaced (None deletes it)."""
    doc = json.loads(masked)
    nodes = []
    for n in doc["nodes"]:
        if n["id"] in texts:
            if texts[n["id"]] is None:
                continue
            n = {**n, "text": texts[n["id"]]}
        nodes.append(n)
    known = {n["id"] for n in doc["nodes"]}
    nodes += [_node(i, t, 400) for i, t in texts.items() if i not in known and t is not None]
    return json.dumps({**doc, "nodes": nodes}, indent=1)


STORED = _doc(_node("a", f"token {ONE} end"), _node("b", "plain"), _node("c", f"token {TWO} too"))


def test_the_fixture_is_masked_by_the_real_read_filter() -> None:
    masked = _redact_text(STORED)
    assert ONE not in masked and TWO not in masked
    assert _texts(masked)["a"] == f"token {TAG} end"


class TestRestore:
    def test_an_unchanged_masked_save_keeps_every_value(self) -> None:
        out = restore_masked_values(STORED, _redact_text(STORED))
        assert _texts(out) == _texts(STORED)

    def test_editing_around_masked_text_keeps_it(self) -> None:
        save = _edit(_redact_text(STORED), a=f"Note: token {TAG} end, ship it")
        assert _texts(restore_masked_values(STORED, save))["a"] == f"Note: token {ONE} end, ship it"

    def test_editing_unmasked_text_leaves_masked_shapes_whole(self) -> None:
        save = _edit(_redact_text(STORED), b="changed", d="new sticky")
        texts = _texts(restore_masked_values(STORED, save))
        assert texts == {**_texts(STORED), "b": "changed", "d": "new sticky"}

    def test_removing_the_only_placeholder_of_a_text_deletes_its_value(self) -> None:
        save = _edit(_redact_text(STORED), a="token end")
        out = restore_masked_values(STORED, save)
        assert ONE not in out and TWO in out

    def test_deleting_a_masked_shape_deletes_its_value(self) -> None:
        out = restore_masked_values(STORED, _edit(_redact_text(STORED), a=None))
        assert ONE not in out and _texts(out)["c"] == f"token {TWO} too"

    def test_mixed_edits_keep_each_value_in_its_own_shape(self) -> None:
        stored = _doc(_node("a", f"token {ONE} and token {TWO}"), _node("b", "plain"))
        save = _edit(_redact_text(stored), a=f"first: token {TAG} and token {TAG}!", b="edited")
        texts = _texts(restore_masked_values(stored, save))
        assert texts == {"a": f"first: token {ONE} and token {TWO}!", "b": "edited"}

    def test_removing_one_of_several_placeholders_in_a_text_is_refused(self) -> None:
        stored = _doc(_node("a", f"token {ONE} and token {TWO}"))
        for text in (f"token {TAG}", f"and token {TAG}", f"{TAG} {TAG} {TAG}"):
            with pytest.raises(MaskedMergeError):
                restore_masked_values(stored, _edit(_redact_text(stored), a=text))

    def test_reordering_shapes_keeps_values_with_their_shape(self) -> None:
        doc = json.loads(_redact_text(STORED))
        doc["nodes"].reverse()
        out = restore_masked_values(STORED, json.dumps(doc, indent=1))
        assert _texts(out) == _texts(STORED)

    def test_undoing_the_deletion_of_the_last_hidden_text_is_refused(self) -> None:
        stored = _doc(_node("a", f"token {ONE}"), _node("b", "plain"))
        masked = _redact_text(stored)
        after_delete = restore_masked_values(stored, _edit(masked, a=None))
        assert ONE not in after_delete and not re.search(r"REDACTED", after_delete)
        with pytest.raises(MaskedMergeError):
            restore_masked_values(after_delete, masked)

    def test_a_credential_typed_next_to_masked_text_saves_and_then_reads_back_masked(self) -> None:
        stored = _doc(_node("a", f"token {ONE} end"))
        save = _edit(_redact_text(stored), a=f"token {TAG} end {TWO}")
        first = restore_masked_values(stored, save)
        assert _texts(first)["a"] == f"token {ONE} end {TWO}"
        assert _texts(_redact_text(first))["a"] == f"token {TAG} end {TAG}"
        # The page keeps what it sent (the placeholder and the credential it typed),
        # so its next save, even of another shape, must still pair up.
        again = restore_masked_values(first, _edit(save, b="next"))
        assert _texts(again) == {"a": f"token {ONE} end {TWO}", "b": "next"}

    @pytest.mark.parametrize(
        ("typed", "edited"),
        [
            (f"{TWO} token {TAG} end", f"{TWO} token {TAG} end, ok"),
            (f"token {TAG} and {TWO} and more", f"token {TAG} and {TWO} and more!"),
            (f"token {TAG} end {TWO}", f"intro token {TAG} end {TWO}"),
        ],
    )
    def test_the_page_keeps_typing_around_a_credential_it_already_saved(
        self, typed: str, edited: str
    ) -> None:
        stored = _doc(_node("a", f"token {ONE} end"), _node("b", "x"))
        saved = restore_masked_values(stored, _edit(_redact_text(stored), a=typed))
        assert ONE in saved and TWO in saved
        again = restore_masked_values(saved, _edit(_redact_text(stored), a=edited))
        assert ONE in _texts(again)["a"] and TWO in _texts(again)["a"]
        assert _texts(again)["a"] == edited.replace(TAG, ONE)

    def test_reordering_a_typed_credential_before_a_placeholder_never_replaces_a_value(
        self,
    ) -> None:
        stored = _doc(_node("a", f"{ONE} | {TWO}"))
        # The page holds the placeholder and the credential it typed and saved; it then
        # moves the typed one in front. Storing it would leave the typed value twice.
        saved = restore_masked_values(stored, _edit(_redact_text(stored), a=f"{TAG} | {TWO}"))
        assert _texts(saved)["a"] == f"{ONE} | {TWO}"
        with pytest.raises(MaskedMergeError):
            restore_masked_values(saved, _edit(_redact_text(stored), a=f"{TWO} | {TAG}"))

    def test_a_typed_credential_beside_a_moved_placeholder_is_still_refused(self) -> None:
        stored = _doc(_node("a", f"token {ONE} end"), _node("b", "x"))
        saved = restore_masked_values(
            stored, _edit(_redact_text(stored), a=f"token {TAG} end {TWO}")
        )
        with pytest.raises(MaskedMergeError):
            restore_masked_values(saved, _edit(_redact_text(stored), a=f"{TWO} {TAG}", b="x"))

    def test_pasting_or_swapping_one_hidden_text_over_another_is_refused(self) -> None:
        stored = _doc(_node("a", f"prod key {ONE}"), _node("c", f"staging key {TWO}"))
        masked = _redact_text(stored)
        pasted = _edit(masked, c=f"prod key {TAG}")
        swapped = _edit(masked, a=f"staging key {TAG}", c=f"prod key {TAG}")
        for save in (pasted, swapped):
            with pytest.raises(MaskedMergeError):
                restore_masked_values(stored, save)

    def test_a_placeholder_cut_into_another_shape_is_refused(self) -> None:
        save = _edit(_redact_text(STORED), a="end", d=f"token {TAG}")
        with pytest.raises(MaskedMergeError):
            restore_masked_values(STORED, save)

    def test_a_copied_placeholder_is_refused_not_stored_as_text(self) -> None:
        save = _edit(_redact_text(STORED), d=f"token {TAG} end")
        with pytest.raises(MaskedMergeError):
            restore_masked_values(STORED, save)

    def test_undoing_a_deletion_that_was_already_saved_is_refused(self) -> None:
        masked = _redact_text(STORED)
        after_delete = restore_masked_values(STORED, _edit(masked, a=None))
        assert ONE not in after_delete
        with pytest.raises(MaskedMergeError):
            restore_masked_values(after_delete, masked)

    def test_a_placeholder_moved_inside_its_own_text_is_refused(self) -> None:
        stored = _doc(_node("a", f"first {ONE} second {TWO} end"))
        for text in (f"{TAG} first second {TAG} end", f"second {TAG} first {TAG} end"):
            with pytest.raises(MaskedMergeError):
                restore_masked_values(stored, _edit(_redact_text(stored), a=text))

    def test_a_deleted_value_never_lands_in_text_that_only_looks_like_a_placeholder(self) -> None:
        stored = _doc(_node("a", f"token {ONE}"), _node("x", f"agent wrote {TAG}"))
        masked = _redact_text(stored)
        out = restore_masked_values(stored, _edit(masked, a=None))
        assert ONE not in out and _texts(out) == {"x": f"agent wrote {TAG}"}
        out = restore_masked_values(stored, _edit(masked, a="token gone"))
        assert ONE not in out and _texts(out)["x"] == f"agent wrote {TAG}"

    def test_plain_placeholder_text_is_editable_and_not_a_value(self) -> None:
        stored = _doc(_node("a", f"token {ONE}"), _node("x", f"agent wrote {TAG}"))
        masked = _redact_text(stored)
        out = restore_masked_values(stored, _edit(masked, x=f"still {TAG}, edited", b="new"))
        assert _texts(out) == {"a": f"token {ONE}", "x": f"still {TAG}, edited", "b": "new"}
        with pytest.raises(MaskedMergeError):
            restore_masked_values(stored, _edit(masked, x=f"{TAG} {TAG}"))

    def test_a_long_masked_text_is_merged_quickly_when_only_its_ends_change(self) -> None:
        body = "lorem ipsum " * 3000
        stored = _doc(_node("a", f"{body}{ONE}{body}{TWO}{body}"))
        save = _edit(_redact_text(stored), a=f"start {body}{TAG}{body}{TAG}{body} end")
        assert _texts(restore_masked_values(stored, save))["a"] == (
            f"start {body}{ONE}{body}{TWO}{body} end"
        )

    def test_editing_the_text_between_two_placeholders_is_refused_not_guessed(self) -> None:
        stored = _doc(_node("a", f"first {ONE} second {TWO} end"))
        save = _edit(_redact_text(stored), a=f"first {TAG} second, edited {TAG} end")
        with pytest.raises(MaskedMergeError):
            restore_masked_values(stored, save)

    def test_editing_either_side_of_a_single_placeholder_is_merged(self) -> None:
        stored = _doc(_node("a", f"before {ONE} after"))
        save = _edit(_redact_text(stored), a=f"much more before {TAG} and after")
        assert _texts(restore_masked_values(stored, save))["a"] == (
            f"much more before {ONE} and after"
        )

    def test_a_credential_inside_a_link_keeps_the_link_around_it(self) -> None:
        stored = _doc(_node("a", f"see https://example.test/?data={ONE}&page=2"))
        masked = _redact_text(stored)
        assert ONE not in masked and "https://example.test/?data=" in masked
        save = _edit(masked, a=f"read https://example.test/?data={TAG}&page=3")
        assert _texts(restore_masked_values(stored, save))["a"] == (
            f"read https://example.test/?data={ONE}&page=3"
        )

    @pytest.mark.parametrize(
        "note",
        [
            'config:\n{"X-API-Key": 123456789}',
            'nested:\n{"log": "{\\"X-API-Key\\": 123456789}"}',
            '{"password": "' + ONE + '"}',
            '{"password": "' + ONE + '", "X-API-Key": 123456789}',
            '{"X-API-Key": 123456789, "password": "' + ONE + '"}',
        ],
    )
    def test_a_value_masked_between_quotes_goes_back_as_it_was_stored(self, note: str) -> None:
        # The read writes a whole JSON number under a credential name as a JSON string
        # in the quote of its level, so those quotes are the placeholder's, not the value's.
        stored = _doc(_node("a", note))
        masked = _redact_text(stored)
        assert "123456789" not in masked and ONE not in masked
        save = _edit(masked, a=f"Edited: {_texts(masked)['a']}\nmore")
        assert _texts(restore_masked_values(stored, save))["a"] == f"Edited: {note}\nmore"

    @pytest.mark.parametrize(
        "note", [f'sed \'s"{ONE}"{TWO}"g\'', f'"{ONE}"{TWO}"', f'["{ONE}"{TWO}"]']
    )
    def test_two_hidden_values_around_one_shared_quote_go_back_as_stored(self, note: str) -> None:
        # The quote between them is the text's: the read writes quotes only around a bare
        # JSON scalar, and never beside another hidden value.
        stored = _doc(_node("a", note))
        masked = _redact_text(stored)
        assert ONE not in masked and TWO not in masked
        save = _edit(masked, a=f"Edited: {_texts(masked)['a']}")
        assert _texts(restore_masked_values(stored, save))["a"] == f"Edited: {note}"

    @pytest.mark.parametrize(
        ("typed", "kept"),
        [(f'{TAG} (prod)"', f'{ONE} (prod)"'), (TAG, ONE)],
        ids=["inside the quotes", "closing quote deleted"],
    )
    def test_an_edit_at_a_hidden_strings_own_quote_keeps_that_quote(
        self, typed: str, kept: str
    ) -> None:
        # The stored text has these quotes, so they are the text's, not the placeholder's.
        stored = _doc(_node("a", f'say "{ONE}"'))
        masked = _redact_text(stored)
        save = _edit(masked, a=_texts(masked)["a"].replace(f'{TAG}"', typed))
        assert _texts(restore_masked_values(stored, save))["a"] == f'say "{kept}'

    def test_a_non_ascii_and_escaped_document_round_trips(self) -> None:
        stored = _doc(_node("a", f'naïve "quoted"\nline {ONE} 日本語'), _node("b", "é"))
        save = _edit(_redact_text(stored), b="é!")
        texts = _texts(restore_masked_values(stored, save))
        assert texts == {"a": f'naïve "quoted"\nline {ONE} 日本語', "b": "é!"}

    def test_an_escaped_lone_surrogate_stays_escaped_and_storable(self) -> None:
        stored = _doc(_node("a", f"token {ONE}"), _node("b", "lone \ud800 half"))
        save = _edit(_redact_text(stored), a=f"edited {TAG}")
        out = restore_masked_values(stored, save)
        assert "\\ud800" in out and "\ud800" not in out
        out.encode("utf-8")
        assert _texts(out)["a"] == f"edited {ONE}"

    def test_a_save_without_placeholders_is_written_as_sent(self) -> None:
        save = _edit(_redact_text(STORED), a="x", c="y")
        assert restore_masked_values(STORED, save) == save

    def test_nothing_hidden_means_placeholders_are_plain_text(self) -> None:
        stored = _doc(_node("a", f"literal {TAG}"))
        save = _edit(stored, a=f"literal {TAG}!")
        assert restore_masked_values(stored, save) == save

    def test_a_stored_text_the_filter_cuts_into_a_non_document_is_refused(self) -> None:
        # An unterminated key block masks to the end of the text, closing quotes and
        # brackets included, so nothing can be paired and nothing may be written.
        header = "-----BEGIN RSA PRIVATE" + " KEY-----"
        stored = _doc(_node("a", f"token {ONE}"), _node("b", f"{header}\nMIIE"))
        with pytest.raises(ValueError):
            json.loads(_redact_text(stored))
        save = _doc(_node("a", f"token {TAG}"), _node("b", "x"))
        with pytest.raises(MaskedMergeError):
            restore_masked_values(stored, save)

    def test_a_stored_text_that_is_not_json_is_refused_even_when_its_masked_copy_parses(
        self,
    ) -> None:
        # A stored text with a literal newline inside a JSON string does not parse, while
        # a filter that replaces the whole span can return a text that does.
        stored = '{"kirocanvas": 1, "nodes": [{"id": "a", "text": "key\nvalue"}], "edges": []}'
        with pytest.raises(ValueError):
            json.loads(stored)
        save = _doc(_node("a", TAG))
        with pytest.raises(MaskedMergeError):
            _restore(stored, save, lambda _text: _doc(_node("a", TAG)))

    def test_a_value_the_save_would_unmask_is_refused(self) -> None:
        # A filter that masks a value only behind its label: dropping the label
        # would show the value, so nothing may be written.
        def label_only(text: str) -> str:
            return re.sub(r"key=\w+", f"key={TAG}", text)

        stored = _doc(_node("a", "key=hiddenvalue"))
        assert _restore(stored, _doc(_node("a", f"key={TAG} ok")), label_only)
        with pytest.raises(MaskedMergeError):
            _restore(stored, _doc(_node("a", f"{TAG}")), label_only)


class TestRoute:
    """The PATCH route merges for the owner's canvas save and nowhere else."""

    @staticmethod
    async def _canvas(store) -> tuple[str, str]:
        store.create(name="board", content=STORED, slug="board", kind="canvas")
        detail = _json_body(await api_artifact_detail(_request(match={"slug": "board"})))
        return detail["content"], detail["content_token"]

    @pytest.mark.asyncio
    async def test_owner_edits_a_masked_canvas_and_the_values_stay_hidden(
        self, isolated_store, patch_restricted
    ) -> None:
        masked, token = await self._canvas(isolated_store)
        assert ONE not in masked
        save = _edit(masked, b="edited", a=f"token {TAG} end!")
        resp = await api_artifact_update(
            _request(
                body={
                    "content": save,
                    "snapshot": False,
                    "expected_token": token,
                    "placeholders_token": token,
                },
                match={"slug": "board"},
            )
        )
        assert resp.status == 200
        assert ONE.encode() not in resp.body and TWO.encode() not in resp.body
        assert _texts(isolated_store.get("board").content) == {
            "a": f"token {ONE} end!",
            "b": "edited",
            "c": f"token {TWO} too",
        }
        # Every reader still gets the masked copy: the dashboard and an agent.
        for headers in (None, {"X-Internal-Secret": "x"}):
            read = await api_artifact_detail(
                _request(match={"slug": "board"}, extra_headers=headers)
            )
            assert ONE.encode() not in read.body and TWO.encode() not in read.body
            assert _json_body(read)["content_redacted"] is True

    @pytest.mark.asyncio
    async def test_two_saves_in_a_row_from_the_pages_own_copy_both_land(
        self, isolated_store, patch_restricted
    ) -> None:
        masked, token = await self._canvas(isolated_store)
        first = _edit(masked, a=f"token {TAG} end {github_classic(seed=1)}")
        resp = await api_artifact_update(
            _request(
                body={
                    "content": first,
                    "snapshot": False,
                    "expected_token": token,
                    "placeholders_token": token,
                },
                match={"slug": "board"},
            )
        )
        assert resp.status == 200
        # The page keeps what it sent and names the token the save returned.
        token = _json_body(resp)["content_token"]
        second = _edit(first, b="next")
        resp = await api_artifact_update(
            _request(
                body={
                    "content": second,
                    "snapshot": False,
                    "expected_token": token,
                    "placeholders_token": token,
                },
                match={"slug": "board"},
            )
        )
        assert resp.status == 200
        stored = _texts(isolated_store.get("board").content)
        assert stored["a"] == _texts(first)["a"].replace(TAG, ONE)
        assert stored["b"] == "next" and stored["c"] == f"token {TWO} too"

    @pytest.mark.asyncio
    async def test_a_stale_save_is_not_merged_and_not_written(
        self, isolated_store, patch_restricted
    ) -> None:
        masked, _token = await self._canvas(isolated_store)
        resp = await api_artifact_update(
            _request(body={"content": masked, "expected_token": "0" * 64}, match={"slug": "board"})
        )
        assert resp.status == 409
        assert isolated_store.get("board").content == STORED

    @pytest.mark.asyncio
    async def test_a_save_that_would_unmask_is_refused_400(
        self, isolated_store, patch_restricted, monkeypatch
    ) -> None:
        from kiro_crew.dashboard.handlers.artifacts_parts import create_update

        masked, token = await self._canvas(isolated_store)

        def refuse(*_args: str) -> str:
            raise MaskedMergeError("would show")

        monkeypatch.setattr(create_update, "restore_masked_values", refuse)
        resp = await api_artifact_update(
            _request(
                body={"content": masked, "expected_token": token, "placeholders_token": token},
                match={"slug": "board"},
            )
        )
        assert resp.status == 400
        assert "nothing was written" in _json_body(resp)["error"]
        assert _json_body(resp)["code"] == "masked_merge_refused"
        assert isolated_store.get("board").content == STORED

    @pytest.mark.asyncio
    async def test_placeholders_from_an_older_version_are_refused_400(
        self, isolated_store, patch_restricted
    ) -> None:
        masked, token = await self._canvas(isolated_store)
        # "Keep mine" after a 409: the save names the live token, but its
        # placeholders came from the read before it.
        resp = await api_artifact_update(
            _request(
                body={"content": masked, "expected_token": token, "placeholders_token": "0" * 64},
                match={"slug": "board"},
            )
        )
        assert resp.status == 400
        assert _json_body(resp)["code"] == "masked_merge_stale"
        assert isolated_store.get("board").content == STORED
        same = await api_artifact_update(
            _request(
                body={"content": masked, "expected_token": token, "placeholders_token": token},
                match={"slug": "board"},
            )
        )
        assert same.status == 200
        assert isolated_store.get("board").content == STORED

    @pytest.mark.asyncio
    async def test_older_placeholders_over_a_canvas_hiding_nothing_are_written(
        self, isolated_store, patch_restricted
    ) -> None:
        # Literal placeholder text pairs with no value, so "Keep mine" still saves.
        plain = _doc(_node("a", f"note {TAG}"), _node("b", "plain"))
        isolated_store.create(name="board", content=plain, slug="board", kind="canvas")
        token = isolated_store.get("board").content_token
        save = _doc(_node("a", f"note {TAG}"), _node("b", "edited"))
        resp = await api_artifact_update(
            _request(
                body={"content": save, "expected_token": token, "placeholders_token": "0" * 64},
                match={"slug": "board"},
            )
        )
        assert resp.status == 200
        assert _texts(isolated_store.get("board").content) == {"a": f"note {TAG}", "b": "edited"}

    @pytest.mark.asyncio
    async def test_an_agent_write_is_not_merged(self, isolated_store, patch_restricted) -> None:
        masked, token = await self._canvas(isolated_store)
        resp = await api_artifact_update(
            _request(
                body={"content": masked, "expected_token": token, "placeholders_token": token},
                match={"slug": "board"},
                extra_headers={"X-Internal-Secret": "x"},
            )
        )
        assert resp.status == 200
        assert ONE not in isolated_store.get("board").content

    @pytest.mark.asyncio
    async def test_other_kinds_are_written_as_sent(self, isolated_store, patch_restricted) -> None:
        isolated_store.create(name="doc", content=f"token {ONE} end", slug="doc", kind="markdown")
        token = isolated_store.get("doc").content_token
        resp = await api_artifact_update(
            _request(
                body={"content": f"token {TAG} end", "expected_token": token},
                match={"slug": "doc"},
            )
        )
        assert resp.status == 200
        assert isolated_store.get("doc").content == f"token {TAG} end"


class TestSavesMainWritesAsSent:
    """Only a save the canvas editor builds from a masked read is merged or refused.

    The editor marks such a save with ``placeholders_token``, the token of the masked
    read its placeholders came from. Any other save is written exactly as sent, which
    is what the route did before the merge existed.
    """

    @staticmethod
    async def _patch(slug: str, token: str | None, content: str, **extra: object):
        body: dict[str, object] = {"content": content, "snapshot": False, **extra}
        if token is not None:
            body["expected_token"] = token
        return await api_artifact_update(_request(body=body, match={"slug": slug}))

    @pytest.mark.asyncio
    async def test_literal_placeholder_text_in_a_canvas_that_hid_nothing_is_written(
        self, isolated_store, patch_restricted
    ) -> None:
        plain = _doc(_node("a", "plain"))
        isolated_store.create(name="board", content=plain, slug="board", kind="canvas")
        token = isolated_store.get("board").content_token
        # A new sticky holding the text, then a copy of it. The page opened a canvas
        # that hid nothing, so it never sends the editor's marker.
        first = _doc(_node("a", "plain"), _node("b", f"see {TAG}"))
        assert (await self._patch("board", token, first)).status == 200
        assert isolated_store.get("board").content == first
        token = isolated_store.get("board").content_token
        second = _doc(_node("a", "plain"), _node("b", f"see {TAG}"), _node("c", f"see {TAG}"))
        resp = await self._patch("board", token, second)
        assert resp.status == 200
        assert isolated_store.get("board").content == second

    @pytest.mark.asyncio
    async def test_literal_placeholder_text_is_written_after_a_typed_credential_was_saved(
        self, isolated_store, patch_restricted
    ) -> None:
        plain = _doc(_node("a", "plain"))
        isolated_store.create(name="board", content=plain, slug="board", kind="canvas")
        token = isolated_store.get("board").content_token
        # The page opened a canvas that hid nothing, so it sends no marker, ever.
        assert (await self._patch("board", token, _doc(_node("a", f"key {ONE}")))).status == 200
        token = isolated_store.get("board").content_token
        read = _json_body(await api_artifact_detail(_request(match={"slug": "board"})))
        assert ONE not in read["content"]
        # The page kept the text it typed, so its next save carries the credential
        # and the new sticky's literal placeholder text.
        save = _doc(_node("a", f"key {ONE}"), _node("b", f"see {TAG}"))
        assert (await self._patch("board", token, save)).status == 200
        assert isolated_store.get("board").content == save

    @pytest.mark.asyncio
    async def test_edits_to_typed_credentials_in_the_same_session_are_written(
        self, isolated_store, patch_restricted
    ) -> None:
        plain = _doc(_node("a", "plain"))
        isolated_store.create(name="board", content=plain, slug="board", kind="canvas")
        token = isolated_store.get("board").content_token
        assert (await self._patch("board", token, _doc(_node("a", f"k {ONE}")))).status == 200
        saves = [
            _doc(_node("a", f"k {ONE}"), _node("b", f"k {ONE}")),  # a copy of the sticky
            _doc(_node("a", "k"), _node("b", f"k {ONE}")),  # the credential moved
            _doc(_node("a", f"k {ONE} more words {TWO}"), _node("b", "k")),  # edit between two
        ]
        for save in saves:
            token = isolated_store.get("board").content_token
            assert (await self._patch("board", token, save)).status == 200
            assert isolated_store.get("board").content == save

    @pytest.mark.asyncio
    async def test_a_save_from_outside_the_editor_is_written_as_sent(
        self, isolated_store, patch_restricted
    ) -> None:
        masked, token = await TestRoute._canvas(isolated_store)
        # Placeholders from a masked read and no marker: an app token's save.
        save = _edit(masked, b="edited")
        assert (await self._patch("board", token, save)).status == 200
        assert isolated_store.get("board").content == save


class TestMarkedSaveOverACanvasThatHidesNothing:
    """A save the editor marks is checked even once the stored canvas hides nothing.

    The page keeps its marker while it holds text from a masked read, so an undo of
    the deletion of the last hidden value sends a placeholder with no value behind
    it. That is refused, never stored with a "Saved".
    """

    @staticmethod
    async def _patch(token: str, content: str, marker: str | None):
        body: dict[str, object] = {"content": content, "snapshot": False, "expected_token": token}
        if marker:
            body["placeholders_token"] = marker
        return await api_artifact_update(_request(body=body, match={"slug": "board"}))

    @pytest.mark.asyncio
    async def test_undoing_the_deletion_of_the_last_hidden_value_is_refused(
        self, isolated_store, patch_restricted
    ) -> None:
        masked, token = await TestRoute._canvas(isolated_store)
        only_plain = _doc(_node("b", "plain"))
        # Every credential shape deleted (a and c), then autosaved on the read's token.
        stored = _doc(_node("b", "plain"))
        resp = await self._patch(token, stored, token)
        assert resp.status == 200
        assert isolated_store.get("board").content == only_plain
        token = isolated_store.get("board").content_token
        # Undo brings the masked document back; the page still sends its marker.
        resp = await self._patch(token, masked, token)
        assert resp.status == 400
        assert _json_body(resp)["code"] == "masked_merge_restored"
        assert isolated_store.get("board").content == only_plain
        assert TAG not in isolated_store.get("board").content

    @pytest.mark.asyncio
    async def test_a_marked_save_is_refused_when_the_stored_canvas_cannot_be_read(
        self, isolated_store, patch_restricted, monkeypatch
    ) -> None:
        from kiro_crew.dashboard.handlers import artifacts as art_handlers
        from kiro_crew.dashboard.handlers.artifacts_parts.dashboard_package_gate import (
            _SNAPSHOT_UNREADABLE,
        )

        masked, token = await TestRoute._canvas(isolated_store)
        # Patched through the facade, as the mirrored family requires.
        monkeypatch.setattr(
            art_handlers, "_stored_snapshot_for", lambda _slug: (None, None, _SNAPSHOT_UNREADABLE)
        )
        resp = await self._patch(token, masked, token)
        assert resp.status == 400
        assert _json_body(resp)["code"] == "masked_merge_refused"
        assert isolated_store.get("board").content == STORED

    @pytest.mark.asyncio
    async def test_a_new_placeholder_in_a_marked_save_is_refused_not_stored_as_text(
        self, isolated_store, patch_restricted
    ) -> None:
        plain = _doc(_node("a", "plain"))
        isolated_store.create(name="board", content=plain, slug="board", kind="canvas")
        token = isolated_store.get("board").content_token
        resp = await self._patch(token, _doc(_node("a", "plain"), _node("b", TAG)), token)
        assert resp.status == 400
        assert isolated_store.get("board").content == plain

    @pytest.mark.asyncio
    async def test_literal_placeholder_text_the_store_already_held_stays_in_a_marked_save(
        self, isolated_store, patch_restricted
    ) -> None:
        held = _doc(_node("a", f"note {TAG}"), _node("b", "plain"))
        isolated_store.create(name="board", content=held, slug="board", kind="canvas")
        token = isolated_store.get("board").content_token
        save = _doc(_node("a", f"note {TAG}"), _node("b", "edited"))
        # Even a marker naming another read pairs nothing over a canvas hiding nothing.
        resp = await self._patch(token, save, "0" * 64)
        assert resp.status == 200
        assert isolated_store.get("board").content == save


class TestMergeScope:
    """A marked save is merged only for the canvas save the merge was built for."""

    @staticmethod
    def _masked_save(store, **store_args: object) -> tuple[str, str]:
        store.create(name="board", content=STORED, slug="board", **store_args)
        save = _edit(_redact_text(STORED), b="edited")
        assert ONE not in save
        return save, store.get("board").content_token

    @pytest.mark.asyncio
    async def test_a_masked_save_to_a_json_record_is_not_merged(
        self, isolated_store, patch_restricted
    ) -> None:
        save, token = self._masked_save(isolated_store, kind="json")
        resp = await api_artifact_update(
            _request(
                body={"content": save, "expected_token": token, "placeholders_token": token},
                match={"slug": "board"},
            )
        )
        assert resp.status == 200
        assert isolated_store.get("board").content == save

    @pytest.mark.asyncio
    async def test_a_masked_canvas_save_that_sets_kind_is_not_merged(
        self, isolated_store, patch_restricted
    ) -> None:
        save, token = self._masked_save(isolated_store, kind="canvas")
        resp = await api_artifact_update(
            _request(
                body={
                    "content": save,
                    "kind": "json",
                    "expected_token": token,
                    "placeholders_token": token,
                },
                match={"slug": "board"},
            )
        )
        assert resp.status == 200
        assert isolated_store.get("board").content == save

    @pytest.mark.asyncio
    async def test_a_masked_canvas_save_without_expected_token_is_not_merged(
        self, isolated_store, patch_restricted
    ) -> None:
        save, token = self._masked_save(isolated_store, kind="canvas")
        resp = await api_artifact_update(
            _request(
                body={"content": save, "placeholders_token": token},
                match={"slug": "board"},
            )
        )
        assert resp.status == 200
        assert isolated_store.get("board").content == save

    @pytest.mark.asyncio
    async def test_an_app_token_save_with_the_marker_is_not_merged(
        self, isolated_store, patch_restricted
    ) -> None:
        save, token = self._masked_save(isolated_store, kind="canvas")
        resp = await api_artifact_update(
            _request(
                body={"content": save, "expected_token": token, "placeholders_token": token},
                match={"slug": "board"},
                app="some-app",
            )
        )
        assert resp.status == 200
        assert isolated_store.get("board").content == save

    @pytest.mark.asyncio
    async def test_a_kind_only_change_makes_an_outstanding_masked_save_stale(
        self, isolated_store, patch_restricted
    ) -> None:
        save, token = self._masked_save(isolated_store, kind="canvas")
        isolated_store.update("board", kind="json", snapshot=False)
        resp = await api_artifact_update(
            _request(
                body={"content": save, "expected_token": token, "placeholders_token": token},
                match={"slug": "board"},
            )
        )
        assert resp.status == 409
        assert ONE in isolated_store.get("board").content

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", [{"event_type": "invalid"}, {"from_version": 99}])
    async def test_a_refused_kind_change_patch_keeps_the_token(
        self, isolated_store, patch_restricted, bad
    ) -> None:
        isolated_store.create(name="board", content=STORED, slug="board", kind="canvas")
        token = isolated_store.get("board").content_token
        resp = await api_artifact_update(
            _request(body={"kind": "text", "snapshot": False, **bad}, match={"slug": "board"})
        )
        assert resp.status == 400
        stored = isolated_store.get("board")
        assert (stored.content_token, stored.kind) == (token, "canvas")

    def test_a_refused_kind_change_on_a_canvas_keeps_its_token(self, isolated_store) -> None:
        isolated_store.create(name="board", content=STORED, slug="board", kind="canvas")
        token = isolated_store.get("board").content_token
        with pytest.raises(ArtifactValidationError):
            isolated_store.update("board", kind="text", event_type="invalid", snapshot=False)
        stored = isolated_store.get("board")
        assert (stored.content_token, stored.kind) == (token, "canvas")

    def test_a_kind_only_change_on_a_markdown_record_keeps_its_token(self, isolated_store) -> None:
        isolated_store.create(name="doc", content="# Notes", slug="doc", kind="markdown")
        token = isolated_store.get("doc").content_token
        isolated_store.update("doc", kind="text", snapshot=False)
        assert isolated_store.get("doc").content_token == token
        isolated_store.update("doc", content="typed", expected_token=token, snapshot=False)
        assert isolated_store.get("doc").content == "typed"


class TestPastedThenEditedNote:
    """A note whose words were replaced never keeps another note's credential."""

    PAIR = _doc(_node("a", f"prod key {ONE}"), _node("b", f"staging key {TWO}"))

    @staticmethod
    def _pasted_over_b(suffix: str) -> str:
        # The page copies a's shown text over b's and then types after it.
        return _edit(_redact_text(TestPastedThenEditedNote.PAIR), b=f"prod key {TAG}{suffix}")

    def test_a_pasted_then_edited_note_is_refused_and_writes_no_value(self) -> None:
        with pytest.raises(MaskedMergeError):
            restore_masked_values(self.PAIR, self._pasted_over_b("!"))

    def test_a_paste_that_still_reads_closest_to_its_own_note_never_takes_its_value(self) -> None:
        # Both ends rewritten: the text scores closer to b's own original than to a's,
        # but it is a's words with a placeholder under them, so b's value must not land.
        save = _edit(_redact_text(self.PAIR), b=f"prod key {TAG} (staging)")
        with pytest.raises(MaskedMergeError) as err:
            restore_masked_values(self.PAIR, save)
        assert err.value.code == "masked_merge_copied"

    def test_a_bare_hidden_note_does_not_block_editing_the_others(self) -> None:
        stored = _doc(_node("a", ONE), _node("b", f"staging key {TWO}"))
        save = _edit(_redact_text(stored), b=f"staging key {TAG} (rotated)")
        assert _texts(restore_masked_values(stored, save))["b"] == f"staging key {TWO} (rotated)"

    def test_a_bare_note_beside_a_worded_one_keeps_typed_text_after_it(self) -> None:
        stored = _doc(_node("a", ONE), _node("b", f"staging key {TWO}"))
        save = _edit(_redact_text(stored), a=f"{TAG} rotated")
        assert _texts(restore_masked_values(stored, save))["a"] == f"{ONE} rotated"

    def test_an_edit_that_ties_a_worded_note_but_keeps_all_its_words_saves(self) -> None:
        stored = _doc(_node("a", f"key {ONE}"), _node("b", f"staging key {TWO}"))
        save = _edit(_redact_text(stored), a=f"key {TAG} (edited)")
        assert _texts(restore_masked_values(stored, save))["a"] == f"key {ONE} (edited)"

    def test_a_pasted_note_edited_by_one_word_never_takes_the_pasted_over_notes_value(self) -> None:
        # Alice's shown text pasted over Bob's note, then one word changed to match Bob's.
        stored = _doc(_node("a", f"Alice key {ONE}"), _node("b", f"Bob credential {TWO}"))
        save = _edit(_redact_text(stored), b=f"Alice credential {TAG}")
        with pytest.raises(MaskedMergeError) as err:
            restore_masked_values(stored, save)
        assert err.value.code == "masked_merge_copied"

    @pytest.mark.parametrize("b", [f"prod {TAG}", f"staging {TAG}", f"staging k {TAG}"])
    def test_cutting_the_words_next_to_a_placeholder_is_refused(self, b: str) -> None:
        # shortcut: such an edit cannot be told from a paste, so it is refused.
        with pytest.raises(MaskedMergeError):
            restore_masked_values(self.PAIR, _edit(_redact_text(self.PAIR), b=b))

    def test_a_short_own_run_does_not_match_scattered_letters(self) -> None:
        # "key " is not a contiguous part of "k e y ": its letters only occur in order.
        stored = _doc(_node("a", f"key {ONE}"), _node("b", f"staging {TWO}"))
        save = _edit(_redact_text(stored), a=f"k e y {TAG}")
        with pytest.raises(MaskedMergeError) as err:
            restore_masked_values(stored, save)
        assert err.value.code == "masked_merge_copied"

    def test_a_paste_of_longer_words_over_a_shorter_labelled_note_is_refused(self) -> None:
        # `production key <A>` pasted over `key <B>`: B's own "key " is inside the pasted
        # words, but the other note explains the edit with more characters.
        stored = _doc(_node("a", f"production key {ONE}"), _node("b", f"key {TWO}"))
        save = _edit(_redact_text(stored), b=f"production key {TAG}")
        with pytest.raises(MaskedMergeError) as err:
            restore_masked_values(stored, save)
        assert err.value.code == "masked_merge_copied"

    def test_a_paste_with_a_newly_typed_credential_is_still_refused(self) -> None:
        # The typed credential adds a placeholder to the masked form, which must not
        # skip the provenance check: B must never end up under a's words.
        save = _edit(_redact_text(self.PAIR), b=f"prod key {TAG} extra {THREE}")
        with pytest.raises(MaskedMergeError) as err:
            restore_masked_values(self.PAIR, save)
        assert err.value.code == "masked_merge_copied"

    def test_a_longer_label_pasted_with_a_typed_credential_is_still_refused(self) -> None:
        stored = _doc(_node("a", f"production key {ONE}"), _node("b", f"key {TWO}"))
        save = _edit(_redact_text(stored), b=f"production key {TAG} {THREE}")
        with pytest.raises(MaskedMergeError) as err:
            restore_masked_values(stored, save)
        assert err.value.code == "masked_merge_copied"

    def test_typing_a_new_credential_before_the_notes_words_still_saves(self) -> None:
        save = _edit(_redact_text(self.PAIR), b=f"{THREE} staging key {TAG}")
        assert _texts(restore_masked_values(self.PAIR, save))["b"] == (f"{THREE} staging key {TWO}")

    def test_typing_a_new_credential_after_the_placeholder_still_saves(self) -> None:
        save = _edit(_redact_text(self.PAIR), b=f"staging key {TAG} extra {THREE}")
        assert _texts(restore_masked_values(self.PAIR, save))["b"] == (
            f"staging key {TWO} extra {THREE}"
        )

    def test_a_paste_over_a_bare_note_is_refused(self) -> None:
        stored = _doc(_node("a", ONE), _node("b", f"Alice key {TWO}"))
        save = _edit(_redact_text(stored), a=f"Alice key {TAG}")
        with pytest.raises(MaskedMergeError) as err:
            restore_masked_values(stored, save)
        assert err.value.code == "masked_merge_copied"

    def test_typing_around_a_note_that_another_note_only_ties_still_saves(self) -> None:
        stored = _doc(_node("a", f"key {ONE}"), _node("b", f"key {TWO}"))
        save = _edit(_redact_text(stored), a=f"key {TAG} (edited)")
        assert _texts(restore_masked_values(stored, save))["a"] == f"key {ONE} (edited)"

    def test_the_words_around_a_placeholder_replaced_on_one_side_are_refused(self) -> None:
        save = _edit(_redact_text(self.PAIR), b=f"prod key {TAG}")
        with pytest.raises(MaskedMergeError):
            restore_masked_values(self.PAIR, save)

    @pytest.mark.parametrize(
        ("a", "b"),
        [
            (f"prod key {TAG} more", f"staging key {TAG}"),
            (f"prod key {TAG}", f"new staging key {TAG}"),
            (f"prod key {TAG}", f"new staging key {TAG} more"),
        ],
    )
    def test_typing_around_a_placeholder_still_saves(self, a: str, b: str) -> None:
        out = restore_masked_values(self.PAIR, _edit(_redact_text(self.PAIR), a=a, b=b))
        assert _texts(out) == {"a": a.replace(TAG, ONE), "b": b.replace(TAG, TWO)}

    @pytest.mark.asyncio
    async def test_the_route_refuses_it_with_the_masked_merge_reply_and_writes_nothing(
        self, isolated_store, patch_restricted
    ) -> None:
        isolated_store.create(name="board", content=self.PAIR, slug="board", kind="canvas")
        detail = _json_body(await api_artifact_detail(_request(match={"slug": "board"})))
        token = detail["content_token"]
        resp = await api_artifact_update(
            _request(
                body={
                    "content": self._pasted_over_b("!"),
                    "snapshot": False,
                    "expected_token": token,
                    "placeholders_token": token,
                },
                match={"slug": "board"},
            )
        )
        assert resp.status == 400
        body = _json_body(resp)
        assert body["code"] == "masked_merge_copied"
        assert "nothing was written" in body["error"]
        assert ONE.encode() not in resp.body and TWO.encode() not in resp.body
        assert isolated_store.get("board").content == self.PAIR


class TestRefusalCauses:
    """Each refusal the owner can undo names its own cause, so the page says which edit."""

    @staticmethod
    def _code(stored: str, save: str) -> str:
        with pytest.raises(MaskedMergeError) as caught:
            restore_masked_values(stored, save)
        return caught.value.code

    def test_a_copied_note_is_a_copy(self) -> None:
        stored = _doc(_node("a", f"token {ONE}"), _node("b", "plain"))
        save = _edit(_redact_text(stored), c=f"token {TAG}")
        assert self._code(stored, save) == "masked_merge_copied"

    def test_a_note_unlike_any_hidden_one_is_a_restored_one(self) -> None:
        stored = _doc(_node("a", f"token {ONE}"), _node("b", "plain"))
        save = _edit(_redact_text(stored), c=f"something else entirely {TAG}")
        assert self._code(stored, save) == "masked_merge_restored"

    def test_an_edit_among_several_is_an_edit(self) -> None:
        stored = _doc(_node("a", f"one {ONE} two {TWO} three"))
        save = _edit(_redact_text(stored), a=f"one {TAG} changed {TAG} three")
        assert self._code(stored, save) == "masked_merge_edited"

    def test_a_removed_one_of_several_is_an_edit(self) -> None:
        stored = _doc(_node("a", f"one {ONE} two {TWO} three"))
        save = _edit(_redact_text(stored), a=f"one {TAG} two three")
        assert self._code(stored, save) == "masked_merge_edited"

    def test_two_notes_that_mask_alike_can_each_be_edited(self) -> None:
        stored = _doc(_node("a", ONE), _node("c", TWO))
        save = _edit(_redact_text(stored), a=f"{TAG} rotated")
        out = restore_masked_values(stored, save)
        assert _texts(out) == {"a": f"{ONE} rotated", "c": TWO}
