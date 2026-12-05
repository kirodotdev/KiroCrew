"""Security tests for Ops Mission Control.

These lock in the properties that are expensive to retrofit: the provider tokens
must sit on the keystone floor so the agent cannot read or overwrite its own
credentials, and token shapes must be redacted before any provider payload reaches
a model prompt, a transcript, or Slack.

The keystone test deliberately asserts against the real ``security`` module rather
than a mock. A rename of ``SECRETS_FILENAME`` that forgot to update
``_CREW_SECRET_LEAVES`` would silently drop the protection with no other symptom,
so this is the test that catches it.
"""

import contextlib
import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import pytest

from kiro_crew import security
from kiro_crew.apps.builtins.ops_mission_control.backend import secrets
from kiro_crew.testing.synthetic_credentials import github_classic, synth


class TestKeystoneProtection(unittest.TestCase):
    #: The masked directory the store sits in, as the sandbox and the tool gate spell it.
    DIR_LEAF = f"apps/{secrets.APP_NAME}/data/{secrets.STORE_DIR}"
    #: The store's place under the data home.
    LEAF = f"{DIR_LEAF}/{secrets.SECRETS_FILENAME}"

    def test_the_directory_is_registered_on_the_secret_floor(self):
        """The manifest declaration feeds the tool gate; the retired root name stays fenced."""
        self.assertIn(self.DIR_LEAF, security._CREW_SECRET_LEAVES)
        self.assertIn(secrets.LEGACY_SECRETS_FILENAME, security._CREW_SECRET_LEAVES)

    def test_the_manifest_declares_the_directory_a_credential_mask(self):
        """The sandbox masks the store only because ``app.json`` declares its directory."""
        from kiro_crew.apps import credential_masks

        manifest = json.loads((Path(secrets.__file__).parents[1] / "app.json").read_text())
        self.assertIn(f"{secrets.STORE_DIR}/", manifest[credential_masks.MANIFEST_KEY])
        self.assertIn(self.DIR_LEAF, credential_masks.declared_crew_leaves())
        self.assertIn(self.DIR_LEAF, credential_masks.declared_crew_dir_leaves())

    def test_the_store_sits_in_the_app_data_directory(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"KIROCREW_HOME": tmp}),
        ):
            home = Path(tmp).resolve()
            self.assertEqual(secrets.secrets_path().resolve(), home / self.LEAF)
            self.assertEqual(
                secrets.legacy_secrets_path().resolve(), home / secrets.LEGACY_SECRETS_FILENAME
            )

    def test_agent_file_tools_cannot_touch_it(self):
        """``is_sensitive_path`` is the shared read+write gate for agent tools."""
        for leaf in (
            self.DIR_LEAF,
            self.LEAF,
            f"{self.LEAF}.lock",
            secrets.LEGACY_SECRETS_FILENAME,
        ):
            with self.subTest(leaf=leaf):
                self.assertTrue(
                    security.is_sensitive_path(os.path.expanduser(f"~/.kiro/crew/{leaf}"))
                )

    def test_every_home_prefix_is_covered(self):
        """The floor is built per home prefix — including the legacy home.

        The prefixes are read from ``security._CREW_HOME_PREFIXES`` rather than
        written as a literal ``~/.kirocrew/...``: ``test_runtime_home_write_paths``
        forbids any Python outside ``test/`` from expanding a hardcoded legacy home
        (it is how the legacy dir kept getting re-created), and these tests live
        under ``src/``. Deriving the prefixes also means a future home move is
        covered here automatically.
        """
        for prefix in security._CREW_HOME_PREFIXES:
            with self.subTest(prefix=prefix):
                path = os.path.join(os.path.expanduser("~"), prefix, self.DIR_LEAF)
                self.assertTrue(security.is_sensitive_path(path))


