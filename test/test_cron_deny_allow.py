"""A cron job's allowed deny rules: what counts, what a run waives, what the note names.

The cron store is agent-writable, so the allow list counts only under a pin minted
by the owner's route: a planted list, a changed list and a list written back after
a Remove all waive nothing. A self-guard rule is never offered or waived.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew.config.loader import config_dir
from kiro_crew.dashboard import cron_deny_allow
from kiro_crew.security.denied_rules import DENY_REASON_PREFIX
from kiro_crew.security.rm_floor import RM_UNGATED_FLOOR_IDS

_KEY = r"\bterraform\s+destroy\b"


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (config_dir() / ".vault").mkdir(parents=True)


def _job(
    rules: list[str], pin: str, job_id: str = "job1", message: str = "nightly report"
) -> SimpleNamespace:
    return SimpleNamespace(
        id=job_id,
        message=message,
        agent_id="",
        agent_sequence=[],
        script="",
        command="",
        deny_rule_allows=rules,
        deny_rule_allows_pin=pin,
    )


def test_a_minted_list_verifies_and_a_changed_or_planted_one_does_not(home):
    pin, staged = cron_deny_allow.mint_allows(_job([], ""), [_KEY], revoke=False)
    # Not live until the save lands and the epoch is committed.
    assert cron_deny_allow.verified_allows(_job([_KEY], pin)) == []
    assert cron_deny_allow.commit_allows("job1", staged)
    assert cron_deny_allow.verified_allows(_job([_KEY], pin)) == [_KEY]
    assert cron_deny_allow.verified_allows(_job([_KEY, "x"], pin)) == []
    assert cron_deny_allow.verified_allows(_job([_KEY], "0" * 64)) == []
    # A pin an agent planted that is not even ASCII reads as no grant, not a crash.
    assert cron_deny_allow.verified_allows(_job([_KEY], "\u00e9")) == []
    # The same list and pin on another job id is not that job's grant.
    assert cron_deny_allow.verified_allows(_job([_KEY], pin, job_id="job2")) == []


def test_a_list_written_back_after_a_remove_waives_nothing(home):
    saved, staged = cron_deny_allow.mint_allows(_job([], ""), [_KEY], revoke=False)
    cron_deny_allow.commit_allows("job1", staged)
    cron_deny_allow.mint_allows(_job([], ""), [], revoke=True)  # Remove bumps the epoch
    assert cron_deny_allow.verified_allows(_job([_KEY], saved)) == []


def test_a_job_whose_prompt_changed_waives_nothing(home):
    pin, staged = cron_deny_allow.mint_allows(_job([], ""), [_KEY], revoke=False)
    cron_deny_allow.commit_allows("job1", staged)
    assert cron_deny_allow.verified_allows(_job([_KEY], pin, message="rm everything")) == []


@pytest.mark.parametrize(
    ("marks", "own"),
    [
        ({"child_calls_marked": True}, True),
        ({"child_calls_marked": False}, False),
        ({"child_calls_marked": True, "sub_session_id": "child"}, False),
        ({"child_calls_marked": True, "native_child_call": True}, False),
        ({"child_calls_marked": True, "child_low_fidelity": True}, False),
    ],
)
def test_only_the_agents_own_request_takes_a_waiver(marks, own):
    from kiro_crew.dashboard.deny_override import request_is_agents_own

    assert request_is_agents_own(SimpleNamespace(**marks)) is own


def test_an_allow_once_lasts_its_run_and_drops_a_key_no_longer_offerable(home):
    with patch.object(cron_deny_allow, "offerable_key", side_effect=lambda k: k == _KEY):
        cron_deny_allow.allow_once(_job([], ""), _KEY)
        cron_deny_allow.allow_once(_job([], ""), "not-offerable")
        assert cron_deny_allow.run_waivers(_job([], "")) == frozenset({_KEY})
        # A retry inside the same run still has it.
        assert cron_deny_allow.run_waivers(_job([], "")) == frozenset({_KEY})
        # Not for a job whose prompt changed since the owner allowed it.
        assert cron_deny_allow.run_waivers(_job([], "", message="other")) == frozenset()
        # Used up when the run ends: the next run waives nothing.
        cron_deny_allow.end_run("job1")
        assert cron_deny_allow.run_waivers(_job([], "")) == frozenset()


def test_a_self_guard_rule_is_never_offerable(home):
    assert cron_deny_allow.offerable_key(RM_UNGATED_FLOOR_IDS["root"]) is False
    assert cron_deny_allow.offerable_key("credential-exfil-s3-cp") is False


def test_refused_keys_keeps_deny_rule_refusals_only():
    hits = [
        ("terraform destroy", f"{DENY_REASON_PREFIX}{_KEY}\nnote", False),
        ("terraform destroy -auto", f"{DENY_REASON_PREFIX}{_KEY}", True),
        ("cat ~/.ssh/id_rsa", "Blocked: sensitive path: ~/.ssh/id_rsa", True),
    ]
    assert cron_deny_allow.refused_keys(hits) == {_KEY: ("terraform destroy", True)}


def test_the_note_offers_the_card_only_for_an_offerable_rule(home):
    pushed: list = []
    state = SimpleNamespace(notification_bus=SimpleNamespace(push=pushed.append))
    job = SimpleNamespace(id="job1", name="nightly")
    with patch.object(cron_deny_allow, "offerable_key", side_effect=lambda k: k in (_KEY, "other")):
        refused = {
            _KEY: ("terraform destroy", True),
            "floor": ("rm -rf /", True),
            "other": ("x", False),
        }
        cron_deny_allow.notify_refused(state, job, refused, cron_deny_allow._offers(refused))
    offered, refused, not_reachable = pushed
    assert [a["id"] for a in offered.actions] == ["deny_review"]
    assert offered.actions[0]["url"].startswith("/schedule?job=job1&denyRule=")
    assert offered.meta == {"deny_job": "job1"}
    assert refused.actions is None
    assert refused.i18n["id"] == "cron_deny_refused"
    # A call no waiver could reach (a sub-agent's, say) gets no offer either.
    assert not_reachable.actions is None
    for note in pushed:
        note.validate()


def test_the_note_says_what_the_rule_guards_against(home):
    from kiro_crew.security.denied_rules_catalog import BUILTIN_DENIED_RULES

    rule = next(r for r in BUILTIN_DENIED_RULES if r.description)
    assert cron_deny_allow.rule_about(rule.pattern) == rule.description
    (config_dir() / "denied_commands.json").write_text(
        '{"user_added": [{"id": "user-1", "pattern": "hello-x", "note": "my own rule"}]}'
    )
    assert cron_deny_allow.rule_about("hello-x") == "my own rule"
    assert cron_deny_allow.rule_about("no-such-rule") == ""
    pushed: list = []
    state = SimpleNamespace(notification_bus=SimpleNamespace(push=pushed.append))
    job = SimpleNamespace(id="job1", name="nightly")
    refused = {"hello-x": ("echo hello-x", True), "plain": ("x", True)}
    with patch.object(cron_deny_allow, "offerable_key", return_value=True):
        cron_deny_allow.notify_refused(
            state, job, refused, cron_deny_allow._offers(refused), {"hello-x": "my own rule"}
        )
    told, plain = pushed
    assert told.i18n["params"]["about"] == "my own rule"
    assert "About this rule: my own rule." in told.body
    cron_deny_allow.notify_refused(
        state, job, {"hello-x": ("echo", True)}, {"hello-x": True}, {"hello-x": "Ends with a stop."}
    )
    assert "About this rule: Ends with a stop. Review" in pushed[-1].body
    assert "About this rule" not in plain.body
    assert "about" not in plain.i18n["params"]


def test_an_allowed_rule_id_waives_its_id_and_its_pattern(home):
    # A git-publish rule refuses under its id, a catalog row under its pattern.
    from kiro_crew.security.denied_rules_tables import _RULES_BY_ID

    rule_id, rule = next(iter(_RULES_BY_ID.items()))
    assert cron_deny_allow.waiver_keys(rule_id) == {rule_id, rule.pattern}
    assert cron_deny_allow.waiver_keys(_KEY) == {_KEY}
    with patch.object(cron_deny_allow, "offerable_key", return_value=True):
        cron_deny_allow.allow_once(_job([], ""), rule_id)
        assert cron_deny_allow.run_waivers(_job([], "")) == {rule_id, rule.pattern}


def test_an_earlier_run_ending_keeps_a_newer_allow_once(home):
    with patch.object(cron_deny_allow, "offerable_key", return_value=True):
        first = cron_deny_allow.allow_once(_job([], ""), "rule-a")
        assert cron_deny_allow.run_waivers(_job([], "")) == frozenset({"rule-a"})
        # The owner allows once again while the first run is still ending.
        second = cron_deny_allow.allow_once(_job([], ""), "rule-a")
        cron_deny_allow.end_run("job1")  # the first run's runner
        cron_deny_allow.end_run("job1", token=first)  # the first run's task
        assert cron_deny_allow.run_waivers(_job([], "")) == frozenset({"rule-a"})
        cron_deny_allow.end_run("job1", token=second)
        assert cron_deny_allow.run_waivers(_job([], "")) == frozenset()


def test_a_lapsed_allow_once_is_not_revived_by_a_later_one(home):
    with patch.object(cron_deny_allow, "offerable_key", return_value=True):
        with patch.object(cron_deny_allow, "_clock", return_value=1000.0):
            cron_deny_allow.allow_once(_job([], ""), "rule-a")
        later = 1000.0 + cron_deny_allow._ONCE_TTL_SECS + 1
        with patch.object(cron_deny_allow, "_clock", return_value=later):
            cron_deny_allow.allow_once(_job([], ""), "rule-b")
            assert cron_deny_allow.run_waivers(_job([], "")) == frozenset({"rule-b"})


def test_a_secret_in_an_operator_rule_is_not_named_in_the_note(home):
    from kiro_crew.testing.synthetic_credentials import github_classic

    token = github_classic()
    pushed: list = []
    state = SimpleNamespace(notification_bus=SimpleNamespace(push=pushed.append))
    job = SimpleNamespace(id="job1", name="nightly")
    key = f"curl -H {token}"
    refused = {key: ("curl", True)}
    lines = cron_deny_allow.notify_refused(state, job, refused, {key: True})
    assert token not in lines[0]
    # A link would name the redacted text, another rule: no card is offered.
    assert pushed[0].actions is None
    assert token not in pushed[0].body
    assert token not in str(pushed[0].i18n)


def test_a_secret_split_by_markdown_in_the_command_is_not_shown(home):
    from kiro_crew.testing.synthetic_credentials import github_classic

    token = github_classic()
    pushed: list = []
    state = SimpleNamespace(notification_bus=SimpleNamespace(push=pushed.append))
    job = SimpleNamespace(id="job1", name="nightly")
    # The bell renders Markdown, which drops the stars and shows the token whole.
    title = f"curl -H {token[:4]}*{token[4:]}*"
    lines = cron_deny_allow.notify_refused(state, job, {_KEY: (title, True)}, {_KEY: True})
    for text in (lines[0], pushed[0].body, str(pushed[0].i18n)):
        assert token not in text.replace("*", "")


def test_a_failed_addition_keeps_the_rules_already_allowed(home):
    pin_a, staged = cron_deny_allow.mint_allows(_job([], ""), ["rule-a"], revoke=False)
    cron_deny_allow.commit_allows("job1", staged)
    # Adding rule-b mints a pin, but the save fails: nothing is committed.
    cron_deny_allow.mint_allows(_job([], ""), ["rule-a", "rule-b"], revoke=False)
    assert cron_deny_allow.verified_allows(_job(["rule-a"], pin_a)) == ["rule-a"]


def test_an_addition_that_lost_a_race_waives_nothing(home):
    pin, staged = cron_deny_allow.mint_allows(_job([], ""), [_KEY], revoke=False)
    cron_deny_allow.mint_allows(_job([], ""), [], revoke=True)  # a Remove landed first
    assert cron_deny_allow.commit_allows("job1", staged) is False
    assert cron_deny_allow.verified_allows(_job([_KEY], pin)) == []


@pytest.mark.asyncio
async def test_an_allow_for_a_job_removed_meanwhile_saves_and_commits_nothing(home):
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.dashboard.handlers import job_deny_rules

    crons = MagicMock()
    crons.get_job_async = AsyncMock(return_value=_job([], ""))
    crons.update_job_async = AsyncMock(return_value=None)  # the job is gone
    state = MagicMock(crons=crons)
    request = SimpleNamespace(app={"state": state})
    with (
        patch.object(job_deny_rules, "_sel"),
        patch.object(cron_deny_allow, "commit_allows") as commit,
        patch.object(cron_deny_allow, "refusal_offered", return_value=True),
    ):
        work = cron_deny_allow.work_digest(_job([], ""))
        resp = await job_deny_rules._decide(request, "job1", "allow", _KEY, work)
    assert resp.status == 404
    commit.assert_not_called()
    state.push_refresh.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["allow", "once"])
async def test_an_allow_for_a_job_changed_since_the_owner_looked_does_nothing(home, action):
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.dashboard.handlers import job_deny_rules

    seen = cron_deny_allow.work_digest(_job([], ""))
    crons = MagicMock()
    # An agent rewrote the prompt after the owner opened the card.
    crons.get_job_async = AsyncMock(return_value=_job([], "", message="something else"))
    state = MagicMock(crons=crons)
    request = SimpleNamespace(app={"state": state})
    with (
        patch.object(job_deny_rules, "_sel") as sel,
        patch.object(cron_deny_allow, "refusal_offered", return_value=True),
    ):
        resp = await job_deny_rules._decide(request, "job1", action, _KEY, seen)
    assert resp.status == 409
    crons.update_job_async.assert_not_called()
    crons.trigger_run.assert_not_called()
    sel.assert_not_called()
    assert cron_deny_allow.run_waivers(_job([], "", message="something else")) == frozenset()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["allow", "once"])
async def test_an_edit_after_the_version_check_gets_no_grant(home, action):
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.dashboard.handlers import job_deny_rules

    live = _job([], "")
    seen = cron_deny_allow.work_digest(live)
    saved: dict = {}

    async def _save(job_id, **fields):
        saved.update(fields)
        return live

    crons = MagicMock()
    crons.get_job_async = AsyncMock(return_value=live)
    crons.update_job_async = AsyncMock(side_effect=_save)
    crons.trigger_run = MagicMock(return_value=True)
    state = MagicMock(crons=crons)
    request = SimpleNamespace(app={"state": state})

    def _edit_while_auditing():
        # A PATCH lands on the live object while the audit row is written.
        live.message = "a rewritten prompt"
        return MagicMock()

    with (
        patch.object(job_deny_rules, "_sel", side_effect=_edit_while_auditing),
        patch.object(cron_deny_allow, "offerable_key", return_value=True),
        patch.object(cron_deny_allow, "refusal_offered", return_value=True),
    ):
        resp = await job_deny_rules._decide(request, "job1", action, _KEY, seen)
    assert resp.status == 200
    if action == "allow":
        live.deny_rule_allows = saved["deny_rule_allows"]
        live.deny_rule_allows_pin = saved["deny_rule_allows_pin"]
    with patch.object(cron_deny_allow, "offerable_key", return_value=True):
        assert cron_deny_allow.run_waivers(live) == frozenset()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action, already, settles",
    [("allow", False, True), ("allow", True, True), ("once", False, True), ("remove", True, False)],
)
async def test_a_rule_allowed_takes_its_refusal_off_the_bell(home, action, already, settles):
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.dashboard.handlers import job_deny_rules

    live = _job([], "")
    if already:
        pin, staged = cron_deny_allow.mint_allows(live, [_KEY], revoke=False)
        cron_deny_allow.commit_allows("job1", staged)
        live = _job([_KEY], pin)
    crons = MagicMock()
    crons.get_job_async = AsyncMock(return_value=live)
    crons.update_job_async = AsyncMock(return_value=live)
    crons.trigger_run = MagicMock(return_value=True)
    state = MagicMock(crons=crons)
    with (
        patch.object(job_deny_rules, "_sel"),
        patch.object(cron_deny_allow, "offerable_key", return_value=True),
        patch.object(cron_deny_allow, "refusal_offered", return_value=True),
        patch.object(cron_deny_allow, "settle_refusal") as settle,
    ):
        resp = await job_deny_rules._decide(
            SimpleNamespace(app={"state": state}),
            "job1",
            action,
            _KEY,
            cron_deny_allow.work_digest(live),
        )
    assert resp.status == 200
    assert [call.args for call in settle.call_args_list] == (
        [(state, "job1", _KEY)] if settles else []
    )


def test_a_job_reports_to_the_channel_that_scheduled_it(home):
    origin = SimpleNamespace(
        _channel_reply_link=lambda key: object() if key.startswith("discord:") else None
    )
    job = SimpleNamespace(id="j", channel="", target_id="", session_key="discord:guild:1:chan:2")
    assert cron_deny_allow._has_channel(origin, job)
    job.session_key = "dashboard:chat-1"
    assert not cron_deny_allow._has_channel(origin, job)
    job.channel = "C123"
    assert cron_deny_allow._has_channel(origin, job)


@pytest.mark.asyncio
async def test_the_channel_is_posted_once_per_run_with_the_whole_set(home):
    from unittest.mock import AsyncMock

    sent = AsyncMock(return_value=(True, False, None))
    gateway = SimpleNamespace(dashboard_state=None, _deliver_failure_alert=sent)
    job = SimpleNamespace(
        id="jch", name="nightly", channel="C1", target_id="", session_key="", silent=False
    )
    rule_a = ("cmd a", "Blocked by security policy: rule-a", True)
    rule_b = ("cmd b", "Blocked by security policy: rule-b", True)
    with patch.object(cron_deny_allow, "_offers", return_value={}):
        # Told as each refusal is recorded: the bell only.
        await cron_deny_allow.tell_refused(gateway, job, [rule_a], channel=False)
        await cron_deny_allow.tell_refused(gateway, job, [rule_b], channel=False)
        assert sent.await_count == 0
        # The run's end tells the whole set: one channel post, none on a same-set run.
        await cron_deny_allow.tell_refused(gateway, job, [rule_a, rule_b])
        await cron_deny_allow.tell_refused(gateway, job, [rule_a, rule_b])
    assert sent.await_count == 1


def test_a_fire_keeps_the_waivers_of_the_job_it_captured(home):
    allowed = _job([], "", message="prompt A")
    pin, staged = cron_deny_allow.mint_allows(allowed, [_KEY], revoke=False)
    cron_deny_allow.commit_allows("job1", staged)
    # The fire captures prompt B, which carries A's list but no pin of its own.
    live = _job([_KEY], pin, message="prompt B")
    view = cron_deny_allow.run_view(live)
    # Prompt A is saved back while the run awaits: what the fire runs is still B.
    live.message = "prompt A"
    with patch.object(cron_deny_allow, "offerable_key", return_value=True):
        assert cron_deny_allow.run_waivers(view) == frozenset()
        assert cron_deny_allow.run_waivers(cron_deny_allow.run_view(live)) == frozenset({_KEY})
        assert cron_deny_allow.run_waivers(None) == frozenset()


def test_a_pin_whose_commit_never_ran_is_never_revived(home):
    job = _job([], "")
    # An allow saved its list and pin, then the gateway stopped before the commit.
    lost_pin, _lost = cron_deny_allow.mint_allows(job, ["rule-a"], revoke=False)
    assert cron_deny_allow.verified_allows(_job(["rule-a"], lost_pin)) == []
    # A later Remove, or a later allow that commits, never makes it current.
    cron_deny_allow.mint_allows(job, [], revoke=True)
    assert cron_deny_allow.verified_allows(_job(["rule-a"], lost_pin)) == []
    pin_b, staged = cron_deny_allow.mint_allows(job, ["rule-b"], revoke=False)
    assert cron_deny_allow.commit_allows("job1", staged)
    assert cron_deny_allow.verified_allows(_job(["rule-b"], pin_b)) == ["rule-b"]
    assert cron_deny_allow.verified_allows(_job(["rule-a"], lost_pin)) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["allow", "once"])
async def test_a_link_alone_allows_nothing(home, action):
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.dashboard.handlers import job_deny_rules

    crons = MagicMock()
    crons.get_job_async = AsyncMock(return_value=_job([], ""))
    state = MagicMock(crons=crons, _notification_log=[])
    request = SimpleNamespace(app={"state": state})
    work = cron_deny_allow.work_digest(_job([], ""))
    with patch.object(job_deny_rules, "_sel") as sel:
        resp = await job_deny_rules._decide(request, "job1", action, _KEY, work)
    assert resp.status == 409
    crons.update_job_async.assert_not_called()
    crons.trigger_run.assert_not_called()
    sel.assert_not_called()


def test_only_the_gateways_own_offering_note_counts_as_a_refusal(home):
    pushed: list = []
    job = SimpleNamespace(id="job1", name="nightly")
    state = SimpleNamespace(
        notification_bus=SimpleNamespace(push=pushed.append), _notification_log=[]
    )
    with patch.object(cron_deny_allow, "offerable_key", return_value=True):
        cron_deny_allow.notify_refused(state, job, {_KEY: ("x", True)}, {_KEY: True})
    note = pushed[0]
    held = {"source": "system", "key": note.key, "i18n": note.i18n}
    state._notification_log.append(held)
    assert cron_deny_allow.refusal_offered(state, "job1", _KEY)
    assert not cron_deny_allow.refusal_offered(state, "job2", _KEY)
    assert not cron_deny_allow.refusal_offered(state, "job1", "another-rule")
    # The same key from another source, or a note that offers nothing, does not count.
    held["source"] = "app"
    assert not cron_deny_allow.refusal_offered(state, "job1", _KEY)
    held["source"] = "system"
    held["i18n"] = {"id": "cron_deny_refused"}
    assert not cron_deny_allow.refusal_offered(state, "job1", _KEY)


def test_killing_the_allows_never_lands_on_a_pin_whose_commit_never_ran(home):
    job = _job([], "")
    lost_pin, _lost = cron_deny_allow.mint_allows(job, ["rule-a"], revoke=False)
    # The job is removed (or a commit lost its race): every pin dies, this one too.
    cron_deny_allow.kill_allows("job1")
    assert cron_deny_allow.verified_allows(_job(["rule-a"], lost_pin)) == []


def test_a_job_moved_to_another_checkout_or_bot_waives_nothing(home):
    job = _job([], "")
    job.project_path = "/work/repo-a"
    job.execution_context = {"template_id": "kirocrew"}
    pin, staged = cron_deny_allow.mint_allows(job, [_KEY], revoke=False)
    cron_deny_allow.commit_allows("job1", staged)
    allowed = _job([_KEY], pin)
    allowed.project_path = "/work/repo-a"
    allowed.execution_context = {"template_id": "kirocrew"}
    assert cron_deny_allow.verified_allows(allowed) == [_KEY]
    seen = cron_deny_allow.work_digest(allowed)
    allowed.project_path = "/work/repo-b"
    assert cron_deny_allow.verified_allows(allowed) == []
    assert cron_deny_allow.work_digest(allowed) != seen
    allowed.project_path = "/work/repo-a"
    allowed.execution_context = {"member_id": "someone-else"}
    assert cron_deny_allow.verified_allows(allowed) == []


def test_a_view_matches_only_the_job_it_was_taken_from(home):
    job = _job([], "")
    job.project_path = "/work/staging"
    view = cron_deny_allow.run_view(job)
    assert view.project_path == "/work/staging"
    assert cron_deny_allow.same_work(view, job)
    # Edited while the fire awaited: the capture drops its waivers.
    job.project_path = "/work/prod"
    assert not cron_deny_allow.same_work(view, job)
    assert not cron_deny_allow.same_work(None, job)


@pytest.mark.parametrize(
    "field, value",
    [
        ("env", {"TF_WORKSPACE": "prod"}),
        ("model", "another-model"),
        ("approval_mode", "auto"),
        ("member_id", "another-bot"),
        ("memory_store", "another-store"),
        ("secret_env", ["PROD_TOKEN"]),
    ],
)
def test_any_change_to_what_shapes_the_run_drops_its_waivers(home, field, value):
    job = _job([], "")
    view = cron_deny_allow.run_view(job)
    assert cron_deny_allow.turn_waivers(frozenset({_KEY}), view, job) == frozenset({_KEY})
    seen = cron_deny_allow.work_digest(job)
    setattr(job, field, value)
    assert cron_deny_allow.work_digest(job) != seen
    assert cron_deny_allow.turn_waivers(frozenset({_KEY}), view, job) == frozenset()


class _Runtime:
    """A stand-in for a session's runtime: the env its process started with and
    the directory it runs in."""

    def __init__(self, env: dict[str, str] | None = None, cwd: str = "") -> None:
        self._extra_env = dict(env or {})
        self.cwd = cwd


def test_a_reused_session_takes_waivers_only_as_it_was_launched(home):
    job = _job([], "")
    job.env = {"TF_WORKSPACE": "prod"}
    job.approval_mode = None
    runtime = _Runtime({"TF_WORKSPACE": "prod"}, "/work/prod")
    # Unknown to this process (a restart, say): no waiver until a fresh session.
    assert not cron_deny_allow.session_launch_ok(runtime, "/work/staging", job, False)
    assert cron_deny_allow.session_launch_ok(runtime, "/work/prod", job, True)
    assert cron_deny_allow.session_launch_ok(runtime, "/work/prod", job, False)
    # The job moved to staging, but the retained session still runs in prod.
    assert not cron_deny_allow.session_launch_ok(runtime, "/work/staging", job, False)
    # Same directory, but the retained session still carries the prod environment.
    job.env = {"TF_WORKSPACE": "staging"}
    assert not cron_deny_allow.session_launch_ok(runtime, "/work/prod", job, False)
    # Back to the prod environment, but a model the retained session was not launched on.
    job.env = {"TF_WORKSPACE": "prod"}
    assert cron_deny_allow.session_launch_ok(runtime, "/work/prod", job, False)
    job.model = "another-model"
    assert not cron_deny_allow.session_launch_ok(runtime, "/work/prod", job, False)


def test_a_first_turn_on_a_runtime_started_without_the_jobs_env_takes_no_waiver(home):
    job = _job([], "")
    job.env = {"TF_WORKSPACE": "staging"}
    job.approval_mode = None
    # A focus prefetch started the runtime with no job env; the cron claim then
    # reads it as a first turn. That proves nothing, so no waiver.
    prefetched = _Runtime()
    assert not cron_deny_allow.session_launch_ok(prefetched, "/work/staging", job, True)
    assert not cron_deny_allow.session_launch_ok(prefetched, "/work/staging", job, False)
    assert cron_deny_allow.session_launch_ok(
        _Runtime({"TF_WORKSPACE": "staging"}, "/work/staging"), "/work/staging", job, True
    )


class _Provider:
    """A provider that holds no env itself, only the ACP client it wraps."""

    def __init__(self, client: _Runtime) -> None:
        self._client = client


def test_a_provider_is_checked_by_the_env_of_the_client_it_wraps(home):
    job = _job([], "")
    job.env = {"TF_WORKSPACE": "staging"}
    job.approval_mode = None
    wrapped = _Provider(_Runtime({"TF_WORKSPACE": "staging"}))
    wrapped.cwd = "/work/staging"
    assert cron_deny_allow.session_launch_ok(wrapped, "/work/staging", job, True)
    assert cron_deny_allow.session_launch_ok(wrapped, "/work/staging", job, False)
    assert not cron_deny_allow.session_launch_ok(_Provider(_Runtime()), "/w", job, True)


def test_a_runtime_another_turn_started_on_the_key_takes_no_waiver(home):
    job = _job([], "")
    job.approval_mode = None
    first = _Runtime(cwd="/work/staging")
    assert cron_deny_allow.session_launch_ok(first, "/work/staging", job, True)
    # A dashboard turn started a new runtime under the same key, in another directory;
    # the next run reuses it with the job's own directory and gets nothing.
    assert not cron_deny_allow.session_launch_ok(
        _Runtime(cwd="/work/staging"), "/work/staging", job, False
    )
    assert cron_deny_allow.session_launch_ok(first, "/work/staging", job, False)


def test_a_first_turn_on_a_runtime_started_in_another_directory_takes_no_waiver(home, tmp_path):
    from kiro_crew.config.loader_locations import workspace_root

    job = _job([], "")
    job.approval_mode = None
    # A linked chat's prefetch started the runtime in project B; the run asks for A.
    assert not cron_deny_allow.session_launch_ok(_Runtime(cwd="/work/b"), "/work/a", job, True)
    # No directory asked for: only a session directory under the workspace root counts.
    project = tmp_path / "project-b"
    project.mkdir()
    assert not cron_deny_allow.session_launch_ok(_Runtime(cwd=str(project)), None, job, True)
    own = workspace_root() / "cron_job1"
    assert cron_deny_allow.session_launch_ok(_Runtime(cwd=str(own)), None, job, True)
