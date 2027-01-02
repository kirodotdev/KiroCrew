"""Tests for :mod:`kiro_crew.session_pid_sig` — signed session_pid publication.

The ``session_pid_<pid>.txt`` file is same-uid agent-writable, so the strict
identity path must not trust it bare. These tests lock in the sidecar
contract: publish writes ``.txt`` + HMAC ``.sig`` (keyed by the SEL trust
root); verify accepts only a matching pair and fails closed on every
tamper/degradation path.
"""

from __future__ import annotations

import logging
import os
from unittest.mock import patch

import pytest

from kiro_crew import platform_compat, session_pid_sig

SESSION_KEY = "dashboard:chat-7-123456"
LOGGER_NAME = "kiro_crew.session_pid_sig"


def records_from_this_module(caplog, level="ERROR"):
    """Captured records this module emitted — scoped by LOGGER as well as level.

    ``caplog.at_level(..., logger=LOGGER_NAME)`` scopes only the level; ``caplog.records``
    still collects every logger, so other tests on the same xdist worker (e.g. asyncio
    "Task was destroyed" errors) would break exact counts.
    """
    return [r for r in caplog.records if r.levelname == level and r.name == LOGGER_NAME]


@pytest.fixture
def cfg(tmp_path):
    """Isolated config dir with a valid SEL trust-root key. Patches both the
    mapping-file dir (config_dir) and the canonical trust-root path accessor
    (sel_hmac_key_path — single source of truth owned by sel.py).

    ``_sel_hmac_key_bytes`` is ``None`` to test the FILE path alone: the in-memory
    fallback depends on a ``SecurityEventLog`` singleton other tests may have set up
    (covered by ``TestTrustRootRecovery``).

    ``platform_compat.get_process_start_id`` is ``None`` because fake pids like 4242
    can be live on the host, and a real start token would change the ``.txt`` bytes.
    """
    (tmp_path / "sel_hmac.key").write_bytes(b"\x01" * 32)
    with (
        patch.object(session_pid_sig, "config_dir", return_value=tmp_path),
        patch.object(session_pid_sig, "_sel_hmac_key_bytes", return_value=None),
        patch.object(platform_compat, "get_process_start_id", return_value=None),
        patch.object(
            session_pid_sig,
            "sel_hmac_key_path",
            return_value=tmp_path / "sel_hmac.key",
        ),
    ):
        session_pid_sig._reported.clear()
        yield tmp_path
        session_pid_sig._reported.clear()


class TestPublish:
    def test_writes_txt_and_sig(self, cfg):
        session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        assert (cfg / "session_pid_4242.txt").read_text(encoding="utf-8") == SESSION_KEY
        sig = (cfg / "session_pid_4242.sig").read_text(encoding="utf-8")
        assert len(sig) == 64 and all(c in "0123456789abcdef" for c in sig)

    def test_publish_without_key_writes_unsigned_and_drops_stale_sig(self, cfg):
        """SEL key missing: txt still published (lenient readers keep
        working) but any stale sidecar is removed so a rekeyed mapping can
        never verify against an old signature."""
        session_pid_sig.publish_session_pid(4242, SESSION_KEY)  # signed
        (cfg / "sel_hmac.key").unlink()
        session_pid_sig.publish_session_pid(4242, "dashboard:rekeyed")
        assert (cfg / "session_pid_4242.txt").read_text(encoding="utf-8") == "dashboard:rekeyed"
        assert not (cfg / "session_pid_4242.sig").exists()

    def test_rekey_overwrites_both_files(self, cfg):
        session_pid_sig.publish_session_pid(4242, "dashboard:old")
        old_sig = (cfg / "session_pid_4242.sig").read_text(encoding="utf-8")
        session_pid_sig.publish_session_pid(4242, "dashboard:new")
        assert session_pid_sig.verify_session_pid(4242) == "dashboard:new"
        assert (cfg / "session_pid_4242.sig").read_text(encoding="utf-8") != old_sig

    def test_preplanted_symlink_not_followed(self, cfg):
        """SYMLINK ATTACK: an agent plants symlinks at the predictable
        mapping paths pointing at another writable file. Publication must
        replace the symlink (os.replace semantics), never follow it and
        truncate the target."""
        victim = cfg / "victim.dat"
        victim.write_text("precious", encoding="utf-8")
        for name in ("session_pid_4242.txt", "session_pid_4242.sig"):
            (cfg / name).symlink_to(victim)
        session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        # Victim untouched; both paths are now regular files, not symlinks.
        assert victim.read_text(encoding="utf-8") == "precious"
        assert not (cfg / "session_pid_4242.txt").is_symlink()
        assert not (cfg / "session_pid_4242.sig").is_symlink()
        assert session_pid_sig.verify_session_pid(4242) == SESSION_KEY


