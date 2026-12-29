"""Inline pictures on the Weixin channel: the renderer and dispatcher halves.

A reply's local image reference goes out as a WeChat picture after the text,
within the session's cwd and scratch roots and the incognito/temporary ceiling.
A picture the user sends is kept with the session, so its row outlives the turn.
The fakes are the ones the dispatcher tests use.
"""

from __future__ import annotations

import asyncio
import base64

import pytest
from image_destination_helpers import md_image_dest
from messaging_privacy_mode_helpers import session_map_fixture  # noqa: F401
from messaging_privacy_mode_helpers import _land_on_disk, _Sessions
from test_weixin_dispatch import FakeClient, FakeProvider, _make, _media_msg, _msg

from kiro_crew.weixin.client import ContextTokenStore
from kiro_crew.weixin.transport import WEIXIN_CAPABILITIES
from kiro_crew.weixin.turn_renderer import WeixinRenderer

# ── inline pictures ───────────────────────────────────────────────────────────
#: A real 2x2 PNG: outbound extraction admits a file on its byte signature.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEElEQVR4nGP8zwACTGCSAQANHQEDgslx/wAAAABJRU5ErkJggg=="
)


class ImageClient(FakeClient):
    """FakeClient that also records picture sends, in order with text sends."""

    def __init__(self, fail_images: bool = False):
        super().__init__()
        self.images: list[dict] = []
        self.order: list[str] = []
        self.fail_images = fail_images

    async def send_message(self, *, to, text, context_token, client_id):
        self.order.append("text")
        return await super().send_message(
            to=to, text=text, context_token=context_token, client_id=client_id
        )

    async def send_image(self, *, to, image_item, context_token, client_id):
        if self.fail_images:
            raise RuntimeError("iLink 503")
        self.order.append("image")
        self.images.append({"to": to, "item": image_item, "context_token": context_token})
        return {"ret": 0}


@pytest.fixture
def _fake_upload(monkeypatch):
    """Stand in for the CDN upload; records the bytes each picture carried."""
    uploaded: list[bytes] = []

    async def _upload(client, *, to_user_id, data):
        uploaded.append(data)
        return {"type": 2, "image_item": {"media": {"encrypt_query_param": "p"}}}

    monkeypatch.setattr("kiro_crew.weixin.turn_renderer.upload_image", _upload)
    monkeypatch.setattr("kiro_crew.weixin.turn_renderer._CHUNK_DELAY_S", 0)
    return uploaded


def _image_renderer(tmp_path, client, *, allowed=True, root=True):
    r = WeixinRenderer(
        client,
        "userA",
        WEIXIN_CAPABILITIES,
        ctx_store=ContextTokenStore(str(tmp_path)),
        account_id="acct1",
        uploads_allowed=allowed,
    )
    if root:
        r.authorize_upload_root(str(tmp_path))
    return r


def _render(r, text):
    async def go():
        await r.on_text_chunk(text)
        await r.on_done()

    asyncio.run(go())


@pytest.mark.parametrize("allowed, root", [(True, True), (False, True), (True, False)])
def test_an_inline_picture_is_sent_after_the_text_only_when_allowed(
    tmp_path, _fake_upload, allowed, root
):
    chart = tmp_path / "chart.png"
    chart.write_bytes(_PNG)
    client = ImageClient()
    renderer = _image_renderer(tmp_path, client, allowed=allowed, root=root)
    _render(renderer, f"Here:\n\n![c]({md_image_dest(chart)})")

    if allowed and root:
        assert [s["text"] for s in client.sent] == ["Here:"]
        assert client.order == ["text", "image"]
        assert _fake_upload == [_PNG]
        assert client.images[0]["to"] == "userA"
    else:
        assert [s["text"] for s in client.sent] == [f"Here:\n\n![c]({md_image_dest(chart)})"]
        assert client.images == [] and _fake_upload == []


def test_a_picture_outside_the_upload_root_keeps_its_path(tmp_path, _fake_upload):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(_PNG)
    client = ImageClient()
    r = _image_renderer(tmp_path, client, root=False)
    r.authorize_upload_root(str(root))
    _render(r, f"![c]({md_image_dest(outside)})")
    assert client.images == [] and _fake_upload == []
    assert md_image_dest(outside, angle_wrapped=True) in client.sent[0]["text"]


