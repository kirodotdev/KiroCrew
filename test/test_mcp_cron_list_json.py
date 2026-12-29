"""``cron_list`` JSON mode.

This mode exists because a sandboxed skill script can read neither thing it needs.
The job store is only sandbox-visible as a carve-out for ``mcp_cron`` itself, and
reading it directly bypasses the ownership filter, so a non-owner sharing one data
home would see every participant's job metadata. The run history is masked
outright, and on Linux the mask is an empty writable directory -- so a direct read
reports zero runs for every job and is indistinguishable from a job that has never
fired. Only the gateway can see it.

So the tests here pin three things:

* Ownership still scopes the payload. The JSON mode must not become a way around
  the filter the text modes apply.
* An unreadable history is reported as UNKNOWN, never as zero runs. That is the
  masked-directory failure mode, and reporting it as an empty tally would turn a
  missing read into a confident "this job does nothing".
* The payload bounds itself and says so. The response-level cap is a blind tail
  slice, which would hand a consumer an unparseable JSON document.
"""

from __future__ import annotations

import io
import json
import urllib.error
from unittest.mock import patch

import pytest

from kiro_crew import mcp_cron
from kiro_crew.cron import CronJob, CronSchedule
from kiro_crew.testing.synthetic_credentials import github_classic


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr("kiro_crew.cron._DEFAULT_DIR", tmp_path)
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:json-slot")
    yield


def _job(**over) -> CronJob:
    fields = {
        "id": "j1",
        "name": "poller",
        "message": "Check the timestamp.",
        "schedule": CronSchedule(kind="every", every_secs=3600),
        "session_key": "dashboard:json-slot",
    }
    fields.update(over)
    return CronJob(**fields)


def _call(jobs, stats=None, reason=""):
    """Run the tool with a fixed job list and a stubbed history fetch."""
    with (
        patch.object(mcp_cron.CronService, "list_jobs", return_value=jobs),
        patch.object(mcp_cron, "_fetch_history_stats", return_value=(stats or {}, reason)),
    ):
        return mcp_cron._call_tool_inner("cron_list", {"json": True})


class TestShape:
    def test_returns_parseable_json_with_one_record_per_job(self) -> None:
        out = json.loads(_call([_job(), _job(id="j2", name="other")]))
        assert out["scanned"] == 2
        assert [r["id"] for r in out["jobs"]] == ["j1", "j2"]
        assert out["truncated"] is False

    def test_a_record_carries_what_a_classifier_needs(self) -> None:
        out = json.loads(_call([_job(minimal_context=True, persistent_session=False)]))
        rec = out["jobs"][0]
        for key in (
            "id",
            "name",
            "mode",
            "enabled",
            "schedule",
            "every_secs",
            "minimal_context",
            "persistent_session",
            "hide_in_chat",
            "message",
            "history",
        ):
            assert key in rec, key
        assert rec["minimal_context"] is True
        assert rec["persistent_session"] is False
        assert rec["mode"] == "agent"

    def test_a_record_says_when_the_job_last_ran_and_how_it_ended(self) -> None:
        jobs = [_job(last_run_ts=1_700_000_000.5, last_status="error"), _job(id="j2")]
        ran, never = json.loads(_call(jobs))["jobs"]
        assert (ran["last_run_ts"], ran["last_status"]) == (1_700_000_000.5, "error")
        assert never["last_run_ts"] is None and never["last_status"] is None

    def test_an_oversized_stored_status_does_not_cut_the_document(self) -> None:
        out = _call([_job(last_status="x" * 200_000)])
        assert len(out) < 10_000 and json.loads(out)["jobs"][0]["last_status"] == "x" * 80

    def test_mode_names_the_dispatch_shape(self) -> None:
        out = json.loads(_call([_job(script="crons/f.py:run", message="")]))
        assert out["jobs"][0]["mode"] == "script"


