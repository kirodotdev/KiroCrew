"""A schedule from an Incognito or Temporary channel thread is refused at create.

A channel thread binds no execution carrier, so the creator's mode has to be read
from the two records the privacy-mode commit writes: the in-process tracker and
the transcript header. A dashboard chat already refused through its carrier.
"""

from __future__ import annotations

import pytest

from kiro_crew import execution_context as execution
from kiro_crew.cron import CronJob, CronSchedule, CronService, bind_cron_memory
from kiro_crew.history import ConversationLog
from kiro_crew.messaging import privacy_mode

REFUSAL = "Restricted sessions cannot create persistent schedules"
THREAD = "slack:1700000000.000200"


@pytest.fixture(autouse=True)
def _clean_mode_state():
    """The privacy tracker is process state that no shared fixture resets."""
    execution._LIVE_EXECUTIONS.clear()
    privacy_mode.reset()
    yield
    privacy_mode.reset()
    execution._LIVE_EXECUTIONS.clear()


def _job(session_key: str) -> CronJob:
    return CronJob(
        id="job-a",
        name="synthetic",
        message="test",
        schedule=CronSchedule(kind="every", every_secs=60),
        session_key=session_key,
    )


def _header(session_key: str, **fields: object) -> None:
    ConversationLog().update_metadata(session_key, fields)


@pytest.mark.parametrize("mode", ["incognito", "temporary", "Incognito"])
@pytest.mark.parametrize("key", [THREAD, "telegram:42:7", "dashboard_legacy"])
def test_header_mode_without_a_carrier_refuses(key, mode):
    _header(key, memory_mode=mode)
    assert execution.read_session_execution(key) is None
    job = _job(key)
    with pytest.raises(ValueError, match=REFUSAL):
        bind_cron_memory(job)
    assert job.execution_context is None


@pytest.mark.parametrize(
    "mode", ["incognito ", " Temporary", "private", "", 1, True, ["incognito"]]
)
def test_header_mode_that_does_not_read_as_persistent_refuses(mode):
    _header(THREAD, memory_mode=mode)
    with pytest.raises(ValueError, match=REFUSAL):
        bind_cron_memory(_job(THREAD))


@pytest.mark.parametrize("mark", [privacy_mode.mark_incognito, privacy_mode.mark_temporary])
def test_live_tracker_without_a_header_refuses(mark):
    mark(THREAD)
    job = _job(THREAD)
    with pytest.raises(ValueError, match=REFUSAL):
        bind_cron_memory(job)
    assert job.execution_context is None


UNREADABLE = "session record is unreadable"