def test_a_picture_only_answer_sends_just_the_picture(tmp_path, _fake_upload):
    chart = tmp_path / "chart.png"
    chart.write_bytes(_PNG)
    client = ImageClient()
    _render(_image_renderer(tmp_path, client), f"![c]({md_image_dest(chart)})")
    assert client.sent == []
    assert client.order == ["image"]


def test_a_failed_picture_names_its_path(tmp_path, _fake_upload):
    chart = tmp_path / "chart.png"
    chart.write_bytes(_PNG)
    client = ImageClient(fail_images=True)
    _render(_image_renderer(tmp_path, client), f"Here:\n\n![c]({md_image_dest(chart)})")
    assert client.sent[0]["text"] == "Here:"
    assert "未能发送" in client.sent[1]["text"] and str(chart) in client.sent[1]["text"]


def test_a_lost_failure_report_after_a_delivered_answer_does_not_fail_the_turn(
    tmp_path, _fake_upload
):
    chart = tmp_path / "chart.png"
    chart.write_bytes(_PNG)
    client = ImageClient(fail_images=True)
    working = client.send_message

    async def _text_once(**kw):
        if client.sent:
            raise RuntimeError("weixin 503")
        return await working(**kw)

    client.send_message = _text_once
    _render(_image_renderer(tmp_path, client), f"Here:\n\n![c]({md_image_dest(chart)})")
    assert [s["text"] for s in client.sent] == ["Here:"]


def test_a_failed_picture_only_answer_still_fails_when_its_report_is_lost(tmp_path, _fake_upload):
    """Nothing of the answer landed, so the turn must not pass as delivered."""
    chart = tmp_path / "chart.png"
    chart.write_bytes(_PNG)
    client = ImageClient(fail_images=True)

    async def _down(**_kw):
        raise RuntimeError("weixin 503")

    client.send_message = _down
    with pytest.raises(RuntimeError):
        _render(_image_renderer(tmp_path, client), f"![c]({md_image_dest(chart)})")


@pytest.mark.parametrize("restricted", [False, True])
def test_dispatcher_binds_the_session_cwd_and_honours_the_upload_ceiling(
    tmp_path, monkeypatch, _fake_upload, restricted
):
    async def _ceiling(*_args, **_kwargs):
        return restricted

    monkeypatch.setattr("kiro_crew.weixin.transport_dispatch.uploads_restricted", _ceiling)
    chart = tmp_path / "chart.png"
    chart.write_bytes(_PNG)
    provider = FakeProvider(f"Plotted.\n\n![chart]({md_image_dest(chart)})")
    provider.cwd = str(tmp_path)
    d, _, _ = _make(tmp_path, provider=provider)
    client = ImageClient()
    d.client = client

    asyncio.run(d.handle_message(_msg("plot it")))

    if restricted:
        assert [s["text"] for s in client.sent] == [f"Plotted.\n\n![chart]({md_image_dest(chart)})"]
        assert client.images == []
    else:
        assert [s["text"] for s in client.sent] == ["Plotted."]
        assert _fake_upload == [_PNG]


def test_dispatcher_admits_the_sessions_own_scratch_but_not_another(
    tmp_path, monkeypatch, _fake_upload
):
    """The provider's $KIROCREW_SCRATCH sits outside its cwd and still uploads;
    another runtime's allocation beside it keeps its path."""
    from kiro_crew import agent_scratch

    async def _open(*_args, **_kwargs):
        return False

    monkeypatch.setattr("kiro_crew.weixin.transport_dispatch.uploads_restricted", _open)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.delenv("KIROCREW_SCRATCH_ROOT", raising=False)
    cwd = tmp_path / "project"
    cwd.mkdir()
    mine = agent_scratch.allocate_scratch("runtime")
    other = agent_scratch.allocate_scratch("runtime")
    shot = mine / "shot.png"
    shot.write_bytes(_PNG)
    foreign = other / "shot.png"
    foreign.write_bytes(_PNG + b"\0")
    provider = FakeProvider(
        f"Done.\n\n![a]({md_image_dest(shot)})\n\n![b]({md_image_dest(foreign)})"
    )
    provider.cwd = str(cwd)
    provider.work_scratch_dir = mine
    d, _, _ = _make(tmp_path, provider=provider)
    client = ImageClient()
    d.client = client

    asyncio.run(d.handle_message(_msg("screenshot it")))

    assert _fake_upload == [_PNG]
    assert len(client.sent) == 1
    assert (
        md_image_dest(foreign, angle_wrapped=True) in client.sent[0]["text"]
        and md_image_dest(shot, angle_wrapped=True) not in client.sent[0]["text"]
    )


