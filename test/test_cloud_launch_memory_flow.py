"""Exercise the creation POST, durable job and destination dispatch without any network."""

import json

import pytest
from cloud_handler_test_host import pin_posix_host
from memory_cloud_sync_helpers import sync_on_home  # noqa: F401 -- fixture
from test_cloud_handlers import FakeEngine, FakeHandle, _body, _req, _state

from kiro_crew.cloud import launch_job as lj
from kiro_crew.dashboard import handlers_cloud as hc
from kiro_crew.memory_cloud_sync import launch_sources


@pytest.fixture(autouse=True)
def _the_owner_turned_sync_on(sync_on_home):  # noqa: F811 -- the imported fixture
    """Account memory sync is off by default; these tests are of a home that has it on."""


SOURCE = "1" * 32
OWNER = "2" * 64
DEST = "i-0abc123456789def0"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    [
        "selected",
        "empty",
        "foreign",
        "skip",
        "api_key",
        "unsigned",
        "activation",
        "internal",
        "malformed",
        "unsupported",
    ],
)
async def test_creation_request(tmp_path, monkeypatch, mode):
    pin_posix_host(monkeypatch)
    events = []

    async def authorize(source):
        events.append(("authorize", source))
        if mode == "foreign":
            raise launch_sources.LoadRefused(launch_sources.INVALID_INSTANCE)
        return OWNER

    class Engine(FakeEngine):
        def provision(self, **kwargs):
            events.append(("provision", kwargs["tag"]))
            return DEST

        def begin_signin(self, **kwargs):
            events.append(("signin", kwargs["instance_id"]))
            handle = FakeHandle()
            handle.already_logged_in = mode != "unsigned"
            return handle

        def import_memory(self, **kwargs):
            events.append(("import", kwargs))
            if mode == "activation":
                raise RuntimeError("sensitive diagnostics")

    monkeypatch.setattr(launch_sources, "launch_source_owner", authorize)
    state = _state(tmp_path)
    state.cloud_launch_engine = FakeEngine() if mode == "unsupported" else Engine()
    body = {"size_key": "balanced", "region": "us-east-1", "profile": "synthetic"}
    if mode != "empty":
        # The worker must ignore caller-supplied destination and account assertions.
        body.update(
            memory_source_instance_id=SOURCE,
            instance_id="parent",
            owner_binding="forged",
        )
    if mode == "skip":
        body["skip_signin"] = True
    if mode == "api_key":
        # The source is verified for the vault's Kiro sign-in, not for a saved key.
        body["sign_in"] = "api_key"
    if mode == "malformed":
        body["memory_source_instance_id"] = {"id": SOURCE}
    req = _req("POST", "/api/cloud/launch", body=body, state=state)
    if mode == "internal":
        req["internal_auth"] = True
    response = await hc.api_cloud_launch_create(req)
    if mode == "unsupported":
        assert response.status == 400 and _body(response)["code"] == "memory_import_unsupported"
        assert not state.cloud_launch_store.list()
        return
    if mode in ("skip", "api_key", "malformed", "internal", "foreign"):
        assert (
            response.status
            == {"skip": 400, "api_key": 400, "malformed": 400, "internal": 403, "foreign": 409}[
                mode
            ]
        )
        if mode in ("skip", "api_key", "malformed"):
            assert _body(response)["code"] == "invalid_memory_source"
        assert events == ([("authorize", SOURCE)] if mode == "foreign" else [])
        assert not state.cloud_launch_store.list()
        return
    assert response.status == 202
    job = state.cloud_launch_store.get(_body(response)["id"])
    assert job.instance_id == DEST
    assert all(
        value not in json.dumps(_body(response))
        for value in (SOURCE, OWNER, "sensitive diagnostics")
    )
    assert job.memory_selection is None  # not replayable from disk
    if mode == "empty":
        if mode in ("skip", "malformed"):
            assert _body(response)["code"] == "invalid_memory_source"
        assert events == [("provision", job.tag), ("signin", DEST)]
        assert job.status == lj.DONE and job.import_step is None
        return
    assert events[:3] == [
        ("authorize", SOURCE),
        ("provision", job.tag),
        ("signin", DEST),
    ]
    if mode == "unsigned":
        assert len(events) == 3 and job.status == lj.FAILED
        assert job.import_step.state == lj.STEP_FAILED and "sign-in" in job.error
        return
    assert events[3:] == [
        (
            "import",
            dict(
                instance_id=DEST,
                profile="synthetic",
                region="us-east-1",
                tag=job.tag,
                source_id=SOURCE,
                owner_binding=OWNER,
            ),
        )
    ]
    assert (job.status, job.import_step.state) == (
        (lj.DONE, lj.STEP_DONE) if mode == "selected" else (lj.FAILED, lj.STEP_FAILED)
    )


