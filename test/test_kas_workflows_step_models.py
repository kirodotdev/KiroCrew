"""The model and effort level a Kiro Workflows step runs on, and the person's change to them."""

from __future__ import annotations

import weakref

import pytest
from kas_workflow_helpers import FakeRuntime, make_router

from kiro_crew.kas_workflows import step_transcripts, wire
from kiro_crew.kas_workflows.router_base import DashboardHooks, KasWorkflowError, StepNotStarted
from kiro_crew.kas_workflows.step_transcripts import StepTranscripts, parse_models, render

SID = "sess_5e0b6c1d-8a8e-4f43-9d0c-6a1f2b3c4d5e"
WID = "wf_9a1b2c3d4e5f6a7b"
STEP = (WID, "ask")

#: Each model's effort levels and default, as Kiro Agent 0.66.117's catalog lists them.
_LEVELS = {
    "auto": (),
    "claude-opus-5.5": ("low", "medium", "high", "xhigh", "max"),
    "claude-haiku-5.5": ("low", "medium", "high"),
}
_DEFAULTS = {"claude-opus-5.5": "medium", "claude-haiku-5.5": "high"}
_RATES = {"auto": 1, "claude-opus-5.5": 2, "claude-haiku-5.5": 0.06}


@pytest.fixture(autouse=True)
def _switch_on(_floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.kas_workflows.chat.chat_workflows_enabled", lambda: True)


def _options(model: str = "auto", effort: str | None = None) -> list[dict]:
    """A session's ``configOptions`` as Kiro Agent sends them (``buildConfigOptions``).

    The mode option, the model option with each model's levels under
    ``_meta.kiro``, and the effort option only while the current model takes a
    level.
    """
    out: list[dict] = [
        {"type": "select", "id": "mode", "currentValue": "wf-design", "options": []},
        {
            "type": "select",
            "id": "model",
            "category": "model",
            "currentValue": model,
            "options": [
                {
                    "value": model_id,
                    "name": model_id.title(),
                    "description": f"The {model_id} model",
                    "_meta": {
                        "kiro": {
                            "rateMultiplier": _RATES[model_id],
                            "hasEffort": bool(levels),
                            **(
                                {
                                    "effortLevels": list(levels),
                                    "defaultEffortLevel": _DEFAULTS[model_id],
                                }
                                if levels
                                else {}
                            ),
                        }
                    },
                }
                for model_id, levels in _LEVELS.items()
            ],
        },
    ]
    if _LEVELS[model]:
        out.append(
            {
                "type": "select",
                "id": "effortLevel",
                "category": "thought_level",
                "currentValue": effort or _DEFAULTS[model],
                "options": [{"value": level, "name": level.title()} for level in _LEVELS[model]],
            }
        )
    return out


def _config(model: str = "auto", effort: str | None = None) -> dict:
    return {"sessionUpdate": "config_option_update", "configOptions": _options(model, effort)}


class _Step:
    """Run ``WID`` driven by one fake Kiro Agent process that keeps a step session's options."""

    def __init__(self) -> None:
        self.runtime = FakeRuntime()
        self.runtime._work_dir = "/work/project"
        self.moved: list[tuple[str, str]] = []
        self.router = make_router()
        self.router._hooks = DashboardHooks(
            transcript_changed=lambda w, n: self.moved.append((w, n))
        )
        self.sink = self.router.sink_for(self.runtime)
        self.sink.on_notification(wire.NOTIFY_RUN_START, {"workflowId": WID, "workflowName": "x"})
        self.model = "auto"
        self.effort: str | None = None
        self.sets: list[tuple[str, str]] = []
        self.runtime.answers[wire.METHOD_SESSION_SET_CONFIG_OPTION] = self._set

    def _set(self, params: dict) -> dict:
        """Kiro Agent's write: apply, broadcast the new options, answer with them."""
        self.sets.append((params["configId"], params["value"]))
        if params["configId"] == "model":
            self.model, self.effort = params["value"], None
        else:
            self.effort = params["value"]
        self.frame(_config(self.model, self.effort))
        return {"configOptions": _options(self.model, self.effort)}

    def start(self) -> None:
        self.sink.on_notification(
            wire.NOTIFY_NODE_START, {"workflowId": WID, "nodeId": "ask", "sessionId": SID}
        )

    def park(self) -> None:
        self.sink.on_notification(
            wire.NOTIFY_NODE_PAUSED,
            {
                "workflowId": WID,
                "nodeId": "ask",
                "reason": "Step requested user input via send_message.",
                "attention": [{"kind": "question", "nodeId": "ask", "sessionId": SID}],
            },
        )

    def frame(self, update: dict, sink=None) -> None:
        (sink or self.sink).on_watched_notification(
            "session/update", {"sessionId": SID, "update": update}
        )

    def parked_on(self, model: str = "auto", effort: str | None = None) -> None:
        """The step started on *model*, as Kiro Agent reports it, and waits for a reply."""
        self.model, self.effort = model, effort
        self.frame(_config(model, effort))  # Kiro Agent sends it before node_start
        self.start()
        self.park()


def _kept(*updates: dict) -> dict:
    kept = StepTranscripts()
    kept.open(SID, STEP, complete=True)
    for update in updates:
        kept.observe(SID, update, STEP)
    return render(kept.snapshot(SID), WID, "ask", SID)


# ── What the step chat reads ──


def test_kiro_agents_report_is_the_steps_model_and_its_choices():
    # Given: Kiro Agent reports the step on Claude Opus at high effort
    # When: the step chat is read
    out = _kept(_config("claude-opus-5.5", "high"))

    # Then: it names the model, the level, the model's default and what may be picked
    assert (out["model"], out["effort"], out["defaultEffort"]) == (
        "claude-opus-5.5",
        "high",
        "medium",
    )
    assert [o["id"] for o in out["modelOptions"]] == list(_LEVELS)
    assert out["modelOptions"][1] == {
        "id": "claude-opus-5.5",
        "name": "Claude-Opus-5.5",
        "description": "The claude-opus-5.5 model",
        "rateMultiplier": 2.0,
    }
    assert out["effortOptions"] == ["low", "medium", "high", "xhigh", "max"]


def test_a_model_that_takes_no_effort_reads_no_level():
    out = _kept(_config("auto"))
    assert (out["model"], out["effort"], out["defaultEffort"], out["effortOptions"]) == (
        "auto",
        None,
        None,
        [],
    )


def test_a_step_with_no_report_reads_no_model():
    out = _kept()
    assert (out["model"], out["effort"], out["modelOptions"], out["effortOptions"]) == (
        None,
        None,
        [],
        [],
    )


def test_the_same_report_twice_changes_the_step_chat_once():
    kept = StepTranscripts()
    kept.open(SID, STEP, complete=True)
    assert kept.observe(SID, _config("claude-haiku-5.5"), STEP) == STEP
    assert kept.observe(SID, _config("claude-haiku-5.5"), STEP) is None


def test_a_report_with_no_model_option_keeps_the_last_reading():
    out = _kept(
        _config("claude-haiku-5.5"),
        {"sessionUpdate": "config_option_update", "configOptions": [{"id": "mode"}]},
    )
    assert out["model"] == "claude-haiku-5.5"


def test_a_readings_options_and_values_are_capped(monkeypatch):
    # Given: a catalog of 9 models, one with a 500-character name
    monkeypatch.setattr(step_transcripts, "MAX_MODEL_OPTIONS", 3)
    options = _options("auto")
    options[1]["options"] = [{"value": f"m{i}", "name": "n" * 500} for i in range(9)]

    # When: it is read
    reading = parse_models(options)

    # Then: only the first 3 are kept, each name cut to a line
    assert reading is not None
    assert [o.id for o in reading.options] == ["m0", "m1", "m2"]
    assert len(reading.options[0].name) == 200


@pytest.mark.parametrize("rate", [True, "2", float("inf"), None])
def test_a_rate_that_is_not_a_finite_number_is_dropped(rate):
    options = _options("auto")
    options[1]["options"][1]["_meta"]["kiro"]["rateMultiplier"] = rate
    reading = parse_models(options)
    assert reading is not None and reading.options[1].rate_multiplier is None


@pytest.mark.parametrize("current", [None, 7, "", ["auto"]])
def test_a_model_option_without_a_current_model_is_no_reading(current):
    options = _options("auto")
    options[1]["currentValue"] = current
    assert parse_models(options) is None


# ── Where the first reading comes from ──


@pytest.mark.asyncio
async def test_the_report_kiro_agent_sends_before_node_start_is_the_steps_first_reading():
    # Given: Kiro Agent reports a new session's options, then names it a step
    step = _Step()
    step.frame(_config("claude-opus-5.5"))
    step.start()

    # When: the step chat is read
    out = await step.router.step_transcript(WID, "ask")

    # Then: it names the model Kiro Agent reported
    assert out["model"] == "claude-opus-5.5"


@pytest.mark.asyncio
async def test_a_report_another_process_sent_is_not_the_steps_reading():
    # Given: a second process reports options for the session, then the run's
    # own process names it a step
    step = _Step()
    other = FakeRuntime()
    step.frame(_config("claude-opus-5.5"), sink=step.router.sink_for(other))
    step.start()

    # When: the step chat is read
    out = await step.router.step_transcript(WID, "ask")

    # Then: no model is named
    assert out["model"] is None


def test_early_reports_are_capped_oldest_dropped(monkeypatch):
    monkeypatch.setattr(step_transcripts, "MAX_EARLY_MODELS", 2)
    kept = StepTranscripts()
    source = FakeRuntime()
    ref = weakref.ref(source)
    for session in ("s1", "s2", "s3"):
        kept.note_early(session, _config("claude-haiku-5.5"), ref)
    for session in ("s1", "s2", "s3"):
        kept.open(session, (WID, session), complete=True, source=source)
    assert [kept.models(s) is not None for s in ("s1", "s2", "s3")] == [False, True, True]


def test_an_early_report_is_held_only_for_a_session_id_the_mirror_could_hold():
    from kiro_crew.kas_workflows.mirror import MAX_REASON_CHARS

    # Given: early reports for a session id at the mirror's string cap and one over it
    kept = StepTranscripts()
    source = FakeRuntime()
    ref = weakref.ref(source)
    at_cap, over = "s" * MAX_REASON_CHARS, "t" * (MAX_REASON_CHARS + 1)
    for session in (at_cap, over):
        kept.note_early(session, _config("claude-haiku-5.5"), ref)

    # When: both sessions' transcripts open
    for session in (at_cap, over):
        kept.open(session, (WID, session[:1]), complete=True, source=source)

    # Then: only the one at the cap starts with that report
    assert [kept.models(s) is not None for s in (at_cap, over)] == [True, False]


@pytest.mark.asyncio
async def test_a_replayed_steps_reading_comes_from_its_load_answer():
    # Given: a running step this gateway did not see start, whose load answers
    # with the session's options
    step = _Step()
    step.router.mirror.apply_load(
        {
            "workflowId": WID,
            "state": {
                "status": "running",
                "root": {
                    "id": "root",
                    "type": "sequence",
                    "status": "running",
                    "children": [{"id": "ask", "type": "step", "status": "running"}],
                },
            },
            "stepSessions": [{"nodeId": "ask", "nodePath": "ask", "sessionId": SID}],
        }
    )
    step.router._route_step(SID, weakref.ref(step.runtime))
    step.runtime.answers[wire.METHOD_INSPECT] = {"state": {"workspacePath": "/work/run"}}
    step.runtime.answers[wire.METHOD_SESSION_LOAD] = {"configOptions": _options("claude-haiku-5.5")}

    # When: the step chat is read, which replays the step
    out = await step.router.step_transcript(WID, "ask")

    # Then: it names the model the load reported
    assert out["model"] == "claude-haiku-5.5" and out["effort"] == "high"


# ── The person's change ──


@pytest.mark.asyncio
async def test_a_parked_steps_new_model_is_sent_on_its_runs_process():
    # Given: a step on auto, waiting for the person's reply
    step = _Step()
    step.parked_on("auto")
    step.moved.clear()

    # When: the person picks Claude Haiku
    out = await step.router.set_step_model(WID, "ask", None, model="claude-haiku-5.5")

    # Then: the step session's model option is set, and its chat names the new
    # model at that model's default level
    assert (
        wire.METHOD_SESSION_SET_CONFIG_OPTION,
        {
            "sessionId": SID,
            "configId": "model",
            "value": "claude-haiku-5.5",
        },
    ) in step.runtime.calls
    assert out == {"model": "claude-haiku-5.5", "effort": "high"}
    shown = await step.router.step_transcript(WID, "ask")
    assert (shown["model"], shown["effort"]) == ("claude-haiku-5.5", "high")
    assert STEP in step.moved


@pytest.mark.asyncio
async def test_a_running_steps_model_can_change_for_its_next_turn():
    step = _Step()
    step.frame(_config("auto"))
    step.start()
    out = await step.router.set_step_model(WID, "ask", None, model="claude-opus-5.5")
    assert out["model"] == "claude-opus-5.5" and step.sets == [("model", "claude-opus-5.5")]


@pytest.mark.asyncio
async def test_a_model_and_a_level_are_set_model_first():
    # Given: a parked step on auto
    step = _Step()
    step.parked_on("auto")

    # When: the person picks Claude Opus at max effort in one change
    out = await step.router.set_step_model(WID, "ask", None, model="claude-opus-5.5", effort="max")

    # Then: the model goes first, so the level applies to that model
    assert step.sets == [("model", "claude-opus-5.5"), ("effortLevel", "max")]
    assert out == {"model": "claude-opus-5.5", "effort": "max"}


@pytest.mark.asyncio
async def test_an_empty_level_picks_the_models_own_default():
    step = _Step()
    step.parked_on("claude-opus-5.5", "max")
    out = await step.router.set_step_model(WID, "ask", None, effort="")
    assert step.sets == [("effortLevel", "medium")] and out["effort"] == "medium"


@pytest.mark.asyncio
async def test_a_value_already_in_force_is_not_sent_again():
    step = _Step()
    step.parked_on("claude-opus-5.5", "high")
    out = await step.router.set_step_model(WID, "ask", None, model="claude-opus-5.5", effort="high")
    assert step.sets == [] and out == {"model": "claude-opus-5.5", "effort": "high"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("current", "change", "says"),
    [
        ("auto", {"model": "gpt-9"}, "does not offer that model"),
        ("claude-haiku-5.5", {"effort": "max"}, "does not offer that effort level"),
        ("auto", {"effort": "high"}, "takes no effort level"),
        ("auto", {"model": "auto", "effort": "low"}, "takes no effort level"),
        ("auto", {}, "Pick a model or an effort level"),
    ],
)
async def test_a_value_the_step_session_does_not_offer_is_refused_unsent(current, change, says):
    # Given: a parked step whose options Kiro Agent reported
    step = _Step()
    step.parked_on(current)

    # When: the person asks for a value those options do not list
    with pytest.raises(KasWorkflowError, match=says):
        await step.router.set_step_model(WID, "ask", None, **change)

    # Then: nothing reaches Kiro Agent
    assert step.sets == []


@pytest.mark.asyncio
async def test_a_step_with_no_reported_options_is_refused_unsent():
    step = _Step()
    step.start()
    step.park()
    with pytest.raises(KasWorkflowError, match="has not reported this step's models"):
        await step.router.set_step_model(WID, "ask", None, model="claude-haiku-5.5")
    assert step.sets == []


@pytest.mark.asyncio
async def test_a_finished_step_is_refused_unsent():
    step = _Step()
    step.parked_on("auto")
    step.sink.on_notification(
        wire.NOTIFY_NODE_COMPLETE, {"workflowId": WID, "nodeId": "ask", "status": "completed"}
    )
    with pytest.raises(KasWorkflowError, match="has finished"):
        await step.router.set_step_model(WID, "ask", None, model="claude-haiku-5.5")
    assert step.sets == []


@pytest.mark.asyncio
async def test_a_run_whose_process_is_gone_is_refused_unsent():
    step = _Step()
    step.parked_on("auto")
    step.runtime.alive = False
    with pytest.raises(KasWorkflowError, match="not connected"):
        await step.router.set_step_model(WID, "ask", None, model="claude-haiku-5.5")
    assert step.sets == []


@pytest.mark.asyncio
async def test_a_step_that_has_not_started_is_refused():
    step = _Step()
    with pytest.raises(StepNotStarted):
        await step.router.set_step_model(WID, "ask", None, model="claude-haiku-5.5")


@pytest.mark.asyncio
async def test_a_refused_write_keeps_the_reading_kiro_agent_last_sent():
    # Given: a parked step on auto, on a process that refuses the write
    step = _Step()
    step.parked_on("auto")
    step.runtime.answers[wire.METHOD_SESSION_SET_CONFIG_OPTION] = RuntimeError("busy")

    # When: the person's pick is refused
    with pytest.raises(KasWorkflowError):
        await step.router.set_step_model(WID, "ask", None, model="claude-haiku-5.5")

    # Then: the step chat still names the model the step runs on
    assert (await step.router.step_transcript(WID, "ask"))["model"] == "auto"
