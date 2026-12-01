"""Server controls for the optional paid operation in the public Streamlit app."""

from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from hmac import compare_digest
import re
from threading import Lock

from bond_agent.model import DeepSeekClient, ModelError

REQUESTS_PER_RUN = 8
TOKENS_PER_RUN = 240_000
PROCESS_REQUESTS = 32
PROCESS_TOKENS = 960_000
PROCESS_CONCURRENCY = 1
PUBLIC_MODEL = "deepseek-v4-pro"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


@dataclass(frozen=True)
class LiveSettings:
    api_key: str = field(repr=False)
    operator_token_sha256: str = field(repr=False)

    def authorizes(self, token):
        return bool(
            isinstance(token, str) and TOKEN.fullmatch(token)
            and compare_digest(sha256(token.encode("ascii")).hexdigest(), self.operator_token_sha256)
        )

    def client(self):
        # Fixed endpoint and model. Public inputs can never choose a credential
        # destination, provider or request and retry budgets.
        return DeepSeekClient(
            self.api_key, PUBLIC_MODEL, timeout=70, max_tokens=5600,
            max_requests=REQUESTS_PER_RUN, max_total_tokens=TOKENS_PER_RUN, max_retries=0,
            reasoning_effort="high",
        )


def read_live_settings(secrets):
    try:
        section = secrets["public_live"]
    except (KeyError, FileNotFoundError):
        return None
    if not isinstance(section, Mapping) or section.get("enabled") is not True:
        return None
    key = section.get("api_key")
    digest = section.get("operator_token_sha256")
    if (
        not isinstance(key, str) or not key or any(not 33 <= ord(ch) <= 126 for ch in key)
        or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
    ):
        return None
    return LiveSettings(key, digest)


class PublicQuota:
    """Reserve the full per-run limits atomically across Streamlit sessions."""

    def __init__(self):
        self._lock = Lock()
        self._active = 0
        self._requests = 0
        self._tokens = 0

    @contextmanager
    def admit(self, settings, token):
        if settings is None or not settings.authorizes(token):
            raise ModelError("即时研究需要授权。")
        with self._lock:
            if self._active >= PROCESS_CONCURRENCY:
                raise ModelError("已有授权研究在运行，请稍后再试。")
            if (
                self._requests + REQUESTS_PER_RUN > PROCESS_REQUESTS
                or self._tokens + TOKENS_PER_RUN > PROCESS_TOKENS
            ):
                raise ModelError("本次服务进程的付费预算已用完，历史报告和本地计算仍可使用。")
            self._requests += REQUESTS_PER_RUN
            self._tokens += TOKENS_PER_RUN
            self._active += 1
        try:
            yield
        finally:
            with self._lock:
                self._active -= 1


PUBLIC_QUOTA = PublicQuota()