class TestFolder:
    """Each record names its Schedule-page folder, read-only from ``cron_folders.json``."""

    @pytest.fixture(autouse=True)
    def _folders(self):
        from kiro_crew.config.loader import config_dir

        config_dir().mkdir(parents=True, exist_ok=True)
        self.path = config_dir() / "cron_folders.json"
        self.path.write_text(
            json.dumps([{"id": "aaaa1111", "name": "Veille", "order": 0}]), encoding="utf-8"
        )

    def test_a_filed_job_carries_the_folder_id_and_name(self) -> None:
        rec = json.loads(_call([_job(folder_id="aaaa1111")]))["jobs"][0]
        assert rec["folder"] == {"id": "aaaa1111", "name": "Veille"}

    def test_an_ungrouped_job_carries_null(self) -> None:
        rec = json.loads(_call([_job()]))["jobs"][0]
        assert "folder" in rec and rec["folder"] is None

    def test_an_unknown_folder_id_keeps_the_id_and_a_null_name(self) -> None:
        # Never pass a raw id off as a name: the folder was deleted or is unknown.
        rec = json.loads(_call([_job(folder_id="eeee5555")]))["jobs"][0]
        assert rec["folder"] == {"id": "eeee5555", "name": None}

    def test_an_oversized_stored_folder_id_is_refused_not_carried(self) -> None:
        # A hand-edited store can hold any string; an unbounded id would push the
        # first record past the byte budget and the response would be cut mid-JSON.
        out = _call([_job(folder_id="f" * 200_000)])
        rec = json.loads(out)["jobs"][0]
        assert rec["folder"] == {"id": None, "name": None, "error": "stored folder id is too long"}
        assert len(out) < 10_000

    def test_an_unreadable_store_degrades_to_null_names(self) -> None:
        self.path.write_text("{}", encoding="utf-8")
        rec = json.loads(_call([_job(folder_id="aaaa1111")]))["jobs"][0]
        assert rec["folder"] == {"id": "aaaa1111", "name": None}

    def test_reading_never_writes_the_folder_file(self) -> None:
        before = self.path.read_bytes()
        _call([_job(folder_id="aaaa1111"), _job(id="j2")])
        assert self.path.read_bytes() == before

    def test_the_description_names_the_field(self) -> None:
        by_name = {t["name"]: t for t in mcp_cron._list_tools()}
        desc = by_name["cron_list"]["inputSchema"]["properties"]["json"]["description"]
        assert "folder" in desc


class TestOwnership:
    def test_another_sessions_job_is_absent(self) -> None:
        mine = _job()
        theirs = _job(id="j9", name="not-mine", session_key="dashboard:other-slot")
        out = json.loads(_call([mine, theirs]))
        assert [r["id"] for r in out["jobs"]] == ["j1"]
        assert "not-mine" not in json.dumps(out)

    def test_an_ownerless_job_is_absent(self) -> None:
        out = json.loads(_call([_job(), _job(id="j8", name="cli-made", session_key="")]))
        assert [r["id"] for r in out["jobs"]] == ["j1"]

    def test_an_unidentified_caller_gets_the_scoped_empty_sentence_not_json(
        self, monkeypatch
    ) -> None:
        """Prose here is correct: the consumer must not read an empty scope as an
        empty registry, and the script relays the sentence verbatim."""
        monkeypatch.delenv("KIROCREW_SESSION_KEY", raising=False)
        with patch.object(mcp_cron, "_authz_session_key", return_value=""):
            out = _call([_job()])
        assert out == mcp_cron._SCOPED_EMPTY
        assert not out.startswith("{")

    def test_an_empty_registry_still_says_so(self) -> None:
        assert _call([]) == "No cron jobs."


class TestHistory:
    def test_folded_counts_ride_along(self) -> None:
        stats = {
            "j1": {
                "runs": 8,
                "failures": 0,
                "distinct_summaries": 1,
                "noop_runs": 8,
                "same_every_run": True,
            }
        }
        out = json.loads(_call([_job()], stats=stats))
        assert out["history_available"] is True
        assert out["jobs"][0]["history"]["runs"] == 8
        assert out["jobs"][0]["history"]["same_every_run"] is True

    def test_an_unreadable_history_is_null_and_the_reason_is_stated(self) -> None:
        """The masked-directory case. Null, never an empty tally."""
        out = json.loads(_call([_job()], stats={}, reason="the gateway did not answer"))
        assert out["history_available"] is False
        assert out["history_unavailable_reason"] == "the gateway did not answer"
        assert out["jobs"][0]["history"] is None

    def test_a_partial_fetch_leaves_the_unfetched_jobs_null(self) -> None:
        stats = {
            "j1": {
                "runs": 3,
                "failures": 0,
                "distinct_summaries": 3,
                "noop_runs": 0,
                "same_every_run": False,
            }
        }
        out = json.loads(_call([_job(), _job(id="j2")], stats=stats, reason="ran out of time"))
        by_id = {r["id"]: r["history"] for r in out["jobs"]}
        assert by_id["j1"]["runs"] == 3
        assert by_id["j2"] is None
        assert out["history_available"] is False

    def test_no_reason_key_when_every_job_was_read(self) -> None:
        stats = {
            "j1": {
                "runs": 1,
                "failures": 0,
                "distinct_summaries": 1,
                "noop_runs": 0,
                "same_every_run": False,
            }
        }
        out = json.loads(_call([_job()], stats=stats))
        assert "history_unavailable_reason" not in out