class TestVerify:
    def test_round_trip(self, cfg):
        session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        assert session_pid_sig.verify_session_pid(4242) == SESSION_KEY
        # str pid (as read from KIROCREW_HOST_PID) verifies identically.
        assert session_pid_sig.verify_session_pid("4242") == SESSION_KEY

    def test_missing_files_refused(self, cfg):
        assert session_pid_sig.verify_session_pid(9999) == ""

    def test_unsigned_txt_refused(self, cfg):
        """FORGERY: bare .txt written without the SEL key."""
        (cfg / "session_pid_4242.txt").write_text("dashboard:victim", encoding="utf-8")
        assert session_pid_sig.verify_session_pid(4242) == ""

    def test_tampered_txt_refused(self, cfg):
        """FORGERY: legitimate pair, then the .txt is redirected at another
        slot — the old signature does not match."""
        session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        (cfg / "session_pid_4242.txt").write_text("dashboard:victim", encoding="utf-8")
        assert session_pid_sig.verify_session_pid(4242) == ""

    def test_replayed_pair_under_other_pid_refused(self, cfg):
        """REPLAY: parent's .txt/.sig copied under a different pid — the pid
        is bound into the MAC."""
        session_pid_sig.publish_session_pid(1000, "dashboard:parent")
        for ext in ("txt", "sig"):
            (cfg / f"session_pid_2000.{ext}").write_text(
                (cfg / f"session_pid_1000.{ext}").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
        assert session_pid_sig.verify_session_pid(2000) == ""

    def test_short_key_refused(self, cfg):
        """A truncated/corrupted trust-root key must not verify anything."""
        session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        (cfg / "sel_hmac.key").write_bytes(b"\x01" * 8)
        assert session_pid_sig.verify_session_pid(4242) == ""

    def test_missing_key_refused(self, cfg, caplog):
        """Missing trust root refuses AND emits the trust-root diagnostic —
        distinguishable from the forgery (MAC-mismatch) warning so a
        publisher/verifier trust-root split doesn't silently reproduce the
        original sandboxed-session bug while looking like forgery refusal."""
        session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        (cfg / "sel_hmac.key").unlink()
        with caplog.at_level("WARNING", logger=session_pid_sig.logger.name):
            assert session_pid_sig.verify_session_pid(4242) == ""
        assert any("trust-root key absent/short" in r.getMessage() for r in caplog.records)

    def test_symlinked_mapping_files_refused_on_read(self, cfg):
        """READ-SIDE SYMLINK ATTACK: after a legitimate publish, an agent
        swaps a mapping file for a symlink to a sensitive target. The
        trusted verifier must refuse (O_NOFOLLOW) — never follow the link
        and read the target."""
        secret = cfg / "secret.dat"
        secret.write_text("sensitive-content", encoding="utf-8")
        # Symlinked .txt refused.
        session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        (cfg / "session_pid_4242.txt").unlink()
        (cfg / "session_pid_4242.txt").symlink_to(secret)
        assert session_pid_sig.verify_session_pid(4242) == ""
        # Symlinked .sig refused (fresh legitimate pair first).
        session_pid_sig.publish_session_pid(5555, SESSION_KEY)
        (cfg / "session_pid_5555.sig").unlink()
        (cfg / "session_pid_5555.sig").symlink_to(secret)
        assert session_pid_sig.verify_session_pid(5555) == ""

    def test_oversized_mapping_file_refused(self, cfg):
        """RESOURCE ATTACK: an agent swaps a mapping file for a huge one.
        Verification must reject it from fstat size, never buffer it."""
        session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        (cfg / "session_pid_4242.txt").write_text(
            "x" * (session_pid_sig._MAX_MAPPING_FILE_BYTES + 1), encoding="utf-8"
        )
        assert session_pid_sig.verify_session_pid(4242) == ""


class TestMalformedInput:
    """Every malformed value is an ordinary refusal: ``verify`` never raises.

    The MAC is compared as BYTES. ``hmac.compare_digest`` raises ``TypeError``
    on a ``str`` holding a non-ASCII character, and ``peer_resolve`` catches only
    ``OSError``, so a raise here would not be a refusal at all -- it would leave
    the resolver before the walk could report the mapping it failed to trust.
    """

    @pytest.mark.parametrize(
        "sidecar",
        ["é" * 64, "0" * 63 + "é", "チ", "", "  \n"],
        ids=["non-ascii", "one-non-ascii-char", "short-non-ascii", "empty", "blank"],
    )
    def test_a_sidecar_that_is_not_a_hex_mac_is_refused(self, cfg, sidecar):
        session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        (cfg / "session_pid_4242.sig").write_text(sidecar, encoding="utf-8")
        mapping = session_pid_sig.verify_session_pid_mapping(4242)
        assert mapping.session_key == ""
        assert mapping.refusal == session_pid_sig.REFUSAL_MALFORMED

    def test_a_sidecar_that_is_not_utf8_is_refused(self, cfg):
        """A lone surrogate cannot be decoded out of the file, so its encoded
        bytes make the sidecar unreadable: the same answer as deleting it, which
        any same-uid process can already do."""
        session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        lone_surrogate = "\udcff".encode("utf-8", "surrogatepass")
        (cfg / "session_pid_4242.sig").write_bytes(b"0" * 63 + lone_surrogate)
        mapping = session_pid_sig.verify_session_pid_mapping(4242)
        assert mapping.session_key == ""
        assert mapping.refusal == session_pid_sig.REFUSAL_ABSENT

    @pytest.mark.parametrize(
        "pid",
        ["4242\udcff", "4242\ud800", "4242\x00", "", "٤٢"],
        ids=["escaped-surrogate", "lone-surrogate", "nul", "empty", "non-ascii-digits"],
    )
    def test_a_malformed_str_pid_is_refused_by_both_readers(self, cfg, pid):
        """``pid`` is ``int | str``. A NUL, or a surrogate the filesystem encoding
        cannot carry, is refused by the path conversion with a ``ValueError``."""
        session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        assert session_pid_sig.verify_session_pid_mapping(pid).session_key == ""
        assert session_pid_sig.read_session_pid_mapping(pid).session_key == ""
        # The good mapping is untouched, so the refusals above are not vacuous.
        assert session_pid_sig.verify_session_pid(4242) == SESSION_KEY

    def test_a_surrogate_pid_with_a_planted_mapping_is_refused(self, cfg):
        """Reaches the MAC compute, not only the path: the directory is same-uid
        writable, so a pair CAN exist at the name a surrogate-bearing pid names,
        and without one the refusal above stops at the absent-file arm."""
        pid = "4242\udcff"
        session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        try:
            for ext in ("txt", "sig"):
                (cfg / f"session_pid_{pid}.{ext}").write_bytes(
                    (cfg / f"session_pid_4242.{ext}").read_bytes()
                )
        except (OSError, ValueError):
            pytest.skip("this filesystem cannot name a file with a lone surrogate")
        # The mismatch warning names the pid, and a captured record carrying a
        # lone surrogate cannot cross the xdist channel back to the controller.
        with patch.object(session_pid_sig, "logger") as logger:
            mapping = session_pid_sig.verify_session_pid_mapping(pid)
        assert mapping.session_key == ""
        assert mapping.refusal == session_pid_sig.REFUSAL_MALFORMED
        assert "signature mismatch" in logger.warning.call_args.args[0]

    def test_a_non_ascii_session_key_round_trips_with_plain_utf8_bytes(self, cfg):
        """Publication signs the bytes verification checks, and they are still
        plain UTF-8: an independently derived MAC over the strict encoding
        matches, so every sidecar already on disk keeps verifying."""
        import hashlib
        import hmac

        key = "slack:é-チャンネル"
        session_pid_sig.publish_session_pid(4242, key)
        assert session_pid_sig.verify_session_pid(4242) == key
        subkey = hmac.new(b"\x01" * 32, session_pid_sig._SUBKEY_DOMAIN, hashlib.sha256).digest()
        strict = hmac.new(subkey, f"4242:{key}".encode("utf-8"), hashlib.sha256).hexdigest()
        assert (cfg / "session_pid_4242.sig").read_text(encoding="utf-8") == strict


class TestLenientReader:
    """``read_session_pid_txt`` is the lenient (unsigned) read for callers
    that tolerate misattribution — but it MUST share the strict verifier's
    hardened read discipline: a planted symlink or non-regular file at the
    predictable agent-writable path is refused, never followed."""

    def test_reads_plain_txt_without_sig(self, cfg):
        (cfg / "session_pid_4242.txt").write_text(SESSION_KEY, encoding="utf-8")
        assert session_pid_sig.read_session_pid_txt(4242) == SESSION_KEY
        # Explicit cfg passthrough (lenient resolver passes its own dir).
        assert session_pid_sig.read_session_pid_txt("4242", cfg) == SESSION_KEY

    def test_missing_file_returns_empty(self, cfg):
        assert session_pid_sig.read_session_pid_txt(9999) == ""

    def test_symlinked_txt_refused(self, cfg, tmp_path):
        """SYMLINK ATTACK on the lenient path: without the hardened reader a
        plain read_text() in the trusted MCP process would follow this link
        (the read-side twin of the strict-path defense)."""
        secret = tmp_path / "victim-secret"
        secret.write_text("hunter2", encoding="utf-8")
        (cfg / "session_pid_4242.txt").symlink_to(secret)
        assert session_pid_sig.read_session_pid_txt(4242) == ""

    def test_oversized_txt_refused(self, cfg):
        (cfg / "session_pid_4242.txt").write_text(
            "x" * (session_pid_sig._MAX_MAPPING_FILE_BYTES + 1), encoding="utf-8"
        )
        assert session_pid_sig.read_session_pid_txt(4242) == ""


class TestPidRecycleGuard:
    """The mapping records and signs the process START TOKEN, so a recycled pid is refused.

    A MISMATCH proves a recycle and both readers refuse; an absent recorded token
    (legacy file) or an unreadable live token (Windows, exited process) is unknown
    and still resolves.
    """

    @staticmethod
    def _live_token(value):
        return patch.object(platform_compat, "get_process_start_id", return_value=value)

    def test_publish_refuses_recycled_pid_when_expected_token_mismatches(self, cfg):
        """A pid recycled to another process between capture and write is not published."""
        with self._live_token("222"):
            assert (
                session_pid_sig.publish_session_pid(4242, SESSION_KEY, expected_start_token="111")
                is False
            )
        assert not (cfg / "session_pid_4242.txt").exists()
        assert not (cfg / "session_pid_4242.sig").exists()

    def test_publish_refuses_exited_pid_when_expected_token_unreadable(self, cfg):
        """An exited pid whose live token is unreadable is not published as a legacy file."""
        with self._live_token(None):
            assert (
                session_pid_sig.publish_session_pid(4242, SESSION_KEY, expected_start_token="111")
                is False
            )
        assert not (cfg / "session_pid_4242.txt").exists()
        assert not (cfg / "session_pid_4242.sig").exists()

    def test_publish_refuses_empty_expected_token(self, cfg):
        """An empty expected_start_token is rejected rather than matching anything."""
        with self._live_token("111"):
            assert (
                session_pid_sig.publish_session_pid(4242, SESSION_KEY, expected_start_token="")
                is False
            )
        assert not (cfg / "session_pid_4242.txt").exists()
        assert not (cfg / "session_pid_4242.sig").exists()

    def test_publish_accepts_matching_expected_token(self, cfg):
        """A live pid matching expected_start_token publishes and verifies normally."""
        with self._live_token("111"):
            assert (
                session_pid_sig.publish_session_pid(4242, SESSION_KEY, expected_start_token="111")
                is True
            )
            assert session_pid_sig.verify_session_pid(4242) == SESSION_KEY

    def test_publish_refusal_does_not_clobber_existing_mapping(self, cfg):
        """Refusing a stale publish leaves an existing valid mapping untouched."""
        with self._live_token("222"):
            assert session_pid_sig.publish_session_pid(
                4242, "dashboard:new-owner", expected_start_token="222"
            )
            assert (
                session_pid_sig.publish_session_pid(
                    4242, "dashboard:old-owner", expected_start_token="111"
                )
                is False
            )
            assert session_pid_sig.verify_session_pid(4242) == "dashboard:new-owner"

    def test_recycled_pid_refused_by_strict_resolver(self, cfg):
        """Another incarnation of the same pid number is refused by the strict resolver."""
        with self._live_token("111"):
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        with self._live_token("222"):
            assert session_pid_sig.verify_session_pid(4242) == ""

    def test_recycled_pid_refused_by_lenient_reader(self, cfg):
        """A proven mismatch refuses on the LENIENT path too: callers like
        peer_resolve fall back from the strict resolver to this reader, so a
        refusal surfaced only from the strict path would be silently
        recovered by the fallback and the stale attribution kept."""
        with self._live_token("111"):
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        with self._live_token("222"):
            assert session_pid_sig.read_session_pid_txt(4242) == ""

    def test_same_incarnation_still_resolves(self, cfg):
        with self._live_token("111"):
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)
            assert session_pid_sig.verify_session_pid(4242) == SESSION_KEY
            assert session_pid_sig.read_session_pid_txt(4242) == SESSION_KEY

    def test_a_recycled_mapping_attests_no_membership(self, cfg):
        """A proven recycle discards the TENANT SECTION too, not just the key.

        A stale roster would still satisfy ``shared``, stopping ``peer_resolve``'s walk,
        and ``admits`` would deny a legitimate caller with ``peer_session_mismatch``.
        """
        with self._live_token("111"):
            session_pid_sig.publish_session_pid(
                4242, SESSION_KEY, co_tenants=[SESSION_KEY, "dashboard:chat-8-999"]
            )
        with self._live_token("222"):
            mapping = session_pid_sig.read_session_pid_mapping(4242)
        assert mapping.refusal == session_pid_sig.REFUSAL_RECYCLED
        assert mapping.session_key == ""
        # The three membership answers a stale mapping must not give.
        assert mapping.shared is False
        assert mapping.membership_complete is False
        assert mapping.admits(SESSION_KEY) is False
        assert mapping.tenants == ()
        assert mapping.tenant_count == 0

    def test_legacy_tokenless_file_still_resolves(self, cfg):
        """A tokenless mapping (MAC over ``"<pid>:<session_key>"``) still resolves.

        An absent recorded token is unknown, not a mismatch, even with a readable live token.
        """
        key = b"\x01" * 32
        (cfg / "session_pid_4242.txt").write_text(SESSION_KEY, encoding="utf-8")
        (cfg / "session_pid_4242.sig").write_text(
            session_pid_sig._compute_sig(key, 4242, SESSION_KEY), encoding="utf-8"
        )
        with self._live_token("222"):
            assert session_pid_sig.verify_session_pid(4242) == SESSION_KEY
            assert session_pid_sig.read_session_pid_txt(4242) == SESSION_KEY

    def test_unreadable_live_token_resolves_as_today(self, cfg):
        """UNKNOWN ≠ MISMATCH: a recorded token whose live counterpart
        cannot be read (Windows, process exited, permission) keeps today's
        behaviour on both paths."""
        with self._live_token("111"):
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        with self._live_token(None):
            assert session_pid_sig.verify_session_pid(4242) == SESSION_KEY
            assert session_pid_sig.read_session_pid_txt(4242) == SESSION_KEY

    def test_publish_records_the_token_as_a_second_line(self, cfg):
        """The on-disk form: ``<session_key>\\n<start_token>``. A second
        LINE, not a colon field like session_pid.py's integer records,
        because the session key itself contains colons."""
        with self._live_token("111"):
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        assert (cfg / "session_pid_4242.txt").read_text(encoding="utf-8") == f"{SESSION_KEY}\n111"

    def test_signature_covers_the_token(self, cfg):
        """Flipping ONLY the token line invalidates the MAC — even when the
        rewritten token matches the live process, so the refusal proven
        here is the signature's, not the recycle check's."""
        with self._live_token("111"):
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        (cfg / "session_pid_4242.txt").write_text(f"{SESSION_KEY}\n222", encoding="utf-8")
        with self._live_token("222"):
            assert session_pid_sig.verify_session_pid(4242) == ""

    def test_unsigned_publish_with_token_still_degrades(self, cfg):
        """The documented unsigned-publish degrade path survives the token:
        SEL key unavailable → token-bearing ``.txt`` still published (the
        lenient reader keeps working, recycle guard included), stale sidecar
        removed, strict resolvers fail closed."""
        with self._live_token("111"):
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)  # signed
        (cfg / "sel_hmac.key").unlink()
        with self._live_token("111"):
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)
            assert not (cfg / "session_pid_4242.sig").exists()
            assert session_pid_sig.verify_session_pid(4242) == ""
            assert session_pid_sig.read_session_pid_txt(4242) == SESSION_KEY
        with self._live_token("222"):
            assert session_pid_sig.read_session_pid_txt(4242) == ""

    def test_malformed_multiline_body_refused(self, cfg):
        """Three-plus lines were never written by publish_session_pid —
        refuse on both paths rather than guess a parse, even under a valid
        MAC over the raw body."""
        key = b"\x01" * 32
        body = f"{SESSION_KEY}\n111\nextra"
        (cfg / "session_pid_4242.txt").write_text(body, encoding="utf-8")
        (cfg / "session_pid_4242.sig").write_text(
            session_pid_sig._compute_sig(key, 4242, body), encoding="utf-8"
        )
        with self._live_token("111"):
            assert session_pid_sig.verify_session_pid(4242) == ""
            assert session_pid_sig.read_session_pid_txt(4242) == ""


