from email.message import Message
from io import BytesIO
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from bond_agent import Agent, Limits
from bond_agent.model import DeepSeekClient, ModelError, OpenAIClient, model_client, selected_provider
from bond_pricing import PricingEngine
from bond_pricing.demo import original_case
from tests.test_agent import call

KEY = "unit-test-credential"
USAGE = {"prompt_tokens": 120, "completion_tokens": 13, "total_tokens": 133}
SYSTEM_USER = [{"role": "user", "content": "测试"}]


def wire(message=None, usage=USAGE, finish_reason="stop"):
    if message is None:
        message = {"role": "assistant", "content": '{"focus":[]}'}
    return json.dumps({"choices": [{"message": message, "finish_reason": finish_reason}], "usage": usage}).encode()


def failure(code, retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return HTTPError("https://example.invalid", code, "private provider diagnostic", headers, BytesIO(b"private body"))


class StubOpener:
    """Intercept requests in memory and return constructed HTTP responses."""

    def __init__(self, *replies):
        self.requests = []
        self.replies = iter(replies)

    def open(self, request, timeout):
        payload = json.loads(request.data.decode("utf-8"))
        self.requests.append({
            "url": request.full_url, "payload": payload, "timeout": timeout,
            "method": request.get_method(), "authentication": request.get_header("Authorization"),
        })
        answer = next(self.replies)
        if isinstance(answer, Exception):
            raise answer
        return BytesIO(answer)


def mock_client(client_class, replies, **settings):
    client = client_class(KEY, **settings)
    stub = StubOpener(*replies)
    client._opener = stub
    return client, stub


class ProviderConfigurationTests(unittest.TestCase):
    def test_deepseek_default_and_dedicated_credentials(self):
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": KEY}, clear=True):
            self.assertEqual(selected_provider(), "deepseek")
            client = model_client()
            self.assertIsInstance(client, DeepSeekClient)
            self.assertEqual(client.url, "https://api.deepseek.com/chat/completions")
            self.assertEqual(client.model, "deepseek-flash")
            self.assertEqual(client.request_count, 0)
            with self.assertRaisesRegex(ModelError, "OPENAI_API_KEY"):
                model_client("openai")

    def test_openai_provider_override_and_compatible_url(self):
        with patch.dict(os.environ, {
            "BOND_MODEL_PROVIDER": "openai", "OPENAI_API_KEY": KEY,
            "OPENAI_BASE_URL": "https://example.invalid/v1", "OPENAI_MODEL": "example-model",
        }, clear=True):
            client = model_client()
        self.assertIsInstance(client, OpenAIClient)
        self.assertEqual(client.url, "https://example.invalid/v1/chat/completions")
        self.assertEqual(client.model, "example-model")

    def test_invalid_configuration_safe(self):
        for url in ("http://example.invalid/v1", "https://user:secret@example.invalid", "https://example.invalid?x=private"):
            with self.subTest(url=url), self.assertRaisesRegex(ModelError, "服务地址"):
                DeepSeekClient(KEY, base_url=url)
        with self.assertRaisesRegex(ModelError, "MODEL"):
            DeepSeekClient(KEY, model=KEY)
        with patch.dict(os.environ, {"BOND_MODEL_PROVIDER": "unknown"}, clear=True), self.assertRaises(ModelError):
            model_client()

    def test_env_limits_and_no_call_on_bad_setting(self):
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": KEY, "BOND_LLM_MAX_RETRIES": "wrong"}, clear=True):
            with self.assertRaisesRegex(ModelError, "MAX_RETRIES"):
                model_client()
        with patch.dict(os.environ, {"BOND_LLM_MAX_ROUNDS": "4", "BOND_LLM_MAX_TOOLS": "7"}, clear=True):
            self.assertEqual(Limits.from_env(), Limits(4, 7))


class WireCompatibilityTests(unittest.TestCase):
    def test_deepseek_payload_matches_documented_shape(self):
        client, stub = mock_client(DeepSeekClient, [wire()], max_tokens=64, timeout=5)
        tools = [{"type": "function", "function": {"name": "test", "parameters": {"type": "object"}}}]
        turn = client.complete(SYSTEM_USER, tools)
        request = stub.requests[0]
        self.assertEqual(request["url"], "https://api.deepseek.com/chat/completions")
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["authentication"], "Bearer " + KEY)
        self.assertEqual(request["timeout"], 5)
        self.assertEqual(request["payload"]["model"], "deepseek-flash")
        self.assertEqual(request["payload"]["thinking"], {"type": "disabled"})
        self.assertEqual(request["payload"]["max_tokens"], 64)
        self.assertEqual(request["payload"]["tools"], tools)
        self.assertEqual(request["payload"]["tool_choice"], "auto")
        self.assertNotIn("max_completion_tokens", request["payload"])
        self.assertEqual(turn.usage, USAGE)

    def test_openai_payload_uses_separate_generation_budget(self):
        client, stub = mock_client(OpenAIClient, [wire()], max_tokens=100)
        client.complete(SYSTEM_USER, [])
        request = stub.requests[0]
        self.assertEqual(request["url"], "https://api.openai.com/v1/chat/completions")
        self.assertEqual(request["payload"]["max_completion_tokens"], 100)
        self.assertNotIn("thinking", request["payload"])
        self.assertNotIn("tools", request["payload"])
        self.assertNotIn("tool_choice", request["payload"])

    def test_deepseek_multiple_tool_turns_preserve_wire_identity_and_usage(self):
        engine = PricingEngine(original_case())
        target = {"bond_id": engine.target.bond_id}
        first = {"role": "assistant", "content": None, "reasoning_content": "fixture reasoning",
                 "tool_calls": [call("wire-a", "bond_info", target)]}
        second = {"role": "assistant", "content": None, "tool_calls": [call("wire-b", "benchmark_curve", target)]}
        client, stub = mock_client(DeepSeekClient, [
            wire(first, finish_reason="tool_calls"), wire(second, finish_reason="tool_calls"), wire(),
        ])
        result = Agent(engine).run("请显示债券信息和目标基准", mode="llm", client=client)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["mode"], "llm")
        self.assertEqual(result["provider"], "deepseek")
        self.assertEqual(result["usage"]["total_tokens"], 3 * USAGE["total_tokens"])
        self.assertEqual(result["api_requests"], 3)
        self.assertEqual(result["http_successes"], 3)
        history = stub.requests[2]["payload"]["messages"]
        self.assertEqual(history[2], first)
        self.assertEqual(history[3]["role"], "tool")
        self.assertEqual(history[3]["tool_call_id"], "wire-a")
        self.assertEqual(history[5]["tool_call_id"], "wire-b")
        quote = json.loads(history[5]["content"])
        self.assertEqual(quote["result"]["yield_pct"], 1.70)
        self.assertNotIn(KEY, json.dumps(result))
        self.assertNotIn("fixture reasoning", json.dumps(result))

    def test_deepseek_thinking_preserves_authorized_wire_context_only(self):
        engine = PricingEngine(original_case())
        target = {"bond_id": engine.target.bond_id}
        first = {"role": "assistant", "content": None, "reasoning_content": "private fixture planning",
                 "tool_calls": [call("thinking-a", "bond_info", target)]}
        second = {"role": "assistant", "content": '{"focus":["evidence"]}',
                  "reasoning_content": "private fixture conclusion"}
        client, stub = mock_client(DeepSeekClient, [
            wire(first, finish_reason="tool_calls"), wire(second),
        ], reasoning_effort="high")
        result = Agent(engine).run("请核查目标评级", mode="llm", client=client)
        self.assertEqual(result["reasoning_effort"], "high")
        self.assertEqual(result["reasoning_responses"], 2)
        self.assertEqual(stub.requests[0]["payload"]["thinking"], {"type": "enabled"})
        self.assertEqual(stub.requests[0]["payload"]["reasoning_effort"], "high")
        self.assertEqual(stub.requests[1]["payload"]["messages"][2], first)
        self.assertNotIn("private fixture", json.dumps(result))
        self.assertNotIn("reasoning_content", json.dumps(result))

    def test_thinking_configuration_is_explicit_and_budgeted(self):
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": KEY, "DEEPSEEK_REASONING_EFFORT": "high"}, clear=True):
            client = model_client("deepseek", model="deepseek-v4-pro")
            self.assertEqual((client.reasoning_effort, client.timeout, client.max_tokens, client.max_total_tokens),
                             ("high", 70, 5600, 240000))
            disabled = model_client("deepseek", reasoning_effort="disabled")
            self.assertEqual((disabled.reasoning_effort, disabled.max_tokens), ("disabled", 800))
        with self.assertRaisesRegex(ModelError, "思考强度"):
            OpenAIClient(KEY, reasoning_effort="high")
        with self.assertRaisesRegex(ModelError, "思考强度"):
            DeepSeekClient(KEY, reasoning_effort="unknown")

    def test_output_cutoff_reports_true_consumption(self):
        client, _ = mock_client(DeepSeekClient, [wire(finish_reason="length")])
        result = Agent(PricingEngine(original_case())).run("请查询目标评级", mode="llm", client=client)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["usage"]["total_tokens"], 133)
        self.assertIn("length", result["error"])
        self.assertFalse(result["events"])

    def test_missing_usage_is_unknown(self):
        client, _ = mock_client(DeepSeekClient, [wire(usage=None)])
        result = Agent(PricingEngine(original_case())).run("请查询目标评级", mode="llm", client=client)
        self.assertIsNone(result["usage"]["total_tokens"])
        self.assertEqual(result["usage"]["unreported_rounds"], 1)


