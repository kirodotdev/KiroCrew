"""The repository's packaged fake KAS engine, plus one log line per prompt.

Each line names the session, the process, the model the engine was last told
to use for that session (``session/set_config_option`` with ``configId: model``),
or ``auto`` when it was told nothing, and the test's ``ENGINE_ENV_PROBE`` variable
as the process was started with it. ``ENGINE_REPLY_TEXT``, when set, is the reply to
every prompt. ``ENGINE_MODELS`` (comma-separated) is the model select each new
session advertises, as a real engine does.
"""

import json
import os

from kiro_crew.testing import fake_acp_backend as fake

MODELS = [m for m in os.environ.get("ENGINE_MODELS", "").split(",") if m]
fake.REPLY_TEXT = os.environ.get("ENGINE_REPLY_TEXT") or fake.REPLY_TEXT
_told = {}
_handle, _result, _report_model_select = fake._handle, fake._result, fake._report_model_select
_method = [None]


def _select(current):
    options = [{"value": m, "name": m} for m in MODELS]
    return [
        {
            "type": "select",
            "id": "model",
            "name": "Model",
            "category": "model",
            "currentValue": current,
            "options": options,
        }
    ]


def result(req_id, answer):
    if MODELS and _method[0] == "session/new" and "sessionId" in answer:
        answer = {**answer, "configOptions": _select("auto")}
    _result(req_id, answer)


def report_model_select(session_id):
    # The packaged fake's select after set_mode lists `auto` alone and would
    # replace this engine's list, so this engine sends its own select there.
    if not MODELS:
        _report_model_select(session_id)
    elif fake._KAS_RELAY:
        options = _select(_told.get(session_id, "auto"))
        fake._update(
            session_id, {"sessionUpdate": "config_option_update", "configOptions": options}
        )


def handle(msg):
    method = msg.get("method")
    _method[0] = method
    params = msg.get("params") or {}
    sid = str(params.get("sessionId", ""))
    if method == "session/set_config_option" and params.get("configId") == "model":
        _told[sid] = params.get("value")
        if MODELS:
            _result(msg["id"], {"configOptions": _select(params.get("value"))})
            return
    elif method == "session/prompt":
        line = {
            "sid": sid,
            "pid": os.getpid(),
            "model": _told.get(sid, "auto"),
            "probe": os.environ.get("ENGINE_ENV_PROBE", ""),
            "text": fake._prompt_text(params),
        }
        with open(os.environ["MODEL_LOG"], "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
    _handle(msg)


fake._handle, fake._result = handle, result
fake._report_model_select = report_model_select

if __name__ == "__main__":
    fake.main()