class TestNoNofollowPlatform:
    """Platforms without ``O_NOFOLLOW`` (Windows) use an ``lstat`` pre-check
    plus a post-open ``(st_dev, st_ino)`` identity check. The identity check
    closes the lstat->open TOCTOU window: a path swapped to a symlink in
    that window opens the symlink's TARGET, whose identity can never match
    the vetted regular file. Simulated on POSIX by removing ``O_NOFOLLOW``;
    on Windows the attribute is already absent, so the ``delattr`` is a no-op
    and the tests exercise the real platform path directly."""

    def test_regular_file_still_reads(self, cfg, monkeypatch):
        monkeypatch.delattr("os.O_NOFOLLOW", raising=False)
        (cfg / "session_pid_4242.txt").write_text(SESSION_KEY, encoding="utf-8")
        assert session_pid_sig.read_session_pid_txt(4242) == SESSION_KEY

    def test_lstat_open_swap_refused(self, cfg, monkeypatch, tmp_path):
        """TOCTOU RACE: the file vetted by lstat is not the file the open
        lands on (as when an agent swaps in a symlink between the two
        calls). Simulated by pointing lstat at a decoy file so the opened
        handle's identity mismatches the vetted one."""
        import os as _os

        monkeypatch.delattr("os.O_NOFOLLOW", raising=False)
        target = cfg / "session_pid_4242.txt"
        target.write_text(SESSION_KEY, encoding="utf-8")
        decoy = tmp_path / "vetted-then-swapped"
        decoy.write_text("x", encoding="utf-8")
        real_lstat = _os.lstat
        monkeypatch.setattr("os.lstat", lambda p, *a, **k: real_lstat(decoy))
        assert session_pid_sig.read_session_pid_txt(4242) == ""

    def test_symlink_present_at_lstat_refused(self, cfg, monkeypatch, tmp_path):
        """The pre-check itself still refuses a symlink already in place."""
        monkeypatch.delattr("os.O_NOFOLLOW", raising=False)
        secret = tmp_path / "victim-secret"
        secret.write_text("hunter2", encoding="utf-8")
        (cfg / "session_pid_4242.txt").symlink_to(secret)
        assert session_pid_sig.read_session_pid_txt(4242) == ""


