"""Exercise the shipped overlay and BYO ACP session boundaries offline."""
from __future__ import annotations

import ast
import asyncio
import io
import json
import sys
import tempfile
import unittest

import pytest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.host.crew_orchestration_boundary import crew_owns_task_graph
from kiro_byo.paths import use_app_home
from kiro_byo.runtime.subagent_execution import SubagentExecutionMixin

OVERLAY = Path(__file__).resolve().parents[1] / (
    "integration/kiro_crew/current/overlay/src/kiro_crew/acp/harness/kiro_byo.py"
)
METHOD = "_kiro/session/host_options"
OPTIONS_META = "kiro-byo/session-options"


def overlay():
    tree = ast.parse(OVERLAY.read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef)
               and node.name == "KiroByoHarness")
    cls.bases = []
    cls.body = [node for node in cls.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name in {"prepare_session", "session_request", "session_meta", "after_session_start", "bind_session_handle"}]
    sandbox = ast.Module(body=[tree.body[1], cls], type_ignores=[])
    scope = {"Path": Path, "asyncio": asyncio}
    exec(compile(ast.fix_missing_locations(sandbox), str(OVERLAY), "exec"), scope)
    return scope["KiroByoHarness"]()


class TestCrewSessionOptions(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.home = Path(temp)
        self.enterContext(use_app_home(self.home))
        self.stdout = io.StringIO()
        self.server = AcpServer(stdout=self.stdout)
        self.addCleanup(self.server._executor.shutdown)
        self.server.runtime_trace.record = Mock()
        self.harness = overlay()

    def request(self, method, params):
        self.stdout.seek(0)
        self.stdout.truncate(0)
        self.server._safe_handle({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        return next(row for line in reversed(self.stdout.getvalue().splitlines())
                    if (row := json.loads(line)).get("id") == 1)

    def session_params(self, mode="ordinary"):
        params = {"cwd": str(self.home), "_meta": {"kiro": {
            "customAgents": [{"id": mode, "tools": [] if mode == "kirocrew-lite" else ["*"]}],
        }}}
        return self.harness.session_request("session/new", params, mode, agent_capabilities={})[0]

    def new(self, mode="ordinary"):
        return self.request("session/new", self.session_params(mode))["result"]

    def in_band_params(self, mode="ordinary", *, memory="persistent", include=True, side=False):
        params = self.session_params(mode)
        params["_meta"][OPTIONS_META] = {
            "memory_mode": memory, "include_memory": include,
            "permission_mode": "trust_reads", "side_read_only": side,
        }
        return params

    def test_crew_new_and_restore_omit_legacy_team_but_keep_task_registry(self):
        row = self.request("session/new", self.in_band_params())["result"]
        sid = row["sessionId"]
        session = self.server.sessions[sid]
        self.assertIsNone(session.team_registry)
        self.assertIsNotNone(session.agent_registry)
        reply = self.request("_kiro/team/list", {"sessionId": sid})
        self.assertEqual(reply["result"], {"teams": []})
        self.assertIn("result", self.request("session/load", {"sessionId": sid, **self.in_band_params()}))
        self.assertIsNone(self.server.sessions[sid].team_registry)
        self.assertIsNotNone(self.server.sessions[sid].agent_registry)
        legacy = self.request("session/new", {"cwd": str(self.home)})["result"]
        self.assertIsNotNone(self.server.sessions[legacy["sessionId"]].team_registry)

    def test_crew_session_meta_uses_only_its_own_start_and_needs_no_followup(self):
        async def run():
            rows = [("ordinary", "persistent", "yolo"), ("kirocrew-worker", "temporary", "normal")]
            states = await asyncio.gather(*(
                self.harness.prepare_session(
                    work_dir=self.home, agent=agent, model="", session_key=memory,
                    channel_id="test", memory_mode=memory,
                    options={"permission_mode": permission, "include_memory": True},
                ) for agent, memory, permission in rows
            ))
            followup = AsyncMock(side_effect=AssertionError("unnecessary host-options RPC"))
            close = AsyncMock()
            for (agent, memory, permission), state in reversed(list(zip(rows, states))):
                params = self.session_params(agent)
                original_kiro = params["_meta"]["kiro"]
                # Crew v0.13.1-rc.1 merges the hook's top-level _meta keys.
                params["_meta"] = {**params["_meta"], **self.harness.session_meta(state, [])}
                self.assertIs(params["_meta"]["kiro"], original_kiro)
                result = self.request("session/new", params)["result"]
                sid = result["sessionId"]
                await self.harness.after_session_start(
                    state, sid, result, send_request=followup, close_session=close,
                )
                self.assertEqual(self.server.sessions[sid].storage_revision, 1)
                policy = result["_meta"]["kiro"]["byoSessionPolicy"]
                self.assertTrue(policy["confirmed"])
                self.assertEqual((policy["memoryMode"], policy["permissionMode"]), (memory, permission))
                self.assertTrue(policy["hostToolApprovalRequired"])
                late = self.request(METHOD, {"sessionId": sid, "version": 1, "options": {}})
                self.assertIn("error", late)
            followup.assert_not_awaited()
            close.assert_not_awaited()

        asyncio.run(run())

    def test_confirmed_bot_role_reaches_real_acp_session_and_ownership_latch(self):
        params = self.in_band_params("custom-template")
        params["_meta"][OPTIONS_META]["orchestration_role"] = "bot"
        result = self.request("session/new", params)["result"]
        session = self.server.sessions[result["sessionId"]]
        policy = result["_meta"]["kiro"]["byoSessionPolicy"]
        self.assertEqual(policy["crewRole"], "bot")
        self.assertEqual(policy["orchestrationRole"], "bot")
        self.assertTrue(policy["hostToolApprovalRequired"])
        self.assertTrue(crew_owns_task_graph(session))
        session.mcp = None
        self.assertTrue(crew_owns_task_graph(session))
        self.assertNotIn("orchestration_role", session.host_options.record())

    def test_rc3_session_meta_accepts_explicit_builtin_tools(self):
        from kiro_byo.host.crew_linkage import BACKGROUND_MODEL_META
        host_options = {"memory_mode": "temporary", "include_memory": False,
                        "permission_mode": "normal", "side_read_only": True,
                        "orchestration_role": "conductor"}
        state = {"host_options": host_options, "background_model": "test-model"}
        expected = {OPTIONS_META: host_options, BACKGROUND_MODEL_META: "test-model"}
        self.assertEqual(self.harness.session_meta(state, []), expected)
        self.assertEqual(self.harness.session_meta(
            state, [], zero_tools=False, builtin_tools=None, stub_token="test"
        ), expected)
        for tools, zero in ((("bash", "read"), False), ([], False), (("read",), True)):
            with self.subTest(tools=tools, zero=zero), self.assertRaisesRegex(RuntimeError, "projection; session refused"):
                self.harness.session_meta(state, [], zero_tools=zero, builtin_tools=tools, stub_token="test")
        with self.assertRaises(TypeError):
            self.harness.session_meta(state, [], unknown_future_param=True)

    def test_confirmed_policy_must_acknowledge_the_same_session(self):
        async def run():
            state = {"expected_agent": "ordinary"}
            close = AsyncMock()
            followup = AsyncMock()
            result = self.request("session/new", self.in_band_params())["result"]
            with self.assertRaises(RuntimeError):
                await self.harness.after_session_start(
                    state, "another-session", result, send_request=followup, close_session=close,
                )
            close.assert_awaited_once()
            followup.assert_not_awaited()

        asyncio.run(run())

    def test_invalid_in_band_options_are_refused_before_checkpoint(self):
        params = self.in_band_params()
        params["_meta"][OPTIONS_META]["side_read_only"] = "true"
        result = self.request("session/new", params)
        self.assertIn("error", result)
        self.assertEqual(self.server.sessions, {})

    def test_read_only_in_band_and_parent_privacy_apply_before_initialisation(self):
        parent = self.bind(self.new(), "temporary")
        params = self.in_band_params("kirocrew-worker", side=True)
        params["_meta"]["kiro"]["byoWorkLink"] = {
            "taskId": "crew-work", "parentSessionId": parent.session_id, "role": "worker",
        }
        params["mcpServers"] = [{"name": "local", "type": "stdio", "command": "unused-offline"}]
        with patch.object(self.server, "_mcp_from_params", wraps=self.server._mcp_from_params) as broker:
            row = self.request("session/new", params)["result"]
            broker.assert_not_called()
        child = self.server.sessions[row["sessionId"]]
        self.assertTrue(child.host_options.side_read_only)
        self.assertEqual(child.host_options.memory_mode, "temporary")
        self.assertFalse(child.host_options.allows_runtime_evidence)
        self.assertFalse(child.host_options_pending)

    def test_legacy_restore_cannot_invent_persistent_memory(self):
        legacy = self.request("session/new", {"cwd": str(self.home)})["result"]
        sid = legacy["sessionId"]
        params = {"sessionId": sid, **self.in_band_params()}
        row = self.request("session/load", params)["result"]
        policy = row["_meta"]["kiro"]["byoSessionPolicy"]
        self.assertTrue(policy["confirmed"])
        self.assertEqual(policy["memoryMode"], "unknown")
        self.assertFalse(self.server.sessions[sid].host_options.allows_learning)
        # A subsequent legacy transport must not read this checkpoint as an opt-in.
        reply = self.request("session/load", {"sessionId": sid, **self.session_params()})["result"]
        self.assertFalse(self.bind(reply, "persistent", include_memory=True).host_options.allows_memory)

    def test_linked_child_with_unavailable_parent_withholds_memory_and_learning(self):
        params = self.in_band_params("kirocrew-worker")
        params["_meta"]["kiro"]["byoWorkLink"] = {
            "taskId": "offline-child", "role": "worker", "parentSessionId": "unavailable-parent",
        }
        started = self.request("session/new", params)["result"]
        session = self.server.sessions[started["sessionId"]]
        self.assertFalse(session.host_options.allows_learning)
        self.assertFalse(session.host_options.allows_memory)
        self.assertIs(session.host_options.include_memory, False)

    def test_restore_privacy_strengthening_requires_durable_checkpoint(self):
        result = self.request("session/new", self.in_band_params())["result"]
        sid = result["sessionId"]
        original = self.server.sessions[sid]
        params = {"sessionId": sid, **self.in_band_params(memory="temporary")}
        with patch.object(self.server, "_persist_session", return_value=False):
            self.assertIn("error", self.request("session/load", params))
        self.assertIs(self.server.sessions[sid], original)
        row = self.request("session/load", params)["result"]
        self.assertEqual(row["_meta"]["kiro"]["byoSessionPolicy"]["memoryMode"], "temporary")
        self.assertEqual(self.server._load_persisted_record(sid)["crew_privacy"]["memory_mode"], "temporary")

    def test_memory_withheld_side_or_thread_does_not_write_learning(self):
        row = self.request("session/new", self.in_band_params(include=False))["result"]
        session = self.server.sessions[row["sessionId"]]
        self.assertEqual(session.host_options.memory_mode, "persistent")
        self.assertFalse(session.host_options.allows_learning)
        self.assertFalse(session.host_options.allows_memory)
        self.server.runtime_trace.record.assert_not_called()

    def test_crew_configured_conductor_enters_existing_ownership_boundary(self):
        import sys
        import types

        async def prepare():
            return await self.harness.prepare_session(
                work_dir=self.home, agent="custom-dispatcher", model="", session_key="chat",
                channel_id="test", memory_mode="persistent", options={},
            )

        crew = types.ModuleType("kiro_crew")
        mode = types.ModuleType("kiro_crew.crew_mode")
        mode.conductor_agents = lambda: frozenset({"custom-dispatcher"})
        with patch.dict(sys.modules, {"kiro_crew": crew, "kiro_crew.crew_mode": mode}):
            state = asyncio.run(prepare())
        params = self.session_params("custom-dispatcher")
        params["_meta"].update(self.harness.session_meta(state, []))
        row = self.request("session/new", params)["result"]
        self.assertEqual(row["_meta"]["kiro"]["byoSessionPolicy"]["crewRole"], "conductor")
        self.assertTrue(crew_owns_task_graph(self.server.sessions[row["sessionId"]]))

    def bind(self, result, memory_mode, permission_mode="normal", *, include_memory=False,
             side_read_only=False):
        closed = []

        async def send_request(method, params):
            response = self.request(method, params)
            self.assertNotIn("error", response)
            return response["result"]

        async def run():
            state = await self.harness.prepare_session(
                work_dir=self.home, agent=result["modes"]["currentModeId"], model="",
                session_key=result["sessionId"], channel_id="test", memory_mode=memory_mode,
                options=SimpleNamespace(include_memory=include_memory,
                                        permission_mode=permission_mode, side_read_only=side_read_only),
            )

            async def close():
                closed.append(result["sessionId"])

            await self.harness.after_session_start(
                state, result["sessionId"], result, send_request=send_request, close_session=close,
            )
        # Supply the actual native role-config contract in this offline fixture.
        loader = SimpleNamespace(KiroCrewConfig=SimpleNamespace(load=lambda: SimpleNamespace(
            agent=SimpleNamespace(resolve_model=lambda role: "auto"),
        )))
        with patch.dict(sys.modules, {"kiro_crew.config.loader": loader}):
            asyncio.run(run())
        self.assertEqual(closed, [])
        return self.server.sessions[result["sessionId"]]

    def test_overlay_round_trip_is_per_session_and_host_gated(self):
        expected = ("normal", "trust_reads", "trust", "yolo")
        for permission in expected:
            with self.subTest(permission=permission):
                started = self.new()
                session = self.bind(started, "persistent", permission, include_memory=True)
                self.assertTrue(session.host_tool_approval_required)
                self.assertEqual(session.host_options.permission_mode, permission)
                self.assertTrue(session.host_options.include_memory)
                shown = self.server._session_start_payload(session, self.server._config())
                self.assertEqual(shown["_meta"]["kiro"]["byoSessionPolicy"]["permissionMode"], permission)
                self.assertNotIn("permission_mode", self.server._load_persisted_record(session.session_id))

    def test_overlay_interleaved_multiplexed_starts_and_missing_options(self):
        async def run():
            sent = []
            requests = [("a", "persistent", {"include_memory": True, "permission_mode": "yolo"}),
                        ("b", "incognito", None), ("c", "temporary", {"side_read_only": True})]

            async def prepare(row):
                key, mode, options = row
                return await self.harness.prepare_session(
                    work_dir=".", agent="ordinary", model="", session_key=key,
                    channel_id="chat", memory_mode=mode, options=options,
                )

            async def send_request(method, params):
                sent.append((method, params))
                from kiro_byo.host.crew_session_options import CrewSessionOptions
                return {"applied": True, "byoSessionPolicy": CrewSessionOptions.from_host(
                    params["options"], confirmed=True).public()}

            async def close():
                self.fail("valid projected session was closed")

            states = await asyncio.gather(*(prepare(row) for row in requests))
            for row, state in reversed(list(zip(requests, states))):
                await self.harness.after_session_start(
                    state, row[0], {"modes": {"currentModeId": "ordinary",
                                              "availableModes": [{"id": "ordinary"}]},
                                    "_meta": {"kiro": {"byoSessionPolicy": {"version": 1}}}},
                    send_request=send_request, close_session=close,
                )
            self.assertEqual([(m, p["sessionId"], p["options"]["memory_mode"]) for m, p in sent],
                             [(METHOD, row[0], row[1]) for row in reversed(requests)])
            self.assertIs(sent[0][1]["options"]["side_read_only"], True)
            self.assertIsNone(sent[1][1]["options"]["include_memory"])
            self.assertEqual(sent[2][1]["options"]["permission_mode"], "yolo")
        asyncio.run(run())

    def test_private_restore_does_not_upgrade_and_preserves_chat(self):
        from kiro_byo.session.session_events import append_message

        result = self.new()
        private = self.bind(result, "temporary")
        append_message(private, {"role": "user", "content": "retained conversation"})
        self.assertTrue(self.server._persist_session(private))
        sid = private.session_id
        restored = self.request("session/load", {"sessionId": sid, "cwd": str(self.home)})
        self.assertNotIn("error", restored)
        private = self.server.sessions[sid]
        self.assertEqual(private.host_options.memory_mode, "temporary")
        self.assertFalse(private.host_options.allows_learning)
        self.assertIn("retained conversation", str(private.messages))
        self.assertNotIn("permission_mode", self.server._load_persisted_record(sid))

    def test_private_and_pending_sessions_do_not_trace_even_during_concurrent_turns(self):
        persistent = self.bind(self.new(), "persistent", include_memory=True)
        private = self.bind(self.new(), "incognito")
        pending = self.server.sessions[self.new()["sessionId"]]
        self.server.runtime_trace.record.reset_mock()

        def exercise(session):
            self.server._runtime_event("test.privacy", session, content={"prompt": session.session_id})
            self.server.notify("session/update", {"sessionId": session.session_id,
                                                  "update": {"text": session.session_id}})

        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(exercise, (persistent, private, pending)))
        calls = self.server.runtime_trace.record.call_args_list
        self.assertEqual(len([call for call in calls if call.kwargs.get("session_id") == persistent.session_id]), 2)
        self.assertFalse(any(call.kwargs.get("session_id") in {private.session_id, pending.session_id}
                             for call in calls))

    def test_read_only_host_side_cannot_obtain_local_mutation_or_mcp(self):
        session = self.bind(self.new("kirocrew-worker"), "persistent", "yolo", side_read_only=True)
        self.assertTrue(crew_owns_task_graph(session))
        available = self.server._native_visible_to_agent(session, {"read", "write", "shell", "web_search"})
        self.assertEqual(available, {"read", "web_search"})
        binding = SimpleNamespace(server_name="other", tool_name="get",
                                  public_name="mcp__other__get", annotations={"readOnlyHint": True})
        self.assertFalse(self.server._mcp_visible_to_agent(session, binding))
        child = SubagentExecutionMixin._subagent_child_session(
            session, SimpleNamespace(cancel_event=session.cancel_event), [],
        )
        self.assertEqual(child.host_options, session.host_options)
        self.assertTrue(child.host_tool_approval_required)

    def test_switch_is_host_owned_and_latches_positive_conductor_evidence(self):
        session = self.bind(self.new("kirocrew-conductor"), "persistent", "trust")
        from kiro_byo.session.session_events import append_message
        append_message(session, {"role": "user", "content": "First Conductor turn"})
        self.assertTrue(self.server._persist_session(session))
        sid = session.session_id
        rejected = self.request("session/set_mode", {"sessionId": sid, "modeId": "ordinary"})
        self.assertIn("error", rejected)
        self.assertTrue(crew_owns_task_graph(session))
        restored = self.request("session/load", {"sessionId": sid, **self.session_params()})
        self.assertNotIn("error", restored)
        self.assertEqual(self.server.sessions[sid].agent.agent_id, "ordinary")
        self.assertTrue(crew_owns_task_graph(self.server.sessions[sid]))

    def test_new_session_does_not_acknowledge_failed_storage(self):
        with patch.object(self.server, "_persist_session", return_value=False):
            response = self.request("session/new", self.session_params())
        self.assertIn("error", response)
        self.assertEqual(self.server.sessions, {})

    def test_wire_requests_and_responses_are_scoped_before_trace(self):
        private = self.bind(self.new(), "temporary")
        self.server.runtime_trace.record.reset_mock()
        self.server._safe_handle({"jsonrpc": "2.0", "id": 42, "method": "session/prompt",
                                  "params": {"sessionId": private.session_id,
                                             "prompt": [{"type": "text", "text": "private marker"}]}})
        self.assertNotIn("private marker", str(self.server.runtime_trace.record.call_args_list))
        self.assertEqual(self.server.runtime_trace.record.call_count, 0)

    def test_permission_requests_are_per_call_and_follow_current_host_verdict(self):
        from kiro_byo.providers.base import ToolCall

        path = self.home / "may-read.txt"
        path.write_text("approved content", encoding="utf-8")
        for mode in ("normal", "trust_reads", "trust", "yolo"):
            session = self.bind(self.new(), "persistent", mode)
            call = ToolCall(f"call-{mode}", "read", "")
            arguments = {"path": path.name}
            allow = {"outcome": {"outcome": "selected", "optionId": "allow_always"}}
            deny = {"outcome": {"outcome": "selected", "optionId": "reject_once"}}
            with patch.object(self.server, "_request_client", side_effect=[allow, deny]) as gate:
                first, *_ = self.server._execute_native_tool(session, call, arguments)
                second, *_ = self.server._execute_native_tool(session, call, arguments)
            self.assertEqual(gate.call_count, 2)
            self.assertIn("approved content", first)
            self.assertIn("denied", second.lower())
            for request in gate.call_args_list:
                self.assertEqual(request.args[0], "session/request_permission")
                self.assertEqual(request.args[1]["sessionId"], session.session_id)
                self.assertEqual(request.args[1]["_meta"]["kiro"]["byoSessionPolicy"]["permissionMode"], mode)

    def provider_config(self, *, mode_pack="core", mode_type="multi"):
        from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec

        model = ModelSpec("local", "Local", "test-model", "Test model")
        provider = ProviderSpec("local", "Local", "openai-compatible",
                                "http://127.0.0.1:1/v1", "", (model,))
        self.enterContext(patch.object(self.server, "_config", return_value=KiroByoConfig(
            (provider,), mode_pack=mode_pack, mode_type=mode_type,
        )))

    def install_tiga(self):
        from zipfile import ZipFile
        from kiro_byo import mode_plugin_install

        tiga = Path(__file__).resolve().parents[2] / "Tiga"
        payload = io.BytesIO()
        with ZipFile(payload, "w") as archive:
            for name in ("manifest.json", "policy.json"):
                archive.write(tiga / name, name)
        mode_plugin_install.install("tiga", payload.getvalue())

    def test_type_catalogue_and_selection_do_not_route_before_prompt(self):
        from kiro_byo.cardinal import mode_router

        self.install_tiga()
        self.provider_config(mode_pack="tiga")
        params = {"cwd": str(self.home)}
        with patch.object(mode_router, "route_model", wraps=mode_router.route_model) as route:
            row = self.request("session/new", params)["result"]
            session_id = row["sessionId"]
            model = row["models"]["currentModelId"]
            self.assertEqual(model, "kiro-byo-type:tiga:multi")
            model_options = next(item for item in row["configOptions"] if item["id"] == "model")
            self.assertEqual(model_options["currentValue"], model)
            self.assertIn(model, {item["value"] for item in model_options["options"]})
            self.assertNotIn("error", self.request("session/load", {"sessionId": session_id, **params}))
            self.assertNotIn("error", self.request("session/set_config_option", {
                "sessionId": session_id, "configId": "model", "value": model,
            }))
            route.assert_not_called()

    def test_background_form_change_is_refused_without_routing(self):
        from kiro_byo.cardinal import mode_router
        from kiro_byo.protocol import type_selection_id

        self.install_tiga()
        self.provider_config(mode_pack="tiga")
        session = self.bind(self.new("kirocrew-lite"), "temporary")
        config = self.server._config()
        with patch.object(mode_router, "route_model", wraps=mode_router.route_model) as route:
            self.assertFalse(self.server._set_model(session, config, type_selection_id(config.mode_pack, config.mode_type)))
            route.assert_not_called()

    def test_unconfigured_background_waits_for_an_explicit_model(self):
        self.provider_config()
        row = self.new("kirocrew-lite")
        session_id = row["sessionId"]
        self.assertNotIn("auto", [item["modelId"] for item in row["models"]["availableModels"]])
        session = self.bind(row, "temporary")
        self.assertEqual(session.model, "")
        self.assertFalse(self.server._set_model(session, self.server._config(), "auto"))
        with patch.object(self.server, "_prepare_prompt_routing") as route:
            response = self.request("session/prompt", {"sessionId": session_id, "prompt": []})
            self.assertIn("background model", response["error"]["message"])
            route.assert_not_called()

    def test_native_background_pin_is_honored_on_session_start(self):
        from kiro_byo.host.crew_linkage import BACKGROUND_MODEL_META
        from kiro_byo.cardinal import mode_router

        self.provider_config()
        model = self.server._config().public_models[0][0]
        loader = SimpleNamespace(KiroCrewConfig=SimpleNamespace(load=lambda: SimpleNamespace(
            agent=SimpleNamespace(resolve_model=lambda role: model if role == "background" else "auto"),
        )))
        with patch.dict(sys.modules, {"kiro_crew.config.loader":loader}):
            state = asyncio.run(self.harness.prepare_session(
                work_dir=self.home, agent="kirocrew-lite", model="", session_key="_bg",
                channel_id="", memory_mode="temporary",
            ))
        meta = self.harness.session_meta(state, [])
        self.assertEqual(meta[BACKGROUND_MODEL_META], model)
        params = self.session_params("kirocrew-lite")
        params["_meta"].update(meta)
        with patch.object(mode_router, "route_model") as route:
            row = self.request("session/new", params)["result"]
            self.assertEqual(row["models"]["currentModelId"], model)
            route.assert_not_called()

    def test_new_uuid_does_not_scan_unrelated_durable_history(self):
        store = self.server._durable_run_store()
        with patch.object(store, "list", wraps=store.list) as scan:
            row = self.request("session/new", {"cwd": str(self.home)})["result"]
            scan.assert_not_called()
            self.assertEqual(row["_meta"]["kiro"]["durableRecovery"]["runs"], [])
            self.assertNotIn("error", self.request("session/load", {
                "sessionId": row["sessionId"], "cwd": str(self.home),
            }))
            self.assertTrue(scan.called)

    def test_private_provider_turn_keeps_durable_receipt_but_skips_learning_and_memory(self):
        from kiro_byo.providers.base import ChatTurn

        self.provider_config()
        prompt = """[SESSION CONTEXT — background reference only]
[USER PROFILE]
profile must stay out of this provider request
[Memory — relevant]
private past memory
[Skills:]
retained skill
[END OF SESSION CONTEXT]
[CURRENT USER REQUEST — respond to this]
retained user message"""
        private = self.bind(self.new(), "temporary")
        persistent = self.bind(self.new(), "persistent", include_memory=True)
        captures = []

        def answer(_provider, _model, messages, on_text, **_kwargs):
            captures.append([dict(row) for row in messages])
            on_text("offline response")
            return ChatTurn("offline response")

        with patch("kiro_byo.runtime.turn_runner.chat_completion_turn", side_effect=answer):
            for session in (private, persistent):
                reply = self.request("session/prompt", {"sessionId": session.session_id,
                    "prompt": [{"type": "text", "text": prompt}]})
                self.assertEqual(reply["result"]["stopReason"], "end_turn")
                rows = self.server._durable_run_store().list(session_id=session.session_id)
                self.assertEqual([row["status"] for row in rows], ["completed"])
                self.assertIn("retained user message", str(self.server._load_persisted_record(session.session_id)))
        self.assertNotIn("private past memory", str(captures[0]))
        self.assertNotIn("profile must stay out", str(captures[0]))
        self.assertIn("retained user message", str(captures[0]))
        self.assertIn("retained skill", str(captures[0]))
        self.assertIn("private past memory", str(captures[1]))
        self.assertEqual([row["session_id"] for row in self.server.telemetry.recent()], [persistent.session_id])

    def test_private_error_and_cancel_preserve_runs_without_telemetry(self):
        from kiro_byo.providers.base import ProviderError, ProviderInterrupted

        self.provider_config()
        outcomes = (("incognito", ProviderError("offline error"), "failed"),
                    ("temporary", ProviderInterrupted(), "cancelled"))
        with __import__("contextlib").nullcontext():
            for mode, failure, expected in outcomes:
                session = self.bind(self.new(), mode)

                def fail(*_args, **_kwargs):
                    if expected == "cancelled":
                        self.server._signal_cancel(session, "test_cancel")
                    raise failure

                with patch("kiro_byo.runtime.turn_runner.chat_completion_turn", side_effect=fail):
                    reply = self.request("session/prompt", {"sessionId": session.session_id,
                        "prompt": [{"type": "text", "text": mode}]})
                status = [row["status"] for row in self.server._durable_run_store().list(
                    session_id=session.session_id)]
                self.assertEqual(status, [expected])
                self.assertIn(mode, str(self.server._load_persisted_record(session.session_id)))
            self.assertEqual(self.server.telemetry.recent(), [])

    def test_private_type_routing_skips_shared_evidence_readers(self):
        from kiro_byo.cardinal import mode_router

        self.provider_config()
        private = self.bind(self.new(), "temporary")
        for module, fn in ((mode_router, "current_snapshot"), (mode_router, "_route_tier_snapshot"),
                           (mode_router, "_verified_tools_for_route")):
            with patch.object(module, fn, side_effect=AssertionError("shared evidence read")) as reader:
                decision = mode_router.route_model(
                    self.server._config(), prompt="hello", history=[], has_image=False,
                    use_runtime_evidence=private.host_options.allows_runtime_evidence,
                )
                self.assertIsNotNone(decision)
                mode_router.build_execution_plan(decision)
                reader.assert_not_called()

    def test_side_session_does_not_launch_projected_mcp_or_read_shared_catalogue(self):
        from kiro_byo.runtime.mcp_client import McpManager

        params = self.session_params("kirocrew-worker")
        params["mcpServers"] = [
            {"name": "test-staged", "type": "stdio", "command": "unused-offline"},
        ]
        with patch.object(McpManager, "start_background") as start, \
             patch.object(McpManager, "_load_persistent_cache_once") as load:
            started = self.request("session/new", params)["result"]
            start.assert_not_called()
            load.assert_not_called()
            child = self.bind(started, "persistent", side_read_only=True)
            start.assert_not_called()
            self.assertTrue(self.server._active_tools_for_turn(child))

    def test_private_failure_does_not_pollute_shared_connection_health(self):
        from kiro_byo.models.connection_health import connection_health
        from kiro_byo.providers.base import ProviderTransportError

        self.provider_config()
        private = self.bind(self.new(), "temporary")
        with patch.object(connection_health, "failure", return_value=0) as failure, \
             patch("kiro_byo.runtime.turn_runner.chat_completion_turn", side_effect=ProviderTransportError("offline")):
            reply = self.request("session/prompt", {"sessionId": private.session_id,
                                  "prompt": [{"type": "text", "text": "local failure"}]})
            self.assertIn("error", reply)
            failure.assert_not_called()

    def test_native_scope_uses_one_host_verdict_without_retaining_roots(self):
        from kiro_byo.providers.base import ToolCall

        with tempfile.TemporaryDirectory() as outside:
            path = Path(outside) / "outside.txt"
            path.write_text("outside content", encoding="utf-8")
            session = self.bind(self.new(), "persistent", "trust")
            call = ToolCall("outside", "read", "")
            with patch.object(self.server, "_request_client", return_value={
                "outcome": {"outcome": "selected", "optionId": "allow_always"},
            }) as gate:
                result, *_ = self.server._execute_native_tool(session, call, {"path": str(path)})
                self.assertIn("outside content", result)
                gate.assert_called_once()
            invocation = session.native.validate("read", {"path": str(path)})
            self.assertTrue(session.native.required_scope_roots(invocation))

    def test_privacy_checkpoint_failure_keeps_session_fenced(self):
        started = self.new()
        session = self.server.sessions[started["sessionId"]]
        with patch.object(self.server, "_persist_session", return_value=False):
            reply = self.request(METHOD, {"sessionId": session.session_id, "version": 1,
                                          "options": {"memory_mode": "persistent"}})
        self.assertIn("error", reply)
        self.assertTrue(session.host_options_pending)
        self.assertFalse(session.host_options.allows_learning)
        reply = self.request("session/prompt", {"sessionId": session.session_id,
                             "prompt": [{"type": "text", "text": "pending"}]})
        self.assertIn("error", reply)

    def test_host_linked_child_cannot_upgrade_parent_privacy(self):
        parent = self.bind(self.new(), "temporary")
        params = self.session_params("kirocrew-worker")
        params["_meta"]["kiro"]["byoWorkLink"] = {
            "taskId": "test-work", "parentSessionId": parent.session_id, "role": "worker",
        }
        started = self.request("session/new", params)["result"]
        child = self.bind(started, "persistent", "yolo", include_memory=True)
        self.assertEqual(child.host_options.memory_mode, "temporary")
        self.assertFalse(child.host_options.allows_learning)
        self.assertFalse(child.host_options.allows_memory)
        self.assertTrue(child.host_tool_approval_required)


if __name__ == "__main__":
    unittest.main()


def test_rc5_bot_projection_is_a_session_bound_orchestration_veto():
    import types
    from kiro_byo.host.crew_session_options import initial_options
    from kiro_byo.host.crew_orchestration_boundary import crew_owns_task_graph
    package = types.ModuleType('kiro_crew')
    package.__path__ = []
    members = types.ModuleType('kiro_crew.members')
    members.is_member_session_key = lambda key: key == 'host-bot-thread'
    members.crewmate_worker_member_id = lambda key: 'member-id' if key == 'host-worker-record' else ''
    members.is_crewmate_worker_session = lambda key: key in ('host-worker-record', 'legacy-worker-record')
    package.members = members
    async def run():
        harness = overlay()
        for key, role in [('host-bot-thread', 'bot'), ('host-worker-record', 'worker'), ('legacy-worker-record', 'worker'), ('ordinary', '')]:
            state = await harness.prepare_session(work_dir='.', agent='custom-template', model='fixed',
                session_key=key, channel_id='local', memory_mode='temporary', options={'include_memory': False})
            meta = harness.session_meta(state, [])
            assert meta[OPTIONS_META]['orchestration_role'] == (role or None)
            meta['kiro'] = {'byoSessionOptionsVersion': 1}
            options, pending = initial_options({'_meta': meta})
            assert not pending and options.orchestration_role == role
            assert options.public()['orchestrationRole'] == role
            assert options.public()['hostToolApprovalRequired'] is True
            assert not options.allows_memory
            sess = SimpleNamespace(agent=SimpleNamespace(agent_id='custom-template'), host_options=options)
            assert crew_owns_task_graph(sess) is bool(role)
    with patch.dict(sys.modules, {'kiro_crew': package, 'kiro_crew.members': members}):
        asyncio.run(run())


def test_bot_role_acknowledgement_cannot_be_silently_dropped():
    async def run():
        harness = overlay()
        state = {'expected_agent': 'custom', 'host_options': {'memory_mode': 'persistent',
            'orchestration_role': 'bot', 'include_memory': True, 'side_read_only': False}}
        response = {'sessionId': 'sid', 'modes': {'currentModeId': 'custom', 'availableModes': [{'id': 'custom'}]},
            '_meta': {'kiro': {'byoSessionPolicy': {'version': 1, 'confirmed': True,
            'hostToolApprovalRequired': True, 'memoryMode': 'persistent', 'includeMemory': True,
            'sideReadOnly': False}}}}
        close = AsyncMock()
        with pytest.raises(RuntimeError, match='orchestration'):
            await harness.after_session_start(state, 'sid', response, send_request=AsyncMock(), close_session=close)
        close.assert_awaited_once()
        response['_meta']['kiro']['byoSessionPolicy']['orchestrationRole'] = 'bot'
        close.reset_mock()
        await harness.after_session_start(state, 'sid', response, send_request=AsyncMock(), close_session=close)
        close.assert_not_awaited()
    asyncio.run(run())
