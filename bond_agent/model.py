"""OpenAI and DeepSeek Chat Completions adapters with bounded server-side transports."""
from dataclasses import dataclass
import json
import os
import re
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from bond_pricing.schema import load_json

from .events import SECRET
from .tools import Tools

TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens")
RETRYABLE_STATUS = {429, 502, 503, 504}


class ModelError(RuntimeError):
    """A model transport, protocol or resource-limit error."""

    def __init__(self, message, *, usage=None):
        super().__init__(message)
        self.usage = usage


@dataclass(frozen=True)
class ModelTurn:
    message: dict
    usage: dict | None = None


@dataclass(frozen=True)
class Provider:
    name: str
    label: str
    base_url: str
    default_model: str
    output_limit_field: str

    @property
    def prefix(self):
        return self.name.upper()


OPENAI = Provider("openai", "OpenAI", "https://api.openai.com/v1", "gpt-4.1-mini", "max_completion_tokens")
DEEPSEEK = Provider("deepseek", "DeepSeek", "https://api.deepseek.com", "deepseek-flash", "max_tokens")
PROVIDERS = {p.name: p for p in (DEEPSEEK, OPENAI)}
DEEPSEEK_RESEARCH_MODELS = (DEEPSEEK.default_model, "deepseek-v4-pro")
REASONING_EFFORTS = ("disabled", "low", "high", "max")