class TestDomainSeparation:
    """The sidecar and the SEL audit chain share one on-disk trust-root key
    (``sel_hmac.key``) but MUST NOT share a signing key: the sidecar signs
    with a subkey *derived* from the root via a domain-separation label, so a
    MAC from one protocol can never be presented as a valid MAC for the
    other."""

    def test_sig_is_not_signed_with_raw_root_key(self, cfg):
        import hashlib
        import hmac

        root = b"\x01" * 32
        session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        stored = (cfg / "session_pid_4242.sig").read_text(encoding="utf-8")

        # A MAC computed with the RAW root key (the SEL scheme) must differ
        # from the stored sidecar MAC — proving the root key is not used
        # directly to sign the sidecar.
        raw_mac = hmac.new(root, f"4242:{SESSION_KEY}".encode("utf-8"), hashlib.sha256).hexdigest()
        assert stored != raw_mac

        # The stored MAC matches the DERIVED-subkey scheme.
        subkey = hmac.new(root, session_pid_sig._SUBKEY_DOMAIN, hashlib.sha256).digest()
        derived_mac = hmac.new(
            subkey, f"4242:{SESSION_KEY}".encode("utf-8"), hashlib.sha256
        ).hexdigest()
        assert stored == derived_mac


class TestTrustRootRecovery:
    """A key file deleted, unreadable, truncated or replaced recovers from SEL's cached bytes.

    SEL caches the key at init while this protocol re-reads the file each call; a
    moved key is already re-resolved by the shared accessor.
    """

    def test_missing_file_recovers_from_live_sel_key(self, cfg):
        (cfg / "sel_hmac.key").unlink()
        with patch.object(session_pid_sig, "_sel_hmac_key_bytes", return_value=b"\x01" * 32):
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)
            assert session_pid_sig.verify_session_pid(4242) == SESSION_KEY

    def test_recovery_still_announces_the_broken_file(self, cfg, caplog):
        """Recovering from memory must NOT go quiet: signing works HERE, but the
        file is what every other process resolves, so a verifier that never held
        these bytes still fails closed. Silence would move the original silent
        failure one layer over instead of removing it."""
        (cfg / "sel_hmac.key").unlink()
        with (
            patch.object(session_pid_sig, "_sel_hmac_key_bytes", return_value=b"\x01" * 32),
            caplog.at_level("ERROR", logger=LOGGER_NAME),
        ):
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        errors = records_from_this_module(caplog)
        assert len(errors) == 1
        message = errors[0].getMessage()
        assert str(cfg / "sel_hmac.key") in message
        assert "every other process" in message
        assert "sub-agent dispatch" in message and "memory writes" in message

    def test_broken_file_report_is_throttled_per_path(self, cfg, caplog):
        (cfg / "sel_hmac.key").unlink()
        with (
            patch.object(session_pid_sig, "_sel_hmac_key_bytes", return_value=b"\x01" * 32),
            caplog.at_level("DEBUG", logger=LOGGER_NAME),
        ):
            session_pid_sig.publish_session_pid(1, SESSION_KEY)
            session_pid_sig.publish_session_pid(2, SESSION_KEY)
            session_pid_sig.publish_session_pid(3, SESSION_KEY)
        assert len(records_from_this_module(caplog)) == 1
        assert (
            len(
                [
                    r
                    for r in records_from_this_module(caplog, "DEBUG")
                    if "signing from memory" in r.getMessage()
                ]
            )
            == 2
        )

    def test_truncated_file_recovers_from_live_sel_key(self, cfg):
        """SEL validates the length only at init, this protocol on every call —
        so a post-init truncation is exactly the asymmetry to recover from."""
        (cfg / "sel_hmac.key").write_bytes(b"\x01" * 8)
        with patch.object(session_pid_sig, "_sel_hmac_key_bytes", return_value=b"\x01" * 32):
            assert session_pid_sig._load_hmac_key() == b"\x01" * 32

    def test_readable_file_wins_over_live_sel_key(self, cfg):
        """The file is the anchor every OTHER process resolves independently, so
        a readable file must never be overridden by this process's memory —
        otherwise a publisher signs with bytes its verifier does not have."""
        with patch.object(session_pid_sig, "_sel_hmac_key_bytes", return_value=b"\x02" * 32):
            assert session_pid_sig._load_hmac_key() == b"\x01" * 32

    def test_no_file_and_no_live_key_still_fails_closed(self, cfg):
        (cfg / "sel_hmac.key").unlink()
        session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        assert not (cfg / "session_pid_4242.sig").exists()
        assert session_pid_sig.verify_session_pid(4242) == ""