def test_restart_never_replays_import_or_reports_completion(tmp_path):
    store = _state(tmp_path).cloud_launch_store
    job = store.create(
        size_key="balanced",
        profile="synthetic",
        region="us-east-1",
        memory_selection=(SOURCE, OWNER),
    )
    job.step(lj.STEP_CONNECT).state = lj.STEP_DONE
    job.status = lj.RUNNING
    store.save(job)
    restarted = lj.LaunchJobStore(root=store.root)
    assert not restarted.interrupted_launches()
    restarted.reap_orphans()
    job = restarted.get(job.id)
    assert job.status == lj.FAILED and "not confirmed" in job.error


@pytest.mark.parametrize("running", [lj.STEP_PREFLIGHT, lj.STEP_SIGNIN])
def test_restart_leaves_no_step_of_a_failed_import_job_active_and_no_sign_in(tmp_path, running):
    """A step left active draws a spinner on the failed card for good."""
    store = _state(tmp_path).cloud_launch_store
    job = store.create(
        size_key="balanced",
        profile="synthetic",
        region="us-east-1",
        memory_selection=(SOURCE, OWNER),
    )
    if running == lj.STEP_SIGNIN:
        # A sign-in retry: the crew is created and connected, its code is on screen.
        for done in (lj.STEP_PREFLIGHT, lj.STEP_PROVISION, lj.STEP_CONNECT):
            job.step(done).state = lj.STEP_DONE
        job.signin = lj.SigninPrompt(url="https://device.example", code="SYNTHETIC")
    job.step(running).state = lj.STEP_ACTIVE
    job.status = lj.RUNNING
    store.save(job)
    restarted = lj.LaunchJobStore(root=store.root)
    assert not restarted.interrupted_launches()

    assert restarted.reap_orphans() == [job.id]

    job = restarted.get(job.id)
    assert job.status == lj.FAILED and "not confirmed" in job.error
    assert job.step(running).state == lj.STEP_FAILED
    assert job.import_step.state == lj.STEP_FAILED
    assert not [step.key for step in job.steps if step.state == lj.STEP_ACTIVE]
    assert job.signin is None


def test_interrupted_provision_still_registers_but_cannot_replay_import(tmp_path):
    store = _state(tmp_path).cloud_launch_store
    job = store.create(
        size_key="balanced",
        profile="synthetic",
        region="us-east-1",
        memory_selection=(SOURCE, OWNER),
    )
    job.instance_id, job.tag, job.status = DEST, "kc-synthetic", lj.RUNNING
    job.step(lj.STEP_PREFLIGHT).state = job.step(lj.STEP_PROVISION).state = lj.STEP_DONE
    store.save(job)
    restarted = lj.LaunchJobStore(root=store.root)
    (recovered,) = restarted.interrupted_launches()

    class Recover(FakeEngine):
        def provision(self, **kwargs):
            pytest.fail("provisioned twice")

        def import_memory(self, **kwargs):
            pytest.fail("replayed an import")

    lj.run_launch(recovered, restarted, Recover())
    assert recovered.step(lj.STEP_CONNECT).state == lj.STEP_DONE
    assert recovered.status == lj.FAILED and "authorization expired" in recovered.error