class RejectRedirect(HTTPRedirectHandler):
    """Never forward service credentials through redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def endpoint(base_url):
    try:
        parsed = urlsplit(base_url)
        valid_port = parsed.port is None or 0 < parsed.port < 65536
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            not valid_port or parsed.scheme not in {"https", "http"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment
            or parsed.scheme == "http" and not local or any(ch.isspace() for ch in base_url)
        ):
            raise ValueError
        return base_url.rstrip("/") + "/chat/completions"
    except (TypeError, ValueError, AttributeError):
        raise ModelError("服务地址需为 HTTPS（本机兼容服务可使用 HTTP），且不得含凭证或查询参数") from None


def limit(value, name, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ModelError(f"{name} 必须为 {minimum} 至 {maximum} 的整数")
    return value


def environment_limit(name, default):
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ModelError(f"{name} 必须是整数") from None


def usable_usage(reported):
    return isinstance(reported, dict) and all(type(reported.get(key)) is int and reported[key] >= 0 for key in TOKEN_FIELDS)


def selected_provider(provider=None):
    value = os.environ.get("BOND_MODEL_PROVIDER", "deepseek") if provider is None else provider
    if not isinstance(value, str) or value.strip().lower() not in PROVIDERS:
        raise ModelError("模型供应商只支持 deepseek 或 openai")
    return value.strip().lower()


class ChatCompletionsClient:
    mode = "llm"

    def __init__(
        self, api_key, model=None, base_url=None, *, timeout=25, max_tokens=800, max_requests=12,
        max_total_tokens=180_000, max_payload_bytes=96_000, max_retries=1, reasoning_effort="disabled",
    ):
        profile = self.profile
        if not isinstance(api_key, str) or not api_key or any(not 33 <= ord(ch) <= 126 for ch in api_key):
            raise ModelError(f"服务端未正确配置 {profile.prefix}_API_KEY")
        model = profile.default_model if model is None else model
        if (not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}", model.strip())
                or model.strip() == api_key or SECRET.search(model)):
            raise ModelError(f"{profile.prefix}_MODEL 无效")
        if reasoning_effort not in REASONING_EFFORTS or (reasoning_effort != "disabled" and profile.name != "deepseek"):
            raise ModelError("思考强度只支持 DeepSeek 的 disabled、low、high 或 max")
        self.reasoning_effort = reasoning_effort
        self._api_key = api_key
        self.provider = profile.name
        self.model = model.strip()
        self.url = endpoint(profile.base_url if base_url is None else base_url)
        self.timeout = limit(timeout, "BOND_LLM_TIMEOUT_SECONDS", 1, 120)
        self.max_tokens = limit(max_tokens, "BOND_LLM_MAX_OUTPUT_TOKENS", 1, 8192)
        self.max_requests = limit(max_requests, "BOND_LLM_MAX_REQUESTS", 1, 40)
        self.max_total_tokens = limit(max_total_tokens, "BOND_LLM_MAX_TOTAL_TOKENS", 256, 1_000_000)
        self.max_payload_bytes = limit(max_payload_bytes, "BOND_LLM_MAX_PAYLOAD_BYTES", 512, 524_288)
        self.max_retries = limit(max_retries, "BOND_LLM_MAX_RETRIES", 0, 3)
        self.request_count = 0
        self.http_responses = 0
        self.http_successes = 0
        self._accounted_tokens = 0
        self._opener = build_opener(RejectRedirect())

    @classmethod
    def from_env(cls, *, model=None, reasoning_effort=None):
        prefix = cls.profile.prefix
        if reasoning_effort is None:
            reasoning_effort = os.environ.get("DEEPSEEK_REASONING_EFFORT", "disabled") if prefix == "DEEPSEEK" else "disabled"
        regular = reasoning_effort == "disabled"
        return cls(
            os.environ.get(f"{prefix}_API_KEY"),
            os.environ.get(f"{prefix}_MODEL") if model is None else model,
            os.environ.get(f"{prefix}_BASE_URL"),
            timeout=environment_limit("BOND_LLM_TIMEOUT_SECONDS", 25 if regular else 70),
            max_tokens=environment_limit("BOND_LLM_MAX_OUTPUT_TOKENS", 800 if regular else 5600),
            max_requests=environment_limit("BOND_LLM_MAX_REQUESTS", 12),
            max_total_tokens=environment_limit("BOND_LLM_MAX_TOTAL_TOKENS", 180_000 if regular else 240_000),
            max_payload_bytes=environment_limit("BOND_LLM_MAX_PAYLOAD_BYTES", 96_000),
            max_retries=environment_limit("BOND_LLM_MAX_RETRIES", 1),
            reasoning_effort=reasoning_effort,
        )

    def payload(self, messages, tools):
        payload = {"model": self.model, "messages": messages, self.profile.output_limit_field: self.max_tokens}
        if tools:
            payload.update(tools=tools, tool_choice="auto")
        if self.provider == "deepseek":
            thinking = self.reasoning_effort != "disabled"
            payload["thinking"] = {"type": "enabled" if thinking else "disabled"}
            if thinking:
                payload["reasoning_effort"] = self.reasoning_effort
        return payload

    def _reserve(self, body):
        if self.request_count >= self.max_requests:
            raise ModelError("达到本次运行 API 请求次数上限（含重试）")
        if len(body) > self.max_payload_bytes:
            raise ModelError("模型请求内容超过上限，请缩小任务或资料范围")
        reservation = len(body) + 128 + self.max_tokens
        if self._accounted_tokens + reservation > self.max_total_tokens:
            raise ModelError("本次运行达到 Token 预算，已停止新请求")
        self._accounted_tokens += reservation
        return reservation

    def complete(self, messages, tools):
        body = json.dumps(self.payload(messages, tools), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        for attempt in range(self.max_retries + 1):
            reservation = self._reserve(body)
            request = Request(
                self.url, body, {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}, method="POST",
            )
            self.request_count += 1
            try:
                with self._opener.open(request, timeout=self.timeout) as response:
                    self.http_responses += 1
                    self.http_successes += 1
                    raw = response.read(2_000_001)
            except HTTPError as error:
                self.http_responses += 1
                code = error.code
                delay = retry_delay(error.headers.get("Retry-After") if error.headers else None, attempt)
                error.close()
                if code in RETRYABLE_STATUS and attempt < self.max_retries and delay is not None:
                    if self.request_count < self.max_requests and self._accounted_tokens + reservation <= self.max_total_tokens:
                        sleep(delay)
                        continue
                raise ModelError(f"{self.profile.label} 请求失败（HTTP {code}）") from None
            except (URLError, OSError):
                # The service may already have accepted this request. Leave the reservation in place.
                raise ModelError(f"{self.profile.label} 请求连接失败或超时") from None
            return self._decode(raw, reservation)

    def _decode(self, raw, reservation):
        if len(raw) > 2_000_000:
            raise ModelError("模型响应超过允许大小")
        usage = None
        try:
            data = load_json(raw.decode("utf-8"))
            usage = data.get("usage") if isinstance(data, dict) else None
            if usable_usage(usage):
                self._accounted_tokens += usage["total_tokens"] - reservation
            choice = data["choices"][0]
            message = choice["message"]
            if not isinstance(choice, dict) or not isinstance(message, dict) or message.get("role") != "assistant":
                raise ValueError
            reason = choice.get("finish_reason")
            if reason in {"length", "content_filter", "insufficient_system_resource"}:
                raise ModelError(f"模型响应提前终止（{reason}）", usage=usage)
            fields = ["role", "content", "tool_calls"]
            if self.provider == "deepseek":
                fields.append("reasoning_content")
            message = {key: message[key] for key in fields if key in message}
            return ModelTurn(message, usage)
        except (ValueError, TypeError, KeyError, IndexError):
            raise ModelError("模型响应未符合 Chat Completions 格式", usage=usage) from None


def retry_delay(value, attempt):
    if value is None:
        return min(0.25 * 2 ** attempt, 2)
    if len(value) <= 8 and value.isascii() and value.isdecimal() and int(value) <= 5:
        return float(value)
    return None


class OpenAIClient(ChatCompletionsClient):
    profile = OPENAI


class DeepSeekClient(ChatCompletionsClient):
    profile = DEEPSEEK


def model_client(provider=None, *, model=None, reasoning_effort=None):
    cls = {"openai": OpenAIClient, "deepseek": DeepSeekClient}[selected_provider(provider)]
    return cls.from_env(model=model, reasoning_effort=reasoning_effort)


class MockClient:
    """Scripted, in-process response source for tests and demonstrations."""

    mode = "mock"
    provider = None
    model = None
    request_count = 0
    http_responses = 0
    http_successes = 0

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