class TestTrustRootRelocationIsFollowed:
    """Trust-root relocation is followed, from the dependent protocol's side.

    Deliberately does NOT use the ``cfg`` fixture: that fixture patches
    ``sel_hmac_key_path`` to a fixed path, which is exactly the seam under test.
    A real singleton is required because re-resolution is verified against the
    key bytes it validated at init.
    """

    def test_a_relocated_key_is_read_from_the_file_not_memory(self, tmp_path):
        """The class is closed rather than worked around: the accessor follows
        the moved file, so a verifier in ANOTHER process resolves the same bytes.
        The memory fallback is stubbed to different bytes, so a result equal to
        the real key can only have come from the file."""
        from kiro_crew.sel import SecurityEventLog

        SecurityEventLog._instance = None
        SecurityEventLog._initialized = False
        try:
            log = SecurityEventLog(base_dir=tmp_path, sync=True)
            key = log._hmac_key
            # A failed migration left this process naming the legacy location;
            # the key actually lives in trust/ because a sibling completed it.
            log._hmac_key_file = tmp_path / "sel_hmac.key"
            assert not (tmp_path / "sel_hmac.key").exists()

            with (
                patch.object(session_pid_sig, "config_dir", return_value=tmp_path),
                patch.object(session_pid_sig, "_sel_hmac_key_bytes", return_value=b"\xfe" * 32),
            ):
                session_pid_sig._reported.clear()
                loaded = session_pid_sig._load_hmac_key()
                session_pid_sig._reported.clear()

            assert loaded == key
            assert loaded != b"\xfe" * 32
        finally:
            SecurityEventLog._instance = None
            SecurityEventLog._initialized = False


