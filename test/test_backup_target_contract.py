"""The backup target contract (T3), resume after a kill (T8) and the quota sentences (T10).

``run_contract`` is the same script a real server is held to; here it runs against the
in-process fake, and each mutation the fake offers must turn it red.
"""

from __future__ import annotations

import pytest
from fakefiles.contract import commit_manifest, run_contract, sha, upload_pack
from fakefiles.fakefiles_hooks import FaultHooks, FixedClock, SimulatedKill
from fakefiles.fakefiles_server import FakeFiles

from kiro_crew.backup_target import BackupTarget, BackupTargetError, classify_429


def test_the_fake_walks_the_whole_contract() -> None:
    run_contract(FakeFiles())


def test_the_fake_satisfies_the_protocol() -> None:
    target: BackupTarget = FakeFiles()  # type-level: every protocol method exists on the fake
    for name in (
        "create_set",
        "list_sets",
        "begin_run",
        "renew_run",
        "check_packs",
        "create_pack_upload",
        "put_upload",
        "finalize_upload",
        "create_manifest_upload",
        "commit_run",
        "list_runs",
        "get_run",
        "get_pack_download",
        "fetch_download",
    ):
        assert callable(getattr(target, name))


def test_the_contract_is_red_when_finalize_skips_the_sha256_check() -> None:
    with pytest.raises(AssertionError):
        run_contract(FakeFiles(hooks=FaultHooks(skip_sha256_check=True)))


def test_the_contract_is_red_when_begin_refuses_an_open_run() -> None:
    with pytest.raises(BackupTargetError):
        run_contract(FakeFiles(hooks=FaultHooks(refuse_open_run_begin=True)))


def test_second_run_uploads_exactly_one_new_pack() -> None:
    fake = FakeFiles()
    run_contract(fake)
    # Two packs in run one, one changed pack in run two.
    assert len(fake.pack_puts) == 3


def test_renew_never_passes_max_until() -> None:
    clock = FixedClock()
    fake = FakeFiles(clock=clock)
    set_id = fake.create_set("i", "l")["setId"]
    begun = fake.begin_run(set_id, install_id="i")
    clock.advance(days=13, hours=20)
    renewed = fake.renew_run(set_id, begun["runId"], install_id="i")
    assert renewed["leaseUntil"] == begun["maxUntil"]


def test_a_run_past_max_until_cannot_be_renewed_filled_or_made_head() -> None:
    clock = FixedClock()
    fake = FakeFiles(clock=clock)
    set_id = fake.create_set("i", "l")["setId"]
    run_id = fake.begin_run(set_id, install_id="i")["runId"]
    upload_id = fake.create_manifest_upload(set_id, run_id, sha(b"m"), 1)["uploadId"]
    fake.put_upload(upload_id, b"m")
    clock.advance(days=30)
    for call in (
        lambda: fake.renew_run(set_id, run_id, install_id="i"),
        lambda: fake.check_packs(set_id, run_id, []),
        lambda: fake.create_manifest_upload(set_id, run_id, sha(b"m"), 1),
        lambda: fake.commit_run(
            set_id,
            run_id,
            manifest_sha256=sha(b"m"),
            manifest_upload_id=upload_id,
            if_head=None,
        ),
    ):
        with pytest.raises(BackupTargetError) as refused:
            call()
        assert (refused.value.status, refused.value.code) == (404, "not_found")
    assert fake.list_sets()["sets"][0]["headRunId"] is None


def test_a_set_of_another_install_needs_takeover() -> None:
    fake = FakeFiles()
    set_id = fake.create_set("a", "one")["setId"]
    with pytest.raises(BackupTargetError) as refused:
        fake.begin_run(set_id, install_id="b")
    assert (refused.value.status, refused.value.code) == (409, "install_mismatch")
    assert fake.begin_run(set_id, install_id="b", takeover=True)["resumed"] is False


def test_a_fifth_set_is_refused() -> None:
    fake = FakeFiles()
    for n in range(4):
        fake.create_set(f"i{n}", f"l{n}")
    with pytest.raises(BackupTargetError) as refused:
        fake.create_set("i4", "l4")
    assert refused.value.code == "set_limit"


class TestResumeAfterKill:
    """T8: a run killed after N of M packs is resumed by the same begin and uploads M-N."""

    def test_rerun_uploads_only_the_missing_packs(self) -> None:
        packs = [bytes([n]) * 64 for n in range(5)]
        fake = FakeFiles(hooks=FaultHooks(kill_after_n_packs=2))
        set_id = fake.create_set("i", "l")["setId"]
        run_id = fake.begin_run(set_id, install_id="i")["runId"]
        with pytest.raises(SimulatedKill):
            for pack in packs:
                upload_pack(fake, set_id, run_id, pack)
        assert len(fake.pack_puts) == 2

        fake.hooks.kill_after_n_packs = None
        resumed = fake.begin_run(set_id, install_id="i")
        assert resumed["resumed"] is True and resumed["runId"] == run_id
        missing = fake.check_packs(set_id, run_id, [sha(p) for p in packs])["missing"]
        assert missing == [sha(p) for p in packs[2:]]
        for pack in packs:
            if sha(pack) in missing:
                upload_pack(fake, set_id, run_id, pack)
        assert len(fake.pack_puts) == 5  # M-N more, never a re-upload of the landed two
        commit_manifest(fake, set_id, run_id, b"{}", None)
        assert len(fake.list_runs(set_id)) == 1


class TestQuotaSentences:
    """T10: the client tells the refusals apart by sentence prefix, never by status alone."""

    @pytest.mark.parametrize("kind", ["daily", "total", "rate"])
    def test_each_refusal_is_classified(self, kind: str) -> None:
        fake = FakeFiles()
        set_id = fake.create_set("i", "l")["setId"]
        run_id = fake.begin_run(set_id, install_id="i")["runId"]
        fake.refuse_next_upload = kind
        with pytest.raises(BackupTargetError) as refused:
            upload_pack(fake, set_id, run_id, b"x" * 32)
        assert refused.value.status == 429
        assert classify_429(str(refused.value)) == kind

    def test_item_quota_is_a_total_class_stop(self) -> None:
        assert classify_429("item quota exceeded: too many files") == "item"

    def test_unknown_429_is_a_rate_backoff(self) -> None:
        assert classify_429("slow down") == "rate"

    def test_daily_cap_resumes_after_midnight_utc(self) -> None:
        clock = FixedClock()
        fake = FakeFiles(clock=clock, daily_bytes=100)
        set_id = fake.create_set("i", "l")["setId"]
        run_id = fake.begin_run(set_id, install_id="i")["runId"]
        upload_pack(fake, set_id, run_id, b"a" * 80)
        with pytest.raises(BackupTargetError) as refused:
            upload_pack(fake, set_id, run_id, b"b" * 80)
        assert classify_429(str(refused.value)) == "daily"
        clock.advance(days=1)
        clock.set(clock.now().replace(hour=0, minute=1))
        upload_pack(fake, set_id, run_id, b"b" * 80)
        assert fake.list_sets()["quota"]["usedTodayBytes"] == 80