@pytest.mark.asyncio
async def test_a_unified_dms_durable_incognito_withholds_pictures_after_a_restart(
    tmp_path, session_map
):
    """Under ``dm_scope="unified"`` a Weixin DM runs on the ``unified:<agent>`` key
    every surface shares, so an ``!incognito`` saved from another channel governs
    this reply too. After a restart only the durable map row records it, and the
    upload ceiling still withholds pictures."""
    from kiro_crew.messaging import privacy_mode
    from kiro_crew.messaging.link import build_dm_session_key

    key = build_dm_session_key("weixin", "kirocrew", "userA", dm_scope="unified")
    written = session_map()
    written.set_flag(key, privacy_mode.MODE_INCOGNITO, True)
    await _land_on_disk(written)
    privacy_mode.reset()  # the restart: the trackers start empty, the row is on disk
    d, _, _ = _make(tmp_path)
    d.sessions = _Sessions(session_map())
    try:
        assert await d._uploads_restricted(key) is True
    finally:
        privacy_mode.reset()


@pytest.mark.parametrize("mark", ["mark_incognito", "mark_temporary"])
def test_a_restricted_session_persists_no_row_and_no_title(tmp_path, mark):
    """The dispatcher reads the privacy modes, so its only transcript writer honours
    them: a restricted conversation leaves no row and no title behind."""
    from kiro_crew.messaging import privacy_mode

    class Log:
        def __init__(self):
            self.rows: list[tuple[str, str]] = []
            self.titles: list[str] = []

        def append(self, key, role, text, agent=None, mid=None, ingested_images=()):
            self.rows.append((role, text))

        def set_title(self, key, title):
            self.titles.append(title)

    d, _, _ = _make(tmp_path)
    d.conv_log = Log()
    getattr(privacy_mode, mark)("weixin:dm:userA")
    try:
        d._persist_turn("weixin:dm:userA", "keep this private", "ok", True)
        assert d.conv_log.rows == [] and d.conv_log.titles == []
        d._persist_turn("weixin:dm:userB", "an ordinary turn", "ok", True)
        assert d.conv_log.rows == [("user", "an ordinary turn"), ("assistant", "ok")]
        assert d.conv_log.titles == ["an ordinary turn"]
    finally:
        privacy_mode.reset()


def test_a_picture_row_names_a_copy_kept_with_the_session(tmp_path, monkeypatch):
    """The user row names a stored copy, not the temp file the turn deletes."""
    from kiro_crew.chat_attachments import attachments_dir
    from kiro_crew.history import ConversationLog
    from kiro_crew.weixin import attachments as weixin_attachments

    async def _download(*_a, **_kw) -> bytes:
        return _PNG

    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    monkeypatch.setattr(weixin_attachments, "download_media", _download)
    log = ConversationLog(base_dir=tmp_path / "sessions")
    d, _, _ = _make(tmp_path)
    d.conv_log = log

    asyncio.run(d.handle_message(_media_msg(text="look")))

    key = d._session_key("userA")
    path = log._path(key)
    user_text = next(r["content"] for r in log.read_messages(key) if r.get("role") == "user")
    store = attachments_dir(path.parent, path.stem)
    assert store.is_dir(), user_text
    (stored,) = store.iterdir()
    assert user_text.splitlines() == ["look", f"![image]({md_image_dest(stored)})"], user_text