class TestSigningUnavailableReport:
    """Publication happens on every session claim, so the operator-facing
    message must not be emitted per publish, and must name what stops working
    rather than only the mechanism."""

    def test_the_two_reports_do_not_suppress_each_other(self, cfg, caplog):
        """The broken-file notice and the cannot-sign notice tell an operator
        different things (signing survives here vs signing is gone), so they are
        throttled independently. Sharing one key would let whichever fired first
        silence the other for the rest of the process."""
        (cfg / "sel_hmac.key").unlink()
        with caplog.at_level("ERROR", logger=LOGGER_NAME):
            with patch.object(session_pid_sig, "_sel_hmac_key_bytes", return_value=b"\x01" * 32):
                session_pid_sig.publish_session_pid(4242, SESSION_KEY)
            # Same path, but the in-memory fallback is gone now.
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        messages = [r.getMessage() for r in records_from_this_module(caplog)]
        assert len(messages) == 2, messages
        assert "every other process" in messages[0]
        assert "cannot sign session identities" in messages[1]

    def test_reported_once_per_process_then_debug(self, cfg, caplog):
        (cfg / "sel_hmac.key").unlink()
        with caplog.at_level("DEBUG", logger=LOGGER_NAME):
            session_pid_sig.publish_session_pid(1, SESSION_KEY)
            session_pid_sig.publish_session_pid(2, SESSION_KEY)
            session_pid_sig.publish_session_pid(3, SESSION_KEY)
        errors = records_from_this_module(caplog)
        assert len(errors) == 1
        debugs = [
            r
            for r in records_from_this_module(caplog, "DEBUG")
            if "still unavailable" in r.getMessage()
        ]
        assert len(debugs) == 2

    def test_message_names_the_consequence_and_the_path(self, cfg, caplog):
        (cfg / "sel_hmac.key").unlink()
        with caplog.at_level("ERROR", logger=LOGGER_NAME):
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        message = records_from_this_module(caplog)[0].getMessage()
        assert str(cfg / "sel_hmac.key") in message
        assert "sub-agent dispatch" in message
        assert "memory writes" in message

    def test_relocated_path_is_reported_again(self, cfg, caplog):
        """Suppression is keyed on the resolved path, so a genuine relocation
        is not swallowed by the first failure's entry."""
        (cfg / "sel_hmac.key").unlink()
        with caplog.at_level("ERROR", logger=LOGGER_NAME):
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)
            with patch.object(
                session_pid_sig,
                "sel_hmac_key_path",
                return_value=cfg / "trust" / "sel_hmac.key",
            ):
                session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        assert len(records_from_this_module(caplog)) == 2

    def test_recovery_rearms_the_report_for_the_same_path(self, cfg, caplog):
        """Break -> restore -> break again on ONE path must produce a second
        ERROR: on a long-lived gateway that is never restarted, the log is the
        only signal the operator gets."""
        with caplog.at_level("ERROR", logger=LOGGER_NAME):
            (cfg / "sel_hmac.key").unlink()
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)
            (cfg / "sel_hmac.key").write_bytes(b"\x01" * 32)
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)
            (cfg / "sel_hmac.key").unlink()
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)
        assert len(records_from_this_module(caplog)) == 2

    def test_a_stray_error_from_another_logger_is_not_counted_as_ours(self, cfg, caplog):
        """`records_from_this_module` filters by logger, not only by level.

        `caplog.records` collects every propagating record, so a leaked asyncio task's
        error inside the window must not count as ours.
        """
        (cfg / "sel_hmac.key").unlink()
        with caplog.at_level("ERROR", logger=LOGGER_NAME):
            logging.getLogger("asyncio").error(
                "Task was destroyed but it is pending!\n"
                "task: <Task pending coro=<SessionManager._cleanup_loop()>>"
            )
            session_pid_sig.publish_session_pid(4242, SESSION_KEY)

        ours = records_from_this_module(caplog)
        assert len(ours) == 1
        assert str(cfg / "sel_hmac.key") in ours[0].getMessage()
        # The stray record really was captured — this test would be vacuous if
        # caplog had filtered it out for us.
        assert any(r.name == "asyncio" and r.levelname == "ERROR" for r in caplog.records)