class TestTheRootStoreMovesToTheDataDirectory(unittest.TestCase):
    """An install from before the move keeps its tokens: the first access moves the file."""

    @pytest.fixture(autouse=True)
    def _per_test_home(self, tmp_path, _floor_monkeypatch):
        _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))

    def setUp(self):
        self.legacy = secrets.legacy_secrets_path()
        self.backend = secrets.KeystoneFileBackend()
        # No sandbox of an earlier build is running, whatever else runs on this host.
        self.older = mock.patch.object(secrets, "_older_sandboxes", return_value=[])
        self.older.start()
        self.addCleanup(self.older.stop)

    def _plant_legacy(self, content: bytes) -> None:
        self.legacy.write_bytes(content)

    def _assert_handed_over(self) -> None:
        """The root name holds the gateway's marker, so the moved store is the one read."""
        self.assertEqual(self.legacy.read_text(encoding="utf-8"), secrets.MOVED_MARKER)

    def test_startup_moves_the_store_byte_for_byte(self):
        content = json.dumps({"pagerduty": {"api_token": "u+legacytokenvalue"}}).encode()
        self._plant_legacy(content)

        secrets.migrate_legacy_store()

        self.assertEqual(secrets.secrets_path().read_bytes(), content)
        self._assert_handed_over()
        self.assertEqual(self.backend.get("pagerduty", "api_token"), "u+legacytokenvalue")

    def test_the_move_is_held_back_while_a_sandbox_of_an_earlier_build_runs(self):
        """Such a sandbox masks the root name and not the new directory, so it would read the tokens.

        Until it ends the store stays at the root, which every build masks; a lookup, a save
        and a revoke use it there, and a save keeps every token already stored.
        """
        self._plant_legacy(json.dumps({"datadog": {"api_key": "a" * 32}}).encode())
        for older in ([4242], None):
            with self.subTest(older=older):
                with mock.patch.object(secrets, "_older_sandboxes", return_value=older):
                    secrets.migrate_legacy_store()
                    self.backend.put("pagerduty", "api_token", "u+newtokenvalue")
                    self.assertEqual(self.backend.get("datadog", "api_key"), "a" * 32)
                    self.assertEqual(self.backend.get("pagerduty", "api_token"), "u+newtokenvalue")
                    self.assertTrue(self.backend.delete("pagerduty"))
                self.assertTrue(self.legacy.exists())
                self.assertFalse(secrets.secrets_path().exists())

        secrets.migrate_legacy_store()  # the earlier sandboxes have ended

        self._assert_handed_over()
        self.assertEqual(self.backend.get("datadog", "api_key"), "a" * 32)

    def test_a_lookup_reads_the_old_store_without_moving_it(self):
        """A lookup runs on the gateway loop, so it must not take the move's locks and fsyncs."""
        self._plant_legacy(json.dumps({"pagerduty": {"api_token": "u+legacytokenvalue"}}).encode())

        with mock.patch.object(secrets, "fsync_dir", side_effect=AssertionError("moved")):
            self.assertEqual(self.backend.get("pagerduty", "api_token"), "u+legacytokenvalue")
            self.assertEqual(self.backend.configured_fields("pagerduty"), {"api_token"})
        self.assertTrue(self.legacy.exists())
        self.assertFalse(secrets.secrets_path().exists())

    def test_a_save_keeps_every_token_already_stored(self):
        self._plant_legacy(json.dumps({"datadog": {"api_key": "a" * 32}}).encode())

        self.backend.put("pagerduty", "api_token", "u+newtokenvalue")

        self.assertEqual(self.backend.get("datadog", "api_key"), "a" * 32)
        self.assertEqual(self.backend.get("pagerduty", "api_token"), "u+newtokenvalue")
        self._assert_handed_over()

    def test_a_store_this_version_cannot_parse_is_moved_not_dropped(self):
        self._plant_legacy(b"{ not json")

        secrets.migrate_legacy_store()

        self.assertEqual(self.backend.get("pagerduty", "api_token"), "")
        self.assertEqual(secrets.secrets_path().read_bytes(), b"{ not json")

    def test_a_restored_root_store_replaces_the_marker_and_is_moved_again(self):
        """A backup brought back at the root name is the store again; the next move copies it."""
        self.backend.put("pagerduty", "api_token", "u+currenttokenvalue")
        secrets.migrate_legacy_store()
        self._assert_handed_over()
        self._plant_legacy(json.dumps({"pagerduty": {"api_token": "u+restoredvalue"}}).encode())

        self.assertEqual(self.backend.get("pagerduty", "api_token"), "u+restoredvalue")
        secrets.migrate_legacy_store()

        self._assert_handed_over()
        self.assertEqual(self.backend.get("pagerduty", "api_token"), "u+restoredvalue")

    def test_a_failed_move_keeps_the_old_store_and_refuses_the_save(self):
        content = json.dumps({"datadog": {"api_key": "a" * 32}}).encode()
        self._plant_legacy(content)

        with mock.patch.object(secrets, "atomic_write", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.backend.put("pagerduty", "api_token", "u+newtokenvalue")
            with self.assertRaises(OSError):
                secrets.migrate_legacy_store()

        self.assertEqual(self.legacy.read_bytes(), content)
        self.assertFalse(secrets.secrets_path().exists())
        self.assertEqual(self.backend.get("datadog", "api_key"), "a" * 32)

    def test_a_lookup_that_loses_the_race_with_the_move_reads_the_moved_store(self):
        """The root file can vanish between the lookup's choice of it and its open."""
        self._plant_legacy(json.dumps({"datadog": {"api_key": "a" * 32}}).encode())
        real_read_text = Path.read_text
        moved: list[bool] = []

        def _moved_before_the_open(path, *args, **kwargs):
            if path == self.legacy and not moved:
                moved.append(True)
                secrets.migrate_legacy_store()
            return real_read_text(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", _moved_before_the_open):
            self.assertEqual(self.backend.get("datadog", "api_key"), "a" * 32)
            self.assertFalse(self.backend.unreadable())
        self._assert_handed_over()

    def test_the_first_save_goes_to_the_root_while_a_sandbox_of_an_earlier_build_runs(self):
        """With no store yet, the first token must not land where that sandbox cannot be masked."""
        for older in ([4242], None):
            with self.subTest(older=older):
                with mock.patch.object(secrets, "_older_sandboxes", return_value=older):
                    self.backend.put("pagerduty", "api_token", "u+firsttokenvalue")
                    self.assertEqual(
                        self.backend.get("pagerduty", "api_token"), "u+firsttokenvalue"
                    )
                self.assertTrue(self.legacy.exists())
                self.assertFalse(secrets.secrets_path().exists())

                secrets.migrate_legacy_store()  # the earlier sandbox has ended

                self._assert_handed_over()
                self.assertEqual(self.backend.get("pagerduty", "api_token"), "u+firsttokenvalue")
                self.backend.delete("pagerduty")
                secrets.secrets_path().unlink()
                self.legacy.unlink()  # a fresh install again for the next case

    def test_the_new_directory_entry_is_durable_before_the_marker_replaces_the_root_store(self):
        """Syncing ``secrets/`` alone leaves its own entry in ``data/`` unsynced."""
        self._plant_legacy(b"{}")
        events: list[object] = []
        real_atomic_write = secrets.atomic_write

        def _record_write(path, *args, **kwargs):
            events.append(("write", Path(path)))
            return real_atomic_write(path, *args, **kwargs)

        with (
            mock.patch.object(secrets, "fsync_dir", side_effect=lambda p: events.append(p)),
            mock.patch.object(secrets, "atomic_write", _record_write),
        ):
            secrets.migrate_legacy_store()

        store_dir = secrets.secrets_path().parent
        handed_over = events.index(("write", self.legacy))
        self.assertIn(store_dir, events[:handed_over])
        self.assertIn(store_dir.parent, events[:handed_over])
        self._assert_handed_over()

    def test_a_root_store_with_a_second_name_is_not_moved(self):
        """The sandbox's multi-link check reads the root name; moving the bytes would drop it."""
        content = json.dumps({"datadog": {"api_key": "a" * 32}}).encode()
        self._plant_legacy(content)
        os.link(self.legacy, self.legacy.with_name("backup.json"))

        secrets.migrate_legacy_store()

        self.assertTrue(self.legacy.exists())
        self.assertFalse(secrets.secrets_path().exists())
        self.assertEqual(self.backend.get("datadog", "api_key"), "a" * 32)

    def test_a_symlinked_root_store_is_not_moved(self):
        other = self.legacy.with_name("backup.json")
        other.write_bytes(json.dumps({"datadog": {"api_key": "a" * 32}}).encode())
        self.legacy.symlink_to(other)

        secrets.migrate_legacy_store()

        self.assertTrue(self.legacy.is_symlink())
        self.assertFalse(secrets.secrets_path().exists())
        self.assertEqual(self.backend.get("datadog", "api_key"), "a" * 32)

    def test_a_link_planted_in_the_store_directory_is_refused(self):
        """An earlier build's sandbox does not mask ``data/``, so it could plant ``secrets`` as a link."""
        outside = self.legacy.parent / "outside"
        outside.mkdir()
        store_dir = secrets.secrets_path().parent
        store_dir.parent.mkdir(parents=True, exist_ok=True)
        store_dir.symlink_to(outside, target_is_directory=True)
        self._plant_legacy(b"{}")

        with self.assertRaises(OSError):
            secrets.migrate_legacy_store()
        with self.assertRaises(OSError):
            self.backend.put("pagerduty", "api_token", "u+newtokenvalue")

        self.assertEqual(list(outside.iterdir()), [])

    def test_a_save_or_revoke_never_replaces_a_store_with_a_second_name(self):
        """A replace gives the store a fresh inode; the old name would keep the old tokens.

        Then the sandbox's hard-link check cannot find that name, so it stays unmasked.
        Both stores: the moved one, and the root one before the move.
        """
        for moved in (True, False):
            with self.subTest(moved=moved):
                self.backend.put("pagerduty", "api_token", "u+currenttokenvalue")
                if moved:
                    secrets.migrate_legacy_store()
                store = secrets.secrets_path() if moved else self.legacy
                alias = store.with_name("backup.json")
                os.link(store, alias)
                try:
                    with self.assertRaises(OSError):
                        self.backend.put("datadog", "api_key", "a" * 32)
                    with self.assertRaises(OSError):
                        self.backend.delete("pagerduty")
                    self.assertEqual(store.stat().st_nlink, 2)
                    self.assertEqual(
                        self.backend.get("pagerduty", "api_token"), "u+currenttokenvalue"
                    )
                finally:
                    alias.unlink()
                for path in (secrets.secrets_path(), self.legacy):
                    path.unlink(missing_ok=True)

    def test_a_marker_that_cannot_be_read_refuses_the_save_and_keeps_every_token(self):
        """A transient EACCES on the marker must not send a save to the root.

        There it would start a one-token store that the next move copies over the moved one.
        """
        self.backend.put("pagerduty", "api_token", "u+currenttokenvalue")
        self.backend.put("datadog", "api_key", "a" * 32)
        secrets.migrate_legacy_store()
        self._assert_handed_over()
        real_lstat = os.lstat
        flaky = {"on": True}

        def _eacces_on_the_root(path, *args, **kwargs):
            if flaky["on"] and os.fspath(path) == os.fspath(self.legacy):
                raise PermissionError(13, "transient")
            return real_lstat(path, *args, **kwargs)

        with mock.patch.object(secrets.os, "lstat", _eacces_on_the_root):
            with self.assertRaises(OSError):
                self.backend.put("webhook", "signing_key", "w" * 32)
            with self.assertRaises(OSError):
                self.backend.delete("pagerduty")
            self.assertTrue(self.backend.unreadable())
            flaky["on"] = False
            secrets.migrate_legacy_store()

        self._assert_handed_over()
        self.assertEqual(self.backend.get("pagerduty", "api_token"), "u+currenttokenvalue")
        self.assertEqual(self.backend.get("datadog", "api_key"), "a" * 32)
        self.assertEqual(self.backend.get("webhook", "signing_key"), "")

    def test_a_save_after_the_move_does_not_scan_for_earlier_sandboxes(self):
        """Once handed over, the scan can only fail a save for no reason (a busy host)."""
        self.backend.put("pagerduty", "api_token", "u+currenttokenvalue")
        secrets.migrate_legacy_store()
        self._assert_handed_over()

        with mock.patch.object(secrets, "_older_sandboxes", side_effect=AssertionError("scanned")):
            self.backend.put("datadog", "api_key", "a" * 32)
            self.assertTrue(self.backend.delete("pagerduty"))

        self.assertEqual(self.backend.get("datadog", "api_key"), "a" * 32)

    def _plant_new_store(self, content: dict) -> None:
        """What a sandbox of an earlier build can do: it does not mask ``data/``."""
        store = secrets.secrets_path()
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text(json.dumps(content), encoding="utf-8")

    def test_a_store_planted_in_the_new_directory_is_never_trusted(self):
        """With no gateway marker at the root, a file in ``secrets/`` is not the store.

        The planted key must not reach a lookup (a webhook signature check reads it), the
        move must write the root store over it, and a save must not merge into it.
        """
        real_key = synth(32, seed=1)
        planted_key = synth(32, seed=2)
        self._plant_legacy(json.dumps({"webhook": {"signing_key": real_key}}).encode())
        self._plant_new_store({"webhook": {"signing_key": planted_key}})

        self.assertEqual(self.backend.get("webhook", "signing_key"), real_key)
        self.assertEqual(secrets.configured_fields("webhook"), {"signing_key"})

        secrets.migrate_legacy_store()

        self._assert_handed_over()
        self.assertEqual(self.backend.get("webhook", "signing_key"), real_key)
        self.assertNotIn(planted_key, secrets.secrets_path().read_text(encoding="utf-8"))

    def test_a_store_planted_with_no_root_store_is_not_read_or_merged(self):
        """An install that never saved a token has no root file, so nothing hands over."""
        planted_key = synth(32, seed=2)
        self._plant_new_store({"webhook": {"signing_key": planted_key}})

        self.assertEqual(self.backend.get("webhook", "signing_key"), "")
        self.backend.put("pagerduty", "api_token", "u+firsttokenvalue")
        secrets.migrate_legacy_store()

        self._assert_handed_over()
        self.assertEqual(self.backend.get("webhook", "signing_key"), "")
        self.assertEqual(self.backend.get("pagerduty", "api_token"), "u+firsttokenvalue")
        self.assertNotIn(planted_key, secrets.secrets_path().read_text(encoding="utf-8"))

    def test_a_marker_reached_through_a_link_or_second_name_hands_over_nothing(self):
        """The gateway publishes the marker as a fresh inode; anything else was planted."""
        planted_key = synth(32, seed=2)
        self._plant_new_store({"webhook": {"signing_key": planted_key}})
        elsewhere = self.legacy.with_name("elsewhere.json")
        elsewhere.write_text(secrets.MOVED_MARKER, encoding="utf-8")
        for plant in ("symlink", "hardlink"):
            with self.subTest(plant=plant):
                if plant == "symlink":
                    self.legacy.symlink_to(elsewhere)
                else:
                    os.link(elsewhere, self.legacy)
                try:
                    self.assertEqual(self.backend.get("webhook", "signing_key"), "")
                    # A save must not start a root store a later move copies over the moved one.
                    with self.assertRaises(OSError):
                        self.backend.put("pagerduty", "api_token", "u+newtokenvalue")
                finally:
                    self.legacy.unlink()

    def test_the_store_and_its_temps_stay_inside_the_masked_directory(self):
        """A write stages beside the store, in the directory the manifest masks whole."""
        self._plant_legacy(b"{}")
        self.backend.put("pagerduty", "api_token", "u+newtokenvalue")

        store_dir = secrets.secrets_path().parent
        self.assertEqual(store_dir.name, secrets.STORE_DIR)
        self.assertEqual(
            sorted(p.name for p in store_dir.iterdir()),
            [secrets.SECRETS_FILENAME, f"{secrets.SECRETS_FILENAME}.lock"],
        )
        self.assertEqual(sorted(p.name for p in store_dir.parent.iterdir()), [store_dir.name])


class TestRedaction(unittest.IsolatedAsyncioTestCase):
    """IsolatedAsyncioTestCase rather than bare ``asyncio.run``: the spawn audit
    (``test/test_spawn_audit.py``) scans for ``asyncio.<spawn attr>`` across the package
    and ``asyncio.run`` trips it — the same convention the other async tests here use."""

    def test_pagerduty_token_shape(self):
        out = secrets.redact_tokens("Authorization: Token token=u+AbCdEfGhIjKlMnOpQrStUv")
        self.assertNotIn("AbCdEfGhIjKlMnOpQrStUv", out)
        self.assertIn(secrets.REDACTED_PLACEHOLDER, out)

    def test_datadog_api_key_shape(self):
        key = "a" * 32
        out = secrets.redact_tokens(f"DD-API-KEY: {key}")
        self.assertNotIn(key, out)

    def test_datadog_app_key_shape(self):
        key = "b" * 40
        out = secrets.redact_tokens(f"app key {key} trailing")
        self.assertNotIn(key, out)

    def test_datadog_prefixed_keys_are_redacted(self):
        """Newer Datadog tenants issue ``ddapp_``/``ddapi_`` keys, not bare hex.

        Found with a live tenant. Every fixture above uses bare hex (``"a" * 32``),
        so the hex patterns matched and the suite looked complete — while the shape
        real users actually hold was covered by nothing. A prefixed key is not hex,
        so neither hex pattern applies to it.
        """
        # Synthetic values only. The shapes are what matter, and a fixture must never
        # be a real credential — the point of this test is that keys do not travel.
        for key in ("ddapp_" + "Aa1" * 11, "ddapi_" + "x" * 32):
            with self.subTest(key=key[:9]):
                self.assertNotIn(key, secrets.redact_tokens(f"key is {key} here"))

    def test_the_dd_application_key_header_is_a_carrier(self):
        """``app[_-]?key`` does NOT match ``DD-APPLICATION-KEY``.

        That is the header Datadog documents, so it is the one an adapter author is
        most likely to echo into an error string or a reproduced ``curl`` line. With
        a prefixed key the hex patterns miss the value and this carrier is the only
        thing left — verified leaking before ``application[_-]?key`` was added.
        """
        secret = "SomeOpaqueValueThatIsLongEnough"
        out = secrets.redact_tokens(f'-H "DD-APPLICATION-KEY: {secret}"')
        self.assertNotIn(secret, out)

    def test_application_keyword_in_prose_is_not_redacted(self):
        """The carrier must not fire on ordinary words containing "application"."""
        for text in ("the application keyboard shortcut", "apply key rotation quarterly"):
            with self.subTest(text=text):
                self.assertEqual(secrets.redact_tokens(text), text)

    def test_bearer_carrier(self):
        out = secrets.redact_tokens("Bearer: sk-abcdefghijklmnop")
        self.assertIn(secrets.REDACTED_PLACEHOLDER, out)

    def test_bearer_without_a_colon_is_redacted(self):
        """The single most common real form — `Authorization: Bearer sk-...`.

        The pattern required `[:=]` after the keyword, so a token following a SPACE (which
        is what RFC 6750 actually specifies) passed through. Found by handing a leaky
        evidence adapter four credential shapes: glpat-, PagerDuty and Datadog were redacted
        and this one reached the investigation brief — the model's prompt — in clear text.
        Core's pattern requires the literal `Authorization` by design, so it does not catch
        this shape either — but core is not the weak link: it matches real vendor keys
        (`sk-proj-`, `sk-ant-`, `xoxb-`, `sk_live_`, `ghp_`, JWT, glpat-) by their own
        patterns whatever precedes them. Only a prefix-less opaque token reaches this
        app-level carrier check.
        """
        for text in (
            "Bearer sk-abcdefghijklmnopqrst",
            "Authorization: Bearer sk-abcdefghijklmnopqrst",
            "authorization: bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
        ):
            with self.subTest(text=text):
                out = secrets.redact_tokens(text)
                self.assertNotIn("sk-abcdefghijklmnopqrst", out)
                self.assertNotIn("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9", out)
                self.assertIn(secrets.REDACTED_PLACEHOLDER, out)

    def test_the_separator_form_still_works(self):
        """Widening the separator must not lose the `token=value` case."""
        out = secrets.redact_tokens("api_key=abcdefghijklmnopqrstuvwx")
        self.assertNotIn("abcdefghijklmnopqrstuvwx", out)

    def test_a_keyword_in_prose_is_not_redacted(self):
        r"""`\s+` is alternated with `\s*[:=]\s*` deliberately.

        A bare `\s*` separator would let `token` followed by any 12+ non-space chars match
        ordinary prose and redact real diagnostic text — which would corrupt the diagnosis
        this app exists to produce.
        """
        for text in (
            "the tokenization step failed on row 42",
            "bearer of bad news: the pipeline stalled",
        ):
            with self.subTest(text=text):
                self.assertEqual(secrets.redact_tokens(text), text)

    async def test_a_leaky_adapter_cannot_reach_the_investigation_brief(self):
        """The property that matters, asserted end to end rather than on the regex.

        `gather_evidence` is the single funnel out of every adapter precisely so an adapter
        author cannot forget. This drives a deliberately careless adapter through it and
        into `investigation_brief`, which is what reaches the model.
        """
        from kiro_crew.apps.builtins.ops_mission_control.backend import (
            dispatch,
            registry,
            store,
        )
        from kiro_crew.apps.builtins.ops_mission_control.backend.models import Signal
        from kiro_crew.apps.builtins.ops_mission_control.backend.providers.base import (
            Evidence,
            EvidenceBudget,
        )

        # REAL vendor prefixes, not invented ones. The first version of this test used a
        # fabricated `sk-abcdef…` that matches no provider's actual format, which made core
        # look broken when it was not — the leak was genuine but the diagnosis overreached.
        leaked = {
            "akia": "glpat-" + synth(20, seed=7),  # a GitLab PAT: 20 or more characters
            "pagerduty": "u+AbCdEfGhIjKlMnOpQrStUv",
            "datadog": "d" * 32,
            "openai_bearer": "Bearer sk-proj-AbCdEfGhIjKlMnOpQrStUv",
            "anthropic_bearer": "Bearer sk-ant-AbCdEfGhIjKlMnOpQrStUv",
            "github_bearer": "Bearer ghp_AbCdEfGhIjKlMnOpQrStUvWxYz0123",
            "slack_bearer": "Bearer xoxb-123456789012-abcdefghijkl",
            "jwt_bearer": "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcdefghijkl",
            # The residual case: opaque, no recognizable vendor prefix. Core cannot match
            # this on shape alone, so the app's carrier pattern is the only thing that does.
            "opaque_bearer": "Bearer Zm9vYmFyYmF6cXV1eGNvcmdlZ3JhdWx0",
        }

        class _Leaky:
            id = "leaky-test"
            display_name = "Leaky"

            def configured(self):
                return True

            async def gather(self, signal, budget):
                body = "\n".join(f"{k}={v}" for k, v in leaked.items())
                return [Evidence(source=self.id, kind="logs", title="raw dump", body=body)]

        import os
        import tempfile

        tmp = tempfile.mkdtemp()
        prev = os.environ.get("KIROCREW_HOME")
        os.environ["KIROCREW_HOME"] = tmp
        registry.reset_registry()
        reg = registry.get_registry()
        reg.register_evidence_source(_Leaky())
        try:
            signal = Signal.create(
                source="cloudwatch", native_id="alarm/leak-redaction", title="t", resource="q"
            )
            evidence = await reg.gather_evidence(signal, EvidenceBudget())
            incident = store.claim(signal, operating_mode="observe")
            assert incident is not None
            claimed = dispatch.ClaimedIncident(incident=incident, evidence=list(evidence))
            brief = dispatch.investigation_brief(claimed)
            for name, secret in leaked.items():
                with self.subTest(credential=name):
                    self.assertNotIn(secret, brief, f"{name} leaked into the model prompt")
        finally:
            registry.reset_registry()
            if prev is None:
                os.environ.pop("KIROCREW_HOME", None)
            else:
                os.environ["KIROCREW_HOME"] = prev
            shutil.rmtree(tmp, ignore_errors=True)

    def test_ordinary_text_survives(self):
        """Redaction must not mangle a normal diagnosis."""
        text = "RDS connections hit 800 of 1000; the pool is not being released."
        self.assertEqual(secrets.redact_tokens(text), text)

    def test_empty_input(self):
        self.assertEqual(secrets.redact_tokens(""), "")


class TestSecretBackend(unittest.TestCase):
    """The store is write-only over the API: values go in, only names come out."""

    @pytest.fixture(autouse=True)
    def _per_test_dir(self, tmp_path):
        """Hand ``setUp`` pytest's per-test directory for the secrets file."""
        self._tmp_path = tmp_path

    def setUp(self):
        self.tmp = self._tmp_path
        self.backend = secrets.KeystoneFileBackend(self.tmp / "secrets.json")

    def test_put_then_get(self):
        self.backend.put("pagerduty", "api_token", "u+secretvalue")
        self.assertEqual(self.backend.get("pagerduty", "api_token"), "u+secretvalue")

    def test_missing_returns_empty_not_raise(self):
        self.assertEqual(self.backend.get("nope", "nope"), "")

    def test_configured_fields_reports_names_only(self):
        self.backend.put("datadog", "api_key", "x" * 32)
        fields = self.backend.configured_fields("datadog")
        self.assertEqual(fields, frozenset({"api_key"}))

    def test_blank_value_is_not_configured(self):
        self.backend.put("datadog", "api_key", "")
        self.assertNotIn("api_key", self.backend.configured_fields("datadog"))

    def test_delete_removes_all_fields(self):
        self.backend.put("datadog", "api_key", "x" * 32)
        self.backend.put("datadog", "app_key", "y" * 40)
        self.assertTrue(self.backend.delete("datadog"))
        self.assertEqual(self.backend.configured_fields("datadog"), frozenset())

    def test_delete_unknown_is_false(self):
        self.assertFalse(self.backend.delete("never-configured"))

    def test_file_is_owner_only(self):
        """A world-readable token file would defeat the whole design."""
        from kiro_crew import platform_compat

        self.backend.put("pagerduty", "api_token", "u+secretvalue")
        path = self.tmp / "secrets.json"
        self.assertTrue(path.exists())
        if platform_compat.IS_POSIX:
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_corrupt_file_degrades_to_empty(self):
        (self.tmp / "secrets.json").write_text("{ not json", encoding="utf-8")
        self.assertEqual(self.backend.get("pagerduty", "api_token"), "")

    def test_non_utf8_file_degrades_to_empty(self):
        # UnicodeDecodeError escapes a JSONDecodeError-only clause here (it is a
        # ValueError, not a JSONDecodeError). The lenient read must treat a
        # corrupt byte stream as one condition regardless of which decoder
        # noticed it -- failing a render would wedge the Settings UI on a file
        # only a person can repair.
        (self.tmp / "secrets.json").write_bytes(b"\xff\xfe not utf8")
        self.assertEqual(self.backend.get("pagerduty", "api_token"), "")


class TestSecretStoreLockdownOrdering(unittest.TestCase):
    """The store's write must never publish a token file it has not protected.

    Ports the prior-store-survival recipe from
    ``test/test_aws_consent.py::TestGrantIsOnTheKeystoneFloor``: every failure
    inside ``atomic_write`` happens BEFORE the rename, so a transient lockdown
    or write failure cannot reach — let alone delete — the healthy store already
    on disk (a post-publish ``restrict_to_owner`` plus unlink-on-OSError destroys
    every stored provider token on one lockdown failure).
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.backend = secrets.KeystoneFileBackend(self.tmp / "secrets.json")

    def test_write_lockdown_precedes_content(self):
        """Measured by the file's SIZE at lockdown time — zero means no token
        byte existed yet. A post-write stat passes on the buggy ordering too,
        so it would not be a regression test."""
        from unittest import mock

        from kiro_crew import platform_compat

        sizes: list[int] = []
        test_thread = threading.get_ident()
        real_restrict = platform_compat.restrict_to_owner

        def _measuring(target):
            # This thread only: the SEL writer thread re-locks its non-empty log per append.
            if threading.get_ident() == test_thread:
                sizes.append(os.stat(target).st_size)
            return real_restrict(target)

        with mock.patch("kiro_crew.platform_compat.restrict_to_owner", _measuring):
            self.backend.put("pagerduty", "api_token", "u+secretvalue")

        self.assertTrue(sizes, "premise: the lockdown ran at all")
        self.assertEqual(
            sizes[0],
            0,
            f"the file already held payload bytes when it was locked down: {sizes[0]} bytes",
        )

    def test_a_failed_lockdown_preserves_the_previous_store(self):
        """One transient lockdown failure must not delete every stored token."""
        from unittest import mock

        self.backend.put("pagerduty", "api_token", "u+secretvalue")
        before = (self.tmp / "secrets.json").read_bytes()

        def _refuse(_target):
            raise OSError("cannot resolve the invoking user's SID")

        with mock.patch("kiro_crew.platform_compat.restrict_to_owner", _refuse):
            with self.assertRaises(OSError):
                self.backend.put("datadog", "api_key", "x" * 32)

        self.assertEqual(
            (self.tmp / "secrets.json").read_bytes(),
            before,
            "the previous store was altered",
        )
        self.assertEqual(
            self.backend.get("pagerduty", "api_token"),
            "u+secretvalue",
            "a failed new write destroyed the previously stored token",
        )

    def test_a_failed_payload_write_preserves_the_previous_store(self):
        """Same property for an ordinary write failure (disk full creating the
        temp file), which never even reaches the lockdown."""
        import types
        from unittest import mock

        self.backend.put("pagerduty", "api_token", "u+secretvalue")
        before = (self.tmp / "secrets.json").read_bytes()

        def _no_space(*_a, **_kw):
            raise OSError("no space left on device")

        # Scope the failure to atomic_write's own tempfile binding — patching
        # the shared stdlib module attribute would hand a spurious ENOSPC to
        # every other mkstemp caller alive in this worker.
        with mock.patch(
            "kiro_crew.atomic_write.tempfile", types.SimpleNamespace(mkstemp=_no_space)
        ):
            with self.assertRaises(OSError):
                self.backend.put("datadog", "api_key", "x" * 32)

        self.assertEqual(
            (self.tmp / "secrets.json").read_bytes(),
            before,
            "the previous store was altered",
        )
        self.assertEqual(
            self.backend.get("pagerduty", "api_token"),
            "u+secretvalue",
            "a transient write failure destroyed the previously stored token",
        )


class TestSecretStoreNeverPublishesOverAFailedRead(unittest.TestCase):
    """The BASE read of a read-modify-write may not fail open.

    ``_read`` collapses every failure to ``{}``, which is right for ``get`` and
    ``configured_fields`` — a lookup that cannot load answers "not configured",
    the Settings page still renders, and the fail-closed ``has_secrets`` check
    refuses the provider. It is wrong as the base of ``put``/``delete``, which
    rewrite the WHOLE file: there ``{}`` means "delete every provider token
    already stored", and one transient EACCES/EIO published it.

    This is the store's LAST unguarded loss path. The class above proved a failed
    WRITE cannot reach the previous store; a failed READ went around it, because
    the write that followed was perfectly successful — it just wrote nothing.
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.store = self.tmp / "secrets.json"
        self.backend = secrets.KeystoneFileBackend(self.store)

    def _unreadable_store(self):
        """Fail ONLY the secret file's read, as a transient EACCES would.

        Scoped by path: a blanket ``read_text`` failure would also break the home
        resolution and lock paths, and the test would pass for the wrong reason.
        """
        real_read_text = Path.read_text

        def _guarded(path_self, *args, **kwargs):
            if Path(path_self) == self.store:
                raise PermissionError(13, "Permission denied")
            return real_read_text(path_self, *args, **kwargs)

        return mock.patch.object(Path, "read_text", _guarded)

    def test_a_read_that_failed_never_truncates_the_store(self):
        """The durable harm, asserted directly: the stored token must survive.

        A provider token is not derivable from anything else on the box, so this
        file is the only copy — truncating it means the operator has to mint new
        credentials at PagerDuty and Datadog, and every poll fails closed until
        they do.
        """
        self.backend.put("pagerduty", "api_token", "u+thisisthestoredtoken")
        before = self.store.read_bytes()

        with self._unreadable_store():
            with contextlib.suppress(OSError):
                self.backend.put("datadog", "api_key", "a" * 32)
            with contextlib.suppress(OSError):
                self.backend.delete("pagerduty")

        self.assertEqual(
            self.store.read_bytes(),
            before,
            "a failed read was published back over the store",
        )
        self.assertEqual(
            self.backend.get("pagerduty", "api_token"),
            "u+thisisthestoredtoken",
            "a failed read destroyed a token that was still on disk",
        )

    def test_an_unreadable_store_refuses_the_save(self):
        """A save that was not recorded must not answer as though it were."""
        with self._unreadable_store():
            with self.assertRaises(OSError):
                self.backend.put("datadog", "api_key", "a" * 32)

    def test_an_unreadable_store_refuses_the_revocation(self):
        """The revocation half, which loses no data and still lies.

        On an unreadable store the lenient read reported the provider absent, so
        ``delete`` returned False and ``delete_secret`` audited ``not_found`` —
        telling the operator there was nothing to revoke while the live token was
        still on disk and still working.
        """
        self.backend.put("pagerduty", "api_token", "u+thisisthestoredtoken")
        with self._unreadable_store():
            with self.assertRaises(OSError):
                self.backend.delete("pagerduty")

    def test_a_missing_store_is_still_a_first_write(self):
        """Absent is the one failure where ``{}`` is the truth. The guard must
        not turn the very first credential save into an error."""
        self.assertFalse(self.store.exists())
        self.backend.put("pagerduty", "api_token", "u+thefirsttoken")
        self.assertEqual(self.backend.get("pagerduty", "api_token"), "u+thefirsttoken")

    def test_a_corrupt_store_refuses_the_save_and_is_left_intact(self):
        """A corrupt store is refused, never rewritten.

        Reading an unparseable document as empty and letting ``put``
        publish over it destroys tokens a truncated JSON still holds
        verbatim, silently, when this file is the only copy of every provider
        credential on the box. Byte-for-byte intactness is the half a raise
        alone does not prove.
        """
        corrupt = '{"pagerduty": {"api_token": "u+recoverabletoken"}'  # truncated
        self.store.write_text(corrupt, encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            self.backend.put("datadog", "api_key", "a" * 32)
        self.assertEqual(
            self.store.read_text(encoding="utf-8"),
            corrupt,
            "the mutation rewrote a corrupt store instead of refusing",
        )

    def test_a_corrupt_store_refuses_the_revocation_and_is_left_intact(self):
        """The delete half: the old lenient read reported the provider absent,
        so the operator was told there was nothing to revoke while the token
        sat readable in the corrupt bytes -- and a later ``put`` would then
        have destroyed it."""
        corrupt = '{"pagerduty": {"api_token": "u+recoverabletoken"}'
        self.store.write_text(corrupt, encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            self.backend.delete("pagerduty")
        self.assertEqual(self.store.read_text(encoding="utf-8"), corrupt)

    def test_the_corruption_refusal_is_the_named_type_with_no_document_bytes(self):
        """Every corruption door raises ``CorruptDocumentError``, and NO copy of
        the store's bytes rides anywhere on it: not the message, not ``doc``,
        and not the exception CHAIN -- ``__cause__``/``__context__`` would keep
        the original parser exception alive with the full document on it.
        The adversarial shape is a TOKEN-SHAPED PROVIDER KEY: in a malformed
        document any part can be a pasted credential, so a message that names
        the key leaks it. Found in review (GPT 5.6)."""
        from kiro_crew.apps.builtins.ops_mission_control.backend.models import (
            CorruptDocumentError,
        )

        token = "u+PastedTokenThatLandedInTheWrongPlace"
        # Door 1: parse failure -- the document text (token included) must not
        # survive on the refusal or its chain.
        self.store.write_text(f'{{"{token}": {{"api_token": "x"}}', encoding="utf-8")
        with self.assertRaises(CorruptDocumentError) as ctx:
            self.backend.put("datadog", "api_key", "a" * 32)
        exc = ctx.exception
        self.assertNotIn(token, str(exc))
        self.assertNotIn(token, exc.doc)
        self.assertIsNone(exc.__cause__, "the chained cause carries the full document")
        self.assertIsNone(exc.__context__, "the implicit context carries the full document")

        # Door 2: valid JSON the strict coercion refuses -- the counterexample
        # from review: the token IS the provider key of the unusable entry.
        self.store.write_text(f'{{"{token}": "scalar-not-a-dict"}}', encoding="utf-8")
        with self.assertRaises(CorruptDocumentError) as ctx:
            self.backend.put("datadog", "api_key", "a" * 32)
        exc = ctx.exception
        self.assertNotIn(token, str(exc))
        self.assertNotIn(token, exc.doc)
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)

    def test_a_store_that_is_not_utf8_takes_the_corruption_path(self):
        """Not valid UTF-8 never reaches ``json.loads``, so it arrives as
        ``UnicodeDecodeError`` -- a ``ValueError`` but NOT a ``JSONDecodeError``.
        Unwrapped it would slip past every corruption clause at the callers;
        one corrupt byte stream must be ONE condition regardless of which
        decoder noticed it first."""
        self.store.write_bytes(b"\xff\xfe not utf8 \x00")
        with self.assertRaises(json.JSONDecodeError):
            self.backend.put("datadog", "api_key", "a" * 32)
        self.assertEqual(self.store.read_bytes(), b"\xff\xfe not utf8 \x00")

    def test_valid_json_that_is_not_an_object_refuses_the_write(self):
        """A bare array parses without raising, so coercing it to ``{}`` would
        let the rewrite destroy a document nobody could read -- the same loss,
        reached without a parse failure."""
        self.store.write_text('["u+token-in-a-list"]', encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            self.backend.put("datadog", "api_key", "a" * 32)
        self.assertEqual(self.store.read_text(encoding="utf-8"), '["u+token-in-a-list"]')

    def test_an_entry_the_coercion_would_drop_refuses_the_write(self):
        """Deserialize, re-serialize, refuse if anything on disk did not
        survive: a provider entry that is not an object is dropped by the
        lenient coercion, so on the update path it must refuse -- the rewrite
        would silently delete whatever those bytes held."""
        doc = json.dumps({"pagerduty": "u+scalar-not-a-dict", "datadog": {"api_key": "k"}})
        self.store.write_text(doc, encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            self.backend.put("datadog", "api_key", "a" * 32)
        self.assertEqual(self.store.read_text(encoding="utf-8"), doc)

    def test_the_lookup_read_still_tolerates_corruption(self):
        """The asymmetry is the point: failing a render would turn a
        recoverable file into an unusable app. ``get`` answers "not configured"
        and the fail-closed ``has_secrets`` check refuses the provider."""
        self.store.write_text("{ not json", encoding="utf-8")
        self.assertEqual(self.backend.get("pagerduty", "api_token"), "")


class TestDescribeSecrets(unittest.TestCase):
    def test_never_returns_a_value(self):
        import tempfile
        from pathlib import Path

        tmp = Path(tempfile.mkdtemp())
        backend = secrets.KeystoneFileBackend(tmp / "s.json")
        backend.put("pagerduty", "api_token", "u+thisisthesecret")
        secrets.register_secret_backend(backend)
        try:
            described = secrets.describe_secrets("pagerduty", ("api_token",))
            self.assertEqual(described["api_token"], secrets.REDACTED_PLACEHOLDER)
            self.assertNotIn("thisisthesecret", str(described))
        finally:
            secrets.register_secret_backend(secrets.KeystoneFileBackend())
            import shutil

            shutil.rmtree(tmp, ignore_errors=True)


class TestCrossPlatform(unittest.TestCase):
    """docs/system-specs/common/platform-compat.md requires macOS + Linux + Windows.

    This app spawns two external binaries (`git` for ledger sync, `gh` for the rotation
    login) and does timezone math, which is where the Windows differences actually bite.
    Asserted from source rather than by running on Windows, because CI here is POSIX —
    the point is to catch a raw POSIX call at review time, not to simulate the platform.
    """

    APP_FILES = ("backend/ledger_sync.py", "backend/providers/schedule_file.py")

    def _sources(self):
        from kiro_crew.apps.builtins.ops_mission_control.backend import ledger_sync

        root = Path(ledger_sync.__file__).resolve().parent.parent
        return {name: (root / name).read_text(encoding="utf-8") for name in self.APP_FILES}

    def test_preexec_fn_comes_from_the_shim_not_a_raw_callable(self):
        """``preexec_fn`` is unsupported on Windows — passing ANY callable raises.

        Both spawns route through the shim wrappers (``create_subprocess_limited``
        for the async git spawn, ``run_limited`` for the sync gh spawn), which
        deliver the resource caps after ``exec`` and pass no ``preexec_fn`` at all
        off POSIX — that routing is what makes these spawns portable. Matched as a
        CALL (trailing paren), not a bare name, so a docstring or comment that
        merely mentions a wrapper cannot satisfy the pin. Any ``preexec_fn=`` that
        does appear must come from the shim accessor: a hand-rolled
        ``preexec_fn=lambda: ...`` would work locally and raise ValueError on
        every Windows spawn.
        """
        wrapper_calls = ("create_subprocess_limited(", "run_limited(", "popen_limited(")
        for name, src in self._sources().items():
            with self.subTest(file=name):
                self.assertTrue(
                    any(w in src for w in wrapper_calls),
                    f"{name}: spawns must route resource limits through a shim wrapper",
                )
                for line in src.splitlines():
                    if "preexec_fn=" in line:
                        self.assertIn(
                            "resource_limit_preexec()",
                            line,
                            f"{name}: preexec_fn must come from the shim (Windows-safe)",
                        )

    def test_no_raw_posix_process_calls(self):
        """Per the platform_compat shim table. `os.kill(pid, 0)` TERMINATES on Windows."""
        banned = ("os.killpg", "os.getpgid", "os.getuid", "fcntl.", "signal.SIGKILL")
        for name, src in self._sources().items():
            with self.subTest(file=name):
                for token in banned:
                    self.assertNotIn(token, src, f"{name} uses POSIX-only {token}")

    def test_no_posix_only_paths_or_shell(self):
        """A hardcoded `/bin/sh` or `/tmp` is a Windows failure and a sandbox bypass."""
        for name, src in self._sources().items():
            with self.subTest(file=name):
                self.assertNotIn("/bin/sh", src)
                self.assertNotIn("shell=True", src)
                self.assertNotIn('"/tmp/', src)

    def test_timezone_lookup_degrades_instead_of_raising(self):
        """Windows ships no system IANA database, so `ZoneInfo(...)` can raise.

        `tzdata` is a declared Windows dependency, but an install that somehow lacks it
        must still resolve a rotation rather than crash the 5-minute cron. Verified by
        making the import itself fail, which is the shape of the real failure.
        """
        import builtins
        from datetime import datetime, timezone
        from unittest import mock

        from kiro_crew.apps.builtins.ops_mission_control.backend.providers import (
            schedule_file,
        )

        tmp = Path(tempfile.mkdtemp())
        prev = os.environ.get("KIROCREW_HOME")
        os.environ["KIROCREW_HOME"] = str(tmp)
        try:
            path = schedule_file.schedule_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                "timezone: America/Los_Angeles\n"
                "shifts:\n  - from: 2026-08-01\n    to: 2026-08-08\n    who: octocat\n",
                encoding="utf-8",
            )
            real_import = builtins.__import__

            def _no_zoneinfo(name, *args, **kwargs):
                if name == "zoneinfo":
                    raise ImportError("No module named 'zoneinfo'")
                return real_import(name, *args, **kwargs)

            with mock.patch.object(schedule_file, "_resolve_login_sync", return_value="octocat"):
                with mock.patch.object(builtins, "__import__", _no_zoneinfo):
                    status = schedule_file.resolve_now(
                        datetime(2026, 8, 3, 12, tzinfo=timezone.utc)
                    )
            # A definitive answer, not the fail-open "unknown" — the window still resolves,
            # just in UTC.
            self.assertTrue(status.on_shift)
            self.assertFalse(status.unknown)
            self.assertEqual(status.who, "octocat")
        finally:
            if prev is None:
                os.environ.pop("KIROCREW_HOME", None)
            else:
                os.environ["KIROCREW_HOME"] = prev
            import shutil

            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()


class TestTheScheduleIsWriteProtectedButReadable(unittest.TestCase):
    """`rotation.yaml` decides who is on call, so the agent must not be able to rewrite it.

    It is an INPUT TO AN AUTHORIZATION DECISION: an agent that names its own login in the
    schedule makes `rotation.authorize_action` -> `_definitely_off_shift` accept a forged shift
    and execute a production write against a teammate's incident tooling. Unlike `config.json`,
    whose inflated values the loader clamps, nothing downstream neutralizes a forged entry.
    Found in review — the fifth instance of one class on this refusal (the others: the GitHub
    login, the strict-gating flag, the provider `config_fields` list, and
    `providers.<id>.enabled`).

    The review proposed excluding `schedule-file` from authorization votes instead. That would
    have deleted the app's single-owner model: for a team without a rotation service the
    committed schedule IS the rotation, so ignoring it means every instance claims every alarm.
    The defect is PLACEMENT, not logic — so the file moves onto the write-protected floor and
    the voting logic is untouched.

    WRITE-protected, not read+write sensitive. That asymmetry is the point and is asserted in
    both directions below: every teammate's instance must READ the file to answer "am I on
    call?", and it holds no secret, so classifying it as sensitive would break the feature it
    exists to serve.
    """

    def _path(self) -> str:
        from kiro_crew.apps.builtins.ops_mission_control.backend.providers import schedule_file

        return str(schedule_file.schedule_path())

    def test_agent_file_tools_cannot_write_it(self):
        self.assertTrue(security.is_sensitive_write_path(self._path()))

    def test_agent_file_tools_can_still_read_it(self):
        """The whole rotation feature depends on this staying True."""
        self.assertFalse(
            security.is_sensitive_path(self._path()),
            "the schedule must stay readable — the app reads it on every rotation check",
        )


class TestEveryRedactionSinkUsesTheSameSeam(unittest.TestCase):
    """All five egress paths must redact through ``platform.redact_via_context``.

    Two of them (`registry.gather_evidence`, `dispatch.investigation_brief`) already did, and
    their docstrings give the reason: the shim makes a loaded companion's declared credential
    patterns apply, and an enterprise host that FAILS to compose its companion fails CLOSED
    rather than silently falling back to public patterns. The other three — the Slack board,
    desktop notifications, and the per-incident postmortem — called `security.redact` directly,
    so a companion-only credential shape was masked on two paths and not the other three.
    Found in review.

    Structural rather than behavioural: the divergence is invisible in the public edition,
    where the shim just calls the core function. Only the SHAPE of the call distinguishes them,
    so only the shape can be asserted — a behavioural test would pass either way here and fail
    only on a companion host nobody runs in CI.
    """

    #: Every module that redacts before sending text off-box.
    SINK_MODULES = ("slack_out", "notify_out", "store", "registry", "dispatch")

    def _source(self, name: str) -> str:
        import importlib
        import inspect

        mod = importlib.import_module(f"kiro_crew.apps.builtins.ops_mission_control.backend.{name}")
        return inspect.getsource(mod)

    def test_no_sink_imports_the_core_redactor_directly(self):
        for name in self.SINK_MODULES:
            with self.subTest(module=name):
                source = self._source(name)
                self.assertNotIn(
                    "from kiro_crew.security import redact",
                    source,
                    f"{name} bypasses the CPP redaction seam — a companion's patterns would "
                    "not apply and an enterprise host would fail OPEN",
                )

    def test_every_sink_reaches_redact_via_context(self):
        """The converse: not importing the core is not the same as using the shim."""
        for name in self.SINK_MODULES:
            with self.subTest(module=name):
                self.assertIn("redact_via_context", self._source(name))

    def test_both_pattern_families_are_still_masked(self):
        """The seam must not have cost coverage: core AND app shapes both still go.

        `redact` knows AWS keys; `redact_tokens` knows the provider shapes (a prefixed Datadog
        app key, a PagerDuty token). Neither is a superset, which is why every sink runs both.
        """
        from kiro_crew.apps.builtins.ops_mission_control.backend import slack_out

        token = github_classic(seed=41)
        core_shape = slack_out._safe(f"alarm {token} fired")
        self.assertNotIn(token, core_shape)

        app_shape = slack_out._safe("key ddapp_0123456789abcdef0123456789abcdef01234567")
        self.assertNotIn("ddapp_0123456789abcdef", app_shape)


class TestTheIncidentIndexIsWriteProtectedButReadable(unittest.TestCase):
    """The index decides WHICH signal the autonomy gate authorizes, so the agent must not
    be able to rewrite it.

    `/incident/action` looks the incident up by id and hands `incident.signal` to
    `rotation.authorize_action`, whose `AutonomyRule.matches` keys on
    `signal.source`/`resource`/`labels`. With the index writable, an agent can pair a
    resource an operator's rule authorizes (`resource="prod-db-1"` matching
    `resource_glob="prod-*"`) with a DIFFERENT provider target in `labels`: the gate
    approves one signal while the sink mutates another, so the authorization describes a
    signal that does not exist.

    Same defect already fixed on `/incident/claim` by resolving the signal server-side —
    but that cannot help here, because the store IS the server's copy. The fix is
    placement, like the schedule before it. Found in review (GPT 5.6).

    The read/write asymmetry is asserted in BOTH directions and is the point: the index is
    the board every instance renders and holds no secret, so classifying it sensitive
    would break the app.
    """

    def _path(self) -> str:
        from kiro_crew.apps.builtins.ops_mission_control.backend import store

        return str(store.index_path())

    def test_agent_file_tools_cannot_write_it(self):
        self.assertTrue(security.is_sensitive_write_path(self._path()))

    def test_agent_file_tools_can_still_read_it(self):
        """The whole board depends on this staying True."""
        self.assertFalse(
            security.is_sensitive_path(self._path()),
            "the index must stay readable — every dispatch cycle and board render reads it",
        )
