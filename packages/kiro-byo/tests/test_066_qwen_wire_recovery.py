"""RC3: verified Bailian transport and safe unsent Type fallback regression."""
from __future__ import annotations

import unittest
from dataclasses import replace

from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.providers.registry import _effective_provider
from kiro_byo.providers.qwen_chat import _body as qwen_body
from kiro_byo.providers.openai_compatible import (
    OpenAICompatibleWireMismatch, _body as generic_body,
)
from kiro_byo.cardinal.recovery_policy import RecoveryPolicy


class VerifiedQwenTransportTests(unittest.TestCase):
    @staticmethod
    def provider(base: str, *, type: str = "openai-compatible", preset: str = "custom") -> ProviderSpec:
        return ProviderSpec(
            id="qwen-instance", name="User-chosen name", type=type,
            base_url=base, api_key="", models=(), preset_id=preset,
        )

    @staticmethod
    def model(id: str = "qwen3.8-flash") -> ModelSpec:
        return ModelSpec(
            provider_id="qwen-instance", provider_name="Aliyun", model_id=id, name=id,
            reasoning_supported=True, reasoning_can_disable=True,
            reasoning_disable_value="false", reasoning_default_enabled=True,
        )

    def test_exact_official_qwen_endpoint_can_use_native_even_if_saved_generic(self):
        # A connection manually created as generic may legitimately target the
        # official endpoint, while the user's deployment-scoped claims stay put.
        provider = self.provider("https://dashscope.aliyuncs.com/compatible-mode/v1")
        effective = _effective_provider(provider, self.model())
        self.assertEqual(effective.type, "qwen-chat-v1")
        self.assertEqual(provider.type, "openai-compatible")
        self.assertEqual(effective.id, provider.id)
        self.assertEqual(effective.base_url, provider.base_url)
        off = qwen_body(
            effective, "qwen3.8-flash", [{"role": "user", "content": "hello"}],
            reasoning_effort=None, thinking_mode="off", model=self.model(), tools=None,
        )
        self.assertIs(off["enable_thinking"], False)
        self.assertNotIn("reasoning_effort", off)

    def test_alias_official_tokenplan_endpoint(self):
        p = self.provider("https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1")
        self.assertEqual(_effective_provider(p, self.model()).type, "qwen-chat-v1")

    def test_official_workspace_regions_use_native_without_mutating_saved_connection(self):
        regions = ("cn-beijing", "ap-southeast-1", "ap-northeast-1", "eu-central-1", "us-east-1")
        for region in regions:
            with self.subTest(region=region):
                endpoint = f"https://llm-123.{region}.maas.aliyuncs.com/compatible-mode/v1"
                p = self.provider(endpoint, preset="qwen")
                effective = _effective_provider(p, self.model())
                self.assertEqual(effective.type, "qwen-chat-v1")
                self.assertEqual(p.type, "openai-compatible")
                self.assertEqual(p.base_url, effective.base_url)

    def test_malicious_workspace_lookalikes_do_not_get_native(self):
        invalid = (
            "https://llm-123.ap-northeast-1.maas.aliyuncs.com.attacker.test/compatible-mode/v1",
            "http://llm-123.ap-northeast-1.maas.aliyuncs.com/compatible-mode/v1",
            "https://llm-123.ap-northeast-1.maas.aliyuncs.com:8443/compatible-mode/v1",
            "https://llm-123.ap-northeast-1.maas.aliyuncs.com/compatible-mode/v1/proxy",
            "https://llm-123.ap-northeast-1.maas.aliyuncs.com/compatible-mode/v1?relay=1",
            "https://llm-123.ap-northeast-1.maas.aliyuncs.com.evil.test/compatible-mode/v1",
        )
        for url in invalid:
            with self.subTest(url=url):
                self.assertEqual(_effective_provider(self.provider(url), self.model()).type,
                                 "openai-compatible")

    def test_explicit_model_transport_respected(self):
        p = self.provider("https://dashscope.aliyuncs.com/compatible-mode/v1")
        m = replace(self.model(), transport="openai-compatible")
        self.assertEqual(_effective_provider(p, m).type, "openai-compatible")

    def test_documented_third_party_chat_model_uses_official_endpoint_adapter(self):
        p = self.provider("https://dashscope.aliyuncs.com/compatible-mode/v1")
        self.assertEqual(_effective_provider(p, self.model("glm-5.3")).type, "qwen-chat-v1")
        self.assertEqual(_effective_provider(p, self.model("unknown-deployment")).type, "openai-compatible")

    def test_lookalike_and_custom_relay_remain_generic_and_fail_closed(self):
        for host in (
            "https://relay.example/v1",
            "https://dashscope.aliyuncs.com.evil.example/compatible-mode/v1",
            "https://dashscope.aliyuncs.com/compatible-mode/v1/proxy",
        ):
            with self.subTest(host=host):
                p = self.provider(host, preset="qwen")
                self.assertEqual(_effective_provider(p, self.model()).type, "openai-compatible")
                with self.assertRaises(OpenAICompatibleWireMismatch) as caught:
                    generic_body(
                        p, "qwen3.8-flash", [{"role": "user", "content": "hello"}],
                        thinking_mode="off", model=self.model(),
                    )
                self.assertTrue(caught.exception.safe_candidate_fallback)
                self.assertNotIn("enable_thinking", p.extra_body)

    def test_qwen38_off_on_verified_responses_uses_reasoning_none(self):
        from kiro_byo.providers.responses_api import _body as responses_body
        p = self.provider("https://dashscope.aliyuncs.com/compatible-mode/v1",
                          type="qwen-responses", preset="qwen")
        m = self.model()
        body = responses_body(
            p, m.model_id, [{"role": "user", "content": "hi"}],
            reasoning_effort=None, thinking_mode="off", model=m,
            cache_key="", tools=None,
        )
        self.assertEqual(body["reasoning"], {"effort": "none"})
        hybrid = responses_body(
            p, "qwen3.7-plus", [{"role": "user", "content": "hi"}],
            reasoning_effort=None, thinking_mode="off", model=self.model("qwen3.7-plus"),
            cache_key="", tools=None,
        )
        self.assertIs(hybrid["enable_thinking"], False)
        self.assertNotIn("reasoning", hybrid)
        with self.assertRaisesRegex(Exception, "no verified reasoning-effort"):
            responses_body(
                replace(p, base_url="https://relay.example/v1"), "qwen3.7-plus",
                [{"role": "user", "content": "hi"}], reasoning_effort=None,
                thinking_mode="off", model=self.model("qwen3.7-plus"), cache_key="", tools=None,
            )

    def test_verified_generic_none_semantics_remain_supported(self):
        p = self.provider("https://relay.example/v1")
        model = replace(self.model(), reasoning_disable_value="none")
        body = generic_body(p, model.model_id, [{"role": "user", "content": "hello"}],
                            thinking_mode="off", model=model)
        self.assertEqual(body["reasoning_effort"], "none")