class ProviderErrorAndLimitTests(unittest.TestCase):
    def test_http_401_does_not_retry_or_fall_back(self):
        client, _ = mock_client(DeepSeekClient, [failure(401)])
        result = Agent(PricingEngine(original_case())).run("完整打新分析", mode="llm", client=client)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["api_requests"], 1)
        self.assertEqual(result["http_responses"], 1)
        self.assertEqual(result["http_successes"], 0)
        self.assertIn("HTTP 401", result["error"])
        self.assertNotIn("private", result["error"])
        self.assertFalse(result["events"])

    def test_transient_retry_counts_transport_attempts(self):
        client, stub = mock_client(DeepSeekClient, [failure(429, "0"), wire()])
        with patch("bond_agent.model.sleep") as wait:
            result = Agent(PricingEngine(original_case())).run("请查询", mode="llm", client=client)
        wait.assert_called_once_with(0.0)
        self.assertEqual(len(stub.requests), 2)
        self.assertEqual(result["api_requests"], 2)
        self.assertEqual(result["model_turns"], 1)
        self.assertEqual(result["http_responses"], 2)
        self.assertEqual(result["http_successes"], 1)

    def test_retry_after_above_limit_is_not_retried(self):
        client, _ = mock_client(DeepSeekClient, [failure(429, "12")])
        with patch("bond_agent.model.sleep") as wait, self.assertRaisesRegex(ModelError, "429"):
            client.complete(SYSTEM_USER, [])
        wait.assert_not_called()
        self.assertEqual(client.request_count, 1)

    def test_retry_respects_hard_request_limit(self):
        client, _ = mock_client(DeepSeekClient, [failure(503)], max_requests=1, max_retries=2)
        with patch("bond_agent.model.sleep") as wait, self.assertRaisesRegex(ModelError, "503"):
            client.complete(SYSTEM_USER, [])
        wait.assert_not_called()
        with self.assertRaisesRegex(ModelError, "请求次数上限"):
            client.complete(SYSTEM_USER, [])
        self.assertEqual(client.request_count, 1)

    def test_timeout_does_not_replay(self):
        client, _ = mock_client(DeepSeekClient, [URLError("private host or timeout")], max_retries=3)
        with self.assertRaisesRegex(ModelError, "连接失败或超时") as caught:
            client.complete(SYSTEM_USER, [])
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual(client.request_count, 1)
        self.assertEqual(client.http_responses, 0)

    def test_payload_and_reservation_limits_are_checked_before_dispatch(self):
        client, stub = mock_client(DeepSeekClient, [], max_payload_bytes=512)
        with self.assertRaisesRegex(ModelError, "内容超过上限"):
            client.complete([{"role": "user", "content": "多" * 300}], [])
        self.assertEqual(len(stub.requests), 0)
        client, stub = mock_client(DeepSeekClient, [], max_total_tokens=256)
        with self.assertRaisesRegex(ModelError, "Token 预算"):
            client.complete(SYSTEM_USER, [])
        self.assertEqual(len(stub.requests), 0)

    def test_reported_token_budget_applies_to_next_turn(self):
        client, _ = mock_client(DeepSeekClient, [wire(usage=USAGE)], max_tokens=32, max_total_tokens=370)
        client.complete(SYSTEM_USER, [])
        with self.assertRaisesRegex(ModelError, "Token 预算"):
            client.complete([{"role": "user", "content": "长" * 50}], [])
        self.assertEqual(client.request_count, 1)

    def test_malformed_provider_response_explicitly_fails(self):
        for payload in (b"not JSON", b'{"choices":[]}', wire({"role": "user", "content": "bad"})):
            with self.subTest(payload=payload):
                client, _ = mock_client(OpenAIClient, [payload])
                with self.assertRaisesRegex(ModelError, "Chat Completions"):
                    client.complete(SYSTEM_USER, [])
                self.assertEqual(client.request_count, 1)