class TestSigningHealth:
    """The diagnostic surface (`kirocrew doctor`) asks proactively; publication
    only reports once a session is claimed."""

    def test_reports_healthy_with_the_resolved_path(self, cfg):
        ok, path = session_pid_sig.signing_health()
        assert ok is True
        assert path == cfg / "sel_hmac.key"

    def test_reports_unhealthy_when_the_trust_root_is_gone(self, cfg):
        (cfg / "sel_hmac.key").unlink()
        ok, path = session_pid_sig.signing_health()
        assert ok is False
        assert path == cfg / "sel_hmac.key"

    def test_never_constructs_the_sel_singleton(self, cfg):
        """Asking the question must not create the trust root it asks about,
        and must not put a mkdir + key write behind a read-only command."""
        with patch("kiro_crew.sel.SecurityEventLog") as sel_cls:
            ok, path = session_pid_sig.signing_health()
        sel_cls.assert_not_called()
        assert ok is True
        assert path == cfg / "sel_hmac.key"

    def test_is_not_wired_into_the_gateway_boot_path(self):
        """`no-new-work-on-gateway-boot-path` forbids a new awaited step before
        the socket binds, and this check is a diagnostic, not a gate."""
        import inspect

        from kiro_crew.dashboard import token_auth

        assert "signing_health" not in inspect.getsource(token_auth.warm_auth_singletons)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are POSIX-only")
def test_the_mapping_reader_refuses_a_fifo_without_waiting_for_a_writer(tmp_path) -> None:
    """A FIFO at a mapping path is refused at once, not opened blocking."""
    fifo = tmp_path / "session_pid_1.txt"
    os.mkfifo(fifo)

    assert _read_without_hanging(lambda: session_pid_sig._read_regular_nofollow(fifo), fifo) == (
        True,
        None,
    )


def _read_without_hanging(read, fifo):
    """Run *read* on a thread; return (finished, result) within a bounded wait.

    A reader that blocks on the FIFO is released afterwards by opening the write
    end, so a regression fails this assertion instead of hanging the suite.
    """
    import threading

    box: dict[str, object] = {}
    worker = threading.Thread(target=lambda: box.setdefault("result", read()), daemon=True)
    worker.start()
    worker.join(timeout=5)
    finished = not worker.is_alive()
    if not finished:
        os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        worker.join(timeout=5)
    return finished, box.get("result")


def test_the_mapping_reader_refuses_a_file_other_than_the_expected_one(tmp_path) -> None:
    """With *expected*, a different inode at the path reads as a refusal."""
    vetted = tmp_path / "vetted.txt"
    vetted.write_text("sess", encoding="utf-8")
    other = tmp_path / "session_pid_1.txt"
    other.write_text("sess", encoding="utf-8")

    assert session_pid_sig._read_regular_nofollow(other, expected=os.lstat(vetted)) is None
    assert session_pid_sig._read_regular_nofollow(vetted, expected=os.lstat(vetted)) == "sess"