def _damage_header(session_key: str) -> None:
    path = ConversationLog()._path(session_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json\n", encoding="utf-8")


def test_unreadable_header_under_a_live_carrier_refuses_with_the_record_diagnosis():
    _damage_header(THREAD)
    execution._LIVE_EXECUTIONS[execution._live_key(THREAD)] = execution.execution_for_store(
        "default", template_id="kirocrew"
    )
    with pytest.raises(ValueError, match=UNREADABLE) as refused:
        bind_cron_memory(_job(THREAD))
    assert REFUSAL not in str(refused.value)


@pytest.mark.parametrize(
    "key, fields",
    [
        (THREAD, None),  # a thread with no transcript yet
        (THREAD, {"agent": "kirocrew"}),  # a header that names no mode
        (THREAD, {"memory_mode": None}),
        (THREAD, {"memory_mode": "persistent"}),
        (THREAD, {"memory_mode": " Persistent"}),
        ("dashboard_plain", {"memory_mode": "persistent"}),
        ("", None),  # the CLI and the Schedule page send no creator
    ],
)
def test_ordinary_creator_still_binds(key, fields):
    if fields is not None:
        _header(key, **fields)
    job = _job(key)
    bind_cron_memory(job)
    assert job.execution_context["memory_mode"] == "persistent"


def test_service_add_from_a_restricted_thread_stores_no_job(tmp_path):
    service = CronService(tmp_path / "crons.json")
    _header(THREAD, memory_mode="incognito")
    with pytest.raises(ValueError, match=REFUSAL):
        service.add_job("private", "test", every_secs=60, session_key=THREAD)
    assert service.list_jobs() == []
    plain = "slack:1700000000.000300"
    _header(plain, memory_mode="persistent")
    service.add_job("plain", "test", every_secs=60, session_key=plain)
    assert [job.session_key for job in service.list_jobs()] == [plain]


def _first_line(session_key: str, line: str) -> None:
    path = ConversationLog()._path(session_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(line, encoding="utf-8")


@pytest.mark.parametrize(
    "first_line",
    [
        None,  # no transcript
        "\n",  # an empty first line
        '{"role": "user", "content": "from before headers"}\n',  # not the metadata record
    ],
)
def test_a_creator_with_no_header_reads_as_persistent(first_line):
    if first_line is not None:
        _first_line(THREAD, first_line)
    job = _job(THREAD)
    bind_cron_memory(job)
    assert job.execution_context["memory_mode"] == "persistent"


@pytest.fixture
def cron_add(monkeypatch):
    """The shipped ``cron_add`` handler as THREAD, with the folder and hold calls recorded."""
    from kiro_crew import mcp_cron
    from kiro_crew.config.loader import config_dir

    config_dir().mkdir(parents=True, exist_ok=True)
    (config_dir() / "cron_folders.json").write_text("[]", encoding="utf-8")
    monkeypatch.setenv("KIROCREW_SESSION_KEY", THREAD)
    seen: dict[str, list] = {"folders": [], "chat_folders": [], "holds": []}

    def _post(path, body=None, **kwargs):
        if path == "/api/cron-folders":
            seen["folders"].append(body["name"])
            return {"id": "dddd4444", "name": body["name"], "order": 0}
        return {}

    resolve, hold = mcp_cron.resolve_chat_folder, mcp_cron.write_holding_chat_folder

    def _resolve(value, **kwargs):
        seen["chat_folders"].append(value)
        return resolve(value, **kwargs)

    def _hold(folder_id, write):
        seen["holds"].append(folder_id)
        return hold(folder_id, write)

    monkeypatch.setattr(mcp_cron, "_post", _post)
    monkeypatch.setattr(mcp_cron, "resolve_chat_folder", _resolve)
    monkeypatch.setattr(mcp_cron, "write_holding_chat_folder", _hold)

    def call(**extra):
        args = {"name": "synthetic", "message": "test", "every": 300, **extra}
        return mcp_cron._call_tool_locally("cron_add", args)

    return call, seen


def test_cron_add_from_a_restricted_thread_makes_no_folder_and_no_hold(cron_add):
    call, seen = cron_add
    _header(THREAD, memory_mode="incognito")
    assert call(folder="Fresh") == f"Error: {REFUSAL}"
    assert seen == {"folders": [], "chat_folders": [], "holds": []}


def test_cron_add_from_an_ordinary_thread_still_makes_the_folder_and_the_hold(cron_add):
    call, seen = cron_add
    _header(THREAD, memory_mode="persistent")
    assert call(folder="Fresh").startswith("Added job")
    assert seen == {"folders": ["Fresh"], "chat_folders": [None], "holds": [""]}


@pytest.mark.parametrize("fault", [{"folder": "deadbeef"}, {"agent": "no-such-agent-here"}])
def test_a_restricted_creator_with_a_second_fault_reads_the_restricted_text(cron_add, fault):
    call, seen = cron_add
    _header(THREAD, memory_mode="temporary")
    assert call(**fault) == f"Error: {REFUSAL}"
    assert seen == {"folders": [], "chat_folders": [], "holds": []}


HELPER = "dashboard_helper"


@pytest.fixture
def as_bot_helper():
    """Call as HELPER, a Bot's helper whose jobs are recorded under the Bot's thread, THREAD."""
    from kiro_crew.mcp_caller import CallerContext, current_caller, set_current_caller

    previous = current_caller()
    set_current_caller(
        CallerContext(
            session_key=HELPER, session_type="dashboard", from_gateway=True, bot_thread_key=THREAD
        )
    )
    yield
    set_current_caller(previous)


@pytest.mark.parametrize("mode", ["incognito", "incognito "])
def test_a_helper_with_a_private_header_is_refused_under_a_persistent_bot_thread(
    cron_add, as_bot_helper, mode
):
    from kiro_crew.config.loader import config_dir

    call, seen = cron_add
    _header(THREAD, memory_mode="persistent")
    _header(HELPER, memory_mode=mode)
    assert call(folder="Fresh") == f"Error: {REFUSAL}"
    assert seen == {"folders": [], "chat_folders": [], "holds": []}
    assert CronService(base_dir=config_dir()).list_jobs() == []


def test_a_helper_with_an_ordinary_header_still_creates_under_the_bot_thread(
    cron_add, as_bot_helper
):
    from kiro_crew.config.loader import config_dir

    call, seen = cron_add
    _header(THREAD, memory_mode="persistent")
    _header(HELPER, memory_mode="persistent")
    assert call(folder="Fresh").startswith("Added job")
    assert seen == {"folders": ["Fresh"], "chat_folders": [None], "holds": [""]}
    stored = CronService(base_dir=config_dir()).list_jobs()
    assert [job.session_key for job in stored] == [THREAD]


def test_cron_add_from_a_damaged_transcript_reads_the_record_diagnosis_and_makes_no_folder(
    cron_add,
):
    call, seen = cron_add
    _damage_header(THREAD)
    answer = call(folder="Fresh")
    assert answer.startswith("Error: ") and UNREADABLE in answer and "start a new chat" in answer
    assert REFUSAL not in answer
    assert seen == {"folders": [], "chat_folders": [], "holds": []}
