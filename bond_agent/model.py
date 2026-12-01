"""Chat Completions model interface. No network usage until complete() is called."""
from dataclasses import dataclass
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .knowledge import load_json
from .tools import Tools


class ModelError(RuntimeError):
    """A model transport, protocol or resource-limit error."""


@dataclass(frozen=True)
class ModelTurn:
    message: dict
    usage: dict | None = None


class RejectRedirect(HTTPRedirectHandler):
    """Never forward service credentials through redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def endpoint(base_url):
    parsed = urlsplit(base_url)
    if (
        parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username is not None
        or parsed.password is not None or parsed.query or parsed.fragment
        or parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
    ):
        raise ModelError("服务地址需为 HTTPS（本机兼容服务可使用 HTTP），且不得含登录凭证和查询参数")
    return base_url.rstrip("/") + "/chat/completions"


class OpenAIClient:
    mode = "llm"
    provider = "openai"

    def __init__(self, api_key, model="gpt-4.1-mini", base_url="https://api.openai.com/v1", *, timeout=30, max_tokens=800):
        if not isinstance(api_key, str) or not api_key.strip() or any(ch.isspace() for ch in api_key):
            raise ModelError("服务端未正确配置 OPENAI_API_KEY")
        if not isinstance(model, str) or not model.strip():
            raise ModelError("模型名称不能为空")
        if not 1 <= timeout <= 120 or type(max_tokens) is not int or not 1 <= max_tokens <= 8192:
            raise ModelError("模型超时或 Token 限额不符合范围")
        self._api_key = api_key
        self.model = model
        self.url = endpoint(base_url)
        self.timeout = timeout
        self.max_tokens = max_tokens
        self.request_count = 0
        self._opener = build_opener(RejectRedirect())

    @classmethod
    def from_env(cls):
        return cls(
            os.environ.get("OPENAI_API_KEY"),
            os.environ.get("OPENAI_MODEL", "gpt-4.1-mini"),
            os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        )

    def complete(self, messages, tools):
        payload = {
            "model": self.model, "messages": messages, "tools": tools, "tool_choice": "auto",
            "max_completion_tokens": self.max_tokens,
        }
        request = Request(
            self.url, json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"),
            {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}, method="POST",
        )
        self.request_count += 1
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read(2_000_001)
        except HTTPError as error:
            raise ModelError(f"OpenAI 请求失败（HTTP {error.code}）") from None
        except (URLError, OSError):
            raise ModelError("OpenAI 请求连接失败或超时") from None
        if len(raw) > 2_000_000:
            raise ModelError("模型响应超过允许大小")
        try:
            data = load_json(raw.decode("utf-8"))
            choice = data["choices"][0]
            if choice.get("finish_reason") in {"length", "content_filter"}:
                raise ModelError(f'模型响应提前终止（{choice["finish_reason"]}）')
            message = choice["message"]
            if not isinstance(message, dict) or message.get("role") != "assistant":
                raise ValueError
            message = {key: message[key] for key in ("role", "content", "tool_calls") if key in message}
            return ModelTurn(message, data.get("usage"))
        except (ValueError, TypeError, KeyError, IndexError):
            raise ModelError("模型响应未符合 Chat Completions 格式") from None


class MockClient:
    """Scripted, in-process response source for tests and demonstrations."""

    mode = "mock"
    provider = None
    model = None
    request_count = 0

    def __init__(self, replies):
        self._replies = iter(replies)

    def complete(self, messages, tools):
        try:
            return next(self._replies)
        except StopIteration:
            raise ModelError("Mock 响应耗尽") from None

    @classmethod
    def for_task(cls, task):
        batch = [
            {
                "id": f"mock-{i}", "type": "function",
                "function": {"name": name, "arguments": Tools.key(name, args)[1]},
            }
            for i, (name, args) in enumerate(task.calls, start=1)
        ]
        return cls((
            ModelTurn({"role": "assistant", "content": None, "tool_calls": batch}),
            ModelTurn({"role": "assistant", "content": '{"focus":["evidence","risk"]}'}),
        ))
