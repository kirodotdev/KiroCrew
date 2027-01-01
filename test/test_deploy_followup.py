"""Follow-up batch regression tests (FU-1/FU-3, NEW-1 pricing, NEW-3 alarm)."""
from __future__ import annotations

import json
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.deploy import handlers as h
from kiro_crew.deploy import pricing

_TPL_DIR = Path(h.__file__).parent / "skills" / "artifact-deploy" / "templates"


def _deploy_handler_source() -> str:
    """Source of the module holding the ``deploy_artifact`` MCP handler.

    Resolved through the import rather than a hardcoded path so the handler can
    move again without these source-text assertions silently passing against a
    file that does not contain the code.
    """
    from kiro_crew.mcp_tools import artifacts

    return Path(str(artifacts.__file__).replace(".pyc", ".py")).read_text(encoding="utf-8")


class TestFU1ReaperRemediation:
    def test_renders_exact_operator_command(self):
        cmd = h._reaper_remediation("personal", "us-west-2")
        # The script is named by ABSOLUTE path (resolved from the packaged skill
        # root) because the bare name is on nobody's PATH, so a bare name is not
        # a command the user can run.
        script, *flags = shlex.split(cmd)
        assert script.endswith("install-reaper.sh")
        assert flags == ["--profile", "personal", "--region", "us-west-2"]
        assert "artifact-deploy" in script

    def test_omits_empty_parts(self):
        (script,) = shlex.split(h._reaper_remediation("", ""))
        assert script.endswith("install-reaper.sh")
        assert "--profile" not in h._reaper_remediation("", "")

    def test_both_409_sites_attach_remediation(self):
        deploy = Path(h.__file__).parent
        names = ("handlers_guards.py", "handlers_content.py", "handlers_sites.py", "handlers.py")
        src = "".join((deploy / name).read_text(encoding="utf-8") for name in names)
        # Base missing gets the base-then-reaper command; reaper missing gets
        # the reaper command alone.
        assert src.count('"remediation": _base_remediation(profile, region)') == 1
        assert src.count('"remediation": _reaper_remediation(profile, region)') == 1


class TestFU3EmptyCostHint:
    def test_save_response_warns_on_empty_estimates(self):
        src = _deploy_handler_source()
        assert "webapp_metadata.cost.estimates is empty" in src

    def test_hint_condition_requires_webapp_kind(self):
        src = _deploy_handler_source()
        gate = src.split("cost_hint = \"\"")[1].split("cost_hint = (")[0]
        assert 'kind == "webapp"' in gate


def _price_doc(usd: str) -> str:
    return json.dumps({
        "product": {"attributes": {}},
        "terms": {"OnDemand": {"t1": {"priceDimensions": {
            "d1": {"unit": "Requests", "pricePerUnit": {"USD": usd}},
        }}}},
    })


