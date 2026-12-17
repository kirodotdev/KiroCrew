"""Channel-neutral extraction of local file references from an outbound reply.

Focused on the guarantees a transport depends on:

* a reference inside a code fence is literal text and is never extracted
* only an absolute path to a real, non-sensitive, non-symlinked regular file
  whose LEADING BYTES are a raster can become an upload
* every reference that cannot be sent produces a reason, and keeps its markup so
  the path stays visible in the message
* the rewritten text loses the markup and nothing else
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import os
import sys
import tempfile
from pathlib import Path

import pytest
from image_destination_helpers import bare_destination, md_bare_image_dest, md_image_dest
from redaction_structured_cases import github_classic
from source_corpus import parsed_candidates

from conftest import requires_symlinks
from kiro_crew import image_artifacts
from kiro_crew.messaging import outbound_files
from kiro_crew.messaging.outbound_files import (
    REASON_MISSING,
    REASON_NOT_ABSOLUTE,
    REASON_NOT_RASTER,
    REASON_OVER_BYTE_BUDGET,
    REASON_OVER_FILE_BYTES,
    REASON_OVER_FILE_CAP,
    REASON_SENSITIVE,
    REASON_SYMLINK,
    REASON_UNREADABLE,
    ApprovedRoot,
    ExtractLimits,
    OutboundFile,
    Rejection,
    approved_roots,
    containing_root,
    extract_local_refs,
    extract_local_refs_off_loop,
    is_remote_destination,
    iter_local_refs,
    local_destination,
    md_destination,
    protected_ref_spans,
    strip_url_syntax,
    unescape_md,
)
from kiro_crew.messaging.raster import SNIFF_BYTES, sniff_raster_mime
from kiro_crew.messaging.split import iter_fence_spans

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
_GIF = b"GIF89a" + b"\x00" * 32
_BMP = b"BM" + b"\x00" * 32
_WEBP = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"\x00" * 16


def _png(tmp_path: Path, name: str = "shot.png", body: bytes = _PNG) -> Path:
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(body)
    return p


class TestExtraction:
    def test_a_lone_image_becomes_a_file_and_leaves_no_markup(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        result = extract_local_refs(f"Here it is:\n\n![The chart]({md_image_dest(p)})\n\nDone.")

        assert [f.path for f in result.files] == [str(p)]
        assert result.files[0].alt == "The chart"
        assert result.files[0].mime == "image/png"
        assert result.files[0].data == _PNG
        assert result.files[0].size_bytes == p.stat().st_size
        assert result.rejections == []
        # The image line is gone, and so is the blank line that would otherwise
        # double up where it sat.
        assert result.rewritten_text == "Here it is:\n\nDone."

    def test_every_image_in_the_message_is_extracted(self, tmp_path: Path) -> None:
        first = _png(tmp_path, "a.png")
        second = _png(tmp_path, "b.png", _JPEG)
        result = extract_local_refs(
            f"one\n\n![a]({md_image_dest(first)})\n\n![b]({md_image_dest(second)})\n\ntwo"
        )

        assert [f.path for f in result.files] == [str(first), str(second)]
        assert [f.mime for f in result.files] == ["image/png", "image/jpeg"]
        assert result.rewritten_text == "one\n\ntwo"

    def test_two_images_on_one_line_are_both_seen(self, tmp_path: Path) -> None:
        """A destination pattern that swallows to end-of-line loses the second."""
        first = _png(tmp_path, "a.png")
        second = _png(tmp_path, "b.png")
        result = extract_local_refs(f"![a]({md_image_dest(first)}) ![b]({md_image_dest(second)})")

        assert [f.path for f in result.files] == [str(first), str(second)]
        # The line held both images and the space between them, so nothing of it
        # remains to send.
        assert result.rewritten_text == ""

    @pytest.mark.parametrize(
        "body,mime",
        [
            (_PNG, "image/png"),
            (_JPEG, "image/jpeg"),
            (_GIF, "image/gif"),
            (_BMP, "image/bmp"),
            (_WEBP, "image/webp"),
        ],
    )
    def test_every_raster_type_is_accepted(self, tmp_path: Path, body: bytes, mime: str) -> None:
        p = _png(tmp_path, "f.png", body)
        result = extract_local_refs(f"![x]({md_image_dest(p)})")
        assert [f.mime for f in result.files] == [mime]

    def test_the_type_comes_from_the_bytes_not_the_extension(self, tmp_path: Path) -> None:
        """A PNG saved as .txt is still a PNG, and is sent as one."""
        p = _png(tmp_path, "notes.txt", _PNG)
        result = extract_local_refs(f"![x]({md_image_dest(p)})")
        assert [f.mime for f in result.files] == ["image/png"]

    def test_alt_text_is_unescaped_and_kept(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        result = extract_local_refs(rf"![Revenue \[Q1\]]({md_image_dest(p)})")
        assert result.files[0].alt == "Revenue [Q1]"

    def test_an_empty_alt_is_empty_not_missing(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        result = extract_local_refs(f"![]({md_image_dest(p)})")
        assert result.files[0].alt == ""

    def test_no_images_returns_the_text_untouched(self) -> None:
        text = "just prose, and a [link](https://example.com)"
        assert extract_local_refs(text).rewritten_text == text

    def test_empty_text_is_handled(self) -> None:
        result = extract_local_refs("")
        assert result.rewritten_text == ""
        assert result.files == [] and result.rejections == []

    def test_remote_urls_are_left_alone_without_a_rejection(self) -> None:
        text = "![a](https://example.com/x.png) ![b](data:image/png;base64,AAAA) ![c](//cdn/x.png)"
        result = extract_local_refs(text)
        assert result.files == []
        assert result.rejections == []
        assert result.rewritten_text == text

    def test_unclosed_markup_is_left_alone(self, tmp_path: Path) -> None:
        text = f"![a]({md_image_dest(tmp_path / 'shot.png')}"
        result = extract_local_refs(text)
        assert result.files == [] and result.rejections == []
        assert result.rewritten_text == text

    @pytest.mark.parametrize("slashes,escaped", [(1, True), (2, False), (3, True), (4, False)])
    def test_backslash_parity_controls_image_markers(
        self, tmp_path: Path, slashes: int, escaped: bool
    ) -> None:
        from kiro_crew.messaging.outbound_files import open_ref_start

        path = _png(tmp_path)
        prefix = "\\" * slashes
        text = prefix + f"![x]({md_image_dest(path)})"
        result = extract_local_refs(text)
        assert bool(result.files) is not escaped
        assert result.rewritten_text == (text if escaped else prefix)
        assert open_ref_start(prefix + "![x](/tmp/open") == (None if escaped else slashes)


class TestDestinationForms:
    """Destination shapes markdown allows, each reaching the filesystem intact."""

    def test_balanced_parens_in_the_filename(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with bare_destination(tmp_path, "screenshot(1).png") as destination:
            p = destination.filesystem_path
            p.write_bytes(_PNG)
            monkeypatch.setattr(outbound_files, "local_destination", lambda _dest: p)
            result = extract_local_refs(f"![x]({md_bare_image_dest(destination.logical_path)})")
        assert [f.path for f in result.files] == [str(p)]

    def test_angle_wrapped_path_with_spaces(self, tmp_path: Path) -> None:
        p = _png(tmp_path, "generated images/chart.png")
        result = extract_local_refs(f"![x](<{md_image_dest(p, angle_wrapped=True)}>)")
        assert [f.path for f in result.files] == [str(p)]

    def test_title_suffix_is_not_part_of_the_path(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        result = extract_local_refs(f'![x]({md_image_dest(p)} "a title")')
        assert [f.path for f in result.files] == [str(p)]
        assert result.rewritten_text == ""

    def test_query_and_fragment_are_stripped(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        result = extract_local_refs(f"![x]({md_image_dest(p)}?v=2#top)")
        assert [f.path for f in result.files] == [str(p)]

    def test_file_uri_is_accepted(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        result = extract_local_refs(f"![x]({md_image_dest(f'file://{p}')})")
        assert [f.path for f in result.files] == [str(p)]

    def test_a_windows_file_uri_keeps_its_drive(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """``file:///C:/...``, what ``Path.as_uri()`` writes on Windows, names ``C:/...``.

        Cutting the scheme alone leaves the drive-less ``/C:/...``. A share is not rewritten.
        """
        from kiro_crew import file_uri

        monkeypatch.setattr(file_uri, "IS_WINDOWS", True)
        assert strip_url_syntax("file:///C:/x/y.png?a=1") == "C:/x/y.png"
        assert strip_url_syntax("file:////server/share/y.png") == "//server/share/y.png"

    def test_the_walker_is_the_one_image_artifacts_uses(self) -> None:
        """Both directions share this parser, so it stays exercised from here too."""
        assert md_destination("/tmp/screenshot(1).png)") == "/tmp/screenshot(1).png"
        assert md_destination(r"C:\Users\me\shot.png)") == r"C:\Users\me\shot.png"
        assert md_destination("/tmp/a.png") is None
        for control in "\n\r\0\x1f\x7f":
            assert md_destination(f"/tmp/a{control}b.png)") is None
        assert unescape_md(r"a \[b\]") == "a [b]"

    def test_normalization_is_shared_with_image_artifacts(self) -> None:
        """One normalizer, so the two directions cannot disagree on a path."""
        assert image_artifacts.strip_url_syntax is strip_url_syntax
        assert image_artifacts.local_destination is local_destination
        # The PREDICATE, not the prefix tuple: `//` reads as a protocol-relative
        # URL or as a UNC path depending on the host and the path, and a second
        # copy of that decision is how one direction starts treating a
        # destination the other calls local as remote.
        assert image_artifacts.is_remote_destination is is_remote_destination
        assert strip_url_syntax("file:///tmp/a.png?v=2#top") == "/tmp/a.png"
        assert local_destination("./rel.png") is None


class TestStripUrlSyntaxExtendedLengthPath:
    r"""A Windows extended-length path (``\\?\...``) survives
    ``strip_url_syntax`` intact.

    ``os.readlink`` returns a symlink target in this form. Its ``?`` belongs to
    the ``\\?\`` prefix, not to a query string, so the query/fragment split does
    not run on it and the full path reaches the UNC gate. See
    ``hooks.validate_file_path`` for the same fold.
    """

    _LOCAL = "\\\\?\\C:\\Users\\me\\pic.png"  # \\?\C:\Users\me\pic.png
    _LOCAL_LOWER = "\\\\?\\c:\\users\\me\\pic.png"  # \\?\c:\users\me\pic.png
    _SHARE = "\\\\?\\UNC\\server\\share\\x.png"  # \\?\UNC\server\share\x.png
    _DEVICE = "\\\\.\\PhysicalDrive0"  # \\.\PhysicalDrive0
    _OBJNS = "\\\\?\\GLOBALROOT\\Device\\HarddiskVolume1\\x.png"

    def test_query_and_fragment_stripping_still_works(self) -> None:
        """The load-bearing behaviour is preserved: a URL-shaped destination
        still loses its query and fragment (this is why the split exists)."""
        assert strip_url_syntax("file:///tmp/a.png?v=2#top") == "/tmp/a.png"
        assert strip_url_syntax("/tmp/a.png#frag") == "/tmp/a.png"
        assert strip_url_syntax("C:/x/y.png?a=1") == "C:/x/y.png"

    def test_extended_length_local_path_survives_the_strip(self) -> None:
        """An extended-length local path is returned whole, not split at ``?``."""
        assert strip_url_syntax(self._LOCAL) == self._LOCAL
        assert strip_url_syntax(self._LOCAL_LOWER) == self._LOCAL_LOWER

    def test_extended_length_share_form_survives_and_stays_refused(self) -> None:
        r"""SECURITY: the ``\\?\UNC\...`` share form and the other extended
        namespaces are returned whole AND remain UNC-shaped, so the UNC gate
        refuses them. Asserted directly, because a strip that mangled them into a
        non-share shape would let a share reach the filesystem.
        """
        from kiro_crew.hooks import is_unc_shape

        for raw in (self._SHARE, self._DEVICE, self._OBJNS):
            assert strip_url_syntax(raw) == raw, f"strip mangled {raw!r}"
            assert is_unc_shape(strip_url_syntax(raw)) is True, f"share form slipped: {raw!r}"

    def test_local_destination_refuses_the_share_form_end_to_end(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """End-to-end on a simulated Windows host: the surviving share form is
        refused by ``local_destination`` (no ``Path`` is constructed for it)."""
        from kiro_crew.messaging import outbound_files as module

        monkeypatch.setattr(module, "os", type("OS", (), {"name": "nt"})(), raising=False)
        monkeypatch.setattr(module, "unc_probe_allowed", lambda raw: False, raising=False)
        monkeypatch.setattr(
            module, "Path", lambda raw: pytest.fail(f"path constructed for share: {raw}")
        )
        assert module.local_destination(self._SHARE) is None


class TestUncDestinationIsNotARemoteUrl:
    r"""``//host/share/...`` is a UNC path on Windows, not a protocol-relative URL.

    A markdown destination cannot carry the backslash spelling of one: a
    CommonMark parser drops a backslash before ASCII punctuation, so
    ``chat_attachments._posix_separators`` writes a stored Windows destination
    with forward slashes. On a roaming profile, where the data home is itself a
    share, that produces ``//fileserver/home/me/.kiro/crew/...`` -- a string the
    bare ``//`` prefix test read as remote, so the scan returned nothing for a
    file this gateway had written itself.

    Every spelling here is forward-slash and ``peek_data_home`` is patched, for the
    reason the UNC-gate tests already give: ``normcase``/``normpath`` leave
    ``//host/...`` intact on POSIX, so the purely lexical gate answers the same on
    the Linux CI box as on Windows. The real ``unc_probe_allowed`` is used rather
    than a stub, because the whole claim is that the allowlist already in place is
    what separates the two readings.
    """

    _UNC_HOME = "//fileserver/home/me/.kiro/crew"
    _STORED = f"{_UNC_HOME}/sessions/chat-1.attachments/{'0' * 16}-shot.png"

    @pytest.fixture
    def windows_with_a_unc_data_home(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from kiro_crew.messaging import outbound_files as module

        monkeypatch.setattr(module, "os", type("OS", (), {"name": "nt"})(), raising=False)
        monkeypatch.setattr("kiro_crew.config.paths.peek_data_home", lambda: Path(self._UNC_HOME))

    def test_a_stored_unc_attachment_is_a_local_reference(
        self, windows_with_a_unc_data_home: None
    ) -> None:
        assert is_remote_destination(self._STORED) is False
        assert [ref.dest for ref in iter_local_refs(f"![s]({self._STORED})")] == [self._STORED]

    def test_a_share_outside_the_gateways_own_directories_stays_remote(
        self, windows_with_a_unc_data_home: None
    ) -> None:
        """The reclassification borrows the filesystem gate's allowlist, so an
        attacker-chosen host is refused here exactly as it is there -- no new SMB
        probe is reachable through a destination this admits."""
        assert is_remote_destination("//evil/share/x.png") is True
        assert iter_local_refs("![s](//evil/share/x.png)") == []
        assert is_remote_destination("//fileserver/other/x.png") is True

    def test_a_url_is_still_remote_on_windows(self, windows_with_a_unc_data_home: None) -> None:
        for dest in (
            "https://example.com/x.png",
            "http://example.com/x.png",
            "HTTPS://Example.com/x.png",
            "data:image/png;base64,AAAA",
        ):
            assert is_remote_destination(dest) is True

    def test_posix_keeps_every_double_slash_destination_remote(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A UNC path does not exist on POSIX, so ``//`` there can only be a URL."""
        from kiro_crew.messaging import outbound_files as module

        monkeypatch.setattr(module, "os", type("OS", (), {"name": "posix"})(), raising=False)
        monkeypatch.setattr("kiro_crew.config.paths.peek_data_home", lambda: Path(self._UNC_HOME))
        assert is_remote_destination(self._STORED) is True
        assert iter_local_refs(f"![s]({self._STORED})") == []

    def test_an_ordinary_path_never_reaches_the_unc_question(self) -> None:
        assert is_remote_destination("/tmp/a.png") is False
        assert is_remote_destination(r"C:\Users\me\a.png") is False

    def test_the_inline_classifier_resolves_no_home_per_call(
        self, windows_with_a_unc_data_home: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The scan must stay free of home resolution, because it runs ON the loop.

        ``telegram.renderer._rotate_on_length`` calls ``protected_ref_spans``
        INLINE rather than through ``asyncio.to_thread``, and says why: the scan
        costs 7-15 us/KB, against a 145-650 us thread hop. That trade is only
        sound while the scan is pure string work. Routing it through
        ``unc_probe_allowed`` put the data-home accessor in it, and with
        ``KIROCREW_HOME`` set that accessor resolves the override on every call
        -- an SMB round-trip on the very roaming profile this feature targets.

        Asserted on CALLS to the accessor, not on elapsed time: a timing
        assertion would be a flake, and the contract being defended is
        structural. Red before the memo: one accessor call per classification.
        """
        calls: list[int] = []
        real_home = Path(self._UNC_HOME)

        def counting_data_home() -> Path:
            calls.append(1)
            return real_home

        monkeypatch.setattr("kiro_crew.config.paths.peek_data_home", counting_data_home)
        text = f"![shot]({self._STORED})"
        # Prime whatever this configuration is allowed to resolve once, so the
        # count below is per-call cost rather than first-touch cost.
        assert protected_ref_spans(text)
        calls.clear()

        for _ in range(5):
            assert protected_ref_spans(text)

        assert calls == []


class TestOutboundSecurity:
    def test_untrusted_windows_unc_is_rejected_before_path_construction(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.messaging import outbound_files as module

        monkeypatch.setattr(module, "os", type("OS", (), {"name": "nt"})(), raising=False)
        monkeypatch.setattr(
            module, "is_unc_shape", lambda raw: raw.startswith(("//", "\\\\")), raising=False
        )
        monkeypatch.setattr(module, "unc_probe_allowed", lambda raw: False, raising=False)
        monkeypatch.setattr(module, "Path", lambda raw: pytest.fail(f"path constructed: {raw}"))

        assert module.local_destination("file:////attacker/share/a.png") is None

    def test_credential_in_raster_metadata_is_rejected(self, tmp_path: Path) -> None:
        p = _png(tmp_path, body=_PNG + b"tEXtComment\0" + _synth_token().encode())
        text = f"![x]({md_image_dest(p)})"

        result = extract_local_refs(text)

        assert result.files == []
        assert result.rewritten_text == text
        assert result.rejections[0].reason == REASON_SENSITIVE

    def test_a_payload_scan_failure_rejects_the_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A scan that cannot answer refuses, and refuses without raising.

        Both halves matter and they pull in opposite directions. Fail-closed is
        why the answer is a rejection: bytes whose safety is unknown stay on the
        host. Not raising is the other half of the contract -- ``extract_local_refs``
        must return even when nothing about an attachment can be decided, so the
        reply still goes out carrying the markup instead of dying with it. A
        composed host whose credential policy fails to load arrives here.
        """
        from kiro_crew.messaging import outbound_files as module

        p = _png(tmp_path)
        text = f"![x]({md_image_dest(p)})"

        def fail(_raw: bytes) -> bool:
            raise RuntimeError("scanner unavailable")

        monkeypatch.setattr(module, "binary_content_is_flagged", fail, raising=True)
        result = extract_local_refs(text)

        assert result.files == []
        assert result.rewritten_text == text
        assert result.rejections[0].reason == REASON_SENSITIVE


class TestFences:
    """An image inside a code fence is documentation, not a picture to send."""

    def test_code_images_are_literal(self, tmp_path: Path) -> None:
        m = f"![x]({md_image_dest(_png(tmp_path))})"
        cases = (f"    {m}", f"\t{m}", f"~~~\n`\n~~~\n`{m}`\n``example\n{m}\n``")
        for text in cases:
            result = extract_local_refs(text)
            assert result.files == [] and result.rejections == []
            assert result.rewritten_text == text

    def test_tilde_fenced_image_is_literal(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        text = f"~~~\n![x]({md_image_dest(p)})\n~~~"
        result = extract_local_refs(text)
        assert result.files == []
        assert result.rewritten_text == text

    def test_a_shorter_run_does_not_close_a_longer_fence(self, tmp_path: Path) -> None:
        """A ``` line inside a ````diff block is content, not a closer."""
        p = _png(tmp_path)
        text = f"````diff\n```\n![x]({md_image_dest(p)})\n```\n````"
        result = extract_local_refs(text)
        assert result.files == []
        assert result.rewritten_text == text

    def test_a_longer_run_does_close_a_shorter_fence(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        text = f"```\ncode\n`````\n![x]({md_image_dest(p)})"
        result = extract_local_refs(text)
        assert [f.path for f in result.files] == [str(p)]

    def test_a_tilde_run_does_not_close_a_backtick_fence(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        text = f"```\n~~~\n![x]({md_image_dest(p)})\n```"
        result = extract_local_refs(text)
        assert result.files == []

    def test_an_unclosed_fence_swallows_the_rest_of_the_message(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        text = f"```python\nprint(1)\n![x]({md_image_dest(p)})"
        result = extract_local_refs(text)
        assert result.files == []
        assert result.rewritten_text == text

    def test_inline_backticks_in_prose_are_not_a_fence(self, tmp_path: Path) -> None:
        """``` with an info string containing a backtick is prose about fencing."""
        p = _png(tmp_path)
        text = f"``` `x` ```\n![x]({md_image_dest(p)})"
        result = extract_local_refs(text)
        assert [f.path for f in result.files] == [str(p)]

    def test_four_space_indent_is_not_a_fence_opener(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        text = f"    ```\n![x]({md_image_dest(p)})"
        result = extract_local_refs(text)
        assert [f.path for f in result.files] == [str(p)]

    def test_an_image_after_a_closed_fence_is_extracted(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        result = extract_local_refs(f"```\ncode\n```\n\n![x]({md_image_dest(p)})")
        assert [f.path for f in result.files] == [str(p)]
        assert result.rewritten_text == "```\ncode\n```"


class TestRejections:
    """Nothing is dropped in silence, and rejected markup stays in the text."""

    def test_relative_paths_are_rejected(self) -> None:
        text = "![x](./shot.png)"
        result = extract_local_refs(text)
        assert result.files == []
        assert result.rejections[0].reason == REASON_NOT_ABSOLUTE
        assert result.rejections[0].dest == "./shot.png"
        assert result.rewritten_text == text  # the path stays visible

    def test_a_missing_file_is_rejected(self, tmp_path: Path) -> None:
        result = extract_local_refs(f"![x]({md_image_dest(tmp_path / 'gone.png')})")
        assert result.files == []
        assert result.rejections[0].reason == REASON_MISSING

    def test_a_sensitive_path_is_rejected(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The credential denylist applies to an upload exactly as to a read."""
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        secret = _png(tmp_path, ".aws/credentials.png")
        result = extract_local_refs(f"![x]({md_image_dest(secret)})")
        assert result.files == []
        assert result.rejections[0].reason == REASON_SENSITIVE

    @pytest.mark.skipif(sys.platform == "win32", reason="symlinks need elevation on Windows")
    @pytest.mark.parametrize("exists", [True, False])
    def test_sensitive_parent_alias_is_denied_before_metadata(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exists: bool
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        sensitive, root = tmp_path / ".aws", tmp_path / "workspace"
        sensitive.mkdir()
        root.mkdir()
        target = sensitive / "credentials.png"
        if exists:
            target.write_bytes(_PNG)
        (root / "alias").symlink_to(sensitive, target_is_directory=True)
        result = extract_local_refs(
            f"![x]({md_image_dest(root / 'alias' / target.name)})", within_root=root
        )
        assert result.files == []
        assert result.rejections[0].reason == REASON_SENSITIVE

    @pytest.mark.skipif(
        sys.platform == "win32", reason="symlink creation needs elevation on Windows"
    )
    def test_a_symlink_is_rejected_rather_than_resolved(self, tmp_path: Path) -> None:
        """The path handed to a transport must name the file that was validated."""
        real = _png(tmp_path, "real.png")
        link = tmp_path / "link.png"
        link.symlink_to(real)
        result = extract_local_refs(f"![x]({md_image_dest(link)})")
        assert result.files == []
        assert result.rejections[0].reason == REASON_SYMLINK

    def test_a_hardlinked_inode_is_rejected(self, tmp_path: Path) -> None:
        """A second name on the inode means the read gate cannot vouch for it."""
        real = _png(tmp_path, "real.png")
        os.link(real, tmp_path / "second.png")
        result = extract_local_refs(f"![x]({md_image_dest(real)})")
        assert result.files == []
        assert result.rejections[0].reason == REASON_UNREADABLE

    def test_a_directory_is_rejected(self, tmp_path: Path) -> None:
        target = tmp_path / "pics.png"
        target.mkdir()
        result = extract_local_refs(f"![x]({md_image_dest(target)})")
        assert result.files == []
        assert result.rejections[0].reason == REASON_MISSING

    def test_a_non_raster_behind_an_image_extension_is_rejected(self, tmp_path: Path) -> None:
        """The CWE-434 case: the extension claims PNG, the bytes are a script."""
        p = _png(tmp_path, "payload.png", b"#!/bin/sh\nrm -rf /\n")
        result = extract_local_refs(f"![x]({md_image_dest(p)})")
        assert result.files == []
        assert result.rejections[0].reason == REASON_NOT_RASTER

    def test_svg_is_rejected(self, tmp_path: Path) -> None:
        """SVG is scriptable markup, not a raster."""
        p = _png(tmp_path, "chart.svg", b'<svg xmlns="http://www.w3.org/2000/svg"></svg>')
        result = extract_local_refs(f"![x]({md_image_dest(p)})")
        assert result.files == []
        assert result.rejections[0].reason == REASON_NOT_RASTER

    def test_riff_that_is_not_webp_is_rejected(self, tmp_path: Path) -> None:
        p = _png(tmp_path, "a.webp", b"RIFF" + b"\x00\x00\x00\x00" + b"WAVE" + b"\x00" * 16)
        result = extract_local_refs(f"![x]({md_image_dest(p)})")
        assert result.files == []

    def test_a_rejected_file_does_not_block_a_good_one(self, tmp_path: Path) -> None:
        good = _png(tmp_path, "good.png")
        result = extract_local_refs(f"![a](./bad.png)\n\n![b]({md_image_dest(good)})")
        assert [f.path for f in result.files] == [str(good)]
        assert len(result.rejections) == 1
        assert "./bad.png" in result.rewritten_text


class TestCaps:
    def test_the_file_count_is_capped_with_one_aggregate_reason(self, tmp_path: Path) -> None:
        paths = [_png(tmp_path, f"{i}.png") for i in range(4)]
        text = "\n\n".join(f"![{i}]({md_image_dest(p)})" for i, p in enumerate(paths))
        result = extract_local_refs(text, limits=ExtractLimits(max_files=2))

        assert [f.path for f in result.files] == [str(paths[0]), str(paths[1])]
        assert [r.reason for r in result.rejections] == [REASON_OVER_FILE_CAP]
        assert str(result.rejections[0]) == (
            "[2 more file reference(s) not sent — limit 2 per message]"
        )
        # Over-cap markup is untouched, so the paths are still readable.
        assert md_image_dest(paths[2], angle_wrapped=True) in result.rewritten_text
        assert md_image_dest(paths[3], angle_wrapped=True) in result.rewritten_text

    def test_unreadable_references_consume_the_count_budget(self, tmp_path: Path) -> None:
        """Otherwise a reply full of bad paths does unbounded filesystem work."""
        good = _png(tmp_path, "good.png")
        text = "\n".join(["![a](./one.png)", "![b](./two.png)", f"![c]({md_image_dest(good)})"])
        result = extract_local_refs(text, limits=ExtractLimits(max_files=2))

        assert result.files == []
        assert len(result.rejections) == 3  # two reasons + the aggregate

    def test_the_byte_budget_stops_at_the_file_that_would_exceed_it(self, tmp_path: Path) -> None:
        first = _png(tmp_path, "a.png")
        second = _png(tmp_path, "b.png")
        budget = first.stat().st_size + second.stat().st_size - 1
        result = extract_local_refs(
            f"![a]({md_image_dest(first)})\n\n![b]({md_image_dest(second)})",
            limits=ExtractLimits(max_total_bytes=budget),
        )

        assert [f.path for f in result.files] == [str(first)]
        assert result.rejections[0].reason == REASON_OVER_BYTE_BUDGET
        assert md_image_dest(second, angle_wrapped=True) in result.rewritten_text

    def test_a_later_smaller_file_still_fits(self, tmp_path: Path) -> None:
        big = _png(tmp_path, "big.png", _PNG + b"\x00" * 200)
        small = _png(tmp_path, "small.png")
        result = extract_local_refs(
            f"![a]({md_image_dest(big)})\n\n![b]({md_image_dest(small)})",
            limits=ExtractLimits(max_total_bytes=big.stat().st_size - 1),
        )

        assert [f.path for f in result.files] == [str(small)]
        assert len(result.rejections) == 1

    def test_a_per_file_cap_rejects_and_keeps_the_markup(self, tmp_path: Path) -> None:
        """A channel with a low ceiling must not have to drop a stripped file."""
        big = _png(tmp_path, "big.png", _PNG + b"\x00" * 200)
        small = _png(tmp_path, "small.png")
        result = extract_local_refs(
            f"![a]({md_image_dest(big)})\n\n![b]({md_image_dest(small)})",
            limits=ExtractLimits(max_file_bytes=small.stat().st_size),
        )

        assert [f.path for f in result.files] == [str(small)]
        assert [r.reason for r in result.rejections] == [REASON_OVER_FILE_BYTES]
        # The reference stays in the text, so the path is still visible.
        assert md_image_dest(big, angle_wrapped=True) in result.rewritten_text
        assert md_image_dest(small, angle_wrapped=True) not in result.rewritten_text

    def test_the_per_file_cap_names_itself_not_the_budget(self, tmp_path: Path) -> None:
        """The tighter bound owns the reason, so a caller knows which to change."""
        p = _png(tmp_path, "big.png", _PNG + b"\x00" * 200)
        result = extract_local_refs(
            f"![x]({md_image_dest(p)})", limits=ExtractLimits(max_file_bytes=8)
        )
        assert result.rejections[0].reason == REASON_OVER_FILE_BYTES
        assert "per-file limit" in result.rejections[0].detail

    def test_the_budget_still_owns_its_own_reason(self, tmp_path: Path) -> None:
        """A per-file cap above the remaining budget must not steal the reason."""
        p = _png(tmp_path, "big.png", _PNG + b"\x00" * 200)
        result = extract_local_refs(
            f"![x]({md_image_dest(p)})",
            limits=ExtractLimits(max_total_bytes=8, max_file_bytes=1024),
        )
        assert result.rejections[0].reason == REASON_OVER_BYTE_BUDGET

    def test_no_per_file_cap_leaves_behaviour_unchanged(self, tmp_path: Path) -> None:
        big = _png(tmp_path, "big.png", _PNG + b"\x00" * 200)
        default = extract_local_refs(f"![x]({md_image_dest(big)})")
        explicit_none = extract_local_refs(f"![x]({md_image_dest(big)})", limits=ExtractLimits())
        assert default == explicit_none
        assert [f.path for f in default.files] == [str(big)]
        assert default.rejections == []

    def test_the_defaults_are_the_documented_ones(self) -> None:
        lim = ExtractLimits()
        assert lim.max_files == 12
        assert lim.max_total_bytes == 64 * 1024 * 1024
        assert lim.max_file_bytes is None


class TestRewrite:
    def test_an_inline_remainder_survives(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        result = extract_local_refs(f"See ![x]({md_image_dest(p)}) for the numbers.")
        assert result.rewritten_text == "See  for the numbers."

    def test_a_message_that_was_only_an_image_becomes_empty(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        result = extract_local_refs(f"![x]({md_image_dest(p)})")
        assert result.rewritten_text == ""
        assert len(result.files) == 1

    def test_a_trailing_image_leaves_no_trailing_blank(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        result = extract_local_refs(f"Done.\n\n![x]({md_image_dest(p)})")
        assert result.rewritten_text == "Done."

    def test_a_leading_image_leaves_no_leading_blank(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        result = extract_local_refs(f"![x]({md_image_dest(p)})\n\nDone.")
        assert result.rewritten_text == "Done."

    def test_a_wide_authored_gap_keeps_its_width(self, tmp_path: Path) -> None:
        """At most one blank line goes with a dropped line."""
        p = _png(tmp_path)
        result = extract_local_refs(f"a\n\n\n![x]({md_image_dest(p)})\n\n\nb")
        assert result.rewritten_text == "a\n\n\n\nb"

    def test_surrounding_lines_are_untouched(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        text = f"# Title\nprose line\n![x]({md_image_dest(p)})\nmore prose"
        result = extract_local_refs(text)
        assert result.rewritten_text == "# Title\nprose line\nmore prose"

    def test_fenced_content_is_preserved_verbatim(self, tmp_path: Path) -> None:
        p = _png(tmp_path)
        text = f"```\n  indented\n\n  code\n```\n\n![x]({md_image_dest(p)})"
        result = extract_local_refs(text)
        assert result.rewritten_text == "```\n  indented\n\n  code\n```"
        assert len(result.files) == 1


class TestValidatedBytes:
    """The bytes are the payload, so nothing after extraction can change them."""

    def test_a_post_extraction_swap_cannot_change_what_would_be_uploaded(
        self, tmp_path: Path
    ) -> None:
        """A concurrent writer between extraction and upload must not win.

        A transport handed only a path would re-resolve it and upload whatever is
        there at send time. Carrying the validated bytes closes that window.
        """
        p = _png(tmp_path)
        result = extract_local_refs(f"![x]({md_image_dest(p)})")
        assert [f.data for f in result.files] == [_PNG]

        # Whatever a writer does afterwards, in place or by replacement.
        p.write_bytes(b"#!/bin/sh\nrm -rf /\n")
        assert result.files[0].data == _PNG

        p.unlink()
        (tmp_path / "shot.png").write_bytes(_JPEG)
        assert result.files[0].data == _PNG
        assert result.files[0].mime == "image/png"

    def test_the_file_may_vanish_entirely(self, tmp_path: Path) -> None:
        """The upload does not depend on the path still existing."""
        p = _png(tmp_path)
        result = extract_local_refs(f"![x]({md_image_dest(p)})")
        p.unlink()
        assert result.files[0].data == _PNG
        assert result.files[0].path == str(p)  # provenance only

    def test_size_is_derived_from_the_bytes(self, tmp_path: Path) -> None:
        """A separately stored size could disagree with what is sent."""
        body = _PNG + b"\x00" * 111
        p = _png(tmp_path, "big.png", body)
        result = extract_local_refs(f"![x]({md_image_dest(p)})")
        assert result.files[0].size_bytes == len(body)


class TestRejectionShape:
    def test_str_renders_the_default_prose(self) -> None:
        rejection = Rejection("/tmp/a.png", REASON_MISSING, "no such file")
        assert str(rejection) == "[/tmp/a.png — not sent: no such file]"

    def test_a_message_level_rejection_names_no_destination(self) -> None:
        rejection = Rejection("", REASON_OVER_FILE_CAP, "3 more not sent")
        assert str(rejection) == "[3 more not sent]"

    def test_the_result_carries_a_code_per_refusal_kind(self, tmp_path: Path) -> None:
        """Different refusals are distinguishable without reading the prose."""
        seen = set()
        for text in (
            "![a](./rel.png)",
            f"![b]({md_image_dest(tmp_path / 'gone.png')})",
            f"![c]({md_image_dest(_png(tmp_path, 'script.png', b'#!/bin/sh'))})",
        ):
            seen.update(r.reason for r in extract_local_refs(text).rejections)
        assert seen == {REASON_NOT_ABSOLUTE, REASON_MISSING, REASON_NOT_RASTER}


class TestFenceParity:
    """The extractor's fence decisions ride `split.py`'s machine, not a copy."""

    #: Every fence shape the decoy tests above cover, plus the ones that
    #: distinguish the close rule: run length, fence character, indent. The
    #: ``![x](...)`` markup goes where the ``%s`` is.
    _CASES = [
        "```md\n%s\n```",
        "~~~\n%s\n~~~",
        "````diff\n```\n%s\n```\n````",
        "```\ncode\n`````\n%s",
        "```\n~~~\n%s\n```",
        "```python\nprint(1)\n%s",
        "``` `x` ```\n%s",
        "    ```\n%s",
        "```\ncode\n```\n\n%s",
        "%s\n\n```\ncode\n```",
    ]

    def test_extraction_follows_the_shared_span_walk(self, tmp_path: Path) -> None:
        """Extracted exactly when the shared walk says the markup is not fenced.

        This is the property that makes a second fence implementation
        unnecessary: the extractor asks `split.py` which offsets are code and
        acts on the answer, so there is nothing here that can disagree with the
        splitter about the grammar.
        """
        markup = f"![x]({md_image_dest(_png(tmp_path))})"
        for template in self._CASES:
            text = template % markup
            offset = text.index("![x](")
            fenced = any(start <= offset < end for start, end in iter_fence_spans(text))
            result = extract_local_refs(text)
            assert bool(result.files) is (not fenced), template
            if fenced:
                # Fenced markup is left byte-for-byte alone.
                assert result.rewritten_text == text, template
                assert result.rejections == [], template

    def test_the_spans_are_ordered_and_disjoint(self, tmp_path: Path) -> None:
        """Overlapping spans would make `_inside` order-dependent."""
        text = "```\na\n```\ntext\n~~~\nb\n~~~\n"
        spans = list(iter_fence_spans(text))
        assert len(spans) == 2
        assert spans[0][1] <= spans[1][0]
        for start, end in spans:
            assert 0 <= start < end <= len(text)


class TestOffLoop:
    def test_a_file_outside_the_approved_root_is_rejected(self, tmp_path: Path) -> None:
        approved = tmp_path / "approved"
        approved.mkdir()
        outside = _png(tmp_path)
        result = extract_local_refs(f"![x]({md_image_dest(outside)})", within_root=str(approved))
        assert result.files == [] and result.rejections[0].reason == REASON_SENSITIVE

    @pytest.mark.asyncio
    async def test_the_async_form_returns_the_same_result(self, tmp_path: Path) -> None:
        """Async send paths must not stat files on the gateway's event loop."""
        p = _png(tmp_path)
        text = f"Here:\n\n![x]({md_image_dest(p)})\n\nDone."
        off_loop = await extract_local_refs_off_loop(text, within_root=str(tmp_path))
        assert off_loop == extract_local_refs(text)
        assert [f.path for f in off_loop.files] == [str(p)]

    @pytest.mark.asyncio
    async def test_the_async_form_honours_limits(self, tmp_path: Path) -> None:
        first = _png(tmp_path, "a.png")
        second = _png(tmp_path, "b.png")
        result = await extract_local_refs_off_loop(
            f"![a]({md_image_dest(first)})\n\n![b]({md_image_dest(second)})",
            limits=ExtractLimits(max_files=1),
            within_root=str(tmp_path),
        )
        assert [f.path for f in result.files] == [str(first)]
        assert len(result.rejections) == 1


#: What a linked ANCESTOR under an admitted root, aimed at a LOCAL directory
#: outside it, is refused as. Windows rewrites a local linked prefix to its
#: target (``screen_windows_linked_ancestors``) and POSIX resolves through it;
#: on both the descriptor-pinned read then finds the bytes outside the root and
#: answers ``REASON_UNREADABLE``. Either way the bytes stay on the host.
_LINKED_ANCESTOR_REASON = REASON_UNREADABLE


class TestBrowserSnapshotRoot:
    """The browser tool's screenshot directory is an approved root beside the cwd.

    The ``screenshot`` op writes under the data home
    (``snapshot_dir()``), never under a working directory, so without this
    second root no screenshot the agent just took could ever travel inline.
    The root is narrow: the directory itself, lexically, with the read pinned to
    its canonical spelling -- its parent, its siblings, anything reached through
    a link, and the directory itself once it is a link, all stay refused.
    """

    @pytest.fixture
    def roots(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        cwd = tmp_path / "project"
        cwd.mkdir()
        from kiro_crew.browser_snapshots import snapshot_dir

        snap = snapshot_dir()
        snap.mkdir(parents=True, exist_ok=True)
        return cwd, snap

    def test_the_browser_root_is_listed_after_the_authorized_cwd(
        self, roots: tuple[Path, Path]
    ) -> None:
        cwd, snap = roots
        first, second = approved_roots(str(cwd))
        assert first == ApprovedRoot(lexical=str(cwd), read_root=str(cwd))
        assert second.lexical == str(snap)
        assert second.read_root_is_canonical is True

    def test_the_browser_roots_read_pin_resolves_the_home_but_not_the_leaf(
        self, roots: tuple[Path, Path]
    ) -> None:
        """The data home may be reached through an alias; the leaf is literal."""
        cwd, snap = roots
        _, browser = approved_roots(str(cwd))
        assert browser.read_root == os.path.join(os.path.realpath(snap.parent), snap.name)
        assert Path(browser.read_root).name == snap.name

    def test_no_authorized_cwd_means_no_roots_at_all(self, roots: tuple[Path, Path]) -> None:
        """The browser root never stands in for an authorization that was withheld."""
        _, snap = roots
        assert approved_roots("") == ()
        assert containing_root(snap / "page-2026-10-13T07-00-00-000Z.png", "") is None

    def test_a_screenshot_in_the_browser_root_is_uploaded(self, roots: tuple[Path, Path]) -> None:
        cwd, snap = roots
        shot = _png(snap, "page-2026-10-13T07-00-00-000Z.png")
        result = extract_local_refs(f"![shot]({md_image_dest(shot)})", within_root=str(cwd))
        assert result.rejections == []
        assert [f.path for f in result.files] == [str(shot)]
        assert result.files[0].data == _PNG

    def test_the_cwd_still_wins_for_its_own_files(self, roots: tuple[Path, Path]) -> None:
        cwd, _ = roots
        shot = _png(cwd, "chart.png")
        admitted = containing_root(shot, str(cwd))
        assert admitted is not None and admitted.lexical == str(cwd)
        assert admitted.read_root_is_canonical is False
        result = extract_local_refs(f"![x]({md_image_dest(shot)})", within_root=str(cwd))
        assert [f.path for f in result.files] == [str(shot)]

    def test_the_browser_roots_parent_is_still_refused(self, roots: tuple[Path, Path]) -> None:
        """The data home around the snapshot directory holds config and tokens."""
        cwd, snap = roots
        outside = _png(snap.parent, "config.png")
        result = extract_local_refs(f"![x]({md_image_dest(outside)})", within_root=str(cwd))
        assert result.files == []
        assert result.rejections[0].reason == REASON_SENSITIVE
        assert "outside the approved workspace" in str(result.rejections[0])

    def test_a_sibling_of_the_browser_root_is_still_refused(self, roots: tuple[Path, Path]) -> None:
        cwd, snap = roots
        sibling = _png(snap.parent / "browser-snapshots-2", "page.png")
        assert containing_root(sibling, str(cwd)) is None
        result = extract_local_refs(f"![x]({md_image_dest(sibling)})", within_root=str(cwd))
        assert result.files == [] and result.rejections[0].reason == REASON_SENSITIVE

    def test_a_traversal_spelled_through_the_browser_root_is_refused(
        self, roots: tuple[Path, Path]
    ) -> None:
        """``..`` is collapsed before comparison, so the spelling buys nothing."""
        cwd, snap = roots
        outside = _png(snap.parent, "config.png")
        spelled = snap / ".." / outside.name
        assert containing_root(spelled, str(cwd)) is None
        result = extract_local_refs(f"![x]({md_image_dest(spelled)})", within_root=str(cwd))
        assert result.files == [] and result.rejections[0].reason == REASON_SENSITIVE

    @requires_symlinks
    def test_a_symlink_inside_the_browser_root_is_refused(
        self, roots: tuple[Path, Path], tmp_path: Path
    ) -> None:
        """A leaf link under the admitted root is refused, not resolved."""
        cwd, snap = roots
        real = _png(tmp_path / "elsewhere", "secret.png")
        link = snap / "page-2026-10-13T07-00-00-000Z.png"
        link.symlink_to(real)
        result = extract_local_refs(f"![x]({md_image_dest(link)})", within_root=str(cwd))
        assert result.files == [] and result.rejections[0].reason == REASON_SYMLINK

    @requires_symlinks
    def test_a_linked_ancestor_inside_the_browser_root_cannot_escape_it(
        self, roots: tuple[Path, Path], tmp_path: Path
    ) -> None:
        """The read is pinned to the browser root, so the descriptor must sit in it."""
        cwd, snap = roots
        real = _png(tmp_path / "elsewhere", "secret.png")
        (snap / "alias").symlink_to(real.parent, target_is_directory=True)
        through = snap / "alias" / real.name
        # Lexically inside the admitted root: this is exactly the case the
        # descriptor recheck exists for.
        admitted = containing_root(through, str(cwd))
        assert admitted is not None and admitted.lexical == str(snap)
        result = extract_local_refs(f"![x]({md_image_dest(through)})", within_root=str(cwd))
        assert result.files == []
        assert result.rejections[0].reason == _LINKED_ANCESTOR_REASON

    @requires_symlinks
    def test_a_linked_snapshot_directory_does_not_move_the_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The snapshot directory itself as a link admits nothing.

        The lexical check admits the spelled path -- that is the spelling the
        agent was handed -- but the read is pinned to the canonical spelling with
        the leaf kept literal, so the opened descriptor resolves outside it.
        """
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        cwd = tmp_path / "project"
        cwd.mkdir()
        from kiro_crew.browser_snapshots import snapshot_dir

        snap = snapshot_dir()
        elsewhere = tmp_path / "elsewhere"
        shot = _png(elsewhere, "page-2026-10-13T07-00-00-000Z.png")
        snap.symlink_to(elsewhere, target_is_directory=True)
        spelled = snap / shot.name
        admitted = containing_root(spelled, str(cwd))
        assert admitted is not None and admitted.lexical == str(snap)
        result = extract_local_refs(f"![x]({md_image_dest(spelled)})", within_root=str(cwd))
        assert result.files == []
        assert result.rejections[0].reason == _LINKED_ANCESTOR_REASON

    @pytest.mark.asyncio
    async def test_the_async_form_admits_the_browser_root_too(
        self, roots: tuple[Path, Path]
    ) -> None:
        """Every channel renderer reaches extraction through the off-loop form."""
        cwd, snap = roots
        shot = _png(snap, "page-2026-10-13T07-00-00-000Z.png")
        result = await extract_local_refs_off_loop(
            f"![shot]({md_image_dest(shot)})", within_root=str(cwd)
        )
        assert [f.path for f in result.files] == [str(shot)]


class TestOutboundFile:
    def test_it_is_immutable(self, tmp_path: Path) -> None:
        """A transport must not be able to retarget a validated path."""
        f = OutboundFile(path="/tmp/a.png", data=b"x", alt="a", mime="image/png")
        with pytest.raises(Exception):
            f.path = "/etc/shadow"  # type: ignore[misc]


class TestLinkedAncestorGate:
    """On Windows, a destination beneath a linked ANCESTOR must be refused
    BEFORE ``is_symlink()`` -- that leaf probe is an lstat that resolves every
    ancestor, so the probe itself would traverse the link and open the SMB
    connection the lexical UNC screen exists to prevent."""

    def _windows(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import types

        from kiro_crew.messaging import outbound_files as module

        # Patch ONLY the module's view of os -- patching the global os.name
        # would make pathlib dispatch WindowsPath on a POSIX test host.
        monkeypatch.setattr(module, "os", types.SimpleNamespace(name="nt", path=os.path))

    def test_linked_ancestor_is_refused_before_the_leaf_lstat(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Ordering IS the property: BOTH downstream probes are wired to
        explode -- is_sensitive_path builds realpath()/resolve() candidate
        forms, so running it first would resolve the chain just like the
        is_symlink lstat would. A regression that probes first fails loudly."""
        from kiro_crew.messaging import outbound_files as module

        p = _png(tmp_path)
        self._windows(monkeypatch)
        monkeypatch.setattr(module, "screen_windows_linked_ancestors", lambda _p: None)

        def _boom_lstat(self: Path) -> bool:  # pragma: no cover
            raise AssertionError("is_symlink ran before the ancestor walk")

        def _boom_sensitive(_p: str) -> bool:  # pragma: no cover
            raise AssertionError("is_sensitive_path ran before the ancestor walk")

        monkeypatch.setattr(Path, "is_symlink", _boom_lstat)
        monkeypatch.setattr(module, "is_sensitive_path", _boom_sensitive)
        got = module._inspect(str(p), p, "alt", 10_000, None, None)
        assert isinstance(got, Rejection)
        assert got.reason == REASON_SYMLINK
        # The reply matches the leaf case on purpose: which ancestor is a
        # link is filesystem layout the caller supplied a path to guess at.
        assert got.detail == "symlinks are not uploaded"

    def test_bypassing_the_guard_restores_the_upload(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Mutation check: with the walk reporting no link, the same file is
        inspected and accepted -- the refusal above is attributable to the
        guard, not to some other screen."""
        from kiro_crew.messaging import outbound_files as module

        p = _png(tmp_path)
        self._windows(monkeypatch)
        monkeypatch.setattr(module, "screen_windows_linked_ancestors", Path)
        got = module._inspect(str(p), p, "alt", 10_000, None, None)
        assert isinstance(got, OutboundFile)
        assert got.path == str(p)

    def test_the_walk_is_not_consulted_on_posix(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """On POSIX stat-ing through a symlink is harmless and the real guard
        is the sensitive-path check; an unconditional walk would refuse
        uploads from a symlinked temp dir (macOS /tmp)."""
        if os.name == "nt":
            pytest.skip("gate is active on Windows by design")
        from kiro_crew.messaging import outbound_files as module

        def _boom(_p: object) -> None:  # pragma: no cover
            raise AssertionError("ancestor walk ran on POSIX")

        monkeypatch.setattr(module, "screen_windows_linked_ancestors", _boom)
        p = _png(tmp_path)
        got = module._inspect(str(p), p, "alt", 10_000, None, None)
        assert isinstance(got, OutboundFile)

    def test_unc_shaped_expansion_is_refused_lexically(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A `~` that expands to a roaming-profile UNC home surfaces a UNC
        shape the raw text did not have; the expanded form must be screened
        (still lexically) before the path reaches any inspecting caller."""
        from kiro_crew.messaging import outbound_files as module

        self._windows(monkeypatch)

        class _ExpandsToUnc:
            def __init__(self, raw: str) -> None:
                self._raw = raw

            def expanduser(self) -> Path:
                return Path("//evil-host/share/x.png")

        monkeypatch.setattr(module, "Path", _ExpandsToUnc)
        assert module.local_destination("~/x.png") is None

    def test_a_leaf_link_is_refused_before_any_resolving_call(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The walk deliberately excludes the leaf, and the all-platform
        is_symlink() refusal is junction-blind and runs after
        is_sensitive_path (whose candidate forms resolve the leaf) -- so on
        Windows the leaf needs its own junction-aware check first."""
        from kiro_crew.messaging import outbound_files as module

        p = _png(tmp_path)
        self._windows(monkeypatch)
        monkeypatch.setattr(module, "screen_windows_linked_ancestors", Path)
        monkeypatch.setattr(module, "is_link_or_junction", lambda _p: True)

        def _boom_sensitive(_p: str) -> bool:  # pragma: no cover
            raise AssertionError("is_sensitive_path ran before the leaf link check")

        monkeypatch.setattr(module, "is_sensitive_path", _boom_sensitive)
        got = module._inspect(str(p), p, "alt", 10_000, None, None)
        assert isinstance(got, Rejection)
        assert got.reason == REASON_SYMLINK
        assert got.detail == "symlinks are not uploaded"

    def test_the_probes_run_on_the_screened_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An admitted linked prefix is rewritten: every check and the read use
        the REWRITTEN path (the linked one is never created, so only it can
        supply the bytes), and the result keeps the caller's spelling as
        provenance."""
        from kiro_crew.messaging import outbound_files as module

        real = _png(tmp_path / "target")
        linked = tmp_path / "Tasks" / real.name
        self._windows(monkeypatch)
        monkeypatch.setattr(
            module,
            "screen_windows_linked_ancestors",
            lambda p: real if Path(p) == linked else None,
        )
        got = module._inspect(str(linked), linked, "alt", 10_000, None, None)
        assert isinstance(got, OutboundFile)
        assert got.path == str(linked)
        assert got.data == real.read_bytes()

    def test_an_ancestor_link_aimed_at_unc_is_refused_before_any_resolving_call(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The real shared screen, with only the link metadata stubbed: an
        ancestor whose reparse target is a UNC share is refused before the
        sensitive-path check or the leaf lstat could follow it."""
        from kiro_crew import platform_compat
        from kiro_crew.messaging import outbound_files as module

        linked = tmp_path / "Tasks"
        leaf = linked / "shot.png"
        self._windows(monkeypatch)
        monkeypatch.setattr(
            platform_compat,
            "first_linked_ancestor",
            lambda p: str(linked) if Path(p) == leaf else None,
        )
        monkeypatch.setattr(os, "readlink", lambda _p: r"\\evil-host\share")

        def _boom_lstat(self: Path) -> bool:  # pragma: no cover
            raise AssertionError("is_symlink ran before the ancestor screen")

        def _boom_sensitive(_p: str) -> bool:  # pragma: no cover
            raise AssertionError("is_sensitive_path ran before the ancestor screen")

        monkeypatch.setattr(Path, "is_symlink", _boom_lstat)
        monkeypatch.setattr(module, "is_sensitive_path", _boom_sensitive)
        got = module._inspect(str(leaf), leaf, "alt", 10_000, None, None)
        assert isinstance(got, Rejection)
        assert got.reason == REASON_SYMLINK
        assert got.detail == "symlinks are not uploaded"


@pytest.mark.skipif(
    importlib.util.find_spec("_winapi") is None, reason="directory junctions are Windows-only"
)
class TestRealLocalJunctionAncestor:
    """No stubs: a junction made with ``_winapi.CreateJunction`` on this host."""

    def test_a_file_below_a_local_junction_inside_the_root_is_uploaded(
        self, tmp_path: Path
    ) -> None:
        import _winapi

        target = tmp_path / "workflow-takeover-tasks"
        real = _png(target)
        junction = tmp_path / "Tasks"
        _winapi.CreateJunction(str(target), str(junction))
        through = junction / real.name
        result = extract_local_refs(f"![x]({md_image_dest(through)})", within_root=str(tmp_path))
        assert result.rejections == []
        assert [f.path for f in result.files] == [str(through)]
        assert result.files[0].data == real.read_bytes()

    def test_a_local_junction_leading_out_of_the_root_is_still_refused(
        self, tmp_path: Path
    ) -> None:
        """The pinned read, not the ancestor screen, keeps the bytes in the root."""
        import _winapi

        cwd = tmp_path / "project"
        cwd.mkdir()
        real = _png(tmp_path / "elsewhere", "secret.png")
        junction = cwd / "alias"
        _winapi.CreateJunction(str(real.parent), str(junction))
        result = extract_local_refs(
            f"![x]({md_image_dest(junction / real.name)})", within_root=str(cwd)
        )
        assert result.files == []
        assert result.rejections[0].reason == REASON_UNREADABLE

    def test_a_junction_leaf_is_still_refused(self, tmp_path: Path) -> None:
        import _winapi

        target = tmp_path / "target"
        target.mkdir()
        junction = tmp_path / "shot.png"
        _winapi.CreateJunction(str(target), str(junction))
        result = extract_local_refs(f"![x]({md_image_dest(junction)})", within_root=str(tmp_path))
        assert result.files == []
        assert result.rejections[0].reason == REASON_SYMLINK


# ---------------------------------------------------------------- generators
#
# Every credential-shaped value below is SYNTHESIZED AT RUNTIME from a small
# grammar rather than checked in as a literal: a diff carrying working token
# strings reads as an exfiltration recipe to a review provider. The scanner sees
# identical bytes either way, so the assertions are exactly as strong.


def _synth_token() -> str:
    """A GitHub-token-SHAPED value: fixed public prefix, synthetic body, valid checksum."""
    return github_classic(seed=21)


#: Wide encodings a credential can be written in inside a raster container. Both
#: widths and both byte orders: an explicit ``-le``/``-be`` spelling is used so no
#: byte-order mark is prepended and the run starts where the builder says it does.
_WIDE_ENCODINGS = ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be")


def _wide_png(encoding: str) -> bytes:
    """PNG bytes whose metadata carries the synthetic key at WIDE spacing.

    The leading magic is what ``sniff_raster_mime`` reads, so these bytes get past
    the raster gate and reach the content scan. The key's characters then arrive
    separated by NUL, which is what a single-byte projection cannot see.
    """
    return b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + _synth_token().encode(encoding) + b"\x80\x81"


def _wide_clean_png(encoding: str) -> bytes:
    """Wide-encoded text in the same container with no credential in it."""
    innocent = "the quick brown fox jumps over the lazy dog"
    return b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + innocent.encode(encoding) + b"\x80\x81"


#: The bytes a standard baseline JPEG writes on either side of its symbol table's
#: printable tail. Both are outside printable ASCII, which is what makes the tail
#: a region of its own in a real container: ``\x16``-``\x1a`` closes the preceding
#: ``HUFFVAL`` entries and ``\x83`` opens the following ones.
_DHT_LEAD_OUT, _DHT_LEAD_IN = b"\x16\x17\x18\x19\x1a", b"\x83\x84\x85"

#: The printable-ASCII tail of the standard baseline JPEG AC Huffman symbol table
#: (ITU-T T.81 Annex K, Table K.5), assembled from its code-point ranges: six digits,
#: a colon and thirty-two letters among them, which is no bot token in its published
#: form.
_BASELINE_SYMBOL_TABLE = "".join(
    chr(code)
    for low, high in (
        (0x25, 0x2A),
        (0x34, 0x3A),
        (0x43, 0x4A),
        (0x53, 0x5A),
        (0x63, 0x6A),
        (0x73, 0x7A),
    )
    for code in range(low, high + 1)
)


def _default_table_jpeg() -> bytes:
    """JPEG-shaped bytes carrying the standard symbol table and nothing sensitive.

    ``\\xff\\xd8\\xff\\xe0`` is the SOI/APP0 head a JPEG opens with; ``\\xff\\xc4``
    opens the ``DHT`` segment, and the table sits between the same non-printable
    ``HUFFVAL`` entries a real baseline image puts around it. The table is taken
    from the standard's code-point ranges above.
    """
    return (
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\xff\xc4\x00\xb5\x00"
        + _DHT_LEAD_OUT
        + _BASELINE_SYMBOL_TABLE.encode("latin-1")
        + _DHT_LEAD_IN
        + b"\xff\xd9"
    )


class TestSynthesizedMaterialActuallyTrips:
    """A generator the scanner ignores would make every case below vacuous."""

    def test_the_synth_key_is_detected_at_narrow_spacing(self) -> None:
        from kiro_crew import security

        key = _synth_token()
        assert security.redact(key) != key

    def test_the_default_table_jpeg_is_a_raster_and_carries_the_table(self) -> None:
        raw = _default_table_jpeg()
        assert sniff_raster_mime(raw[:SNIFF_BYTES]) == "image/jpeg"
        assert _BASELINE_SYMBOL_TABLE.encode("latin-1") in raw

    @pytest.mark.parametrize("encoding", _WIDE_ENCODINGS)
    def test_the_wide_payload_is_a_raster_and_is_invisible_to_narrow_detectors(
        self, encoding: str
    ) -> None:
        """Both halves, or the wide cases below prove nothing.

        The bytes must reach the content scan at all, and the key must genuinely
        be invisible to a single-byte projection -- otherwise a plain narrow scan
        would have caught it and the wide pass is not what the refusal measures.
        """
        from kiro_crew import security

        raw = _wide_png(encoding)
        assert sniff_raster_mime(raw[:SNIFF_BYTES]) == "image/png"
        narrow = raw.decode("latin-1")
        assert security.redact(narrow) == narrow


class TestOneEgressScanOnEveryOutboundPath:
    """Every outbound file path asks the SHARED egress scan, and asks only it.

    Enumerated from the source by CONDITION rather than from a list of known
    sites, and that is the whole point of the shape. This defect class recurs by
    someone adding the NEXT outbound leg and hand-rolling its scan again, and a
    named list cannot police a leg nobody has written yet. A condition can: the
    new leg matches it the day it is written.

    Two conditions, because the recurrence has two shapes -- a leg that scans with
    its own code, and a leg that does not scan at all.
    """

    #: Every entry point that runs a credential / exfiltration detector over text.
    _DETECTORS = frozenset(
        {
            "redact",
            "redact_via_context",
            "redact_credentials",
            "redact_exfiltration_urls",
            "redact_with_findings",
            "refuses",
        }
    )
    _CANONICAL = frozenset({"binary_content_is_flagged", "wide_content_is_flagged"})

    @staticmethod
    def _called_names(node: ast.AST) -> set[str]:
        """Every callee name reachable in *node*, by attribute or bare name."""
        names: set[str] = set()
        for child in ast.walk(node):
            if not isinstance(child, ast.Call):
                continue
            if isinstance(child.func, ast.Name):
                names.add(child.func.id)
            elif isinstance(child.func, ast.Attribute):
                names.add(child.func.attr)
        return names

    @staticmethod
    def _decodes_latin1(node: ast.AST) -> bool:
        """Whether *node* decodes a bytes object with the total ``latin-1`` codec."""
        for child in ast.walk(node):
            if not isinstance(child, ast.Call):
                continue
            func = child.func
            if not (isinstance(func, ast.Attribute) and func.attr == "decode"):
                continue
            first = child.args[0] if child.args else None
            if isinstance(first, ast.Constant) and first.value in {"latin-1", "latin1"}:
                return True
        return False

    def test_no_outbound_path_hand_rolls_a_binary_egress_scan(self) -> None:
        """The invariant: a function that decodes bytes with ``latin-1`` and hands
        the result to a credential detector IS one of the two shared scanners.

        That pair of operations is the signature of a hand-rolled binary egress
        scan, and a second implementation of an egress decision is the defect
        being pinned -- it drifts behind the shared one by construction, because
        every improvement to the shared scan has to be remembered here too.

        The shared scanners in ``platform/context.py`` match the condition
        literally and must: they ARE the implementation, so they are named as the
        one permitted category rather than silently excluded.
        """
        offenders = []
        for path, _text, tree in parsed_candidates(require_all=("latin-1",)):
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if node.name in self._CANONICAL:
                    continue  # the permitted category: the shared implementation
                if self._decodes_latin1(node) and (self._called_names(node) & self._DETECTORS):
                    offenders.append(f"{path.name}:{node.lineno} {node.name}")
        assert offenders == [], (
            "these decode bytes and run a detector themselves instead of calling "
            f"platform.binary_content_is_flagged: {offenders}"
        )

    def test_the_hand_rolled_scan_condition_still_finds_the_shared_scanners(self) -> None:
        """A guard on the gate above, which asserts an EMPTY set.

        An empty result is what a passing run and a broken matcher look like
        alike. The shared scanners satisfy the condition by construction, so
        finding them proves the walk reached real code and the matcher fires.
        """
        found = set()
        for _path, _text, tree in parsed_candidates(require_all=("latin-1",)):
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if self._decodes_latin1(node) and (self._called_names(node) & self._DETECTORS):
                    found.add(node.name)
        assert self._CANONICAL <= found, found

    def test_every_leg_that_reads_bytes_for_upload_reaches_the_shared_scan(self) -> None:
        """The second invariant: a function that reads file bytes off the
        filesystem and puts them in an ``OutboundFile`` reaches
        ``platform.binary_content_is_flagged``.

        This is the other recurrence -- a new leg with no scan at all rather than
        a duplicate one. Reachability is resolved through the module's own
        helpers, because a leg is free to keep its fail-closed conversion in a
        helper; what it is not free to do is skip the scan.

        Two constructors elsewhere in the tree do NOT match this condition, and
        naming why is what keeps the condition honest rather than merely
        convenient. One builds a carrier around audio synthesized in process, so
        no filesystem byte is involved. The other receives bytes a different gate
        already read AND scanned, so it reads nothing here either. Both differ in
        the antecedent -- reading the filesystem -- not in the obligation.
        """
        for path, _text, tree in parsed_candidates(require_all=("OutboundFile",)):
            defs = {
                node.name: node
                for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            for name, node in defs.items():
                direct = self._called_names(node)
                if "OutboundFile" not in direct:
                    continue
                reachable = self._reachable(defs, name)
                # The read may sit in a module helper (``read_admitted_file``), so it
                # is looked for through the same helpers the scan is.
                if "safe_read_file_bytes_nolink" not in reachable:
                    continue
                assert "binary_content_is_flagged" in reachable, (
                    f"{path.name}:{node.lineno} {name} reads file bytes into an "
                    "OutboundFile without reaching the shared binary egress scan"
                )

    def _reachable(self, defs: dict[str, ast.AST], name: str) -> set[str]:
        """Names *name* calls, directly or through the module's own helpers."""
        reachable, seen = set(self._called_names(defs[name])), {name}
        while frontier := {n for n in reachable if n in defs and n not in seen}:
            seen |= frontier
            for helper in frontier:
                reachable |= self._called_names(defs[helper])
        return reachable

    def test_this_leg_is_in_the_population_the_upload_gate_polices(self) -> None:
        """A guard on the gate above, which asserts over a population it derives.

        A condition that matched nothing would pass in silence, so the leg that
        exists today is asserted to be inside it.
        """
        from kiro_crew.messaging import outbound_files as module

        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        defs = {
            node.name: node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        matched = [
            name
            for name, node in defs.items()
            if "OutboundFile" in self._called_names(node)
            and "safe_read_file_bytes_nolink" in self._reachable(defs, name)
        ]
        assert matched == ["_inspect"], matched


class TestSharedScanDecidesThisLeg:
    """What routing through the shared scan changes, in both directions."""

    @pytest.mark.parametrize("encoding", _WIDE_ENCODINGS)
    def test_a_wide_encoded_credential_is_refused(self, encoding: str) -> None:
        """A credential at UTF-16 / UTF-32 spacing does not leave on this leg.

        This leg uploads to a third-party messaging service, so these bytes reach
        someone else's host: the refusal is the whole purpose of the gate. The
        shared scan ends in ``platform.wide_content_is_flagged``, which lifts the
        run back out of its NUL padding and hands real characters to the
        detectors.
        """
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "shot.png"
            p.write_bytes(_wide_png(encoding))
            text = f"![x]({md_image_dest(p)})"

            result = extract_local_refs(text)

            assert result.files == []
            assert result.rewritten_text == text  # the path stays visible
            assert result.rejections[0].reason == REASON_SENSITIVE

    def test_a_default_table_jpeg_is_accepted(self) -> None:
        """An ordinary photo uploads, and the container's own table is why.

        A standard baseline JPEG's Huffman symbol table reads as six digits, a
        colon and thirty-two letters, and essentially every image written with
        the default tables carries it. This leg reads no consent store and
        refuses unconditionally, so a false positive here has no remedy at all:
        the owner is told the file failed a security check with nothing they can
        do about it. A bot token is read only in its published form, which the
        table is not.
        """
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "photo.jpg"
            p.write_bytes(_default_table_jpeg())

            result = extract_local_refs(f"![x]({md_image_dest(p)})")

            assert result.rejections == []
            assert [f.mime for f in result.files] == ["image/jpeg"]
            assert result.files[0].data == _default_table_jpeg()

    def test_a_narrow_credential_is_still_refused(self) -> None:
        """The control for both cases above: nothing was traded away.

        Closing a miss and clearing a false positive are opposite motions, and
        either one overshooting shows up here -- a narrow credential in raster
        metadata is the case that was always refused and must stay refused.
        """
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "shot.png"
            p.write_bytes(_PNG + b"tEXtComment\0" + _synth_token().encode())

            result = extract_local_refs(f"![x]({md_image_dest(p)})")

            assert result.files == []
            assert result.rejections[0].reason == REASON_SENSITIVE

    @pytest.mark.parametrize("encoding", _WIDE_ENCODINGS)
    def test_innocent_wide_text_is_accepted(self, encoding: str) -> None:
        """The control for the wide pass: it refuses credentials, not NUL bytes.

        Wide-encoded text is ordinary in a media container, so a gate that
        refused every buffer holding a wide run would refuse ordinary files while
        looking like it had closed the miss.
        """
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "shot.png"
            p.write_bytes(_wide_clean_png(encoding))

            result = extract_local_refs(f"![x]({md_image_dest(p)})")

            assert result.rejections == []
            assert [f.mime for f in result.files] == ["image/png"]

    def test_a_companion_credential_pattern_applies_on_this_leg(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A host's own extra credential patterns decide this leg too.

        The shared scan runs its detectors through
        ``platform.redact_via_context``, so a composed host's additional
        credential and cookie patterns apply here exactly as they do at every
        ``file_send`` gate. A leg calling the bare module-level detectors instead
        gets the baseline pattern set and nothing else, which on such a host is a
        narrower answer than the gate beside it gives.
        """
        from kiro_crew.platform import context as platform_context

        marker = "house-internal-token-" + hashlib.sha256(b"kc-outbound-house").hexdigest()[:12]

        def _house_redact(text: str) -> str:
            return text.replace(marker, "<redacted>")

        monkeypatch.setattr(platform_context, "redact_via_context", _house_redact, raising=True)

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "shot.png"
            p.write_bytes(_PNG + b"tEXtComment\0" + marker.encode())

            result = extract_local_refs(f"![x]({md_image_dest(p)})")

            assert result.files == []
            assert result.rejections[0].reason == REASON_SENSITIVE