class SafeFallbackTests(unittest.TestCase):
    def test_only_pristine_type_with_fallback_can_skip_local_wire_mismatch(self):
        p = VerifiedQwenTransportTests.provider("https://relay.example/v1")
        m = VerifiedQwenTransportTests.model()
        with self.assertRaises(OpenAICompatibleWireMismatch) as caught:
            generic_body(p, m.model_id, [{"role": "user", "content": "hello"}],
                         thinking_mode="off", model=m)
        failure = caught.exception
        for pristine, side_effect_risk, has_fallback, expected in (
            (True, False, True, "fallback"),
            (True, False, False, "fail"),
            (False, False, True, "fail"),
            (True, True, True, "fail_closed"),
        ):
            with self.subTest(pristine=pristine, side_effect=side_effect_risk, fallback=has_fallback):
                self.assertEqual(RecoveryPolicy.live_provider_failure(
                    failure, pristine=pristine, side_effect_risk=side_effect_risk,
                    same_model_retries=0, has_fallback=has_fallback, can_replan=False,
                ).action, expected)

    def test_no_generic_fallback_for_unverified_upstream_rejection(self):
        from kiro_byo.providers.base import ProviderError
        failure = ProviderError("unknown upstream or permission failure", failover_allowed=False)
        self.assertEqual(RecoveryPolicy.live_provider_failure(
            failure, pristine=True, side_effect_risk=False, same_model_retries=0,
            has_fallback=True, can_replan=False,
        ).action, "fail")


if __name__ == "__main__":
    unittest.main()