class TestSpawnTokenPublishGuard:
    """publish_pid_tenants anchors on the spawn-time start token from
    ``sessions.get_pid_identity`` rather than re-reading the live PID at
    lookup time."""

    @pytest.mark.asyncio
    async def test_refuses_when_pid_recycled_before_lookup(self, cfg) -> None:
        from kiro_crew.messaging import identity

        class _Sessions:
            def get_pid_identity(self, key: str) -> tuple[int, str | None]:
                return 61001, "spawn-token-old"

            def runtime_pids(self) -> list[dict]:
                return [{"key": SESSION_KEY, "pid": 61001}]

            def shared_session_keys_on_pid(self, pid: int) -> list[str]:
                return []

        with patch.object(
            session_pid_sig.platform_compat,
            "get_process_start_id",
            return_value="recycled-token-new",
        ):
            ok = await identity.publish_pid_tenants(_Sessions(), SESSION_KEY)

        assert ok is False
        assert not (cfg / "session_pid_61001.txt").exists()
        assert not (cfg / "session_pid_61001.sig").exists()

    @pytest.mark.asyncio
    async def test_refuses_when_runtime_exited_before_lookup(self, cfg) -> None:
        from kiro_crew.messaging import identity

        class _Sessions:
            def get_pid_identity(self, key: str) -> tuple[int, str | None]:
                return 61002, "spawn-token-alive"

            def runtime_pids(self) -> list[dict]:
                return [{"key": SESSION_KEY, "pid": 61002}]

            def shared_session_keys_on_pid(self, pid: int) -> list[str]:
                return []

        with patch.object(
            session_pid_sig.platform_compat,
            "get_process_start_id",
            return_value=None,
        ):
            ok = await identity.publish_pid_tenants(_Sessions(), SESSION_KEY)

        assert ok is False
        assert not (cfg / "session_pid_61002.txt").exists()
        assert not (cfg / "session_pid_61002.sig").exists()

    @pytest.mark.asyncio
    async def test_refuses_when_spawn_token_is_missing(self, cfg) -> None:
        from kiro_crew.messaging import identity

        class _Sessions:
            def get_pid_identity(self, key: str) -> tuple[int, str | None]:
                return 61003, None

            def runtime_pids(self) -> list[dict]:
                return [{"key": SESSION_KEY, "pid": 61003}]

            def shared_session_keys_on_pid(self, pid: int) -> list[str]:
                return []

        with patch.object(identity, "publish_session_pid") as pub:
            ok = await identity.publish_pid_tenants(_Sessions(), SESSION_KEY)

        assert ok is False
        pub.assert_not_called()

    @pytest.mark.asyncio
    async def test_publishes_when_spawn_token_matches_live_process(self, cfg) -> None:
        from kiro_crew.messaging import identity

        class _Sessions:
            def get_pid_identity(self, key: str) -> tuple[int, str | None]:
                return 61004, "spawn-token-match"

            def runtime_pids(self) -> list[dict]:
                return [{"key": SESSION_KEY, "pid": 61004}]

            def shared_session_keys_on_pid(self, pid: int) -> list[str]:
                return []

        with patch.object(
            session_pid_sig.platform_compat,
            "get_process_start_id",
            return_value="spawn-token-match",
        ):
            ok = await identity.publish_pid_tenants(_Sessions(), SESSION_KEY)

        assert ok is True
        assert (cfg / "session_pid_61004.txt").read_text(encoding="utf-8") == (
            f"{SESSION_KEY}\nspawn-token-match"
        )
        assert (cfg / "session_pid_61004.sig").exists()

    def test_allocation_boundary_get_pid_identity_reads_spawn_token_and_fallback(self) -> None:
        from types import SimpleNamespace

        from kiro_crew.acp.session_provider import AcpSessionProvider
        from kiro_crew.session_allocation import SessionAllocationService

        owner = SimpleNamespace(_fold_key=lambda k: k.lower())
        client_with_spawn = SimpleNamespace(
            _pid=7001, _spawn_start_token="tok-spawn", _start_time="tok-start"
        )
        client_with_fallback = SimpleNamespace(_pid=7002, _start_time="tok-start-only")
        client_missing = SimpleNamespace(_pid=7003)

        boundary = SessionAllocationService.__new__(SessionAllocationService)
        boundary._owner = owner
        boundary.state = SimpleNamespace(sessions={})
        boundary._sessions = {
            "a": SimpleNamespace(provider=SimpleNamespace(client=client_with_spawn)),
            "b": SimpleNamespace(provider=SimpleNamespace(client=client_with_fallback)),
            "c": SimpleNamespace(provider=SimpleNamespace(client=client_missing)),
        }

        assert boundary.get_pid_identity("A") == (7001, "tok-spawn")
        assert boundary.get_pid_identity("B") == (7002, "tok-start-only")
        assert boundary.get_pid_identity("C") == (7003, None)
        assert boundary.get_pid_identity("missing") is None
        assert boundary.get_pid("A") == 7001
        assert boundary.get_pid("B") == 7002
        assert boundary.get_pid("missing") is None
        boundary._sessions["d"] = SimpleNamespace(provider=SimpleNamespace(client=None))
        boundary._sessions["e"] = SimpleNamespace(
            provider=SimpleNamespace(client=SimpleNamespace(_pid=None))
        )
        for key in ("D", "E"):
            assert boundary.get_pid(key) is None
            assert boundary.get_pid_identity(key) is None

        sp = AcpSessionProvider.__new__(AcpSessionProvider)
        sp._runtime = SimpleNamespace(_spawn_start_token="rt-spawn-tok")
        assert sp._spawn_start_token == "rt-spawn-tok"