class TestBoundsAndSafety:
    def test_the_payload_caps_itself_and_flags_it(self) -> None:
        """The response cap is a blind tail slice, so the payload must not rely on it."""
        jobs = [_job(id=f"j{i:03d}", name=f"job-{i}") for i in range(mcp_cron._JSON_MAX_JOBS + 20)]
        out = json.loads(_call(jobs))
        assert out["truncated"] is True
        assert out["scanned"] == mcp_cron._JSON_MAX_JOBS
        assert len(out["jobs"]) == mcp_cron._JSON_MAX_JOBS

    def test_it_stays_under_the_response_ceiling_on_ASCII_prompts(self) -> None:
        from kiro_crew.validation import MAX_RESPONSE_LEN

        jobs = [
            _job(id=f"j{i:03d}", name=f"job-{i}" * 5, message="Check the timestamp. " * 40)
            for i in range(mcp_cron._JSON_MAX_JOBS)
        ]
        assert len(_call(jobs)) < MAX_RESPONSE_LEN

    def test_it_stays_under_the_ceiling_when_json_escaping_triples_the_text(self) -> None:
        """The case a count cap cannot bound, and an ASCII test cannot see.

        json.dumps escapes a non-ASCII character to a six-character \\uXXXX, so a
        400-character Chinese prompt serializes to ~2400. Measured: 100 such jobs
        under the old count-only cap produced 296,810 characters, almost three
        times the ceiling -- and the ceiling truncates with a blind tail slice that
        appends a notice OUTSIDE the JSON grammar, so the consumer would receive a
        document that does not parse at all.
        """
        from kiro_crew.validation import MAX_RESPONSE_LEN

        jobs = [
            _job(id=f"j{i:03d}", name="任务" * 20, message="检查时间戳是否变化。" * 60)
            for i in range(mcp_cron._JSON_MAX_JOBS)
        ]
        out = _call(jobs)
        assert len(out) < MAX_RESPONSE_LEN
        payload = json.loads(out)  # the point: it still parses
        assert payload["truncated"] is True
        assert 0 < len(payload["jobs"]) < mcp_cron._JSON_MAX_JOBS

    def test_the_size_bound_keeps_at_least_one_record(self) -> None:
        """A single oversize job must still be reported, not silently dropped."""
        out = json.loads(_call([_job(message="検査" * 5000)]))
        assert len(out["jobs"]) == 1

    def test_dropping_for_size_is_reported_as_truncated(self) -> None:
        jobs = [_job(id=f"j{i:03d}", message="時刻の確認。" * 60) for i in range(60)]
        payload = json.loads(_call(jobs))
        assert payload["truncated"] is True
        assert payload["scanned"] == len(payload["jobs"])

    def test_a_credential_in_a_prompt_is_redacted_before_truncation(self) -> None:
        """Truncate-then-sanitize leaves a credential's prefix in the surviving span."""
        secret = github_classic(seed=314)  # a bare 40-character run stays visible
        out = _call([_job(message=f"Check {secret} and report the timestamp.")])
        assert secret not in out
        for n in (8, 12, 16):
            assert secret[:n] not in out

    def test_a_long_prompt_is_bounded_and_says_it_was_cut(self) -> None:
        """The flag is what lets a consumer refuse to judge half a prompt."""
        out = json.loads(_call([_job(message="x" * 5000)]))
        rec = out["jobs"][0]
        assert len(rec["message"]) <= mcp_cron._JSON_MESSAGE_LEN
        assert rec["message_truncated"] is True

    def test_a_short_prompt_is_not_flagged(self) -> None:
        out = json.loads(_call([_job(message="Check the timestamp.")]))
        assert out["jobs"][0]["message_truncated"] is False

    def test_the_flag_is_measured_after_redaction_not_before(self) -> None:
        """Redaction changes the length, so measuring the raw text would lie."""
        out = json.loads(_call([_job(message="Check it.")]))
        assert out["jobs"][0]["message_truncated"] is False