class TestNew1Pricing:
    def setup_method(self):
        pricing._CACHE.clear()

    def test_live_prices_extracted(self, monkeypatch):
        def fake_run_aws(args, profile, timeout):
            return 0, json.dumps({"PriceList": [_price_doc("0.0000012")]}), ""
        monkeypatch.setattr(pricing.engine, "run_aws", fake_run_aws)
        prices = pricing.get_unit_prices("p1", "us-west-2")
        assert prices.source == "live"
        assert prices.s3_gb_month == pytest.approx(0.0000012)
        assert prices.cf_per_10k_requests == pytest.approx(0.0000012 * 10000)

    def test_fallback_on_api_failure(self, monkeypatch):
        monkeypatch.setattr(
            pricing.engine, "run_aws", lambda a, p, t: (1, "", "denied"))
        prices = pricing.get_unit_prices("p1", "us-west-2")
        assert prices.source == "fallback"
        assert prices.s3_gb_month == pricing._FALLBACK.s3_gb_month

    def test_fallback_on_shape_drift(self, monkeypatch):
        monkeypatch.setattr(
            pricing.engine, "run_aws",
            lambda a, p, t: (0, '{"PriceList": ["not-json"]}', ""))
        prices = pricing.get_unit_prices("p1", "us-west-2")
        assert prices.source == "fallback"

    def test_zero_price_rejected(self, monkeypatch):
        monkeypatch.setattr(
            pricing.engine, "run_aws",
            lambda a, p, t: (0, json.dumps({"PriceList": [_price_doc("0")]}), ""))
        prices = pricing.get_unit_prices("p1", "us-west-2")
        assert prices.source == "fallback"

    def test_cache_prevents_repeat_lookups(self, monkeypatch):
        calls = []

        def fake_run_aws(args, profile, timeout):
            calls.append(args)
            return 0, json.dumps({"PriceList": [_price_doc("0.001")]}), ""
        monkeypatch.setattr(pricing.engine, "run_aws", fake_run_aws)
        pricing.get_unit_prices("p1", "us-west-2")
        first = len(calls)
        pricing.get_unit_prices("p1", "us-west-2")
        assert len(calls) == first

    @pytest.fixture
    def clock(self, monkeypatch, manual_clock):
        manual_clock.install(monkeypatch, pricing)
        return manual_clock

    @pytest.fixture
    def cli(self, monkeypatch, clock):
        """A Pricing API that fails for the services in ``failing``: at once, like an
        expired SSO session, or after the call's whole timeout when ``slow``."""
        state = SimpleNamespace(
            calls=0, slow=False, failing={"AmazonS3", "AWSLambda", "AmazonCloudFront"})

        def fake_run_aws(args, profile, timeout):
            state.calls += 1
            if args[args.index("--service-code") + 1] in state.failing:
                if state.slow:
                    clock.advance(timeout)
                return 255, "", "Error when retrieving token from sso: Token has expired"
            return 0, json.dumps({"PriceList": [_price_doc("0.5")]}), ""
        monkeypatch.setattr(pricing.engine, "run_aws", fake_run_aws)
        return state

    def test_failed_round_is_not_kept_for_the_day(self, cli, clock):
        assert pricing.get_unit_prices("p1", "us-west-2").source == "fallback"
        cli.failing.clear()
        asked = cli.calls
        clock.advance(pricing._CACHE_TTL_SECS - 1)
        prices = pricing.get_unit_prices("p1", "us-west-2")
        assert prices.source == "live"
        assert cli.calls > asked

    def test_failed_round_is_kept_for_a_few_minutes_after_it_ends(self, cli, clock):
        cli.slow = True
        pricing.get_unit_prices("p1", "us-west-2")
        cli.failing.clear()
        asked = cli.calls
        clock.advance(pricing._INCOMPLETE_TTL_SECS - 1)
        assert pricing.get_unit_prices("p1", "us-west-2").source == "fallback"
        assert cli.calls == asked
        clock.advance(2)
        assert pricing.get_unit_prices("p1", "us-west-2").source == "live"

    def test_partial_round_asks_again_for_the_missing_price(self, cli, clock):
        cli.failing = {"AmazonS3"}
        prices = pricing.get_unit_prices("p1", "us-west-2")
        assert prices.source == "live"
        assert prices.s3_gb_month == pricing._FALLBACK.s3_gb_month
        cli.failing.clear()
        clock.advance(pricing._INCOMPLETE_TTL_SECS + 1)
        assert pricing.get_unit_prices("p1", "us-west-2").s3_gb_month == pytest.approx(0.5)

    @pytest.mark.parametrize("region", ["us-west-2", "xx-unlisted-1"])
    def test_round_whose_every_lookup_answered_is_kept_for_the_day(self, cli, clock, region):
        # An unlisted region asks only the CloudFront prices; the regional
        # fields it never asked for do not count as failed lookups.
        cli.failing.clear()
        pricing.get_unit_prices("p1", region)
        asked = cli.calls
        clock.advance(pricing._CACHE_TTL_SECS - 1)
        assert pricing.get_unit_prices("p1", region).source == "live"
        assert cli.calls == asked

    def test_pricing_api_always_queried_in_us_east_1(self, monkeypatch):
        seen = []

        def fake_run_aws(args, profile, timeout):
            seen.append(args)
            return 1, "", ""
        monkeypatch.setattr(pricing.engine, "run_aws", fake_run_aws)
        pricing.get_unit_prices("p1", "ap-southeast-2")
        for args in seen:
            region = args[args.index("--region") + 1]
            assert region == "us-east-1"

    def test_route_registered(self):
        src = Path(h.__file__).read_text(encoding="utf-8")
        assert 'r.add_get("/api/deploy/pricing", _handle_pricing)' in src


class TestNew3ReaperAlarm:
    def test_alarm_resources_are_conditional(self):
        tpl = (_TPL_DIR / "reaper.yaml").read_text(encoding="utf-8")
        assert "AlarmEmail:" in tpl
        assert "HasAlarmEmail: !Not [!Equals [!Ref AlarmEmail, '']]" in tpl
        assert tpl.count("Condition: HasAlarmEmail") == 2

    def test_alarm_watches_reaper_errors_with_action(self):
        tpl = (_TPL_DIR / "reaper.yaml").read_text(encoding="utf-8")
        assert "MetricName: Errors" in tpl
        assert "AlarmActions:" in tpl
        assert "TreatMissingData: notBreaching" in tpl

    def test_install_script_wires_alarm_email(self):
        script = (
            _TPL_DIR.parent / "scripts" / "install-reaper.sh").read_text(encoding="utf-8")
        assert "--alarm-email" in script
        assert 'AlarmEmail="${ALARM_EMAIL:-}"' in script