class TestTextModesUnchanged:
    """The JSON mode is additive: the two text shapes must be byte-identical."""

    def test_compact_is_still_the_default(self) -> None:
        with patch.object(mcp_cron.CronService, "list_jobs", return_value=[_job()]):
            out = mcp_cron._call_tool_inner("cron_list", {})
        assert out.startswith("1 cron job(s): 1 active, 0 paused\n")
        assert not out.startswith("{")

    def test_verbose_is_still_text(self) -> None:
        with patch.object(mcp_cron.CronService, "list_jobs", return_value=[_job()]):
            out = mcp_cron._call_tool_inner("cron_list", {"verbose": True})
        assert "• poller (active) [agent]" in out

    def test_json_wins_over_the_verbose_that_ids_forces_on(self) -> None:
        """ids implies verbose; a machine consumer still needs a document."""
        out = _call([_job()])
        assert out.startswith("{")
        with (
            patch.object(mcp_cron.CronService, "list_jobs", return_value=[_job()]),
            patch.object(mcp_cron, "_fetch_history_stats", return_value=({}, "")),
        ):
            drilled = mcp_cron._call_tool_inner("cron_list", {"ids": ["j1"], "json": True})
        assert json.loads(drilled)["jobs"][0]["id"] == "j1"


class TestValidationSurface:
    def test_the_flag_survives_validation(self) -> None:
        assert mcp_cron._validate_args("cron_list", {"json": True})["json"] is True

    def test_a_non_bool_flag_is_rejected(self) -> None:
        from kiro_crew.validation import ValidationError

        with pytest.raises(ValidationError):
            mcp_cron._validate_args("cron_list", {"json": "yes"})

    def test_the_tool_advertises_the_flag(self) -> None:
        spec = next(t for t in mcp_cron._list_tools() if t["name"] == "cron_list")
        assert "json" in spec["inputSchema"]["properties"]
        assert "history_available" in spec["inputSchema"]["properties"]["json"]["description"]


class TestOneRefusedJobKeepsTheRest:
    """A job the gateway refuses (gone after a one-shot run) is skipped, not fatal."""

    def test_the_other_jobs_history_is_still_read(self) -> None:
        def _open(req, timeout):
            if "/api/crons/gone/" in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)
            return io.BytesIO(json.dumps({"runs": [{"summary": "ok"}]}).encode())

        with (
            patch.object(mcp_cron, "resolve_serving_port", return_value=5476),
            patch.object(mcp_cron, "read_local_secret", return_value="s3"),
            patch.object(mcp_cron, "loopback_urlopen", side_effect=_open),
        ):
            stats, reason = mcp_cron._fetch_history_stats(["gone", "kept"])
        assert set(stats) == {"kept"}
        assert stats["kept"]["runs"] == 1
        assert reason == "the gateway refused the run-history read for gone (HTTP 403)"


class TestTheHistoryReadNamesTheCaller:
    """The history read acts for the calling session, so it says which one."""

    def test_the_tool_hands_its_own_session_to_the_fetch(self, monkeypatch) -> None:
        monkeypatch.setenv("KIROCREW_STUB_SESSION_TOKEN", "tok-json")
        seen: list[object] = []

        def _fetch(job_ids, identity_headers=None):
            seen.append(identity_headers)
            return {}, ""

        with (
            patch.object(mcp_cron.CronService, "list_jobs", return_value=[_job()]),
            patch.object(mcp_cron, "_fetch_history_stats", side_effect=_fetch),
        ):
            mcp_cron._call_tool_inner("cron_list", {"json": True})
        assert seen == [{"X-Session-Key": "dashboard:json-slot", "X-Session-Token": "tok-json"}]

    def test_the_request_carries_the_key_and_token_beside_the_secret(self) -> None:
        sent: list[dict[str, str]] = []

        def _open(req, timeout):
            sent.append({k.lower(): v for k, v in req.header_items()})
            raise OSError("stop after one request")

        # Through the facade: these names are bound by more than one cron module.
        with (
            patch.object(mcp_cron, "resolve_serving_port", return_value=5476),
            patch.object(mcp_cron, "read_local_secret", return_value="s3"),
            patch.object(mcp_cron, "loopback_urlopen", side_effect=_open),
        ):
            mcp_cron._fetch_history_stats(
                ["j1"], {"X-Session-Key": "dashboard:json-slot", "X-Session-Token": "t"}
            )
        assert sent == [
            {
                "x-internal-secret": "s3",
                "x-session-key": "dashboard:json-slot",
                "x-session-token": "t",
            }
        ]
